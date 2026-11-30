"use strict";

const { app, BrowserWindow } = require("electron");
const fs = require("node:fs");
const path = require("node:path");
const assert = require("node:assert/strict");
const target = process.env.SA_ACCEPTANCE_SESSION;
if (process.env.SA_ACCEPTANCE_SYNTHETIC !== "1") throw new Error("synthetic_only");
app.setPath("userData", path.join(target, "electron-profile"));
const result = { completed: false };
function save() {
  fs.writeFileSync(path.join(target, "desktop-flow.json"), JSON.stringify(result), { mode: 0o600 });
}
const watchdog = setTimeout(() => { result.error = "watchdog"; save(); app.quit(); }, 120000);
watchdog.unref();
app.on("browser-window-created", (_event, win) => {
  win.webContents.once("did-finish-load", async () => {
    // The second, untrusted window is checked separately below.
    if (result.started) return;
    result.started = true;
    try {
      assert.ok(win.webContents.getURL().endsWith("/arkscope-web/dist/index.html"));
      const call = (method, url, body, token) => win.webContents.executeJavaScript(`(async () => {
        const response = await fetch(window.arkscope.apiBase + ${JSON.stringify(url)}, {
          method: ${JSON.stringify(method)}, headers: { 'content-type': 'application/json',
            'x-arkscope-token': ${token === undefined ? "window.arkscope.apiToken" : JSON.stringify(token)} },
          ${body === undefined ? "" : "body: " + JSON.stringify(JSON.stringify(body)) + ","}
        });
        return { status: response.status, body: await response.json() };
      })()`);
      async function until(url, ready) {
        const deadline = Date.now() + 90000;
        while (Date.now() < deadline) {
          const response = await call("GET", url);
          assert.equal(response.status, 200);
          if (ready(response.body)) return response.body;
          await new Promise(resolve => setTimeout(resolve, 100));
        }
        throw new Error("state_not_reached:" + url);
      }
      await until("/sa/article-review/runtime", value => value.state === "ready");
      const saved = await call("PUT", "/config/model-routes", { routes: {
        sa_article_classification: { provider: "anthropic", model: "claude-fable-5-2", effort: "high" } } });
      assert.equal(saved.status, 200, JSON.stringify(saved));
      const denied = await call("POST", "/sa/article-review/capability-checks/preview", { request_id: "bad-token" }, "incorrect");
      assert.equal(denied.status, 401);
      const preview = await call("POST", "/sa/article-review/capability-checks/preview", { request_id: "desktop-preview" });
      result.preview_status = preview.status;
      assert.equal(preview.status, 200, JSON.stringify(preview));
      assert.ok(!fs.existsSync(path.join(target, "synthetic-calls.json")));
      const started = await call("POST", "/sa/article-review/capability-checks", {
        request_id: "desktop-confirm", preview_id: preview.body.preview_id });
      assert.equal(started.status, 200, JSON.stringify(started));
      const probe = await until("/sa/article-review/capability-checks/" + preview.body.preview_id,
        value => value.status !== "running");
      assert.equal(probe.status, "passed", JSON.stringify(probe));
      const scope = JSON.parse(fs.readFileSync(path.join(target, "synthetic-scope.json"), "utf8"));
      const preflight = await call("POST", "/sa/article-review/preflight", { request_id: "desktop-batch-preview", scope });
      assert.equal(preflight.status, 200, JSON.stringify(preflight));
      const batch = await call("POST", "/sa/article-review/batches", {
        request_id: "desktop-batch-start", preflight_id: preflight.body.preflight_id,
        policy: { mode: "auto_eligible", correction_enabled: false, selected_link_ids: [],
          selected_background_relation_ids: [], before_images: [], max_calls: 16,
          max_input_bytes: 32000000, limits_mode: "per_request", target: "copy", actor: "desktop", api_concurrency: 1,
          claude_price_basis: preflight.body.claude_price_basis } });
      assert.equal(batch.status, 200, JSON.stringify(batch));
      const final = await until("/sa/article-review/batches/" + batch.body.batch_id,
        value => ["completed", "completed_with_exceptions", "interrupted"].includes(value.execution.state));
      assert.equal(final.execution.state, "completed", JSON.stringify(final));
      assert.deepEqual(JSON.parse(fs.readFileSync(path.join(target, "synthetic-calls.json"), "utf8")),
        ["dossier", "comparison", "dossier", "dossier", "dossier", "comparison"]);
      // A different renderer with the same token must not receive attestation.
      const other = new BrowserWindow({ show: false, webPreferences: { nodeIntegration: false, contextIsolation: true } });
      const page = path.join(target, "other.html");
      fs.writeFileSync(page, "<!doctype html><title>Untrusted synthetic page</title>");
      await other.loadFile(page);
      const identity = await win.webContents.executeJavaScript("window.arkscope");
      const status = await other.webContents.executeJavaScript(`fetch(${JSON.stringify(identity.apiBase + "/sa/article-review/capability-checks/preview")}, {
        method: 'POST', headers: {'content-type': 'application/json', 'x-arkscope-token': ${JSON.stringify(identity.apiToken)}},
        body: '{"request_id":"foreign-window"}' }).then(response => response.status)`);
      assert.equal(status, 403);
      other.destroy();
      result.completed = true;
      result.wrong_token_status = denied.status;
      result.foreign_window_status = status;
      result.batch_id = batch.body.batch_id;
      fs.writeFileSync(path.join(target, "synthetic-desktop.png"), (await win.webContents.capturePage()).toPNG());
    } catch (error) { result.error = String(error.stack || error); }
    save();
    app.quit();
  });
});
require(path.resolve(__dirname, "../apps/arkscope-desktop/main.js"));
