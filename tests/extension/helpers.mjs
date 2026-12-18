import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { parseHTML } from "./minidom.mjs";

export const HERE = dirname(fileURLToPath(import.meta.url));
export const EXT = join(HERE, "..", "..", "src", "mozuk", "capture", "extension");
export const require = createRequire(import.meta.url);
export const ext = (name) => require(join(EXT, name));
export const URLS = {
  chat: "https://claude.ai/chat/0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d",
  code: "https://claude.ai/code/session_01QuokkaZebra42",
};
export const fixture = (name) => parseHTML(readFileSync(join(HERE, "fixtures", name), "utf8"));
export const expected = (name) => JSON.parse(readFileSync(join(HERE, "fixtures", name), "utf8"));

// A fake chrome object: storage.local and runtime.sendMessage / sendNativeMessage, recording what went out.
export function fakeChrome({ paused = false, blocked = [], reply = { ok: true, saved: 1 } } = {}) {
  const store = { paused, blocked };
  const sent = [];
  const native = [];
  const badges = [];
  return {
    sent, native, badges, store,
    storage: { local: {
      async get(keys) { const o = {}; for (const k of keys) if (k in store) o[k] = store[k]; return o; },
      async set(o) { Object.assign(store, o); },
    } },
    runtime: {
      async sendMessage(msg) { sent.push(msg); return typeof reply === "function" ? reply(msg) : reply; },
      async sendNativeMessage(host, payload) { native.push({ host, payload }); return typeof reply === "function" ? reply(payload) : reply; },
    },
    action: {
      async setBadgeText(o) { badges.push(o); },
      async setBadgeBackgroundColor() {},
    },
  };
}
