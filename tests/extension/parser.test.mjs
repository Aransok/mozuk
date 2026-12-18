// C2 and C9: the parser reads the saved, synthetic page snapshots; a selector that stops matching fails with its name.
import { test } from "node:test";
import assert from "node:assert/strict";
import { ext, expected, fixture, URLS } from "./helpers.mjs";

const { parseChat, chatFromUrl, missingSelectors } = ext("parser.js");
const { SELECTORS } = ext("selectors.js");

const SNAPSHOTS = [
  ["chat-saved.html", "chat-saved.expected.json", URLS.chat, "chat"],
  ["code-saved.html", "code-saved.expected.json", URLS.code, "code"],
];

for (const [page, want, url, kind] of SNAPSHOTS) {
  test(`snapshot ${page}: every selector still matches`, () => {
    const missing = missingSelectors(fixture(page), kind);
    assert.deepEqual(missing, [], `claude.ai page layout changed? selector(s) matched nothing in ${page}: ` +
      `${missing.join(", ")}. Fix src/mozuk/capture/extension/selectors.js and save a fresh scrubbed fixture.`);
  });

  test(`snapshot ${page}: the parser gives the expected messages`, () => {
    assert.deepEqual(parseChat(fixture(page), url), expected(want));
  });
}

test("a changed selector makes the snapshot check fail with a clear message", () => {
  const broken = { ...SELECTORS, chat: { ...SELECTORS.chat, turn: '[data-testid="human-turn"]' } };
  const missing = missingSelectors(fixture("chat-saved.html"), "chat", broken);
  assert.deepEqual(missing, ['chat.turn ([data-testid="human-turn"])']);
  assert.equal(parseChat(fixture("chat-saved.html"), URLS.chat, broken).messages.length, 0);
});

test("script text and sidebar links are never read as messages", () => {
  const got = parseChat(fixture("chat-saved.html"), URLS.chat);
  const all = got.messages.map((m) => m.text).join("\n");
  assert.ok(!all.includes("not a message") && !all.includes("Quokka recipes") && !all.includes("Copy"));
  assert.ok(!all.includes("Claude can make mistakes"));
});

test("chat id and kind come from the URL; other pages are not chats", () => {
  assert.deepEqual(chatFromUrl(URLS.chat), { id: "0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d", kind: "chat" });
  assert.deepEqual(chatFromUrl(URLS.code + "?tab=1"), { id: "session_01QuokkaZebra42", kind: "code" });
  for (const u of ["https://claude.ai/new", "https://claude.ai/chats", "https://claude.ai/code/",
    "https://claude.ai.example.com/chat/0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d", "https://claude.ai/project/abc"]) {
    assert.equal(chatFromUrl(u), null, u);
    assert.equal(parseChat(fixture("chat-saved.html"), u), null, u);
  }
});

test("title falls back to the page title without the Claude suffix", () => {
  const doc = fixture("chat-saved.html");
  const noButton = { ...SELECTORS, chat: { ...SELECTORS.chat, title: '[data-testid="no-such-title"]' } };
  assert.equal(parseChat(doc, URLS.chat, noButton).title, "Zebra garden planner");
});
