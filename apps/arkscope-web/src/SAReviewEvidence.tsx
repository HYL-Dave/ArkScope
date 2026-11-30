import { useEffect, useState } from "react";
import { RefreshCw, X } from "lucide-react";
import { getSAArticleReviewAsset, getSAArticleReviewEvidence, type SAReviewEvidencePage, type SAReviewEvidenceRow } from "./api";
import { IconButton } from "./ui/Button";
import { SAReaderVersions } from "./SAReaderVersions";
import { ArticleLink, OriginalLink } from "./SASavedArticle";
import { useReviewText } from "./saReviewPresentation";
import "./SAArticleReview.css";

function RetainedImage({ row, decisionId }: { row: Extract<SAReviewEvidenceRow, { kind: "paragraph" | "image" }>; decisionId: string }) {
  const text = useReviewText();
  const [src, setSrc] = useState<string>(), [failed, setFailed] = useState(false);
  useEffect(() => {
    let active = true, url: string | undefined;
    setFailed(false); setSrc(undefined);
    if (!row.decoded_pixel_sha256) { setFailed(true); return; }
    void getSAArticleReviewAsset(row.decoded_pixel_sha256, decisionId).then(blob => {
      if (active) { url = URL.createObjectURL(blob); setSrc(url); }
    }).catch(() => { if (active) setFailed(true); });
    return () => { active = false; if (url) URL.revokeObjectURL(url); };
  }, [row.decoded_pixel_sha256, decisionId]);
  return <figure className="sa-review-image">
    {src ? <img src={src} alt={[text.chart, row.article_id].join(" ")} width={row.width} height={row.height} />
      : <p role="status">{text[failed ? "imageUnavailable" : "loading"]}</p>}
    <figcaption>{[text.chart, row.article_id, row.caption].filter(Boolean).join(" · ")}</figcaption>
  </figure>;
}

function EvidenceReader({ decisionId, onClose }: { decisionId: string; onClose?: () => void }) {
  const text = useReviewText();
  const [page, setPage] = useState<SAReviewEvidencePage>();
  const [reload, setReload] = useState(0);
  const [busy, setBusy] = useState(false), [error, setError] = useState(false);
  useEffect(() => {
    let active = true; setBusy(true); setError(false); setPage(undefined);
    async function read() {
      let offset=0, snapshot: string | undefined;
      const rows: SAReviewEvidenceRow[] = [];
      while (active) {
        const next=await getSAArticleReviewEvidence(decisionId,{offset,limit:8,full:true,snapshot_id:snapshot});
        if (!active) return;
        if (next.status !== "ok" || snapshot && next.snapshot_id !== snapshot) throw Error("evidence_changed");
        snapshot=next.snapshot_id ?? undefined;
        rows.push(...(next.rows ?? []));
        const more=next.pagination?.next_offset;
        if (more == null) { setPage({...next,rows}); return; }
        if (!snapshot || more <= offset || more !== rows.length) throw Error("evidence_page_invalid");
        offset=more;
      }
    }
    void read().catch(()=>{if(active)setError(true);}).finally(()=>{if(active)setBusy(false);});
    return ()=>{active=false;};
  }, [decisionId, reload]);
  return <section className="sa-review-evidence" aria-label={text.evidence}>
    <header className="sa-review-toolbar"><h3>{text.evidence}</h3>
      <IconButton label={text.refresh} icon={<RefreshCw size={16} />} onClick={() => setReload(v => v + 1)} />
      {onClose && <IconButton label={text.close} icon={<X size={16} />} onClick={onClose} />}
    </header>
    {error && <div role="alert">{text.pageGap}</div>}
    {busy && <p role="status">{text.loading}</p>}
    {!error && page?.rows?.map((row, index) => {
      const segmentLabel = row.kind === "target_answer" ? text.modelAnswer : row.kind === "dossier_gap"
        ? text.evidenceGap : row.kind === "gap_assessment" ? text.gapAssessment : text.paragraph;
      const source = row.article_title ? <ArticleLink id={row.article_id} title={row.article_title} url={row.article_url}/> : row.article_id;
      const body = row.kind === "image" ? <RetainedImage row={row} decisionId={decisionId} /> : <div>
      {row.kind === "target_answer" ? <>
        <h4>{text.modelAnswer}</h4>
        <p>{text.articles}: {source}</p>
        <p>{text.target}: {[text[row.target.level], row.target.target_key, row.target.identity_id, row.target.period_id].filter(Boolean).join(" / ")}</p>
        <p><strong>{text[row.decision_status]}</strong></p>
        {row.reason_code && <p>{text.reasonCode}: {text[row.reason_code]} ({row.reason_code})</p>}
        {row.field !== null && <><h5>{text[row.field === "reason" ? "reason" : "missingEvidence"]}</h5><p className="sa-review-answer-text">{row.text}</p></>}
        <p>{text.noRelationshipWrite}</p>
      </> : row.kind === "dossier_gap" || row.kind === "gap_assessment" ? <div className="sa-review-gap">
        <h4>{segmentLabel}</h4>
        <p>{text.articles}: {source}</p>
        <p>{text.gapId}: {row.gap_id}</p>
        {row.kind === "dossier_gap" ? <>
          <p>{text.source}: {text[row.origin === "system" ? "systemOrigin" : "model"]}</p>
          <p>{text[row.assessment_required ? "assessmentRequired" : "noAssessmentRequired"]}</p>
        </> : <>
          <p>{row.target_key !== null ? text.target : text.events}: {row.target_key ?? row.event_id}</p>
          <p><strong>{text[row.impact]}</strong></p>
        </>}
        <p className="sa-review-answer-text">{row.text}</p>
      </div> : <><h4>{text.paragraph} · {source}</h4><blockquote className="sa-review-original">{row.text}</blockquote></>}
    </div>;
      return <section className="sa-reader-evidence-row" key={index}>
        {row.kind==="image" && <h4>{source}</h4>}<OriginalLink url={row.article_url}/>
        {page.snapshot_id && (row.kind==="image" ? row.caption : row.text) ?
          <SAReaderVersions origin={{basis:row.kind==="image"?"caption":row.kind==="paragraph"?"excerpt":"answer",
            articles:[{id:row.article_id,title:row.article_title || row.article_id,published:row.article_published ?? null}]}}
            doc={{kind:"evidence",decision:decisionId,offset:index,snapshot_id:page.snapshot_id}}>{body}</SAReaderVersions> : body}
      </section>;
    })}

  </section>;
}
export function SAReviewEvidence(props: { decisionId: string; onClose?: () => void }) {
  return <EvidenceReader key={props.decisionId} {...props} />;
}
