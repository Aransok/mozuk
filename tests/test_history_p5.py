"""P5: cross-script recall with the real embedder. English, Bulgarian in Cyrillic and Bulgarian in Latin letters.
Skipped when Ollama or bge-m3 is not available (CI). Synthetic text only."""
import json
import urllib.request

import pytest
import zstandard
from mozuk import history, history_index
from mozuk.forge.embed import cached

# (English, Bulgarian Cyrillic, Bulgarian Latin)
CONCEPTS = [
    ("the QR sticker on the bike tire", "QR стикера на гумата на колелото", "QR stikera na gumata na koleloto"),
    ("fix the login bug in the backend", "оправи грешката с влизането в бекенда", "opravi greshkata s vlizaneto v bekenda"),
    ("we decided to use SQLite for the database", "решихме да използваме SQLite за базата данни", "reshihme da izpolzvame SQLite za bazata danni"),
    ("the camera follows the player in the game", "камерата следва играча в играта", "kamerata sledva igracha v igrata"),
    ("send the invoice to the customer by email", "изпрати фактурата на клиента по имейл", "izprati fakturata na klienta po imeyl"),
    ("the tests are failing after the update", "тестовете се провалят след обновяването", "testovete se provalyat sled obnovyavaneto"),
    ("compress the images before uploading", "компресирай снимките преди качването", "kompresirai snimkite predi kachvaneto"),
    ("backup the archive every night", "архивирай копие всяка нощ", "arhiviray kopie vsyaka nosht"),
    ("write a CV for the job application", "напиши автобиография за кандидатстването за работа", "napishi avtobiografiya za kandidatstvaneto za rabota"),
    ("the server is out of memory", "сървърът няма достатъчно памет", "survarat nyama dostatuchno pamet"),
    ("change the color of the button to blue", "смени цвета на бутона на син", "smeni tsveta na butona na sin"),
    ("translate the page into Bulgarian", "преведи страницата на български", "prevedi stranitsata na bulgarski"),
    ("the payment form shows an error", "формата за плащане показва грешка", "formata za plashtane pokazva greshka"),
    ("plan the morning brief for tomorrow", "планирай сутрешния преглед за утре", "planiray sutreshniya pregled za utre"),
    ("download the video and cut the silence", "свали видеото и изрежи тишината", "svali videoto i izrezhi tishinata"),
]
SCRIPTS = ("en", "bg", "lat")


def _ollama_ready():
    try:
        with urllib.request.urlopen("http://localhost:11434/api/tags", timeout=2) as r:
            return any(m["name"].startswith("bge-m3") for m in json.load(r)["models"])
    except Exception:
        return False


@pytest.mark.skipif(not _ollama_ready(), reason="Ollama with bge-m3 not running")
def test_cross_script_recall_at_5(tmp_path):
    data = tmp_path / "data"
    lines = []
    for ci, forms in enumerate(CONCEPTS):
        for si, text in enumerate(forms):
            conv = {"uuid": f"c{ci}-{SCRIPTS[si]}", "name": f"chat {ci} {SCRIPTS[si]}"}
            lines.append(json.dumps({"type": "message", "conversation": conv,
                                     "message": {"uuid": "m", "sender": "human", "text": text,
                                                 "content": [{"type": "text", "text": text}],
                                                 "created_at": "2026-03-01T10:00:00Z"}}))
    p = data / "archive" / history.CLAUDE_AI_PATH
    p.parent.mkdir(parents=True)
    p.write_bytes(zstandard.ZstdCompressor().compress(("\n".join(lines) + "\n").encode()))
    cfg = {"data_dir": data, "history": {"sources": {"code": False}, "exclude_titles": []}}
    emb = cached(cfg)
    history_index.sync(cfg, embedder=emb)
    hit = total = 0
    for ci, forms in enumerate(CONCEPTS):
        for qs in range(3):
            hits, _ = history_index.search(cfg, forms[qs], k=5, emb=emb)
            got = {h["doc_id"] for h in hits}
            for ts in range(3):
                if ts != qs:
                    total += 1
                    hit += f"c{ci}-{SCRIPTS[ts]}" in got
    recall = hit / total
    print(f"P5 cross-script recall@5 = {recall:.3f} ({hit}/{total})")
    assert recall >= 0.8
