// @vitest-environment jsdom

import { createInstance } from "i18next";
import { describe, expect, it } from "vitest";

import { initializeI18n } from "./i18n/resources";
import { displaySAExtensionSegments } from "./saExtensionHealthDisplay";
import { formatSystemTimestamp } from "./timeDisplay";
import type { SAExtensionDiagnosticEntry, SAExtensionDiagnosticReason, SAExtensionHealthSegment } from "./api";

type Locale = "zh-Hant" | "en";

function settingsT(locale: Locale) {
  const instance = createInstance();
  initializeI18n(instance, locale);
  return instance.getFixedT(locale, "settings");
}

const seg = (key: string, state: SAExtensionHealthSegment["state"], detail = "detail"): SAExtensionHealthSegment => ({
  key,
  state,
  detail,
});

describe("displaySAExtensionSegments", () => {
  it.each([
    ["en", "SA collection stopped; recovery required", "Task started", "Recovery detected"],
    ["zh-Hant", "SA 擷取已停止，需要復原", "任務開始", "偵測到需復原"],
  ] as const)("shows stopped acquisition and distinct timestamps in %s", (locale, recovery, started, detected) => {
    const row = displaySAExtensionSegments([{
      key: "acquisition", state: "fail", code: "collector_recovery_required",
      occurred_at: "2026-10-06T02:00:00.225359Z", recovery_since: "2026-10-06T02:05:00Z",
      operation: "alpha_picks_comment_repair", detail: "PRIVATE_DETAIL",
    }], settingsT(locale), true)[0];
    expect(row.tone).toBe("fail");
    expect(row.copy).toContain(recovery);
    expect(row.copy).toContain("Alpha Picks");
    expect(row.copy).toContain(`${started} ${formatSystemTimestamp("2026-10-06T02:00:00.225359Z")}`);
    expect(row.copy).toContain(`${detected} ${formatSystemTimestamp("2026-10-06T02:05:00Z")}`);
    expect(row.showDetail).toBe(true);
    expect(JSON.stringify(row)).not.toMatch(/Waiting to capture|currently unavailable|等待擷取|目前無法確認|PRIVATE_DETAIL/);
  });

  it("does not echo unrecognized recovery operations or malformed timestamps", () => {
    const row = displaySAExtensionSegments([{
      key: "acquisition", state: "fail", code: "collector_recovery_required",
      operation: "PRIVATE_OPERATION", occurred_at: "PRIVATE_START", recovery_since: "PRIVATE_DETECTION",
    }], settingsT("en"), true)[0];
    expect(row.copy).toContain("SA collection stopped; recovery required");
    expect(JSON.stringify(row)).not.toMatch(/PRIVATE_|Task started|Recovery detected/);
  });

  it.each(["failed", "deferred"] as const)("renders the recovery phase in %s capture history", (outcome) => {
    const segment: SAExtensionHealthSegment = {
      key: "telemetry_last", state: outcome === "failed" ? "fail" : "warn", code: `capture_${outcome}`, outcome,
      deferred_reason: "collector_recovery_required", diagnostics_status: "absent",
    };
    for (const [locale, reason] of [
      ["en", "SA collection stopped; recovery required"], ["zh-Hant", "SA 擷取已停止，需要復原"],
    ] as const) {
      const row = displaySAExtensionSegments([segment], settingsT(locale), true)[0];
      expect(row.copy).toContain(reason);
      expect(JSON.stringify(row)).not.toMatch(/Unclassified failure|未分類失敗|PRIVATE_MESSAGE/);
      if (outcome === "deferred") expect(row.copy).not.toMatch(/Waiting to capture|等待擷取/);
    }
  });

  it.each(["TypeError", "NetworkError", "DOMException"])("shows safe error type %s separately from raw messages", (errorType) => {
    const segment = {
      key: "telemetry_last", state: "warn", code: "capture_degraded", outcome: "degraded",
      diagnostics_status: "recorded",
      diagnostics: [{
        occurred_at: "2026-09-25T14:00:00+00:00", stage: "script_injection",
        reason_code: "unknown_failure", target_kind: "market_news_detail",
        retryable: true, attempt_count: 1, error_type: errorType, message: "PRIVATE_MESSAGE",
      }],
    } as SAExtensionHealthSegment;
    for (const locale of ["en", "zh-Hant"] as const) {
      const row = displaySAExtensionSegments([segment], settingsT(locale), true)[0];
      expect(row.copy).toContain(errorType);
      expect(row.diagnostic).toContain(errorType);
      expect(JSON.stringify(row)).not.toContain("PRIVATE_MESSAGE");
      segment.diagnostics![0] = { ...segment.diagnostics![0], error_type: "TypeError api_key=sk-PRIVATE_NAME" } as unknown as SAExtensionDiagnosticEntry;
      expect(JSON.stringify(displaySAExtensionSegments([segment], settingsT(locale), true)))
        .not.toContain("PRIVATE_NAME");
      segment.diagnostics![0] = { ...segment.diagnostics![0], error_type: errorType } as SAExtensionDiagnosticEntry;
    }
  });
  it.each([
    ["sa_article_body_missing", "Article text is missing", "未取得文章正文"],
    ["sa_article_body_comment_thread", "Captured comments instead of article text", "取得的是留言，不是文章正文"],
    ["sa_article_body_disclosure_only", "Only disclosures were captured", "僅取得免責聲明"],
    ["sa_article_body_metadata_only", "Only title and metadata were captured", "僅取得標題與文章資訊"],
  ] as const)("preserves body quality cause %s in both locales", (reason, en, zh) => {
    const segment: SAExtensionHealthSegment = {
      key: "telemetry_last", state: "warn", code: "capture_failed", outcome: "failed",
      diagnostics_status: "recorded",
      diagnostics: [{
        occurred_at: "2026-09-25T14:00:00+00:00", stage: "content_parse",
        reason_code: reason satisfies SAExtensionDiagnosticReason, target_kind: "article_detail",
        target_ref: "123", retryable: true, attempt_count: 1,
      }],
    };
    expect(displaySAExtensionSegments([segment], settingsT("en"))[0].copy).toContain(en);
    expect(displaySAExtensionSegments([segment], settingsT("zh-Hant"))[0].copy).toContain(zh);
  });
  it.each(["login_required", "access_restricted", "human_verification_required", "rate_limited"])("names acquisition restriction %s without a generic warning", (code) => {
    const row = displaySAExtensionSegments([{ key: "acquisition", state: "warn", code }], settingsT("en"))[0];
    expect(row.label).toBe("Acquisition access");
    expect(row.copy).not.toContain("currently unavailable");
  });
  it("shows deferred capture as waiting, not successful or failed", () => {
    const segment: SAExtensionHealthSegment = { key: "telemetry_last", state: "warn", code: "capture_deferred" };
    const en = displaySAExtensionSegments([segment], settingsT("en"))[0];
    const zh = displaySAExtensionSegments([segment], settingsT("zh-Hant"))[0];
    expect(en.tone).toBe("warn");
    expect(en.copy).toContain("Waiting to capture");
    expect(zh.copy).toContain("等待擷取");
  });

  it.each([1, 2])("separates main sync completion from %i pending comment repairs in both locales", (pending) => {
    const segment: SAExtensionHealthSegment = {
      key: "telemetry_last", state: "warn", code: "comment_backlog_pending", outcome: "complete",
      job_name: "sa_alpha_picks_refresh", occurred_at: "2026-10-01T15:35:00Z",
      counts: { item_total: 4, repaired: 4, failed_retryable: 0 },
      comment_backlog: { pending_articles: pending, recovery_mode: "backfill" },
      detail: "PLANTED_RAW_BACKLOG_MESSAGE",
    };
    for (const [locale, complete, repairs, unverified] of [
      ["en", "Main sync complete", `${pending} ${pending === 1 ? "article" : "articles"} with comment repair pending`, "Total comment coverage unverified"],
      ["zh-Hant", "主要同步完成", `${pending} 篇文章留言待修復`, "全部留言涵蓋範圍尚未確認"],
    ] as const) {
      const row = displaySAExtensionSegments([segment], settingsT(locale))[0];
      expect(row.tone).toBe("warn");
      expect(row.copy).toContain("Alpha Picks");
      expect(row.copy).toContain(complete);
      expect(row.copy).toContain(repairs);
      expect(row.copy).toContain(unverified);
      expect(row.copy).toContain(locale === "en" ? "4 completed" : "4 筆完成");
      expect(row.copy).not.toMatch(/currently unavailable|PLANTED_RAW_BACKLOG_MESSAGE|comment_backlog_pending/);
    }
  });

  it.each([
    undefined, null, [], "PLANTED_RAW_BACKLOG",
    { pending_articles: 0, recovery_mode: "backfill" },
    { pending_articles: -1, recovery_mode: "backfill" },
    { pending_articles: 1.5, recovery_mode: "backfill" },
    { pending_articles: true, recovery_mode: "backfill" },
    { pending_articles: "2", recovery_mode: "backfill" },
    { pending_articles: NaN, recovery_mode: "backfill" },
    { pending_articles: Infinity, recovery_mode: "backfill" },
    { pending_articles: Number.MAX_SAFE_INTEGER + 1, recovery_mode: "backfill" },
    { pending_articles: 1, recovery_mode: "quick" },
    { pending_articles: 1 },
    { pending_articles: 1, recovery_mode: "backfill", message: "PLANTED_RAW_BACKLOG" },
  ])("rejects malformed backlog without inventing completion: %j", (backlog) => {
    for (const [locale, fallback] of [
      ["en", "Status details are currently unavailable"],
      ["zh-Hant", "狀態細節目前無法確認"],
    ] as const) {
      const row = displaySAExtensionSegments([{
        key: "telemetry_last", state: "warn", code: "comment_backlog_pending", outcome: "complete",
        job_name: "sa_alpha_picks_refresh", comment_backlog: backlog,
        counts: { stored_comments: 435, provider_comments: 336 },
      } as unknown as SAExtensionHealthSegment], settingsT(locale))[0];
      expect(row.tone).toBe("warn");
      expect(row.copy).toContain(fallback);
      expect(row.copy).not.toMatch(/Main sync complete|主要同步完成|435|336|PLANTED_RAW_BACKLOG/);
    }
  });

  it.each([
    { outcome: "failed" },
    { outcome: "deferred" },
    { job_name: "sa_market_news_refresh" },
  ] as const)("does not invent main completion from inconsistent backlog context: %j", (change) => {
    const row = displaySAExtensionSegments([{
      key: "telemetry_last", state: "warn", code: "comment_backlog_pending", outcome: "complete",
      job_name: "sa_alpha_picks_refresh", comment_backlog: { pending_articles: 2, recovery_mode: "backfill" },
      ...change,
    }], settingsT("en"))[0];
    expect(row.copy).not.toContain("Main sync complete");
    expect(row.copy).toContain("Status details are currently unavailable");
  });

  it("never promotes a backlog warning to a healthy tone", () => {
    const row = displaySAExtensionSegments([{
      key: "telemetry_last", state: "ok", code: "comment_backlog_pending", outcome: "complete",
      job_name: "sa_alpha_picks_refresh", comment_backlog: { pending_articles: 2, recovery_mode: "backfill" },
    }], settingsT("en"))[0];
    expect(row.tone).toBe("warn");
  });

  it("preserves failure severity without claiming main completion for a contradictory backlog code", () => {
    const segment: SAExtensionHealthSegment = {
      key: "telemetry_last", state: "fail", code: "comment_backlog_pending", outcome: "complete",
      job_name: "sa_alpha_picks_refresh", comment_backlog: { pending_articles: 2, recovery_mode: "backfill" },
    };
    for (const [locale, repairs, unknown] of [
      ["en", "2 articles with comment repair pending", "Status details are currently unavailable"],
      ["zh-Hant", "2 篇文章留言待修復", "狀態細節目前無法確認"],
    ] as const) {
      const row = displaySAExtensionSegments([segment], settingsT(locale))[0];
      expect(row.tone).toBe("fail");
      expect(row.copy).toContain(repairs);
      expect(row.copy).toContain(unknown);
      expect(row.copy).not.toMatch(/Main sync complete|主要同步完成/);
    }
  });

  it.each(["deferred", "degraded", "failed"] as const)("preserves %s selected-scan progress beside the independent backlog", (outcome) => {
    const segment: SAExtensionHealthSegment = {
      key: "telemetry_last", state: outcome === "failed" ? "fail" : "warn", code: `capture_${outcome}`, outcome,
      job_name: "sa_alpha_picks_refresh",
      comment_progress: { pending_articles: 1, net_new_comments: 38, stop_reasons: ["timeout"] },
      comment_backlog: { pending_articles: 7, recovery_mode: "backfill" },
    };
    for (const [locale, saved, selected, repairs] of [
      ["en", "38 net new comments stored", "1 article pending", "7 articles with comment repair pending"],
      ["zh-Hant", "已儲存 38 則新留言", "1 篇文章待續抓", "7 篇文章留言待修復"],
    ] as const) {
      const row = displaySAExtensionSegments([segment], settingsT(locale))[0];
      expect(row.tone).toBe(segment.state);
      expect(row.copy).toContain(saved);
      expect(row.copy).toContain(selected);
      expect(row.copy).toContain(repairs);
      expect(row.copy).not.toMatch(/Main sync complete|主要同步完成/);
      expect(row.statusLabel).toBe(outcome === "deferred" ? locale === "en" ? "Partial" : "部分完成" : undefined);
    }
  });

  it.each([0, 38])("shows %i saved comments as partial pending work in both locales", (saved) => {
    const segment: SAExtensionHealthSegment = {
      key: "telemetry_last", state: "warn", code: "capture_deferred", outcome: "deferred",
      job_name: "sa_alpha_picks_refresh",
      counts: { phase_complete: 3, phase_deferred: 1 },
      comment_progress: { pending_articles: 1, net_new_comments: saved, stop_reasons: ["timeout"] },
    };
    for (const [locale, label, partial, progress, pending, stop, waiting] of [
      ["en", "Partial", "Partial capture; comments pending", `${saved} net new comments stored`, "1 article pending", "Time budget reached", "Waiting to capture"],
      ["zh-Hant", "部分完成", "擷取部分完成；留言仍待續抓", `已儲存 ${saved} 則新留言`, "1 篇文章待續抓", "已達時間上限", "等待擷取"],
    ] as const) {
      const row = displaySAExtensionSegments([segment], settingsT(locale))[0];
      expect(row.tone).toBe("warn");
      expect(row.statusLabel).toBe(label);
      expect(row.copy).toContain(partial);
      expect(row.copy).toContain(progress);
      expect(row.copy).toContain(pending);
      expect(row.copy).toContain(stop);
      expect(row.copy).not.toContain(waiting);
      expect(row.copy).not.toContain("timeout");
    }
  });

  it.each([
    ["timeout", "Time budget reached", "已達時間上限"],
    ["max_scrolls", "Scroll budget reached", "已達捲動次數上限"],
    ["controls_unresolved", "Unresolved controls", "仍有未解決的控制項"],
    ["stable_bottom", "Backfill still pending after stable bottom", "已到穩定底部，仍有待補抓留言"],
    ["unknown", "Stop reason unavailable", "無法確認停止原因"],
  ] as const)("localizes partial comment stop %s without exposing protocol codes", (reason, en, zh) => {
    const segment: SAExtensionHealthSegment = {
      key: "telemetry_last", state: "warn", code: "capture_deferred", outcome: "deferred",
      comment_progress: { pending_articles: 2, net_new_comments: 1, stop_reasons: [reason] },
    };
    const enRow = displaySAExtensionSegments([segment], settingsT("en"))[0];
    const zhRow = displaySAExtensionSegments([segment], settingsT("zh-Hant"))[0];
    expect(enRow.copy).toContain(en);
    expect(enRow.copy).toContain("1 net new comment stored");
    expect(enRow.copy).toContain("2 articles pending");
    expect(zhRow.copy).toContain(zh);
    expect(zhRow.copy).toContain("2 篇文章待續抓");
  });

  it.each([
    ["failed", "fail", "database_write_failed", "Capture failed", "Local database write failed", "擷取失敗", "本機資料庫寫入失敗"],
    ["degraded", "warn", "comment_scan_failed", "Capture degraded", "Comment scan failed", "擷取部分完成", "留言掃描失敗"],
  ] as const)("retains %s and its cause alongside saved progress", (outcome, tone, reason, en, enCause, zh, zhCause) => {
    const segment: SAExtensionHealthSegment = {
      key: "telemetry_last", state: tone, code: `capture_${outcome}`, outcome,
      comment_progress: { pending_articles: 1, net_new_comments: 38, stop_reasons: ["controls_unresolved"] },
      diagnostics_status: "recorded",
      diagnostics: [{
        occurred_at: "2026-09-26T01:00:00Z", stage: outcome === "failed" ? "local_persistence" : "content_parse",
        reason_code: reason, target_kind: "article_comments", retryable: true, attempt_count: 1,
      }],
    };
    const enRow = displaySAExtensionSegments([segment], settingsT("en"))[0];
    const zhRow = displaySAExtensionSegments([segment], settingsT("zh-Hant"))[0];
    expect(enRow.tone).toBe(tone);
    expect(enRow.statusLabel).toBeUndefined();
    expect(enRow.copy).toContain(en);
    expect(enRow.copy).toContain(enCause);
    expect(enRow.copy).toContain("38 net new comments stored");
    expect(enRow.copy).toContain("Unresolved controls");
    expect(enRow.copy).not.toContain("Partial capture; comments pending");
    expect(zhRow.copy).toContain(zh);
    expect(zhRow.copy).toContain(zhCause);
    expect(zhRow.copy).toContain("已儲存 38 則新留言");
  });

  it("keeps unresolved controls visible alongside another partial stop reason", () => {
    const segment: SAExtensionHealthSegment = {
      key: "telemetry_last", state: "warn", code: "capture_deferred", outcome: "deferred",
      comment_progress: {
        pending_articles: 2, net_new_comments: 38,
        stop_reasons: ["controls_unresolved", "timeout"],
      },
    };
    const en = displaySAExtensionSegments([segment], settingsT("en"))[0];
    const zh = displaySAExtensionSegments([segment], settingsT("zh-Hant"))[0];
    expect(en.copy).toContain("Unresolved controls");
    expect(en.copy).toContain("Time budget reached");
    expect(en.copy.match(/38 net new comments stored/g)).toHaveLength(1);
    expect(en.copy).not.toMatch(/controls_unresolved|timeout/);
    expect(zh.copy).toContain("仍有未解決的控制項");
    expect(zh.copy).toContain("已達時間上限");
  });

  it.each([
    null,
    { pending_articles: 0, net_new_comments: 38, stop_reasons: ["timeout"] },
    { pending_articles: 1, net_new_comments: -1, stop_reasons: ["timeout"] },
    { pending_articles: 1, net_new_comments: 1.5, stop_reasons: ["timeout"] },
    { pending_articles: true, net_new_comments: 38, stop_reasons: ["timeout"] },
    { pending_articles: 1, net_new_comments: 38, stop_reasons: ["PLANTED_RAW_STOP"] },
    { pending_articles: 1, net_new_comments: 38, stop_reasons: [] },
    { pending_articles: 1, net_new_comments: 38, stop_reasons: ["timeout", "timeout"] },
    { pending_articles: 1, net_new_comments: Number.MAX_SAFE_INTEGER + 1, stop_reasons: ["timeout"] },
  ])("does not invent partial progress from invalid data: %j", (progress) => {
    const row = displaySAExtensionSegments([{
      key: "telemetry_last", state: "warn", code: "capture_deferred",
      comment_progress: progress,
    } as unknown as SAExtensionHealthSegment], settingsT("en"))[0];
    expect(row.copy).toBe("Waiting to capture");
    expect(row.statusLabel).toBeUndefined();
    expect(row.copy).not.toContain("PLANTED_RAW_STOP");
  });

  it("keeps old complete and deferred receipts unchanged without inventing progress", () => {
    const complete = displaySAExtensionSegments([{
      key: "telemetry_last", state: "ok", code: "capture_complete", outcome: "complete",
    }], settingsT("en"))[0];
    const waiting = displaySAExtensionSegments([{
      key: "telemetry_last", state: "warn", code: "capture_deferred", outcome: "deferred",
    }], settingsT("en"))[0];
    expect(complete.copy).toBe("Capture complete");
    expect(complete.tone).toBe("ok");
    expect(waiting.copy).toBe("Waiting to capture");
    expect(waiting.tone).toBe("warn");
    expect(complete.statusLabel).toBeUndefined();
    expect(waiting.statusLabel).toBeUndefined();
  });

  it("renders the fixed native-host chain order with zh labels and symbols", () => {
    const rows = displaySAExtensionSegments([
      seg("capture_readback", "warn", "尚未有第一次擷取"),
      seg("telemetry_binding", "ok", "config 綁定本次 sidecar"),
      seg("config", "ok", "設定檔有效"),
      seg("host_ping", "fail", "主機測試失敗"),
      seg("manifests", "ok", "Firefox manifest"),
      seg("launcher", "ok", "launcher 可執行"),
      seg("telemetry_last", "warn", "尚未有 telemetry"),
    ], settingsT("zh-Hant"));

    expect(rows.map((row) => row.label)).toEqual([
      "設定檔",
      "瀏覽器註冊",
      "啟動器",
      "主機測試",
      "遙測綁定",
      "最近遙測",
      "資料回讀",
    ]);
    expect(rows.map((row) => row.mark)).toEqual(["✓", "✓", "✓", "✗", "✓", "—", "—"]);
    expect(rows[3].copy).toBe("主機測試失敗");
  });

  it("keeps unknown segment keys visible", () => {
    const rows = displaySAExtensionSegments(
      [{
        ...seg("future_segment", "warn", "PLANTED_RAW_UNKNOWN_DETAIL"),
        code: "future_condition",
      }],
      settingsT("zh-Hant"),
    );

    expect(rows[0]).toMatchObject({
      key: "future_segment",
      label: "future_segment",
      mark: "—",
      tone: "warn",
      copy: "狀態細節目前無法確認",
    });
    expect(JSON.stringify(rows[0])).not.toContain("PLANTED_RAW_UNKNOWN_DETAIL");
  });

  it("maps every known segment and fails unknown health prose closed in both locales", () => {
    const keys = [
      "config",
      "manifests",
      "launcher",
      "host_ping",
      "telemetry_binding",
      "telemetry_last",
      "market_news_repair",
      "capture_readback",
      "future_segment",
    ];
    const cases = [
      {
        locale: "zh-Hant" as const,
        labels: ["設定檔", "瀏覽器註冊", "啟動器", "主機測試", "遙測綁定", "最近遙測", "market_news_repair", "資料回讀", "future_segment"],
        unknown: "狀態細節目前無法確認",
      },
      {
        locale: "en" as const,
        labels: ["Configuration", "Browser registration", "Launcher", "Host ping", "Telemetry binding", "Latest telemetry", "market_news_repair", "Capture readback", "future_segment"],
        unknown: "Status details are currently unavailable",
      },
    ];

    for (const expected of cases) {
      const rows = displaySAExtensionSegments(
        keys.map((key) => key === "telemetry_last" || key === "market_news_repair" || key === "future_segment"
          ? {
              ...seg(key, "warn", `PLANTED_DETAIL_${key}`),
              code: "future_condition",
            }
          : seg(key, "warn", `PLANTED_DETAIL_${key}`)),
        settingsT(expected.locale),
      );
      expect(rows.map((row) => row.label)).toEqual(expected.labels);
      expect(rows.slice(0, 5).map((row) => row.copy)).toEqual(
        keys.slice(0, 5).map((key) => `PLANTED_DETAIL_${key}`),
      );
      expect(rows[5].copy).toBe(expected.unknown);
      expect(rows[6].copy).toBe(expected.unknown);
      expect(rows[8].copy).toBe(expected.unknown);
      expect(JSON.stringify(rows.filter((row) => row.showDetail)))
        .not.toContain("PLANTED_DETAIL_");
    }
  });

  it("localizes degraded capture counts and typed diagnostic causes in both locales", () => {
    const segment: SAExtensionHealthSegment = {
      key: "telemetry_last",
      state: "warn",
      code: "capture_degraded",
      job_name: "sa_alpha_picks_refresh",
      outcome: "degraded",
      counts: { repaired: 17, failed_retryable: 1, item_total: 18 },
      run_id: 16417,
      occurred_at: "2026-07-19T11:45:38+00:00",
      diagnostics_status: "recorded",
      diagnostics_error_code: null,
      diagnostics: [{
        occurred_at: "2026-07-19T11:45:30+00:00",
        stage: "page_readiness",
        reason_code: "navigation_timeout",
        target_kind: "article_detail",
        target_ref: "opaque-17",
        retryable: true,
        attempt_count: 2,
        message: "PLANTED_RAW_NAVIGATION_DETAIL",
      }],
      diagnostics_omitted_count: 0,
      diagnostic_recurrence: [],
    };

    const zh = displaySAExtensionSegments([segment], settingsT("zh-Hant"))[0].copy;
    const en = displaySAExtensionSegments([segment], settingsT("en"))[0].copy;
    expect(zh).toContain("Alpha Picks");
    expect(zh).toContain("擷取部分完成");
    expect(zh).toContain("17 筆完成");
    expect(zh).toContain("1 筆可重試");
    expect(zh).toContain("頁面尚未就緒");
    expect(zh).toContain("無法判定");
    expect(en).toContain("Alpha Picks");
    expect(en).toContain("Capture degraded");
    expect(en).toContain("17 completed");
    expect(en).toContain("1 retryable");
    expect(en).toContain("Page not ready");
    expect(en).toContain("cannot distinguish");
    expect(JSON.stringify([zh, en])).not.toContain("PLANTED_RAW_NAVIGATION_DETAIL");
  });

  it("fails unknown structured codes closed to generic localized copy", () => {
    const segment: SAExtensionHealthSegment = {
      key: "telemetry_last",
      state: "warn",
      code: "new_backend_condition",
      detail: "PLANTED_RAW_BACKEND_PROSE",
    };

    const zh = displaySAExtensionSegments([segment], settingsT("zh-Hant"))[0];
    const en = displaySAExtensionSegments([segment], settingsT("en"))[0];
    expect(zh.copy).toBe("狀態細節目前無法確認");
    expect(en.copy).toBe("Status details are currently unavailable");
    expect(JSON.stringify([zh, en])).not.toContain("PLANTED_RAW_BACKEND_PROSE");
  });

  it("exposes only admitted diagnostic fields and bounded recurrence in Developer Mode", () => {
    const segment: SAExtensionHealthSegment = {
      key: "telemetry_last",
      state: "warn",
      code: "capture_degraded",
      job_name: "sa_market_news_refresh",
      outcome: "degraded",
      occurred_at: "2026-08-14T01:01:00+00:00",
      diagnostics_status: "recorded",
      diagnostics_error_code: null,
      diagnostics: [{
        occurred_at: "2026-08-14T01:00:40+00:00",
        stage: "local_persistence",
        reason_code: "database_busy",
        target_kind: "market_news_detail",
        target_ref: "opaque-2",
        retryable: true,
        attempt_count: 3,
        message: "PLANTED_RAW_DATABASE_MESSAGE",
      }],
      diagnostics_omitted_count: 2,
      diagnostic_recurrence: [{
        job_name: "sa_market_news_refresh",
        stage: "local_persistence",
        reason_code: "database_busy",
        affected_run_count: 4,
        latest_occurred_at: "2026-08-14T01:00:40+00:00",
      }],
    };

    const row = displaySAExtensionSegments([segment], settingsT("en"), true)[0];
    expect(row.diagnostic).toContain("Job: Market News");
    expect(row.diagnostic).toContain("Stage: Local persistence");
    expect(row.diagnostic).toContain("Reason: Local database busy");
    expect(row.diagnostic).toContain("Target: market_news_detail (opaque-2)");
    expect(row.diagnostic).toContain("Retryable: true");
    expect(row.diagnostic).toContain("Attempt: 3");
    expect(row.diagnostic).toContain("Omitted diagnostics: 2");
    expect(row.diagnostic).toContain("Recurrence: Market News / Local persistence / Local database busy / 4");
    expect(JSON.stringify(row)).not.toContain("PLANTED_RAW_DATABASE_MESSAGE");
  });

  it("distinguishes browser readiness native transport and local persistence without raw detail", () => {
    const cases = [
      ["page_readiness", "dom_not_ready", "頁面尚未就緒"],
      ["native_transport", "native_host_unavailable", "Native 傳輸"],
      ["local_persistence", "database_write_failed", "本機資料庫寫入失敗"],
      ["tab_navigation", "article_context_changed", "擷取時文章頁面已變更，未儲存內容"],
    ] as const;

    const copies = cases.map(([stage, reason]) => displaySAExtensionSegments([{
      key: "telemetry_last",
      state: "fail",
      code: "capture_failed",
      job_name: "sa_market_news_refresh",
      outcome: "failed",
      occurred_at: "2026-08-14T01:01:00+00:00",
      diagnostics_status: "recorded",
      diagnostics_error_code: null,
      diagnostics: [{
        occurred_at: "2026-08-14T01:00:40+00:00",
        stage,
        reason_code: reason,
        target_kind: "phase",
        retryable: true,
        attempt_count: 1,
        message: `PLANTED_RAW_${stage}`,
      }],
      diagnostics_omitted_count: 0,
      diagnostic_recurrence: [],
    }], settingsT("zh-Hant"))[0].copy);

    cases.forEach(([, , expected], index) => expect(copies[index]).toContain(expected));
    expect(new Set(copies).size).toBe(cases.length);
    expect(JSON.stringify(copies)).not.toContain("PLANTED_RAW_");
  });

  it("renders legacy diagnostic absence without inventing a cause", () => {
    const row = displaySAExtensionSegments([{
      key: "telemetry_last",
      state: "fail",
      code: "capture_failed",
      job_name: "sa_market_news_refresh",
      outcome: "failed",
      occurred_at: "2026-08-14T02:00:00+00:00",
      diagnostics_status: "absent",
      diagnostics_error_code: null,
      diagnostic_recurrence: [],
      detail: "PLANTED_INFERRED_NETWORK_CAUSE",
    }], settingsT("zh-Hant"))[0];

    expect(row.copy).toContain("原因未記錄（舊版資料）");
    expect(JSON.stringify(row)).not.toContain("PLANTED_INFERRED_NETWORK_CAUSE");
    expect(row.copy).not.toContain("網路");
  });

  it("localizes active and retryable repair state with a bounded manifest prefix", () => {
    const active: SAExtensionHealthSegment = {
      key: "market_news_repair",
      state: "warn",
      code: "repair_active",
      run_id: 51,
      manifest_hash_prefix: "abcdef123456",
    };
    const retryable: SAExtensionHealthSegment = {
      key: "market_news_repair",
      state: "fail",
      code: "repair_retryable",
      counts: { failed_retryable: 2, repaired: 6 },
      run_id: 52,
      manifest_hash_prefix: "123456abcdef",
    };

    expect(displaySAExtensionSegments([active], settingsT("zh-Hant"))[0].copy)
      .toBe("最近一次歷史修復仍在執行 · Manifest abcdef123456");
    expect(displaySAExtensionSegments([retryable], settingsT("en"))[0].copy)
      .toBe("Latest historical repair has 2 retryable items · Manifest 123456abcdef");
  });
});
