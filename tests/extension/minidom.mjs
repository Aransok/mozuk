// A tiny HTML DOM for the extension tests (Node has none and the tests add no npm packages). It covers what the
// parser uses: childNodes, nodeType, tagName, nodeValue, getAttribute, matches, querySelector(All) and document.title.
// Selectors: tag, #id, .class, [attr], [attr="v"], descendant combinator, comma lists. Anything else throws, so a
// selector the tests cannot check is noticed.
const VOID = new Set(["area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"]);
const RAW = new Set(["script", "style"]);
const ENT = { amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " ", "#39": "'" };

const decode = (s) => s.replace(/&(#x[0-9a-f]+|#\d+|[a-z]+\d*);/gi, (m, e) => {
  if (e[0] === "#") return String.fromCodePoint(e[1] === "x" || e[1] === "X" ? parseInt(e.slice(2), 16) : parseInt(e.slice(1), 10));
  return ENT[e.toLowerCase()] ?? m;
});

class Node {
  constructor(type) { this.nodeType = type; this.childNodes = []; this.parentNode = null; }
  append(c) { c.parentNode = this; this.childNodes.push(c); return c; }
}

class Text extends Node {
  constructor(v) { super(3); this.nodeValue = v; }
  get textContent() { return this.nodeValue; }
}

class Element extends Node {
  constructor(tag, attrs) { super(1); this.tagName = tag.toUpperCase(); this.attrs = attrs || {}; }
  getAttribute(n) { return Object.prototype.hasOwnProperty.call(this.attrs, n) ? this.attrs[n] : null; }
  get textContent() { return this.childNodes.map((c) => c.textContent).join(""); }
  *descendants() {
    for (const c of this.childNodes) if (c.nodeType === 1) { yield c; yield* c.descendants(); }
  }
  matches(sel) { return parseList(sel).some((cx) => matchComplex(this, cx)); }
  querySelectorAll(sel) {
    const list = parseList(sel);
    const out = [];
    for (const el of this.descendants()) if (list.some((cx) => matchComplex(el, cx))) out.push(el);
    return out;
  }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
}

class Document extends Element {
  constructor() { super("#document"); this.nodeType = 9; }
  get title() { const t = this.querySelector("title"); return t ? t.textContent.trim() : ""; }
  get documentElement() { return this.querySelector("html"); }
}

function splitTop(s, ch) {
  const out = [];
  let cur = "", q = null, br = 0;
  for (const c of s) {
    if (q) { if (c === q) q = null; cur += c; continue; }
    if (c === '"' || c === "'") { q = c; cur += c; continue; }
    if (c === "[") br++;
    if (c === "]") br--;
    if (br === 0 && (ch === " " ? /\s/.test(c) : c === ch)) { out.push(cur); cur = ""; continue; }
    cur += c;
  }
  out.push(cur);
  return out.map((x) => x.trim()).filter(Boolean);
}

const COMPOUND = /^([a-zA-Z][a-zA-Z0-9-]*|\*)?((?:#[\w-]+|\.[\w-]+|\[[^\]]+\])*)$/;
function parseCompound(s) {
  if (/[>+~:]/.test(s.replace(/\[[^\]]*\]/g, ""))) throw new Error(`minidom: unsupported selector "${s}"`);
  const m = COMPOUND.exec(s);
  if (!m) throw new Error(`minidom: unsupported selector "${s}"`);
  const parts = [];
  for (const p of m[2].match(/#[\w-]+|\.[\w-]+|\[[^\]]+\]/g) || []) {
    if (p[0] === "#") parts.push((el) => el.getAttribute("id") === p.slice(1));
    else if (p[0] === ".") parts.push((el) => (el.getAttribute("class") || "").split(/\s+/).includes(p.slice(1)));
    else {
      const a = /^\[\s*([\w-]+)\s*(?:=\s*(?:"([^"]*)"|'([^']*)'|([^\]\s]+)))?\s*\]$/.exec(p);
      if (!a) throw new Error(`minidom: unsupported attribute selector "${p}"`);
      const val = a[2] ?? a[3] ?? a[4];
      parts.push(val === undefined ? (el) => el.getAttribute(a[1]) !== null : (el) => el.getAttribute(a[1]) === val);
    }
  }
  const tag = m[1] && m[1] !== "*" ? m[1].toUpperCase() : null;
  return (el) => el.nodeType === 1 && (!tag || el.tagName === tag) && parts.every((f) => f(el));
}

const cache = new Map();
function parseList(sel) {
  if (!cache.has(sel)) cache.set(sel, splitTop(sel, ",").map((cx) => splitTop(cx, " ").map(parseCompound)));
  return cache.get(sel);
}

function matchComplex(el, cx) {
  if (!cx[cx.length - 1](el)) return false;
  let i = cx.length - 2;
  let a = el.parentNode;
  while (i >= 0 && a) {
    if (a.nodeType === 1 && cx[i](a)) i--;
    a = a.parentNode;
  }
  return i < 0;
}

const TOKEN = /<!--[\s\S]*?-->|<!doctype[^>]*>|<\/([a-zA-Z][a-zA-Z0-9-]*)\s*>|<([a-zA-Z][a-zA-Z0-9-]*)((?:\s+[^\s=>/]+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+))?)*)\s*(\/?)>|[^<]+|</gi;
const ATTR = /([^\s=>/]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g;

export function parseHTML(html) {
  const doc = new Document();
  const stack = [doc];
  const top = () => stack[stack.length - 1];
  TOKEN.lastIndex = 0;
  let m;
  while ((m = TOKEN.exec(html))) {
    const [tok, close, open, attrText, selfClose] = m;
    if (tok.startsWith("<!--") || /^<!doctype/i.test(tok)) continue;
    if (close) {
      const tag = close.toUpperCase();
      const at = stack.map((n) => n.tagName).lastIndexOf(tag);
      if (at > 0) stack.length = at;
      continue;
    }
    if (open) {
      const attrs = {};
      for (const a of attrText.matchAll(ATTR)) attrs[a[1].toLowerCase()] = decode(a[2] ?? a[3] ?? a[4] ?? "");
      const el = top().append(new Element(open, attrs));
      const tag = open.toLowerCase();
      if (RAW.has(tag)) {
        const end = html.toLowerCase().indexOf(`</${tag}`, TOKEN.lastIndex);
        const stop = end < 0 ? html.length : end;
        el.append(new Text(html.slice(TOKEN.lastIndex, stop)));
        TOKEN.lastIndex = stop;
        continue;
      }
      if (!selfClose && !VOID.has(tag)) stack.push(el);
      continue;
    }
    top().append(new Text(decode(tok)));
  }
  return doc;
}
