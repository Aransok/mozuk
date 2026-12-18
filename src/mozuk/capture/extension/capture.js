// SPDX-License-Identifier: AGPL-3.0-or-later
// Decides what to send: only new or changed messages of the parsed chat, nothing while paused, nothing for a chat
// marked "don't save", and batches small enough for native messaging. A message counts as sent only after the host's
// OK, so anything the host did not confirm is sent again on the next pass.
// True order: the open chat's message list from claude.ai (same tab, same login) gives each message id its real
// index and created_at. Text still comes from the page. When that list fails, capture goes on from the page alone.
(function (root) {
  "use strict";
  const MAX_BATCH = 800 * 1024; // bytes of JSON per message to the host (the host refuses over 1 MiB)
  const MAX_TEXT = 600 * 1024; // bytes of one message's JSON text; longer text is cut and marked
  const API = "https://claude.ai/api/organizations";
  const UUID = /^[0-9a-f-]{36}$/;
  const TIME = /^\d{4}-\d{2}-\d{2}T[0-9:.+\-Z]{0,40}$/;
  const API_TIMEOUT = 3000; // ms for the org list
  const LIST_TIMEOUT = 20000; // ms for the chat message list: a 2000-message chat is a large answer
  const LIST_EVERY = 60000; // ms: at most one message-list fetch per chat in this time
  const listUrl = (org, chat) =>
    `${API}/${org}/chat_conversations/${chat}?tree=True&rendering_mode=messages&render_all_tools=true`;

  // The only request the extension makes. Callers pass only API or listUrl(uuid, uuid).
  function pageFetch(url, init) {
    return fetch(url, init);
  }

  const enc = new TextEncoder();
  const size = (v) => enc.encode(JSON.stringify(v)).length;

  // Backfill: the same normalisation as the store's plain() (Markdown marks and spacing out), so a message the archive
  // already holds can be recognised from its fingerprint alone.
  const MAX_ENTRIES = 5000; // list entries in one backfill message (the host refuses a frame over 1 MiB)
  const MARKS = /^```\w*$|^#+ |^\s*(?:[-*]|\d+\.) |\*\*|`|^Copied?$/gm;
  const plain = (t) => t.replace(MARKS, " ").split(/\s+/).filter(Boolean).join(" ");
  const headWords = (p) => (p.toLowerCase().match(/[\p{L}\p{N}]+/gu) || []).slice(0, 10).join(" ");
  async function digest(s) {
    const b = new Uint8Array(await crypto.subtle.digest("SHA-256", enc.encode(s)));
    return Array.from(b.slice(0, 8), (x) => x.toString(16).padStart(2, "0")).join("");
  }
  const textOf = (m) => (Array.isArray(m.content) ? m.content : [])
    .filter((b) => b && b.type === "text" && typeof b.text === "string").map((b) => b.text).join("\n\n");

  // A message with attachments and no text (a file sent alone): "[attachment: name (kind), ...]". Only the file name and
  // kind from claude.ai's list; never the file's content (extracted_content and the file itself are not read).
  const clip = (v, n) => (typeof v === "string" ? v.replace(/\s+/g, " ").trim().slice(0, n) : "");
  function attachmentNote(m) {
    const names = [];
    for (const f of [...(Array.isArray(m.files) ? m.files : []), ...(Array.isArray(m.attachments) ? m.attachments : [])]) {
      if (!f || typeof f !== "object") continue;
      const name = clip(f.file_name, 80) || "file";
      const kind = clip(f.file_kind || f.file_type, 30);
      names.push(kind ? `${name} (${kind})` : name);
    }
    if (!names.length) return "";
    const shown = names.slice(0, 5).join(", ");
    return `[attachment: ${shown}${names.length > 5 ? `, +${names.length - 5} more` : ""}]`;
  }

  function fingerprint(m) {
    return `${m.role}\u0000${m.time || ""}\u0000${m.text}`;
  }

  function fit(text) {
    if (size(text) <= MAX_TEXT) return text;
    let cut = text.slice(0, Math.floor(text.length * MAX_TEXT / size(text)));
    while (size(cut) > MAX_TEXT - 32) cut = cut.slice(0, Math.floor(cut.length * 0.9));
    return cut + "\n[cut by Mozuk capture]";
  }

  function batches(chat, count, messages) {
    const out = [];
    let cur = [];
    let bytes = size({ v: 1, type: "capture", chat, count, messages: [] });
    for (const m of messages) {
      const one = size(m) + 1;
      if (cur.length && (bytes + one > MAX_BATCH || cur.length >= 500)) {
        out.push(cur);
        cur = [];
        bytes = size({ v: 1, type: "capture", chat, count, messages: [] });
      }
      cur.push(m);
      bytes += one;
    }
    if (cur.length) out.push(cur);
    return out;
  }

  async function settings(chrome) {
    const s = await chrome.storage.local.get(["paused", "blocked"]);
    return { paused: !!s.paused, blocked: new Set(Array.isArray(s.blocked) ? s.blocked : []) };
  }

  const fail = (reason) => ({ reason });
  const entryOk = (m) => m && typeof m.uuid === "string" && Number.isInteger(m.index) && m.index >= 0 &&
    typeof m.created_at === "string" && TIME.test(m.created_at);

  // opts.fetch: pageFetch in the browser; absent means page-only capture (no requests at all).
  function createCapturer(chrome, { fetch: get, now = Date.now, timers } = {}) {
    const t = timers || { setTimeout: (f, ms) => setTimeout(f, ms), clearTimeout: (id) => clearTimeout(id) };
    const sent = new Map(); // chat id -> Map(index -> fingerprint the host confirmed)
    const confirmed = new Map(); // chat id -> Map(claude.ai index -> fingerprint the host confirmed): changed text is sent again
    const known = new Map(); // chat id -> {map: Map(message uuid -> {index, created_at}), count}
    const lastList = new Map(); // chat id -> time of the last message-list fetch
    let orgs = null; // org uuids, fetched once
    let org = null; // the org the last chat answered in
    let warned = false; // one fallback warning per page session
    let recovered = false; // and one "ok" after it
    let okSent = false; // the first "ok" (with the list time) of this page session
    const backfilled = new Set(); // chats whose archived messages were matched to claude.ai's list in this page session
    let layout = null; // "ok" or "broken": the last state the background accepted; null until a chat shows a turn

    // GET with the page's own login, 3 s limit. Resolves {status, body}; throws {reason: "http"|"timeout"}.
    async function getJson(url, limit) {
      const ctl = new AbortController();
      let timer;
      const late = new Promise((_, no) => {
        timer = t.setTimeout(() => { ctl.abort(); no(fail("timeout")); }, limit);
      });
      try {
        const res = await Promise.race([get(url, { method: "GET", credentials: "same-origin", signal: ctl.signal }), late]);
        if (!res || res.status !== 200) return { status: res ? res.status : 0 };
        return { status: 200, body: await Promise.race([res.json().catch(() => null), late]) };
      } catch (e) {
        throw e && e.reason ? e : fail("http");
      } finally {
        t.clearTimeout(timer);
      }
    }

    // The chat's message list as uuid -> {index, created_at}; tries the remembered org first.
    async function loadList(chatId) {
      if (!orgs) {
        const r = await getJson(API, API_TIMEOUT);
        if (r.status !== 200) throw fail("http");
        if (!Array.isArray(r.body)) throw fail("shape");
        const ids = r.body.map((o) => o && o.uuid).filter((u) => typeof u === "string" && UUID.test(u));
        if (!ids.length) throw fail("shape");
        orgs = ids;
      }
      let ms = 0; // how long the message-list request took
      for (const o of org ? [org, ...orgs.filter((x) => x !== org)] : orgs) {
        const t0 = now();
        const r = await getJson(listUrl(o, chatId), LIST_TIMEOUT);
        ms = Math.max(0, Math.round(now() - t0));
        if (r.status !== 200) continue;
        const list = r.body && r.body.chat_messages;
        if (!Array.isArray(list) || !list.every(entryOk)) throw fail("shape");
        org = o;
        return { map: new Map(list.map((m) => [m.uuid, { index: m.index, created_at: m.created_at }])), count: list.length, ms, body: r.body };
      }
      throw fail("http");
    }

    async function apiState(msg) {
      try {
        await chrome.runtime.sendMessage(msg);
      } catch (e) {
        // only a log line; capture goes on
      }
    }

    // The cached list for this chat, fetched again only when the page shows an id it lacks, at most once a minute.
    async function apiList(parsed) {
      if (!get || parsed.kind !== "chat" || !UUID.test(parsed.id)) return null;
      const have = known.get(parsed.id);
      const unknown = parsed.messages.some((m) => m.id && !(have && have.map.has(m.id)));
      const last = lastList.get(parsed.id);
      if (unknown && (last === undefined || now() - last >= LIST_EVERY)) {
        lastList.set(parsed.id, now());
        try {
          const got = await loadList(parsed.id);
          known.set(parsed.id, got);
          if (!backfilled.has(parsed.id)) {
            backfilled.add(parsed.id);
            await backfill(parsed, got); // never throws; takes the list body off got
          }
          delete got.body;
          // one "ok" with the list time: the first success of this page session, and again after a fallback
          if (!okSent || (warned && !recovered)) {
            okSent = true;
            if (warned) recovered = true;
            await apiState({ mozuk: "apistate", state: "ok", ms: got.ms });
          }
        } catch (e) {
          if (!warned) { warned = true; await apiState({ mozuk: "apistate", state: "fallback", reason: e.reason || "http" }); }
        }
      }
      return known.get(parsed.id) || null;
    }

    // Once per chat and page session: tells the host which messages claude.ai's list holds, by fingerprint only, so
    // the host can give the records it already has their real index and time. Full text goes out only for messages the
    // archive does not hold yet. Only the current branch counts (a message from an edited-away branch is skipped), and
    // so does nothing the page already shows (the normal pass sends those).
    async function backfill(parsed, got) {
      const body = got.body;
      delete got.body;
      try {
        const list = body && body.chat_messages;
        const leaf = body && body.current_leaf_message_uuid;
        if (!Array.isArray(list) || typeof leaf !== "string" || !UUID.test(leaf)) return;
        const byId = new Map(list.map((m) => [m.uuid, m]));
        const branch = new Set();
        for (let id = leaf, n = 0; typeof id === "string" && byId.has(id) && !branch.has(id) && n <= list.length; n++) {
          branch.add(id);
          id = byId.get(id).parent_message_uuid;
        }
        const onPage = new Set(parsed.messages.map((p) => p.id).filter(Boolean));
        const keep = new Map();
        const entries = [];
        for (const m of list) {
          if (!branch.has(m.uuid) || onPage.has(m.uuid) || (m.sender !== "human" && m.sender !== "assistant")) continue;
          const text = textOf(m) || attachmentNote(m);
          const p = plain(text);
          if (!p) continue;
          keep.set(m.uuid, { m, text });
          entries.push({ id: m.uuid, sender: m.sender, index: m.index, time: m.created_at,
            fp: await digest(p), head: await digest(headWords(p)), size: p.length });
        }
        if (!entries.length || entries.length > MAX_ENTRIES) return;
        const st = await settings(chrome);
        if (st.paused || st.blocked.has(parsed.id)) return;
        const chat = { id: parsed.id, kind: parsed.kind, title: parsed.title || "" };
        const reply = await chrome.runtime.sendMessage({ mozuk: "backfill", payload: { v: 1, type: "backfill", chat, count: got.count, entries } });
        if (!reply || reply.ok !== true || !Array.isArray(reply.need)) return;
        const todo = reply.need.filter((id) => keep.has(id)).map((id) => {
          const { m, text } = keep.get(id);
          return { index: m.index, role: m.sender === "human" ? "user" : "assistant", text: fit(text), time: m.created_at, id, source: "api" };
        });
        if (todo.length) await deliver(parsed.id, chat, got.count, todo, new Map(), confirmed.get(parsed.id) || new Map());
      } catch (e) {
        // backfill is a bonus: capture goes on
      }
    }

    // Sends messages to the host in batches; a message counts as sent only after the host's OK.
    async function deliver(chatId, chat, count, todo, done, ack) {
      let n = 0;
      for (const batch of batches(chat, count, todo)) {
        const again = await settings(chrome); // Pause or "don't save" pressed while a long chat was going out
        if (again.paused || again.blocked.has(chatId)) return { sent: n, reason: again.paused ? "paused" : "blocked" };
        let reply;
        try {
          reply = await chrome.runtime.sendMessage({ mozuk: "capture", payload: { v: 1, type: "capture", chat, count, messages: batch } });
        } catch (e) {
          return { sent: n, reason: "no-host" };
        }
        if (!reply || reply.ok !== true) return { sent: n, reason: (reply && reply.error) || "no-host" };
        for (const m of batch) {
          if (m.source === "api") ack.set(m.index, fingerprint(m));
          else done.set(m.index, fingerprint(m));
        }
        sent.set(chatId, done);
        confirmed.set(chatId, ack);
        n += batch.length;
      }
      return { sent: n, reason: "saved" };
    }

    // Tells the background the layout state, once per change. Only the state goes out, never chat text.
    async function reportLayout(state) {
      if (layout === state) return;
      try {
        await chrome.runtime.sendMessage({ mozuk: "layout", state });
        layout = state;
      } catch (e) {
        // the next pass tries again
      }
    }

    // parsed: parser.parseChat's result. layoutInfo: parser.layoutOf's result. Resolves to {sent, reason}; reason
    // "saved" only after the host's OK.
    async function capture(parsed, layoutInfo) {
      if (!parsed) return { sent: 0, reason: "empty" };
      if (parsed.streaming) return { sent: 0, reason: "streaming" };
      const st = await settings(chrome);
      if (st.paused) return { sent: 0, reason: "paused" };
      if (st.blocked.has(parsed.id)) return { sent: 0, reason: "blocked" };
      if (layoutInfo && layoutInfo.assistantTurns > 0) await reportLayout(layoutInfo.replyTurns > 0 ? "ok" : "broken");
      if (!parsed.messages.length) return { sent: 0, reason: "empty" };
      const done = sent.get(parsed.id) || new Map();
      const ack = confirmed.get(parsed.id) || new Map();
      const api = await apiList(parsed);
      const todo = [];
      let joined = false;
      for (const p of parsed.messages) {
        const m = { index: p.index, role: p.role, text: fit(p.text), time: p.time || null, id: p.id || null };
        const a = api && p.id ? api.map.get(p.id) : undefined;
        if (a) {
          joined = true;
          Object.assign(m, { index: a.index, time: a.created_at, source: "api" });
          if (ack.get(a.index) !== fingerprint(m)) todo.push(m);
        } else {
          if (m.time) m.source = "page";
          if (done.get(m.index) !== fingerprint(m)) todo.push(m);
        }
      }
      if (!todo.length) return { sent: 0, reason: "unchanged" };
      const chat = { id: parsed.id, kind: parsed.kind, title: parsed.title || "" };
      const count = joined ? api.count : Math.max(parsed.count || 0, parsed.messages.length);
      return deliver(parsed.id, chat, count, todo, done, ack);
    }

    return { capture, forget: (id) => { sent.delete(id); confirmed.delete(id); }, layoutState: () => layout };
  }

  // When a capture pass runs. Visible tab: once the page has been quiet for quietMs. Hidden tab: Chrome throttles
  // timers there, so a mutation that ends a reply runs the pass at once, and hiding or leaving the page (flush) runs it
  // at once too. One pass at a time; a call during a pass runs one more right after it.
  function createScheduler({ pass, isHidden, isStreaming, timers, quietMs = 2000 }) {
    const t = timers || { setTimeout: (f, ms) => setTimeout(f, ms), clearTimeout: (id) => clearTimeout(id) };
    let timer = null;
    let running = false;
    let again = false;

    async function run() {
      t.clearTimeout(timer);
      timer = null;
      if (running) { again = true; return; }
      running = true;
      try {
        await pass();
      } catch (e) {
        // never break the page
      } finally {
        running = false;
      }
      if (again) { again = false; await run(); }
    }

    function schedule() {
      t.clearTimeout(timer);
      timer = t.setTimeout(run, quietMs);
    }

    function onMutation() {
      if (!isHidden()) return schedule();
      if (!isStreaming()) return run(); // a hidden tab's timers may not fire for a minute: don't wait for one
      return undefined; // still streaming: the mutation that ends it comes later
    }

    return { schedule, onMutation, flush: run };
  }

  const api = { createCapturer, createScheduler, batches, fit, pageFetch, MAX_BATCH };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.MozukCapture = api;
})(typeof self !== "undefined" ? self : this);
