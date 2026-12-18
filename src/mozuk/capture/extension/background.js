// SPDX-License-Identifier: AGPL-3.0-or-later
// Background worker: the only part that talks to Mozuk, and only through Chrome native messaging (host
// com.mozuk.capture). It checks Pause and "don't save" again before anything goes out, and sets the toolbar badge only
// after the host's OK.
(function (root) {
  "use strict";
  const HOST = "com.mozuk.capture";

  function createBackground(chrome) {
    async function settings() {
      const s = await chrome.storage.local.get(["paused", "blocked"]);
      return { paused: !!s.paused, blocked: Array.isArray(s.blocked) ? s.blocked : [] };
    }

    async function toHost(payload) {
      try {
        const reply = await chrome.runtime.sendNativeMessage(HOST, payload);
        return reply && typeof reply === "object" ? reply : { ok: false, error: "no-reply" };
      } catch (e) {
        return { ok: false, error: "no-host" };
      }
    }

    async function onCapture(payload, tabId) {
      const st = await settings();
      if (st.paused) return { ok: false, error: "paused" };
      if (payload && payload.chat && st.blocked.includes(payload.chat.id)) return { ok: false, error: "blocked" };
      const reply = await toHost(payload);
      if (tabId !== undefined) {
        const broken = await layoutBroken();
        const good = reply.ok && !broken;
        await chrome.action.setBadgeBackgroundColor({ tabId, color: good ? "#1f7a4d" : "#7a5a1f" });
        await chrome.action.setBadgeText({ tabId, text: good ? "ok" : "!" });
      }
      return reply;
    }

    // The content script's backfill request: fingerprints, index and time of claude.ai's list, never text. Pause and
    // "don't save" are checked here too; the host's reply says which messages it still lacks.
    async function onBackfill(payload) {
      const st = await settings();
      if (st.paused) return { ok: false, error: "paused" };
      if (payload && payload.chat && st.blocked.includes(payload.chat.id)) return { ok: false, error: "blocked" };
      return toHost(payload);
    }

    async function layoutBroken() {
      const s = await chrome.storage.local.get(["layout"]);
      return !!(s.layout && s.layout.state === "broken");
    }

    // The content script's layout report: the state only. The selector and file names are fixed here, not taken
    // from the page, and the host checks them again.
    async function onLayout(state, tabId) {
      if (state !== "ok" && state !== "broken") return { ok: false, error: "state" };
      await chrome.storage.local.set({ layout: { state } });
      const reply = await toHost({ v: 1, type: "layout", state, selector: "assistantText", file: "selectors.js" });
      if (tabId !== undefined) {
        await chrome.action.setBadgeBackgroundColor({ tabId, color: "#9a3b1f" });
        await chrome.action.setBadgeText({ tabId, text: state === "broken" ? "!" : "" });
      }
      return reply;
    }

    // The content script's claude.ai message-list state: one warning when capture falls back to the page alone, one
    // "ok" when it works again. Fixed fields only, nothing taken from the page.
    async function onApiState(state, reason, ms) {
      if (state === "ok") {
        const t = Number.isInteger(ms) && ms >= 0 && ms <= 600000 ? { ms } : {}; // how long the list request took
        return toHost({ v: 1, type: "apistate", state: "ok", ...t });
      }
      if (state !== "fallback" || !["http", "timeout", "shape"].includes(reason)) return { ok: false, error: "state" };
      return toHost({ v: 1, type: "apistate", state: "fallback", reason });
    }

    // "Don't save": blocked first, so the chat is never sent again even if the host is not reachable now.
    async function onForget(chatId) {
      const st = await settings();
      if (!st.blocked.includes(chatId)) await chrome.storage.local.set({ blocked: [...st.blocked, chatId] });
      const reply = await toHost({ v: 1, type: "forget", chat_id: chatId });
      if (!reply.ok) {
        const s = await chrome.storage.local.get(["forgetPending"]);
        const pending = Array.isArray(s.forgetPending) ? s.forgetPending : [];
        if (!pending.includes(chatId)) await chrome.storage.local.set({ forgetPending: [...pending, chatId] });
      }
      return reply;
    }

    // A forget the host missed (not installed yet, busy) is sent again on the next start.
    async function retryForgets() {
      const s = await chrome.storage.local.get(["forgetPending"]);
      const left = [];
      for (const id of Array.isArray(s.forgetPending) ? s.forgetPending : []) {
        const reply = await toHost({ v: 1, type: "forget", chat_id: id });
        if (!reply.ok) left.push(id);
      }
      await chrome.storage.local.set({ forgetPending: left });
    }

    function onMessage(msg, sender, respond) {
      if (!msg || typeof msg !== "object") return false;
      let work = null;
      const tabId = sender && sender.tab ? sender.tab.id : undefined;
      if (msg.mozuk === "capture") work = onCapture(msg.payload, tabId);
      else if (msg.mozuk === "backfill") work = onBackfill(msg.payload);
      else if (msg.mozuk === "layout") work = onLayout(msg.state, tabId);
      else if (msg.mozuk === "apistate") work = onApiState(msg.state, msg.reason, msg.ms);
      else if (msg.mozuk === "forget" && typeof msg.chatId === "string") work = onForget(msg.chatId);
      else if (msg.mozuk === "ping") work = toHost({ v: 1, type: "ping" });
      if (!work) return false;
      work.then(respond, () => respond({ ok: false, error: "internal" }));
      return true; // the answer comes later
    }

    return { onMessage, onCapture, onBackfill, onLayout, onApiState, onForget, retryForgets, toHost };
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = { createBackground, HOST };
  } else {
    const bg = createBackground(chrome);
    chrome.runtime.onMessage.addListener(bg.onMessage);
    chrome.runtime.onStartup.addListener(() => { bg.retryForgets(); });
  }
})(typeof self !== "undefined" ? self : this);
