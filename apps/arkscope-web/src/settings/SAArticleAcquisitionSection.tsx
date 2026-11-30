import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { RefreshCw, RotateCcw, Save, Undo2 } from "lucide-react";
import { getSAArticleAcquisitionSettings, putSAArticleAcquisitionSettings, getSABodyRecoveryStatus, getSACommentRepairStatus,
  type SAArticleAcquisitionValues, type SAArticleAcquisitionView, type SABodyRecoveryStatus, type SACommentRepairStatus } from "../api";
import { IconButton } from "../ui/Button";
import { CLEAR_SETTINGS_NAVIGATION_GUARD, type SettingsNavigationGuardReporter } from "./settingsNavigationGuard";

type Draft = Omit<SAArticleAcquisitionValues, "max_articles_per_job" | "body_lookback_days" | "body_max_failures_per_item" | "body_retry_delay_seconds" | "comment_max_article_age_days" | "comment_recent_scan_seconds" | "comment_large_thread_count" | "quick_sync_budget_seconds" | "comment_repair_interval_seconds" | "comment_repair_budget_seconds" | "comment_repair_backoff_after" | "comment_repair_backoff_seconds" | "comment_repair_backoff_max_seconds" | "comment_repair_no_progress_seconds"> & {
  max_articles_per_job: string; body_lookback_days: string;
  body_max_failures_per_item: string; body_retry_delay_seconds: string;
  comment_max_article_age_days: string;
  comment_recent_scan_seconds: string;
  comment_large_thread_count: string; quick_sync_budget_seconds: string;
  comment_repair_interval_seconds: string; comment_repair_budget_seconds: string;
  comment_repair_no_progress_seconds: string;
  comment_repair_backoff_after: string; comment_repair_backoff_seconds: string; comment_repair_backoff_max_seconds: string;
};
const draftOf = (v: SAArticleAcquisitionValues): Draft => ({ ...v,
  max_articles_per_job: String(v.max_articles_per_job), body_lookback_days: String(v.body_lookback_days),
  body_max_failures_per_item: String(v.body_max_failures_per_item), body_retry_delay_seconds: String(v.body_retry_delay_seconds),
  comment_max_article_age_days: String(v.comment_max_article_age_days),
  comment_recent_scan_seconds: String(v.comment_recent_scan_seconds),
  comment_large_thread_count: String(v.comment_large_thread_count), quick_sync_budget_seconds: String(v.quick_sync_budget_seconds),
  comment_repair_interval_seconds: String(v.comment_repair_interval_seconds), comment_repair_budget_seconds: String(v.comment_repair_budget_seconds),
  comment_repair_no_progress_seconds: String(v.comment_repair_no_progress_seconds),
  comment_repair_backoff_after: String(v.comment_repair_backoff_after), comment_repair_backoff_seconds: String(v.comment_repair_backoff_seconds),
  comment_repair_backoff_max_seconds: String(v.comment_repair_backoff_max_seconds) });
function valuesOf(draft: Draft): SAArticleAcquisitionValues | null {
  const integer = (s: string) => /^(0|[1-9]\d*)$/.test(s) && Number.isSafeInteger(Number(s));
  const positive = (s: string, max: number) => integer(s) && Number(s) >= 1 && Number(s) <= max;
  const noProgress = Number(draft.comment_repair_no_progress_seconds);
  const time = (s: string) => s.length === 5 && /^([01][0-9]|2[0-3]):[0-5][0-9]$/.test(s);
  if (!integer(draft.max_articles_per_job) || !integer(draft.body_lookback_days) || !integer(draft.body_max_failures_per_item)
    || !integer(draft.body_retry_delay_seconds) || Number(draft.body_retry_delay_seconds) < 1 || Number(draft.body_retry_delay_seconds) > 86400
    || !integer(draft.comment_max_article_age_days) || Number(draft.comment_max_article_age_days) > 3650
    || !integer(draft.comment_recent_scan_seconds)
    || !integer(draft.comment_large_thread_count) || !integer(draft.quick_sync_budget_seconds)
    || !integer(draft.comment_repair_interval_seconds) || !integer(draft.comment_repair_budget_seconds)
    || !integer(draft.comment_repair_no_progress_seconds) || (noProgress !== 0 && (noProgress < 30 || noProgress > 3600))
    || !positive(draft.comment_repair_backoff_after, 100) || !positive(draft.comment_repair_backoff_seconds, 604800)
    || !positive(draft.comment_repair_backoff_max_seconds, 604800)
    || Number(draft.comment_repair_backoff_max_seconds) < Number(draft.comment_repair_backoff_seconds)
    || !time(draft.comment_repair_window_start) || !time(draft.comment_repair_window_end)) return null;
  return { ...draft, max_articles_per_job: Number(draft.max_articles_per_job), body_lookback_days: Number(draft.body_lookback_days),
    body_max_failures_per_item: Number(draft.body_max_failures_per_item), body_retry_delay_seconds: Number(draft.body_retry_delay_seconds),
    comment_max_article_age_days: Number(draft.comment_max_article_age_days),
    comment_recent_scan_seconds: Number(draft.comment_recent_scan_seconds),
    comment_large_thread_count: Number(draft.comment_large_thread_count), quick_sync_budget_seconds: Number(draft.quick_sync_budget_seconds),
    comment_repair_interval_seconds: Number(draft.comment_repair_interval_seconds), comment_repair_budget_seconds: Number(draft.comment_repair_budget_seconds),
    comment_repair_no_progress_seconds: noProgress,
    comment_repair_backoff_after: Number(draft.comment_repair_backoff_after), comment_repair_backoff_seconds: Number(draft.comment_repair_backoff_seconds),
    comment_repair_backoff_max_seconds: Number(draft.comment_repair_backoff_max_seconds) };
}

function durationText(raw: string | undefined, locale: string) {
  if (!raw || !/^[1-9]\d*$/.test(raw) || !Number.isSafeInteger(Number(raw))) return "";
  const seconds = Number(raw);
  const display = { style: "unit", unitDisplay: "long" } as const;
  const parts = [[Math.floor(seconds / 3600), "hour"], [Math.floor(seconds % 3600 / 60), "minute"],
    [seconds % 60, "second"]] as const;
  return parts.filter(([amount]) => amount > 0).map(([amount, unit]) =>
    new Intl.NumberFormat(locale, { ...display, unit }).format(amount)).join(" ");
}

export function SAArticleAcquisitionSection({ onNavigationGuardChange }: { onNavigationGuardChange?: SettingsNavigationGuardReporter }) {
  const { t, i18n } = useTranslation("settings");
  const timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const [view, setView] = useState<SAArticleAcquisitionView | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [job, setJob] = useState<SABodyRecoveryStatus | null>(null);
  const [repair, setRepair] = useState<SACommentRepairStatus | null>(null);
  const [repairError, setRepairError] = useState(false);
  const [readError, setReadError] = useState(false), [jobError, setJobError] = useState(false), [saveError, setSaveError] = useState(false);
  const [busy, setBusy] = useState(false);
  const mounted = useRef(true);
  const repairRead = useRef<Promise<void> | null>(null);
  const readRepair = useCallback((): Promise<void> => {
    if (repairRead.current) return repairRead.current;
    const request = getSACommentRepairStatus().then(value => {
      if (mounted.current) { setRepair(value); setRepairError(false); }
    }).catch(() => {
      if (mounted.current) { setRepair(null); setRepairError(true); }
    }).finally(() => {
      if (repairRead.current === request) repairRead.current = null;
    });
    repairRead.current = request;
    return request;
  }, []);
  const dirty = draft !== null;
  useEffect(() => {
    mounted.current = true;
    getSAArticleAcquisitionSettings().then(v => { if (mounted.current) setView(v); }).catch(() => { if (mounted.current) setReadError(true); });
    getSABodyRecoveryStatus().then(v => { if (mounted.current) setJob(v); }).catch(() => { if (mounted.current) setJobError(true); });
    return () => { mounted.current = false; };
  }, []);
  useEffect(() => {
    const read = () => { if (document.visibilityState !== "hidden") void readRepair(); };
    read();
    const timer = window.setInterval(read, 60_000);
    window.addEventListener("focus", read);
    document.addEventListener("visibilitychange", read);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener("focus", read);
      document.removeEventListener("visibilitychange", read);
    };
  }, [readRepair]);
  useEffect(() => {
    onNavigationGuardChange?.({ dirty, busy, reason: busy ? t(($) => $.dataSources.guard.busy) : dirty ? t(($) => $.dataSources.guard.dirty) : null });
  }, [dirty, busy, onNavigationGuardChange, t]);
  useEffect(() => () => onNavigationGuardChange?.(CLEAR_SETTINGS_NAVIGATION_GUARD), [onNavigationGuardChange]);
  const current = draft ?? (view?.values ? draftOf(view.values) : null);
  const values = current ? valuesOf(current) : null;
  const age = current?.comment_max_article_age_days;
  const ageInRange = age && /^[1-9]\d*$/.test(age) && Number(age) <= 3650;
  const interval = durationText(current?.comment_repair_interval_seconds, i18n.language);
  const budget = durationText(current?.comment_repair_budget_seconds, i18n.language);
  async function save() {
    if (!values || busy || !dirty) return;
    setBusy(true); setSaveError(false);
    try {
      const next = await putSAArticleAcquisitionSettings(values);
      if (mounted.current) { setView(next); setDraft(null); }
    } catch { if (mounted.current) setSaveError(true); }
    finally { if (mounted.current) setBusy(false); }
  }
  async function reload() {
    if (dirty || busy) return;
    setBusy(true);
    const results = await Promise.allSettled([getSAArticleAcquisitionSettings(), getSABodyRecoveryStatus(), readRepair()]);
    if (!mounted.current) return;
    const [settings, progress] = results;
    setReadError(settings.status !== "fulfilled");
    setView(settings.status === "fulfilled" ? settings.value : null);
    setJobError(progress.status !== "fulfilled");
    setJob(progress.status === "fulfilled" ? progress.value : null);
    setBusy(false);
  }
  const counts = job?.counts;
  const nextTime = job?.next_eligible_at ? new Date(job.next_eligible_at) : null;
  const states: Record<SABodyRecoveryStatus["state"], string> = {
    not_started: t(($) => $.dataSources.articles.states.not_started), pending: t(($) => $.dataSources.articles.states.pending),
    running: t(($) => $.dataSources.articles.states.running), waiting: t(($) => $.dataSources.articles.states.waiting),
    paused: t(($) => $.dataSources.articles.states.paused), cancelling: t(($) => $.dataSources.articles.states.cancelling),
    cancelled: t(($) => $.dataSources.articles.states.cancelled), partial: t(($) => $.dataSources.articles.states.partial),
    complete: t(($) => $.dataSources.articles.states.complete),
  };
  return <section className="sa-article-settings" aria-labelledby="sa-article-settings-title">
    <div className="settings-section-head">
      <h4 id="sa-article-settings-title">{t(($) => $.dataSources.articles.title)}</h4>
      <div className="data-route-actions">
        <IconButton label={t(($) => $.dataSources.articles.refresh)} icon={<RefreshCw size={16} />} disabled={dirty || busy} onClick={() => void reload()} />
        <IconButton label={t(($) => $.dataSources.articles.save)} icon={<Save size={16} />} disabled={!dirty || !values || busy} onClick={() => void save()} />
        <IconButton label={t(($) => $.dataSources.articles.undo)} icon={<Undo2 size={16} />} disabled={!dirty || busy} onClick={() => { setDraft(null); setSaveError(false); }} />
        <IconButton label={t(($) => $.dataSources.articles.defaults)} icon={<RotateCcw size={16} />} disabled={!view || busy} onClick={() => view && setDraft(draftOf(view.defaults))} />
      </div>
    </div>
    {readError ? <p role="alert">{t(($) => $.dataSources.articles.unavailable)}</p> : !view ? <p>{t(($) => $.dataSources.loading)}</p> : <>
      {view.error_code ? <p role="alert" className="refresh-err tiny">{t(($) => $.dataSources.articles.invalidSaved)}</p> : null}
      <fieldset className="ui-inline-form sa-article-fields sa-article-group" disabled={busy || !current}>
        <legend>{t(($) => $.dataSources.articles.bodyGroup)}</legend>
        <label>{t(($) => $.dataSources.articles.limit)}
          <input type="number" min={0} max={Number.MAX_SAFE_INTEGER} step={1} inputMode="numeric" value={current?.max_articles_per_job ?? ""}
            aria-label={t(($) => $.dataSources.articles.limit)} onChange={e => current && setDraft({ ...current, max_articles_per_job: e.target.value })} />
        </label>
        <label>{t(($) => $.dataSources.articles.age)}
          <input type="number" min={0} max={Number.MAX_SAFE_INTEGER} step={1} inputMode="numeric" value={current?.body_lookback_days ?? ""}
            aria-label={t(($) => $.dataSources.articles.age)} aria-describedby="sa-body-age-note" onChange={e => current && setDraft({ ...current, body_lookback_days: e.target.value })} />
          <small id="sa-body-age-note">{t(($) => $.dataSources.articles.bodyAgeNote)}</small>
        </label>
        <label>{t(($) => $.dataSources.articles.bodyScope)}
          <select value={current?.body_scope ?? ""} aria-label={t(($) => $.dataSources.articles.bodyScope)} onChange={e => current && setDraft({ ...current, body_scope: e.target.value as Draft["body_scope"] })}>
            {!current ? <option value="" /> : null}
            <option value="all_retained">{t(($) => $.dataSources.articles.allRetained)}</option><option value="current">{t(($) => $.dataSources.articles.current)}</option>
          </select>
        </label>
        <label>{t(($) => $.dataSources.articles.failureLimit)}
          <input type="number" min={0} max={Number.MAX_SAFE_INTEGER} step={1} inputMode="numeric" value={current?.body_max_failures_per_item ?? ""}
            aria-label={t(($) => $.dataSources.articles.failureLimit)} onChange={e => current && setDraft({ ...current, body_max_failures_per_item: e.target.value })} />
        </label>
        <label>{t(($) => $.dataSources.articles.retryDelay)}
          <input type="number" min={1} max={86400} step={1} inputMode="numeric" value={current?.body_retry_delay_seconds ?? ""}
            aria-label={t(($) => $.dataSources.articles.retryDelay)} onChange={e => current && setDraft({ ...current, body_retry_delay_seconds: e.target.value })} />
        </label>
      </fieldset>
      <fieldset className="ui-inline-form sa-article-fields sa-article-group" disabled={busy || !current}>
        <legend>{t(($) => $.dataSources.articles.routineGroup)}</legend>
        <label>{t(($) => $.dataSources.articles.commentScope)}
          <select value={current?.comment_scope ?? ""} aria-label={t(($) => $.dataSources.articles.commentScope)} aria-describedby="sa-comment-scope-note" onChange={e => current && setDraft({ ...current, comment_scope: e.target.value as Draft["comment_scope"] })}>
            {!current ? <option value="" /> : null}
            <option value="current">{t(($) => $.dataSources.articles.current)}</option><option value="tracked">{t(($) => $.dataSources.articles.tracked)}</option>
            <option value="alpha_picks_only">{t(($) => $.dataSources.articles.alphaPicksOnly)}</option>
          </select>
          <small id="sa-comment-scope-note">{current?.comment_scope === "alpha_picks_only"
            ? t(($) => $.dataSources.articles.alphaPicksOnlyNote) : t(($) => $.dataSources.articles.commentScopeNote)}</small>
        </label>
        <label>{t(($) => $.dataSources.articles.commentMaxArticleAge)}
          <input type="number" min={0} max={3650} step={1} inputMode="numeric" value={current?.comment_max_article_age_days ?? ""}
            aria-label={t(($) => $.dataSources.articles.commentMaxArticleAge)} aria-describedby="sa-comment-age-note" onChange={e => current && setDraft({ ...current, comment_max_article_age_days: e.target.value })} />
          <small id="sa-comment-age-note">{age === "0" ? t(($) => $.dataSources.articles.commentAgeUnlimited)
            : ageInRange ? t(($) => $.dataSources.articles.commentAgeRange, { last: Number(age), next: Number(age) + 1 }) : null}</small>
        </label>
        <label>{t(($) => $.dataSources.articles.commentBudget)}
          <input type="number" min={0} max={Number.MAX_SAFE_INTEGER} step={1} inputMode="numeric" value={current?.comment_recent_scan_seconds ?? ""}
            aria-label={t(($) => $.dataSources.articles.commentBudget)} onChange={e => current && setDraft({ ...current, comment_recent_scan_seconds: e.target.value })} />
        </label>
        <label>{t(($) => $.dataSources.articles.largeThreadCount)}
          <input type="number" min={0} max={Number.MAX_SAFE_INTEGER} step={1} inputMode="numeric" value={current?.comment_large_thread_count ?? ""}
            aria-label={t(($) => $.dataSources.articles.largeThreadCount)} aria-describedby="sa-large-thread-note" onChange={e => current && setDraft({ ...current, comment_large_thread_count: e.target.value })} />
          <small id="sa-large-thread-note">{t(($) => $.dataSources.articles.largeThreadNote)}</small>
        </label>
        <label>{t(($) => $.dataSources.articles.quickSyncBudget)}
          <input type="number" min={0} max={Number.MAX_SAFE_INTEGER} step={1} inputMode="numeric" value={current?.quick_sync_budget_seconds ?? ""}
            aria-label={t(($) => $.dataSources.articles.quickSyncBudget)} onChange={e => current && setDraft({ ...current, quick_sync_budget_seconds: e.target.value })} />
        </label>
      </fieldset>
      <fieldset className="ui-inline-form sa-article-fields sa-article-group" disabled={busy || !current}>
        <legend>{t(($) => $.dataSources.articles.repairGroup)}</legend>
        <label>{t(($) => $.dataSources.articles.commentRepairInterval)}
          <input type="number" min={0} max={Number.MAX_SAFE_INTEGER} step={1} inputMode="numeric" value={current?.comment_repair_interval_seconds ?? ""}
            aria-label={t(($) => $.dataSources.articles.commentRepairInterval)} aria-describedby="sa-comment-interval-note" onChange={e => current && setDraft({ ...current, comment_repair_interval_seconds: e.target.value })} />
          <small id="sa-comment-interval-note">{current?.comment_repair_interval_seconds === "0" ? t(($) => $.dataSources.articles.repairIntervalOff)
            : interval ? t(($) => $.dataSources.articles.repairIntervalValue, { duration: interval }) : null}</small>
        </label>
        <label>{t(($) => $.dataSources.articles.commentRepairBudget)}
          <input type="number" min={0} max={Number.MAX_SAFE_INTEGER} step={1} inputMode="numeric" value={current?.comment_repair_budget_seconds ?? ""}
            aria-label={t(($) => $.dataSources.articles.commentRepairBudget)} aria-describedby="sa-comment-budget-note" onChange={e => current && setDraft({ ...current, comment_repair_budget_seconds: e.target.value })} />
          <small id="sa-comment-budget-note">{current?.comment_repair_budget_seconds === "0" ? t(($) => $.dataSources.articles.repairBudgetManual)
            : budget ? t(($) => $.dataSources.articles.repairBudgetValue, { duration: budget }) : null}</small>
        </label>
        <label>{t(($) => $.dataSources.articles.commentRepairNoProgress)}
          <input type="number" min={0} max={3600} step={1} inputMode="numeric" value={current?.comment_repair_no_progress_seconds ?? ""}
            aria-label={t(($) => $.dataSources.articles.commentRepairNoProgress)} onChange={e => current && setDraft({ ...current, comment_repair_no_progress_seconds: e.target.value })} />
        </label>
        <label>{t(($) => $.dataSources.articles.commentRepairBackoffAfter)}
          <input type="number" min={1} max={100} step={1} inputMode="numeric" value={current?.comment_repair_backoff_after ?? ""}
            aria-label={t(($) => $.dataSources.articles.commentRepairBackoffAfter)} onChange={e => current && setDraft({ ...current, comment_repair_backoff_after: e.target.value })} />
        </label>
        <label>{t(($) => $.dataSources.articles.commentRepairBackoff)}
          <input type="number" min={1} max={604800} step={1} inputMode="numeric" value={current?.comment_repair_backoff_seconds ?? ""}
            aria-label={t(($) => $.dataSources.articles.commentRepairBackoff)} aria-describedby="sa-first-pause-note" onChange={e => current && setDraft({ ...current, comment_repair_backoff_seconds: e.target.value })} />
          <small id="sa-first-pause-note">{durationText(current?.comment_repair_backoff_seconds, i18n.language)}</small>
        </label>
        <label>{t(($) => $.dataSources.articles.commentRepairBackoffMax)}
          <input type="number" min={1} max={604800} step={1} inputMode="numeric" value={current?.comment_repair_backoff_max_seconds ?? ""}
            aria-label={t(($) => $.dataSources.articles.commentRepairBackoffMax)} aria-describedby="sa-max-pause-note" onChange={e => current && setDraft({ ...current, comment_repair_backoff_max_seconds: e.target.value })} />
          <small id="sa-max-pause-note">{durationText(current?.comment_repair_backoff_max_seconds, i18n.language)}</small>
        </label>
        <label>{t(($) => $.dataSources.articles.commentRepairWindowStart)}
          <input type="time" step={60} value={current?.comment_repair_window_start ?? ""}
            aria-label={t(($) => $.dataSources.articles.commentRepairWindowStart)} aria-describedby="sa-comment-repair-timezone"
            onChange={e => current && setDraft({ ...current, comment_repair_window_start: e.target.value })} />
          <span id="sa-comment-repair-timezone">{t(($) => $.dataSources.articles.commentRepairTimezone, { timezone })}</span>
        </label>
        <label>{t(($) => $.dataSources.articles.commentRepairWindowEnd)}
          <input type="time" step={60} value={current?.comment_repair_window_end ?? ""}
            aria-label={t(($) => $.dataSources.articles.commentRepairWindowEnd)} aria-describedby="sa-comment-repair-timezone"
            onChange={e => current && setDraft({ ...current, comment_repair_window_end: e.target.value })} />
        </label>
      </fieldset>
    </>}
    {saveError ? <p role="alert" className="refresh-err tiny">{t(($) => $.dataSources.articles.saveError)}</p> : null}
    <div className="sa-body-progress" role="status">
      <strong>{t(($) => $.dataSources.articles.progress)}</strong>
      {jobError ? <span>{t(($) => $.dataSources.articles.progressUnavailable)}</span> : job ? <>
        <span>{states[job.state]}</span>
        {counts ? <>
          <span>{t(($) => $.dataSources.articles.counts, counts)}</span>
          <progress max={Math.max(1, counts.selected)} value={counts.saved + counts.skipped + counts.failed} aria-label={t(($) => $.dataSources.articles.progress)} />
        </> : null}
        {job.reason_code ? <code>{job.reason_code}</code> : null}
        {nextTime && Number.isFinite(nextTime.getTime()) ? <span>{t(($) => $.dataSources.articles.next, { time: nextTime.toLocaleString(i18n.language) })}</span> : null}
      </> : <span>{t(($) => $.dataSources.loading)}</span>}
    </div>
    <div className="sa-comment-repair-status" role="status" aria-label={t(($) => $.dataSources.articles.commentRepairProgress)}>
      <strong>{t(($) => $.dataSources.articles.commentRepairProgress)}</strong>
      {repairError ? <span>{t(($) => $.dataSources.articles.commentRepairUnavailable)}</span> : repair ? <>
        <span>{t(($) => $.dataSources.articles.commentRepairCounts, { pending: repair.pending_articles, cooling: repair.cooling_articles })}</span>
        <span>{t(($) => $.dataSources.articles.commentRepairArchived, { archived: repair.archived_articles })}</span>
        <span>{t(($) => $.dataSources.articles.commentRepairAgeExcluded, { excluded: repair.age_excluded_articles })}</span>
        {repair.next_eligible_at ? <span>{t(($) => $.dataSources.articles.next, { time: new Date(repair.next_eligible_at).toLocaleString(i18n.language) })}</span> : null}
        {repair.cooling.length ? <ul>
          {repair.cooling.map(article => <li key={article.article_id}>
            <code>{t(($) => $.dataSources.articles.commentRepairArticle, { id: article.article_id })}</code>
            <span>{t(($) => $.dataSources.articles.commentRepairCoolingUntil, { time: new Date(article.cooldown_until).toLocaleString(i18n.language) })}</span>
            <span>{article.consecutive_no_yield === 1
              ? t(($) => $.dataSources.articles.commentRepairNoYield_one, { count: article.consecutive_no_yield })
              : t(($) => $.dataSources.articles.commentRepairNoYield_other, { count: article.consecutive_no_yield })}</span>
          </li>)}
        </ul> : null}
        {repair.cooling_omitted > 0 ? <span>{repair.cooling_omitted === 1
          ? t(($) => $.dataSources.articles.commentRepairOmitted_one, { count: repair.cooling_omitted })
          : t(($) => $.dataSources.articles.commentRepairOmitted_other, { count: repair.cooling_omitted })}</span> : null}
      </> : <span>{t(($) => $.dataSources.loading)}</span>}
    </div>
  </section>;
}
