// C3 (extension side), C6 pause, C7 don't save, C8 badge only after the host's OK: fake chrome objects, no browser.
import { test } from "node:test";
import assert from "node:assert/strict";
import { ext, fakeChrome, fixture, URLS } from "./helpers.mjs";

const { createCapturer, batches, fit, MAX_BATCH } = ext("capture.js");
const { createBackground, HOST } = ext("background.js");
const { parseChat } = ext("parser.js");

const page = () => parseChat(fixture("chat-saved.html"), URLS.chat);

test("sends the open chat's messages once, then only new or changed ones", async () => {
  const chrome = fakeChrome();
  const cap = createCapturer(chrome);
  assert.deepEqual(await cap.capture(page()), { sent: 4, reason: "saved" });
  const payload = chrome.sent[0].payload;
  assert.deepEqual(Object.keys(payload).sort(), ["chat", "count", "messages", "type", "v"]);
  assert.deepEqual(payload.chat, { id: "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d", kind: "chat", title: "Zebra garden planner" });
  assert.equal(payload.count, 4);
  assert.deepEqual(await cap.capture(page()), { sent: 0, reason: "unchanged" });
  const next = page();
  next.messages[3].text += " Edited.";
  next.messages.push({ index: 4, role: "user", text: "Thanks", time: null });
  assert.deepEqual(await cap.capture(next), { sent: 2, reason: "saved" });
  assert.deepEqual(chrome.sent[1].payload.messages.map((m) => m.index), [3, 4]);
  assert.equal(chrome.sent[1].payload.count, 5);
});

test("paused: zero messages are sent", async () => {
  const chrome = fakeChrome({ paused: true });
  const cap = createCapturer(chrome);
  assert.deepEqual(await cap.capture(page()), { sent: 0, reason: "paused" });
  assert.equal(chrome.sent.length, 0);
  const bg = createBackground(chrome);
  assert.deepEqual(await bg.onCapture({ v: 1, type: "capture", chat: { id: "x" } }, 7), { ok: false, error: "paused" });
  assert.equal(chrome.native.length, 0);
  chrome.store.paused = false;  // after Resume, the chat goes out
  assert.equal((await cap.capture(page())).sent, 4);
});

test("pause pressed while a long chat is going out stops the rest", async () => {
  let chrome;
  chrome = fakeChrome({ reply: () => { chrome.store.paused = true; return { ok: true }; } });
  const cap = createCapturer(chrome);
  const big = page();
  big.messages = Array.from({ length: 4 }, (_, i) => ({ index: i, role: "user", text: "z".repeat(300_000), time: null }));
  const r = await cap.capture(big);
  assert.equal(r.reason, "paused");
  assert.equal(chrome.sent.length, 1);
});

test("don't save: a blocked chat is never sent, and forget goes to the host after blocking", async () => {
  const chrome = fakeChrome({ blocked: ["0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"] });
  assert.deepEqual(await createCapturer(chrome).capture(page()), { sent: 0, reason: "blocked" });
  assert.equal(chrome.sent.length, 0);

  const c2 = fakeChrome({ reply: { ok: false, error: "no-host" } });
  const bg = createBackground(c2);
  await bg.onForget("0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d");
  assert.deepEqual(c2.store.blocked, ["0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"]);
  assert.deepEqual(c2.native[0].payload, { v: 1, type: "forget", chat_id: "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d" });
  assert.deepEqual(c2.store.forgetPending, ["0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d"]);  // retried on next start
  const sentBefore = c2.native.length;
  assert.deepEqual(await bg.onCapture({ v: 1, type: "capture", chat: { id: "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d" } }, 1),
    { ok: false, error: "blocked" });
  assert.equal(c2.native.length, sentBefore);
});

test("not confirmed by the host: not counted as sent, so it goes again next time", async () => {
  let ok = false;
  const chrome = fakeChrome({ reply: () => (ok ? { ok: true } : { ok: false, error: "busy" }) });
  const cap = createCapturer(chrome);
  assert.deepEqual(await cap.capture(page()), { sent: 0, reason: "busy" });
  ok = true;
  assert.deepEqual(await cap.capture(page()), { sent: 4, reason: "saved" });
});

test("a reply still being written is not sent", async () => {
  const chrome = fakeChrome();
  const p = page();
  p.streaming = true;
  assert.deepEqual(await createCapturer(chrome).capture(p), { sent: 0, reason: "streaming" });
  assert.equal(chrome.sent.length, 0);
});

test("toolbar badge only after the host's OK", async () => {
  const good = fakeChrome({ reply: { ok: true, saved: 4 } });
  await createBackground(good).onCapture({ v: 1, type: "capture", chat: { id: "abcdef" } }, 3);
  assert.equal(good.native[0].host, HOST);
  assert.deepEqual(good.badges, [{ tabId: 3, text: "ok" }]);
  const bad = fakeChrome({ reply: { ok: false, error: "busy" } });
  await createBackground(bad).onCapture({ v: 1, type: "capture", chat: { id: "abcdef" } }, 3);
  assert.deepEqual(bad.badges, [{ tabId: 3, text: "!" }]);
  const gone = fakeChrome();
  gone.runtime.sendNativeMessage = async () => { throw new Error("Specified native messaging host not found."); };
  assert.deepEqual(await createBackground(gone).onCapture({ v: 1, type: "capture", chat: { id: "abcdef" } }, 3),
    { ok: false, error: "no-host" });
  assert.deepEqual(gone.badges, [{ tabId: 3, text: "!" }]);
});

test("batches stay under the native messaging cap and long text is cut", () => {
  const msgs = Array.from({ length: 9 }, (_, i) => ({ index: i, role: "user", text: fit("ж".repeat(400_000)), time: null }));
  const chat = { id: "abcdef", kind: "chat", title: "t" };
  const parts = batches(chat, 9, msgs);
  assert.ok(parts.length > 1);
  for (const b of parts) {
    const n = new TextEncoder().encode(JSON.stringify({ v: 1, type: "capture", chat, count: 9, messages: b })).length;
    assert.ok(n <= MAX_BATCH, String(n));
  }
  assert.deepEqual(parts.flat().map((m) => m.index), [0, 1, 2, 3, 4, 5, 6, 7, 8]);
  assert.ok(msgs[0].text.endsWith("[cut by Mozuk capture]"));
});
