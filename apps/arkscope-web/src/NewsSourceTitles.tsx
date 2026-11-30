import { useState } from "react";
import { ArrowLeft, ArrowRight, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { sourceKey, type SANewsRef } from "./saNewsSelection";
import { IconButton } from "./ui/Button";

const PAGE = 50;

export function NewsSourceTitles({ items, onRemove }: {
  items: readonly (SANewsRef | string)[];
  onRemove?: (source: SANewsRef) => void;
}) {
  const { t } = useTranslation("explore");
  const [page, setPage] = useState(0);
  const last = Math.max(0, Math.ceil(items.length / PAGE) - 1);
  const current = Math.min(page, last);
  const start = current * PAGE, end = Math.min(start + PAGE, items.length);
  return <>
    <ul>{items.slice(start, end).map((item, i) => {
      const title = typeof item === "string" ? item : item.title || item.id;
      return <li key={typeof item === "string" ? start+i : sourceKey(item)}><span>{title}</span>
        {onRemove && typeof item !== "string" && <IconButton icon={<X size={14}/>}
          label={t($ => $.saResearch.removeAttachment, { title })} onClick={() => onRemove(item)}/>}
      </li>;
    })}</ul>
    {last > 0 && <div className="sa-research-news-nav">
      <IconButton icon={<ArrowLeft size={14}/>} label={t($ => $.saResearch.previous)} disabled={!current} onClick={() => setPage(current - 1)}/>
      <span>{t($ => $.saResearch.page, { start: start + 1, end, total: items.length })}</span>
      <IconButton icon={<ArrowRight size={14}/>} label={t($ => $.saResearch.next)} disabled={current === last} onClick={() => setPage(current + 1)}/>
    </div>}
  </>;
}
