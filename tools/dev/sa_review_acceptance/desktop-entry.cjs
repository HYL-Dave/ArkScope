"use strict";
const { app } = require("electron");
const fs = require("node:fs");
const path = require("node:path");
const session = process.env.SA_ACCEPTANCE_SESSION;
const synthetic = process.env.SA_ACCEPTANCE_SYNTHETIC === "1";
if (!session) throw new Error("acceptance_session_required");
const state = { window_visible: false, page_loaded: false, backend_healthy: false, can_write: false, can_spend: false };
function save() {
  const destination = path.join(session, "desktop-status.json");
  fs.writeFileSync(destination + ".tmp", JSON.stringify(state), { mode: 0o600 });
  fs.renameSync(destination + ".tmp", destination);
}
app.setPath("userData", path.join(session, "electron-profile"));
if (synthetic) setTimeout(() => {
  state.error = "synthetic_desktop_watchdog"; save(); app.quit();
}, 20000).unref();
app.on("browser-window-created", (_event, win) => {
  win.on("show", () => { state.window_visible = win.isVisible(); save(); });
  win.webContents.on("render-process-gone", () => { state.error = "renderer_gone"; save(); app.quit(); });
  win.webContents.on("did-finish-load", async () => {
    try {
      state.page_loaded = new URL(win.webContents.getURL()).pathname.endsWith("/arkscope-web/dist/index.html");
      if (!state.page_loaded) throw new Error("startup_error_page");
      const checks = await win.webContents.executeJavaScript(`(async () => {
        const headers = { 'x-arkscope-token': window.arkscope.apiToken };
        const health = await fetch(window.arkscope.apiBase + '/healthz', { headers });
        const deadline = Date.now() + 40000;
        let result;
        do {
          const response = await fetch(window.arkscope.apiBase + '/sa/article-review/runtime', { headers });
          result = await response.json();
          if (result.state !== 'starting') break;
          await new Promise(resolve => setTimeout(resolve, 100));
        } while (Date.now() < deadline);
        return { backend_healthy: health.status === 200,
          can_write: result.state === 'ready' && result.can_write === true,
          can_spend: result.state === 'ready' && result.can_spend === true };
      })()`);
      Object.assign(state, checks);
      state.window_visible = win.isVisible();
      if (!checks.backend_healthy || !checks.can_write || !checks.can_spend) state.error = "review_runtime_not_ready";
      save();
      if (synthetic && !state.error) {
        const snapshot = await win.webContents.capturePage();
        fs.writeFileSync(path.join(session, "synthetic-window.png"), snapshot.toPNG(), { mode: 0o600 });
      }
      if (state.error || synthetic) app.quit();
    } catch (_) {
      state.error = "desktop_readiness_failed"; save(); app.quit();
    }
  });
});
app.on("before-quit", () => { state.closed = true; save(); });
save();
require(path.resolve(__dirname, "../../../apps/arkscope-desktop/main.js"));
