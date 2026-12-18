// SPDX-License-Identifier: AGPL-3.0-or-later
// Reads the open chat from the page DOM: chat id from the URL, title, and each message's role, text and time (when the
// page shows one). Pure: it gets a document and a URL, touches nothing else, and works the same in Node tests.
(function (root) {
  "use strict";
  const sel = typeof module !== "undefined" && module.exports ? require("./selectors.js") : root.MozukSelectors;
  // Paragraph blocks are set apart by a blank line, line blocks by a line break, the way the page reads.
  const PARA = new Set(["P", "PRE", "UL", "OL", "TABLE", "BLOCKQUOTE", "H1", "H2", "H3", "H4", "H5", "H6", "HR",
    "SECTION", "ARTICLE"]);
  const LINE = new Set(["DIV", "LI", "TR"]);
  const TIME = /^\d{4}-\d{2}-\d{2}[T ][0-9:.+\-Z]{0,40}$/;
  const MAX_TITLE = 300;

  function chatFromUrl(href, urls) {
    urls = urls || sel.URLS;
    for (const kind of ["chat", "code"]) {
      const m = urls[kind].exec(href || "");
      if (m) return { id: m[1], kind };
    }
    return null;
  }

  // "- " or "1. " for a list item, indented two spaces per list it is nested in.
  function listMark(li, depth) {
    const pad = "  ".repeat(Math.max(0, depth - 1));
    const list = li.parentNode;
    if (!list || list.tagName !== "OL") return `${pad}- `;
    const items = list.childNodes.filter ? list.childNodes.filter((x) => x.tagName === "LI")
      : Array.from(list.childNodes).filter((x) => x.tagName === "LI");
    const start = parseInt(list.getAttribute("start") || "1", 10) || 1;
    return `${pad}${start + items.indexOf(li)}. `;
  }

  // Text of an element as Markdown, the way it reads on screen: line breaks at block elements, ``` fences for code
  // blocks (only the <pre>, never the block's header or Copy button), `code`, "- " / "1. " lists, # headings, **bold**.
  function textOf(el, skip, codeGroup) {
    const out = [];
    let pending = 0; // line breaks owed before the next text
    const brk = (n) => { pending = Math.max(pending, n); };
    const put = (t) => {
      if (out.length && !pending && / $/.test(out[out.length - 1])) t = t.replace(/^ +/, ""); // "- " then " text"
      if (!t) return;
      if (out.length && pending) out.push("\n".repeat(pending));
      pending = 0;
      out.push(t);
    };
    const fence = (p) => { brk(2); put("```\n" + p.textContent.replace(/\n+$/, "") + "\n```"); brk(2); };
    (function walk(node, depth) {
      for (const c of node.childNodes) {
        if (c.nodeType === 3) {
          const t = c.nodeValue.replace(/[ \t\r\n]+/g, " ");
          if (t.trim()) put(t);
          else if (t && out.length && !pending) put(" ");
        } else if (c.nodeType === 1) {
          if (skip && c.matches(skip)) continue;
          const tag = c.tagName;
          if (tag === "BR") { brk(1); continue; }
          if (codeGroup && c.matches(codeGroup)) { c.querySelectorAll("pre").forEach(fence); continue; }
          if (tag === "PRE") { fence(c); continue; }
          if (tag === "CODE") { put("`" + c.textContent + "`"); continue; }
          const level = PARA.has(tag) ? 2 : LINE.has(tag) ? 1 : 0;
          brk(level);
          const h = /^H([1-6])$/.exec(tag);
          if (h) put("#".repeat(Number(h[1])) + " ");
          else if (tag === "LI") put(listMark(c, depth));
          const bold = tag === "STRONG" || tag === "B";
          if (bold) put("**");
          walk(c, depth + (tag === "UL" || tag === "OL" ? 1 : 0));
          if (bold) put("**");
          brk(level);
        }
      }
    })(el, 0);
    // tidy spaces and blank lines outside code fences only: code keeps its own
    return out.join("").split(/(```\n[\s\S]*?\n```)/).map((part, i) => (i % 2 ? part : part
      .split("\n").map((l) => l.replace(/[ \t]+$/, "").replace(/^ (?=\S)/, "")).join("\n")
      .replace(/\n{3,}/g, "\n\n"))).join("").trim();
  }

  function titleOf(doc, s) {
    const el = doc.querySelector(s.title);
    let t = el ? textOf(el, null) : "";
    if (!t) t = String(doc.title || "").replace(/\s*[-|–]\s*Claude\s*$/, "").trim();
    return t.replace(/\s+/g, " ").slice(0, MAX_TITLE);
  }

  // {id, kind, title, streaming, messages: [{index, role, text, time}]}, or null when the URL is not a chat.
  function parseChat(doc, href, selectors) {
    const all = selectors || sel.SELECTORS;
    const chat = chatFromUrl(href);
    if (!chat) return null;
    const s = all[chat.kind];
    const found = [];
    for (const turn of doc.querySelectorAll(s.turn)) {
      const role = turn.matches(s.user) ? "user" : "assistant";
      // an assistant turn holds buttons and status lines too: only its reply text counts
      const parts = role === "assistant" && !turn.matches(s.assistantText)
        ? Array.from(turn.querySelectorAll(s.assistantText)) : [turn];
      const text = parts.map((p) => textOf(p, all.skip, all.codeGroup)).filter(Boolean).join("\n\n");
      if (text) found.push({ turn, role, text, time: timeOf(turn, s), box: boxOf(turn, s) });
    }
    // The page's own place in the whole chat when every message shows one (a long chat is rendered only in part);
    // else the order on the page.
    const pos = (f) => (f.box ? parseInt(f.box.getAttribute(s.position), 10) : NaN);
    const total = found.length && found[0].box ? parseInt(found[0].box.getAttribute(s.count), 10) : NaN;
    const placed = found.length > 0 && found.every((f) => pos(f) >= 1 && pos(f) <= total);
    const messages = found.map((f, i) => ({
      index: placed ? pos(f) - 1 : i, role: f.role, text: f.text, time: f.time,
      id: f.box && s.messageId ? f.box.getAttribute(s.messageId) : null,
    }));
    return { id: chat.id, kind: chat.kind, title: titleOf(doc, s), streaming: !!doc.querySelector(s.streaming), messages,
      count: placed ? total : messages.length };
  }

  // The message box around a turn (the turn itself or an ancestor), or null when the layout has none.
  function boxOf(turn, s) {
    if (!s.message) return null;
    for (let el = turn; el && el.matches; el = el.parentNode) if (el.matches(s.message)) return el;
    return null;
  }

  // The time element inside the turn, or next to it in the turn's own wrapper (up to two levels up).
  function timeOf(turn, s) {
    let t = turn.querySelector(s.time);
    for (let up = turn.parentNode, i = 0; !t && up && up.querySelectorAll && i < 2; up = up.parentNode, i++) {
      if (up.querySelectorAll(s.turn).length > 1) break;
      t = up.querySelector(s.time);
    }
    const v = t && t.getAttribute("datetime");
    return v && TIME.test(v) ? v : null;
  }

  // Names of selectors that match nothing on a page that should have them: the first sign of a layout change.
  function missingSelectors(doc, kind, selectors) {
    const s = (selectors || sel.SELECTORS)[kind];
    const missing = [];
    for (const name of ["turn", "user", "assistantText", "title"]) {
      if (!doc.querySelector(s[name])) missing.push(`${kind}.${name} (${s[name]})`);
    }
    return missing;
  }

  // Assistant turns on the page, and how many of them have reply text under the selector. Turns with no reply text
  // while turns exist means the claude.ai layout changed.
  function layoutOf(doc, href, selectors) {
    const all = selectors || sel.SELECTORS;
    const chat = chatFromUrl(href);
    if (!chat) return null;
    const s = all[chat.kind];
    let assistantTurns = 0;
    let replyTurns = 0;
    for (const turn of doc.querySelectorAll(s.turn)) {
      if (turn.matches(s.user)) continue;
      assistantTurns++;
      if (turn.matches(s.assistantText) || turn.querySelector(s.assistantText)) replyTurns++;
    }
    return { assistantTurns, replyTurns };
  }

  const api = { parseChat, chatFromUrl, textOf, missingSelectors, layoutOf };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.MozukParser = api;
})(typeof self !== "undefined" ? self : this);
