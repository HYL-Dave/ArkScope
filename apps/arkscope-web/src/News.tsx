// 新聞·事件 surface — score-free browse/search over the LOCAL news corpus.
// Two sources, switched at the top of the toolbar:
//   • 市場新聞  — market providers via /news/feed (FTS5 tokenized-AND).
//   • Seeking Alpha — SA analysis articles + market-news via /sa/feed (local
//     sa_capture.db). Score-free. Read-only: no provider fetches.
// (Layer C-1: SA is a source/filter inside this surface, not a new page.)

import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import {
  apiBase, getNewsFeed, type NewsContentFilter, type NewsFeedItem, type NewsFeedResponse,
  getSAFeed, type SAArticleAssociation, type SAFeedEmptyReason, type SAFeedItem, type SAFeedResponse,
} from "./api";
import { CheckCheck, ListChecks, ListX, Newspaper, Search, Star, MessagesSquare } from "lucide-react";
import { Button, IconButton } from "./ui/Button";
import { ConfirmDialog } from "./ui/ConfirmDialog";
import { NewsSourceTitles } from "./NewsSourceTitles";
import { fromMarket, fromSA, sourceGroup, sourceKey, type SANewsRef } from "./saNewsSelection";
import { BookmarkedRows, groupLabel, NewsControls, useNewsList, type LibraryControls } from "./NewsLibrary";
import { ArticleLink, OriginalLink } from "./SASavedArticle";
import { saSourceUrl } from "./saSourceUrl";
import "./SAArticleResearchSections.css";
import { SAArticleReview } from "./SAArticleReview";
import { ExploreErrorNotice } from "./explore/ExploreErrorNotice";
import {
  captureExploreError,
  type ExploreErrorState,
  type ExploreT,
} from "./explore/explorePresentation";
import type { NavigationTarget } from "./shell/navigation";

const PAGE = 50;
const BULK_PAGE = 200;
const DAY_OPTIONS = [7, 30, 90, 365] as const;
const SA_DAY_OPTIONS = [...DAY_OPTIONS, 3650, 0] as const;
// Each desktop profile has its own storage; its sidecar port can change on restart.
const selectionKey = "arkscope.sa.news.selection:" + (window.arkscope ? "desktop" : apiBase);
const MASSIVE_SOURCE_ID = "polygon" as const;
const SOURCE_OPTIONS = ["auto", MASSIVE_SOURCE_ID, "finnhub", "ibkr"] as const;
const SA_CONTENT_OPTIONS = ["", "market_news", "alpha_picks", "other_analysis"] as const;

const NEWS_STORAGE_TARGET = {
  kind: "settings_section",
  section: "news_storage",
} as const satisfies NavigationTarget;

const DATA_SOURCES_TARGET = {
  kind: "settings_section",
  section: "data_sources",
} as const satisfies NavigationTarget;

type Mode = "market" | "sa";

function marketSourceLabel(source: string, t: ExploreT): string {
  return source === MASSIVE_SOURCE_ID ? t(($) => $.news.sources.massive) : source;
}

export function NewsView({
  onOpenTicker,
  developerMode,
  onNavigateTarget,
}: {
  onOpenTicker: (ticker: string) => void;
  developerMode: boolean;
  onNavigateTarget: (target: NavigationTarget) => void;
}) {
  const { t, i18n } = useTranslation("explore");
  const [mode, setMode] = useState<Mode>("market");
  const stars=useNewsList(selectionKey,false), basket=useNewsList(selectionKey+":basket",true), shortlist=basket.rows;
  const [library,setLibrary] = useState(false), [libraryQuery,setLibraryQuery]=useState(""), [group,setGroup]=useState("");
  const savedMatches=stars.rows.filter(s=>(!group || sourceGroup(s)===group) &&
    [s.title,s.ticker,s.provider,groupLabel(sourceGroup(s),t)].some(v=>v?.toLocaleLowerCase().includes(libraryQuery.trim().toLocaleLowerCase())));
  const [bulk,setBulk]=useState(false), [bulkError,setBulkError]=useState(false);
  const [confirmation,setConfirmation]=useState<{scope:string; count:number} | null>(null);
  const bulkButton=useRef<HTMLButtonElement>(null);
  const operation=useRef(0);
  const [reviewSeed,setReviewSeed] = useState<SANewsRef[] | null>(null);
  const articleRefs=shortlist.filter(r=>r.type==="article");
  const [qInput, setQInput] = useState("");
  const [q, setQ] = useState("");
  const [tickerInput, setTickerInput] = useState(""); // typed value
  const [ticker, setTicker] = useState("");           // applied filter (on Enter)
  const [source, setSource] = useState<string>("auto"); // market providers
  const [content, setContent] = useState<NewsContentFilter>("all");
  const [saType, setSaType] = useState<string>("");      // SA item_type
  const [days, setDays] = useState<number>(7);
  const [offset, setOffset] = useState(0);
  const [loading, setLoading] = useState(false);
  const [err, setErr] = useState<ExploreErrorState | null>(null);

  const [feed, setFeed] = useState<NewsFeedResponse | null>(null);
  const [items, setItems] = useState<NewsFeedItem[]>([]);
  const [saFeed, setSaFeed] = useState<SAFeedResponse | null>(null);
  const [saItems, setSaItems] = useState<SAFeedItem[]>([]);
  const feedScope=JSON.stringify([mode,q,ticker,source,content,saType,days]);
  const scope=library ? JSON.stringify(["bookmarks",group,libraryQuery]) : feedScope;
  const [loadedScope,setLoadedScope]=useState("");
  const shownFeed=mode==="market" ? feed : saFeed;
  const matches=library ? savedMatches.length : !loading && !err && shownFeed?.available && loadedScope===scope ? shownFeed.total : null;
  const approvedScope=!!confirmation && confirmation.scope===scope && confirmation.count===matches;

  // Monotonic request token: rapid source/ticker/days/load-more changes fire
  // overlapping requests; only the latest may commit state, so a slow older
  // response can never overwrite a newer feed/items/offset/loading.
  const reqRef = useRef(0);
  const load = useCallback(
    async (nextOffset: number, append: boolean) => {
      const operation = append
        ? "news_load_more"
        : mode !== "market"
          ? "news_load_seeking_alpha"
          : "news_load_market";
      const myReq = ++reqRef.current;
      setLoading(true);
      setErr(null);
      try {
        const tk = ticker || undefined; // already trimmed+uppercased on apply
        if (mode !== "market") {
          const f = await getSAFeed({
            q: q || undefined, ticker: tk, item_type: saType || undefined,
            ...(days === 0 ? {archive:true} : {days}), limit: PAGE, offset: nextOffset,
          });
          if (myReq !== reqRef.current) return; // stale → drop
          setSaFeed(f);
          setSaItems((prev) => (append ? [...prev, ...f.items] : f.items));
        } else {
          const f = await getNewsFeed({
            q: q || undefined,
            ticker: tk,
            source,
            content,
            days,
            limit: PAGE,
            offset: nextOffset,
          });
          if (myReq !== reqRef.current) return; // stale → drop
          if (!f.content_counts || (content === "unknown" && f.content_counts.unknown <= 0)) {
            setContent("all");
          }
          setFeed(f);
          setItems((prev) => (append ? [...prev, ...f.items] : f.items));
        }
        setLoadedScope(feedScope);
        setOffset(nextOffset);
      } catch (e) {
        if (myReq !== reqRef.current) return;
        setErr(captureExploreError(operation, e));
      } finally {
        if (myReq === reqRef.current) setLoading(false);
      }
    },
    [mode, q, ticker, source, content, saType, days, feedScope],
  );

  useEffect(() => {
    setBulk(false); setBulkError(false);
    if(!library) void load(0, false);
    return ()=>{operation.current++; reqRef.current++;};
  }, [load,library]);
  useEffect(()=>{setConfirmation(null);},[scope,matches]);

  const addMatches=async(expected:number)=>{
    if(bulk || !expected || expected!==matches)return;
    if(library){basket.add(savedMatches);return;}
    const seq=++operation.current; setBulk(true); setBulkError(false);
    const refs=new Map<string,SANewsRef>();
    const params={q:q||undefined,ticker:ticker||undefined,limit:BULK_PAGE};
    try {
      let position=0;
      do {
        const result=mode==="market" ? await getNewsFeed({...params,source,content,days,offset:position})
          : await getSAFeed({...params,item_type:saType||undefined,...(days?{days}:{archive:true}),offset:position});
        if(seq!==operation.current)return;
        if(!result.available)throw Error();
        if(expected!==result.total){void load(0,false);throw Error();}
        for(const row of result.items){
          const ref="type" in row ? fromSA(row) : fromMarket(row);
          if(!ref || refs.has(sourceKey(ref)))throw Error();
          refs.set(sourceKey(ref),ref);
        }
        position+=result.items.length;
        if((!result.items.length && position<expected) || position>expected)throw Error();
      } while(position<expected);
      basket.add([...refs.values()]);
    } catch {if(seq===operation.current)setBulkError(true);}
    finally {if(seq===operation.current)setBulk(false);}
  };

  const retryFailedLoad = () => {
    if (!err) return;
    if (err.operation === "news_load_more") {
      void load(offset + PAGE, true);
      return;
    }
    void load(0, false);
  };

  const tickerPlaceholder = mode !== "market" ? t($ => $.saResearch.stockSymbol) : t($ => $.news.tickerInputLabel);
  const searchArticles = () => {
    setQ(qInput.trim());
    setTicker(tickerInput.trim().toUpperCase().replace(/^\$/, ""));
  };
  return (
    <main className="main">
      <div className="surface-head">
        <h1 className="surface-title">{t(($) => $.news.title)}</h1>
        <span className="muted tiny">
          {library ? (group ? groupLabel(group,t) : t($ => $.news.allSources)) : mode === "sa"
            ? t(($) => $.news.seekingAlpha)
            : t(($) => $.news.marketDescription)}
        </span>
      </div>

      <nav className="sa-review-tabs news-views" aria-label={t($=>$.news.title)}>
        <button type="button" aria-pressed={!library} onClick={()=>setLibrary(false)}><Newspaper size={15}/>{t($=>$.saResearch.browseNews)}</button>
        <button type="button" aria-pressed={library} onClick={()=>setLibrary(true)}><Star size={15}/>{t($=>$.saResearch.bookmarks)} ({stars.rows.length})</button>
      </nav>
      {library ? <div className="news-toolbar">
        <input type="search" aria-label={t($=>$.saResearch.searchBookmarks)} placeholder={t($=>$.saResearch.searchBookmarks)}
          value={libraryQuery} onChange={e=>setLibraryQuery(e.target.value)}/>
        <select aria-label={t($=>$.news.sourceLabel)} value={group} onChange={e=>setGroup(e.target.value)}>
          <option value="">{t($=>$.news.allSources)}</option>
          {Array.from(new Set([...stars.rows.map(sourceGroup),...(group?[group]:[])])).sort().map(g=><option key={g} value={g}>{groupLabel(g,t)}</option>)}
        </select>
      </div> : <div className="news-toolbar">
        <select
          value={mode}
          onChange={(e) => {
            const nextMode = e.target.value as Mode;
            setMode(nextMode);
            if (nextMode === "market") setDays((current) => current ? Math.min(current, 365) : 7);
          }}
          title={t(($) => $.news.sourceLabel)}
          aria-label={t(($) => $.news.modeLabel)}
        >
          <option value="market">{t(($) => $.news.marketNewsTitle)}</option>
          <option value="sa">{t(($) => $.news.seekingAlpha)}</option>
        </select>
        {mode === "sa" && <select
          value={saType}
          onChange={(e) => {
            const nextType = e.target.value;
            setSaType(nextType);
            if (nextType === "alpha_picks" || nextType === "other_analysis") setDays(0);
          }}
          aria-label={t(($) => $.news.saTypeLabel)}
        >
          {SA_CONTENT_OPTIONS.filter(key=>key!=="other_analysis" || saFeed?.has_other_analysis || saType===key)
            .map(key=><option key={key} value={key}>{saRuntimeTypeLabel(key,t)}</option>)}
        </select>}
        <input
          className="news-search"
          placeholder={t(($) => $.news.searchLabel)}
          value={qInput}
          onChange={(e) => setQInput(e.target.value)}
          onKeyDown={(e) => { if (!e.nativeEvent.isComposing && e.key === "Enter") { searchArticles(); } }}
        />
        <input
          className="news-ticker"
          aria-label={t($ => $.saResearch.stockSymbol)}
          placeholder={tickerPlaceholder}
          value={tickerInput}
          onChange={(e) => setTickerInput(e.target.value)}
          onKeyDown={(e) => { if (!e.nativeEvent.isComposing && e.key === "Enter") { searchArticles(); } }}
        />
        {mode === "market" && (
          <select
            value={source}
            onChange={(e) => setSource(e.target.value)}
            title={t(($) => $.news.sourceLabel)}
            aria-label={t(($) => $.news.marketProviderLabel)}
          >
            {SOURCE_OPTIONS.map((sourceOption) => (
              <option key={sourceOption} value={sourceOption}>
                {sourceOption === "auto"
                  ? t(($) => $.news.allSources)
                  : marketSourceLabel(sourceOption, t)}
              </option>
            ))}
          </select>
        )}
        {mode === "market" && feed?.content_counts && (
          <select
            value={content}
            onChange={(e) => setContent(e.target.value as NewsContentFilter)}
            title={t(($) => $.news.contentStateLabel)}
          >
            <option value="all">
              {t(($) => $.news.allCount)}
              {Object.values(feed.content_counts).reduce((sum, count) => sum + count, 0)})
            </option>
            <option value="full">
              {t(($) => $.news.withContentCount)}{feed.content_counts.full})
            </option>
            <option value="headline_only">
              {t(($) => $.news.titleOnlyCount)}{feed.content_counts.headline_only})
            </option>
            {feed.content_counts.unknown > 0 && (
              <option value="unknown">
                {t(($) => $.news.unknownCount)}{feed.content_counts.unknown})
              </option>
            )}
          </select>
        )}
        <select
          value={days}
          onChange={(e) => setDays(Number(e.target.value))}
          aria-label={t(($) => $.news.dayWindowLabel)}
        >
          {(mode !== "market" ? SA_DAY_OPTIONS : DAY_OPTIONS).map((dayOption) => (
            <option key={dayOption} value={dayOption}>
              {dayOption === 0 ? t($=>$.saResearch.allDates) : dayOption === 3650
                ? t(($) => $.news.pastTenYears)
                : <>{dayOption} {t(($) => $.news.daysSuffix)}</>}
            </option>
          ))}
        </select>
        <IconButton icon={<Search size={16}/>} label={t($=>$.saResearch.search)} onClick={searchArticles}/>
        {(q || ticker) && (
          <button className="btn-ghost" onClick={() => { setQ(""); setQInput(""); setTicker(""); setTickerInput(""); }}>
            {t(($) => $.news.clearSearch)}
          </button>
        )}
      </div>}

      <section className="sa-news-selection" aria-label={t($=>$.saResearch.shortlist)}>
        <div className="sa-research-news-nav">
          <strong>{t($=>$.saResearch.shortlistCount,{count:shortlist.length})}</strong>
          <Button ref={bulkButton} icon={<CheckCheck size={16}/>} disabled={bulk || !matches} busy={bulk}
            onClick={()=>{if(matches && matches>BULK_PAGE)setConfirmation({scope,count:matches});else if(matches)void addMatches(matches);}}>
            {t($=>$.saResearch.addMatches,{total:matches?.toLocaleString(i18n.language) ?? "…"})}
          </Button>
          <IconButton icon={<ListX size={16}/>} disabled={!shortlist.length && !bulk} label={t($=>$.saResearch.clearSelection)}
            onClick={()=>{operation.current++;setBulk(false);setBulkError(false);basket.clear();}}/>
          <Button icon={<MessagesSquare size={16}/>} disabled={!shortlist.length}
            onClick={()=>onNavigateTarget({kind:"research_sources",sources:[...shortlist]})}>{t($=>$.saResearch.toResearch)}</Button>
          {(mode!=="market" || library || articleRefs.length>0) && <Button icon={<ListChecks size={16}/>} disabled={shortlist.length>0 && !articleRefs.length}
            onClick={()=>setReviewSeed(articleRefs)}>{articleRefs.length ? t($=>$.saResearch.reviewSelected,{count:articleRefs.length}) : t($=>$.saResearch.review)}</Button>}
        </div>
        {shortlist.length>articleRefs.length && <p className="muted tiny">{t($=>$.saResearch.newsResearchOnly)}</p>}
        {bulkError && <p role="alert">{t($=>$.saResearch.bulkFailed)}</p>}
        {(stars.unsaved || basket.unsaved) && <p role="status">{t($=>$.saResearch.sessionOnly)}</p>}
        {shortlist.length>0 && <details><summary>{t($=>$.saResearch.selectedTitles)}</summary>
          <NewsSourceTitles items={shortlist} onRemove={basket.toggle}/>
        </details>}
      </section>
      <ConfirmDialog open={approvedScope} tone="primary" returnFocusRef={bulkButton}
        title={t($=>$.saResearch.bulkConfirmTitle,{total:matches?.toLocaleString(i18n.language)})}
        consequence={t($=>$.saResearch.bulkConfirmText)}
        cancelLabel={t($=>$.saResearch.refineSearch)} confirmLabel={t($=>$.saResearch.confirmMatches)}
        onCancel={()=>setConfirmation(null)} onConfirm={()=>{setConfirmation(null);if(approvedScope)void addMatches(confirmation!.count);}}/>

      {!library && err && (
        <ExploreErrorNotice
          state={err}
          developerMode={developerMode}
          retryLabel={t(($) => $.home.retry)}
          onRetry={retryFailedLoad}
          onNavigate={mode !== "market" && err.code === "sa_extension_health_unavailable"
            ? onNavigateTarget
            : undefined}
        />
      )}

      {library ? <BookmarkedRows rows={savedMatches} stars={stars} basket={basket}/> : mode !== "market" ? (
        <SAFeedBody
          feed={saFeed}
          contentFilter={saType}
          items={saItems}
          q={q}
          loading={loading}
          onMore={() => void load(offset + PAGE, true)}
          onOpenTicker={onOpenTicker}
          onNavigateTarget={onNavigateTarget}
          controls={{stars,basket}}
          t={t}
        />
      ) : (
        <MarketFeedBody
          controls={{stars,basket}}
          feed={feed}
          items={items}
          q={q}
          loading={loading}
          onMore={() => void load(offset + PAGE, true)}
          onOpenTicker={onOpenTicker}
          onNavigateTarget={onNavigateTarget}
          t={t}
        />
      )}
      {reviewSeed && <SAArticleReview initialArticles={reviewSeed.map(({id,title})=>({article_id:id,title}))} onClose={()=>setReviewSeed(null)} />}
    </main>
  );
}

// --- market providers feed (unchanged behaviour) ---------------------------
function MarketFeedBody({
  feed, items, q, loading, onMore, onOpenTicker, onNavigateTarget, controls, t,
}: {
  controls:LibraryControls;
  feed: NewsFeedResponse | null;
  items: NewsFeedItem[];
  q: string;
  loading: boolean;
  onMore: () => void;
  onOpenTicker: (ticker: string) => void;
  onNavigateTarget: (target: NavigationTarget) => void;
  t: ExploreT;
}) {
  // Browse (chronological) groups by date; search results are relevance-ordered
  // (dates interleave) → one flat list.
  const groups: Array<{ date: string; rows: NewsFeedItem[] }> = [];
  if (q) {
    groups.push({ date: "", rows: items });
  } else {
    for (const item of items) {
      const date = item.published_at.slice(0, 10);
      const last = groups[groups.length - 1];
      if (last && last.date === date) last.rows.push(item);
      else groups.push({ date, rows: [item] });
    }
  }
  const showContentLabels = Boolean(feed?.content_counts);

  return (
    <>
      {feed && (
        <p className="muted tiny news-stats">
          {t(($) => $.news.totalPrefix)} {feed.total.toLocaleString()} {t(($) => $.news.articlesSuffix)}
          {Object.entries(feed.sources).map(([source, count]) => (
            <span key={source}> · {marketSourceLabel(source, t)} {count.toLocaleString()}</span>
          ))}
          {q && (
            <span> {t(($) => $.news.marketSearchSummary, { query: q })}</span>
          )}
        </p>
      )}
      {feed && !feed.available && (
        <>
          <p className="muted">{t(($) => $.news.localStoreMissing)}</p>
          <button
            type="button"
            className="btn-ghost"
            onClick={() => onNavigateTarget(NEWS_STORAGE_TARGET)}
          >
            {t(($) => $.errors.recovery.newsStorage)}
          </button>
        </>
      )}

      {groups.map((group) => (
        <section key={group.date || "search"}>
          {group.date && <h4 className="detail-section">{group.date}</h4>}
          <ul className="news-list">
            {group.rows.map((item, index) => {
              const ref=fromMarket(item);
              const availabilityLabel = showContentLabels ? contentLabel(item, t) : null;
              return (
                <li key={`${item.url ?? item.title}-${index}`} className="news-item">
                  <div className="news-row news-library-row">
                    {ref && <NewsControls item={ref} {...controls}/>}
                    <span className="muted mono tiny news-time">
                      {q
                        ? item.published_at.slice(5, 16).replace("T", " ")
                        : item.published_at.slice(11, 16)}
                    </span>
                    <button
                      className="news-ticker-chip"
                      onClick={() => onOpenTicker(item.ticker)}
                      title={t(($) => $.news.openTicker, { ticker: item.ticker })}
                    >
                      {item.ticker}
                    </button>
                    {availabilityLabel && <span className="list-chip">{availabilityLabel}</span>}
                    {ref ? <ArticleLink kind="provider_news" id={ref.id} title={item.title}/> : <span className="news-title">{item.title}</span>}
                    <OriginalLink market url={item.url}/>
                    <span className="muted tiny news-meta">
                      {item.publisher ? (
                        <>{t(($) => $.news.publisher, { publisher: item.publisher })} </>
                      ) : null}
                      {marketSourceLabel(item.source, t)}
                    </span>
                  </div>
                  {item.description && <div className="news-desc muted tiny">{item.description}</div>}
                </li>
              );
            })}
          </ul>
        </section>
      ))}

      {loading && <p className="muted tiny">{t(($) => $.news.loadingLower)}</p>}
      {feed && items.length < feed.total && !loading && (
        <button className="btn-ghost" style={{ marginTop: 10 }} onClick={onMore}>
          {t(($) => $.news.loadMoreProgress, {
            visible: items.length,
            total: feed.total.toLocaleString(),
          })}
        </button>
      )}
      {feed && feed.available && feed.total === 0 && !loading && (
        <p className="muted">{t(($) => $.news.emptyArticles)}</p>
      )}
    </>
  );
}

function contentLabel(item: NewsFeedItem, t: ExploreT): string | null {
  if (item.content_availability === "unknown") return t(($) => $.news.contentUnknown);
  if (item.content_availability !== "headline_only") return null;
  if (item.content_recovery === "retryable") return t(($) => $.news.titleOnlyPending);
  if (item.content_recovery === "terminal") return t(($) => $.news.titleOnlyUnavailable);
  return null;
}

const SA_FEED_COPY = {
  none: 0,
  pathUnavailable: 1,
  storeNotCreated: 2,
  degraded: 3,
} as const;

type SAFeedReasonPresentation = {
  copy: (typeof SA_FEED_COPY)[keyof typeof SA_FEED_COPY];
  canOpenDataSources: boolean;
};

function unreachableSAFeedReason(value: never): void {
  void value;
}

function classifySAFeedReason(reason: SAFeedEmptyReason): SAFeedReasonPresentation {
  switch (reason) {
    case null:
    case "no_items_in_window":
      return { copy: SA_FEED_COPY.none, canOpenDataSources: false };
    case "backend_unavailable":
      return { copy: SA_FEED_COPY.degraded, canOpenDataSources: false };
    case "requires_local_sa":
      return { copy: SA_FEED_COPY.pathUnavailable, canOpenDataSources: true };
    case "store_not_created":
      return { copy: SA_FEED_COPY.storeNotCreated, canOpenDataSources: true };
    case "store_missing":
    case "store_unreadable":
    case "store_schema_incompatible":
    case "store_query_failed":
      return { copy: SA_FEED_COPY.degraded, canOpenDataSources: true };
    default:
      unreachableSAFeedReason(reason);
      return { copy: SA_FEED_COPY.degraded, canOpenDataSources: false };
  }
}

// --- Seeking Alpha evidence feed (Layer C-1) -------------------------------
function SAFeedBody({
  feed, contentFilter, items, q, loading, onMore, onOpenTicker, onNavigateTarget, controls, t,
}: {
  feed: SAFeedResponse | null;
  contentFilter: string;
  controls:LibraryControls;
  items: SAFeedItem[];
  q: string;
  loading: boolean;
  onMore: () => void;
  onOpenTicker: (ticker: string) => void;
  onNavigateTarget: (target: NavigationTarget) => void;
  t: ExploreT;
}) {
  const availability = feed && !feed.available
    ? classifySAFeedReason(feed.empty_reason)
    : null;
  const unavailableCopy = availability?.copy === SA_FEED_COPY.pathUnavailable
    ? t(($) => $.news.seekingAlphaPathUnavailable)
    : availability?.copy === SA_FEED_COPY.storeNotCreated
      ? t(($) => $.news.seekingAlphaNotCreated)
      : availability?.copy === SA_FEED_COPY.degraded
        ? t(($) => $.news.seekingAlphaUnavailable)
        : null;

  return (
    <>
      {feed?.available && (
        <p className="muted tiny news-stats">
          {t(($) => $.news.totalPrefix)} {feed.total.toLocaleString()} {t(($) => $.news.rowsSuffix)}
          {!contentFilter && Object.entries(feed.by_content ?? feed.by_type).map(([type, count]) => (
            <span key={type}> · {saRuntimeTypeLabel(type, t)} {count.toLocaleString()}</span>
          ))}
          {q && (
            <span> {feed.query_mode === "ticker" && feed.resolved_ticker
              ? t(($) => $.news.seekingAlphaTickerSearchSummary, { ticker: feed.resolved_ticker })
              : t(($) => $.news.seekingAlphaSearchSummary, { query: q })}</span>
          )}
        </p>
      )}
      {unavailableCopy && (
        <>
          <p className="muted">{unavailableCopy}</p>
          {availability?.canOpenDataSources && (
            <button
              type="button"
              className="btn-ghost"
              onClick={() => onNavigateTarget(DATA_SOURCES_TARGET)}
            >
              {t(($) => $.errors.recovery.dataSources)}
            </button>
          )}
        </>
      )}

      {feed?.available && (
        <ul className="news-list">
          {items.map((item, index) => (
            <li key={`${item.type}-${item.id}-${index}`} className="news-item">
              <div className="news-row" style={{ flexWrap: "wrap" }}>
                <SAPublicationTime item={item} t={t}/>
                {!contentFilter && <span className="list-chip">{saRuntimeTypeLabel(
                  item.type === "article" && item.is_alpha_picks !== undefined
                    ? (item.is_alpha_picks ? "alpha_picks" : "other_analysis") : item.type, t)}</span>}
                {item.tickers.map((ticker) => (
                  <button
                    key={ticker}
                    className="news-ticker-chip"
                    onClick={() => onOpenTicker(ticker)}
                    title={t(($) => $.news.openTicker, { ticker })}
                  >
                    {ticker}
                  </button>
                ))}
                {(item.type==="article" || item.type==="market_news") && <NewsControls item={fromSA(item)!} {...controls}/>}
                {item.type === "article" || item.type === "market_news" ? <ArticleLink kind={item.type} id={item.id} title={item.title} url={item.url}/> :
                  saSourceUrl(item.url) ? <a className="news-title" href={saSourceUrl(item.url)!} target="_blank" rel="noopener noreferrer">
                    {item.title}</a> : <span className="news-title">{item.title}</span>}
                <span className="muted tiny news-meta">
                  {t(($) => $.news.saShort)}
                  {item.comments_count > 0 ? (
                    <> {t(($) => $.news.commentCount, {
                      formattedCount: item.comments_count.toLocaleString(),
                    })}</>
                  ) : null}
                  {(item.type === "article" || item.type === "market_news") && <OriginalLink url={item.url}/>}
                </span>
              </div>
              {/* snippet is server-cleaned plain text (src/text_snippet.py) — render as
                  text only; do NOT add a markdown/HTML renderer here. */}
              {item.snippet && <div className="news-desc muted tiny">{item.snippet}</div>}
              {item.type === "article" && item.associations?.map((association, index) => (
                <SAArticleAssociationDetails
                  key={`${association.symbol}-${association.role}-${association.link_id}-${index}`}
                  association={association}
                  t={t}
                />
              ))}
            </li>
          ))}
        </ul>
      )}

      {loading && <p className="muted tiny">{t(($) => $.news.loadingLower)}</p>}
      {feed?.available && items.length < feed.total && !loading && (
        <button className="btn-ghost" style={{ marginTop: 10 }} onClick={onMore}>
          {t(($) => $.news.loadMoreProgress, {
            visible: items.length,
            total: feed.total.toLocaleString(),
          })}
        </button>
      )}
      {feed && feed.available && feed.total === 0 && !loading && (
        <p className="muted">{t(($) => $.news.emptySeekingAlpha)}</p>
      )}
    </>
  );
}

function SAPublicationTime({ item, t }: {item: SAFeedItem; t: ExploreT}) {
  const date = item.published_precision === "date" ? item.published_date : null;
  const timestamp = item.published_at;
  return <span className="muted mono tiny news-time sa-news-time"
    title={date ? t($=>$.news.publicationDateOnly) : timestamp ?? undefined}>
    {date ? <time dateTime={date}>{date}</time>
      : timestamp ? <time dateTime={timestamp}>{timestamp.slice(0,16).replace("T", " ")}</time>
      : t($=>$.news.publicationUnknown)}
  </span>;
}

function SAArticleAssociationDetails({ association, t }: {
  association: SAArticleAssociation;
  t: ExploreT;
}) {
  const role = association.role === "entry"
    ? t(($) => $.news.articleAssociations.entry)
    : association.role === "exit"
      ? t(($) => $.news.articleAssociations.exit)
      : association.role === "update"
        ? association.update_subtype === "trim" ? t(($) => $.news.articleAssociations.trim)
          : association.update_subtype === "addition" ? t(($) => $.news.articleAssociations.addition)
            : t(($) => $.news.articleAssociations.update)
      : association.role === null
        ? t(($) => $.saReview.analysisNoAction)
        : t(($) => $.news.articleAssociations.related);
  const sources = {
    auto: t(($) => $.news.articleAssociations.automatic),
    user: t(($) => $.news.articleAssociations.manual),
    provider: t(($) => $.news.articleAssociations.provider),
    legacy: t(($) => $.news.articleAssociations.legacy),
    llm: t(($) => $.saResearch.sources.llm),
  };
  let dateLabel: string | null = null;
  if (association.role === "entry" || association.role === "exit" || association.role === "update") {
    dateLabel = association.event_anchor_date
      ? t(($) => $.news.articleAssociations.eventDate, { date: association.event_anchor_date })
      : association.role === "entry" && association.picked_date
        ? t(($) => $.news.articleAssociations.pickedDate, { date: association.picked_date })
        : t(($) => $.news.articleAssociations.dateMissing);
  }
  const summary = [association.symbol, role, dateLabel, sources[association.link_source]]
    .filter(Boolean).join(" · ");

  return (
    <details className="news-association tiny" style={{ minWidth: 0, overflowWrap: "anywhere" }}>
      <summary style={{ cursor: "pointer" }}>{summary}{association.human_protected && <span> · {t(($) => $.saResearch.humanProtected)}</span>}</summary>
      <div className="muted" style={{ padding: "4px 0 4px 16px" }}>
        {(association.role === "entry" || association.role === "exit") && association.picked_date && (
          <div>{t(($) => $.news.articleAssociations.pickedDate, { date: association.picked_date })}</div>
        )}
        <span>{t(($) => $.news.articleAssociations.evidenceLabel)}</span>
        {association.evidence_codes.length > 0 ? (
          <ul style={{ margin: "4px 0", paddingLeft: 16 }}>
            {association.evidence_codes.map((code, index) => (
              <li key={`${code}-${index}`}>{saAssociationEvidenceLabel(code, t)}</li>
            ))}
          </ul>
        ) : (
          <div>{t(($) => $.news.articleAssociations.noEvidence)}</div>
        )}
      </div>
    </details>
  );
}

function saAssociationEvidenceLabel(code: string, t: ExploreT): string {
  switch (code) {
    case "period_article_rule_v1": return t(($) => $.news.articleAssociations.evidence.periodRule);
    case "accepted_period_link": return t(($) => $.news.articleAssociations.evidence.periodLink);
    case "provider_symbol": return t(($) => $.news.articleAssociations.evidence.providerSymbol);
    case "body_symbol_link": return t(($) => $.news.articleAssociations.evidence.bodySymbolLink);
    case "substantive_true": return t(($) => $.news.articleAssociations.evidence.substantive);
    case "substantive_false": return t(($) => $.news.articleAssociations.evidence.notSubstantive);
    case "substantive_unknown": return t(($) => $.news.articleAssociations.evidence.substantiveUnknown);
    case "update_trim": return t(($) => $.news.articleAssociations.trim);
    case "update_addition": return t(($) => $.news.articleAssociations.addition);
    case "update_thesis_update": return t(($) => $.news.articleAssociations.update);
    case "date_exact": return t(($) => $.news.articleAssociations.evidence.dateExact);
    case "date_near": return t(($) => $.news.articleAssociations.evidence.dateNear);
    case "date_outside": return t(($) => $.news.articleAssociations.evidence.dateOutside);
    case "date_missing": return t(($) => $.news.articleAssociations.evidence.dateMissing);
    case "ticker_list_exact": return t(($) => $.news.articleAssociations.evidence.listTicker);
    case "ticker_detail_exact": return t(($) => $.news.articleAssociations.evidence.articleTicker);
    case "ticker_text_symbol": return t(($) => $.news.articleAssociations.evidence.textSymbol);
    case "ticker_text_company": return t(($) => $.news.articleAssociations.evidence.textCompany);
    case "role_entry_strong": return t(($) => $.news.articleAssociations.evidence.entryWording);
    case "role_exit_strong": return t(($) => $.news.articleAssociations.evidence.exitWording);
    case "ticker_metadata_conflict": return t(($) => $.news.articleAssociations.evidence.tickerConflict);
    case "user_selected": return t(($) => $.news.articleAssociations.evidence.userSelected);
    case "user_confirmed": return t(($) => $.news.articleAssociations.evidence.userConfirmed);
    case "legacy_ticker_projection": return t(($) => $.news.articleAssociations.evidence.legacyTicker);
    case "date_mismatch": return t(($) => $.news.articleAssociations.evidence.dateMismatch);
    case "replacement": return t(($) => $.news.articleAssociations.evidence.replacement);
    default: return t(($) => $.news.articleAssociations.unknownEvidence, { code });
  }
}

function saRuntimeTypeLabel(type: string, t: ExploreT): string {
  if (!type) return t(($) => $.news.allTypes);
  if (type === "alpha_picks") return t(($) => $.saResearch.alphaPicks);
  if (type === "other_analysis") return t(($) => $.news.otherAnalysis);
  if (type === "article") return t(($) => $.news.analysisArticle);
  if (type === "market_news") return t(($) => $.news.marketNewsType);
  return type;
}
