import type { NewsFeedItem, SAFeedItem } from "./api";

export type SANewsRef = {
  type: "article" | "market_news" | "provider_news";
  id: string; title: string; provider?: string; ticker?: string; alphaPicks?: boolean; publishedDate?: string;
};
export const sourceKey = (source: SANewsRef) => source.type + ":" + source.id;
const publicationDay = (value: unknown) =>
  typeof value === "string" ? /^\d{4}-\d{2}-\d{2}(?=$|[T ])/u.exec(value)?.[0] : undefined;
export const fromSA = (s: SAFeedItem): SANewsRef | undefined => s.type==="article" || s.type==="market_news" ? ({
  type:s.type, id:s.id, title:s.title, ...(s.tickers[0] && {ticker:s.tickers[0]}),
  publishedDate: s.published_precision === "unknown" ? undefined : publicationDay(s.published_date ?? s.published_at),
  ...(s.is_alpha_picks && {alphaPicks:true}),
}) : undefined;
export const fromMarket = (s: NewsFeedItem): SANewsRef | undefined => s.capture_id
  ? {type:"provider_news",id:s.capture_id,title:s.title,provider:s.source,ticker:s.ticker,publishedDate:publicationDay(s.published_at)} : undefined;
export const sourceGroup = (s: SANewsRef) => s.type === "provider_news" ? s.provider || "market" :
  s.alphaPicks ? "alpha_picks" : "seeking_alpha";
export function readNewsSelection(key: string, session = false): SANewsRef[] {
  try {
    const raw: unknown = JSON.parse((session ? window.sessionStorage : window.localStorage).getItem(key) || "[]");
    if (!Array.isArray(raw)) return [];
    const refs = new Map<string, SANewsRef>();
    for (const x of raw) {
      if (!x || !["article","market_news","provider_news"].includes(x.type) || typeof x.id !== "string"
          || !x.id || typeof x.title !== "string" || (x.type==="provider_news" && typeof x.provider!=="string")) continue;
      const ref:SANewsRef = {type:x.type,id:x.id,title:x.title,publishedDate:publicationDay(x.publishedDate),...(typeof x.provider==="string" && {provider:x.provider}),
        ...(typeof x.ticker==="string" && {ticker:x.ticker}), ...(x.alphaPicks===true && {alphaPicks:true})};
      refs.set(sourceKey(ref), ref);
    }
    return [...refs.values()];
  } catch { return []; }
}

export function mergedSources(old: SANewsRef[], more: SANewsRef[]) {
  return [...new Map([...old,...more].map(s=>[sourceKey(s),s])).values()];
}
export function researchSourcePrompt(refs: readonly SANewsRef[]): string {
  return JSON.stringify(refs.map(({type,id,ticker,title}) => ({title, ...(type === "article"
    ? { tool: "get_sa_article_detail", article_id: id } : type==="market_news"
      ? { tool: "get_sa_feed", news_id: id } : {tool:"get_ticker_news",ticker:ticker ?? "",capture_id:id})})));
}

// Show saved handoffs as the question and its sources, including after reloading
// a conversation. Unrelated JSON in a user's own question stays ordinary text.
export function displayedSourceQuestion(value: string, instructions: readonly string[]) {
  for (const instruction of instructions) {
    const marker="\n\n"+instruction+"\n", index=value.lastIndexOf(marker);
    if(index<1) continue;
    try {
      const refs:unknown = JSON.parse(value.slice(index+marker.length));
      if(!Array.isArray(refs) || !refs.length) continue;
      const titles=refs.map(r=>{
        const id=r?.tool==="get_sa_article_detail"?r.article_id:r?.tool==="get_sa_feed"?r.news_id:r?.tool==="get_ticker_news"?r.capture_id:null;
        if(typeof id!=="string" || !id) throw Error();
        return typeof r.title==="string" && r.title.trim()?r.title:id;
      });
      return {question:value.slice(0,index),titles};
    } catch { /* A user-authored lookalike is not an attachment. */ }
  }
  return null;
}
