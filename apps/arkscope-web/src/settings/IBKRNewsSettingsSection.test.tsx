/** @vitest-environment jsdom */
import React, { act } from "react";
import { createRoot } from "react-dom/client";
import i18n from "i18next";
import { beforeEach, afterEach, expect, it, vi } from "vitest";
import { createSettingsReadCache } from "./settingsReadCache";
vi.mock("../api", async (original) => ({ ...await original<typeof import("../api")>(), getIBKRNewsSettings: vi.fn(), putIBKRNewsSettings: vi.fn() }));
import { getIBKRNewsSettings, putIBKRNewsSettings } from "../api";
import { IBKRNewsSettingsSection } from "./IBKRNewsSettingsSection";
(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
let host: HTMLDivElement, root: ReturnType<typeof createRoot>;
const defaults = { headline_initial_results: 50, headline_timeout_seconds: 30, body_timeout_seconds: 10, request_retry_count: 1, retry_delay_seconds: 2, request_spacing_seconds: .5, job_timeout_seconds: 3600, provider_codes: null };
const view = () => ({ settings: { ...defaults }, provider_snapshot: null });
beforeEach(async () => { await i18n.changeLanguage("en"); vi.resetAllMocks(); vi.mocked(getIBKRNewsSettings).mockResolvedValue(view()); vi.mocked(putIBKRNewsSettings).mockImplementation(async (settings) => ({ settings, provider_snapshot: null })); host = document.createElement("div"); document.body.append(host); root = createRoot(host); });
afterEach(() => { act(() => root.unmount()); host.remove(); });
async function mount(readOnly = false, cache = createSettingsReadCache()) { await act(async () => root.render(<IBKRNewsSettingsSection settingsReadCache={cache} readOnly={readOnly} />)); }
async function edit(name: string, value: string) { const input = host.querySelector<HTMLInputElement>(`input[name="${name}"]`)!; await act(async () => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(input, value); input.dispatchEvent(new Event("input", { bubbles: true })); }); }
const save = () => host.querySelector<HTMLButtonElement>('button[aria-label="Apply IBKR news settings"]')!;
it("renders_defaults_and_enforces_finite_zero_rules", async () => { await mount(); expect(host.querySelectorAll('input[type="number"]')).toHaveLength(7); expect(host.querySelector<HTMLInputElement>('[name="headline_timeout_seconds"]')!.value).toBe("30"); expect(save().disabled).toBe(true); await edit("body_timeout_seconds", "0"); expect(save().disabled).toBe(true); await edit("body_timeout_seconds", "10"); await edit("request_retry_count", "0"); expect(save().disabled).toBe(false); await act(async () => save().click()); expect(putIBKRNewsSettings).toHaveBeenCalledWith(expect.objectContaining({ headline_initial_results: 50, request_retry_count: 0, job_timeout_seconds: 3600 })); });
it("renders_initial_headline_batch_with_integer_bounds", async () => {
  await mount();
  const input = host.querySelector<HTMLInputElement>('[name="headline_initial_results"]');
  expect(input).not.toBeNull();
  expect(input!.value).toBe("50");
  expect(input!.min).toBe("1");
  expect(input!.max).toBe("300");
  expect(input!.step).toBe("1");
  expect(input!.getAttribute("aria-label")).toBe("Initial headline batch size (1-300)");
});
it.each(["0", "-1", "301", "1.5", ""])("rejects_initial_headline_batch_%s", async value => {
  await mount();
  expect(host.querySelector('[name="headline_initial_results"]')).not.toBeNull();
  await edit("headline_initial_results", value);
  expect(save().disabled).toBe(true);
  await act(async () => save().click());
  expect(putIBKRNewsSettings).not.toHaveBeenCalled();
});
it.each([1, 125, 300])("saves_and_reloads_initial_headline_batch_%s", async value => {
  const cache = createSettingsReadCache();
  await mount(false, cache);
  expect(host.querySelector('[name="headline_initial_results"]')).not.toBeNull();
  await edit("headline_initial_results", String(value));
  expect(save().disabled).toBe(false);
  await act(async () => save().click());
  expect(putIBKRNewsSettings).toHaveBeenCalledWith({ ...defaults, headline_initial_results: value });
  expect(save().disabled).toBe(true);
  await act(async () => root.render(null));
  await mount(false, cache);
  expect(host.querySelector<HTMLInputElement>('[name="headline_initial_results"]')!.value).toBe(String(value));
});
it("preserves_unsaved_values_across_cache_invalidation", async () => { const cache = createSettingsReadCache(); await mount(false, cache); await edit("headline_timeout_seconds", "40"); await act(async () => cache.invalidate("ibkr_news_settings")); expect(host.querySelector<HTMLInputElement>('[name="headline_timeout_seconds"]')!.value).toBe("40"); expect(save().disabled).toBe(false); });
it("preserves_unavailable_manual_selection_and_all_off", async () => { vi.mocked(getIBKRNewsSettings).mockResolvedValue({ ...view(), settings: { ...defaults, provider_codes: ["DJNL"] } }); await mount(); const feed = host.querySelector<HTMLInputElement>('input[data-provider="DJNL"]')!; expect(feed.checked).toBe(true); expect(host.textContent).toContain("Not currently available"); await act(async () => feed.click()); await act(async () => save().click()); expect(putIBKRNewsSettings).toHaveBeenCalledWith(expect.objectContaining({ provider_codes: [] })); });
it("does_not_save_when_read_only", async () => { await mount(true); expect(host.querySelector<HTMLFieldSetElement>("fieldset")!.disabled).toBe(true); expect(save().disabled).toBe(true); expect(putIBKRNewsSettings).not.toHaveBeenCalled(); });
it("keeps_dirty_values_after_save_failure", async () => { vi.mocked(putIBKRNewsSettings).mockRejectedValue(new Error("PRIVATE_MESSAGE")); await mount(); await edit("headline_timeout_seconds", "35"); await act(async () => save().click()); expect(host.querySelector('[role="alert"]')).not.toBeNull(); expect(host.textContent).not.toContain("PRIVATE_MESSAGE"); expect(save().disabled).toBe(false); });
it("discards_a_late_get_after_successful_apply_in_editor_and_cache", async () => {
  const cache = createSettingsReadCache();
  await mount(false, cache);
  await edit("headline_timeout_seconds", "40");
  let resolve!: (value: ReturnType<typeof view>) => void;
  vi.mocked(getIBKRNewsSettings).mockReturnValueOnce(new Promise(done => { resolve = done; }));
  await act(async () => cache.invalidate("ibkr_news_settings"));
  await act(async () => save().click());
  await act(async () => resolve(view()));
  expect(host.querySelector<HTMLInputElement>('[name="headline_timeout_seconds"]')!.value).toBe("40");
  const cached = cache.inspect<ReturnType<typeof view>>("ibkr_news_settings");
  expect(cached.status).not.toBe("missing");
  if (cached.status === "missing") throw new Error("saved settings missing from cache");
  expect(cached.value.settings.headline_timeout_seconds).toBe(40);
});
