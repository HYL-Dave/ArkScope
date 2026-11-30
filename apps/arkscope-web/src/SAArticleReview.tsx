import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { useTranslation } from "react-i18next";
import { ArrowLeft, ArrowRight, CheckCheck, Eye, FileSearch, ListChecks, ListX, Pause, Play, RefreshCw, Square, X } from "lucide-react";
import {
  ApiError, cancelSAArticleReview, getSAArticleReview, getSAArticleReviewBatches, getSAArticleReviewCapabilities,
  getSAArticleReviewSelection, preflightSAArticleReview, resumeSAArticleReview, startSAArticleReview, stopSAArticleReview,
  type ResearchTarget, type SAReadOptions, type SAReviewBatch, type SAReviewCapabilities, type SAReviewPage,
  type SAReviewPolicy, type SAReviewPreflight, type SAReviewScope, type SAReviewSelection, type SAReviewSelectionRow,
  type SAStoredPage, type SAReviewUndecidedTarget, type SAReviewRow,
  type SAReviewCapacityError,
} from "./api";
import { Button, IconButton } from "./ui/Button";
import { ConfirmDialog } from "./ui/ConfirmDialog";
import { useOverlayFocus } from "./ui/useOverlayFocus";
import { reviewChannel, reviewCode, reviewRequestId, reviewStatus, useReviewText } from "./saReviewPresentation";
import { SAReviewEvidence } from "./SAReviewEvidence";
import { SAReviewChronology } from "./SAReviewChronology";
import { SAReviewCompletion } from "./SAReviewCompletion";
import { ArticleLink } from "./SASavedArticle";
import { SAReviewDetail } from "./SAReviewDetail";
import { SAReviewActivity } from "./SAReviewActivity";
import { SAReviewRuntime } from "./SAReviewRuntime";
import { FailureNotice, RetryHistory, RetrySummary } from "./SAReviewTransport";
import "./SAArticleReview.css";

const keyOf = (row: SAReviewSelectionRow) => row.event_id ?? (row.link_id != null ? `link-${row.link_id}` : row.relation_id ? `background-${row.relation_id}` : row.article_id ?? "");
const targetKey = (target: ResearchTarget) => JSON.stringify(target);
const resultKey = (row: SAReviewRow) => row.unit_id || row.article_id || row.decision_id || "";
function resultArticles(row: SAReviewRow): SAReviewSelectionRow[] {
  return row.article_id ? [{article_id:row.article_id,title:row.title}]
    : (row.article_ids ?? []).map((id,i) => ({article_id:id,title:row.article_titles?.[i]}));
}
const historyLabels = {all: "allStates", no_record: "noRecord", has_result: "hasResult", check_attempt: "checkAttempt"} as const;
const stageLabels = {all: "allStates", not_attempted: "not_attempted", active: "running", saved: "savedResult", reused: "reused", attention: "stageAttention", uncertain: "outcomeUnknown"} as const;
const outcomeLabels = {all: "allStates", review: "reviewNeeded", ambiguous: "ambiguous", needs_evidence: "needsEvidence", protected_conflict: "protected", unable_to_judge: "unable_to_judge", not_answered: "not_answered", context_only: "contextOnly"} as const;
const reasonLabels = {no_supported_main_selection: "noMain", role_not_admitted: "roleDenied", protected_stock_link: "keepProtected"} as const;
type View = "units" | "articles" | "decisions" | "exceptions";
type StartCommand = Parameters<typeof startSAArticleReview>[0];
function UndecidedTargets({ pairs, count, truncated }: { pairs?: SAReviewUndecidedTarget[]; count?: number; truncated?: boolean }) {
  const text = useReviewText(), { t } = useTranslation("explore");
  if (!pairs?.length && !count && !truncated) return null;
  return <>
    {count !== undefined && <p>{t(($) => $.saReview.undecidedCount, { shown: pairs?.length ?? 0, total: count })}</p>}
    {truncated && <p className="sa-review-meta">{text.summaryExcerpt}</p>}
    {!!pairs?.length && <ul aria-label={text.undecidedTargets}>{pairs.map(pair => <li key={JSON.stringify([pair.article_id, pair.target])}>
    <p>{text.articles}: {pair.article_id}</p>
    <p>{text.target}: {[text[pair.target.level], pair.target.target_key, pair.target.identity_id, pair.target.period_id].filter(Boolean).join(" / ")}</p>
    <p><strong>{pair.decision_status === "unable_to_judge"
      ? pair.reason ? t(($) => $.saReview.unableToJudgeReason, { reason: pair.reason }) : text.unable_to_judge
      : text.not_answered}</strong></p>
    {pair.decision_status === "not_answered" && pair.reason && <p>{text.reason}: {pair.reason}</p>}
    {pair.reason_truncated && <p className="sa-review-meta">{text.reasonExcerpt}</p>}
    {pair.reason_code && <p>{text.reasonCode}: {text[pair.reason_code]} ({pair.reason_code})</p>}
    {pair.missing_evidence && <p>{text.missingEvidence}: {pair.missing_evidence}</p>}
    {pair.missing_evidence_truncated && <p className="sa-review-meta">{text.missingEvidenceExcerpt}</p>}
    <p>{text.noRelationshipWrite}</p>
  </li>)}</ul>}</>;
}

export function SAArticleReview({ onClose, initialArticles = [] }: { onClose: () => void; initialArticles?: SAReviewSelectionRow[] }) {
  const { t } = useTranslation("explore");
  const text = useReviewText(), panel = useRef<HTMLDivElement>(null), close = useRef<HTMLButtonElement>(null);
  useOverlayFocus({ open: true, containerRef: panel, initialFocusRef: close, onEscape: onClose });
  const busyRef = useRef(false), startCommand = useRef<StartCommand>();
  const progressHeading = useRef<HTMLHeadingElement>(null), returnBatch = useRef<string>(), previewHeading = useRef<HTMLHeadingElement>(null);
  const [cap, setCap] = useState<SAReviewCapabilities>(), [mode, setMode] = useState<SAReviewScope["mode"]>(initialArticles.length ? "articles" : "events");
  const [selection, setSelection] = useState<SAReviewSelection>(), [selected, setSelected] = useState<Record<string, SAReviewSelectionRow>>(
    ()=>Object.fromEntries(initialArticles.map(row=>[keyOf(row),row])));
  const [pageOptions, setPageOptions] = useState<SAReadOptions>({ limit: 20 }), [q, setQ] = useState("");
  const [issueFilter,setIssueFilter] = useState("all");
  const [search, setSearch] = useState("");
  const [historyFilter, setHistoryFilter] = useState("all"), [stageFilter, setStageFilter] = useState("all"), [decisionFilter, setDecisionFilter] = useState("all");
  const [group, setGroup] = useState(0), [groupSize, setGroupSize] = useState(100);
  const [targetPage, setTargetPage] = useState<SAReviewSelection>(), [targets, setTargets] = useState<ResearchTarget[]>([]);
  const [targetOptions, setTargetOptions] = useState<SAReadOptions>({ offset: 0, limit: 20 }), [targetLoading, setTargetLoading] = useState(false);
  const [chosenTargets, setChosenTargets] = useState<string[]>([]), [level, setLevel] = useState<ResearchTarget["level"]>("stock"), [scopeKey, setScopeKey] = useState("");
  const [history, setHistory] = useState<SAStoredPage<SAReviewBatch>>(), [pre, setPre] = useState<SAReviewPreflight>();
  const [correction, setCorrection] = useState(false), [suggest, setSuggest] = useState(false), [policy, setPolicy] = useState<SAReviewPolicy>();
  const [busy, setBusy] = useState(false), [loading, setLoading] = useState(false), [error, setError] = useState(false), [retryStart, setRetryStart] = useState(false);
  const [errorCode, setErrorCode] = useState<string>(), [capacityError, setCapacityError] = useState<SAReviewCapacityError>();
  const [batchId, setBatchId] = useState<string>(), [report, setReport] = useState<SAReviewPage>(), [view, setView] = useState<View>("units");
  const [marked,setMarked] = useState<Map<string,SAReviewRow>>(new Map());
  const markVersion = useRef(0);
  useEffect(() => {markVersion.current++; setMarked(new Map());},[batchId,view,stageFilter,decisionFilter,issueFilter]);
  useEffect(() => {setStageFilter("all");setDecisionFilter("all");setIssueFilter("all");},[batchId]);
  useLayoutEffect(() => {
    if (batchId) {
      if (panel.current) panel.current.scrollTop = 0;
      progressHeading.current?.focus({ preventScroll: true });
    } else if (returnBatch.current) {
      const buttons = panel.current?.querySelectorAll<HTMLButtonElement>("button[data-batch]");
      Array.from(buttons ?? []).find(button => button.dataset.batch === returnBatch.current)?.focus();
      returnBatch.current = undefined;
    }
  }, [batchId]);
  useEffect(() => {
    if (pre && !batchId) {
      previewHeading.current?.focus({ preventScroll: true });
      previewHeading.current?.scrollIntoView?.({ block: "start" });
    }
  }, [pre, batchId]);
  const [resultPage, setResultPage] = useState<SAReadOptions>({ limit: 20 }), [refresh, setRefresh] = useState(0), [ackBatch, setAckBatch] = useState<string>();
  const [evidenceId, setEvidenceId] = useState<string>();
  const [completionUnit, setCompletionUnit] = useState<string>();
  useEffect(() => { setCompletionUnit(undefined); }, [batchId]);
  const [confirmStart, setConfirmStart] = useState(false);
  const [serviceRevision, setServiceRevision] = useState(0);
  const locked = busy || retryStart || confirmStart;
  const manualRecovery = report?.execution?.recovery?.status === "manual_intervention";
  const imagePreparationInterrupted = report?.execution?.state === "interrupted"
    && (report.execution.progress?.preparation_pending ?? 0) > 0;
  const batchReason = report?.execution?.reason_code;
  const batchReasonText = reviewCode(batchReason, text);
  const progress = report?.execution?.progress;
  const imageFailure = batchReason && (imagePreparationInterrupted || /^review_(publication_|owner_unusable$|profile_replaced$)/.test(batchReason));
  const mayNeedAcknowledgement = (report?.execution?.uncertain_dispatch_count ?? 0) > 0;
  const ack = mayNeedAcknowledgement && batchId !== undefined && ackBatch === batchId;
  useEffect(() => { if (!mayNeedAcknowledgement) setAckBatch(undefined); }, [mayNeedAcknowledgement]);
  useEffect(() => { setAckBatch(undefined); }, [batchId]);
  useEffect(() => {
    let active = true;
    void getSAArticleReviewCapabilities().then(value => { if (active) { setCap(value); setError(false); } }).catch(() => { if (active) setError(true); });
    void getSAArticleReviewBatches().then(value => { if (active) setHistory(value); }).catch(() => { if (active) setError(true); });
    return () => { active = false; };
  }, [serviceRevision]);
  useEffect(() => {
    let active = true; setTargetLoading(true);
    void getSAArticleReviewSelection("targets", targetOptions).then(value => {
      if (!active) return;
      setTargetPage(value);
      if (value.status === "ok") {
        const incoming = (value.rows ?? []).flatMap(row => row.target ? [row.target] : []);
        setTargets(old => [...new Map([...(targetOptions.offset ? old : []), ...incoming].map(target => [targetKey(target), target])).values()]);
      }
    }).catch(() => { if (active) setTargetPage({ status: "unavailable" }); }).finally(() => { if (active) setTargetLoading(false); });
    return () => { active = false; };
  }, [targetOptions, serviceRevision]);
  useEffect(() => {
    let active = true; setLoading(true);
    void getSAArticleReviewSelection(mode, { ...pageOptions, q: search, ...(historyFilter !== "all" && { history: historyFilter }) }).then(value => { if (active) setSelection(value); })
      .catch(() => { if (active) { setSelection(undefined); setError(true); } }).finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [mode, pageOptions, search, historyFilter, serviceRevision]);
  useEffect(() => {
    if (!batchId) return;
    let active = true, running = false, timer: number | undefined;
    const readResult = async () => {
      try {
        const value = await getSAArticleReview(batchId, { ...resultPage, view,
          ...(issueFilter !== "all" && {issue_filter:issueFilter}), ...(stageFilter !== "all" && {stage_filter: stageFilter}), ...(decisionFilter !== "all" && {decision_filter: decisionFilter}) });
        if (!active) return;
        setReport(value); running = value.execution?.running === true && value.execution.recovery?.status !== "manual_intervention";
      } catch { if (active) setError(true); }
      // Slow reads must settle before another poll can supersede their result.
      if (active && running && !resultPage.offset) timer = window.setTimeout(() => { void readResult(); }, 2000);
    };
    void readResult();
    return () => { active = false; window.clearTimeout(timer); };
  }, [batchId, resultPage, view, stageFilter, decisionFilter, issueFilter, refresh]);
  const invalidate = () => { setPre(undefined); setPolicy(undefined); startCommand.current = undefined; setRetryStart(false); };
  const chooseMode = (value: SAReviewScope["mode"]) => { if (value===mode) return; invalidate(); setCorrection(false); setMode(value); setSelected({}); setSelection(undefined); setPageOptions({ limit: pageOptions.limit }); };
  const toggle = (row: SAReviewSelectionRow) => {
    invalidate(); setSelected(old => { const next = { ...old }, key = keyOf(row); if (next[key]) delete next[key]; else next[key] = row; return next; });
  };
  const allSelected = Object.values(selected);
  const groups = Math.max(1, Math.ceil(allSelected.length / groupSize)), currentGroup = Math.min(group, groups - 1);
  const rows = allSelected.slice(currentGroup * groupSize, (currentGroup + 1) * groupSize);
  const pageRows = [...(selection?.rows ?? []), ...(selection?.background_relations ?? [])];
  const matches = (selection?.pagination?.total ?? 0) + (selection?.background_pagination?.total ?? 0);
  const mergeSelection = (items: SAReviewSelectionRow[]) => {
    invalidate(); setSelected(old => ({...old, ...Object.fromEntries(items.map(row => [keyOf(row), row]))}));
  };
  const selectMatches = () => command(async () => {
    if (!selection?.snapshot_id) return;
    const found = new Map<string, SAReviewSelectionRow>();
    let offset = 0, limit = 20;
    for (;;) {
      const page = await getSAArticleReviewSelection(mode, { q: search, ...(historyFilter !== "all" && {history: historyFilter}),
        offset, limit, snapshot_id: selection.snapshot_id });
      if (page.status === "unavailable" && page.error_code === "sa_article_review_selection_page_too_large" && limit > 1) {
        limit = Math.floor(limit / 2); continue;
      }
      if (page.status !== "ok" || page.snapshot_id !== selection.snapshot_id) throw new Error("selection_changed");
      for (const row of [...(page.rows ?? []), ...(page.background_relations ?? [])]) found.set(keyOf(row), row);
      const more = [page.pagination?.next_offset, page.background_pagination?.next_offset].filter((n): n is number => n != null);
      if (!more.length) break;
      const next = Math.min(...more);
      if (next <= offset) throw new Error("selection_page_invalid");
      offset = next;
    }
    if (found.size !== matches) throw new Error("selection_changed");
    mergeSelection([...found.values()]);
  });
  const explicitTargets = level === "stock" ? targets.filter(target => chosenTargets.includes(targetKey(target)))
    : /^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(scopeKey) ? [{ level, target_key: scopeKey }] : [];
  const scope = (): SAReviewScope => ({ mode,
    event_keys: mode === "events" ? rows.flatMap(row => row.event_key ? [row.event_key] : []) : [],
    article_ids: mode === "articles" ? rows.flatMap(row => row.article_id ? [row.article_id] : []) : [],
    link_ids: mode === "links" ? rows.flatMap(row => row.link_id != null ? [String(row.link_id)] : []) : [],
    background_relation_ids: mode === "links" ? rows.flatMap(row => row.relation_id ? [row.relation_id] : []) : [],
    targets: mode === "articles" ? explicitTargets : [...new Map(rows.flatMap(row => row.target ? [[targetKey(row.target), row.target] as const] : [])).values()],
  });
  const command = async (operation: () => Promise<void>) => {
    if (busyRef.current) return;
    busyRef.current = true; setBusy(true); setError(false); setErrorCode(undefined); setCapacityError(undefined);
    try { await operation(); } catch (failure) {
      setError(true);
      if (failure instanceof ApiError) { setErrorCode(failure.code ?? undefined); setCapacityError(failure.reviewCapacity ?? undefined); }
    } finally { busyRef.current = false; setBusy(false); }
  };
  const preview = () => command(async () => {
    const value = await preflightSAArticleReview(scope(), reviewRequestId());
    setPre(value); setBatchId(undefined); setReport(undefined); startCommand.current = undefined; setRetryStart(false);
    setPolicy({ mode: suggest ? "suggest_only" : "auto_eligible", correction_enabled: correction,
      selected_link_ids: correction ? rows.flatMap(row => row.link_id != null ? [row.link_id] : []) : [],
      selected_background_relation_ids: correction ? rows.flatMap(row => row.relation_id ? [row.relation_id] : []) : [],
      before_images: value.before_images, max_calls: value.total_calls * 3,
      ...(value.route.can_confirm_without_probe && value.route.status === "probe_available" && { allow_unchecked_model: true }),
      completion: { version: "1", max_repairs: 2 },
      transport_retry_enabled: false,
      api_concurrency: value.concurrency?.default ?? (["openai_api", "anthropic_api"].includes(value.route.adapter) ? 4 : 1),
      max_input_bytes: Math.max(1, Math.max(value.usage.input_bytes, value.total_calls * value.route.limits.max_context_bytes) * 3), max_image_bytes: 536870912,
      limits_mode: "per_request",
      actor: value.actor, target: "copy", claude_price_basis: value.claude_price_basis });
  });
  const start = () => command(async () => {
    if (!pre || !policy || !(startCommand.current || validPolicy)) return;
    startCommand.current ??= { preflight_id: pre.preflight_id, policy: structuredClone(policy), request_id: reviewRequestId() };
    try {
      const result = await startSAArticleReview(startCommand.current);
      setBatchId(result.batch_id); setReport(undefined); setView("units"); setResultPage({ limit: resultPage.limit }); setRetryStart(false);
      try { setHistory(await getSAArticleReviewBatches()); } catch { setError(true); }
    } catch (failure) { setRetryStart(true); throw failure; }
  });
  const repairRounds = policy?.completion?.max_repairs ?? 0;
  const plannedCallLimit = pre && policy ? Math.min(policy.max_calls, pre.total_calls * (1 + repairRounds)) : undefined;
  const stateBound = pre?.execution_capacity && policy
    ? pre.execution_capacity.base_bytes + policy.max_calls * pre.execution_capacity.per_call_bytes : pre?.execution_state_bound_bytes;
  const capacity = pre?.execution_capacity;
  const stageLimit = capacity?.per_stage_bytes && policy
    ? Math.max(0, Math.floor((capacity.limit_bytes - (capacity.fixed_bytes ?? 0) - policy.max_calls * capacity.per_call_bytes) / capacity.per_stage_bytes)) : undefined;
  const productRouteRequired = cap?.requires_product_route || cap?.requires_live_admission;
  const validPolicy = pre && policy && Number.isInteger(repairRounds) && repairRounds >= 0 && repairRounds <= 2
    && (!pre.execution_capacity || stateBound! <= pre.execution_capacity.limit_bytes)
    && Number.isInteger(policy.api_concurrency) && policy.api_concurrency! >= 1 && policy.api_concurrency! <= 12
    && (pre.route.status === "live_passed" || (pre.route.status === "fixture_passed" && !productRouteRequired)
      || (pre.route.can_confirm_without_probe && pre.route.status === "probe_available" && policy.allow_unchecked_model))
    && Date.parse(pre.expires_at) > Date.now() && pre.missing_bodies.length === 0
    && policy.max_calls >= pre.total_calls && policy.max_input_bytes >= Math.max(1, pre.usage.input_bytes)
    && policy.max_image_bytes > 0 && policy.max_image_bytes <= 536870912
    && [policy.max_calls, policy.max_input_bytes, policy.max_image_bytes].every(Number.isSafeInteger);
  const changeBudget = (key: keyof SAReviewPolicy, value: number) => { startCommand.current = undefined; setRetryStart(false); setPolicy(old => old ? { ...old, [key]: value } : old); };
  const nextSelection = [selection?.pagination?.next_offset, selection?.background_pagination?.next_offset].filter((value): value is number => value != null);
  const resumableState = !!report?.execution && (["interrupted", "cancelled", "stopped"].includes(report.execution.state)
      || report.execution.state === "deferred"
      || report.execution.state === "completed_with_exceptions" && !!report.execution.admission_blocks?.length);
  const canContinue = !!batchId && !locked && !manualRecovery && !report?.execution?.read_only && !!cap?.can_spend && !!cap.can_write
    && resumableState && !report.execution?.running;
  const resume = () => {
    if (!canContinue || !batchId) return;
    void command(async () => {
      setAckBatch(undefined);
      await resumeSAArticleReview(batchId, reviewRequestId(), ack);
      setRefresh(v => v + 1);
    });
  };
  const changeResultView = (next: View) => {
    setStageFilter("all"); setDecisionFilter("all");setIssueFilter("all");
    if (next !== view) setReport(old => old && { ...old, rows: undefined, pagination: undefined });
    setView(next); setResultPage({ limit: resultPage.limit }); setEvidenceId(undefined);
  };
  const markRows = (items: SAReviewRow[]) => setMarked(old => new Map([...old,
    ...items.filter(row => resultKey(row) && resultArticles(row).length).map(row => [resultKey(row),row] as const)]));
  const markMatches = () => command(async () => {
    if (!batchId || !report?.snapshot_id || !report.pagination) return;
    const version = markVersion.current, items: SAReviewRow[] = [];
    for (let offset=0; offset < report.pagination.total;) {
      const p = await getSAArticleReview(batchId, {view,stage_filter:stageFilter,decision_filter:decisionFilter,...(issueFilter!=="all" && {issue_filter:issueFilter}),
        offset,limit:resultPage.limit,snapshot_id:report.snapshot_id});
      if (version !== markVersion.current) return;
      if (p.status !== "ok" || p.snapshot_id !== report.snapshot_id || !p.pagination || !p.rows) throw new Error("result_changed");
      items.push(...p.rows);
      if (p.pagination.next_offset == null) break;
      if (p.pagination.next_offset <= offset) throw new Error("result_page_invalid");
      offset = p.pagination.next_offset;
    }
    if (items.length !== report.pagination.total) throw new Error("result_changed");
    markRows(items);
  });
  const selectMarkedArticles = () => {
    const articles = [...marked.values()].flatMap(resultArticles);
    chooseMode("articles"); setHistoryFilter("all"); setSearch(""); setQ(""); setGroup(0);
    setLevel("stock"); setChosenTargets([]); setScopeKey(""); setBatchId(undefined); setReport(undefined);
    setSelected(Object.fromEntries(articles.map(a => [keyOf(a),a])));
  };
  const renderSelections = (items: SAReviewSelectionRow[]) => items.map(row => <label className="sa-review-selection-row" key={keyOf(row)}>
    <input type="checkbox" data-review-selection checked={!!selected[keyOf(row)]} onChange={() => toggle(row)} disabled={locked} />
    <span><strong>{row.title ?? row.symbol ?? row.article_id}</strong><span className="sa-review-meta">{row.published_at ?? row.event_key?.event_anchor_date} · {row.target?.target_key} {row.subtype
      ? t(($) => $.saReview.roleAndSubtype, { role: row.role ?? row.event_key?.role ?? row.tier ?? text.unknown, subtype: row.subtype })
      : row.role ?? row.event_key?.role ?? row.tier}</span></span>
  </label>);
  const resultRows = <ul className="sa-review-results">{report?.rows?.map((row, index) => <li key={row.unit_id ?? row.article_id ?? row.decision_id ?? index}>
    <div className="sa-review-toolbar">{resultArticles(row).length > 0 && <input className="sa-result-check" type="checkbox"
      aria-label={t(($) => $.saReview.markResult, {title: row.title ?? row.article_titles?.[0] ?? resultKey(row)})} disabled={locked} checked={marked.has(resultKey(row))}
      onChange={e => {if (e.target.checked) markRows([row]); else setMarked(old => {const next=new Map(old);next.delete(resultKey(row));return next;});}}/>}
      <strong>{row.event_dates ? [row.event_dates.symbol, row.event_dates.company].filter(Boolean).join(" · ")
        : row.article_dates ? text.articles : resultArticles(row).length ? resultArticles(row).map(a=><ArticleLink key={a.article_id} batch={batchId} id={a.article_id!} title={a.title || a.article_id}/>) : (row.title ?? row.decision_id)}</strong><span>{
      (row.state ?? row.dossier_state) === "dispatching" && !report?.execution?.running
        ? text.outcomeUnknown : reviewStatus(row.state ?? row.dossier_state, text)}</span>
      {row.evidence_ref?.decision_id && <Button size="compact" icon={<FileSearch size={14} />} onClick={() => setEvidenceId(row.evidence_ref!.decision_id)}>{text.evidence}</Button>}
      {row.completion_ref && <Button size="compact" icon={<FileSearch size={14} />} onClick={() => setCompletionUnit(row.completion_ref!.unit_id)}>{text.answerAttempts}</Button>}</div>
    {row.article_dates && batchId && row.unit_id && <SAReviewChronology batch={batchId} unit={row.unit_id} articles={row.article_dates}
      event={row.event_dates} writable={!!cap?.can_write && !locked && !report?.execution?.read_only
        && ["completed","completed_with_exceptions"].includes(report?.execution?.state ?? "")}
      onCorrected={()=>{setResultPage({limit:resultPage.limit});setRefresh(v=>v+1);}}/>}
    {row.article_id && <p>{text.sourcePublished}: {row.published_at && row.precision !== "unknown" ? <time dateTime={row.published_at}>{row.published_at}</time> : text.publicationUnknown}</p>}
    {row.reason_code && <p>{reviewCode(row.reason_code, text)}
      <code className="sa-review-meta">{row.reason_code}</code></p>}
    {row.failure_domain === "operational" && <p>{text.operationalFailure}</p>}
    <FailureNotice category={row.failure_category} failure={row.failure} />
    {row.reuse?.source_sdk_version && <p>{t(($) => $.saReview.reusedSdk, {
      package: row.reuse.source_sdk_package, source: row.reuse.source_sdk_version,
      current: row.reuse.current_sdk_version,
    })}</p>}
    {row.transport?.inference_seconds != null && <small className="sa-review-meta">{text.inferenceSeconds}: {Math.round(row.transport.inference_seconds * 10) / 10}</small>}
    <RetryHistory counts={row.transport} />
    {row.decision_status && <p>{row.decision_status === "unable_to_judge" || row.decision_status === "not_answered"
      ? text[row.decision_status] : reviewStatus(row.decision_status, text)}</p>}
    {!!row.decision_reasons?.length && <ul>{row.decision_reasons.map(code => <li key={code}>{text[reasonLabels[code as keyof typeof reasonLabels]] ?? code}</li>)}</ul>}
    {row.comment_gaps?.map(code=><p key={code}>{code==="comments_not_included" ? text.commentsNotUsed :
      code==="comment_capture_incomplete" ? text.commentCaptureIncomplete : <>{text.commentsGap}: <code>{code}</code></>}</p>)}
    <UndecidedTargets pairs={row.undecided_targets} count={row.undecided_count} truncated={row.undecided_truncated} />
    {row.relations?.map((relation, position) => <div key={position}><p>{row.article_dates?.find(a=>a.article_id===relation.article_id)?.title || relation.article_id} · {relation.target.target_key} · {relation.relationship}</p>
      <small>{text.sourcePublished}: {row.article_dates?.find(a=>a.article_id===relation.article_id)?.published_at || text.publicationUnknown}</small>
      <p>{relation.reason}</p><ul>{relation.keypoints.map((point, i) => <li key={i}>{point}</li>)}</ul>
    </div>)}
  </li>)}</ul>;
  return createPortal(<div className="ui-overlay-backdrop sa-review-backdrop"><div ref={panel} tabIndex={-1} role="dialog" aria-modal="true" aria-label={text.title} aria-hidden={evidenceId || completionUnit ? true : undefined} className="sa-review-panel">
    <header className="sa-review-header">{batchId && <Button size="compact" icon={<ArrowLeft size={16} />} onClick={() => {
       returnBatch.current = batchId; setBatchId(undefined); setReport(undefined); invalidate(); setError(false);
     }}>{text.history}</Button>}<h2>{text.title}</h2><IconButton ref={close} label={text.close} icon={<X size={18} />} onClick={onClose} /></header>
    {!batchId && !!history?.rows?.length && <section className="sa-review-saved">
       <h3>{text.history}</h3>
        <ul className="sa-review-history">{history?.rows?.map(item => <li key={item.batch_id}><span>{item.created_at} · {reviewStatus(item.state, text)}</span><Button size="compact" data-batch={item.batch_id} disabled={locked} onClick={() => { setView("units"); setError(false); setBatchId(item.batch_id); setResultPage({ limit: resultPage.limit }); setReport(undefined); }} icon={<Eye size={14} />}>{text.openBatch}</Button></li>)}</ul>
        {history?.pagination?.next_offset != null && <IconButton label={text.next} icon={<ArrowRight size={16} />} onClick={() => void command(async () => setHistory(await getSAArticleReviewBatches({ offset: history.pagination!.next_offset!, snapshot_id: history.snapshot_id ?? undefined })))} />}
    </section>}
     {!batchId && <SAReviewRuntime onReady={() => setServiceRevision(value => value + 1)} />}
    {error && <p className="sa-review-notice" role="alert">{capacityError
      ? t(($) => $.saReview.stateCapacityCounts, { stages: capacityError.stages, maximum: capacityError.maximum_stages })
      : errorCode === "review_execution_state_capacity" || errorCode === "review_combination_not_open" || errorCode === "review_subscription_output_limit_unknown"
        ? reviewCode(errorCode, text) : text[cap ? "error" : "unavailable"]}
      {errorCode === "review_execution_state_capacity" && <small>{errorCode}</small>}</p>}
    {!batchId && <div className="sa-review-workspace">
      <section aria-label={text.selection}>
        <nav className="sa-review-tabs" aria-label={text.selection}>{(["events", "articles", "links"] as const).map(value => <button type="button" key={value} aria-pressed={mode === value} disabled={locked} onClick={() => chooseMode(value)}>{text[value]}</button>)}</nav>
        {mode==="articles" && !!allSelected.length && <details className="sa-news-selection"><summary>{t($=>$.saResearch.selectedTitles)} ({allSelected.length})</summary>
          <ul>{allSelected.map(row=><li key={keyOf(row)}><span>{row.title || row.article_id}</span><IconButton
            label={t($=>$.saResearch.removeFromReview,{title:row.title || row.article_id})} icon={<X size={14}/>} disabled={locked} onClick={()=>toggle(row)}/></li>)}</ul></details>}
        <form className="sa-review-toolbar" onSubmit={event => { event.preventDefault(); if (!locked) { setSearch(q); setPageOptions({ limit: pageOptions.limit }); } }}><input disabled={locked} aria-label={text.search} value={q} maxLength={200} onChange={e => setQ(e.target.value)} /><IconButton disabled={locked} type="submit" label={text.search} icon={<FileSearch size={16} />} /></form>
        <label>{t($=>$.saResearch.pageSize)}<select value={pageOptions.limit} disabled={locked} onChange={e=>setPageOptions({limit:Number(e.target.value)})}>
          {[5,20,50,100].map(n=><option key={n} value={n}>{n}</option>)}</select></label>
        <label>{text.historyFilter}<select disabled={locked} value={historyFilter} onChange={e => { setHistoryFilter(e.target.value); setPageOptions({ limit: pageOptions.limit }); }}>
          {Object.entries(historyLabels).map(([k,v]) => <option key={k} value={k}>{text[v]}</option>)}</select></label>
        <div className="sa-review-toolbar">
          <Button size="compact" icon={<ListChecks size={15}/>} disabled={locked || loading || !pageRows.length} onClick={() => mergeSelection(pageRows)}>{text.selectPage}</Button>
          <Button size="compact" icon={<CheckCheck size={15}/>} disabled={locked || loading || !matches} onClick={() => void selectMatches()}>{text.selectMatches} ({matches})</Button>
          <IconButton label={text.clearSelection} icon={<ListX size={16}/>} disabled={locked || !allSelected.length} onClick={() => {invalidate(); setSelected({}); setGroup(0);}}/>
        </div>
        {loading && <p role="status">{text.loading}</p>}
        {selection?.status === "unavailable" && <p role="alert">{text.pageGap} <Button onClick={() => setPageOptions({ ...pageOptions, limit: 1, snapshot_id: selection.snapshot_id ?? undefined })}>{text.smaller}</Button></p>}
        {renderSelections(selection?.rows ?? [])}
        {renderSelections(selection?.background_relations ?? [])}
        {!loading && selection?.rows?.length === 0 && !selection.background_relations?.length && <p>{text.empty}</p>}
        <nav className="sa-review-toolbar"><IconButton label={text.previous} icon={<ArrowLeft size={16} />} disabled={loading || !pageOptions.offset} onClick={() => setPageOptions({ offset: Math.max(0, (pageOptions.offset ?? 0) - (pageOptions.limit ?? 5)), limit: pageOptions.limit, snapshot_id: selection?.snapshot_id ?? undefined })} />
          <span>{text.selected}: {allSelected.length}</span><IconButton label={text.next} icon={<ArrowRight size={16} />} disabled={loading || locked || nextSelection.length === 0} onClick={() => setPageOptions({ offset: Math.min(...nextSelection), limit: pageOptions.limit, snapshot_id: selection?.snapshot_id ?? undefined })} />
          <IconButton label={text.refresh} icon={<RefreshCw size={16} />} onClick={() => setPageOptions({ limit: pageOptions.limit })} />
        </nav>
        {allSelected.length > 1 && <div className="sa-review-toolbar"><label>{text.groupSize}<input type="number" min={1} max={100} disabled={locked}
          value={groupSize} onChange={e => {invalidate(); setGroup(0); setGroupSize(Math.min(100, Math.max(1, Math.floor(Number(e.target.value)) || 1)));}} /></label>
          {groups > 1 && <label>{text.selectedGroup}<select value={currentGroup} disabled={locked} onChange={e => {invalidate(); setGroup(Number(e.target.value));}}>
            {Array.from({length: groups}, (_,i) => <option value={i} key={i}>{i * groupSize + 1}–{Math.min((i+1)*groupSize,allSelected.length)} / {allSelected.length}</option>)}</select></label>}</div>}
        {mode === "articles" && <div className="sa-review-targets"><label>{text.target}<select disabled={locked} value={level} onChange={e => { setLevel(e.target.value as ResearchTarget["level"]); invalidate(); }}>{(["stock", "portfolio", "market", "sector"] as const).map(value => <option value={value} key={value}>{text[value]}</option>)}</select></label>
          {level === "stock" ? <><select disabled={locked || targetLoading} multiple aria-label={text.target} value={chosenTargets} onChange={e => { setChosenTargets([...e.target.selectedOptions].map(option => option.value)); invalidate(); }}>
            {targets.map(target => <option key={targetKey(target)} value={targetKey(target)}>{[target.target_key, target.period_id].filter(Boolean).join(" · ")}</option>)}</select>
            {targetLoading && <p role="status">{text.loading}</p>}
            {targetPage?.status === "unavailable" && <div role="alert"><p>{text.pageGap}</p>
              {targetPage.error_code === "sa_article_review_selection_page_too_large" && (targetOptions.limit ?? 20) > 1 && <Button disabled={locked || targetLoading} onClick={() => setTargetOptions({ ...targetOptions,
                limit: Math.max(1, Math.floor((targetOptions.limit ?? 20) / 2)), snapshot_id: targetPage.snapshot_id ?? targetOptions.snapshot_id })}>{text.smaller}</Button>}
              <IconButton label={text.refresh} icon={<RefreshCw size={16} />} disabled={locked || targetLoading} onClick={() => { setTargetOptions({ offset: 0, limit: targetOptions.limit }); setChosenTargets([]); invalidate(); }} />
            </div>}
            {targetPage?.status === "ok" && targetPage.pagination?.next_offset != null && <IconButton label={text.next} icon={<ArrowRight size={16} />} disabled={locked || targetLoading} onClick={() => setTargetOptions({
              offset: targetPage.pagination!.next_offset!, limit: targetOptions.limit, snapshot_id: targetPage.snapshot_id ?? targetOptions.snapshot_id })} />}</>
            : <input disabled={locked} aria-label={text.targetKey} maxLength={64} value={scopeKey} onChange={e => { setScopeKey(e.target.value); invalidate(); }} />}
        </div>}
        <label className="sa-review-check"><input data-review-correction type="checkbox" checked={correction} onChange={e => { setCorrection(e.target.checked); invalidate(); }} disabled={locked || mode !== "links"} />{text.correction}</label>
        <label className="sa-review-check"><input type="checkbox" checked={suggest} onChange={e => { setSuggest(e.target.checked); invalidate(); }} disabled={locked} />{text.suggestOnly}</label>
        <Button busy={busy} disabled={locked || !cap || rows.length === 0 || (mode === "articles" && explicitTargets.length === 0)} icon={<Eye size={16} />} onClick={() => void preview()}>{text.preview}</Button>
      </section>
      <section aria-label={text.preview}>
        {pre && policy && <>
          <h3 ref={previewHeading} tabIndex={-1}>{text.copy}</h3><dl className="sa-review-summary">
            <dt>{text.model}</dt><dd>{pre.route.model} · {pre.route.effort}</dd><dt>{text.channel}</dt><dd>{reviewChannel(pre.route.adapter, text)}</dd>
            <dt>{text.plannedCalls}</dt><dd>{t(($) => $.saReview.callBreakdown, { total: pre.total_calls, readings: pre.article_calls, comparisons: pre.comparison_calls })}</dd>
            <dt>{text.callsWithRepairs}</dt><dd>{plannedCallLimit}</dd><dt>{text.images}</dt><dd>{pre.image_count}</dd>
            <dt>{text.dollars}</dt><dd>{text.unknown}</dd><dt>{text.expires}</dt><dd>{pre.expires_at}</dd>
            <dt>{text.transfer}</dt><dd>{pre.transfer_article_ids.join(", ")}</dd>
          </dl>
          <p>{t(($) => $.saReview.reusedReadings, { count: pre.reusable_dossiers })}; {t(($) => $.saReview.reusedComparisons, { count: pre.reusable_comparisons })}</p>
          {pre.total_calls === 0 && pre.reusable_dossiers + pre.reusable_comparisons > 0 && <p role="status">{text.allResultsReused}</p>}
          {pre.route.sdk_compatibility?.status === "unverified" && <p role="alert">
            {t(($) => $.saReview.sdkUnverified, { package: pre.route.sdk_compatibility.package,
              version: pre.route.sdk_compatibility.version })}
            {pre.route.sdk_compatibility.evidence_sdk_version !== pre.route.sdk_compatibility.version
              && <> {t(($) => $.saReview.sdkEvidence, { evidence: pre.route.sdk_compatibility.evidence_sdk_version })}</>}
          </p>}
          <RetrySummary policy={pre.transport_retry} enabled={policy.transport_retry_enabled ?? false}
            applicable={["openai_api", "anthropic_api"].includes(pre.route.adapter)} />
          <p>{text.requestTimeout}: {pre.route.timeout_s} {text.waitSeconds}</p>
          {stateBound !== undefined && <p role={pre.execution_capacity && stateBound > pre.execution_capacity.limit_bytes ? "alert" : undefined}>
            {text.stateBound}: {pre.execution_capacity ? t(($) => $.saReview.stateBoundAmount,
              { bound: (stateBound / 1048576).toFixed(2), limit: (pre.execution_capacity.limit_bytes / 1048576).toFixed(2) })
              : (stateBound / 1048576).toFixed(2)}</p>}
          {capacity && stateBound! > capacity.limit_bytes && <p role="alert">{stageLimit !== undefined
            ? t(($) => $.saReview.stateCapacityCounts, { stages: capacity.stages, maximum: stageLimit })
            : text.stateCapacityExceeded}</p>}
          <label className="sa-review-check"><input type="checkbox" checked={policy.transport_retry_enabled ?? false}
            disabled={locked || !!batchId || !pre.transport_retry || !["openai_api", "anthropic_api"].includes(pre.route.adapter)}
            aria-describedby={!["openai_api", "anthropic_api"].includes(pre.route.adapter) ? "sa-review-api-only" : undefined}
            onChange={e => { startCommand.current = undefined; setPolicy(old => old ? {
              ...old, transport_retry_enabled: e.target.checked,
            } : old); }} />{text.autoTransportRetry}</label>
          {!["openai_api", "anthropic_api"].includes(pre.route.adapter) && <p id="sa-review-api-only">{text.retryApiOnly}</p>}
          <p>{text.perRequestLimits}</p>
          {pre.missing_bodies.length > 0 && <p role="alert">{text.missingBody}: {pre.missing_bodies.join(", ")}</p>}
          {pre.missing_images.length > 0 && <p>{text.pendingImages}: {pre.missing_images.join(", ")}</p>}
          <div className="sa-review-budget">
            <label>{text.concurrency}<input type="number" min={1} max={12} step={1} required value={policy.api_concurrency ?? 1}
              disabled={locked || !!batchId || !["openai_api", "anthropic_api"].includes(pre.route.adapter)}
              onChange={e => changeBudget("api_concurrency", Number(e.target.value))} /></label>
            <label>{text.repairRounds}<input type="number" min={0} max={2} step={1} required value={repairRounds} disabled={locked || !!batchId}
              onChange={e => { startCommand.current = undefined; setRetryStart(false); setPolicy(old => old ? {
                ...old, completion: { version: "1", max_repairs: Number(e.target.value) },
              } : old); }} /></label>
            {([
            ["max_calls", "callLimit"],
            ["max_input_bytes", "inputBytes"], ["max_image_bytes", "imageBytes"],
          ] as const).map(([key, label]) => <label key={key}>{text[label]}<input type="number" min={key === "max_calls" ? pre.total_calls : 1} step={1} max={key === "max_image_bytes" ? 536870912 : Number.MAX_SAFE_INTEGER} value={policy[key]} disabled={locked || !!batchId} onChange={e => changeBudget(key, Number(e.target.value))} /></label>)}</div>
          {correction && <details open><summary>{text.before}</summary>{pre.before_images.map(row => <pre className="sa-review-before" key={`${row.table}-${row.key}`}>{row.data_json}</pre>)}</details>}
          <Button tone="primary" busy={busy} disabled={confirmStart || !cap?.can_write || !cap?.can_spend || !(retryStart && startCommand.current || validPolicy) || !!batchId && !retryStart} icon={<Play size={16} />} onClick={() => {
            if (retryStart) { void start(); return; }
            startCommand.current ??= { preflight_id: pre.preflight_id, policy: structuredClone(policy), request_id: reviewRequestId() };
            setConfirmStart(true);
          }}>{text[retryStart ? "retryStart" : "start"]}</Button>
          {policy.allow_unchecked_model ? <p role="status">{text.probeOptional}</p>
            : productRouteRequired && pre.route.status !== "live_passed" && <p role="status">{text.probeRequired}</p>}
        </>}
      </section>
    </div>}
    {batchId && <section className="sa-review-progress">
      <header className="sa-review-toolbar"><h3 ref={progressHeading} tabIndex={-1}>{manualRecovery ? text.manualIntervention : !report ? text.loading : reviewStatus(report.execution?.running && report.execution.state === "ready" ? "running" : report.execution?.state, text)}</h3><IconButton label={text.refresh} icon={<RefreshCw size={16} />} onClick={() => { setResultPage({ limit: resultPage.limit }); setRefresh(v => v + 1); }} /></header>
      {manualRecovery && <p role="alert" className="sa-review-notice">{text.manualIntervention}: {report?.execution?.recovery?.reason}</p>}
      <nav className="sa-review-tabs" aria-label={text.history}>{(["units", "articles", "decisions", "exceptions"] as const).map(value => <button key={value} type="button" aria-pressed={view === value} onClick={() => changeResultView(value)}>{text[value]}</button>)}</nav>
      <div className="sa-review-toolbar"><label>{text.stageFilter}<select value={stageFilter} onChange={e => {setReport(undefined); setStageFilter(e.target.value); setResultPage({ limit: resultPage.limit });}}>
        {Object.entries(stageLabels).map(([k,v]) => <option key={k} value={k}>{text[v]}</option>)}</select></label>
        {view !== "articles" && <label>{text.outcomeFilter}<select value={decisionFilter} onChange={e => {setReport(undefined); setDecisionFilter(e.target.value); setResultPage({ limit: resultPage.limit });}}>
          {Object.entries(outcomeLabels).map(([k,v]) => <option key={k} value={k}>{text[v]}</option>)}</select></label>}
        <label>{t($=>$.saResearch.issueFilter)}<select value={issueFilter} onChange={e=>{setIssueFilter(e.target.value);setResultPage({limit:resultPage.limit});}}>
          <option value="all">{text.allStates}</option>{Object.keys(report?.issue_counts ?? {}).sort().map(key=>{
            const name=key.startsWith("http_") ? "HTTP "+key.slice(5) : text[outcomeLabels[key as keyof typeof outcomeLabels]] ?? text[reasonLabels[key as keyof typeof reasonLabels]] ?? reviewCode(key,text);
            return <option key={key} value={key}>{name===text.unknown ? key : name} ({report?.issue_counts?.[key]})</option>;
          })}</select></label>
        <label>{t($=>$.saResearch.pageSize)}<select value={resultPage.limit} onChange={e=>setResultPage({limit:Number(e.target.value)})}>
          {[5,20,50,100].map(n=><option key={n} value={n}>{n}</option>)}</select></label>
        {report?.pagination && <output>{text.matches}: {report.pagination.total}</output>}</div>
      <div className="sa-review-toolbar">
        <Button size="compact" icon={<ListChecks size={15}/>} disabled={locked || !report?.rows?.length} onClick={() => markRows(report?.rows ?? [])}>{text.selectPage}</Button>
        <Button size="compact" icon={<CheckCheck size={15}/>} disabled={locked || !report?.snapshot_id || !report.pagination?.total}
          onClick={() => void markMatches()}>{text.selectMatches} ({report?.pagination?.total ?? 0})</Button>
        <IconButton label={text.clearSelection} icon={<ListX size={16}/>} disabled={locked || !marked.size} onClick={() => setMarked(new Map())}/>
        <span>{text.selected}: {marked.size}</span>
        <Button size="compact" icon={<ArrowRight size={15}/>} disabled={locked || !marked.size || !!report?.execution?.running}
          onClick={selectMarkedArticles}>{text.newArticleScope}</Button></div>
      {imageFailure ? <p role="alert">
        {batchReasonText === text.unknown ? text.imageStorageFailure : batchReasonText} <small>{batchReason}</small>
      </p> : report?.execution?.state === "interrupted" && (!manualRecovery || batchReason || report.execution.failure) && <div role="alert" className="sa-review-notice">
        {batchReason ? <p><strong>{text.failureCause}: </strong>{batchReasonText !== text.unknown && batchReasonText} <code>{batchReason}</code></p>
          : !report.execution.failure && <p>{text.noBatchCause}</p>}
        <FailureNotice failure={report.execution.failure} />
      </div>}
      {report?.execution?.read_only && <p role="status">{text.archivedBatch}</p>}
      {progress && <div className="sa-review-stages">
        {([[text.readProgress, progress.readings_saved, progress.readings_total], [text.progress, progress.completed, progress.total]] as const)
          .map(([label, done, total]) => done != null && total != null && <label key={label}>
            <span>{label}</span><strong>{done} / {total}</strong>
            <progress aria-label={label} value={done} max={Math.max(total, 1)} />
          </label>)}
      </div>}
      {report?.execution?.scheduler && <dl className="sa-review-usage">{([
        ["in_flight", "inFlight"], ["queued_articles", "queuedArticles"], ["queued_comparisons", "queuedComparisons"],
      ] as const).map(([key, label]) => <div key={key}><dt>{text[label]}</dt><dd>{report.execution!.scheduler![key] ?? text.unknown}</dd></div>)}</dl>}
      {report?.execution && <SAReviewActivity report={report} live={report.execution.running && !manualRecovery && !report.execution.read_only && !error && !resultPage.offset} />}
      {!!report?.execution?.admission_blocks?.length && <div role="alert">
        {report.execution.admission_blocks.map(code => <p key={code}>{reviewCode(code, text)} <small>{code}</small></p>)}
        <p>{text.admissionRetryHint}</p>
      </div>}
      {!!report?.transport?.exhausted_units && <p role="alert">{text.transportRetryExhausted}: {report.transport.exhausted_units}</p>}
      <div className="sa-review-toolbar">
        {!report?.execution?.read_only && resumableState && <>{mayNeedAcknowledgement && <label className="sa-review-check"><input type="checkbox" disabled={busy} checked={ack} onChange={e => setAckBatch(e.target.checked ? batchId : undefined)} />{text.acknowledge}</label>}
          <Button disabled={!canContinue || mayNeedAcknowledgement && !ack} icon={<Play size={16} />}
             onClick={resume}>{text.resume}</Button></>}
        <Button disabled={locked || manualRecovery || !!report?.execution?.read_only || !cap?.can_write || report?.execution?.state !== "ready"}
          icon={<Pause size={16} />} onClick={() => void command(async () => { await stopSAArticleReview(batchId, reviewRequestId()); setRefresh(v => v + 1); })}>{text.stop}</Button>
        <Button disabled={locked || manualRecovery || !!report?.execution?.read_only || !cap?.can_write || !report?.execution || ["completed", "completed_with_exceptions", "cancelled", "stopped"].includes(report.execution.state)} icon={<Square size={16} />} onClick={() => void command(async () => { await cancelSAArticleReview(batchId, reviewRequestId()); setRefresh(v => v + 1); })}>{text.cancel}</Button>
      </div>
      {view === "exceptions" && <>
        {report?.status === "ok" && report.pagination?.total === 0 && <p>{text.noStageExceptions}</p>}
        {resultRows}
      </>}
      <details key={batchId} className="sa-review-diagnostics"><summary>{text.progressDetails}</summary>
      <p className="sa-review-meta">{batchId}</p>
      <dl className="sa-review-usage">{([["input_tokens", "inputUsed"], ["output_tokens", "outputUsed"], ["reserved_input_tokens", "inputReserved"], ["reserved_output_tokens", "outputReserved"], ["calls", "callsUsed"]] as const).map(([key, label]) => <div key={key}><dt>{text[label]}</dt><dd>{report?.usage?.[key] ?? text.unknown}</dd></div>)}</dl>
      {report?.execution?.scheduler && <dl className="sa-review-usage">
        {([["capacity", "concurrency"], ["observed_account_capacity", "observedCapacity"],
          ["waiting_for_budget", "waitingForBudget"]] as const).map(([key, label]) =>
          <div key={key}><dt>{text[label]}</dt><dd>{report.execution!.scheduler![key] ?? text.unknown}</dd></div>)}
      </dl>}
      {!!report?.execution?.scheduler?.waiting_for_budget && <p>{text.reservationWait}</p>}
      {!!report?.execution?.admission_retry?.reason_codes.length && <p>{text.admissionRetryRecorded}: {report.execution.admission_retry.at}
        {report.execution.admission_retry.reason_codes.map(code => <span key={code}> {reviewCode(code, text)}</span>)}</p>}
      {report?.execution?.progress && <dl className="sa-review-usage">
        <div><dt>{text.dependencyPending}</dt><dd>{report.execution.progress.dependency_pending}</dd></div>
        <div><dt>{text.transportPendingCount}</dt><dd>{report.execution.progress.transport_pending}</dd></div>
      </dl>}
      {report?.transport && <dl className="sa-review-usage">
        {([["physical_calls", "transportCalls"], ["retries", "transportRetries"], ["http_429", "transport429"],
          ["overload_rejections", "transportOverload"], ["rate_retries", "rateRetries"], ["overload_retries", "overloadRetries"],
          ["wait_seconds", "transportWait"], ["queue_seconds", "queueSeconds"], ["inference_seconds", "inferenceSeconds"],
          ["answer_responses", "modelResponses"]] as const).map(([key, label]) =>
          <div key={key}><dt>{text[label]}</dt><dd>{report.transport![key] == null ? text.unknown : Math.round(report.transport![key]! * 10) / 10}</dd></div>)}
      </dl>}
      {report?.transport_retry && <RetrySummary policy={report.transport_retry} />}
      {report?.request_timeout_s && <p>{text.requestTimeout}: {report.request_timeout_s} {text.waitSeconds}</p>}
      {!!report?.transport?.unmeasured_stages && <p>{text.transportPartial}: {report.transport.unmeasured_stages}</p>}
      {report?.price_estimate?.amount_usd != null && <p>{text.dollars}: {report.price_estimate.amount_usd} · {report.price_estimate.as_of} · {report.price_estimate.source} · {report.price_estimate.method}</p>}
      </details>
      {report?.status === "unavailable" && <p role="alert">{text.pageGap} <Button onClick={() => setResultPage({ ...resultPage, limit: 1, snapshot_id: report.snapshot_id ?? undefined })}>{text.smaller}</Button></p>}
      {view !== "exceptions" && resultRows}
      <nav className="sa-review-toolbar"><IconButton label={text.previous} icon={<ArrowLeft size={16} />} disabled={!resultPage.offset} onClick={() => setResultPage({ offset: Math.max(0, (resultPage.offset ?? 0) - (resultPage.limit ?? 5)), limit: resultPage.limit, snapshot_id: report?.snapshot_id ?? undefined })} />
        <IconButton label={text.next} icon={<ArrowRight size={16} />} disabled={report?.pagination?.next_offset == null} onClick={() => setResultPage({ offset: report!.pagination!.next_offset!, limit: resultPage.limit, snapshot_id: report?.snapshot_id ?? undefined })} />
      </nav>
    </section>}
    {evidenceId && <SAReviewDetail title={text.evidence} onClose={() => setEvidenceId(undefined)}>
      <SAReviewEvidence decisionId={evidenceId} onClose={() => setEvidenceId(undefined)} />
    </SAReviewDetail>}
    {batchId && completionUnit && <SAReviewDetail title={text.answerAttempts} onClose={() => setCompletionUnit(undefined)}>
      <SAReviewCompletion batchId={batchId} unitId={completionUnit} canTranslate={cap?.can_spend} onClose={() => setCompletionUnit(undefined)} />
    </SAReviewDetail>}
    <ConfirmDialog open={confirmStart} title={text.confirmStartTitle} confirmLabel={text.confirmStart} tone="primary"
      consequence={<div className="sa-review-start-consequence">
        <p>{pre?.route.model} · {pre?.route.effort} · {reviewChannel(pre?.route.adapter, text)}</p>
        {startCommand.current?.policy.allow_unchecked_model && <p>{text.probeOptional}</p>}
        {pre && <p>{text.plannedCalls}: {t(($) => $.saReview.callBreakdown, { total: pre.total_calls, readings: pre.article_calls, comparisons: pre.comparison_calls })}</p>}
        <p>{text.callsWithRepairs}: {plannedCallLimit}</p>
        <RetrySummary policy={pre?.transport_retry} enabled={startCommand.current?.policy.transport_retry_enabled ?? false}
          applicable={!!pre && ["openai_api", "anthropic_api"].includes(pre.route.adapter)} />
        <p>{text.repairRounds}: {startCommand.current?.policy.completion?.max_repairs ?? 0}</p>
        <p>{text.concurrency}: {startCommand.current?.policy.api_concurrency ?? 1}</p>
        <p>{text.requestTimeout}: {pre?.route.timeout_s} {text.waitSeconds}</p>
      </div>}
      onCancel={() => { setConfirmStart(false); startCommand.current = undefined; }}
      onConfirm={() => { setConfirmStart(false); void start(); }} />
  </div></div>, document.body);
}
