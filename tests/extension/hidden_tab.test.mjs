// Hidden tabs: Chrome may hold timers back, so a reply that finishes while the tab is hidden, and a tab that closes
// after that, must still be saved without any timer firing. Fixture text is synthetic.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { ext, fakeChrome, URLS, HERE } from "./helpers.mjs";
import { parseHTML } from "./minidom.mjs";

const { parseChat, layoutOf } = ext("parser.js");
const { createCapturer, createScheduler } = ext("capture.js");

const HTML = readFileSync(join(HERE, "fixtures", "chat-reply-words.html"), "utf8");
const STREAMING = parseHTML(HTML.replace('data-is-streaming="false"', 'data-is-streaming="true"'));
const DONE = parseHTML(HTML);

// A tab whose timers never fire (the worst case of Chrome's throttling), with the page swapped by the test.
function hiddenTab() {
  const chrome = fakeChrome();
  const capturer = createCapturer(chrome);
  const page = { doc: STREAMING, hidden: true };
  const timers = { pending: 0, setTimeout() { this.pending++; return this.pending; }, clearTimeout() {} };
  const sched = createScheduler({
    pass: () => capturer.capture(parseChat(page.doc, URLS.chat), layoutOf(page.doc, URLS.chat)),
    isHidden: () => page.hidden,
    isStreaming: () => parseChat(page.doc, URLS.chat).streaming,
    timers,
  });
  const replies = () => chrome.sent.filter((m) => m.mozuk === "capture")
    .flatMap((m) => m.payload.messages).filter((m) => m.role === "assistant");
  return { chrome, page, sched, timers, replies };
}

test("reply finishes while hidden, then the tab closes: the reply is saved once, no timer needed", async () => {
  const tab = hiddenTab();
  await tab.sched.onMutation(); // still streaming: nothing goes out
  assert.equal(tab.replies().length, 0);
  tab.page.doc = DONE;
  await tab.sched.onMutation(); // the mutation that ends the reply
  await tab.sched.flush(); // pagehide
  assert.deepEqual(tab.replies().map((m) => m.text), ["About two minutes."]);
  assert.equal(tab.timers.pending, 0);
});

test("the end of the reply is missed while hidden: closing the tab still saves it", async () => {
  const tab = hiddenTab();
  await tab.sched.onMutation();
  tab.page.doc = DONE; // no mutation seen for the change
  await tab.sched.flush(); // visibilitychange (hidden) or pagehide
  assert.deepEqual(tab.replies().map((m) => m.text), ["About two minutes."]);
});

test("a visible tab waits for the page to settle instead of running at once", async () => {
  const tab = hiddenTab();
  tab.page.hidden = false;
  tab.page.doc = DONE;
  await tab.sched.onMutation();
  assert.equal(tab.timers.pending, 1);
  assert.equal(tab.replies().length, 0);
});
