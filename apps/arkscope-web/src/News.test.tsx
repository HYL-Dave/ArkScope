/** @vitest-environment jsdom */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import React, { act } from "react";
import { createRoot } from "react-dom/client";
import i18n from "i18next";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type {
  NewsFeedItem,
  NewsFeedResponse,
  SAArticleAssociation,
  SAFeedResponse,
} from "./api";
import type { NavigationTarget } from "./shell/navigation";

const apiMocks = vi.hoisted(() => ({
  getNewsFeed: vi.fn(),
  getSAFeed: vi.fn(),
  getSASavedMarketNews: vi.fn(), getSavedProviderNews: vi.fn(), saReaderVersions: vi.fn(), previewSAReaderVersion:vi.fn(), confirmSAReaderVersion:vi.fn(),
  getSASavedArticle: vi.fn(),
  getSAArticleResearch: vi.fn(),
  getSAArticleReviewCapabilities: vi.fn(),
  getSAArticleReviewSelection: vi.fn(),
  getSAArticleReviewBatches: vi.fn(),
  preflightSAArticleReview: vi.fn(),
  startSAArticleReview: vi.fn(),
}));

vi.mock("./api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./api")>();
  return {
    ...actual,
    ...apiMocks,
  };
});

import { NewsView } from "./News";

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean })
  .IS_REACT_ACT_ENVIRONMENT = true;

const MARKET_TITLE = "SOURCE Market headline / 保留 <keep>";
const MARKET_BODY = "SOURCE Market body / 原文 <keep>";
const MARKET_PUBLISHER = "Provider A / 原值";
const SA_TITLE = "SOURCE Seeking Alpha analysis / 保留 <keep>";
const SA_SNIPPET = "SOURCE SA snippet / 原文 <keep>";
const RAW_ERROR = "RAW backend failure token=secret news";
const RAW_DIAGNOSTIC = "Authorization: Bearer sk-private\nTraceback /srv/private.py:42";

let root: ReturnType<typeof createRoot> | null = null;
let host: HTMLDivElement | null = null;

const marketRows: NewsFeedItem[] = [
  {
    capture_id:"1-sample",
    published_at: "2026-07-17T04:00:00Z",
    ticker: "FULL",
    title: MARKET_TITLE,
    url: "https://example.test/full",
    publisher: MARKET_PUBLISHER,
    source: "ibkr",
    description: MARKET_BODY,
    content_availability: "full",
    content_recovery: null,
  },
  {
    published_at: "2026-07-17T03:00:00Z",
    ticker: "RETRY",
    title: "Retryable headline",
    url: "https://example.test/retry",
    publisher: "Provider B",
    source: "ibkr",
    description: null,
    content_availability: "headline_only",
    content_recovery: "retryable",
  },
  {
    published_at: "2026-07-17T02:00:00Z",
    ticker: "TERM",
    title: "Terminal headline",
    url: "https://example.test/terminal",
    publisher: "Provider C",
    source: "finnhub",
    description: null,
    content_availability: "headline_only",
    content_recovery: "terminal",
  },
  {
    published_at: "2026-07-17T01:00:00Z",
    ticker: "UNKNOWN",
    title: "Unknown body state",
    url: null,
    publisher: null,
    source: "polygon",
    description: null,
    content_availability: "unknown",
    content_recovery: null,
  },
];

function marketFeed(over: Partial<NewsFeedResponse> = {}): NewsFeedResponse {
  return {
    available: true,
    items: marketRows,
    total: marketRows.length,
    sources: { ibkr: 2, finnhub: 1, polygon: 1 },
    days: { "2026-07-17": marketRows.length },
    content_counts: { full: 1, headline_only: 2, unknown: 1 },
    ...over,
  };
}

function oldSidecarFeed(): NewsFeedResponse {
  return {
    available: true,
    items: [
      {
        published_at: "2026-07-17T05:00:00Z",
        ticker: "OLD",
        title: "Old sidecar article",
        url: null,
        publisher: null,
        source: "finnhub",
        description: null,
        content_availability: "headline_only",
        content_recovery: "terminal",
      },
    ],
    total: 1,
    sources: { finnhub: 1 },
    days: { "2026-07-17": 1 },
  };
}

const saFeed: SAFeedResponse = {
  available: true,
  days: 7,
  query: null,
  total: 2,
  items: [
    {
      type: "article",
      id: "sa-1",
      title: SA_TITLE,
      tickers: ["SA"],
      published_at: "2026-07-17T03:00:00Z",
      url: "https://example.test/sa",
      source: "seeking_alpha",
      snippet: SA_SNIPPET,
      has_detail: true,
      comments_count: 1234,
      detail_route: null,
    },
    {
      // Exercise a forward-compatible runtime ID beyond the current DTO union.
      type: "transcript" as unknown as SAFeedResponse["items"][number]["type"],
      id: "sa-2",
      title: "SOURCE transcript / 保留",
      tickers: ["RAW"],
      published_at: "2026-07-17T02:00:00Z",
      url: null,
      source: "seeking_alpha",
      snippet: "SOURCE transcript snippet / 原文",
      has_detail: false,
      comments_count: 0,
      detail_route: null,
    },
  ],
  by_type: { article: 1, transcript: 1 },
  by_content: { other_analysis: 1, transcript: 1 },
  has_other_analysis: true,
  by_day: { "2026-07-17": 2 },
  empty_reason: null,
};

function articleAssociation(over: Partial<SAArticleAssociation> = {}): SAArticleAssociation {
  return {
    symbol: "SA",
    role: "entry",
    link_source: "auto",
    evidence_codes: ["ticker_list_exact", "date_exact", "role_entry_strong"],
    picked_date: "2026-07-01",
    event_anchor_date: "2026-07-15",
    link_id: 777,
    ...over,
  };
}

function mockArticleAssociations(associations: SAArticleAssociation[]) {
  apiMocks.getSAFeed.mockResolvedValue({
    ...saFeed,
    total: 1,
    items: [{
      ...saFeed.items[0],
      tickers: [...new Set(associations.map((association) => association.symbol))],
      associations,
    }],
    by_type: { article: 1 },
    by_day: { "2026-07-17": 1 },
  } satisfies SAFeedResponse);
}

const UNAVAILABLE_SA_FEED_REASONS = [
  "backend_unavailable",
  "requires_local_sa",
  "store_not_created",
  "store_missing",
  "store_unreadable",
  "store_schema_incompatible",
  "store_query_failed",
] as const;

const SA_STORE_PATH_REASONS = [
  "requires_local_sa",
  "store_not_created",
  "store_missing",
  "store_unreadable",
  "store_schema_incompatible",
  "store_query_failed",
] as const;

function unavailableSaFeed(
  reason: (typeof UNAVAILABLE_SA_FEED_REASONS)[number],
  over: Partial<SAFeedResponse> = {},
): SAFeedResponse {
  return {
    ...saFeed,
    available: false,
    total: 9,
    by_type: { article: 9 },
    by_day: { "2026-07-17": 9 },
    empty_reason: reason,
    ...over,
  };
}

function unavailableCopy(
  reason: (typeof UNAVAILABLE_SA_FEED_REASONS)[number],
  locale: "zh-Hant" | "en",
): string {
  if (reason === "store_not_created") {
    return locale === "zh-Hant"
      ? "Seeking Alpha 本地資料庫尚未初始化。請先執行一次瀏覽器擴充功能。"
      : "The local Seeking Alpha store has not been initialized. Run the browser extension once.";
  }
  if (reason === "requires_local_sa") {
    return locale === "zh-Hant"
      ? "Seeking Alpha 本地資料路徑尚未就緒。"
      : "The local Seeking Alpha data path is not ready.";
  }
  return locale === "zh-Hant"
    ? "Seeking Alpha 資料尚未就緒。"
    : "Seeking Alpha data is not ready.";
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

function structuredError(
  code = "news_fixture_failed",
  path = "/news/feed?q=private#fragment",
) {
  return Object.assign(new Error(RAW_ERROR), {
    status: 503,
    code,
    path,
    diagnostic: RAW_DIAGNOSTIC,
  });
}

async function flush(delay = 0) {
  await act(async () => {
    await new Promise((resolve) => setTimeout(resolve, delay));
  });
}

async function waitForText(text: string) {
  for (let attempt = 0; attempt < 16; attempt += 1) {
    if (host?.textContent?.includes(text)) return;
    await flush();
  }
  throw new Error(`text not found: ${text}; rendered=${host?.textContent ?? ""}`);
}

async function click(element: Element) {
  await act(async () => {
    element.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    await Promise.resolve();
  });
  await flush();
}

async function setInput(input: HTMLInputElement, value: string) {
  await act(async () => {
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set?.call(input, value);
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
  await flush();
}

async function pressKey(element: Element, key: string) {
  await act(async () => {
    element.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true }));
  });
  await flush();
}

async function change(select: HTMLSelectElement, value: string) {
  await act(async () => {
    select.value = value;
    select.dispatchEvent(new Event("change", { bubbles: true }));
  });
  await flush();
}

async function switchLocale(locale: "zh-Hant" | "en") {
  await act(async () => {
    await i18n.changeLanguage(locale);
  });
  await flush();
}

function unmountNews() {
  if (root) act(() => root!.unmount());
  root = null;
  host?.remove();
  host = null;
}

async function mount({
  developerMode = false,
  onOpenTicker = vi.fn(),
  onNavigateTarget = vi.fn(),
}: {
  developerMode?: boolean;
  onOpenTicker?: (ticker: string) => void;
  onNavigateTarget?: (target: NavigationTarget) => void;
} = {}) {
  host = document.createElement("div");
  document.body.appendChild(host);
  root = createRoot(host);
  await act(async () => {
    root!.render(
      <NewsView
        onOpenTicker={onOpenTicker}
        developerMode={developerMode}
        onNavigateTarget={onNavigateTarget}
      />,
    );
    await Promise.resolve();
  });
  await flush();
  return { onOpenTicker, onNavigateTarget };
}

function selectWithOption(value: string): HTMLSelectElement {
  const select = Array.from(host!.querySelectorAll<HTMLSelectElement>("select"))
    .find((candidate) => candidate.querySelector(`option[value="${value}"]`));
  if (!select) throw new Error(`select not found for option: ${value}`);
  return select;
}

function contentSelect(): HTMLSelectElement {
  return selectWithOption("headline_only");
}

function sourceSelect(): HTMLSelectElement {
  return selectWithOption("polygon");
}

function modeSelect(): HTMLSelectElement {
  return selectWithOption("sa");
}

function buttonByText(text: string): HTMLButtonElement {
  const button = Array.from(host!.querySelectorAll<HTMLButtonElement>("button"))
    .find((candidate) => candidate.textContent?.includes(text));
  if (!button) throw new Error(`button not found: ${text}; rendered=${host!.textContent ?? ""}`);
  return button;
}

function requestCounts() {
  return {
    market: apiMocks.getNewsFeed.mock.calls.length,
    seekingAlpha: apiMocks.getSAFeed.mock.calls.length,
  };
}

beforeEach(async () => {
  await i18n.changeLanguage("zh-Hant");
  document.documentElement.lang = "zh-Hant";
  apiMocks.getNewsFeed.mockReset().mockResolvedValue(marketFeed());
  apiMocks.getSAFeed.mockReset().mockResolvedValue(saFeed);
  apiMocks.getSAArticleResearch.mockReset().mockResolvedValue({ status: "ok", rows: [],
    snapshot_id: "a".repeat(64), pagination: { offset: 0, limit: 5, total: 0, next_offset: null } });
  apiMocks.getSAArticleReviewCapabilities.mockReset().mockResolvedValue({ actor: "fixture-reviewer", can_write: false, can_spend: false, target: "copy" });
  apiMocks.getSAArticleReviewSelection.mockReset().mockResolvedValue({ status: "ok", rows: [], snapshot_id: "a".repeat(64), pagination: { offset: 0, limit: 5, total: 0, next_offset: null } });
  apiMocks.getSAArticleReviewBatches.mockReset().mockResolvedValue({ status: "ok", rows: [], pagination: { offset: 0, limit: 5, total: 0, next_offset: null } });
  apiMocks.preflightSAArticleReview.mockReset();
  apiMocks.startSAArticleReview.mockReset();
});

afterEach(() => {
  window.sessionStorage.clear(); window.localStorage.clear();
  unmountNews();
});

describe("News content availability", () => {
  it("searches the same local list across dates and reads the capture separately from the website", async () => {
    apiMocks.getSASavedArticle.mockResolvedValue({article_id:"sa-1",title:SA_TITLE,url:"https://example.test/sa",
      body_markdown:"First paragraph.\\n\\nLast saved paragraph.\\n\\n![chart](https://example.test/pixel)",body_sha256:"a".repeat(64)});
    await mount(); await switchLocale("en"); await change(modeSelect(),"sa");
    expect(host!.textContent).not.toContain("Open research");
    await change(selectWithOption("3650"),"0");
    await setInput(host!.querySelector(".news-search")!,"wafer"); await setInput(host!.querySelector(".news-ticker")!,"$mu");
    await click(host!.querySelector('.news-toolbar button[aria-label="Search articles"]')!);
    expect(apiMocks.getSAFeed).toHaveBeenLastCalledWith(expect.objectContaining({ticker:"MU",q:"wafer",archive:true}));
    await click(buttonByText(SA_TITLE));
    const dialog=document.body.querySelector('[role="dialog"]')!;
    expect(dialog.textContent).toContain("Last saved paragraph.");
    expect(dialog.querySelector("img")).toBeNull();
    expect(dialog.querySelector("a")?.getAttribute("href")).toBe("https://example.test/sa");
    expect(apiMocks.startSAArticleReview).not.toHaveBeenCalled();
  });

  it("shows the actual saved market-news summary, opens or copies the same source without navigating locally", async () => {
    const item={...saFeed.items[0],type:"market_news" as const,url:"/news/example"};
    apiMocks.getSAFeed.mockResolvedValue({...saFeed,items:[item]});
    apiMocks.getSASavedMarketNews.mockResolvedValue({news_id:item.id,title:item.title,url:item.url,summary:"The stored summary.",body_markdown:null});
    const writeText=vi.fn().mockResolvedValue(undefined);
    const original=Object.getOwnPropertyDescriptor(navigator,"clipboard");
    Object.defineProperty(navigator,"clipboard",{configurable:true,value:{writeText}});
    try {
      await mount(); await switchLocale("en"); await change(modeSelect(),"sa"); await click(buttonByText(item.title));
      const dialog=document.querySelector('[role="dialog"]')!;
      expect(dialog.textContent).toContain("The stored summary."); expect(dialog.textContent).toContain("Only the summary was captured");
      const link=dialog.querySelector("a")!;
      expect([link.href,link.target]).toEqual(["https://seekingalpha.com/news/example","_blank"]);
      await click(dialog.querySelector('[aria-label="Copy source URL"]')!);
      expect(writeText).toHaveBeenCalledWith(link.href);
      expect(apiMocks.getSASavedMarketNews).toHaveBeenCalledWith(item.id);
    } finally {if(original)Object.defineProperty(navigator,"clipboard",original); else Reflect.deleteProperty(navigator,"clipboard");}
  });

  it("keeps persistent bookmarks separate from research across sources, searches and remounts", async () => {
    const article={...saFeed.items[0],is_alpha_picks:true}, general=marketRows[0];
    apiMocks.getSAFeed.mockResolvedValue({...saFeed,items:[article],total:1,has_other_analysis:false});
    const onNavigateTarget=vi.fn(); await mount({onNavigateTarget}); await switchLocale("en");
    await click(host!.querySelector(".sa-news-star")!);
    expect(buttonByText("Open in AI Research").disabled).toBe(true);
    await click(host!.querySelector('.news-row-tools input')!);
    expect(Array.from(modeSelect().options, o=>o.value)).toEqual(["market","sa"]);
    await change(modeSelect(),"sa");
    const content=selectWithOption("alpha_picks");
    expect(Array.from(content.options, o=>o.value)).toEqual(["","market_news","alpha_picks"]);
    await change(content,"alpha_picks");
    expect(apiMocks.getSAFeed).toHaveBeenLastCalledWith(expect.objectContaining({item_type:"alpha_picks",archive:true}));
    await click(host!.querySelector('.news-row-tools input')!);
    await click(buttonByText("Open in AI Research"));
    expect(onNavigateTarget).toHaveBeenLastCalledWith({kind:"research_sources",sources:[
      expect.objectContaining({type:"provider_news",id:general.capture_id}),expect.objectContaining({type:"article",id:article.id})]});
    await click(buttonByText("Review article relationships (1)"));
    const dialog=document.querySelector('[role="dialog"]')!;
    expect(dialog.textContent).toMatch(/Selected: 1/);
    expect(apiMocks.startSAArticleReview).not.toHaveBeenCalled();
    await click(dialog.querySelector('[aria-label="Close"]')!);
    await click(host!.querySelector('[aria-label="Clear current selection"]')!);
    unmountNews(); await mount(); await switchLocale("en");
    await click(buttonByText("Starred (1)"));
    expect(host!.querySelector(".news-list")!.textContent).toContain(general.title);
    expect(host!.querySelector(".news-list time")?.getAttribute("datetime")).toBe("2026-07-17");
    expect(buttonByText("Open in AI Research").disabled).toBe(true);
    await setInput(host!.querySelector('input[type="search"]')!,"nothing matches");
    expect(host!.querySelector(".news-list")!.textContent).not.toContain(general.title);
    await setInput(host!.querySelector('input[type="search"]')!,"ibkr");
    await click(buttonByText("Select all matches (1)"));
    expect(host!.querySelector('.sa-news-selection strong')?.textContent).toBe("Selected: 1");
  });

  it("selects the entire filtered result atomically, not just the loaded page or bookmarks", async ()=>{
    const rows=Array.from({length:202},(_,i)=>({...marketRows[0],capture_id:String(i),title:"Report "+i}));
    let fail=true;
    apiMocks.getNewsFeed.mockImplementation(async p=>{
      if(fail && p.offset===200)throw Error("fixture page unavailable");
      return marketFeed({items:rows.slice(p.offset,p.offset+p.limit),total:rows.length});
    });
    const onNavigateTarget=vi.fn(); await mount({onNavigateTarget}); await switchLocale("en");
    const open=()=>click(buttonByText("Select all matches (202)"));
    const dialog=()=>document.querySelector<HTMLElement>('[role="dialog"]')!;
    const confirm=()=>click(Array.from(dialog().querySelectorAll("button")).find(b=>b.textContent==="Select matches")!);
    await open();
    expect(dialog().textContent).toContain("202");
    await click(dialog().querySelector("button")!);
    expect(apiMocks.getNewsFeed.mock.calls.some(([p])=>p.limit===200)).toBe(false);
    expect(buttonByText("Open in AI Research").disabled).toBe(true);
    await open(); await confirm();
    expect(host!.querySelector('[role="alert"]')!.textContent).toContain("Nothing was added");
    expect(buttonByText("Open in AI Research").disabled).toBe(true);
    fail=false; await open(); await confirm();
    expect(host!.querySelectorAll(".sa-news-selection details li")).toHaveLength(50);
    await click(host!.querySelector('.sa-news-selection [aria-label="Next page"]')!);
    expect(host!.querySelector(".sa-news-selection details li")?.textContent).toContain("Report 50");
    await click(buttonByText("Open in AI Research"));
    expect(onNavigateTarget.mock.lastCall?.[0].sources.map((s:{id:string})=>s.id)).toEqual(rows.map(r=>r.capture_id));
    expect(host!.textContent).toContain("Starred (0)");
  });

  it("does not expand a small selection silently when a search grows after the count was shown",async()=>{
    let total=200;
    apiMocks.getNewsFeed.mockImplementation(async p=>marketFeed({total,items:Array.from({length:Math.min(p.limit,total)},(_,i)=>({
      ...marketRows[0],capture_id:String(i),title:"Result "+i,
    }))}));
    await mount(); await switchLocale("en");
    const select=buttonByText("Select all matches (200)");
    total=18001; await click(select);
    expect(host!.querySelector('[role="alert"]')?.textContent).toContain("Nothing was added");
    await click(buttonByText("Select all matches (18,001)"));
    expect(document.querySelector('[role="dialog"]')?.textContent).toContain("18,001");
    expect(buttonByText("Open in AI Research").disabled).toBe(true);
  });

  it("reads full provider text, enlarges the reader, opens translations without spending, and surfaces desktop failure",async()=>{
    const source=marketRows[0];
    apiMocks.getSavedProviderNews.mockResolvedValue({capture_id:source.capture_id,source:source.source,ticker:source.ticker,
      title:source.title,url:source.url,body_markdown:"Complete retained ending",summary:null,text_sha256:"b".repeat(64)});
    apiMocks.saReaderVersions.mockResolvedValue({versions:[]});
    const openSource=vi.fn().mockResolvedValue("unavailable");
    vi.stubGlobal("arkscope",{apiBase:"http://localhost",openSource});
    try{
      await mount(); await switchLocale("en"); await click(buttonByText(source.title));
      const dialog=document.querySelector('[role="dialog"]')!;
      expect(dialog.textContent).toContain("Complete retained ending");
      await click(dialog.querySelector('[aria-label="Increase reading text size"]')!);
      expect(dialog.querySelector<HTMLElement>('.news-reader-content')?.style.fontSize).toBe("18px");
      await click(dialog.querySelector('[aria-label="Expand reader"]')!);
      expect(dialog.classList.contains("news-reader-expanded")).toBe(true);
      await click(dialog.querySelector("a")!);
      expect(openSource).toHaveBeenCalledWith(source.url);
      expect(dialog.querySelector('[role="alert"]')!.textContent).toContain("Copy the URL");
      await click(Array.from(dialog.querySelectorAll("button")).find(b=>b.textContent?.trim()==="Translations")!);
      expect(apiMocks.saReaderVersions).toHaveBeenCalledWith({kind:"provider_news",capture_id:source.capture_id,text_sha256:"b".repeat(64)},"translation");
      expect(apiMocks.previewSAReaderVersion).not.toHaveBeenCalled();expect(apiMocks.confirmSAReaderVersion).not.toHaveBeenCalled();
    } finally {vi.unstubAllGlobals();}
  });
  it("opens and closes the article review modal without preparing or starting a batch", async () => {
    await mount(); await switchLocale("en"); await change(modeSelect(), "sa");
    expect(apiMocks.getSAArticleReviewCapabilities).not.toHaveBeenCalled();
    await click(buttonByText("Review article relationships"));
    const dialog = document.querySelector('[role="dialog"][aria-label="Article link review"]')!;
    expect(dialog).toBeTruthy();
    expect(apiMocks.getSAArticleReviewCapabilities).toHaveBeenCalledOnce();
    expect(apiMocks.preflightSAArticleReview).not.toHaveBeenCalled();
    expect(apiMocks.startSAArticleReview).not.toHaveBeenCalled();
    await click(dialog.querySelector('[aria-label="Close"]')!);
    expect(document.querySelector('[role="dialog"]')).toBeNull();
  });

  it("keeps model origin and human protection as independent association labels in both locales", async () => {
    mockArticleAssociations([articleAssociation({ link_source: "llm", human_protected: true })]);
    await mount(); await change(modeSelect(), "sa");
    expect(host!.querySelector(".news-association summary")!.textContent).toContain("模型分類");
    expect(host!.querySelector(".news-association summary")!.textContent).toContain("人工保護");
    await switchLocale("en");
    expect(host!.querySelector(".news-association summary")!.textContent).toContain("Model classification");
    expect(host!.querySelector(".news-association summary")!.textContent).toContain("Human protected");
    expect(host!.querySelector(".news-association summary")!.textContent).not.toContain("Human decision");
  });
  it("presents the durable polygon source as Massive without changing the wire value", async () => {
    await mount();

    const provider = sourceSelect();
    expect(provider.querySelector('option[value="polygon"]')?.textContent).toBe("Massive");
    expect(host!.querySelector(".news-stats")?.textContent).toContain("Massive 1");
    expect(host!.querySelector(".news-stats")?.textContent).not.toContain("polygon");
    const unknownRow = Array.from(host!.querySelectorAll(".news-item"))
      .find((row) => row.textContent?.includes("Unknown body state"));
    expect(unknownRow?.querySelector(".news-meta")?.textContent).toContain("Massive");
    expect(unknownRow?.querySelector(".news-meta")?.textContent).not.toContain("polygon");

    await change(provider, "polygon");
    expect(apiMocks.getNewsFeed).toHaveBeenLastCalledWith(expect.objectContaining({
      source: "polygon",
    }));
  });

  it("shows content facet counts and only honest non-full row labels", async () => {
    await mount();

    const select = contentSelect();
    const options = Array.from(select.options).map((option) => option.textContent);
    expect(options).toEqual([
      "全部 (4)",
      "有內文 (1)",
      "僅標題 (2)",
      "狀態不明 (1)",
    ]);
    expect(Array.from(host!.querySelectorAll(".list-chip")).map((chip) => chip.textContent))
      .toEqual(["僅標題 · 內文待處理", "僅標題 · 來源未提供內文", "內文狀態不明"]);

    const before = requestCounts();
    await switchLocale("en");
    expect(contentSelect()).toBe(select);
    expect(Array.from(select.options).map((option) => option.textContent)).toEqual([
      "All (4)",
      "With content (1)",
      "Title only (2)",
      "Unknown state (1)",
    ]);
    expect(Array.from(host!.querySelectorAll(".list-chip")).map((chip) => chip.textContent))
      .toEqual([
        "Title only · Content pending",
        "Title only · Source did not provide content",
        "Content state unknown",
      ]);
    expect(requestCounts()).toEqual(before);
  });

  it("changing the content filter replaces page one and sends the selector", async () => {
    apiMocks.getNewsFeed.mockImplementation(async (params: Record<string, unknown>) => (
      params.content === "headline_only"
        ? marketFeed({ items: [marketRows[2]], total: 1 })
        : marketFeed()
    ));
    await mount();

    const select = contentSelect();
    await change(select, "headline_only");
    await waitForText("Terminal headline");

    expect(apiMocks.getNewsFeed).toHaveBeenLastCalledWith(expect.objectContaining({
      content: "headline_only",
      offset: 0,
    }));
    expect(host!.textContent).not.toContain(MARKET_TITLE);

    const before = requestCounts();
    await switchLocale("en");
    expect(contentSelect()).toBe(select);
    expect(select.value).toBe("headline_only");
    expect(select.selectedOptions[0]?.textContent).toBe("Title only (2)");
    expect(host!.textContent).toContain("Title only · Source did not provide content");
    expect(requestCounts()).toEqual(before);
  });

  it("resets a selected unknown filter when another facet has no unknown rows", async () => {
    apiMocks.getNewsFeed.mockImplementation(async (params: Record<string, unknown>) => {
      if (params.source === "finnhub") {
        const contentCounts = { full: 1, headline_only: 0, unknown: 0 };
        return params.content === "all"
          ? marketFeed({ items: [marketRows[0]], total: 1, content_counts: contentCounts })
          : marketFeed({ items: [], total: 0, content_counts: contentCounts });
      }
      if (params.content === "unknown") {
        return marketFeed({ items: [marketRows[3]], total: 1 });
      }
      return marketFeed();
    });
    await mount();

    await change(contentSelect(), "unknown");
    await waitForText("Unknown body state");
    await change(sourceSelect(), "finnhub");
    await waitForText(MARKET_TITLE);

    const select = contentSelect();
    const options = Array.from(select.options).map((option) => option.textContent);
    expect(options).toEqual(["全部 (1)", "有內文 (1)", "僅標題 (0)"]);
    expect(options).not.toContain("狀態不明 (0)");
    expect(select.value).toBe("all");
    expect(apiMocks.getNewsFeed).toHaveBeenLastCalledWith(expect.objectContaining({
      source: "finnhub",
      content: "all",
      offset: 0,
    }));

    const before = requestCounts();
    await switchLocale("en");
    expect(contentSelect()).toBe(select);
    expect(Array.from(select.options).map((option) => option.textContent))
      .toEqual(["All (1)", "With content (1)", "Title only (0)"]);
    expect(select.value).toBe("all");
    expect(requestCounts()).toEqual(before);
  });

  it("old-sidecar responses hide the filter and never guess row labels", async () => {
    apiMocks.getNewsFeed.mockImplementation(async (params: Record<string, unknown>) => (
      params.source === "polygon" ? oldSidecarFeed() : marketFeed()
    ));
    await mount();

    await change(contentSelect(), "headline_only");
    await change(sourceSelect(), "polygon");
    await waitForText("Old sidecar article");

    expect(host!.querySelector('select[title="內文狀態"]')).toBeNull();
    expect(host!.textContent).not.toContain("僅標題 ·");
    expect(host!.textContent).not.toContain("內文狀態不明");

    const before = requestCounts();
    await switchLocale("en");
    expect(host!.querySelector('select[title="Content state"]')).toBeNull();
    expect(host!.textContent).toContain("Old sidecar article");
    expect(host!.textContent).not.toContain("Title only ·");
    expect(host!.textContent).not.toContain("Content state unknown");
    expect(host!.querySelector(".surface-title")?.textContent).toBe("News · Events");
    expect(requestCounts()).toEqual(before);
  });

  it("load more preserves the selected content filter", async () => {
    apiMocks.getNewsFeed.mockImplementation(async (params: Record<string, unknown>) => {
      if (params.content !== "headline_only") return marketFeed();
      if (params.offset === 50) {
        return marketFeed({ items: [marketRows[1]], total: 2 });
      }
      return marketFeed({ items: [marketRows[2]], total: 2 });
    });
    await mount();

    await change(contentSelect(), "headline_only");
    const firstItem = host!.querySelector(".news-item");
    await click(buttonByText("載入更多"));
    await waitForText("Retryable headline");

    expect(apiMocks.getNewsFeed).toHaveBeenLastCalledWith(expect.objectContaining({
      content: "headline_only",
      offset: 50,
    }));
    expect(host!.textContent).toContain("Terminal headline");

    const before = requestCounts();
    await switchLocale("en");
    expect(host!.querySelector(".news-item")).toBe(firstItem);
    expect(host!.textContent).toContain("Terminal headline");
    expect(host!.textContent).toContain("Retryable headline");
    expect(host!.textContent).toContain("Title only · Source did not provide content");
    expect(host!.textContent).toContain("Title only · Content pending");
    expect(requestCounts()).toEqual(before);
  });

  it("renders date-only SA news without inventing a midnight time", async () => {
    apiMocks.getSAFeed.mockResolvedValue({
      ...saFeed,
      items: [{ ...saFeed.items[0], type: "market_news", published_at: null,
        published_date: "2026-10-05", published_precision: "date", published_source: "card_date" }],
    });
    await mount();
    await change(modeSelect(), "sa");
    await waitForText(SA_TITLE);
    expect(host!.querySelector(".news-time")?.textContent).toBe("2026-10-05");
    expect(host!.querySelector(".news-time")?.getAttribute("title")).toBe("僅保存刊登日期");
    await switchLocale("en");
    expect(host!.querySelector(".news-time time")?.getAttribute("datetime")).toBe("2026-10-05");
    expect(host!.querySelector(".news-time")?.getAttribute("title")).toBe("Only the publication date was saved");
  });

  it("renders unknown SA publication without crashing or using capture time", async () => {
    apiMocks.getSAFeed.mockResolvedValue({ ...saFeed,
      items: [{ ...saFeed.items[0], type: "market_news", published_at: null, published_precision: "unknown" }],
    });
    await mount();
    await change(modeSelect(), "sa");
    await waitForText(SA_TITLE);
    expect(host!.querySelector(".news-time")?.textContent).toBe("日期不詳");
  });

  it.each(["alpha_picks", "other_analysis"])("opens the full %s archive and still allows a narrower date range", async (item_type) => {
    await mount();
    await change(modeSelect(), "sa");
    const dates = selectWithOption("3650");
    expect(dates.value).toBe("7");
    await change(selectWithOption(item_type), item_type);
    expect(dates.value).toBe("0");
    expect(apiMocks.getSAFeed).toHaveBeenLastCalledWith(expect.objectContaining({ item_type, archive: true }));
    expect(apiMocks.getSAFeed.mock.calls.at(-1)?.[0]).not.toHaveProperty("days");
    await change(dates, "30");
    expect(apiMocks.getSAFeed).toHaveBeenLastCalledWith(expect.objectContaining({ item_type, days: 30 }));
  });

  it("seeking alpha mode has no market content filter or market content labels", async () => {
    await mount();
    expect(contentSelect()).toBeTruthy();

    const query = host!.querySelector<HTMLInputElement>(".news-search")!;
    await setInput(query, "sa source query");
    await pressKey(query, "Enter");
    const mode = modeSelect();
    await change(mode, "sa");
    await waitForText(SA_TITLE);

    expect(host!.querySelector(".news-stats")?.textContent).toContain("· transcript 1");
    expect(Array.from(host!.querySelectorAll(".list-chip")).map((chip) => chip.textContent))
      .toEqual(["分析文章", "transcript"]);

    const type = selectWithOption("other_analysis");
    await change(type, "other_analysis");
    await waitForText(SA_TITLE);

    expect(host!.querySelector('select[title="內文狀態"]')).toBeNull();
    expect(host!.textContent).not.toContain("僅標題 · 內文待處理");
    expect(host!.textContent).not.toContain("來源未提供內文");
    expect(host!.textContent).not.toContain("內文狀態不明");
    expect(host!.querySelector(".news-stats")?.textContent).toContain("· 搜尋「sa source query」");
    expect(host!.querySelector(".news-stats")?.textContent).not.toContain("按相關性排序");
    expect(apiMocks.getSAFeed).toHaveBeenCalled();
    expect(apiMocks.getSAFeed).toHaveBeenLastCalledWith(expect.objectContaining({
      q: "sa source query",
      item_type: "other_analysis",
    }));
    expect(apiMocks.getSAFeed.mock.calls.at(-1)?.[0]).not.toHaveProperty("content");
    expect(host!.querySelector(".news-meta")?.textContent).toContain("開啟 Seeking Alpha 原文");

    const article = host!.querySelector(".news-item");
    const before = requestCounts();
    await switchLocale("en");
    expect(modeSelect()).toBe(mode);
    expect(selectWithOption("other_analysis")).toBe(type);
    expect(type.value).toBe("other_analysis");
    expect(host!.querySelector(".news-item")).toBe(article);
    expect(host!.querySelector('select[title="Content state"]')).toBeNull();
    expect(host!.querySelector(".list-chip")).toBeNull();
    expect(host!.textContent).toContain(SA_TITLE);
    expect(host!.textContent).toContain(SA_SNIPPET);
    expect(host!.querySelector(".news-meta")?.textContent).toContain("Open original on Seeking Alpha");
    expect(host!.querySelector(".news-stats")?.textContent).toContain("· Search “sa source query”");
    expect(host!.querySelector(".news-stats")?.textContent)
      .not.toContain("sorted by relevance with title weighting");
    expect(host!.querySelector<HTMLAnchorElement>(`.sa-reader-link[href="${saFeed.items[0].url}"]`))
      .not.toBeNull();
    expect(requestCounts()).toEqual(before);
  });
});

describe("Seeking Alpha article associations", () => {
  it("offers a localized ten-year SA window and caps it when returning to Market News", async () => {
    await mount();
    expect(host!.querySelector('option[value="3650"]')).toBeNull();
    expect(selectWithOption("365").value).toBe("7");
    await change(modeSelect(), "sa");
    const days = selectWithOption("365");
    expect(days.querySelector('option[value="3650"]')?.textContent).toBe("近10年");
    expect(days.value).toBe("7");
    await change(days, "3650");
    expect(apiMocks.getSAFeed).toHaveBeenLastCalledWith(expect.objectContaining({ days: 3650 }));
    const before = requestCounts();
    await switchLocale("en");
    expect(days.querySelector('option[value="3650"]')?.textContent).toBe("Past 10 years");
    expect(days.value).toBe("3650");
    expect(requestCounts()).toEqual(before);
    await change(modeSelect(), "market");
    expect(apiMocks.getNewsFeed).toHaveBeenLastCalledWith(expect.objectContaining({ days: 365 }));
    expect(apiMocks.getNewsFeed.mock.calls.some(([params]) => params.days === 3650)).toBe(false);
    expect(days.value).toBe("365");
    expect(days.querySelector('option[value="3650"]')).toBeNull();
    expect(Array.from(days.options).map((option) => option.value)).toEqual(["7", "30", "90", "365"]);
  });

  it.each([
    { query: "$sa", mode: "ticker" as const, resolved: "SA", en: "· Ticker search “SA”", zh: "· 標的搜尋「SA」" },
    { query: '"SA"', mode: "text" as const, resolved: null, en: '· Search “"SA"”', zh: '· 搜尋「"SA"」' },
    { query: "SA growth", mode: "text" as const, resolved: null, en: "· Search “SA growth”", zh: "· 搜尋「SA growth」" },
    { query: "SA", mode: null, resolved: null, en: "· Search “SA”", zh: "· 搜尋「SA」" },
  ])("labels the backend's $mode search interpretation for $query", async ({ query, mode, resolved, en, zh }) => {
    apiMocks.getSAFeed.mockResolvedValue({
      ...saFeed,
      query,
      query_mode: mode,
      resolved_ticker: resolved,
    } satisfies SAFeedResponse);
    await mount();
    await change(modeSelect(), "sa");
    const input = host!.querySelector<HTMLInputElement>(".news-search")!;
    await setInput(input, query);
    await pressKey(input, "Enter");
    expect(host!.querySelector(".news-stats")?.textContent).toContain(zh);
    const before = requestCounts();
    await switchLocale("en");
    expect(host!.querySelector(".news-stats")?.textContent).toContain(en);
    expect(requestCounts()).toEqual(before);
    expect(apiMocks.getSAFeed).toHaveBeenLastCalledWith(expect.objectContaining({ q: query }));
  });

  it("separates selection and sale links with event dates and localized provenance", async () => {
    mockArticleAssociations([
      articleAssociation(),
      articleAssociation({
        role: "exit",
        link_source: "user",
        event_anchor_date: "2026-07-16",
        evidence_codes: ["role_exit_strong", "user_selected"],
        link_id: 888,
      }),
    ]);
    const onOpenTicker = vi.fn();
    await mount({ onOpenTicker });
    await change(modeSelect(), "sa");

    const summaries = () => Array.from(host!.querySelectorAll(".news-association > summary"))
      .map((summary) => summary.textContent);
    expect(summaries()).toEqual([
      "SA · 入選原因 · 事件日期：2026-07-15 · 自動關聯",
      "SA · 賣出／移除原因 · 事件日期：2026-07-16 · 人工關聯",
    ]);
    const before = requestCounts();
    await switchLocale("en");
    expect(summaries()).toEqual([
      "SA · Entry: why selected · Event date: 2026-07-15 · Automatic link",
      "SA · Exit: sold / removed · Event date: 2026-07-16 · Manual link",
    ]);
    expect(requestCounts()).toEqual(before);
    expect(host!.querySelector<HTMLAnchorElement>(".sa-reader-link")?.href).toBe(saFeed.items[0].url);
    expect(host!.textContent).not.toContain("777");
    expect(host!.textContent).not.toContain("888");
    expect(host!.textContent).not.toMatch(/confidence|strength|score/i);
    await click(host!.querySelector(".news-ticker-chip")!);
    expect(onOpenTicker).toHaveBeenCalledExactlyOnceWith("SA");
  });

  it("renders trim updates distinctly without acquisition or locale refetch", async () => {
    mockArticleAssociations([articleAssociation({ role: "update", update_subtype: "trim" })]);
    await mount();
    await change(modeSelect(), "sa");
    expect(host!.querySelector(".news-association > summary")!.textContent).toContain("後續更新：減碼");
    const before = requestCounts();
    await switchLocale("en");
    expect(host!.querySelector(".news-association > summary")!.textContent).toContain("Update: trim");
    expect(host!.querySelector(".news-association > summary")!.textContent).not.toContain("Exit:");
    expect(requestCounts()).toEqual(before);
  });

  it("keeps provider and legacy associations related without inferring event reasons or dates", async () => {
    mockArticleAssociations([
      articleAssociation({
        symbol: "PROV",
        role: "related",
        link_source: "provider",
        evidence_codes: ["ticker_detail_exact"],
        link_id: null,
      }),
      articleAssociation({
        symbol: "OLD",
        role: "related",
        link_source: "legacy",
        evidence_codes: [],
        link_id: null,
      }),
    ]);
    await mount();
    await change(modeSelect(), "sa");
    expect(Array.from(host!.querySelectorAll(".news-association > summary"))
      .map((summary) => summary.textContent)).toEqual([
      "PROV · 相關文章 · 來源標的資料",
      "OLD · 相關文章 · 舊有關聯",
    ]);
    await switchLocale("en");
    expect(Array.from(host!.querySelectorAll(".news-association > summary"))
      .map((summary) => summary.textContent)).toEqual([
      "PROV · Related article · Provider ticker metadata",
      "OLD · Related article · Legacy association",
    ]);
    expect(host!.textContent).not.toContain("Entry:");
    expect(host!.textContent).not.toContain("Exit:");
    expect(host!.textContent).not.toContain("2026-07-15");
    expect(host!.textContent).not.toContain("2026-07-01");
    expect(host!.textContent).not.toMatch(/confirmed|manual review required/i);
    expect(Array.from(host!.querySelectorAll(".news-ticker-chip"))
      .map((chip) => chip.textContent)).toEqual(["PROV", "OLD"]);
  });

  it("uses the pick date only for an entry without an anchor, never for an undated exit", async () => {
    mockArticleAssociations([
      articleAssociation({ event_anchor_date: null }),
      articleAssociation({ role: "exit", event_anchor_date: null, link_id: 888 }),
      articleAssociation({
        symbol: "UNDATED",
        picked_date: null,
        event_anchor_date: null,
        link_id: 999,
      }),
    ]);
    await switchLocale("en");
    await mount();
    await change(modeSelect(), "sa");
    expect(Array.from(host!.querySelectorAll(".news-association > summary"))
      .map((summary) => summary.textContent)).toEqual([
      "SA · Entry: why selected · Picked: 2026-07-01 · Automatic link",
      "SA · Exit: sold / removed · Event date not provided · Automatic link",
      "UNDATED · Entry: why selected · Event date not provided · Automatic link",
    ]);
  });

  it("distinguishes investment rounds with the same exit date inside expanded details", async () => {
    mockArticleAssociations([
      articleAssociation({ role: "exit", picked_date: "2025-01-15" }),
      articleAssociation({ role: "exit", picked_date: "2026-07-01", link_id: 888 }),
    ]);
    await switchLocale("en");
    await mount();
    await change(modeSelect(), "sa");
    const details = host!.querySelectorAll<HTMLDetailsElement>(".news-association");
    expect(details).toHaveLength(2);
    expect(details[0].querySelector("summary")?.textContent)
      .toBe(details[1].querySelector("summary")?.textContent);
    await click(details[0].querySelector("summary")!);
    await click(details[1].querySelector("summary")!);
    expect(details[0].open).toBe(true);
    expect(details[1].open).toBe(true);
    expect(details[0].textContent).toContain("Picked: 2025-01-15");
    expect(details[0].textContent).not.toContain("2026-07-01");
    expect(details[1].textContent).toContain("Picked: 2026-07-01");
    expect(details[1].textContent).not.toContain("2025-01-15");
    await switchLocale("zh-Hant");
    expect(details[0].textContent).toContain("入選日期：2025-01-15");
    expect(details[1].textContent).toContain("入選日期：2026-07-01");
  });

  it("exposes actual reconciliation evidence as readable text in collapsed details in both locales", async () => {
    const evidence = [
      ["date_exact", "Article date matches event", "文章日期與事件相同"],
      ["date_near", "Article date within 3 days of event", "文章日期與事件相差 3 天內"],
      ["date_outside", "Article date outside matching window", "文章日期超出配對範圍"],
      ["date_missing", "Article or event date missing", "缺少文章或事件日期"],
      ["ticker_list_exact", "List ticker match", "列表標的代號相符"],
      ["ticker_detail_exact", "Article ticker match", "文章標的代號相符"],
      ["ticker_text_symbol", "Ticker mentioned in article", "文章提及標的代號"],
      ["ticker_text_company", "Company mentioned in article", "文章提及公司名稱"],
      ["role_entry_strong", "Selection wording in article", "文章含入選措辭"],
      ["role_exit_strong", "Sale or removal wording in article", "文章含賣出或移除措辭"],
      ["ticker_metadata_conflict", "List and article tickers conflict", "列表與文章標的代號衝突"],
      ["user_selected", "User selected", "使用者選定"],
      ["user_confirmed", "User confirmed", "使用者確認"],
      ["legacy_ticker_projection", "Legacy ticker metadata", "舊有標的資料"],
      ["date_mismatch", "Article date differs from event", "文章日期與事件不同"],
      ["replacement", "Replaced previous link", "已取代先前關聯"],
    ];
    mockArticleAssociations([articleAssociation({ evidence_codes: evidence.map(([code]) => code) })]);
    await mount();
    await change(modeSelect(), "sa");
    const details = host!.querySelector<HTMLDetailsElement>("details.news-association")!;
    expect(details).not.toBeNull();
    expect(details.open).toBe(false);
    expect(details.textContent).toContain("關聯依據");
    for (const [code, , zhLabel] of evidence) {
      expect(details.textContent).toContain(zhLabel);
      expect(details.textContent).not.toContain(code);
    }
    await click(details.querySelector("summary")!);
    expect(details.open).toBe(true);
    await switchLocale("en");
    expect(details.open).toBe(true);
    expect(details.textContent).toContain("Association evidence");
    for (const [, enLabel] of evidence) expect(details.textContent).toContain(enLabel);
  });

  it("keeps missing and unfamiliar evidence honest and renders codes as plain text", async () => {
    mockArticleAssociations([
      articleAssociation({ evidence_codes: [] }),
      articleAssociation({ evidence_codes: ['future_<img src=x onerror="alert(1)">'], link_id: 888 }),
    ]);
    await switchLocale("en");
    await mount();
    await change(modeSelect(), "sa");
    const details = host!.querySelectorAll(".news-association");
    expect(details).toHaveLength(2);
    expect(details[0].textContent).toContain("No evidence recorded");
    expect(details[1].textContent).toContain('Unrecognized evidence: future_<img src=x onerror="alert(1)">');
    expect(host!.querySelector("img")).toBeNull();
    await switchLocale("zh-Hant");
    expect(details[0].textContent).toContain("尚無關聯依據紀錄");
    expect(details[1].textContent).toContain("未識別的依據：future_");
  });

  it("keeps old article mocks and nonarticles without associations usable without inventing roles", async () => {
    await mount();
    await change(modeSelect(), "sa");
    expect(host!.querySelectorAll(".news-association")).toHaveLength(0);
    expect(host!.textContent).toContain(SA_TITLE);
    expect(host!.textContent).toContain("SOURCE transcript / 保留");
    expect(Array.from(host!.querySelectorAll(".news-ticker-chip"))
      .map((chip) => chip.textContent)).toEqual(["SA", "RAW"]);
  });
});

describe("News localization", () => {
  it("renders English News chrome while preserving Market source content", async () => {
    await switchLocale("en");
    const onOpenTicker = vi.fn();
    await mount({ onOpenTicker });

    expect(host!.querySelector(".surface-title")?.textContent).toBe("News · Events");
    expect(host!.querySelector(".surface-head .muted")?.textContent).toBe(
      "Local news store (score-free) · Search terms use AND",
    );
    const mode = modeSelect();
    const provider = sourceSelect();
    const dayWindow = selectWithOption("365");
    expect(mode.title).toBe("Source");
    expect(mode.getAttribute("aria-label")).toBe("News source");
    expect(mode.querySelector('option[value="market"]')?.textContent).toBe("Market News");
    expect(provider.title).toBe("Source");
    expect(provider.getAttribute("aria-label")).toBe("Market News provider");
    expect(provider.querySelector('option[value="auto"]')?.textContent).toBe("All sources");
    expect(dayWindow.getAttribute("aria-label")).toBe("Time window");
    expect(contentSelect().title).toBe("Content state");
    expect(host!.querySelector<HTMLInputElement>(".news-search")?.placeholder)
      .toBe("Search titles/summaries (Enter)");
    expect(host!.querySelector<HTMLInputElement>(".news-ticker")?.placeholder)
      .toBe("Ticker (Enter)");
    expect(Array.from(dayWindow.options).map((option) => option.textContent))
      .toEqual(["7 days", "30 days", "90 days", "365 days"]);
    expect(host!.querySelector(".news-stats")?.textContent).toContain("Total 4 articles");
    expect(host!.querySelector(".news-stats")?.textContent).toContain("ibkr 2");
    expect(host!.textContent).toContain(MARKET_TITLE);
    expect(host!.textContent).toContain(MARKET_BODY);
    expect(host!.textContent).toContain(`${MARKET_PUBLISHER} · ibkr`);
    expect(host!.querySelector<HTMLAnchorElement>(`.sa-reader-link[href="${marketRows[0].url}"]`))
      .not.toBeNull();

    const ticker = Array.from(host!.querySelectorAll<HTMLButtonElement>(".news-ticker-chip"))
      .find((button) => button.textContent === "FULL")!;
    expect(ticker.title).toBe("Open FULL");
    await click(ticker);
    expect(onOpenTicker).toHaveBeenCalledWith("FULL");
    expect(onOpenTicker).toHaveBeenCalledTimes(1);
  });

  it("switches locale without resetting filters pagination items or refetching", async () => {
    const pageTwo = { ...marketRows[1], title: "SOURCE page two / 保留" };
    const pageThree = { ...marketRows[2], title: "SOURCE page three / 保留" };
    apiMocks.getNewsFeed.mockImplementation(async (params: Record<string, unknown>) => {
      if (params.offset === 50) return marketFeed({ items: [pageTwo], total: 3 });
      if (params.offset === 100) return marketFeed({ items: [pageThree], total: 3 });
      return marketFeed({ items: [marketRows[0]], total: 3 });
    });
    await mount();

    const query = host!.querySelector<HTMLInputElement>(".news-search")!;
    const ticker = host!.querySelector<HTMLInputElement>(".news-ticker")!;
    const source = sourceSelect();
    const content = contentSelect();
    const days = selectWithOption("365");
    await setInput(query, "source query");
    await pressKey(query, "Enter");
    await setInput(ticker, "mix.tw");
    await pressKey(ticker, "Enter");
    await change(source, "ibkr");
    await change(content, "full");
    await change(days, "30");
    await click(buttonByText("載入更多"));
    await waitForText(pageTwo.title);

    const firstItem = host!.querySelectorAll(".news-item")[0];
    const secondItem = host!.querySelectorAll(".news-item")[1];
    const more = buttonByText("載入更多");
    query.focus();
    expect(document.activeElement).toBe(query);
    const before = requestCounts();

    await switchLocale("en");

    expect(host!.querySelector<HTMLInputElement>(".news-search")).toBe(query);
    expect(host!.querySelector<HTMLInputElement>(".news-ticker")).toBe(ticker);
    expect(sourceSelect()).toBe(source);
    expect(contentSelect()).toBe(content);
    expect(selectWithOption("365")).toBe(days);
    expect(host!.querySelectorAll(".news-item")[0]).toBe(firstItem);
    expect(host!.querySelectorAll(".news-item")[1]).toBe(secondItem);
    expect(buttonByText("Load more")).toBe(more);
    expect(query.value).toBe("source query");
    expect(ticker.value).toBe("mix.tw");
    expect(source.value).toBe("ibkr");
    expect(content.value).toBe("full");
    expect(days.value).toBe("30");
    expect(more.textContent).toContain("Load more (2/3)");
    expect(host!.querySelector(".news-stats")?.textContent).toContain(
      "Search “source query” (sorted by relevance with title weighting)",
    );
    expect(document.activeElement).toBe(query);
    expect(requestCounts()).toEqual(before);

    await click(more);
    await waitForText(pageThree.title);
    expect(apiMocks.getNewsFeed).toHaveBeenLastCalledWith({
      q: "source query",
      ticker: "MIX.TW",
      source: "ibkr",
      content: "full",
      days: 30,
      limit: 50,
      offset: 100,
    });
    expect(host!.textContent).toContain(MARKET_TITLE);
    expect(host!.textContent).toContain(pageTwo.title);
    expect(host!.textContent).toContain(pageThree.title);
  });

  it("renders Market and Seeking Alpha load failures without raw detail", async () => {
    apiMocks.getNewsFeed.mockReset().mockRejectedValue(
      structuredError("market_fixture_failed", "/news/feed?q=private"),
    );
    await mount();
    await waitForText("無法載入市場新聞。");
    expect(host!.querySelector("[role='alert']")?.textContent).toContain("重試");
    expect(host!.innerHTML).not.toContain(RAW_ERROR);
    expect(host!.innerHTML).not.toContain(RAW_DIAGNOSTIC);

    unmountNews();
    apiMocks.getNewsFeed.mockReset()
      .mockResolvedValueOnce(marketFeed({ items: [marketRows[2]], total: 2 }))
      .mockRejectedValueOnce(structuredError("more_fixture_failed", "/news/feed?offset=50"))
      .mockResolvedValueOnce(marketFeed({ items: [marketRows[1]], total: 2 }));
    await mount();
    await waitForText("Terminal headline");
    const terminalItem = host!.querySelector(".news-item");
    await click(buttonByText("載入更多"));
    await waitForText("無法載入更多新聞。");
    const failedPageRequest = apiMocks.getNewsFeed.mock.calls.at(-1)?.[0];
    expect(failedPageRequest).toEqual({
      q: undefined,
      ticker: undefined,
      source: "auto",
      content: "all",
      days: 7,
      limit: 50,
      offset: 50,
    });
    expect(host!.textContent).toContain("Terminal headline");
    expect(host!.innerHTML).not.toContain(RAW_ERROR);
    expect(host!.innerHTML).not.toContain(RAW_DIAGNOSTIC);
    await click(buttonByText("重試"));
    await waitForText("Retryable headline");
    expect(apiMocks.getNewsFeed.mock.calls.at(-1)?.[0]).toEqual(failedPageRequest);
    expect(apiMocks.getNewsFeed).toHaveBeenCalledTimes(3);
    expect(host!.querySelector(".news-item")).toBe(terminalItem);
    expect(host!.textContent).toContain("Terminal headline");
    expect(host!.textContent).toContain("Retryable headline");

    unmountNews();
    apiMocks.getNewsFeed.mockReset().mockResolvedValue(marketFeed());
    apiMocks.getSAFeed.mockReset().mockRejectedValue(
      structuredError("sa_fixture_failed", "/sa/feed?search=private"),
    );
    await mount();
    await change(modeSelect(), "sa");
    await waitForText("無法載入 Seeking Alpha 內容。");
    expect(host!.querySelector("[role='alert']")?.textContent).toContain("重試");
    expect(host!.innerHTML).not.toContain(RAW_ERROR);
    expect(host!.innerHTML).not.toContain(RAW_DIAGNOSTIC);
  });

  it("offers only the reviewed News and Data Sources recovery targets", async () => {
    const newsSource = readFileSync(resolve(import.meta.dirname, "News.tsx"), "utf8");
    const classifierStart = newsSource.indexOf("function classifySAFeedReason(");
    const classifierEnd = newsSource.indexOf("// --- Seeking Alpha evidence feed", classifierStart);
    const classifierSource = newsSource.slice(classifierStart, classifierEnd);
    expect(classifierStart).toBeGreaterThanOrEqual(0);
    expect(classifierEnd).toBeGreaterThan(classifierStart);
    expect(newsSource).toContain("function unreachableSAFeedReason(value: never): void");
    expect(newsSource).toContain("classifySAFeedReason(feed.empty_reason)");
    expect(classifierSource).toMatch(/switch\s*\(reason\)/u);
    expect(classifierSource).toMatch(/default:\s*unreachableSAFeedReason\(reason\)/u);
    expect(classifierSource).not.toMatch(/\bnew\s+Set\b|\.has\s*\(/u);

    const onNavigateTarget = vi.fn();
    apiMocks.getNewsFeed.mockReset().mockResolvedValue(marketFeed({
      available: false,
      items: [],
      total: 0,
      sources: {},
      days: {},
      content_counts: { full: 0, headline_only: 0, unknown: 0 },
    }));
    await mount({ onNavigateTarget });
    await waitForText("本地新聞庫尚未建立 — 到設定 → 市場資料建立本地市場庫。");
    await click(buttonByText("前往新聞資料"));
    expect(onNavigateTarget).toHaveBeenLastCalledWith({
      kind: "settings_section",
      section: "news_storage",
    });

    for (const reason of SA_STORE_PATH_REASONS) {
      unmountNews();
      onNavigateTarget.mockClear();
      apiMocks.getNewsFeed.mockReset().mockResolvedValue(marketFeed());
      apiMocks.getSAFeed.mockReset().mockResolvedValue(unavailableSaFeed(reason));
      await mount({ onNavigateTarget });
      await change(modeSelect(), "sa");
      await waitForText(unavailableCopy(reason, "zh-Hant"));
      await click(buttonByText("前往資料來源與排程"));
      expect(onNavigateTarget, reason).toHaveBeenLastCalledWith({
        kind: "settings_section",
        section: "data_sources",
      });
    }

    unmountNews();
    onNavigateTarget.mockClear();
    apiMocks.getSAFeed.mockReset().mockResolvedValue({
      ...saFeed,
      available: true,
      items: [],
      total: 0,
      by_type: {},
      by_day: {},
      empty_reason: "no_items_in_window",
    });
    await mount({ onNavigateTarget });
    await change(modeSelect(), "sa");
    await waitForText("此條件下沒有 Seeking Alpha 內容。");
    expect(host!.textContent).not.toContain("前往資料來源與排程");
    expect(host!.textContent).not.toContain("前往新聞資料");
    expect(onNavigateTarget).not.toHaveBeenCalled();

    unmountNews();
    onNavigateTarget.mockClear();
    apiMocks.getSAFeed.mockReset().mockResolvedValue(
      unavailableSaFeed("backend_unavailable", { items: [], total: 0, by_type: {}, by_day: {} }),
    );
    await mount({ onNavigateTarget });
    await change(modeSelect(), "sa");
    await waitForText("Seeking Alpha 資料尚未就緒。");
    expect(host!.textContent).not.toContain("前往資料來源與排程");
    expect(onNavigateTarget).not.toHaveBeenCalled();

    unmountNews();
    apiMocks.getSAFeed.mockReset().mockRejectedValue(
      structuredError("sa_extension_health_unavailable", "/sa/extension-health"),
    );
    await mount({ onNavigateTarget });
    await change(modeSelect(), "sa");
    await waitForText("無法載入 Seeking Alpha 內容。");
    await click(buttonByText("前往資料來源與排程"));
    expect(onNavigateTarget).toHaveBeenLastCalledWith({
      kind: "settings_section",
      section: "data_sources",
    });

    unmountNews();
    onNavigateTarget.mockClear();
    apiMocks.getNewsFeed.mockReset().mockRejectedValue(
      structuredError("provider_config_missing", "/news/feed"),
    );
    await mount({ onNavigateTarget });
    await waitForText("無法載入市場新聞。");
    expect(host!.textContent).not.toContain("前往 Provider 登入與憑證");
    expect(host!.textContent).not.toContain("前往資料來源與排程");
    expect(host!.textContent).not.toContain("前往新聞資料");
    expect(onNavigateTarget).not.toHaveBeenCalled();
  });

  it("renders typed SA store availability copy in both locales", async () => {
    for (const locale of ["zh-Hant", "en"] as const) {
      for (const reason of UNAVAILABLE_SA_FEED_REASONS) {
        unmountNews();
        await switchLocale(locale);
        apiMocks.getSAFeed.mockReset().mockResolvedValue(unavailableSaFeed(reason));
        await mount();
        await change(modeSelect(), "sa");
        await waitForText(unavailableCopy(reason, locale));
      }
    }
  });

  it("hides all feed claims and controls for every unavailable SA reason", async () => {
    for (const reason of UNAVAILABLE_SA_FEED_REASONS) {
      unmountNews();
      apiMocks.getSAFeed.mockReset().mockResolvedValue(unavailableSaFeed(reason));
      await mount();
      await change(modeSelect(), "sa");
      await waitForText(unavailableCopy(reason, "zh-Hant"));

      expect(host!.querySelector(".news-stats"), `${reason}: statistics`).toBeNull();
      expect(host!.querySelector(".news-item"), `${reason}: rows`).toBeNull();
      expect(host!.textContent, `${reason}: source item`).not.toContain(SA_TITLE);
      expect(host!.textContent, `${reason}: facets`).not.toContain("分析文章 9");
      expect(host!.textContent, `${reason}: pagination`).not.toContain("載入更多");

      unmountNews();
      apiMocks.getSAFeed.mockReset().mockResolvedValue(unavailableSaFeed(reason, {
        items: [],
        total: 0,
        by_type: {},
        by_day: {},
      }));
      await mount();
      await change(modeSelect(), "sa");
      await waitForText(unavailableCopy(reason, "zh-Hant"));
      expect(host!.textContent, `${reason}: valid-empty copy`)
        .not.toContain("此條件下沒有 Seeking Alpha 內容。");
    }
  });

  it("keeps an in-flight page response and renders completion in the active locale", async () => {
    const pageRequest = deferred<NewsFeedResponse>();
    apiMocks.getNewsFeed.mockImplementation((params: Record<string, unknown>) => (
      params.offset === 50
        ? pageRequest.promise
        : Promise.resolve(marketFeed({ items: [marketRows[2]], total: 2 }))
    ));
    await mount();
    await waitForText("Terminal headline");
    await click(buttonByText("載入更多"));
    expect(apiMocks.getNewsFeed).toHaveBeenCalledTimes(2);
    const before = requestCounts();

    await switchLocale("en");
    expect(requestCounts()).toEqual(before);
    await act(async () => pageRequest.resolve(marketFeed({
      items: [marketRows[1]],
      total: 2,
    })));
    await waitForText("Retryable headline");

    expect(host!.textContent).toContain("Terminal headline");
    expect(host!.textContent).toContain("Retryable headline");
    expect(host!.textContent).toContain("Title only · Source did not provide content");
    expect(host!.textContent).toContain("Title only · Content pending");
    expect(host!.textContent).not.toContain("僅標題 ·");
    expect(apiMocks.getNewsFeed).toHaveBeenLastCalledWith(expect.objectContaining({
      content: "all",
      offset: 50,
    }));
    expect(apiMocks.getNewsFeed).toHaveBeenCalledTimes(2);
  });
});
