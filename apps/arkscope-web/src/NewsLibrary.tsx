import { useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Star } from "lucide-react";
import type { ExploreT } from "./explore/explorePresentation";
import { IconButton } from "./ui/Button";
import { ArticleLink } from "./SASavedArticle";
import { mergedSources, readNewsSelection, sourceGroup, sourceKey, type SANewsRef } from "./saNewsSelection";

export function useNewsList(key: string, session: boolean) {
  const [rows,setRows]=useState(()=>readNewsSelection(key,session)), [unsaved,setUnsaved]=useState(false);
  const current=useRef(rows);
  const update=(fn:(old:SANewsRef[])=>SANewsRef[])=>{
    const next=fn(current.current); current.current=next; setRows(next);
    try {(session ? window.sessionStorage : window.localStorage).setItem(key,JSON.stringify(next)); setUnsaved(false);}
    catch {setUnsaved(true);}
  };
  return {rows,unsaved, keys:new Set(rows.map(sourceKey)),
    toggle:(r:SANewsRef)=>update(old=>old.some(x=>sourceKey(x)===sourceKey(r)) ? old.filter(x=>sourceKey(x)!==sourceKey(r)) : [...old,r]),
    add:(refs:SANewsRef[])=>update(old=>mergedSources(old,refs)), clear:()=>update(()=>[])};
}
export type LibraryControls = {stars: ReturnType<typeof useNewsList>; basket: ReturnType<typeof useNewsList>};
export function NewsControls({item,stars,basket}:LibraryControls & {item:SANewsRef}) {
  const {t}=useTranslation("explore"), key=sourceKey(item), starred=stars.keys.has(key);
  return <span className="news-row-tools">
    <input type="checkbox" checked={basket.keys.has(key)} aria-label={t($=>$.saResearch.selectSource,{title:item.title})}
      onChange={()=>basket.toggle(item)}/>
    <IconButton className="sa-news-star" aria-pressed={starred}
      label={starred?t($=>$.saResearch.unstar,{title:item.title}):t($=>$.saResearch.star,{title:item.title})}
      icon={<Star size={15} fill={starred?"currentColor":"none"}/>} onClick={()=>stars.toggle(item)}/>
  </span>;
}
export function groupLabel(key: string, t: ExploreT) {
  switch (key) {
    case "alpha_picks": return t($=>$.saResearch.alphaPicks);
    case "seeking_alpha": return t($=>$.news.seekingAlpha);
    case "polygon": return t($=>$.news.sources.massive);
    case "market": return t($=>$.news.marketNewsTitle);
    case "ibkr": return key.toUpperCase();
    case "finnhub": return key[0].toUpperCase() + key.slice(1);
    default: return key;
  }
}
export function BookmarkedRows({rows,stars,basket}: LibraryControls & {rows:SANewsRef[]}) {
  const {t}=useTranslation("explore");
  return <ul className="news-list">{!rows.length && <li className="muted">{t($=>$.saResearch.noBookmarks)}</li>}
    {rows.map(s=><li key={sourceKey(s)} className="news-item"><div className="news-row news-library-row">
      <NewsControls item={s} stars={stars} basket={basket}/>
      {s.publishedDate ? <time className="muted mono tiny" dateTime={s.publishedDate}>{s.publishedDate}</time>
        : <span className="muted tiny">{t($ => $.saResearch.unknownDate)}</span>}
      <span className="list-chip">{groupLabel(sourceGroup(s),t)}</span>{s.ticker && <span>{s.ticker}</span>}
      <ArticleLink kind={s.type} id={s.id} title={s.title}/>
    </div></li>)}</ul>;
}
