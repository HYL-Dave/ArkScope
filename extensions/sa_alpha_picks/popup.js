// popup.js — bounded Alpha Picks and Market News controls

var statusEl = document.getElementById("status");
var marketNewsStatusEl = document.getElementById("marketNewsStatus");
var lastRunStatusEl = document.getElementById("lastRunStatus");
var refreshAttemptStatusEl = document.getElementById("refreshAttemptStatus");
var companyCaptureBtn = document.getElementById("companyCaptureBtn");
var companyCaptureStatusEl = document.getElementById("companyCaptureStatus");
var quickBtn = document.getElementById("quickBtn");
var fullBtn = document.getElementById("fullBtn");
var backfillBtn = document.getElementById("backfillBtn");
var marketNewsBtn = document.getElementById("marketNewsBtn");
var marketNewsCatchupBtn = document.getElementById("marketNewsCatchupBtn");
var alphaPicksAutoSyncToggle = document.getElementById("alphaPicksAutoSyncToggle");
var alphaPicksAutoSyncInterval = document.getElementById("alphaPicksAutoSyncInterval");
var marketNewsAutoSyncToggle = document.getElementById("marketNewsAutoSyncToggle");
var marketNewsAutoSyncInterval = document.getElementById("marketNewsAutoSyncInterval");
var marketNewsAutoSyncResolvedEl = document.getElementById("marketNewsAutoSyncResolved");
var actionHelpBody = document.querySelector("#actionHelp tbody");
var marketNewsRecoveryStatusEl = document.getElementById("marketNewsRecoveryStatus");
var marketNewsRecoveryPreviewEl = document.getElementById("marketNewsRecoveryPreview");
var reviewRecoveryScopeBtn = document.getElementById("reviewRecoveryScopeBtn");
var retryRecordedFailuresBtn = document.getElementById("retryRecordedFailuresBtn");
var marketNewsRecoveryAdvanced = document.getElementById("marketNewsRecoveryAdvanced");
var incidentRecoveryBtn = document.getElementById("incidentRecoveryBtn");
var resumeRecoveryBtn = document.getElementById("resumeRecoveryBtn");
var cancelRecoveryBtn = document.getElementById("cancelRecoveryBtn");
var recoveryConfirmationEl = document.getElementById("recoveryConfirmation");
var progressEl = document.getElementById("progress");
var reconciliationQueueEl = document.getElementById("reconciliationQueue");
var reconciliationErrorEl = document.getElementById("reconciliationError");
var manualConfirmationEl = document.getElementById("manualConfirmation");
var manualInput = document.getElementById("manualInput");
var manualBtn = document.getElementById("manualBtn");
var lastReconciliationQueue = null;
var ALPHA_PICKS_AUTO_SYNC_DEFAULT_INTERVAL = "30";
var MARKET_NEWS_AUTO_SYNC_DEFAULT_INTERVAL = "60";
var MARKET_NEWS_AUTO_SYNC_AUTO_VALUE = "auto";
var EXTENSION_LAST_RUN_STORAGE_KEY = "arkscope.sa.lastRun.v1";
var recoveryPreviews = {
  recorded_failures: null,
  incident_window: null,
};
var activeRecoveryState = null;
var incidentScope = document.getElementById("incidentScope");
var latestIncidentPreview = null;
var scopePreviewVersion = 0;
initializeArticleBodyRecovery();
initializeCommentRepair();

function initializeCommentRepair() {
  var output = document.getElementById("commentRepairStatus");
  var button = document.getElementById("commentRepairNextBtn");
  if (!output || !button) return;
  var state = null, acquisition = null, busy = false, reading = false, revision = 0, actionNotice = null;
  function compact(value) {return typeof value === "string" ? value.replace(/\s+/g, " ").trim().slice(0, 60) : "unknown";}
  function count(value) {
    return Number.isSafeInteger(value) && value >= 0
      ? new Intl.NumberFormat("en", {notation:"compact", maximumFractionDigits:1}).format(value) : "unknown";
  }
  function time(value) {
    var date = typeof value === "string" ? new Date(value) : null;
    return date && Number.isFinite(date.getTime()) ? date.toISOString().slice(0, 16).replace("T", " ") + "Z" : "unknown time";
  }
  function waitingReason() {return state && state.waiting && (state.waiting.reason_code || state.waiting.reason);}
  function hold() {
    var control = acquisition && acquisition.collector;
    if (!acquisition || acquisition.status !== "ok" || !control || control.status !== "ok" || !control.policy
        || acquisition.acquisition_runtime_active !== false) return "Acquisition unavailable";
    if (!control.is_owner) return "Collector owned elsewhere";
    if (acquisition.upgrade_hold) return "Upgrade check required";
    if (acquisition.acquisition_recovery_required) return "Recovery required";
    if (control.active || acquisition.running || acquisition.acquisition_pending
        || acquisition.queue && acquisition.queue.pending && acquisition.queue.pending.routine > 0) return "Collector busy";
    if (control.paused_reason || control.rate_limited || acquisition.rate_limited
        || control.capability_pauses && control.capability_pauses.alpha_picks) return "Access paused";
    var reason = waitingReason();
    if (reason && !["automatic_disabled", "outside_repair_window", "not_due", "manual_required", "waiting_for_routine_window"].includes(reason)) {
      return "Wait: " + compact(reason).slice(0, 22);
    }
    return null;
  }
  function render() {
    var valid = state && state.status === "ok" && count(state.pending_articles) !== "unknown";
    var blocked = hold();
    button.disabled = busy || reading || !valid || !state.settings || !state.target || state.running === true || !!blocked;
    if (!valid) {output.textContent = "Comment repair unavailable."; return;}
    var latest = state.latest, receipt = latest && latest.comment_repair;
    var lines = ["Comment backlog: " + count(state.pending_articles) + " pending"];
    var next = state.waiting && state.waiting.next_eligible_at || state.next_eligible_at || receipt && receipt.next_eligible_at;
    if (actionNotice) lines[0] += " | " + actionNotice;
    else if (state.running || busy) lines[0] += " | Running";
    else if (Number.isSafeInteger(state.blocked_articles) && state.blocked_articles > 0) lines[0] += " | " + count(state.blocked_articles) + " blocked";
    else if (next && time(next) !== "unknown time") lines[0] += " | Next " + time(next).slice(-6);
    if (latest) {
      var outcome = ["running", "complete", "partial", "failed", "held"].includes(latest.state) ? latest.state : "unknown";
      var aid = latest.target && latest.target.article_id || receipt && receipt.article_id;
      lines.push((typeof aid === "string" && /^[0-9]{1,20}$/.test(aid) ? aid : "Latest") + ": " + outcome + " | " + time(latest.started_at));
      if (receipt && Number.isFinite(receipt.elapsed_ms) && receipt.elapsed_ms >= 0) {
        lines[1] += " | " + count(Math.round(receipt.elapsed_ms / 1000)) + " s";
      }
    } else lines.push(state.running || busy ? "Repair running" : "No recorded attempt");
    var evidence = [];
    if (latest) evidence.push("Terminal: " + (receipt && receipt.traversal_terminal === true ? "yes" : receipt && receipt.traversal_terminal === false ? "no" : "unverified"));
    var wait = waitingReason();
    if (blocked) evidence.push(blocked);
    else if (wait) evidence.push("Wait: " + compact(wait).slice(0, 22));
    else if (receipt) {
      evidence.push(count(receipt.loaded_comments) + " loaded", count(receipt.net_new_comments) + " new");
    }
    if (evidence.length) lines.push(evidence.join(" | "));
    output.textContent = lines.join("\n");
  }
  async function reload() {
    var ticket = ++revision;
    reading = true; render();
    try {
      var results = await Promise.all([sendRuntimeMessage({action:"get_comment_repair_state", manual:true}),
        sendRuntimeMessage({action:"get_company_refresh"})]);
      if (ticket !== revision) return;
      state = results[0]; acquisition = results[1];
    } catch {
      if (ticket !== revision) return;
      state = null; acquisition = null;
    }
    reading = false; render();
  }
  button.addEventListener("click", async function () {
    if (button.disabled) return;
    busy = true; actionNotice = null; render();
    try {
      var result = await sendRuntimeMessage({action:"repair_next_comments"});
      if (!result || result.status === "error") actionNotice = "Request failed";
      else if (result.status === "deferred" || result.status === "skipped") actionNotice = "Not started";
    } catch {actionNotice = "Request failed";}
    await reload();
    busy = false; render();
  });
  chrome.storage.onChanged.addListener(function (changes, area) {
    if (area === "local" && changes.saAcquisitionRuntime) void reload();
  });
  setInterval(function () {if (!busy && !reading) void reload();}, 10000);
  void reload();
}

function initializeArticleBodyRecovery() {
  var previewButton = document.getElementById("bodyRecoveryPreviewBtn");
  if (!previewButton) return;
  var startButton = document.getElementById("bodyRecoveryStartBtn");
  var cancelButton = document.getElementById("bodyRecoveryCancelBtn");
  var resumeButton = document.getElementById("bodyRecoveryResumeBtn");
  var previewText = document.getElementById("bodyRecoveryPreview");
  var targets = document.getElementById("bodyRecoveryTargets");
  var targetsDisclosure = document.getElementById("bodyRecoveryTargetsDisclosure");
  var exclusions = document.getElementById("bodyRecoveryExclusions");
  var results = document.getElementById("bodyRecoveryResults");
  var resultsDisclosure = document.getElementById("bodyRecoveryResultsDisclosure");
  var resultText = document.getElementById("bodyRecoveryResult");
  var progress = document.getElementById("bodyRecoveryProgress");
  var timing = document.getElementById("bodyRecoveryTiming");
  var pages = document.getElementById("bodyRecoveryPages");
  var previousButton = document.getElementById("bodyRecoveryPreviousBtn");
  var nextButton = document.getElementById("bodyRecoveryNextBtn");
  var cursors = [null], pageIndex = 0;
  var preview = null, job = null, pending = false, unavailable = false;
  var pollTimer = null, closed = false, version = 0;
  var terminal = ["not_started", "complete", "partial", "cancelled"];
  function active() { return job && job.state && !terminal.includes(job.state); }
  function controls() {
    var running = active();
    targets.hidden = !!running;
    targetsDisclosure.hidden = !!running || !targets.childElementCount;
    exclusions.hidden = !!running || !exclusions.textContent;
    previewText.hidden = !!running;
    previewButton.disabled = pending || !!running;
    startButton.disabled = pending || unavailable || !!running || !preview || preview.selected === 0;
    cancelButton.disabled = pending || !running || job.state === "cancelling";
    resumeButton.hidden = !running || job.owner_changed || job.state !== "paused" && !job.reconnect_required;
    resumeButton.disabled = pending || !!(job && job.cancel_pending);
    pages.hidden = !job || !job.counts;
    previousButton.disabled = pending || pageIndex === 0;
    nextButton.disabled = pending || !job || !job.next_cursor;
    document.getElementById("bodyRecoveryPageNumber").textContent = "Page " + (pageIndex + 1);
  }
  function render() {
    resultText.replaceChildren();
    results.replaceChildren();
    var counts = job && job.counts;
    progress.hidden = !counts;
    if (counts) {
      progress.max = Math.max(1, counts.selected);
      progress.value = counts.saved + counts.failed + counts.skipped;
      var summary = document.createElement("p");
      summary.textContent = job.state + ": " + counts.selected + " selected, " + counts.saved + " saved, "
        + counts.skipped + " skipped, " + counts.failed + " failed, " + counts.pending + " pending";
      (job.items || []).forEach(function (item) {
        var row = document.createElement("li");
        row.textContent = (item.title || item.article_id) + ": " + item.state
          + (item.reason_code ? " | " + item.reason_code : "");
        if (["Error", "TypeError", "NetworkError", "DOMException", "RangeError", "ReferenceError",
          "SyntaxError", "URIError", "EvalError", "AggregateError", "InternalError", "AbortError", "TimeoutError"].includes(item.error_type)) {
          row.textContent += " | " + item.error_type;
        }
        if (item.attempt_count) row.textContent += " | " + item.attempt_count + " attempts";
        results.appendChild(row);
      });
      resultText.append(summary);
    } else if (job && job.legacy_history) {
      resultText.textContent = "Legacy history: " + (job.legacy_history.status || "unknown");
    } else resultText.textContent = job && job.state || "No job.";
    resultsDisclosure.hidden = !results.childElementCount;
    resultsDisclosure.querySelector("summary").textContent = "Article results (" + results.childElementCount + " shown)";
    if (unavailable) {
      var error = document.createElement("p");
      error.textContent = "Status unavailable: " + (job && job.error_code || "native_host_unavailable");
      resultText.appendChild(error);
    }
    timing.hidden = !active();
    if (active()) {
      var date = job.next_eligible_at && new Date(job.next_eligible_at);
      timing.textContent = job.cancel_pending ? "Cancellation pending; native confirmation unavailable"
        : job.state === "cancelling" ? "Stopping job..."
        : job.state === "paused" ? "Paused: " + (job.reason_code || "Attention required")
        : job.state === "waiting" ? "Waiting" + (date && Number.isFinite(date.getTime()) ? " until " + date.toLocaleString() : "")
          + (job.reason_code ? " | " + job.reason_code : "")
        : job.state === "running" ? "Processing article"
        : "Pending";
      if (job.reconnect_required) timing.textContent += " | Resume required";
      if (job.current_item) timing.textContent += " | " + (job.current_item.title || job.current_item.article_id);
    }
    controls();
  }
  function receive(reply) {
    if (!reply || reply.status !== "ok") {
      unavailable = true;
      job = Object.assign({}, job, {error_code: reply && reply.error_code});
    } else {
      unavailable = false;
      if (!job || job.job_id !== reply.job_id || job.revision !== reply.revision) {
        cursors = [null]; pageIndex = 0;
      }
      job = reply;
      if (reply.job_id || active()) preview = null;
    }
    render();
  }
  function schedulePoll() {
    clearTimeout(pollTimer);
    if (!closed && active()) pollTimer = setTimeout(refresh, 3000);
  }
  async function refresh() {
    if (pending) { schedulePoll(); return; }
    var stamp = ++version;
    var reply = await sendRuntimeMessage({action:"get_article_body_recovery_state"});
    if (closed || stamp !== version) return;
    if (pageIndex && job && reply && reply.job_id === job.job_id && reply.revision === job.revision) {
      var page = await sendRuntimeMessage({action:"get_article_body_recovery_items",job_id:job.job_id,cursor:cursors[pageIndex]});
      if (closed || stamp !== version) return;
      if (page && page.status === "ok") reply = Object.assign({},reply,page);
      else { cursors = [null]; pageIndex = 0; }
    }
    receive(reply);
    schedulePoll();
  }
  async function loadPage(index) {
    if (pending || !job || index < 0 || index > pageIndex && !job.next_cursor) return;
    var cursor = index > pageIndex ? job.next_cursor : cursors[index];
    var stamp = ++version, id = job.job_id, revision = job.revision;
    pending = true; controls();
    var reply = await sendRuntimeMessage({action:"get_article_body_recovery_items",job_id:id,cursor:cursor});
    if (closed || stamp !== version) return;
    pending = false;
    if (reply && reply.status === "ok" && reply.job_id === id && reply.revision === revision) {
      cursors[index] = cursor; pageIndex = index;
      receive(Object.assign({},job,reply));
    } else {
      cursors = [null]; pageIndex = 0;
      await refresh();
    }
  }
  async function loadPreview() {
    if (previewButton.disabled) return;
    preview = null; pending = true;
    previewText.textContent = "Loading preview...";
    targets.replaceChildren(); controls();
    exclusions.textContent = "";
    var reply = await sendRuntimeMessage({action:"preview_article_body_recovery"});
    pending = false;
    if (reply && reply.status === "ok" && reply.protocol_version === 2
        && typeof reply.manifest_id === "string" && Array.isArray(reply.targets)
        && reply.counts && Number.isSafeInteger(reply.counts.targets) && reply.settings) {
      var limit = reply.settings.max_articles_per_job;
      var selected = limit > 0 ? Math.min(limit, reply.counts.targets) : reply.counts.targets;
      preview = {manifest_id:reply.manifest_id,selected:selected};
      unavailable = false;
      previewText.textContent = selected + " selected / " + reply.counts.targets + " eligible | "
        + reply.counts.held + " held | " + reply.counts.excluded + " excluded | " + reply.as_of;
      var reasonLabels = {body_available:"bodies already available", sa_article_body_recovery_url_invalid:"invalid article URLs"};
      exclusions.textContent = Object.entries(reply.counts.excluded_reasons || {}).map(function (entry) {
        return entry[1] + " " + (reasonLabels[entry[0]] || "other excluded articles");
      }).join(" | ");
      reply.targets.slice(0,selected).forEach(function (item) {
        var row = document.createElement("li");
        row.textContent = item.title || item.article_id;
        targets.appendChild(row);
      });
      targetsDisclosure.querySelector("summary").textContent = "Selected targets (" + targets.childElementCount + " shown)";
    } else previewText.textContent = "Preview unavailable: " + (reply && reply.error_code || "sa_body_upgrade_required");
    controls();
  }
  async function command(action) {
    if (pending) return;
    var message = {action:action};
    if (action === "start_article_body_recovery") {
      if (startButton.disabled || !preview) return;
      message.manifest_id = preview.manifest_id;
      preview = null;
    } else {
      if (!job || action === "cancel_article_body_recovery" && cancelButton.disabled
          || action === "resume_article_body_recovery" && resumeButton.disabled) return;
      message.job_id = job.job_id;
    }
    ++version;
    pending = true; controls();
    var reply = await sendRuntimeMessage(message);
    pending = false;
    if (reply && reply.cancel_pending) reply = Object.assign({}, job, reply, {status:"ok"});
    receive(reply);
    schedulePoll();
  }
  previewButton.addEventListener("click", loadPreview);
  startButton.addEventListener("click", function () { return command("start_article_body_recovery"); });
  cancelButton.addEventListener("click", function () { return command("cancel_article_body_recovery"); });
  resumeButton.addEventListener("click", function () { return command("resume_article_body_recovery"); });
  previousButton.addEventListener("click", function () { return loadPage(pageIndex - 1); });
  nextButton.addEventListener("click", function () { return loadPage(pageIndex + 1); });
  chrome.storage.onChanged.addListener(function (changes, area) {
    if (area === "local" && changes.saArticleBodyRecoveryV2 && !pending) void refresh();
  });
  window.addEventListener("pagehide", function () { closed = true; clearTimeout(pollTimer); });
  refresh().then(async function () {
    if (!unavailable && !active()) await loadPreview();
    else if (active()) document.getElementById("bodyRecoveryHeading").scrollIntoView({block:"start"});
  });
  controls();
}

var MARKET_NEWS_AUTO_SYNC_WINDOWS_ET = {
  weekday: [
    { start: 0, end: 4 * 60, interval: 15 },
    { start: 4 * 60, end: 5 * 60, interval: 5 },
    { start: 5 * 60, end: 6 * 60, interval: 15 },
    { start: 6 * 60, end: 12 * 60, interval: 60 },
    { start: 12 * 60, end: 19 * 60, interval: 15 },
    { start: 19 * 60, end: 24 * 60, interval: 5 },
  ],
  weekend: [
    { start: 0, end: 1 * 60, interval: 60 },
    { start: 1 * 60, end: 2 * 60, interval: 15 },
    { start: 2 * 60, end: 12 * 60, interval: 60 },
    { start: 12 * 60, end: 13 * 60, interval: 15 },
    { start: 13 * 60, end: 15 * 60, interval: 60 },
    { start: 15 * 60, end: 16 * 60, interval: 15 },
    { start: 16 * 60, end: 18 * 60, interval: 60 },
    { start: 18 * 60, end: 20 * 60, interval: 15 },
    { start: 20 * 60, end: 22 * 60, interval: 5 },
    { start: 22 * 60, end: 24 * 60, interval: 15 },
  ],
};

// Labels and accessible descriptions are available before native limits resolve.
renderActionCatalog({ status: "loading", limits: {} });

var routineSettingKeys = ["alphaPicksAutoSyncEnabled", "alphaPicksAutoSyncIntervalMinutes",
  "marketNewsAutoSyncEnabled", "marketNewsAutoSyncIntervalMinutes"];
var routineSettings = {};
function renderRoutineSettings(values) {
  routineSettingKeys.forEach(function(key) {if (Object.prototype.hasOwnProperty.call(values,key)) routineSettings[key]=values[key];});
  alphaPicksAutoSyncToggle.checked = routineSettings.alphaPicksAutoSyncEnabled === true;
  alphaPicksAutoSyncInterval.value = normalizeAlphaPicksAutoSyncIntervalValue(routineSettings.alphaPicksAutoSyncIntervalMinutes);
  alphaPicksAutoSyncInterval.setAttribute("data-last-value", alphaPicksAutoSyncInterval.value);
  marketNewsAutoSyncToggle.checked = routineSettings.marketNewsAutoSyncEnabled === true;
  marketNewsAutoSyncInterval.value = normalizeMarketNewsAutoSyncIntervalValue(routineSettings.marketNewsAutoSyncIntervalMinutes);
  marketNewsAutoSyncInterval.setAttribute("data-last-value", marketNewsAutoSyncInterval.value);
  renderMarketNewsAutoSyncResolved();
  document.getElementById("companyRoutineIntent").textContent = "Routine schedules: Alpha Picks "
    + (alphaPicksAutoSyncToggle.checked ? "on" : "off") + " | News " + (marketNewsAutoSyncToggle.checked ? "on" : "off");
}

// Load last refresh state + restore manual input
chrome.storage.local.get([
  "lastRefresh",
  "lastMarketNewsRefresh",
  "lastCompanyCapture",
  "manualDraft",
  "alphaPicksAutoSyncEnabled",
  "alphaPicksAutoSyncIntervalMinutes",
  "marketNewsAutoSyncEnabled",
  "marketNewsAutoSyncIntervalMinutes",
  EXTENSION_LAST_RUN_STORAGE_KEY
], function (data) {
  if (data.manualDraft) {
    manualInput.value = data.manualDraft;
  }
  // Storage events may have overtaken this initial read.
  renderRoutineSettings(Object.assign({},data,routineSettings));
  renderStatus(data.lastRefresh);
  renderMarketNewsStatus(data.lastMarketNewsRefresh);
  renderStructuredLastRun(data[EXTENSION_LAST_RUN_STORAGE_KEY]);
  renderCompanyCapture(data.lastCompanyCapture);
  initializePopupActionsAndRecovery();
  loadReconciliationQueue();
  chrome.runtime.sendMessage({ action: "ensure_auto_sync_alarms" }, function () {
    if (chrome.runtime.lastError) {
      return;
    }
  });
});

function renderCompanyCapture(result) {
  if (!companyCaptureStatusEl) return;
  companyCaptureStatusEl.className = result && result.status === "ok" ? "success" : result ? "error" : "empty";
  if (!result) {
    companyCaptureStatusEl.textContent = "No company data captured.";
    return;
  }
  if (result.status === "ok") {
    var names = { income_statement: "Income statement", balance_sheet: "Balance sheet", cash_flow_statement: "Cash flow",
      valuation: "Valuation", peers: "Peers", estimates: "Estimates", revisions: "Revisions" };
    companyCaptureStatusEl.textContent = result.ticker + " | " + (names[result.statement] || "Company data")
      + " | " + result.view + (result.currency === "DISPLAY" ? "" : " | " + result.currency)
      + (result.coverage && result.coverage.table_count ? " | " + result.coverage.table_count + " tables" : "")
      + " | " + (result.coverage ? result.coverage.row_count : 0) + " rows"
      + (result.deduplicated ? " | Unchanged capture retained" : " | Saved")
      + (result.schedule_warning ? " | Refresh schedule unavailable" : "");
    return;
  }
  var errors = {
    sa_company_page_unsupported: "The current company page or URL options are not supported.",
    sa_company_page_changed: "The selected page changed before capture completed. Nothing was saved.",
    sa_company_view_unsupported: "This view is not supported. Financials require Absolute; forecasts require Annual.",
    sa_company_annual_periods_unrecognized: "Annual financial periods were not recognized. Nothing was saved; this scope requires review.",
    sa_company_dom_not_ready: "The company tables did not finish loading. Nothing was saved.",
    sa_company_capture_interrupted: "Capture stopped after a page interaction. Nothing was saved.",
    sa_company_pagination_unverified: "Unrecognized table pagination. Nothing was saved.",
    sa_company_human_verification_required: "Seeking Alpha requires human verification.",
    sa_company_access_restricted: "The company table is restricted by sign-in or subscription access.",
    sa_company_layout_unrecognized: "The company table structure is not recognized. Nothing was saved.",
    sa_company_structure_changed: "The company structure changed. Existing observations were retained; extractor review is required.",
    sa_company_receipt_invalid: "The save receipt could not be verified. Capture status is unknown.",
    sa_company_identity_mismatch: "The company identity did not match the page. Nothing was saved.",
    sa_company_units_unrecognized: "Financial currency or units were not recognized. Nothing was saved.",
    sa_company_value_unrecognized: "A financial value could not be interpreted. Nothing was saved.",
    sa_company_estimate_range_inconsistent: "An estimate falls outside its displayed range. Nothing was saved.",
    sa_company_values_unavailable: "The displayed financial table has no available numeric values.",
    sa_company_budget_exceeded: "Company-data storage is full. Existing observations were retained.",
    sa_company_admission_unavailable: "Capture permission could not be confirmed with ArkScope. Nothing was captured.",
    data_source_not_selected: "This SA data category is disabled in ArkScope source settings.",
    data_source_route_disabled: "This SA data category is disabled in ArkScope source settings.",
    sa_company_store_unavailable: "The company-data store is unavailable. The capture was not saved.",
  };
  companyCaptureStatusEl.textContent = errors[result.error_code] || "The company capture was not completed.";
}

if (companyCaptureBtn) companyCaptureBtn.addEventListener("click", function () {
  companyCaptureBtn.disabled = true;
  companyCaptureStatusEl.textContent = "Loading and capturing company tables...";
  chrome.runtime.sendMessage({ action: "capture_company_data" }, function (result) {
    companyCaptureBtn.disabled = false;
    renderCompanyCapture(chrome.runtime.lastError ? { status: "error" } : result || { status: "error" });
  });
});

// Persist manual input on change (survives popup close/reopen)
manualInput.addEventListener("input", function () {
  chrome.storage.local.set({ manualDraft: manualInput.value });
});

quickBtn.addEventListener("click", function () {
  startRefresh("quick");
});

fullBtn.addEventListener("click", function () {
  startRefresh("full");
});

backfillBtn.addEventListener("click", function () {
  startRefresh("backfill");
});

marketNewsBtn.addEventListener("click", function () {
  startMarketNewsRefresh("quick");
});

marketNewsCatchupBtn.addEventListener("click", function () {
  startMarketNewsRefresh("catchup");
});

retryRecordedFailuresBtn.addEventListener("click", function () {
  var preview = recoveryPreviews.recorded_failures;
  if (!preview || preview.can_start !== true || !(preview.target_count > 0)) return;
  startMarketNewsRecovery("recorded_failures", preview);
});

reviewRecoveryScopeBtn.addEventListener("click", function () {
  marketNewsRecoveryAdvanced.open = true;
  incidentRecoveryBtn.focus();
});

incidentRecoveryBtn.addEventListener("click", function () {
  var preview = recoveryPreviews.incident_window;
  if (!preview || preview.can_start !== true) return;
  renderRecoveryConfirmation(preview);
});

incidentScope.addEventListener("change", async function () {
  var version = ++scopePreviewVersion;
  recoveryConfirmationEl.hidden = true;
  recoveryConfirmationEl.replaceChildren();
  recoveryPreviews.incident_window = null;
  incidentRecoveryBtn.disabled = true;
  marketNewsRecoveryPreviewEl.textContent = "Loading interval...";
  var ids = incidentScope.value;
  var preview = ids ? await sendRuntimeMessage({action:"market_news_recovery_preview", kind:"historical_gaps",
    source_run_ids:ids.split(",").map(Number)}) : latestIncidentPreview;
  if (version !== scopePreviewVersion) return;
  recoveryPreviews.incident_window = normalizeRecoveryPreview("incident_window", preview);
  renderRecoveryEntryPoints();
});

resumeRecoveryBtn.addEventListener("click", function () {
  if (!activeRecoveryState || activeRecoveryState.status !== "running") return;
  runRecoveryMessage({
    action: "market_news_recovery_resume",
    run_id: activeRecoveryState.run_id,
    manifest_hash: activeRecoveryState.manifest_hash,
  });
});

cancelRecoveryBtn.addEventListener("click", function () {
  if (!activeRecoveryState || activeRecoveryState.status !== "running") return;
  setRecoveryControlsDisabled(true);
  sendRuntimeMessage({
    action: "market_news_recovery_cancel",
    run_id: activeRecoveryState.run_id,
    manifest_hash: activeRecoveryState.manifest_hash,
  }).then(function (result) {
    setRecoveryControlsDisabled(false);
    if (result && result.status !== "error") renderRecoveryState(result, true);
  });
});

recoveryConfirmationEl.addEventListener("keydown", function (event) {
  if (event.key !== "Escape" || recoveryConfirmationEl.hidden) return;
  event.preventDefault();
  closeRecoveryConfirmation();
});

alphaPicksAutoSyncToggle.addEventListener("change", function () {
  var enabled = !!alphaPicksAutoSyncToggle.checked;
  updateAlphaPicksAutoSyncSetting({
    enabled: enabled,
    interval_minutes: parseInt(alphaPicksAutoSyncInterval.value, 10),
  }, function (result) {
    if (!result || result.status !== "ok") {
      alphaPicksAutoSyncToggle.checked = !enabled;
    }
  });
});

alphaPicksAutoSyncInterval.addEventListener("change", function () {
  var previousValue = alphaPicksAutoSyncInterval.getAttribute("data-last-value") || ALPHA_PICKS_AUTO_SYNC_DEFAULT_INTERVAL;
  var intervalMinutes = parseInt(alphaPicksAutoSyncInterval.value, 10);
  updateAlphaPicksAutoSyncSetting({
    enabled: !!alphaPicksAutoSyncToggle.checked,
    interval_minutes: intervalMinutes,
  }, function (result) {
    if (!result || result.status !== "ok") {
      alphaPicksAutoSyncInterval.value = previousValue;
      return;
    }
    alphaPicksAutoSyncInterval.setAttribute("data-last-value", String(result.interval_minutes));
  });
});

marketNewsAutoSyncToggle.addEventListener("change", function () {
  var enabled = !!marketNewsAutoSyncToggle.checked;
  updateMarketNewsAutoSyncSetting({
    enabled: enabled,
    interval_minutes: marketNewsAutoSyncInterval.value,
  }, function (result) {
    if (!result || result.status !== "ok") {
      marketNewsAutoSyncToggle.checked = !enabled;
      renderMarketNewsAutoSyncResolved();
    }
  });
});

marketNewsAutoSyncInterval.addEventListener("change", function () {
  var previousValue = marketNewsAutoSyncInterval.getAttribute("data-last-value") || MARKET_NEWS_AUTO_SYNC_DEFAULT_INTERVAL;
  var intervalMinutes = marketNewsAutoSyncInterval.value;
  updateMarketNewsAutoSyncSetting({
    enabled: !!marketNewsAutoSyncToggle.checked,
    interval_minutes: intervalMinutes,
  }, function (result) {
    if (!result || result.status !== "ok") {
      marketNewsAutoSyncInterval.value = previousValue;
      renderMarketNewsAutoSyncResolved();
      return;
    }
  });
});

function quickWorkloadText(workload) {
  if (!workload || workload.backlog_scope !== "eligible_candidates"
      || ![workload.navigation_budget, workload.selected_count, workload.deferred_count]
        .every(function(value) {return Number.isInteger(value) && value >= 0;})) return "";
  return "Quick article batch: " + workload.selected_count + " selected / "
    + workload.navigation_budget + " navigation limit; " + workload.deferred_count
    + " eligible candidates deferred.";
}

function commentBacklogText(backlog) {
  if (!backlog || backlog.recovery_mode !== "backfill" || !Number.isSafeInteger(backlog.pending_articles)
      || backlog.pending_articles < 1) return "";
  return "Separate comment backlog: " + backlog.pending_articles + " article"
    + (backlog.pending_articles === 1 ? "" : "s") + " with comment repair pending; total comment coverage unverified. Deep Repair Scan available.";
}

function renderRefreshAttempt(label, result, runtimeError) {
  var outcome=result && (result.acquisition_stop || result);
  var commentProgress=commentProgressText(result && result.details && result.details.comment_progress);
  var runOutcome=result && result.extension_run && result.extension_run.derived_outcome;
  var runFailure=runOutcome === "failed" || runOutcome === "degraded";
  var style="empty", text=label + " request returned.";
  if(runtimeError || !result) {
    style="error";
    text=label + " result unknown: " + (runtimeError ? "extension_runtime_unavailable" : "empty_extension_response");
  } else if(outcome.status === "deferred" || outcome.status === "skipped") {
    style=runOutcome === "failed" ? "error" : "partial";
    text=label + (runFailure ? ": " + SAExtensionPopupActions.outcomeLabel(runOutcome) + ". " : " ")
      + outcome.status + ": " + (outcome.reason || outcome.error_code || "reason unavailable");
    if(outcome.reason && outcome.error_code && outcome.reason !== outcome.error_code)text+=" ("+outcome.error_code+")";
    if(outcome.retry_after)text+=" | Retry after: "+outcome.retry_after;
  } else if(outcome.status === "error" || outcome.error || outcome.error_code) {
    style="error";
    text=label + " failed: " + (outcome.error_code || outcome.error || outcome.reason || "reason unavailable");
  } else if(outcome.status === "pending") {
    text=label + " request in progress.";
  } else if(runFailure) {
    style=runOutcome === "failed" ? "error" : "partial";
    text=label + ": " + SAExtensionPopupActions.outcomeLabel(runOutcome) + ".";
  } else if(commentProgress) {
    style="partial";
    text=label + ": Partial.";
  }
  if(commentProgress)text+=" " + commentProgress;
  var backlog=commentBacklogText(result && result.details && result.details.comment_backlog);
  if(backlog && runOutcome === "complete")text=label + ": Main sync complete.";
  if(backlog)text+=" " + backlog;
  var workload=quickWorkloadText(result && result.details && result.details.quick_workload);
  refreshAttemptStatusEl.hidden=false;
  refreshAttemptStatusEl.className=style;
  refreshAttemptStatusEl.setAttribute("role",style === "error" ? "alert" : "status");
  refreshAttemptStatusEl.textContent=text + (workload ? " " + workload : "");
}

function startRefresh(mode) {
  renderRefreshAttempt("Alpha Picks", {status:"pending"});
  quickBtn.disabled = true;
  fullBtn.disabled = true;
  backfillBtn.disabled = true;
  marketNewsBtn.disabled = true;
  if (marketNewsCatchupBtn) marketNewsCatchupBtn.disabled = true;
  var activeBtn = mode === "full" ? fullBtn : (mode === "backfill" ? backfillBtn : quickBtn);
  var originalText = activeBtn.textContent;
  activeBtn.textContent = mode === "full"
    ? "Scanning..."
    : (mode === "backfill" ? "Backfilling..." : "Refreshing...");
  progressEl.style.display = "block";
  progressEl.textContent = mode === "backfill" ? "Preparing backlog scan..." : "Opening SA page...";

  chrome.runtime.sendMessage({ action: "refresh", mode: mode }, function (result) {
    renderRefreshAttempt("Alpha Picks", result, chrome.runtime.lastError);
    quickBtn.disabled = false;
    fullBtn.disabled = false;
    backfillBtn.disabled = false;
    marketNewsBtn.disabled = false;
    if (marketNewsCatchupBtn) marketNewsCatchupBtn.disabled = false;
    activeBtn.textContent = originalText;
    progressEl.style.display = "none";

    chrome.storage.local.get("lastRefresh", function (data) {
      renderStatus(data.lastRefresh);
      loadReconciliationQueue();
    });
  });
}


function startMarketNewsRefresh(mode) {
  renderRefreshAttempt("Market News", {status:"pending"});
  mode = mode || "quick";
  quickBtn.disabled = true;
  fullBtn.disabled = true;
  backfillBtn.disabled = true;
  marketNewsBtn.disabled = true;
  if (marketNewsCatchupBtn) marketNewsCatchupBtn.disabled = true;
  var activeBtn = mode === "catchup" ? marketNewsCatchupBtn : marketNewsBtn;
  var originalText = activeBtn.textContent;
  activeBtn.textContent = mode === "catchup" ? "Catching Up..." : "Syncing News...";
  progressEl.style.display = "block";
  progressEl.textContent = mode === "catchup"
    ? "Opening market news for catchup..."
    : "Opening market news...";

  chrome.runtime.sendMessage({ action: "refresh_market_news", mode: mode }, function (result) {
    renderRefreshAttempt("Market News", result, chrome.runtime.lastError);
    quickBtn.disabled = false;
    fullBtn.disabled = false;
    backfillBtn.disabled = false;
    marketNewsBtn.disabled = false;
    if (marketNewsCatchupBtn) marketNewsCatchupBtn.disabled = false;
    activeBtn.textContent = originalText;
    progressEl.style.display = "none";

    chrome.storage.local.get("lastMarketNewsRefresh", function (data) {
      renderMarketNewsStatus(data.lastMarketNewsRefresh);
    });
  });
}

function sendRuntimeMessage(payload) {
  return new Promise(function (resolve) {
    chrome.runtime.sendMessage(payload, function (result) {
      if (chrome.runtime.lastError) {
        resolve({ status: "error", error_code: "extension_runtime_unavailable" });
        return;
      }
      resolve(result || { status: "error", error_code: "empty_extension_response" });
    });
  });
}

function initializePopupActionsAndRecovery() {
  sendRuntimeMessage({ action: "get_extension_action_limits" })
    .then(renderActionCatalog);
  Promise.all([
    sendRuntimeMessage({
      action: "market_news_recovery_preview",
      kind: "recorded_failures",
    }),
    sendRuntimeMessage({
      action: "market_news_recovery_preview",
      kind: "incident_window",
    }),
    sendRuntimeMessage({ action: "market_news_recovery_state" }),
    sendRuntimeMessage({ action: "market_news_recovery_preview", kind:"historical_gaps" }),
  ]).then(function (values) {
    recoveryPreviews.recorded_failures = normalizeRecoveryPreview(
      "recorded_failures", values[0]
    );
    latestIncidentPreview = normalizeRecoveryPreview(
      "incident_window", values[1]
    );
    recoveryPreviews.incident_window = latestIncidentPreview;
    var gaps = values[3] && values[3].gaps;
    for (var gap of (Array.isArray(gaps) ? gaps : [])) {
      var option = document.createElement("option");
      option.value = gap.source_run_ids.join(",");
      option.textContent = formatRecoveryDuration(gap) + ": " + formatRecoveryUtc(gap.start_at, true) + " to " + formatRecoveryUtc(gap.end_at, true);
      incidentScope.appendChild(option);
    }
    document.getElementById("incidentScopeStatus").textContent = !Array.isArray(gaps)
      ? "Earlier intervals unavailable." : gaps.length
      ? "Up to 8 gaps of at least 1 hour between successful syncs in the last 7 days, longest first. A gap is not proof of missing news."
      : "No gap of at least 1 hour between successful syncs in the last 7 days.";
    renderRecoveryEntryPoints();
    if (values[2] && values[2].status !== "error") {
      renderRecoveryState(values[2], false);
    }
    if (Array.isArray(gaps) && gaps.length && gaps[0].duration_seconds > 86400) {
      marketNewsRecoveryAdvanced.open = true;
    }
  });
}

function renderActionCatalog(response) {
  var catalog = SAExtensionPopupActions.buildCatalog(response || {});
  var byId = {};
  catalog.forEach(function (action) {
    byId[action.id] = action;
    var button = document.querySelector('[data-action-id="' + action.id + '"]');
    var description = document.getElementById("action-description-" + action.id);
    if (!button || !description) return;
    button.textContent = action.label;
    button.setAttribute("aria-describedby", description.id);
    description.textContent = action.description;
  });

  actionHelpBody.replaceChildren();
  catalog.forEach(function (action) {
    var row = document.createElement("tr");
    row.dataset.actionId = action.id;
    [action.label, action.scope, action.whenToUse, action.nonGuarantee].forEach(
      function (value) {
        var cell = document.createElement("td");
        cell.textContent = value;
        row.appendChild(cell);
      }
    );
    actionHelpBody.appendChild(row);
  });
}

function normalizeRecoveryPreview(kind, value) {
  if (!value || typeof value !== "object" || value.status === "error") {
    return {
      status: "error",
      kind: kind,
      can_start: false,
      target_count: 0,
      error_code: value && value.error_code,
    };
  }
  return value;
}

function renderRecoveryEntryPoints() {
  var recorded = recoveryPreviews.recorded_failures;
  var incident = recoveryPreviews.incident_window;
  var retryCount = recorded && Number.isInteger(recorded.target_count)
    ? recorded.target_count
    : 0;
  retryRecordedFailuresBtn.hidden = !(
    recorded && recorded.can_start === true && retryCount > 0
  );
  retryRecordedFailuresBtn.textContent = "Retry Recorded Failures (" + retryCount + ")";

  var incidentAvailable = !!(incident && incident.can_start === true);
  incidentRecoveryBtn.hidden = !incidentAvailable;
  incidentRecoveryBtn.disabled = !incidentAvailable;
  renderIncidentRecoveryPreview(incident);
  var beyondRoutine = isBeyondRoutineCatchup(incident);
  reviewRecoveryScopeBtn.hidden = !beyondRoutine;
  if (!activeRecoveryState) {
    if (recorded && recorded.status === "error" && incident && incident.status === "error") {
      setRecoveryStatus(
        "error",
        "Recovery state is unavailable. Open ArkScope System health for details.",
        false
      );
    } else if (retryCount > 0) {
      var retryText = retryCount + " recorded IDs; no time-window cutoff. " +
        "Retry only those known detail failures.";
      if (beyondRoutine) retryText += " " + formatRecoveryGapStatus(incident);
      setRecoveryStatus("partial", retryText, false);
    } else if (incidentAvailable) {
      setRecoveryStatus(
        "partial",
        beyondRoutine
          ? formatRecoveryGapStatus(incident)
          : "A bounded incident-recovery interval is available.",
        false
      );
    } else {
      setRecoveryStatus("empty", "No recovery work found.", false);
    }
  }

  if (beyondRoutine) {
    marketNewsRecoveryAdvanced.open = true;
    incidentRecoveryBtn.focus();
  }
}

function setRecoveryStatus(className, message, actionableFailure) {
  marketNewsRecoveryStatusEl.className = className;
  marketNewsRecoveryStatusEl.setAttribute("role", actionableFailure ? "alert" : "status");
  marketNewsRecoveryStatusEl.textContent = message;
}

function isBeyondRoutineCatchup(preview) {
  var interval = preview && preview.manifest && preview.manifest.interval;
  if (!preview || preview.can_start !== true || !interval) return false;
  var start = Date.parse(interval.start_at);
  var end = Date.parse(interval.end_at);
  return Number.isFinite(start) && Number.isFinite(end) && end - start > 24 * 60 * 60 * 1000;
}

function formatRecoveryUtc(value, compact) {
  var date = new Date(value);
  if (!Number.isFinite(date.getTime())) return "unknown time";
  var utc = date.toISOString().slice(0, 16).replace("T", " ");
  return compact ? utc.slice(5) : utc + " UTC";
}

function formatRecoveryDuration(interval) {
  var start = Date.parse(interval && interval.start_at);
  var end = Date.parse(interval && interval.end_at);
  if (!Number.isFinite(start) || !Number.isFinite(end) || end < start) {
    return "unknown duration";
  }
  var totalMinutes = Math.floor((end - start) / 60000);
  var hours = Math.floor(totalMinutes / 60);
  var minutes = totalMinutes % 60;
  return hours + "h " + minutes + "m";
}

function formatRecoveryGapStatus(preview) {
  var interval = preview && preview.manifest && preview.manifest.interval;
  if (!interval) return "A bounded incident-recovery interval is available.";
  return "Detected gap: " + formatRecoveryUtc(interval.start_at) + " to " +
    formatRecoveryUtc(interval.end_at) + " (" + formatRecoveryDuration(interval) + "). " +
    "Review recovery scope before starting.";
}

function renderIncidentRecoveryPreview(preview) {
  if (!marketNewsRecoveryPreviewEl) return;
  var interval = preview && preview.manifest && preview.manifest.interval;
  if (!preview || preview.status === "error") {
    marketNewsRecoveryPreviewEl.textContent =
      preview && preview.error_code === "historical_gap_unavailable"
        ? "That pair of successful syncs is no longer selectable in the past 7 days. No work has started."
        : "Incident-recovery preview is unavailable. No work has started.";
    return;
  }
  if (preview.can_start !== true || !interval) {
    marketNewsRecoveryPreviewEl.textContent =
      preview.error_code === "window_expired" ? "The last successful sync is older than 7 days. Its interval cannot be started."
        : "No incident-recovery scope is currently available.";
    return;
  }
  var targetCount = Number.isInteger(preview.target_count) ? preview.target_count : 0;
  var maxRounds = preview.discovery && Number.isInteger(
    preview.discovery.max_list_scroll_rounds
  ) ? preview.discovery.max_list_scroll_rounds : "an unavailable number of";
  var anchorText = preview.manifest.bounds && preview.manifest.bounds.depth_days
    ? "Both ends are successful syncs; later syncs will not move this interval."
    : interval.anchor_verified === true
    ? "The start is anchored to the latest derived-complete Market News run."
    : "No verified healthy anchor. This preview covers the last 167 hours, not a verified outage.";
  marketNewsRecoveryPreviewEl.textContent = "Attempt recovery: " +
    formatRecoveryUtc(interval.start_at) + " to " + formatRecoveryUtc(interval.end_at) +
    " (" + formatRecoveryDuration(interval) + "). " + targetCount +
    " known detail IDs. Missing metadata cannot be counted before discovery. " +
    "Metadata rediscovery is bounded to " + maxRounds + " list rounds. " + anchorText;
}

function renderRecoveryConfirmation(preview) {
  var interval = preview && preview.manifest && preview.manifest.interval;
  if (!interval) return;
  recoveryConfirmationEl.replaceChildren();
  recoveryConfirmationEl.hidden = false;
  recoveryConfirmationEl.setAttribute("role", "group");
  recoveryConfirmationEl.setAttribute("aria-label", "Confirm bounded Market News recovery");

  var message = document.createElement("p");
  var targetCount = Number.isInteger(preview.target_count) ? preview.target_count : 0;
  var maxRounds = preview.discovery && Number.isInteger(
    preview.discovery.max_list_scroll_rounds
  ) ? preview.discovery.max_list_scroll_rounds : 60;
  var bounds = preview.manifest.bounds || {};
  var perPass = Number.isInteger(bounds.detail_attempts_per_pass) ? bounds.detail_attempts_per_pass : 80;
  message.textContent = "Attempt " + formatRecoveryUtc(interval.start_at) + " to " +
    formatRecoveryUtc(interval.end_at) + ". This run has " + targetCount +
    " known detail IDs and also performs metadata discovery, with up to " +
    maxRounds + " list rounds. Each pass attempts at most " + perPass + " bodies. " +
    "For larger gaps, you may need to select Resume Active Repair more than once. " +
    "It does not guarantee that the source can expose the full interval.";

  var actions = document.createElement("div");
  actions.className = "recovery-actions";
  var confirmButton = document.createElement("button");
  confirmButton.type = "button";
  confirmButton.dataset.action = "confirm-recovery";
  confirmButton.textContent = "Start bounded recovery";
  var cancelButton = document.createElement("button");
  cancelButton.type = "button";
  cancelButton.textContent = "Cancel";
  actions.append(confirmButton, cancelButton);
  recoveryConfirmationEl.append(message, actions);

  cancelButton.addEventListener("click", function () {
    closeRecoveryConfirmation();
  });
  confirmButton.addEventListener("click", function () {
    recoveryConfirmationEl.hidden = true;
    startMarketNewsRecovery("incident_window", preview);
  });
  confirmButton.focus();
}

function closeRecoveryConfirmation() {
  recoveryConfirmationEl.hidden = true;
  recoveryConfirmationEl.replaceChildren();
  incidentRecoveryBtn.focus();
}

function startMarketNewsRecovery(kind, preview) {
  if (!preview || preview.can_start !== true) return Promise.resolve(null);
  return runRecoveryMessage({
    action: "market_news_recovery_start",
    kind: kind,
    manifest: preview.manifest,
    manifest_hash: preview.manifest_hash,
  });
}

function setRecoveryControlsDisabled(disabled) {
  [quickBtn, fullBtn, backfillBtn, marketNewsBtn, marketNewsCatchupBtn,
    retryRecordedFailuresBtn, incidentScope, incidentRecoveryBtn, resumeRecoveryBtn, cancelRecoveryBtn]
    .forEach(function (button) {
      if (button) button.disabled = disabled;
    });
}

function runRecoveryMessage(payload) {
  setRecoveryControlsDisabled(true);
  setRecoveryStatus(
    "partial",
    "Recovery is running. Closing this popup does not cancel it.",
    false
  );
  return sendRuntimeMessage(payload).then(function (result) {
    setRecoveryControlsDisabled(false);
    if (result && result.status !== "error") {
      renderRecoveryState(result, true);
    } else {
      setRecoveryStatus(
        "error",
        result && result.error_code === "window_expired"
          ? "The selected start is now older than 7 days. No new run was started."
          : "Recovery was not completed. Re-open the preview or check ArkScope System health.",
        true
      );
    }
    return result;
  });
}

function renderRecoveryState(state, announceActionable) {
  activeRecoveryState = state && typeof state === "object" ? state : null;
  if (!activeRecoveryState) return;
  var hash = typeof activeRecoveryState.manifest_hash === "string"
    ? activeRecoveryState.manifest_hash.slice(0, 12)
    : "unknown";
  var runId = Number.isInteger(activeRecoveryState.run_id)
    ? activeRecoveryState.run_id
    : "unknown";
  var isRunning = activeRecoveryState.status === "running";
  resumeRecoveryBtn.hidden = !isRunning;
  cancelRecoveryBtn.hidden = !isRunning;
  if (isRunning) {
    marketNewsRecoveryAdvanced.open = true;
    reviewRecoveryScopeBtn.hidden = true;
    setRecoveryStatus(
      "partial",
      "Run " + runId + " (manifest " + hash +
        ") is resumable. " + (Number.isInteger(activeRecoveryState.pending_detail_count)
          ? activeRecoveryState.pending_detail_count + " details remaining. " : "") +
        (activeRecoveryState.discovery_finished && activeRecoveryState.discovery && !activeRecoveryState.discovery.reached_interval_start
          ? "List scan ended short of the start; only remaining bodies will be attempted. "
          : activeRecoveryState.discovery && !activeRecoveryState.discovery.reached_interval_start
          ? "Interval coverage incomplete. " : "") + "Each pass attempts at most 80 details.",
      false
    );
    return;
  }
  var counts = activeRecoveryState.counts || {};
  var retryable = Number.isInteger(counts.failed_retryable) ? counts.failed_retryable : 0;
  var discovery = activeRecoveryState.discovery || {};
  var more = "";
  if (activeRecoveryState.manifest && activeRecoveryState.manifest.bounds && activeRecoveryState.manifest.bounds.depth_days) {
    var reasons = {source_bottom:"No older items appeared at the bottom", stable_no_growth:"The list stopped growing",
      elapsed_limit:"Time limit reached", round_limit:"Scroll limit reached", publication_time_uncertain:"Publication time unknown"};
    more = " New in interval: " + (discovery.newly_discovered_metadata_count || 0) + "; of these with bodies: " +
      (discovery.newly_discovered_detail_saved_count || 0) + ". Previously listed items with a newly available body: " +
      (discovery.existing_metadata_detail_saved_count || 0) + ". Uncertain at boundary: " +
      (discovery.boundary_unresolved_count || 0) + ".";
    if (!discovery.reached_interval_start) more += " Partial coverage: " + (reasons[discovery.stop_reason] || "scan incomplete") + ".";
    if (discovery.unresolved_interval) more += " Unverified: " + formatRecoveryUtc(discovery.unresolved_interval.start_at) +
      " to " + formatRecoveryUtc(discovery.unresolved_interval.end_at) + ".";
  }
  reviewRecoveryScopeBtn.hidden = true;
  setRecoveryStatus(
    retryable > 0 || activeRecoveryState.derived_outcome === "degraded" ? "partial" : "success",
    "Run " + runId + " (manifest " + hash +
      ") finished: " + (counts.repaired || 0) + " repaired, " +
      (counts.already_present || 0) + " already present, " +
      (counts.unavailable_at_source || 0) + " unavailable at source, " +
      retryable + " retryable." + more,
    retryable > 0 && announceActionable === true
  );
}

function commentProgressText(progress) {
  if (!progress || !Number.isSafeInteger(progress.pending_articles) || progress.pending_articles < 1) return "";
  var pending = progress.pending_articles;
  var saved = Number.isSafeInteger(progress.net_new_comments) ? progress.net_new_comments : 0;
  var stops = Array.isArray(progress.stop_reasons)
    ? progress.stop_reasons.map(SAExtensionPopupActions.commentStopLabel).join(", ") : "";
  return saved + " net new comment" + (saved === 1 ? "" : "s") + " stored; "
    + pending + " article" + (pending === 1 ? "" : "s") + " pending"
    + (stops ? " (" + stops + ")" : "") + ".";
}

function renderStructuredLastRun(summary, announceActionable) {
  if (!lastRunStatusEl) return;
  if (!summary || typeof summary !== "object") {
    lastRunStatusEl.className = "empty";
    lastRunStatusEl.setAttribute("role", "status");
    lastRunStatusEl.textContent = "No audited extension run yet.";
    return;
  }
  var outcome = SAExtensionPopupActions.outcomeLabel(summary.derived_outcome);
  if (summary.derived_outcome === "complete" && summary.comment_backlog) outcome = "Main sync complete";
  var commentProgress = commentProgressText(summary.comment_progress);
  if (summary.derived_outcome === "deferred" && commentProgress) outcome = "Partial; comments pending";
  var operation = summary.operation === "market_news_sync"
    ? "Market News"
    : summary.operation === "alpha_picks_sync"
      ? "Alpha Picks"
      : "Extension";
  var mode = typeof summary.mode === "string" && summary.mode
    ? " (" + summary.mode + ")"
    : "";
  var counts = summary.counts || {};
  var phaseComplete = Number.isInteger(counts.phase_complete) ? counts.phase_complete : 0;
  var phaseFailed = Number.isInteger(counts.phase_failed) ? counts.phase_failed : 0;
  var phaseSkipped = Number.isInteger(counts.phase_skipped) ? counts.phase_skipped : 0;
  var phaseDeferred = Number.isInteger(counts.phase_deferred) ? counts.phase_deferred : 0;
  var phaseTotal = phaseComplete + phaseFailed + phaseSkipped + phaseDeferred;
  var itemTotal = Number.isInteger(counts.item_total) ? counts.item_total : 0;
  var failures = Number.isInteger(counts.failed_retryable)
    ? counts.failed_retryable
    : Number.isInteger(counts.detail_failed)
      ? counts.detail_failed
      : 0;
  var pieces = [operation + mode + ": " + outcome + "."];
  if (summary.finished_at) pieces.push(formatRecoveryUtc(summary.finished_at) + ".");
  if (phaseTotal > 0) {
    pieces.push(phaseComplete + "/" + phaseTotal + " phases complete.");
  }
  if (itemTotal > 0) {
    pieces.push(itemTotal + " item" + (itemTotal === 1 ? "" : "s") + ".");
  }
  if (failures > 0) {
    pieces.push(failures + " detail failure" + (failures === 1 ? "" : "s") + " recorded.");
  }
  if (commentProgress) pieces.push(commentProgress);
  var backlog = commentBacklogText(summary.comment_backlog);
  if (backlog) pieces.push(backlog);
  if (summary.audit_state) {
    var audit = SAExtensionPopupActions.auditLabel(summary.audit_state);
    if (summary.audit_reason_code) {
      audit += ": " + SAExtensionPopupActions.reasonLabel(summary.audit_reason_code);
    }
    pieces.push(audit + ".");
  }
  lastRunStatusEl.className = summary.derived_outcome === "complete"
    ? "success"
    : summary.derived_outcome === "failed"
      ? "error"
      : "partial";
  var isActionable = summary.derived_outcome === "failed" ||
    summary.derived_outcome === "degraded" || summary.audit_state === "unavailable";
  lastRunStatusEl.setAttribute(
    "role",
    announceActionable === true && isActionable ? "alert" : "status"
  );
  lastRunStatusEl.textContent = pieces.join(" ");
}

function updateAlphaPicksAutoSyncSetting(payload, onDone) {
  chrome.runtime.sendMessage({
    action: "set_alpha_picks_auto_sync",
    enabled: !!payload.enabled,
    interval_minutes: payload.interval_minutes,
  }, function (result) {
    if (!result || result.status !== "ok") {
      progressEl.style.display = "block";
      progressEl.textContent = "Failed to update Alpha Picks auto-sync";
      progressEl.style.color = "#c62828";
      if (onDone) onDone(result);
      return;
    }
    alphaPicksAutoSyncInterval.value = String(result.interval_minutes);
    alphaPicksAutoSyncInterval.setAttribute("data-last-value", String(result.interval_minutes));
    progressEl.style.display = "block";
    progressEl.style.color = "#666";
    progressEl.textContent = result.enabled
      ? "Alpha Picks auto-sync enabled (" + formatAutoSyncIntervalLabel(result.interval_minutes) + ")"
      : "Alpha Picks auto-sync disabled";
    if (onDone) onDone(result);
  });
}

function updateMarketNewsAutoSyncSetting(payload, onDone) {
  chrome.runtime.sendMessage({
    action: "set_market_news_auto_sync",
    enabled: !!payload.enabled,
    interval_minutes: payload.interval_minutes,
  }, function (result) {
    if (!result || result.status !== "ok") {
      progressEl.style.display = "block";
      progressEl.textContent = "Failed to update auto-sync setting";
      progressEl.style.color = "#c62828";
      if (onDone) onDone(result);
      return;
    }
    var intervalSetting = result.interval_setting != null
      ? String(result.interval_setting)
      : normalizeMarketNewsAutoSyncIntervalValue(payload.interval_minutes);
    marketNewsAutoSyncInterval.value = intervalSetting;
    marketNewsAutoSyncInterval.setAttribute("data-last-value", intervalSetting);
    progressEl.style.display = "block";
    progressEl.style.color = "#666";
    progressEl.textContent = result.enabled
      ? "Market News auto-sync enabled (" + (result.interval_label || formatAutoSyncIntervalLabel(result.interval_minutes)) + ")"
      : "Market News auto-sync disabled";
    renderMarketNewsAutoSyncResolved(result.interval_setting, result.enabled);
    if (onDone) onDone(result);
  });
}

function normalizeAlphaPicksAutoSyncIntervalValue(value) {
  var allowed = { "15": true, "30": true, "60": true };
  var normalized = String(value || ALPHA_PICKS_AUTO_SYNC_DEFAULT_INTERVAL);
  if (!allowed[normalized]) return ALPHA_PICKS_AUTO_SYNC_DEFAULT_INTERVAL;
  return normalized;
}

function normalizeMarketNewsAutoSyncIntervalValue(value) {
  var allowed = { "5": true, "15": true, "60": true, "auto": true };
  var normalized = String(value || MARKET_NEWS_AUTO_SYNC_DEFAULT_INTERVAL);
  if (!allowed[normalized]) return MARKET_NEWS_AUTO_SYNC_DEFAULT_INTERVAL;
  return normalized;
}

function formatAutoSyncIntervalLabel(intervalMinutes) {
  if (String(intervalMinutes) === MARKET_NEWS_AUTO_SYNC_AUTO_VALUE) {
    return "auto";
  }
  var mins = parseInt(intervalMinutes, 10);
  if (mins === 60) return "every 60 min";
  return "every " + mins + " min";
}

function renderMarketNewsAutoSyncResolved(intervalSetting, enabled) {
  if (!marketNewsAutoSyncResolvedEl) return;
  var normalizedSetting = normalizeMarketNewsAutoSyncIntervalValue(
    intervalSetting != null ? intervalSetting : marketNewsAutoSyncInterval.value
  );
  var isEnabled = enabled != null ? !!enabled : !!marketNewsAutoSyncToggle.checked;
  if (!isEnabled) {
    marketNewsAutoSyncResolvedEl.textContent = "Market News auto-sync is disabled.";
    return;
  }

  if (normalizedSetting !== MARKET_NEWS_AUTO_SYNC_AUTO_VALUE) {
    marketNewsAutoSyncResolvedEl.textContent =
      "Current Market News cadence: " + formatAutoSyncIntervalLabel(normalizedSetting) + ".";
    return;
  }

  var schedule = getMarketNewsAutoSyncSchedule(nowDate());
  marketNewsAutoSyncResolvedEl.textContent =
    "Auto currently resolves to " + formatAutoSyncIntervalLabel(schedule.intervalMinutes) +
    " (" + schedule.timeLabel + " ET).";
}

function getMarketNewsAutoSyncSchedule(now) {
  var parts = getNewYorkTimeParts(now || nowDate());
  var totalMinutes = (parts.hour * 60) + parts.minute;
  var windows = parts.weekday === "Sat" || parts.weekday === "Sun"
    ? MARKET_NEWS_AUTO_SYNC_WINDOWS_ET.weekend
    : MARKET_NEWS_AUTO_SYNC_WINDOWS_ET.weekday;
  var resolvedMinutes = resolveMarketNewsAutoSyncInterval(windows, totalMinutes);

  return {
    intervalMinutes: resolvedMinutes,
    timeLabel: parts.weekday + " " + formatHourMinute(parts.hour, parts.minute),
  };
}

function resolveMarketNewsAutoSyncInterval(windows, totalMinutes) {
  for (var i = 0; i < windows.length; i++) {
    var window = windows[i];
    if (totalMinutes >= window.start && totalMinutes < window.end) {
      return window.interval;
    }
  }
  return parseInt(MARKET_NEWS_AUTO_SYNC_DEFAULT_INTERVAL, 10);
}

function getNewYorkTimeParts(now) {
  var formatter = new Intl.DateTimeFormat("en-US", {
    timeZone: "America/New_York",
    weekday: "short",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  });
  var parts = formatter.formatToParts(now || nowDate());
  var out = { weekday: "", hour: 0, minute: 0 };
  for (var i = 0; i < parts.length; i++) {
    var part = parts[i];
    if (part.type === "weekday") out.weekday = part.value;
    if (part.type === "hour") out.hour = parseInt(part.value, 10) || 0;
    if (part.type === "minute") out.minute = parseInt(part.value, 10) || 0;
  }
  return out;
}

function formatHourMinute(hour, minute) {
  var hh = String(hour).padStart(2, "0");
  var mm = String(minute).padStart(2, "0");
  return hh + ":" + mm;
}

function nowDate() {
  return new Date();
}

setInterval(function () {
  renderMarketNewsAutoSyncResolved();
}, 60000);

function sendReconciliationNative(payload) {
  // Keep native consent in the background when the action popup loses focus.
  return sendRuntimeMessage({action:"reconciliation_native_request", payload:payload});
}

function renderReconciliationQueue(queue) {
  ArkScopeReconciliationUI.renderQueue(reconciliationQueueEl, queue, {
    onUseCandidate: function (payload) {
      return sendReconciliationNative(Object.assign(
        { action: "accept_reconciliation_link" }, payload
      ));
    },
    onRejectCandidate: function (payload) {
      return sendReconciliationNative(Object.assign(
        { action: "reject_reconciliation_candidate" }, payload
      ));
    },
    onChanged: function () {
      loadReconciliationQueue();
    },
  });
}

function loadReconciliationQueue() {
  return sendReconciliationNative({ action: "get_reconciliation_queue", limit: 50 })
    .then(function (result) {
      if (result && result.status === "ok" && Array.isArray(result.events)) {
        lastReconciliationQueue = {
          events: result.events,
          total: Number.isInteger(result.total) ? result.total : result.events.length,
        };
        reconciliationErrorEl.hidden = true;
        reconciliationErrorEl.textContent = "";
        renderReconciliationQueue(lastReconciliationQueue);
        return lastReconciliationQueue;
      }
      reconciliationErrorEl.hidden = false;
      reconciliationErrorEl.textContent = "Unable to update article link review. Try again.";
      if (lastReconciliationQueue) renderReconciliationQueue(lastReconciliationQueue);
      return null;
    });
}

function renderManualConfirmations(confirmations) {
  manualConfirmationEl.replaceChildren();
  (confirmations || []).forEach(function (item) {
    var row = document.createElement("div");
    row.className = "reconciliation-confirmation";
    var warning = document.createElement("div");
    warning.className = "reconciliation-warning";
    warning.textContent = item.symbol + " needs another confirmation because of its article date or existing link";
    var actions = document.createElement("div");
    actions.className = "reconciliation-confirm-actions";
    var confirmButton = document.createElement("button");
    confirmButton.type = "button";
    confirmButton.className = "reconciliation-confirm";
    confirmButton.textContent = "Use anyway";
    var cancelButton = document.createElement("button");
    cancelButton.type = "button";
    cancelButton.className = "reconciliation-cancel";
    cancelButton.textContent = "Cancel";
    actions.append(confirmButton, cancelButton);
    row.append(warning, actions);
    manualConfirmationEl.appendChild(row);

    cancelButton.addEventListener("click", function () {
      row.remove();
    });
    confirmButton.addEventListener("click", function () {
      confirmButton.disabled = true;
      sendReconciliationNative({
        action: "accept_reconciliation_link",
        lineage_id: item.lineage_id,
        role: item.role,
        event_anchor_date: item.event_anchor_date,
        article_id: item.article_id,
        article_url: item.url,
        replace_link_id: item.replace_link_id,
        confirm_warnings: true,
      }).then(function (result) {
        if (result && result.status === "ok") {
          row.remove();
          loadReconciliationQueue();
          return;
        }
        confirmButton.disabled = false;
        progressEl.style.display = "block";
        progressEl.style.color = "#c62828";
        progressEl.textContent = "Confirmation failed. Try again.";
      });
    });
  });
}

manualBtn.addEventListener("click", function () {
  var parsed = ArkScopeReconciliationUI.parseAdvancedLines(manualInput.value);
  if (parsed.errors.length > 0 || parsed.items.length === 0) {
    progressEl.style.display = "block";
    progressEl.style.color = "#c62828";
    progressEl.textContent = parsed.errors.length > 0
      ? "Line " + parsed.errors[0].line + " has invalid format"
      : "Enter at least one complete event";
    return;
  }

  manualBtn.disabled = true;
  manualBtn.textContent = "Fetching...";
  progressEl.style.display = "block";
  chrome.runtime.sendMessage({ action: "manual_fetch", items: parsed.items }, function (result) {
    manualBtn.disabled = false;
    manualBtn.textContent = "Fetch and review";
    progressEl.style.display = "block";
    var confirmations = result && Array.isArray(result.confirmation_required)
      ? result.confirmation_required
      : [];
    renderManualConfirmations(confirmations);
    if (confirmations.length > 0) {
      progressEl.textContent = "Article fetched; confirm the link";
      progressEl.style.color = "#e65100";
    } else if (result && result.fetched > 0) {
      var commentProgress = commentProgressText(result.comment_progress);
      progressEl.textContent = "Fetched " + result.fetched + " article" +
        (result.fetched === 1 ? "" : "s") +
        (result.failed > 0 ? "; " + result.failed + " failed" : "") +
        (commentProgress ? ". Partial: " + commentProgress : "");
      progressEl.style.color = commentProgress || result.failed > 0 ? "#e65100" : "#2e7d32";
      manualInput.value = "";
      chrome.storage.local.remove("manualDraft");
    } else if (result && result.failed > 0) {
      progressEl.textContent = result.failed + " article" +
        (result.failed === 1 ? " could" : "s could") + " not be fetched or linked";
      progressEl.style.color = "#c62828";
    } else {
      progressEl.textContent = "No valid articles to process. Check the input.";
      progressEl.style.color = "#e65100";
    }
    loadReconciliationQueue();
    chrome.storage.local.get("lastRefresh", function (data) {
      renderStatus(data.lastRefresh);
    });
  });
});

// Listen for progress updates from background
chrome.runtime.onMessage.addListener(function (msg) {
  if (msg.type === "progress") {
    progressEl.textContent = msg.text;
  }
});

chrome.storage.onChanged.addListener(function (changes, areaName) {
  if (areaName !== "local") return;
  var routineChanges = {};
  routineSettingKeys.forEach(function(key) {if(changes[key])routineChanges[key]=changes[key].newValue;});
  if(Object.keys(routineChanges).length)renderRoutineSettings(routineChanges);
  if (changes.lastCompanyCapture) {
    renderCompanyCapture(changes.lastCompanyCapture.newValue);
  }
  if (changes.lastRefresh) {
    renderStatus(changes.lastRefresh.newValue);
    loadReconciliationQueue();
  }
  if (changes.lastMarketNewsRefresh) {
    renderMarketNewsStatus(changes.lastMarketNewsRefresh.newValue);
  }
  if (changes[EXTENSION_LAST_RUN_STORAGE_KEY]) {
    renderStructuredLastRun(changes[EXTENSION_LAST_RUN_STORAGE_KEY].newValue, true);
  }
});

function renderMarketNewsStatus(lastMarketNewsRefresh) {
  if (!marketNewsStatusEl) return;
  if (!lastMarketNewsRefresh) {
    marketNewsStatusEl.className = "empty";
    marketNewsStatusEl.textContent = "Market News: not synced yet.";
    return;
  }
  var ts = lastMarketNewsRefresh.batch_ts;
  var timeStr = ts ? new Date(ts).toLocaleString() : "unknown";
  var result = lastMarketNewsRefresh.result || {};
  var modeLabel = "";
  if (lastMarketNewsRefresh.mode === "catchup") modeLabel = " (catchup)";
  else if (lastMarketNewsRefresh.mode === "full") modeLabel = " (full)";
  else if (lastMarketNewsRefresh.mode === "backfill") modeLabel = " (backfill)";
  else if (lastMarketNewsRefresh.mode === "quick") modeLabel = " (quick)";
  if (result.status === "ok") {
    marketNewsStatusEl.className = "success";
    var detailSuffix = "";
    if (typeof result.detail_fetched === "number") {
      detailSuffix = ", " + result.detail_fetched + " detail fetched";
    }
    marketNewsStatusEl.textContent = "Last stored Market News" + modeLabel + ": " + (result.saved || 0) + " saved / " + (result.count || 0) + " scraped" + detailSuffix + " (" + timeStr + ")";
  } else {
    marketNewsStatusEl.className = "error";
    marketNewsStatusEl.textContent = "Market News" + modeLabel +
      " needs attention (" + timeStr + "). See the audited run status below.";
  }
}

function renderStatus(lastRefresh) {
  if (!lastRefresh) {
    statusEl.className = "empty";
    statusEl.textContent = "No data yet. Click a button below.";
    return;
  }

  var ts = lastRefresh.batch_ts;
  var current = lastRefresh.current;
  var closed = lastRefresh.closed;
  var timeStr = ts ? new Date(ts).toLocaleString() : "unknown";
  var modeLabel = " (quick)";
  if (lastRefresh.mode === "full") modeLabel = " (full scan)";
  if (lastRefresh.mode === "backfill") modeLabel = " (deep backfill)";

  var currentOk = current && current.status === "ok" && current.recorded_failure !== true;
  var closedOk = closed && closed.status === "ok" && closed.recorded_failure !== true;
  var commentProgress = commentProgressText(lastRefresh.details && lastRefresh.details.comment_progress);

  statusEl.textContent = "";

  if (currentOk && closedOk) {
    statusEl.className = commentProgress ? "partial" : "success";
    statusEl.append(
      document.createTextNode((commentProgress ? "Partial Alpha Picks refresh: " : "Last stored Alpha Picks refresh: ") + timeStr + modeLabel),
      document.createElement("br"),
      document.createTextNode(
        "Current: " + current.count + " picks | Closed: " + closed.count + " picks"
      )
    );
  } else if (currentOk || closedOk) {
    statusEl.className = "partial";
    var ok = currentOk ? "current" : "closed";
    var fail = currentOk ? "closed" : "current";
    var okCount = (currentOk ? current : closed).count;
    statusEl.append(
      document.createTextNode("Partial refresh: " + timeStr + modeLabel),
      document.createElement("br"),
      document.createTextNode(
        ok + ": " + okCount + " picks | " + fail +
        ": needs attention. See the audited run status below."
      )
    );
  } else if (current || closed) {
    statusEl.className = "error";
    statusEl.append(
      document.createTextNode("Failed: " + timeStr),
      document.createElement("br"),
      document.createTextNode("Alpha Picks refresh needs attention. See the audited run status below.")
    );
  } else {
    statusEl.className = "empty";
    statusEl.textContent = "No data yet. Click a button below.";
    return;
  }

  // Articles + details results (v3 format)
  var details = lastRefresh.details;
  if (details) {
    if (details.error) {
      statusEl.append(
        document.createElement("br"),
        document.createTextNode("Articles: needs attention. See the audited run status below.")
      );
    } else {
      var parts = [];
      if (details.articles_saved > 0) parts.push(details.articles_saved + " recent articles scanned");
      if (details.fetched > 0) parts.push(details.fetched + " content fetched");
      if (details.comments_refreshed > 0) {
        var refreshedLabel = details.comments_refreshed === 1
          ? " article comments rescanned"
          : " articles' comments rescanned";
        parts.push(details.comments_refreshed + refreshedLabel);
      }
      if ((details.net_new_comments || 0) > 0) {
        var newCommentsLabel = details.net_new_comments === 1
          ? " net new comment stored"
          : " net new comments stored";
        parts.push(details.net_new_comments + newCommentsLabel);
      }
      if (details.failed > 0) parts.push(details.failed + " failed");
      var detailLine = "Articles: " + (parts.length > 0 ? parts.join(", ") : "No new captures reported");
      statusEl.append(document.createElement("br"), document.createTextNode(detailLine));
      if (commentProgress) statusEl.append(document.createElement("br"), document.createTextNode(commentProgress));
    }

    var workload=quickWorkloadText(details.quick_workload);
    var backlog=commentBacklogText(details.comment_backlog);
    if(backlog)statusEl.append(document.createElement("br"), document.createTextNode(backlog));
    if(workload)statusEl.append(document.createElement("br"), document.createTextNode(workload));

    if (Number.isInteger(details.review_required) && details.review_required > 0) {
      statusEl.append(
        document.createElement("br"),
        document.createTextNode("Article links: " + details.review_required + " unlinked event roles; review optional")
      );
    }
  }
}
