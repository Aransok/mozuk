// SPDX-License-Identifier: AGPL-3.0-or-later
// Glue on claude.ai chat pages: when the page changes, parse the open chat and hand new or changed messages to the
// background worker, which passes them to the Mozuk host. It reads this page's DOM and, for true order and times,
// the open chat's message list from claude.ai (capture.js, same origin, the page's own login). No cookies, no page
// storage. The "saved" badge shows only after the host confirmed the write.
(function () {
  "use strict";
  const { parseChat, layoutOf } = self.MozukParser;
  const capturer = self.MozukCapture.createCapturer(chrome, { fetch: self.MozukCapture.pageFetch });
  const RETRY_MS = 30000; // try again after "busy" or a missing host
  const STREAMING = self.MozukSelectors.SELECTORS.chat.streaming;

  function badge(text, ok) {
    let el = document.getElementById("mozuk-capture-badge");
    if (!el) {
      el = document.createElement("div");
      el.id = "mozuk-capture-badge";
      el.setAttribute("aria-live", "polite");
      el.style.cssText = "position:fixed;right:12px;bottom:12px;z-index:2147483647;padding:4px 10px;border-radius:12px;" +
        "font:12px/1.4 system-ui,sans-serif;color:#fff;pointer-events:none;transition:opacity .4s;opacity:.92";
      document.documentElement.appendChild(el);
    }
    el.textContent = text;
    el.style.background = ok ? "#1f7a4d" : "#7a5a1f";
    el.style.opacity = ".92";
    clearTimeout(el._fade);
    el._fade = setTimeout(() => { el.style.opacity = "0"; }, ok ? 2500 : 6000);
  }

  async function pass() {
    const parsed = parseChat(document, location.href);
    const r = await capturer.capture(parsed, layoutOf(document, location.href));
    if (capturer.layoutState() === "broken") badge("Mozuk: claude.ai changed its layout, replies are not saved. See the Mozuk popup", false);
    else if (r.reason === "saved") badge(`Saved to Mozuk (${r.sent})`, true);
    else if (r.reason === "busy" || r.reason === "no-host" || r.reason === "internal") badge("Mozuk: not saved yet, will retry", false);
  }

  const sched = self.MozukCapture.createScheduler({
    pass, isHidden: () => document.hidden, isStreaming: () => !!document.querySelector(STREAMING),
  });

  // attributes: the end of a reply can be only data-is-streaming turning "false"
  new MutationObserver(sched.onMutation).observe(document.documentElement,
    { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ["data-is-streaming"] });
  // alt-tab or a closed tab: send what is pending now, not after a timer Chrome may hold back
  document.addEventListener("visibilitychange", () => { if (document.hidden) sched.flush(); });
  window.addEventListener("pagehide", () => { sched.flush(); });
  setInterval(sched.schedule, RETRY_MS);
  chrome.runtime.onMessage.addListener((msg) => {
    if (msg && msg.mozuk === "forgotten" && typeof msg.chatId === "string") capturer.forget(msg.chatId);
    if (msg && msg.mozuk === "resume") sched.schedule();
  });
  sched.schedule();
})();
