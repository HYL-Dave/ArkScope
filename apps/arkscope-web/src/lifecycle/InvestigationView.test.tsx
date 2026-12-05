/** @vitest-environment jsdom */
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { beforeEach, afterEach, it, expect, vi } from "vitest";
import i18n from "i18next";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { LifecycleView } from "./LifecycleView";
import * as lifecycleBarrel from "./LifecycleView";
const mocks = vi.hoisted(() => ({ getInvestigationTargets: vi.fn(), latestInvestigation: vi.fn(),
  getInvestigationProviders: vi.fn(), checkInvestigationProviders: vi.fn(), getInvestigationActions: vi.fn(), cancelTickerIdentityTransition: vi.fn(),
  listTickerIdentityTransitionActivity: vi.fn(),
  prepareInvestigationProviders: vi.fn(), confirmLifecycleReview: vi.fn(),
  reverseTickerIdentityTransition: vi.fn(), acknowledgeTickerIdentityTransitionActivity: vi.fn() }));
vi.mock("../api", async original => ({ ...await original<typeof import("../api")>(), ...mocks }));
let root: Root, host: HTMLDivElement;
const target = { ticker: "TA", issuer_name: "TravelCenters of America Inc.", security_class: "common stock", venue: "NASDAQ", issuer_cik: null,
  composite_figi: null, identity_status: "needs_lookup", as_of: "2026-09-08" };
const execution = { provider: "anthropic", auth_mode: "claude_code_oauth", model: "claude-sonnet-5-5", effort: "high" };
const archivedRun = { run_id: "li_new", ticker: "TA", status: "running", phase: "local_search", execution, target,
    cancel_requested: false, stats: { model_submissions: 0, web_actions: 0, sources: 0, http_requests: 0, source_reads: 0,
      local_queries: 1, retained_source_bytes: 0, elapsed_seconds: 0, input_tokens: null, output_tokens: null }, finding: null, passages: [], gaps: [], steps: [], block_reasons: [] };
const reviewFixture = JSON.parse(readFileSync(resolve(import.meta.dirname, "../../../../tests/fixtures/lifecycle_current_v1.json"), "utf8"));
beforeEach(async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true); vi.clearAllMocks();
  mocks.getInvestigationTargets.mockResolvedValue([{ ticker: "TA" }, { ticker: "SMCI" }]);
  mocks.latestInvestigation.mockResolvedValue(null);
  mocks.listTickerIdentityTransitionActivity.mockResolvedValue({ items: [] });
  mocks.getInvestigationProviders.mockResolvedValue({ ticker: "TA", decision: null, observations: { observed_at: null, listings: [], gaps: [] } });
  mocks.checkInvestigationProviders.mockResolvedValue({ ticker: "TA", decision: null, observations: { observed_at: "2026-09-08T01:00:00Z", listings: [], gaps: [] } });
  mocks.getInvestigationActions.mockResolvedValue([]);
  host = document.createElement("div"); document.body.append(host); root = createRoot(host); await i18n.changeLanguage("en");
});
afterEach(async () => { await act(async () => root.unmount()); host.remove(); vi.unstubAllGlobals(); });
function button(label: string) { const b = [...document.querySelectorAll<HTMLButtonElement>("button")].find(b => (b.getAttribute("aria-label") || b.textContent) === label); expect(b, label).toBeTruthy(); return b!; }
it("exposes only the current investigation view through the mounted barrel", async () => {
  expect(Object.keys(lifecycleBarrel)).toEqual(["LifecycleView"]);
  await act(async () => root.render(<LifecycleView initialTicker="TA" />));
  expect(host.querySelector(".investigation-heading h2")?.textContent).toBe("Lifecycle Investigation");
  expect(host.querySelector(".investigation-panel h3")?.textContent).toBe("TA");
  expect(host.querySelector(".investigation-history summary")?.textContent).toBe("Tracking changes");
  expect(host.querySelector(".lifecycle-drawer-content")).toBeNull();
  expect(host.textContent).not.toContain("Recorded investigation status:");
});
it.each(["en", "zh-Hant"])("retains the archived result without start, stop or adoption in %s", async locale => {
  await i18n.changeLanguage(locale);
  mocks.latestInvestigation.mockResolvedValue({ ...archivedRun, status: "succeeded", execution: {
    provider: "openai", model: "gpt-6-luna", effort: "low", auth_mode: "api_key" } });
  await act(async () => root.render(<LifecycleView initialTicker="TA" />));
  expect(host.querySelector('[data-execution-source="previous"]')?.textContent).toContain("openai · gpt-6-luna");
  expect(host.querySelector('[data-execution-source="next"]')).toBeNull();
  expect(host.textContent).not.toMatch(/Investigate again|重新調查/);
  expect(mocks.checkInvestigationProviders).not.toHaveBeenCalled();
});

it.each([
  ["succeeded", "Investigation complete", "調查完成"],
  ["failed", "Investigation failed", "調查失敗"],
  ["cancelled", "Stopped", "已停止"],
  ["remote_outcome_unknown", "Interrupted; remote outcome unknown", "執行中斷，遠端結果不明"],
  ["incomplete", "No supported conclusion", "尚無充分結論"],
  ["running", "In progress at the time", "當時仍在執行"],
])("shows the archived %s status in both languages", async (status, en, zh) => {
  mocks.latestInvestigation.mockResolvedValue({ ...archivedRun, status });
  await act(async () => root.render(<LifecycleView initialTicker={target.ticker} />));
  expect(host.textContent).toContain(`Recorded investigation status: ${en}`);
  await act(async () => { await i18n.changeLanguage("zh-Hant"); });
  expect(host.textContent).toContain(`歷史調查狀態：${zh}`);
  expect(mocks.checkInvestigationProviders).not.toHaveBeenCalled();
});

it("old automatic approvals have a new check and cancellation, but never Resume", async () => {
  mocks.getInvestigationActions.mockResolvedValue([{ transition_id: "legacy", source_ticker: "TA",
    state: "legacy_reapproval", execute_on: "2026-09-01" }]);
  await act(async () => root.render(<LifecycleView />));
  const pending = host.querySelector(".investigation-pending")!;
  expect(pending.textContent).toContain("will not run automatically");
  expect([...pending.querySelectorAll("button")].map(b => b.textContent)).toEqual(["Review listing sources", "Cancel confirmed action"]);
  await act(async () => button("Review listing sources").click());
  expect(mocks.checkInvestigationProviders).not.toHaveBeenCalled();
});

it("leaves only cancellation on an old approval after a fresh listing check and human removal", async () => {
  const ticker = "QXTEST", digest = "b".repeat(64);
  const old = Object.freeze({ transition_id: "old", source_ticker: ticker, state: "legacy_reapproval", execute_on: "2052-01-01" });
  const observed = { ticker, observations: { observed_at: "2052-01-02T09:00:00Z", listings: [], gaps: [] },
    decision: { listing_state: "inactive", continuation_state: "unavailable", action: "terminal_delisting", candidate_tickers: [], check_sha256: digest } };
  const packet = { ...reviewFixture.packet, source_ticker: ticker, source_gaps: [] };
  mocks.getInvestigationTargets.mockResolvedValue([{ ticker }]);
  mocks.getInvestigationActions.mockResolvedValue([old]);
  mocks.getInvestigationProviders.mockResolvedValue({ ticker, decision: null, observations: { observed_at: null, listings: [], gaps: [] } });
  mocks.checkInvestigationProviders.mockImplementationOnce(async () => {
    mocks.getInvestigationProviders.mockResolvedValue(observed);
    return observed;
  });
  mocks.prepareInvestigationProviders.mockResolvedValue(packet);
  mocks.confirmLifecycleReview.mockImplementationOnce(async () => {
    mocks.getInvestigationTargets.mockResolvedValue([]);
    return { ...reviewFixture.confirmation, source_ticker: ticker };
  });
  const confirmDialog = () => document.querySelector<HTMLButtonElement>(".ui-confirm-dialog button:last-child")!.click();
  await act(async () => root.render(<LifecycleView />));
  await act(async () => button("Review listing sources").click());
  await act(async () => button("Check sources").click());
  await act(async () => confirmDialog());
  await act(async () => button("Review removal").click());
  await act(async () => button("Confirm and apply").click());
  expect(mocks.confirmLifecycleReview).not.toHaveBeenCalled();
  await act(async () => confirmDialog());
  expect(mocks.checkInvestigationProviders).toHaveBeenCalledExactlyOnceWith(ticker);
  expect(mocks.prepareInvestigationProviders).toHaveBeenCalledExactlyOnceWith(ticker, digest, {});
  expect(mocks.confirmLifecycleReview).toHaveBeenCalledExactlyOnceWith(packet);
  const row = host.querySelector(".investigation-pending-row")!;
  expect(row.textContent).toContain(ticker);
  expect(row.textContent).toContain("No longer tracked; this old automatic approval will not run.");
  expect([...row.querySelectorAll("button")].map(b => b.textContent)).toEqual(["Cancel confirmed action"]);
  await act(async () => { await i18n.changeLanguage("zh-Hant"); });
  expect(row.textContent).toContain("此代號已不再追蹤，這筆舊自動核准不會執行。");
  expect([...row.querySelectorAll("button")].map(b => b.textContent)).toEqual(["取消已確認操作"]);
  expect(mocks.cancelTickerIdentityTransition).not.toHaveBeenCalled();
});

it("does not treat an unavailable target list as evidence that tracking stopped", async () => {
  mocks.getInvestigationTargets.mockRejectedValue(new Error("unavailable"));
  mocks.getInvestigationActions.mockResolvedValue([{ transition_id: "old", source_ticker: "QXTEST",
    state: "legacy_reapproval", execute_on: "2052-01-01" }]);
  await act(async () => root.render(<LifecycleView />));
  const row = host.querySelector(".investigation-pending-row")!;
  expect(row.textContent).toContain("Previously approved automatically; will not run automatically.");
  expect([...row.querySelectorAll("button")].map(b => b.textContent)).toEqual(["Cancel confirmed action"]);
});

it.each(["tracked", "untracked", "unavailable"])("offers a source check on a blocked human approval only for a tracked target: %s", async state => {
  if (state === "unavailable") mocks.getInvestigationTargets.mockRejectedValue(new Error("unavailable"));
  else mocks.getInvestigationTargets.mockResolvedValue(state === "tracked" ? [{ ticker: "QXTEST" }] : []);
  mocks.getInvestigationActions.mockResolvedValue([{ transition_id: "human", source_ticker: "QXTEST",
    state: "blocked", execute_on: "2052-01-01" }]);
  await act(async () => root.render(<LifecycleView />));
  const row = host.querySelector(".investigation-pending-row")!;
  expect([...row.querySelectorAll("button")].map(b => b.textContent)).toEqual(
    state === "tracked" ? ["Review listing sources", "Cancel confirmed action"] : ["Cancel confirmed action"]);
  expect(mocks.checkInvestigationProviders).not.toHaveBeenCalled();
  expect(mocks.cancelTickerIdentityTransition).not.toHaveBeenCalled();
});

it("provider checking is separately confirmed and never launches an LLM", async () => {
  await act(async () => root.render(<LifecycleView initialTicker="TA" />));
  expect(mocks.checkInvestigationProviders).not.toHaveBeenCalled();
  await act(async () => button("Check sources").click());
  expect(document.querySelector('[role="dialog"]')?.textContent).toContain("Up to 5 Massive");
  expect(mocks.checkInvestigationProviders).not.toHaveBeenCalled();
  await act(async () => document.querySelector<HTMLButtonElement>(".ui-confirm-dialog button:last-child")!.click());
  expect(mocks.checkInvestigationProviders).toHaveBeenCalledExactlyOnceWith("TA");
});
it("scheduled actions can be cancelled without reading any old cases", async () => {
  mocks.getInvestigationActions.mockResolvedValue([{ transition_id: "slt_pending", source_ticker: "TA", successor_ticker: null,
    kind: "terminal_delisting", state: "scheduled", execute_on: "2026-09-10", approved_preview_sha256: "a".repeat(64) }]);
  await act(async () => root.render(<LifecycleView />));
  expect(host.textContent).toContain("Scheduled, not applied");
  await act(async () => button("Cancel confirmed action").click());
  expect(mocks.cancelTickerIdentityTransition).not.toHaveBeenCalled();
  await act(async () => document.querySelector<HTMLButtonElement>(".ui-confirm-dialog button:last-child")!.click());
  expect(mocks.cancelTickerIdentityTransition).toHaveBeenCalledExactlyOnceWith("slt_pending");
});

async function openReview(sourceGaps: { url: string; reason: string }[] = []) {
  mocks.getInvestigationProviders.mockResolvedValue({ ticker: "TA", observations: { observed_at: null, listings: [], gaps: [] },
    decision: { listing_state: "inactive", continuation_state: "unavailable", action: "terminal_delisting", candidate_tickers: [], check_sha256: "b".repeat(64) } });
  const packet = { ...reviewFixture.packet, source_ticker: "TA", source_gaps: sourceGaps };
  mocks.prepareInvestigationProviders.mockResolvedValue(packet);
  mocks.confirmLifecycleReview.mockResolvedValue({ ...reviewFixture.confirmation, source_ticker: "TA" });
  await act(async () => root.render(<LifecycleView initialTicker="TA" />));
  await act(async () => button("Review removal").click());
  return packet;
}

it("shows the localized action instead of internal assessment prose in confirmation", async () => {
  await openReview();
  const review = host.querySelector(".investigation-review")!;
  expect(review.textContent).toContain("Old listing inactive");
  expect(review.textContent).not.toContain(reviewFixture.packet.finding.conclusion);
  expect(button("Confirm and apply").disabled).toBe(false);
});

it("requires explicit source-gap acknowledgement before confirmation", async () => {
  const packet = await openReview([{ url: "https://issuer.example/unavailable", reason: "source_timeout" }]);
  expect(button("Confirm and apply").disabled).toBe(true);
  await act(async () => button("Confirm and apply").click());
  expect(document.querySelector('[role="dialog"]')).toBeNull();
  expect(mocks.confirmLifecycleReview).not.toHaveBeenCalled();
  const acknowledge = host.querySelector<HTMLInputElement>('.investigation-review aside input[type="checkbox"]')!;
  expect(acknowledge.checked).toBe(false);
  await act(async () => acknowledge.click());
  expect(button("Confirm and apply").disabled).toBe(false);
  await act(async () => button("Confirm and apply").click());
  expect(mocks.confirmLifecycleReview).not.toHaveBeenCalled();
  await act(async () => document.querySelector<HTMLButtonElement>(".ui-confirm-dialog button:last-child")!.click());
  expect(mocks.confirmLifecycleReview).toHaveBeenCalledExactlyOnceWith(packet);
});

it("requires a refreshed preview after changing the execution date", async () => {
  const packet = await openReview();
  expect(button("Confirm and apply").disabled).toBe(false);
  const date = host.querySelector<HTMLInputElement>('.investigation-review input[type="date"]')!;
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(date, "2026-09-08");
    date.dispatchEvent(new Event("input", { bubbles: true }));
    date.dispatchEvent(new Event("change", { bubbles: true }));
  });
  expect(button("Confirm and apply").disabled).toBe(true);
  await act(async () => button("Confirm and apply").click());
  expect(mocks.confirmLifecycleReview).not.toHaveBeenCalled();
  const refreshed = { ...packet, packet_sha256: "d".repeat(64), execute_on: "2026-09-08",
    options: { ...packet.options, execute_on: "2026-09-08" } };
  mocks.prepareInvestigationProviders.mockResolvedValue(refreshed);
  await act(async () => button("Update preview").click());
  expect(mocks.prepareInvestigationProviders).toHaveBeenLastCalledWith("TA", "b".repeat(64), expect.objectContaining({ execute_on: "2026-09-08" }));
  expect(button("Confirm and apply").disabled).toBe(false);
  await act(async () => button("Confirm and apply").click());
  await act(async () => document.querySelector<HTMLButtonElement>(".ui-confirm-dialog button:last-child")!.click());
  expect(mocks.confirmLifecycleReview).toHaveBeenCalledExactlyOnceWith(refreshed);
});

it("can review provider evidence with no LLM credential and only applies after separate confirmation", async () => {
  const packet = { ...reviewFixture.packet, source_ticker: "TA", source_gaps: [] };
  const digest = "b".repeat(64);
  mocks.getInvestigationProviders.mockResolvedValue({ ticker: "TA", observations: { observed_at: "2026-09-08T01:00:00Z", listings: [], gaps: [] },
    decision: { listing_state: "inactive", continuation_state: "unavailable", listing_end_date: "2023-05-15", successor_ticker: null,
      candidate_tickers: [], action: "terminal_delisting", check_sha256: digest } });
  mocks.prepareInvestigationProviders.mockResolvedValue(packet);
  mocks.confirmLifecycleReview.mockResolvedValue({ ...reviewFixture.confirmation, source_ticker: "TA" });
  await act(async () => root.render(<LifecycleView initialTicker="TA" />));
  expect([...host.querySelectorAll("button")].some(b => b.textContent === "Investigate")).toBe(false);
  expect(button("Review removal").disabled).toBe(false);
  await act(async () => button("Review removal").click());
  expect(mocks.prepareInvestigationProviders).toHaveBeenCalledExactlyOnceWith("TA", digest, {});
  expect(mocks.confirmLifecycleReview).not.toHaveBeenCalled();
  expect(mocks.checkInvestigationProviders).not.toHaveBeenCalled();
  await act(async () => button("Confirm and apply").click());
  expect(mocks.confirmLifecycleReview).not.toHaveBeenCalled();
  await act(async () => document.querySelector<HTMLButtonElement>(".ui-confirm-dialog button:last-child")!.click());
  expect(mocks.confirmLifecycleReview).toHaveBeenCalledExactlyOnceWith(packet);
});

it("confirms reversal separately and refreshes the tracked targets without launching an investigation", async () => {
  mocks.getInvestigationTargets.mockResolvedValue([{ ticker: "SMCI" }]);
  const item = { ...reviewFixture.activity.items[0], source_ticker: "TA", reverse_readiness: { reversible: true, block_reasons: [] } };
  mocks.listTickerIdentityTransitionActivity.mockResolvedValue({ items: [item] });
  mocks.reverseTickerIdentityTransition.mockImplementation(async () => {
    mocks.getInvestigationTargets.mockResolvedValue([{ ticker: "TA" }, { ticker: "SMCI" }]);
    mocks.listTickerIdentityTransitionActivity.mockResolvedValue({ items: [{ ...item, reverse_readiness: { reversible: false, block_reasons: [] } }] });
    return { status: "reversed" };
  });
  await act(async () => root.render(<LifecycleView />));
  const history = host.querySelector<HTMLDetailsElement>(".investigation-history")!;
  await act(async () => { history.open = true; history.dispatchEvent(new Event("toggle")); });
  await act(async () => button("Reverse tracking change").click());
  expect(mocks.reverseTickerIdentityTransition).not.toHaveBeenCalled();
  expect(document.querySelector('[role="dialog"]')?.textContent).toContain("no intervening changes conflict");
  await act(async () => document.querySelector<HTMLButtonElement>(".ui-confirm-dialog button:last-child")!.click());
  expect(mocks.reverseTickerIdentityTransition).toHaveBeenCalledExactlyOnceWith(item.transition_id);
  expect([...host.querySelectorAll(".investigation-targets option")].map(row => row.textContent)).toContain("TA");
  expect(mocks.checkInvestigationProviders).not.toHaveBeenCalled();
});

it("refreshes a reversal refused after a concurrent edit instead of leaving the stale action enabled", async () => {
  const item = { ...reviewFixture.activity.items[0], reverse_readiness: { reversible: true, block_reasons: [] } };
  mocks.listTickerIdentityTransitionActivity.mockResolvedValue({ items: [item] });
  mocks.reverseTickerIdentityTransition.mockImplementation(async () => {
    mocks.listTickerIdentityTransitionActivity.mockResolvedValue({ items: [{ ...item,
      reverse_readiness: { reversible: false, block_reasons: ["reverse_state_changed"] } }] });
    return { status: "blocked" };
  });
  await act(async () => root.render(<LifecycleView />));
  const history = host.querySelector<HTMLDetailsElement>(".investigation-history")!;
  await act(async () => { history.open = true; history.dispatchEvent(new Event("toggle")); });
  await act(async () => button("Reverse tracking change").click());
  await act(async () => document.querySelector<HTMLButtonElement>(".ui-confirm-dialog button:last-child")!.click());
  expect([...host.querySelectorAll("button")].some(row => row.textContent === "Reverse tracking change")).toBe(false);
  expect(host.querySelector('[role="alert"]')).not.toBeNull();
  expect(mocks.getInvestigationTargets).toHaveBeenCalledTimes(1);
});

it("keeps a removed target readable without offering another provider removal", async () => {
  mocks.getInvestigationTargets.mockResolvedValue([{ ticker: "SMCI" }]);
  mocks.getInvestigationProviders.mockResolvedValue({ ticker: "TA", observations: { observed_at: "2026-09-08T01:00:00Z", listings: [], gaps: [] },
    decision: { listing_state: "inactive", continuation_state: "unavailable", listing_end_date: "2023-05-15", successor_ticker: null,
      candidate_tickers: [], action: "terminal_delisting", check_sha256: "b".repeat(64) } });
  await act(async () => root.render(<LifecycleView initialTicker="TA" />));
  expect(host.textContent).toContain("Old listing inactive");
  expect(button("Review removal").disabled).toBe(true);
  await act(async () => button("Review removal").click());
  expect(mocks.prepareInvestigationProviders).not.toHaveBeenCalled();
});

it.each([["en", "Check sources again"], ["zh-Hant", "請先按「檢查來源」"]])("gives the next step after a failed snapshot in %s", async (locale, hint) => {
  await i18n.changeLanguage(locale);
  mocks.getInvestigationProviders.mockResolvedValue({ ticker: "TA", observations: { observed_at: null, listings: [], gaps: [] },
    decision: { listing_state: "inactive", continuation_state: "unavailable", action: "terminal_delisting",
      candidate_tickers: [], check_sha256: "c".repeat(64) } });
  mocks.prepareInvestigationProviders.mockRejectedValue({ code: "provider_recheck_required" });
  await act(async () => root.render(<LifecycleView initialTicker="TA" />));
  const review = button(locale === "en" ? "Review removal" : "確認移除範圍");
  await act(async () => review.click());
  expect(mocks.prepareInvestigationProviders).toHaveBeenCalledOnce();
  expect(host.querySelector('[role="alert"]')?.textContent).toContain(hint);
  expect(mocks.checkInvestigationProviders).not.toHaveBeenCalled();
  expect(mocks.confirmLifecycleReview).not.toHaveBeenCalled();
});
