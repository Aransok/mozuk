// SPDX-License-Identifier: AGPL-3.0-or-later
// Popup: host status, Pause / Resume, and "Don't save this chat" for the chat in the active tab.
(async function () {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  const chat = tab && tab.url ? self.MozukParser.chatFromUrl(tab.url) : null;
  const s = await chrome.storage.local.get(["paused", "blocked", "layout"]);
  let paused = !!s.paused;
  const blocked = Array.isArray(s.blocked) ? s.blocked : [];

  function show() {
    $("pause").textContent = paused ? "Resume saving" : "Pause";
    $("note").textContent = paused ? "Paused: nothing is sent to Mozuk." : "";
  }

  if (!chat) {
    $("chat").textContent = "Open a claude.ai chat to save it.";
  } else if (blocked.includes(chat.id)) {
    $("chat").textContent = "This chat is never saved.";
  } else {
    $("chat").textContent = "This chat is saved as you read it.";
    $("forget").disabled = false;
  }
  show();

  if (s.layout && s.layout.state === "broken") {
    $("layout").textContent = "claude.ai changed its layout: replies are not being saved. Run mozuk doctor for the fix.";
    $("layout").hidden = false;
  }

  chrome.runtime.sendMessage({ mozuk: "ping" }).then((r) => {
    $("host").textContent = r && r.ok ? "Mozuk host: OK" : "Mozuk host not found: run `mozuk capture install`.";
    $("host").className = r && r.ok ? "ok" : "bad";
  });

  $("pause").addEventListener("click", async () => {
    paused = !paused;
    await chrome.storage.local.set({ paused });
    if (!paused && tab) chrome.tabs.sendMessage(tab.id, { mozuk: "resume" }).catch(() => {});
    show();
  });

  $("forget").addEventListener("click", async () => {
    $("forget").disabled = true;
    const r = await chrome.runtime.sendMessage({ mozuk: "forget", chatId: chat.id });
    if (tab) chrome.tabs.sendMessage(tab.id, { mozuk: "forgotten", chatId: chat.id }).catch(() => {});
    $("chat").textContent = r && r.ok
      ? "Removed from Mozuk. This chat is never saved."
      : "Blocked here; Mozuk removes it when the host is reachable.";
  });
})();
