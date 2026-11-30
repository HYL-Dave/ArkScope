"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { installSidecarOrigin } = require("./sidecarOrigin");

function fixture() {
  let listener;
  const frame = { url: "file:///app/index.html", parent: null };
  const contents = { id: 7, mainFrame: frame, isDestroyed: () => false,
    session: { webRequest: { onBeforeSendHeaders(_filter, handler) { listener = handler; } } } };
  installSidecarOrigin(contents, "http://127.0.0.1:43123", frame.url);
  const request = { webContentsId: 7, frame, url: "http://127.0.0.1:43123/sa/article-review/capability-checks/preview",
    resourceType: "xhr", requestHeaders: { "X-Arkscope-Token": "synthetic" } };
  return { contents, frame, request, send: (changes = {}) => {
    let result;
    listener({ ...request, ...changes }, value => { result = value; });
    return result.requestHeaders;
  } };
}

test("attests only the owned main document's missing sidecar Origin", () => {
  const f = fixture();
  assert.deepEqual(f.send(), { "X-Arkscope-Token": "synthetic", Origin: "null" });
  assert.deepEqual(f.request.requestHeaders, { "X-Arkscope-Token": "synthetic" });
  f.frame.url += "#explore";
  assert.equal(f.send().Origin, "null");
});

test("does not attest another window, iframe, document, or destination", () => {
  const f = fixture();
  for (const change of [
    { webContentsId: 8 }, { webContentsId: undefined }, { frame: undefined },
    { frame: { ...f.frame, parent: f.frame } },
    { url: "http://127.0.0.1:43124/sa/article-review/capability-checks" },
    { url: "https://untrusted.invalid/" }, { resourceType: "subFrame" },
  ]) assert.deepEqual(f.send(change), f.request.requestHeaders);
  f.frame.url = "file:///app/other.html";
  assert.deepEqual(f.send(), f.request.requestHeaders);
  f.frame.url = "file:///app/index.html?untrusted=1";
  assert.deepEqual(f.send(), f.request.requestHeaders);
  f.contents.isDestroyed = () => true;
  assert.deepEqual(f.send(), f.request.requestHeaders);
});

test("never replaces an existing Origin or confers a token", () => {
  const f = fixture();
  for (const key of ["Origin", "origin", "ORIGIN"]) {
    const requestHeaders = { [key]: "https://untrusted.invalid" };
    assert.deepEqual(f.send({ requestHeaders }), requestHeaders);
  }
  assert.deepEqual(f.send({ requestHeaders: {} }), { Origin: "null" });
});
