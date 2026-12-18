// Backfill: after the message list loads, the host gets fingerprints (no text) to match against the archive; text goes
// out only for messages the host says it lacks. Fake fetch and fake chrome, no browser.
import { test } from "node:test";
import assert from "node:assert/strict";
import { ext, fakeChrome } from "./helpers.mjs";

const { createCapturer } = ext("capture.js");

const CHAT = "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d";
const ORG = "11111111-1111-4111-8111-111111111111";
const ORGS_URL = "https://claude.ai/api/organizations";
const uid = (n) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;
const at = (n) => `2026-12-17T10:${String(n).padStart(2, "0")}:00Z`;
const msg = (n, parent, text, extra = {}) => ({ uuid: uid(n), sender: n % 2 ? "human" : "assistant", index: n, created_at: at(n),
  parent_message_uuid: parent === null ? null : uid(parent), text: "", content: text === null ? [{ type: "tool_use" }] : [{ type: "text", text }], ...extra });
// 1 <- 2 <- 3 <- 4 <- 5 is the current branch; 9 hangs off 2 (an edited-away branch); 3 has only a tool call
const body = () => ({ uuid: CHAT, current_leaf_message_uuid: uid(5), chat_messages: [
  msg(1, null, "first question"), msg(2, 1, "first answer"), msg(3, 2, null), msg(4, 3, "**second** answer"),
  msg(5, 4, "the last one"), msg(9, 2, "an answer that was edited away") ] });
const page = (ids) => ({ id: CHAT, kind: "chat", title: "t", streaming: false, count: ids.length,
  messages: ids.map((n, i) => ({ index: i, role: n % 2 ? "user" : "assistant", text: `page ${n}`, time: null, id: uid(n) })) });

function rig({ need = [], paused = false } = {}) {
  const chrome = fakeChrome({ paused, reply: (m) => (m.mozuk === "backfill" ? { ok: true, need } : { ok: true, saved: 1 }) });
  const calls = [];
  const fetch = async (url, init) => {
    calls.push({ url, init });
    return { status: 200, json: async () => (url === ORGS_URL ? [{ uuid: ORG }] : body()) };
  };
  const cap = createCapturer(chrome, { fetch, timers: { setTimeout: () => 0, clearTimeout: () => {} }, now: () => 0 });
  const backfills = () => chrome.sent.filter((m) => m.mozuk === "backfill").map((m) => m.payload);
  const captures = () => chrome.sent.filter((m) => m.mozuk === "capture").map((m) => m.payload);
  return { chrome, calls, cap, backfills, captures };
}

test("the host gets fingerprints only: no text, no page-visible message, no edited branch, no tool-only turn", async () => {
  const r = rig();
  await r.cap.capture(page([5]));
  const [b] = r.backfills();
  assert.equal(b.type, "backfill");
  assert.deepEqual(b.entries.map((e) => e.id), [uid(1), uid(2), uid(4)]); // 5 is on the page, 3 has no text, 9 is off-branch
  for (const e of b.entries) {
    assert.deepEqual(Object.keys(e).sort(), ["fp", "head", "id", "index", "sender", "size", "time"]);
    assert.match(e.fp, /^[0-9a-f]{16}$/);
    assert.match(e.head, /^[0-9a-f]{16}$/);
  }
  const out = JSON.stringify(b);
  for (const s of ["first question", "first answer", "second", "edited away"]) assert.ok(!out.includes(s), s);
  assert.deepEqual(b.entries.map((e) => [e.sender, e.index, e.time]), [["human", 1, at(1)], ["assistant", 2, at(2)], ["assistant", 4, at(4)]]);
});

test("the size is that of the text without Markdown marks, like the store's plain()", async () => {
  const r = rig();
  await r.cap.capture(page([5]));
  const four = r.backfills()[0].entries.find((e) => e.id === uid(4)); // "**second** answer"
  assert.equal(four.size, "second answer".length);
});

test("text goes out only for the messages the host lacks, as api-sourced captures", async () => {
  const r = rig({ need: [uid(2), uid(9), "not-an-id-we-sent"] }); // 9 is off-branch and the last one is unknown: both ignored
  await r.cap.capture(page([5]));
  const sent = r.captures().flatMap((p) => p.messages).filter((m) => m.id !== uid(5));
  assert.deepEqual(sent.map((m) => [m.id, m.text, m.source, m.index, m.time, m.role]),
    [[uid(2), "first answer", "api", 2, at(2), "assistant"]]);
});

test("nothing is sent for the known messages when the host lacks none", async () => {
  const r = rig({ need: [] });
  await r.cap.capture(page([5]));
  const texts = r.captures().flatMap((p) => p.messages).map((m) => m.text);
  assert.deepEqual(texts, ["page 5"]);
});

test("backfill runs once per chat and page session", async () => {
  const r = rig();
  await r.cap.capture(page([5]));
  await r.cap.capture(page([4, 5]));
  assert.equal(r.backfills().length, 1);
});

test("paused or blocked: no backfill", async () => {
  const r = rig({ paused: true });
  await r.cap.capture(page([5]));
  assert.equal(r.backfills().length, 0);
});

test("a host that cannot answer breaks nothing", async () => {
  const chrome = fakeChrome({ reply: (m) => (m.mozuk === "backfill" ? { ok: false, error: "no-host" } : { ok: true, saved: 1 }) });
  const fetch = async (url) => ({ status: 200, json: async () => (url === ORGS_URL ? [{ uuid: ORG }] : body()) });
  const cap = createCapturer(chrome, { fetch, timers: { setTimeout: () => 0, clearTimeout: () => {} }, now: () => 0 });
  assert.deepEqual(await cap.capture(page([5])), { sent: 1, reason: "saved" });
});

test("backfill makes no request of its own: only the two fixed URLs", async () => {
  const r = rig({ need: [uid(1)] });
  await r.cap.capture(page([5]));
  assert.equal(r.calls.length, 2);
  for (const { url, init } of r.calls) {
    assert.equal(new URL(url).origin, "https://claude.ai");
    assert.equal(init.credentials, "same-origin");
    assert.equal(init.method, "GET");
  }
});

test("an attachment-only message goes out as a placeholder with names only, never file content", async () => {
  const chrome = fakeChrome({ reply: (m) => (m.mozuk === "backfill" ? { ok: true, need: [uid(2)] } : { ok: true, saved: 1 }) });
  const list = body();
  list.chat_messages[1] = msg(2, 1, null, { files: [{ file_name: "plan.pdf", file_kind: "document", preview_url: "/x" }],
    attachments: [{ file_name: "notes.txt", file_type: "text/plain", extracted_content: "SECRET BODY OF THE FILE" }] });
  const fetch = async (url) => ({ status: 200, json: async () => (url === ORGS_URL ? [{ uuid: ORG }] : list) });
  const cap = createCapturer(chrome, { fetch, timers: { setTimeout: () => 0, clearTimeout: () => {} }, now: () => 0 });
  await cap.capture(page([5]));
  const [b] = chrome.sent.filter((m) => m.mozuk === "backfill").map((m) => m.payload);
  assert.ok(b.entries.some((e) => e.id === uid(2))); // placeholder counted; message 3 (a tool call, no files) still is not
  assert.ok(!b.entries.some((e) => e.id === uid(3)));
  const sent = chrome.sent.filter((m) => m.mozuk === "capture").flatMap((m) => m.payload.messages).find((m) => m.id === uid(2));
  assert.equal(sent.text, "[attachment: plan.pdf (document), notes.txt (text/plain)]");
  assert.equal(sent.time, at(2));
  assert.ok(!JSON.stringify(chrome.sent).includes("SECRET BODY"));
});
