/** @vitest-environment jsdom */
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import i18n from "i18next";
import { getSAAcquisitionStatus } from "../api";
import { SAAcquisitionNotice } from "./SAAcquisitionNotice";
import { formatSystemTimestamp } from "../timeDisplay";

vi.mock("../api", () => ({ getSAAcquisitionStatus: vi.fn() }));
(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
let root: ReturnType<typeof createRoot>;
let host: HTMLDivElement;
const onNavigate = vi.fn();
const clear = { status: "ok" as const, configured: true, paused_reason: null, capability_pauses: {}, rate_limited: false, rate_limit_until: null };
beforeEach(async () => {
  vi.useFakeTimers();
  await i18n.changeLanguage("en");
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
  vi.mocked(getSAAcquisitionStatus).mockResolvedValue(clear);
});
afterEach(async () => { act(() => root.unmount()); host.remove(); vi.useRealTimers(); vi.resetAllMocks(); await i18n.changeLanguage("zh-Hant"); });
async function mount() { await act(async () => root.render(<SAAcquisitionNotice onNavigate={onNavigate} />)); }

it("shows an actionable login pause without claiming subscription entitlement", async () => {
  vi.mocked(getSAAcquisitionStatus).mockResolvedValue({ ...clear, paused_reason: "login_required" });
  await mount();
  expect(host.querySelector('[role="alert"]')?.textContent).toContain("Sign-in expired");
  expect(host.textContent).not.toContain("entitled");
  act(() => host.querySelector("button")!.click());
  expect(onNavigate).toHaveBeenCalledWith({ kind: "settings_section", section: "data_sources" });
});
it("distinguishes subscription restriction and only names affected capabilities", async () => {
  vi.mocked(getSAAcquisitionStatus).mockResolvedValue({ ...clear, capability_pauses: { financials: "access_restricted" } });
  await mount();
  expect(host.textContent).toContain("Subscription access unavailable");
  expect(host.textContent).toContain("Financial statements");
  expect(host.textContent).toContain("separate");
  expect(host.textContent).not.toContain("Sign-in expired");
});
it("hides a clear state and removes polling on unmount", async () => {
  await mount(); expect(host.childElementCount).toBe(0);
  await act(async () => vi.advanceTimersByTimeAsync(60_000));
  expect(getSAAcquisitionStatus).toHaveBeenCalledTimes(2);
  act(() => root.unmount());
  await act(async () => vi.advanceTimersByTimeAsync(60_000));
  expect(getSAAcquisitionStatus).toHaveBeenCalledTimes(2);
});
it("reports unavailable status without clearing it as healthy", async () => {
  vi.mocked(getSAAcquisitionStatus).mockRejectedValue(new Error("offline"));
  await mount(); expect(host.textContent).toContain("Status unavailable");
});
it("shows an unfinished record without claiming that the browser is running or failed", async () => {
  vi.mocked(getSAAcquisitionStatus).mockResolvedValue({ ...clear, unfinished_task: {
    operation: "alpha_picks_sync", started_at: "2026-09-27T11:42:15Z", navigation_attempt_count: 2,
  } });
  await mount();
  expect(host.textContent).toContain("Unfinished capture record");
  expect(host.textContent).toContain("Alpha Picks");
  expect(host.textContent).toContain("2");
  expect(host.textContent).not.toContain("Acquisition running");
  expect(host.querySelector('[role="alert"]')).toBeNull();
});
it.each([
  ["en", "SA collection stopped", "Recovery required", "task started", "Recovery detected"],
  ["zh-Hant", "SA 擷取已停止", "需要復原", "任務開始", "偵測到需復原"],
] as const)("shows stopped recovery with separate task and detection times in %s", async (locale, title, recovery, started, detected) => {
  await i18n.changeLanguage(locale);
  vi.mocked(getSAAcquisitionStatus).mockResolvedValue({
    ...clear, paused_reason: "login_required", recovery_required: true,
    recovery_since: "2026-10-06T02:05:00Z", recovery_reason: "sa_company_tab_cleanup_failed",
    unfinished_task: {
      operation: "alpha_picks_comment_repair", started_at: "2026-10-06T02:00:00.225359Z",
      navigation_attempt_count: 2,
    },
  });
  await mount();
  const alert = host.querySelector('[role="alert"]');
  expect(alert?.textContent).toContain(title);
  expect(alert?.textContent).toContain(recovery);
  expect(alert?.textContent).toContain("Alpha Picks");
  expect(alert?.textContent).toContain(`${started} ${formatSystemTimestamp("2026-10-06T02:00:00.225359Z")}`);
  expect(alert?.textContent).toContain(`${detected} ${formatSystemTimestamp("2026-10-06T02:05:00Z")}`);
  expect(alert?.textContent).not.toMatch(/Browser activity is unconfirmed|Sign-in expired|尚不能確認|登入已失效|sa_company_tab_cleanup_failed/);
  act(() => host.querySelector("button")!.click());
  expect(onNavigate).toHaveBeenCalledWith({ kind: "settings_section", section: "data_sources" });
});
it("keeps recovery visible with absent optional details and removes it after recovery clears", async () => {
  vi.mocked(getSAAcquisitionStatus).mockResolvedValue({
    ...clear, recovery_required: true, recovery_since: null, recovery_reason: null,
  });
  await mount();
  expect(host.querySelector('[role="alert"]')?.textContent).toContain("SA collection stopped");
  expect(host.textContent).toContain("Recovery required");
  expect(host.textContent).not.toMatch(/task started|Recovery detected|undefined|null/);
  vi.mocked(getSAAcquisitionStatus).mockResolvedValue({ ...clear, recovery_required: false });
  await act(async () => vi.advanceTimersByTimeAsync(60_000));
  expect(host.childElementCount).toBe(0);
});
it("never overlaps an unfinished status read and ignores its result after unmount", async () => {
  let resolve!: (value: typeof clear) => void;
  vi.mocked(getSAAcquisitionStatus).mockReturnValue(new Promise(done => { resolve = done; }));
  await mount(); await act(async () => vi.advanceTimersByTimeAsync(120_000));
  expect(getSAAcquisitionStatus).toHaveBeenCalledTimes(1);
  act(() => root.unmount()); await act(async () => resolve(clear));
  expect(host.childElementCount).toBe(0);
});
