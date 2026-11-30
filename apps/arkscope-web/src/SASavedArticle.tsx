import { useEffect, useMemo, useState, type ReactNode } from "react";
import { AArrowDown, AArrowUp, BookOpen, Check, Copy, ExternalLink, Maximize2, Minimize2, RefreshCw, X } from "lucide-react";
import { useTranslation } from "react-i18next";
import { getSASavedArticle, getSASavedMarketNews, getSavedProviderNews, getSAArticleReviewCompletion, getSAReviewBatchArticle, getSAReviewBatchImage, type SASavedText, type SASavedMarketNews, type SavedProviderNews } from "./api";
import { SAReviewDetail } from "./SAReviewDetail";
import { SourceAnchor } from "./SourceAnchor";
import { articleMedia, SAArticleMarkdown } from "./SAArticleMedia";
import { IconButton } from "./ui/Button";
import { saOriginalUrl, saSourceUrl } from "./saSourceUrl";
import { useReviewText } from "./saReviewPresentation";
import { SAReaderVersions } from "./SAReaderVersions";
import { SAArticleFind } from "./SAArticleFind";

export type CapturedAt = {batchId: string; unitId: string; round: number; snapshot: string; ref: string};
const unavailable = "sa_article_source_unavailable";
export function OriginalLink({url,market=false}: {url?: string | null;market?:boolean}) {
  const {t} = useTranslation("explore"), link = market ? saSourceUrl(url) : saOriginalUrl(url);
  const [copied, setCopied] = useState<string | null>(null), [fallback, setFallback] = useState<string | null>(null);
  if (!link) return null;
  const copy = async () => {
    try { await navigator.clipboard.writeText(link); setCopied(link); setFallback(null); }
    catch { setFallback(link); }
  };
  return <span className="sa-reader-source-actions"><SourceAnchor href={link} className="sa-reader-link">
    <ExternalLink size={14} aria-hidden="true"/>{market ? t($=>$.saResearch.providerWebsite) : t($ => $.saResearch.sourceWebsite)}</SourceAnchor>
    <IconButton label={copied === link ? t($=>$.saResearch.linkCopied) : t($=>$.saResearch.copyLink)}
      icon={copied === link ? <Check size={14}/> : <Copy size={14}/>} onClick={()=>void copy()}/>
    {fallback === link && <input aria-label={t($=>$.saResearch.copyManually)} value={link} readOnly autoFocus onFocus={e=>e.target.select()}/>}
  </span>;
}

export function ArticleLink({id, title, url, capturedAt, batch, kind = "article"}: {id: string; title?: string; url?: string | null; capturedAt?: CapturedAt; batch?: string; kind?: "article" | "market_news" | "provider_news"}) {
  const {t} = useTranslation("explore"), [open,setOpen] = useState(false);
  return <><button type="button" className="sa-reader-title" title={t($=>$.saResearch.savedOriginal)} onClick={() => setOpen(true)}>
    <BookOpen size={15} aria-hidden="true"/>{title || t($ => $.saResearch.savedOriginal)}</button>
    {open && (kind !== "article"
      ? <SavedMarketNews key={id} id={id} kind={kind} title={title} close={()=>setOpen(false)}/>
      : <SavedArticle key={id} id={id} title={title} url={url} capturedAt={capturedAt} batch={batch} close={() => setOpen(false)}/>)}</>;
}

function Reader({title,close,children}:{title:string;close:()=>void;children:ReactNode}) {
  const {t}=useTranslation("explore"), text=useReviewText(), [expanded,setExpanded]=useState(false), [size,setSize]=useState(16);
  return <SAReviewDetail title={t($=>$.saResearch.savedOriginal)} onClose={close} expanded={expanded}>
    <header className="sa-review-header"><h2>{title}</h2><span className="news-reader-actions">
      <IconButton label={t($=>$.saResearch.smallerText)} disabled={size<=14} icon={<AArrowDown size={16}/>} onClick={()=>setSize(size-2)}/>
      <IconButton label={t($=>$.saResearch.largerText)} disabled={size>=28} icon={<AArrowUp size={16}/>} onClick={()=>setSize(size+2)}/>
      <IconButton label={expanded?t($=>$.saResearch.restoreReader):t($=>$.saResearch.expandReader)} aria-pressed={expanded}
        icon={expanded?<Minimize2 size={16}/>:<Maximize2 size={16}/>} onClick={()=>setExpanded(!expanded)}/>
      <IconButton label={text.close} icon={<X size={16}/>} onClick={close}/></span></header>
    <div className="news-reader-content" style={{fontSize:size}}>{children}</div>
  </SAReviewDetail>;
}

function SavedMarketNews({id,title,kind,close}: {id:string; title?:string; kind:"market_news"|"provider_news"; close:()=>void}) {
  const {t}=useTranslation("explore"), text=useReviewText();
  const [edition,setEdition]=useState<SASavedMarketNews|SavedProviderNews>(), [failed,setFailed]=useState(false), [revision,refresh]=useState(0);
  useEffect(()=>{
    let active=true; setFailed(false); setEdition(undefined);
    void (kind==="market_news"?getSASavedMarketNews(id):getSavedProviderNews(id)).then(row=>{
      if(("news_id" in row ? row.news_id : row.capture_id)!==id) throw new Error(unavailable);
      if(active)setEdition(row);
    }).catch(()=>{if(active)setFailed(true);});
    return ()=>{active=false;};
  },[id,kind,revision]);
  const media=useMemo(()=>articleMedia([edition?.summary,edition?.body_markdown].filter(s=>s?.trim()).join("\n\n")),[edition]);
  const content=edition && <>
    {edition.summary?.trim() && <section><h3>{t($=>$.saResearch.capturedSummary)}</h3><SAArticleMarkdown media={media} originalSection={edition.summary}/></section>}
    {edition.body_markdown?.trim() ? <section><h3>{t($=>$.saResearch.capturedBody)}</h3><SAArticleMarkdown media={media} originalSection={edition.body_markdown}/></section>
        : <p>{edition.summary?.trim() ? t($=>$.saResearch.summaryOnly) : t($=>$.saResearch.metadataOnly)}</p>}
  </>;
  const site=kind==="provider_news"?saSourceUrl:saOriginalUrl;
  const published=edition && ("published_precision" in edition && edition.published_precision==="unknown" ? null :
    "published_precision" in edition && edition.published_precision==="date" && "published_date" in edition
      ? edition.published_date : edition.published_at || ("published_date" in edition ? edition.published_date : null));
  return <Reader title={edition?.title || title || id} close={close}>
    {failed ? <p role="alert">{t($=>$.saResearch.readFailure)} <IconButton label={text.refresh}
      icon={<RefreshCw size={16}/>} onClick={()=>refresh(n=>n+1)}/></p> : !edition ? <p role="status">{text.loading}</p> : <>
      <div className="sa-reader-meta"><strong>{t($=>$.saResearch.savedEdition)}</strong>
        {site(edition.url) ? <OriginalLink market={kind==="provider_news"} url={edition.url}/> : <span>{t($=>$.saResearch.missingWebsite)}</span>}</div>
      {edition.text_sha256 && (edition.summary?.trim() || edition.body_markdown?.trim()) ?
        <SAReaderVersions origin={{basis:edition.body_markdown?.trim()?"article":"summary_only",articles:[{id,title:edition.title,published:published??null}]}}
          renderTranslation={(s,images,partial)=><SAArticleMarkdown media={media} translation={s} imagePositions={images} partial={partial}/>}
          doc={{kind,capture_id:id,text_sha256:edition.text_sha256}}>{content}</SAReaderVersions> :
        <><p>{text.sourcePublished}: {published || text.publicationUnknown}</p>{content}</>}
    </>}
  </Reader>;
}

function SavedArticle({id, title, url, capturedAt, batch, close}: {id:string; title?:string; url?:string|null; capturedAt?:CapturedAt; batch?:string; close:()=>void}) {
  const {t} = useTranslation("explore"), text=useReviewText(), [revision,refresh]=useState(0);
  const [article, setArticle]=useState<SASavedText>(), [error,setError]=useState<string>();
  useEffect(() => {
    let active=true;
    setArticle(undefined); setError(undefined);
    const read = async () => {
      if (batch) {
        const row = await getSAReviewBatchArticle(batch, id);
        if (row.article_id !== id) throw new Error(unavailable);
        return row;
      }
      if (!capturedAt) return getSASavedArticle(id, () => active);
      const p=await getSAArticleReviewCompletion(capturedAt.batchId,capturedAt.unitId,capturedAt.round,
        {snapshot_id:capturedAt.snapshot,source_ref:capturedAt.ref,article_body:true});
      if (p.status!=="ok" || p.saved_article?.article_id!==id) throw new Error(unavailable);
      return p.saved_article;
    };
    void read().then(v => {if(active)setArticle(v);}).catch(e => {if(active)setError(e instanceof Error ? e.message : unavailable);});
    return () => {active=false;};
  },[id,batch,capturedAt?.batchId,capturedAt?.unitId,capturedAt?.round,capturedAt?.snapshot,capturedAt?.ref,revision]);
  const media=useMemo(()=>article && articleMedia(article.body_markdown,article.images,
    batch ? ref=>getSAReviewBatchImage(batch,id,ref) : capturedAt ? async image_ref=>{
      const page=await getSAArticleReviewCompletion(capturedAt.batchId,capturedAt.unitId,capturedAt.round,
        {snapshot_id:capturedAt.snapshot,source_ref:capturedAt.ref,article_body:true,image_ref});
      if(page.status!=="ok" || !page.image)throw Error(unavailable);
      return page.image;
    } : undefined),[article,id,batch,capturedAt?.batchId,capturedAt?.unitId,capturedAt?.round,capturedAt?.snapshot,capturedAt?.ref]);
  return <Reader title={article?.title || title || id} close={close}>
    <div className="sa-reader-meta"><strong>{capturedAt || batch ? t($=>$.saResearch.frozenEdition) : t($=>$.saResearch.savedEdition)}</strong>
      {saOriginalUrl(article?.url ?? url) ? <OriginalLink url={article?.url ?? url}/> :
        article && <span>{t($=>$.saResearch.missingWebsite)}</span>}</div>
    {error ? <p role="alert">{error==="sa_article_snapshot_changed" ? t($=>$.saResearch.bodyChanged) : t($=>$.saResearch.readFailure)}
      <IconButton label={text.refresh} icon={<RefreshCw size={16}/>} onClick={()=>refresh(n=>n+1)}/></p> :
      !article || !media ? <p role="status">{text.loading}</p> : !article.body_markdown ?
      <><p>{text.sourcePublished}: {article.published_date || text.publicationUnknown}</p><p>{t($=>$.saResearch.noBody)}</p></> :
      <SAReaderVersions renderTranslation={(s,images,partial)=><SAArticleMarkdown media={media} translation={s} imagePositions={images} partial={partial}/>}
        origin={{basis:"article",articles:[{id,title:article.title,published:article.published_date??null}]}} doc={capturedAt ?
        {kind:"cited_article",batch:capturedAt.batchId,unit:capturedAt.unitId,round:capturedAt.round,snapshot_id:capturedAt.snapshot,ref:capturedAt.ref}
        : batch ? {kind:"batch_article",batch,article_id:id,body_sha256:article.body_sha256}
        : {kind:"article",article_id:id,body_sha256:article.body_sha256}}>
        <SAArticleFind body={article.body_markdown}/><SAArticleMarkdown media={media}/></SAReaderVersions>}
  </Reader>;
}
