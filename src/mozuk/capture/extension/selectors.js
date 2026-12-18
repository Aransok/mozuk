// SPDX-License-Identifier: AGPL-3.0-or-later
// Every claude.ai page selector the extension uses lives in this one file. When claude.ai changes its layout, the
// snapshot tests (tests/extension/parser.test.mjs) fail with the name of the selector that stopped matching:
// fix it here, save a fresh scrubbed page as a fixture, and run the tests again.
// Checked against: synthetic fixtures only. Verify on the live site before trusting them (see the spec, C9).
(function (root) {
  "use strict";
  const SELECTORS = {
    // claude.ai/chat/<uuid>
    chat: {
      turn: '[data-testid="user-message"], [data-is-streaming]', // every message, in page order
      user: '[data-testid="user-message"]', // a turn that matches this is the user's, any other is Claude's
      // the reply text inside an assistant turn (skips headings and buttons); the class is the pre-Dec 2026 layout
      assistantText: '[data-reply-words="true"], .font-claude-response',
      streaming: '[data-is-streaming="true"]', // a reply still being written: wait
      title: '[data-testid="chat-title-button"]',
      time: "time[datetime]", // only when the page shows one
      // the box around one message: a stable message id, and its place in the whole chat (the page renders only part
      // of a long chat, so the place on screen is not the place in the chat)
      message: "article[data-of]",
      messageId: "data-of",
      position: "data-message-position", // 1-based
      count: "data-message-count",
    },
    // claude.ai/code/<session id>
    code: {
      turn: '[data-testid="user-message"], [data-testid="assistant-message"]',
      user: '[data-testid="user-message"]',
      assistantText: '[data-testid="assistant-message"]',
      streaming: '[data-is-streaming="true"]',
      title: '[data-testid="session-title"]',
      time: "time[datetime]",
    },
    skip: "button, svg, script, style, noscript, [aria-hidden=\"true\"], [role=\"tooltip\"]", // never part of the message text
    // a code block with its header (language, "Copy" / "Copied"): only the <pre> inside is message text
    codeGroup: '[role="group"][aria-label="Code"]',
  };
  const URLS = {
    chat: /^https:\/\/claude\.ai\/chat\/([0-9a-fA-F-]{36})(?:[/?#]|$)/,
    code: /^https:\/\/claude\.ai\/code\/([A-Za-z0-9_-]{6,100})(?:[/?#]|$)/,
  };
  const api = { SELECTORS, URLS };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.MozukSelectors = api;
})(typeof self !== "undefined" ? self : this);
