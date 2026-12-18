// C1: an MV3 extension whose content script runs only on claude.ai chat and claude.ai/code session pages.
import { test } from "node:test";
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { EXT } from "./helpers.mjs";

const manifest = JSON.parse(readFileSync(join(EXT, "manifest.json"), "utf8"));

// Chrome's match-pattern rules for the https scheme, enough to check where the content script can run.
function matches(pattern, url) {
  const m = /^(https):\/\/([^/]+)(\/.*)$/.exec(pattern);
  const u = new URL(url);
  if (u.protocol !== "https:" || u.host !== m[2]) return false;
  const rx = new RegExp("^" + m[3].split("*").map((p) => p.replace(/[.+?^${}()|[\]\\]/g, "\\$&")).join(".*") + "$");
  return rx.test(u.pathname + u.search);
}

test("manifest v3 with only the permissions it needs", () => {
  assert.equal(manifest.manifest_version, 3);
  assert.deepEqual([...manifest.permissions].sort(), ["activeTab", "nativeMessaging", "storage"]);
  assert.equal(manifest.host_permissions, undefined,
    "no host permissions: the only request is the open chat's message list, same origin from the claude.ai page");
  assert.equal(manifest.optional_permissions, undefined);
  assert.equal(manifest.externally_connectable, undefined);
  assert.equal(manifest.web_accessible_resources, undefined);
});

test("content script runs only on claude.ai chat and code session pages", () => {
  assert.equal(manifest.content_scripts.length, 1);
  const cs = manifest.content_scripts[0];
  assert.deepEqual(cs.matches, ["https://claude.ai/chat/*", "https://claude.ai/code/*"]);
  assert.equal(cs.all_frames, undefined);
  const on = (u) => cs.matches.some((p) => matches(p, u));
  for (const u of ["https://claude.ai/chat/0a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d", "https://claude.ai/code/session_01Abc"]) {
    assert.ok(on(u), u);
  }
  for (const u of ["https://claude.ai/", "https://claude.ai/new", "https://claude.ai/settings/account",
    "https://claude.ai/projects", "https://evil.example/chat/x", "http://claude.ai/chat/x",
    "https://www.claude.ai/chat/x", "https://chatgpt.com/c/x"]) {
    assert.ok(!on(u), u);
  }
});

test("every file the manifest names exists", () => {
  const files = [manifest.background.service_worker, manifest.action.default_popup, ...manifest.content_scripts[0].js];
  for (const f of files) assert.ok(existsSync(join(EXT, f)), f);
});

test("the fixed key gives the extension id the host manifest allows", () => {
  const der = Buffer.from(manifest.key, "base64");
  const hex = createHash("sha256").update(der).digest("hex").slice(0, 32);
  const id = [...hex].map((c) => String.fromCharCode(97 + parseInt(c, 16))).join("");
  const install = readFileSync(join(EXT, "..", "install.py"), "utf8");
  assert.ok(install.includes(`EXTENSION_ID = "${id}"`), `install.py must name ${id}`);
});
