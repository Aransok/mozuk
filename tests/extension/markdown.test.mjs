// Saved text keeps the reply's structure as Markdown (code fences above all: they are the prompts pasted on) and never
// the page's own labels ("Copied", "Copy", "Retry", "Show more"). Ids and places come from the page, so a long chat
// rendered in part keeps each message's place. The fixture is synthetic.
import { test } from "node:test";
import assert from "node:assert/strict";
import { ext, fakeChrome, fixture, URLS } from "./helpers.mjs";

const { parseChat } = ext("parser.js");
const { createCapturer } = ext("capture.js");

const p = parseChat(fixture("chat-markdown.html"), URLS.chat);
const reply = p.messages.find((m) => m.role === "assistant").text;

test("code block becomes a ``` fence with its own spacing, and no Copy / Copied label", () => {
  assert.ok(reply.includes("```\nstep one\n  indented step two\n\nafter a blank line\n```"), reply);
  assert.doesNotMatch(reply, /Copied|Copy\b/);
});

test("headings, bold, inline code and lists are Markdown", () => {
  assert.match(reply, /^## Steps$/m);
  assert.ok(reply.includes("Do this **first**, then run `plant --all`."), reply);
  assert.match(reply, /^1\. Dig the bed$/m);
  assert.match(reply, /^2\. Sow the seeds$/m);
  assert.match(reply, /^ {2}- tomatoes$/m);
});

test("page labels are never message text", () => {
  for (const m of p.messages) assert.doesNotMatch(m.text, /Show more|Retry|Edit|Claude said/);
});

test("each message carries the page's id and its place in the whole chat", () => {
  assert.deepEqual(p.messages.map((m) => [m.index, m.role, m.id]), [
    [4, "user", "11111111-2222-4333-8444-555555555555"],
    [5, "assistant", "66666666-7777-4888-9999-000000000000"],
  ]);
  assert.equal(p.count, 6);
});

test("what goes to the host has the id and the chat's full count", async () => {
  const chrome = fakeChrome();
  await createCapturer(chrome).capture(p);
  const out = chrome.sent.find((m) => m.mozuk === "capture").payload;
  assert.equal(out.count, 6);
  assert.deepEqual(out.messages.map((m) => [m.index, m.id]),
    [[4, "11111111-2222-4333-8444-555555555555"], [5, "66666666-7777-4888-9999-000000000000"]]);
});
