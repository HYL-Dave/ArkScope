import { useCallback, useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { ArrowLeft, ArrowRight, ChevronDown, ChevronRight, FileSearch, Pencil, RefreshCw, Search, ShieldCheck } from "lucide-react";
import { getSAArticleResearch, type ResearchTarget, type SAResearchOptions, type SAResearchPage, type SAResearchRow, type SAResearchSection, type SAUnavailableResearchRow } from "./api";
import { SAReviewDetail } from "./SAReviewDetail";
import { SAReviewEvidence } from "./SAReviewEvidence";
import { ArticleLink } from "./SASavedArticle";
import { SARelationshipCorrection } from "./SARelationshipCorrection";
import { useReviewText } from "./saReviewPresentation";
import { Button, IconButton } from "./ui/Button";
import type { ExploreT } from "./explore/explorePresentation";
import "./SAArticleResearchSections.css";

const PRIMARY: SAResearchSection[] = ["stock_analysis", "recent_background"];
type Selection = { kind: "evidence" | "correction"; row: SAResearchRow };

function sectionTitle(section: SAResearchSection, t: ExploreT): string {
  switch (section) {
    case "stock_analysis": return t(($) => $.saResearch.sections.stock_analysis);
    case "recent_background": return t(($) => $.saResearch.sections.recent_background);
    case "incidental": return t(($) => $.saResearch.sections.incidental);
  }
}

export function SAArticleResearchSections({ target }: { target: ResearchTarget }) {
  const key = JSON.stringify([target.level, target.target_key, target.identity_id, target.period_id]);
  return <ResearchSections key={key} target={target} />;
}

function ResearchSections({ target: initialTarget }: { target: ResearchTarget }) {
  const { t } = useTranslation("explore");
  const text = useReviewText();
  const [target] = useState(initialTarget);
  const [dates, setDates] = useState<Partial<Record<SAResearchSection, number>>>({});
  const [incidental, setIncidental] = useState(false);
  const [selection, setSelection] = useState<Selection>();
  const detailTitle = selection?.kind === "correction" ? text.humanTitle : text.evidence;
  const [revision, setRevision] = useState(0);
  const incidentalId = useId();
  const primaryId = useId();
  const recordDate = useCallback((section: SAResearchSection, value: number) => {
    setDates(previous => previous[section] === value ? previous : { ...previous, [section]: value });
  }, []);
  const ordered = [...PRIMARY].sort((a, b) => (dates[b] ?? 0) - (dates[a] ?? 0));
  return <div className="sa-research" aria-label={t(($) => $.saResearch.title)}>
    <nav className="sa-research-section-nav" aria-label={t(($) => $.saResearch.sectionNavigation)}>
      {ordered.map(section => <Button key={section} tone="ghost" aria-controls={`${primaryId}-${section}`} icon={<ChevronDown size={16} />}
        onClick={() => {
          const panel = document.getElementById(`${primaryId}-${section}`);
          panel?.scrollIntoView({ block: "start" });
          panel?.focus({ preventScroll: true });
        }}>{sectionTitle(section, t)}</Button>)}
    </nav>
    <div className="sa-research-primary">
      {ordered.map(section => <ResearchSection key={`${section}-${revision}`} anchorId={`${primaryId}-${section}`}
        target={target} section={section} onDate={recordDate} onSelect={setSelection} />)}
    </div>
    <div className="sa-research-incidental">
      <Button tone="ghost" aria-expanded={incidental} aria-controls={incidentalId}
        icon={incidental ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
        onClick={() => setIncidental(value => !value)}>{t(($) => $.saResearch.sections.incidental)}</Button>
      <div id={incidentalId} hidden={!incidental}>
        {incidental && <ResearchSection key={`incidental-${revision}`} target={target} section="incidental" onDate={recordDate} onSelect={setSelection} />}
      </div>
    </div>
    {selection && <SAReviewDetail title={detailTitle}
      onClose={() => setSelection(undefined)}>
      {selection.kind === "evidence" && selection.row.evidence_ref && <SAReviewEvidence
        decisionId={selection.row.evidence_ref.decision_id} onClose={() => setSelection(undefined)} />}
      {selection.kind === "correction" && <SARelationshipCorrection key={selection.row.relation_id}
        target={selection.row.target} articleId={selection.row.article_id} stockLinkId={selection.row.link_id}
        backgroundRelationId={selection.row.link_id == null ? selection.row.relation_id : undefined}
        decisionId={selection.row.evidence_ref?.decision_id} onClose={() => setSelection(undefined)}
        onDone={() => { setSelection(undefined); setRevision(value => value + 1); }} />}
    </SAReviewDetail>}
  </div>;
}

function firstPage(options: SAResearchOptions): SAResearchOptions {
  const { snapshot_id: _snapshot, ...rest } = options;
  return { ...rest, offset: 0 };
}

function ResearchSection({ target, section, anchorId, onDate, onSelect }: {
  target: ResearchTarget; section: SAResearchSection; anchorId?: string;
  onDate: (section: SAResearchSection, newest: number) => void;
  onSelect: (selection: Selection) => void;
}) {
  const { t } = useTranslation("explore");
  const reviewText = useReviewText();
  const headingId = useId();
  const [options, setOptions] = useState<SAResearchOptions>({ section, offset: 0, limit: 5 });
  const [history, setHistory] = useState<number[]>([]);
  const [q, setQ] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [page, setPage] = useState<SAResearchPage>();
  const [busy, setBusy] = useState(false);
  const [reload, setReload] = useState(0);
  const request = useRef(0);
  useEffect(() => {
    const id = ++request.current;
    setBusy(true);
    void getSAArticleResearch(target, options).then(value => {
      if (id !== request.current) return;
      setPage(value);
      // Section priority comes from the unfiltered first page, not the currently viewed page.
      if (value.status === "ok" && options.offset === 0 && !options.q && !options.published_from && !options.published_to) {
        const newest = Math.max(0, ...(value.rows ?? []).map(row => row.published_at ? Date.parse(row.published_at) || 0 : 0));
        onDate(section, newest);
      }
    }).catch(() => {
      if (id === request.current) setPage({ status: "unavailable" });
    }).finally(() => { if (id === request.current) setBusy(false); });
    return () => { request.current += 1; };
  }, [target, options, reload, section, onDate]);

  const title = sectionTitle(section, t);
  const tooLarge = page?.error_code === "sa_article_research_page_too_large";
  const stale = page?.error_code === "sa_article_research_snapshot_changed" || page?.error_code === "sa_article_research_snapshot_required";
  const limit = options.limit ?? 5;
  const pagination = page?.status === "ok" ? page.pagination : undefined;
  const reset = (next: SAResearchOptions) => { setHistory([]); setOptions(firstPage(next)); };
  const refresh = () => reset(options);
  return <section id={anchorId} tabIndex={-1} className="sa-research-section" data-research-section={section} aria-labelledby={headingId} aria-busy={busy}>
    <header className="sa-research-section-head">
      <h3 id={headingId}>{title}</h3>
      {pagination && <span>{pagination.total === 1 ? t(($) => $.saResearch.count_one, { count: pagination.total })
        : t(($) => $.saResearch.count_other, { count: pagination.total })}</span>}
      <IconButton label={t(($) => $.saResearch.refresh)} icon={<RefreshCw size={16} />} disabled={busy} onClick={refresh} />
    </header>
    {section === "stock_analysis" && page?.status === "ok" && page.focus_periods?.map(period =>
      <dl className="sa-research-focus-fields" key={period.period_id}>
        {(["entry_main", "latest_analysis", ...(period.state === "closed" ? ["exit_main"] : [])] as const).map(slot => {
          const value = period.articles[slot as keyof typeof period.articles];
          return <div key={slot}><dt>{slot === "entry_main" ? reviewText.entryMain : slot === "exit_main" ? reviewText.exitMain : reviewText.latestAnalysis}</dt>
            <dd>{value ? <><ArticleLink id={value.article_id} title={value.title}/><small>{value.article_id}</small></> : reviewText.mainMissing}</dd></div>;
        })}
      </dl>)}
    <form className="sa-research-filters" onSubmit={event => {
      event.preventDefault();
      reset({ section, offset: 0, limit, ...(q.trim() ? { q: q.trim() } : {}),
        ...(from ? { published_from: from } : {}), ...(to ? { published_to: to } : {}) });
    }}>
      <label className="sa-research-search">{t(($) => $.saResearch.search)}
        <input aria-label={t(($) => $.saResearch.search)} type="search" value={q} maxLength={200} onChange={event => setQ(event.target.value)} />
      </label>
      <label>{t(($) => $.saResearch.publishedFrom)}<input aria-label={t(($) => $.saResearch.publishedFrom)} type="date" value={from} max={to || undefined} onChange={event => setFrom(event.target.value)} /></label>
      <label>{t(($) => $.saResearch.publishedTo)}<input aria-label={t(($) => $.saResearch.publishedTo)} type="date" value={to} min={from || undefined} onChange={event => setTo(event.target.value)} /></label>
      <IconButton type="submit" label={t(($) => $.saResearch.search)} icon={<Search size={16} />} disabled={busy} />
    </form>
    {busy && <p role="status">{t(($) => $.saResearch.loading)}</p>}
    {page?.status === "unavailable" && <div role="alert" className="sa-research-error">
      <p>{tooLarge ? limit > 1 ? t(($) => $.saResearch.tooLarge) : t(($) => $.saResearch.singleRowTooLarge)
        : stale ? t(($) => $.saResearch.snapshotChanged) : t(($) => $.saResearch.unavailable)}</p>
      {tooLarge && limit > 1 ? <Button icon={<ArrowLeft size={16} />} disabled={busy} onClick={() => setOptions({ ...options,
        limit: Math.max(1, Math.floor(limit / 2)), ...(page.snapshot_id ? { snapshot_id: page.snapshot_id } : {}) })}>
        {t(($) => $.saResearch.smallerPage)}</Button>
        : !stale && !tooLarge && <Button icon={<RefreshCw size={16} />} disabled={busy} onClick={() => setReload(value => value + 1)}>{t(($) => $.saResearch.retry)}</Button>}
    </div>}
    {page?.status === "ok" && <div className="sa-research-rows">
      {!page.rows?.length && <p>{t(($) => $.saResearch.researchScopeEmpty)}</p>}
      {page.rows?.map(row => <ResearchArticle key={row.relation_id} row={row} onSelect={onSelect} busy={busy} />)}
    </div>}
    {(pagination?.total !== 0 || history.length > 0) && <nav className="sa-research-pagination" aria-label={title}>
      <IconButton label={t(($) => $.saResearch.previous)} icon={<ArrowLeft size={16} />} disabled={busy || !history.length}
        onClick={() => { setOptions({ ...options, offset: history[history.length - 1], snapshot_id: page?.snapshot_id ?? options.snapshot_id }); setHistory(previous => previous.slice(0, -1)); }} />
      <span aria-live="polite">{pagination ? t(($) => $.saResearch.page, {
        start: pagination.total ? pagination.offset + 1 : 0,
        end: pagination.offset + (page?.rows?.length ?? 0), total: pagination.total,
      }) : ""}</span>
      <IconButton label={t(($) => $.saResearch.next)} icon={<ArrowRight size={16} />} disabled={busy || pagination?.next_offset == null || !page?.snapshot_id}
        onClick={() => { setHistory(previous => [...previous, options.offset ?? 0]); setOptions({ ...options, offset: pagination!.next_offset!, snapshot_id: page!.snapshot_id! }); }} />
      <label>{t(($) => $.saResearch.pageSize)}<select aria-label={t(($) => $.saResearch.pageSize)} value={limit} disabled={busy}
        onChange={event => reset({ ...options, limit: Number(event.target.value) })}>
        {Array.from(new Set([1, 2, 5, 10, 20, limit])).sort((a, b) => a - b).map(size => <option key={size} value={size}>{size}</option>)}
      </select></label>
    </nav>}
  </section>;
}

function ResearchArticle({ row, onSelect, busy }: { row: SAResearchRow | SAUnavailableResearchRow; onSelect: (value: Selection) => void; busy: boolean }) {
  const { t } = useTranslation("explore");
  const reviewText = useReviewText();
  if (row.status === "unavailable") return <article className="sa-research-article">
    <div className="sa-research-article-head"><h4>{row.title}</h4>
      {row.published_at && <time dateTime={row.published_at}>{row.published_at}</time>}</div>
    <p role="status">{t(($) => $.saResearch.sourceVersionMismatch)}</p>
    <p className="sa-research-metadata">{row.article_id} / {row.relation_id}</p>
  </article>;
  const sources: Record<string, string> = {
    llm: t(($) => $.saResearch.sources.llm), user: t(($) => $.saResearch.sources.user), auto: t(($) => $.saResearch.sources.auto),
    provider: t(($) => $.saResearch.sources.provider), legacy: t(($) => $.saResearch.sources.legacy),
  };
  const scopes: Record<string, string> = {
    identity: t(($) => $.saResearch.scopes.identity), period: t(($) => $.saResearch.scopes.period),
    portfolio: t(($) => $.saResearch.scopes.portfolio), market: t(($) => $.saResearch.scopes.market), sector: t(($) => $.saResearch.scopes.sector),
  };
  const relationships: Record<string, string> = {
    substantive_update: t(($) => $.saResearch.relationships.substantive_update), background: t(($) => $.saResearch.relationships.background),
    incidental: t(($) => $.saResearch.relationships.incidental), entry: t(($) => $.saResearch.relationships.entry),
    exit: t(($) => $.saResearch.relationships.exit), update: t(($) => $.saResearch.relationships.update), related: t(($) => $.saResearch.relationships.related),
  };
  return <article className="sa-research-article">
    <div className="sa-research-article-head">
      <h4><ArticleLink id={row.article_id} title={row.title}/></h4>
      {row.published_at ? <time dateTime={row.published_at}>{row.published_at}</time> : <span>{t(($) => $.saResearch.unknownDate)}</span>}
    </div>
    <div className="sa-research-metadata">
      <span>{row.relationship === "analysis" ? reviewText.analysisNoAction : relationships[row.relationship] ?? row.relationship}</span>
      {row.focus_slots?.map(slot => <span key={slot}>{slot === "entry_main" ? reviewText.entryMain : slot === "exit_main" ? reviewText.exitMain : reviewText.latestAnalysis}</span>)}
      {row.article_type && <span>{row.article_type}</span>}
      <span>{sources[row.source] ?? t(($) => $.saResearch.sources.unknown)}</span>
      {row.human_protected && <span className="sa-research-protected"><ShieldCheck size={14} aria-hidden="true" />{t(($) => $.saResearch.humanProtected)}</span>}
    </div>
    <div className="sa-research-scope">{scopes[row.scope] ?? t(($) => $.saResearch.unknownScope)}: {row.target.target_key}
      {row.target.period_id && <> / {row.target.period_id}</>}</div>
    {row.reason && <p>{row.reason}</p>}
    {row.keypoints.length > 0 && <ul>{row.keypoints.map((point, index) => <li key={index}>{point}</li>)}</ul>}
    {row.conversion && row.conversion.review_status !== "unchanged" && <details>
      <summary>{row.conversion.review_status === "reviewed" ? reviewText.reviewedLink : row.conversion.review_status === "pending_content_review" ? reviewText.manualUnreviewed : reviewText.convertedUnreviewed}</summary>
      <p>{reviewText.conversionDiff}</p><pre className="sa-review-before">{JSON.stringify({
        before: JSON.parse(row.conversion.before_json), after: JSON.parse(row.conversion.after_json),
        migration_id: row.conversion.migration_id }, null, 2)}</pre>
    </details>}
    <div className="sa-research-actions">
      {row.evidence_ref && <IconButton label={t(($) => $.saResearch.evidence)} icon={<FileSearch size={16} />} disabled={busy}
        onClick={() => onSelect({ kind: "evidence", row })} />}
      <IconButton label={t(($) => $.saResearch.correct)} icon={<Pencil size={16} />} disabled={busy}
        onClick={() => onSelect({ kind: "correction", row })} />
    </div>
  </article>;
}
