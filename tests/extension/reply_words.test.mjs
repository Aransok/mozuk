// claude.ai's Dec 2026 layout: the reply text sits under [data-reply-words]; the fixture is synthetic.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { ext, fakeChrome, fixture, URLS } from "./helpers.mjs";
import { parseHTML } from "./minidom.mjs";

const { parseChat } = ext("parser.js");
const { createCapturer } = ext("capture.js");

test("user and finished assistant message are both read, without headings or buttons", () => {
  const p = parseChat(fixture("chat-reply-words.html"), URLS.chat);
  assert.equal(p.streaming, false);
  assert.deepEqual(p.messages.map((m) => [m.role, m.text]),
    [["user", "How long do I steep green tea?"], ["assistant", "About two minutes."]]);
});

test("a reply still streaming in this layout is not sent", async () => {
  const html = readFileSync(new URL("./fixtures/chat-reply-words.html", import.meta.url), "utf8");
  const doc = parseHTML(html.replace('data-is-streaming="false"', 'data-is-streaming="true"'));
  const p = parseChat(doc, URLS.chat);
  assert.equal(p.streaming, true);
  assert.deepEqual(await createCapturer(fakeChrome()).capture(p), { sent: 0, reason: "streaming" });
});
