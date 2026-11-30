/** @vitest-environment jsdom */
import React, { useCallback, useRef, useState } from "react";
import { act } from "react";
import { createRoot } from "react-dom/client";
import i18n from "i18next";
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
import { ApiError, getResearchMessages, getResearchThread } from "./api";
import { ResearchHistoryDrawer } from "./ResearchHistoryDrawer";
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

type HistoryThread = ResearchThreadDTO & {
  archived_at: string | null;
  latest_run_status: ResearchRunDTO["status"] | null;
};

function run(id: string, threadId: string, status: ResearchRunDTO["status"]): ResearchRunDTO {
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
    token_usage: null,
    created_at: "2026-07-17T00:00:00Z",
    updated_at: "2026-07-17T00:02:00Z",
  };
}

function thread(
  id: string,
  title: string,
  options: {
    archivedAt?: string | null;
    latestRunStatus?: ResearchRunDTO["status"] | null;
    activeRun?: ResearchRunDTO | null;
    ticker?: string | null;
    updatedAt?: string;
  } = {},
): HistoryThread {
  return {
    id,
    title,
    ticker: options.ticker === undefined ? "MU" : options.ticker,
    provider: "openai",
    model: "gpt-6-luna",
    created_at: "2026-07-17T00:00:00Z",
    updated_at: options.updatedAt ?? "2026-07-17T00:02:00Z",
    archived_at: options.archivedAt ?? null,
    latest_run_status: options.latestRunStatus ?? null,
    active_run: options.activeRun ?? null,
  };
}

function message(content: string): ResearchMessageDTO {
  return {
    role: "assistant",
    content,
    provider: "openai",
    model: "gpt-6-luna",
    effort: "high",
    tools_used: [],
    tool_calls: [],
    token_usage: null,
    tickers: null,
    elapsed_seconds: 1,
    is_error: false,
    created_at: "2026-07-17T00:03:00Z",
    personalization: null,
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

type RequestOverride = (
  url: URL,
  init: RequestInit | undefined,
) => Response | Promise<Response> | undefined;

function createResearchFetch({
  current = [],
  archived = [],
  messages = {},
  exact = {},
  patchResponses = {},
  total,
  override,
}: {
  current?: HistoryThread[];
  archived?: HistoryThread[];
  messages?: Record<string, ResearchMessageDTO[]>;
  exact?: Record<string, HistoryThread>;
  patchResponses?: Record<string, Array<Response | Promise<Response>>>;
  total?: number;
  override?: RequestOverride;
} = {}) {
  const state = { current: [...current], archived: [...archived] };
  const fetchMock = vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
    const url = new URL(String(input));
    const method = init?.method ?? "GET";
    const custom = override?.(url, init);
    if (custom !== undefined) return await custom;
    if (url.pathname === "/config/runtime") return json(RUNTIME);
    if (url.pathname === "/query/providers") {
      return json({ providers: { openai: { available: true }, anthropic: { available: true } } });
    }
    if (url.pathname === "/config/model-catalog") return json(CATALOG);
    if (url.pathname === "/profile/investor") return json(PROFILE);
    if (url.pathname === "/research/threads" && method === "GET") {
      const rows = url.searchParams.get("archived") === "archived"
        ? state.archived
        : state.current;
      return json({
        threads: rows,
        total: total ?? rows.length,
        limit: Number(url.searchParams.get("limit") ?? 50),
        offset: Number(url.searchParams.get("offset") ?? 0),
      });
    }
    const exactMatch = url.pathname.match(/^\/research\/threads\/([^/]+)$/);
    if (exactMatch && method === "GET") {
      const id = decodeURIComponent(exactMatch[1]);
      const found = exact[id]
        ?? state.current.find((candidate) => candidate.id === id)
        ?? state.archived.find((candidate) => candidate.id === id);
      return found ? json({ thread: found }) : json({ detail: "thread not found" }, 404);
    }
    if (exactMatch && method === "PATCH") {
      const id = decodeURIComponent(exactMatch[1]);
      const queued = patchResponses[id]?.shift();
      if (queued) {
        const response = await queued;
        if (response.ok) {
          const body = await response.clone().json() as { thread: HistoryThread };
          state.current = state.current.filter((candidate) => candidate.id !== id);
          state.archived = state.archived.filter((candidate) => candidate.id !== id);
          (body.thread.archived_at ? state.archived : state.current).push(body.thread);
        }
        return response;
      }
      const patch = JSON.parse(String(init?.body ?? "{}")) as { title?: string; archived?: boolean };
      const source = [...state.current, ...state.archived];
      const found = source.find((candidate) => candidate.id === id);
      if (!found) return json({ detail: "thread not found" }, 404);
      const updated = {
        ...found,
        ...(patch.title === undefined ? {} : { title: patch.title }),
        ...(patch.archived === undefined
          ? {}
          : { archived_at: patch.archived ? "2026-07-18T01:00:00Z" : null }),
      };
      state.current = state.current.filter((candidate) => candidate.id !== id);
      state.archived = state.archived.filter((candidate) => candidate.id !== id);
      (updated.archived_at ? state.archived : state.current).push(updated);
      return json({ thread: updated });
    }
    if (exactMatch && method === "DELETE") {
      const id = decodeURIComponent(exactMatch[1]);
      state.current = state.current.filter((candidate) => candidate.id !== id);
      state.archived = state.archived.filter((candidate) => candidate.id !== id);
      return json({ thread_id: id, deleted: true });
    }
    const messageMatch = url.pathname.match(/^\/research\/threads\/([^/]+)\/messages$/);
    if (messageMatch) {
      const id = decodeURIComponent(messageMatch[1]);
      return json({ thread_id: id, messages: messages[id] ?? [] });
    }
    const selectionMatch = url.pathname.match(/^\/research\/threads\/([^/]+)\/selection$/);
    if (selectionMatch) {
      return json({ provider: "openai", model: "gpt-6-luna", effort: "high" });
    }
    throw new Error(`unhandled test request: ${method} ${url.pathname}${url.search}`);
  });
  return { fetchMock, state };
}

let root: ReturnType<typeof createRoot> | null = null;
let host: HTMLDivElement | null = null;

function stubMatchMedia(matches: boolean) {
  vi.stubGlobal("matchMedia", vi.fn((query: string) => ({
    matches,
    media: query,
    onchange: null,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
    addListener: vi.fn(),
    removeListener: vi.fn(),
    dispatchEvent: vi.fn(() => true),
  })));
}

async function flush() {
  await act(async () => {
    for (let index = 0; index < 12; index += 1) await Promise.resolve();
    await new Promise<void>((resolve) => window.setTimeout(resolve, 0));
    for (let index = 0; index < 4; index += 1) await Promise.resolve();
  });
}

async function resolveInAct<T>(
  request: { promise: Promise<T>; resolve: (value: T) => void },
  value: T,
) {
  await act(async () => {
    request.resolve(value);
    await request.promise;
    for (let index = 0; index < 12; index += 1) await Promise.resolve();
    await new Promise<void>((resolve) => window.setTimeout(resolve, 0));
    for (let index = 0; index < 4; index += 1) await Promise.resolve();
  });
  await flush();
}

const ACTIVE_THREAD_SESSION_KEY = "arkscope.aiResearch.activeThreadId";

function ResearchHistoryHarness({
  navigationRequest,
  narrow,
}: {
  navigationRequest?: ResearchNavigationRequest | null;
  narrow: boolean;
}) {
  const [historyOpen, setHistoryOpen] = useState(false);
  const [selectedThread, setSelectedThread] = useState<ResearchThreadDTO | null>(null);
  const [messages, setMessages] = useState<ResearchMessageDTO[]>([]);
  const [activeRunIds, setActiveRunIds] = useState<ReadonlySet<string>>(new Set());
  const historyTriggerRef = useRef<HTMLButtonElement>(null);
  const hydrationSequenceRef = useRef(0);

  const hydrate = useCallback(async (thread: ResearchThreadDTO) => {
    const sequence = ++hydrationSequenceRef.current;
    setSelectedThread(thread);
    window.sessionStorage.setItem(ACTIVE_THREAD_SESSION_KEY, thread.id);
    const response = await getResearchMessages(thread.id);
    if (sequence !== hydrationSequenceRef.current) return;
    setMessages(response.messages);
  }, []);

  const handleInitialRowsReady = useCallback(async (
    rows: readonly ResearchThreadDTO[],
  ) => {
    setActiveRunIds(new Set(
      rows.flatMap((thread) => thread.active_run ? [thread.active_run.id] : []),
    ));
    const requestedId = navigationRequest?.target.kind === "research_thread"
      ? navigationRequest.target.threadId : window.sessionStorage.getItem(ACTIVE_THREAD_SESSION_KEY);
    let target = requestedId
      ? rows.find((thread) => thread.id === requestedId) ?? null
      : rows[0] ?? null;
    if (requestedId && !target) {
      target = (await getResearchThread(requestedId)).thread;
    }
    if (target) await hydrate(target);
  }, [hydrate, navigationRequest]);

  const handleThreadUpdated = useCallback((updated: ResearchThreadDTO) => {
    setSelectedThread((current) => current?.id === updated.id ? updated : current);
    setActiveRunIds((current) => {
      const next = new Set(current);
      if (updated.active_run) next.add(updated.active_run.id);
      return next;
    });
  }, []);

  const handleThreadDeleted = useCallback((id: string) => {
    setSelectedThread((current) => {
      if (current?.id !== id) return current;
      hydrationSequenceRef.current += 1;
      setMessages([]);
      window.sessionStorage.removeItem(ACTIVE_THREAD_SESSION_KEY);
      return null;
    });
  }, []);

  return (
    <main className="main research">
      <header className="ui-page-header">
        <h1>AI 研究</h1>
        <button ref={historyTriggerRef} type="button" onClick={() => setHistoryOpen(true)}>
          歷史
        </button>
      </header>
      <section className="research-convo">
        <h2 className="research-conversation-title">
          {selectedThread?.title ?? "新對話"}
        </h2>
        <div className="research-messages">
          {messages.length ? messages.map((item, index) => (
            <p key={`${item.created_at}-${index}`}>{item.content}</p>
          )) : <p>問一個開放式問題</p>}
        </div>
        <textarea placeholder="輸入問題" />
        <button type="button" disabled={Boolean(selectedThread?.archived_at)}>送出</button>
      </section>
      <ResearchHistoryDrawer
        open={historyOpen}
        onClose={() => setHistoryOpen(false)}
        activeThreadId={selectedThread?.id ?? null}
        activeRunIds={activeRunIds}
        onInitialRowsReady={(rows) => void handleInitialRowsReady(rows)}
        onSelect={(thread) => {
          void hydrate(thread);
          if (narrow) setHistoryOpen(false);
        }}
        onThreadUpdated={handleThreadUpdated}
        onThreadDeleted={handleThreadDeleted}
        returnFocusRef={historyTriggerRef}
      />
    </main>
  );
}

async function mountResearch({
  backend,
  navigationRequest,
  narrow = false,
}: {
  backend: ReturnType<typeof createResearchFetch>;
  navigationRequest?: ResearchNavigationRequest | null;
  narrow?: boolean;
}) {
  stubMatchMedia(narrow);
  vi.stubGlobal("fetch", backend.fetchMock);
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  await act(async () => {
    root!.render(
      <ResearchHistoryHarness
        navigationRequest={navigationRequest}
        narrow={narrow}
      />,
    );
  });
  await flush();
  return { host, fetchMock: backend.fetchMock };
}

function buttonByText(text: string, scope: ParentNode = document): HTMLButtonElement {
  const button = Array.from(scope.querySelectorAll<HTMLButtonElement>("button"))
    .find((candidate) => candidate.textContent?.trim() === text);
  if (!button) throw new Error(`button not found: ${text}`);
  return button;
}

function buttonByAriaLabel(label: string): HTMLButtonElement {
  const button = Array.from(document.querySelectorAll<HTMLButtonElement>("button"))
    .find((candidate) => candidate.getAttribute("aria-label") === label);
  if (!button) throw new Error(`button not found by aria-label: ${label}`);
  return button;
}

function controlByLabel<T extends HTMLInputElement | HTMLSelectElement>(label: string): T {
  const control = document.querySelector<T>(`[aria-label='${label}']`);
  if (!control) throw new Error(`control not found: ${label}`);
  return control;
}

async function click(element: Element) {
  await act(async () => {
    element.dispatchEvent(new MouseEvent("click", { bubbles: true }));
    await Promise.resolve();
  });
  await flush();
}

async function pressKey(element: Element, key: string) {
  await act(async () => {
    element.dispatchEvent(new KeyboardEvent("keydown", { key, bubbles: true }));
    await Promise.resolve();
  });
  await flush();
}

async function setInput(element: HTMLInputElement | HTMLTextAreaElement, value: string) {
  const prototype = element instanceof HTMLTextAreaElement
    ? HTMLTextAreaElement.prototype
    : HTMLInputElement.prototype;
  const setter = Object.getOwnPropertyDescriptor(prototype, "value")?.set;
  await act(async () => {
    setter?.call(element, value);
    element.dispatchEvent(new Event("input", { bubbles: true }));
    await Promise.resolve();
  });
  await flush();
}

async function setSelect(element: HTMLSelectElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")?.set;
  await act(async () => {
    setter?.call(element, value);
    element.dispatchEvent(new Event("change", { bubbles: true }));
    await Promise.resolve();
  });
  await flush();
}

function requestUrls(fetchMock: ReturnType<typeof vi.fn>, pathname: string): URL[] {
  return fetchMock.mock.calls
    .map(([input]) => new URL(String(input)))
    .filter((url) => url.pathname === pathname);
}

afterEach(() => {
  if (root) act(() => root!.unmount());
  root = null;
  host?.remove();
  host = null;
  window.sessionStorage.clear();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  document.body.replaceChildren();
});

describe("Research history drawer", () => {
  it("localizes filters statuses and actions in both locales", async () => {
    await i18n.changeLanguage("zh-Hant");
    const backend = createResearchFetch({
      current: [
        thread("queued", "SOURCE_QUEUED", { latestRunStatus: "queued" }),
        thread("running", "SOURCE_RUNNING", { latestRunStatus: "running" }),
        thread("succeeded", "SOURCE_SUCCEEDED", { latestRunStatus: "succeeded" }),
        thread("failed", "SOURCE_FAILED", { latestRunStatus: "failed" }),
        thread("cancelled", "SOURCE_CANCELLED", { latestRunStatus: "cancelled" }),
        thread("interrupted", "SOURCE_INTERRUPTED", { latestRunStatus: "interrupted" }),
      ],
    });
    await mountResearch({ backend });
    await click(buttonByText("歷史", host!));
    const drawer = document.querySelector("[role='dialog']")!;
    const firstRow = document.querySelector("[data-research-history-row='queued']")!;
    const search = controlByLabel<HTMLInputElement>("搜尋歷史");
    expect(drawer.textContent).toContain("研究歷史");
    expect(drawer.textContent).toContain("排程中");
    expect(drawer.textContent).toContain("已完成");
    expect(document.querySelector("[aria-label='重新命名 SOURCE_QUEUED']")).not.toBeNull();

    await act(async () => { await i18n.changeLanguage("en"); });
    await flush();

    expect(document.querySelector("[role='dialog']")).toBe(drawer);
    expect(document.querySelector("[data-research-history-row='queued']")).toBe(firstRow);
    expect(document.querySelector("[aria-label='Search history']")).toBe(search);
    expect(drawer.textContent).toContain("Research History");
    expect(drawer.textContent).toContain("Queued");
    expect(drawer.textContent).toContain("Completed");
    expect(drawer.textContent).toContain("Failed");
    expect(drawer.textContent).toContain("Cancelled");
    expect(drawer.textContent).toContain("Interrupted");
    expect(document.querySelector("[aria-label='Rename SOURCE_QUEUED']")).not.toBeNull();
    expect(document.querySelector("[aria-label='Archive SOURCE_QUEUED']")).not.toBeNull();
    expect(document.querySelector("[aria-label='Permanently delete SOURCE_QUEUED']")).not.toBeNull();
  });

  it("renders structured 404 and 409 outcomes without parsing messages", async () => {
    await i18n.changeLanguage("en");
    const sources = [
      thread("missing-null", "SOURCE_MISSING_NULL"),
      thread("missing-code", "SOURCE_MISSING_CODE"),
      thread("wrong-child", "SOURCE_WRONG_CHILD"),
      thread("wrong-query", "SOURCE_WRONG_QUERY"),
      thread("unknown-missing", "SOURCE_UNKNOWN_MISSING"),
      thread("wrong-conflict-child", "SOURCE_WRONG_CONFLICT_CHILD"),
      thread("wrong-conflict-query", "SOURCE_WRONG_CONFLICT_QUERY"),
      thread("unknown-conflict", "SOURCE_UNKNOWN_CONFLICT"),
      thread("conflict-null", "SOURCE_CONFLICT_NULL"),
      thread("conflict-code", "SOURCE_CONFLICT_CODE"),
    ];
    const backend = createResearchFetch({
      current: sources,
      messages: { "missing-null": [message("SOURCE_SELECTED_TRANSCRIPT")] },
      override: (url, init) => {
        if (url.pathname === "/research/threads" && (init?.method ?? "GET") === "GET") {
          return json({ threads: sources, total: sources.length, limit: 50, offset: 0 });
        }
        if (init?.method !== "PATCH") {
          return undefined;
        }
        if (url.pathname === "/research/threads/missing-null") {
          return json({ detail: "PLANTED 409 TEXT MUST NOT CLASSIFY" }, 404);
        }
        if (url.pathname === "/research/threads/missing-code") {
          return json({
            detail: {
              code: "thread_missing",
              message: "PLANTED ACTIVE CONFLICT TEXT MUST NOT CLASSIFY",
            },
          }, 404);
        }
        if (url.pathname === "/research/threads/wrong-child") {
          return Promise.reject(new ApiError(
            "PLANTED THREAD MISSING MESSAGE IS NOT ROUTE",
            "/research/threads/wrong-child/events",
            404,
            null,
            "RAW_WRONG_CHILD_DIAGNOSTIC",
          ));
        }
        if (url.pathname === "/research/threads/wrong-query") {
          return Promise.reject(new ApiError(
            "PLANTED THREAD MISSING MESSAGE IS NOT ROUTE",
            "/research/threads/wrong-query?force=true",
            404,
            "thread_missing",
            "RAW_WRONG_QUERY_DIAGNOSTIC",
          ));
        }
        if (url.pathname === "/research/threads/unknown-missing") {
          return Promise.reject(new ApiError(
            "PLANTED THREAD MISSING MESSAGE IS NOT CODE",
            "/research/threads/unknown-missing",
            404,
            "future_missing_code",
            "RAW_UNKNOWN_MISSING_DIAGNOSTIC",
          ));
        }
        if (url.pathname === "/research/threads/wrong-conflict-child") {
          return Promise.reject(new ApiError(
            "PLANTED ACTIVE CONFLICT MESSAGE IS NOT ROUTE",
            "/research/threads/wrong-conflict-child/events",
            409,
            null,
            "RAW_WRONG_CONFLICT_CHILD_DIAGNOSTIC",
          ));
        }
        if (url.pathname === "/research/threads/wrong-conflict-query") {
          return Promise.reject(new ApiError(
            "PLANTED ACTIVE CONFLICT MESSAGE IS NOT ROUTE",
            "/research/threads/wrong-conflict-query?force=true",
            409,
            "active_run_conflict",
            "RAW_WRONG_CONFLICT_QUERY_DIAGNOSTIC",
          ));
        }
        if (url.pathname === "/research/threads/unknown-conflict") {
          return Promise.reject(new ApiError(
            "PLANTED ACTIVE CONFLICT MESSAGE IS NOT CODE",
            "/research/threads/unknown-conflict",
            409,
            "future_conflict",
            "RAW_UNKNOWN_CONFLICT_DIAGNOSTIC",
          ));
        }
        if (url.pathname === "/research/threads/conflict-null") {
          return json({ detail: "PLANTED 404 TEXT MUST NOT CLASSIFY" }, 409);
        }
        if (url.pathname === "/research/threads/conflict-code") {
          return json({
            detail: {
              code: "active_run_conflict",
              message: "PLANTED 404 TEXT MUST NOT CLASSIFY",
            },
          }, 409);
        }
        return undefined;
      },
    });
    await mountResearch({ backend });
    await click(buttonByText("歷史", host!));
    expect(host!.querySelector(".research-conversation-title")?.textContent).toBe(
      "SOURCE_MISSING_NULL",
    );
    expect(host!.textContent).toContain("SOURCE_SELECTED_TRANSCRIPT");

    const archive = async (title: string) => {
      await click(document.querySelector(`[aria-label='Archive ${title}']`)!);
      await flush();
    };
    const genericCopy = "Research history could not be updated. Try again later.";
    const conflictCopy = "A Research run is still active, so this conversation cannot be archived or permanently deleted.";
    const missingCopy = "The requested Research conversation was not found and may have been deleted.";

    await archive("SOURCE_MISSING_NULL");
    expect(document.querySelector("[role='alert']")?.textContent).toContain(missingCopy);
    expect(document.querySelector("[data-research-history-row='missing-null']")).toBeNull();
    expect(host!.querySelector(".research-conversation-title")?.textContent).toBe("新對話");
    expect(host!.textContent).not.toContain("SOURCE_SELECTED_TRANSCRIPT");
    expect(window.sessionStorage.getItem(ACTIVE_THREAD_SESSION_KEY)).toBeNull();

    await archive("SOURCE_MISSING_CODE");
    expect(document.querySelector("[role='alert']")?.textContent).toContain(missingCopy);
    expect(document.querySelector("[data-research-history-row='missing-code']")).toBeNull();

    for (const title of [
      "SOURCE_WRONG_CHILD",
      "SOURCE_WRONG_QUERY",
      "SOURCE_UNKNOWN_MISSING",
      "SOURCE_WRONG_CONFLICT_CHILD",
      "SOURCE_WRONG_CONFLICT_QUERY",
      "SOURCE_UNKNOWN_CONFLICT",
    ]) {
      await archive(title);
      expect(document.querySelector("[role='alert']")?.textContent).toContain(genericCopy);
    }

    await archive("SOURCE_CONFLICT_NULL");
    expect(document.querySelector("[role='alert']")?.textContent).toContain(conflictCopy);
    await archive("SOURCE_CONFLICT_CODE");
    expect(document.querySelector("[role='alert']")?.textContent).toContain(conflictCopy);

    expect(document.body.textContent).not.toContain("PLANTED");
    expect(document.body.textContent).not.toContain("RAW_");
  });

  it("preserves search draft focus and selected thread across locale changes", async () => {
    await i18n.changeLanguage("zh-Hant");
    const backend = createResearchFetch({
      current: [
        thread("thread-a", "SOURCE_THREAD_A"),
        thread("thread-b", "SOURCE_THREAD_B"),
      ],
      messages: { "thread-b": [message("SOURCE_TRANSCRIPT_B")] },
    });
    await mountResearch({ backend });
    await click(buttonByText("歷史", host!));
    await click(document.querySelector("[aria-label='開啟對話 SOURCE_THREAD_B']")!);
    await flush();
    const search = controlByLabel<HTMLInputElement>("搜尋歷史");
    await setInput(search, "SOURCE_SEARCH_DRAFT");
    await flush();
    search.focus();
    const activeRow = document.querySelector("[data-research-history-row='thread-b']")!;
    const requestCount = backend.fetchMock.mock.calls.length;

    await act(async () => { await i18n.changeLanguage("en"); });
    await flush();

    expect(document.querySelector("[aria-label='Search history']")).toBe(search);
    expect(search.value).toBe("SOURCE_SEARCH_DRAFT");
    expect(document.activeElement).toBe(search);
    expect(document.querySelector("[data-research-history-row='thread-b']")).toBe(activeRow);
    expect(activeRow.classList.contains("active")).toBe(true);
    expect(host!.querySelector(".research-conversation-title")?.textContent).toBe("SOURCE_THREAD_B");
    expect(backend.fetchMock).toHaveBeenCalledTimes(requestCount);
  });

  it("renders an in-flight rename result in the current locale", async () => {
    await i18n.changeLanguage("zh-Hant");
    const patchResult = deferred<Response>();
    const secondPatchResult = deferred<Response>();
    const sourceTitle = "SOURCE_BEFORE_RENAME / 原始「Title」::<>&";
    const draftTitle = "SOURCE_AFTER_RENAME / 使用者「Draft」::<>&";
    const secondTitle = "SOURCE_SECOND_ROW / 原始「Title」::<>&";
    const source = thread("thread-rename-late", sourceTitle);
    const second = thread("thread-second-mutation", secondTitle);
    const updated = { ...source, title: draftTitle };
    const backend = createResearchFetch({
      current: [source, second],
      patchResponses: {
        "thread-rename-late": [patchResult.promise],
        "thread-second-mutation": [secondPatchResult.promise],
      },
    });
    await mountResearch({ backend });
    await click(buttonByText("歷史", host!));
    await click(buttonByAriaLabel(`重新命名 ${sourceTitle}`));
    const draft = controlByLabel<HTMLInputElement>("對話名稱");
    expect(draft.value).toBe(sourceTitle);
    await setInput(draft, draftTitle);
    const save = buttonByText("儲存名稱");
    const secondArchive = buttonByAriaLabel(`封存 ${secondTitle}`);
    await act(async () => {
      save.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      secondArchive.dispatchEvent(new MouseEvent("click", { bubbles: true }));
      await Promise.resolve();
    });
    await flush();

    const patchCalls = backend.fetchMock.mock.calls.filter(([, init]) => init?.method === "PATCH");
    expect(patchCalls).toHaveLength(1);
    expect(JSON.parse(String(patchCalls[0]?.[1]?.body))).toEqual({ title: draftTitle });
    expect(draft.value).toBe(draftTitle);
    expect(secondArchive.disabled).toBe(true);
    expect(buttonByAriaLabel(`重新命名 ${secondTitle}`).disabled).toBe(true);
    expect(buttonByAriaLabel(`永久刪除 ${secondTitle}`).disabled).toBe(true);

    await act(async () => { await i18n.changeLanguage("en"); });
    await resolveInAct(patchResult, json({ thread: updated }));
    await flush();
    await vi.waitFor(() => expect(buttonByAriaLabel(`Rename ${draftTitle}`)).not.toBeNull());

    expect(document.querySelector(
      "[data-research-history-row='thread-rename-late'] .research-history-title",
    )?.textContent).toBe(draftTitle);
    expect(backend.fetchMock.mock.calls.filter(([, init]) => init?.method === "PATCH")).toHaveLength(1);
    expect(buttonByAriaLabel(`Archive ${secondTitle}`).disabled).toBe(false);
  });

  it("preserves source thread titles exactly", async () => {
    await i18n.changeLanguage("en");
    const sourceTitle = "errors.providerCallFailedTitle / 原始「Title」::<>&";
    const backend = createResearchFetch({
      current: [thread("thread-source-title", sourceTitle)],
    });
    await mountResearch({ backend });
    await click(buttonByText("歷史", host!));
    const row = document.querySelector("[data-research-history-row='thread-source-title']")!;
    expect(row.querySelector(".research-history-title")?.textContent).toBe(sourceTitle);
    await click(row.querySelectorAll(".research-history-actions button")[0]);
    expect(controlByLabel<HTMLInputElement>("Conversation name").value).toBe(sourceTitle);
    await click(document.querySelector("[aria-label='Cancel rename']")!);
    await click(row.querySelectorAll(".research-history-actions button")[2]);
    const dialog = document.querySelector("[role='alertdialog']") ?? document.querySelector(".ui-confirm-dialog");
    expect(dialog?.textContent).toContain("Permanently delete conversation");
    expect(dialog?.textContent).toContain(sourceTitle);
  });

  it("omits arbitrary diagnostics in normal mode", async () => {
    await i18n.changeLanguage("en");
    const backend = createResearchFetch({
      override: (url, init) => {
        if (url.pathname === "/research/threads" && (init?.method ?? "GET") === "GET") {
          return json({
            detail: {
              code: "backend_failed",
              message: "RAW_HISTORY_DIAGNOSTIC credential_id=local:987",
            },
          }, 503);
        }
        return undefined;
      },
    });
    await mountResearch({ backend });
    await click(buttonByText("歷史", host!));
    await vi.waitFor(() => expect(document.querySelector("[role='alert']")?.textContent).toContain(
      "Could not load Research history",
    ));
    expect(document.body.textContent).not.toContain("RAW_HISTORY_DIAGNOSTIC");
    expect(document.body.textContent).not.toContain("local:987");
  });

  it("renders conversation as the only permanent workspace region", async () => {
    const backend = createResearchFetch({
      current: [thread("thread-a", "Thread A")],
      messages: { "thread-a": [message("Transcript A")] },
    });
    await mountResearch({ backend });

    expect(host!.querySelector(".ui-page-header")).not.toBeNull();
    expect(host!.querySelector(".research-convo")).not.toBeNull();
    expect(host!.querySelector(".research-grid")).toBeNull();
    expect(host!.querySelector(".research-threads")).toBeNull();
    expect(host!.querySelector(".research-trace")).toBeNull();
    expect(document.querySelector("[role='dialog']")).toBeNull();
  });

  it("opens a focus-managed history Drawer and loads a bounded metadata page", async () => {
    const backend = createResearchFetch({
      current: [thread("thread-a", "Thread A"), thread("thread-b", "Thread B")],
      total: 51,
    });
    await mountResearch({ backend });

    const trigger = buttonByText("歷史", host!);
    trigger.focus();
    await click(trigger);

    const drawer = document.querySelector<HTMLElement>("[role='dialog'][aria-modal='true']");
    expect(drawer?.textContent).toContain("研究歷史");
    expect(document.activeElement).toBe(document.querySelector("[aria-label='關閉']"));
    expect(drawer?.textContent).toContain("Thread A");
    expect(drawer?.textContent).toContain("Thread B");
    expect(drawer?.textContent).toContain("2 / 51");
    const historyRequest = requestUrls(backend.fetchMock, "/research/threads")[0];
    expect(Number(historyRequest.searchParams.get("limit"))).toBeGreaterThan(0);
    expect(Number(historyRequest.searchParams.get("limit"))).toBeLessThanOrEqual(200);
    expect(historyRequest.searchParams.get("offset")).toBe("0");
    expect(backend.fetchMock.mock.calls.find(([input]) => (
      new URL(String(input)).pathname === "/research/threads"
    ))?.[1]).toEqual(expect.objectContaining({ signal: expect.any(AbortSignal) }));

    await click(document.querySelector("[aria-label='關閉']")!);
    expect(document.activeElement).toBe(trigger);
  });

  it("serializes filters with local-day UTC bounds, resets offset, and ignores an older filter response", async () => {
    const pageTwoResult = deferred<Response>();
    const oldResult = deferred<Response>();
    const backend = createResearchFetch({
      current: [thread("thread-a", "Thread A")],
      total: 80,
      override: (url) => {
        if (url.pathname !== "/research/threads") return undefined;
        if (url.searchParams.get("q") === "old") return oldResult.promise;
        if (url.searchParams.get("q") === "new") {
          return json({ threads: [thread("thread-new", "Newest match")], total: 80, limit: 50, offset: 0 });
        }
        if (url.searchParams.get("offset") === "50") {
          return pageTwoResult.promise;
        }
        return undefined;
      },
    });
    await mountResearch({ backend });
    await click(buttonByText("歷史", host!));
    await click(buttonByText("載入更多"));
    await vi.waitFor(() => expect(
      requestUrls(backend.fetchMock, "/research/threads")
        .some((url) => url.searchParams.get("offset") === "50"),
    ).toBe(true));

    await setInput(controlByLabel<HTMLInputElement>("搜尋歷史"), "old");
    await setInput(controlByLabel<HTMLInputElement>("Ticker"), "mu");
    await setInput(controlByLabel<HTMLInputElement>("更新日期起日"), "2026-07-17");
    await setInput(controlByLabel<HTMLInputElement>("更新日期迄日"), "2026-07-18");
    await setSelect(controlByLabel<HTMLSelectElement>("執行狀態"), "failed");
    await vi.waitFor(() => expect(
      requestUrls(backend.fetchMock, "/research/threads")
        .some((url) => url.searchParams.get("q") === "old"),
    ).toBe(true));
    await setInput(controlByLabel<HTMLInputElement>("搜尋歷史"), "new");
    await vi.waitFor(() => expect(document.body.textContent).toContain("Newest match"));
    const currentLoadMore = buttonByText("載入更多");
    expect(currentLoadMore.disabled).toBe(false);
    expect(currentLoadMore.getAttribute("aria-busy")).toBeNull();

    const finalRequest = [...requestUrls(backend.fetchMock, "/research/threads")]
      .reverse()
      .find((url) => url.searchParams.get("q") === "new")!;
    expect(finalRequest.searchParams.get("ticker")).toBe("MU");
    expect(finalRequest.searchParams.get("run_state")).toBe("failed");
    expect(finalRequest.searchParams.get("offset")).toBe("0");
    expect(finalRequest.searchParams.get("updated_from")).toBe(
      new Date(2026, 6, 17).toISOString(),
    );
    expect(finalRequest.searchParams.get("updated_before")).toBe(
      new Date(2026, 6, 19).toISOString(),
    );

    pageTwoResult.resolve(json({
      threads: [thread("thread-page-2", "Page two")],
      total: 80,
      limit: 50,
      offset: 50,
    }));
    oldResult.resolve(json({ threads: [thread("thread-old", "Stale match")], total: 1, limit: 50, offset: 0 }));
    await flush();
    expect(document.body.textContent).toContain("Newest match");
    expect(document.body.textContent).not.toContain("Page two");
    expect(document.body.textContent).not.toContain("Stale match");
  });

  it("appends deterministic pages without duplicating thread IDs", async () => {
    const backend = createResearchFetch({
      override: (url) => {
        if (url.pathname !== "/research/threads") return undefined;
        const page = url.searchParams.get("offset") === "50"
          ? [thread("thread-b", "Thread B duplicate"), thread("thread-c", "Thread C")]
          : [thread("thread-a", "Thread A"), thread("thread-b", "Thread B")];
        return json({ threads: page, total: 52, limit: 50, offset: Number(url.searchParams.get("offset") ?? 0) });
      },
    });
    await mountResearch({ backend });
    await click(buttonByText("歷史", host!));
    await click(buttonByText("載入更多"));
    await vi.waitFor(() => expect(
      document.querySelectorAll("[data-research-history-row]"),
    ).toHaveLength(3));

    const ids = Array.from(document.querySelectorAll<HTMLElement>("[data-research-history-row]"))
      .map((row) => row.dataset.researchHistoryRow);
    expect(ids).toEqual(["thread-a", "thread-b", "thread-c"]);
    expect(ids.filter((id) => id === "thread-b")).toHaveLength(1);
  });

  it("hydrates only the latest selected transcript and closes the narrow Drawer", async () => {
    const firstMessages = deferred<Response>();
    const messageRequests: string[] = [];
    const backend = createResearchFetch({
      current: [
        thread("thread-a", "Thread A"),
        thread("thread-b", "Thread B"),
        thread("thread-c", "Thread C"),
      ],
      override: (url) => {
        const match = url.pathname.match(/^\/research\/threads\/([^/]+)\/messages$/);
        if (!match) return undefined;
        const id = decodeURIComponent(match[1]);
        messageRequests.push(id);
        if (id === "thread-a") return firstMessages.promise;
        return json({ thread_id: id, messages: [message(`Transcript ${id}`)] });
      },
    });
    await mountResearch({ backend, narrow: true });
    await click(buttonByText("歷史", host!));
    await click(document.querySelector("[aria-label='開啟對話 Thread B']")!);
    await vi.waitFor(() => expect(host!.textContent).toContain("Transcript thread-b"));

    expect(document.querySelector("[role='dialog']")).toBeNull();
    expect(messageRequests).toEqual(["thread-a", "thread-b"]);
    expect(messageRequests).not.toContain("thread-c");

    firstMessages.resolve(json({ thread_id: "thread-a", messages: [message("Late transcript A")] }));
    await flush();
    expect(host!.textContent).toContain("Transcript thread-b");
    expect(host!.textContent).not.toContain("Late transcript A");
  });

  it("fetches an exact archived out-of-page shell navigation target", async () => {
    const target = thread("thread-z", "Archived target", {
      archivedAt: "2026-07-18T00:00:00Z",
      latestRunStatus: "succeeded",
    });
    const backend = createResearchFetch({
      current: [thread("thread-a", "Thread A")],
      exact: { "thread-z": target },
      messages: {
        "thread-a": [message("Transcript A")],
        "thread-z": [message("Exact archived transcript")],
      },
    });
    const navigationRequest: ResearchNavigationRequest = {
      sequence: 7,
      target: { kind: "research_thread", threadId: "thread-z", runId: "run-z" },
    };
    await mountResearch({ backend, navigationRequest });
    await vi.waitFor(() => expect(host!.textContent).toContain("Exact archived transcript"));

    expect(requestUrls(backend.fetchMock, "/research/threads/thread-z")).toHaveLength(1);
    const messagePaths = backend.fetchMock.mock.calls
      .map(([input]) => new URL(String(input)).pathname)
      .filter((path) => path.endsWith("/messages"));
    expect(messagePaths).toEqual(["/research/threads/thread-z/messages"]);
    expect(window.sessionStorage.getItem("arkscope.aiResearch.activeThreadId")).toBe("thread-z");
    expect(host!.querySelector(".research-conversation-title")?.textContent).toContain("Archived target");
  });

  it("renames inline, rejects a blank title locally, and updates the selected heading", async () => {
    let currentTitle = "Thread A";
    let patchCount = 0;
    let holdRename = true;
    const delayedRename = deferred<Response>();
    const backend = createResearchFetch({
      messages: { "thread-a": [message("Transcript A")] },
      override: (url, init) => {
        if (url.pathname === "/research/threads" && (init?.method ?? "GET") === "GET") {
          const q = url.searchParams.get("q")?.toLowerCase() ?? "";
          const rows = !q || currentTitle.toLowerCase().includes(q)
            ? [thread("thread-a", currentTitle)]
            : [];
          return json({ threads: rows, total: rows.length, limit: 50, offset: 0 });
        }
        if (url.pathname === "/research/threads/thread-a" && init?.method === "PATCH") {
          const patch = JSON.parse(String(init.body)) as { title: string };
          patchCount += 1;
          if (holdRename && patchCount >= 2) return delayedRename.promise;
          currentTitle = patch.title;
          return json({ thread: thread("thread-a", currentTitle) });
        }
        return undefined;
      },
    });
    await mountResearch({ backend });
    await click(buttonByText("歷史", host!));
    await click(document.querySelector("[aria-label='重新命名 Thread A']")!);

    await click(document.querySelector("[aria-label='取消重新命名']")!);
    await vi.waitFor(() => expect(document.activeElement?.getAttribute("aria-label"))
      .toBe("開啟對話 Thread A"));
    await click(document.querySelector("[aria-label='重新命名 Thread A']")!);
    await pressKey(document.querySelector<HTMLInputElement>("[aria-label='對話名稱']")!, "Escape");
    await vi.waitFor(() => expect(document.activeElement?.getAttribute("aria-label"))
      .toBe("開啟對話 Thread A"));
    await click(document.querySelector("[aria-label='重新命名 Thread A']")!);

    const rename = controlByLabel<HTMLInputElement>("對話名稱");
    await setInput(rename, "   ");
    await click(buttonByText("儲存名稱"));
    expect(document.body.textContent).toContain("名稱不可空白");
    expect(backend.fetchMock.mock.calls.filter(([, init]) => init?.method === "PATCH")).toHaveLength(0);

    await setInput(rename, "Renamed research");
    await click(buttonByText("儲存名稱"));
    await vi.waitFor(() => expect(
      document.querySelector("[data-research-history-row='thread-a']")?.textContent,
    ).toContain("Renamed research"));
    await vi.waitFor(() => expect(document.activeElement?.getAttribute("aria-label"))
      .toBe("開啟對話 Renamed research"));
    expect(host!.querySelector(".research-conversation-title")?.textContent).toBe("Renamed research");
    await setInput(controlByLabel<HTMLInputElement>("搜尋歷史"), "Renamed research");
    await vi.waitFor(() => expect(
      document.querySelector("[data-research-history-row='thread-a']"),
    ).not.toBeNull());
    await click(document.querySelector("[aria-label='重新命名 Renamed research']")!);
    const delayedInput = controlByLabel<HTMLInputElement>("對話名稱");
    await setInput(delayedInput, "Outside filter");
    await click(buttonByText("儲存名稱"));
    await pressKey(delayedInput, "Enter");
    await pressKey(delayedInput, "Escape");
    expect(patchCount).toBe(2);
    expect(controlByLabel<HTMLInputElement>("對話名稱").disabled).toBe(true);

    await setInput(controlByLabel<HTMLInputElement>("搜尋歷史"), "Outside filter");
    await vi.waitFor(() => expect(
      document.querySelector("[data-research-history-row='thread-a']"),
    ).toBeNull());
    currentTitle = "Outside filter";
    holdRename = false;
    await resolveInAct(
      delayedRename,
      json({ thread: thread("thread-a", currentTitle) }),
    );
    await vi.waitFor(() => expect(
      document.querySelector("[data-research-history-row='thread-a']")?.textContent,
    ).toContain("Outside filter"));
    expect(host!.querySelector(".research-conversation-title")?.textContent).toBe("Outside filter");

    await click(document.querySelector("[aria-label='重新命名 Outside filter']")!);
    await setInput(controlByLabel<HTMLInputElement>("對話名稱"), "No longer matches");
    await click(buttonByText("儲存名稱"));
    await vi.waitFor(() => expect(
      document.querySelector("[data-research-history-row='thread-a']"),
    ).toBeNull());
    await vi.waitFor(() => expect(document.activeElement?.getAttribute("aria-label"))
      .toBe("重新整理歷史"));
    expect(host!.querySelector(".research-conversation-title")?.textContent).toBe("No longer matches");
    const patches = backend.fetchMock.mock.calls
      .filter(([, init]) => init?.method === "PATCH")
      .map(([, init]) => JSON.parse(String(init?.body)));
    expect(patches).toEqual([
      { title: "Renamed research" },
      { title: "Outside filter" },
      { title: "No longer matches" },
    ]);
  });

  it("blocks active archive, keeps an archived selected transcript inert, and restores it on unarchive", async () => {
    const active = run("run-active", "thread-b", "running");
    const archiveResponse = deferred<Response>();
    const staleFilterResponse = deferred<Response>();
    const mutationReloadResponse = deferred<Response>();
    let filterCalls = 0;
    const backend = createResearchFetch({
      current: [
        thread("thread-a", "Thread A", { latestRunStatus: "succeeded" }),
        thread("thread-b", "Thread B", { latestRunStatus: "running", activeRun: active }),
      ],
      messages: { "thread-a": [message("Transcript A")] },
      patchResponses: {
        "thread-a": [
          json({ detail: "active research run prevents archiving this thread" }, 409),
          archiveResponse.promise,
        ],
      },
      override: (url, init) => {
        if (
          url.pathname === "/research/threads"
          && (init?.method ?? "GET") === "GET"
        ) {
          if (url.searchParams.get("q") === "newer") {
            return json({
              threads: [thread("thread-fresh", "Fresh filtered row")],
              total: 1,
              limit: 50,
              offset: 0,
            });
          }
          if (url.searchParams.get("q") !== "fresh") return undefined;
          filterCalls += 1;
          if (filterCalls === 1) return staleFilterResponse.promise;
          if (filterCalls === 2) return mutationReloadResponse.promise;
          return json({
            threads: [thread("thread-fresh", "Fresh filtered row")],
            total: 1,
            limit: 50,
            offset: 0,
          });
        }
        return undefined;
      },
    });
    await mountResearch({ backend });
    const textarea = host!.querySelector<HTMLTextAreaElement>("textarea[placeholder^='輸入問題']")!;
    await setInput(textarea, "Follow up");
    await click(buttonByText("歷史", host!));

    const activeArchive = document.querySelector<HTMLButtonElement>("[aria-label='封存 Thread B']")!;
    expect(activeArchive.disabled).toBe(true);
    expect(activeArchive.title).toContain("執行中");
    await click(document.querySelector("[aria-label='封存 Thread A']")!);
    await vi.waitFor(() => expect(document.body.textContent).toContain("仍有研究執行中"));
    expect(document.querySelector("[data-research-history-row='thread-a']")).not.toBeNull();

    await click(document.querySelector("[aria-label='封存 Thread A']")!);
    await setInput(controlByLabel<HTMLInputElement>("搜尋歷史"), "fresh");
    await vi.waitFor(() => expect(filterCalls).toBe(1));
    archiveResponse.resolve(json({
      thread: thread("thread-a", "Thread A", { archivedAt: "2026-07-18T01:00:00Z" }),
    }));
    await flush();
    await vi.waitFor(() => expect(filterCalls).toBe(2));
    const search = controlByLabel<HTMLInputElement>("搜尋歷史");
    search.focus();
    await setInput(search, "newer");
    await vi.waitFor(() => expect(document.body.textContent).toContain("Fresh filtered row"));
    expect(document.activeElement).toBe(search);

    await resolveInAct(mutationReloadResponse, json({
      threads: [thread("thread-mutation-stale", "Superseded mutation reload")],
      total: 1,
      limit: 50,
      offset: 0,
    }));
    expect(document.body.textContent).toContain("Fresh filtered row");
    expect(document.body.textContent).not.toContain("Superseded mutation reload");
    expect(document.activeElement).toBe(search);

    staleFilterResponse.resolve(json({
      threads: [thread("thread-a", "Stale filtered row")],
      total: 1,
      limit: 50,
      offset: 0,
    }));
    await flush();
    expect(document.body.textContent).toContain("Fresh filtered row");
    expect(document.body.textContent).not.toContain("Stale filtered row");

    await setInput(controlByLabel<HTMLInputElement>("搜尋歷史"), "");
    await vi.waitFor(() => expect(
      document.querySelector("[data-research-history-row='thread-a']"),
    ).toBeNull());
    expect(document.activeElement).toBe(search);
    expect(host!.textContent).toContain("Transcript A");
    expect(buttonByText("送出", host!).disabled).toBe(true);

    await setSelect(controlByLabel<HTMLSelectElement>("封存狀態"), "archived");
    await vi.waitFor(() => expect(
      document.querySelector("[data-research-history-row='thread-a']"),
    ).not.toBeNull());
    await click(document.querySelector("[aria-label='取消封存 Thread A']")!);
    await vi.waitFor(() => expect(buttonByText("送出", host!).disabled).toBe(false));
    const patches = backend.fetchMock.mock.calls
      .filter(([, init]) => init?.method === "PATCH")
      .map(([, init]) => JSON.parse(String(init?.body)));
    expect(patches).toEqual([{ archived: true }, { archived: true }, { archived: false }]);
  });

  it("uses ConfirmDialog and preserves a thread on cancel or 409 before successful delete", async () => {
    let deleteAttempts = 0;
    let filteredCalls = 0;
    const staleRefresh = deferred<Response>();
    const backend = createResearchFetch({
      current: [thread("thread-a", "Thread A"), thread("thread-b", "Thread B")],
      messages: { "thread-a": [message("Transcript A")] },
      override: (url, init) => {
        if (
          url.pathname === "/research/threads"
          && (init?.method ?? "GET") === "GET"
          && url.searchParams.get("q") === "fresh"
        ) {
          filteredCalls += 1;
          if (filteredCalls === 1) return staleRefresh.promise;
          return json({
            threads: [thread("thread-b", "Fresh delete result")],
            total: 1,
            limit: 50,
            offset: 0,
          });
        }
        if (url.pathname !== "/research/threads/thread-a" || init?.method !== "DELETE") return undefined;
        deleteAttempts += 1;
        return deleteAttempts === 1
          ? json({ detail: "active research run prevents deleting this thread" }, 409)
          : json({ thread_id: "thread-a", deleted: true });
      },
    });
    await mountResearch({ backend });
    await click(buttonByText("歷史", host!));
    await setInput(controlByLabel<HTMLInputElement>("搜尋歷史"), "fresh");
    await vi.waitFor(() => expect(filteredCalls).toBe(1));
    await click(document.querySelector("[aria-label='永久刪除 Thread A']")!);
    expect(document.querySelector(".ui-confirm-dialog")?.textContent).toContain("永久刪除");
    await click(buttonByText("取消"));
    expect(deleteAttempts).toBe(0);
    expect(document.querySelector("[data-research-history-row='thread-a']")).not.toBeNull();

    await click(document.querySelector("[aria-label='永久刪除 Thread A']")!);
    await click(buttonByText("永久刪除"));
    await vi.waitFor(() => expect(document.body.textContent).toContain("仍有研究執行中"));
    expect(document.querySelector(".ui-confirm-dialog")?.textContent).toContain("仍有研究執行中");
    expect(document.querySelector("[data-research-history-row='thread-a']")).not.toBeNull();
    expect(host!.textContent).toContain("Transcript A");

    await click(buttonByText("永久刪除"));
    await vi.waitFor(() => expect(
      document.querySelector("[data-research-history-row='thread-a']"),
    ).toBeNull());
    await vi.waitFor(() => expect(document.activeElement?.getAttribute("aria-label"))
      .toBe("重新整理歷史"));
    expect(document.querySelector("[data-research-history-row='thread-b']")).not.toBeNull();
    expect(window.sessionStorage.getItem("arkscope.aiResearch.activeThreadId")).toBeNull();
    expect(host!.textContent).not.toContain("Transcript A");
    expect(host!.textContent).toContain("問一個開放式問題");
    expect(document.body.textContent).toContain("Fresh delete result");

    await resolveInAct(staleRefresh, json({
      threads: [thread("thread-a", "Thread A"), thread("thread-b", "Thread B")],
      total: 2,
      limit: 50,
      offset: 0,
    }));
    expect(document.querySelector("[data-research-history-row='thread-a']")).toBeNull();
    expect(document.body.textContent).toContain("Fresh delete result");
  });

  it("preserves prior rows as stale after refresh failure and retries without an empty result", async () => {
    let historyCalls = 0;
    const backend = createResearchFetch({
      override: (url) => {
        if (url.pathname !== "/research/threads") return undefined;
        historyCalls += 1;
        if (url.searchParams.get("q") === "different") {
          return json({ detail: "different query failed" }, 503);
        }
        if (historyCalls === 2) return json({ detail: "temporary failure" }, 503);
        const rows = historyCalls >= 3
          ? [thread("thread-a", "Thread A"), thread("thread-b", "Thread B")]
          : [thread("thread-a", "Thread A")];
        return json({ threads: rows, total: 80, limit: 50, offset: 0 });
      },
    });
    await mountResearch({ backend });
    await click(buttonByText("歷史", host!));
    await click(document.querySelector("[aria-label='重新整理歷史']")!);
    await vi.waitFor(() => expect(document.body.textContent).toContain("資料可能已過期"));

    expect(document.querySelector("[data-research-history-row='thread-a']")).not.toBeNull();
    expect(document.body.textContent).not.toContain("找不到符合條件的對話");
    await click(buttonByText("重試"));
    await vi.waitFor(() => expect(
      document.querySelector("[data-research-history-row='thread-b']"),
    ).not.toBeNull());
    expect(document.body.textContent).not.toContain("資料可能已過期");
    expect(historyCalls).toBe(3);

    await setInput(controlByLabel<HTMLInputElement>("搜尋歷史"), "different");
    await vi.waitFor(() => expect(historyCalls).toBe(4));
    expect(document.querySelector("[role='alert']")).not.toBeNull();
    expect(document.querySelector("[role='alert']")?.textContent).toContain("無法載入研究歷史");
    expect(document.querySelector("[data-research-history-row='thread-a']")).toBeNull();
    expect(document.querySelector("[data-research-history-row='thread-b']")).toBeNull();
    expect(document.body.textContent).not.toContain("資料可能已過期");
    expect(Array.from(document.querySelectorAll("button")).some(
      (button) => button.textContent?.trim() === "載入更多",
    )).toBe(false);
    expect(historyCalls).toBe(4);
  });
});
