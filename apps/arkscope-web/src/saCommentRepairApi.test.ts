/** @vitest-environment jsdom */
import { afterEach, expect, it, vi } from "vitest";
import * as api from "./api";

const clear = { status: "ok", pending_articles: 0, cooling_articles: 0, archived_articles: 0, age_excluded_articles: 0,
  cooling: [], cooling_omitted: 0, next_eligible_at: null };
const cooling = { status: "ok", pending_articles: 5, cooling_articles: 2, archived_articles: 7, age_excluded_articles: 11,
  cooling: [{ article_id: "123", cooldown_until: "2026-10-10T02:00:00Z", consecutive_no_yield: 4 }],
  cooling_omitted: 1, next_eligible_at: "2026-10-10T02:00:00Z" };
const response = (body: unknown, status = 200) => new Response(JSON.stringify(body), {
  status, headers: { "content-type": "application/json" },
});
afterEach(() => vi.unstubAllGlobals());

it("reads projected comment-repair status without a mutation or query payload", async () => {
  const fetch = vi.fn().mockResolvedValue(response(cooling));
  vi.stubGlobal("fetch", fetch);
  expect(typeof api.getSACommentRepairStatus).toBe("function");
  await expect(api.getSACommentRepairStatus()).resolves.toEqual(cooling);
  expect(fetch).toHaveBeenCalledTimes(1);
  const [url, init] = fetch.mock.calls[0];
  expect(new URL(url).pathname).toBe("/sa/comment-repair-status");
  expect(new URL(url).search).toBe("");
  expect(init.method ?? "GET").toBe("GET");
  expect(init.body).toBeUndefined();
});

it("accepts explicit zero counts and null eligibility without fabricating completion", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response(clear)));
  await expect(api.getSACommentRepairStatus()).resolves.toEqual(clear);
});

it.each([
  { archived_articles: undefined, age_excluded_articles: undefined, archived: 0, ageExcluded: 0 },
  { archived_articles: 7, age_excluded_articles: undefined, archived: 7, ageExcluded: 0 },
  { archived_articles: undefined, age_excluded_articles: 11, archived: 0, ageExcluded: 11 },
])("defaults only absent exclusion counts for an older backend: %j", async ({ archived_articles, age_excluded_articles, archived, ageExcluded }) => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response({ ...cooling, archived_articles, age_excluded_articles })));
  await expect(api.getSACommentRepairStatus()).resolves.toEqual({ ...cooling, archived_articles: archived, age_excluded_articles: ageExcluded });
});

it("preserves excluded retained-article counts without pending or cooling rows", async () => {
  const excluded = { ...clear, archived_articles: 7, age_excluded_articles: 11 };
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response(excluded)));
  await expect(api.getSACommentRepairStatus()).resolves.toEqual(excluded);
});

it.each(["archived_articles", "age_excluded_articles"])("rejects invalid %s rather than treating it as zero", async field => {
  for (const value of [-1, 0.5, true, false, "0", null, {}, [], Number.MAX_SAFE_INTEGER + 1]) {
    vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response({ ...clear, [field]: value })));
    await expect(api.getSACommentRepairStatus(), `${field}: ${JSON.stringify(value)}`).rejects.toThrow("Invalid comment repair status");
  }
});

it("rejects an unavailable endpoint instead of inventing an empty repair queue", async () => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response({ detail: "unavailable" }, 503)));
  await expect(api.getSACommentRepairStatus()).rejects.toMatchObject({ status: 503, path: "/sa/comment-repair-status" });
});

it.each([
  null, {}, { status: "error" }, { ...clear, pending_articles: undefined },
  { ...clear, pending_articles: -1 }, { ...clear, cooling_articles: "0" },
  { ...clear, cooling: null }, { ...clear, cooling_omitted: 0.5 },
  { ...clear, next_eligible_at: "not a date" },
  { ...cooling, cooling: [{ ...cooling.cooling[0], cooldown_until: null }] },
  { ...cooling, cooling: [{ ...cooling.cooling[0], consecutive_no_yield: -1 }] },
  { ...cooling, cooling: [{ ...cooling.cooling[0], article_id: 123 }] },
])("rejects malformed status rather than displaying false counts: %j", async body => {
  vi.stubGlobal("fetch", vi.fn().mockResolvedValue(response(body)));
  await expect(api.getSACommentRepairStatus()).rejects.toThrow();
});
