/** @vitest-environment jsdom */
import { afterEach, expect, it, vi } from "vitest";
import * as api from "./api";
import { saOriginalUrl, saSourceUrl } from "./saSourceUrl";

afterEach(() => vi.unstubAllGlobals());

function transport(body: unknown = {}) {
  const fetch = vi.fn<typeof globalThis.fetch>().mockImplementation(async () => new Response(JSON.stringify(body), {
    headers: { "content-type": "application/json" },
  }));
  vi.stubGlobal("fetch", fetch);
  return fetch;
}

it("retains every evidence and section continuation without provider requests", async () => {
  const fetch = transport();
  await api.getSAArticleResearch({ level: "stock", target_key: "OLD", identity_id: "canonical", period_id: "p1" },
    { section: "incidental", q: "保留", offset: 4, limit: 2, snapshot_id: "snapshot", published_from: "2026-10-01" });
  const first = new URL(fetch.mock.calls[0][0] as string);
  expect(first.pathname).toBe("/sa/holding-periods/p1/research");
  expect(Object.fromEntries(first.searchParams)).toEqual({ section: "incidental", q: "保留", offset: "4", limit: "2", snapshot_id: "snapshot", published_from: "2026-10-01" });
  await api.getSAArticleReviewEvidence("decision", { offset: 2, limit: 1, text_offset: 1000, text_limit: 500, snapshot_id: "evidence-snapshot" });
  const second = new URL(fetch.mock.calls[1][0] as string);
  expect(second.pathname).toBe("/sa/article-review/decisions/decision/evidence");
  expect(second.searchParams.get("text_offset")).toBe("1000");
  expect(fetch.mock.calls.every(([, options]) => !options?.method || options.method === "GET")).toBe(true);
});

it("reads the entire local article without combining different captures or counting a surrogate pair twice", async () => {
  let changed=false;
  const fetch=transport().mockImplementation(async url=>{
    const u=new URL(String(url));
    expect(u.pathname).toBe("/sa/articles/a1");
    const more=u.searchParams.get("body_offset")==="2";
    if(more) expect(u.searchParams.get("snapshot_id")).toBe("old");
    return new Response(JSON.stringify({status:"ok",article_id:"a1",body_sha256:"a".repeat(64),
      snapshot_id:more && changed ? "new" : "old",body_markdown:more ? "尾" : "𠀀首",
      pagination:{body_offset:more?2:0,body_characters:more?1:2,total_body_characters:3,next_body_offset:more?null:2}}));
  });
  expect((await api.getSASavedArticle("a1")).body_markdown).toBe("𠀀首尾");
  changed=true; await expect(api.getSASavedArticle("a1")).rejects.toThrow("sa_article_snapshot_changed");
  expect(fetch.mock.calls).toHaveLength(4);
});

it("does not infer a canonical identity from the requested ticker", async () => {
  transport({targets:[]});
  expect(await api.getSAStockResearchTargets("NEW")).toEqual([]);
  const target={level:"stock",target_key:"OLD",identity_id:"stable",period_id:"period"};
  const fetch=transport({targets:[target]});
  expect(await api.getSAStockResearchTargets("NEW")).toEqual([target]);
  expect(String(fetch.mock.calls[0][0])).toContain("/sa/research-targets?symbol=NEW");
});

it("resolves retained source paths at SA, never at the sidecar", () => {
  expect(saOriginalUrl("/article/123-example")).toBe("https://seekingalpha.com/article/123-example");
  expect(saSourceUrl("/article/123-example")).toBeNull();
  for (const url of ["//elsewhere.test/a","/\\\\elsewhere.test/a","file:///private","http://127.0.0.1/private"]) {
    expect(saOriginalUrl(url)).toBeNull();
  }
});

it("requires a pixel digest and rejects arbitrary asset URLs before fetch", async () => {
  const fetch = transport();
  await expect(api.getSAArticleReviewAsset("https://outside.invalid/image.png", "decision")).rejects.toThrow();
  expect(fetch).not.toHaveBeenCalled();
});
