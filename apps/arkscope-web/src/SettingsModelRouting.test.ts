/** @vitest-environment jsdom */
import React from "react";
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { act } from "react";
import { createRoot } from "react-dom/client";
import i18n from "i18next";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type {
  ModelCatalog,
  ModelDiscoveryResult,
  ModelTask,
  ProviderCredential,
  RuntimeConfig,
  TaskRoute,
} from "./api";
import type {
  EnabledSettingsSection,
  SettingsNavigationRequest,
} from "./shell/navigation";

(globalThis as typeof globalThis & { IS_REACT_ACT_ENVIRONMENT: boolean })
  .IS_REACT_ACT_ENVIRONMENT = true;

const controls = vi.hoisted(() => ({
  getModelCatalog: vi.fn(),
  getSAArticleReviewRuntime: vi.fn(),
  saveFixedTaskRuntime: vi.fn(async () => ({ fixed_task_runtime: {} })),
  saveModelRoutes: vi.fn(),
  testTaskModelAccess: vi.fn(),
  discoverModels: vi.fn(),
  catalogPending: null as Promise<ModelCatalog> | null,
  catalogError: null as Error | null,
  catalogOverride: null as ModelCatalog | null,
}));

const CURRENT_MODEL_IDS = [
  "gpt-6-luna", "gpt-6.1-terra", "gpt-6.1-sol",
  "claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5",
] as const;
const TASK_EFFORT_IDS = ["low", "medium", "high", "xhigh", "max"];

const taskRoute = (
  task: ModelTask,
  provider: "openai" | "anthropic",
  model: string,
): TaskRoute => ({
  task, provider, model, effort: "low", source: "db", warning: null,
});

const providerBlock = (provider: "openai" | "anthropic", model: string) => ({
  executable: true,
  reason_code: null,
  cache_state: "ok",
  discovered_at: "2026-07-11T00:00:00Z",
  models: [{
    id: model,
    label: model,
    status: "visible" as const,
    visible_to_credential: true,
    eligible: true,
    reason_code: null,
    thinking_mode: "none",
  }],
});

const routes = {
  card_synthesis: taskRoute("card_synthesis", "openai", "gpt-6-luna"),
  card_translation: taskRoute("card_translation", "anthropic", "claude-sonnet-5-5"),
  ai_research: taskRoute("ai_research", "openai", "gpt-6-luna"),
};

const catalog: ModelCatalog = {
  providers: ["anthropic", "openai"],
  tasks: [
    { id: "card_synthesis", label: "生成", description: "", default_provider: "openai", recommended_model: "gpt-6-luna" },
    { id: "card_translation", label: "翻譯", description: "", default_provider: "anthropic", recommended_model: "claude-sonnet-5-5" },
    { id: "ai_research", label: "研究", description: "", default_provider: "openai", recommended_model: "gpt-6-luna" },
  ],
  models: CURRENT_MODEL_IDS.map((id) => ({
    id,
    provider: id.startsWith("gpt-") ? "openai" as const : "anthropic" as const,
    label: id,
    quality: "frontier" as const,
    speed: "medium" as const,
    cost_tier: "medium" as const,
    supports_structured_output: true,
    supports_tool_calling: true,
    effort_options: TASK_EFFORT_IDS,
    task_route_status: "current" as const,
    aliases: id === "gpt-6.1-sol" ? ["gpt-6.1-sol"] : [],
    recommended_for: [],
    source_url: "",
    verified_at: "",
    notes: "",
  })),
  effort_options: {
    openai: TASK_EFFORT_IDS.map((id) => ({ id, provider: "openai" as const, label: id, description: "", applies_to_card_tasks: true })),
    anthropic: TASK_EFFORT_IDS.map((id) => ({ id, provider: "anthropic" as const, label: id, description: "", applies_to_card_tasks: true })),
  },
  current_model_ids: [...CURRENT_MODEL_IDS],
  retired_model_ids: ["gpt-fixture-unlisted-20", "claude-fixture-unlisted-2", "claude-fixture-unlisted-5"],
  model_lifecycle: [
    { id: "gpt-6.1-sol", provider: "openai", task_route_status: "current", aliases: ["gpt-6.1-sol"] },
    { id: "gpt-6.1-terra", provider: "openai", task_route_status: "current", aliases: [] },
    { id: "gpt-6-luna", provider: "openai", task_route_status: "current", aliases: [] },
    { id: "gpt-fixture-unlisted-20", provider: "openai", task_route_status: "retired", aliases: [] },
    { id: "claude-fable-5-2", provider: "anthropic", task_route_status: "current", aliases: [] },
    { id: "claude-fixture-unlisted-2", provider: "anthropic", task_route_status: "retired", aliases: [] },
    { id: "claude-opus-5-5", provider: "anthropic", task_route_status: "current", aliases: [] },
    { id: "claude-sonnet-5-5", provider: "anthropic", task_route_status: "current", aliases: [] },
    { id: "claude-fixture-unlisted-5", provider: "anthropic", task_route_status: "retired", aliases: [] },
  ],
  routes,
  credentials: { openai: [], anthropic: [] },

  effective: {
    providers: {
      openai: { credential_id: "local:7", auth_mode: "api_key", label: "OpenAI API" },
      anthropic: null,
    },
    tasks: Object.fromEntries((Object.keys(routes) as (keyof typeof routes)[]).map((task) => [task, {
      verified: [], advanced: [], cache_state: "ok", discovered_at: null,
      current_provider: routes[task].provider,
      providers: {
        openai: providerBlock("openai", "gpt-6-luna"),
        anthropic: providerBlock("anthropic", "claude-sonnet-5-5"),
      },
    }])) as ModelCatalog["effective"] extends { tasks: infer T } ? T : never,
  },
};

function catalogWithOAuthTranslation(): ModelCatalog {
  const modelId = "gpt-6-astra";
  const credential: ProviderCredential = {
    id: "local:7",
    provider: "openai",
    auth_type: "chatgpt_oauth",
    label: "ChatGPT subscription Pro",
    account_label: "prolite",
    expires_at: null,
    source: "profile_state.db",
    available: true,
    masked: null,
    active: true,
    editable: true,
    can_discover_models: true,
    can_test_models: true,
    notes: "",
  };
  const translation = catalog.effective!.tasks.card_translation!;
  return {
    ...catalog,
    current_model_ids: [...(catalog.current_model_ids ?? []), modelId],
    model_lifecycle: [
      ...(catalog.model_lifecycle ?? []),
      { id: modelId, provider: "openai", task_route_status: "current", aliases: [] },
    ],
    credentials: { ...catalog.credentials, openai: [credential] },
    effective: {
      providers: {
        ...catalog.effective!.providers,
        openai: {
          credential_id: credential.id,
          auth_mode: credential.auth_type,
          label: credential.label,
          plan_type: "prolite",
        },
      },
      tasks: {
        ...catalog.effective!.tasks,
        card_translation: {
          ...translation,
          providers: {
            ...translation.providers,
            openai: {
              executable: true,
              reason_code: null,
              cache_state: "ok",
              discovered_at: "2026-09-03T12:00:00Z",
              models: [{
                id: modelId,
                label: "GPT-6 Astra",
                status: "visible",
                visible_to_credential: true,
                eligible: true,
                reason_code: null,
                thinking_mode: "none",
                effort_options: TASK_EFFORT_IDS,
              }],
            },
          },
        },
      },
    },
  };
}

vi.mock("./api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./api")>();
  return {
    ...actual,
    getModelCatalog: controls.getModelCatalog,
    getSAArticleReviewRuntime: controls.getSAArticleReviewRuntime,
    discoverModels: controls.discoverModels,
    saveFixedTaskRuntime: controls.saveFixedTaskRuntime,
    saveModelRoutes: controls.saveModelRoutes,
    testTaskModelAccess: controls.testTaskModelAccess,
  };
});

import { createSettingsReadCache } from "./settings/settingsReadCache";
import { SettingsView, type SettingsViewProps } from "./Settings";
import { ApiError } from "./api";
import { withTestUiLocale } from "./test/testUiLocale";
import { modelReasonLabel } from "./modelRoutingUx";

const backendSnapshot = JSON.parse(readFileSync(
  process.env.ARKSCOPE_SETTINGS_CATALOG_FIXTURE
    ?? resolve(import.meta.dirname, "test/fixtures/settingsBackendCatalog.json"),
  "utf8",
)) as { fresh: ModelCatalog; configuredReviewRoute: TaskRoute; runtime: RuntimeConfig };
const backendCatalog = {
  ...backendSnapshot,
  configured: {
    ...backendSnapshot.fresh,
    routes: {
      ...backendSnapshot.fresh.routes,
      [backendSnapshot.configuredReviewRoute.task]: backendSnapshot.configuredReviewRoute,
    },
  },
};

let root: ReturnType<typeof createRoot> | null = null;
let host: HTMLDivElement | null = null;
let idleCallbacks: IdleRequestCallback[] = [];

function catalogWithResearchModel(model: string): ModelCatalog {
  return {
    ...catalog,
    current_model_ids: [...(catalog.current_model_ids ?? []), model],
    models: [...catalog.models, { ...catalog.models[0], id: model, provider: "openai", effort_options: TASK_EFFORT_IDS }],
    effective: { ...catalog.effective!, tasks: { ...catalog.effective!.tasks, ai_research: {
      ...catalog.effective!.tasks.ai_research!,
      providers: { ...catalog.effective!.tasks.ai_research!.providers, openai: providerBlock("openai", model) },
    } } },
    routes: {
      ...catalog.routes,
      ai_research: { ...catalog.routes.ai_research, model },
    },
  };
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

function TestSettingsView(props: SettingsViewProps) {
  return withTestUiLocale(React.createElement(SettingsView, props));
}

beforeEach(async () => {
  vi.stubGlobal("fetch", vi.fn().mockRejectedValue(
    new Error("Unmocked fetch is forbidden in SettingsModelRouting.test.ts"),
  ));
  await i18n.changeLanguage("zh-Hant");
  controls.catalogPending = null;
  controls.catalogError = null;
  controls.catalogOverride = null;
  controls.getModelCatalog.mockReset();
  controls.getModelCatalog.mockImplementation(async () => {
      if (controls.catalogPending) return controls.catalogPending;
      if (controls.catalogError) throw controls.catalogError;
      return controls.catalogOverride ?? catalog;
  });
  controls.discoverModels.mockReset();
  controls.testTaskModelAccess.mockReset();
  controls.testTaskModelAccess.mockResolvedValue({
    task: "ai_research", provider: "openai", model: "gpt-6-luna", effort: "high",
    auth_mode: "api_key", credential_id: "local:7", status: "ok", error_code: null,
    latency_ms: 1, tested_at: "2026-08-27T00:00:00Z", fallback_effort: null, warning: null,
  });
  controls.saveFixedTaskRuntime.mockReset();
  controls.saveFixedTaskRuntime.mockResolvedValue({ fixed_task_runtime: {} });
  controls.getSAArticleReviewRuntime.mockReset().mockResolvedValue({capability:null});
  controls.saveModelRoutes.mockReset();
  controls.saveModelRoutes.mockResolvedValue(undefined);
  window.localStorage.clear();
  Object.defineProperty(HTMLElement.prototype, "scrollIntoView", {
    configurable: true,
    value: vi.fn(),
  });
  Object.defineProperty(window, "requestAnimationFrame", {
    configurable: true,
    value: (callback: FrameRequestCallback) => {
      callback(0);
      return 1;
    },
  });
  Object.defineProperty(window, "cancelAnimationFrame", {
    configurable: true,
    value: vi.fn(),
  });
  idleCallbacks = [];
  Object.defineProperty(window, "requestIdleCallback", {
    configurable: true,
    value: vi.fn((callback: IdleRequestCallback) => {
      idleCallbacks.push(callback);
      return idleCallbacks.length;
    }),
  });
  Object.defineProperty(window, "cancelIdleCallback", {
    configurable: true,
    value: vi.fn(),
  });
});

afterEach(() => {
  if (root) act(() => root!.unmount());
  root = null;
  host?.remove();
  host = null;
  vi.unstubAllGlobals();
});

async function flush() {
  await act(async () => { await Promise.resolve(); });
}

function tabWithText(text: string): HTMLButtonElement {
  const tab = Array.from(host!.querySelectorAll<HTMLButtonElement>('[role="tab"]'))
    .find((candidate) => candidate.textContent?.trim() === text);
  if (!tab) throw new Error(`missing tab: ${text}`);
  return tab;
}

async function click(element: HTMLElement) {
  await act(async () => element.click());
  await flush();
}

it("denies unmocked fetch without relying on the outer runner", async () => {
  // Fail before invoking fetch when the file-local guard is missing.
  expect(vi.isMockFunction(globalThis.fetch)).toBe(true);
  await expect(globalThis.fetch("/unmocked-settings-request")).rejects.toThrow(
    "Unmocked fetch is forbidden in SettingsModelRouting.test.ts",
  );
});

describe("Settings real backend catalog presentation", () => {
  const existingTasks = ["card_synthesis", "card_translation", "ai_research", "lifecycle_investigation"];
  const visibleTasks = ["sa_review_summary", "sa_article_classification", ...existingTasks];

  async function renderBackendCatalog(state: "fresh" | "configured", value = backendCatalog[state]) {
    controls.catalogOverride = structuredClone(value);
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root!.render(React.createElement(TestSettingsView, {
      runtime: backendCatalog.runtime, developerMode: false, onRuntimeChanged: vi.fn(async () => undefined),
    })));
    await flush();
  }

  it.each(["fresh", "configured"] as const)("shows review in the %s catalog without mutating backend data or starting validation", async (state) => {
    const before = JSON.stringify(backendCatalog[state]);
    expect(backendCatalog[state].tasks.map((task) => task.id)).toEqual(visibleTasks);
    await renderBackendCatalog(state);
    const rows = Array.from(host!.querySelectorAll('[data-testid^="route-"]'));
    expect(rows.map((row) => row.getAttribute("data-testid"))).toEqual(visibleTasks.map((task) => `route-${task}`));
    for (const row of rows) {
      expect(row.querySelector("h2")!.textContent!.trim()).not.toBe("");
      expect(row.querySelector(".settings-panel-head p")!.textContent!.trim()).not.toBe("");
    }
    expect(host!.querySelector('[name="sa_article_classification_model_timeout_s"]')).not.toBeNull();
    expect(host!.querySelector('[name="card_synthesis_model_timeout_s"]')).not.toBeNull();
    expect(host!.querySelector('[name="card_translation_model_timeout_s"]')).not.toBeNull();
    expect(JSON.stringify(controls.catalogOverride)).toBe(before);
    expect(JSON.stringify(backendCatalog[state])).toBe(before);
    expect(controls.saveModelRoutes).not.toHaveBeenCalled();
    expect(controls.testTaskModelAccess).not.toHaveBeenCalled();
  });

  it.each(["fresh", "configured"] as const)("does not write untouched %s settings when no route was selected", async (state) => {
    await renderBackendCatalog(state);
    const routeSave = Array.from(host!.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "儲存")!;
    expect(routeSave.disabled).toBe(true);
    await click(routeSave);
    expect(controls.saveModelRoutes).not.toHaveBeenCalled();
  });

  it("does not let an unchanged saved review's legacy effort block unrelated settings", async () => {
    const value = structuredClone(backendCatalog.configured);
    value.routes[backendSnapshot.configuredReviewRoute.task]!.effort = "default";
    await renderBackendCatalog("configured", value);
    const routeSave = Array.from(host!.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "儲存")!;
    expect(routeSave.disabled).toBe(true);
    await click(routeSave);
    expect(controls.saveModelRoutes).not.toHaveBeenCalled();
  });

  it.each([
    ["zh-Hant", "SA 文章審查", "文章全文、圖片與關聯判斷。", "儲存後，到「審查文章關聯」查看此模型與登入方式的能力檢查。", "SA 文章審查 - 模型執行上限（秒）"],
    ["en", "SA Article Review", "Full article text, images, and relationship decisions.", "After saving, open Review article links to check this model and sign-in method.", "SA Article Review - model runtime limit (seconds)"],
  ])("renders review labels and unknown admission in %s without a live test", async (locale, title, description, admission, timeoutLabel) => {
    await i18n.changeLanguage(locale);
    await renderBackendCatalog("fresh");
    const review = host!.querySelector('[data-testid="route-sa_article_classification"]')!;
    expect(review).not.toBeNull();
    expect(review.querySelector("h2")!.textContent).toBe(title);
    expect(review.querySelector(".settings-panel-head p")!.textContent).toBe(description);
    expect(review.textContent).not.toContain(admission);
    expect(controls.getSAArticleReviewRuntime).not.toHaveBeenCalled();
    const liveTest = review.querySelector<HTMLButtonElement>(".settings-actions button")!;
    expect(liveTest.disabled).toBe(true);
    await click(liveTest);
    expect(controls.testTaskModelAccess).not.toHaveBeenCalled();
    const timeout = host!.querySelector<HTMLInputElement>('[name="sa_article_classification_model_timeout_s"]')!;
    expect(timeout.closest("label")!.querySelector("span")!.textContent).toBe(timeoutLabel);
    expect(timeout.value).toBe("1800");
  });

  it.each([["passed","能力檢查已通過"],["not_checked","選用的能力檢查"],["unavailable","目前無法取得能力檢查狀態"]])("shows only the saved route's actual %s status", async (status, label) => {
    const route = backendSnapshot.configuredReviewRoute;
    controls.getSAArticleReviewRuntime.mockResolvedValue({capability:{status,model:route.model,effort:route.effort,adapter:"anthropic_api"}});
    await renderBackendCatalog("configured");
    const panel = host!.querySelector('[data-testid="route-sa_article_classification"]')!;
    expect(panel.textContent).toContain(label);
    expect(controls.testTaskModelAccess).not.toHaveBeenCalled();
    const effort = panel.querySelector<HTMLSelectElement>('[aria-labelledby$="-effort-label"]')!;
    await act(async () => { effort.value="low"; effort.dispatchEvent(new Event("change",{bubbles:true})); });
    expect(panel.textContent).not.toContain(label);
  });

  it("saves only the explicitly edited review route without running admission", async () => {
    await renderBackendCatalog("configured");
    const review = host!.querySelector('[data-testid="route-sa_article_classification"]')!;
    expect(review).not.toBeNull();
    const effort = review.querySelector<HTMLSelectElement>('[aria-labelledby$="-effort-label"]')!;
    await act(async () => {
      effort.value = "low";
      effort.dispatchEvent(new Event("change", { bubbles: true }));
    });
    const routeSave = Array.from(host!.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "儲存")!;
    expect(routeSave.disabled).toBe(false);
    await click(routeSave);
    expect(controls.saveModelRoutes).toHaveBeenCalledWith({
      sa_article_classification: { provider: "anthropic", model: "claude-opus-5-5", effort: "low" },
    });
    expect(controls.testTaskModelAccess).not.toHaveBeenCalled();
  });

  it.each([
    ["anthropic", "claude_code_oauth", "claude-fable-5-2"],
    ["openai", "chatgpt_oauth", "gpt-6-luna"],
  ] as const)("configures an unadmitted %s subscription model from the list without inference", async (provider, authMode, model) => {
    const value = structuredClone(backendCatalog.fresh);
    const task = "sa_article_classification";
    value.routes[task] = { ...value.routes[task]!, provider, model: "", effort: "" };
    value.effective!.providers![provider]!.auth_mode = authMode;
    const block = value.effective!.tasks[task]!.providers![provider]!;
    expect(value.current_model_ids).toContain(model);
    expect(block.models.some((entry) => entry.id === model)).toBe(true);
    block.cache_state = "sdk_candidate";
    block.models = block.models.map((entry) => ({ ...entry, status: "sdk_candidate", visible_to_credential: null }));
    const before = JSON.stringify(value);
    await renderBackendCatalog("fresh", value);
    const review = host!.querySelector('[data-testid="route-sa_article_classification"]')!;
    const select = review.querySelector<HTMLSelectElement>('[aria-labelledby$="-model-label"]')!;
    expect(select.disabled).toBe(false);
    expect(select.querySelector<HTMLOptionElement>(`option[value="${model}"]`)!.disabled).toBe(false);
    await act(async () => {
      select.value = model;
      select.dispatchEvent(new Event("change", { bubbles: true }));
    });
    const effort = review.querySelector<HTMLSelectElement>('[aria-labelledby$="-effort-label"]')!;
    await act(async () => {
      effort.value = "high";
      effort.dispatchEvent(new Event("change", { bubbles: true }));
    });
    const test = review.querySelector<HTMLButtonElement>(".settings-actions button")!;
    expect(test.disabled).toBe(true);
    await click(test);
    const save = Array.from(host!.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "儲存")!;
    expect(save.disabled).toBe(false);
    await click(save);
    expect(controls.saveModelRoutes).toHaveBeenCalledWith({ [task]: { provider, model, effort: "high" } });
    expect(controls.testTaskModelAccess).not.toHaveBeenCalled();
    expect(controls.discoverModels).not.toHaveBeenCalled();
    expect(JSON.stringify(value)).toBe(before);
  });

  it("does not enable review configuration without an active credential", async () => {
    const value = structuredClone(backendCatalog.fresh);
    value.effective!.providers!.anthropic = null;
    const block = value.effective!.tasks.sa_article_classification!.providers!.anthropic!;
    block.reason_code = "missing_active_credential";
    await renderBackendCatalog("fresh", value);
    const review = host!.querySelector('[data-testid="route-sa_article_classification"]')!;
    expect(review.querySelector<HTMLSelectElement>('[aria-labelledby$="-model-label"]')!.disabled).toBe(true);
    expect(review.querySelector<HTMLButtonElement>(".settings-actions button")!.disabled).toBe(true);
    expect(controls.saveModelRoutes).not.toHaveBeenCalled();
    expect(controls.testTaskModelAccess).not.toHaveBeenCalled();
  });

  it("keeps a model's separate auth rejection disabled while configuring review", async () => {
    const value = structuredClone(backendCatalog.fresh);
    const block = value.effective!.tasks.sa_article_classification!.providers!.anthropic!;
    const model = block.models.find((entry) => entry.id === "claude-opus-5-5")!;
    model.reason_code = "model_auth_unverified";
    await renderBackendCatalog("fresh", value);
    const review = host!.querySelector('[data-testid="route-sa_article_classification"]')!;
    const select = review.querySelector<HTMLSelectElement>('[aria-labelledby$="-model-label"]')!;
    expect(select.disabled).toBe(false);
    expect(select.querySelector<HTMLOptionElement>(`option[value="${model.id}"]`)!.disabled).toBe(true);
    expect(controls.testTaskModelAccess).not.toHaveBeenCalled();
  });

  it("keeps an explicitly invalid review edit blocked", async () => {
    await renderBackendCatalog("configured");
    const review = host!.querySelector('[data-testid="route-sa_article_classification"]')!;
    expect(review).not.toBeNull();
    const effort = review.querySelector<HTMLSelectElement>('[aria-labelledby$="-effort-label"]')!;
    await act(async () => {
      effort.value = "";
      effort.dispatchEvent(new Event("change", { bubbles: true }));
    });
    const routeSave = Array.from(host!.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "儲存")!;
    expect(routeSave.disabled).toBe(true);
    await click(routeSave);
    expect(controls.saveModelRoutes).not.toHaveBeenCalled();
  });

  it.each([
    ["zh-Hant", "儲存後，到「審查文章關聯」查看此模型與登入方式的能力檢查。"],
    ["en", "After saving, open Review article links to check this model and sign-in method."],
  ])("localizes review admission status in %s", (locale, expected) => {
    expect(modelReasonLabel("review_admission_required", i18n.getFixedT(locale, "common"))).toBe(expected);
  });
});

describe("Settings model route save gate", () => {
  async function investigationDraft(onRuntimeChanged = vi.fn(async () => undefined)) {
    const value = structuredClone(catalogWithOAuthTranslation());
    value.routes.card_translation = { ...taskRoute("card_translation", "openai", "gpt-6-astra"), effort: "xhigh" };
    value.tasks.push({ id: "lifecycle_investigation", label: "Lifecycle Investigation", description: "", default_provider: "anthropic", recommended_model: "claude-sonnet-5-5" });
    value.routes.lifecycle_investigation = { ...taskRoute("lifecycle_investigation", "anthropic", "claude-sonnet-5-5"), effort: "high", source: "default" };
    value.effective!.providers!.anthropic = { credential_id: "local:8", auth_mode: "claude_code_oauth", label: "Claude subscription" };
    value.effective!.tasks.lifecycle_investigation = structuredClone(value.effective!.tasks.card_translation!);
    controls.catalogOverride = value;
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => root!.render(React.createElement(TestSettingsView, {
      runtime: null, developerMode: false, onRuntimeChanged,
    })));
    await flush();
    const effort = host.querySelector<HTMLSelectElement>(
      '[aria-labelledby="model-route-lifecycle_investigation-task-label model-route-lifecycle_investigation-effort-label"]',
    )!;
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")!.set!.call(effort, "xhigh");
      effort.dispatchEvent(new Event("change", { bubbles: true }));
    });
    const save = Array.from(host.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "儲存")!;
    expect(save.disabled).toBe(false);
    return { value, effort, save };
  }

  function acknowledgeInvestigation(value: ModelCatalog) {
    const row = { ...value.routes.lifecycle_investigation!, effort: "xhigh", source: "db" as const };
    value.routes.lifecycle_investigation = row;
    return { routes: { lifecycle_investigation: row } };
  }

  it("saves only the edited investigation route and preserves its xhigh receipt when catalog refresh fails", async () => {
    const { value, effort, save } = await investigationDraft();
    controls.saveModelRoutes.mockImplementationOnce(async () => {
      const receipt = acknowledgeInvestigation(value);
      controls.catalogError = new Error("synthetic catalog read failure");
      return receipt;
    });
    await click(save);
    expect(controls.saveModelRoutes).toHaveBeenCalledExactlyOnceWith({ lifecycle_investigation: {
      provider: "anthropic", model: "claude-sonnet-5-5", effort: "xhigh",
    } });
    expect(host!.textContent).toContain("已儲存，但狀態更新失敗");
    expect(host!.textContent).not.toContain("無法儲存任務路由");
    expect(effort.value).toBe("xhigh");
    expect(host!.querySelector('[data-testid="route-lifecycle_investigation"]')!.textContent).toContain("DB");
    controls.catalogError = null;
    await click(Array.from(host!.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "重新讀取儲存狀態")!);
    expect(controls.saveModelRoutes).toHaveBeenCalledOnce();
    expect(host!.textContent).not.toContain("狀態更新失敗");
    expect(effort.value).toBe("xhigh");
  });

  it("confirms a lost write response through readback without a second PUT", async () => {
    const { value, effort, save } = await investigationDraft();
    controls.saveModelRoutes.mockImplementationOnce(async () => {
      acknowledgeInvestigation(value);
      throw new TypeError("synthetic lost response");
    });
    await click(save);
    expect(host!.textContent).toContain("模型路由已儲存");
    expect(effort.value).toBe("xhigh");
    expect(controls.saveModelRoutes).toHaveBeenCalledOnce();
  });

  it("does not report a confirmed write as failed when the runtime refresh rejects", async () => {
    const onRuntimeChanged = vi.fn(async () => undefined).mockRejectedValueOnce(new Error("synthetic runtime read failure"));
    const { value, effort, save } = await investigationDraft(onRuntimeChanged);
    controls.saveModelRoutes.mockImplementationOnce(async () => acknowledgeInvestigation(value));
    await click(save);
    expect(host!.textContent).toContain("已儲存，但狀態更新失敗");
    expect(effort.value).toBe("xhigh");
    await click(Array.from(host!.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "重新讀取儲存狀態")!);
    expect(host!.textContent).toContain("模型路由已儲存");
    expect(controls.saveModelRoutes).toHaveBeenCalledOnce();
    expect(onRuntimeChanged).toHaveBeenCalledTimes(2);
  });

  it.each(["high", "medium"])("preserves a new %s draft edited while the previous xhigh write is pending", async (nextEffort) => {
    const { value, effort, save } = await investigationDraft();
    let resolveWrite!: (result: ReturnType<typeof acknowledgeInvestigation>) => void;
    controls.saveModelRoutes.mockImplementationOnce(() => new Promise((resolve) => { resolveWrite = resolve; }));
    await click(save);
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")!.set!.call(effort, nextEffort);
      effort.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await act(async () => { resolveWrite(acknowledgeInvestigation(value)); });
    await flush();
    expect(effort.value).toBe(nextEffort);
    expect(controls.saveModelRoutes).toHaveBeenCalledOnce();
    await click(save);
    expect(controls.saveModelRoutes.mock.calls[1][0]).toEqual({ lifecycle_investigation: {
      provider: "anthropic", model: "claude-sonnet-5-5", effort: nextEffort,
    } });
  });

  it("keeps an unanswered write unknown and the draft intact when readback cannot confirm it", async () => {
    const { effort, save } = await investigationDraft();
    controls.saveModelRoutes.mockRejectedValueOnce(new TypeError("synthetic lost response"));
    await click(save);
    expect(host!.textContent).toContain("尚無法確認是否已儲存");
    expect(host!.textContent).not.toContain("模型路由已儲存");
    expect(effort.value).toBe("xhigh");
    expect(controls.saveModelRoutes).toHaveBeenCalledOnce();
  });

  it.each([
    ["model_entitlement_unverified", "尚未確認"],
    ["subscription_plan_required", "需要 ChatGPT Pro 方案"],
    ["subscription_plan_unverified", "尚未確認 ChatGPT 方案"],
    ["unreviewed_SECRET_code", "無法儲存任務路由"],
  ])("shows the reviewed %s rejection without leaking raw diagnostics or losing the draft", async (code, label) => {
    const { effort, save } = await investigationDraft();
    controls.saveModelRoutes.mockRejectedValueOnce(new ApiError(
      "SECRET synthetic rejection", "/config/model-routes", 400, code, "SECRET",
    ));
    const reads = controls.getModelCatalog.mock.calls.length;
    await click(save);
    expect(host!.textContent).toContain(label);
    expect(host!.textContent).not.toContain("SECRET");
    expect(effort.value).toBe("xhigh");
    expect(controls.getModelCatalog).toHaveBeenCalledTimes(reads);
    expect(controls.saveModelRoutes).toHaveBeenCalledOnce();
  });

  it("adopts newer untouched translation settings without sending them in the next investigation save", async () => {
    const { value, effort, save } = await investigationDraft();
    controls.saveModelRoutes.mockImplementationOnce(async () => {
      const receipt = acknowledgeInvestigation(value);
      value.routes.card_translation = { ...value.routes.card_translation, effort: "low" };
      return receipt;
    });
    await click(save);
    const translationEffort = host!.querySelector<HTMLSelectElement>(
      '[aria-labelledby="model-route-card_translation-task-label model-route-card_translation-effort-label"]',
    )!;
    expect(translationEffort.value).toBe("low");
    await act(async () => {
      Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")!.set!.call(effort, "medium");
      effort.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await click(save);
    expect(Object.keys(controls.saveModelRoutes.mock.calls[1][0])).toEqual(["lifecycle_investigation"]);
  });

  it("shows the current fallback after an acknowledged write was superseded", async () => {
    const { value, effort, save } = await investigationDraft();
    controls.saveModelRoutes.mockImplementationOnce(async () => {
      const receipt = acknowledgeInvestigation(value);
      value.routes.lifecycle_investigation = { ...value.routes.lifecycle_investigation!, effort: "high", source: "default" };
      return receipt;
    });
    await click(save);
    expect(effort.value).toBe("high");
    expect(host!.querySelector('[data-testid="route-lifecycle_investigation"]')!.textContent).toContain("內建預設");
    expect(host!.textContent).toContain("目前生效設定已不同");
    expect(controls.saveModelRoutes).toHaveBeenCalledOnce();
  });

  it("does not mistake malformed receipts or matching fallback values for a DB acknowledgement", async () => {
    const { value, effort, save } = await investigationDraft();
    controls.saveModelRoutes.mockImplementationOnce(async () => {
      value.routes.lifecycle_investigation = { ...value.routes.lifecycle_investigation!, effort: "xhigh", source: "default" };
      return { routes: { lifecycle_investigation: { ...value.routes.lifecycle_investigation, source: "db", warning: false } } };
    });
    await click(save);
    expect(host!.textContent).toContain("尚無法確認是否已儲存");
    expect(effort.value).toBe("xhigh");
    expect(controls.saveModelRoutes).toHaveBeenCalledOnce();
    value.routes.lifecycle_investigation = { ...value.routes.lifecycle_investigation!, effort: "high" };
    await click(Array.from(host!.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "重新讀取儲存狀態")!);
    expect(effort.value).toBe("xhigh");
    expect(host!.textContent).toContain("尚無法確認是否已儲存");
    expect(controls.saveModelRoutes).toHaveBeenCalledOnce();
  });

  it("saves an exact discovered subscription route using its per-task effort facts", async () => {
    controls.catalogOverride = catalogWithOAuthTranslation();
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => {
      root!.render(React.createElement(TestSettingsView, {
        runtime: null,
        developerMode: false,
        onRuntimeChanged: vi.fn(),
      }));
    });
    await flush();

    const translation = host.querySelector('[data-testid="route-card_translation"]')!;
    const openai = Array.from(translation.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "OpenAI")!;
    await click(openai);
    const model = translation.querySelector<HTMLSelectElement>(
      '[aria-labelledby="model-route-card_translation-task-label model-route-card_translation-model-label"]',
    )!;
    const effort = translation.querySelector<HTMLSelectElement>(
      '[aria-labelledby="model-route-card_translation-task-label model-route-card_translation-effort-label"]',
    )!;
    const selectSetter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")?.set;
    await act(async () => {
      selectSetter?.call(model, "gpt-6-astra");
      model.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await act(async () => {
      selectSetter?.call(effort, "xhigh");
      effort.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await flush();

    const save = Array.from(host.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "儲存")!;
    expect(effort.value).toBe("xhigh");
    expect(save.disabled).toBe(false);
    await click(save);
    expect(controls.saveModelRoutes).toHaveBeenCalledWith(expect.objectContaining({
      card_translation: {
        provider: "openai",
        model: "gpt-6-astra",
        effort: "xhigh",
      },
    }));
  });

  it("unsets a retired selection while enabling same-provider recovery", async () => {
    const retired = "gpt-fixture-unlisted-20-2026-08-01";
    controls.catalogOverride = {
      ...catalog,
      routes: {
        ...catalog.routes,
        card_synthesis: {
          ...catalog.routes.card_synthesis,
          provider: "openai",
          model: retired,
          effort: "default",

        },
      },
    };
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => {
      root!.render(React.createElement(TestSettingsView, {
        runtime: null,
        developerMode: false,
        onRuntimeChanged: vi.fn(),
      }));
    });
    await flush();

    const route = host.querySelector('[data-testid="route-card_synthesis"]')!;
    const modelSelect = route.querySelector<HTMLSelectElement>(
      '[aria-labelledby="model-route-card_synthesis-task-label model-route-card_synthesis-model-label"]',
    )!;
    const effortSelect = route.querySelector<HTMLSelectElement>(
      '[aria-labelledby="model-route-card_synthesis-task-label model-route-card_synthesis-effort-label"]',
    )!;
    expect(modelSelect.value).toBe("");
    expect(Array.from(modelSelect.options).map(option => option.value)).not.toContain(retired);
    expect(modelSelect.disabled).toBe(false);

    const selectSetter = Object.getOwnPropertyDescriptor(
      HTMLSelectElement.prototype,
      "value",
    )?.set;
    await act(async () => {
      selectSetter?.call(modelSelect, "gpt-6-luna");
      modelSelect.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await flush();
    expect(modelSelect.value).toBe("gpt-6-luna");
    expect(effortSelect.value).toBe("");

    await act(async () => {
      selectSetter?.call(effortSelect, "high");
      effortSelect.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await flush();
    expect(effortSelect.value).toBe("high");
    const taskTest = Array.from(route.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "實際測試")!;
    expect(taskTest.disabled).toBe(true); // Recovery is still a draft until saved.
    expect(Array.from(modelSelect.options).filter((option) => option.value.includes("gpt-6-astra")))
      .toHaveLength(0);
  });

  it.each(["default", "none"])(
    "keeps model and legacy %s effort unchanged when discovery is viewed",
    async (legacyEffort) => {
      const credential: ProviderCredential = {
        id: "local:7",
        provider: "openai",
        auth_type: "api_key",
        label: "OpenAI API",
        account_label: null,
        expires_at: null,
        source: "profile_state.db",
        available: true,
        masked: "sk-a…AAAA",
        active: true,
        editable: true,
        can_discover_models: true,
        can_test_models: true,
        notes: "",
      };
      controls.catalogOverride = {
        ...catalog,
        routes: {
          ...catalog.routes,
          card_synthesis: { ...catalog.routes.card_synthesis, effort: legacyEffort },
        },
        credentials: { ...catalog.credentials, openai: [credential] },
      };
      controls.discoverModels.mockResolvedValue({
        provider: "openai",
        credential_id: credential.id,
        status: "ok",
        models: [{ id: "gpt-discovered", provider: "openai", label: "gpt-discovered", source: "provider_api" }],
        error: null,
        source_url: null,
      } satisfies ModelDiscoveryResult);

      host = document.createElement("div");
      document.body.append(host);
      root = createRoot(host);
      await act(async () => {
        root!.render(React.createElement(TestSettingsView, {
          runtime: null,
          developerMode: false,
          onRuntimeChanged: vi.fn(),
        }));
      });
      await flush();

      const credentialRow = Array.from(host.querySelectorAll<HTMLElement>(".credential-row"))
        .find((row) => row.textContent?.includes(credential.label))!;
      await click(Array.from(credentialRow.querySelectorAll<HTMLButtonElement>("button"))
        .find((button) => button.textContent?.trim() === "列模型")!);
      expect(document.body.querySelectorAll(".model-discovery-row button")).toHaveLength(0);
      expect(document.body.textContent).toContain("gpt-discovered");

      const route = host.querySelector('[data-testid="route-card_synthesis"]')!;
      const model = route.querySelector<HTMLSelectElement>(
        '[aria-labelledby="model-route-card_synthesis-task-label model-route-card_synthesis-model-label"]',
      )!;
      const effort = route.querySelector<HTMLSelectElement>(
        '[aria-labelledby="model-route-card_synthesis-task-label model-route-card_synthesis-effort-label"]',
      )!;
      const taskTest = Array.from(route.querySelectorAll<HTMLButtonElement>("button"))
        .find((button) => button.textContent?.trim() === "實際測試")!;
      const save = Array.from(host.querySelectorAll<HTMLButtonElement>("button"))
        .find((button) => button.textContent?.trim() === "儲存")!;

      expect(model.value).toBe("gpt-6-luna");
      expect(effort.value).toBe("");
      expect(taskTest.disabled).toBe(true);
      expect(save.disabled).toBe(true);
      expect(controls.saveModelRoutes).not.toHaveBeenCalled();
      expect(controls.testTaskModelAccess).not.toHaveBeenCalled();
    },
  );

  it("renders_retained_catalog_synchronously_and_joins_idle_revalidation", async () => {
    let now = 0;
    const settingsReadCache = createSettingsReadCache({ clock: () => now });
    settingsReadCache.replace("model_catalog", catalogWithResearchModel("gpt-6.2-astra"));
    now = 61_000;
    const pending = deferred<ModelCatalog>();
    controls.catalogPending = pending.promise;

    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => {
      root!.render(React.createElement(TestSettingsView, {
        runtime: null,
        developerMode: false,
        onRuntimeChanged: vi.fn(),
        settingsReadCache,
      }));
    });

    expect(host.textContent).toContain("gpt-6.2-astra");
    expect(controls.getModelCatalog).toHaveBeenCalledOnce();
    expect(idleCallbacks).toHaveLength(1);
    idleCallbacks[0]({ didTimeout: false, timeRemaining: () => 50 });
    await flush();
    expect(controls.getModelCatalog).toHaveBeenCalledOnce();

    pending.resolve(catalogWithResearchModel("gpt-6.2-sol"));
    await flush();
    expect(host.textContent).toContain("gpt-6.2-sol");
    expect(host.textContent).not.toContain("gpt-6.2-astra");
  });

  it("replaces_cached_catalog_after_model_route_mutation", async () => {
    const settingsReadCache = createSettingsReadCache();
    settingsReadCache.replace("model_catalog", catalogWithResearchModel("gpt-6.2-astra"));
    controls.catalogOverride = catalogWithResearchModel("gpt-6.2-sol");

    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => {
      root!.render(React.createElement(TestSettingsView, {
        runtime: null,
        developerMode: false,
        onRuntimeChanged: vi.fn(async () => undefined),
        settingsReadCache,
      }));
    });
    await flush();
    const effort = host.querySelector<HTMLSelectElement>('[data-testid="route-ai_research"] [aria-labelledby$="-effort-label"]')!;
    await act(async () => { effort.value="high"; effort.dispatchEvent(new Event("change",{bubbles:true})); });
    await click(Array.from(host.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "儲存")!);

    expect(controls.saveModelRoutes).toHaveBeenCalledOnce();
    expect(settingsReadCache.inspect<ModelCatalog>("model_catalog")).toMatchObject({
      status: "fresh",
      value: { routes: { ai_research: { model: "gpt-6.2-sol" } } },
    });
  });

  it("discards_pre_mutation_catalog_completion_after_route_save", async () => {
    const settingsReadCache = createSettingsReadCache();
    settingsReadCache.replace("model_catalog", catalogWithResearchModel("gpt-6.2-astra"));
    const oldGeneration = deferred<ModelCatalog>();
    const oldLoad = settingsReadCache.load(
      "model_catalog",
      () => oldGeneration.promise,
      { force: true },
    );
    controls.catalogOverride = catalogWithResearchModel("gpt-6.2-sol");

    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => {
      root!.render(React.createElement(TestSettingsView, {
        runtime: null,
        developerMode: false,
        onRuntimeChanged: vi.fn(async () => undefined),
        settingsReadCache,
      }));
    });
    await flush();
    const effort = host.querySelector<HTMLSelectElement>('[data-testid="route-ai_research"] [aria-labelledby$="-effort-label"]')!;
    await act(async () => { effort.value="high"; effort.dispatchEvent(new Event("change",{bubbles:true})); });
    await click(Array.from(host.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "儲存")!);

    oldGeneration.resolve(catalogWithResearchModel("gpt-6-astra"));
    await expect(oldLoad).resolves.toMatchObject({ status: "discarded" });
    expect(settingsReadCache.inspect<ModelCatalog>("model_catalog")).toMatchObject({
      status: "fresh",
      value: { routes: { ai_research: { model: "gpt-6.2-sol" } } },
    });
  });

  it("allows an unchanged missing route but blocks a new draft onto that provider", async () => {
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => {
      root!.render(React.createElement(TestSettingsView, {
        runtime: null,
        developerMode: false,
        onRuntimeChanged: vi.fn(),
      }));
    });
    await flush();

    const save = Array.from(host.querySelectorAll("button"))
      .find((button) => button.textContent?.trim() === "儲存") as HTMLButtonElement;
    expect(save.disabled).toBe(true);

    const research = host.querySelector('[data-testid="route-ai_research"]')!;
    const anthropic = Array.from(research.querySelectorAll("button"))
      .find((button) => button.textContent?.trim() === "Anthropic") as HTMLButtonElement;
    await act(async () => anthropic.click());
    await flush();

    expect(save.disabled).toBe(true);
    const blocked = host.querySelector("#route-save-blocked")!;
    expect(blocked.textContent).toBe(
      "尚未選擇模型: AI 研究",
    );

    await act(async () => { await i18n.changeLanguage("en"); });

    expect(host.querySelector("#route-save-blocked")).toBe(blocked);
    expect(blocked.textContent).toBe(
      "No model selected: AI Research",
    );
    expect(save.disabled).toBe(true);
  });

  it("keeps legacy effort for diagnosis but requires an explicit task effort before save or test", async () => {
    controls.catalogOverride = {
      ...catalog,
      routes: {
        ...catalog.routes,
        ai_research: { ...catalog.routes.ai_research, effort: "default" },
      },
    };
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => {
      root!.render(React.createElement(TestSettingsView, {
        runtime: null,
        developerMode: false,
        onRuntimeChanged: vi.fn(),
      }));
    });
    await flush();

    const research = host.querySelector('[data-testid="route-ai_research"]')!;
    const effort = research.querySelector<HTMLSelectElement>(
      '[aria-labelledby="model-route-ai_research-task-label model-route-ai_research-effort-label"]',
    )!;
    const save = Array.from(host.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "儲存")!;
    const test = Array.from(research.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "實際測試")!;

    expect(effort.value).toBe("");
    expect(Array.from(effort.options).map((option) => option.value))
      .toEqual(["", "low", "medium", "high", "xhigh", "max"]);
    expect(research.textContent).not.toContain("default");
    expect(save.disabled).toBe(true);
    expect(test.disabled).toBe(true);
    expect(research.textContent).toContain("請選擇明確的 effort");
  });

  it("sends a selected real effort unchanged to task test and route save", async () => {
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => {
      root!.render(React.createElement(TestSettingsView, {
        runtime: null,
        developerMode: false,
        onRuntimeChanged: vi.fn(),
      }));
    });
    await flush();

    const research = host.querySelector('[data-testid="route-ai_research"]')!;
    const effort = research.querySelector<HTMLSelectElement>(
      '[aria-labelledby="model-route-ai_research-task-label model-route-ai_research-effort-label"]',
    )!;
    const setter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")?.set;
    await act(async () => {
      setter?.call(effort, "high");
      effort.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await flush();
    const test = Array.from(research.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "實際測試")!;
    await click(test);
    expect(controls.testTaskModelAccess).toHaveBeenCalledWith(
      "ai_research", "openai", "gpt-6-luna", "high",
    );
    const save = Array.from(host.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "儲存")!;
    await click(save);
    expect(controls.saveModelRoutes).toHaveBeenCalledWith(expect.objectContaining({
      ai_research: { provider: "openai", model: "gpt-6-luna", effort: "high" },
    }));
  });

  it("wires the fixed-task panel to one atomic settings request", async () => {
    controls.saveFixedTaskRuntime.mockClear();
    const runtime = {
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
        model_advanced: "gpt-6-luna",
        reasoning_effort: "default",
        key_set: true,
        credentials: [],
      },
      card_synthesis: routes.card_synthesis,
      card_translation: routes.card_translation,
      ai_research: routes.ai_research,
      research_runtime: {
        max_tool_calls: 60,
        session_timeout_s: 900,
        per_tool_timeout_s: 45,
        source: "default",
        db_saved: false,
        warning: null,
      },
      fixed_task_runtime: {
        card_synthesis: {
          task: "card_synthesis",
          model_timeout_s: 900,
          source: "db",
          db_saved: true,
          warning: null,
        },
        card_translation: {
          task: "card_translation",
          model_timeout_s: 900,
          source: "db",
          db_saved: true,
          warning: null,
        },
      },
      data_keys: {},
    } satisfies RuntimeConfig;
    const onRuntimeChanged = vi.fn(async () => undefined);

    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => {
      root!.render(React.createElement(TestSettingsView, {
        runtime,
        developerMode: false,
        onRuntimeChanged,
      }));
    });
    await flush();

    const synthesis = host.querySelector(
      'input[name="card_synthesis_model_timeout_s"]',
    ) as HTMLInputElement;
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")?.set;
    await act(async () => {
      setter?.call(synthesis, "1200");
      synthesis.dispatchEvent(new Event("input", { bubbles: true }));
    });
    const fixed = host.querySelector('[data-settings-anchor="fixed_task_runtime"]')!;
    const save = Array.from(fixed.querySelectorAll("button"))
      .find((item) => item.textContent?.includes("儲存")) as HTMLButtonElement;
    await act(async () => save.click());
    await flush();

    expect(controls.saveFixedTaskRuntime).toHaveBeenCalledWith({
      tasks: {
        card_synthesis: { model_timeout_s: 1200 },
        card_translation: { model_timeout_s: 900 },
      },
    });
    expect(onRuntimeChanged).toHaveBeenCalledOnce();
    const outcome = host.querySelector(".ok-text")!;
    expect(outcome.textContent).toBe("固定 AI 任務執行限制已儲存到 profile DB。");

    await act(async () => { await i18n.changeLanguage("en"); });

    expect(host.querySelector(".ok-text")).toBe(outcome);
    expect(outcome.textContent).toBe(
      "Fixed AI task runtime limits were saved to the profile DB.",
    );
  });

  it("opens an enabled section from a sequenced shell request", async () => {
    window.localStorage.setItem("arkscope.settings.activeGroup.v1", "personalization");
    window.localStorage.setItem("arkscope.settings.collapsedGroups.v1", '["data_sync"]');
    const dataSources = "data_sources" satisfies EnabledSettingsSection;
    const navigationRequest: SettingsNavigationRequest = {
      sequence: 1,
      target: { kind: "settings_section", section: dataSources },
    };
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => {
      root!.render(React.createElement(TestSettingsView, {
        runtime: null,
        developerMode: false,
        onRuntimeChanged: vi.fn(),
        navigationRequest,
      }));
    });
    await flush();

    expect(document.activeElement).toBe(host.querySelector('[data-settings-anchor="data_sources"]'));
    expect(window.localStorage.getItem("arkscope.settings.activeGroup.v1")).toBe("data_sync");
  });

  it("reapplies the same section only when its request sequence advances", async () => {
    const models = "models" satisfies EnabledSettingsSection;
    const request = (sequence: number): SettingsNavigationRequest => ({
      sequence,
      target: { kind: "settings_section", section: models },
    });
    const render = async (navigationRequest: SettingsNavigationRequest) => {
      await act(async () => {
        root!.render(React.createElement(TestSettingsView, {
          runtime: null,
          developerMode: false,
          onRuntimeChanged: vi.fn(),
          navigationRequest,
        }));
      });
      await flush();
    };

    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await render(request(1));
    const providers = Array.from(host.querySelectorAll("button"))
      .find((button) => button.textContent?.trim() === "Provider 登入與憑證") as HTMLButtonElement;
    await act(async () => providers.click());
    expect(document.activeElement).toBe(host.querySelector('[data-settings-anchor="providers"]'));

    await render(request(1));
    expect(document.activeElement).toBe(host.querySelector('[data-settings-anchor="providers"]'));

    await render(request(2));
    expect(document.activeElement).toBe(host.querySelector('[data-settings-anchor="models"]'));
  });

  it("catalog_loading_does_not_hide_personalization_or_data_groups", async () => {
    controls.catalogPending = new Promise<ModelCatalog>(() => undefined);
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => {
      root!.render(React.createElement(TestSettingsView, {
        runtime: null,
        developerMode: false,
        onRuntimeChanged: vi.fn(),
      }));
    });
    await flush();

    expect(host.querySelector('[data-settings-anchor="providers"]')?.textContent)
      .toContain("正在載入模型目錄…");
    await click(tabWithText("個人化"));
    expect(host.querySelector('[data-settings-anchor="investor_profile"]')).not.toBeNull();
    await click(tabWithText("資料與同步"));
    expect(host.querySelector('[data-settings-anchor="data_sources"]')).not.toBeNull();
  });

  it("catalog_failure_stays_inside_ai_group_and_preserves_other_sections", async () => {
    controls.catalogError = new Error("private catalog transport detail");
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => {
      root!.render(React.createElement(TestSettingsView, {
        runtime: null,
        developerMode: false,
        onRuntimeChanged: vi.fn(),
      }));
    });
    await flush();

    const providers = host.querySelector('[data-settings-anchor="providers"]');
    expect(providers?.textContent).toContain(
      "無法載入 AI 模型設定。請重新整理，或到 System / Health 檢查連線。",
    );
    expect(host.textContent).not.toContain("private catalog transport detail");
    await click(tabWithText("個人化"));
    expect(host.querySelector('[data-settings-anchor="investor_profile"]')).not.toBeNull();
    await click(tabWithText("資料與同步"));
    expect(host.querySelector('[data-settings-anchor="macro_storage"]')).not.toBeNull();
  });

  it("owns save and import export in Models while locale alone occupies PageHeader actions", async () => {
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => {
      root!.render(React.createElement(TestSettingsView, {
        runtime: null,
        developerMode: false,
        onRuntimeChanged: vi.fn(),
      }));
    });
    await flush();

    const models = host.querySelector('[data-settings-anchor="models"]')!;
    const save = Array.from(models.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "儲存")!;
    expect(save).not.toBeNull();
    const transfer = Array.from(models.querySelectorAll("details"))
      .find((details) => details.querySelector("summary")?.textContent === "從設定檔匯入 / 匯出到設定檔");
    expect(transfer?.open).toBe(false);
    expect(Array.from(transfer?.querySelectorAll("button") ?? []).map((button) => button.textContent?.trim()))
      .toEqual(["從設定檔匯入", "匯出到設定檔"]);
    const pageHeaderActions = host.querySelector(".ui-page-header-actions")!;
    expect(pageHeaderActions.children).toHaveLength(1);
    expect(pageHeaderActions.querySelector('[data-testid="locale-selector"]')).not.toBeNull();
    expect(pageHeaderActions.querySelectorAll("button")).toHaveLength(0);

    const research = host.querySelector('[data-testid="route-ai_research"]')!;
    const effort = research.querySelector<HTMLSelectElement>('[aria-labelledby$="-effort-label"]')!;
    const selectEffort = async (value: string) => act(async () => {
      effort.value = value;
      effort.dispatchEvent(new Event("change", { bubbles: true }));
    });
    await selectEffort("");
    await click(save);

    const validationOutcome = host.querySelector("#route-save-blocked")!;
    expect(validationOutcome.textContent).toBe(
      "本次變更尚未儲存：請為 AI 研究選擇明確的 effort。",
    );
    expect(controls.saveModelRoutes).not.toHaveBeenCalled();

    await act(async () => { await i18n.changeLanguage("en"); });
    expect(host.querySelector("#route-save-blocked")).toBe(validationOutcome);
    expect(validationOutcome.textContent).toBe(
      "These changes were not saved. Select an explicit effort for AI Research.",
    );

    await selectEffort("high");
    controls.saveModelRoutes.mockRejectedValueOnce(
      new ApiError("PLANTED ROUTE SAVE TRANSPORT DETAIL", "/config/model-routes", 400, null, null),
    );
    await click(save);

    expect(controls.saveModelRoutes).toHaveBeenCalledOnce();
    expect(host.querySelector(".error-text")?.textContent).toBe("Could not save task routes.");
    expect(host.textContent).not.toContain("PLANTED ROUTE SAVE TRANSPORT DETAIL");
  });

  it("opens_fixed_task_runtime_from_a_sequenced_exact_target", async () => {
    const navigationRequest: SettingsNavigationRequest = {
      sequence: 1,
      target: { kind: "settings_section", section: "fixed_task_runtime" },
    };
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => {
      root!.render(React.createElement(TestSettingsView, {
        runtime: null,
        developerMode: false,
        onRuntimeChanged: vi.fn(),
        navigationRequest,
      }));
    });
    await flush();

    expect(document.activeElement).toBe(host.querySelector('[data-settings-anchor="fixed_task_runtime"]'));
  });

  it("opens_research_runtime_only_when_the_request_sequence_advances", async () => {
    const request = (sequence: number): SettingsNavigationRequest => ({
      sequence,
      target: { kind: "settings_section", section: "research_runtime" },
    });
    const render = async (navigationRequest: SettingsNavigationRequest) => {
      await act(async () => {
        root!.render(React.createElement(TestSettingsView, {
          runtime: null,
          developerMode: false,
          onRuntimeChanged: vi.fn(),
          navigationRequest,
        }));
      });
      await flush();
    };

    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await render(request(1));
    expect(document.activeElement).toBe(host.querySelector('[data-settings-anchor="research_runtime"]'));

    const providers = Array.from(host.querySelectorAll("button"))
      .find((button) => button.textContent?.trim() === "Provider 登入與憑證") as HTMLButtonElement;
    await act(async () => providers.click());
    expect(document.activeElement).toBe(host.querySelector('[data-settings-anchor="providers"]'));

    await render(request(1));
    expect(document.activeElement).toBe(host.querySelector('[data-settings-anchor="providers"]'));
    await render(request(2));
    expect(document.activeElement).toBe(host.querySelector('[data-settings-anchor="research_runtime"]'));
  });

  it("preserves_model_route_drafts_across_workflow_tab_unmounts", async () => {
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => {
      root!.render(React.createElement(TestSettingsView, {
        runtime: null,
        developerMode: false,
        onRuntimeChanged: vi.fn(),
      }));
    });
    await flush();

    const research = host.querySelector('[data-testid="route-ai_research"]')!;
    const anthropic = Array.from(research.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "Anthropic")!;
    await click(anthropic);
    expect(anthropic.getAttribute("aria-pressed")).toBe("true");

    await click(tabWithText("資料與同步"));
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    expect(host.querySelector('[data-testid="route-ai_research"]')).toBeNull();
    await click(tabWithText("AI 與模型"));

    const restored = host.querySelector('[data-testid="route-ai_research"]')!;
    const restoredAnthropic = Array.from(restored.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "Anthropic")!;
    expect(restoredAnthropic.getAttribute("aria-pressed")).toBe("true");
    expect(host.textContent).toContain(
      "尚未選擇模型: AI 研究",
    );
  });

  it("preserves_discovery_state_across_workflow_tab_unmounts", async () => {
    const credential: ProviderCredential = {
      id: "local:7",
      provider: "openai",
      auth_type: "api_key",
      label: "OpenAI API",
      account_label: null,
      expires_at: null,
      source: "profile_state.db",
      available: true,
      masked: "sk-a…AAAA",
      active: true,
      editable: true,
      can_discover_models: true,
      can_test_models: true,
      notes: "",
    };
    controls.catalogOverride = {
      ...catalog,
      credentials: { ...catalog.credentials, openai: [credential] },
    };
    const discovery: ModelDiscoveryResult = {
      provider: "openai",
      credential_id: credential.id,
      status: "ok",
      models: [{ id: "gpt-discovered", provider: "openai", label: "gpt-discovered", source: "provider_api" }],
      error: null,
      source_url: null,
    };
    controls.discoverModels.mockResolvedValue(discovery);

    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => {
      root!.render(React.createElement(TestSettingsView, {
        runtime: null,
        developerMode: false,
        onRuntimeChanged: vi.fn(),
      }));
    });
    await flush();
    const credentialRow = Array.from(host.querySelectorAll<HTMLElement>(".credential-row"))
      .find((row) => row.textContent?.includes(credential.label))!;
    const discover = Array.from(credentialRow.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "列模型")!;
    await click(discover);
    expect(document.querySelector('.ui-drawer[role="dialog"]')?.textContent)
      .toContain("gpt-discovered");

    await click(tabWithText("資料與同步"));
    expect(document.querySelector('[role="dialog"]')).toBeNull();
    await click(tabWithText("AI 與模型"));
    const reopen = Array.from(host.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "查看上次結果")!;
    await click(reopen);
    expect(document.querySelector('.ui-drawer[role="dialog"]')?.textContent)
      .toContain("gpt-discovered");
    expect(controls.discoverModels).toHaveBeenCalledTimes(1);
  });

  it("renders the model-routing owner in English without backend task labels", async () => {
    controls.catalogOverride = {
      ...catalog,
      tasks: catalog.tasks.map((task) => ({
        ...task,
        label: `BACKEND TASK LABEL ${task.id}`,
        description: `BACKEND TASK DESCRIPTION ${task.id}`,
      })),
      effort_options: {
        openai: catalog.effort_options.openai.map((effort) => ({
          ...effort,
          label: "BACKEND EFFORT LABEL",
          description: "BACKEND EFFORT DESCRIPTION",
        })),
        anthropic: catalog.effort_options.anthropic,
      },
    };
    await i18n.changeLanguage("en");
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => {
      root!.render(React.createElement(TestSettingsView, {
        runtime: null,
        developerMode: false,
        onRuntimeChanged: vi.fn(),
      }));
    });
    await flush();

    const models = host.querySelector('[data-settings-anchor="models"]')!;
    expect(models.textContent).toContain("Task Model Routing");
    expect(models.textContent).toContain("AI Card Synthesis");
    expect(models.textContent).toContain("Content Translation");
    expect(models.textContent).toContain("AI Research");
    expect(models.textContent).toContain("Generate source-grounded AI cards.");
    expect(models.textContent).not.toContain("Do not send effort;");
    expect(models.textContent).not.toContain("BACKEND TASK");
    expect(models.textContent).not.toContain("BACKEND EFFORT");
  });

  it("keeps model route drafts and discovery state through locale change", async () => {
    const credential: ProviderCredential = {
      id: "local:7",
      provider: "openai",
      auth_type: "api_key",
      label: "Desk credential alias",
      account_label: null,
      expires_at: null,
      source: "profile_state.db",
      available: true,
      masked: "sk-a…AAAA",
      active: true,
      editable: true,
      can_discover_models: true,
      can_test_models: true,
      notes: "",
    };
    const openAiModels = [
      {
        id: "gpt-6-luna",
        label: "gpt-6-luna",
        status: "visible" as const,
        visible_to_credential: true,
        eligible: true,
        reason_code: null,
        thinking_mode: "none",
        effort_options: TASK_EFFORT_IDS,
      },
      {
        id: "gpt-6.1-sol",
        label: "gpt-6.1-sol",
        status: "advanced" as const,
        visible_to_credential: true,
        eligible: true,
        reason_code: null,
        thinking_mode: "none",
        effort_options: TASK_EFFORT_IDS,
      },
    ];
    const openAiBlock = {
      executable: true,
      reason_code: null,
      cache_state: "ok" as const,
      discovered_at: "2026-07-11T00:00:00Z",
      models: openAiModels,
    };
    controls.catalogOverride = {
      ...catalog,
      credentials: { ...catalog.credentials, openai: [credential] },
      effort_options: {
        ...catalog.effort_options,
        openai: TASK_EFFORT_IDS.map((id) => ({
          id,
          provider: "openai" as const,
          label: `BACKEND ${id}`,
          description: `BACKEND ${id}`,
          applies_to_card_tasks: true,
        })),
      },
      effective: {
        providers: {
          ...catalog.effective!.providers,
          openai: {
            credential_id: credential.id,
            auth_mode: "api_key",
            label: credential.label,
          },
        },
        tasks: Object.fromEntries((Object.keys(routes) as (keyof typeof routes)[]).map((task) => [task, {
          verified: [],
          advanced: [],
          cache_state: "ok",
          discovered_at: null,
          current_provider: routes[task].provider,
          providers: {
            openai: openAiBlock,
            anthropic: providerBlock("anthropic", "claude-sonnet-5-5"),
          },
        }])) as NonNullable<ModelCatalog["effective"]>["tasks"],
      },
    };
    controls.discoverModels.mockResolvedValue({
      provider: "openai",
      credential_id: credential.id,
      status: "ok",
      models: [{
        id: "gpt-discovered",
        provider: "openai",
        label: "gpt-discovered",
        source: "provider_api",
      }],
      error: null,
      source_url: null,
    } satisfies ModelDiscoveryResult);
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => {
      root!.render(React.createElement(TestSettingsView, {
        runtime: null,
        developerMode: false,
        onRuntimeChanged: vi.fn(),
      }));
    });
    await flush();

    const credentialRow = Array.from(host.querySelectorAll<HTMLElement>(".credential-row"))
      .find((row) => row.textContent?.includes(credential.label))!;
    const discover = Array.from(credentialRow.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "列模型")!;
    await click(discover);
    const research = host.querySelector('[data-testid="route-ai_research"]')!;
    const selectedModel = research.querySelector<HTMLSelectElement>('[aria-labelledby$="-model-label"]')!;
    await act(async () => {
      selectedModel.value = "gpt-6.1-sol";
      selectedModel.dispatchEvent(new Event("change", { bubbles: true }));
    });
    const effort = research.querySelector(
      '[aria-labelledby="model-route-ai_research-task-label model-route-ai_research-effort-label"]',
    ) as HTMLSelectElement;
    const selectSetter = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value")?.set;
    await act(async () => {
      selectSetter?.call(effort, "high");
      effort.dispatchEvent(new Event("change", { bubbles: true }));
    });
    const openai = Array.from(research.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "OpenAI")!;
    const save = Array.from(host.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "儲存")!;
    const discoveryDrawer = document.querySelector<HTMLElement>('.ui-drawer[role="dialog"]')!;
    expect(discoveryDrawer.textContent).toContain("gpt-discovered");
    expect(selectedModel.value).toBe("gpt-6.1-sol");
    expect(effort.value).toBe("high");
    expect(save.disabled).toBe(false);

    await act(async () => { await i18n.changeLanguage("en"); });

    const translatedResearch = host.querySelector('[data-testid="route-ai_research"]')!;
    expect(translatedResearch).toBe(research);
    expect(translatedResearch.querySelector('[aria-labelledby$="-model-label"]')).toBe(selectedModel);
    expect(selectedModel.value).toBe("gpt-6.1-sol");
    expect(translatedResearch.querySelector(
      '[aria-labelledby="model-route-ai_research-task-label model-route-ai_research-effort-label"]',
    )).toBe(effort);
    expect(effort.value).toBe("high");
    expect(openai.getAttribute("aria-pressed")).toBe("true");
    expect(save.disabled).toBe(false);
    expect(document.querySelector('.ui-drawer[role="dialog"]')).toBe(discoveryDrawer);
    expect(discoveryDrawer.textContent).toContain("gpt-discovered");
  });

  it("opens model discovery beside the route action and reopens it without another request", async () => {
    controls.catalogOverride = catalogWithOAuthTranslation();
    controls.discoverModels.mockResolvedValue({
      provider: "openai",
      credential_id: "local:7",
      status: "ok",
      models: [{
        id: "gpt-6-astra",
        provider: "openai",
        label: "GPT-6 Astra",
        source: "provider_api",
      }],
      error: null,
      source_url: null,
    } satisfies ModelDiscoveryResult);
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => {
      root!.render(React.createElement(TestSettingsView, {
        runtime: null,
        developerMode: false,
        onRuntimeChanged: vi.fn(),
      }));
    });
    await flush();

    const translation = host.querySelector('[data-testid="route-card_translation"]')!;
    const openai = Array.from(translation.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "OpenAI")!;
    await click(openai);
    const verify = Array.from(translation.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "重新整理模型清單")!;
    verify.focus();
    await click(verify);

    let drawer = document.body.querySelector<HTMLElement>('.ui-drawer[role="dialog"]');
    expect(drawer?.textContent).toContain("模型探索");
    expect(drawer?.textContent).toContain("gpt-6-astra");
    expect(host.querySelector(".provider-card .discovery-box")).toBeNull();
    const close = drawer!.querySelector<HTMLButtonElement>('[aria-label="關閉"]')!;
    await click(close);
    expect(document.body.querySelector('.ui-drawer[role="dialog"]')).toBeNull();
    expect(document.activeElement).toBe(verify);

    const reopen = Array.from(translation.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "查看上次結果")!;
    await click(reopen);
    drawer = document.body.querySelector<HTMLElement>('.ui-drawer[role="dialog"]');
    expect(drawer?.textContent).toContain("gpt-6-astra");
    expect(controls.discoverModels).toHaveBeenCalledTimes(1);
  });

  it("opens the same model discovery drawer from a credential row", async () => {
    controls.catalogOverride = catalogWithOAuthTranslation();
    controls.discoverModels.mockResolvedValue({
      provider: "openai",
      credential_id: "local:7",
      status: "ok",
      models: [{
        id: "gpt-6-astra",
        provider: "openai",
        label: "GPT-6 Astra",
        source: "provider_api",
      }],
      error: null,
      source_url: null,
    } satisfies ModelDiscoveryResult);
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => {
      root!.render(React.createElement(TestSettingsView, {
        runtime: null,
        developerMode: false,
        onRuntimeChanged: vi.fn(),
      }));
    });
    await flush();

    const credentialRow = Array.from(host.querySelectorAll<HTMLElement>(".credential-row"))
      .find((row) => row.textContent?.includes("ChatGPT subscription Pro"))!;
    const discover = Array.from(credentialRow.querySelectorAll<HTMLButtonElement>("button"))
      .find((button) => button.textContent?.trim() === "列模型")!;
    await click(discover);

    const drawer = document.body.querySelector<HTMLElement>('.ui-drawer[role="dialog"]');
    expect(drawer?.textContent).toContain("gpt-6-astra");
    expect(host.querySelector(".provider-card .discovery-box")).toBeNull();
  });

  it("hides raw catalog and mutation diagnostics outside Developer Mode", async () => {
    const plantedWarning = "PLANTED RAW MODEL CATALOG WARNING";
    controls.catalogOverride = {
      ...catalog,
      routes: {
        ...catalog.routes,
        ai_research: { ...catalog.routes.ai_research, warning: plantedWarning },
      },
    };
    controls.saveFixedTaskRuntime.mockRejectedValueOnce(
      new Error("PLANTED RAW MUTATION DIAGNOSTIC"),
    );
    const runtime = {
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
        model_advanced: "gpt-6-luna",
        reasoning_effort: "default",
        key_set: true,
        credentials: [],
      },
      card_synthesis: routes.card_synthesis,
      card_translation: routes.card_translation,
      ai_research: routes.ai_research,
      research_runtime: {
        max_tool_calls: 60,
        session_timeout_s: 900,
        per_tool_timeout_s: 45,
        source: "default",
        db_saved: false,
        warning: "PLANTED RAW RESEARCH RUNTIME WARNING",
      },
      fixed_task_runtime: {
        card_synthesis: {
          task: "card_synthesis",
          model_timeout_s: 900,
          source: "db",
          db_saved: true,
          warning: "PLANTED RAW FIXED RUNTIME WARNING",
        },
        card_translation: {
          task: "card_translation",
          model_timeout_s: 900,
          source: "db",
          db_saved: true,
          warning: null,
        },
      },
      data_keys: {},
    } satisfies RuntimeConfig;
    await i18n.changeLanguage("en");
    const onRuntimeChanged = vi.fn(async () => undefined);
    host = document.createElement("div");
    document.body.append(host);
    root = createRoot(host);
    await act(async () => {
      root!.render(React.createElement(TestSettingsView, {
        runtime,
        developerMode: false,
        onRuntimeChanged,
      }));
    });
    await flush();

    expect(host.textContent).not.toContain(plantedWarning);
    expect(host.textContent).not.toContain("PLANTED RAW RESEARCH RUNTIME WARNING");
    expect(host.textContent).not.toContain("PLANTED RAW FIXED RUNTIME WARNING");
    const fixed = host.querySelector('[data-settings-anchor="fixed_task_runtime"]')!;
    const save = fixed.querySelector<HTMLButtonElement>("button")!;
    expect.soft(save.textContent?.trim()).toBe("Save");
    await click(save);
    expect(host.textContent).toContain("Could not save settings.");
    expect(host.textContent).not.toContain("PLANTED RAW MUTATION DIAGNOSTIC");

    await act(async () => {
      root!.render(React.createElement(TestSettingsView, {
        runtime,
        developerMode: true,
        onRuntimeChanged,
      }));
    });
    expect(host.textContent).toContain("Developer diagnostics");
    expect(host.textContent).toContain("PLANTED RAW MUTATION DIAGNOSTIC");
  });
});
