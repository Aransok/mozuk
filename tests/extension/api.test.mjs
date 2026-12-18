// True order: capture.js joins page messages to claude.ai's message list by id. Fake fetch and fake timers, no browser.
import { test } from "node:test";
import assert from "node:assert/strict";
import { ext, fakeChrome } from "./helpers.mjs";

const { createCapturer } = ext("capture.js");
const { createBackground } = ext("background.js");

const CHAT = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d";
const ORG_A = "11111111-1111-4111-8111-111111111111";
const ORG_B = "22222222-2222-4222-8222-222222222222";
const ORGS_URL = "https://claude.ai/api/organizations";
const ORGS_RX = /^https:\/\/claude\.ai\/api\/organizations$/;
const LIST_RX = /^https:\/\/claude\.ai\/api\/organizations\/[0-9a-f-]{36}\/chat_conversations\/[0-9a-f-]{36}\?tree=True&rendering_mode=messages&render_all_tools=true$/;
const uid = (n) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
const at = (n) => `2026-12-17T10:${String(n).padStart(2, "0")}:00Z`;
const list = (ns) => ({ uuid: CHAT, current_leaf_message_uuid: uid(ns[ns.length - 1]), chat_messages: ns.map((n) => ({
  uuid: uid(n), sender: n % 2 ? "human" : "assistant", index: n, created_at: at(n), parent_message_uuid: null, text: "" })) });
const page = (ns, id = CHAT, kind = "chat") => ({ id, kind, title: "t", streaming: false, count: ns.length,
  messages: ns.map((n, i) => ({ index: i, role: n % 2 ? "user" : "assistant", text: `m${n}`, time: null, id: uid(n) })) });

// answer(url) -> {status, body} | "hang" | "throw"
function fakeFetch(answer) {
  const calls = [];
  const f = async (url, init) => {
    calls.push({ url, init });
    const a = answer(url);
    if (a === "hang") return new Promise(() => {});
    if (a === "throw") throw new TypeError("Failed to fetch");
    return { status: a.status, json: async () => a.body };
  };
  f.calls = calls;
  return f;
}
const ok = (body, orgs = [{ uuid: ORG_A }]) => (url) => (url === ORGS_URL ? { status: 200, body: orgs } : { status: 200, body });

function fakeTimers() {
  let id = 0;
  const pending = new Map();
  return {
    pending,
    setTimeout(f, ms) { pending.set(++id, { f, ms }); return id; },
    clearTimeout(i) { pending.delete(i); },
    fire() { for (const [i, { f }] of [...pending]) { pending.delete(i); f(); } },
  };
}

function rig(answer) {
  const chrome = fakeChrome();
  const fetch = fakeFetch(answer);
  const timers = fakeTimers();
  const clock = { t: 0 };
  const cap = createCapturer(chrome, { fetch, timers, now: () => clock.t });
  const captures = () => chrome.sent.filter((m) => m.mozuk === "capture").map((m) => m.payload);
  const states = () => chrome.sent.filter((m) => m.mozuk === "apistate");
  return { chrome, fetch, timers, clock, cap, captures, states };
}

const allowed = (calls) => {
  for (const { url, init } of calls) {
    assert.ok(ORGS_RX.test(url) || LIST_RX.test(url), url);
    assert.equal(new URL(url).origin, "https://claude.ai");
    assert.equal(init.credentials, "same-origin");
    assert.equal(init.method, "GET");
  }
};

test("join sets index, time, source and count from claude.ai", async () => {
  const r = rig(ok(list([0, 1, 2, 3])));
  const p = page([1, 2]);
  p.messages.push({ index: 2, role: "user", text: "no id", time: null, id: null },
    { index: 3, role: "user", text: "page time", time: "2026-12-17T11:00:00Z", id: null });
  assert.deepEqual(await r.cap.capture(p), { sent: 4, reason: "saved" });
  const [out] = r.captures();
  assert.equal(out.count, 4);
  assert.deepEqual(out.messages.map((m) => [m.index, m.time, m.source]),
    [[1, at(1), "api"], [2, at(2), "api"], [2, null, undefined], [3, "2026-12-17T11:00:00Z", "page"]]);
  assert.ok(!("source" in out.messages[2]));
  assert.deepEqual(r.states(), [{ mozuk: "apistate", state: "ok", ms: 0 }]); // R4: the list time is reported once
  allowed(r.fetch.calls);
});

test("interleaved flushes: 1,3,5 then 2,4,6 all carry claude.ai indexes, each sent once", async () => {
  const r = rig(ok(list([1, 2, 3, 4, 5, 6])));
  await r.cap.capture(page([1, 3, 5]));
  await r.cap.capture(page([2, 4, 6]));
  assert.deepEqual(r.captures().map((b) => b.messages.map((m) => [m.index, m.time])),
    [[[1, at(1)], [3, at(3)], [5, at(5)]], [[2, at(2)], [4, at(4)], [6, at(6)]]]);
  assert.equal(r.fetch.calls.length, 2); // org list once, message list once: every id was known after the first
  assert.deepEqual(await r.cap.capture(page([1, 2, 3, 4, 5, 6])), { sent: 0, reason: "unchanged" });
});

test("a claude.ai index the host did not confirm is sent again", async () => {
  const r = rig(ok(list([1, 2])));
  let accept = false;
  r.chrome.runtime.sendMessage = async (msg) => { r.chrome.sent.push(msg); return { ok: accept, error: "busy" }; };
  assert.equal((await r.cap.capture(page([1, 2]))).reason, "busy");
  accept = true;
  assert.deepEqual(await r.cap.capture(page([1, 2])), { sent: 2, reason: "saved" });
});

async function fallsBack(answer, reason, drive) {
  const plain = fakeChrome();
  await createCapturer(plain).capture(page([1, 2]));
  const r = rig(answer);
  const run = r.cap.capture(page([1, 2]));
  if (drive) await drive(r);
  assert.deepEqual(await run, { sent: 2, reason: "saved" });
  assert.deepEqual(r.captures(), plain.sent.map((m) => m.payload)); // exactly the page-only output
  assert.deepEqual(r.states(), [{ mozuk: "apistate", state: "fallback", reason }]);
  r.clock.t = 61_000; // the next minute fails the same way: still one warning
  const again = r.cap.capture(page([1, 2, 3]));
  if (drive) await drive(r);
  await again;
  assert.equal(r.states().length, 1);
  allowed(r.fetch.calls);
  return r;
}

const settle = async (r, n) => { while (r.fetch.calls.length < n) await new Promise((ok) => setImmediate(ok)); };

test("403 falls back to the page with one warning, then one ok when it works again", async () => {
  let deny = true;
  const r = await fallsBack((url) => (url === ORGS_URL ? { status: 200, body: [{ uuid: ORG_A }] }
    : deny ? { status: 403, body: {} } : { status: 200, body: list([1, 2, 3, 4]) }), "http");
  deny = false;
  r.clock.t = 200_000;
  await r.cap.capture(page([1, 2, 3, 4]));
  assert.deepEqual(r.states().map((m) => m.state), ["fallback", "ok"]);
  assert.equal(r.captures().at(-1).count, 4);
});

test("network error falls back with reason http", async () => {
  await fallsBack(() => "throw", "http");
});

test("the message-list request gets 20 s and falls back with reason timeout", async () => {
  let n = 2;
  await fallsBack((url) => (url === ORGS_URL ? { status: 200, body: [{ uuid: ORG_A }] } : "hang"), "timeout", async (r) => {
    await settle(r, n);
    assert.deepEqual([...r.timers.pending.values()].map((x) => x.ms), [20000]);
    r.timers.fire();
    n += 1;
  });
});

test("the org request keeps its 3 s limit", async () => {
  const r = rig(() => "hang");
  const done = r.cap.capture(page([1, 2]));
  await settle(r, 1);
  assert.deepEqual([...r.timers.pending.values()].map((x) => x.ms), [3000]);
  r.timers.fire();
  assert.equal((await done).reason, "saved");
  assert.deepEqual(r.states(), [{ mozuk: "apistate", state: "fallback", reason: "timeout" }]);
});

test("the first success sends one ok with the list time in ms", async () => {
  const r = rig(ok(list([1, 2])));
  await r.cap.capture(page([1, 2]));
  assert.equal(r.states().length, 1);
  assert.equal(r.states()[0].state, "ok");
  assert.ok(Number.isInteger(r.states()[0].ms) && r.states()[0].ms >= 0);
});

test("a changed shape falls back with reason shape", async () => {
  await fallsBack(ok({ messages: [] }), "shape");
  const noIndex = list([1, 2]);
  delete noIndex.chat_messages[1].index;
  await fallsBack(ok(noIndex), "shape");
  const noTime = list([1, 2]);
  delete noTime.chat_messages[0].created_at;
  await fallsBack(ok(noTime), "shape");
  await fallsBack(ok(list([1, 2]), [{ name: "no uuid" }]), "shape");
});

test("at most one list fetch per minute, and none when no unknown id appears", async () => {
  const r = rig(ok(list([1])));
  await r.cap.capture(page([1]));
  assert.equal(r.fetch.calls.length, 2);
  r.clock.t = 120_000;
  await r.cap.capture(page([1])); // every id known: no fetch, however long ago
  assert.equal(r.fetch.calls.length, 2);
  r.clock.t = 150_000;
  await r.cap.capture(page([1, 2])); // unknown id: fetch (list still lacks 2, so 2 goes out page-only)
  assert.equal(r.fetch.calls.length, 3);
  r.clock.t = 180_000;
  await r.cap.capture(page([1, 2, 3])); // 30 s later: no fetch
  assert.equal(r.fetch.calls.length, 3);
  r.clock.t = 210_000;
  await r.cap.capture(page([1, 2, 3]));
  assert.equal(r.fetch.calls.length, 4);
  assert.equal(r.fetch.calls.filter((c) => c.url === ORGS_URL).length, 1); // org list fetched once
  const noIds = rig(ok(list([1])));
  const p = page([1]);
  p.messages[0].id = null;
  await noIds.cap.capture(p);
  assert.equal(noIds.fetch.calls.length, 0);
});

test("only the two fixed URL shapes, same origin; the org that answered is remembered", async () => {
  const OTHER = "9f8e7d6c-5b4a-4392-8187-a6b5c4d3e2f1";
  const r = rig((url) => (url === ORGS_URL ? { status: 200, body: [{ uuid: ORG_A }, { uuid: "NOT-A-UUID" }, { uuid: ORG_B }] }
    : url.includes(ORG_A) ? { status: 404, body: {} } : { status: 200, body: list([1]) }));
  await r.cap.capture(page([1]));
  await r.cap.capture(page([1], OTHER));
  allowed(r.fetch.calls);
  assert.deepEqual(r.fetch.calls.map((c) => c.url), [
    ORGS_URL,
    `${ORGS_URL}/${ORG_A}/chat_conversations/${CHAT}?tree=True&rendering_mode=messages&render_all_tools=true`,
    `${ORGS_URL}/${ORG_B}/chat_conversations/${CHAT}?tree=True&rendering_mode=messages&render_all_tools=true`,
    `${ORGS_URL}/${ORG_B}/chat_conversations/${OTHER}?tree=True&rendering_mode=messages&render_all_tools=true`,
  ]);
});

test("a chat id that is not a lowercase uuid, or a code session, makes no request", async () => {
  for (const [id, kind] of [["0A1B2C3D-4E5F-4A6B-8C7D-9E0F1A2B3C4D", "chat"], ["../../x", "chat"], ["session_01Abc", "code"]]) {
    const r = rig(ok(list([1])));
    assert.equal((await r.cap.capture(page([1], id, kind))).reason, "saved");
    assert.equal(r.fetch.calls.length, 0, id);
  }
});

test("response data goes only to the local host: the three fields, nothing else", async () => {
  const body = list([1, 2]);
  body.chat_messages[0].text = "server-side text";
  body.name = "secret chat name";
  const r = rig(ok(body));
  await r.cap.capture(page([1, 2]));
  assert.ok(r.chrome.sent.every((m) => m.mozuk === "capture" || m.mozuk === "apistate"));
  const out = JSON.stringify(r.chrome.sent);
  for (const s of ["server-side text", "secret chat name", "parent_message_uuid", "human", ORG_A]) assert.ok(!out.includes(s), s);
});

test("background forwards apistate with fixed fields only", async () => {
  const chrome = fakeChrome();
  const bg = createBackground(chrome);
  const ask = (msg) => new Promise((ok) => { bg.onMessage(msg, { tab: { id: 1 } }, ok); });
  await ask({ mozuk: "apistate", state: "fallback", reason: "timeout", extra: "page text" });
  await ask({ mozuk: "apistate", state: "ok", reason: "http" });
  assert.deepEqual(await ask({ mozuk: "apistate", state: "fallback", reason: "<b>x</b>" }), { ok: false, error: "state" });
  assert.deepEqual(await ask({ mozuk: "apistate", state: "weird" }), { ok: false, error: "state" });
  assert.deepEqual(chrome.native.map((n) => n.payload), [
    { v: 1, type: "apistate", state: "fallback", reason: "timeout" },
    { v: 1, type: "apistate", state: "ok" },
  ]);
});

test("a joined message whose text grew (reply finished after a mid-stream save) is sent again, once", async () => {
  const r = rig(ok(list([1, 2])));
  const early = page([1, 2]);
  early.messages[1].text = "partial rep";
  await r.cap.capture(early);
  const done = page([1, 2]);
  done.messages[1].text = "partial reply, now complete";
  assert.deepEqual(await r.cap.capture(done), { sent: 1, reason: "saved" });
  assert.deepEqual(await r.cap.capture(done), { sent: 0, reason: "unchanged" });
  const last = r.captures()[1].messages[0];
  assert.deepEqual([last.index, last.source, last.text], [2, "api", "partial reply, now complete"]);
});
