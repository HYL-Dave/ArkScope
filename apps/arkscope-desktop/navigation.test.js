"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { shouldOpenExternal, openSource } = require("./navigation");

test("opens OAuth/browser URLs externally instead of inside the Electron shell", () => {
  assert.equal(
    shouldOpenExternal(
      "https://auth.openai.com/oauth/authorize?client_id=app_x",
      "http://127.0.0.1:8430/settings",
    ),
    true,
  );
});

test("keeps same-origin renderer navigation inside Electron", () => {
  assert.equal(
    shouldOpenExternal("http://127.0.0.1:8430/settings", "http://127.0.0.1:8430/"),
    false,
  );
});

test("ignores non-http URLs", () => {
  assert.equal(shouldOpenExternal("file:///tmp/index.html", "file:///tmp/app.html"), false);
});

test("only the application's main document delegates an article to the desktop, once", async () => {
  const page = "file:///fixture/index.html";
  const mainFrame = {url: page + "#news"}, contents = {mainFrame};
  const event = {sender: contents, senderFrame: mainFrame};
  const article = "https://seekingalpha.com/alpha-picks/articles/123", calls = [];
  const open = async url => { calls.push(url); return "cancelled"; };
  for (const url of ["file:///tmp/article", "https://localhost/preview", "http://127.0.0.1:8000",
    "https://user@reader.example/story", "https://paper.example:8443/"]) {
    assert.equal(await openSource(event, contents, page, url, open), "unavailable");
  }
  assert.equal(await openSource({...event, senderFrame: {url: mainFrame.url}}, contents, page, article, open), "unavailable");
  assert.equal(await openSource(event, contents, "file:///another.html", article, open), "unavailable");
  assert.deepEqual(calls, []);
  assert.equal(await openSource(event, contents, page, article, open), "cancelled");
  assert.deepEqual(calls, [article]);
  assert.equal(await openSource(event, contents, page, article, async () => {throw Error("desktop unavailable");}), "unavailable");
});
