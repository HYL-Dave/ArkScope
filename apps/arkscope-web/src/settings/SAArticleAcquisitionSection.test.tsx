/** @vitest-environment jsdom */
import React, { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import i18n from "i18next";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { SAArticleAcquisitionSection } from "./SAArticleAcquisitionSection";

const api = vi.hoisted(() => ({ getSAArticleAcquisitionSettings: vi.fn(), putSAArticleAcquisitionSettings: vi.fn(), getSABodyRecoveryStatus: vi.fn(), getSACommentRepairStatus: vi.fn() }));
vi.mock("../api", async (original) => ({ ...await original<typeof import("../api")>(), ...api }));
(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
const defaults = { max_articles_per_job: 0, body_lookback_days: 0, body_scope: "all_retained", comment_scope: "current",
  body_max_failures_per_item: 3, body_retry_delay_seconds: 60,
  comment_max_article_age_days: 60,
  comment_recent_scan_seconds: 60,
  comment_large_thread_count: 200, quick_sync_budget_seconds: 120,
  comment_repair_interval_seconds: 900, comment_repair_budget_seconds: 300,
  comment_repair_no_progress_seconds: 60,
  comment_repair_backoff_after: 3, comment_repair_backoff_seconds: 7200, comment_repair_backoff_max_seconds: 86400,
  comment_repair_window_start: "00:00", comment_repair_window_end: "06:00" };
const view = () => ({ values: { ...defaults }, defaults, error_code: null, setting_source: "default" });
const clearRepair = { status: "ok", pending_articles: 0, cooling_articles: 0, archived_articles: 0, age_excluded_articles: 0,
  cooling: [], cooling_omitted: 0, next_eligible_at: null };
const coolingRepair = { status: "ok", pending_articles: 5, cooling_articles: 2, archived_articles: 7, age_excluded_articles: 11,
  cooling: [{ article_id: "article-123", cooldown_until: "2026-10-10T02:00:00Z", consecutive_no_yield: 4 }],
  cooling_omitted: 1, next_eligible_at: "2026-10-10T02:00:00Z" };
const backoffLabels = ["Pause an article after this many attempts without progress", "First pause before retrying that article (seconds)", "Longest pause before retrying that article (seconds)"];
const noProgressLabel = "Stop this run after no progress for this long (seconds; 0 = off)";
const commentAgeLabel = "Track comments for how many days after publication? (0 = no limit)";
let host: HTMLDivElement, root: Root;
const guard = vi.fn();
beforeEach(async () => {
  vi.useFakeTimers();
  await i18n.changeLanguage("en"); vi.clearAllMocks();
  api.getSAArticleAcquisitionSettings.mockReset().mockResolvedValue(view());
  api.getSABodyRecoveryStatus.mockReset().mockResolvedValue({ status: "ok", state: "not_started" });
  api.getSACommentRepairStatus.mockReset().mockResolvedValue(clearRepair);
  api.putSAArticleAcquisitionSettings.mockReset().mockImplementation(async (values) => ({ ...view(), values, setting_source: "profile" }));
});
afterEach(async () => { if (root) await act(async () => root.unmount()); host?.remove(); vi.useRealTimers(); vi.restoreAllMocks(); });
async function render() {
  host = document.createElement("div"); document.body.append(host); root = createRoot(host);
  await act(async () => root.render(<SAArticleAcquisitionSection onNavigationGuardChange={guard} />));
}
const button = (name: string) => host.querySelector<HTMLButtonElement>(`button[aria-label="${name}"]`)!;
it("does not expose the retired recent-comment retry control", async () => {
  await render();
  expect(host.querySelector('input[aria-label="Recent comments retry delay (seconds; 0 = no delay)"]')).toBeNull();
});
it.each([
  ["en", "Which articles should have their comments updated?"],
  ["zh-TW", "哪些文章要更新留言"],
])("names the holding filter exception in %s without changing settings", async (lang, name) => {
  await i18n.changeLanguage(lang);
  await render();
  const filter = host.querySelector(`select[aria-label="${name}"]`);
  const hint = host.querySelector("#" + filter?.getAttribute("aria-describedby"));
  expect(hint?.textContent).toContain("Alpha Picks");
  expect(hint?.textContent).toContain("30");
  expect(hint?.textContent).toContain(lang === "en" ? "regardless of holdings" : "不限持股");
  expect(api.putSAArticleAcquisitionSettings).not.toHaveBeenCalled();
});
it.each([
  ["en", "All Alpha Picks articles (including those without a ticker)", "Save article settings"],
  ["zh-TW", "所有 Alpha Picks 文章（含無股票代號）", "儲存文章設定"],
])("saves the explicit Alpha Picks-only scope without changing other settings in %s", async (lang, label, save) => {
  await i18n.changeLanguage(lang);
  const saved = { ...defaults, comment_scope: "tracked", comment_max_article_age_days: 30,
    comment_repair_interval_seconds: 28800, comment_repair_budget_seconds: 600 };
  api.getSAArticleAcquisitionSettings.mockResolvedValue({ ...view(), values: saved });
  await render();
  const filter = host.querySelector<HTMLSelectElement>('select[aria-describedby="sa-comment-scope-note"]')!;
  expect(filter.value).toBe("tracked");
  expect(Array.from(filter.options).map(o => o.value)).toEqual(["current", "tracked", "alpha_picks_only"]);
  expect(filter.options[2].textContent).toBe(label);
  await act(async () => { filter.value = "alpha_picks_only"; filter.dispatchEvent(new Event("change", { bubbles: true })); });
  expect(host.querySelector("#sa-comment-scope-note")?.textContent).toContain(lang === "en" ? "Other sources" : "其他來源");
  expect(api.putSAArticleAcquisitionSettings).not.toHaveBeenCalled();
  await act(async () => button(save).click());
  expect(api.putSAArticleAcquisitionSettings).toHaveBeenCalledExactlyOnceWith({ ...saved, comment_scope: "alpha_picks_only" });
  expect(filter.value).toBe("alpha_picks_only");
});
async function input(label: string, value: string) {
  const node = host.querySelector<HTMLInputElement>(`input[aria-label="${label}"]`)!;
  expect(node, `Missing settings control: ${label}`).not.toBeNull();
  await act(async () => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(node, value); node.dispatchEvent(new Event("input", { bubbles: true })); });
}
it("shows browser timezone and saves repair zero settings and a midnight window", async () => {
  await render();
  expect(host.textContent).toContain(Intl.DateTimeFormat().resolvedOptions().timeZone);
  await input("Treat a thread as large at this many comments (0 = off)", "0");
  await input("Time limit for the whole quick sync (seconds; 0 = no limit)", "0");
  await input("Minimum time between automatic backfills (seconds; 0 = off)", "0");
  await input("Time limit per comment backfill (seconds; 0 = manual only)", "0");
  await input("Daily start time for automatic backfills", "22:30");
  await input("Daily end time for automatic backfills", "05:45");
  await act(async () => button("Save article settings").click());
  expect(api.putSAArticleAcquisitionSettings).toHaveBeenLastCalledWith({ ...defaults,
    comment_large_thread_count: 0, quick_sync_budget_seconds: 0,
    comment_repair_interval_seconds: 0, comment_repair_budget_seconds: 0,
    comment_repair_window_start: "22:30", comment_repair_window_end: "05:45" });
});
it.each(["Treat a thread as large at this many comments (0 = off)", "Time limit for the whole quick sync (seconds; 0 = no limit)",
  "Minimum time between automatic backfills (seconds; 0 = off)", "Time limit per comment backfill (seconds; 0 = manual only)"])(
  "rejects fractional, negative, empty and unsafe values for %s", async label => {
    await render();
    for (const value of ["1.5", "-1", "", "9007199254740992"]) {
      await input(label, value);
      expect(button("Save article settings").disabled).toBe(true);
    }
    await input(label, "9007199254740991");
    expect(button("Save article settings").disabled).toBe(false);
  });
it("rejects missing or noncanonical repair times and accepts an all-day window", async () => {
  await render();
  await input("Daily start time for automatic backfills", "");
  expect(button("Save article settings").disabled).toBe(true);
  await input("Daily start time for automatic backfills", "12:00:30");
  expect(button("Save article settings").disabled).toBe(true);
  await input("Daily start time for automatic backfills", "06:00");
  await act(async () => button("Save article settings").click());
  expect(api.putSAArticleAcquisitionSettings).toHaveBeenLastCalledWith({ ...defaults, comment_repair_window_start: "06:00" });
});
it("loads without starting collection, preserves zero, saves and undoes a draft", async () => {
  await render();
  expect(host.textContent).toContain("Article and comment capture");
  expect(host.querySelector<HTMLInputElement>('input[aria-label="Article texts per backfill run (0 = no limit)"]')?.value).toBe("0");
  expect(api.putSAArticleAcquisitionSettings).not.toHaveBeenCalled();
  await input("Article texts per backfill run (0 = no limit)", "128");
  expect(guard).toHaveBeenLastCalledWith(expect.objectContaining({ dirty: true }));
  await act(async () => button("Undo article settings").click());
  expect(host.querySelector<HTMLInputElement>('input[type="number"]')?.value).toBe("0");
  await input("Look back this many days for missing article text (0 = no limit)", "3650");
  await act(async () => button("Save article settings").click());
  expect(api.putSAArticleAcquisitionSettings).toHaveBeenLastCalledWith({ ...defaults, body_lookback_days: 3650 });
  expect(guard).toHaveBeenLastCalledWith(expect.objectContaining({ dirty: false }));
});
it("invalid saved values are blocked until defaults are explicitly chosen", async () => {
  api.getSAArticleAcquisitionSettings.mockResolvedValue({ ...view(), values: null, error_code: "sa_article_settings_invalid" });
  await render();
  expect(host.textContent).toContain("Saved article settings are invalid");
  expect(host.querySelector("fieldset")?.disabled).toBe(true);
  expect(button("Save article settings").disabled).toBe(true);
  await act(async () => button("Use default article settings").click());
  await act(async () => button("Save article settings").click());
  expect(api.putSAArticleAcquisitionSettings).toHaveBeenCalledWith(defaults);
});
it("failed saves keep the draft and do not falsely report success", async () => {
  api.putSAArticleAcquisitionSettings.mockRejectedValue(new Error("private server internals"));
  await render(); await input("Article texts per backfill run (0 = no limit)", "9");
  await act(async () => button("Save article settings").click());
  expect(host.textContent).toContain("Article settings could not be saved");
  expect(host.textContent).not.toContain("private server internals");
  expect(host.querySelector<HTMLInputElement>('input[type="number"]')?.value).toBe("9");
  expect(button("Save article settings").disabled).toBe(false);
});
it("blocked reads are unavailable and never replaced with default values", async () => {
  api.getSAArticleAcquisitionSettings.mockRejectedValue(new Error("unavailable"));
  await render(); expect(host.textContent).toContain("Article settings unavailable");
  expect(host.querySelectorAll("input")).toHaveLength(0);
  expect(api.putSAArticleAcquisitionSettings).not.toHaveBeenCalled();
});
it("shows durable counts and pacing without inventing a completion estimate", async () => {
  api.getSABodyRecoveryStatus.mockResolvedValue({ status: "ok", state: "waiting", counts: { selected: 128, saved: 8, failed: 2, skipped: 3, pending: 115 },
    reason_code: "site_pacing", next_eligible_at: "2026-09-29T05:01:00+00:00" });
  await render(); expect(host.textContent).toContain("128 selected"); expect(host.textContent).toContain("115 pending");
  expect(host.textContent).toContain("Next eligible"); expect(host.querySelector("progress")?.max).toBe(128);
  expect(host.textContent).not.toMatch(/estimated|\bETA\b/i);
});
it.each([
  ["zh-TW", ["補抓文章正文", "例行更新留言", "補抓沒讀完的留言"], "第 31 天", "8 小時", "10 分鐘", "不限時"],
  ["en", ["Missing article text", "Routine comment updates", "Unfinished comment threads"], "day 31", "8 hours", "10 minutes", "no time limit"],
] as const)("explains publication age and keeps frequency separate from per-run time in %s", async (locale, groups, day, hours, minutes, zero) => {
  await i18n.changeLanguage(locale);
  const saved = { ...defaults, comment_max_article_age_days: 30, comment_repair_interval_seconds: 28800,
    comment_repair_budget_seconds: 600 };
  api.getSAArticleAcquisitionSettings.mockResolvedValue({ ...view(), values: saved });
  await render();
  expect([...host.querySelectorAll(".sa-article-fields legend")].map(x => x.textContent)).toEqual(groups);
  const field = (id: string) => host.querySelector<HTMLInputElement>(`input[aria-describedby="${id}"]`)!;
  const note = (id: string) => host.querySelector("#" + id)?.textContent;
  expect(field("sa-comment-age-note").value).toBe("30");
  expect(note("sa-comment-age-note")).toContain(day);
  expect(field("sa-comment-interval-note").value).toBe("28800");
  expect(note("sa-comment-interval-note")).toContain(hours);
  expect(field("sa-comment-budget-note").value).toBe("600");
  expect(note("sa-comment-budget-note")).toContain(minutes);
  expect(api.putSAArticleAcquisitionSettings).not.toHaveBeenCalled();
  await input(field("sa-comment-budget-note").getAttribute("aria-label")!, "0");
  expect(note("sa-comment-budget-note")).toContain(zero);
  expect(note("sa-comment-interval-note")).toContain(hours);
  await act(async () => host.querySelector<HTMLButtonElement>(".data-route-actions button:nth-child(2)")!.click());
  expect(api.putSAArticleAcquisitionSettings).toHaveBeenLastCalledWith({ ...saved, comment_repair_budget_seconds: 0 });
});

it("does not allow fractional or unsafe limits", async () => {
  await render(); await input("Article texts per backfill run (0 = no limit)", "1.5");
  expect(button("Save article settings").disabled).toBe(true);
  expect(api.putSAArticleAcquisitionSettings).not.toHaveBeenCalled();
});
it("roundtrips unlimited item failures and an explicit retry delay", async () => {
  await render();
  await input("Stop after this many failed attempts per article (0 = no limit)", "0");
  await input("Wait before retrying the article text (seconds)", "37");
  await act(async () => button("Save article settings").click());
  expect(api.putSAArticleAcquisitionSettings).toHaveBeenLastCalledWith({ ...defaults, body_max_failures_per_item: 0, body_retry_delay_seconds: 37 });
  await input("Wait before retrying the article text (seconds)", "0");
  expect(button("Save article settings").disabled).toBe(true);
});
it("saves recent comment budgets without starting or cancelling collection", async () => {
  await render();
  await input("Time limit per article for scanning recent comments (seconds; 0 = no limit)", "0");
  await act(async () => button("Save article settings").click());
  expect(api.putSAArticleAcquisitionSettings).toHaveBeenLastCalledWith({ ...defaults,
    comment_recent_scan_seconds: 0 });
  expect(api.putSAArticleAcquisitionSettings.mock.lastCall?.[0]).not.toHaveProperty("comment_recent_retry_seconds");
  await input("Time limit per article for scanning recent comments (seconds; 0 = no limit)", "1.5");
  expect(button("Save article settings").disabled).toBe(true);
});

it("loads the comment capture age default with whole-day bounds", async () => {
  await render();
  const field = host.querySelector<HTMLInputElement>(`input[aria-label="${commentAgeLabel}"]`);
  expect(field?.value).toBe("60");
  expect(field?.min).toBe("0"); expect(field?.max).toBe("3650"); expect(field?.step).toBe("1");
  expect(api.putSAArticleAcquisitionSettings).not.toHaveBeenCalled();
});

it("saves zero and bounded comment capture ages without changing other saved settings", async () => {
  const saved = { ...defaults, max_articles_per_job: 128, body_lookback_days: 365, body_scope: "current", comment_scope: "tracked",
    body_max_failures_per_item: 0, body_retry_delay_seconds: 37, comment_recent_scan_seconds: 90,
    comment_large_thread_count: 400, quick_sync_budget_seconds: 240, comment_repair_interval_seconds: 1800,
    comment_repair_budget_seconds: 600, comment_repair_no_progress_seconds: 120, comment_repair_backoff_after: 5,
    comment_repair_backoff_seconds: 1800, comment_repair_backoff_max_seconds: 14400,
    comment_repair_window_start: "22:30", comment_repair_window_end: "05:45" };
  api.getSAArticleAcquisitionSettings.mockResolvedValue({ ...view(), values: saved });
  await render();
  for (const value of [0, 1, 3650]) {
    await input(commentAgeLabel, String(value));
    expect(button("Save article settings").disabled).toBe(false);
    await act(async () => button("Save article settings").click());
    expect(api.putSAArticleAcquisitionSettings).toHaveBeenLastCalledWith({ ...saved, comment_max_article_age_days: value });
    expect(host.querySelector<HTMLInputElement>(`input[aria-label="${commentAgeLabel}"]`)?.value).toBe(String(value));
    expect(guard).toHaveBeenLastCalledWith(expect.objectContaining({ dirty: false }));
  }
});

it("blocks invalid comment capture ages from being saved", async () => {
  await render();
  for (const value of ["-1", "1.5", "3651", "", "true", "false", "9007199254740992"]) {
    await input(commentAgeLabel, value);
    expect(button("Save article settings").disabled, value).toBe(true);
    await act(async () => button("Save article settings").click());
    expect(api.putSAArticleAcquisitionSettings).not.toHaveBeenCalled();
  }
});

it.each([true, false, -1, 1.5, 3651])("does not save an invalid loaded comment capture age: %j", async value => {
  api.getSAArticleAcquisitionSettings.mockResolvedValue({ ...view(), values: { ...defaults, comment_max_article_age_days: value } });
  await render();
  await input("Article texts per backfill run (0 = no limit)", "128");
  expect(button("Save article settings").disabled).toBe(true);
  await act(async () => button("Save article settings").click());
  expect(api.putSAArticleAcquisitionSettings).not.toHaveBeenCalled();
});

it("undoes the comment capture age draft and restores 60 days with defaults", async () => {
  api.getSAArticleAcquisitionSettings.mockResolvedValue({ ...view(), values: { ...defaults, comment_max_article_age_days: 180 } });
  await render();
  const field = host.querySelector<HTMLInputElement>(`input[aria-label="${commentAgeLabel}"]`);
  expect(field?.value).toBe("180");
  await input(commentAgeLabel, "30");
  expect(guard).toHaveBeenLastCalledWith(expect.objectContaining({ dirty: true }));
  await act(async () => button("Undo article settings").click());
  expect(field?.value).toBe("180");
  await act(async () => button("Use default article settings").click());
  expect(field?.value).toBe("60");
  await act(async () => button("Save article settings").click());
  expect(api.putSAArticleAcquisitionSettings).toHaveBeenLastCalledWith(defaults);
});

it("keeps a failed comment capture age draft for retry and undo", async () => {
  api.putSAArticleAcquisitionSettings.mockRejectedValue(new Error("private server internals"));
  await render();
  await input(commentAgeLabel, "0");
  await act(async () => button("Save article settings").click());
  expect(host.textContent).toContain("Article settings could not be saved");
  expect(host.textContent).not.toContain("private server internals");
  expect(host.querySelector<HTMLInputElement>(`input[aria-label="${commentAgeLabel}"]`)?.value).toBe("0");
  expect(button("Save article settings").disabled).toBe(false);
  expect(guard).toHaveBeenLastCalledWith(expect.objectContaining({ dirty: true, busy: false }));
  await act(async () => button("Undo article settings").click());
  expect(host.querySelector<HTMLInputElement>(`input[aria-label="${commentAgeLabel}"]`)?.value).toBe("60");
  expect(host.textContent).not.toContain("Article settings could not be saved");
});

it("loads the repair no-progress default and saves disabled or bounded numeric limits", async () => {
  await render();
  const field = host.querySelector<HTMLInputElement>(`input[aria-label="${noProgressLabel}"]`);
  expect(field?.value).toBe("60");
  expect(field?.min).toBe("0"); expect(field?.max).toBe("3600"); expect(field?.step).toBe("1");
  expect(api.putSAArticleAcquisitionSettings).not.toHaveBeenCalled();
  for (const value of [0, 30, 120, 3600]) {
    await input(noProgressLabel, String(value));
    expect(button("Save article settings").disabled).toBe(false);
    await act(async () => button("Save article settings").click());
    expect(api.putSAArticleAcquisitionSettings).toHaveBeenLastCalledWith({ ...defaults, comment_repair_no_progress_seconds: value });
    expect(field?.value).toBe(String(value));
    expect(guard).toHaveBeenLastCalledWith(expect.objectContaining({ dirty: false }));
  }
});

it("rejects repair no-progress limits outside zero or whole seconds from 30 to 3600", async () => {
  await render();
  for (const value of ["1", "29", "3601", "-1", "30.5", "", "9007199254740992"]) {
    await input(noProgressLabel, value);
    expect(button("Save article settings").disabled, value).toBe(true);
    await act(async () => button("Save article settings").click());
    expect(api.putSAArticleAcquisitionSettings).not.toHaveBeenCalled();
  }
});

it("restores the saved repair no-progress limit with undo and the backend default with defaults", async () => {
  api.getSAArticleAcquisitionSettings.mockResolvedValue({ ...view(), values: { ...defaults, comment_repair_no_progress_seconds: 120 } });
  await render();
  const field = host.querySelector<HTMLInputElement>(`input[aria-label="${noProgressLabel}"]`);
  expect(field?.value).toBe("120");
  await input(noProgressLabel, "300");
  expect(guard).toHaveBeenLastCalledWith(expect.objectContaining({ dirty: true }));
  await act(async () => button("Undo article settings").click());
  expect(field?.value).toBe("120");
  await act(async () => button("Use default article settings").click());
  expect(field?.value).toBe("60");
  await act(async () => button("Save article settings").click());
  expect(api.putSAArticleAcquisitionSettings).toHaveBeenLastCalledWith(defaults);
});

it("loads backoff defaults and saves edits as required numeric settings", async () => {
  await render();
  for (const [index, value] of ["3", "7200", "86400"].entries()) {
    expect(host.querySelector<HTMLInputElement>(`input[aria-label="${backoffLabels[index]}"]`)?.value).toBe(value);
  }
  await input(backoffLabels[0], "5");
  await input(backoffLabels[1], "1800");
  await input(backoffLabels[2], "14400");
  await act(async () => button("Save article settings").click());
  expect(api.putSAArticleAcquisitionSettings).toHaveBeenLastCalledWith({ ...defaults,
    comment_repair_backoff_after: 5, comment_repair_backoff_seconds: 1800, comment_repair_backoff_max_seconds: 14400 });
  expect(guard).toHaveBeenLastCalledWith(expect.objectContaining({ dirty: false }));
});

it.each([[backoffLabels[0], 100], [backoffLabels[1], 604800], [backoffLabels[2], 604800]] as const)(
  "enforces positive integer bounds for %s", async (label, max) => {
    await render();
    await input(backoffLabels[1], "1");
    await input(backoffLabels[2], "604800");
    const field = host.querySelector<HTMLInputElement>(`input[aria-label="${label}"]`)!;
    expect(field.min).toBe("1"); expect(field.max).toBe(String(max)); expect(field.step).toBe("1");
    for (const value of ["0", "-1", "1.5", "", String(max + 1), "9007199254740992"]) {
      await input(label, value);
      expect(button("Save article settings").disabled, value).toBe(true);
      await act(async () => button("Save article settings").click());
      expect(api.putSAArticleAcquisitionSettings).not.toHaveBeenCalled();
    }
    for (const value of ["1", String(max)]) {
      await input(label, value);
      expect(button("Save article settings").disabled, value).toBe(false);
    }
  });

it("rejects a maximum backoff below the base and accepts equality", async () => {
  await render();
  await input(backoffLabels[2], "7199");
  expect(button("Save article settings").disabled).toBe(true);
  await input(backoffLabels[2], "7200");
  expect(button("Save article settings").disabled).toBe(false);
  await input(backoffLabels[1], "7201");
  expect(button("Save article settings").disabled).toBe(true);
});

it("restores saved backoff with undo and backend defaults with defaults", async () => {
  api.getSAArticleAcquisitionSettings.mockResolvedValue({ ...view(), values: { ...defaults, comment_repair_backoff_after: 8 } });
  await render();
  await input(backoffLabels[0], "9");
  await act(async () => button("Undo article settings").click());
  expect(host.querySelector<HTMLInputElement>(`input[aria-label="${backoffLabels[0]}"]`)?.value).toBe("8");
  await act(async () => button("Use default article settings").click());
  expect(host.querySelector<HTMLInputElement>(`input[aria-label="${backoffLabels[0]}"]`)?.value).toBe("3");
  await act(async () => button("Save article settings").click());
  expect(api.putSAArticleAcquisitionSettings).toHaveBeenLastCalledWith(defaults);
});

const repairStatus = () => host.querySelector<HTMLElement>('[role="status"][aria-label="Comment backfill progress"]');
it("shows cooling articles as pending until their eligibility time, never completed", async () => {
  api.getSACommentRepairStatus.mockResolvedValue(coolingRepair);
  api.getSABodyRecoveryStatus.mockResolvedValue({ status: "ok", state: "complete" });
  await render();
  const status = repairStatus();
  expect(status?.textContent).toContain("5 pending");
  expect(status?.textContent).toContain("2 paused");
  expect(status?.textContent).toContain("Archived and excluded: 7");
  expect(status?.textContent).toContain("Excluded by publication date: 11");
  expect(status?.textContent).toContain("article-123");
  expect(status?.textContent).toContain("Pending; paused until");
  expect(status?.textContent).toContain(new Date(coolingRepair.cooling[0].cooldown_until).toLocaleString("en"));
  expect(status?.textContent).toContain("4 consecutive attempts without progress");
  expect(status?.textContent).toContain("1 more paused article");
  expect(status?.textContent).toContain("Next eligible:");
  expect(status?.textContent).not.toMatch(/complete|success|\bETA\b/i);
  expect(status?.querySelector("progress")).toBeNull();
  expect(api.putSAArticleAcquisitionSettings).not.toHaveBeenCalled();
});

it("shows exclusions even with no pending comments and no age cap, without claiming completion", async () => {
  api.getSAArticleAcquisitionSettings.mockResolvedValue({ ...view(), values: { ...defaults, comment_max_article_age_days: 0 } });
  api.getSACommentRepairStatus.mockResolvedValue({ ...clearRepair, archived_articles: 7, age_excluded_articles: 11 });
  await render();
  const status = repairStatus();
  expect(status?.textContent).toContain("0 pending, including 0 paused");
  expect(status?.textContent).toContain("Archived and excluded: 7");
  expect(status?.textContent).toContain("Excluded by publication date: 11");
  expect(status?.textContent).not.toMatch(/complete|success|Next eligible|older than|over 60/i);
  expect(status?.querySelector("progress")).toBeNull();
});

it("localizes backoff controls and pending cooling status in Traditional Chinese", async () => {
  await i18n.changeLanguage("zh-TW");
  api.getSACommentRepairStatus.mockResolvedValue(coolingRepair);
  await render();
  for (const label of ["文章發表後，最多追蹤留言幾天？（0 不限）", "多久沒有新進展就停止這次補抓（秒；0 停用此條件）", "同一篇連續幾次沒有進展就暫緩補抓", "首次暫緩後，等多久再試（秒）", "同一篇文章最長暫緩多久（秒）"]) {
    expect(host.querySelector(`input[aria-label="${label}"]`)).not.toBeNull();
  }
  const status = host.querySelector('[role="status"][aria-label="留言補抓進度"]');
  expect(status?.textContent).toContain("5 篇待補");
  expect(status?.textContent).toContain("2 篇暫緩");
  expect(status?.textContent).toContain("已封存，不再補抓：7 篇");
  expect(status?.textContent).toContain("因發表日期不符而排除：11 篇");
  expect(status?.textContent).toContain("待補，暫緩至");
  expect(status?.textContent).toContain("連續 4 次補抓沒有進展");
  expect(status?.textContent).toContain("另有 1 篇暫緩補抓");
  expect(status?.textContent).not.toContain("完成");
});

it("keeps loading distinct from a verified zero-pending response", async () => {
  let resolve!: (value: typeof clearRepair) => void;
  api.getSACommentRepairStatus.mockReturnValue(new Promise(done => { resolve = done; }));
  await render();
  expect(repairStatus()?.textContent).toContain("Loading");
  expect(repairStatus()?.textContent).not.toContain("0 pending");
  await act(async () => resolve(clearRepair));
  expect(repairStatus()?.textContent).toContain("0 pending");
  expect(repairStatus()?.textContent).toContain("0 paused");
  expect(repairStatus()?.textContent).toContain("Archived and excluded: 0");
  expect(repairStatus()?.textContent).toContain("Excluded by publication date: 0");
  expect(repairStatus()?.textContent).not.toMatch(/complete|Next eligible/i);
});

it("reports failed comment status separately and recovers on the existing refresh action", async () => {
  api.getSACommentRepairStatus.mockRejectedValue(new Error("private server internals"));
  await render();
  expect(repairStatus()?.textContent).toContain("Comment backfill status unavailable");
  expect(repairStatus()?.textContent).not.toContain("0 pending");
  expect(host.textContent).not.toContain("private server internals");
  expect(host.querySelector("fieldset")?.disabled).toBe(false);
  api.getSACommentRepairStatus.mockResolvedValue(coolingRepair);
  api.getSABodyRecoveryStatus.mockRejectedValue(new Error("unavailable"));
  await act(async () => button("Refresh article settings and progress").click());
  expect(repairStatus()?.textContent).toContain("5 pending");
  expect(repairStatus()?.textContent).not.toContain("unavailable");
  expect(host.textContent).toContain("Body repair status unavailable");
});

it("polls comment status without overwriting a settings draft and clears stale counts on failure", async () => {
  api.getSACommentRepairStatus.mockResolvedValue(coolingRepair);
  await render();
  await input("Article texts per backfill run (0 = no limit)", "42");
  api.getSACommentRepairStatus.mockRejectedValue(new Error("offline"));
  await act(async () => vi.advanceTimersByTimeAsync(60_000));
  expect(repairStatus()?.textContent).toContain("Comment backfill status unavailable");
  expect(repairStatus()?.textContent).not.toMatch(/5 pending|0 pending|article-123/);
  api.getSACommentRepairStatus.mockResolvedValue(clearRepair);
  await act(async () => vi.advanceTimersByTimeAsync(60_000));
  expect(repairStatus()?.textContent).toContain("0 pending");
  expect(host.querySelector<HTMLInputElement>('input[aria-label="Article texts per backfill run (0 = no limit)"]')?.value).toBe("42");
  expect(api.getSAArticleAcquisitionSettings).toHaveBeenCalledTimes(1);
  expect(button("Refresh article settings and progress").disabled).toBe(true);
  expect(guard).toHaveBeenLastCalledWith(expect.objectContaining({ dirty: true }));
});

it("pauses hidden polling, refreshes on focus, and does not overlap reads or poll after unmount", async () => {
  const visibility = vi.spyOn(document, "visibilityState", "get").mockReturnValue("visible");
  let resolve!: (value: typeof clearRepair) => void;
  api.getSACommentRepairStatus.mockReturnValueOnce(new Promise(done => { resolve = done; }));
  await render();
  await act(async () => {
    window.dispatchEvent(new Event("focus"));
    button("Refresh article settings and progress").click();
    await vi.advanceTimersByTimeAsync(120_000);
  });
  expect(api.getSACommentRepairStatus).toHaveBeenCalledTimes(1);
  await act(async () => resolve(clearRepair));
  visibility.mockReturnValue("hidden");
  await act(async () => vi.advanceTimersByTimeAsync(60_000));
  expect(api.getSACommentRepairStatus).toHaveBeenCalledTimes(1);
  visibility.mockReturnValue("visible");
  await act(async () => document.dispatchEvent(new Event("visibilitychange")));
  expect(api.getSACommentRepairStatus).toHaveBeenCalledTimes(2);
  await act(async () => window.dispatchEvent(new Event("focus")));
  expect(api.getSACommentRepairStatus).toHaveBeenCalledTimes(3);
  await act(async () => root.unmount());
  await act(async () => {
    window.dispatchEvent(new Event("focus"));
    document.dispatchEvent(new Event("visibilitychange"));
    await vi.advanceTimersByTimeAsync(60_000);
  });
  expect(api.getSACommentRepairStatus).toHaveBeenCalledTimes(3);
});
