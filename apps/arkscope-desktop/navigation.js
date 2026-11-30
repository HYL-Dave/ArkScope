"use strict";

function _origin(url) {
  try {
    return new URL(url).origin;
  } catch {
    return "";
  }
}

function shouldOpenExternal(targetUrl, currentUrl) {
  let target;
  try {
    target = new URL(targetUrl);
  } catch {
    return false;
  }
  if (target.protocol !== "http:" && target.protocol !== "https:") return false;
  const currentOrigin = _origin(currentUrl);
  return !currentOrigin || target.origin !== currentOrigin;
}

// A renderer can request an external article, not a local path, arbitrary
// protocol or a sidecar URL. Only the loaded application document can ask.
async function openSource(event, contents, page, value, open) {
  try {
    const document = new URL(page), frame = new URL(event.senderFrame.url);
    document.hash = ""; frame.hash = "";
    if (event.sender !== contents || event.senderFrame !== contents.mainFrame || frame.href !== document.href
        || typeof value !== "string" || value.length > 8192) return "unavailable";
    const url = new URL(value);
    if (!shouldOpenExternal(url.href, document.href) || url.username || url.password || url.port
        || !/^[a-z\d.-]+\.[a-z]{2,63}$/i.test(url.hostname) || /\.(localhost|local|internal)$/i.test(url.hostname))
      return "unavailable";
    return await open(url.href);
  } catch { return "unavailable"; }
}
module.exports = { shouldOpenExternal, openSource };
