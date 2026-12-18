// Hard limits: the only request is capture.js reading the open chat's message list from claude.ai (same origin, see
// api.test.mjs); no other network request anywhere, and nothing reads credentials, cookies or page storage.
import { test } from "node:test";
import assert from "node:assert/strict";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative } from "node:path";
import { EXT } from "./helpers.mjs";

function files(dir) {
  return readdirSync(dir).flatMap((n) => {
    const p = join(dir, n);
    return statSync(p).isDirectory() ? files(p) : [p];
  });
}

const SOURCE = files(EXT).filter((p) => /\.(js|mjs|html|json)$/.test(p));
const FETCH = /\bfetch\s*\(/;
const NETWORK = [/XMLHttpRequest/, /WebSocket/, /EventSource/, /navigator\.sendBeacon/, /new\s+Image\s*\(/,
  /importScripts\s*\(\s*["']https?:/, /<script[^>]+src=["']https?:/i, /\bimport\s*\(/];
const SECRETS = [/document\.cookie/, /localStorage/, /sessionStorage/, /chrome\.cookies/, /indexedDB/, /"cookies"/,
  /chrome\.identity/, /webRequest/, /Authorization/i];

function hits(patterns, files = SOURCE) {
  const bad = [];
  for (const p of files) {
    readFileSync(p, "utf8").split("\n").forEach((line, i) => {
      for (const rx of patterns) if (rx.test(line)) bad.push(`${relative(EXT, p)}:${i + 1} ${rx}`);
    });
  }
  return bad;
}

test("the extension source has files to check", () => {
  assert.ok(SOURCE.length >= 8, SOURCE.join(", "));
});

test("no XMLHttpRequest, WebSocket, import() or other request in the extension", () => {
  assert.deepEqual(hits(NETWORK), []);
});

test("fetch only in capture.js, and only once (pageFetch)", () => {
  assert.deepEqual(hits([FETCH], SOURCE.filter((p) => relative(EXT, p) !== "capture.js")), []);
  assert.equal(hits([FETCH], SOURCE.filter((p) => relative(EXT, p) === "capture.js")).length, 1);
});

test("no cookies, page storage, tokens or identity read by the extension", () => {
  assert.deepEqual(hits(SECRETS), []);
});

test("the greps catch what they guard against", () => {
  const sample = ['fetch("https://claude.ai/api/x")', "new XMLHttpRequest()", "new WebSocket(u)",
    "document.cookie", "window.localStorage.getItem(k)", "sessionStorage.x", "chrome.cookies.getAll({})"];
  for (const s of [...sample, 'import("https://x.example/a.js")']) assert.ok([FETCH, ...NETWORK, ...SECRETS].some((rx) => rx.test(s)), s);
  assert.ok(!SECRETS.some((rx) => rx.test("chrome.storage.local.get(k)")));
});
