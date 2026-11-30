import { useState } from "react";
import { useTranslation } from "react-i18next";
import { Pencil } from "lucide-react";
import type { SAReviewArticleDate, SAReviewEventDates } from "./api";
import { SARelationshipCorrection } from "./SARelationshipCorrection";
import { SAReviewDetail } from "./SAReviewDetail";
import { ArticleLink } from "./SASavedArticle";
import { useReviewText } from "./saReviewPresentation";
import { Button } from "./ui/Button";

const actions = {entry:"portfolioEntry", reentry:"portfolioReentry", full_exit:"portfolioExit", addition:"portfolioAddition", trim:"portfolioTrim", same_day:"sameDayOrder"} as const;
const assessments = {supported:"eventSupported", not_supported:"eventNotSupported", contradictory:"eventContradicted", insufficient:"eventInconclusive"} as const;
const kinds = {company_analysis:"kindCompany", portfolio_review:"kindReview", market_sector_commentary:"kindMarket",
  transaction_notice:"kindNotice", webinar_transcript:"kindWebinar", mixed:"kindMixed", uncertain:"unknown"} as const;

function SourceTime({value}: {value:string}) {
  const {i18n} = useTranslation();
  const stamp = /(?:Z|[+-]\d{2}:\d{2})$/.test(value) ? Date.parse(value) : NaN;
  return <time dateTime={value} title={value}>{Number.isFinite(stamp) ? new Intl.DateTimeFormat(i18n.language,{
    year:"numeric",month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit",timeZone:"America/New_York",timeZoneName:"short",
  }).format(stamp) : value}</time>;
}

export function SAReviewChronology({batch, unit, event, articles, writable, onCorrected}: {
  batch: string; unit: string; event?: SAReviewEventDates; articles: SAReviewArticleDate[];
  writable: boolean; onCorrected: () => void;
}) {
  const text = useReviewText(), {t} = useTranslation("explore");
  const [editing, setEditing] = useState<SAReviewArticleDate>();
  const [corrected, setCorrected] = useState(false);
  return <div className="sa-chronology">
    {event && <dl className="sa-event-dates">
      <div><dt>{text.reviewedEvent}</dt><dd><time dateTime={event.key.event_anchor_date}>{event.key.event_anchor_date}</time>
        {" · "}{event.action ? text[actions[event.action]] : text.unknown}</dd></div>
      <div><dt>{text.latestMembership}</dt><dd>{event.latest ? <>
        <time dateTime={event.latest.day}>{event.latest.day}</time>{" · "}{text[actions[event.latest.action]]}
        {event.latest.observed_at && <small>{text.firstObserved}: <SourceTime value={event.latest.observed_at}/></small>}
        {event.latest.as_of && <small>{text.holdingsAsOf}: <SourceTime value={event.latest.as_of}/></small>}
      </> : text.noVerifiedMembership}</dd></div>
      {event.can_correct && <div><dt>{text.currentEventArticle}</dt><dd>{event.current_link?.title || event.current_link?.article_id || text.noEventLink}</dd></div>}
    </dl>}
    {corrected && <p role="status">{text.saved}</p>}
    {event?.outcome && !event.nominated && <p className="sa-event-unselected">{text.noChosenMain}</p>}
    <ul className="sa-dated-articles" aria-label={text.candidateChronology}>
      {articles.map(a => <li key={a.article_id}>
        <div className="sa-source-date"><span>{text.sourcePublished}</span>
          {a.day ? <time dateTime={a.published_at || a.day}>{a.day}</time> : <strong>{text.publicationUnknown}</strong>}
          {a.precision === "timestamp" && a.published_at && <small>{text.sourceTimestamp}: <SourceTime value={a.published_at}/></small>}
          {a.delta !== null && <b data-near={Math.abs(a.delta) <= 1}>{a.delta === 0 ? text.onEventDay : a.delta < 0
            ? t($=>$.saReview.beforeEventDays,{days:-a.delta}) : t($=>$.saReview.afterEventDays,{days:a.delta})}</b>}
        </div>
        <div className="sa-event-reading"><ArticleLink batch={batch} id={a.article_id} title={a.title || a.article_id}/>
          <div className="sa-reading-tags">
            {a.kinds.map(k => <span key={k}>{text[kinds[k as keyof typeof kinds]] ?? k}</span>)}
            {a.assessment && <span>{text[assessments[a.assessment]]}</span>}
            {event?.nominated === a.article_id && <strong>{event.outcome === "resolved" ? text.modelMain : text.modelNomination}</strong>}
          </div>
          {a.reason && <p>{a.reason}</p>}
          {!!a.quotes?.length && <details><summary>{t($=>$.saResearch.quotedByReview)} ({a.quotes.length})</summary>
            {a.quotes.map(q=><blockquote key={q}>{q}</blockquote>)}</details>}
          {a.assessment && !a.quotes?.length && <small>{t($=>$.saResearch.noQuotedPassage)}</small>}
          {event?.can_correct && writable && event.current_link?.article_id !== a.article_id &&
            <Button size="compact" icon={<Pencil size={13}/>} onClick={() => {setCorrected(false);setEditing(a);}}>{text.chooseEventArticle}</Button>}
        </div>
      </li>)}
    </ul>
    {editing && event && <SAReviewDetail title={text.humanTitle} onClose={()=>setEditing(undefined)}>
      <SARelationshipCorrection target={{level:"stock",target_key:event.identity_id,identity_id:event.identity_id,period_id:event.key.period_id}}
        articleId={editing.article_id} stockLinkId={event.current_link?.link_id}
        eventSelection={{event,unitId:unit,title:editing.title || editing.article_id,source:editing.review_source}} onClose={()=>setEditing(undefined)}
        onDone={()=>{setEditing(undefined);setCorrected(true);onCorrected();}}/>
    </SAReviewDetail>}
  </div>;
}
