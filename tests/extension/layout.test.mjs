// Layout check: a claude.ai page whose reply selector matches nothing reports "broken"; a page with reply text reports
// "ok". Only the state goes to the background, never chat text. Fixtures are synthetic.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { ext, fakeChrome, fixture, URLS, HERE } from "./helpers.mjs";
import { parseHTML } from "./minidom.mjs";

const { parseChat, layoutOf } = ext("parser.js");
const { createCapturer } = ext("capture.js");

// The same page as the fixture, with the reply attribute renamed: the reply selector then matches nothing.
function brokenDoc() {
  const html = readFileSync(join(HERE, "fixtures", "chat-reply-words.html"), "utf8");
  const broken = html.replace('data-reply-words="true"', 'data-reply-moved="true"');
  assert.notEqual(broken, html, "fixture must contain data-reply-words=\"true\"");
  return parseHTML(broken);
}

test("layoutOf counts assistant turns and the ones with reply text", () => {
  assert.deepEqual(layoutOf(fixture("chat-reply-words.html"), URLS.chat), { assistantTurns: 1, replyTurns: 1 });
  assert.deepEqual(layoutOf(brokenDoc(), URLS.chat), { assistantTurns: 1, replyTurns: 0 });
  assert.equal(layoutOf(fixture("chat-reply-words.html"), "https://example.com/"), null);
});

test("a page with reply text reports layout ok, once, with the state only", async () => {
  const chrome = fakeChrome();
  const cap = createCapturer(chrome);
  const doc = fixture("chat-reply-words.html");
  await cap.capture(parseChat(doc, URLS.chat), layoutOf(doc, URLS.chat));
  await cap.capture(parseChat(doc, URLS.chat), layoutOf(doc, URLS.chat));
  const layouts = chrome.sent.filter((m) => m.mozuk === "layout");
  assert.deepEqual(layouts, [{ mozuk: "layout", state: "ok" }]);
  assert.equal(cap.layoutState(), "ok");
});

test("a page whose reply selector matches nothing reports layout broken, and nothing else changes", async () => {
  const chrome = fakeChrome();
  const cap = createCapturer(chrome);
  const doc = brokenDoc();
  await cap.capture(parseChat(doc, URLS.chat), layoutOf(doc, URLS.chat));
  assert.deepEqual(chrome.sent.filter((m) => m.mozuk === "layout"), [{ mozuk: "layout", state: "broken" }]);
  assert.equal(cap.layoutState(), "broken");
});

test("a streaming reply sends no layout report yet", async () => {
  const html = readFileSync(join(HERE, "fixtures", "chat-reply-words.html"), "utf8");
  const doc = parseHTML(html.replace('data-reply-words="true"', 'data-reply-moved="true"').replace('data-is-streaming="false"', 'data-is-streaming="true"'));
  const chrome = fakeChrome();
  const cap = createCapturer(chrome);
  await cap.capture(parseChat(doc, URLS.chat), layoutOf(doc, URLS.chat));
  assert.deepEqual(chrome.sent, []);
  assert.equal(cap.layoutState(), null);
});

test("a chat with no assistant turn sends no layout report", async () => {
  const chrome = fakeChrome();
  const cap = createCapturer(chrome);
  const doc = parseHTML("<html><body></body></html>");
  await cap.capture(parseChat(doc, URLS.chat), layoutOf(doc, URLS.chat));
  assert.equal(chrome.sent.filter((m) => m.mozuk === "layout").length, 0);
});

test("background stores the state and sends the fixed selector names to the host", async () => {
  const { createBackground } = ext("background.js");
  const chrome = fakeChrome();
  const bg = createBackground(chrome);
  await bg.onLayout("broken", 7);
  assert.equal(chrome.store.layout.state, "broken");
  assert.deepEqual(chrome.native.at(-1).payload,
    { v: 1, type: "layout", state: "broken", selector: "assistantText", file: "selectors.js" });
  assert.deepEqual(await bg.onLayout("maybe", 7), { ok: false, error: "state" });
});
