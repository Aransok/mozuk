// Used by tests/test_capture.py (C3 round trip): parse a fixture page the way the content script does, run it through
// the capturer with a fake chrome, and print the payloads it would send to the host, one JSON array on stdout.
import { ext, fakeChrome, fixture, URLS } from "./helpers.mjs";

const [page, kind] = process.argv.slice(2);
const chrome = fakeChrome();
await ext("capture.js").createCapturer(chrome).capture(ext("parser.js").parseChat(fixture(page), URLS[kind]));
process.stdout.write(JSON.stringify(chrome.sent.map((m) => m.payload)));
