// AI 研究 — the evidence-first research console (Layer C-2, persisted).
//
// Thin UI over the pure researchReducer (the conversation authority). The
// sidecar owns execution through /research/runs; the UI owns only create +
// attach/replay polling:
//   • submit creates a durable run, then polls replay events;
//   • 新對話 / thread-switch / unmount detach local polling but do NOT cancel the
//     server run;
//   • Stop is the explicit cancellation path;
//   • a superseded poller (a newer run took over abortRef) never commits.
// Persistence (C-2b): the run API persists user/assistant turns to the local
// ResearchThreadStore; on mount this fetches + `hydrate`s the threads/messages.
// Next-run selection uses the Settings route unless the user explicitly chose
// a tuple in the currently open conversation. History is never run authority.
// Every candidate is validated against the shared Models-UX effective catalog;
// invalid saved choices block instead of silently falling through.
// Per-provider trace behaviour comes from a descriptor map, not an
// OpenAI/Anthropic binary, so compatible providers can slot in later.

import { useCallback, useEffect, useMemo, useReducer, useRef, useState, type MutableRefObject } from "react";
import { FileSearch, History, Plus, RefreshCw } from "lucide-react";
import { useTranslation } from "react-i18next";

import {
  ApiError,
  cancelResearchRun, createResearchRun,
  getModelCatalog, getQueryProviders, getResearchRunEvents,
  getResearchThread, getResearchMessages,
  type ModelCatalog, type RuntimeConfig,
  type ResearchMessageDTO, type ResearchRunDTO, type ResearchThreadDTO,
} from "./api";
import { MarkdownView } from "./MarkdownView";
import { ResearchHistoryDrawer } from "./ResearchHistoryDrawer";
import { ResearchEvidenceDrawer, researchEvidenceRows } from "./ResearchEvidenceDrawer";
import { ResearchRunProgress } from "./ResearchRunProgress";
import { presentResearchError } from "./researchErrors";
import {
  presentResearchSelection,
  researchSuggestedPrompts,
  type ResearchT,
} from "./i18n/researchPresentation";
import {
  asResearchProviderId,
  RESEARCH_PROVIDER_IDS,
  type ResearchProviderId,
} from "./researchProvider";
import {
  effortNote,
  effortOptionsForModel,
  taskRouteModelStatus,
} from "./researchModels";
import {
  modelProviderReason,
  optionReason,
} from "./modelPicker";
import { ModelPickerOptions } from "./ModelPickerOptions";
import {
  quotaKindForAuthMode,
  resolveResearchSelection,
  type ResearchModelChoice,
  type ExplicitResearchTuple,
} from "./researchSelection";
import { getInvestorProfile, type AssistantStance, type InvestorProfileResponse } from "./api";
import { stanceLabel, traceSummary } from "./personalizationDisplay";
import { shouldApplyResearchEvent, shouldEndResearchReplay } from "./researchRunReplay";
import type { ResearchNavigationRequest, NavigationTarget } from "./shell/navigation";
import { displayedSourceQuestion, researchSourcePrompt, sourceKey, type SANewsRef } from "./saNewsSelection";
import { Button, ConfirmDialog, IconButton, PageHeader, useShellOverlay } from "./ui";
import { NewsSourceTitles } from "./NewsSourceTitles";
import {
  initialState,
  lastRetryCandidate,
  MAX_TURNS_SENTINEL,
  reduce,
  type Message,
  type PendingTurn,
  type Thread,
  type TraceRow,
} from "./researchReducer";

// Map persisted DTOs → the in-memory reducer shapes (field names already align,
// spec §6a). Persisted turns are completed/non-error by construction (we only
// persist on `done`), so isError/maxTurns default false.
const toClientThread = (t: ResearchThreadDTO): Thread => ({
  id: t.id, title: t.title, ticker: t.ticker, provider: t.provider, model: t.model,
  created_at: t.created_at, updated_at: t.updated_at, archived_at: t.archived_at ?? null,
});
const toClientMessage = (m: ResearchMessageDTO): Message => ({
  role: m.role, content: m.content, provider: m.provider, model: m.model, effort: m.effort,
  tools_used: m.tools_used ?? [], tool_calls: m.tool_calls ?? [],
  token_usage: m.token_usage, tickers: m.tickers,
  elapsed_seconds: m.elapsed_seconds, created_at: m.created_at,
  personalization: m.personalization ?? null,
  isError: m.is_error ?? false, // persisted error turns (MUST-FIX 2) restore as error bubbles
  runId: m.run_id ?? null,
  errorCode: m.error_code ?? null,
  errorDetail: m.error ?? null,
  // store has no maxTurns column — re-derive the badge the same way the reducer does (SF2)
  maxTurns: m.provider === "anthropic" && m.content === MAX_TURNS_SENTINEL,
});

const PROVIDER_IDS = RESEARCH_PROVIDER_IDS;
type ProviderId = ResearchProviderId;

// trace_mode drives the live-trace vs silent-until-done affordance; copy stays
// neutral. A new OpenAI-compatible provider is a row here, not a render rewrite.
const PROVIDER_BEHAVIOR: Record<ProviderId, { traceMode: "live" | "post_run" }> = {
  anthropic: { traceMode: "live" },
  openai: { traceMode: "post_run" },
};

function providerLabel(provider: string, t: ResearchT): string {
  switch (provider) {
    case "anthropic": return t(($) => $.workspace.anthropic);
    case "openai": return t(($) => $.workspace.openai);
    default: return provider;
  }
}

function providerTraceNote(provider: ProviderId, t: ResearchT): string {
  return provider === "anthropic"
    ? t(($) => $.workspace.traceLive)
    : t(($) => $.workspace.tracePostRun);
}

type ThreadOutcome =
  | "active_thread_load_failed"
  | "thread_not_found"
  | "thread_load_failed"
  | "run_status_refresh_failed"
  | "run_persistence_failed"
  | "stop_failed";

function threadOutcomeLabel(outcome: ThreadOutcome, t: ResearchT): string {
  switch (outcome) {
    case "active_thread_load_failed": return t(($) => $.workspace.activeThreadLoadFailed);
    case "thread_not_found": return t(($) => $.workspace.threadNotFound);
    case "thread_load_failed": return t(($) => $.workspace.threadLoadFailed);
    case "run_status_refresh_failed": return t(($) => $.workspace.runStatusRefreshFailed);
    case "run_persistence_failed": return t(($) => $.errors.persistenceDetail);
    case "stop_failed": return t(($) => $.workspace.stopFailed);
  }
}

const ACTIVE_THREAD_SESSION_KEY = "arkscope.aiResearch.activeThreadId";
const readActiveThreadId = (): string | null => {
  try { return window.sessionStorage.getItem(ACTIVE_THREAD_SESSION_KEY); } catch { return null; }
};
const writeActiveThreadId = (id: string | null) => {
  try {
    if (id) window.sessionStorage.setItem(ACTIVE_THREAD_SESSION_KEY, id);
    else window.sessionStorage.removeItem(ACTIVE_THREAD_SESSION_KEY);
  } catch {
    /* sessionStorage may be unavailable; the reducer state still works in-session */
  }
};

const isTerminalRun = (run: ResearchRunDTO): boolean =>
  ["succeeded", "failed", "cancelled", "interrupted"].includes(run.status);

const THREAD_ROUTE_PATH = /^\/research\/threads\/[^/?#]+$/;
const isMissingResearchThreadError = (error: unknown): boolean => (
  error instanceof ApiError
  && error.status === 404
  && THREAD_ROUTE_PATH.test(error.path)
  && (error.code === null || error.code === "thread_missing")
);

function researchRunFailure(error: unknown): { code: string; detail: string | null } {
  if (error instanceof ApiError) {
    return {
      code: error.code ?? "provider_call_failed",
      detail: error.diagnostic,
    };
  }
  return { code: "provider_call_failed", detail: null };
}

const runStartedMs = (run: ResearchRunDTO): number => {
  const raw = run.started_at ?? run.created_at;
  const parsed = Date.parse(raw);
  return Number.isFinite(parsed) ? parsed : Date.now();
};

const sleep = (ms: number, signal: AbortSignal): Promise<void> => new Promise((resolve, reject) => {
  const timer = window.setTimeout(resolve, ms);
  signal.addEventListener("abort", () => {
    window.clearTimeout(timer);
    reject(new DOMException("aborted", "AbortError"));
  }, { once: true });
});

export interface ResearchConversationSelection {
  sources?: SANewsRef[];
  status: "restoring" | "ready" | "blank";
  threadId: string | null;
  // Keep the last manual effort even when modelChoice temporarily requires a fallback.
  selection: ExplicitResearchTuple | null;
  modelChoice: ResearchModelChoice | null;
  question: string;
  tickerInput: string;
}

export interface ResearchViewProps {
  onOpenTicker: (ticker: string) => void;
  navigationRequest?: ResearchNavigationRequest | null;
  onNavigationConsumed?: (sequence: number) => void;
  onObserveRun?: (run: ResearchRunDTO, threadTitle?: string) => void;
  runtime?: RuntimeConfig | null;
  developerMode?: boolean;
  onNavigate?: (target: NavigationTarget) => void;
  conversationSelectionRef?: MutableRefObject<ResearchConversationSelection | null>;
}

export function ResearchView({
  onOpenTicker,
  navigationRequest,
  onNavigationConsumed,
  onObserveRun,
  runtime = null,
  developerMode = false,
  onNavigate,
  conversationSelectionRef,
}: ResearchViewProps) {
  const { t: researchT } = useTranslation("research");
  const { t: sourceT } = useTranslation("explore");
  const { t: commonT } = useTranslation("common");
  const [state, dispatch] = useReducer(reduce, initialState);
  const localConversationRef = useRef<ResearchConversationSelection | null>(null);
  const conversationRef = conversationSelectionRef ?? localConversationRef;
  const [conversation, setConversation] = useState<ResearchConversationSelection>(() => {
    const current = conversationRef.current ?? {
      status: "restoring", threadId: readActiveThreadId(), selection: null,
      modelChoice: null, question: "", tickerInput: "",
    };
    // A bookmarked or warm thread must hydrate again before its next submission.
    const initial: ResearchConversationSelection = current.threadId
      ? { ...current, status: "restoring" } : current;
    conversationRef.current = initial;
    return initial;
  });
  const { question, tickerInput, selection: userSelection, modelChoice } = conversation;
  const restorationPending = conversation.status === "restoring";
  const updateConversation = useCallback((next: ResearchConversationSelection) => {
    conversationRef.current = next;
    setConversation(next);
    writeActiveThreadId(next.threadId);
  }, [conversationRef]);
  const setQuestion = useCallback((value: string) => {
    updateConversation({ ...conversationRef.current!, question: value });
  }, [conversationRef, updateConversation]);
  const setTickerInput = useCallback((value: string) => {
    updateConversation({ ...conversationRef.current!, tickerInput: value });
  }, [conversationRef, updateConversation]);
  const [sdk, setSdk] = useState<Record<string, boolean> | null>(null);
  const [booting, setBooting] = useState(true);
  const [threadError, setThreadError] = useState<ThreadOutcome | null>(null);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [historyReloadKey, setHistoryReloadKey] = useState(0);
  const [evidenceOpen, setEvidenceOpen] = useState(false);
  const [evidencePinned, setEvidencePinned] = useState(false);
  const [evidenceMessageIndex, setEvidenceMessageIndex] = useState<number | null>(null);
  const [catalog, setCatalog] = useState<ModelCatalog | null>(null);
  // Track A: opt-in investor profile → per-run assistant stance override.
  const [investorProfile, setInvestorProfile] = useState<InvestorProfileResponse | null>(null);
  const [runStance, setRunStance] = useState<AssistantStance>("off");
  const [activeRunsByThread, setActiveRunsByThread] = useState<Record<string, ResearchRunDTO>>({});
  const [latestRunsByThread, setLatestRunsByThread] = useState<Record<string, ResearchRunDTO>>({});

  const abortRef = useRef<AbortController | null>(null);
  const pollingRunIdRef = useRef<string | null>(null);
  const submissionSequenceRef = useRef(0);
  const stopRequests = useRef(new Set<string>());
  const [stoppingRuns, setStoppingRuns] = useState<ReadonlySet<string>>(() => new Set());
  const [unconfirmedStopId, setUnconfirmedStopId] = useState<string | null>(null);
  const hydrationSequenceRef = useRef(0);
  const lifecycleGenerationRef = useRef(0);
  const initialAutoSelectAllowedRef = useRef(true);
  const consumedNavigationSequenceRef = useRef(0);
  const historyTriggerRef = useRef<HTMLButtonElement>(null);
  const evidenceTriggerRef = useRef<HTMLButtonElement>(null);
  const evidenceReturnFocusRef = useRef<HTMLElement | null>(null);
  const shellOverlay = useShellOverlay();
  const onObserveRunRef = useRef(onObserveRun);
  onObserveRunRef.current = onObserveRun;
  const onNavigationConsumedRef = useRef(onNavigationConsumed);
  onNavigationConsumedRef.current = onNavigationConsumed;

  const selection = useMemo(
    () => catalog
      ? resolveResearchSelection({
          catalog,
          userSelection,
          modelChoice,
          sdkAvailability: sdk ?? undefined,
        })
      : null,
    [catalog, sdk, userSelection, modelChoice],
  );
  const effortSelectionRequired = selection?.reasonCode === "effort_required"
    || selection?.reasonCode === "effort_not_supported";
  const incompleteSelection = modelChoice && (!selection || effortSelectionRequired) ? modelChoice : null;
  const selectionPresentation = selection && !incompleteSelection
    ? presentResearchSelection({
        provenance: selection.provenance,
        authMode: selection.authMode,
        quotaKind: selection.quotaKind,
        reasonCode: selection.reasonCode,
      }, researchT, commonT)
    : null;
  const provider = incompleteSelection?.provider ?? selection?.tuple?.provider ?? null;
  const selModel = incompleteSelection?.model ?? selection?.tuple?.model ?? "";
  const sourceCount=conversation.sources?.length ?? 0;
  const configuredBudget=runtime?.research_runtime?.max_tool_calls;
  const toolBudget=configuredBudget ?? 60;
  const warnAboutCoverage=sourceCount>0 && sourceCount>=toolBudget;
  const [approval,setApproval]=useState<{draft:ResearchConversationSelection;route:typeof selection;budget:number} | null>(null);
  const submitButton=useRef<HTMLButtonElement>(null);
  const approvalCurrent=approval?.draft===conversation && approval.route===selection && approval.budget===toolBudget;
  const readEstimate=warnAboutCoverage
    ? sourceT($=>$.saResearch.readWarning,{count:sourceCount,budget:toolBudget})
    : sourceT($=>$.saResearch.readEstimate,{count:sourceCount,budget:toolBudget});
  const selectionReady = !incompleteSelection && selection?.state === "ready";
  const currentThread = state.activeThreadId
    ? state.threads.find((thread) => thread.id === state.activeThreadId) ?? null
    : null;

  const rememberConversation = useCallback((
    threadId: string | null,
    tuple: ExplicitResearchTuple | null,
    choice: ResearchConversationSelection["modelChoice"] = null,
    status: ResearchConversationSelection["status"] = threadId ? "ready" : "blank",
  ) => {
    const draft=conversationRef.current!;
    updateConversation({ ...draft, status, threadId, selection: tuple, modelChoice: choice,
      ...(threadId!==draft.threadId && {sources:undefined}) });
  }, [conversationRef, updateConversation]);

  const rememberUserSelection = useCallback((tuple: ExplicitResearchTuple) => {
    const current = conversationRef.current!;
    rememberConversation(current.threadId, tuple, null, current.status);
  }, [conversationRef, rememberConversation]);

  useEffect(() => {
    let alive = true;
    void (async () => {
      try {
        const [qp, cat] = await Promise.all([getQueryProviders(), getModelCatalog()]);
        if (!alive) return;
        setSdk(Object.fromEntries(Object.entries(qp.providers).map(([k, v]) => [k, !!v.available])));
        setCatalog(cat);
      } catch {
        if (alive) { setCatalog(null); setSdk(null); }
      } finally {
        if (alive) setBooting(false);
      }
    })();
    return () => { alive = false; };
  }, []);

  const detachLocalPolling = useCallback(() => {
    abortRef.current?.abort();
    abortRef.current = null;
    pollingRunIdRef.current = null;
  }, []);

  const observeThreadRun = useCallback((thread: ResearchThreadDTO) => {
    const activeRun = thread.active_run;
    setActiveRunsByThread((current) => {
      const next = { ...current };
      if (!activeRun || isTerminalRun(activeRun)) delete next[thread.id];
      else next[thread.id] = activeRun;
      return next;
    });
    if (!activeRun) return;
    setLatestRunsByThread((current) => ({ ...current, [thread.id]: activeRun }));
    onObserveRunRef.current?.(activeRun, thread.title);
  }, []);

  const hydrateThread = useCallback(async (thread: ResearchThreadDTO, initial = false) => {
    const sequence = ++hydrationSequenceRef.current;
    submissionSequenceRef.current += 1;
    detachLocalPolling();
    setThreadError(null);
    const current = conversationRef.current;
    const retainSelection = current?.threadId === thread.id || (initial && current?.threadId === null);
    rememberConversation(
      thread.id,
      retainSelection ? current!.selection : null,
      retainSelection ? current!.modelChoice : null,
      "restoring",
    );
    setEvidenceMessageIndex(null);
    observeThreadRun(thread);
    dispatch({
      kind: "hydrate",
      threads: [toClientThread(thread)],
      messagesByThread: {},
      activeThreadId: thread.id,
    });
    dispatch({ kind: "selectThread", threadId: thread.id });
    try {
      const response = await getResearchMessages(thread.id);
      if (sequence !== hydrationSequenceRef.current) return;
      dispatch({
        kind: "hydrateThread",
        thread: toClientThread(thread),
        messages: response.messages.map(toClientMessage),
      });
      updateConversation({ ...conversationRef.current!, status: "ready" });
    } catch {
      if (sequence === hydrationSequenceRef.current) {
        setThreadError("active_thread_load_failed");
      }
    }
  }, [conversationRef, detachLocalPolling, observeThreadRun, rememberConversation, updateConversation]);

  const hydrateThreadById = useCallback(async (threadId: string) => {
    const requestSequence = ++hydrationSequenceRef.current;
    submissionSequenceRef.current += 1;
    detachLocalPolling();
    setThreadError(null);
    const current = conversationRef.current!;
    rememberConversation(
      threadId, current.threadId === threadId ? current.selection : null,
      current.threadId === threadId ? current.modelChoice : null, "restoring",
    );
    try {
      const { thread } = await getResearchThread(threadId);
      if (requestSequence !== hydrationSequenceRef.current) return "unavailable" as const;
      await hydrateThread(thread);
      return "loaded" as const;
    } catch (error) {
      const missing = isMissingResearchThreadError(error);
      if (requestSequence === hydrationSequenceRef.current) {
        setThreadError(missing
          ? "thread_not_found"
          : "thread_load_failed");
      }
      return missing ? "missing" as const : "unavailable" as const;
    }
  }, [conversationRef, detachLocalPolling, hydrateThread, rememberConversation]);

  const handleInitialHistoryRows = useCallback(async (
    rows: readonly ResearchThreadDTO[],
  ) => {
    for (const thread of rows) observeThreadRun(thread);
    if (navigationRequest || !initialAutoSelectAllowedRef.current) return;
    initialAutoSelectAllowedRef.current = false;
    if (conversationRef.current?.status === "blank") return;
    setThreadError(null);
    const savedActive = conversationRef.current?.threadId;
    if (savedActive) {
      const target = rows.find((thread) => thread.id === savedActive) ?? null;
      if (target) {
        await hydrateThread(target);
      } else {
        await hydrateThreadById(savedActive);
      }
    } else if (rows[0]) {
      await hydrateThread(rows[0], true);
    } else {
      updateConversation({ ...conversationRef.current!, status: "blank" });
    }
  }, [conversationRef, hydrateThread, hydrateThreadById, navigationRequest, observeThreadRun, updateConversation]);

  const retryRestoration = useCallback(() => {
    setThreadError(null);
    const threadId = conversationRef.current?.threadId;
    if (threadId) {
      initialAutoSelectAllowedRef.current = false;
      void hydrateThreadById(threadId);
    } else {
      initialAutoSelectAllowedRef.current = true;
      setHistoryReloadKey(key => key + 1);
    }
  }, [conversationRef, hydrateThreadById]);

  // Ignore transcript responses and detach local replay after unmount.
  useEffect(() => {
    const generation = ++lifecycleGenerationRef.current;
    return () => {
      // React StrictMode synchronously replays setup after this cleanup. Defer
      // invalidation one microtask so only a real unmount remains current.
      queueMicrotask(() => {
        if (lifecycleGenerationRef.current !== generation) return;
        hydrationSequenceRef.current += 1;
        submissionSequenceRef.current += 1;
        detachLocalPolling();
      });
    };
  }, [detachLocalPolling]);

  // --- server-owned run attach/replay ---------------------------------------
  // The sidecar owns execution. The UI only creates a durable run and polls its
  // replay buffer. Detaching (thread switch/unmount/settings navigation) aborts
  // local polling, not the server run.
  const pollRun = useCallback(async (run: ResearchRunDTO) => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    pollingRunIdRef.current = run.id;
    let after = 0;
    try {
      for (;;) {
        const res = await getResearchRunEvents(run.id, after);
        onObserveRunRef.current?.(res.run);
        if (abortRef.current !== controller) return; // detached/superseded
        setLatestRunsByThread((prev) => ({ ...prev, [res.run.thread_id]: res.run }));
        setActiveRunsByThread((prev) => {
          const next = { ...prev };
          if (isTerminalRun(res.run)) delete next[res.run.thread_id];
          else next[res.run.thread_id] = res.run;
          return next;
        });
        for (const event of res.events) {
          after = Math.max(after, event.seq);
          if (!shouldApplyResearchEvent(res.run, event)) continue;
          const parsedTs = Date.parse(event.created_at);
          dispatch({
            kind: "frame",
            frame: { type: event.type, data: event.data },
            ts: Number.isFinite(parsedTs) ? parsedTs : Date.now(),
          });
        }
        if (shouldEndResearchReplay(res.run, res.has_more === true)) {
          dispatch({ kind: "streamEnd", ts: Date.now() });
          return;
        }
        await sleep(1000, controller.signal);
      }
    } catch (error) {
      if (abortRef.current !== controller || controller.signal.aborted) return;
      if (error instanceof ApiError && error.code === "run_persistence_failed") {
        // Keep the partial turn and admission lock; this is not a model error
        // or a durable completion. Reattaching immediately would loop on 503.
        setThreadError("run_persistence_failed");
        return;
      }
      setThreadError("run_status_refresh_failed");
      dispatch({ kind: "abort", runId: run.id, ts: Date.now() });
    } finally {
      if (abortRef.current === controller) {
        abortRef.current = null;
        pollingRunIdRef.current = null;
      }
    }
  }, []);

  const runManaged = useCallback(async (
    body: ExplicitResearchTuple & {
      question: string;
      thread_id: string;
      ticker: string | null;
      retry_last_failed?: boolean;
      assistant_stance?: AssistantStance;
    },
    submissionSequence: number,
  ) => {
    try {
      const { run } = await createResearchRun(body);
      if (submissionSequenceRef.current !== submissionSequence) return;
      dispatch({ kind: "linkRun", runId: run.id, threadId: run.thread_id });
      onObserveRunRef.current?.(run);
      setActiveRunsByThread((prev) => ({ ...prev, [run.thread_id]: run }));
      setLatestRunsByThread((prev) => ({ ...prev, [run.thread_id]: run }));
      await pollRun(run);
    } catch (e) {
      if (submissionSequenceRef.current !== submissionSequence) return;
      const failure = researchRunFailure(e);
      dispatch({
        kind: "frame",
        frame: {
          type: "error",
          data: {
            code: failure.code,
            ...(failure.detail ? { error: failure.detail } : {}),
          },
        },
        ts: Date.now(),
      });
    }
  }, [pollRun]);

  useEffect(() => {
    const run = state.activeThreadId ? activeRunsByThread[state.activeThreadId] : null;
    if (!run || isTerminalRun(run)) return;
    if (restorationPending) return;
    if (state.pending?.threadId === run.thread_id || pollingRunIdRef.current === run.id) return;
    dispatch({
      kind: "attachRun",
      runId: run.id,
      threadId: run.thread_id,
      provider: run.provider,
      model: run.model,
      effort: run.effort,
      ticker: run.ticker,
      ts: runStartedMs(run),
    });
    void pollRun(run);
  }, [activeRunsByThread, pollRun, state.activeThreadId, state.pending?.threadId, restorationPending]);

  useEffect(() => {
    let cancelled = false;
    getInvestorProfile()
      .then((r) => {
        if (cancelled) return;
        setInvestorProfile(r);
        if (r.profile.enabled) setRunStance(r.profile.default_stance);
      })
      .catch(() => {
        /* personalization is optional — a failed load = feature off */
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const stanceEnabled = investorProfile?.profile.enabled ?? false;
  const stanceForRun = stanceEnabled ? runStance : undefined;

  const submit = (confirmed = false) => {
    const refs=conversation.sources;
    if (
      !question.trim()
      || selection?.state !== "ready"
      || incompleteSelection !== null
      || state.pending
      || currentThread?.archived_at
      || restorationPending
    ) return;
    if(warnAboutCoverage && !(confirmed && approvalCurrent)){
      setApproval({draft:conversation,route:selection,budget:toolBudget});
      return;
    }
    setApproval(null);
    const q=refs?.length ? question.trim() + "\n\n" + sourceT($=>$.saResearch.questionSources) + "\n" + researchSourcePrompt(refs) : question.trim();
    const ticker = tickerInput.trim().toUpperCase() || null;
    // Client-owned thread id: reuse the active thread to continue, else a fresh
    // uuid for a new conversation (agreed reducer↔store id model).
    const threadId = state.activeThreadId ?? crypto.randomUUID();
    const { provider: runProvider, model, effort } = selection.tuple;
    const submissionSequence = ++submissionSequenceRef.current;
    dispatch({ kind: "submit", question: q, provider: runProvider, model, effort, ticker, ts: Date.now(), threadId });
    rememberConversation(threadId, userSelection, modelChoice);
    setQuestion("");
    setThreadError(null);
    setEvidenceMessageIndex(null);
    void runManaged({
      question: q,
      provider: runProvider,
      model,
      effort,
      thread_id: threadId,
      ticker,
      assistant_stance: stanceForRun,
    }, submissionSequence);
  };

  // Cancel server work first; keep the pending turn locked until cancellation succeeds.
  const stopStream = useCallback(() => {
    const runId = state.pending?.runId
      ?? (state.activeThreadId ? activeRunsByThread[state.activeThreadId]?.id : null);
    if (!runId || stopRequests.current.has(runId)) return;
    stopRequests.current.add(runId);
    setStoppingRuns(new Set(stopRequests.current));
    setThreadError(error => error === "stop_failed" ? null : error);
    setUnconfirmedStopId(id => id === runId ? null : id);
    void cancelResearchRun(runId)
      .then(({ run }) => {
        if (run.id !== runId || !isTerminalRun(run)) {
          setUnconfirmedStopId(runId);
          return;
        }
        // A completed answer may have won the race. Let replay finish delivering it.
        if (run.status !== "cancelled") return;
        setLatestRunsByThread((current) => ({ ...current, [run.thread_id]: run }));
        setActiveRunsByThread((current) => {
          if (current[run.thread_id]?.id !== runId) return current;
          const next = { ...current };
          delete next[run.thread_id];
          return next;
        });
        onObserveRunRef.current?.(run);
        if (pollingRunIdRef.current === runId) {
          abortRef.current?.abort();
          abortRef.current = null;
          pollingRunIdRef.current = null;
        }
        dispatch({ kind: "abort", runId, ts: Date.now() });
      })
      .catch((error: unknown) => {
        if (error instanceof ApiError && error.status >= 400 && error.status < 500 && error.status !== 408) {
          setThreadError("stop_failed");
        } else {
          // The request may have reached the worker. Poll for its durable outcome.
          setUnconfirmedStopId(runId);
        }
      })
      .finally(() => {
        stopRequests.current.delete(runId);
        setStoppingRuns(new Set(stopRequests.current));
      });
  }, [activeRunsByThread, state.activeThreadId, state.pending?.runId]);
  const newThread = useCallback(() => {
    initialAutoSelectAllowedRef.current = false;
    hydrationSequenceRef.current += 1;
    submissionSequenceRef.current += 1;
    detachLocalPolling();
    setThreadError(null);
    setHistoryOpen(false);
    setEvidenceOpen(false);
    setEvidencePinned(false);
    setEvidenceMessageIndex(null);
    rememberConversation(null, null);
    if (conversationRef.current?.sources) updateConversation({...conversationRef.current,sources:undefined});
    dispatch({ kind: "newThread" });
  }, [conversationRef, detachLocalPolling, rememberConversation, updateConversation]);

  useEffect(() => {
    if (!navigationRequest || navigationRequest.sequence <= consumedNavigationSequenceRef.current) return;
    initialAutoSelectAllowedRef.current = false;
    consumedNavigationSequenceRef.current = navigationRequest.sequence;
    onNavigationConsumedRef.current?.(navigationRequest.sequence);
    if(navigationRequest.target.kind==="research_sources") {
      newThread();
      updateConversation({...conversationRef.current!,tickerInput:"",sources:navigationRequest.target.sources});
    } else void hydrateThreadById(navigationRequest.target.threadId);
  }, [conversationRef, hydrateThreadById, navigationRequest, newThread, updateConversation]);

  const handleThreadUpdated = useCallback((updated: ResearchThreadDTO) => {
    dispatch({ kind: "updateThread", thread: toClientThread(updated) });
    observeThreadRun(updated);
  }, [observeThreadRun]);

  const handleThreadDeleted = useCallback((threadId: string) => {
    setActiveRunsByThread((current) => {
      const next = { ...current };
      delete next[threadId];
      return next;
    });
    setLatestRunsByThread((current) => {
      const next = { ...current };
      delete next[threadId];
      return next;
    });
    if (conversationRef.current?.threadId === threadId) {
      hydrationSequenceRef.current += 1;
      submissionSequenceRef.current += 1;
      detachLocalPolling();
      setThreadError(null);
      rememberConversation(null, null);
      // The intended target can differ from the last hydrated reducer thread.
      dispatch({ kind: "newThread" });
    }
    dispatch({ kind: "deleteThread", threadId });
  }, [conversationRef, detachLocalPolling, rememberConversation]);

  // --- derived view state ----------------------------------------------------
  const msgs = state.activeThreadId ? state.messagesByThread[state.activeThreadId] ?? [] : [];
  const retryCandidate = useMemo(() => lastRetryCandidate(msgs), [msgs]);
  let lastAssistantIndex: number | null = null;
  for (let index = msgs.length - 1; index >= 0; index -= 1) {
    if (msgs[index].role === "assistant") {
      lastAssistantIndex = index;
      break;
    }
  }
  const explicitEvidenceIndex = evidenceMessageIndex != null
    && msgs[evidenceMessageIndex]?.role === "assistant"
    ? evidenceMessageIndex
    : null;
  const selectedEvidenceIndex = explicitEvidenceIndex ?? lastAssistantIndex;
  const evidenceMessage = (state.pending && explicitEvidenceIndex == null)
    || selectedEvidenceIndex == null
    ? null
    : msgs[selectedEvidenceIndex];
  const evidenceTrace: TraceRow[] = explicitEvidenceIndex == null
    ? state.pending?.trace ?? []
    : [];
  const evidenceHasContent = researchEvidenceRows(evidenceMessage, evidenceTrace).length > 0;
  const evidenceVisible = evidenceOpen && !(shellOverlay && historyOpen);
  const threadActiveRun = state.activeThreadId ? activeRunsByThread[state.activeThreadId] ?? null : null;
  const threadLatestRun = state.activeThreadId ? latestRunsByThread[state.activeThreadId] ?? null : null;
  const persistenceFailed = threadError === "run_persistence_failed" && Boolean(state.pending || threadActiveRun);
  const pendingRunId = state.pending?.runId ?? null;
  const currentRun = state.pending
    ? pendingRunId
      ? [threadActiveRun, threadLatestRun].find((run) => run?.id === pendingRunId) ?? null
      : null
    : threadActiveRun ?? threadLatestRun;
  useEffect(() => {
    if (!evidencePinned || evidenceHasContent) return;
    setEvidencePinned(false);
    setEvidenceOpen(false);
  }, [evidenceHasContent, evidencePinned]);
  useEffect(() => {
    if (!shellOverlay || !historyOpen || !evidenceOpen) return;
    setEvidenceOpen(false);
  }, [evidenceOpen, historyOpen, shellOverlay]);
  const taskProviders = catalog?.effective?.tasks.ai_research?.providers;
  const noProvider = !booting && !PROVIDER_IDS.some((id) => !!catalog?.effective?.providers?.[id]);
  const providerChoices = PROVIDER_IDS.map((id) => {
    const context = catalog?.effective?.providers?.[id] ?? null;
    const block = taskProviders?.[id];
    const providerReason = modelProviderReason(context, block);
    const firstReady = block?.models.find((entry) => (
      !optionReason(entry, providerReason)
      && (!catalog || taskRouteModelStatus(catalog, id, entry.id) === "current")
    ));
    const authMode = context?.auth_mode ?? null;
    return {
      id,
      label: providerLabel(id, researchT),
      traceNote: providerTraceNote(id, researchT),
      context,
      block,
      providerReason,
      presentation: presentResearchSelection({
        provenance: null,
        authMode,
        quotaKind: quotaKindForAuthMode(authMode),
        reasonCode: providerReason,
      }, researchT, commonT),
      disabled: !context || !block || !firstReady,
    };
  });
  const selectedProviderChoice = providerChoices.find((choice) => choice.id === provider) ?? null;
  const selectedProviderReason = selectedProviderChoice?.providerReason ?? null;
  const pickerEntries = (selectedProviderChoice?.block?.models ?? []).filter((entry) => (
    !catalog || !provider || taskRouteModelStatus(catalog, provider, entry.id) === "current"
  ));
  const selectedEffectiveModel = selectedProviderChoice?.block?.models
    .find((item) => item.id === selModel);
  const selectedModelRetired = !!catalog && !!provider && !!selModel
    && taskRouteModelStatus(catalog, provider, selModel) === "retired";
  const selectedModelMissing = !selectedModelRetired && !!provider && !!selModel && (
    !selectedEffectiveModel || (!!catalog && taskRouteModelStatus(catalog, provider, selModel) !== "current")
  );
  const effortOpts = useMemo(
    () => provider && catalog
      ? effortOptionsForModel(catalog, provider, selModel ?? "", selectedEffectiveModel?.effort_options)
      : [],
    [catalog, provider, selModel, selectedEffectiveModel?.effort_options],
  );
  const selEffort = effortOpts.find(option => option.id === selection?.tuple?.effort)?.id ?? "";
  const pickerEffortNote = provider && selEffort
    ? effortNote(provider, selection?.authMode ?? null, selEffort)
    : null;

  const chooseModel = useCallback((nextModel: string) => {
    if (!provider || !catalog || nextModel === selModel) return;
    const entry = catalog.effective?.tasks.ai_research?.providers?.[provider]
      ?.models.find((candidate) => candidate.id === nextModel);
    if (!entry || taskRouteModelStatus(catalog, provider, nextModel) !== "current") return;
    const current = conversationRef.current!;
    rememberConversation(current.threadId, current.selection, { provider, model: nextModel }, current.status);
  }, [catalog, conversationRef, provider, selModel, rememberConversation]);

  const chooseEffort = useCallback((nextEffort: string) => {
    if (!provider || !selModel || !nextEffort || !catalog) return;
    const supported = effortOpts.some((option) => option.id === nextEffort);
    if (!supported) return;
    rememberUserSelection({
      provider,
      model: selModel,
      effort: nextEffort as ExplicitResearchTuple["effort"],
    });
  }, [catalog, effortOpts, provider, rememberUserSelection, selModel]);

  const chooseProvider = useCallback((nextProvider: ProviderId) => {
    if (!catalog) return;
    if (nextProvider === provider && selectionReady && !incompleteSelection) return;
    const context = catalog.effective?.providers?.[nextProvider] ?? null;
    const block = catalog.effective?.tasks.ai_research?.providers?.[nextProvider];
    const providerReason = modelProviderReason(context, block);
    const allowed = block?.models.filter((entry) => (
      !optionReason(entry, providerReason)
      && taskRouteModelStatus(catalog, nextProvider, entry.id) === "current"
    ));
    const saved = catalog.routes.ai_research;
    const selected = (saved?.source === "db" && saved.provider === nextProvider
      ? allowed?.find(entry => entry.id === saved.model) : null) ?? allowed?.[0];
    if (!selected) return;
    const current = conversationRef.current!;
    rememberConversation(current.threadId, current.selection, { provider: nextProvider, model: selected.id }, current.status);
  }, [catalog, conversationRef, incompleteSelection, provider, selectionReady, rememberConversation]);

  const retryLastFailed = useCallback(() => {
    if (
      !retryCandidate
      || restorationPending
      || !state.activeThreadId
      || state.pending
      || selection?.state !== "ready"
      || incompleteSelection !== null
      || currentThread?.archived_at
    ) return;
    const retryTuple = selection.tuple;
    const submissionSequence = ++submissionSequenceRef.current;
    setThreadError(null);
    setEvidenceMessageIndex(null);
    dispatch({
      kind: "submit",
      question: retryCandidate.question,
      provider: retryTuple.provider,
      model: retryTuple.model,
      effort: retryTuple.effort,
      ticker: retryCandidate.ticker,
      ts: Date.now(),
      threadId: state.activeThreadId,
    });
    writeActiveThreadId(state.activeThreadId);
    void runManaged({
      question: retryCandidate.question,
      provider: retryTuple.provider,
      model: retryTuple.model,
      effort: retryTuple.effort,
      thread_id: state.activeThreadId,
      ticker: retryCandidate.ticker,
      retry_last_failed: true,
      assistant_stance: stanceForRun,
    }, submissionSequence);
  }, [currentThread?.archived_at, incompleteSelection, restorationPending, retryCandidate, runManaged, selection, state.activeThreadId, state.pending, stanceForRun]);
  const activeRunIds = useMemo(
    () => new Set(Object.values(activeRunsByThread).map((run) => run.id)),
    [activeRunsByThread],
  );
  const suggestedPrompts = researchSuggestedPrompts(researchT);
  const threadErrorLabel = threadError && threadError !== "run_persistence_failed"
    ? threadOutcomeLabel(threadError, researchT)
    : currentRun && !isTerminalRun(currentRun) && unconfirmedStopId === currentRun.id
      ? researchT(($) => $.workspace.stopUnconfirmed) : null;

  return (
    <main className="main research">
      <PageHeader
        title={researchT(($) => $.workspace.titleAria)}
        context={(
          <div className="research-page-context">
            <span className="muted tiny">
              {researchT(($) => $.workspace.localPersistence)}
            </span>
            {incompleteSelection ? (
              <span className="warn-text tiny">
                {researchT(($) => $.workspace.researchModelPrefix)}
                {incompleteSelection.provider} · {incompleteSelection.model}{" "}
                {researchT(($) => $.workspace.effortNotSelected)}
              </span>
            ) : selection?.tuple ? (
              <span className="muted tiny">
                {researchT(($) => $.workspace.researchModelPrefix)}
                {selection.tuple.provider} · {selection.tuple.model}{" "}
                {researchT(($) => $.workspace.effortSummary, {
                  effort: selection.tuple.effort ?? "",
                })}
                {selectionPresentation?.provenanceLabel
                  ? researchT(($) => $.workspace.selectionProvenanceSuffix, {
                      provenance: selectionPresentation.provenanceLabel,
                    })
                  : ""}
              </span>
            ) : null}
          </div>
        )}
        actions={(
          <>
            <Button
              ref={historyTriggerRef}
              size="compact"
              tone="secondary"
              icon={<History size={16} />}
              onClick={() => {
                if (shellOverlay || !evidencePinned) setEvidenceOpen(false);
                setHistoryOpen(true);
              }}
            >
              {researchT(($) => $.workspace.history)}
            </Button>
            <Button
              ref={evidenceTriggerRef}
              size="compact"
              tone="secondary"
              icon={<FileSearch size={16} />}
              onClick={() => {
                evidenceReturnFocusRef.current = evidenceTriggerRef.current;
                setHistoryOpen(false);
                setEvidenceOpen(true);
              }}
            >
              {researchT(($) => $.workspace.evidence)}
            </Button>
            <Button
              size="compact"
              tone="primary"
              icon={<Plus size={16} />}
              onClick={newThread}
            >
              {researchT(($) => $.workspace.newResearch)}
            </Button>
          </>
        )}
      />

      <div className={`research-workspace${evidenceVisible && evidencePinned && evidenceHasContent && !shellOverlay ? " has-pinned-evidence" : ""}`}>
        {/* ── Conversation workspace ──────────────────────────────────── */}
        <section className="research-convo">
          <div className="research-conversation-head">
            <h2 className="research-conversation-title">
              {currentThread?.title?.trim()
                ? currentThread.title
                : restorationPending
                  ? threadError
                    ? researchT(($) => $.history.loadFailedTitle)
                    : researchT(($) => $.history.loadingAria)
                  : researchT(($) => $.workspace.newConversation)}
            </h2>
            {currentThread?.archived_at ? (
              <span className="warn-text tiny">
                {researchT(($) => $.workspace.archivedThread)}
              </span>
            ) : null}
            {state.pending && !persistenceFailed ? (
              <span className="muted tiny">
                {researchT(($) => $.workspace.backgroundContinuation)}
              </span>
            ) : null}
          </div>
          {threadErrorLabel ? <p className="error-text tiny">{threadErrorLabel}</p> : null}
          {threadErrorLabel && restorationPending ? (
            <Button size="compact" tone="secondary" icon={<RefreshCw size={16} />} onClick={retryRestoration}>
              {researchT(($) => $.history.retry)}
            </Button>
          ) : null}
          <div className="research-messages">
            {msgs.length === 0 && !state.pending ? (
              <div className="research-empty">
                <p className="muted">{researchT(($) => $.workspace.openQuestionHint)}</p>
                <div className="research-suggest">
                  {suggestedPrompts.map((suggestion) => (
                    <Button
                      key={suggestion.id}
                      size="compact"
                      tone="ghost"
                      onClick={() => setQuestion(suggestion.text)}
                    >
                      {suggestion.text}
                    </Button>
                  ))}
                </div>
              </div>
            ) : (
              msgs.map((m, i) => (
                <Bubble
                  key={i}
                  m={m}
                  onOpenTicker={onOpenTicker}
                  developerMode={developerMode}
                  onNavigate={onNavigate}
                  onInspect={(trigger) => {
                    evidenceReturnFocusRef.current = trigger;
                    setEvidenceMessageIndex(i);
                    setHistoryOpen(false);
                    setEvidenceOpen(true);
                  }}
                  canRetry={!!retryCandidate && i === msgs.length - 1 && !state.pending && !restorationPending && !currentThread?.archived_at && selectionReady}
                  onRetry={retryLastFailed}
                />
              ))
            )}

            {state.pending && (
              <PendingAssistantBubble pending={state.pending} persistenceFailed={persistenceFailed} />
            )}
          </div>

          <ResearchRunProgress
            pending={state.pending}
            run={currentRun}
            runtime={runtime}
            developerMode={developerMode}
            persistenceFailed={persistenceFailed}
            stopping={!!currentRun && stoppingRuns.has(currentRun.id)}
            onStop={stopStream}
            onNavigate={onNavigate}
          />

          {/* input + provider control */}
          <div className="research-input">
            {!!conversation.sources?.length && <section className="sa-news-selection" aria-label={sourceT($=>$.saResearch.shortlist)}>
              <strong>{sourceT($=>$.saResearch.shortlistCount,{count:conversation.sources.length})}</strong>
              <p className={warnAboutCoverage?"news-source-warning":"muted tiny"} role={warnAboutCoverage?"status":undefined}>
                {readEstimate} {configuredBudget==null && sourceT($=>$.saResearch.defaultToolEstimate)}
              </p>
              <NewsSourceTitles items={conversation.sources} onRemove={r=>updateConversation({...conversationRef.current!,
                sources:conversation.sources?.filter(s=>sourceKey(s)!==sourceKey(r))})}/></section>}
            {booting ? (
              <p className="muted tiny">{researchT(($) => $.workspace.loadingProvider)}</p>
            ) : noProvider ? (
              <p className="muted">{researchT(($) => $.workspace.missingLogin)}</p>
            ) : (
              <>
                <div className="research-providerbar">
                  <span className="muted tiny">
                    {researchT(($) => $.workspace.researchRoutePrefix)}
                  </span>
                  {providerChoices.map((choice) => (
                    <Button
                      key={choice.id}
                      size="compact"
                      tone={provider === choice.id ? "primary" : "secondary"}
                      onClick={() => chooseProvider(choice.id)}
                      disabled={choice.disabled || !!state.pending}
                      title={choice.providerReason
                        ? choice.presentation.reasonLabel ?? choice.providerReason
                        : researchT(($) => $.workspace.providerTraceTitle, {
                            label: choice.context?.label ?? choice.id,
                            traceNote: choice.traceNote,
                          })}
                    >
                      {choice.label}{" "}
                      {choice.providerReason
                        ? researchT(($) => $.workspace.providerReasonSummary, {
                            reason: choice.presentation.reasonLabel ?? choice.providerReason,
                          })
                        : choice.presentation.authLabel
                          ? researchT(($) => $.workspace.authModeSummary, {
                              authMode: choice.presentation.authLabel,
                            })
                          : ""}
                    </Button>
                  ))}
                </div>
                {provider && (
                  <div className="research-pickerbar">
                    <label className="research-pick">
                      <span className="muted tiny">
                        {researchT(($) => $.workspace.modelLabel)}
                      </span>
                      <select
                        value={selectedModelRetired ? "" : selModel}
                        aria-label={researchT(($) => $.workspace.modelAria)}
                        onChange={(event) => chooseModel(event.target.value)}
                        disabled={!!state.pending}
                      >
                        {selectedModelRetired && (
                          <option value="" disabled>
                            {researchT(($) => $.workspace.noAvailableModels)}
                          </option>
                        )}
                        {selectedModelMissing && (
                          <option value={selModel} disabled>
                            {selModel}{" "}
                            {researchT(($) => $.workspace.notVisibleToCredential)}
                          </option>
                        )}
                        <ModelPickerOptions entries={pickerEntries} providerReason={selectedProviderReason} t={commonT} />
                      </select>
                    </label>
                    <label className="research-pick">
                      <span className="muted tiny">
                        {researchT(($) => $.workspace.effortLabel)}
                      </span>
                      <select
                        value={selEffort}
                        aria-label={researchT(($) => $.workspace.effortAria)}
                        aria-invalid={effortSelectionRequired ? "true" : undefined}
                        onChange={(event) => chooseEffort(event.target.value)}
                        disabled={!!state.pending}
                      >
                        {!selEffort ? (
                          <option value="" disabled>
                            {researchT(($) => $.workspace.chooseSupportedEffort)}
                          </option>
                        ) : null}
                        {effortOpts.map((o) => (
                          <option key={o.id} value={o.id}>
                            {o.id}
                          </option>
                        ))}
                      </select>
                    </label>
                    {pickerEffortNote && <span className="warn-text tiny">{pickerEffortNote}</span>}
                    {selectionPresentation?.authLabel && (
                      <span className="muted tiny">{selectionPresentation.authLabel}</span>
                    )}
                    {selectionPresentation?.billingCopy && (
                      <span className="muted tiny">{selectionPresentation.billingCopy}</span>
                    )}
                    {!incompleteSelection && selection?.state === "blocked" && (
                      <span className="warn-text tiny">
                        {selectionPresentation?.reasonLabel ?? selection.reasonCode}
                      </span>
                    )}
                    {effortSelectionRequired ? (
                      <span className="warn-text tiny">
                        {researchT(($) => $.workspace.unsupportedSelectedEffort)}
                      </span>
                    ) : null}
                    {(selection?.state === "blocked" || incompleteSelection) && onNavigate ? (
                      <Button
                        size="compact"
                        tone="secondary"
                        onClick={() => onNavigate({ kind: "settings_section", section: "models" })}
                      >
                        {researchT(($) => $.workspace.modelSettingsAction)}
                      </Button>
                    ) : null}
                    {stanceEnabled && (
                      <label className="tiny">
                        {researchT(($) => $.workspace.stance)}
                        <select value={runStance} onChange={(e) => setRunStance(e.target.value as AssistantStance)} disabled={!!state.pending}>
                          {(["off", "neutral", "aligned", "complementary", "strict_risk_control", "valuation_rationalist", "growth_opportunity"] as AssistantStance[]).map((s) => (
                            <option key={s} value={s}>{stanceLabel(s, commonT)}</option>
                          ))}
                        </select>
                      </label>
                    )}
                  </div>
                )}
                <div className="research-inputrow">
                  <input
                    className="news-ticker"
                    placeholder={researchT(($) => $.workspace.tickerPlaceholder)}
                    value={tickerInput}
                    onChange={(e) => setTickerInput(e.target.value)}
                    disabled={Boolean(currentThread?.archived_at)}
                  />
                  <textarea
                    className="research-textarea"
                    placeholder={researchT(($) => $.workspace.questionPlaceholder)}
                    value={question}
                    onChange={(e) => setQuestion(e.target.value)}
                    onKeyDown={(e) => { if (!e.nativeEvent.isComposing && e.key === "Enter" && !e.shiftKey) { e.preventDefault(); submit(); } }}
                    rows={2}
                    disabled={Boolean(currentThread?.archived_at)}
                  />
                  <Button
                    tone="primary"
                    ref={submitButton} onClick={()=>submit()}
                    disabled={
                      !selectionReady
                      || !!state.pending
                      || !question.trim()
                      || Boolean(currentThread?.archived_at)
                      || restorationPending
                    }
                  >
                    {researchT(($) => $.workspace.submit)}
                  </Button>
                </div>
              </>
            )}
          </div>
        </section>

        <ResearchEvidenceDrawer
          open={evidenceVisible}
          pinned={evidencePinned}
          onClose={() => setEvidenceOpen(false)}
          onPinnedChange={setEvidencePinned}
          returnFocusRef={evidenceReturnFocusRef}
          message={evidenceMessage}
          activeTrace={evidenceTrace}
          activeRun={currentRun}
          developerMode={developerMode}
        />
      </div>
      <ConfirmDialog open={!!approvalCurrent && warnAboutCoverage} tone="primary" returnFocusRef={submitButton}
        title={sourceT($=>$.saResearch.coverageTitle)} consequence={<>{readEstimate} {configuredBudget==null && sourceT($=>$.saResearch.defaultToolEstimate)}</>}
        confirmLabel={sourceT($=>$.saResearch.sendAnyway)} onCancel={()=>setApproval(null)} onConfirm={()=>submit(true)}/>
      <ResearchHistoryDrawer
        key={historyReloadKey}
        open={historyOpen}
        onClose={() => setHistoryOpen(false)}
        activeThreadId={state.activeThreadId}
        activeRunIds={activeRunIds}
        onInitialRowsReady={(rows) => void handleInitialHistoryRows(rows)}
        onInitialLoadFailed={() => {
          if (!navigationRequest && initialAutoSelectAllowedRef.current && conversationRef.current?.status === "restoring") {
            setThreadError("thread_load_failed");
          }
        }}
        onSelect={(thread) => {
          initialAutoSelectAllowedRef.current = false;
          setHistoryOpen(false);
          void hydrateThread(thread);
        }}
        onThreadUpdated={handleThreadUpdated}
        onThreadDeleted={handleThreadDeleted}
        returnFocusRef={historyTriggerRef}
      />
    </main>
  );
}

function Bubble({
  m,
  onOpenTicker,
  developerMode,
  onNavigate,
  onInspect,
  canRetry,
  onRetry,
}: {
  m: Message;
  onOpenTicker: (t: string) => void;
  developerMode: boolean;
  onNavigate?: (target: NavigationTarget) => void;
  onInspect: (trigger: HTMLButtonElement) => void;
  canRetry?: boolean;
  onRetry?: () => void;
}) {
  const { t: researchT } = useTranslation("research");
  const { t: commonT } = useTranslation("common");
  const error = m.role === "assistant" && (m.isError || m.maxTurns)
    ? presentResearchError({
        code: m.errorCode ?? (m.maxTurns ? "tool_limit_reached" : null),
        detail: m.errorDetail ?? m.content,
        developerMode,
      }, researchT)
    : null;
  const personalizationSummary = traceSummary(m.personalization, commonT);
  const {t:sourceT,i18n}=useTranslation("explore");
  const handoff=m.role==="user" ? displayedSourceQuestion(m.content,["en","zh-Hant"].map(lng=>
    i18n.getFixedT(lng,"explore")($=>$.saResearch.questionSources))) : null;
  const cls = `research-bubble ${m.role}${error ? ` ${error.state}` : ""}`;
  return (
    <div className={cls} data-state={error?.state}>
      {m.role === "assistant" && (m.model || m.maxTurns) && (
        <div className="research-bubble-meta muted tiny">
          {m.model && (
            <span className="research-model">
              {m.provider}/{m.model}
              {m.effort ? (
                <>
                  {" "}
                  {researchT(($) => $.workspace.effortSummary, { effort: m.effort })}
                </>
              ) : null}
            </span>
          )}
          {m.maxTurns && (
            <span className="research-maxturns">
              {" "}{researchT(($) => $.workspace.toolLimitReached)}
            </span>
          )}
          {typeof m.elapsed_seconds === "number" && (
            <span>
              {" · "}{m.elapsed_seconds.toFixed(1)}{researchT(($) => $.workspace.secondsSuffix)}
            </span>
          )}
          {personalizationSummary && <span> · {personalizationSummary}</span>}
        </div>
      )}
      <div className="research-bubble-body">
        {error ? (
          <>
            <strong className="research-error-title">{error.title}</strong>
            <div>{error.detail}</div>
          </>
        ) : handoff ? <>{handoff.question}<details open><summary>{sourceT($=>$.saResearch.selectedTitles)} ({handoff.titles.length})</summary>
          <NewsSourceTitles items={handoff.titles}/></details></> : m.role === "assistant" && m.content ? (
          // assistant answers are Markdown (safe renderer); user/error/maxTurns
          // stay literal text (don't reinterpret a raw question or error string).
          <MarkdownView source={m.content} />
        ) : (
          m.content || (m.role === "assistant"
            ? researchT(($) => $.workspace.emptyResponse)
            : "")
        )}
      </div>
      {error?.developerDetail ? (
        <details className="research-diagnostic">
          <summary>{researchT(($) => $.workspace.diagnosticDetails)}</summary>
          <pre>{error.developerDetail}</pre>
        </details>
      ) : null}
      {m.tickers && m.tickers.length > 0 && (
        <div className="research-bubble-tickers">
          {m.tickers.map((t) => (
            <button
              key={t}
              className="news-ticker-chip"
              onClick={() => onOpenTicker(t)}
              title={researchT(($) => $.workspace.openThreadAria, { title: t })}
            >
              {t}
            </button>
          ))}
        </div>
      )}
      {m.role === "assistant" ? (
        <div className="research-bubble-actions">
          <Button
            size="compact"
            tone="ghost"
            onClick={(event) => onInspect(event.currentTarget)}
          >
            {researchT(($) => $.workspace.viewEvidence)}
          </Button>
          {error?.actionLabel && error.target && onNavigate ? (
            <Button size="compact" tone="secondary" onClick={() => onNavigate(error.target!)}>
              {error.actionLabel}
            </Button>
          ) : null}
          {canRetry ? (
            <Button
              size="compact"
              tone="secondary"
              onClick={onRetry}
              title={researchT(($) => $.workspace.retryFailedTurnAria)}
            >
              {researchT(($) => $.workspace.retry)}
            </Button>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

export function PendingAssistantBubble({ pending, persistenceFailed = false }: {
  pending: PendingTurn;
  persistenceFailed?: boolean;
}) {
  const { t: researchT } = useTranslation("research");
  const provider = pending.provider as ProviderId;
  const behavior = PROVIDER_BEHAVIOR[provider];
  const pendingProviderLabel = providerLabel(pending.provider, researchT);
  const hasInterimText = pending.interimText.length > 0;
  const status = hasInterimText
    ? researchT(($) => $.workspace.generating)
    : behavior?.traceMode === "post_run"
      ? researchT(($) => $.workspace.providerRunning, {
          providerLabel: pendingProviderLabel,
        })
      : researchT(($) => $.workspace.thinking);

  return (
    <div className="research-bubble assistant pending">
      {hasInterimText && <div className="research-interim research-bubble-body">{pending.interimText}</div>}
      {!persistenceFailed && (pending.thinkingActive || hasInterimText) && (
        <div className="research-thinking muted tiny">
          <span className="research-spinner" />
          {status}
        </div>
      )}
    </div>
  );
}
