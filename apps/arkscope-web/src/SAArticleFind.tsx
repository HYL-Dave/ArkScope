import { useMemo, useState } from "react";
import { ChevronLeft, ChevronRight, Search } from "lucide-react";
import { useTranslation } from "react-i18next";
import { IconButton } from "./ui/Button";

export function SAArticleFind({body}:{body:string}) {
  const {t}=useTranslation("explore"), [query,setQuery]=useState(""), [index,setIndex]=useState(0);
  const matches=useMemo(()=>{
    const term=query.trim();
    if (!term) return [];
    const escaped=Array.from(term, ch=>"\\^$.*+?()[]{}|".includes(ch) ? "\\"+ch : ch).join("");
    return Array.from(body.matchAll(new RegExp(escaped,"giu")), m=>({start:m.index!,end:m.index!+m[0].length}));
  },[body,query]);
  const hit=matches[index];
  return <details className="sa-source-find"><summary><Search size={14}/> {t($=>$.saResearch.findInOriginal)}</summary>
    <div className="sa-review-toolbar"><input type="search" value={query} aria-label={t($=>$.saResearch.findInOriginal)}
      onChange={e=>{setIndex(0);setQuery(e.target.value);}}/>
      {hit && <><span aria-live="polite">{index+1} / {matches.length}</span>
        <IconButton icon={<ChevronLeft size={14}/>} label={t($=>$.saResearch.previousMatch)} disabled={!index} onClick={()=>setIndex(i=>i-1)}/>
        <IconButton icon={<ChevronRight size={14}/>} label={t($=>$.saResearch.nextMatch)} disabled={index+1>=matches.length} onClick={()=>setIndex(i=>i+1)}/></>}
    </div>{hit ? <blockquote>{body.slice(Math.max(0,hit.start-120),hit.start)}<mark>{body.slice(hit.start,hit.end)}</mark>{body.slice(hit.end,hit.end+120)}</blockquote>
      : query.trim() && <p role="status">{t($=>$.saResearch.noLiteralMatch)}</p>}
  </details>;
}
