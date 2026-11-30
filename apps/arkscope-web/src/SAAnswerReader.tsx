import { SourceAnchor } from "./SourceAnchor";
import { useEffect, useMemo, useState } from "react";
import { BookOpen, Code, ExternalLink, X } from "lucide-react";
import { getSAArticleReviewCompletion, type SAAnswerSource, type SAReaderStamp } from "./api";
import { SAReaderVersions } from "./SAReaderVersions";
import { IconButton } from "./ui/Button";
import { SAReviewDetail } from "./SAReviewDetail";
import { useReviewText } from "./saReviewPresentation";
import { ArticleLink } from "./SASavedArticle";
import { saSourceUrl as external, saOriginalUrl } from "./saSourceUrl";

type Location = { batchId: string; unitId: string; round: number; snapshot?: string };
const reference = /^(?:cite-|clm-|p|i)[1-9]\d{0,6}$/;
const tokens = /(https?:\/\/[^\s<>"'，。]+|\b(?:cite-|clm-|p|i)[1-9]\d{0,6}\b)/g;

function LinkedText({ value, open, refs }: {value: string; open: (r: string) => void; refs:Set<string>}) {
  return <>{value.split(tokens).map((part, i) => {
    if (i % 2 === 0) return part;
    if (reference.test(part)) return refs.has(part) ? <button className="sa-answer-ref" key={i} onClick={() => open(part)}>{part}</button> : part;
    const link = external(part);
    return link ? <SourceAnchor key={i} href={link}>{part}</SourceAnchor> : part;
  })}</>;
}

function Source({ location, id, open, canGenerate, close }: {location: Location; id: string; open: (id: string) => void;
  canGenerate:boolean; close: () => void}) {
  const t = useReviewText(), [source, setSource] = useState<SAAnswerSource>(), [failed, setFailed] = useState(false);
  useEffect(() => {
    let active = true;
    void getSAArticleReviewCompletion(location.batchId, location.unitId, location.round, {source_ref: id, snapshot_id: location.snapshot})
      .then(v => { if (active) { setSource(v.source); setFailed(!v.source || v.status !== "ok"); } })
      .catch(() => { if (active) setFailed(true); });
    return () => {active = false;};
  }, [location.batchId, location.unitId, location.round, location.snapshot, id]);
  const link = source && saOriginalUrl(source.url);
  return <SAReviewDetail title={t.retainedSource} onClose={close}><header className="sa-review-header sa-source-header"><h3>{t.retainedSource} · {id}</h3>
    <IconButton label={t.close} icon={<X size={16}/>} onClick={close}/></header>
    {!source && <p role={failed ? "alert" : "status"}>{failed ? t.unresolvedSource : t.loading}</p>}
    {source && <><h3>{location.snapshot ? <ArticleLink id={source.article_id} title={source.title} url={source.url}
      capturedAt={{...location,snapshot:location.snapshot,ref:id}}/> : source.title || source.article_id}</h3>
      {source.kind !== "paragraph" && <p>{t.sourcePublished}: {source.published_at || t.publicationUnknown}</p>}
      {link && <p><SourceAnchor href={link}>{t.sourceArticle} · {new URL(link).hostname} <ExternalLink size={14}/></SourceAnchor></p>}
      {source.kind === "paragraph" && location.snapshot && <SAReaderVersions canGenerate={canGenerate}
        origin={{basis:"excerpt",articles:[{id:source.article_id,title:source.title,published:source.published_at??null}]}}
        doc={{kind:"citation",batch:location.batchId,unit:location.unitId,round:location.round,snapshot_id:location.snapshot,ref:id}}>
        <blockquote className="sa-review-original">{source.before}<mark>{source.quote}</mark>{source.after}</blockquote></SAReaderVersions>}
      {source.kind === "image" && source.png && <figure className="sa-review-image"><img src={`data:image/png;base64,${source.png}`} alt={source.text || t.sourceImage}/><figcaption>{source.text}</figcaption></figure>}
      {source.kind === "claim" && <><p>{source.text}</p>{source.related?.map(r => <button key={r} className="sa-answer-ref" onClick={() => open(r)}>{r}</button>)}</>}
    </>}
  </SAReviewDetail>;
}

const fieldLabels = {alternatives:"readerAlternatives", article_id:"readerArticle", evidence:"readerEvidence", additional_evidence:"readerEvidence",
  reason:"readerReason", assessment:"readerAssessment", claims:"readerClaims", keypoints:"readerKeypoints", counterclaim_assessments:"readerCounterclaims"} as const;
type ReaderProps = {open:(id:string)=>void; refs:Set<string>; translated?:Map<string,string>};
function AnswerField({value, path, open, refs, translated}: ReaderProps & {value: unknown; path: (string | number)[]}) {
  const t = useReviewText();
  if (typeof value === "string") return <span className="sa-answer-prose"><LinkedText value={translated?.get(JSON.stringify(path)) ?? value} open={open} refs={refs}/></span>;
  if (value === null || typeof value !== "object") return <>{JSON.stringify(value)}</>;
  if (path.length >= 12) return <pre className="sa-review-answer-text">{JSON.stringify(value,null,2)}</pre>;
  if (Array.isArray(value)) return <ol className="sa-answer-list">{value.map((child,i) => <li key={i}><AnswerField value={child} path={[...path,i]} open={open} refs={refs} translated={translated}/></li>)}</ol>;
  return <dl className="sa-answer-fields">{Object.entries(value).map(([key,child]) =>
    <div key={key}><dt>{t[fieldLabels[key as keyof typeof fieldLabels]] ?? key.replaceAll("_"," ")}</dt>
      <dd><AnswerField value={child} path={[...path,key]} open={open} refs={refs} translated={translated}/></dd></div>)}</dl>;
}

export function SAAnswerReader({value, location, canTranslate, references, articles}: {value: string; location: Location; canTranslate: boolean; references?:string[]; articles?:SAReaderStamp[]}) {
  const t = useReviewText(), [raw,setRaw] = useState(false), [ref,setRef] = useState<string>();
  const refs=useMemo(()=>new Set(references),[references]);
  const parsed = useMemo(() => {
    if (value.length > 1_000_000) return undefined;
    try {
      const root: unknown = JSON.parse(value), stack: unknown[] = [root];
      for (let seen=0; stack.length;) {
        const entry = stack.pop();
        if (!entry || typeof entry !== "object") continue;
        const children = Object.values(entry);
        seen += children.length;
        if (seen > 4000) return undefined;
        stack.push(...children);
      }
      return root;
    } catch {return undefined;}
  },[value]);
  const original = <section><nav className="sa-review-tabs" aria-label={t.modelAnswer}>
    <button aria-pressed={!raw} onClick={() => setRaw(false)}><BookOpen size={15}/> {t.answerReader}</button>
    <button aria-pressed={raw} onClick={() => setRaw(true)}><Code size={15}/> {t.originalAnswer}</button>
  </nav>{raw || (parsed === undefined && value.length > 100_000) ? <pre className="sa-review-answer-text">{value}</pre> :
    <AnswerField value={parsed === undefined ? value : parsed} path={[]} open={setRef} refs={refs}/>}
    {ref && <Source key={ref} location={location} id={ref} open={setRef} close={() => setRef(undefined)} canGenerate={canTranslate}/>}
  </section>;
  return location.snapshot ? <SAReaderVersions canGenerate={canTranslate}
    origin={{basis:"answer",articles:articles??[]}}
    renderFields={parsed===undefined ? undefined : fields=><AnswerField value={parsed} path={[]} open={setRef} refs={refs}
      translated={new Map(fields.map(f=>[JSON.stringify(f.path),f.text]))}/>}
    doc={{kind:"answer",batch:location.batchId,unit:location.unitId,round:location.round,snapshot_id:location.snapshot}}>{original}</SAReaderVersions> : original;
}
