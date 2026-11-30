import type { Dispatch, SetStateAction } from "react";
import { useEffect, useState } from "react";
import { getSAArticleReviewRuntime, type SAReviewRuntime } from "../api";
import { FlaskConical, ListChecks } from "lucide-react";
import { useTranslation } from "react-i18next";
import type {
  EffectiveProviderModelEntry,
  ModelCatalog,
  ModelOption,
  ModelProvider,
  ModelTask,
  TaskModelTestResult,
} from "../api";
import {
  compatEntries,
  modelProviderReason,
  optionReason,
} from "../modelPicker";
import { ModelPickerOptions } from "../ModelPickerOptions";
import { routeIsOverridable, routeSourceBadge } from "../modelRouteDisplay";
import {
  isTaskTestSnapshotCurrent,
  modelAuthModeLabel,
  modelReasonLabel,
  officialModelPricingUrl,
  providerContexts,
  routesSemanticallyEqual,
  type DraftRouteValue,
  type ModelCommonT,
  type TaskTestSnapshot,
} from "../modelRoutingUx";
import {
  effortOptionsForModel,
  taskRouteBlocker,
  taskRouteModelStatus,
} from "../researchModels";
import { formatSystemTimestamp } from "../timeDisplay";
import { Button } from "../ui/Button";
import { DeveloperDiagnostics } from "./DeveloperDiagnostics";
import {
  settingsEffortLabel,
  settingsTaskLabel,
  settingsThinkingLabel,
  type SettingsT,
} from "./settingsCopy";
import { isSettingsModelTaskVisible } from "./settingsModelTasks";

function taskDescription(task: ModelTask, t: SettingsT): string {
  switch (task) {
    case "card_synthesis":
      return t(($) => $.models.tasks.cardSynthesis.description);
    case "card_translation":
      return t(($) => $.models.tasks.cardTranslation.description);
    case "ai_research":
      return t(($) => $.models.tasks.aiResearch.description);
    case "lifecycle_investigation":
      return t(($) => $.models.tasks.lifecycleInvestigation.description);
    case "sa_article_classification":
      return t(($) => $.models.tasks.saArticleClassification.description);
    case "sa_review_summary":
      return t(($) => $.models.tasks.saReviewSummary.description);
  }
}

function providerLabel(provider: ModelProvider, t: SettingsT): string {
  if (provider === "openai") return t(($) => $.models.providers.openai);
  return t(($) => $.models.providers.anthropic);
}

function modelCatalogStateLabel(
  cacheState: string | undefined,
  t: SettingsT,
  commonT: ModelCommonT,
): string {
  switch (cacheState) {
    case "ok":
      return t(($) => $.models.catalog.visibleListLoaded);
    case "seed_only":
      return t(($) => $.models.catalog.seedOnly);
    case "sdk_candidate":
      return t(($) => $.models.catalog.sdkCandidates);
    case "never_discovered":
      return t(($) => $.models.catalog.neverDiscovered);
    default: {
      const label = modelReasonLabel("discovery_unavailable", commonT);
      return label;
    }
  }
}

export interface DraftRoute extends DraftRouteValue {}

export type TestState = Partial<Record<ModelTask, {
  loading: boolean;
  result: TaskModelTestResult | null;
  snapshot: TaskTestSnapshot | null;
  stale: boolean;
}>>;

export function ModelRoutingSection({
  catalog,
  draft,
  modelsByProvider,
  testState,
  onDraft,
  onTest,
  onReset,
  onDiscover = async () => {},
  discoveryAvailable = {},
  onOpenDiscovery = () => {},
  onInvalidateTest = () => {},
  onOpenProviders = () => {},
  developerMode,
}: {
  catalog: ModelCatalog;
  draft: Partial<Record<ModelTask, DraftRoute>>;
  modelsByProvider: Record<ModelProvider, ModelOption[]>;
  testState: TestState;
  onDraft: Dispatch<SetStateAction<Partial<Record<ModelTask, DraftRoute>>>>;
  onTest: (task: ModelTask) => Promise<void>;
  onReset: (task: ModelTask) => Promise<void>;
  onDiscover?: (provider: ModelProvider, credentialId: string) => Promise<void> | void;
  discoveryAvailable?: Partial<Record<ModelProvider, boolean>>;
  onOpenDiscovery?: (provider: ModelProvider) => void;
  onInvalidateTest?: (task: ModelTask) => void;
  onOpenProviders?: () => void;
  developerMode: boolean;
}) {
  const { t } = useTranslation("settings");
  const { t: commonT } = useTranslation("common");
  const contexts = providerContexts(catalog.effective?.providers, catalog.credentials);
  const compatMode = !catalog.effective?.providers;

  const updateTask = (task: ModelTask, next: DraftRoute) => {
    onInvalidateTest(task);
    onDraft((prev) => ({ ...prev, [task]: next }));
  };

  return (
    <>
      <div className="settings-section-head">
        <div>
          <h2>{t(($) => $.models.section.title)}</h2>
          <p className="muted">{t(($) => $.models.section.description)}</p>
        </div>
      </div>
      <div className="settings-grid">
        {catalog.tasks.filter((task) => isSettingsModelTaskVisible(task.id)).map((task) => {
          const savedDraft = draft[task.id];
          if (!savedDraft) return null;
          const row = taskRouteModelStatus(catalog, savedDraft.provider, savedDraft.model) === "retired"
            ? { ...savedDraft, model: "" }
            : savedDraft;
          const effectiveRoute = catalog.routes[task.id];
          const envLocked = effectiveRoute?.source === "env";
          const context = contexts[row.provider];
          const taskEffective = catalog.effective?.tasks?.[task.id];
          const providerBlock = taskEffective?.providers?.[row.provider];
          const reviewAdmissionPending = task.id === "sa_article_classification"
            && providerBlock?.reason_code === "review_admission_required";
          const executionEntries = providerBlock?.models
            ?? compatEntries(row.provider, row, modelsByProvider);
          // Configure a route before its SA capability check; this view grants no execution.
          const rawEntries = reviewAdmissionPending
            ? executionEntries.map((entry) => entry.reason_code === "review_admission_required"
              ? { ...entry, eligible: true, reason_code: null }
              : entry)
            : executionEntries;
          const currentEntries = rawEntries.filter((entry) => (
            taskRouteModelStatus(catalog, row.provider, entry.id) === "current"
          ));
          const selectedModelStatus = taskRouteModelStatus(catalog, row.provider, row.model);
          const entries = currentEntries;
          const providerReason = context && reviewAdmissionPending
            ? null : modelProviderReason(context, providerBlock);
          const selectedEntry = entries.find((entry) => entry.id === row.model) ?? null;
          const selectedReason = selectedModelStatus === "retired"
            ? "model_retired"
            : selectedEntry ? optionReason(selectedEntry, providerReason) : null;
          const effortOptions = effortOptionsForModel(
            catalog,
            row.provider,
            row.model,
            selectedEntry?.effort_options,
          );
          const selectedEffort = effortOptions.some(
            (item) => item.id === row.effort.trim(),
          ) ? row.effort.trim() : "";
          const routeBlocker = taskRouteBlocker(catalog, savedDraft, task.id);
          const currentTest = testState[task.id];
          const testIsCurrent = !!(
            currentTest?.snapshot
            && isTaskTestSnapshotCurrent(currentTest.snapshot, {
              task: task.id,
              route: row,
              credentialId: context?.credential_id ?? null,
              stale: currentTest.stale,
            })
          );
          const executionUnavailable = !context
            || (!!providerBlock && !providerBlock.executable);
          const modelSelectDisabled = !context
            || (!!providerBlock && !providerBlock.executable && !reviewAdmissionPending);
          const routeIsSaved = effectiveRoute?.source === "db" && routesSemanticallyEqual(row, effectiveRoute);
          const testDisabled = (
            compatMode
            || executionUnavailable
            || (task.id !== "ai_research" && !routeIsSaved)
            || !row.model.trim()
            || !!selectedReason
            || !!routeBlocker
            || !!currentTest?.loading
          );
          const routeBadge = routeSourceBadge(effectiveRoute?.source ?? "default", t);
          const taskLabelId = `model-route-${task.id}-task-label`;
          const providerLabelId = `model-route-${task.id}-provider-label`;
          const modelLabelId = `model-route-${task.id}-model-label`;
          const effortLabelId = `model-route-${task.id}-effort-label`;
          return (
            <div className="settings-panel" key={task.id} data-testid={`route-${task.id}`}>
              <div className="settings-panel-head">
                <div>
                  <h2 id={taskLabelId}>{settingsTaskLabel(task.id, t)}</h2>
                  <p className="muted">{taskDescription(task.id, t)}</p>
                </div>
                <span
                  className={`route-source ${routeBadge.tone}`}
                  aria-label={[
                    t(($) => $.models.route.authority),
                    " ",
                    routeSourceBadge(effectiveRoute?.source ?? "default", t).label,
                  ].join("")}
                >
                  {routeBadge.label}
                </span>
              </div>

              {envLocked ? (
                <p className="warn-text">
                  {t(($) => $.models.route.envOverrideDetail)}
                </p>
              ) : null}
              {developerMode ? (
                <DeveloperDiagnostics diagnostics={[effectiveRoute?.warning]} t={t} />
              ) : null}

              <div className="field">
                <span id={providerLabelId}>{t(($) => $.models.fields.provider)}</span>
                <div
                  className="model-provider-toggle"
                  role="group"
                  aria-labelledby={`${taskLabelId} ${providerLabelId}`}
                >
                  {(["openai", "anthropic"] as ModelProvider[]).map((provider) => (
                    <button
                      key={provider}
                      type="button"
                      className={row.provider === provider ? "active" : ""}
                      aria-pressed={row.provider === provider}
                      onClick={() => {
                        if (provider === row.provider) return;
                        const nextBlock = taskEffective?.providers?.[provider];
                        const nextModels = nextBlock?.models
                          ?? compatEntries(provider, row, modelsByProvider);
                        const keepModel = nextModels.some((entry) => entry.id === row.model);
                        const nextModel = keepModel ? row.model : "";
                        const nextEffort = effortOptionsForModel(catalog, provider, nextModel)
                          .some((item) => item.id === row.effort.trim())
                          ? row.effort.trim()
                          : "";
                        updateTask(task.id, {
                          provider,
                          model: nextModel,
                          effort: nextEffort,
                        });
                      }}
                    >
                      {providerLabel(provider, t)}
                    </button>
                  ))}
                </div>
              </div>

              <div className={`model-credential-summary ${context ? "ok" : "missing"}`}>
                {context ? (
                  <>
                    <strong>{context.label}</strong>
                    <span>{modelAuthModeLabel(context.auth_mode, commonT)}</span>
                    {context.plan_type && (
                      <span>
                        {t(($) => $.models.credentials.plan, {
                          value: context.plan_type === "plus"
                            ? "Plus"
                            : context.plan_type === "pro"
                              ? "Pro"
                              : context.plan_type,
                        })}
                      </span>
                    )}
                    <span>{modelCatalogStateLabel(providerBlock?.cache_state, t, commonT)}</span>
                    {(providerBlock?.cache_state === "ok" || providerBlock?.cache_state === "sdk_candidate") && providerBlock.discovered_at && (
                      <span>
                        {t(($) => $.models.metrics.modelListObservedAt, {
                          timestamp: formatSystemTimestamp(providerBlock.discovered_at),
                        })}
                      </span>
                    )}
                    <div className="model-credential-actions">
                      <button
                        type="button"
                        className="btn-ghost small"
                        onClick={() => void onDiscover(row.provider, context.credential_id)}
                      >
                        {t(($) => $.models.catalog.verifyAgain)}
                      </button>
                      {discoveryAvailable[row.provider] ? (
                        <button
                          type="button"
                          className="btn-ghost small"
                          onClick={() => onOpenDiscovery(row.provider)}
                        >
                          <ListChecks size={14} aria-hidden="true" />
                          {t(($) => $.models.catalog.viewLastResult)}
                        </button>
                      ) : null}
                    </div>
                  </>
                ) : (
                  <>
                    <strong>{modelReasonLabel("missing_active_credential", commonT)}</strong>
                    <button type="button" className="btn-ghost small" onClick={onOpenProviders}>
                      {t(($) => $.models.credentials.openProviders)}
                    </button>
                  </>
                )}
              </div>

              {compatMode ? (
                <p className="warn-text">
                  {t(($) => $.models.compatibility.restartSidecar)}
                </p>
              ) : null}

              {task.id === "sa_article_classification" && routeIsSaved && row.model && row.effort && context ? (
                <SavedReviewStatus key={JSON.stringify([context.credential_id,context.auth_mode,row.model,row.effort])}
                  model={row.model} effort={row.effort} adapter={context.auth_mode === "claude_code_oauth" ? "claude"
                    : context.auth_mode === "chatgpt_oauth" ? "chatgpt"
                    : row.provider === "openai" ? "openai_api" : "anthropic_api"} />
              ) : null}

              <div className="field">
                  <span id={modelLabelId}>{t(($) => $.models.fields.model)}</span>
                  <select
                    aria-labelledby={`${taskLabelId} ${modelLabelId}`}
                    value={entries.some((entry) => entry.id === row.model) ? row.model : ""}
                    disabled={modelSelectDisabled}
                    onChange={(event) => {
                      const model = event.currentTarget.value;
                      if (!model) return;
                      const nextEntry = entries.find((entry) => entry.id === model);
                      const nextEfforts = effortOptionsForModel(
                        catalog, row.provider, model, nextEntry?.effort_options,
                      );
                      const effort = nextEfforts.some((item) => item.id === row.effort.trim())
                        ? row.effort.trim()
                        : "";
                      updateTask(task.id, { ...row, model, effort });
                    }}
                  >
                    <option value="">{t(($) => $.models.catalog.select)}</option>
                    <ModelPickerOptions entries={entries} providerReason={providerReason} t={commonT} />
                  </select>
                  {!selectedReason && selectedEntry?.status === "seed" && providerBlock?.cache_state === "ok" && (
                    <p className="field-help">{t(($) => $.models.compatibility.notInLastModelList)}</p>
                  )}
                  {selectedReason && (
                    <p className="field-help">
                      {t(($) => $.models.compatibility.unavailableReasons, {
                        value: modelReasonLabel(selectedReason, commonT),
                      })}
                    </p>
                  )}
              </div>

              <label className="field">
                <span id={effortLabelId}>{t(($) => $.models.fields.effort)}</span>
                <select
                  aria-labelledby={`${taskLabelId} ${effortLabelId}`}
                  value={selectedEffort}
                  onChange={(event) => updateTask(task.id, {
                    ...row,
                    effort: event.currentTarget.value,
                  })}
                >
                  <option value="">{t(($) => $.models.catalog.selectEffort)}</option>
                  {effortOptions.map((effort) => (
                    <option key={effort.id} value={effort.id}>
                      {settingsEffortLabel(effort.id, t)}
                    </option>
                  ))}
                </select>
              </label>

              {routeBlocker === "effort_required" ? (
                <p className="warn-text">{t(($) => $.models.route.effortRequired)}</p>
              ) : null}
              {routeBlocker === "model_not_in_registry" ? (
                <p className="warn-text"><code>{savedDraft.model}</code>: {modelReasonLabel(routeBlocker, commonT)}</p>
              ) : null}
              {routeBlocker === "model_retired" ? (
                <p className="warn-text">{t(($) => $.models.route.modelRetired)}</p>
              ) : null}
              {routeBlocker === "model_required" ? (
                <p className="muted">{modelReasonLabel("model_required", commonT)}</p>
              ) : null}

              {row.model && row.provider === "anthropic" ? (
              <div className="model-thinking-line">
                <span>{t(($) => $.models.fields.thinking)}</span>
                <strong>
                  {settingsThinkingLabel(selectedEntry?.thinking_mode ?? "none", commonT)}
                </strong>
              </div>
              ) : null}

              <ModelNotes
                models={modelsByProvider[row.provider] ?? []}
                selected={row.model}
                provider={row.provider}
                authMode={context?.auth_mode ?? null}
                t={t}
              />

              <div className="settings-actions">
                <Button
                  tone="ghost"
                  size="compact"
                  className="btn-ghost small"
                  icon={<FlaskConical size={14} />}
                  disabled={testDisabled}
                  onClick={() => void onTest(task.id)}
                >
                  {currentTest?.loading && testIsCurrent
                    ? t(($) => $.models.test.running)
                    : task.id === "lifecycle_investigation"
                      ? t(($) => $.models.test.connectionAndFormat)
                      : t(($) => $.models.test.run)}
                </Button>
                {context?.auth_mode.includes("oauth") ? (
                  <span className="muted tiny">{t(($) => $.models.test.subscriptionQuota)}</span>
                ) : null}
                {routeIsOverridable(effectiveRoute?.source ?? "default") && (
                  <button
                    type="button"
                    className="btn-ghost small"
                    onClick={() => void onReset(task.id)}
                  >
                    {task.id === "ai_research" ? t(($) => $.models.route.resetToFallback) : t(($) => $.models.route.clearSaved)}
                  </button>
                )}
              </div>

              {currentTest && !testIsCurrent ? (
                <p className="muted tiny">{t(($) => $.models.test.stale)}</p>
              ) : null}
              {currentTest?.result && testIsCurrent && (
                <TaskModelTestStatus
                  result={currentTest.result}
                  developerMode={developerMode}
                  t={t}
                  commonT={commonT}
                />
              )}
            </div>
          );
        })}
      </div>
    </>
  );
}
function SavedReviewStatus({ model, effort, adapter }: { model:string; effort:string; adapter:string }) {
  const { t } = useTranslation("explore");
  const [cap, setCap] = useState<SAReviewRuntime["capability"]>();
  useEffect(() => {
    let sequence = 0;
    async function refresh() {
      const id = ++sequence;
      try {
        const result = await getSAArticleReviewRuntime();
        if (id === sequence) setCap(result.capability ?? null);
      } catch {
        if (id === sequence) setCap(null);
      }
    }
    void refresh();
    window.addEventListener("focus", refresh);
    return () => { sequence++; window.removeEventListener("focus", refresh); };
  }, [model, effort, adapter]);
  if (cap === undefined) return null;
  if (cap?.reason_code === "review_combination_not_open") return <p className="muted">{t(($) => $.saReview.combinationNotOpen)}</p>;
  if (cap?.reason_code === "review_subscription_output_limit_unknown") return <p className="muted">{t(($) => $.saReview.subscriptionOutputLimitUnknown)}</p>;
  if (cap?.model !== model || cap.effort !== effort || cap.adapter !== adapter || cap.status === "unavailable")
    return <p className="muted">{t(($) => $.saReview.checkStatusUnavailable)}</p>;
  return <p className={cap.status === "passed" ? "ok-text" : "muted"}>{cap.status === "passed"
    ? t(($) => $.saReview.probePassed) : t(($) => $.saReview.checkInReviewPanel)}</p>;
}

function TaskModelTestStatus({
  result,
  developerMode,
  t,
  commonT,
}: {
  result: TaskModelTestResult;
  developerMode: boolean;
  t: SettingsT;
  commonT: ModelCommonT;
}) {
  const ok = result.status === "ok";
  const action = result.error_code ? modelReasonLabel(result.error_code, commonT) : null;
  return (
    <div className={`test-status ${ok ? "ok" : "bad"}`}>
      <strong>
        {ok
          ? result.task === "lifecycle_investigation"
            ? t(($) => $.models.test.connectionAndFormatSucceeded)
            : t(($) => $.models.test.succeeded)
          : action ?? modelReasonLabel("provider_call_failed", commonT)}
      </strong>
      {result.latency_ms != null ? (
        <span>{t(($) => $.models.metrics.latency, { value: result.latency_ms })}</span>
      ) : null}
      <span>{t(($) => $.models.metrics.testedAt, { timestamp: formatSystemTimestamp(result.tested_at) })}</span>
      {result.fallback_effort && (
        <p className="muted tiny">
          {t(($) => $.models.test.fallbackEffort, {
            value: settingsEffortLabel(result.fallback_effort, t),
          })}
        </p>
      )}
      {developerMode ? <DeveloperDiagnostics diagnostics={[result.warning]} t={t} /> : null}
    </div>
  );
}
function ModelNotes({
  models,
  selected,
  provider,
  authMode,
  t,
}: {
  models: ModelOption[];
  selected: string;
  provider: ModelProvider;
  authMode: Parameters<typeof officialModelPricingUrl>[1];
  t: SettingsT;
}) {
  const model = models.find((m) => m.id === selected);
  if (!model) return null;
  const pricingUrl = officialModelPricingUrl(provider, authMode);
  return (
    <div className="model-note">
      {model.verified_at ? (
        <span>{t(($) => $.models.metrics.verifiedAt, { timestamp: model.verified_at })}</span>
      ) : null}
      {pricingUrl ? (
        <a
          className="model-pricing-link"
          href={pricingUrl}
          target="_blank"
          rel="noreferrer"
        >
          {t(($) => $.models.metrics.officialPricing)}
        </a>
      ) : null}
    </div>
  );
}
