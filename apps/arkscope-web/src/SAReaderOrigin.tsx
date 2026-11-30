import { useTranslation } from "react-i18next";
import type { SAReaderOrigin as Origin } from "./api";
import { useReviewText } from "./saReviewPresentation";

export function SAReaderOrigin({origin, compact=false}: {origin:Origin; compact?:boolean}) {
  const {t}=useTranslation("explore"), text=useReviewText();
  const sources=<ul>{origin.articles.map(a=><li key={a.id}>{a.title} · {text.sourcePublished}: {a.published
    ? <time dateTime={a.published}>{a.published}</time> : text.publicationUnknown}</li>)}</ul>;
  const multiple=origin.articles.length>1;
  return <div className="sa-reader-origin">
    {origin.basis==="summary_only" && <strong>{t($=>$.saResearch.summaryOnly)}</strong>}
    {origin.basis==="answer" && <span>{text.modelAnswer}</span>}
    {origin.basis==="excerpt" && <span>{text.paragraph}</span>}
    {origin.basis==="caption" && <span>{text.chart}</span>}
    {multiple && compact ? <details><summary>{t($=>$.saResearch.roundSources,{count:origin.articles.length})}</summary>{sources}</details>
      : <>{multiple && <span>{t($=>$.saResearch.roundSources,{count:origin.articles.length})}</span>}
        {origin.articles.length ? sources : <span>{text.publicationUnknown}</span>}</>}
  </div>;
}
