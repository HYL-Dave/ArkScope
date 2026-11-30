/** @vitest-environment jsdom */
import React, { type ComponentProps, type ComponentType } from "react";
import { act } from "react";
import { createRoot } from "react-dom/client";
import i18n from "i18next";
import { afterEach, describe, expect, it, vi } from "vitest";

import type {
  CredentialAuthType,
  InvestorProfileResponse,
  ModelCatalog,
  ModelTask,
  ResearchMessageDTO,
  ResearchRunDTO,
  ResearchThreadDTO,
  RuntimeConfig,
  TaskRoute,
} from "./api";
import { ApiError } from "./api";
import { ResearchView } from "./Research";
import { App } from "./App";
import { RESEARCH_SELECTION_STORAGE_KEY } from "./researchSelection";
import type { NavigationTarget } from "./shell/navigation";

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean })
  .IS_REACT_ACT_ENVIRONMENT = true;

// Keep the real shell and Research lifecycle; unrelated page data is out of scope.
vi.mock("./Home", () => ({ HomeView: () => <main>Home fixture</main> }));
vi.mock("./Settings", () => ({ SettingsView: () => <main>Settings fixture</main> }));

const route = (
  task: ModelTask,
  provider: "openai" | "anthropic" = "openai",
  model = "gpt-6-luna",
  effort = "xhigh",
): TaskRoute => ({
  task, provider, model, effort, source: "db", warning: null,
});

const RUNTIME: RuntimeConfig = {
  anthropic: {
    model: "claude-sonnet-5-5", model_advanced: "claude-opus-5-5",
    effort: null, thinking: false, key_set: true, credentials: [],
  },
  openai: {
    model: "gpt-6-luna", model_advanced: "gpt-6.1-sol",
    reasoning_effort: "xhigh", key_set: true, credentials: [],
  },
  card_synthesis: route("card_synthesis"),
  card_translation: route("card_translation"),
  ai_research: route("ai_research"),
  research_runtime: {
    max_tool_calls: 60, session_timeout_s: 900, per_tool_timeout_s: 45,
    source: "db", db_saved: true, warning: null,
  },
  data_keys: {},
};

function catalog(
  openaiAuth: CredentialAuthType = "api_key",
): ModelCatalog {
  const model = (
    id: string,
    effortOptions: string[],
    over: Record<string, unknown> = {},
  ) => ({
    id, label: id, status: "visible" as const, visible_to_credential: true,
    eligible: true, reason_code: null, thinking_mode: "none",
    effort_options: effortOptions, ...over,
  });
  return {
    providers: ["openai", "anthropic"],
    tasks: [{
      id: "ai_research", label: "AI 研究", description: "",
      default_provider: "openai", recommended_model: "gpt-6-luna",
    }],
    current_model_ids: [
      "gpt-6.2-astra", "claude-haiku-5-5",
      "gpt-6-luna", "gpt-6.1-terra", "gpt-6.1-sol",
      "claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5",
    ],
    retired_model_ids: ["gpt-fixture-archived", "claude-fixture-archived", "claude-fixture-other"],
    model_lifecycle: [
      { id: "gpt-6.1-sol", provider: "openai", task_route_status: "current", aliases: ["gpt-6.1-sol"] },
      { id: "gpt-6.1-terra", provider: "openai", task_route_status: "current", aliases: [] },
      { id: "gpt-6-luna", provider: "openai", task_route_status: "current", aliases: [] },
      { id: "gpt-fixture-archived", provider: "openai", task_route_status: "retired", aliases: [] },
      { id: "claude-fable-5-2", provider: "anthropic", task_route_status: "current", aliases: [] },
      { id: "claude-fixture-archived", provider: "anthropic", task_route_status: "retired", aliases: [] },
      { id: "claude-opus-5-5", provider: "anthropic", task_route_status: "current", aliases: [] },
      { id: "claude-sonnet-5-5", provider: "anthropic", task_route_status: "current", aliases: [] },
      { id: "claude-fixture-other", provider: "anthropic", task_route_status: "retired", aliases: [] },
    ],
    models: [
      ...["gpt-6-luna", "gpt-6.1-terra", "gpt-6.1-sol"].map((id) => ({
        id, provider: "openai" as const, effort_options: ["low", "medium", "high", "xhigh", "max"],
      })),
      ...["claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5"].map((id) => ({
        id, provider: "anthropic" as const, effort_options: ["low", "medium", "high", "xhigh", "max"],
      })),
    ] as unknown as ModelCatalog["models"],
    effort_options: {
      openai: ["low", "medium", "high", "xhigh", "max"].map((id) => ({
        id, provider: "openai", label: id, description: "",
        applies_to_card_tasks: false,
      })),
      anthropic: ["low", "medium", "high", "xhigh", "max"].map((id) => ({
        id, provider: "anthropic", label: id, description: "",
        applies_to_card_tasks: false,
      })),
    },
    routes: {
      card_synthesis: route("card_synthesis"),
      card_translation: route("card_translation"),
      ai_research: route("ai_research"),
    },
    credentials: { openai: [], anthropic: [] },

    effective: {
      providers: {
        openai: {
          credential_id: "local:7", auth_mode: openaiAuth,
          label: openaiAuth === "chatgpt_oauth" ? "ChatGPT Plus" : "OpenAI API",
        },
        anthropic: {
          credential_id: "local:4", auth_mode: "api_key", label: "Claude API",
        },
      },
      tasks: {
        ai_research: {
          verified: [], advanced: [], cache_state: "ok",
          discovered_at: "2026-07-18T00:00:00Z", current_provider: "openai",
          providers: {
            openai: {
              executable: true, reason_code: null, cache_state: "ok",
              discovered_at: "2026-07-18T00:00:00Z",
              models: [
                model("gpt-6-luna", ["low", "medium", "high", "xhigh", "max"]),
                model("gpt-6.1-sol", ["low", "medium", "high", "xhigh", "max"]),
                model("gpt-6.1-terra", ["low", "medium", "high", "xhigh", "max"], {
                  visible_to_credential: false,
                  reason_code: "model_not_visible",
                }),
              ],
            },
            anthropic: {
              executable: true, reason_code: null, cache_state: "seed_only",
              discovered_at: null,
              models: [
                model("claude-fable-5-2", ["low", "medium", "high", "xhigh", "max"], { status: "seed" }),
                model("claude-opus-5-5", ["low", "medium", "high", "xhigh", "max"], { status: "seed" }),
                model("claude-sonnet-5-5", ["low", "medium", "high", "xhigh", "max"], { status: "seed" }),
              ],
            },
          },
        },
      },
    },
  };
}

const PROFILE: InvestorProfileResponse = {
  profile: {
    enabled: false, primary_preset: "balanced", risk_appetite: null,
    risk_capacity: null, risk_mismatch: "none", holding_horizon: "",
    drawdown_tolerance_pct: null, concentration_limit_pct: null,
    preferred_edge: [], avoidances: [], behavioral_flags: [],
    freeform_notes: "", default_stance: "off", skill_mode: "off",
    last_reviewed_at: null, updated_at: null,
  },
  effective_stance: "off",
  trace: {
    profile_active: false, assistant_stance: "off", skill_mode: "off",
    suggested_skills: [], applied_skills: [],
  },
  context_preview: "",
};

function run(
  id: string,
  threadId: string,
  status: ResearchRunDTO["status"],
  over: Partial<ResearchRunDTO> = {},
): ResearchRunDTO {
  return {
    id, thread_id: threadId, status, question: "What changed?", ticker: "MU",
    provider: "openai", model: "gpt-6-luna", effort: "high",
    auth_mode: "api_key", credential_id: "local:7",
    started_at: status === "queued" ? null : "2026-07-18T00:01:00Z",
    completed_at: ["queued", "running"].includes(status)
      ? null
      : "2026-07-18T00:02:00Z",
    error: null, token_usage: null, created_at: "2026-07-18T00:00:00Z",
    updated_at: "2026-07-18T00:02:00Z", ...over,
  };
}

function thread(
  id: string,
  title: string,
  activeRun: ResearchRunDTO | null = null,
): ResearchThreadDTO {
  return {
    id, title, ticker: "MU", provider: "openai", model: "gpt-6-luna",
    created_at: "2026-07-18T00:00:00Z",
    updated_at: "2026-07-18T00:02:00Z", active_run: activeRun,
  };
}

function message(
  content: string,
  over: Partial<ResearchMessageDTO> = {},
): ResearchMessageDTO {
  return {
    role: "assistant", content, provider: "openai", model: "gpt-6-luna",
    effort: "high", tools_used: [], tool_calls: [], token_usage: null,
    tickers: null, elapsed_seconds: 2, is_error: false,
    created_at: "2026-07-18T00:03:00Z", personalization: null, ...over,
  };
}

function json(value: unknown, status = 200): Response {
  return new Response(JSON.stringify(value), {
    status, headers: { "Content-Type": "application/json" },
  });
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

type FetchOptions = {
  catalog?: ModelCatalog;
  profile?: InvestorProfileResponse;
  threads?: ResearchThreadDTO[];
  messages?: Record<string, ResearchMessageDTO[]>;
  selections?: Record<string, unknown>;
  events?: Record<string, Response | Promise<Response>>;
  runDetails?: Record<string, Response | Promise<Response>>;
  cancelResponse?: Response | Promise<Response>;
  createResponder?: (
    body: Record<string, unknown>,
    index: number,
  ) => Response | Promise<Response>;
};

function stubFetch(options: FetchOptions = {}) {
  const cat = options.catalog ?? catalog();
  const threads = [...(options.threads ?? [])];
  const created = new Map<string, ResearchRunDTO>();
  let createIndex = 0;
  return vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
    const raw = typeof input === "string"
      ? input
      : input instanceof URL ? input.href : input.url;
    const url = new URL(raw);
    const method = init?.method ?? "GET";
    if (url.pathname === "/status") return json({
      status: "ok", timestamp: "2026-09-09T00:00:00Z", tools_registered: 0,
      tool_categories: {}, data_sources: {},
    });
    if (url.pathname === "/config/runtime") return json(RUNTIME);
    if (url.pathname === "/query/providers") {
      return json({
        providers: {
          openai: { available: true, model: "gpt-6-luna" },
          anthropic: { available: true, model: "claude-opus-5-5" },
        },
      });
    }
    if (url.pathname === "/config/model-catalog") return json(cat);
    if (url.pathname === "/profile/investor") return json(options.profile ?? PROFILE);
    if (url.pathname === "/research/threads" && method === "GET") {
      return json({ threads, total: threads.length, limit: 50, offset: 0 });
    }
    const exact = url.pathname.match(/^\/research\/threads\/([^/]+)$/);
    if (exact && method === "DELETE") {
      const id = decodeURIComponent(exact[1]);
      const index = threads.findIndex((item) => item.id === id);
      if (index >= 0) threads.splice(index, 1);
      return json({ thread_id: id, deleted: index >= 0 });
    }
    if (exact && method === "GET") {
      const found = threads.find((item) => item.id === decodeURIComponent(exact[1]));
      return found ? json({ thread: found }) : json({ detail: "not found" }, 404);
    }
    const selection = url.pathname.match(/^\/research\/threads\/([^/]+)\/selection$/);
    if (selection) {
      const id = decodeURIComponent(selection[1]);
      return json(options.selections?.[id] ?? {
        provider: "openai", model: "gpt-6-luna", effort: "high",
      });
    }
    const messages = url.pathname.match(/^\/research\/threads\/([^/]+)\/messages$/);
    if (messages) {
      const id = decodeURIComponent(messages[1]);
      return json({ thread_id: id, messages: options.messages?.[id] ?? [] });
    }
    if (url.pathname === "/research/runs" && method === "POST") {
      const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
      if (options.createResponder) {
        return await options.createResponder(body, createIndex++);
      }
      const createdRun = run("created-run", String(body.thread_id), "succeeded", {
        provider: String(body.provider), model: String(body.model),
        effort: String(body.effort),
      });
      created.set(createdRun.id, createdRun);
      if (!threads.some(item => item.id === createdRun.thread_id)) {
        threads.push(thread(createdRun.thread_id, "Created conversation"));
      }
      return json({ run: createdRun });
    }
    const events = url.pathname.match(/^\/research\/runs\/([^/]+)\/events$/);
    if (events) {
      const id = decodeURIComponent(events[1]);
      const configured = options.events?.[id];
      if (configured) return await configured;
      const active = threads.map((item) => item.active_run)
        .find((item) => item?.id === id);
      return json({
        run: created.get(id) ?? active ?? run(id, "thread-a", "succeeded"),
        events: [], has_more: false,
      });
    }
    const detail = url.pathname.match(/^\/research\/runs\/([^/]+)$/);
    if (detail && method === "GET") {
      const id = decodeURIComponent(detail[1]);
      const configured = options.runDetails?.[id];
      if (configured) return await configured;
      return json({ run: created.get(id) ?? run(id, "thread-a", "succeeded") });
    }
    if (/^\/research\/runs\/[^/]+\/cancel$/.test(url.pathname)) {
      if (options.cancelResponse) return await options.cancelResponse;
      return json({ run: run("cancelled-run", "thread-a", "cancelled") });
    }
    throw new Error("unhandled test request: " + method + " " + url.pathname + url.search);
  });
}

type FutureProps = ComponentProps<typeof ResearchView> & {
  runtime?: RuntimeConfig | null;
  developerMode?: boolean;
  onNavigate?: (target: NavigationTarget) => void;
};
const WorkspaceResearchView = ResearchView as ComponentType<FutureProps>;

let root: ReturnType<typeof createRoot> | null = null;
let host: HTMLDivElement | null = null;

let matchMediaNarrow = false;
const matchMediaListeners = new Set<() => void>();

function stubMatchMedia(narrow: boolean) {
  matchMediaNarrow = narrow;
  matchMediaListeners.clear();
  vi.stubGlobal("matchMedia", vi.fn((query: string) => ({
    get matches() { return matchMediaNarrow; }, media: query, onchange: null,
    addEventListener: vi.fn((_type: string, listener: () => void) => matchMediaListeners.add(listener)),
    removeEventListener: vi.fn((_type: string, listener: () => void) => matchMediaListeners.delete(listener)),
    addListener: vi.fn(), removeListener: vi.fn(),
    dispatchEvent: vi.fn(() => true),
  })));
}

async function setShellNarrow(narrow: boolean) {
  matchMediaNarrow = narrow;
  await act(async () => {
    for (const listener of matchMediaListeners) listener();
    await Promise.resolve();
  });
  await flush();
}

async function flush() {
  await act(async () => {
    for (let index = 0; index < 10; index += 1) await Promise.resolve();
    await new Promise<void>((resolve) => window.setTimeout(resolve, 0));
    for (let index = 0; index < 4; index += 1) await Promise.resolve();
  });
}

async function mountResearch({
  narrow = false,
  onNavigate = vi.fn(),
}: {
  narrow?: boolean;
  onNavigate?: (target: NavigationTarget) => void;
} = {}) {
  stubMatchMedia(narrow);
  host = document.createElement("div");
  document.body.append(host);
  root = createRoot(host);
  await act(async () => {
    root!.render(
      <WorkspaceResearchView
        onOpenTicker={vi.fn()}
        runtime={RUNTIME}
        developerMode={false}
        onNavigate={onNavigate}
      />,
    );
  });
  await flush();
  return { host, onNavigate };
}

function unmount() {
  if (root) act(() => root!.unmount());
  root = null;
  host?.remove();
  host = null;
}

function button(name: string): HTMLButtonElement | undefined {
  return Array.from(document.querySelectorAll("button")).find((item) => (
    item.getAttribute("aria-label") === name || item.textContent?.trim() === name
  )) as HTMLButtonElement | undefined;
}

function buttonContaining(text: string): HTMLButtonElement | undefined {
  return Array.from(document.querySelectorAll("button")).find(
    (item) => item.textContent?.includes(text),
  ) as HTMLButtonElement | undefined;
}

function select(label: string): HTMLSelectElement | null {
  const direct = document.querySelector<HTMLSelectElement>(
    "select[aria-label='" + label + "']",
  );
  if (direct) return direct;
  const owner = Array.from(document.querySelectorAll("label")).find(
    (item) => item.textContent?.includes(label),
  );
  return owner?.querySelector("select") ?? null;
}

async function click(element: Element) {
  await act(async () => {
    (element as HTMLElement).click();
    await Promise.resolve();
  });
  await flush();
}

async function setTextarea(value: string) {
  const area = document.querySelector("textarea") as HTMLTextAreaElement;
  const setter = Object.getOwnPropertyDescriptor(
    HTMLTextAreaElement.prototype, "value",
  )?.set;
  await act(async () => {
    setter?.call(area, value);
    area.dispatchEvent(new Event("input", { bubbles: true }));
    await Promise.resolve();
  });
}

async function setInput(element: HTMLInputElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(
    HTMLInputElement.prototype, "value",
  )?.set;
  await act(async () => {
    setter?.call(element, value);
    element.dispatchEvent(new Event("input", { bubbles: true }));
    await Promise.resolve();
  });
  await flush();
}

async function setSelect(element: HTMLSelectElement, value: string) {
  const setter = Object.getOwnPropertyDescriptor(
    HTMLSelectElement.prototype, "value",
  )?.set;
  await act(async () => {
    setter?.call(element, value);
    element.dispatchEvent(new Event("change", { bubbles: true }));
    await Promise.resolve();
  });
  await flush();
}

afterEach(async () => {
  unmount();
  window.localStorage.clear();
  window.sessionStorage.clear();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  await i18n.changeLanguage("zh-Hant");
});

describe("Research workspace contracts", () => {
  async function shellNavigate(name: string) {
    const nav = Array.from(document.querySelectorAll(".app-shell-nav-item"))
      .find(item => item.textContent?.trim() === (name === "Research" ? "AI Research" : name));
    expect(nav).toBeDefined();
    await click(nav!);
  }

  async function mountShell() {
    await i18n.changeLanguage("en");
    stubMatchMedia(false);
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root!.render(<React.StrictMode><App /></React.StrictMode>));
    await flush();
    await shellNavigate("Research");
  }

  const settingsDefaults = [
    { provider: "openai" as const, model: "gpt-6-luna", effort: "xhigh" },
    { provider: "anthropic" as const, model: "claude-sonnet-5-5", effort: "medium" },
  ];

  const coldDirections = [
    { from: "openai" as const, provider: "anthropic" as const, model: "claude-sonnet-5-5", label: "Anthropic" },
    { from: "anthropic" as const, provider: "openai" as const, model: "gpt-6.1-sol", label: "OpenAI" },
  ];
  const runBodies = (fetchMock: ReturnType<typeof stubFetch>) => fetchMock.mock.calls
    .filter(([input, init]) => new URL(String(input)).pathname === "/research/runs" && init?.method === "POST")
    .map(([, init]) => JSON.parse(String(init?.body)));

  it.each(coldDirections.flatMap(direction => ["none", "complete", "incomplete"].flatMap(edit =>
    ["none", "Home", "Settings"].map(page => ({ ...direction, edit, page })),
  )))("restores cold saved context from $from after $edit selection and $page navigation", async ({ from, provider, model, label, edit, page }) => {
    const cat = catalog();
    const original = settingsDefaults.find(tuple => tuple.provider === from)!;
    cat.routes.ai_research = { ...route("ai_research"), ...original };
    const chosenModel = edit === "incomplete" ? (provider === "openai" ? "gpt-6.2-astra" : "claude-haiku-5-5") : model;
    if (edit === "incomplete") {
      const entries = cat.effective!.tasks.ai_research!.providers![provider]!.models;
      entries.push({ ...entries.find(entry => entry.id === model)!, id: chosenModel, effort_options: ["low"] });
    }
    const listGate = deferred<void>();
    const messagesGate = deferred<void>();
    const rows = [thread("same", "Saved context"), thread("other", "Other context")];
    const source = message("PRIOR CONTEXT", { model: "gpt-fixture-archived", effort: "default" });
    const fetchMock = stubFetch({ catalog: cat, threads: rows, messages: { same: [source] } });
    vi.stubGlobal("fetch", async (input: string | URL | Request, init?: RequestInit) => {
      const path = new URL(String(input)).pathname;
      if (path === "/research/threads") await listGate.promise;
      if (path === "/research/threads/same/messages") await messagesGate.promise;
      return fetchMock(input, init);
    });
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "same");
    await mountShell();
    expect.soft(document.querySelector(".research-conversation-title")?.textContent).toBe("Loading Research history");
    await setTextarea("Keep this draft and context");
    if (edit !== "none") {
      await click(buttonContaining(label)!);
      await setSelect(select("Model")!, chosenModel);
      if (edit === "complete") await setSelect(select("effort")!, "low");
    }
    expect.soft(window.sessionStorage.getItem("arkscope.aiResearch.activeThreadId")).toBe("same");
    expect.soft(button("Send")?.disabled).toBe(true);
    if (page !== "none") {
      const old = document.querySelector("textarea")!;
      await shellNavigate(page);
      expect(old.isConnected).toBe(false);
      await shellNavigate("Research");
      expect.soft(document.querySelector("textarea")?.value).toBe("Keep this draft and context");
    }
    listGate.resolve();
    await flush();
    expect.soft(button("Send")?.disabled).toBe(true);
    expect(runBodies(fetchMock)).toEqual([]);
    messagesGate.resolve();
    await flush();
    expect.soft(document.querySelector(".research-conversation-title")?.textContent).toBe("Saved context");
    expect.soft(document.querySelector(".research-bubble-meta")?.textContent).toContain("gpt-fixture-archived · default");
    expect.soft(host!.textContent).toContain("PRIOR CONTEXT");
    expect.soft(document.querySelector("textarea")?.value).toBe("Keep this draft and context");
    if (edit === "incomplete") {
      expect(select("Model")?.value).toBe(chosenModel);
      expect(select("effort")?.value).toBe("");
      expect(button("Send")?.disabled).toBe(true);
      await setSelect(select("effort")!, "low");
    }
    await click(button("Send")!);
    expect(runBodies(fetchMock)).toEqual([expect.objectContaining({
      thread_id: "same", question: "Keep this draft and context",
      ...(edit === "none" ? original : { provider, model: chosenModel, effort: "low" }),
    })]);
  });

  it.each(["list", "detail", "messages", "missing"].flatMap(failure =>
    ["retry", "new", "other"].map(recovery => ({ failure, recovery })),
  ))("blocks cold $failure restoration without losing input and supports explicit $recovery", async ({ failure, recovery }) => {
    let failing = true;
    const rows = [thread("same", "Saved context"), thread("other", "Other context")];
    const fetchMock = stubFetch({ threads: rows, messages: { same: [message("PRIOR CONTEXT")] } });
    vi.stubGlobal("fetch", async (input: string | URL | Request, init?: RequestInit) => {
      const path = new URL(String(input)).pathname;
      if (path === "/research/threads") {
        if (failure === "list" && failing) return json({ detail: "offline failure" }, 500);
        if (failure === "detail" || failure === "missing") return json({ threads: [rows[1]], total: 1, limit: 50, offset: 0 });
      }
      if (failing && path === (failure === "messages" ? "/research/threads/same/messages" : "/research/threads/same")) {
        return json({ detail: "offline failure" }, failure === "missing" ? 404 : 500);
      }
      return fetchMock(input, init);
    });
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "same");
    await mountShell();
    await setTextarea("Recover this input");
    await setSelect(select("Model")!, "gpt-6.1-sol");
    await setSelect(select("effort")!, "low");
    expect.soft(document.querySelector(".research > .research-workspace .error-text, .research .error-text")?.textContent).toBeTruthy();
    expect.soft(document.querySelector(".research-conversation-title")?.textContent).toBe(
      failure === "messages" ? "Saved context" : "Could not load Research history",
    );
    expect.soft(button("Send")?.disabled).toBe(true);
    expect.soft(window.sessionStorage.getItem("arkscope.aiResearch.activeThreadId")).toBe("same");
    expect(runBodies(fetchMock)).toEqual([]);
    failing = false;
    if (recovery === "retry") {
      expect(button("Retry")).toBeDefined();
      await click(button("Retry")!);
    } else if (recovery === "new") await click(button("New Research")!);
    else {
      await click(button("History")!);
      if (failure === "list") await click(button("Refresh history")!);
      await click(button("Open conversation Other context")!);
    }
    await flush();
    expect(document.querySelector("textarea")?.value).toBe("Recover this input");
    expect(button("Send")?.disabled).toBe(false);
    await click(button("Send")!);
    const bodies = runBodies(fetchMock);
    expect(bodies).toHaveLength(1);
    if (recovery === "new") expect(bodies[0].thread_id).not.toMatch(/^(same|other)$/);
    else expect(bodies[0].thread_id).toBe(recovery === "retry" ? "same" : "other");
    expect(bodies[0]).toMatchObject({
      model: recovery === "retry" ? "gpt-6.1-sol" : "gpt-6-luna",
      effort: recovery === "retry" ? "low" : "xhigh",
    });
  });

  it.each([false, true].flatMap(hasHistory => ["retry", "refresh"].map(recovery => ({ hasHistory, recovery }))))(
    "recovers unresolved initial history with no saved ID (hasHistory=$hasHistory, $recovery)", async ({ hasHistory, recovery }) => {
      let failing = true;
      const fetchMock = stubFetch({ threads: hasHistory ? [thread("same", "Saved context")] : [] });
      vi.stubGlobal("fetch", (input: string | URL | Request, init?: RequestInit) => {
        if (failing && new URL(String(input)).pathname === "/research/threads") return Promise.resolve(json({}, 500));
        return fetchMock(input, init);
      });
      await mountShell();
      await setTextarea("Retain unresolved input");
      await setSelect(select("Model")!, "gpt-6.1-sol");
      await setSelect(select("effort")!, "low");
      expect(button("Send")?.disabled).toBe(true);
      expect(runBodies(fetchMock)).toEqual([]);
      failing = false;
      if (recovery === "retry") await click(button("Retry")!);
      else {
        await click(button("History")!);
        await click(button("Refresh history")!);
        await click(button("Close")!);
      }
      await flush();
      expect(document.querySelector(".research .error-text")).toBeNull();
      expect(document.querySelector("textarea")?.value).toBe("Retain unresolved input");
      expect(button("Send")?.disabled).toBe(false);
      await click(button("Send")!);
      expect(runBodies(fetchMock)).toEqual([expect.objectContaining({
        question: "Retain unresolved input", provider: "openai", model: "gpt-6.1-sol", effort: "low",
      })]);
      if (hasHistory) expect(runBodies(fetchMock)[0].thread_id).toBe("same");
      else expect(runBodies(fetchMock)[0].thread_id).not.toBe("same");
    },
  );

  it.each([
    { phase: "list", action: "new" },
    ...["new", "other"].map(action => ({ phase: "detail", action })),
    ...["new", "other", "delete-current", "delete-other"].map(action => ({ phase: "messages", action })),
  ])("does not let late cold $phase restoration undo $action", async ({ phase, action }) => {
    const gate = deferred<void>();
    const rows = [thread("same", "Saved context"), thread("other", "Other context")];
    const fetchMock = stubFetch({ threads: rows, messages: { same: [message("OLD RESPONSE")] } });
    vi.stubGlobal("fetch", async (input: string | URL | Request, init?: RequestInit) => {
      const path = new URL(String(input)).pathname;
      if (phase === "detail" && path === "/research/threads") return json({ threads: [rows[1]], total: 1, limit: 50, offset: 0 });
      if ((init?.method ?? "GET") === "GET" && path === (
        phase === "list" ? "/research/threads" : phase === "detail" ? "/research/threads/same" : "/research/threads/same/messages"
      )) await gate.promise;
      return fetchMock(input, init);
    });
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "same");
    await mountShell();
    await setSelect(select("Model")!, "gpt-6.1-sol");
    await setSelect(select("effort")!, "low");
    await setTextarea("Explicit destination");
    if (action === "new") await click(button("New Research")!);
    else {
      await click(button("History")!);
      if (action === "other") await click(button("Open conversation Other context")!);
      else {
        await click(button(action === "delete-current" ? "Permanently delete Saved context" : "Permanently delete Other context")!);
        await click(button("Permanently delete")!);
      }
    }
    gate.resolve();
    await flush();
    if (action !== "delete-other") expect(host!.textContent).not.toContain("OLD RESPONSE");
    expect(select("Model")?.value).toBe(action === "delete-other" ? "gpt-6.1-sol" : "gpt-6-luna");
    await click(button("Send")!);
    const bodies = runBodies(fetchMock);
    expect(bodies).toHaveLength(1);
    if (action === "other" || action === "delete-other") expect(bodies[0].thread_id).toBe(action === "other" ? "other" : "same");
    else expect(bodies[0].thread_id).not.toMatch(/^(same|other)$/);
  });

  it.each([
    {
      from: "openai" as const, to: "anthropic" as const,
      oldModel: "gpt-6-luna", model: "claude-sonnet-5-5", label: "Anthropic",
      oldAuth: "ChatGPT subscription sign-in", auth: "API key",
      oldQuota: "Uses subscription quota, not API billing", quota: "Uses API quota and counts toward API billing",
    },
    {
      from: "anthropic" as const, to: "openai" as const,
      oldModel: "claude-sonnet-5-5", model: "gpt-6.1-sol", label: "OpenAI",
      oldAuth: "API key", auth: "ChatGPT subscription sign-in",
      oldQuota: "Uses API quota and counts toward API billing", quota: "Uses subscription quota, not API billing",
    },
  ].flatMap(direction => [false, true].flatMap(priorBlocked =>
    [false, true].map(runtimeUnavailable => ({ ...direction, priorBlocked, runtimeUnavailable })),
  )))("shows only the pending choice from $from to $to until effort completes (priorBlocked=$priorBlocked, runtimeUnavailable=$runtimeUnavailable)", async ({ from, to, oldModel, model, label, oldAuth, auth, oldQuota, quota, priorBlocked, runtimeUnavailable }) => {
    const cat = catalog("chatgpt_oauth");
    cat.routes.ai_research = route("ai_research", from, oldModel, "xhigh");
    cat.effective!.tasks.ai_research!.providers![to]!.models.find(entry => entry.id === model)!.effort_options = ["low", "high"];
    if (priorBlocked) {
      const oldEntry = cat.effective!.tasks.ai_research!.providers![from]!.models.find(entry => entry.id === oldModel)!;
      oldEntry.eligible = false;
      oldEntry.reason_code = "model_task_unsupported";
    }
    const fetchMock = stubFetch({ catalog: cat, threads: [thread("same", "Same conversation")] });
    vi.stubGlobal("fetch", (input: string | URL | Request, init?: RequestInit) => {
      if (new URL(String(input)).pathname === "/query/providers") {
        return Promise.resolve(json({ providers: {
          openai: { available: !(runtimeUnavailable && to === "openai"), model: "gpt-6-luna" },
          anthropic: { available: !(runtimeUnavailable && to === "anthropic"), model: "claude-sonnet-5-5" },
        } }));
      }
      return fetchMock(input, init);
    });
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "same");
    await mountShell();
    const captions = () => Array.from(document.querySelectorAll(".research-pickerbar > span"))
      .map(element => element.textContent);
    expect(captions()).toContain(oldAuth);
    expect(captions()).toContain(oldQuota);
    if (priorBlocked) expect(captions()).toContain("This model does not support this task");

    await click(buttonContaining(label)!);
    await setSelect(select("Model")!, model);
    for (const page of ["Home", "Settings"]) {
      const oldComposer = document.querySelector("textarea")!;
      await shellNavigate(page);
      expect(oldComposer.isConnected).toBe(false);
      await shellNavigate("Research");
      expect(select("Model")?.value).toBe(model);
      expect(select("effort")?.value).toBe("");
      expect(document.querySelector(".research-providerbar .ui-button-primary")?.textContent).toContain(label);
      expect.soft(captions()).toEqual(["Choose an effort for this provider and model before submitting."]);
      await setTextarea("The pending route is not executable");
      expect(button("Send")?.disabled).toBe(true);
    }
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);

    await setSelect(select("effort")!, "high");
    await shellNavigate("Settings");
    await shellNavigate("Research");
    expect(select("Model")?.value).toBe(model);
    expect(captions()).toContain(auth);
    expect(captions()).toContain(quota);
    expect(captions()).not.toContain(oldAuth);
    expect(captions()).not.toContain(oldQuota);
    expect(captions()).not.toContain("This model does not support this task");
    expect(captions()).not.toContain("model_task_unsupported");
    await setTextarea("Use the completed route");
    expect(button("Send")?.disabled).toBe(runtimeUnavailable);
    if (runtimeUnavailable) {
      expect(captions()).toContain("This provider's runtime is currently unavailable");
    } else {
      expect(captions()).not.toContain("This provider's runtime is currently unavailable");
      expect(select("effort")?.value).toBe("high");
      await click(button("Send")!);
      const create = fetchMock.mock.calls.find(([, init]) => init?.method === "POST");
      expect(JSON.parse(String(create?.[1]?.body))).toMatchObject({
        thread_id: "same", provider: to, model, effort: "high",
      });
    }
  });

  it.each(settingsDefaults)("binds edits to the restoring conversation with $provider Settings until hydration completes", async tuple => {
    const cat = catalog();
    cat.routes.ai_research = { ...route("ai_research"), ...tuple };
    const rows = [thread("same", "Same conversation")];
    const delayed = deferred<void>();
    const fetchMock = stubFetch({ catalog: cat, threads: rows });
    let restoring = false;
    vi.stubGlobal("fetch", (input: string | URL | Request, init?: RequestInit) => {
      if (restoring && new URL(String(input)).pathname === "/research/threads") {
        return delayed.promise.then(() => json({ threads: rows, total: 1, limit: 50, offset: 0 }));
      }
      return fetchMock(input, init);
    });
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "same");
    await mountShell();
    await click(buttonContaining("OpenAI")!);
    await setSelect(select("Model")!, "gpt-6.1-sol");
    await setSelect(select("effort")!, "low");
    await shellNavigate("Home");
    restoring = true;
    await shellNavigate("Research");
    await setSelect(select("effort")!, "high");
    await setTextarea("Wait for the same conversation");
    expect(button("Send")?.disabled).toBe(true);
    await click(button("Send")!);
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
    delayed.resolve();
    await flush();
    expect(document.querySelector(".research-conversation-title")?.textContent).toBe("Same conversation");
    expect(select("Model")?.value).toBe("gpt-6.1-sol");
    expect(select("effort")?.value).toBe("high");
    expect(button("Send")?.disabled).toBe(false);
    await click(button("Send")!);
    const create = fetchMock.mock.calls.find(([, init]) => init?.method === "POST");
    expect(JSON.parse(String(create?.[1]?.body))).toMatchObject({
      thread_id: "same", provider: "openai", model: "gpt-6.1-sol", effort: "high",
    });
  });

  it.each(settingsDefaults.flatMap(tuple => ["Home", "Settings"].flatMap(page =>
    [false, true].map(fresh => ({ ...tuple, page, fresh })),
  )))("retains current override across actual $page unmount with $provider Settings (fresh=$fresh)", async ({ page, fresh, ...tuple }) => {
    const cat = catalog();
    cat.routes.ai_research = { ...route("ai_research"), ...tuple };
    const fetchMock = stubFetch({ catalog: cat, threads: [thread("same", "Same conversation")] });
    vi.stubGlobal("fetch", fetchMock);
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "same");
    window.localStorage.setItem(RESEARCH_SELECTION_STORAGE_KEY, JSON.stringify({
      version: 1, tuple: { provider: "openai", model: "gpt-6-luna", effort: "max" },
    }));
    await mountShell();
    if (fresh) await click(button("New Research")!);
    expect(select("Model")?.value).toBe(tuple.model);
    expect(select("effort")?.value).toBe(tuple.effort);
    await click(buttonContaining("OpenAI")!);
    await setSelect(select("Model")!, "gpt-6.1-sol");
    await setSelect(select("effort")!, "low");

    async function roundTrip() {
      const oldComposer = document.querySelector("textarea")!;
      await shellNavigate(page);
      expect(document.querySelector("textarea")).toBeNull();
      expect(oldComposer.isConnected).toBe(false);
      await shellNavigate("Research");
      expect(document.querySelector("textarea")).not.toBe(oldComposer);
      expect(select("Model")?.value).toBe("gpt-6.1-sol");
      expect(select("effort")?.value).toBe("low");
    }

    await roundTrip();
    await setTextarea("First retained turn");
    await click(button("Send")!);
    await roundTrip();
    await setTextarea("Second retained turn");
    await click(button("Send")!);
    const bodies = fetchMock.mock.calls.filter(([input, init]) =>
      new URL(String(input)).pathname === "/research/runs" && init?.method === "POST",
    ).map(([, init]) => JSON.parse(String(init?.body)));
    expect(bodies).toHaveLength(2);
    expect(bodies[0]).toMatchObject({ provider: "openai", model: "gpt-6.1-sol", effort: "low" });
    expect(bodies[0].thread_id).toBeTruthy();
    if (fresh) expect(bodies[0].thread_id).not.toBe("same");
    else expect(bodies[0].thread_id).toBe("same");
    expect(bodies[1]).toMatchObject({
      thread_id: bodies[0].thread_id, provider: "openai", model: "gpt-6.1-sol", effort: "low",
    });
    expect(fetchMock.mock.calls.some(([input]) => new URL(String(input)).pathname.endsWith("/selection"))).toBe(false);
  });

  it.each(settingsDefaults.flatMap(tuple => ["Home", "Settings"].flatMap(page =>
    [false, true].map(fresh => ({ ...tuple, page, fresh })),
  )))("keeps a selected model awaiting effort blocked across $page with $provider Settings (fresh=$fresh)", async ({ page, fresh, ...tuple }) => {
    const cat = catalog();
    cat.routes.ai_research = { ...route("ai_research"), ...tuple };
    cat.effective!.tasks.ai_research!.providers!.openai!.models.push({
      id: "gpt-6.2-astra", label: "GPT-6.2 Astra", status: "visible",
      visible_to_credential: true, eligible: true, reason_code: null,
      effort_options: ["low", "high"], thinking_mode: "none",
    });
    const fetchMock = stubFetch({ catalog: cat, threads: [thread("same", "Same conversation")] });
    vi.stubGlobal("fetch", fetchMock);
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "same");
    await mountShell();
    if (fresh) await click(button("New Research")!);
    await click(buttonContaining("OpenAI")!);
    await setSelect(select("Model")!, "gpt-6.2-astra");
    await setTextarea("Still requires effort");
    expect(button("Send")?.disabled).toBe(true);
    const oldComposer = document.querySelector("textarea")!;
    await shellNavigate(page);
    expect(oldComposer.isConnected).toBe(false);
    await shellNavigate("Research");
    expect(select("Model")?.value).toBe("gpt-6.2-astra");
    expect(select("effort")?.value).toBe("");
    expect(select("effort")?.getAttribute("aria-invalid")).toBe("true");
    await setTextarea("Cannot submit until effort is deliberate");
    expect(button("Send")?.disabled).toBe(true);
    await click(button("Send")!);
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
    await setSelect(select("effort")!, "high");
    expect(button("Send")?.disabled).toBe(false);
    await click(button("Send")!);
    const create = fetchMock.mock.calls.find(([, init]) => init?.method === "POST");
    expect(JSON.parse(String(create?.[1]?.body))).toMatchObject({
      provider: "openai", model: "gpt-6.2-astra", effort: "high",
    });
  });

  it.each(settingsDefaults.flatMap(tuple => ["new", "other", "delete-current", "delete-other"].flatMap(action =>
    [false, true].map(incomplete => ({ ...tuple, action, incomplete })),
  )))("keeps only the current conversation override after $action with $provider Settings (incomplete=$incomplete)", async ({ action, incomplete, ...tuple }) => {
    const cat = catalog();
    cat.routes.ai_research = { ...route("ai_research"), ...tuple };
    const entries = cat.effective!.tasks.ai_research!.providers!.openai!.models;
    entries.push({ ...entries[0], id: "gpt-6.2-astra", label: "GPT-6.2 Astra", effort_options: ["high"] });
    vi.stubGlobal("fetch", stubFetch({ catalog: cat, threads: [
      thread("same", "Same conversation"), thread("other", "Other conversation"),
    ] }));
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "same");
    await mountShell();
    await click(buttonContaining("OpenAI")!);
    await setSelect(select("Model")!, "gpt-6.1-sol");
    await setSelect(select("effort")!, "low");
    if (incomplete) await setSelect(select("Model")!, "gpt-6.2-astra");
    if (action === "new") await click(button("New Research")!);
    else {
      await click(button("History")!);
      if (action === "other") {
        await click(button("Open conversation Other conversation")!);
        await click(button("History")!);
        await click(button("Open conversation Same conversation")!);
      } else {
        await click(button(action === "delete-current" ? "Permanently delete Same conversation" : "Permanently delete Other conversation")!);
        await click(button("Permanently delete")!);
      }
    }
    await shellNavigate("Home");
    expect(document.querySelector("textarea")).toBeNull();
    await shellNavigate("Research");
    const retained = action === "delete-other";
    expect(select("Model")?.value).toBe(retained ? (incomplete ? "gpt-6.2-astra" : "gpt-6.1-sol") : tuple.model);
    expect(select("effort")?.value).toBe(retained ? (incomplete ? "" : "low") : tuple.effort);
    if (action === "new" || action === "delete-current") {
      expect(document.querySelector(".research-conversation-title")?.textContent).toBe("New conversation");
    }
    expect(window.localStorage.getItem(RESEARCH_SELECTION_STORAGE_KEY)).toBeNull();
  });

  it.each(["en", "zh-Hant"])("keeps %s provider/auth toggles independent of stale provider models and the selected route", async locale => {
    await i18n.changeLanguage(locale);
    const cat = catalog("chatgpt_oauth");
    cat.routes.ai_research = route("ai_research", "openai", "gpt-6.1-sol", "low");
    vi.stubGlobal("fetch", stubFetch({ catalog: cat }));
    await mountResearch();
    const model = host!.querySelector<HTMLSelectElement>(".research-pickerbar select")!;
    const providers = host!.querySelector(".research-providerbar")!;
    expect(model.value).toBe("gpt-6.1-sol");
    expect(host!.querySelector(".ui-page-header-context")?.textContent).toContain("gpt-6.1-sol");
    expect(providers.textContent).toContain("OpenAI");
    expect(providers.textContent).toContain(locale === "en" ? "ChatGPT subscription sign-in" : "ChatGPT 訂閱登入");
    expect(providers.textContent).not.toMatch(/gpt-|claude-/);
    await setSelect(model, "gpt-6-luna");
    await setSelect(select("effort")!, "high");
    expect(model.value).toBe("gpt-6-luna");
    expect(host!.querySelector(".ui-page-header-context")?.textContent).toContain("gpt-6-luna");
    expect(providers.textContent).not.toMatch(/gpt-|claude-/);
  });

  it.each([
    { provider: "openai" as const, model: "gpt-6.1-sol", effort: "low" },
    { provider: "anthropic" as const, model: "claude-sonnet-5-5", effort: "medium" },
  ])("sends the $provider Settings route in an existing conversation and preserves message provenance", async tuple => {
    const cat = catalog();
    cat.routes.ai_research = { ...route("ai_research"), ...tuple };
    const fetchMock = stubFetch({ catalog: cat, threads: [thread("historical", "Historical conversation")],
      messages: { historical: [message("UNCHANGED HISTORY", { model: "gpt-fixture-archived", effort: "default" })] },
      selections: { historical: { provider: "openai", model: "gpt-fixture-archived", effort: "default" } } });
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "historical");
    window.localStorage.setItem(RESEARCH_SELECTION_STORAGE_KEY, JSON.stringify({ version: 1, tuple: { provider: "openai", model: "gpt-6-luna", effort: "max" } }));
    vi.stubGlobal("fetch", fetchMock);
    await mountResearch();
    await vi.waitFor(() => expect(host!.textContent).toContain("UNCHANGED HISTORY"));
    expect(host!.querySelector(".research-bubble-meta")?.textContent).toContain("gpt-fixture-archived · default");
    expect(select("模型")?.value).toBe(tuple.model);
    expect(select("effort")?.value).toBe(tuple.effort);
    await setTextarea("Next turn from Settings");
    await click(button("送出")!);
    const create = fetchMock.mock.calls.find(([input, init]) => new URL(String(input)).pathname === "/research/runs" && init?.method === "POST");
    expect(JSON.parse(String(create?.[1]?.body ?? "{}"))).toMatchObject({ ...tuple, thread_id: "historical" });
  });

  it("preserves the explicit override through first server-confirmed ID and later turns, then resets on opening another conversation", async () => {
    const fetchMock = stubFetch({ threads: [thread("another", "Another conversation")] });
    vi.stubGlobal("fetch", fetchMock);
    await mountResearch();
    await click(button("新研究")!);
    await setSelect(select("模型")!, "gpt-6.1-sol");
    await setSelect(select("effort")!, "low");
    await setTextarea("First explicit turn");
    await click(button("送出")!);
    await vi.waitFor(() => expect(host!.querySelector(".research-pending")).toBeNull());
    await flush();
    expect(select("模型")?.value).toBe("gpt-6.1-sol");
    expect(select("effort")?.value).toBe("low");
    await setTextarea("Second explicit turn");
    await click(button("送出")!);
    await flush();
    const bodies = fetchMock.mock.calls.filter(([input, init]) => new URL(String(input)).pathname === "/research/runs" && init?.method === "POST")
      .map(([, init]) => JSON.parse(String(init?.body)));
    expect(bodies).toHaveLength(2);
    expect(bodies[0].thread_id).toBeTruthy();
    expect(bodies[1]).toMatchObject({ thread_id: bodies[0].thread_id, provider: "openai", model: "gpt-6.1-sol", effort: "low" });
    await click(button("歷史")!);
    await click(buttonContaining("Another conversation")!);
    expect(select("模型")?.value).toBe("gpt-6-luna");
    expect(select("effort")?.value).toBe("xhigh");
  });

  it("does not clear the current override when reopening the same conversation", async () => {
    vi.stubGlobal("fetch", stubFetch({ threads: [thread("same", "Same conversation")] }));
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "same");
    await mountResearch();
    await setSelect(select("模型")!, "gpt-6.1-sol");
    await setSelect(select("effort")!, "low");
    await click(button("歷史")!);
    await click(buttonContaining("Same conversation")!);
    expect(select("模型")?.value).toBe("gpt-6.1-sol");
    expect(select("effort")?.value).toBe("low");
  });

  it("renders the complete English Research workspace around original source content", async () => {
    await i18n.changeLanguage("en");
    const sourceTitle = "SOURCE::MU / Research 原始標題";
    const sourceQuestion = "SOURCE_QUESTION::<keep exactly>";
    const generatedAnswer = "GENERATED_BYTES_ß_研究_[]{}";
    vi.stubGlobal("fetch", stubFetch({
      threads: [thread("thread-english", sourceTitle)],
      messages: {
        "thread-english": [
          message(sourceQuestion, { role: "user" }),
          message(generatedAnswer),
        ],
      },
    }));
    window.sessionStorage.setItem(
      "arkscope.aiResearch.activeThreadId",
      "thread-english",
    );

    await mountResearch();
    await vi.waitFor(() => expect(host!.textContent).toContain(generatedAnswer));

    expect(host!.querySelector("h1")?.textContent).toBe("AI Research");
    expect(button("History")).toBeDefined();
    expect(button("Evidence")).toBeDefined();
    expect(button("New Research")).toBeDefined();
    expect(host!.querySelector("textarea")?.getAttribute("placeholder")).toBe(
      "Ask a question... (Enter to send, Shift+Enter for a new line)",
    );
    expect(host!.querySelector(".research-conversation-title")?.textContent).toBe(sourceTitle);
    expect(host!.textContent).toContain(sourceQuestion);
    expect(host!.textContent).toContain(generatedAnswer);
  });

  it("switches locale without remounting the workspace or resetting thread draft focus or drawers", async () => {
    await i18n.changeLanguage("zh-Hant");
    const fetchMock = stubFetch({
      threads: [thread("thread-stable", "SOURCE_THREAD_TITLE")],
      messages: {
        "thread-stable": [message("SOURCE_ANSWER", {
          tool_calls: [{
            name: "source_tool",
            input: { source: "SOURCE_INPUT" },
            result_preview: "SOURCE_RESULT",
          }],
        })],
      },
    });
    vi.stubGlobal("fetch", fetchMock);
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "thread-stable");
    await mountResearch();
    await vi.waitFor(() => expect(button("查看證據")).toBeDefined());
    await setTextarea("SOURCE_DRAFT_NOT_TRANSLATED");
    await click(button("查看證據")!);
    await click(document.querySelector("[aria-label='釘選']")!);
    await click(button("歷史")!);

    const workspace = host!.querySelector(".research-workspace")!;
    const textarea = host!.querySelector("textarea") as HTMLTextAreaElement;
    const modelSelect = select("模型")!;
    const modelOption = modelSelect.querySelector("option")!;
    const evidenceDrawer = host!.querySelector(".ui-drawer-inline")!;
    const historyDrawer = document.querySelector("[role='dialog']")!;
    const search = document.querySelector("[aria-label='搜尋歷史']") as HTMLInputElement;
    await setInput(search, "SOURCE_SEARCH_DRAFT");
    search.focus();
    const researchRequests = fetchMock.mock.calls.filter(([input]) => (
      new URL(String(input)).pathname.startsWith("/research/")
    )).length;

    await act(async () => { await i18n.changeLanguage("en"); });
    await flush();

    expect(host!.querySelector(".research-workspace")).toBe(workspace);
    expect(host!.querySelector("textarea")).toBe(textarea);
    expect(select("Model")).toBe(modelSelect);
    expect(modelSelect.querySelector("option")).toBe(modelOption);
    expect(textarea.value).toBe("SOURCE_DRAFT_NOT_TRANSLATED");
    expect(host!.querySelector(".ui-drawer-inline")).toBe(evidenceDrawer);
    expect(document.querySelector("[role='dialog']")).toBe(historyDrawer);
    expect(document.querySelector("[aria-label='Search history']")).toBe(search);
    expect(search.value).toBe("SOURCE_SEARCH_DRAFT");
    expect(document.activeElement).toBe(search);
    expect(historyDrawer.textContent).toContain("Research History");
    expect(evidenceDrawer.textContent).toContain("Evidence and Run Details");
    expect(fetchMock.mock.calls.filter(([input]) => (
      new URL(String(input)).pathname.startsWith("/research/")
    ))).toHaveLength(researchRequests);
  });

  it("localizes unselected suggestions and freezes the selected draft across locale changes", async () => {
    await i18n.changeLanguage("zh-Hant");
    vi.stubGlobal("fetch", stubFetch());
    await mountResearch();

    const suggestion = buttonContaining("從我的關注清單挑一家公司")!;
    expect(suggestion).toBeDefined();

    await act(async () => { await i18n.changeLanguage("en"); });
    await flush();
    expect(buttonContaining("Which recent articles")).toBe(suggestion);

    await click(suggestion);
    const textarea = host!.querySelector("textarea") as HTMLTextAreaElement;
    const selectedDraft = "Which recent articles cover a company on my watchlist, and what changed?";
    expect(textarea.value).toBe(selectedDraft);

    await act(async () => { await i18n.changeLanguage("zh-Hant"); });
    await flush();
    expect(textarea.value).toBe(selectedDraft);
    expect(buttonContaining("從我的關注清單挑一家公司")).toBe(suggestion);
  });

  it.each(["", "TESTX"])("changes only the question when a suggestion is clicked with ticker %j", async (value) => {
    const fetchMock = stubFetch();
    vi.stubGlobal("fetch", fetchMock);
    await mountResearch();
    const ticker = host!.querySelector<HTMLInputElement>("input.news-ticker")!;
    const question = host!.querySelector("textarea")!;
    if (value) await setInput(ticker, value);
    const suggestions = host!.querySelectorAll<HTMLButtonElement>(".research-suggest button");
    expect(suggestions).toHaveLength(4);
    for (const suggestion of suggestions) {
      await click(suggestion);
      expect(question.value).toBe(suggestion.textContent);
      expect(ticker.value).toBe(value);
    }
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "POST")).toBe(false);
  });

  it("preserves transcript tool model effort and generated answer bytes", async () => {
    await i18n.changeLanguage("en");
    const originalEffortSummary = i18n.getResource(
      "en",
      "research",
      "workspace.effortSummary",
    ) as string;
    i18n.addResource("en", "research", "workspace.effortSummary", "::effort={{effort}}::");
    try {
      const generatedAnswer = "GENERATED_SOURCE_BYTES::<alpha>&研究[]{}";
      const toolInput = { query: "SOURCE_QUERY::<do-not-localize>", count: 7 };
      const toolResult = "SOURCE_RESULT::<verbatim>";
      const sourceEffort = "source-effort::<>&{{raw}}";
      vi.stubGlobal("fetch", stubFetch({
        threads: [thread("thread-bytes", "SOURCE_TITLE::<verbatim>")],
        messages: {
          "thread-bytes": [message(generatedAnswer, {
            provider: "future-provider",
            model: "model/source-v1",
            effort: sourceEffort,
            tool_calls: [{ name: "source_tool_id", input: toolInput, result_preview: toolResult }],
          })],
        },
      }));
      window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "thread-bytes");
      await mountResearch();
      await vi.waitFor(() => expect(host!.textContent).toContain(generatedAnswer));

      const answerBubble = host!.querySelector(".research-bubble.assistant")!;
      const model = answerBubble.querySelector(".research-model")!;
      expect(model.textContent).toBe(
        `future-provider/model/source-v1 ::effort=${sourceEffort}::`,
      );
      await click(answerBubble.querySelector(".research-bubble-actions button")!);
      expect(document.querySelector("[role='dialog']")?.textContent).toContain(
        "Evidence and Run Details",
      );
      const input = document.querySelector(".research-evidence-input")!;
      const preview = document.querySelector(".research-evidence-preview")!;
      expect(input.textContent).toBe(JSON.stringify(toolInput, null, 2));
      expect(preview.textContent).toBe(toolResult);

      await act(async () => { await i18n.changeLanguage("zh-Hant"); });
      await flush();
      expect(host!.querySelector(".research-bubble.assistant")).toBe(answerBubble);
      expect(answerBubble.textContent).toContain(generatedAnswer);
      expect(answerBubble.querySelector(".research-model")).toBe(model);
      expect(model.textContent).toBe(`future-provider/model/source-v1 · ${sourceEffort}`);
      expect(document.querySelector(".research-evidence-input")).toBe(input);
      expect(input.textContent).toBe(JSON.stringify(toolInput, null, 2));
      expect(document.querySelector(".research-evidence-preview")).toBe(preview);
      expect(preview.textContent).toBe(toolResult);
    } finally {
      i18n.addResource("en", "research", "workspace.effortSummary", originalEffortSummary);
    }
  });

  it("keeps retired Fable 5 provenance visible in historical messages", async () => {
    await i18n.changeLanguage("en");
    vi.stubGlobal("fetch", stubFetch({
      threads: [thread("fable-history", "Historical Fable run")],
      messages: {
        "fable-history": [message("Historical answer", {
          provider: "anthropic",
          model: "claude-fixture-archived",
          effort: "max",
        })],
      },
    }));
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "fable-history");

    await mountResearch();
    await vi.waitFor(() => expect(host!.textContent).toContain("Historical answer"));

    const provenance = host!.querySelector(".research-bubble.assistant .research-model")!;
    expect(provenance.textContent).toBe("anthropic/claude-fixture-archived · max");
  });

  it("renders late stream outcomes in the current locale without replaying the request", async () => {
    await i18n.changeLanguage("zh-Hant");
    const createResult = deferred<Response>();
    const fetchMock = stubFetch({ createResponder: () => createResult.promise });
    vi.stubGlobal("fetch", fetchMock);
    await mountResearch();
    const prompt = "SOURCE_LATE_PROMPT::<verbatim>";
    await setTextarea(prompt);
    await click(button("送出")!);
    await vi.waitFor(() => expect(fetchMock.mock.calls.filter(([, init]) => (
      init?.method === "POST"
    ))).toHaveLength(1));

    await act(async () => {
      await i18n.changeLanguage("en");
      createResult.resolve(json({
        detail: { code: "provider_call_failed", message: "RAW_LATE_DIAGNOSTIC" },
      }, 503));
      await Promise.resolve();
    });
    await flush();
    await vi.waitFor(() => expect(host!.textContent).toContain("Provider call failed"));

    expect(host!.textContent).toContain(prompt);
    expect(host!.textContent).toContain(
      "The Provider could not complete this Research call. Try again later.",
    );
    expect(host!.textContent).not.toContain("RAW_LATE_DIAGNOSTIC");
    expect(fetchMock.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(1);
  });

  it("reports local persistence failure without claiming a provider failure or reattaching in a loop", async () => {
    await i18n.changeLanguage("en");
    const active = run("unsaved-run", "unsaved-thread", "running");
    const fetchMock = stubFetch({
      threads: [thread("unsaved-thread", "Unsaved output", active)],
      messages: { "unsaved-thread": [message("Original question", { role: "user" })] },
      events: { "unsaved-run": json({ detail: { code: "run_persistence_failed", message: "RAW_STORAGE_DETAIL" } }, 503) },
    });
    vi.stubGlobal("fetch", fetchMock);
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "unsaved-thread");
    await mountResearch();
    await vi.waitFor(() => expect(host!.textContent).toContain("Research output could not be saved locally."));
    await flush();
    expect(host!.textContent).toContain("Research could not be saved");
    expect(host!.textContent).not.toContain("Running model and tools");
    expect(host!.textContent).not.toContain("OpenAI is running");
    expect(host!.textContent).not.toContain("The background service continues the response.");
    expect(host!.textContent).not.toContain("Provider call failed");
    expect(host!.textContent).not.toContain("RAW_STORAGE_DETAIL");
    expect(fetchMock.mock.calls.filter(([url]) => String(url).includes("/events"))).toHaveLength(1);
    expect(fetchMock.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(0);
    expect(button("Stop")).not.toBeNull();
  });

  it("does not present an unverified old done event as a completed answer", async () => {
    await i18n.changeLanguage("en");
    const active = run("legacy-run", "legacy-thread", "running");
    const fetchMock = stubFetch({
      threads: [thread("legacy-thread", "Interrupted save", active)],
      messages: { "legacy-thread": [message("Original question", { role: "user" })] },
      events: { "legacy-run": json({
        run: { ...active, status: "interrupted", error_code: "run_completion_unverified" }, has_more: false,
        events: [
          { run_id: active.id, seq: 1, type: "done", data: { answer: "UNVERIFIED_COMPLETION" }, created_at: active.created_at },
          { run_id: active.id, seq: 2, type: "error", data: { code: "run_completion_unverified" }, created_at: active.created_at },
        ],
      }) },
    });
    vi.stubGlobal("fetch", fetchMock);
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "legacy-thread");
    await mountResearch();
    await vi.waitFor(() => expect(host!.textContent).toContain("Saved completion could not be verified"));
    expect(host!.textContent).not.toContain("UNVERIFIED_COMPLETION");
    expect(host!.textContent).not.toContain("Research completed");
    expect(fetchMock.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(0);
  });

  it("uses structured thread not-found facts instead of parsing Error.message", async () => {
    await i18n.changeLanguage("en");
    const missingCopy = "The requested Research conversation was not found and may have been deleted.";
    const genericCopy = "The requested Research conversation could not be loaded. Try again later.";
    const cases = [
      { id: "missing-null", code: null, expected: missingCopy },
      { id: "missing-code", code: "thread_missing", expected: missingCopy },
      {
        id: "wrong-status-null",
        code: null,
        status: 500,
        expected: genericCopy,
      },
      {
        id: "wrong-status-code",
        code: "thread_missing",
        status: 409,
        expected: genericCopy,
      },
      { id: "unknown-code", code: "future_missing_code", expected: genericCopy },
      {
        id: "wrong-child",
        code: "thread_missing",
        errorPath: "/research/threads/wrong-child/events",
        expected: genericCopy,
      },
      {
        id: "wrong-query",
        code: null,
        errorPath: "/research/threads/wrong-query?force=true",
        expected: genericCopy,
      },
    ] as const;

    for (const scenario of cases) {
      const status = "status" in scenario ? scenario.status : 404;
      unmount();
      window.sessionStorage.clear();
      const baseFetch = stubFetch();
      const requestedPath = `/research/threads/${scenario.id}`;
      const fetchMock = vi.fn(async (input: string | URL | Request, init?: RequestInit) => {
        const url = new URL(
          typeof input === "string" ? input : input instanceof URL ? input.href : input.url,
        );
        if (url.pathname === requestedPath) {
          if ("errorPath" in scenario) {
            throw new ApiError(
              "PLANTED_MESSAGE_NOT_AUTHORITY",
              scenario.errorPath,
              status,
              scenario.code,
              "RAW_DIAGNOSTIC_NOT_NORMAL_UI",
            );
          }
          return json({
            detail: scenario.code === null
              ? "PLANTED_MESSAGE_NOT_AUTHORITY"
              : {
                  code: scenario.code,
                  message: "PLANTED_MESSAGE_NOT_AUTHORITY",
                },
          }, status);
        }
        return await baseFetch(input, init);
      });
      vi.stubGlobal("fetch", fetchMock);
      window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", scenario.id);

      await mountResearch();
      await vi.waitFor(() => expect(host!.textContent).toContain(scenario.expected));
      expect(host!.textContent).not.toContain("PLANTED_MESSAGE");
      expect(host!.textContent).not.toContain("RAW_DIAGNOSTIC");
      expect(fetchMock.mock.calls.filter(([input]) => (
        new URL(String(input)).pathname === requestedPath
      ))).toHaveLength(1);
    }
  });

  it("keeps active progress and error chrome localized in one mounted workspace", async () => {
    await i18n.changeLanguage("zh-Hant");
    const active = run("run-active", "thread-active", "running", {
      error_code: null,
    });
    const activeEvents = deferred<Response>();
    vi.stubGlobal("fetch", stubFetch({
      threads: [thread("thread-active", "SOURCE_ACTIVE_THREAD", active)],
      messages: {
        "thread-active": [message("RAW_ERROR_DETAIL", {
          is_error: true,
          error_code: "model_timeout",
          error: "RAW_ERROR_DETAIL",
        })],
      },
      events: { "run-active": activeEvents.promise },
    }));
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "thread-active");
    await mountResearch();
    await vi.waitFor(() => expect(host!.querySelector("[data-stage='running']")).not.toBeNull());
    const progress = host!.querySelector("[data-stage='running']")!;
    const errorBubble = host!.querySelector(".research-bubble.assistant.failed")!;

    await act(async () => { await i18n.changeLanguage("en"); });
    await flush();
    expect(host!.querySelector("[data-stage='running']")).toBe(progress);
    expect(progress.textContent).toContain("Running model and tools");
    expect(host!.querySelector(".research-bubble.assistant.failed")).toBe(errorBubble);
    expect(errorBubble.textContent).toContain("Model run timed out");
    expect(errorBubble.textContent).not.toContain("RAW_ERROR_DETAIL");
  });

  it("keeps model selection metadata and no decorated-label reverse parsing", async () => {
    await i18n.changeLanguage("en");
    const sourceCatalog = catalog("chatgpt_oauth");
    const openAi = sourceCatalog.effective?.tasks.ai_research?.providers?.openai;
    expect(openAi).toBeDefined();
    if (!openAi) throw new Error("Research catalog fixture must include OpenAI");
    const selected = openAi.models.find((entry) => entry.id === "gpt-6-luna");
    expect(selected).toBeDefined();
    if (!selected) throw new Error("Research catalog fixture must include gpt-6-luna");
    selected.label = "Luna display · SOURCE / decorated";
    const fetchMock = stubFetch({ catalog: sourceCatalog });
    vi.stubGlobal("fetch", fetchMock);
    await mountResearch();
    await vi.waitFor(() => expect(host!.querySelector(
      ".research-pickerbar .research-pick select",
    )).not.toBeNull());
    const modelSelect = host!.querySelector<HTMLSelectElement>(
      ".research-pickerbar .research-pick select",
    )!;
    expect(modelSelect.selectedOptions[0]?.textContent).toContain(
      "Luna display · SOURCE / decorated",
    );

    expect(host!.textContent).toContain("Settings route");
    expect(host!.textContent).toContain("ChatGPT subscription sign-in");
    expect(host!.textContent).toContain("Uses subscription quota, not API billing");
    await setTextarea("SOURCE_MODEL_SELECTION_PROMPT");
    await click(button("Send")!);
    await vi.waitFor(() => expect(fetchMock.mock.calls.some(([, init]) => (
      init?.method === "POST"
    ))).toBe(true));
    const createCall = fetchMock.mock.calls.find(([, init]) => init?.method === "POST")!;
    const body = JSON.parse(String(createCall[1]?.body)) as Record<string, unknown>;
    expect(body).toMatchObject({
      provider: "openai",
      model: "gpt-6-luna",
      effort: "xhigh",
    });
    expect(String(body.model)).not.toContain("Luna display");
  });

  it("reactively localizes shared stance and trace without remounting Research", async () => {
    await i18n.changeLanguage("zh-Hant");
    const enabledProfile: InvestorProfileResponse = {
      ...PROFILE,
      profile: {
        ...PROFILE.profile,
        enabled: true,
        default_stance: "complementary",
      },
      effective_stance: "complementary",
      trace: {
        profile_active: true,
        assistant_stance: "complementary",
        skill_mode: "suggest_only",
        suggested_skills: ["source-suggested-skill"],
        applied_skills: ["source-applied-skill"],
      },
    };
    const savedApplied = message("Saved applied source answer", {
      personalization: enabledProfile.trace,
    });
    const savedSuggested = message("Saved suggested source answer", {
      personalization: {
        ...enabledProfile.trace,
        suggested_skills: ["source-suggested-skill"],
        applied_skills: [],
      },
    });
    const fetchMock = stubFetch({
      profile: enabledProfile,
      threads: [thread("thread-personalization", "Personalization research")],
      messages: { "thread-personalization": [savedApplied, savedSuggested] },
    });
    vi.stubGlobal("fetch", fetchMock);
    window.sessionStorage.setItem(
      "arkscope.aiResearch.activeThreadId",
      "thread-personalization",
    );
    await mountResearch();
    await vi.waitFor(() => expect(select("立場")).not.toBeNull());

    const stanceSelect = select("立場")!;
    await setSelect(stanceSelect, "growth_opportunity");
    await setTextarea("Keep this Research draft");
    const question = host!.querySelector("textarea") as HTMLTextAreaElement;
    const [appliedBubble, suggestedBubble] = [
      ...host!.querySelectorAll(".research-bubble.assistant"),
    ];
    const model = appliedBubble.querySelector(".research-model")!;
    const requestCount = fetchMock.mock.calls.length;
    expect(appliedBubble.textContent).toContain(
      "立場：互補投資人　套用技能：source-applied-skill",
    );
    expect(suggestedBubble.textContent).toContain(
      "立場：互補投資人　建議技能：source-suggested-skill",
    );

    await act(async () => {
      await i18n.changeLanguage("en");
    });
    await flush();

    expect(select("Stance")).toBe(stanceSelect);
    expect(stanceSelect.value).toBe("growth_opportunity");
    expect(stanceSelect.selectedOptions[0]?.textContent).toBe("Growth opportunity");
    expect(host!.querySelector("textarea")).toBe(question);
    expect(question.value).toBe("Keep this Research draft");
    const relocalizedBubbles = [
      ...host!.querySelectorAll(".research-bubble.assistant"),
    ];
    expect(relocalizedBubbles[0]).toBe(appliedBubble);
    expect(relocalizedBubbles[1]).toBe(suggestedBubble);
    expect(appliedBubble.querySelector(".research-model")).toBe(model);
    expect(model.textContent).toBe("openai/gpt-6-luna · high");
    expect(appliedBubble.textContent).toContain(
      "Stance: Complementary　Applied skills: source-applied-skill",
    );
    expect(suggestedBubble.textContent).toContain(
      "Stance: Complementary　Suggested skills: source-suggested-skill",
    );
    expect(fetchMock).toHaveBeenCalledTimes(requestCount);
  });

  it("keeps surrounding Research chrome and source model values unchanged", async () => {
    await i18n.changeLanguage("zh-Hant");
    const personalization = {
      profile_active: true,
      assistant_stance: "complementary" as const,
      skill_mode: "suggest_only" as const,
      suggested_skills: ["source-suggested-skill"],
      applied_skills: ["source-applied-skill"],
    };
    vi.stubGlobal("fetch", stubFetch({
      threads: [thread("thread-evidence-trace", "Evidence trace")],
      messages: {
        "thread-evidence-trace": [message("Source model answer", {
          personalization,
        })],
      },
    }));
    window.sessionStorage.setItem(
      "arkscope.aiResearch.activeThreadId",
      "thread-evidence-trace",
    );
    await mountResearch();
    await click(button("查看證據")!);

    const row = (label: string) => [...document.querySelectorAll(".research-run-detail-list > div")]
      .find((candidate) => candidate.querySelector("dt")?.textContent === label);
    const stanceValue = row("立場")?.querySelector("dd")!;
    const routeValue = row("路線")?.querySelector("dd")!;
    const skillValue = row("套用技能")?.querySelector("dd")!;
    expect(stanceValue.textContent).toBe("互補投資人");
    expect(routeValue.textContent).toBe("openai · gpt-6-luna · high");
    expect(skillValue.textContent).toBe("source-applied-skill");

    await act(async () => {
      await i18n.changeLanguage("en");
    });
    await flush();

    expect(row("Stance")?.querySelector("dd")).toBe(stanceValue);
    expect(stanceValue.textContent).toBe("Complementary");
    expect(row("Route")?.querySelector("dd")).toBe(routeValue);
    expect(routeValue.textContent).toBe("openai · gpt-6-luna · high");
    expect(row("Applied skills")?.querySelector("dd")).toBe(skillValue);
    expect(skillValue.textContent).toBe("source-applied-skill");
  });

  it("1. exposes New research, History, and Evidence in PageHeader without fixed side columns", async () => {
    vi.stubGlobal("fetch", stubFetch());
    await mountResearch();

    const actions = Array.from(
      host!.querySelectorAll(".ui-page-header-actions button"),
    ).map((item) => item.textContent?.trim());
    expect.soft(actions).toEqual(expect.arrayContaining(["新研究", "歷史", "證據"]));
    expect.soft(host!.querySelector(".research-grid")).toBeNull();
    expect.soft(host!.querySelector(".research-threads")).toBeNull();
    expect.soft(host!.querySelector(".research-trace")).toBeNull();
  });

  it("2. initializes new AI Research with the configured Settings route", async () => {
    vi.stubGlobal("fetch", stubFetch());
    await mountResearch();

    expect(select("模型")?.value).toBe("gpt-6-luna");
    expect(select("effort")?.value).toBe("xhigh");
    const context = host!.querySelector(".ui-page-header-context")?.textContent ?? "";
    expect.soft(context).toContain("openai · gpt-6-luna · xhigh");
    expect.soft(context).toContain("設定路線");
  });

  it("keeps the saved effort visible when model access, not effort, blocks research", async () => {
    const cat = catalog();
    cat.effective!.tasks.ai_research!.providers!.openai!.reason_code = "reauth_required";
    const fetchMock = stubFetch({ catalog: cat });
    vi.stubGlobal("fetch", fetchMock);
    await mountResearch();
    await setTextarea("Check the saved route");
    expect(select("effort")?.value).toBe("xhigh");
    expect(select("effort")?.hasAttribute("aria-invalid")).toBe(false);
    expect(host!.textContent).toContain("登入已失效");
    expect(button("送出")?.disabled).toBe(true);
    expect(runBodies(fetchMock)).toEqual([]);
  });

  it.each([
    { provider: "openai", label: "OpenAI", model: "gpt-6.1-sol" },
    { provider: "anthropic", label: "Anthropic", model: "claude-opus-5-5" },
  ])("keeps a compatible saved effort for a picked $provider model across turns without writing Settings", async ({ provider, label, model }) => {
    const cat = catalog();
    const saved = { ...cat.routes.ai_research! };
    const fetchMock = stubFetch({ catalog: cat });
    vi.stubGlobal("fetch", fetchMock);
    await mountResearch();
    await click(buttonContaining(label)!);
    await setSelect(select("模型")!, model);
    expect(select("effort")?.value).toBe(saved.effort);
    expect(runBodies(fetchMock)).toHaveLength(0);
    for (const question of ["First turn", "Second turn"]) {
      await setTextarea(question);
      await vi.waitFor(() => expect(button("送出")?.disabled).toBe(false));
      await click(button("送出")!);
    }
    expect(runBodies(fetchMock).map(body => [body.provider, body.model, body.effort])).toEqual([
      [provider, model, saved.effort], [provider, model, saved.effort],
    ]);
    expect(fetchMock.mock.calls.some(([input, init]) =>
      new URL(String(input)).pathname.startsWith("/config/model-routes") && (init?.method ?? "GET") !== "GET")).toBe(false);
    expect(cat.routes.ai_research).toEqual(saved);
  });

  it("keeps the last manual effort across model, provider and page switches without changing Settings", async () => {
    const cat = catalog();
    cat.routes.ai_research = route("ai_research", "openai", "gpt-6-luna", "max");
    const fetchMock = stubFetch({ catalog: cat });
    vi.stubGlobal("fetch", fetchMock);
    await mountShell();
    expect(select("effort")?.value).toBe("max");
    await setSelect(select("effort")!, "xhigh");
    await setSelect(select("Model")!, "gpt-6.1-sol");
    expect.soft(select("effort")?.value).toBe("xhigh");
    await click(buttonContaining("Anthropic")!);
    expect.soft(select("effort")?.value).toBe("xhigh");
    await click(buttonContaining("OpenAI")!);
    expect(select("Model")?.value).toBe("gpt-6-luna");
    await shellNavigate("Settings");
    await shellNavigate("Research");
    expect.soft(select("effort")?.value).toBe("xhigh");
    expect(runBodies(fetchMock)).toEqual([]);
    await setTextarea("Use the effort I picked");
    await click(button("Send")!);
    expect(runBodies(fetchMock)).toEqual([expect.objectContaining({
      provider: "openai", model: "gpt-6-luna", effort: "xhigh",
    })]);
    await click(button("New Research")!);
    expect(select("effort")?.value).toBe("max");
    expect(fetchMock.mock.calls.some(([input, init]) =>
      new URL(String(input)).pathname.startsWith("/config/model-routes") && (init?.method ?? "GET") !== "GET")).toBe(false);
  });

  it("does not replace the last manual effort with an automatic fallback", async () => {
    const cat = catalog();
    cat.routes.ai_research = route("ai_research", "openai", "gpt-6-luna", "max");
    cat.effective!.tasks.ai_research!.providers!.openai!.models[1].effort_options = ["low", "max"];
    vi.stubGlobal("fetch", stubFetch({ catalog: cat }));
    await mountResearch();
    await setSelect(select("effort")!, "xhigh");
    await setSelect(select("模型")!, "gpt-6.1-sol");
    expect(select("effort")?.value).toBe("max");
    await setSelect(select("模型")!, "gpt-6-luna");
    expect(select("effort")?.value).toBe("xhigh");
    await setSelect(select("模型")!, "gpt-6.1-sol");
    await setSelect(select("effort")!, "low");
    await setSelect(select("模型")!, "gpt-6-luna");
    expect(select("effort")?.value).toBe("low");
  });

  it("restores the saved model and effort on switching back to its provider", async () => {
    const cat = catalog();
    cat.routes.ai_research = route("ai_research", "anthropic", "claude-opus-5-5", "high");
    const fetchMock = stubFetch({ catalog: cat });
    vi.stubGlobal("fetch", fetchMock);
    await mountResearch();
    await click(buttonContaining("OpenAI")!);
    await click(buttonContaining("Anthropic")!);
    await setTextarea("Use my saved route");
    expect(select("模型")?.value).toBe("claude-opus-5-5");
    expect(select("effort")?.value).toBe("high");
    expect(button("送出")?.disabled).toBe(false);
    expect(runBodies(fetchMock)).toEqual([]);
    await click(button("送出")!);
    expect(runBodies(fetchMock)).toEqual([expect.objectContaining({
      provider: "anthropic", model: "claude-opus-5-5", effort: "high",
    })]);
  });

  it("uses the newly saved effort on reopening Research with a matching unfinished choice", async () => {
    const cat = catalog();
    const next = cat.effective!.tasks.ai_research!.providers!.openai!.models[1];
    next.effort_options = ["low", "high"];
    const fetchMock = stubFetch({ catalog: cat });
    vi.stubGlobal("fetch", fetchMock);
    await mountShell();
    await setSelect(select("Model")!, next.id);
    await setTextarea("Keep my draft");
    expect(select("effort")?.value).toBe("");
    await shellNavigate("Settings");
    cat.routes.ai_research = route("ai_research", "openai", next.id, "high");
    await shellNavigate("Research");
    expect(select("effort")?.value).toBe("high");
    expect(document.querySelector("textarea")?.value).toBe("Keep my draft");
    expect(button("Send")?.disabled).toBe(false);
    expect(runBodies(fetchMock)).toEqual([]);
  });

  it("3. uses effective provider/model/effort blocks and exposes disabled reasons", async () => {
    const cat = catalog();
    const listed = cat.effective!.tasks.ai_research!.providers!.openai!.models;
    listed[0].status = "route";
    listed[1].status = "advanced";
    const anthropic = cat.effective!.tasks.ai_research!.providers!.anthropic!;
    anthropic.executable = false;
    anthropic.reason_code = "task_auth_mode_unsupported";
    vi.stubGlobal("fetch", stubFetch({ catalog: cat }));
    await mountResearch();

    const provider = buttonContaining("Anthropic");
    expect.soft(provider?.disabled).toBe(true);
    expect.soft(provider?.textContent).toContain("此登入方式不支援這個任務");
    const picker = select("模型")!;
    expect(picker.querySelector("optgroup")).toBeNull();
    expect(Array.from(picker.options, option => option.value)).toEqual(listed.map(entry => entry.id));
    const hidden = Array.from(picker.options)
      .find((option) => option.value === "gpt-6.1-terra");
    expect.soft(hidden?.disabled).toBe(true);
    expect.soft(hidden?.textContent).toContain("探索清單未顯示");
    expect.soft(Array.from(select("effort")?.options ?? []).map((option) => option.value))
      .not.toEqual(expect.arrayContaining(["default", "none"]));
    expect.soft(Array.from(select("模型")?.options ?? []).map((option) => option.value))
      .not.toEqual(expect.arrayContaining(["gpt-fixture-archived", "claude-fixture-other"]));
    const context = host!.querySelector(".ui-page-header-context")?.textContent ?? "";
    expect.soft(context).toContain(" · xhigh");
  });

  it.each(["en", "zh-Hant"])("lists research models by name without grouping SDK candidates (%s)", async locale => {
    await i18n.changeLanguage(locale);
    const cat = catalog();
    const provider = cat.effective!.tasks.ai_research!.providers!.anthropic!;
    cat.effective!.providers!.anthropic!.auth_mode = "claude_code_oauth";
    provider.cache_state = "sdk_candidate";
    provider.models.forEach(entry => {
      entry.status = "sdk_candidate";
      entry.visible_to_credential = null;
    });
    const fetchMock = stubFetch({ catalog: cat });
    vi.stubGlobal("fetch", fetchMock);
    await mountResearch();
    await click(buttonContaining("Anthropic")!);
    const option = host!.querySelector<HTMLOptionElement>('option[value="claude-sonnet-5-5"]')!;
    expect(option.disabled).toBe(false);
    const picker = option.closest("select")!;
    expect(picker.querySelector("optgroup")).toBeNull();
    expect(option.textContent).toBe(provider.models.find(entry => entry.id === option.value)!.label);
    expect(picker.value).toBeTruthy();
    expect(fetchMock.mock.calls.filter(([, init]) => init?.method === "POST")).toHaveLength(0);
  });

  it("recovers a blocked Settings effort when the selected provider is clicked", async () => {
    const threadId = "legacy-default-recovery";
    const cat = catalog();
    cat.routes.ai_research = route("ai_research", "openai", "gpt-6.1-sol", "default");
    vi.stubGlobal("fetch", stubFetch({
      catalog: cat,
      threads: [thread(threadId, "Legacy effort")],
      selections: {
        [threadId]: { provider: "openai", model: "gpt-6.1-sol", effort: "default" },
      },
    }));
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", threadId);
    await mountResearch();
    await vi.waitFor(() => expect(button("送出")?.disabled).toBe(true));

    await click(buttonContaining("OpenAI")!);
    await vi.waitFor(() => {
      expect(select("模型")?.value).toBe("gpt-6.1-sol");
      expect(select("effort")?.value).toBe("");
    });
    await setSelect(select("effort")!, "xhigh");
    await setTextarea("Recover the legacy route");
    await vi.waitFor(() => expect(button("送出")?.disabled).toBe(false));
  });

  it("recovers a retired Settings model when the selected provider is clicked", async () => {
    const threadId = "retired-model-recovery";
    const cat = catalog();
    cat.routes.ai_research = route("ai_research", "openai", "gpt-fixture-archived", "low");
    vi.stubGlobal("fetch", stubFetch({
      catalog: cat,
      threads: [thread(threadId, "Retired model")],
      selections: {
        [threadId]: { provider: "openai", model: "gpt-fixture-archived", effort: "low" },
      },
    }));
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", threadId);
    await mountResearch();
    await vi.waitFor(() => expect(button("送出")?.disabled).toBe(true));

    await click(buttonContaining("OpenAI")!);
    await vi.waitFor(() => {
      expect(select("模型")?.value).toBe("gpt-6-luna");
      expect(select("effort")?.value).toBe("low");
    });
    await setSelect(select("effort")!, "xhigh");
    await setTextarea("Recover the retired route");
    await vi.waitFor(() => expect(button("送出")?.disabled).toBe(false));
  });

  it("retries a retired historical turn with the newly selected current tuple", async () => {
    const threadId = "retired-model-retry";
    const fetchMock = stubFetch({
      threads: [thread(threadId, "Retired model retry")],
      messages: {
        [threadId]: [
          message("Retry this historical question", {
            role: "user", provider: "openai", model: "gpt-fixture-archived",
            effort: "low", tickers: ["MU"],
          }),
          message("Historical provider failure", {
            provider: "openai", model: "gpt-fixture-archived", effort: "low",
            is_error: true, error_code: "provider_call_failed",
            error: "Historical provider failure",
          }),
        ],
      },
      selections: {
        [threadId]: { provider: "openai", model: "gpt-fixture-archived", effort: "low" },
      },
    });
    vi.stubGlobal("fetch", fetchMock);
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", threadId);
    await mountResearch();
    await vi.waitFor(() => expect(host!.textContent).toContain("Provider 呼叫失敗"));

    expect(host!.querySelector(".research-bubble-meta")?.textContent)
      .toContain("gpt-fixture-archived · low");
    expect(select("模型")?.value).toBe("gpt-6-luna");
    expect(select("effort")?.value).toBe("xhigh");
    await vi.waitFor(() => expect(button("重試")).toBeDefined());
    await click(button("重試")!);

    await vi.waitFor(() => expect(fetchMock.mock.calls.some(([input, init]) => (
      new URL(typeof input === "string" ? input : (input as Request).url).pathname
        === "/research/runs"
      && init?.method === "POST"
    ))).toBe(true));
    const create = fetchMock.mock.calls.find(([input, init]) => (
      new URL(typeof input === "string" ? input : (input as Request).url).pathname
        === "/research/runs"
      && init?.method === "POST"
    ));
    expect(JSON.parse(String(create?.[1]?.body ?? "{}"))).toMatchObject({
      thread_id: threadId,
      question: "Retry this historical question",
      provider: "openai",
      model: "gpt-6-luna",
      effort: "xhigh",
      retry_last_failed: true,
    });
  });

  it("recovers an active incomplete edit when the selected provider is clicked", async () => {
    const cat = catalog();
    cat.effective!.tasks.ai_research!.providers!.openai!.models[1].effort_options = ["low"];
    vi.stubGlobal("fetch", stubFetch({ catalog: cat }));
    await mountResearch();
    await setSelect(select("模型")!, "gpt-6.1-sol");
    expect(select("effort")?.value).toBe("");

    await click(buttonContaining("OpenAI")!);
    await vi.waitFor(() => {
      expect(select("模型")?.value).toBe("gpt-6-luna");
      expect(select("effort")?.value).toBe("xhigh");
    });
    await setTextarea("Recover the incomplete edit");
    await vi.waitFor(() => expect(button("送出")?.disabled).toBe(false));
  });

  it("omits a discovered but unregistered model from new research", async () => {
    const cat = catalog();
    cat.effective!.tasks.ai_research!.providers!.openai!.models.push({
      id: "gpt-7-custom",
      label: "GPT 7 custom",
      status: "visible",
      visible_to_credential: true,
      eligible: true,
      reason_code: "model_not_in_registry",
      thinking_mode: "none",
    });
    vi.stubGlobal("fetch", stubFetch({ catalog: cat }));
    await mountResearch();

    expect(Array.from(select("模型")!.options).map((option) => option.value)).not.toContain("gpt-7-custom");
  });

  it("clears stale route edits immediately when the active thread is deleted", async () => {
    const threadId = "delete-stale-selection";
    const cat = catalog();
    cat.effective!.tasks.ai_research!.providers!.openai!.models[1].effort_options = ["low"];
    vi.stubGlobal("fetch", stubFetch({ catalog: cat,
      threads: [thread(threadId, "Delete stale selection")],
      selections: {
        [threadId]: { provider: "openai", model: "gpt-6-luna", effort: "high" },
      },
    }));
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", threadId);
    await mountResearch();
    await vi.waitFor(() => expect(select("模型")?.value).toBe("gpt-6-luna"));

    await setSelect(select("模型")!, "gpt-6.1-sol");
    expect(select("effort")?.value).toBe("");
    await click(button("歷史")!);
    const deleteButton = Array.from(document.querySelectorAll<HTMLButtonElement>("button"))
      .find((candidate) => candidate.getAttribute("aria-label")
        === "永久刪除 Delete stale selection")!;
    await click(deleteButton);
    await click(button("永久刪除")!);

    await vi.waitFor(() => {
      expect(select("模型")?.value).toBe("gpt-6-luna");
      expect(select("effort")?.value).toBe("xhigh");
    });
    expect(host!.textContent).not.toContain("gpt-6.1-sol 尚未選擇 effort");
  });

  it("4. distinguishes subscription quota from API-key usage in provider context", async () => {
    vi.stubGlobal("fetch", stubFetch({ catalog: catalog("chatgpt_oauth") }));
    await mountResearch();

    const openai = buttonContaining("OpenAI");
    const anthropic = buttonContaining("Anthropic");
    expect.soft(openai?.textContent).toContain("ChatGPT 訂閱登入");
    expect.soft(anthropic?.textContent).toContain("API key");
    expect.soft(host!.textContent).toContain("使用訂閱額度，非 API 帳單");
    if (anthropic) await click(anthropic);
    expect.soft(select("effort")?.value).toBe("xhigh");
    const effort = select("effort");
    if (effort) await setSelect(effort, "low");
    expect.soft(host!.textContent).toContain("使用 API 額度，會計入 API 帳單");
  });

  it("5. blocks Send for an invalid Settings tuple and navigates exactly to Models settings", async () => {
    const cat = catalog();
    cat.routes.ai_research = route("ai_research", "openai", "gpt-removed", "high");
    const onNavigate = vi.fn();
    vi.stubGlobal("fetch", stubFetch({ catalog: cat }));
    await mountResearch({ onNavigate });
    await setTextarea("Keep this draft");

    expect.soft(button("送出")?.disabled).toBe(true);
    expect.soft(host!.textContent).toContain("此登入的探索清單未顯示此模型");
    const settings = button("前往模型設定");
    expect(settings).toBeDefined();
    if (!settings) return;
    await click(settings);
    expect(onNavigate).toHaveBeenCalledWith({
      kind: "settings_section", section: "models",
    });
  });

  it("6. asks for a supported effort when the saved one is unavailable and resets to Settings in a new conversation", async () => {
    const cat = catalog();
    cat.effective!.tasks.ai_research!.providers!.openai!.models[1].effort_options = ["low"];
    const fetchMock = stubFetch({ catalog: cat });
    vi.stubGlobal("fetch", fetchMock);
    await mountResearch();
    const model = select("模型");
    expect(model).not.toBeNull();
    if (!model) return;
    await setSelect(model, "gpt-6.1-sol");
    await setTextarea("Do not silently fallback");

    const effort = select("effort");
    expect.soft(effort?.value).toBe("");
    expect.soft(effort?.getAttribute("aria-invalid")).toBe("true");
    expect.soft(button("送出")?.disabled).toBe(true);
    expect.soft(window.localStorage.getItem(RESEARCH_SELECTION_STORAGE_KEY)).toBeNull();
    if (!effort) return;
    await setSelect(effort, "low");
    expect(select("effort")?.value).toBe("low");
    expect(window.localStorage.getItem(RESEARCH_SELECTION_STORAGE_KEY)).toBeNull();
    await click(button("新研究")!);
    await setTextarea("Use Settings in new conversation");
    await click(button("送出")!);
    await vi.waitFor(() => expect(fetchMock.mock.calls.some(([input, init]) => (
      new URL(typeof input === "string" ? input : (input as Request).url).pathname === "/research/runs"
      && init?.method === "POST"
    ))).toBe(true));
    const create = fetchMock.mock.calls.find(([input, init]) => (
      new URL(typeof input === "string" ? input : (input as Request).url).pathname === "/research/runs"
      && init?.method === "POST"
    ));
    expect(JSON.parse(String(create?.[1]?.body ?? "{}"))).toMatchObject({
      provider: "openai", model: "gpt-6-luna", effort: "xhigh",
    });
  });

  it("7. includes semantic provider, model, and effort in every create request", async () => {
    let resolveFirst!: (response: Response) => void;
    const firstCreate = new Promise<Response>((resolve) => { resolveFirst = resolve; });
    const secondEvents = new Promise<Response>(() => undefined);
    const oldRun = run("old-run", "thread-a", "succeeded");
    const fetchMock = stubFetch({
      threads: [thread("thread-a", "Existing research", oldRun)],
      selections: {
        "thread-a": { provider: "openai", model: "gpt-6-luna", effort: "xhigh" },
      },
      events: { "run-b": secondEvents },
      createResponder: (body, index) => index === 0
        ? firstCreate
        : json({ run: run("run-b", String(body.thread_id), "running") }),
    });
    vi.stubGlobal("fetch", fetchMock);
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "thread-a");
    await mountResearch();
    await setTextarea("Create a complete semantic tuple");
    const send = button("送出");
    expect(send?.disabled).toBe(false);
    if (!send) return;
    await click(send);

    const create = fetchMock.mock.calls.find(([input, init]) => (
      new URL(typeof input === "string" ? input : (input as Request).url).pathname
        === "/research/runs"
      && init?.method === "POST"
    ));
    expect(create).toBeDefined();
    const body = JSON.parse(String(create?.[1]?.body ?? "{}"));
    expect(body).toMatchObject({
      provider: "openai", model: "gpt-6-luna", effort: "xhigh",
    });
    expect.soft(host!.textContent).toContain("建立執行");
    expect.soft(host!.textContent).not.toContain("研究完成");

    await click(button("新研究")!);
    await setTextarea("Second request owns the workspace");
    await click(button("送出")!);
    await vi.waitFor(() => expect(fetchMock.mock.calls.some(([input]) => (
      new URL(typeof input === "string" ? input : (input as Request).url).pathname
        === "/research/runs/run-b/events"
    ))).toBe(true));
    resolveFirst(json({ run: run("run-a", "thread-a", "running") }));
    await flush();
    expect(fetchMock.mock.calls.some(([input]) => (
      new URL(typeof input === "string" ? input : (input as Request).url).pathname
        === "/research/runs/run-a/events"
    ))).toBe(false);
  });

  it("keeps Settings for the next turn when a completed run returns null effort", async () => {
    const completion = deferred<Response>();
    let threadId = "";
    vi.stubGlobal("fetch", stubFetch({
      events: { "null-effort-run": completion.promise },
      createResponder: (body) => {
        threadId = String(body.thread_id);
        return json({ run: run("null-effort-run", threadId, "running") });
      },
    }));
    await mountResearch();
    await setTextarea("Retain nullable run provenance");
    await click(button("送出")!);
    await vi.waitFor(() => expect(select("effort")?.value).toBe("xhigh"));

    await act(async () => {
      completion.resolve(json({
        run: run("null-effort-run", threadId, "succeeded", { effort: null }),
        events: [], has_more: false,
      }));
      await Promise.resolve();
    });
    await vi.waitFor(() => {
      expect(select("effort")?.value).toBe("xhigh");
    });
  });

  it.each([
    { label: "null", effort: null },
    { label: "blank", effort: "  " },
  ])("keeps the current override when completed $label effort is historical", async ({ effort }) => {
    const completion = deferred<Response>();
    let threadId = "";
    vi.stubGlobal("fetch", stubFetch({
      events: { "completed-provenance-run": completion.promise },
      createResponder: (body) => {
        threadId = String(body.thread_id);
        return json({ run: run("completed-provenance-run", threadId, "running") });
      },
    }));
    await mountResearch();
    const model = select("模型");
    if (!model) throw new Error("Research model picker must be available");
    await setSelect(model, "gpt-6.1-sol");
    const effortPicker = select("effort");
    if (!effortPicker) throw new Error("Research effort picker must be available");
    await setSelect(effortPicker, "low");
    await setTextarea("Completed provenance wins");
    await click(button("送出")!);

    await act(async () => {
      completion.resolve(json({
        run: run("completed-provenance-run", threadId, "succeeded", {
          model: "gpt-6.1-sol", effort,
        }),
        events: [], has_more: false,
      }));
      await Promise.resolve();
    });
    await vi.waitFor(() => {
      expect(select("effort")?.value).toBe("low");
    });
    expect(window.localStorage.getItem(RESEARCH_SELECTION_STORAGE_KEY)).toBeNull();

    await click(button("新研究")!);
    expect(select("模型")?.value).toBe("gpt-6-luna");
    expect(select("effort")?.value).toBe("xhigh");
  });

  it.each([
    { label: "default effort", tuple: { provider: "openai", model: "gpt-6-luna", effort: "default" } },
    { label: "none effort", tuple: { provider: "openai", model: "gpt-6-luna", effort: "none" } },
    { label: "retired model", tuple: { provider: "openai", model: "gpt-fixture-archived", effort: "low" } },
  ])("keeps historical $label in provenance instead of picker options", async ({ tuple }) => {
    const threadId = `legacy-${tuple.effort}-${tuple.model}`;
    vi.stubGlobal("fetch", stubFetch({
      threads: [thread(threadId, "Legacy provenance")],
      selections: { [threadId]: tuple },
      messages: { [threadId]: [message("Historical tuple", tuple)] },
    }));
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", threadId);
    await mountResearch();
    await vi.waitFor(() => expect(host!.textContent).toContain("Historical tuple"));

    expect(host!.querySelector(".research-bubble-meta")?.textContent)
      .toContain(`${tuple.model} · ${tuple.effort}`);
    if (tuple.model === "gpt-fixture-archived") {
      expect(Array.from(select("模型")?.options ?? []).map((option) => option.value))
        .not.toContain(tuple.model);
    } else {
      expect(Array.from(select("effort")?.options ?? []).map((option) => option.value))
        .not.toContain(tuple.effort);
    }
    expect(select("effort")?.value).toBe("xhigh");
    expect(select("模型")?.value).toBe("gpt-6-luna");
  });

  it("shows the stored historical default effort identifier literally", async () => {
    const threadId = "literal-default-history";
    vi.stubGlobal("fetch", stubFetch({
      threads: [thread(threadId, "Literal default")],
      messages: {
        [threadId]: [message("Historical answer", { effort: "default" })],
      },
      selections: {
        [threadId]: { provider: "openai", model: "gpt-6-luna", effort: "default" },
      },
    }));
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", threadId);
    await mountResearch();

    await vi.waitFor(() => expect(host!.textContent).toContain("Historical answer"));
    expect(host!.querySelector(".research-bubble-meta")?.textContent).toContain("default");
  });

  it("8. keeps an active draft editable with disabled Send and separate Stop and queues nothing", async () => {
    const active = run("active-run", "thread-a", "running");
    const never = new Promise<Response>(() => undefined);
    const fetchMock = stubFetch({
      threads: [thread("thread-a", "Active research", active)],
      events: { "active-run": never },
      cancelResponse: json({ detail: "cancel failed" }, 503),
    });
    vi.stubGlobal("fetch", fetchMock);
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "thread-a");
    await mountResearch();
    await setTextarea("A local draft while the run continues");

    const area = document.querySelector("textarea") as HTMLTextAreaElement;
    expect.soft(area.disabled).toBe(false);
    expect.soft(area.value).toBe("A local draft while the run continues");
    expect.soft(button("送出")?.disabled).toBe(true);
    expect.soft(button("停止")).toBeDefined();
    button("送出")?.click();
    expect(fetchMock.mock.calls.filter(([, init]) => init?.method === "POST"))
      .toHaveLength(0);
    await click(button("停止")!);
    expect.soft(button("送出")?.disabled).toBe(true);
    expect.soft(button("停止")).toBeDefined();
    expect.soft(area.value).toBe("A local draft while the run continues");
    expect(fetchMock.mock.calls.filter(([input, init]) => (
      init?.method === "POST"
      && new URL(typeof input === "string" ? input : (input as Request).url).pathname
        === "/research/runs"
    ))).toHaveLength(0);
  });

  it.each(["running", "succeeded", "cancelled"] as const)("honors the durable stop outcome on a %s reply", async (status) => {
    const active = run("stop-run", "thread-a", "running");
    let finishStop!: (response: Response) => void, finishPoll!: (response: Response) => void;
    const fetchMock = stubFetch({
      threads: [thread("thread-a", "Stop research", active)],
      events: { "stop-run": new Promise(resolve => { finishPoll = resolve; }) },
      cancelResponse: new Promise(resolve => { finishStop = resolve; }),
    });
    vi.stubGlobal("fetch", fetchMock);
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "thread-a");
    await mountResearch();
    await click(button("停止")!);
    expect(host!.textContent).toContain("正在停止研究");
    expect(button("停止")?.disabled).toBe(true);
    expect(button("送出")?.disabled).toBe(true);
    await act(async () => finishStop(json({ run: { ...active, status } })));
    await flush();
    expect(fetchMock.mock.calls.filter(([url]) => String(url).endsWith("/cancel"))).toHaveLength(1);
    if (status === "cancelled") {
      expect(host!.textContent).toContain("研究已取消");
      expect(host!.textContent).not.toContain("正在停止研究");
      expect(button("停止")).toBeUndefined();
      return;
    }
    if (status === "running") {
      expect(host!.textContent).toContain("尚未確認研究已停止");
      expect(button("送出")?.disabled).toBe(true);
    }
    await act(async () => finishPoll(json({
      run: { ...active, status: "succeeded" }, has_more: false,
      events: [{ run_id: active.id, seq: 1, type: "done", data: { answer: "Durable answer won the race" }, created_at: active.created_at }],
    })));
    await vi.waitFor(() => expect(host!.textContent).toContain("Durable answer won the race"));
    expect(host!.textContent).not.toContain("尚未確認研究已停止");
  });

  it.each(["timeout", "offline", "503", "403"])("tracks the run after a %s stop response", async (kind) => {
    const active = run("slow-stop", "thread-a", "running");
    let finishPoll!: (value: Response) => void;
    let finishStop!: (value: Response) => void, loseReply!: (error: Error) => void;
    const fetchMock = stubFetch({
      threads: [thread(active.thread_id, "Slow stop", active)],
      events: { [active.id]: new Promise(resolve => { finishPoll = resolve; }) },
      cancelResponse: new Promise((resolve, reject) => { finishStop = resolve; loseReply = reject; }),
    });
    vi.stubGlobal("fetch", fetchMock);
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", active.thread_id);
    await mountResearch();
    await click(button("停止")!);
    await act(async () => {
      if (kind === "timeout") loseReply(new DOMException("aborted", "AbortError"));
      else if (kind === "offline") loseReply(new TypeError("Failed to fetch"));
      else finishStop(json({ detail: "stop response" }, Number(kind)));
    });
    if (kind === "403") {
      expect(host!.textContent).toContain("無法停止目前研究");
      return;
    }
    expect(host!.textContent).toContain("尚未確認研究已停止");
    expect(host!.textContent).not.toContain("無法停止目前研究");
    expect(button("送出")?.disabled).toBe(true);
    await act(async () => finishPoll(json({
      run: { ...active, status: "cancelled", error_code: "run_cancelled" }, has_more: false,
      events: [{ run_id: active.id, seq: 1, type: "error", data: { error_code: "run_cancelled" }, created_at: active.created_at }],
    })));
    await vi.waitFor(() => expect(host!.textContent).toContain("研究已取消"));
    expect(host!.textContent).not.toContain("尚未確認研究已停止");
    expect(fetchMock.mock.calls.filter(([url]) => String(url).endsWith("/cancel"))).toHaveLength(1);
  });

  it("9. shows factual queued/running timing, the configured bound, and confirmation grace", async () => {
    const now = Date.now();
    const queued = run("timed-run", "thread-a", "queued", {
      created_at: new Date(now - 1_201_000).toISOString(),
    });
    let resolveEvent!: (response: Response) => void;
    const event = new Promise<Response>((resolve) => { resolveEvent = resolve; });
    vi.stubGlobal("fetch", stubFetch({
      threads: [thread("thread-a", "Timed research", queued)],
      events: { "timed-run": event },
    }));
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "thread-a");
    await mountResearch();

    expect.soft(host!.textContent).toContain("等待執行");
    expect.soft(host!.textContent).not.toContain("本階段上界");
    resolveEvent(json({
      run: {
        ...queued, status: "running",
        started_at: new Date(now - 901_000).toISOString(),
      },
      events: [], has_more: false,
    }));
    await flush();
    expect.soft(host!.textContent).toContain("模型與工具執行中");
    expect.soft(host!.textContent).toContain("總耗時 20m 01s");
    expect.soft(host!.textContent).toContain("階段耗時 15m 01s");
    expect.soft(host!.textContent).toContain("本階段上界 15m 00s");
    expect.soft(host!.textContent).toContain("已達上界，等待伺服器確認");
  });

  it("10. makes narrow History/Evidence exclusive and permits only wide nonempty Evidence to pin", async () => {
    const evidence = message("Completed answer", {
      run_id: "run-evidence",
      tool_calls: [{
        name: "search_news", input: { ticker: "MU" },
        result_preview: "Reviewed source preview",
      }],
      tools_used: ["search_news"],
      personalization: {
        profile_active: true, assistant_stance: "neutral", skill_mode: "suggest_only",
        suggested_skills: [], applied_skills: ["evidence-first"],
      },
    });
    const options = {
      threads: [thread("thread-a", "Evidence research")],
      messages: { "thread-a": [evidence] },
      runDetails: {
        "run-evidence": json({ run: run("run-evidence", "thread-a", "succeeded", {
          effort: "default",
          assistant_stance: "growth_opportunity",
          token_usage: { total_input_tokens: 100, total_output_tokens: 20, total_tokens: 120 },
        }) }),
      },
    };
    vi.stubGlobal("fetch", stubFetch(options));
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "thread-a");
    await mountResearch({ narrow: true });
    await click(button("歷史")!);
    const evidenceButton = button("證據");
    expect(evidenceButton).toBeDefined();
    if (!evidenceButton) return;
    await click(evidenceButton);
    expect.soft(document.querySelectorAll("[role='dialog']")).toHaveLength(1);
    expect.soft(document.querySelector("[role='dialog']")?.textContent).toContain("證據");
    expect.soft(document.querySelector("[role='dialog']")?.textContent).not.toContain("研究歷史");
    expect.soft(document.querySelector("[role='dialog']")?.textContent).toContain("中性");
    expect.soft(document.querySelector("[role='dialog']")?.textContent).not.toContain("成長機會派");
    expect.soft(document.querySelector("[role='dialog']")?.textContent).toContain("openai · gpt-6-luna · default");
    expect.soft(document.querySelector("[role='dialog']")?.textContent).toContain("總輸入 tokens");
    expect.soft(document.querySelector("[role='dialog']")?.textContent).not.toContain("total_input_tokens");

    unmount();
    vi.stubGlobal("fetch", stubFetch(options));
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "thread-a");
    await mountResearch({ narrow: false });
    await click(button("證據")!);
    const pin = button("釘選");
    expect(pin).toBeDefined();
    if (!pin) return;
    await click(pin);
    const inline = document.querySelector("aside[role='complementary']");
    expect.soft(inline?.textContent).toContain("search_news");
    expect.soft(document.querySelector("[role='dialog']")).toBeNull();
    await click(button("歷史")!);
    expect.soft(document.querySelector("aside[role='complementary']")).not.toBeNull();
    expect.soft(document.querySelector("[role='dialog']")?.textContent).toContain("研究歷史");
    await setShellNarrow(true);
    const remainingDialog = document.querySelector<HTMLElement>("[role='dialog']");
    expect.soft(document.querySelectorAll("[role='dialog']")).toHaveLength(1);
    expect.soft(remainingDialog?.textContent).toContain("研究歷史");
    expect.soft(remainingDialog?.contains(document.activeElement)).toBe(true);
    expect.soft(document.querySelector("aside[role='complementary']")).toBeNull();
  });

  it("11. auto-closes and unpins empty Evidence and reserves zero width", async () => {
    const withEvidence = thread("thread-a", "With evidence");
    const empty = thread("thread-b", "Empty evidence");
    vi.stubGlobal("fetch", stubFetch({
      threads: [withEvidence, empty],
      messages: {
        "thread-a": [message("Answer", {
          tool_calls: [{ name: "search_news", result_preview: "One source" }],
        })],
        "thread-b": [message("Answer without tools")],
      },
    }));
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "thread-a");
    await mountResearch({ narrow: false });
    const evidenceButton = button("證據");
    expect(evidenceButton).toBeDefined();
    if (!evidenceButton) return;
    await click(evidenceButton);
    await click(button("釘選")!);
    await click(button("歷史")!);
    const emptyRow = document.querySelector(
      "button[aria-label='開啟對話 Empty evidence']",
    );
    expect(emptyRow).not.toBeNull();
    if (!emptyRow) return;
    await click(emptyRow);

    expect.soft(document.querySelector("aside[role='complementary']")).toBeNull();
    expect.soft(host!.querySelector(".research-trace")).toBeNull();
    await click(button("證據")!);
    expect.soft(document.querySelector("[role='dialog']")?.textContent)
      .toContain("此回合沒有可用的工具證據紀錄");
    expect.soft(button("釘選")).toBeUndefined();
  });

  it("12. preserves a completed transcript and presents partial state when run details fail", async () => {
    const raw = "diagnostic backend exploded";
    const fetchMock = stubFetch({
      threads: [thread("thread-a", "Completed research")],
      messages: {
        "thread-a": [message("Durable completed answer", {
          run_id: "run-detail-fails",
          tool_calls: [{ name: "search_news", result_preview: "Stored preview" }],
        })],
      },
      runDetails: {
        "run-detail-fails": json({ detail: raw }, 503),
      },
    });
    vi.stubGlobal("fetch", fetchMock);
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "thread-a");
    await mountResearch();
    const evidence = button("證據");
    expect(evidence).toBeDefined();
    if (!evidence) return;
    await click(evidence);
    await vi.waitFor(() => expect(fetchMock.mock.calls.some(([input]) => (
      new URL(typeof input === "string" ? input : (input as Request).url).pathname
        === "/research/runs/run-detail-fails"
    ))).toBe(true));

    expect.soft(host!.querySelector(".research-bubble.assistant")?.textContent)
      .toContain("Durable completed answer");
    expect.soft(document.querySelector("[data-state='partial']")).not.toBeNull();
    expect.soft(document.body.textContent).toContain("執行詳情");
    expect.soft(document.body.textContent).not.toContain(raw);

    unmount();
    const unrelatedLatest = run("run-latest", "thread-legacy", "running");
    const activeEvents = json({
      run: unrelatedLatest,
      events: [{
        run_id: "run-latest", seq: 1, type: "tool_start",
        data: { tool: "active_only_tool", input: { ticker: "MU" } },
        created_at: "2026-07-18T00:01:30Z",
      }],
      has_more: false,
    });
    const legacyFetch = stubFetch({
      threads: [thread("thread-legacy", "Legacy research", unrelatedLatest)],
      messages: { "thread-legacy": [message("Legacy answer without run link", {
        token_usage: { input_tokens: 10, output_tokens: 5, total_tokens: 15 },
        tools_used: ["search_news"],
        personalization: {
          profile_active: true, assistant_stance: "neutral", skill_mode: "suggest_only",
          suggested_skills: [], applied_skills: ["legacy-skill"],
        },
      })] },
      events: { "run-latest": activeEvents },
    });
    vi.stubGlobal("fetch", legacyFetch);
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "thread-legacy");
    await mountResearch();
    const messageEvidenceButton = button("查看證據")!;
    await click(messageEvidenceButton);

    expect.soft(document.body.textContent).toContain("此舊回合沒有精確 run 連結");
    expect.soft(document.body.textContent).toContain("openai · gpt-6-luna · high");
    expect.soft(document.body.textContent).toContain("輸入 tokens");
    expect.soft(document.body.textContent).toContain("legacy-skill");
    expect.soft(document.body.textContent).not.toContain("active_only_tool");
    expect.soft(legacyFetch.mock.calls.some(([input]) => (
      new URL(typeof input === "string" ? input : (input as Request).url).pathname
        === "/research/runs/run-latest"
    ))).toBe(false);
    await click(button("關閉")!);
    expect(document.activeElement).toBe(messageEvidenceButton);

    unmount();
    vi.stubGlobal("fetch", stubFetch({
      threads: [thread("thread-cancelled", "Cancelled research")],
      messages: {
        "thread-cancelled": [message("raw cancellation detail", {
          is_error: true,
          error_code: "run_cancelled",
          error: "raw cancellation detail",
        })],
      },
    }));
    window.sessionStorage.setItem("arkscope.aiResearch.activeThreadId", "thread-cancelled");
    await mountResearch();
    const cancelledBubble = host!.querySelector(".research-bubble.assistant");
    expect.soft(cancelledBubble?.getAttribute("data-state")).toBe("interrupted");
    expect.soft(cancelledBubble?.textContent).toContain("研究已取消");
    expect.soft(cancelledBubble?.textContent).not.toContain("raw cancellation detail");
  });
});
