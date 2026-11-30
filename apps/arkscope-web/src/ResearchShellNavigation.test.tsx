/** @vitest-environment jsdom */
import React from "react";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, describe, expect, it, vi } from "vitest";

import type {
  InvestorProfileResponse,
  ModelCatalog,
  ModelTask,
  ResearchMessageDTO,
  ResearchRunDTO,
  ResearchThreadDTO,
  RuntimeConfig,
  TaskRoute,
} from "./api";
import { ResearchView } from "./Research";
import type { ResearchNavigationRequest } from "./shell/navigation";

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean })
  .IS_REACT_ACT_ENVIRONMENT = true;

const taskRoute = (task: ModelTask): TaskRoute => ({
  task,
  provider: "openai",
  model: "gpt-6-luna",
  effort: "high",
  source: "db",

  warning: null,
});

const RUNTIME: RuntimeConfig = {
  anthropic: {
    model: "claude-sonnet-5-5",
    model_advanced: "claude-opus-5-5",
    effort: null,
    thinking: false,
    key_set: true,
    credentials: [],
  },
  openai: {
    model: "gpt-6-luna",
    model_advanced: "gpt-6.1-sol",
    reasoning_effort: "high",
    key_set: true,
    credentials: [],
  },
  card_synthesis: taskRoute("card_synthesis"),
  card_translation: taskRoute("card_translation"),
  ai_research: taskRoute("ai_research"),
  research_runtime: {
    max_tool_calls: 60,
    session_timeout_s: 900,
    per_tool_timeout_s: 45,
    source: "db",
    db_saved: true,
    warning: null,
  },
  data_keys: {},
};

const CATALOG: ModelCatalog = {
  providers: ["openai", "anthropic"],
  tasks: [{
    id: "ai_research",
    label: "AI 研究",
    description: "",
    default_provider: "openai",
    recommended_model: "gpt-6-luna",
  }],
  current_model_ids: ["gpt-6-luna", "claude-sonnet-5-5"],
  models: [],
  effort_options: {
    openai: [{
      id: "high",
      provider: "openai",
      label: "high",
      description: "",
      applies_to_card_tasks: false,
    }],
    anthropic: [],
  },
  routes: {
    card_synthesis: taskRoute("card_synthesis"),
    card_translation: taskRoute("card_translation"),
    ai_research: taskRoute("ai_research"),
  },
  credentials: { openai: [], anthropic: [] },

  effective: {
    providers: {
      openai: { credential_id: "local:7", auth_mode: "api_key", label: "OpenAI API" },
      anthropic: { credential_id: "local:4", auth_mode: "api_key", label: "Anthropic API" },
    },
    tasks: {
      ai_research: {
        verified: [],
        advanced: [],
        cache_state: "ok",
        discovered_at: "2026-07-17T00:00:00Z",
        current_provider: "openai",
        providers: {
          openai: {
            executable: true,
            reason_code: null,
            cache_state: "ok",
            discovered_at: "2026-07-17T00:00:00Z",
            models: [{
              id: "gpt-6-luna",
              label: "gpt-6-luna",
              status: "visible",
              visible_to_credential: true,
              eligible: true,
              reason_code: null,
              thinking_mode: "none",
              effort_options: ["high"],
            }],
          },
          anthropic: {
            executable: true,
            reason_code: null,
            cache_state: "seed_only",
            discovered_at: null,
            models: [{
              id: "claude-sonnet-5-5",
              label: "claude-sonnet-5-5",
              status: "seed",
              visible_to_credential: null,
              eligible: true,
              reason_code: null,
              thinking_mode: "adaptive_default_on",
              effort_options: ["high"],
            }],
          },
        },
      },
    },
  },
};

const PROFILE: InvestorProfileResponse = {
  profile: {
    enabled: false,
    primary_preset: "balanced",
    risk_appetite: null,
    risk_capacity: null,
    risk_mismatch: "none",
    holding_horizon: "",
    drawdown_tolerance_pct: null,
    concentration_limit_pct: null,
    preferred_edge: [],
    avoidances: [],
    behavioral_flags: [],
    freeform_notes: "",
    default_stance: "off",
    skill_mode: "off",
    last_reviewed_at: null,
    updated_at: null,
  },
  effective_stance: "off",
  trace: {
    profile_active: false,
    assistant_stance: "off",
    skill_mode: "off",
    suggested_skills: [],
    applied_skills: [],
  },
  context_preview: "",
};

function run(
  id: string,
  threadId: string,
  status: ResearchRunDTO["status"],
): ResearchRunDTO {
  return {
    id,
    thread_id: threadId,
    status,
    question: "What changed?",
    ticker: "MU",
    provider: "openai",
    model: "gpt-6-luna",
    effort: "high",
    auth_mode: "api_key",
    credential_id: "local:7",
    started_at: status === "queued" ? null : "2026-07-17T00:01:00Z",
    completed_at: ["queued", "running"].includes(status) ? null : "2026-07-17T00:02:00Z",
    error: null,
    token_usage: status === "succeeded" ? { input_tokens: 10, output_tokens: 5 } : null,
    created_at: "2026-07-17T00:00:00Z",
    updated_at: "2026-07-17T00:02:00Z",
  };
}

function thread(
  id: string,
  title: string,
  activeRun: ResearchRunDTO | null = null,
): ResearchThreadDTO {
  return {
    id,
    title,
    ticker: "MU",
    provider: "openai",
    model: "gpt-6-luna",
    created_at: "2026-07-17T00:00:00Z",
    updated_at: "2026-07-17T00:02:00Z",
    active_run: activeRun,
  };
}

function persistedMessage(
  role: ResearchMessageDTO["role"],
  content: string,
  isError = false,
): ResearchMessageDTO {
  return {
    role,
    content,
    provider: role === "assistant" ? "openai" : null,
    model: role === "assistant" ? "gpt-6-luna" : null,
    effort: role === "assistant" ? "high" : null,
    tools_used: [],
    tool_calls: [],
    token_usage: null,
    tickers: null,
    elapsed_seconds: role === "assistant" ? 1 : null,
    is_error: isError,
    created_at: "2026-07-17T00:03:00Z",
  };
}

function json(value: unknown, status = 200): Response {
  return new Response(JSON.stringify(value), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

function stubResearchFetch({
  threads,
  exactThreads = {},
  exactResponses = {},
  messages = {},
  messageResponses = {},
  messageResponseQueues = {},
  patchResponses = {},
  threadResponse,
  createdRun,
  replayRun,
  order,
  selectionResponses,
}: {
  threads: ResearchThreadDTO[];
  exactThreads?: Record<string, ResearchThreadDTO>;
  exactResponses?: Record<string, Response | Promise<Response>>;
  messages?: Record<string, ResearchMessageDTO[]>;
  messageResponses?: Record<string, Response | Promise<Response>>;
  messageResponseQueues?: Record<string, Array<Response | Promise<Response>>>;
  patchResponses?: Record<string, ResearchThreadDTO>;
  threadResponse?: Response | Promise<Response>;
  createdRun?: ResearchRunDTO;
  replayRun?: ResearchRunDTO;
  order?: string[];
  selectionResponses?: Response[];
}) {
  const patchedThreads: Record<string, ResearchThreadDTO> = {};
  let pendingThreadResponse = threadResponse;
  return vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
    const url = new URL(String(input));
    const path = `${url.pathname}${url.search}`;
    if (path === "/config/runtime") return json(RUNTIME);
    if (path === "/query/providers") {
      return json({ providers: { openai: { available: true }, anthropic: { available: true } } });
    }
    if (path === "/config/model-catalog") return json(CATALOG);
    if (path === "/profile/investor") return json(PROFILE);
    if (url.pathname === "/research/threads" && (init?.method ?? "GET") === "GET") {
      if (pendingThreadResponse) {
        const response = pendingThreadResponse;
        pendingThreadResponse = undefined;
        return await response;
      }
      return json({
        threads: threads.map((thread) => patchedThreads[thread.id] ?? thread),
        total: threads.length,
        limit: Number(url.searchParams.get("limit") ?? 50),
        offset: Number(url.searchParams.get("offset") ?? 0),
      });
    }
    const exactMatch = url.pathname.match(/^\/research\/threads\/([^/]+)$/);
    if (exactMatch && (init?.method ?? "GET") === "GET") {
      const threadId = decodeURIComponent(exactMatch[1]);
      const exactResponse = exactResponses[threadId];
      if (exactResponse) return await exactResponse;
      const found = patchedThreads[threadId]
        ?? exactThreads[threadId]
        ?? threads.find((candidate) => candidate.id === threadId);
      return found ? json({ thread: found }) : json({ detail: "thread not found" }, 404);
    }
    if (exactMatch && init?.method === "PATCH") {
      const threadId = decodeURIComponent(exactMatch[1]);
      const patch = JSON.parse(String(init.body ?? "{}")) as { title?: string };
      const found = patchResponses[threadId]
        ?? patchedThreads[threadId]
        ?? exactThreads[threadId]
        ?? threads.find((candidate) => candidate.id === threadId);
      if (!found) return json({ detail: "thread not found" }, 404);
      const updated = { ...found, ...(patch.title === undefined ? {} : { title: patch.title }) };
      patchedThreads[threadId] = updated;
      return json({ thread: updated });
    }
    if (/^\/research\/threads\/[^/]+\/selection$/.test(url.pathname)) {
      const queued = selectionResponses?.shift();
      if (queued) return queued;
      return json({ provider: "openai", model: "gpt-6-luna", effort: "high" });
    }
    if (/^\/research\/threads\/[^/]+\/messages$/.test(url.pathname)) {
      const threadId = decodeURIComponent(url.pathname.split("/")[3] ?? "");
      const queuedResponse = messageResponseQueues[threadId]?.shift();
      if (queuedResponse) return await queuedResponse;
      const response = messageResponses[threadId];
      if (response) return await response;
      return json({ thread_id: threadId, messages: messages[threadId] ?? [] });
    }
    if (path === "/research/runs" && init?.method === "POST" && createdRun) {
      order?.push("create-request");
      return json({ run: createdRun });
    }
    if (/^\/research\/runs\/[^/]+\/events\?after=0$/.test(path) && replayRun) {
      order?.push("events-request");
      return json({ run: replayRun, events: [], has_more: false });
    }
    if (/^\/research\/runs\/[^/]+\/events\?after=0$/.test(path)) {
      const runId = decodeURIComponent(url.pathname.split("/")[3] ?? "");
      const active = [...threads, ...Object.values(exactThreads)]
        .map((candidate) => candidate.active_run)
        .find((candidate) => candidate?.id === runId);
      if (active) {
        return json({
          run: {
            ...active,
            status: "interrupted",
            completed_at: "2026-07-17T00:02:00Z",
          },
          events: [],
          has_more: false,
        });
      }
    }
    throw new Error(`unhandled test request: ${init?.method ?? "GET"} ${path}`);
  });
}

let root: ReturnType<typeof createRoot> | null = null;
let host: HTMLDivElement | null = null;

async function flush() {
  await act(async () => {
    for (let index = 0; index < 12; index += 1) await Promise.resolve();
    await new Promise<void>((resolve) => window.setTimeout(resolve, 0));
    for (let index = 0; index < 4; index += 1) await Promise.resolve();
  });
}

async function mountResearch({
  navigationRequest,
  onObserveRun = vi.fn(),
  strictMode = false,
  runtime,
}: {
  navigationRequest?: ResearchNavigationRequest | null;
  onObserveRun?: (run: ResearchRunDTO, title?: string) => void;
  strictMode?: boolean;
  runtime?: RuntimeConfig;
} = {}) {
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  const render = async (nextRequest = navigationRequest) => {
    await act(async () => {
      const view = (
        <ResearchView
          onOpenTicker={vi.fn()}
          navigationRequest={nextRequest}
          runtime={runtime}
          onObserveRun={onObserveRun}
        />
      );
      root!.render(strictMode ? <React.StrictMode>{view}</React.StrictMode> : view);
    });
    await flush();
  };
  await render();
  return { host, render, onObserveRun };
}

async function click(element: Element) {
  await act(async () => {
    element.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    await Promise.resolve();
  });
}

async function setInput(element: HTMLInputElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
  await act(async () => {
    setter?.call(element, value);
    element.dispatchEvent(new Event("input", { bubbles: true }));
    await Promise.resolve();
  });
}

function historyThreadButton(title: string): HTMLButtonElement {
  const match = document.querySelector(`button[aria-label='開啟對話 ${title}']`);
  if (!match) throw new Error(`history thread button not found: ${title}`);
  return match as HTMLButtonElement;
}

afterEach(() => {
  if (root) act(() => root!.unmount());
  root = null;
  host?.remove();
  host = null;
  window.sessionStorage.clear();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("Research shell navigation", () => {
  it("opens selected SA sources as an unsent new question and keeps source kinds distinct on submit", async () => {
    const fetchMock = stubResearchFetch({threads:[thread("old-thread","Old thread")]});
    vi.stubGlobal("fetch",fetchMock);
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId","old-thread");
    const {render}=await mountResearch();
    await setInput(host!.querySelector<HTMLInputElement>("input.news-ticker")!,"PREVIOUS");
    await render({sequence:1,target:{kind:"research_sources",sources:[
      {type:"article",id:"42",title:"Analysis"}, {type:"market_news",id:"42",title:"Bulletin"},
      {type:"article",id:"remove",title:"Not for this question"},
    ]}});
    const posts=()=>fetchMock.mock.calls.filter(([i,opts])=>new URL(String(i)).pathname==="/research/runs" && opts?.method==="POST");
    expect(posts()).toHaveLength(0);
    expect(host!.textContent).toContain("Bulletin");
    await click(host!.querySelector('[aria-label="本次提問移除「Not for this question」"]')!);
    const field=host!.querySelector("textarea")!;
    await act(async()=>{Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,"value")!.set!.call(field,"Compare these sources");
      field.dispatchEvent(new Event("input",{bubbles:true}));});
    const send=Array.from(host!.querySelectorAll("button")).find(b=>b.textContent?.trim()==="送出")!;
    await vi.waitFor(()=>expect(send.disabled).toBe(false)); await click(send);
    expect(posts()).toHaveLength(1);
    const body=JSON.parse(String(posts()[0][1]?.body));
    expect(body.thread_id).not.toBe("old-thread");
    expect(body.ticker).toBeNull();
    expect(body.question).toContain("Compare these sources");
    expect(JSON.parse(body.question.split("\n").at(-1))).toEqual([
      {title:"Analysis",tool:"get_sa_article_detail",article_id:"42"},{title:"Bulletin",tool:"get_sa_feed",news_id:"42"}]);
    const bubble=host!.querySelector(".research-bubble.user")!;
    expect(bubble.textContent).toContain("Compare these sources"); expect(bubble.textContent).toContain("Bulletin");
    expect(bubble.textContent).not.toContain("get_sa_feed");
    expect(host!.querySelector(".research-input .sa-news-selection")).toBeNull();
  });
  it("warns against the active tool budget and sends all sources only after explicit confirmation", async () => {
    const fetchMock=stubResearchFetch({threads:[]});
    vi.stubGlobal("fetch",fetchMock);
    const sources=Array.from({length:4},(_,i)=>({type:"article" as const,id:String(i),title:"Source "+i}));
    await mountResearch({navigationRequest:{sequence:1,target:{kind:"research_sources",sources}},
      runtime:{...RUNTIME,research_runtime:{...RUNTIME.research_runtime,max_tool_calls:3}}});
    const posts=()=>fetchMock.mock.calls.filter(([i,o])=>new URL(String(i)).pathname==="/research/runs" && o?.method==="POST");
    const field=host!.querySelector("textarea")!;
    const draft=host!.querySelector(".research-input .sa-news-selection")!;
    expect(draft.querySelector('[role="status"]')?.textContent).toMatch(/4.*3/);
    await act(async()=>{Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,"value")!.set!.call(field,"Compare all");
      field.dispatchEvent(new Event("input",{bubbles:true}));});
    const enter=()=>act(async()=>{field.dispatchEvent(new KeyboardEvent("keydown",{key:"Enter",bubbles:true}));});
    await enter();
    const dialog=()=>document.querySelector<HTMLElement>('[role="dialog"]')!;
    expect(dialog().textContent).toMatch(/4.*3/);
    await click(dialog().querySelector("button")!);
    expect(posts()).toHaveLength(0); expect(field.value).toBe("Compare all");
    await click(Array.from(host!.querySelectorAll("button")).find(b=>b.textContent?.trim()==="送出")!);
    await click(Array.from(dialog().querySelectorAll("button")).find(b=>b.textContent==="仍要送出")!);
    expect(posts()).toHaveLength(1);
    expect(JSON.parse(JSON.parse(String(posts()[0][1]?.body)).question.split("\n").at(-1))).toHaveLength(4);
  });
  it("consumes a sequenced thread target after hydration and preserves later local thread selection", async () => {
    const target = {
      ...thread("thread-b", "Thread B"),
      archived_at: "2026-07-17T02:00:00Z",
    };
    const fetchMock = stubResearchFetch({
      threads: [thread("thread-a", "Thread A")],
      exactThreads: { "thread-b": target },
      messages: {
        "thread-b": [
          persistedMessage("user", "Retry this research"),
          persistedMessage("assistant", "Provider failed", true),
        ],
      },
    });
    vi.stubGlobal("fetch", fetchMock);
    const request = (sequence: number): ResearchNavigationRequest => ({
      sequence,
      target: { kind: "research_thread", threadId: "thread-b", runId: "source-run" },
    });
    const mounted = await mountResearch({ navigationRequest: request(1) });

    expect(host!.querySelector(".research-threads")).toBeNull();
    expect(host!.querySelector(".research-conversation-title")?.textContent).toBe("Thread B");
    const messageRequests = () => fetchMock.mock.calls
      .map(([input]) => new URL(String(input)).pathname)
      .filter((requestPath) => requestPath.endsWith("/messages"));
    expect(messageRequests()).toEqual(["/research/threads/thread-b/messages"]);
    expect(Array.from(host!.querySelectorAll("button")).some(
      (candidate) => candidate.textContent?.trim() === "重試",
    )).toBe(false);

    const history = Array.from(host!.querySelectorAll("button"))
      .find((candidate) => candidate.textContent?.trim() === "歷史");
    expect(history).toBeDefined();
    await click(history!);
    await click(historyThreadButton("Thread A"));
    expect(host!.querySelector(".research-conversation-title")?.textContent).toBe("Thread A");
    expect(messageRequests()).toEqual([
      "/research/threads/thread-b/messages",
      "/research/threads/thread-a/messages",
    ]);

    await mounted.render(request(1));
    expect(host!.querySelector(".research-conversation-title")?.textContent).toBe("Thread A");

    await mounted.render(request(2));
    expect(host!.querySelector(".research-conversation-title")?.textContent).toBe("Thread B");
  });

  it("hydrates an exact shell target during the StrictMode effect replay used by the app", async () => {
    const target = {
      ...thread("thread-b", "Archived Thread B"),
      archived_at: "2026-07-17T02:00:00Z",
    };
    const fetchMock = stubResearchFetch({
      threads: [thread("thread-a", "Thread A")],
      exactThreads: { "thread-b": target },
      messages: {
        "thread-b": [persistedMessage("assistant", "Exact archived result")],
      },
    });
    vi.stubGlobal("fetch", fetchMock);
    const navigationRequest: ResearchNavigationRequest = {
      sequence: 1,
      target: { kind: "research_thread", threadId: "thread-b", runId: "source-run" },
    };

    await mountResearch({ navigationRequest, strictMode: true });

    expect(host!.querySelector(".research-conversation-title")?.textContent)
      .toBe("Archived Thread B");
    expect(host!.textContent).toContain("Exact archived result");
  });

  it.each(["a", "b", "c"])("keeps the intended target after deleting thread %s during delayed ID navigation", async deleted => {
    const rows = [thread("thread-a", "Thread A"), thread("thread-b", "Thread B"), thread("thread-c", "Thread C")];
    const target = rows[0];
    const detail = deferred<Response>();
    const fetchMock = stubResearchFetch({
      threads: rows,
      exactResponses: { "thread-a": detail.promise },
      messages: {
        "thread-a": [persistedMessage("assistant", "Answer from A")],
        "thread-b": [persistedMessage("assistant", "Answer from B")],
      },
    });
    const bodies: Array<Record<string, unknown>> = [];
    let accepted: ResearchRunDTO;
    vi.stubGlobal("fetch", (input: string | URL | Request, init?: RequestInit) => {
      const path = new URL(String(input)).pathname;
      if (init?.method === "DELETE") {
        const id = path.split("/").at(-1)!;
        rows.splice(rows.findIndex(row => row.id === id), 1);
        return Promise.resolve(json({ thread_id: id, deleted: true }));
      }
      if (path === "/research/runs" && init?.method === "POST") {
        const body = JSON.parse(String(init.body));
        bodies.push(body);
        accepted = { ...run("accepted", body.thread_id, "succeeded"), question: body.question };
        return Promise.resolve(json({ run: accepted }));
      }
      if (path === "/research/runs/accepted/events") return Promise.resolve(json({ run: accepted, events: [], has_more: false }));
      return fetchMock(input, init);
    });
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "thread-b");
    const mounted = await mountResearch({ strictMode: true });
    expect(host!.querySelector(".research-conversation-title")?.textContent).toBe("Thread B");
    const textarea = host!.querySelector("textarea")!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(textarea, "Retain intended draft");
      textarea.dispatchEvent(new Event("input", { bubbles: true }));
    });
    await mounted.render({ sequence: 1, target: { kind: "research_thread", threadId: "thread-a", runId: "source-run" } });
    const button = (name: string) => Array.from(document.querySelectorAll("button"))
      .find(candidate => candidate.textContent?.trim() === name)!;
    expect(button("送出").disabled).toBe(true);
    expect(window.sessionStorage.getItem("arkscope.aiResearch.activeThreadId")).toBe("thread-a");
    await click(button("歷史"));
    await click(document.querySelector(`[aria-label='永久刪除 Thread ${deleted.toUpperCase()}']`)!);
    await click(button("永久刪除"));
    await flush();
    await click(document.querySelector("[aria-label='關閉']")!);
    expect(textarea.value).toBe("Retain intended draft");
    expect(bodies).toEqual([]);
    if (deleted === "a") {
      expect.soft(host!.querySelector(".research-conversation-title")?.textContent).toBe("新對話");
      expect(window.sessionStorage.getItem("arkscope.aiResearch.activeThreadId")).toBeNull();
      expect(button("送出").disabled).toBe(false);
      await click(button("送出"));
    } else {
      expect(button("送出").disabled).toBe(true);
      expect(window.sessionStorage.getItem("arkscope.aiResearch.activeThreadId")).toBe("thread-a");
    }
    detail.resolve(json({ thread: target }));
    await flush();
    if (deleted === "a") expect(host!.textContent).not.toContain("Answer from A");
    else {
      expect(host!.querySelector(".research-conversation-title")?.textContent).toBe("Thread A");
      expect(host!.textContent).toContain("Answer from A");
      expect(button("送出").disabled).toBe(false);
      await click(button("送出"));
    }
    expect(bodies).toHaveLength(1);
    if (deleted === "a") expect(bodies[0].thread_id).not.toMatch(/^thread-[abc]$/);
    else expect(bodies[0].thread_id).toBe("thread-a");
    expect(bodies[0]).toMatchObject({ question: "Retain intended draft", provider: "openai", model: "gpt-6-luna", effort: "high" });
  });

  it("reports each hydrated active run to the shell observer", async () => {
    const active = run("active-run", "active-thread", "running");
    const stale = run("stale-run", "stale-thread", "running");
    const threadPage = deferred<Response>();
    const activeMessages = deferred<Response>();
    const fetchMock = stubResearchFetch({
      threads: [
        thread("active-thread", "Active research"),
        thread("stale-thread", "Stale research", stale),
      ],
      exactThreads: { "active-thread": thread("active-thread", "Active research", active) },
      patchResponses: {
        "stale-thread": {
          ...thread("stale-thread", "Stale research complete"),
          latest_run_status: "succeeded",
        },
      },
      threadResponse: threadPage.promise,
      messageResponseQueues: {
        "active-thread": [
          json({ thread_id: "active-thread", messages: [] }),
          activeMessages.promise,
        ],
      },
    });
    vi.stubGlobal("fetch", fetchMock);
    const onObserveRun = vi.fn();
    const mounted = await mountResearch({ onObserveRun });

    const newThread = Array.from(host!.querySelectorAll("button"))
      .find((candidate) => candidate.textContent?.trim() === "新研究");
    await click(newThread!);
    threadPage.resolve(json({
      threads: [
        thread("active-thread", "Active research"),
        thread("stale-thread", "Stale research", stale),
      ],
      total: 2,
      limit: 50,
      offset: 0,
    }));
    await flush();

    expect(host!.querySelector(".research-conversation-title")?.textContent).toBe("新對話");
    const history = Array.from(host!.querySelectorAll("button"))
      .find((candidate) => candidate.textContent?.trim() === "歷史");
    await click(history!);
    expect(onObserveRun.mock.calls.filter(([observed]) => observed.id === stale.id)).toHaveLength(1);
    await click(document.querySelector("[aria-label='重新命名 Stale research']")!);
    await setInput(document.querySelector<HTMLInputElement>("[aria-label='對話名稱']")!, "Stale renamed");
    await click(Array.from(document.querySelectorAll("button"))
      .find((candidate) => candidate.textContent?.trim() === "儲存名稱")!);
    await vi.waitFor(() => expect(document.body.textContent).toContain("Stale renamed"));
    expect(onObserveRun.mock.calls.filter(([observed]) => observed.id === stale.id)).toHaveLength(1);
    await click(historyThreadButton("Active research"));
    const navigation: ResearchNavigationRequest = {
      sequence: 11,
      target: { kind: "research_thread", threadId: "active-thread", runId: "active-run" },
    };
    await mounted.render(navigation);
    expect(onObserveRun).toHaveBeenCalledWith(active, "Active research");
    expect(fetchMock.mock.calls.some(([input]) => (
      new URL(String(input)).pathname === "/research/runs/active-run/events"
    ))).toBe(false);

    activeMessages.resolve(json({ thread_id: "active-thread", messages: [] }));
    await flush();
    await vi.waitFor(() => expect(fetchMock.mock.calls.some(([input]) => (
      new URL(String(input)).pathname === "/research/runs/active-run/events"
    ))).toBe(true));
  });

  it("preserves thread load errors but does not require historical selection to use Settings", async () => {
    const transientFetch = stubResearchFetch({
      threads: [thread("thread-a", "Thread A")],
      exactResponses: { "transient-thread": json({ detail: "temporary failure" }, 500) },
    });
    vi.stubGlobal("fetch", transientFetch);
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "transient-thread");
    await mountResearch();

    expect(host!.querySelector(".research-conversation-title")?.textContent).toBe("無法載入研究歷史");
    expect(host!.textContent).toContain("暫時無法載入指定的研究對話");
    expect(window.sessionStorage.getItem("arkscope.aiResearch.activeThreadId")).toBe("transient-thread");

    await act(async () => root!.unmount());
    root = null;
    host!.remove();
    host = null;

    const fetchMock = stubResearchFetch({
      threads: [thread("thread-a", "Thread A")],
      selectionResponses: [
        json({ detail: "temporary failure" }, 500),
        json({ provider: "openai", model: "gpt-6-luna", effort: "high" }),
      ],
    });
    vi.stubGlobal("fetch", fetchMock);
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "missing-thread");
    await mountResearch();

    expect(host!.querySelector(".research-conversation-title")?.textContent).toBe("無法載入研究歷史");
    expect(window.sessionStorage.getItem("arkscope.aiResearch.activeThreadId")).toBe("missing-thread");
    await click(Array.from(host!.querySelectorAll("button")).find(candidate => candidate.textContent?.trim() === "歷史")!);
    await click(historyThreadButton("Thread A"));
    await flush();
    expect(host!.querySelector(".research-conversation-title")?.textContent).toBe("Thread A");

    expect(host!.textContent).not.toContain("無法確認此對話上次使用的模型");
    expect(host!.textContent).toContain("研究模型：openai · gpt-6-luna · high");
    const selectionCalls = fetchMock.mock.calls.filter(([input]) => (
      new URL(String(input)).pathname === "/research/threads/thread-a/selection"
    ));
    expect(selectionCalls).toHaveLength(0);
  });

  it("reports a created run before replay and reports the terminal replay DTO", async () => {
    const created = run("new-run", "thread-a", "running");
    const terminal = run("new-run", "thread-a", "succeeded");
    const order: string[] = [];
    const fetchMock = stubResearchFetch({
      threads: [thread("thread-a", "Thread A")],
      createdRun: created,
      replayRun: terminal,
      order,
    });
    vi.stubGlobal("fetch", fetchMock);
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "thread-a");
    const onObserveRun = vi.fn((observed: ResearchRunDTO) => {
      order.push(`observe-${observed.status}`);
    });
    const mounted = await mountResearch({ onObserveRun });
    await mounted.render();
    const selectionCall = fetchMock.mock.calls.find(([input]) => (
      new URL(String(input)).pathname === "/research/threads/thread-a/selection"
    ));
    expect(selectionCall).toBeUndefined();
    let openAiRoute: HTMLButtonElement | undefined;
    await vi.waitFor(() => {
      openAiRoute = Array.from(host!.querySelectorAll<HTMLButtonElement>(".research-providerbar button"))
        .find((candidate) => candidate.textContent?.includes("OpenAI"));
      expect(openAiRoute).toBeDefined();
    });
    await click(openAiRoute!);
    await vi.waitFor(() => {
      expect(host!.textContent).toContain("研究模型：openai · gpt-6-luna · high");
    });
    const textarea = host!.querySelector("textarea[placeholder^='輸入問題']") as HTMLTextAreaElement;
    const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")?.set;
    await act(async () => {
      setter?.call(textarea, "Run a focused update");
      textarea.dispatchEvent(new Event("input", { bubbles: true }));
    });
    const send = Array.from(host!.querySelectorAll("button"))
      .find((candidate) => candidate.textContent?.trim() === "送出") as HTMLButtonElement;
    await vi.waitFor(() => expect(send.disabled).toBe(false));
    await click(send);
    await flush();

    expect(order.indexOf("observe-running")).toBeGreaterThan(order.indexOf("create-request"));
    expect(order.indexOf("observe-running")).toBeLessThan(order.indexOf("events-request"));
    expect(order.indexOf("observe-succeeded")).toBeGreaterThan(order.indexOf("events-request"));
    expect(onObserveRun).toHaveBeenCalledWith(terminal);
  });
});
