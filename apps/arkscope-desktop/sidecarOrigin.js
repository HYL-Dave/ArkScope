"use strict";

function documentURL(value) {
  const url = new URL(value);
  url.hash = "";
  return url.href;
}

// Electron file pages can omit Origin. Attest that origin in the main process,
// only for this window's trusted main frame calling its own sidecar.
function installSidecarOrigin(contents, apiBase, pageURL) {
  const destination = new URL(apiBase).origin;
  const document = documentURL(pageURL);
  const origin = new URL(pageURL).origin;
  contents.session.webRequest.onBeforeSendHeaders(
    { urls: [destination + "/*"] },
    (details, callback) => {
      const headers = details.requestHeaders;
      let trusted = false;
      try {
        trusted = !contents.isDestroyed()
          && details.webContentsId === contents.id
          && details.frame === contents.mainFrame
          && details.frame.parent === null
          && details.resourceType === "xhr"
          && documentURL(details.frame.url) === document
          && new URL(details.url).origin === destination;
      } catch (_) {
        // A frame may have been destroyed while its request was in flight.
      }
      callback({ requestHeaders: trusted && !Object.keys(headers).some(key => key.toLowerCase() === "origin")
        ? { ...headers, Origin: origin } : headers });
    },
  );
}

module.exports = { installSidecarOrigin };
