/** @vitest-environment jsdom */
import { readFileSync } from "node:fs";

import React from "react";
import { act } from "react";
import { createRoot } from "react-dom/client";
import i18n from "i18next";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  getDataSourceCatalog,
  getModelCatalog,
  getProvidersConfig,
  getProvidersHealth,
  getSAExtensionHealth,
  getSchedule,
  putProviderConfig,
  testProvider,
  type ModelCatalog,
  type ModelTask,
  type ProviderHealth,
  type ProvidersHealthResponse,
  type TaskRoute,
} from "./api";
import { formatSystemTimestamp } from "./timeDisplay";
import type { SettingsNavigationGuardReporter } from "./settings/settingsNavigationGuard";
import {
  createSettingsReadCache,
  tradingDayCoverageKey,
  type SettingsReadCache,
} from "./settings/settingsReadCache";

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean })
  .IS_REACT_ACT_ENVIRONMENT = true;

const mocked = vi.hoisted(() => ({
  providerHealthDetail: "PLANTED_PROVIDER_HEALTH_DETAIL",
  providerHealthError: "PLANTED_PROVIDER_HEALTH_ERROR",
  scheduleStaleReason: "PLANTED_SCHEDULE_STALE_REASON",
  extensionDetail: "PLANTED_EXTENSION_DETAIL",
  providerTestDetail: "PLANTED_PROVIDER_TEST_DETAIL",
  providersConfig: {
    providers: {
      massive: {
        fields: [{
          field: "api_key",
          label: "PLANTED_CONFIG_API_KEY_LABEL",
          secret: true,
          env_var: "MASSIVE_API_KEY",
          app_value_set: false,
          app_value_masked: null,
          effective_source: "missing",
          needs_import: false,
          import_source: null,
          importable_env_vars: [],
          defaulted: false,
          guarded: false,
          guard_reason: null,
        }],
        testable: true,
        default_available: false,
      },
      ibkr: {
        fields: [
          {
            field: "host",
            label: "PLANTED_CONFIG_HOST_LABEL",
            secret: false,
            env_var: "IBKR_HOST",
            app_value_set: true,
            app_value_masked: "192.0.2.42",
            effective_source: "app",
            needs_import: false,
            import_source: null,
            importable_env_vars: ["IBKR_HOST"],
            defaulted: false,
            guarded: false,
            guard_reason: null,
          },
          {
            field: "port",
            label: "PLANTED_CONFIG_PORT_LABEL",
            secret: false,
            env_var: "IBKR_PORT",
            app_value_set: true,
            app_value_masked: "4001",
            effective_source: "app",
            needs_import: false,
            import_source: null,
            importable_env_vars: ["IBKR_PORT"],
            defaulted: false,
            guarded: false,
            guard_reason: null,
          },
          {
            field: "client_id",
            label: "PLANTED_CONFIG_CLIENT_ID_LABEL",
            secret: false,
            env_var: "IBKR_CLIENT_ID",
            client_id_domains: [
              { domain: "manual", label: "PLANTED_DOMAIN_MANUAL", offset: 0, effective_id: 1 },
              { domain: "options", label: "PLANTED_DOMAIN_OPTIONS", offset: 10, effective_id: 11 },
              { domain: "prices", label: "PLANTED_DOMAIN_PRICES", offset: 20, effective_id: 21 },
              { domain: "news", label: "PLANTED_DOMAIN_NEWS", offset: 30, effective_id: 31 },
              { domain: "iv", label: "PLANTED_DOMAIN_IV", offset: 40, effective_id: 41 },
            ],
            app_value_set: true,
            app_value_masked: "1",
            effective_source: "app",
            needs_import: false,
            import_source: null,
            importable_env_vars: ["IBKR_CLIENT_ID"],
            defaulted: true,
            guarded: true,
            guard_reason: "PLANTED_CONFIG_GUARD_REASON",
          },
        ],
        testable: true,
        default_available: false,
      },
    },
    setup: {
      required: true,
      code: "provider_config_setup_required",
      reason: "PLANTED_PROVIDER_SETUP_REASON",
    },
    env_fallback: { enabled: false, source: "default" },
  },
  longSkipReason:
    "scheduler lock refused because another collector process is still holding collect.polygon_news; " +
    "pid=42391 host=collector.example.invalid elapsed=1842s lock_path=<repo-root>/data/locks/collect.polygon_news.lock",
  longDurableError:
    "IBKR historical data request failed after bounded retries: HMDS query returned no data for HAPN on 2026-06-05 " +
    "during afternoon recovery window; clientId=11 requestId=980123 pacing bucket=hist_15m",
  scheduleRunning: false,
  scheduleProgress: null as { done: number; total: number; current: string } | null,
  scheduleLastAttemptAt: "2026-07-14T10:00:00Z",
  scheduleUpdatedAt: "2026-07-14T10:01:00Z",
  ibkrBodyBacklogMode: "legacy" as "legacy" | "succeeded" | "partial" | "entitlement",
  priceScheduleMode: "blank" as "blank" | "partial",
  importCalls: [] as Array<{ provider: string; field: string; sourceEnvVar?: string | null }>,
  putCalls: [] as Array<{ provider: string; fields: Record<string, string | null>; confirmGuarded?: Record<string, boolean> }>,
}));

const emptyCatalog: ModelCatalog = {
  providers: ["anthropic", "openai"],
  tasks: [],
  models: [],
  effort_options: { anthropic: [], openai: [] },
  routes: {} as Record<ModelTask, TaskRoute>,
  credentials: { anthropic: [], openai: [] },

};

const health: ProvidersHealthResponse = {
  providers: [
    { id: "massive", label: "PLANTED_PROVIDER_MASSIVE_LABEL", kind: "news", status: "not_configured", config_error: { code: "provider_config_missing", status: "not_configured", provider: "massive", field: "api_key" }, enabled: true, key_present: false, key_source: "missing", key_vars: ["MASSIVE_API_KEY"], last_success_at: null, last_attempt_at: null, last_error: null, detail: mocked.providerHealthDetail, signals: {}, key_import_suggested: false },
    { id: "ibkr", label: "PLANTED_PROVIDER_IBKR_LABEL", kind: "market", status: "no_signal", enabled: true, key_present: true, key_source: "app", key_vars: ["IBKR_HOST", "IBKR_PORT"], last_success_at: null, last_attempt_at: null, last_error: mocked.providerHealthError, detail: mocked.providerHealthDetail, signals: {}, key_import_suggested: false },
    {
      id: "fred",
      label: "PLANTED_PROVIDER_FRED_LABEL",
      kind: "macro",
      status: "connected",
      enabled: null,
      key_present: true,
      key_source: "app",
      key_vars: ["FRED_API_KEY"],
      last_success_at: "2026-06-25T01:09:52Z",
      last_attempt_at: null,
      last_error: null,
      detail: "local snapshot 29571 observations · 11 series · latest fetched 2026-06-25T01:09:52Z · auto-refresh off",
      signals: {
        auto_refresh_enabled: false,
        local_snapshot: {
          available: true,
          series_count: 11,
          observation_count: 29571,
          release_dates_count: 4659,
          latest_fetched_at: "2026-06-25T01:09:52Z",
        },
      },
      key_import_suggested: false,
    },
    {
      id: "retired_provider",
      label: "PLANTED_UNKNOWN_PROVIDER_LABEL",
      kind: "macro",
      status: "disabled",
      enabled: false,
      disabled_reason: "retired",
      key_present: true,
      key_source: "not_required",
      key_vars: [],
      last_success_at: null,
      last_attempt_at: null,
      last_error: null,
      detail: "",
      signals: {},
      key_import_suggested: false,
    },
  ],
  generated_at: "2026-07-02T00:00:00+00:00",
  jobs: {},
  local_market: { db_exists: true, sync: {} },
  notes: [],
};

vi.mock("./api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./api")>();
  return {
    ...actual,
    getDataSourceCatalog: vi.fn(async () => ({ scope: "current_integrations_and_candidates", categories: [] })),
    getDataSourceRoutes: vi.fn(async () => ({
      routes: [],
      financial_datasets_budget: {
        enabled: false, daily_request_limit: null, requests_per_minute: null,
        setting_source: "default", state: "disabled", error_code: null,
      },
    })),
    getModelCatalog: vi.fn(async () => emptyCatalog),
    getSchedule: vi.fn(async () => ({
      sources: {
        polygon_news: {
          label: "PLANTED_SCHEDULE_POLYGON_LABEL",
          description: "PLANTED_SCHEDULE_POLYGON_DESCRIPTION",
          ibkr: false,
          provider_fetch: true,
          source_mode: "direct_local",
          write_target: "market_data.db",
          source_badges: ["Massive", "直寫本地"],
          enabled: true,
          interval_minutes: 30,
          default_interval_minutes: 30,
          running: mocked.scheduleRunning,
          progress: mocked.scheduleProgress,
          last_attempt_at: "2026-07-04T00:00:00+00:00",
          last_result: {
            source: "polygon_news",
            status: "skipped",
            reason: mocked.longSkipReason,
            at: "2026-07-04T00:00:00+00:00",
          },
          durable_state: {
            last_status: "failed",
            last_error: mocked.longDurableError,
            continuation: null,
            last_attempt: "2026-07-04T00:00:00+00:00",
            updated_at: "2026-07-04T00:01:00+00:00",
            running_stale: false,
            running_stale_reason: mocked.scheduleStaleReason,
          },
          job_name: "collect.polygon_news",
        },
        ibkr_news: {
          label: "PLANTED_SCHEDULE_IBKR_LABEL",
          description: "PLANTED_SCHEDULE_IBKR_DESCRIPTION",
          ibkr: true,
          provider_fetch: true,
          source_mode: "direct_local",
          write_target: "market_data.db",
          source_badges: [],
          enabled: true,
          interval_minutes: 120,
          default_interval_minutes: 120,
          running: false,
          progress: null,
          last_attempt_at: mocked.scheduleLastAttemptAt,
          last_result: mocked.ibkrBodyBacklogMode === "legacy" ? {
            source: "ibkr_news",
            status: "partial",
            at: "2026-07-14T10:01:00Z",
            collect: {
              status: "partial",
              continuation: {
                deferred_ticker_count: 0,
                deferred_body_count: 99,
                has_cursor: false,
              },
            },
          } : null,
          durable_state: mocked.ibkrBodyBacklogMode === "succeeded" || mocked.ibkrBodyBacklogMode === "entitlement" ? {
            last_status: "succeeded",
            last_error: null,
            continuation: null,
            last_result: {
              source: "ibkr_news",
              status: "succeeded",
              collect: {
                status: "succeeded",
                body_backlog: {
                  status: "ok",
                  due_now: 0,
                  scheduled_later: 2,
                  never_attempted: 0,
                  earliest_next_retry_at: "2026-07-15T06:00:00Z",
                  ...(mocked.ibkrBodyBacklogMode === "entitlement"
                    ? { provider_not_entitled: 78 }
                    : {}),
                },
              },
            },
            last_attempt: mocked.scheduleLastAttemptAt,
            updated_at: mocked.scheduleUpdatedAt,
          } : mocked.ibkrBodyBacklogMode === "partial" ? {
            last_status: "partial",
            last_error: null,
            continuation: null,
            last_result: {
              source: "ibkr_news",
              status: "partial",
              collect: {
                status: "partial",
                legs: { retry: "partial", fresh: "succeeded" },
                body_backlog: {
                  status: "ok",
                  due_now: 0,
                  scheduled_later: 1,
                  never_attempted: 0,
                  earliest_next_retry_at: "2026-07-15T07:00:00Z",
                },
              },
            },
            last_attempt: mocked.scheduleLastAttemptAt,
            updated_at: mocked.scheduleUpdatedAt,
          } : {
            last_status: "partial",
            last_error: null,
            continuation: null,
            last_result: {
              source: "ibkr_news",
              status: "partial",
              collect: {
                status: "partial",
                continuation: {
                  deferred_ticker_count: 0,
                  deferred_body_count: 10,
                  has_cursor: false,
                },
              },
            },
            last_attempt: mocked.scheduleLastAttemptAt,
            updated_at: mocked.scheduleUpdatedAt,
          },
          job_name: "collect.ibkr_news",
        },
        finnhub_news: {
          label: "PLANTED_SCHEDULE_FINNHUB_LABEL",
          description: "PLANTED_SCHEDULE_FINNHUB_DESCRIPTION",
          ibkr: false,
          provider_fetch: true,
          source_mode: "direct_local",
          write_target: "market_data.db",
          source_badges: [],
          enabled: true,
          interval_minutes: 60,
          default_interval_minutes: 60,
          running: false,
          progress: null,
          last_attempt_at: "2026-07-04T00:00:00+00:00",
          last_result: null,
          durable_state: {
            last_status: "skipped",
            last_error: null,
            continuation: null,
            last_attempt: "2026-07-04T00:00:00+00:00",
            updated_at: "2026-07-04T00:01:00+00:00",
          },
          job_name: "collect.finnhub_news",
        },
        ibkr_prices: {
          label: "PLANTED_SCHEDULE_IBKR_PRICES_LABEL",
          description: "PLANTED_SCHEDULE_IBKR_PRICES_DESCRIPTION",
          ibkr: true,
          provider_fetch: true,
          source_mode: "direct_local",
          write_target: "market_data.db",
          source_badges: [],
          enabled: true,
          interval_minutes: 60,
          default_interval_minutes: 60,
          running: false,
          progress: null,
          last_attempt_at: null,
          last_result: mocked.priceScheduleMode === "partial" ? {
            source: "ibkr_prices",
            status: "partial",
            collect: {
              status: "partial",
              tickers_scanned: 150,
              succeeded_ticker_count: 149,
              gaps_found: 150,
              rows_added: 3874,
              error_count: 1,
              error_tickers: ["LCID"],
              unresolved_after_fetch_count: 1,
              unresolved_after_fetch_tickers: ["LCID"],
            },
          } : null,
          durable_state: mocked.priceScheduleMode === "partial" ? {
            last_status: "partial",
            last_error: null,
            continuation: null,
            last_result: {
              source: "ibkr_prices",
              status: "partial",
              collect: {
                status: "partial",
                tickers_scanned: 150,
                succeeded_ticker_count: 149,
                gaps_found: 150,
                rows_added: 3874,
                error_count: 1,
                error_tickers: ["LCID"],
                unresolved_after_fetch_count: 1,
                unresolved_after_fetch_tickers: ["LCID"],
              },
            },
            last_attempt: "2026-07-28T00:19:00Z",
            updated_at: "2026-07-28T00:22:00Z",
          } : null,
          job_name: "collect.ibkr_prices",
        },
        ...Object.fromEntries([
          ["fred_series", "fetch_fred_series", 1440],
          ["fred_release_dates", "fetch_fred_release_dates", 10080],
          ["finnhub_economic_calendar", "fetch_economic_calendar_recent", 60],
          ["finnhub_earnings_calendar", "fetch_earnings_calendar", 240],
          ["finnhub_ipo_calendar", "fetch_ipo_calendar", 1440],
        ].map(([sourceId, jobName, intervalMinutes]) => [sourceId, {
          label: `PLANTED_SCHEDULE_${String(sourceId).toUpperCase()}_LABEL`,
          description: `PLANTED_SCHEDULE_${String(sourceId).toUpperCase()}_DESCRIPTION`,
          ibkr: false,
          provider_fetch: true,
          source_mode: "direct_local",
          write_target: "macro_calendar.db",
          source_badges: [],
          enabled: false,
          interval_minutes: intervalMinutes,
          default_interval_minutes: intervalMinutes,
          running: false,
          progress: null,
          last_attempt_at: null,
          last_result: null,
          durable_state: null,
          job_name: jobName,
        }])),
      },
    })),
    getProvidersHealth: vi.fn(async () => health),
    getSAExtensionHealth: vi.fn(async () => ({
      chain_state: "degraded" as const,
      generated_at: "2026-07-12T00:00:00+00:00",
      segments: [{
        key: "capture_readback",
        state: "warn" as const,
        detail: mocked.extensionDetail,
      }],
    })),
    getProvidersConfig: vi.fn(async () => mocked.providersConfig),
    importProviderConfigField: vi.fn(async (provider: string, field: string, sourceEnvVar?: string | null) => {
      mocked.importCalls.push({ provider, field, sourceEnvVar });
      return mocked.providersConfig.providers[provider as keyof typeof mocked.providersConfig.providers];
    }),
    putProviderConfig: vi.fn(async (provider: string, fields: Record<string, string | null>, confirmGuarded?: Record<string, boolean>) => {
      mocked.putCalls.push({ provider, fields, confirmGuarded });
      return mocked.providersConfig.providers[provider as keyof typeof mocked.providersConfig.providers];
    }),
    testProvider: vi.fn(async (provider: string) => ({
      provider,
      ok: false,
      latency_ms: 17,
      detail: mocked.providerTestDetail,
    })),
  };
});

import { SettingsView } from "./Settings";
import { DataSourcesSection } from "./settings/DataSourcesSection";
import { DataScheduleControlsProvider } from "./settings/dataScheduleControls";
import { withTestUiLocale } from "./test/testUiLocale";

let root: ReturnType<typeof createRoot> | null = null;
let host: HTMLDivElement | null = null;

function disposeDataSources() {
  if (root) act(() => root!.unmount());
  root = null;
  host?.remove();
  host = null;
}

beforeEach(async () => {
  await i18n.changeLanguage("zh-Hant");
});

afterEach(() => {
  disposeDataSources();
  mocked.importCalls = [];
  mocked.putCalls = [];
  mocked.scheduleRunning = false;
  mocked.scheduleProgress = null;
  mocked.scheduleLastAttemptAt = "2026-07-14T10:00:00Z";
  mocked.scheduleUpdatedAt = "2026-07-14T10:01:00Z";
  mocked.ibkrBodyBacklogMode = "legacy";
  mocked.priceScheduleMode = "blank";
  vi.useRealTimers();
  vi.restoreAllMocks();
  vi.mocked(getProvidersHealth).mockReset().mockImplementation(async () => health);
});

async function renderDataSources(
  onNavigationGuardChange?: SettingsNavigationGuardReporter,
  developerMode = false,
  settingsReadCache = createSettingsReadCache(),
) {
  window.localStorage.setItem("arkscope.settings.activeGroup.v1", "data_sync");
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  await act(async () => {
    root!.render(onNavigationGuardChange
      ? React.createElement(
          DataScheduleControlsProvider,
          {
            settingsReadCache,
            children: React.createElement(DataSourcesSection, {
              onNavigationGuardChange,
              developerMode,
              settingsReadCache,
            }),
          },
        )
      : withTestUiLocale(React.createElement(SettingsView, {
          runtime: null,
          developerMode,
          onRuntimeChanged: vi.fn(),
          settingsReadCache,
        })));
  });
  await act(async () => { await Promise.resolve(); });
  await act(async () => { await Promise.resolve(); });
}

function clearDataSourceReadMocks() {
  vi.mocked(getDataSourceCatalog).mockClear();
  vi.mocked(getModelCatalog).mockClear();
  vi.mocked(getSchedule).mockClear();
  vi.mocked(getProvidersHealth).mockClear();
  vi.mocked(getSAExtensionHealth).mockClear();
  vi.mocked(getProvidersConfig).mockClear();
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

function saProviderHealth(overrides: Partial<ProviderHealth> = {}): ProvidersHealthResponse {
  return {
    ...health,
    providers: [{
      id: "seeking_alpha", label: "Seeking Alpha", kind: "capture",
      status: "connected", enabled: null, key_present: true,
      key_source: "not_required", key_vars: [], key_import_suggested: false,
      last_success_at: "2026-09-26T19:59:01Z",
      last_complete_at: "2026-09-26T19:59:01Z", last_complete_scope: "market_news",
      last_attempt_at: "2026-09-26T19:59:01Z", last_attempt_outcome: "complete",
      last_attempt_scope: "market_news", last_error: "alpha_picks_extension_degraded",
      last_error_at: "2026-09-26T19:23:00Z", last_error_scope: "alpha_picks",
      detail: "", signals: {}, ...overrides,
    }],
  };
}

function saHealthRow(): HTMLTableRowElement {
  const row = host!.querySelector<HTMLTableRowElement>("[data-testid='provider-health-scroll'] tbody tr");
  if (!row) throw new Error("missing SA provider health row");
  return row;
}

async function waitForReport(
  callback: ReturnType<typeof vi.fn>,
  predicate: (report: { dirty: boolean; busy: boolean; reason: string | null }) => boolean,
) {
  for (let index = 0; index < 20; index += 1) {
    const report = callback.mock.calls.at(-1)?.[0];
    if (report && predicate(report)) return;
    await act(async () => { await Promise.resolve(); });
  }
  expect(predicate(callback.mock.calls.at(-1)?.[0])).toBe(true);
}

function setInputValue(el: HTMLInputElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
  setter?.call(el, value);
  el.dispatchEvent(new Event("input", { bubbles: true }));
}

function plantPunctuationFixtures(missingBaseId = false): () => void {
  const groupedField = mocked.providersConfig.providers.ibkr.fields.find((field) =>
    field.field === "host") as {
      app_value_set: boolean;
      app_value_masked: string | null;
      effective_source: string;
    } | undefined;
  if (!groupedField) throw new Error("missing grouped config field");
  const clientIdField = mocked.providersConfig.providers.ibkr.fields.find((field) =>
    field.field === "client_id") as {
      client_id_domains: Array<{ domain: string; effective_id: number | null }>;
    } | undefined;
  const manualDomain = clientIdField?.client_id_domains.find((domain) =>
    domain.domain === "manual");
  if (!manualDomain) throw new Error("missing manual client-id domain");
  const previous = {
    appValueSet: groupedField.app_value_set,
    appValueMasked: groupedField.app_value_masked,
    effectiveSource: groupedField.effective_source,
    manualEffectiveId: manualDomain.effective_id,
    scheduleRunning: mocked.scheduleRunning,
  };
  groupedField.app_value_set = false;
  groupedField.app_value_masked = null;
  groupedField.effective_source = "env";
  if (missingBaseId) manualDomain.effective_id = null;
  mocked.scheduleRunning = true;
  return () => {
    groupedField.app_value_set = previous.appValueSet;
    groupedField.app_value_masked = previous.appValueMasked;
    groupedField.effective_source = previous.effectiveSource;
    manualDomain.effective_id = previous.manualEffectiveId;
    mocked.scheduleRunning = previous.scheduleRunning;
  };
}

describe("Settings provider config authority", () => {
  it("renders connection settings while provider health is still pending", async () => {
    const healthValue = await getProvidersHealth();
    const pending = deferred<typeof healthValue>();
    vi.mocked(getProvidersHealth).mockReturnValueOnce(pending.promise);
    await renderDataSources();
    try {
      expect(host!.querySelector("[data-testid='provider-config-scroll'] table")).not.toBeNull();
      expect(host!.querySelector("[data-testid='provider-health-scroll'] table")).toBeNull();
    } finally {
      await act(async () => { pending.resolve(healthValue); });
    }
  });

  it("shows a retryable extension read failure instead of perpetual loading", async () => {
    vi.mocked(getSAExtensionHealth).mockRejectedValueOnce(new Error("PLANTED_LOCAL_HEALTH_READ_FAILURE"));
    await renderDataSources();
    expect(host!.querySelector("[data-testid='sa-health-read-error']")).not.toBeNull();
    expect(host!.querySelector("[data-testid='sa-health-loading']")).toBeNull();
    expect(host!.textContent).not.toContain("PLANTED_LOCAL_HEALTH_READ_FAILURE");
    const recheck = Array.from(host!.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.includes("重新檢查"));
    await act(async () => { recheck!.click(); });
    expect(host!.querySelector("[data-testid='sa-health-read-error']")).toBeNull();
    expect(host!.querySelector("[data-testid='sa-health-scroll'] table")).not.toBeNull();
  });

  it("renders_cached_schedule_health_and_config_before_one_stale_refresh", async () => {
    const now = Date.parse("2026-08-09T02:00:00Z");
    const cache = createSettingsReadCache({ clock: () => now });
    const scheduleValue = await getSchedule();
    const healthValue = await getProvidersHealth();
    const configValue = await getProvidersConfig();
    cache.replace("data_schedule", scheduleValue, now - 120_000);
    cache.replace("provider_health", healthValue, now - 120_000);
    cache.replace("provider_config", configValue, now - 120_000);

    const scheduleRefresh = deferred<typeof scheduleValue>();
    const healthRefresh = deferred<typeof healthValue>();
    const configRefresh = deferred<typeof configValue>();
    vi.mocked(getSchedule).mockReturnValueOnce(scheduleRefresh.promise);
    vi.mocked(getProvidersHealth).mockReturnValueOnce(healthRefresh.promise);
    vi.mocked(getProvidersConfig).mockReturnValueOnce(configRefresh.promise);
    clearDataSourceReadMocks();

    await renderDataSources(vi.fn(), false, cache);

    expect(host!.querySelector("[data-testid='provider-health-scroll'] table")).not.toBeNull();
    expect(host!.querySelector("[data-testid='provider-config-scroll'] table")).not.toBeNull();
    expect(host!.querySelector("[data-testid='schedule-scroll'] table")).not.toBeNull();
    expect(host!.textContent).toContain("config/.env");
    expect(getSchedule).toHaveBeenCalledOnce();
    expect(getProvidersHealth).toHaveBeenCalledOnce();
    expect(getProvidersConfig).toHaveBeenCalledOnce();

    await act(async () => {
      scheduleRefresh.resolve(scheduleValue);
      healthRefresh.resolve(healthValue);
      configRefresh.resolve(configValue);
      await Promise.resolve();
    });
    expect(getSchedule).toHaveBeenCalledOnce();
    expect(getProvidersHealth).toHaveBeenCalledOnce();
    expect(getProvidersConfig).toHaveBeenCalledOnce();
  });

  it("keeps_schedule_polling_mounted_only_with_retained_cache_truth", async () => {
    vi.useFakeTimers();
    vi.setSystemTime("2026-08-09T02:00:00Z");
    const cache = createSettingsReadCache();
    const scheduleValue = structuredClone(await getSchedule());
    scheduleValue.sources.polygon_news.running = true;
    const healthValue = await getProvidersHealth();
    const configValue = await getProvidersConfig();
    cache.replace("data_schedule", scheduleValue);
    cache.replace("provider_health", healthValue);
    cache.replace("provider_config", configValue);
    vi.mocked(getSchedule).mockResolvedValueOnce(scheduleValue);
    clearDataSourceReadMocks();

    await renderDataSources(vi.fn(), false, cache);
    expect(getSchedule).not.toHaveBeenCalled();

    await act(async () => { await vi.advanceTimersByTimeAsync(4_999); });
    expect(getSchedule).not.toHaveBeenCalled();
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(getSchedule).toHaveBeenCalledOnce();

    disposeDataSources();
    await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
    expect(getSchedule).toHaveBeenCalledOnce();
  });

  it("caches_extension_health_only_after_visible_mount_and_manual_recheck", async () => {
    const cache = createSettingsReadCache();
    const first = await getSAExtensionHealth();
    const second = { ...first, generated_at: "2026-08-09T02:05:00+00:00" };
    vi.mocked(getSAExtensionHealth)
      .mockResolvedValueOnce(first)
      .mockResolvedValueOnce(second)
      .mockRejectedValueOnce(new Error("PLANTED_LOCAL_HEALTH_READ_FAILURE"));
    clearDataSourceReadMocks();
    expect(cache.inspect("sa_extension_health").status).toBe("missing");

    await renderDataSources(vi.fn(), false, cache);
    const afterVisibleMount = cache.inspect<typeof first>("sa_extension_health");
    clearDataSourceReadMocks();
    const recheck = Array.from(host!.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.includes("重新檢查"));
    if (!recheck) throw new Error("missing extension recheck button");
    await act(async () => {
      recheck.click();
      await Promise.resolve();
    });
    expect(getSAExtensionHealth).toHaveBeenCalledOnce();
    expect(getSchedule).not.toHaveBeenCalled();
    expect(getProvidersHealth).not.toHaveBeenCalled();
    expect(getProvidersConfig).not.toHaveBeenCalled();
    expect(afterVisibleMount).toMatchObject({ status: "fresh", value: first });
    expect(cache.inspect<typeof second>("sa_extension_health")).toMatchObject({
      status: "fresh",
      value: second,
    });

    clearDataSourceReadMocks();
    await act(async () => {
      recheck.click();
      await Promise.resolve();
    });
    expect(getSAExtensionHealth).toHaveBeenCalledOnce();
    expect(getSchedule).not.toHaveBeenCalled();
    expect(getProvidersHealth).not.toHaveBeenCalled();
    expect(getProvidersConfig).not.toHaveBeenCalled();
    expect(cache.inspect<typeof second>("sa_extension_health")).toMatchObject({
      status: "fresh",
      value: second,
    });
    expect(host!.textContent).not.toContain("PLANTED_LOCAL_HEALTH_READ_FAILURE");
    expect(host!.querySelector("[data-testid='sa-health-read-error']")).not.toBeNull();
    expect(host!.querySelector("[data-testid='sa-health-scroll'] table")).not.toBeNull();
    expect(host!.querySelector(".settings-section > .errorbox")).toBeNull();
    await act(async () => { recheck.click(); });
    expect(host!.querySelector("[data-testid='sa-health-read-error']")).toBeNull();
    expect(host!.querySelector(".settings-section > .errorbox")).toBeNull();
  });

  it("invalidates_price_news_and_unknown_downstream_keys_after_source_completion", async () => {
    vi.useFakeTimers();
    vi.setSystemTime("2026-08-09T02:00:00Z");
    const baseSchedule = await getSchedule();
    const healthValue = await getProvidersHealth();
    const configValue = await getProvidersConfig();
    const extensionValue = await getSAExtensionHealth();

    async function runTransition(
      source: string,
      check: (cache: SettingsReadCache) => void,
    ) {
      disposeDataSources();
      const cache = createSettingsReadCache();
      const sourceState = structuredClone(baseSchedule.sources.polygon_news);
      const running = { sources: { [source]: { ...sourceState, running: true } } };
      const terminal = { sources: { [source]: { ...sourceState, running: false } } };
      cache.replace("data_schedule", running);
      cache.replace("provider_health", healthValue);
      cache.replace("provider_config", configValue);
      cache.replace("sa_extension_health", extensionValue);
      cache.replace("market_data_status", { marker: "market" });
      cache.replace("news_status", { marker: "news" });
      cache.replace("macro_status", { marker: "macro" });
      cache.replace("macro_snapshot", { marker: "snapshot" });
      cache.replace(tradingDayCoverageKey(10), { marker: "coverage" });
      const originalSchedule = vi.mocked(getSchedule).getMockImplementation();
      try {
        vi.mocked(getSchedule).mockResolvedValue(terminal);
        await renderDataSources(vi.fn(), false, cache);
        clearDataSourceReadMocks();
        await act(async () => {
          await vi.advanceTimersByTimeAsync(5_000);
          await Promise.resolve();
        });
        check(cache);
      } finally {
        if (originalSchedule) vi.mocked(getSchedule).mockImplementation(originalSchedule);
      }
    }

    await runTransition("ibkr_prices", (cache) => {
      expect(cache.inspect("market_data_status").status).toBe("missing");
      expect(cache.inspect(tradingDayCoverageKey(10)).status).toBe("missing");
      expect(cache.inspect("news_status").status).toBe("fresh");
      expect(cache.inspect("macro_status").status).toBe("fresh");
    });
    await runTransition("polygon_news", (cache) => {
      expect(cache.inspect("market_data_status").status).toBe("missing");
      expect(cache.inspect("news_status").status).toBe("missing");
      expect(cache.inspect(tradingDayCoverageKey(10)).status).toBe("fresh");
      expect(cache.inspect("macro_status").status).toBe("fresh");
    });
    await runTransition("future_source", (cache) => {
      expect(cache.inspect("market_data_status").status).toBe("missing");
      expect(cache.inspect("news_status").status).toBe("missing");
      expect(cache.inspect(tradingDayCoverageKey(10)).status).toBe("missing");
      expect(cache.inspect("macro_status").status).toBe("missing");
      expect(cache.inspect("macro_snapshot").status).toBe("missing");
      expect(cache.inspect("sa_extension_health").status).toBe("missing");
    });
  });

  it("keeps Massive detached from config-file import while rendering other provenance", async () => {
    const restoreFixtures = plantPunctuationFixtures();
    try {
      const source = readFileSync("src/settings/DataSourcesSection.tsx", "utf8");
      expect(source.match(/providerKeySourceLabel\(f\.effective_source, t\)/g)).toHaveLength(4);
      expect(source).not.toContain("$.dataSources.providers.health.notConfigured");

      await renderDataSources();
      expect(host!.textContent).toContain("來源標示會說明每個值");
      expect(host!.textContent).not.toContain("strict DB-first");
      expect(host!.textContent).toContain("config/.env");
      const groupedConfig = host!.querySelector("[data-testid='ibkr-config-group']");
      expect(groupedConfig?.textContent).toContain("（外部）（環境變數）");
      expect(groupedConfig?.textContent).toContain("基底=1、選擇權=11、股價=21、新聞=31、IV=41");
      const polygonRow = Array.from(host!.querySelectorAll("tr")).find((row) =>
        row.textContent?.includes("Massive") && row.textContent.includes("API key"));
      if (!polygonRow) throw new Error("missing Massive config row");
      expect(polygonRow.textContent).toContain("未設定");
      const refreshButton = host!.querySelector(".settings-section-head button");
      expect(refreshButton?.textContent).toContain("（執行中，自動更新）");
      expect(host!.querySelector(".ds-schedule-protection-note")?.textContent)
        .toContain("執行保護：同一資料來源與 IBKR 工作同時間只執行一次");
      expect(Array.from(polygonRow.querySelectorAll("button")).some((button) =>
        button.textContent?.includes("匯入"))).toBe(false);
      expect(mocked.importCalls).toEqual([]);
    } finally {
      restoreFixtures();
    }
  });

  it("renders and saves the Massive credential under its current provider id", async () => {
    await renderDataSources();

    const polygonRow = Array.from(host!.querySelectorAll("tr")).find((row) =>
      row.textContent?.includes("Massive") && row.textContent.includes("API key"));
    if (!polygonRow) throw new Error("missing Massive config row");
    expect(polygonRow.textContent).not.toContain("(Polygon)");
    const secretInputs = polygonRow.querySelectorAll('input[type="password"]');
    expect(secretInputs).toHaveLength(1);

    await act(async () => {
      setInputValue(secretInputs[0] as HTMLInputElement, "massive-test-key");
    });
    const save = Array.from(polygonRow.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "儲存");
    if (!save) throw new Error("missing Massive credential save button");
    await act(async () => {
      save.click();
      await Promise.resolve();
    });

    expect(mocked.putCalls).toEqual([{
      provider: "massive",
      fields: { api_key: "massive-test-key" },
      confirmGuarded: undefined,
    }]);
  });

  it("runs the Massive connection test only when explicitly requested", async () => {
    vi.mocked(testProvider).mockClear();
    await renderDataSources();
    expect(testProvider).not.toHaveBeenCalled();

    const polygonRow = Array.from(host!.querySelectorAll("tr")).find((row) =>
      row.textContent?.includes("Massive") && row.textContent.includes("API key"));
    if (!polygonRow) throw new Error("missing Massive config row");
    const secretInput = polygonRow.querySelector<HTMLInputElement>('input[type="password"]');
    if (!secretInput) throw new Error("missing Massive credential input");
    await act(async () => {
      setInputValue(secretInput, "massive-test-key");
    });
    const save = Array.from(polygonRow.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "儲存");
    if (!save) throw new Error("missing Massive credential save button");
    await act(async () => {
      save.click();
      await Promise.resolve();
    });
    expect(testProvider).not.toHaveBeenCalled();

    const testButton = Array.from(polygonRow.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "測試");
    if (!testButton) throw new Error("missing Massive connection test button");
    await act(async () => {
      testButton.click();
      await Promise.resolve();
    });

    expect(testProvider).toHaveBeenCalledExactlyOnceWith("massive");
  });

  it("confirms guarded IBKR client id edits", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(true);
    await renderDataSources();
    const input = Array.from(host!.querySelectorAll("input")).find((node) =>
      node.getAttribute("placeholder") === "Client ID") as HTMLInputElement | undefined;
    if (!input) throw new Error("missing client-id input");
    await act(async () => {
      setInputValue(input, "7");
    });
    const ibkrRow = input.closest("tr");
    if (!ibkrRow) throw new Error("missing ibkr config row");
    const saveButton = Array.from(ibkrRow.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("儲存"));
    if (!saveButton) throw new Error("missing save button");
    await act(async () => {
      saveButton.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    });
    expect(mocked.putCalls).toHaveLength(0);
    const dialog = document.querySelector<HTMLElement>('[role="dialog"]');
    expect(dialog?.textContent).toContain("此設定需要確認後才會變更。");
    expect(dialog?.textContent).not.toContain("PLANTED_CONFIG_GUARD_REASON");
    const confirmButton = Array.from(dialog?.querySelectorAll("button") ?? [])
      .find((button) => button.textContent?.trim() === "套用變更");
    if (!confirmButton) throw new Error("missing guarded-edit confirm button");
    await act(async () => {
      confirmButton.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
    });
    expect(mocked.putCalls).toEqual([{
      provider: "ibkr",
      fields: { client_id: "7" },
      confirmGuarded: { client_id: true },
    }]);
  });

  it("cancels_a_guarded_provider_edit_without_mutation_and_restores_focus", async () => {
    vi.spyOn(window, "confirm").mockReturnValue(false);
    await renderDataSources();
    const input = Array.from(host!.querySelectorAll("input")).find((node) =>
      node.getAttribute("placeholder") === "Client ID") as HTMLInputElement | undefined;
    if (!input) throw new Error("missing client-id input");
    await act(async () => {
      setInputValue(input, "7");
    });
    const row = input.closest("tr");
    const saveButton = Array.from(row?.querySelectorAll("button") ?? []).find((button) =>
      button.textContent?.includes("儲存")) as HTMLButtonElement | undefined;
    if (!saveButton) throw new Error("missing save button");

    saveButton.focus();
    await act(async () => {
      saveButton.click();
    });
    let dialog = document.querySelector<HTMLElement>('[role="dialog"]');
    const cancelButton = Array.from(dialog?.querySelectorAll("button") ?? [])
      .find((button) => button.textContent?.trim() === "取消") as HTMLButtonElement | undefined;
    if (!cancelButton) throw new Error("missing guarded-edit cancel button");
    await act(async () => {
      cancelButton.click();
    });
    expect(mocked.putCalls).toHaveLength(0);
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    expect(document.activeElement).toBe(saveButton);
    expect(input.value).toBe("7");

    await act(async () => {
      saveButton.click();
    });
    dialog = document.querySelector<HTMLElement>('[role="dialog"]');
    expect(dialog).not.toBeNull();
    await act(async () => {
      document.dispatchEvent(new KeyboardEvent("keydown", { key: "Escape", bubbles: true, cancelable: true }));
    });
    expect(mocked.putCalls).toHaveLength(0);
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    expect(document.activeElement).toBe(saveButton);
    expect(input.value).toBe("7");
  });

  it("shows backend-driven derived IBKR client ids with live draft preview", async () => {
    await renderDataSources();
    // effective ids straight from the view — no typing needed
    expect(host!.textContent).toContain("各域用戶端 ID：");
    expect(host!.textContent).toContain("基底=1");
    expect(host!.textContent).toContain("選擇權=11");
    expect(host!.textContent).toContain("股價=21");
    expect(host!.textContent).toContain("新聞=31");
    expect(host!.textContent).toContain("IV=41");
    const input = Array.from(host!.querySelectorAll("input")).find((node) =>
      node.getAttribute("placeholder") === "Client ID") as HTMLInputElement | undefined;
    if (!input) throw new Error("missing client-id input");
    await act(async () => {
      setInputValue(input, "7");
    });
    // valid draft previews post-save ids
    expect(host!.textContent).toContain("存檔後 ID：");
    expect(host!.textContent).toContain("選擇權=17");
    expect(host!.textContent).toContain("IV=47");
    // invalid draft falls back to the backend's effective ids (never fabricates)
    await act(async () => {
      setInputValue(input, "abc");
    });
    expect(host!.textContent).toContain("各域用戶端 ID：");
    expect(host!.textContent).toContain("選擇權=11");
  });

  it("env-controlled client id never shows a save preview (real env wins precedence)", async () => {
    const field = mocked.providersConfig.providers.ibkr.fields.find((f) => f.field === "client_id") as
      | { effective_source: string }
      | undefined;
    if (!field) throw new Error("missing client_id field");
    const original = field.effective_source;
    field.effective_source = "env";
    try {
      await renderDataSources();
      // effective ids come from the backend (which read the real env)
      expect(host!.textContent).toContain("環境變數控制中");
      expect(host!.textContent).toContain("選擇權=11");
      const input = Array.from(host!.querySelectorAll("input")).find((node) =>
        node.getAttribute("placeholder") === "Client ID") as HTMLInputElement | undefined;
      if (!input) throw new Error("missing client-id input");
      await act(async () => {
        setInputValue(input, "7");
      });
      // a draft must NOT preview 存檔後 ids — saving the app value changes nothing
      // while the shell env overrides it
      expect(host!.textContent).not.toContain("存檔後 ID：");
      expect(host!.textContent).toContain("選擇權=11");
      expect(host!.textContent).not.toContain("選擇權=17");
    } finally {
      field.effective_source = original;
    }
  });

  it("keeps long last-run messages out of the schedule row summary", async () => {
    await renderDataSources(undefined, true);
    const row = Array.from(host!.querySelectorAll("tr")).find((node) =>
      node.textContent?.includes("Massive 新聞"));
    if (!row) throw new Error("missing schedule row");

    const summary = row.querySelector(".ds-last-run-summary");
    expect(summary?.textContent).toContain("新觸發已略過");
    expect(summary?.textContent).toContain("上次失敗");
    expect(summary?.textContent).not.toContain(mocked.longSkipReason);
    expect(summary?.textContent).not.toContain(mocked.longDurableError);

    const details = host!.querySelector('details[data-testid="developer-diagnostics"]');
    expect(details?.textContent).toContain(mocked.longSkipReason);
    expect(details?.textContent).toContain(mocked.longDurableError);
  });

  it("renders durable IBKR partial counts without a manual continuation action", async () => {
    await renderDataSources();
    const row = Array.from(host!.querySelectorAll("tr")).find((node) =>
      node.textContent?.includes("IBKR 新聞"));
    if (!row) throw new Error("missing IBKR news schedule row");

    expect(row.textContent).toContain("部分完成（10 篇內文待後續處理）");
    expect(row.textContent).not.toContain("待補抓");
    expect(Array.from(row.querySelectorAll("button")).some((button) =>
      button.textContent?.trim() === "補抓")).toBe(false);
    expect(Array.from(row.querySelectorAll("button")).some((button) =>
      button.getAttribute("aria-label")?.includes("執行"))).toBe(true);
  });

  it("renders succeeded IBKR run and scheduled body backlog as separate facts", async () => {
    mocked.ibkrBodyBacklogMode = "succeeded";
    await renderDataSources();
    const row = Array.from(host!.querySelectorAll("tr")).find((node) =>
      node.textContent?.includes("IBKR 新聞"));
    if (!row) throw new Error("missing IBKR news schedule row");

    expect(row.textContent).toContain("上次成功");
    expect(row.textContent).toContain("內文佇列：2 篇已排程稍後重試");
    expect(row.textContent).toContain(`最早 ${formatSystemTimestamp("2026-07-15T06:00:00Z")}`);
  });

  it("renders partial retry outcome with backlog and no continuation button", async () => {
    mocked.ibkrBodyBacklogMode = "partial";
    await renderDataSources();
    const row = Array.from(host!.querySelectorAll("tr")).find((node) =>
      node.textContent?.includes("IBKR 新聞"));
    if (!row) throw new Error("missing IBKR news schedule row");

    expect(row.textContent).toContain("部分完成");
    expect(row.textContent).toContain("內文佇列：1 篇已排程稍後重試");
    expect(row.textContent).not.toContain("待補抓 0");
    expect(Array.from(row.querySelectorAll("button")).some((button) =>
      button.textContent?.trim() === "補抓")).toBe(false);
    expect(Array.from(row.querySelectorAll("button")).some((button) =>
      button.getAttribute("aria-label")?.includes("執行"))).toBe(true);
    expect(row.textContent).not.toContain("provider_article_id");
  });

  it("renders price partial facts without a Continue control in both locales", async () => {
    mocked.priceScheduleMode = "partial";
    const jobs = health.jobs as Record<string, {
      status: string; finished_at: string; error: string;
    }>;
    jobs["collect.ibkr_prices"] = {
      status: "failed",
      finished_at: "2026-07-28T00:22:00Z",
      error: "price_collection_partial",
    };
    try {
      await renderDataSources();
      const row = () => Array.from(host!.querySelectorAll("tr")).find((node) =>
        node.textContent?.includes(
          i18n.language === "en" ? "IBKR Prices" : "IBKR 股價",
        ));
      expect(row()?.textContent).toContain("✗");
      expect(row()?.textContent)
        .toContain("部分完成（抓取後仍有 1 個標的無法確認：LCID）");
      expect(Array.from(row()!.querySelectorAll("button")).some((button) =>
        button.textContent?.trim() === "補抓")).toBe(false);

      await act(async () => { await i18n.changeLanguage("en"); });
      expect(row()?.textContent).toContain("✗");
      expect(row()?.textContent).toContain(
        "Partially completed (1 ticker remains unresolved after collection: LCID)",
      );
      expect(Array.from(row()!.querySelectorAll("button")).some((button) =>
        button.textContent?.trim() === "Continue")).toBe(false);
    } finally {
      delete jobs["collect.ibkr_prices"];
    }
  });

  it("renders entitlement-blocked bodies as retained headlines without a retry action", async () => {
    mocked.ibkrBodyBacklogMode = "entitlement";
    await renderDataSources();
    const row = Array.from(host!.querySelectorAll("tr")).find((node) =>
      node.textContent?.includes("IBKR 新聞"));
    if (!row) throw new Error("missing IBKR news schedule row");

    expect(row.textContent).toContain("78 篇來源目前未訂閱");
    expect(row.textContent).toContain("標題已保留");
    expect(row.textContent).toContain("開通後自動重試");
    expect(row.textContent).not.toContain("FLY");
    expect(row.textContent).not.toContain("provider_article_id");
    expect(Array.from(row.querySelectorAll("button")).some((button) =>
      button.textContent?.trim() === "補抓")).toBe(false);
    expect(Array.from(row.querySelectorAll("button")).some((button) =>
      button.getAttribute("aria-label")?.includes("執行"))).toBe(true);
  });

  it("renders_known_schedule_progress_without_covering_the_last_run_cell", async () => {
    mocked.scheduleRunning = true;
    mocked.scheduleProgress = {
      done: 17,
      total: 149,
      current: "BRK.B — long current contract name that must wrap inside the progress cell",
    };
    await renderDataSources();
    const row = Array.from(host!.querySelectorAll("tr")).find((node) =>
      node.textContent?.includes("Massive 新聞"));
    if (!row) throw new Error("missing schedule row");
    expect(row.querySelector(".source-run-current")?.textContent).toContain("BRK.B");
    expect(row.querySelector(".source-run-counts")?.textContent).toBe("17 / 149 · 11%");
    expect(row.querySelector("[role='progressbar']")).not.toBeNull();
    expect(row.querySelector(".ds-last-run-cell")?.textContent).toContain("新觸發已略過");
  });

  it("renders_disabled_providers_as_neutral_and_partitions_every_registered_schedule_row_into_one_controllable_owner", async () => {
    const now = Date.parse("2026-08-14T03:00:00Z");
    const oldFinishedAt = "2026-08-14T00:15:00Z";
    const refreshedFinishedAt = "2026-08-14T01:45:00Z";
    const staleHealth = structuredClone(health);
    staleHealth.jobs.fetch_fred_series = {
      status: "succeeded",
      finished_at: oldFinishedAt,
    };
    const refreshedHealth = structuredClone(staleHealth);
    refreshedHealth.jobs.fetch_fred_series = {
      status: "succeeded",
      finished_at: refreshedFinishedAt,
    };
    const cache = createSettingsReadCache({ clock: () => now });
    cache.replace("provider_health", staleHealth, now - 120_000);
    vi.mocked(getProvidersHealth).mockResolvedValueOnce(refreshedHealth);

    await renderDataSources(undefined, false, cache);
    const providerRow = Array.from(host!.querySelectorAll("tr")).find((node) =>
      node.textContent?.includes("retired_provider"));
    if (!providerRow) throw new Error("missing disabled provider row");
    expect(providerRow.textContent).toContain("已停用");
    expect(providerRow.querySelector(".ui-status-badge")).toBeNull();
    expect(providerRow.querySelector(".ds-chip")).toBeNull();
    expect(providerRow.querySelector(".muted")).not.toBeNull();

    const rowsAt = (location: "source_schedules" | "macro_storage") => Array.from(
      host!.querySelectorAll<HTMLTableRowElement>(
        `[data-settings-location='${location}'] [data-testid='schedule-scroll'] tbody tr`,
      ),
    );
    const zhDataRows = rowsAt("source_schedules");
    const zhMacroRows = rowsAt("macro_storage");
    expect(zhDataRows).toHaveLength(4);
    expect(zhMacroRows).toHaveLength(5);
    const allZhIds = [...zhDataRows, ...zhMacroRows]
      .map((row) => row.getAttribute("data-source-id"));
    expect(new Set(allZhIds).size).toBe(9);
    expect(allZhIds).not.toContain("sec_corporate_actions");
    for (const row of [...zhDataRows, ...zhMacroRows]) {
      expect(row.querySelector("input[type='checkbox']")).not.toBeNull();
      expect(row.querySelector("input[type='number']")).not.toBeNull();
      expect(Array.from(row.querySelectorAll("button")).some((button) =>
        button.getAttribute("aria-label")?.includes("執行"))).toBe(true);
      expect(row.textContent).not.toMatch(/唯讀|已退役/);
    }
    const fredRow = zhMacroRows.find((row) =>
      row.getAttribute("data-source-id") === "fred_series");
    expect(fredRow?.textContent).toContain(formatSystemTimestamp(refreshedFinishedAt));
    expect(fredRow?.textContent).not.toContain(formatSystemTimestamp(oldFinishedAt));
    expect(host!.textContent).not.toMatch(/價格缺口補抓|本地鏡像增量|IV 歷史/);

    await act(async () => { await i18n.changeLanguage("en"); });
    const enDataRows = rowsAt("source_schedules");
    const enMacroRows = rowsAt("macro_storage");
    expect(enDataRows).toHaveLength(4);
    expect(enMacroRows).toHaveLength(5);
    for (const row of [...enDataRows, ...enMacroRows]) {
      expect(row.querySelector("input[type='checkbox']")).not.toBeNull();
      expect(row.querySelector("input[type='number']")).not.toBeNull();
      expect(Array.from(row.querySelectorAll("button")).some((button) =>
        button.getAttribute("aria-label")?.includes("Run"))).toBe(true);
      expect(row.textContent).not.toMatch(/Read-only|Retired/);
    }
    expect(host!.textContent).not.toMatch(/Price Gap Backfill|Local Mirror Incremental|IV History/);

    disposeDataSources();
    await i18n.changeLanguage("zh-Hant");
    const rejectedCache = createSettingsReadCache({ clock: () => now });
    rejectedCache.replace("provider_health", staleHealth, now - 120_000);
    vi.mocked(getProvidersHealth).mockRejectedValueOnce(new Error("PLANTED_HEALTH_REFRESH_FAILED"));
    await renderDataSources(undefined, false, rejectedCache);
    const retainedFredRow = Array.from(
      host!.querySelectorAll<HTMLTableRowElement>(
        "[data-settings-location='macro_storage'] [data-testid='schedule-scroll'] tbody tr",
      ),
    ).find((row) => row.getAttribute("data-source-id") === "fred_series");
    expect(retainedFredRow?.textContent).toContain(formatSystemTimestamp(oldFinishedAt));
    expect(host!.textContent).not.toContain("PLANTED_HEALTH_REFRESH_FAILED");
  });

  it("renders_persisted_skipped_history_as_neutral_instead_of_never_run", async () => {
    await renderDataSources();
    const row = Array.from(host!.querySelectorAll("tr")).find((node) =>
      node.textContent?.includes("Finnhub 新聞"));
    if (!row) throw new Error("missing durable skipped row");
    expect(row.textContent).toContain("上次已跳過");
    expect(row.textContent).not.toContain("尚未執行");
    expect(row.querySelector(".ui-status-badge")).toBeNull();
  });

  it("does_not_render_backend_storage_route_badges_for_active_schedule_rows", async () => {
    await renderDataSources();
    const row = Array.from(host!.querySelectorAll("tr")).find((node) =>
      node.textContent?.includes("IBKR 股價"));
    if (!row) throw new Error("missing IBKR prices row");
    expect(row.querySelector("td")?.textContent).toContain("IBKR 股價");
    expect(row.querySelector("td")?.textContent).toContain(
      "為目前全部標的擷取 15 分鐘價格並直接寫入本機市場資料庫。",
    );
    expect(row.querySelector("td")?.hasAttribute("title")).toBe(false);
    expect(row.textContent).not.toContain("IBKR/Polygon");
    expect(row.textContent).not.toContain("直寫本地");
    expect(host!.textContent).not.toMatch(
      /direct-local|FRED 本地快照|本地快照|存本地|strict DB-first/,
    );
    const protectionNote = host!.querySelector(".ds-schedule-protection-note");
    expect(protectionNote?.textContent).toContain("同一資料來源與 IBKR 工作同時間只執行一次");
    expect(protectionNote?.textContent).not.toMatch(/job_runs|data\/locks\/|app 與 CLI/);
    expect(host!.textContent).toContain("config/.env");
  });

  it("renders FRED as configured local snapshot with refresh off", async () => {
    const snapshot = health.providers.find((provider) => provider.id === "fred")
      ?.signals.local_snapshot as { series_count: number | null } | undefined;
    if (!snapshot) throw new Error("missing FRED snapshot fixture");
    const originalSeriesCount = snapshot.series_count;
    snapshot.series_count = null;
    try {
      await renderDataSources();
      const row = Array.from(host!.querySelectorAll("tr")).find((node) =>
        node.textContent?.includes("FRED"));
      if (!row) throw new Error("missing FRED provider row");
      expect(row.textContent).toContain("正常");
      expect(row.textContent).toContain("App");
      expect(row.textContent).toContain("資料快照可用：— 序列 · 29,571 觀測值");
      expect(row.textContent).not.toContain("資料快照可用：0 序列");
      expect(row.textContent).toContain("App 自動更新未啟用");
      expect(row.textContent).not.toContain("攝入");
      expect(row.textContent).not.toContain("未啟用抓取");
      expect(row.textContent).not.toContain("已停用");
      expect(row.querySelector("td")?.hasAttribute("title")).toBe(false);
      expect(row.querySelector(".ui-status-badge")?.getAttribute("data-state")).toBe("ready");
    } finally {
      snapshot.series_count = originalSeriesCount;
    }
  });

  it("does_not_request_or_render_the_detailed_fred_snapshot", async () => {
    clearDataSourceReadMocks();
    await renderDataSources();
    expect(Array.from(host!.querySelectorAll("h4"))
      .some((heading) => heading.textContent?.trim() === "FRED 資料快照")).toBe(false);
    expect(host!.textContent).not.toContain("Fed Funds");
    expect(host!.querySelector("[data-testid='fred-snapshot-scroll']")).toBeNull();
    expect(getSchedule).toHaveBeenCalledTimes(1);
    expect(getProvidersHealth).toHaveBeenCalledTimes(1);
    expect(getProvidersConfig).toHaveBeenCalledTimes(1);
  });

  it("reports_unsaved_provider_and_schedule_drafts_to_navigation_owner", async () => {
    const onNavigationGuardChange = vi.fn();
    await renderDataSources(onNavigationGuardChange);
    const interval = host!.querySelector<HTMLInputElement>("input.ds-interval:not(.ds-keyinput)");
    if (!interval) throw new Error("missing schedule interval draft");

    await act(async () => { setInputValue(interval, "777"); });
    expect(onNavigationGuardChange.mock.calls.at(-1)?.[0]).toEqual({
      dirty: true,
      busy: false,
      reason: "資料來源與排程有未儲存的變更。",
    });
    expect(JSON.stringify(onNavigationGuardChange.mock.calls)).not.toContain("777");

    const providerDraft = host!.querySelector<HTMLInputElement>('input.ds-keyinput[type="password"]');
    if (!providerDraft) throw new Error("missing provider field draft");
    await act(async () => {
      setInputValue(interval, "");
      setInputValue(providerDraft, "planted-provider-secret");
    });
    expect(onNavigationGuardChange.mock.calls.at(-1)?.[0].dirty).toBe(true);
    expect(JSON.stringify(onNavigationGuardChange.mock.calls)).not.toContain("planted-provider-secret");
  });

  it("reports_mutations_as_navigation_blocking_and_clears_after_completion", async () => {
    const onNavigationGuardChange = vi.fn();
    await renderDataSources(onNavigationGuardChange);
    const providerDraft = host!.querySelector<HTMLInputElement>('input.ds-keyinput[type="password"]');
    if (!providerDraft) throw new Error("missing provider field draft");
    await act(async () => { setInputValue(providerDraft, "planted-busy-secret"); });
    const pending = deferred<Awaited<ReturnType<typeof putProviderConfig>>>();
    vi.mocked(putProviderConfig).mockImplementationOnce(() => pending.promise);
    const row = providerDraft.closest("tr");
    const save = Array.from(row?.querySelectorAll<HTMLButtonElement>("button") ?? [])
      .find((button) => button.textContent?.trim() === "儲存");
    if (!save) throw new Error("missing provider save button");

    await act(async () => { save.click(); });
    await waitForReport(onNavigationGuardChange, (report) => report.busy);
    expect(onNavigationGuardChange.mock.calls.at(-1)?.[0]).toEqual({
      dirty: true,
      busy: true,
      reason: "資料來源設定更新正在進行。",
    });
    pending.resolve(mocked.providersConfig.providers.massive);
    await waitForReport(onNavigationGuardChange, (report) => !report.busy && !report.dirty);
    expect(JSON.stringify(onNavigationGuardChange.mock.calls)).not.toContain("planted-busy-secret");
  });

  it("renders IBKR connection settings as one grouped block with derived ids below the client id", async () => {
    await renderDataSources();
    const group = host!.querySelector("[data-testid='ibkr-config-group']");
    expect(group?.textContent).toContain("Gateway 主機");
    expect(group?.textContent).toContain("Gateway 連接埠");
    expect(group?.textContent).toContain("Client ID");
    expect(group?.textContent).toContain("各域用戶端 ID：");
    expect(group?.textContent).toContain("股價=21");
  });

  it("wraps_each_wide_data_source_table_in_an_explicit_scroll_owner", async () => {
    await renderDataSources();
    for (const id of [
      "provider-health-scroll",
      "sa-health-scroll",
      "provider-config-scroll",
      "schedule-scroll",
    ]) {
      const owner = host!.querySelector(`[data-testid='${id}']`);
      expect(owner?.classList.contains("settings-table-scroll")).toBe(true);
      expect(owner?.querySelector("table")).not.toBeNull();
    }
  });

  it("marks_long_runtime_content_as_wrap_capable", async () => {
    await renderDataSources(undefined, true);
    const diagnostics = host!.querySelector('[data-testid="developer-diagnostics"]');
    expect(diagnostics?.textContent).toContain(mocked.extensionDetail);
    expect(diagnostics?.textContent).toContain(mocked.providerHealthError);
    expect(host!.querySelector(".ds-last-run-cell.settings-wrap-text")).not.toBeNull();
  });

  it("settings_data_sources_does_not_own_portfolio_capture_controls", async () => {
    await renderDataSources();
    expect(host!.textContent).not.toContain("持倉擷取排程");
    expect(host!.querySelector("[data-portfolio-capture-controls]")).toBeNull();
  });

  it("polls schedule and read-only provider health after thirty idle seconds without a live region", async () => {
    vi.useFakeTimers();
    await renderDataSources();
    clearDataSourceReadMocks();

    await act(async () => { await vi.advanceTimersByTimeAsync(29_999); });
    expect(getSchedule).not.toHaveBeenCalled();

    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(getSchedule).toHaveBeenCalledTimes(1);
    expect(getProvidersHealth).toHaveBeenCalledTimes(1);
    expect(getProvidersConfig).not.toHaveBeenCalled();
    expect(getSAExtensionHealth).not.toHaveBeenCalled();
    expect(host!.querySelector("[aria-live]")).toBeNull();
  });

  it("detects a fast idle-to-idle completion alongside the independent health poll", async () => {
    vi.useFakeTimers();
    await renderDataSources();
    clearDataSourceReadMocks();
    mocked.ibkrBodyBacklogMode = "succeeded";
    mocked.scheduleLastAttemptAt = "2026-07-17T10:30:00Z";
    mocked.scheduleUpdatedAt = "2026-07-17T10:31:00Z";

    await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });

    expect(getSchedule).toHaveBeenCalledTimes(2);
    expect(getProvidersHealth).toHaveBeenCalledTimes(2);
    expect(getProvidersConfig).toHaveBeenCalledTimes(1);
    const row = Array.from(host!.querySelectorAll("tr")).find((node) =>
      node.textContent?.includes("IBKR 新聞"));
    expect(row?.textContent).toContain("上次成功");
  });

  it("switches to five second polling while running and back to idle after completion", async () => {
    vi.useFakeTimers();
    await renderDataSources();
    clearDataSourceReadMocks();

    mocked.scheduleRunning = true;
    mocked.scheduleLastAttemptAt = "2026-07-17T10:30:00Z";
    await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
    expect(host!.textContent).toContain("執行中，自動更新");

    clearDataSourceReadMocks();
    await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
    expect(getSchedule).toHaveBeenCalledTimes(1);
    expect(getProvidersHealth).not.toHaveBeenCalled();

    mocked.scheduleRunning = false;
    mocked.scheduleUpdatedAt = "2026-07-17T10:31:00Z";
    await act(async () => { await vi.advanceTimersByTimeAsync(5_000); });
    expect(getProvidersHealth).toHaveBeenCalledTimes(1);
    expect(host!.textContent).not.toContain("執行中，自動更新");

    clearDataSourceReadMocks();
    await act(async () => { await vi.advanceTimersByTimeAsync(29_999); });
    expect(getSchedule).not.toHaveBeenCalled();
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(getSchedule).toHaveBeenCalledTimes(1);
  });

  it("refreshes schedule and provider health on focus but config only when lifecycle truth changes", async () => {
    await renderDataSources();
    clearDataSourceReadMocks();

    await act(async () => { window.dispatchEvent(new Event("focus")); });
    expect(getSchedule).toHaveBeenCalledTimes(1);
    expect(getProvidersHealth).toHaveBeenCalledTimes(1);
    expect(getProvidersConfig).not.toHaveBeenCalled();

    clearDataSourceReadMocks();
    mocked.scheduleLastAttemptAt = "2026-07-17T10:30:00Z";
    mocked.scheduleUpdatedAt = "2026-07-17T10:31:00Z";
    await act(async () => { window.dispatchEvent(new Event("focus")); });
    expect(getSchedule).toHaveBeenCalledTimes(2);
    expect(getProvidersHealth).toHaveBeenCalledTimes(2);
    expect(getProvidersConfig).toHaveBeenCalledTimes(1);
  });

  it("coalesces timer and focus reads and preserves prior truth on poll failure", async () => {
    vi.useFakeTimers();
    await renderDataSources();
    const before = host!.textContent;
    clearDataSourceReadMocks();
    let rejectPoll: ((reason?: unknown) => void) | null = null;
    vi.mocked(getSchedule).mockImplementationOnce(() => new Promise((_, reject) => {
      rejectPoll = reject;
    }));

    await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
    await act(async () => { window.dispatchEvent(new Event("focus")); });
    expect(getSchedule).toHaveBeenCalledTimes(1);

    await act(async () => {
      rejectPoll!(new Error("temporary schedule read failure"));
      await Promise.resolve();
    });
    expect(host!.textContent).toBe(before);
    expect(getProvidersHealth).toHaveBeenCalled();
  });

  it("does not let an older full refresh replace newer schedule truth", async () => {
    await renderDataSources();
    const staleSchedule = await getSchedule();
    clearDataSourceReadMocks();
    let resolveOldFull!: (value: Awaited<ReturnType<typeof getSchedule>>) => void;
    vi.mocked(getSchedule).mockImplementationOnce(() => new Promise((resolve) => {
      resolveOldFull = resolve;
    }));

    const refresh = Array.from(host!.querySelectorAll("button")).find((button) =>
      button.textContent?.includes("重新讀取狀態"));
    if (!refresh) throw new Error("missing Data Sources refresh button");
    await act(async () => {
      refresh.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
      await Promise.resolve();
    });
    expect(getSchedule).toHaveBeenCalledTimes(1);

    mocked.scheduleRunning = true;
    mocked.scheduleLastAttemptAt = "2026-07-17T10:30:00Z";
    mocked.scheduleUpdatedAt = "2026-07-17T10:31:00Z";
    await act(async () => {
      window.dispatchEvent(new Event("focus"));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(getSchedule).toHaveBeenCalledTimes(1);

    await act(async () => {
      resolveOldFull(staleSchedule);
      await Promise.resolve();
    });
    await act(async () => {
      window.dispatchEvent(new Event("focus"));
      await Promise.resolve();
      await Promise.resolve();
    });
    expect(getSchedule).toHaveBeenCalledTimes(3);
    expect(host!.textContent).toContain("執行中，自動更新");
  });

  it("removes idle timers and focus listeners and ignores a finishing poll after unmount", async () => {
    vi.useFakeTimers();
    await renderDataSources();
    let resolvePoll: ((value: Awaited<ReturnType<typeof getSchedule>>) => void) | null = null;
    clearDataSourceReadMocks();
    vi.mocked(getSchedule).mockImplementationOnce(() => new Promise((resolve) => {
      resolvePoll = resolve;
    }));

    await act(async () => { window.dispatchEvent(new Event("focus")); });
    expect(getSchedule).toHaveBeenCalledTimes(1);
    const healthCallsBeforeUnmount = vi.mocked(getProvidersHealth).mock.calls.length;

    act(() => root!.unmount());
    root = null;
    await act(async () => {
      resolvePoll!({ sources: {} });
      await Promise.resolve();
    });
    await act(async () => { await vi.advanceTimersByTimeAsync(60_000); });
    await act(async () => { window.dispatchEvent(new Event("focus")); });

    expect(getSchedule).toHaveBeenCalledTimes(1);
    expect(getProvidersHealth).toHaveBeenCalledTimes(healthCallsBeforeUnmount);
  });

  it.each([
    ["en", "Refresh issue", "Complete", "Alpha Picks", "Market news", "Last complete job"],
    ["zh-Hant", "更新異常", "完整完成", "Alpha Picks", "市場新聞", "上次完整作業"],
  ] as const)("separates SA recent capture latest outcome and scoped error time in %s", async (
    locale, issue, complete, alpha, news, lastComplete,
  ) => {
    await i18n.changeLanguage(locale);
    vi.mocked(getProvidersHealth).mockResolvedValueOnce(saProviderHealth());
    await renderDataSources(vi.fn());
    const row = saHealthRow();
    expect(row.querySelector(".ui-status-badge")?.getAttribute("data-state")).toBe("partial");
    expect(row.cells[1].textContent).toContain(issue);
    const errorCell = row.cells[row.cells.length - 1];
    expect(errorCell.textContent).toContain(alpha);
    expect(errorCell.querySelector("time")?.dateTime).toBe("2026-09-26T19:23:00.000Z");
    expect(errorCell.querySelector("details")?.open).toBe(false);
    expect(row.cells[4].textContent).toContain(complete);
    expect(row.cells[4].textContent).toContain(news);
    expect(row.cells[4].querySelector("time")?.dateTime).toBe("2026-09-26T19:59:01.000Z");
    expect(row.cells[3].textContent).toContain(lastComplete);
    expect(row.textContent).not.toContain("alpha_picks_extension_degraded");
  });

  it.each(["pending", "deferred"])("shows SA %s without losing the last capture or calling it failure", async (outcome) => {
    await i18n.changeLanguage("en");
    vi.mocked(getProvidersHealth).mockResolvedValueOnce(saProviderHealth({
      last_attempt_at: "2026-09-26T20:05:00Z", last_attempt_outcome: outcome,
      last_attempt_scope: "alpha_picks", last_error: null, last_error_at: null, last_error_scope: null,
    }));
    await renderDataSources(vi.fn());
    const row = saHealthRow();
    expect(row.querySelector(".ui-status-badge")?.getAttribute("data-state")).toBe("partial");
    expect(row.cells[1].textContent).toContain("Pending");
    expect(row.cells[3].querySelector("time")?.dateTime).toBe("2026-09-26T19:59:01.000Z");
    expect(row.cells[4].textContent).toContain(outcome === "deferred" ? "Deferred" : "Pending");
    expect(row.textContent).not.toContain("Failed");
  });

  it("does not call a legacy SA list capture a complete job or date an undated error", async () => {
    await i18n.changeLanguage("en");
    vi.mocked(getProvidersHealth).mockResolvedValueOnce(saProviderHealth({
      last_complete_at: null, last_complete_scope: null, last_attempt_outcome: "succeeded",
      last_attempt_scope: "current", last_error_at: null, last_error_scope: "closed",
    }));
    await renderDataSources(vi.fn());
    const row = saHealthRow();
    expect(row.cells[3].textContent).not.toContain("Last complete job");
    expect(row.cells[4].textContent).toContain("Capture succeeded");
    expect(row.cells[4].textContent).toContain("Current picks list");
    const errorCell = row.cells[row.cells.length - 1];
    expect(errorCell.textContent).toContain("Closed picks list");
    expect(errorCell.textContent).not.toContain(formatSystemTimestamp("2026-09-26T19:59:01Z"));
  });

  it("updates external SA health while idle without reloading config or probing extension", async () => {
    vi.useFakeTimers();
    vi.mocked(getProvidersHealth).mockResolvedValueOnce(saProviderHealth());
    await renderDataSources(vi.fn());
    clearDataSourceReadMocks();
    vi.mocked(getProvidersHealth).mockResolvedValueOnce(saProviderHealth({
      last_error: null, last_error_at: null, last_error_scope: null,
    }));
    await act(async () => { await vi.advanceTimersByTimeAsync(29_999); });
    expect(getProvidersHealth).not.toHaveBeenCalled();
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(saHealthRow().querySelector(".ui-status-badge")?.getAttribute("data-state")).toBe("ready");
    expect(getProvidersHealth).toHaveBeenCalledTimes(1);
    expect(getProvidersConfig).not.toHaveBeenCalled();
    expect(getSAExtensionHealth).not.toHaveBeenCalled();
    expect(getModelCatalog).not.toHaveBeenCalled();
  });

  it("coalesces health timer and focus reads and retains visible truth on failure", async () => {
    vi.useFakeTimers();
    vi.mocked(getProvidersHealth).mockResolvedValueOnce(saProviderHealth());
    await renderDataSources(vi.fn());
    const before = saHealthRow().textContent;
    clearDataSourceReadMocks();
    let rejectHealth!: (error: Error) => void;
    vi.mocked(getProvidersHealth).mockImplementationOnce(() => new Promise((_, reject) => {
      rejectHealth = reject;
    }));
    await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
    await act(async () => { window.dispatchEvent(new Event("focus")); });
    expect(getProvidersHealth).toHaveBeenCalledTimes(1);
    await act(async () => { rejectHealth(new Error("offline")); });
    expect(saHealthRow().textContent).toBe(before);
    expect(getProvidersConfig).not.toHaveBeenCalled();
    expect(getSAExtensionHealth).not.toHaveBeenCalled();
  });

  it("does not let delayed config completion overwrite newer polled SA health", async () => {
    vi.useFakeTimers();
    const pendingConfig = deferred<Awaited<ReturnType<typeof getProvidersConfig>>>();
    vi.mocked(getProvidersConfig).mockReturnValueOnce(pendingConfig.promise);
    vi.mocked(getProvidersHealth).mockResolvedValueOnce(saProviderHealth());
    await renderDataSources(vi.fn());
    vi.mocked(getProvidersHealth).mockResolvedValueOnce(saProviderHealth({
      last_error: null, last_error_at: null, last_error_scope: null,
    }));
    await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
    expect(saHealthRow().querySelector(".ui-status-badge")?.getAttribute("data-state")).toBe("ready");
    await act(async () => { pendingConfig.resolve(mocked.providersConfig); });
    expect(saHealthRow().querySelector(".ui-status-badge")?.getAttribute("data-state")).toBe("ready");
  });

  it("pauses provider health reads while hidden and refreshes when visible", async () => {
    vi.useFakeTimers();
    const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
    await renderDataSources(vi.fn());
    clearDataSourceReadMocks();
    visibility.mockReturnValue("hidden");
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
      await vi.advanceTimersByTimeAsync(60_000);
      window.dispatchEvent(new Event("focus"));
    });
    expect(getProvidersHealth).not.toHaveBeenCalled();
    visibility.mockReturnValue("visible");
    await act(async () => { document.dispatchEvent(new Event("visibilitychange")); });
    expect(getProvidersHealth).toHaveBeenCalledTimes(1);
    expect(getProvidersConfig).not.toHaveBeenCalled();
    expect(getSAExtensionHealth).not.toHaveBeenCalled();
  });

  it("removes provider health polling and ignores an in-flight result after unmount", async () => {
    vi.useFakeTimers();
    await renderDataSources(vi.fn());
    clearDataSourceReadMocks();
    const pending = deferred<ProvidersHealthResponse>();
    vi.mocked(getProvidersHealth).mockReturnValueOnce(pending.promise);
    await act(async () => { await vi.advanceTimersByTimeAsync(30_000); });
    expect(getProvidersHealth).toHaveBeenCalledTimes(1);
    disposeDataSources();
    await act(async () => {
      pending.resolve(saProviderHealth());
      await vi.advanceTimersByTimeAsync(60_000);
      window.dispatchEvent(new Event("focus"));
      document.dispatchEvent(new Event("visibilitychange"));
    });
    expect(getProvidersHealth).toHaveBeenCalledTimes(1);
    expect(getProvidersConfig).not.toHaveBeenCalled();
    expect(getSAExtensionHealth).not.toHaveBeenCalled();
  });

  it("renders English data-source health config and schedule tables", async () => {
    const restoreFixtures = plantPunctuationFixtures(true);
    try {
      await act(async () => { await i18n.changeLanguage("en"); });
      await renderDataSources();

      const dataSourcesHeading = Array.from(host!.querySelectorAll("h2")).find((heading) =>
        heading.textContent === "Data Sources and Schedules");
      const dataSourcesRoot = dataSourcesHeading?.parentElement?.parentElement?.parentElement;
      if (!dataSourcesRoot) throw new Error("missing Data Sources root");
      expect(host!.textContent).toContain("Data Sources and Schedules");
      expect(host!.textContent).toContain("Provider Health");
      expect(host!.textContent).toContain("Connections and Keys");
      expect(host!.textContent).toContain("SA Extension Health");
      expect(host!.textContent).toContain("Data source schedules");
      expect(host!.textContent).toContain("Macro data schedules");
      expect(host!.textContent).toContain("IBKR Gateway");
      expect(host!.textContent).toContain("Gateway host");
      expect(host!.textContent).toContain("Gateway port");
      const groupedConfig = host!.querySelector("[data-testid='ibkr-config-group']");
      expect(groupedConfig?.textContent).toContain("(External) (Environment)");
      expect(groupedConfig?.textContent)
        .toContain("Base=—, Options=11, Prices=21, News=31, IV=41");
      const polygonRow = Array.from(host!.querySelectorAll("tr")).find((row) =>
        row.textContent?.includes("Massive") && row.textContent.includes("API key"));
      if (!polygonRow) throw new Error("missing Massive config row");
      expect(polygonRow.textContent).toContain("Not configured");
      expect(polygonRow.textContent).not.toContain("config/.env");
      expect(host!.querySelector(".settings-section-head button")?.textContent)
        .toContain("Reload status (Running, auto-refreshing)");
      expect(host!.querySelector(".ds-schedule-protection-note")?.textContent)
        .toContain("Run protection: A data source or IBKR job runs only once at a time.");
      expect(host!.textContent).toContain("Massive News");
      expect(host!.textContent).toContain(
        "Write incremental Massive news to local normalized news data.",
      );
      expect(host!.textContent).toContain("Finnhub News");
      expect(host!.textContent).toContain("IBKR Prices");
      expect(host!.textContent).not.toMatch(/Price Gap Backfill|Local Mirror Incremental|IV History/);
      expect(host!.textContent).toContain("No signal");
      expect(host!.textContent).toContain("No key required");
      expect(host!.textContent).toContain("Snapshot available: 11 series · 29,571 observations");
      expect(host!.textContent).toContain("Provider settings need repair.");
      expect(dataSourcesRoot.textContent).not.toMatch(/[（）：、？]/);
      for (const raw of [
        "PLANTED_PROVIDER_POLYGON_LABEL",
        "PLANTED_PROVIDER_IBKR_LABEL",
        "PLANTED_PROVIDER_FRED_LABEL",
        "PLANTED_UNKNOWN_PROVIDER_LABEL",
        "PLANTED_CONFIG_API_KEY_LABEL",
        "PLANTED_CONFIG_HOST_LABEL",
        "PLANTED_CONFIG_PORT_LABEL",
        "PLANTED_CONFIG_CLIENT_ID_LABEL",
        "PLANTED_DOMAIN_PRICES",
        "PLANTED_SCHEDULE_POLYGON_LABEL",
        "PLANTED_SCHEDULE_POLYGON_DESCRIPTION",
        "PLANTED_SCHEDULE_IBKR_LABEL",
        "PLANTED_SCHEDULE_FINNHUB_LABEL",
        "PLANTED_SCHEDULE_FINNHUB_DESCRIPTION",
        "PLANTED_SCHEDULE_IBKR_PRICES_LABEL",
        "PLANTED_SCHEDULE_IBKR_PRICES_DESCRIPTION",
      ]) {
        expect(host!.textContent).not.toContain(raw);
      }
      for (const id of [
        "provider-health-scroll",
        "sa-health-scroll",
        "provider-config-scroll",
        "schedule-scroll",
      ]) {
        expect(host!.querySelector(`[data-testid='${id}'] table`)).not.toBeNull();
      }
    } finally {
      restoreFixtures();
    }
  });

  it("hides planted provider schedule and setup diagnostics in normal mode", async () => {
    await renderDataSources();
    const ibkrHealthRow = Array.from(
      host!.querySelectorAll("[data-testid='provider-health-scroll'] tbody tr"),
    ).find((row) => row.textContent?.includes("IBKR Gateway"));
    expect(ibkrHealthRow?.textContent).toContain("失敗");
    const polygonConfigRow = Array.from(
      host!.querySelectorAll("[data-testid='provider-config-scroll'] tbody tr"),
    ).find((row) => row.textContent?.includes("Massive"));
    const testButton = Array.from(polygonConfigRow?.querySelectorAll("button") ?? [])
      .find((button) => button.textContent?.trim() === "測試");
    if (!testButton) throw new Error("missing Polygon connection test button");
    await act(async () => {
      testButton.click();
      await Promise.resolve();
    });

    expect(host!.textContent).toContain("Massive 連線測試失敗。");
    expect(host!.textContent).toContain("Provider 設定需要修復。");
    for (const raw of [
      mocked.providerHealthDetail,
      mocked.providerHealthError,
      mocked.extensionDetail,
      mocked.providerTestDetail,
      mocked.longSkipReason,
      mocked.longDurableError,
      mocked.scheduleStaleReason,
      mocked.providersConfig.setup.reason,
      "PLANTED_CONFIG_GUARD_REASON",
    ]) {
      expect(host!.textContent).not.toContain(raw);
    }
    expect(host!.querySelector('[data-testid="developer-diagnostics"]')).toBeNull();
    expect(host!.querySelector("[aria-live]")).toBeNull();
  });

  it("reveals the same planted diagnostics only in Developer Mode", async () => {
    await renderDataSources(undefined, true);
    const polygonConfigRow = Array.from(
      host!.querySelectorAll("[data-testid='provider-config-scroll'] tbody tr"),
    ).find((row) => row.textContent?.includes("Massive"));
    const testButton = Array.from(polygonConfigRow?.querySelectorAll("button") ?? [])
      .find((button) => button.textContent?.trim() === "測試");
    if (!testButton) throw new Error("missing Polygon connection test button");
    await act(async () => {
      testButton.click();
      await Promise.resolve();
    });

    expect(host!.querySelector('[data-testid="developer-diagnostics"]')).not.toBeNull();
    for (const raw of [
      mocked.providerHealthDetail,
      mocked.providerHealthError,
      mocked.extensionDetail,
      mocked.providerTestDetail,
      mocked.longSkipReason,
      mocked.longDurableError,
      mocked.scheduleStaleReason,
      mocked.providersConfig.setup.reason,
      "PLANTED_CONFIG_GUARD_REASON",
    ]) {
      expect(host!.textContent).toContain(raw);
    }
    expect(host!.querySelector('[data-testid="developer-diagnostics"] [aria-live]')).toBeNull();
  });

  it("keeps structured SA telemetry raw detail out of normal mode", async () => {
    vi.mocked(getSAExtensionHealth).mockResolvedValueOnce({
      chain_state: "available",
      generated_at: "2026-07-25T03:00:00+00:00",
      segments: [{
        key: "telemetry_last",
        state: "warn",
        code: "capture_degraded",
        job_name: "sa_market_news_refresh",
        outcome: "degraded",
        counts: { repaired: 17, failed_retryable: 1, item_total: 18 },
        run_id: 16417,
        occurred_at: "2026-07-25T03:00:00+00:00",
        diagnostics_status: "recorded",
        diagnostics_error_code: null,
        diagnostics: [{
          occurred_at: "2026-07-25T02:59:40+00:00",
          stage: "local_persistence",
          reason_code: "database_write_failed",
          target_kind: "market_news_detail",
          retryable: true,
          attempt_count: 2,
          message: "PLANTED_RAW_EXTENSION_TRACEBACK",
        }],
        diagnostics_omitted_count: 0,
        diagnostic_recurrence: [],
        detail: "PLANTED_RAW_EXTENSION_TRACEBACK",
      }],
    });

    await renderDataSources(undefined, false);

    expect(host!.textContent).toContain("市場新聞");
    expect(host!.textContent).toContain("擷取部分完成");
    expect(host!.textContent).toContain("本機資料庫寫入失敗");
    expect(host!.textContent).not.toContain("PLANTED_RAW_EXTENSION_TRACEBACK");
    expect(host!.querySelector('[data-testid="developer-diagnostics"]')).toBeNull();
  });

  it("renders only admitted SA diagnostic fields in Developer Mode", async () => {
    vi.mocked(getSAExtensionHealth).mockResolvedValueOnce({
      chain_state: "available",
      generated_at: "2026-07-25T03:00:00+00:00",
      segments: [{
        key: "telemetry_last",
        state: "warn",
        code: "capture_degraded",
        job_name: "sa_market_news_refresh",
        outcome: "degraded",
        counts: { failed_retryable: 1, item_total: 3 },
        occurred_at: "2026-07-25T03:00:00+00:00",
        diagnostics_status: "recorded",
        diagnostics_error_code: null,
        diagnostics: [{
          occurred_at: "2026-07-25T02:59:40+00:00",
          stage: "native_transport",
          reason_code: "native_host_unavailable",
          target_kind: "phase",
          target_ref: "native-save",
          retryable: true,
          attempt_count: 3,
          message: "PLANTED_RAW_EXTENSION_SECRET",
        }],
        diagnostics_omitted_count: 1,
        diagnostic_recurrence: [{
          job_name: "sa_market_news_refresh",
          stage: "native_transport",
          reason_code: "native_host_unavailable",
          affected_run_count: 2,
          latest_occurred_at: "2026-07-25T02:59:40+00:00",
        }],
        detail: "PLANTED_RAW_EXTENSION_SECRET",
      }],
    });

    await renderDataSources(undefined, true);

    const diagnostics = host!.querySelector('[data-testid="developer-diagnostics"]');
    expect(diagnostics?.textContent).toContain("工作：市場新聞");
    expect(diagnostics?.textContent).toContain("階段：Native 傳輸");
    expect(diagnostics?.textContent).toContain("原因：Native host 無法使用");
    expect(diagnostics?.textContent).toContain("目標：phase (native-save)");
    expect(diagnostics?.textContent).toContain("重複出現：市場新聞 / Native 傳輸 / Native host 無法使用 / 2");
    expect(host!.textContent).not.toContain("PLANTED_RAW_EXTENSION_SECRET");
  });

  it("renders all three SA chain states with distinct copy and tone", async () => {
    const cases = [
      ["available", "鏈路可用", "ready"],
      ["degraded", "鏈路部分受限", "partial"],
      ["interrupted", "鏈路有中斷", "interrupted"],
    ] as const;

    for (const [chainState, copy, tone] of cases) {
      disposeDataSources();
      vi.mocked(getSAExtensionHealth).mockResolvedValueOnce({
        chain_state: chainState,
        generated_at: "2026-07-25T03:00:00+00:00",
        segments: [],
      });
      await renderDataSources(undefined, false);
      const state = host!.querySelector("[data-testid='sa-chain-state']");
      expect(state?.textContent).toContain(copy);
      expect(state?.querySelector(".ui-status-badge")?.getAttribute("data-state")).toBe(tone);
    }
  });

  it.each([
    ["en", "SA collection stopped; recovery required"],
    ["zh-Hant", "SA 擷取已停止，需要復原"],
  ] as const)("renders stopped SA acquisition separately from a healthy chain in %s", async (locale, copy) => {
    await i18n.changeLanguage(locale);
    vi.mocked(getSAExtensionHealth).mockResolvedValueOnce({
      chain_state: "available", generated_at: "2026-10-06T02:06:00Z",
      segments: [{
        key: "acquisition", state: "fail", code: "collector_recovery_required",
        operation: "alpha_picks_comment_repair", occurred_at: "2026-10-06T02:00:00.225359Z",
        recovery_since: "2026-10-06T02:05:00Z", detail: "PRIVATE_RECOVERY_DETAIL",
      }],
    });
    await renderDataSources();

    const row = host!.querySelector("[data-testid='sa-health-scroll'] tbody tr")!;
    expect(row.querySelector(".ui-status-badge")?.getAttribute("data-state")).toBe("failed");
    expect(row.textContent).toContain(copy);
    expect(row.textContent).toContain("Alpha Picks");
    expect(row.textContent).toContain(formatSystemTimestamp("2026-10-06T02:00:00.225359Z"));
    expect(row.textContent).toContain(formatSystemTimestamp("2026-10-06T02:05:00Z"));
    expect(row.textContent).not.toMatch(/Waiting to capture|等待擷取|PRIVATE_RECOVERY_DETAIL/);
    expect(host!.querySelector("[data-testid='sa-chain-state'] .ui-status-badge")?.getAttribute("data-state")).toBe("ready");
  });

  it("renders degraded Alpha Picks history without interrupting a healthy chain", async () => {
    vi.mocked(getSAExtensionHealth).mockResolvedValueOnce({
      chain_state: "available",
      generated_at: "2026-08-14T01:02:00+00:00",
      segments: [{
        key: "telemetry_last",
        state: "warn",
        code: "capture_degraded",
        job_name: "sa_alpha_picks_refresh",
        outcome: "degraded",
        counts: { item_total: 18, repaired: 17, failed_retryable: 1 },
        occurred_at: "2026-08-14T01:01:00+00:00",
        diagnostics_status: "recorded",
        diagnostics_error_code: null,
        diagnostics: [{
          occurred_at: "2026-08-14T01:00:40+00:00",
          stage: "page_readiness",
          reason_code: "detail_timeout",
          target_kind: "article_detail",
          retryable: true,
          attempt_count: 1,
        }],
        diagnostics_omitted_count: 0,
        diagnostic_recurrence: [],
      }],
    });

    await renderDataSources(undefined, false);

    const chain = host!.querySelector("[data-testid='sa-chain-state']");
    expect(chain?.textContent).toContain("鏈路可用");
    expect(chain?.querySelector(".ui-status-badge")?.getAttribute("data-state")).toBe("ready");
    expect(host!.textContent).toContain("Alpha Picks");
    expect(host!.textContent).toContain("擷取部分完成");
    expect(host!.textContent).toContain("17 筆完成");
    expect(host!.textContent).toContain("08-14 09:01 Asia/Taipei");
  });

  it.each([
    ["en", 38, "Partial", "38 net new comments stored", "1 article pending", "Unresolved controls", "Waiting to capture"],
    ["en", 0, "Partial", "0 net new comments stored", "1 article pending", "Unresolved controls", "Waiting to capture"],
    ["zh-Hant", 38, "部分完成", "已儲存 38 則新留言", "1 篇文章待續抓", "仍有未解決的控制項", "等待擷取"],
    ["zh-Hant", 0, "部分完成", "已儲存 0 則新留言", "1 篇文章待續抓", "仍有未解決的控制項", "等待擷取"],
  ] as const)("renders partial SA comment health in %s with %i saved comments", async (locale, saved, label, progress, pending, stop, waiting) => {
    await i18n.changeLanguage(locale);
    vi.mocked(getSAExtensionHealth).mockResolvedValueOnce({
      chain_state: "available", generated_at: "2026-09-26T01:00:00Z",
      segments: [{
        key: "telemetry_last", state: "warn", code: "capture_deferred", outcome: "deferred",
        job_name: "sa_alpha_picks_refresh", counts: { phase_complete: 3, phase_deferred: 1 },
        comment_progress: { pending_articles: 1, net_new_comments: saved, stop_reasons: ["controls_unresolved"] },
      }],
    });
    await renderDataSources();

    const row = host!.querySelector("[data-testid='sa-health-scroll'] tbody tr")!;
    const badge = row.querySelector(".ui-status-badge")!;
    expect(badge.getAttribute("data-state")).toBe("partial");
    expect(badge.textContent).toContain(label);
    expect(row.textContent).toContain(progress);
    expect(row.textContent).toContain(pending);
    expect(row.textContent).toContain(stop);
    expect(row.textContent).not.toContain(waiting);
    expect(row.textContent).not.toContain("controls_unresolved");
    expect(host!.querySelector("[data-testid='sa-chain-state'] .ui-status-badge")?.getAttribute("data-state")).toBe("ready");
  });

  it("keeps genuine SA failure styling and cause with saved pending progress", async () => {
    await i18n.changeLanguage("en");
    vi.mocked(getSAExtensionHealth).mockResolvedValueOnce({
      chain_state: "available", generated_at: "2026-09-26T01:00:00Z",
      segments: [{
        key: "telemetry_last", state: "fail", code: "capture_failed", outcome: "failed",
        comment_progress: { pending_articles: 1, net_new_comments: 38, stop_reasons: ["timeout"] },
        diagnostics_status: "recorded", diagnostics: [{
          occurred_at: "2026-09-26T01:00:00Z", stage: "local_persistence", reason_code: "database_write_failed",
          target_kind: "article_comments", retryable: true, attempt_count: 1,
        }],
      }],
    });
    await renderDataSources();

    const row = host!.querySelector("[data-testid='sa-health-scroll'] tbody tr")!;
    expect(row.querySelector(".ui-status-badge")?.getAttribute("data-state")).toBe("failed");
    expect(row.textContent).toContain("Capture failed");
    expect(row.textContent).toContain("Local database write failed");
    expect(row.textContent).toContain("38 net new comments stored");
    expect(row.textContent).toContain("1 article pending");
    expect(row.textContent).not.toContain("Partial capture; comments pending");
  });

  it("labels repair as historical and never as current recovery", async () => {
    vi.mocked(getSAExtensionHealth).mockResolvedValueOnce({
      chain_state: "available",
      generated_at: "2026-08-14T01:02:00+00:00",
      segments: [{
        key: "market_news_repair",
        state: "ok",
        code: "repair_complete",
        counts: { repaired: 6, failed_retryable: 0 },
        occurred_at: "2026-08-12T15:06:00+00:00",
        manifest_hash_prefix: "93207f170911",
      }],
    });

    await renderDataSources(undefined, false);

    expect(host!.textContent).toContain("最近一次歷史修復完成");
    expect(host!.textContent).not.toContain("修復進行中");
    expect(host!.textContent).not.toContain("正在修復");
  });

  it("renders a localized degraded SA health row in English", async () => {
    await i18n.changeLanguage("en");
    vi.mocked(getSAExtensionHealth).mockResolvedValueOnce({
      chain_state: "available",
      generated_at: "2026-07-25T03:00:00+00:00",
      segments: [{
        key: "telemetry_last",
        state: "warn",
        code: "capture_degraded",
        job_name: "sa_alpha_picks_refresh",
        outcome: "degraded",
        counts: { item_total: 8, repaired: 6, failed_retryable: 2 },
        occurred_at: "2026-07-25T03:00:00+00:00",
        diagnostics_status: "absent",
        diagnostics_error_code: null,
        diagnostic_recurrence: [],
      }],
    });

    await renderDataSources(undefined, false);

    expect(host!.textContent).toContain("Alpha Picks");
    expect(host!.textContent).toContain("Capture degraded");
    expect(host!.textContent).toContain("6 completed · 2 retryable · 8 total");
    expect(host!.textContent).toContain("Cause was not recorded (legacy data)");
    const telemetryRow = Array.from(
      host!.querySelectorAll("[data-testid='sa-health-scroll'] tbody tr"),
    ).find((row) => row.textContent?.includes("Latest telemetry"));
    expect(telemetryRow?.querySelector(".ui-status-badge")?.getAttribute("data-state"))
      .toBe("partial");
  });

  it.each([
    ["source_schedules", "source_schedules"],
    ["macro_schedules", "macro_storage"],
  ] as const)("catalog navigation uses the real Settings owner for %s and retains drafts", async (control, target) => {
    vi.mocked(getDataSourceCatalog).mockResolvedValueOnce({
      scope: "current_integrations_and_candidates",
      categories: [{ id: "news", sources: [{
        provider: "finnhub", integration: "implemented", acquisition: "app_job",
        access_requirement: "endpoint_entitlement_unverified", controls: [control],
        schedule_sources: [], financial_routes: [],
      }] }],
    });
    await renderDataSources();
    const draft = host!.querySelector<HTMLInputElement>('input.ds-keyinput[type="password"]')!;
    await act(async () => { setInputValue(draft, "unsaved-test-value"); });
    const action = host!.querySelector<HTMLButtonElement>('[data-catalog-provider="finnhub"] button')!;
    const location = host!.querySelector<HTMLElement>(`[data-settings-location="${target}"]`)!;
    expect(location).not.toBeNull();
    location.scrollIntoView = vi.fn();
    expect(action.disabled).toBe(false);
    await act(async () => { action.click(); });
    await act(async () => { await Promise.resolve(); });
    expect(location.scrollIntoView).toHaveBeenCalledWith({ block: "start" });
    expect(document.activeElement).toBe(location);
    expect(draft.value).toBe("unsaved-test-value");
    expect(mocked.putCalls).toEqual([]);
    expect(getDataSourceCatalog).toHaveBeenCalled();
  });

  it("switches locale without resetting drafts polling cadence or progress", async () => {
    vi.useFakeTimers();
    mocked.scheduleRunning = true;
    mocked.scheduleProgress = { done: 17, total: 149, current: "BRK.B" };
    await renderDataSources();

    const interval = host!.querySelector<HTMLInputElement>(
      "input.ds-interval:not(.ds-keyinput)",
    );
    const providerDraft = host!.querySelector<HTMLInputElement>(
      'input.ds-keyinput[type="password"]',
    );
    const progress = host!.querySelector<HTMLElement>("[role='progressbar']");
    if (!interval || !providerDraft || !progress) throw new Error("missing live Data Sources state");
    await act(async () => {
      setInputValue(interval, "777");
      setInputValue(providerDraft, "planted-provider-secret");
    });
    clearDataSourceReadMocks();

    await act(async () => { await vi.advanceTimersByTimeAsync(2_000); });
    await act(async () => { await i18n.changeLanguage("en"); });
    for (const read of [
      getDataSourceCatalog,
      getModelCatalog,
      getSchedule,
      getProvidersHealth,
      getSAExtensionHealth,
      getProvidersConfig,
    ]) {
      expect(read).not.toHaveBeenCalled();
    }
    expect(host!.querySelector("input.ds-interval:not(.ds-keyinput)")).toBe(interval);
    expect(host!.querySelector('input.ds-keyinput[type="password"]')).toBe(providerDraft);
    expect(host!.querySelector("[role='progressbar']")).toBe(progress);
    expect(interval.value).toBe("777");
    expect(providerDraft.value).toBe("planted-provider-secret");
    expect(progress.getAttribute("aria-valuenow")).toBe("17");
    expect(progress.getAttribute("aria-valuemax")).toBe("149");
    expect(host!.querySelector(".source-run-counts")?.textContent).toBe("17 / 149 · 11%");

    mocked.scheduleRunning = false;
    await act(async () => { await vi.advanceTimersByTimeAsync(2_999); });
    expect(getSchedule).not.toHaveBeenCalled();
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(getSchedule).toHaveBeenCalled();
    await act(async () => { await Promise.resolve(); });
    clearDataSourceReadMocks();

    await act(async () => { await vi.advanceTimersByTimeAsync(2_000); });
    await act(async () => { await i18n.changeLanguage("zh-Hant"); });
    for (const read of [
      getDataSourceCatalog,
      getModelCatalog,
      getSchedule,
      getProvidersHealth,
      getSAExtensionHealth,
      getProvidersConfig,
    ]) {
      expect(read).not.toHaveBeenCalled();
    }
    expect(host!.querySelector("input.ds-interval:not(.ds-keyinput)")).toBe(interval);
    expect(host!.querySelector('input.ds-keyinput[type="password"]')).toBe(providerDraft);
    expect(interval.value).toBe("777");
    expect(providerDraft.value).toBe("planted-provider-secret");

    await act(async () => { await vi.advanceTimersByTimeAsync(27_999); });
    expect(getSchedule).not.toHaveBeenCalled();
    await act(async () => { await vi.advanceTimersByTimeAsync(1); });
    expect(getSchedule).toHaveBeenCalledTimes(1);
  });
});
