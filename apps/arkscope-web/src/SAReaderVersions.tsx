import { useEffect, useRef, useState, type ReactNode } from "react";
import { useTranslation } from "react-i18next";
import { AlignLeft, BookOpen, Languages, Plus, Trash2 } from "lucide-react";
import { ApiError, confirmSAReaderVersion, deleteSAReaderVersion, previewSAReaderVersion, saReaderVersion, saReaderVersions,
  type SAReaderDocument, type SAReaderKind, type SAReaderPlan, type SAReaderVersion, type SAReaderResult,
  type SAReaderMode, type SAReaderField, type SAReaderOrigin as Origin } from "./api";
import { SAReaderOrigin } from "./SAReaderOrigin";
import { Button, IconButton } from "./ui/Button";
import { ConfirmDialog } from "./ui/ConfirmDialog";
import { useReviewText, reviewChannel } from "./saReviewPresentation";
import { MarkdownView } from "./MarkdownView";

type Props={doc:SAReaderDocument; children:ReactNode; origin?:Origin; canGenerate?:boolean; renderFields?:(fields:SAReaderField[])=>ReactNode;
  renderTranslation?:(text:string,images?:SAReaderResult["image_positions"],partial?:boolean)=>ReactNode};
const readerUnavailable = "review_reader_unavailable";
type PendingRead = {id:string;calls:number;settled:Promise<void>};
// The HTTP confirm outlives its reader. Share only its identity, never the response body.
const pendingReads=new Map<string,PendingRead>();
function AttemptClock({started_at, timeout_s}:NonNullable<SAReaderVersion["attempt"]>) {
  const {t}=useTranslation("explore");
  const [now,setNow]=useState(Date.now);
  useEffect(()=>{
    setNow(Date.now());
    const timer=setInterval(()=>setNow(Date.now()),1000);
    return ()=>clearInterval(timer);
  },[started_at]);
  const start=new Date(started_at);
  return <p>{t($=>$.saResearch.attemptStarted)}: <time dateTime={started_at}>{start.toLocaleTimeString()}</time>
    {" · "}{t($=>$.saResearch.attemptWaited,{seconds:Math.max(0,Math.floor((now-start.getTime())/1000))})}
    {" · "}{t($=>$.saResearch.attemptTimeout,{seconds:timeout_s})}</p>;
}
function FailureDetail({category,elapsed_s,claude}:NonNullable<SAReaderVersion["failure"]>) {
  const {t}=useTranslation("explore");
  const reasons={
    timeout:t($=>$.saResearch.failureReasons.timeout), auth:t($=>$.saResearch.failureReasons.auth),
    route:t($=>$.saResearch.failureReasons.route), model:t($=>$.saResearch.failureReasons.model),
    format:t($=>$.saResearch.failureReasons.format), quota:t($=>$.saResearch.failureReasons.quota),
    rate:t($=>$.saResearch.failureReasons.rate), resource:t($=>$.saResearch.failureReasons.resource),
    connection:t($=>$.saResearch.failureReasons.connection), incomplete:t($=>$.saResearch.failureReasons.incomplete),
    turn_limit:t($=>$.saResearch.failureReasons.turn_limit), schema_retries:t($=>$.saResearch.failureReasons.schema_retries),
    execution:t($=>$.saResearch.failureReasons.execution), billing:t($=>$.saResearch.failureReasons.billing),
    invalid_request:t($=>$.saResearch.failureReasons.invalid_request), server:t($=>$.saResearch.failureReasons.server),
    unexpected_tool:t($=>$.saResearch.failureReasons.unexpected_tool), http:t($=>$.saResearch.failureReasons.http),
    cli_process:t($=>$.saResearch.failureReasons.cli_process), protocol:t($=>$.saResearch.failureReasons.protocol),
    unclassified:t($=>$.saResearch.failureReasons.unclassified),
  };
  const detail=[claude?.http_status && t($=>$.saResearch.failureHttpStatus,{status:claude.http_status}),
    claude?.result_subtype,claude?.assistant_error,claude?.sdk_exception].filter(Boolean).join(" · ");
  return <p>{t($=>$.saResearch.attemptFailure,{reason:reasons[category],seconds:elapsed_s})}
    {detail && <> <small>{detail}</small></>}</p>;
}
export function SAReaderVersions(props:Props) {
  return <VersionReader key={JSON.stringify(props.doc)} {...props}/>;
}
function VersionReader({doc, children, origin, canGenerate=true, renderFields, renderTranslation}:Props) {
  const {t}=useTranslation("explore"), labels=useReviewText(), [tab,setTab]=useState<"original"|SAReaderKind>("original");
  const {t: commonT}=useTranslation("common");
  const [versions,setVersions]=useState<SAReaderVersion[]>([]), [selected,setSelected]=useState("");
  const [saved,setSaved]=useState<SAReaderResult>(), [busy,setBusy]=useState(false), [readBusy,setReadBusy]=useState(false);
  const [mode,setMode]=useState<SAReaderMode>(), [dispatch,setDispatch]=useState<PendingRead>();
  const [detailBusy,setDetailBusy]=useState(false), [pollFailed,setPollFailed]=useState(false);
  const [error,setError]=useState(""), [plan,setPlan]=useState<SAReaderPlan>(), [deleting,setDeleting]=useState(false);
  const [refresh,setRefresh]=useState(0), lock=useRef(false), mounted=useRef(true), docKey=JSON.stringify(doc);
  useEffect(()=>{mounted.current=true;return ()=>{mounted.current=false;};},[]);
  const requestKey=JSON.stringify([docKey,tab]);
  const current=versions.find(v=>v.id===(dispatch?.id ?? selected)), readId=current?.id;
  const partial=!!current?.status && current.status!=="completed";
  const running=current?.status==="running";
  useEffect(()=>{
    let active=true; setVersions([]);setSelected("");setSaved(undefined);setError("");setPlan(undefined);setDeleting(false);
    const pending=pendingReads.get(requestKey);
    setDispatch(pending);setPollFailed(false);setReadBusy(tab!=="original");
    if(tab==="original")return;
    if(pending)void pending.settled.then(()=>{
      if(active){setDispatch(undefined);setRefresh(n=>n+1);}
    });
    void saReaderVersions(doc,tab).then(p=>{if(active){setVersions(p.versions);setSelected(p.versions[0]?.id || "");}})
      .catch(()=>{if(active)setError(readerUnavailable);}).finally(()=>{if(active)setReadBusy(false);});
    return ()=>{active=false;};
  },[requestKey,refresh]);
  useEffect(()=>{
    let active=true; setSaved(undefined);
    setDetailBusy(!!readId && tab!=="original");
    if (tab==="original" || !readId) return;
    void saReaderVersion(doc,tab,readId).then(v=>{if(active)setSaved(v);})
      .catch(()=>{if(active)setError(readerUnavailable);}).finally(()=>{if(active)setDetailBusy(false);});
    return ()=>{active=false;};
  },[docKey,tab,readId,current?.status,current?.completed_parts]);
  useEffect(()=>{
    if(tab==="original" || (!dispatch && !running))return;
    let active=true, timer:ReturnType<typeof setTimeout>;
    const poll=async()=>{
      try {
        const p=await saReaderVersions(doc,tab);
        if(active){
          setVersions(p.versions);setPollFailed(false);
          if(dispatch && p.versions.some(v=>v.id===dispatch.id))setSelected(dispatch.id);
        }
      } catch { if(active)setPollFailed(true); }
      if(active)timer=setTimeout(poll,1000);
    };
    timer=setTimeout(poll,600);
    return ()=>{active=false;clearTimeout(timer);};
  },[docKey,tab,dispatch,running]);
  async function action(fn:()=>Promise<void>) {
    if(lock.current)return;
    lock.current=true;setBusy(true);setError("");
    try {await fn();}
    catch(e){if(mounted.current){setError(e instanceof ApiError && e.code ? e.code : readerUnavailable);setPlan(undefined);}}
    finally {lock.current=false;if(mounted.current)setBusy(false);}
  }
  async function confirm(kind:SAReaderKind,p:SAReaderPlan,choice=p.mode) {
    if(pendingReads.has(requestKey))return;
    let finish!:()=>void;
    const pending={id:p.version,calls:p.choices?.[choice] ?? p.parts,settled:new Promise<void>(resolve=>{finish=resolve;})};
    pendingReads.set(requestKey,pending);
    setPlan(undefined);setPollFailed(false);setDispatch(pending);
    try {
      const v=await confirmSAReaderVersion(doc,kind,p.ticket,choice,p.retry_uncertain);
      if(mounted.current){setVersions(old=>[v,...old.filter(row=>row.id!==v.id)]);setSelected(v.id);setSaved(v);}
    } catch(e){
      if(mounted.current)setRefresh(n=>n+1);
      throw e;
    } finally {pendingReads.delete(requestKey);finish();if(mounted.current)setDispatch(undefined);}
  }
  const start=()=>{if(tab!=="original") void action(async()=>{
    const p=partial ? await previewSAReaderVersion(doc,tab,selected) : await previewSAReaderVersion(doc,tab);
    if(!mounted.current)return;
    if(tab==="translation" && !partial && p.confirmed_before) await confirm(tab,p);
    else {setMode(p.mode);setPlan(p);}
  });};
  const versionLabel=tab==="summary" ? t($=>$.saResearch.summaryTab) : t($=>$.saResearch.translationTab);
  const channel=plan?.route.auth_mode==="chatgpt_oauth"?"chatgpt":plan?.route.auth_mode==="claude_code_oauth"?"claude":
    plan?.route.provider==="openai"?"openai_api":"anthropic_api";
  const singleTranslation = tab==="translation" && mode==="whole";
  const outputLimit = singleTranslation ? plan?.whole_output_tokens : plan?.output_tokens;
  const requests = (mode && plan?.choices?.[mode]) || plan?.parts;
  const frozen = ["batch_article","cited_article","answer","citation","evidence"].includes(doc.kind);
  const savedOrigin = saved?.origin ?? (frozen ? origin : undefined);
  const sourceLabel = savedOrigin ? <SAReaderOrigin origin={savedOrigin} compact/> :
    <small>{t($=>$.saResearch.olderOriginMissing)}</small>;
  return <section className="sa-reader-notebook">
    <nav className="sa-review-tabs" aria-label={t($=>$.saResearch.viewBoth)}>
      {([["original",t($=>$.saResearch.sourceTab),BookOpen],["translation",t($=>$.saResearch.translationTab),Languages],
        ["summary",t($=>$.saResearch.summaryTab),AlignLeft]] as const).map(([key,label,Icon])=>
        <button key={key} type="button" aria-pressed={tab===key} disabled={busy} onClick={()=>setTab(key)}><Icon size={14}/> {label}</button>)}
    </nav>
    {tab!=="original" && <div className="sa-review-toolbar">
      {versions.length>0 && <label>{t($=>$.saResearch.versionSelect)} <select value={selected} disabled={busy || !!dispatch}
        onChange={e=>{setSelected(e.target.value);setDeleting(false);}}>
        {versions.map((v,i)=><option key={v.id} value={v.id}>
          {versions.length-i} · {v.route.model} · {commonT($=>$.executionSource.effort)}: {v.route.effort?.trim() || commonT($=>$.executionSource.unknown)}
          {" · "}{t($=>$.saResearch.versionCreated)}: {new Date(v.created_at).toLocaleString()}
        </option>)}</select></label>}
      {canGenerate && <Button icon={<Plus size={14}/>} busy={busy} disabled={readBusy || busy || !!dispatch || running ||
        (current?.status==="context_rejected" && current.can_split===false)} onClick={start}>
        {partial ? current?.status==="context_rejected" ? t($=>$.saResearch.replanSections) : t($=>$.saResearch.resumeVersion) :
          versions.length ? t($=>$.saResearch.regenerate) : tab==="summary" ? t($=>$.saResearch.generateSummary) : t($=>$.saResearch.generateTranslation)}</Button>}
      {selected && canGenerate && <IconButton icon={<Trash2 size={14}/>} disabled={busy || !!dispatch || running} label={t($=>$.saResearch.deleteVersion)} onClick={()=>setDeleting(true)}/>}
    </div>}
    {error && <p role="alert">{error==="review_summary_route_unavailable" ? t($=>$.saResearch.configureSummary) :
      error==="review_translation_route_unavailable" ? t($=>$.saResearch.configureTranslation) :
      error==="review_reader_credentials_unavailable" ? t($=>$.saResearch.unsentCredentials) :
      error==="review_reader_admission_denied" || error==="review_reader_route_changed" ? t($=>$.saResearch.unsentAdmission) :
      error==="review_reader_cannot_split" ? t($=>$.saResearch.cannotSplit) :
      error==="review_reader_no_readable_fields" ? renderTranslation && tab==="translation" ?
        t($=>$.saResearch.noArticleText) : t($=>$.saResearch.noReadableFields) :
      error==="review_application_permission_required" ? labels.runtimePermission : t($=>$.saResearch.versionFailed)} <code>{error}</code></p>}
    {(partial || dispatch) && <p role="status">{t($=>$.saResearch.savedProgress,{done:current?.completed_parts ?? 0,total:current?.parts ?? dispatch?.calls})}</p>}
    <div className={tab==="original" ? undefined : "sa-reader-parallel"}><div>{origin && <SAReaderOrigin origin={origin}/>} {children}</div>
      {tab!=="original" && <section aria-label={versionLabel}>
        {(partial || dispatch) && <div role="status">{pollFailed ? t($=>$.saResearch.progressUnavailable) :
        running ? t($=>$.saResearch.waitingForResponse) : current?.status==="outcome_unknown" ? t($=>$.saResearch.unknownPart) : current?.status==="context_rejected" ? <>
        {current.length_reason==="output" ? t($=>$.saResearch.outputCutShort) : t($=>$.saResearch.contextRejected)}
        {current.can_split===false && <p>{t($=>$.saResearch.cannotSplit)}</p>}</>
        : current?.status==="invalid_response" ? t($=>$.saResearch.invalidPart) : current?.status==="synthesis_review" ? t($=>$.saResearch.longSynthesis)
        : current?.status==="not_sent" ? (current.not_sent_reason==="credentials" ? t($=>$.saResearch.unsentCredentials) :
          current.not_sent_reason==="admission" ? t($=>$.saResearch.unsentAdmission) : t($=>$.saResearch.unsentPart))
          : dispatch && !current ? t($=>$.saResearch.checkingProgress) : null}</div>}
        {running && current.attempt && <AttemptClock {...current.attempt}/>}
        {!running && current?.failure && <FailureDetail {...current.failure}/>}
        {(saved?.text || !!saved?.retained_parts?.length) && sourceLabel}
        {saved?.text ? <div lang="zh-Hant">{tab==="summary" && !saved.mode && saved.parts>1 && <h4>{t($=>$.saResearch.segmentSummary)}</h4>}
          {saved.fields && renderFields ? renderFields(saved.fields) : tab==="translation" && renderTranslation ?
            renderTranslation(saved.text,saved.image_positions) : <MarkdownView source={saved.text} retained/>}
          {!!saved.section_summaries?.length && <details><summary>{t($=>$.saResearch.segmentSummary)}</summary>
            <ol>{saved.section_summaries.map((s,i)=><li key={i}>{sourceLabel}<MarkdownView source={s} retained/></li>)}</ol></details>}</div> :
          saved?.retained_parts?.length ? <ol lang="zh-Hant">{saved.retained_parts.map((s,i)=>{
            const part=Array.isArray(s)?s.join("\n\n"):s;
            return <li key={i}>{sourceLabel}{tab==="translation" && renderTranslation ? renderTranslation(part,undefined,true) :
              <MarkdownView source={part} retained/>}</li>;})}</ol> :
          !partial && !dispatch && !error && <p role="status">{readBusy || detailBusy ? labels.loading : t($=>$.saResearch.nothingSaved)}</p>}
      </section>}</div>
    <ConfirmDialog open={!!plan} title={t($=>$.saResearch.confirmGeneration)}
      confirmLabel={plan?.retry_uncertain ? t($=>$.saResearch.confirmRetryPart) : t($=>$.saResearch.confirmGeneration)}
      tone="primary" busy={busy} onCancel={()=>setPlan(undefined)} onConfirm={()=>{if(plan&&tab!=="original")void action(()=>confirm(tab,plan,mode));}}
      consequence={<div className="sa-reader-confirm"><p>{plan?.route.model} · {plan?.route.effort} · {reviewChannel(channel,labels)}</p>
        {plan?.origin && <SAReaderOrigin origin={plan.origin} compact/>}
        {plan?.estimated_tokens!==undefined && <p>{t($=>$.saResearch.summaryEstimate,{count:plan.estimated_tokens,target:plan.target_tokens})}</p>}
        {plan?.translation_input_tokens!==undefined && <p>{t($=>$.saResearch.translationEstimate,{
          input:singleTranslation ? plan.whole_input_tokens : plan.translation_input_tokens,
          output:singleTranslation ? plan.whole_estimated_output_tokens : plan.estimated_output_tokens,calls:requests})}</p>}
        {plan?.split_part!=null && <p>{t($=>$.saResearch.splitQuote,{part:plan.split_part,count:plan.additional_calls})}</p>}
        {outputLimit!==undefined && <p>{plan?.output_limit_enforced ? t($=>$.saResearch.translationCap,{count:outputLimit}) :
          t($=>$.saResearch.translationPlanningCap,{count:outputLimit})}</p>}
        {tab==="translation" && plan?.choices?.whole && <fieldset className="sa-reader-modes">
          <legend>{t($=>$.saResearch.translationStrategy)}</legend>
          <label><input type="radio" name="reader-mode" checked={mode==="translation"} onChange={()=>setMode("translation")}/>
            {t($=>$.saResearch.translateSections,{count:plan.choices.translation})}</label>
          <label><input type="radio" name="reader-mode" checked={mode==="whole"} onChange={()=>setMode("whole")}/>
            {t($=>$.saResearch.wholeOnce)}</label>
          {singleTranslation && <p>{t($=>$.saResearch.wholeTranslationRisk)}</p>}
        </fieldset>}
        {tab==="summary" && plan?.choices && Object.keys(plan.choices).length>1 && <fieldset className="sa-reader-modes">
          <legend>{t($=>$.saResearch.summaryStrategy)}</legend>
          {(["sections","whole"] as const).map(v=><label key={v}><input type="radio" name="reader-mode"
            checked={mode===v} onChange={()=>setMode(v)}/>{v==="whole" ? t($=>$.saResearch.wholeOnce) :
              t($=>$.saResearch.sectionsThenSynthesis,{count:plan.choices.sections!-1})}</label>)}</fieldset>}
        {plan?.choices && !plan.choices.whole && plan.mode==="sections" && <p>{t($=>$.saResearch.splitSynthesis)}</p>}
        <p>{t($=>$.saResearch.plannedCalls)}: {requests}</p>
        <p>{t($=>$.saResearch.generateCost)} {plan?.retry_uncertain && t($=>$.saResearch.confirmRetryPart)}</p></div>}/>
    <ConfirmDialog open={deleting} title={t($=>$.saResearch.deleteVersion)} confirmLabel={t($=>$.saResearch.deleteVersion)}
      tone="danger" busy={busy} onCancel={()=>setDeleting(false)} onConfirm={()=>{if(tab!=="original")void action(async()=>{
        await deleteSAReaderVersion(doc,tab,selected);if(mounted.current){setDeleting(false);setRefresh(n=>n+1);}
      });}} consequence={<p className="sa-reader-confirm">{t($=>$.saResearch.deleteVersionConfirm)}</p>}/>
  </section>;
}
