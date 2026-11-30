/** @vitest-environment jsdom */
import { readFileSync } from "node:fs";

import React from "react";
import { act } from "react";
import { createRoot } from "react-dom/client";
import i18n from "i18next";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  IBKR_GATEWAY_UNAVAILABLE,
  getSchedule,
  putSchedule,
  runScheduleNow,
  type ScheduleRunResult,
  type ScheduleSourceState,
  type IBKRNewsRequests,
} from "../api";
import { formatSystemTimestamp } from "../timeDisplay";
import {
  DataScheduleControlsProvider,
  DataScheduleTable,
  useSharedDataScheduleControls,
} from "./dataScheduleControls";
import { createSettingsReadCache, type SettingsReadCache } from "./settingsReadCache";

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean })
  .IS_REACT_ACT_ENVIRONMENT = true;

type ScheduleResponse = { sources: Record<string, ScheduleSourceState> };

const controls = vi.hoisted(() => ({
  schedule: null as ScheduleResponse | null,
  scheduleQueue: [] as Array<ScheduleResponse | Promise<ScheduleResponse>>,
  putCalls: [] as Array<{
    source: string;
    body: { enabled?: boolean; interval_minutes?: number; job_timeout_seconds?: number };
  }>,
  runCalls: [] as string[],
  runResult: { source: "fred_series", status: "running" } as ScheduleRunResult,
}));

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    getSchedule: vi.fn(async () => {
      const queued = controls.scheduleQueue.shift();
      const value = queued === undefined ? controls.schedule : await queued;
      if (value === null) throw new Error("missing schedule fixture");
      return structuredClone(value);
    }),
    putSchedule: vi.fn(async (
      source: string,
      body: { enabled?: boolean; interval_minutes?: number; job_timeout_seconds?: number },
    ) => {
      controls.putCalls.push({ source, body });
      if (body.job_timeout_seconds !== undefined && controls.schedule?.sources[source]) {
        controls.schedule.sources[source].job_timeout_seconds = body.job_timeout_seconds;
      }
      return {
        source,
        enabled: body.enabled ?? true,
        interval_minutes: body.interval_minutes ?? 60,
      };
    }),
    runScheduleNow: vi.fn(async (source: string) => {
      controls.runCalls.push(source);
      return { ...controls.runResult, source };
    }),
  };
});

function source(
  id: string,
  over: Partial<ScheduleSourceState> = {},
): ScheduleSourceState {
  return {
    label: id,
    description: `${id} description`,
    ibkr: false,
    provider_fetch: true,
    source_mode: "direct_local",
    write_target: id.startsWith("fred_") || id.startsWith("finnhub_")
      ? "macro_calendar.db"
      : "market_data.db",
    source_badges: [],
    enabled: true,
    interval_minutes: 60,
    default_interval_minutes: 60,
    running: false,
    progress: null,
    last_attempt_at: "2026-08-13T01:00:00Z",
    last_result: null,
    durable_state: {
      last_status: "succeeded",
      last_error: null,
      continuation: null,
      last_attempt: "2026-08-13T01:00:00Z",
      updated_at: "2026-08-13T01:01:00Z",
    },
    job_name: `collect.${id}`,
    ...over,
  };
}

function response(
  entries: Array<[string, Partial<ScheduleSourceState>?]> = [
    ["polygon_news"],
    ["fred_series"],
    ["fred_release_dates"],
  ],
): ScheduleResponse {
  return {
    sources: Object.fromEntries(entries.map(([id, over]) => [id, source(id, over)])),
  };
}

function ibkrBusyRun(id: string, over: Record<string, unknown> = {}): Record<string, unknown> {
  return {
    id: 789, job_name: `collect.${id}`, status: "deferred", trigger_source: "scheduler",
    payload: { source: id }, message: "ibkr_gateway_busy", error: null,
    started_at: "2026-10-03T01:01:00Z", finished_at: "2026-10-03T01:01:01Z", duration_ms: 1000,
    created_at: "2026-10-03T01:01:00Z", updated_at: "2026-10-03T01:01:01Z",
    result: {
      source: id, status: "skipped", reason_code: "ibkr_gateway_busy", reason: "PRIVATE_PROVIDER_LOG",
      blocked_by: {
        job_name: id === "ibkr_prices" ? "collect.ibkr_news" : "collect.ibkr_prices",
        source: id === "ibkr_prices" ? "ibkr_news" : "ibkr_prices", pid: 123, run_id: 456,
        started_at: "2026-10-03T01:00:00Z", acquired_at: "2026-10-03T01:00:01Z",
      },
    },
    ...over,
  };
}

function macroResult(
  id = "finnhub_economic_calendar",
  status: "failed" | "partial" | "succeeded" = "failed",
  errorCode = "finnhub_forbidden",
): ScheduleRunResult {
  const collect = {
    status,
    events_inserted: status === "partial" ? 1 : 0,
    events_mutated: 0, events_unchanged: 0, events_skipped: 0,
    error_count: 1, error_code: `macro_collection_${status}`,
    errors: ["PRIVATE_PROVIDER_DIAGNOSTIC"],
    requests: [{
      dataset: id === "finnhub_earnings_calendar" ? "earnings" : id === "finnhub_ipo_calendar" ? "ipo" : "economic",
      symbol: null, from_date: "2026-09-20", to_date: "2026-10-11",
      checked_at: "2026-09-27T01:01:00Z", response_state: "failed",
      rows_received: null, rows_accepted: null, rows_rejected: null, error_code: errorCode,
    }],
  };
  return { source: id, status, collect };
}

function failedMacro(id = "finnhub_economic_calendar", status: "failed" | "partial" = "failed") {
  return source(id, {
    last_attempt_at: "2026-09-27T01:00:00Z",
    durable_state: {
      last_status: status, last_error: `macro_collection_${status}`, continuation: null,
      last_attempt: "2026-09-27T01:00:00Z", updated_at: "2026-09-27T01:01:00Z",
      last_result: macroResult(id, status),
    },
  });
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

async function settle(): Promise<void> {
  await act(async () => {
    await Promise.resolve();
    await Promise.resolve();
  });
}

type Harness = {
  current: (index?: number) => any;
  host: HTMLDivElement;
  unmount: () => void;
};

async function renderControls({
  cache = createSettingsReadCache(),
  consumers = 1,
  scopes,
  externalBusy = false,
}: {
  cache?: SettingsReadCache;
  consumers?: number;
  scopes?: Array<"macro" | "non_macro">;
  externalBusy?: boolean;
} = {}): Promise<Harness> {
  const host = document.createElement("div");
  document.body.append(host);
  const root = createRoot(host);
  const latest: any[] = [];

  function Consumer({ index }: { index: number }) {
    const controller = useSharedDataScheduleControls();
    latest[index] = controller;
    const scope = scopes?.[index];
    return scope
      ? React.createElement(
          "div",
          { "data-schedule-scope": scope },
          React.createElement(
            DataScheduleTable,
            { controller, scope, externalBusy },
          ),
        )
      : null;
  }

  await act(async () => {
    root.render(React.createElement(
      DataScheduleControlsProvider,
      {
        settingsReadCache: cache,
        children: Array.from({ length: consumers }, (_, index) =>
          React.createElement(Consumer, { key: index, index })),
      },
    ));
  });
  await settle();

  return {
    current: (index = 0) => latest[index],
    host,
    unmount: () => {
      act(() => root.unmount());
      host.remove();
    },
  };
}

async function transitionFromRunning(
  sourceId: string,
  terminalStatus: string,
  writeTarget = "macro_calendar.db",
): Promise<{ cache: SettingsReadCache; harness: Harness }> {
  const cache = createSettingsReadCache();
  const running = response([[
    sourceId,
    {
      running: true,
      write_target: writeTarget,
      durable_state: {
        last_status: "running",
        last_error: null,
        continuation: null,
        last_attempt: "2026-08-13T01:00:00Z",
        updated_at: "2026-08-13T01:00:00Z",
      },
    },
  ]]);
  cache.replace("data_schedule", running);
  cache.replace("macro_status", { marker: "status" });
  cache.replace("macro_snapshot", { marker: "snapshot" });
  cache.replace("news_status", { marker: "news" });
  controls.schedule = response([[
    sourceId,
    {
      running: false,
      write_target: writeTarget,
      last_result: { source: sourceId, status: terminalStatus },
      durable_state: {
        last_status: terminalStatus,
        last_error: terminalStatus === "failed" ? "typed_failure" : null,
        continuation: null,
        last_attempt: "2026-08-13T01:00:00Z",
        updated_at: "2026-08-13T01:02:00Z",
      },
    },
  ]]);
  const harness = await renderControls({ cache });
  await act(async () => {
    await harness.current().pollSchedule();
  });
  return { cache, harness };
}

beforeEach(async () => {
  await i18n.changeLanguage("zh-Hant");
  controls.schedule = response();
  controls.scheduleQueue = [];
  controls.putCalls = [];
  controls.runCalls = [];
  controls.runResult = { source: "fred_series", status: "running" };
  vi.mocked(getSchedule).mockClear();
  vi.mocked(putSchedule).mockClear();
  vi.mocked(runScheduleNow).mockClear();
});

afterEach(() => {
  vi.useRealTimers();
  vi.restoreAllMocks();
  document.body.replaceChildren();
});

describe("IBKR price watchdog", () => {
  it.each([undefined, 1, 3600, 86400])("shows the price-only deadline with configured value %s", async (deadline) => {
    await i18n.changeLanguage("en");
    controls.schedule = response([
      ["ibkr_prices", { job_timeout_seconds: deadline }],
      ["ibkr_news"], ["polygon_news"], ["fred_series"],
    ]);
    const harness = await renderControls({ consumers: 2, scopes: ["non_macro", "macro"] });
    try {
      const inputs = harness.host.querySelectorAll<HTMLInputElement>('input[aria-label*="Total deadline"]');
      expect(inputs).toHaveLength(1);
      expect(inputs[0].value).toBe(String(deadline ?? 1800));
      expect(inputs[0].min).toBe("1");
      expect(inputs[0].max).toBe("86400");
      expect(inputs[0].step).toBe("1");
      expect(inputs[0].closest("tr")?.getAttribute("data-source-id")).toBe("ibkr_prices");
      expect(harness.host.querySelectorAll("table")).toHaveLength(2);
      expect(putSchedule).not.toHaveBeenCalled();
      expect(runScheduleNow).not.toHaveBeenCalled();
    } finally { harness.unmount(); }
  });

  it.each(["1", "1800", "86400"])("saves deadline %s without changing enabled state, interval or run state", async (raw) => {
    const cache = createSettingsReadCache();
    controls.schedule = response([["ibkr_prices", { enabled: false, interval_minutes: 240, running: true }]]);
    const harness = await renderControls({ cache, consumers: 2 });
    try {
      cache.replace("provider_health", { marker: "health" });
      cache.replace("market_data_status", { marker: "prices" });
      expect(harness.current().setJobTimeoutDraft).toBeTypeOf("function");
      act(() => harness.current().setJobTimeoutDraft("ibkr_prices", raw));
      expect(harness.current(1).hasDrafts).toBe(true);
      await act(async () => { await harness.current(1).applyJobTimeout("ibkr_prices"); });
      expect(controls.putCalls).toEqual([{ source: "ibkr_prices", body: { job_timeout_seconds: Number(raw) } }]);
      expect(harness.current().schedule.ibkr_prices).toMatchObject({
        job_timeout_seconds: Number(raw), enabled: false, interval_minutes: 240, running: true,
      });
      expect(harness.current().hasDrafts).toBe(false);
      expect(cache.inspect("provider_health")).toEqual({ status: "missing" });
      expect(cache.inspect("market_data_status")).toMatchObject({ status: "fresh" });
      expect(runScheduleNow).not.toHaveBeenCalled();
    } finally { harness.unmount(); }
  });

  it.each(["", " ", "0", "-1", "0.5", "1.5", "86401", "NaN", "Infinity", "1e309"])("rejects invalid deadline draft %j without sending a mutation", async (raw) => {
    await i18n.changeLanguage("en");
    controls.schedule = response([["ibkr_prices"]]);
    const harness = await renderControls({ scopes: ["non_macro"] });
    try {
      expect(harness.current().setJobTimeoutDraft).toBeTypeOf("function");
      act(() => harness.current().setJobTimeoutDraft("ibkr_prices", raw));
      expect(harness.current().hasDrafts).toBe(true);
      expect(harness.host.querySelector<HTMLButtonElement>('button[aria-label*="deadline" i]')?.disabled).toBe(true);
      await act(async () => { await harness.current().applyJobTimeout("ibkr_prices"); });
      expect(putSchedule).not.toHaveBeenCalled();
      expect(runScheduleNow).not.toHaveBeenCalled();
    } finally { harness.unmount(); }
  });

  it.each(["ibkr_news", "polygon_news", "fred_series"])("cannot set a deadline for %s", async (id) => {
    const harness = await renderControls();
    try {
      expect(harness.current().setJobTimeoutDraft).toBeTypeOf("function");
      act(() => harness.current().setJobTimeoutDraft(id, "60"));
      await act(async () => { await harness.current().applyJobTimeout(id); });
      expect(harness.current().hasDrafts).toBe(false);
      expect(putSchedule).not.toHaveBeenCalled();
    } finally { harness.unmount(); }
  });

  it("retains a deadline draft through polling and a failed save", async () => {
    controls.schedule = response([["ibkr_prices", { job_timeout_seconds: 1800 }]]);
    const harness = await renderControls();
    try {
      expect(harness.current().setJobTimeoutDraft).toBeTypeOf("function");
      act(() => harness.current().setJobTimeoutDraft("ibkr_prices", "3600"));
      controls.schedule.sources.ibkr_prices.job_timeout_seconds = 7200;
      await act(async () => { await harness.current().pollSchedule(); });
      expect(harness.current().jobTimeoutDrafts.ibkr_prices).toBe("3600");
      const error = new Error("offline save rejected");
      vi.mocked(putSchedule).mockRejectedValueOnce(error);
      await act(async () => { await harness.current().applyJobTimeout("ibkr_prices"); });
      expect(harness.current().outcome).toEqual({ kind: "error", error });
      expect(harness.current().hasDrafts).toBe(true);
      expect(harness.current().busy).toBe("");
      expect(harness.current().jobTimeoutDrafts.ibkr_prices).toBe("3600");
      expect(runScheduleNow).not.toHaveBeenCalled();
    } finally { harness.unmount(); }
  });

  it("serializes deadline saves with existing schedule mutations", async () => {
    await i18n.changeLanguage("en");
    controls.schedule = response([["ibkr_prices"]]);
    const harness = await renderControls({ scopes: ["non_macro"] });
    const pending = deferred<Awaited<ReturnType<typeof putSchedule>>>();
    try {
      expect(harness.current().setJobTimeoutDraft).toBeTypeOf("function");
      act(() => harness.current().setJobTimeoutDraft("ibkr_prices", "3600"));
      vi.mocked(putSchedule).mockReturnValueOnce(pending.promise);
      let saving!: Promise<void>;
      act(() => { saving = harness.current().applyJobTimeout("ibkr_prices"); });
      expect(harness.current().busy).toBe("ibkr_prices");
      expect(harness.host.querySelector<HTMLInputElement>('input[aria-label*="Total deadline"]')?.disabled).toBe(true);
      await act(async () => {
        await harness.current().setEnabled("ibkr_prices", false);
        await harness.current().runNow("ibkr_prices");
        await harness.current().applyJobTimeout("ibkr_prices");
      });
      expect(putSchedule).toHaveBeenCalledTimes(1);
      expect(runScheduleNow).not.toHaveBeenCalled();
      await act(async () => {
        pending.resolve({ source: "ibkr_prices", enabled: true, interval_minutes: 60 });
        await saving;
      });
      expect(harness.current().busy).toBe("");
    } finally { harness.unmount(); }
  });

  it.each(["en", "zh-Hant"])("uses durable elapsed and stale authority with safe progress in %s", async (locale) => {
    await i18n.changeLanguage(locale);
    controls.schedule = response([["ibkr_prices", {
      running: false, job_timeout_seconds: 1800,
      progress: { done: 9, total: 183, current: "AMAT", stage: "history" },
      durable_state: {
        last_status: "running", last_error: null, continuation: null,
        last_attempt: "2020-01-01T00:00:00Z", updated_at: "2020-01-01T00:00:00Z",
        running_for_seconds: 907.9, running_stale: true,
      },
    }]]);
    const harness = await renderControls({ scopes: ["non_macro"] });
    try {
      const status = harness.host.querySelector(".ds-last-run-cell")!;
      expect(status.textContent).toContain(locale === "en" ? "Elapsed: 15m 7s" : "已執行：15 分 7 秒");
      expect(status.querySelector('[data-state="stale"]')).not.toBeNull();
      expect(status.textContent).toContain(locale === "en" ? "suspected stuck" : "疑似卡住");
      expect(status.textContent).toContain(locale === "en" ? "Stage: Historical prices" : "階段：歷史價格");
      expect(status.textContent).toContain("AMAT");
      expect(status.querySelector('[role="progressbar"]')?.getAttribute("aria-valuenow")).toBe("9");
      expect(harness.host.querySelector<HTMLButtonElement>('button[aria-label*="Run now"], button[aria-label*="立即執行"]')?.disabled).toBe(true);
      controls.schedule.sources.ibkr_prices.durable_state!.running_stale = false;
      controls.schedule.sources.ibkr_prices.durable_state!.running_for_seconds = 90000;
      await act(async () => { await harness.current().pollSchedule(); });
      expect(status.querySelector('[data-state="stale"]')).toBeNull();
      expect(status.querySelectorAll('[data-state="running"]')).toHaveLength(1);
      expect(status.textContent).toContain(locale === "en" ? "Elapsed: 1500m 0s" : "已執行：1500 分 0 秒");
    } finally { harness.unmount(); }
  });

  it("shows news phase and acknowledged counts without inventing percent complete", async () => {
    await i18n.changeLanguage("en");
    controls.schedule = response([["ibkr_news", {
      running: true,
      progress: { stage: "headlines", ticker: "AAPL", elapsed_seconds: 22,
        committed_counts: { articles_inserted: 3, bodies_fetched: 2 } },
    }]]);
    const harness = await renderControls({ scopes: ["non_macro"] });
    try {
      const status = harness.host.querySelector(".ds-last-run-cell")!;
      expect(status.textContent).toContain("Stage: News headlines");
      expect(status.textContent).toContain("Elapsed: 0m 22s");
      expect(status.textContent).toContain("AAPL");
      expect(status.textContent).toContain("Confirmed saved lower bound: 3");
      expect(status.querySelector('[role="progressbar"]')).toBeNull();
      expect(status.textContent).not.toContain("0%");
    } finally { harness.unmount(); }
  });

  it("shows all-off as a skipped trigger, not a new successful run", async () => {
    await i18n.changeLanguage("en");
    controls.schedule = response([["ibkr_news", {
      last_result: { source: "ibkr_news", status: "skipped",
        reason_code: "ibkr_news_no_providers_selected" },
    }]]);
    const harness = await renderControls({ scopes: ["non_macro"] });
    try {
      const status = harness.host.querySelector(".ds-last-run-cell")!;
      expect(status.textContent).toContain("No feeds selected; collection deferred");
      expect(status.querySelector(".ds-skipped-trigger [data-state=blocked]")).not.toBeNull();
      expect(status.querySelector('[data-ibkr-news-diagnostics]')).toBeNull();
    } finally { harness.unmount(); }
  });

  it("keeps the last news job diagnostics collapsed in the schedule row", async () => {
    await i18n.changeLanguage("en");
    const diagnostics: IBKRNewsRequests = {
      version: 1, stage: "complete", coverage: "incomplete", counts_complete: true,
      elapsed_seconds: 22, gateway_lock_seconds: 21, attempts: 1,
      discovered_providers: ["FLY"], selected_providers: ["FLY"], requested_providers: ["FLY"],
      outcomes: {}, committed_counts: {}, deferred: { bodies: 1 },
      tickers: [], providers: [], combined_requests: [], failures: [], omitted_failure_count: 0,
    };
    controls.schedule = response([["ibkr_news", {
      last_result: { source: "ibkr_news", status: "failed", collect: { news_requests: diagnostics } },
    }]]);
    const harness = await renderControls({ scopes: ["non_macro"] });
    try {
      const details = harness.host.querySelector<HTMLDetailsElement>('[data-ibkr-news-job-diagnostics]');
      expect(details).not.toBeNull();
      expect(details!.open).toBe(false);
      expect(details!.querySelector("summary")!.textContent).toBe("News job diagnostics");
      expect(details!.querySelector("[data-ibkr-news-diagnostics]")!.textContent).toContain("Incomplete coverage");
    } finally { harness.unmount(); }
  });

  it("retains_saved_lower_bounds_after_a_news_worker_timeout", async () => {
    await i18n.changeLanguage("en");
    controls.schedule = response([["ibkr_news", {
      last_result: { source: "ibkr_news", status: "failed", collect: {
        counts_complete: false, committed_counts_lower_bound: { articles_inserted: 3, bodies_fetched: 2 },
      } },
    }]]);
    const harness = await renderControls({ scopes: ["non_macro"] });
    try {
      const status = harness.host.querySelector(".ds-last-run-cell")!;
      expect(status.textContent).toContain("Confirmed saved lower bound");
      expect(status.textContent).toContain("3");
      expect(status.textContent).toContain("Confirmed saved body lower bound");
      expect(status.textContent).toContain("2");
      expect(status.textContent).toContain("Final counts");
      expect(status.textContent).toContain("Unmeasured");
    } finally { harness.unmount(); }
  });

  it.each([true, false])("renders disjoint news counts only with final diagnostics (complete=%s)", async (complete) => {
    await i18n.changeLanguage("en");
    const result = { source: "ibkr_news", status: "partial", ticker_count: 183,
      collect: { tickers_scanned: 101, headline_incomplete_tickers: 1,
        continuation: { deferred_ticker_count: 83 },
        news_requests: { version: 1, stage: "complete", coverage: "incomplete", counts_complete: complete,
          elapsed_seconds: 1068.92, gateway_lock_seconds: 1069.295,
          attempts: 1, discovered_providers: [], selected_providers: [], requested_providers: [],
          outcomes: {}, committed_counts: {}, deferred: { tickers: 83 },
          tickers: [], providers: [], combined_requests: [], failures: [], omitted_failure_count: 0,
        } as IBKRNewsRequests,
      },
    };
    controls.schedule = response([["ibkr_news", { last_result: result,
      durable_state: { last_status: "partial", last_error: "ibkr_news_partial", continuation: null,
        last_attempt: "2026-10-11T13:36:00Z", updated_at: "2026-10-11T13:36:00Z", last_result: result },
    }]]);
    const harness = await renderControls({ scopes: ["non_macro"] });
    try {
      const details = harness.host.querySelector<HTMLDetailsElement>('[data-ibkr-news-job-diagnostics]')!;
      const counts = Object.fromEntries(Array.from(details.querySelectorAll("dt"), dt => [dt.textContent, dt.nextElementSibling?.textContent]));
      if (complete) {
        expect(counts["Attempted but incomplete tickers"]).toBe("1");
        expect(counts["Not requested tickers"]).toBe("82");
        expect(counts).not.toHaveProperty("Deferred tickers");
        expect(harness.host.querySelector(".ds-last-run-summary")!.textContent)
          .toContain("attempted but incomplete: 1; not requested: 82");
      } else {
        expect(counts).not.toHaveProperty("Not requested tickers");
        expect(harness.host.querySelector(".ds-last-run-summary")!.textContent).not.toContain("not requested:");
      }
    } finally { harness.unmount(); }
  });

  it("shows_current_all_off_audit_when_in_memory_last_result_is_lost", async () => {
    await i18n.changeLanguage("en");
    controls.schedule = response([["ibkr_news", {
      last_result: null,
      durable_state: { last_status: "succeeded", last_error: null, continuation: null,
        last_attempt: "2026-10-03T01:00:00Z", updated_at: "2026-10-03T01:00:01Z",
        last_result: { source: "ibkr_news", status: "succeeded" } },
    }]]);
    const harness = await renderControls({ scopes: ["non_macro"] });
    try {
      act(() => harness.current().replaceJobFacts({ "collect.ibkr_news": ibkrBusyRun("ibkr_news", {
        message: "ibkr_news_no_providers_selected",
        result: { source: "ibkr_news", status: "skipped", reason_code: "ibkr_news_no_providers_selected" },
      }) }));
      const status = harness.host.querySelector(".ds-last-run-cell")!;
      expect(status.textContent).toContain("No feeds selected; collection deferred");
      expect(status.querySelector(".ds-skipped-trigger [data-state=blocked]")).not.toBeNull();
    } finally { harness.unmount(); }
  });

  it.each([
    ["starting", "Starting"], ["connecting", "Connecting"], ["preparing", "Preparing"],
    ["qualification", "Contract qualification"], ["history", "Historical prices"],
    ["fetching", "Fetching"], ["committing", "Committing"],
    ["disconnecting", "Disconnecting"], ["complete", "Complete"],
  ])("localizes safe stage %s even without a total", async (stage, label) => {
    await i18n.changeLanguage("en");
    controls.schedule = response([["ibkr_prices", {
      running: true,
      progress: { done: 0, total: 0, current: "", stage } as ScheduleSourceState["progress"],
    }]]);
    const harness = await renderControls({ scopes: ["non_macro"] });
    try {
      const status = harness.host.querySelector(".ds-last-run-cell")!;
      expect(status.textContent).toContain(`Stage: ${label}`);
      expect(status.querySelector('[role="progressbar"]')).toBeNull();
      expect(status.textContent).not.toContain("0%");
    } finally { harness.unmount(); }
  });

  it("hides unknown stage and provider prose while retaining valid fetched counts", async () => {
    controls.schedule = response([["ibkr_prices", {
      running: true,
      progress: { done: 9, total: 183, current: "PRIVATE_PROVIDER_LOG", stage: "PRIVATE_STAGE_LOG" } as unknown as ScheduleSourceState["progress"],
    }]]);
    const harness = await renderControls({ scopes: ["non_macro"] });
    try {
      const status = harness.host.querySelector(".ds-last-run-cell")!;
      expect(status.textContent).not.toContain("PRIVATE");
      expect(status.querySelector('[role="progressbar"]')?.getAttribute("aria-valuenow")).toBe("9");
    } finally { harness.unmount(); }
  });

  it.each([
    { done: -1, total: 183, current: "AMAT" },
    { done: 184, total: 183, current: "AMAT" },
    { done: 1.5, total: 183, current: "AMAT" },
    { done: NaN, total: 183, current: "AMAT" },
  ])("keeps malformed fetched progress indeterminate: %j", async (progress) => {
    controls.schedule = response([["ibkr_prices", { running: true, progress }]]);
    const harness = await renderControls({ scopes: ["non_macro"] });
    try {
      expect(harness.host.querySelector('[role="progressbar"]')).toBeNull();
    } finally { harness.unmount(); }
  });

  it.each([null, -1, NaN, Infinity])("does not invent elapsed time for invalid durable value %s", async (elapsed) => {
    await i18n.changeLanguage("en");
    controls.schedule = response([["ibkr_prices", {
      running: true,
      durable_state: { last_status: "running", last_error: null, continuation: null,
        last_attempt: "2020-01-01T00:00:00Z", updated_at: null, running_for_seconds: elapsed },
    }]]);
    const harness = await renderControls({ scopes: ["non_macro"] });
    try {
      expect(harness.host.querySelector(".ds-last-run-cell")?.textContent).not.toContain("Elapsed:");
    } finally { harness.unmount(); }
  });

  it.each(["en", "zh-Hant"])("shows known Gateway blocker evidence without replacing previous success in %s", async (locale) => {
    await i18n.changeLanguage(locale);
    controls.schedule = response([["ibkr_news", {
      last_result: { source: "ibkr_news", status: "skipped", reason_code: "ibkr_gateway_busy",
        reason: "PRIVATE_PROVIDER_LOG", blocked_by: {
          job_name: "collect.ibkr_prices", source: "ibkr_prices", pid: 123, run_id: 456,
          started_at: "2026-10-03T01:00:00Z", acquired_at: "2026-10-03T01:00:01Z",
        } },
    }]]);
    const harness = await renderControls({ scopes: ["non_macro"] });
    try {
      act(() => harness.current().replaceJobFacts({
        "collect.ibkr_news": { status: "deferred", finished_at: "2026-10-03T01:01:00Z" },
      }));
      const status = harness.host.querySelector(".ds-last-run-cell")!;
      expect(status.textContent).not.toContain("deferred");
      expect(status.textContent).toContain("collect.ibkr_prices");
      expect(status.textContent).toContain(locale === "en" ? "Gateway busy; blocked by" : "Gateway 忙碌；阻擋工作");
      expect(status.textContent).toContain(locale === "en" ? "Lock acquired:" : "取得鎖定：");
      expect(status.textContent).toContain(locale === "en" ? "Started:" : "開始時間：");
      expect(status.textContent).toContain(formatSystemTimestamp("2026-10-03T01:00:01Z"));
      expect(status.textContent).toContain(formatSystemTimestamp("2026-10-03T01:00:00Z"));
      expect(status.textContent).toContain(locale === "en" ? "Last run succeeded" : "上次成功");
      expect(status.querySelector('[data-state="blocked"]')).not.toBeNull();
      expect(status.textContent).not.toContain("PRIVATE");
    } finally { harness.unmount(); }
  });

  it.each(["en", "zh-Hant"].flatMap((locale) => ["ibkr_prices", "ibkr_news"].flatMap((id) =>
    ["prior success", "transient skip", "restart"].map((scenario) => [locale, id, scenario]),
  )))("retains IBKR admission evidence in %s for %s after %s", async (locale, id, scenario) => {
    await i18n.changeLanguage(locale);
    const audit = ibkrBusyRun(id);
    const success: ScheduleRunResult = { source: id, status: "succeeded", at: "2026-10-03T00:01:00Z" };
    controls.schedule = response([[id, {
      last_result: scenario === "transient skip" ? { ...audit.result as ScheduleRunResult, at: "2026-10-03T01:01:01Z" } : null,
      durable_state: { last_status: "succeeded", last_error: null, continuation: null, last_result: success,
        last_attempt: "2026-10-03T00:00:00Z", updated_at: success.at! },
    }]]);
    const harness = await renderControls({ scopes: ["non_macro"] });
    try {
      act(() => harness.current().replaceJobFacts({
        [`collect.${id}`]: scenario === "prior success"
          ? { ...audit, status: "succeeded", message: null, result: success, finished_at: success.at } : audit,
      }));
      const cell = harness.host.querySelector(".ds-last-run-cell")!;
      expect(cell.textContent).toContain(locale === "en" ? "Last run succeeded" : "上次成功");
      expect(cell.querySelector('[data-state="ready"]')).not.toBeNull();
      expect(cell.textContent).not.toMatch(/deferred|PRIVATE_PROVIDER_LOG/);
      if (scenario === "prior success") {
        expect(cell.querySelector('[data-state="blocked"]')).toBeNull();
      } else {
        expect(cell.textContent).toContain(locale === "en" ? "New trigger skipped" : "新觸發已略過");
        expect(cell.textContent).toContain(id === "ibkr_prices" ? "collect.ibkr_news" : "collect.ibkr_prices");
        expect(cell.textContent).toContain(locale === "en" ? "Lock acquired:" : "取得鎖定：");
        expect(cell.textContent).toContain(locale === "en" ? "Started:" : "開始時間：");
        expect(cell.textContent).toContain(formatSystemTimestamp("2026-10-03T01:00:01Z"));
        expect(cell.textContent).toContain(formatSystemTimestamp("2026-10-03T01:00:00Z"));
        expect(cell.querySelector('[data-state="blocked"]')).not.toBeNull();
      }
      expect(putSchedule).not.toHaveBeenCalled();
      expect(runScheduleNow).not.toHaveBeenCalled();
    } finally { harness.unmount(); }
  });

  it.each(["en", "zh-Hant"].flatMap((locale) => ["ibkr_prices", "ibkr_news"].map((id) => [locale, id])))
  ("preserves prior partial continuation beside a persisted busy skip in %s for %s", async (locale, id) => {
    await i18n.changeLanguage(locale);
    controls.schedule = response([[id, {
      durable_state: { last_status: "partial", last_error: null, continuation: { deferred: ["AMAT"] },
        last_result: { source: id, status: "partial" }, last_attempt: "2026-10-03T00:00:00Z",
        updated_at: "2026-10-03T00:01:00Z" },
    }]]);
    const harness = await renderControls({ scopes: ["non_macro"] });
    try {
      act(() => harness.current().replaceJobFacts({ [`collect.${id}`]: ibkrBusyRun(id) }));
      const cell = harness.host.querySelector(".ds-last-run-cell")!;
      expect(cell.querySelector('[data-state="partial"]')).not.toBeNull();
      expect(cell.querySelector('[data-state="blocked"]')).not.toBeNull();
      expect(cell.querySelector("button")?.disabled).toBe(false);
      expect(cell.textContent).not.toContain("deferred");
      expect(harness.current().schedule[id].durable_state.continuation).toEqual({ deferred: ["AMAT"] });
    } finally { harness.unmount(); }
  });

  it.each(["succeeded", "partial", "failed", "skipped"])("keeps a newer live %s result above old busy job facts", async (status) => {
    await i18n.changeLanguage("en");
    controls.schedule = response([["ibkr_news", {
      last_result: { source: "ibkr_news", status, at: "2026-10-03T02:01:00Z",
        ...(status === "skipped" ? { reason_code: "ibkr_gateway_busy", blocked_by: {
          job_name: "collect.new_owner", source: null, pid: null, run_id: null, acquired_at: null, started_at: null,
        } } : {}) },
    }]]);
    const harness = await renderControls({ scopes: ["non_macro"] });
    try {
      act(() => harness.current().replaceJobFacts({ "collect.ibkr_news": ibkrBusyRun("ibkr_news") }));
      const cell = harness.host.querySelector(".ds-last-run-cell")!;
      expect(cell.textContent).not.toMatch(/collect\.ibkr_prices|deferred/);
      expect(cell.querySelector('[data-state="blocked"]') !== null).toBe(status === "skipped");
      if (status === "skipped") expect(cell.textContent).toContain("collect.new_owner");
    } finally { harness.unmount(); }
  });

  it.each(["ibkr_prices", "ibkr_news"].flatMap((id) => ["live", "durable"].map((authority) => [id, authority])))
  ("does not revive old busy evidence while %s is running in %s authority", async (id, authority) => {
    controls.schedule = response([[id, authority === "live" ? { running: true } : {
      durable_state: { last_status: "running", last_error: null, continuation: null,
        last_attempt: "2026-10-03T02:00:00Z", updated_at: "2026-10-03T02:00:00Z" },
    }]]);
    const harness = await renderControls({ scopes: ["non_macro"] });
    try {
      act(() => harness.current().replaceJobFacts({ [`collect.${id}`]: ibkrBusyRun(id) }));
      const cell = harness.host.querySelector(".ds-last-run-cell")!;
      expect(cell.querySelector('[data-state="blocked"]')).toBeNull();
      expect(cell.textContent).not.toMatch(/Gateway|collect\.ibkr_|deferred/);
      expect(cell.querySelector('[data-state="running"]')).not.toBeNull();
    } finally { harness.unmount(); }
  });

  it.each(["succeeded", "partial", "failed"].flatMap((status) => ["newer", "same time"].map((order) => [status, order])))
  ("does not replace a %s durable completion that is %s with an old busy audit", async (status, order) => {
    controls.schedule = response([["ibkr_news", {
      durable_state: { last_status: status, last_error: null, continuation: null,
        last_result: { source: "ibkr_news", status }, last_attempt: "2026-10-03T01:01:00Z",
        updated_at: order === "newer" ? "2026-10-03T02:01:00Z" : "2026-10-03T01:01:00Z" },
    }]]);
    const harness = await renderControls({ scopes: ["non_macro"] });
    try {
      act(() => harness.current().replaceJobFacts({ "collect.ibkr_news": ibkrBusyRun("ibkr_news") }));
      const cell = harness.host.querySelector(".ds-last-run-cell")!;
      expect(cell.querySelector('[data-state="blocked"]')).toBeNull();
      expect(cell.textContent).not.toMatch(/Gateway|collect\.ibkr_prices|deferred/);
    } finally { harness.unmount(); }
  });

  it.each([
    ["missing", null], ["invalid", "invalid-time"], ["non-string", 123],
    ["ambiguous", "2026-10-03"], ["overlong", "2026-10-03T01:01:00Z" + " ".repeat(64)],
  ])("does not claim an old busy audit is current with %s audit timestamps", async (_label, at) => {
    controls.schedule = response([["ibkr_news"]]);
    const harness = await renderControls({ scopes: ["non_macro"] });
    try {
      act(() => harness.current().replaceJobFacts({
        "collect.ibkr_news": ibkrBusyRun("ibkr_news", { started_at: at, finished_at: at }),
      }));
      const cell = harness.host.querySelector(".ds-last-run-cell")!;
      expect(cell.querySelector('[data-state="blocked"]')).toBeNull();
      expect(cell.textContent).not.toMatch(/Gateway|collect\.ibkr_prices|deferred/);
    } finally { harness.unmount(); }
  });

  it.each([null, "invalid-time", "2026-10-03T09:01:00+08:00"])
  ("does not revive old busy evidence when durable completion cannot precede it at %s", async (at) => {
    controls.schedule = response([["ibkr_news", {
      durable_state: { last_status: "succeeded", last_error: null, continuation: null,
        last_attempt: at, updated_at: at, last_result: { source: "ibkr_news", status: "succeeded" } },
    }]]);
    const harness = await renderControls({ scopes: ["non_macro"] });
    try {
      act(() => harness.current().replaceJobFacts({ "collect.ibkr_news": ibkrBusyRun("ibkr_news") }));
      const cell = harness.host.querySelector(".ds-last-run-cell")!;
      expect(cell.querySelector('[data-state="blocked"]')).toBeNull();
      expect(cell.textContent).not.toMatch(/Gateway|collect\.ibkr_prices|deferred/);
    } finally { harness.unmount(); }
  });

  it.each([
    ["job status", { status: "failed" }], ["job message", { message: "PRIVATE_PROVIDER_LOG" }],
    ["encoded result", { result: JSON.stringify(ibkrBusyRun("ibkr_news").result) }],
    ["array result", { result: [] }], ["missing result", { result: null }],
    ["source", { result: { ...ibkrBusyRun("ibkr_news").result as ScheduleRunResult, source: "ibkr_prices" } }],
    ["result status", { result: { ...ibkrBusyRun("ibkr_news").result as ScheduleRunResult, status: "succeeded" } }],
    ["reason code", { result: { ...ibkrBusyRun("ibkr_news").result as ScheduleRunResult, reason_code: "other_skip" } }],
  ])("does not trust a busy audit with an unverified %s", async (_label, over) => {
    controls.schedule = response([["ibkr_news"]]);
    const harness = await renderControls({ scopes: ["non_macro"] });
    try {
      act(() => harness.current().replaceJobFacts({ "collect.ibkr_news": ibkrBusyRun("ibkr_news", over as Record<string, unknown>) }));
      const cell = harness.host.querySelector(".ds-last-run-cell")!;
      expect(cell.querySelector('[data-state="blocked"]')).toBeNull();
      expect(cell.textContent).not.toMatch(/Gateway|collect\.ibkr_prices|PRIVATE_PROVIDER_LOG/);
    } finally { harness.unmount(); }
  });

  it("does not use an IBKR audit for another schedule source", async () => {
    controls.schedule = response([["polygon_news"]]);
    const harness = await renderControls({ scopes: ["non_macro"] });
    try {
      act(() => harness.current().replaceJobFacts({ "collect.polygon_news": ibkrBusyRun("polygon_news") }));
      const cell = harness.host.querySelector(".ds-last-run-cell")!;
      expect(cell.querySelector('[data-state="blocked"]')).toBeNull();
      expect(cell.textContent).toContain("deferred");
    } finally { harness.unmount(); }
  });

  it.each([null, "PRIVATE_PROVIDER_LOG", [], { job_name: "PRIVATE_PROVIDER_LOG with spaces", source: "<secret>",
    acquired_at: "PRIVATE_PROVIDER_LOG", started_at: "PRIVATE_PROVIDER_LOG" }].map((blockedBy) => [blockedBy]))
  ("keeps an unverified persisted blocker unknown: %j", async (blockedBy) => {
    await i18n.changeLanguage("en");
    controls.schedule = response([["ibkr_news"]]);
    const harness = await renderControls({ scopes: ["non_macro"] });
    try {
      act(() => harness.current().replaceJobFacts({ "collect.ibkr_news": ibkrBusyRun("ibkr_news", {
        result: { ...ibkrBusyRun("ibkr_news").result as ScheduleRunResult, blocked_by: blockedBy },
      }) }));
      const cell = harness.host.querySelector(".ds-last-run-cell")!;
      expect(cell.textContent).toContain("Unknown owner");
      expect(cell.querySelector('[data-state="blocked"]')).not.toBeNull();
      expect(cell.textContent).not.toMatch(/PRIVATE|secret|Lock acquired:|Started:|deferred/);
    } finally { harness.unmount(); }
  });

  it.each(["en", "zh-Hant"])("keeps an unknown lock owner unknown in %s", async (locale) => {
    await i18n.changeLanguage(locale);
    controls.schedule = response([
      ["ibkr_prices", { running: true }],
      ["ibkr_news", { last_result: {
        source: "ibkr_news", status: "skipped", reason_code: "ibkr_gateway_busy",
        blocked_by: { job_name: null, source: null, pid: null, run_id: null, started_at: null, acquired_at: null },
      } }],
    ]);
    const harness = await renderControls({ scopes: ["non_macro"] });
    try {
      const status = harness.host.querySelector('[data-source-id="ibkr_news"] .ds-last-run-cell')!;
      expect(status.textContent).toContain(locale === "en" ? "Unknown owner" : "擁有者未知");
      expect(status.textContent).not.toContain("collect.ibkr_prices");
      expect(status.textContent).not.toContain(locale === "en" ? "Lock acquired:" : "取得鎖定：");
    } finally { harness.unmount(); }
  });
});

describe("Data schedule controls", () => {
  it("shows partial Finnhub request and stored counts with the failed symbol", async () => {
    await i18n.changeLanguage("en");
    const id = "finnhub_earnings_calendar";
    const state = failedMacro(id, "partial");
    const result = macroResult(id, "partial", "finnhub_transport_failed");
    const collect = result.collect as any;
    collect.events_inserted = 0;
    collect.events_unchanged = 3;
    collect.requests[0].symbol = "PLTR";
    collect.requests.push(...Array.from({ length: 16 }, (_, i) => ({
      dataset: "earnings", symbol: `OK${i}`, response_state: i < 13 ? "empty" : "data",
      rows_received: i < 13 ? 0 : 1, rows_accepted: i < 13 ? 0 : 1, rows_rejected: 0,
    })));
    state.durable_state!.last_result = result;
    controls.schedule = { sources: { [id]: state } };
    const harness = await renderControls({ scopes: ["macro"] });
    try {
      const text = harness.host.querySelector(".ds-last-run-cell")!.textContent;
      expect(text).toContain("16/17 requests completed");
      expect(text).toContain("13 empty");
      expect(text).toContain("1 with issues");
      expect(text).toContain("3 unchanged");
      expect(text).toContain("PLTR: Provider connection failed");
      expect(text).not.toContain("OK0:");
      expect(text).not.toContain("403");
      expect(runScheduleNow).not.toHaveBeenCalled();
    } finally { harness.unmount(); }
  });

  it("counts a successful empty Finnhub response without implying complete calendar coverage", async () => {
    await i18n.changeLanguage("en");
    const id = "finnhub_earnings_calendar";
    const state = failedMacro(id);
    const result = macroResult(id, "succeeded");
    const collect = result.collect as any;
    collect.requests = [{ dataset: "earnings", symbol: "AAPL", response_state: "empty", rows_received: 0 }];
    state.durable_state!.last_status = "succeeded";
    state.durable_state!.last_result = result;
    controls.schedule = { sources: { [id]: state } };
    const harness = await renderControls({ scopes: ["macro"] });
    try {
      const text = harness.host.querySelector(".ds-last-run-cell")!.textContent;
      expect(text).toContain("1/1 requests completed");
      expect(text).toContain("1 empty");
      expect(text).not.toContain("403");
      expect(harness.host.querySelector(".refresh-err")).toBeNull();
    } finally { harness.unmount(); }
  });
  it.each([
    ["en", "failed"], ["en", "partial"], ["zh-Hant", "failed"], ["zh-Hant", "partial"],
  ] as const)("shows the durable Finnhub endpoint denial for %s %s without changing collection", async (locale, status) => {
    await i18n.changeLanguage(locale);
    controls.schedule = { sources: { finnhub_economic_calendar: failedMacro("finnhub_economic_calendar", status) } };
    const harness = await renderControls({ scopes: ["macro"] });
    try {
      const detail = harness.host.querySelector(".ds-last-run-cell")!;
      expect(detail.textContent).toContain("403");
      expect(detail.textContent).toContain(locale === "en" ? "Finnhub economic calendar" : "Finnhub 經濟日曆");
      expect(detail.textContent).toContain(locale === "en" ? "API key does not establish endpoint access" : "有 API 金鑰不代表具備端點權限");
      expect(detail.textContent).not.toMatch(/PRIVATE_PROVIDER_DIAGNOSTIC|finnhub_forbidden|macro_collection_failed|premium|enterprise/i);
      expect(harness.current().schedule.finnhub_economic_calendar.interval_minutes).toBe(60);
      expect(getSchedule).toHaveBeenCalledOnce();
      expect(putSchedule).not.toHaveBeenCalled();
      expect(runScheduleNow).not.toHaveBeenCalled();
    } finally { harness.unmount(); }
  });

  it.each([
    ["finnhub_earnings_calendar", "Finnhub earnings calendar"],
    ["finnhub_ipo_calendar", "Finnhub IPO calendar"],
  ])("keeps the endpoint reason scoped to %s", async (id, label) => {
    await i18n.changeLanguage("en");
    controls.schedule = { sources: { [id]: failedMacro(id) } };
    const harness = await renderControls({ scopes: ["macro"] });
    try {
      const detail = harness.host.querySelector(".ds-last-run-cell")!;
      expect(detail.textContent).toContain(`${label}:`);
      expect(detail.textContent).toContain("403");
      expect(detail.textContent).not.toContain("economic calendar");
    } finally { harness.unmount(); }
  });

  it.each(["live", "job envelope", "job normalized"])("reads the typed receipt from a current %s result", async (origin) => {
    const id = "finnhub_economic_calendar";
    const state = failedMacro();
    state.durable_state = null;
    state.last_result = origin === "live" ? { ...macroResult(), at: "2026-09-27T01:01:00Z" } : null;
    controls.schedule = { sources: { [id]: state } };
    const harness = await renderControls({ scopes: ["macro"] });
    try {
      if (origin !== "live") act(() => harness.current().replaceJobFacts({
        [state.job_name]: {
          status: "failed", finished_at: "2026-09-27T01:01:00Z",
          result: origin === "job envelope" ? macroResult() : macroResult().collect,
        },
      }));
      expect(harness.host.querySelector(".ds-last-run-cell")?.textContent).toContain("403");
    } finally { harness.unmount(); }
  });

  it.each([
    ["finnhub_unauthorized", "401"],
    ["finnhub_rate_limited", "429"],
    ["finnhub_transport_failed", "Provider connection failed"],
    ["finnhub_calendar_response_invalid", "Invalid calendar response"],
    ["finnhub_calendar_rows_rejected", "Calendar rows rejected"],
    ["PRIVATE_TOKEN=secret", "Macro collection issue"],
  ])("localizes %s without exposing raw diagnostics", async (code, expected) => {
    await i18n.changeLanguage("en");
    const state = failedMacro();
    state.durable_state!.last_result = macroResult("finnhub_economic_calendar", "failed", code);
    state.durable_state!.last_error = "PRIVATE_TOKEN=secret";
    controls.schedule = { sources: { finnhub_economic_calendar: state } };
    const harness = await renderControls({ scopes: ["macro"] });
    try {
      const text = harness.host.querySelector(".ds-last-run-cell")!.textContent;
      expect(text).toContain(expected);
      expect(text).not.toMatch(/PRIVATE_|finnhub_|secret/);
    } finally { harness.unmount(); }
  });

  it.each(["durable", "live", "job"])("does not revive an older denial after a newer %s success", async (latest) => {
    const state = failedMacro();
    const previousResult = macroResult();
    const success = { source: "finnhub_economic_calendar", status: "succeeded", at: "2026-09-27T02:01:00Z" };
    if (latest === "durable") {
      state.durable_state = {
        ...state.durable_state!, last_status: "succeeded", last_error: null,
        last_result: success, last_attempt: "2026-09-27T02:00:00Z", updated_at: "2026-09-27T02:01:00Z",
      };
      state.last_result = { ...previousResult, at: "2026-09-27T01:01:00Z" };
    } else if (latest === "live") state.last_result = success;
    controls.schedule = { sources: { finnhub_economic_calendar: state } };
    const harness = await renderControls({ scopes: ["macro"] });
    try {
      act(() => harness.current().replaceJobFacts({
        [state.job_name]: latest === "job"
          ? { status: "succeeded", finished_at: "2026-09-27T02:01:00Z", result: success }
          : { status: "failed", finished_at: "2026-09-27T01:01:00Z", result: previousResult },
      }));
      expect(harness.host.querySelector(".ds-last-run-cell")?.textContent).not.toContain("403");
    } finally { harness.unmount(); }
  });

  it("replaces the displayed denial with a newer success while retaining older job facts", async () => {
    const state = failedMacro();
    controls.schedule = { sources: { finnhub_economic_calendar: state } };
    const harness = await renderControls({ scopes: ["macro"] });
    try {
      act(() => harness.current().replaceJobFacts({
        [state.job_name]: { status: "failed", finished_at: "2026-09-27T01:01:00Z", result: macroResult() },
      }));
      expect(harness.host.querySelector(".ds-last-run-cell")?.textContent).toContain("403");
      state.durable_state = {
        ...state.durable_state!, last_status: "succeeded", last_error: null, last_result: null,
        last_attempt: "2026-09-27T02:00:00Z", updated_at: "2026-09-27T02:01:00Z",
      };
      await act(async () => { await harness.current().reloadSchedule(); });
      expect(harness.host.querySelector(".ds-last-run-cell")?.textContent).not.toContain("403");
    } finally { harness.unmount(); }
  });

  it.each([null, "invalid-time", "2026-09-27T01:01:00Z"])("does not assert a current denial when success cannot be ordered at %s", async (finishedAt) => {
    const state = failedMacro();
    controls.schedule = { sources: { finnhub_economic_calendar: state } };
    const harness = await renderControls({ scopes: ["macro"] });
    try {
      act(() => harness.current().replaceJobFacts({
        [state.job_name]: { status: "succeeded", finished_at: finishedAt, result: { status: "succeeded" } },
      }));
      expect(harness.host.querySelector(".ds-last-run-cell")?.textContent).not.toContain("403");
    } finally { harness.unmount(); }
  });

  it("uses a generic reason for a newer failure instead of borrowing an older typed denial", async () => {
    await i18n.changeLanguage("en");
    const state = failedMacro();
    state.last_result = { source: "finnhub_economic_calendar", status: "failed", at: "2026-09-27T02:01:00Z" };
    controls.schedule = { sources: { finnhub_economic_calendar: state } };
    const harness = await renderControls({ scopes: ["macro"] });
    try {
      const text = harness.host.querySelector(".ds-last-run-cell")!.textContent;
      expect(text).toContain("Macro collection issue");
      expect(text).not.toContain("403");
    } finally { harness.unmount(); }
  });

  it.each(["succeeded", "running", "skipped"])("ignores leftover receipt details when the durable outcome is %s", async (status) => {
    const state = failedMacro();
    state.durable_state!.last_status = status;
    controls.schedule = { sources: { finnhub_economic_calendar: state } };
    const harness = await renderControls({ scopes: ["macro"] });
    try {
      expect(harness.host.querySelector(".ds-last-run-cell")?.textContent).not.toContain("403");
    } finally { harness.unmount(); }
  });

  it.each(["zh-Hant", "en"])("shows one live status and prevents duplicate runs in %s", async (language) => {
    await i18n.changeLanguage(language);
    controls.schedule = response([["polygon_news", {
      running: true,
      progress: { done: 9, total: 183, current: "AMAT" },
      last_result: { source: "polygon_news", status: "skipped" },
      durable_state: {
        last_status: "running",
        last_error: null,
        continuation: null,
        last_attempt: "2026-08-13T01:00:00Z",
        updated_at: "2026-08-13T01:00:00Z",
      },
    }]]);
    const harness = await renderControls({ scopes: ["non_macro"] });
    try {
      act(() => harness.current().replaceJobFacts({
        "collect.polygon_news": { status: "running" },
      }));
      const row = harness.host.querySelector("tbody tr")!;
      const runningLabel = i18n.t(($) => $.actions.running, { ns: "settings" });
      expect(row.textContent!.split(runningLabel)).toHaveLength(2);
      expect(row.querySelectorAll('[data-state="running"]')).toHaveLength(1);
      expect(row.textContent).toContain(language === "en" ? "New trigger skipped" : "新觸發已略過");
      expect(row.querySelector("[role='progressbar']")?.getAttribute("aria-valuenow")).toBe("9");

      const run = row.querySelector<HTMLButtonElement>("button[aria-label]")!;
      expect(run).not.toBeNull();
      expect(run.disabled).toBe(true);
      act(() => run.click());
      expect(runScheduleNow).not.toHaveBeenCalled();

      controls.schedule = response([["polygon_news"]]);
      await act(async () => {
        harness.current().replaceJobFacts({
          "collect.polygon_news": { status: "succeeded", finished_at: "2026-08-13T01:02:00Z" },
        });
        await harness.current().pollSchedule();
      });
      expect(row.querySelector("[role='progressbar']")).toBeNull();
      expect(row.textContent).not.toContain(runningLabel);
      expect(row.textContent).toContain(language === "en" ? "Last run succeeded" : "上次成功");
      expect(run.disabled).toBe(false);
      await act(async () => run.click());
      expect(controls.runCalls).toEqual(["polygon_news"]);
    } finally {
      harness.unmount();
    }
  });

  it("keeps the previous failure and skipped trigger visible during an indeterminate retry", async () => {
    controls.schedule = response([["ibkr_prices", {
      running: true,
      last_result: { source: "ibkr_prices", status: "skipped" },
      durable_state: {
        last_status: "failed",
        last_error: IBKR_GATEWAY_UNAVAILABLE,
        continuation: null,
        last_attempt: "2026-08-13T01:00:00Z",
        updated_at: "2026-08-13T01:00:00Z",
      },
    }]]);
    const harness = await renderControls({ scopes: ["non_macro"] });
    try {
      act(() => harness.current().replaceJobFacts({
        "collect.ibkr_prices": { status: "failed", finished_at: "2026-08-13T01:02:00Z" },
      }));
      const status = harness.host.querySelector(".ds-last-run-cell")!;
      expect(status.textContent).toContain("執行中");
      expect(status.textContent).toContain("最近一次");
      expect(status.textContent).toContain("IBKR Gateway 無法連線");
      expect(status.textContent).toContain("新觸發已略過");
      expect(status.textContent).toContain("08-13");
      expect(status.querySelector("[role='progressbar']")).toBeNull();
      expect(status.textContent).not.toContain("0%");
    } finally {
      harness.unmount();
    }
  });

  it("shares one schedule read across visible consumers", async () => {
    vi.useFakeTimers();
    const harness = await renderControls({ consumers: 2 });
    const dataSourcesOwner = readFileSync("src/settings/DataSourcesSection.tsx", "utf8");

    expect(getSchedule).toHaveBeenCalledOnce();
    expect(harness.current(0)).toBe(harness.current(1));
    expect(Object.keys(harness.current(0).schedule)).toEqual([
      "polygon_news",
      "fred_series",
      "fred_release_dates",
    ]);
    act(() => { vi.advanceTimersByTime(30_000); });
    await settle();
    expect(getSchedule).toHaveBeenCalledTimes(2);
    expect(dataSourcesOwner).toContain("useSharedDataScheduleControls()");
    expect(dataSourcesOwner).not.toContain("useDataScheduleControls(settingsReadCache)");
    expect(dataSourcesOwner).toContain("<DataScheduleTable");
    expect(dataSourcesOwner).not.toMatch(/\bgetSchedule\b|\bputSchedule\b|\brunScheduleNow\b/);
    harness.unmount();
  });

  it("partitions schedule rows by write target without changing registry truth", async () => {
    controls.schedule = response([
      ["polygon_news", { write_target: "market_data.db" }],
      ["fred_series", { write_target: "macro_calendar.db" }],
      ["future_macro_source_v9", { write_target: "macro_calendar.db" }],
      ["future_local_source_v9", { write_target: "future_local.db" }],
    ]);
    const harness = await renderControls({
      consumers: 2,
      scopes: ["non_macro", "macro"],
    });

    const renderedIds = (scope: "macro" | "non_macro") => Array.from(
      harness.host.querySelectorAll(
        `[data-schedule-scope='${scope}'] tbody tr`,
      ),
      (row) => row.getAttribute("data-source-id"),
    );
    const nonMacro = renderedIds("non_macro");
    const macro = renderedIds("macro");
    expect(nonMacro).toEqual([
      "polygon_news",
      "future_local_source_v9",
    ]);
    expect(macro).toEqual([
      "fred_series",
      "future_macro_source_v9",
    ]);
    expect(nonMacro.filter((sourceId) => macro.includes(sourceId))).toEqual([]);
    expect([...nonMacro, ...macro].sort()).toEqual(
      Object.keys(harness.current().schedule).sort(),
    );
    expect(harness.current(0)).toBe(harness.current(1));
    for (const row of harness.host.querySelectorAll("tbody tr")) {
      expect(row.querySelector("input[type='checkbox']")).not.toBeNull();
      expect(row.querySelector("input[type='number']")).not.toBeNull();
      expect(row.querySelector("button")?.hasAttribute("disabled")).toBe(false);
    }
    harness.unmount();
  });

  it("manual run sends exactly one POST and follows terminal state", async () => {
    const idle = response([["fred_series"]]);
    const running = response([["fred_series", {
      running: true,
      durable_state: {
        last_status: "running",
        last_error: null,
        continuation: null,
        last_attempt: "2026-08-13T01:00:00Z",
        updated_at: "2026-08-13T01:00:00Z",
      },
    }]]);
    const complete = response([["fred_series", {
      running: false,
      last_result: { source: "fred_series", status: "succeeded" },
      durable_state: {
        last_status: "succeeded",
        last_error: null,
        continuation: null,
        last_attempt: "2026-08-13T01:00:00Z",
        updated_at: "2026-08-13T01:02:00Z",
      },
    }]]);
    controls.schedule = idle;
    const harness = await renderControls();
    vi.mocked(getSchedule).mockClear();
    const oldPoll = deferred<ScheduleResponse>();
    controls.scheduleQueue = [oldPoll.promise, running, complete];
    let passivePoll!: Promise<void>;
    act(() => {
      passivePoll = harness.current().pollSchedule();
    });
    await settle();
    expect(getSchedule).toHaveBeenCalledOnce();

    let firstRun!: Promise<void>;
    let duplicateRun!: Promise<void>;
    act(() => {
      firstRun = harness.current().runNow("fred_series");
      duplicateRun = harness.current().runNow("fred_series");
    });
    await settle();
    expect(getSchedule).toHaveBeenCalledTimes(3);
    oldPoll.resolve(idle);
    await act(async () => {
      await Promise.all([passivePoll, firstRun, duplicateRun]);
    });
    expect(runScheduleNow).toHaveBeenCalledOnce();
    expect(harness.current().schedule.fred_series.durable_state.last_status).toBe("succeeded");
    harness.unmount();

    vi.mocked(getSchedule).mockClear();
    vi.mocked(runScheduleNow).mockClear();
    const cache = createSettingsReadCache();
    cache.replace("macro_status", { marker: "status" });
    cache.replace("macro_snapshot", { marker: "snapshot" });
    const beforeFastRun = response([["fred_series", {
      last_attempt_at: "2026-08-13T01:00:00Z",
      last_result: { source: "fred_series", status: "succeeded", at: "2026-08-13T01:00:01Z" },
    }]]);
    const fastComplete = response([["fred_series", {
      last_attempt_at: "2026-08-13T01:10:00Z",
      last_result: { source: "fred_series", status: "succeeded", at: "2026-08-13T01:10:01Z" },
      durable_state: {
        last_status: "succeeded",
        last_error: null,
        continuation: null,
        last_attempt: "2026-08-13T01:10:00Z",
        updated_at: "2026-08-13T01:10:01Z",
      },
    }]]);
    controls.schedule = beforeFastRun;
    const fastHarness = await renderControls({ cache });
    controls.runResult = { source: "fred_series", status: "started" };
    controls.scheduleQueue = [fastComplete, fastComplete];
    await act(async () => {
      await fastHarness.current().runNow("fred_series");
    });

    expect(runScheduleNow).toHaveBeenCalledOnce();
    expect(fastHarness.current().schedule.fred_series.running).toBe(false);
    expect(cache.inspect("macro_status")).toEqual({ status: "missing" });
    expect(cache.inspect("macro_snapshot")).toEqual({ status: "missing" });
    fastHarness.unmount();
  });

  it("enable and interval mutations invalidate the shared schedule key", async () => {
    const cache = createSettingsReadCache();
    cache.replace("provider_health", { marker: "health" });
    cache.replace("macro_status", { marker: "macro" });
    const invalidations: string[] = [];
    cache.subscribeInvalidation("data_schedule", (key) => invalidations.push(key));
    cache.subscribeInvalidation("provider_health", (key) => invalidations.push(key));
    const harness = await renderControls({ cache });

    await act(async () => {
      await harness.current().setEnabled("fred_series", false);
    });
    act(() => harness.current().setIntervalDraft("fred_series", "10080"));
    await settle();
    await act(async () => {
      await harness.current().applyInterval("fred_series");
    });

    expect(controls.putCalls).toEqual([
      { source: "fred_series", body: { enabled: false } },
      { source: "fred_series", body: { interval_minutes: 10080 } },
    ]);
    expect(invalidations).toEqual([
      "data_schedule",
      "provider_health",
      "data_schedule",
      "provider_health",
    ]);
    expect(cache.inspect("macro_status")).toMatchObject({ status: "fresh" });
    harness.unmount();
  });

  it("successful macro sources invalidate exact stored data keys", async () => {
    const series = await transitionFromRunning("fred_series", "succeeded");
    expect(series.cache.inspect("macro_status")).toEqual({ status: "missing" });
    expect(series.cache.inspect("macro_snapshot")).toEqual({ status: "missing" });
    expect(series.cache.inspect("news_status")).toMatchObject({ status: "fresh" });
    series.harness.unmount();

    const release = await transitionFromRunning("fred_release_dates", "succeeded");
    expect(release.cache.inspect("macro_status")).toEqual({ status: "missing" });
    expect(release.cache.inspect("macro_snapshot")).toMatchObject({ status: "fresh" });
    expect(release.cache.inspect("news_status")).toMatchObject({ status: "fresh" });
    release.harness.unmount();
  });

  it("skipped and busy macro runs do not invalidate stored data keys", async () => {
    for (const status of ["skipped", "busy"]) {
      const result = await transitionFromRunning("fred_series", status);
      expect(result.cache.inspect("macro_status"), status).toMatchObject({ status: "fresh" });
      expect(result.cache.inspect("macro_snapshot"), status).toMatchObject({ status: "fresh" });
      result.harness.unmount();
    }
  });

  it.each([
    ["fred_series", "missing"],
    ["fred_release_dates", "fresh"],
    ["finnhub_economic_calendar", "fresh"],
    ["finnhub_earnings_calendar", "fresh"],
    ["finnhub_ipo_calendar", "fresh"],
  ])("failed macro attempts for %s invalidate possible committed writes", async (id, snapshotStatus) => {
    const { cache, harness } = await transitionFromRunning(id, "failed");
    expect(cache.inspect("macro_status")).toEqual({ status: "missing" });
    expect(cache.inspect("macro_snapshot")).toMatchObject({ status: snapshotStatus });
    expect(cache.inspect("news_status")).toMatchObject({ status: "fresh" });
    harness.unmount();
  });

  it.each([
    ["fred_series", "missing"],
    ["fred_release_dates", "fresh"],
    ["finnhub_economic_calendar", "fresh"],
    ["finnhub_earnings_calendar", "fresh"],
    ["finnhub_ipo_calendar", "fresh"],
  ])("partial macro completion for %s invalidates only owned cache keys", async (id, snapshotStatus) => {
    const { cache, harness } = await transitionFromRunning(id, "partial");
    expect(cache.inspect("macro_status")).toEqual({ status: "missing" });
    expect(cache.inspect("macro_snapshot")).toMatchObject({ status: snapshotStatus });
    expect(cache.inspect("news_status")).toMatchObject({ status: "fresh" });
    harness.unmount();
  });

  it.each(["partial", "failed"])("fast %s macro completions invalidate once without an observed running state", async (status) => {
    const cache = createSettingsReadCache();
    controls.schedule = response([["fred_series"]]);
    const harness = await renderControls({ cache });
    cache.replace("macro_status", { marker: "status" });
    cache.replace("macro_snapshot", { marker: "snapshot" });
    cache.replace("news_status", { marker: "news" });
    controls.schedule = response([["fred_series", {
      last_attempt_at: "2026-08-13T01:10:00Z",
      last_result: { source: "fred_series", status, at: "2026-08-13T01:10:01Z" },
      durable_state: {
        last_status: status,
        last_error: `macro_collection_${status}`,
        continuation: null,
        last_attempt: "2026-08-13T01:10:00Z",
        updated_at: "2026-08-13T01:10:01Z",
      },
    }]]);
    await act(async () => { await harness.current().pollSchedule(); });
    expect(cache.inspect("macro_status")).toEqual({ status: "missing" });
    expect(cache.inspect("macro_snapshot")).toEqual({ status: "missing" });
    expect(cache.inspect("news_status")).toMatchObject({ status: "fresh" });
    cache.replace("macro_status", { marker: "new status" });
    cache.replace("macro_snapshot", { marker: "new snapshot" });
    await act(async () => { await harness.current().pollSchedule(); });
    expect(cache.inspect("macro_status")).toMatchObject({ status: "fresh" });
    expect(cache.inspect("macro_snapshot")).toMatchObject({ status: "fresh" });
    harness.unmount();
  });

  it("classifies future macro sources by write target and fails closed to both macro keys", async () => {
    const result = await transitionFromRunning(
      "future_macro_source_v9",
      "succeeded",
      "macro_calendar.db",
    );

    expect(result.cache.inspect("macro_status")).toEqual({ status: "missing" });
    expect(result.cache.inspect("macro_snapshot")).toEqual({ status: "missing" });
    expect(result.cache.inspect("news_status")).toMatchObject({ status: "fresh" });
    result.harness.unmount();
  });

  it("mount idle focus visibility and local status reload send zero POSTs", async () => {
    vi.useFakeTimers();
    const harness = await renderControls();

    await act(async () => {
      await vi.advanceTimersByTimeAsync(30_000);
      window.dispatchEvent(new Event("focus"));
      document.dispatchEvent(new Event("visibilitychange"));
      await harness.current().reloadSchedule();
    });

    expect(vi.mocked(getSchedule).mock.calls.length).toBeGreaterThanOrEqual(3);
    expect(putSchedule).not.toHaveBeenCalled();
    expect(runScheduleNow).not.toHaveBeenCalled();
    harness.unmount();
  });
});
