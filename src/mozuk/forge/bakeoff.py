# SPDX-License-Identifier: AGPL-3.0-or-later
"""T5 embedding model bake-off (F4): Bulgarian and English mini-eval, measured, never guessed.

Pipeline (each step is a function, all private data stays under <data_dir>/eval/, never in git):
  build_eval_set     30 bg + 30 en real requests and 300 distractors from sessions.brain
  generate_variants  paraphrase (same language) and translation (other language) per request, local LLM
  run_candidate      embed corpus, search with paraphrases and translations, recall@1 and speed
  select_winner      smallest model that passes the rule; ties go to the faster one
"""
import argparse
import json
import random
import re
import sqlite3
import time
import urllib.request
from pathlib import Path

import numpy as np

from .embed import DEFAULT_URL, OllamaEmbedder

# parameters in millions, the "smallest" in the selection rule
SIZES = {"embeddinggemma-2:270m": 270, "embeddinggemma:300m": 300, "embeddinggemma-2:440m": 440,
         "bge-m3": 568, "qwen3-embedding:0.6b": 600}
RULE_BG_MONO = 0.85
RULE_CROSS = 0.70
LLM = "qwen3:8b"


def cyrillic_share(text):
    letters = [c for c in text if c.isalpha()]
    return sum("Ѐ" <= c <= "ӿ" for c in letters) / len(letters) if letters else 0.0


BG_SHARE = 0.3  # real Bulgarian prompts mix in English technical words, so 0.6 finds almost none


def lang_of(text):
    """bg when at least BG_SHARE of the letters are Cyrillic, en when there is no Cyrillic and the letters are
    ASCII, else None (unusable)."""
    c = cyrillic_share(text)
    if c >= BG_SHARE:
        return "bg"
    letters = [x for x in text if x.isalpha()]
    if c == 0 and letters and sum(x.isascii() for x in letters) / len(letters) >= 0.98:
        return "en"
    return None


def usable(text, lo=40, hi=300, words=6):
    """A normal sentence: sized, enough words, no markup, no urls, mostly letters and spaces."""
    t = text.strip()
    if not lo <= len(t) <= hi or len(t.split()) < words:
        return False
    if t[0] in "<[{/#`" or "http" in t or "://" in t or "\\" in t:
        return False
    return sum(c.isalpha() or c.isspace() for c in t) / len(t) >= 0.85


def build_eval_set(brain_path, n_bg=30, n_en=30, n_distract=300, seed=7, min_bg=20):
    """Deterministic for a given brain db and seed. English: one request per session. Bulgarian is rare in
    real data (spec F4 asked for 30): up to n_bg, several per session allowed, at least min_bg or it fails."""
    con = sqlite3.connect(str(brain_path))
    try:
        rows = con.execute("SELECT session_id, text FROM request ORDER BY id").fetchall()
    finally:
        con.close()
    rnd = random.Random(seed)
    rnd.shuffle(rows)
    seen_text, seen_sess = set(), set()
    pick = {"bg": [], "en": []}
    want = {"bg": n_bg, "en": n_en}
    need = {"bg": min_bg, "en": n_en}
    for sid, text in rows:
        lg = lang_of(text)
        if not lg or len(pick[lg]) >= want[lg] or text in seen_text:
            continue
        if not (usable(text, lo=20, words=4) if lg == "bg" else usable(text)):
            continue
        if lg == "en" and sid in seen_sess:
            continue
        pick[lg].append({"session_id": sid, "lang": lg, "text": text.strip()})
        seen_sess.add(sid)
        seen_text.add(text)
    short = {k: need[k] - len(v) for k, v in pick.items() if len(v) < need[k]}
    if short:
        raise ValueError(f"not enough usable requests, missing: {short}")
    distract = []
    for sid, text in rows:
        if len(distract) >= n_distract:
            break
        if usable(text, lo=20, hi=300) and text not in seen_text:  # any session: only 36 sessions have such text
            distract.append(text.strip())
            seen_text.add(text)
    if len(distract) < n_distract:
        raise ValueError(f"not enough distractors: {len(distract)} of {n_distract}")
    items = [dict(it, id=i) for i, it in enumerate(pick["bg"] + pick["en"])]
    return {"version": 1, "seed": seed, "items": items, "distractors": distract}


def _clean(s):
    s = re.sub(r"<think>.*?</think>", "", s, flags=re.S).strip()
    return s.strip("\"' \n")


def ollama_chat(prompt, model=LLM, url=DEFAULT_URL, timeout=300):
    body = {"model": model, "stream": False, "think": False, "options": {"temperature": 0.3, "num_predict": 400},
            "messages": [{"role": "user", "content": prompt}]}
    req = urllib.request.Request(url + "/api/chat", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())["message"]["content"]


_LANG = {"bg": "Bulgarian", "en": "English"}


def _variant_ok(key, item, out):
    """A variant must differ from the original and be in the right language (checked by script share)."""
    if not out or out.lower() == item["text"].lower():
        return False
    c = cyrillic_share(out)
    if key == "translation":  # into the other language
        return c < 0.05 if item["lang"] == "bg" else c >= 0.6
    return c >= 0.2 if item["lang"] == "bg" else c < 0.05  # paraphrase keeps the language


def generate_variants(evalset, chat=ollama_chat, tries=3, skip_failed=False, progress=None):
    """Adds paraphrase (same language) and translation (other language) to each item. A bad variant (empty,
    unchanged, wrong language) is retried with a stricter prompt. An item that still fails raises, or with
    skip_failed is dropped from the set and its id listed in evalset["dropped"]."""
    dropped = evalset.setdefault("dropped", [])
    keep = []
    for n, it in enumerate(evalset["items"], 1):
        src, dst = _LANG[it["lang"]], _LANG["en" if it["lang"] == "bg" else "bg"]
        jobs = {"paraphrase": (f"Rewrite this {src} message with different wording and the same meaning, similar "
                               f"length, same language ({src}). Reply with only the rewritten message.", src),
                "translation": (f"Translate this {src} message into {dst}. Reply with only the translation.", dst)}
        failed = None
        for key, (prompt, lang) in jobs.items():
            if it.get(key):
                continue
            for attempt in range(tries):
                hint = "" if attempt == 0 else f" The reply must be written entirely in {lang}, translate every word."
                out = _clean(chat(f"{prompt}{hint}\n\n{it['text']}"))
                if _variant_ok(key, it, out):
                    it[key] = out
                    break
            else:
                failed = key
                break
        if failed and not skip_failed:
            raise RuntimeError(f"no usable {failed} for item {it['id']}")
        if failed:
            dropped.append(it["id"])
        else:
            keep.append(it)
        if progress and n % 10 == 0:
            progress(n, len(evalset["items"]))
    evalset["items"] = keep
    return evalset


def _unit(a):
    a = np.asarray(a, dtype=np.float32)
    return a / np.maximum(np.linalg.norm(a, axis=1, keepdims=True), 1e-12)


def recall_at_1(docs, queries, gold):
    """docs (N,d), queries (Q,d), gold: index of the right doc for each query. Cosine, argmax."""
    if len(queries) == 0:
        return 0.0
    top = (_unit(queries) @ _unit(docs).T).argmax(axis=1)
    return float(np.mean(top == np.asarray(gold)))


def run_candidate(evalset, name, mode, url=DEFAULT_URL, embedder=None):
    emb = embedder or OllamaEmbedder(name, url, prefix=mode)
    items = evalset["items"]
    corpus = [it["text"] for it in items] + evalset["distractors"]
    emb.embed_docs(corpus[:2])  # warm: model load is not speed
    t = time.perf_counter()
    docs = emb.embed_docs(corpus)
    per_text = (time.perf_counter() - t) / len(corpus)

    def rec(sel, key):
        idx = [i for i, it in enumerate(items) if sel(it)]
        qs = np.stack([emb.embed_query(items[i][key]) for i in idx]) if idx else np.zeros((0, docs.shape[1]))
        return recall_at_1(docs, qs, idx)

    bg, en = (lambda it: it["lang"] == "bg"), (lambda it: it["lang"] == "en")
    r = {"model": name, "mode": mode, "dim": int(docs.shape[1]), "ms_per_text": round(per_text * 1000, 1),
         "bg_mono": rec(bg, "paraphrase"), "en_mono": rec(en, "paraphrase"),
         "cross_bg_to_en": rec(bg, "translation"), "cross_en_to_bg": rec(en, "translation")}
    r["cross"] = (r["cross_bg_to_en"] + r["cross_en_to_bg"]) / 2
    return r


def passes(r):
    return r["bg_mono"] >= RULE_BG_MONO and r["cross"] >= RULE_CROSS


def best_mode(rows):
    """Per model, the prefix mode that passes the rule if any does, then the best bg_mono + cross, then the faster."""
    best = {}
    for r in rows:
        k = r["model"]
        score = (passes(r), r["bg_mono"] + r["cross"], -r["ms_per_text"])
        if k not in best or score > best[k][0]:
            best[k] = (score, r)
    return [v[1] for v in best.values()]


def select_winner(rows, sizes=SIZES):
    """Smallest model (parameters) that passes the rule on its best prefix mode; equal size goes to the
    faster. None when nothing passes: the caller must say so, never fall back silently."""
    ok = [r for r in best_mode(rows) if passes(r)]
    if not ok:
        return None
    return min(ok, key=lambda r: (sizes.get(r["model"], 10**9), r["ms_per_text"]))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m mozuk.forge.bakeoff")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--brain", required=True)
    b.add_argument("--out", required=True)
    g = sub.add_parser("generate")
    g.add_argument("--eval", required=True)
    r = sub.add_parser("run")
    r.add_argument("--eval", required=True)
    r.add_argument("--out", required=True)
    r.add_argument("--models", nargs="+", default=list(SIZES))
    r.add_argument("--modes", nargs="+", default=["off", "retrieval", "clustering"])
    a = ap.parse_args(argv)
    if a.cmd == "build":
        es = build_eval_set(a.brain)
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text(json.dumps(es, ensure_ascii=False), encoding="utf-8")
        print(f"eval set: {len(es['items'])} items, {len(es['distractors'])} distractors")
    elif a.cmd == "generate":
        es = json.loads(Path(a.eval).read_text(encoding="utf-8"))
        generate_variants(es, skip_failed=True, progress=lambda n, t: print(f"{n}/{t}", flush=True))
        Path(a.eval).write_text(json.dumps(es, ensure_ascii=False), encoding="utf-8")
        langs = [i["lang"] for i in es["items"]]
        print(f"variants done: {langs.count('bg')} bg, {langs.count('en')} en, dropped {len(es['dropped'])}")
    else:
        es = json.loads(Path(a.eval).read_text(encoding="utf-8"))
        rows = []
        for m in a.models:
            for mode in (a.modes if m.startswith("embeddinggemma") else ["off"]):
                row = run_candidate(es, m, mode)
                rows.append(row)
                print(json.dumps(row))
        win = select_winner(rows)
        Path(a.out).write_text(json.dumps({"rows": rows, "winner": win}, indent=1), encoding="utf-8")
        print("winner:", win["model"] + " mode=" + win["mode"] if win else "NONE passes the rule")


if __name__ == "__main__":
    main()
