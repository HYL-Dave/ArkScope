import {
  useCallback,
  useContext,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { useTranslation } from "react-i18next";
import { Check, Play, RotateCw } from "lucide-react";

import {
  getSchedule,
  putSchedule,
  runScheduleNow,
  type ProvidersHealthResponse,
  type ScheduleRunResult,
  type ScheduleSourceState,
} from "../api";
import {
  durableScheduleCommonState,
} from "../dataSourcesPresentation";
import {
  dataSourceScheduleLifecycleChanged,
  dataSourceSchedulePollMs,
  type DataSourceScheduleMap,
} from "../dataSourceSchedulePolling";
import {
  ibkrNewsHeadlineCounts,
  schedulerBodyBacklogPresentation,
  schedulerStateLabel,
} from "../marketDataDisplay";
import { SourceRunProgress } from "../SourceRunProgress";
import { formatSystemTimestamp } from "../timeDisplay";
import { Button, IconButton, StatusBadge } from "../ui";
import {
  scheduleSourceCopy,
} from "./settingsBackendCopy";
import type { SettingsT } from "./settingsCopy";
import type { SettingsReadCache } from "./settingsReadCache";
import { DataScheduleControlsContext } from "./dataScheduleContext";
import { IBKRNewsDiagnostics, ibkrNewsStageLabel } from "./IBKRNewsDiagnostics";

type ScheduleResponse = Awaited<ReturnType<typeof getSchedule>>;

export type DataScheduleOutcome =
  | { kind: "error"; error: unknown }
  | { kind: "schedule"; source: string; result: ScheduleRunResult };

export type DataScheduleScope = "macro" | "non_macro";

export function dataScheduleSourceMatchesScope(
  state: Pick<ScheduleSourceState, "write_target">,
  scope: DataScheduleScope,
): boolean {
  const macro = state.write_target === "macro_calendar.db";
  return scope === "macro" ? macro : !macro;
}

export type DataScheduleController = {
  schedule: DataSourceScheduleMap | null;
  jobFacts: ProvidersHealthResponse["jobs"];
  busy: string;
  drafts: Record<string, string>;
  jobTimeoutDrafts: Record<string, string>;
  hasDrafts: boolean;
  anyRunning: boolean;
  lifecycleVersion: number;
  outcome: DataScheduleOutcome | null;
  setIntervalDraft(source: string, value: string): void;
  setJobTimeoutDraft(source: string, value: string): void;
  setEnabled(source: string, enabled: boolean): Promise<void>;
  applyInterval(source: string): Promise<void>;
  applyJobTimeout(source: string): Promise<void>;
  runNow(source: string): Promise<void>;
  reloadSchedule(): Promise<void>;
  pollSchedule(): Promise<void>;
  replaceJobFacts(jobs: ProvidersHealthResponse["jobs"]): void;
};

function retainedSchedule(cache: SettingsReadCache): ScheduleResponse | null {
  const inspected = cache.inspect<ScheduleResponse>("data_schedule");
  return inspected.status === "missing" ? null : inspected.value;
}

function jobTimeoutSeconds(raw: string | undefined): number | null {
  if (raw === undefined || raw.trim() === "") return null;
  const seconds = Number(raw);
  return Number.isInteger(seconds) && seconds >= 1 && seconds <= 86400 ? seconds : null;
}

function terminalStatus(source: ScheduleSourceState): string | null {
  return source.last_result?.status ?? source.durable_state?.last_status ?? null;
}

export function terminalRevision(source: ScheduleSourceState): string {
  return [
    terminalStatus(source) ?? "",
    source.last_attempt_at ?? "",
    source.last_result?.at ?? "",
    source.durable_state?.last_attempt ?? "",
    source.durable_state?.updated_at ?? "",
  ].join("\0");
}

function invalidationCandidates(
  previous: DataSourceScheduleMap | null,
  next: DataSourceScheduleMap,
): Array<{ source: string; writeTarget: string }> {
  if (previous === null) return [];
  const completed: Array<{ source: string; writeTarget: string }> = [];
  for (const [source, before] of Object.entries(previous)) {
    const after = next[source];
    if (!after || after.running) continue;
    const isMacro = after.write_target === "macro_calendar.db";
    // Macro ingestion commits incrementally; a failed attempt can still write data.
    if (isMacro && !["succeeded", "partial", "failed"].includes(terminalStatus(after) ?? "")) continue;
    if (!before.running && terminalRevision(before) === terminalRevision(after)) continue;
    completed.push({ source, writeTarget: after.write_target });
  }
  return completed;
}

export function useDataScheduleControls(
  settingsReadCache: SettingsReadCache,
): DataScheduleController {
  const [initialSchedule] = useState(() => retainedSchedule(settingsReadCache));
  const [schedule, setSchedule] = useState<DataSourceScheduleMap | null>(
    initialSchedule?.sources ?? null,
  );
  const [jobFacts, setJobFacts] = useState<ProvidersHealthResponse["jobs"]>({});
  const [busy, setBusy] = useState("");
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [jobTimeoutDrafts, setJobTimeoutDrafts] = useState<Record<string, string>>({});
  const [outcome, setOutcome] = useState<DataScheduleOutcome | null>(null);
  const [lifecycleVersion, setLifecycleVersion] = useState(0);
  const scheduleRef = useRef<DataSourceScheduleMap | null>(initialSchedule?.sources ?? null);
  const requestSequenceRef = useRef(0);
  const acceptedSequenceRef = useRef(0);
  const pollInFlightRef = useRef<Promise<void> | null>(null);
  const mutationInFlightRef = useRef(false);
  const mountedRef = useRef(false);

  const acceptSchedule = useCallback((next: DataSourceScheduleMap, sequence: number) => {
    if (!mountedRef.current || sequence < acceptedSequenceRef.current) {
      return { accepted: false, lifecycleChanged: false };
    }
    acceptedSequenceRef.current = sequence;
    const previous = scheduleRef.current;
    scheduleRef.current = next;
    setSchedule(next);
    for (const candidate of invalidationCandidates(previous, next)) {
      // SEC owns local status/capacity reads; completion must not invalidate pins.
      if (candidate.source !== "sec_research_filings") {
        settingsReadCache.invalidateDataSource(candidate.source, candidate.writeTarget);
      }
    }
    const lifecycleChanged = dataSourceScheduleLifecycleChanged(previous, next);
    if (lifecycleChanged) setLifecycleVersion((value) => value + 1);
    return { accepted: true, lifecycleChanged };
  }, [settingsReadCache]);

  const loadSchedule = useCallback(async (
    force: boolean,
    reportError: boolean,
  ): Promise<boolean> => {
    const sequence = ++requestSequenceRef.current;
    const result = await settingsReadCache.load("data_schedule", getSchedule, { force });
    if (!mountedRef.current) return false;
    if (result.status === "success") {
      const accepted = acceptSchedule(result.value.sources, sequence);
      if (reportError) setOutcome(null);
      return accepted.lifecycleChanged;
    } else if (result.status === "error" && reportError) {
      setOutcome({ kind: "error", error: result.error });
    }
    return false;
  }, [acceptSchedule, settingsReadCache]);

  const pollSchedule = useCallback((): Promise<void> => {
    if (pollInFlightRef.current) return pollInFlightRef.current;
    const request = (async () => {
      const lifecycleChanged = await loadSchedule(true, false);
      if (lifecycleChanged) await loadSchedule(true, false);
    })().finally(() => {
      if (pollInFlightRef.current === request) pollInFlightRef.current = null;
    });
    pollInFlightRef.current = request;
    return request;
  }, [loadSchedule]);

  useEffect(() => {
    mountedRef.current = true;
    void loadSchedule(false, true);
    return () => {
      mountedRef.current = false;
      requestSequenceRef.current += 1;
    };
  }, [loadSchedule]);

  const pollIntervalMs = dataSourceSchedulePollMs(schedule);
  useEffect(() => {
    const timer = window.setInterval(() => { void pollSchedule(); }, pollIntervalMs);
    const onFocus = () => { void pollSchedule(); };
    window.addEventListener("focus", onFocus);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener("focus", onFocus);
    };
  }, [pollIntervalMs, pollSchedule]);

  const reloadSchedule = useCallback(
    async () => { await loadSchedule(true, true); },
    [loadSchedule],
  );

  const replaceJobFacts = useCallback((jobs: ProvidersHealthResponse["jobs"]) => {
    setJobFacts({ ...jobs });
  }, []);

  const setEnabled = useCallback(async (source: string, enabled: boolean) => {
    if (mutationInFlightRef.current) return;
    mutationInFlightRef.current = true;
    setBusy(source);
    try {
      await putSchedule(source, { enabled });
      settingsReadCache.invalidate("data_schedule");
      settingsReadCache.invalidate("provider_health");
      await loadSchedule(true, true);
    } catch (error) {
      if (mountedRef.current) setOutcome({ kind: "error", error });
    } finally {
      mutationInFlightRef.current = false;
      if (mountedRef.current) setBusy("");
    }
  }, [loadSchedule, settingsReadCache]);

  const applyInterval = useCallback(async (source: string) => {
    const raw = drafts[source];
    const interval = Number(raw);
    if (!raw || !Number.isFinite(interval) || mutationInFlightRef.current) return;
    mutationInFlightRef.current = true;
    setBusy(source);
    try {
      await putSchedule(source, { interval_minutes: Math.round(interval) });
      if (mountedRef.current) setDrafts((values) => ({ ...values, [source]: "" }));
      settingsReadCache.invalidate("data_schedule");
      settingsReadCache.invalidate("provider_health");
      await loadSchedule(true, true);
    } catch (error) {
      if (mountedRef.current) setOutcome({ kind: "error", error });
    } finally {
      mutationInFlightRef.current = false;
      if (mountedRef.current) setBusy("");
    }
  }, [drafts, loadSchedule, settingsReadCache]);

  const applyJobTimeout = useCallback(async (source: string) => {
    if (source !== "ibkr_prices" || mutationInFlightRef.current) return;
    const seconds = jobTimeoutSeconds(jobTimeoutDrafts[source]);
    if (seconds === null) return;
    mutationInFlightRef.current = true;
    setBusy(source);
    try {
      await putSchedule(source, { job_timeout_seconds: seconds });
      if (mountedRef.current) setJobTimeoutDrafts((values) => {
        const next = { ...values };
        delete next[source];
        return next;
      });
      settingsReadCache.invalidate("data_schedule");
      settingsReadCache.invalidate("provider_health");
      await loadSchedule(true, true);
    } catch (error) {
      if (mountedRef.current) setOutcome({ kind: "error", error });
    } finally {
      mutationInFlightRef.current = false;
      if (mountedRef.current) setBusy("");
    }
  }, [jobTimeoutDrafts, loadSchedule, settingsReadCache]);

  const runNow = useCallback(async (source: string) => {
    if (mutationInFlightRef.current) return;
    mutationInFlightRef.current = true;
    setBusy(source);
    try {
      const result = await runScheduleNow(source);
      if (mountedRef.current) {
        setOutcome({ kind: "schedule", source, result });
      }
      settingsReadCache.invalidate("data_schedule");
      pollInFlightRef.current = null;
      await pollSchedule();
    } catch (error) {
      if (mountedRef.current) setOutcome({ kind: "error", error });
    } finally {
      mutationInFlightRef.current = false;
      if (mountedRef.current) setBusy("");
    }
  }, [pollSchedule, settingsReadCache]);

  return {
    schedule,
    jobFacts,
    busy,
    drafts,
    jobTimeoutDrafts,
    hasDrafts: Object.values(drafts).some((value) => value !== "")
      || Object.keys(jobTimeoutDrafts).length > 0,
    anyRunning: schedule !== null && Object.values(schedule).some((source) => source.running),
    lifecycleVersion,
    outcome,
    setIntervalDraft: (source, value) => setDrafts((values) => ({ ...values, [source]: value })),
    setJobTimeoutDraft: (source, value) => {
      if (source === "ibkr_prices") setJobTimeoutDrafts((values) => ({ ...values, [source]: value }));
    },
    setEnabled,
    applyInterval,
    applyJobTimeout,
    runNow,
    reloadSchedule,
    pollSchedule,
    replaceJobFacts,
  };
}

export function DataScheduleControlsProvider({
  settingsReadCache,
  children,
}: {
  settingsReadCache: SettingsReadCache;
  children: ReactNode;
}) {
  const controller = useDataScheduleControls(settingsReadCache);
  return (
    <DataScheduleControlsContext.Provider value={controller}>
      {children}
    </DataScheduleControlsContext.Provider>
  );
}

export function useSharedDataScheduleControls(): DataScheduleController {
  const controller = useContext(DataScheduleControlsContext);
  if (controller === null) {
    throw new Error("Data schedule controls require a provider");
  }
  return controller;
}

function jobOutcome(
  jobs: ProvidersHealthResponse["jobs"] | undefined,
  jobName: string,
  t: SettingsT,
): string {
  const row = jobs?.[jobName] as
    | { status?: string; finished_at?: string; error?: string }
    | undefined;
  if (!row) return "—";
  const timestamp = formatSystemTimestamp(row.finished_at ?? null);
  if (row.status === "succeeded") return `✓ ${timestamp}`;
  if (row.status === "failed") return `✗ ${timestamp}`;
  if (row.status === "running") return t(($) => $.actions.running);
  return row.status ?? "—";
}

function scheduleResultRecord(value: unknown): Record<string, unknown> | null {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? value as Record<string, unknown> : null;
}

function priceStageLabel(stage: unknown, t: SettingsT): string | null {
  switch (stage) {
    case "starting": return t(($) => $.dataSources.schedule.watchdog.stages.starting);
    case "connecting": return t(($) => $.dataSources.schedule.watchdog.stages.connecting);
    case "preparing": return t(($) => $.dataSources.schedule.watchdog.stages.preparing);
    case "qualification": return t(($) => $.dataSources.schedule.watchdog.stages.qualification);
    case "history": return t(($) => $.dataSources.schedule.watchdog.stages.history);
    case "fetching": return t(($) => $.dataSources.schedule.watchdog.stages.fetching);
    case "committing": return t(($) => $.dataSources.schedule.watchdog.stages.committing);
    case "disconnecting": return t(($) => $.dataSources.schedule.watchdog.stages.disconnecting);
    case "complete": return t(($) => $.dataSources.schedule.watchdog.stages.complete);
    default: return null;
  }
}

function safePriceProgress(progress: ScheduleSourceState["progress"]): ScheduleSourceState["progress"] {
  if (!progress || typeof progress.done !== "number" || typeof progress.total !== "number" || !Number.isSafeInteger(progress.done) || !Number.isSafeInteger(progress.total)
    || progress.done < 0 || progress.total <= 0 || progress.done > progress.total) return null;
  const current = typeof progress.current === "string" && /^[A-Z0-9][A-Z0-9 .^/-]{0,19}$/.test(progress.current)
    ? progress.current : "";
  return { done: progress.done, total: progress.total, current };
}

function safeBlockerIdentifier(value: unknown): string | null {
  return typeof value === "string" && /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,99}$/.test(value) ? value : null;
}

function blockerTimestamp(value: unknown): string | null {
  return typeof value === "string" && value.length <= 64 && Number.isFinite(Date.parse(value))
    ? formatSystemTimestamp(value) : null;
}

function ibkrAdmissionAudit(source: string, job: ProvidersHealthResponse["jobs"][string] | undefined) {
  const result = scheduleResultRecord(job?.result);
  if (!["ibkr_prices", "ibkr_news"].includes(source)
    || job?.status !== "deferred" || result?.source !== source || result.status !== "skipped") return null;
  const busy = job.message === "ibkr_gateway_busy" && result.reason_code === "ibkr_gateway_busy";
  const allOff = source === "ibkr_news" && job.message === "ibkr_news_no_providers_selected"
    && result.reason_code === "ibkr_news_no_providers_selected";
  if (!busy && !allOff) return null;
  return {
    source, status: "skipped" as const, reason_code: busy ? "ibkr_gateway_busy" : "ibkr_news_no_providers_selected",
    blocked_by: busy ? scheduleResultRecord(result.blocked_by) : null,
  };
}

function scheduleEvidenceTime(value: unknown): number | null {
  if (typeof value !== "string" || value.length > 64
    || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$/.test(value)) return null;
  const time = Date.parse(value);
  return Number.isFinite(time) ? time : null;
}

function busyAuditIsCurrent(state: ScheduleSourceState, job: ProvidersHealthResponse["jobs"][string] | undefined): boolean {
  const durable = state.durable_state;
  if (state.running || durable?.last_status === "running") return false;
  const admissionTime = scheduleEvidenceTime(job?.started_at ?? job?.finished_at);
  if (admissionTime === null) return false;
  const historyTimes = [durable?.updated_at, durable?.last_attempt, durable?.last_result?.at]
    .filter((value) => value !== null && value !== undefined);
  // A retained outcome wins ties and any history we cannot safely order.
  return historyTimes.length
    ? historyTimes.every((value) => {
        const time = scheduleEvidenceTime(value);
        return time !== null && admissionTime > time;
      })
    : !durable?.last_status;
}

function finnhubMacroPresentation(
  source: string,
  state: ScheduleSourceState,
  job: unknown,
  t: SettingsT,
): { failures: string[]; summary: string[] } {
  const none = { failures: [], summary: [] };
  const dataset = source === "finnhub_economic_calendar" ? "economic"
    : source === "finnhub_earnings_calendar" ? "earnings"
      : source === "finnhub_ipo_calendar" ? "ipo" : null;
  if (dataset === null || state.write_target !== "macro_calendar.db" || state.running) return none;
  const durable = state.durable_state;
  const jobRow = scheduleResultRecord(job);
  const candidates = [
    { status: durable?.last_status, result: durable?.last_result,
      at: durable?.updated_at ?? durable?.last_attempt },
    { status: state.last_result?.status, result: state.last_result,
      at: state.last_result?.at ?? state.last_attempt_at },
    { status: jobRow?.status, result: jobRow?.result,
      at: jobRow?.finished_at ?? jobRow?.started_at },
  ].filter((candidate) => typeof candidate.status === "string")
    .map((candidate) => ({ ...candidate, time: typeof candidate.at === "string" ? Date.parse(candidate.at) : NaN }));
  // Prefer durable authority unless another outcome is demonstrably newer.
  // Never fill a newer result's missing details from an older failed attempt.
  const latest = candidates.reduce<(typeof candidates)[number] | undefined>(
    (current, candidate) => !current || candidate.time > current.time ? candidate : current,
    undefined,
  );
  if (!latest || !["failed", "partial", "succeeded"].includes(String(latest.status))) return none;
  const unsuccessful = latest.status !== "succeeded";
  // An undated or simultaneous success prevents a current-denial claim.
  if (unsuccessful && candidates.some((candidate) => candidate.status === "succeeded"
    && (!Number.isFinite(candidate.time) || !Number.isFinite(latest.time) || candidate.time >= latest.time))) return none;
  const result = scheduleResultRecord(latest.result);
  const collection = scheduleResultRecord(result?.collect) ?? result;
  const fallback = t(($) => $.dataSources.schedule.macroErrors.generic);
  if (!collection || collection.status !== latest.status) return unsuccessful ? { ...none, failures: [fallback] } : none;
  const requests = (Array.isArray(collection.requests) ? collection.requests : [])
    .map(scheduleResultRecord).filter((receipt): receipt is Record<string, unknown> => receipt?.dataset === dataset);
  const summary: string[] = [];
  if (requests.length) summary.push(t(($) => $.dataSources.schedule.macroErrors.requests, {
    total: requests.length,
    completed: requests.filter((receipt) => ["data", "empty"].includes(String(receipt.response_state))).length,
    empty: requests.filter((receipt) => receipt.response_state === "empty").length,
    issues: requests.filter((receipt) => !["data", "empty"].includes(String(receipt.response_state))).length,
  }));
  const counts = [collection.events_inserted, collection.events_mutated, collection.events_unchanged, collection.events_skipped];
  if (counts.every((value): value is number => typeof value === "number" && Number.isSafeInteger(value) && value >= 0)) {
    summary.push(t(($) => $.dataSources.schedule.macroErrors.stored, {
      inserted: counts[0], mutated: counts[1], unchanged: counts[2], skipped: counts[3],
    }));
  }
  const reason = (receipt: Record<string, unknown>): string => {
    switch (receipt.error_code) {
      case "finnhub_forbidden": return t(($) => $.dataSources.schedule.macroErrors.forbidden);
      case "finnhub_unauthorized": return t(($) => $.dataSources.schedule.macroErrors.unauthorized);
      case "finnhub_rate_limited": return t(($) => $.dataSources.schedule.macroErrors.rateLimited);
      case "finnhub_transport_failed": return t(($) => $.dataSources.schedule.macroErrors.transportFailed);
      case "finnhub_calendar_response_invalid": return t(($) => $.dataSources.schedule.macroErrors.responseInvalid);
      case "finnhub_calendar_rows_rejected": return t(($) => $.dataSources.schedule.macroErrors.rowsRejected);
      default: return fallback;
    }
  };
  const labels = requests.flatMap((receipt): string[] => {
    if (!["failed", "partial", "rejected"].includes(String(receipt.response_state))) return [];
    const label = reason(receipt);
    const symbol = typeof receipt.symbol === "string" && /^[A-Z0-9][A-Z0-9 .^/-]{0,19}$/.test(receipt.symbol) ? receipt.symbol : null;
    return [symbol ? t(($) => $.dataSources.schedule.macroErrors.symbolReason, { symbol, reason: label }) : label];
  });
  return { summary, failures: unsuccessful ? (labels.length ? [...new Set(labels)] : [fallback]) : [] };
}

function ScheduleStatus({
  source,
  sourceLabel,
  state,
  controller,
  externalBusy,
  t,
}: {
  source: string;
  sourceLabel: string;
  state: ScheduleSourceState;
  controller: DataScheduleController;
  externalBusy: boolean;
  t: SettingsT;
}) {
  const job = controller.jobFacts?.[state.job_name];
  const busyAudit = ibkrAdmissionAudit(source, job);
  const result = state.last_result ?? (busyAudit && busyAuditIsCurrent(state, job) ? busyAudit : null)
    ?? state.durable_state?.last_result;
  const skipped = result?.status === "skipped";
  const price = source === "ibkr_prices";
  const news = source === "ibkr_news";
  const running = state.running || ((price || news) && state.durable_state?.last_status === "running");
  const newsCollect = news && result && "collect" in result ? result.collect : undefined;
  const unknownFinalCounts = !running && newsCollect?.counts_complete === false;
  const lowerBound = (key: string) => {
    const value = newsCollect?.committed_counts_lower_bound?.[key];
    return typeof value === "number" && Number.isSafeInteger(value) && value >= 0
      ? value : t(($) => $.ibkrNews.unmeasured);
  };
  const elapsed = news ? state.progress?.elapsed_seconds ?? state.durable_state?.running_for_seconds
    : state.durable_state?.running_for_seconds;
  const elapsedSeconds = running && typeof elapsed === "number" && Number.isFinite(elapsed) && elapsed >= 0
    ? Math.floor(elapsed) : null;
  const stage = running ? (price ? priceStageLabel(state.progress?.stage, t)
    : news ? ibkrNewsStageLabel(state.progress?.stage, t) : null) : null;
  const newsTicker = news && running ? safeBlockerIdentifier(state.progress?.ticker) : null;
  const acknowledged = news && running ? state.progress?.committed_counts?.articles_inserted : undefined;
  const gatewayBusy = skipped && result?.reason_code === "ibkr_gateway_busy";
  const blocker = gatewayBusy ? result.blocked_by : null;
  const owner = safeBlockerIdentifier(blocker?.job_name) ?? safeBlockerIdentifier(blocker?.source)
    ?? t(($) => $.dataSources.schedule.watchdog.unknownOwner);
  const acquiredAt = blockerTimestamp(blocker?.acquired_at);
  const startedAt = blockerTimestamp(blocker?.started_at);
  const historyState = durableScheduleCommonState(state);
  const durableSkipped = state.durable_state?.last_status === "skipped";
  const schedulerState = schedulerStateLabel(state.durable_state ?? null, t);
  const historyLabel = price && historyState === "stale"
    ? t(($) => $.dataSources.schedule.watchdog.suspectedStuck) : schedulerState.label;
  const bodyBacklog = schedulerBodyBacklogPresentation(state.durable_state ?? null, t);
  const macro = finnhubMacroPresentation(source, state, job, t);
  const showJob = !(job?.status === "deferred" && (gatewayBusy || busyAudit)) && (job?.status === "running"
    ? !running && historyState !== "running" && historyState !== "stale"
    : Boolean(job) || (!running && historyState === null));
  const showHistory = historyState !== null
    && !(running && (historyState === "running" || historyState === "empty"));
  return (
    <div className="ds-last-run">
      <SourceRunProgress
        sourceLabel={sourceLabel}
        running={running}
        progress={price ? safePriceProgress(state.progress) : state.progress}
      />
      {elapsedSeconds !== null ? (
        <div className="tiny muted">
          {t(($) => $.dataSources.schedule.watchdog.elapsed, {
            minutes: Math.floor(elapsedSeconds / 60), seconds: elapsedSeconds % 60,
          })}
        </div>
      ) : null}
      {stage ? (
        <div className="tiny muted">{t(($) => $.dataSources.schedule.watchdog.stage, { stage })}</div>
      ) : null}
      {newsTicker ? <div className="tiny muted">{t(($) => $.ibkrNews.ticker)}: {newsTicker}</div> : null}
      {news && running && typeof acknowledged === "number" && Number.isSafeInteger(acknowledged) && acknowledged >= 0 ? (
        <div className="tiny muted">{t(($) => $.ibkrNews.savedLowerBound)}: {acknowledged}</div>
      ) : null}
      <div className="ds-last-run-summary">
        {running && showHistory && historyState !== "stale" ? (
          <span className="ds-last-run-history-label">{t(($) => $.dataSources.headings.lastRun)}</span>
        ) : null}
        {showHistory ? (
          <StatusBadge state={historyState} label={historyLabel} />
        ) : durableSkipped && !skipped ? (
          <span className="muted tiny">{schedulerState.label}</span>
        ) : null}
        {schedulerState.needsContinue ? (
          <Button
            tone="ghost"
            size="compact"
            icon={<RotateCw size={14} />}
            disabled={externalBusy || Boolean(controller.busy) || state.running}
            onClick={() => void controller.runNow(source)}
            title={t(($) => $.dataSources.schedule.continue.title)}
          >
            {t(($) => $.dataSources.schedule.continue.label)}
          </Button>
        ) : null}
        {showJob ? (
          <span className="ds-last-run-time">{jobOutcome(controller.jobFacts, state.job_name, t)}</span>
        ) : null}
        {skipped ? (
          <span className="ds-skipped-trigger">
            <StatusBadge state="blocked" label={t(($) => $.dataSources.schedule.triggerSkipped)} />
          </span>
        ) : null}
      </div>
      {gatewayBusy ? (
        <div className="tiny muted">
          <div>{t(($) => $.dataSources.schedule.watchdog.gatewayBusy, { owner })}</div>
          {acquiredAt ? <div>{t(($) => $.dataSources.schedule.watchdog.acquiredAt, { timestamp: acquiredAt })}</div> : null}
          {startedAt ? <div>{t(($) => $.dataSources.schedule.watchdog.startedAt, { timestamp: startedAt })}</div> : null}
        </div>
      ) : null}
      {macro.summary.map((text) => <div className="tiny muted" key={text}>{text}</div>)}
      {macro.failures.map((reason) => (
        <div className="tiny refresh-err" key={reason}>
          {t(($) => $.dataSources.schedule.macroErrors.scoped, { source: sourceLabel, reason })}
        </div>
      ))}
      {bodyBacklog ? (
        <div className={`tiny ${bodyBacklog.tone === "warn" ? "refresh-err" : "muted"}`}>
          {bodyBacklog.label}
          {bodyBacklog.earliestNextRetryAt
            ? <>
                {" · "}
                {t(($) => $.dataSources.schedule.backlog.earliest, {
                  timestamp: formatSystemTimestamp(bodyBacklog.earliestNextRetryAt),
                })}
              </>
            : ""}
        </div>
      ) : null}
      {source === "ibkr_news" && result?.reason_code === "ibkr_news_no_providers_selected" ? <div className="muted tiny">{t(($) => $.ibkrNews.allOff)}</div> : null}
      {newsCollect?.news_requests || unknownFinalCounts ? (
        <details data-ibkr-news-job-diagnostics>
          <summary>{t(($) => $.ibkrNews.jobDiagnostics)}</summary>
          {newsCollect?.news_requests ? <IBKRNewsDiagnostics diagnostics={newsCollect.news_requests} headlineCounts={ibkrNewsHeadlineCounts(result)} /> : (
            <dl className="ds-kv">
              <dt>{t(($) => $.ibkrNews.savedLowerBound)}</dt><dd>{lowerBound("articles_inserted")}</dd>
              <dt>{t(($) => $.ibkrNews.savedBodyLowerBound)}</dt><dd>{lowerBound("bodies_fetched")}</dd>
              <dt>{t(($) => $.ibkrNews.finalCounts)}</dt><dd>{t(($) => $.ibkrNews.unmeasured)}</dd>
            </dl>
          )}
        </details>
      ) : null}
    </div>
  );
}

export function DataScheduleTable({
  controller,
  scope,
  externalBusy = false,
}: {
  controller: DataScheduleController;
  scope: DataScheduleScope;
  externalBusy?: boolean;
}) {
  const { t } = useTranslation("settings");
  const schedule = controller.schedule;
  if (schedule === null) {
    return <p className="muted tiny">{t(($) => $.dataSources.loading)}</p>;
  }
  const rows = Object.entries(schedule)
    .filter(([, state]) => dataScheduleSourceMatchesScope(state, scope));

  return (
    <div className="settings-table-scroll" data-testid="schedule-scroll">
        <table className="data-table settings-schedule-table">
          <thead>
            <tr>
              <th scope="col">{t(($) => $.dataSources.headings.source)}</th>
              <th scope="col">{t(($) => $.dataSources.headings.schedule)}</th>
              <th scope="col">{t(($) => $.dataSources.headings.intervalMinutes)}</th>
              <th scope="col">{t(($) => $.dataSources.headings.status)}</th>
              <th scope="col">{t(($) => $.dataSources.headings.runNow)}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map(([source, state]) => {
              const copy = scheduleSourceCopy(source, t);
              return (
                <tr key={source} data-source-id={source}>
                  <td className="settings-schedule-source-cell">
                    {copy.label}
                    <div className="muted tiny">{copy.description}</div>
                  </td>
                  <td>
                    <label className="ds-toggle">
                      <input
                        type="checkbox"
                        aria-label={t(($) => $.dataSources.schedule.controls.schedule, { source: copy.label })}
                        checked={state.enabled}
                        disabled={externalBusy || controller.busy === source}
                        onChange={(event) => void controller.setEnabled(source, event.target.checked)}
                      />
                      <span className={state.enabled ? "tiny" : "muted tiny ds-schedule-disabled"}>
                        {state.enabled
                          ? t(($) => $.dataSources.labels.scheduleEnabled)
                          : t(($) => $.dataSources.labels.scheduleDisabled)}
                      </span>
                    </label>
                  </td>
                  <td>
                    <div className="ds-interval-controls">
                      <input
                        className="ds-interval"
                        type="number"
                        aria-label={t(($) => $.dataSources.schedule.controls.interval, { source: copy.label })}
                        min={5}
                        placeholder={String(state.interval_minutes)}
                        value={controller.drafts[source] ?? ""}
                        disabled={externalBusy || controller.busy === source}
                        onChange={(event) => controller.setIntervalDraft(source, event.target.value)}
                        onKeyDown={(event) => {
                          if (event.key === "Enter") void controller.applyInterval(source);
                        }}
                      />
                      {controller.drafts[source] ? (
                        <IconButton
                          tone="ghost"
                          size="compact"
                          label={t(($) => $.dataSources.schedule.controls.apply, { source: copy.label })}
                          icon={<Check size={14} />}
                          disabled={externalBusy || Boolean(controller.busy)}
                          onClick={() => void controller.applyInterval(source)}
                        />
                      ) : null}
                    </div>
                    {source === "ibkr_prices" ? (
                      <>
                        <label className="tiny settings-wrap-text" htmlFor="schedule-ibkr-prices-deadline">
                          {t(($) => $.dataSources.schedule.watchdog.deadline)}
                        </label>
                        <div className="ds-interval-controls">
                          <input
                            id="schedule-ibkr-prices-deadline"
                            className="ds-interval"
                            type="number"
                            aria-label={t(($) => $.dataSources.schedule.watchdog.deadlineAria, { source: copy.label })}
                            aria-invalid={controller.jobTimeoutDrafts[source] !== undefined
                              && jobTimeoutSeconds(controller.jobTimeoutDrafts[source]) === null}
                            min={1}
                            max={86400}
                            step={1}
                            value={controller.jobTimeoutDrafts[source] ?? String(state.job_timeout_seconds ?? 1800)}
                            disabled={externalBusy || Boolean(controller.busy)}
                            onChange={(event) => controller.setJobTimeoutDraft(source, event.target.value)}
                            onKeyDown={(event) => {
                              if (event.key === "Enter" && !externalBusy) void controller.applyJobTimeout(source);
                            }}
                          />
                          <IconButton
                            tone="ghost"
                            size="compact"
                            label={t(($) => $.dataSources.schedule.watchdog.apply, { source: copy.label })}
                            icon={<Check size={14} />}
                            disabled={externalBusy || Boolean(controller.busy)
                              || jobTimeoutSeconds(controller.jobTimeoutDrafts[source]) === null}
                            onClick={() => void controller.applyJobTimeout(source)}
                          />
                        </div>
                      </>
                    ) : null}
                  </td>
                  <td className="muted tiny ds-last-run-cell settings-wrap-text">
                    <ScheduleStatus
                      source={source}
                      sourceLabel={copy.label}
                      state={state}
                      controller={controller}
                      externalBusy={externalBusy}
                      t={t}
                    />
                  </td>
                  <td className="ds-run-action">
                    <IconButton
                      tone="ghost"
                      size="compact"
                      label={t(($) => $.dataSources.schedule.controls.run, { source: copy.label })}
                      icon={<Play size={14} />}
                      disabled={externalBusy || Boolean(controller.busy) || state.running
                        || (source === "ibkr_prices" && state.durable_state?.last_status === "running")}
                      onClick={() => void controller.runNow(source)}
                    />
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
  );
}
