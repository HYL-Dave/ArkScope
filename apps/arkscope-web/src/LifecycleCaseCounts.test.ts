/** @vitest-environment jsdom */
import { afterEach, expect, it, vi } from "vitest";
import { getSecurityLifecycleCaseCounts } from "./api";

afterEach(() => vi.unstubAllGlobals());

function serve(body: unknown) {
  const fetch = vi.fn().mockResolvedValue(Response.json(body));
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

it("reads the two independent settings counts from the counts endpoint", async () => {
  const fetch = serve({ count: 0, data_integrity: { source_missing_count: 2 }, cases: ["unused"] });
  expect(await getSecurityLifecycleCaseCounts()).toEqual({ count: 0, data_integrity: { source_missing_count: 2 } });
  expect(String(fetch.mock.calls[0][0])).toMatch(/\/security-lifecycle\/case-counts$/);
});

it.each([
  { count: 1 },
  { count: "1", data_integrity: { source_missing_count: 0 } },
  { count: 1, data_integrity: { source_missing_count: -1 } },
])("does not report healthy zero counts for malformed data", async (body) => {
  serve(body);
  await expect(getSecurityLifecycleCaseCounts()).rejects.toThrow("security_lifecycle_case_contract");
});
