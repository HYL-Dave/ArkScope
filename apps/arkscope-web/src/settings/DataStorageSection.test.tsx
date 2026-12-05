/** @vitest-environment jsdom */
import React from "react";
import { act } from "react";
import { createRoot } from "react-dom/client";
import i18n from "i18next";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type {
  MarketDataStatus,
  SecurityLifecycleCaseListResponse,
  TradingDayCoverage,
} from "../api";
import { createSettingsReadCache } from "./settingsReadCache";
import { coverageFixture } from "../financialReadFixtures";
import { DataScheduleControlsProvider } from "./dataScheduleControls";

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean })
  .IS_REACT_ACT_ENVIRONMENT = true;

const EMPTY_MARKET_STATUS: MarketDataStatus = {
  market_db: "/tmp/market.db",
  exists: false,
  prices: { row_count: 0, ticker_count: 0, latest_datetime: null },
  news: { row_count: 0, source_count: 0, latest_published: null },
  sync: { prices: null, news: null, },
  prices_authority: "local",
  use_local_market_setting: true,
  env_override: false,
  local_market_strict_setting: false,
  strict_env_override: false,
  strict_enabled: false,
  routing_enabled: true,
};

const CASES: SecurityLifecycleCaseListResponse = {
  cases: [],
  count: 9,
  queue_counts: { attention: 2, monitoring: 5, history: 2 },
  admission_counts: { admitted: 2, needs_review: 1, pending: 6, screened_out: 3 },
  data_integrity: { source_missing_count: 1 },
};

const COVERAGE: TradingDayCoverage = {
  version: 2,
  market_scope: "us_listed_equity_proxy",
  coverage_session: "rth",
  interval: "15min",
  lookback_days: 10,
  universe_count: 0,
  generated_at_et: "2026-08-31T01:00:00-04:00",
  calendar_health: {
    status: "ok",
    reason_codes: [],
    reviewed_through: "2026-08-31",
    forward_horizon_months: 12,
  },
  observation_health: { status: "ok", reason_code: null },
  days: [],
  provider_errors: [],
};

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return {
    ...actual,
    getSecResearchConfig: vi.fn(async () => ({ capture_budget_bytes: 107374182400, capacity: null })),
    getSecResearchScheduleStatus: vi.fn(async () => ({ status: "unavailable", data: {
      last_attempt: null, last_acquisition_at: null, last_completed_batch: null,
    }, observed_at: null, coverage: {}, gaps: [], next_cursor: null })),
    getMarketDataStatus: vi.fn(async () => EMPTY_MARKET_STATUS),
    getFinancialCoverage: vi.fn(async () => coverageFixture()),
    listSecurityLifecycleCases: vi.fn(async () => CASES),
    getTradingDayCoverage: vi.fn(async () => COVERAGE),
    getPriceRepairOperations: vi.fn(async () => ({ version: 1, operations: [], total: 0, offset: 0, has_more: false })),
    getSchedule: vi.fn(async () => ({ sources: { ibkr_prices: { running: false } } })),
  };
});

import {
  getMarketDataStatus,
  getTradingDayCoverage,
  listSecurityLifecycleCases,
} from "../api";
import { DataStorageSection } from "./DataStorageSection";

let root: ReturnType<typeof createRoot> | null = null;
let host: HTMLDivElement | null = null;

async function flush() {
  await act(async () => {
    for (let pending = 0; pending < 6; pending += 1) {
      await Promise.resolve();
    }
  });
}

async function renderSection(
  language: "en" | "zh-Hant" = "zh-Hant",
  onNavigateTarget = vi.fn(),
) {
  await i18n.changeLanguage(language);
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  const cache = createSettingsReadCache();
  await act(async () => {
    root!.render(
      <DataScheduleControlsProvider settingsReadCache={cache}><DataStorageSection
        settingsReadCache={cache}
        onNavigateTarget={onNavigateTarget}
      /></DataScheduleControlsProvider>,
    );
  });
  await flush();
}

function button(label: string): HTMLButtonElement {
  const value = Array.from(host!.querySelectorAll<HTMLButtonElement>("button"))
    .find((candidate) => candidate.textContent?.includes(label));
  if (!value) throw new Error(`missing button: ${label}`);
  return value;
}

function lifecyclePanel(): HTMLElement {
  return host!.querySelector<HTMLElement>('[data-settings-location="security_lifecycle"]')!;
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(getMarketDataStatus).mockResolvedValue(EMPTY_MARKET_STATUS);
});

afterEach(() => {
  if (root) act(() => root!.unmount());
  root = null;
  host?.remove();
  host = null;
  document.body.replaceChildren();
  vi.useRealTimers();
});

describe("DataStorageSection coverage and lifecycle navigation", () => {
  it("mounts the real SEC storage subsection without issuer acquisition", async () => {
    await renderSection("en");
    const section = host!.querySelector('[data-settings-location="sec_structured_storage"]');
    expect(section?.textContent).toContain("SEC original sources (optional)");
    expect(section?.querySelector('input[aria-label="Stock symbol"]')).not.toBeNull();
  });
  it.each([
    { language: "en" as const, summary: "48 cache entries (24 TTL-unexpired · 24 TTL-expired)", timestamp: "latest cache timestamp" },
    { language: "zh-Hant" as const, summary: "48 個快取項目（TTL 未到期 24 · TTL 已到期 24）", timestamp: "最新快取時間" },
  ])("replaces retired cache TTL summaries with source coverage in $language", async ({ language, summary, timestamp }) => {
    vi.mocked(getMarketDataStatus).mockResolvedValue({
      ...EMPTY_MARKET_STATUS, exists: true,
    });
    await renderSection(language);
    expect(host!.textContent).not.toContain(summary);
    expect(host!.textContent).not.toContain(timestamp);
    expect(host!.textContent).toContain("Seeking Alpha");
    expect(host!.textContent).not.toMatch(/24 reusable|24 refresh due|可重用 24|待重新取得 24/);
    expect(host!.querySelector("details[data-cache-diagnostics]")).toBeNull();
  });

  it.each(["en", "zh-Hant"] as const)("separates local price coverage and annual SEC projections from News in %s", async (language) => {
    vi.mocked(getMarketDataStatus).mockResolvedValue({
      ...EMPTY_MARKET_STATUS, exists: true,
      prices: { row_count: 789, ticker_count: 6, latest_datetime: "2026-09-25T20:00:00Z" },
      news: { row_count: 987654, source_count: 12, latest_published: "2026-09-26T01:00:00Z" },
    });
    await renderSection(language);
    const stored = host!.querySelector('[data-storage-summary="prices"]');
    expect(stored?.textContent).toContain("789");
    expect(stored?.textContent).not.toContain("SEC");
    const diagnostics = host!.querySelector("details[data-cache-diagnostics]");
    expect(diagnostics).toBeNull();
    expect(host!.textContent).toContain("2025-12");
    expect(host!.textContent).not.toContain("987,654");
    expect(host!.textContent).not.toMatch(/Stored SEC Fundamentals|已儲存的 SEC 基本面/);
  });

  it("opens the fifteen-day coverage window and preserves an explicit longer choice", async () => {
    await renderSection("en");
    expect(getTradingDayCoverage).toHaveBeenCalledWith(15, "15min");
    const window = Array.from(host!.querySelectorAll<HTMLSelectElement>("select"))
      .find((item) => Array.from(item.options).map((option) => option.value).join(",") === "10,15,30,60");
    expect(window?.value).toBe("15");
    await act(async () => { window!.value = "30"; window!.dispatchEvent(new Event("change", { bubbles: true })); });
    await flush();
    expect(getTradingDayCoverage).toHaveBeenLastCalledWith(30, "15min");
  });

  it("keeps raw observation counts in non-actionable diagnostics", async () => {
    await renderSection("en");

    const observedLabel = Array.from(lifecyclePanel().querySelectorAll("dt"))
      .find((item) => item.textContent === "Cases with source observations");
    const diagnostics = observedLabel?.closest("details");
    expect(diagnostics).not.toBeNull();
    expect(diagnostics).toBeDefined();
    expect(diagnostics!.open).toBe(false);
    expect(observedLabel!.nextElementSibling?.textContent).toBe("9");
    expect(diagnostics!.textContent).toContain("Cases missing source observations");
    expect(diagnostics!.querySelector("button, a, input")).toBeNull();

  });

  it("keeps compact navigation and refresh available without dispatching automation", async () => {
    const onNavigateTarget = vi.fn();
    await renderSection("en", onNavigateTarget);

    const navigate = button("Open investigation in Universe");
    const refresh = lifecyclePanel().querySelector<HTMLButtonElement>('button[aria-label="Reload status"]');
    expect(refresh).not.toBeNull();
    expect(navigate.classList.contains("ui-button-primary")).toBe(true);
    expect(navigate.closest("details")).toBeNull();
    for (const command of [navigate, refresh!]) {
      expect(command.classList.contains("ui-button-compact")).toBe(true);
      expect(command.querySelector("svg")).not.toBeNull();
    }
    expect(lifecyclePanel().querySelectorAll("button")).toHaveLength(2);
    expect(navigate.disabled).toBe(false);
    expect(refresh!.disabled).toBe(false);

    await act(async () => navigate.click());
    expect(onNavigateTarget).toHaveBeenCalledExactlyOnceWith({ kind: "universe_lifecycle" });
    await act(async () => refresh!.click());
    await flush();

    expect(listSecurityLifecycleCases).toHaveBeenCalledTimes(2);
    expect(listSecurityLifecycleCases).toHaveBeenLastCalledWith({ limit: 1 });
  });

});
