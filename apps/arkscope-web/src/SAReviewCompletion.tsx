import { useEffect, useRef, useState } from "react";
import { ArrowLeft, ArrowRight, RefreshCw, X } from "lucide-react";
import { getSAArticleReviewCompletion, type SACompletionPage } from "./api";
import { IconButton } from "./ui/Button";
import { reviewCode, reviewStatus, useReviewText } from "./saReviewPresentation";
import { FailureNotice } from "./SAReviewTransport";
import { SAAnswerReader } from "./SAAnswerReader";

type ReaderProps = {batchId: string; unitId: string; onClose: () => void; canTranslate?: boolean};
function CompletionReader({ batchId, unitId, onClose, canTranslate = false }: ReaderProps) {
  const text = useReviewText(), snapshot = useRef<string>();
  const [page, setPage] = useState<SACompletionPage>(), [round, setRound] = useState(0);
  const [reload, setReload] = useState(0);
  const [busy, setBusy] = useState(true), [error, setError] = useState(false);
  useEffect(() => {
    let active = true; setBusy(true); setError(false); setPage(undefined);
    void getSAArticleReviewCompletion(batchId, unitId, round,
      { full: true, snapshot_id: snapshot.current }).then(value => {
      if (!active) return;
      const unavailable = value.status !== "ok";
      setError(unavailable); setPage(value);
      if (value.snapshot_id) snapshot.current = value.snapshot_id;
    }).catch(() => { if (active) setError(true); }).finally(() => { if (active) setBusy(false); });
    return () => { active = false; };
  }, [batchId, unitId, round, reload]);
  const move = (next: number) => { snapshot.current = undefined; setRound(next); };
  return <section className="sa-review-evidence" aria-label={text.answerAttempts}>
    <header className="sa-review-toolbar"><h3>{text.answerAttempts}</h3>
      <nav className="sa-review-toolbar" aria-label={text.roundLabel}>
        <IconButton label={text.previousAnswer} icon={<ArrowLeft size={16} />} disabled={busy || round === 0} onClick={() => move(round - 1)} />
        <span>{text.roundLabel}: {round + 1} / {page?.completion?.round_count ?? text.unknown}</span>
        <IconButton label={text.nextAnswer} icon={<ArrowRight size={16} />} disabled={busy || error || round + 1 >= (page?.completion?.round_count ?? 0)} onClick={() => move(round + 1)} />
      </nav>
      <IconButton label={text.refresh} icon={<RefreshCw size={16} />} disabled={busy}
        onClick={() => { move(round); setReload(value => value + 1); }} />
      <IconButton label={text.close} icon={<X size={16} />} onClick={onClose} />
    </header>
    {busy && <p role="status">{text.loading}</p>}
    {error && <p role="alert">{text.pageGap}</p>}
    {!busy && !error && page?.status === "ok" && <>
      <p>{text.attemptStatus}: <strong>{reviewStatus(page.answer_status, text)}</strong></p>
      <p>{text.completionStop}: {reviewCode(page.completion?.stop, text)}
        {page.completion?.stop && <code className="sa-review-meta">{page.completion.stop}</code>}</p>
      {page.response_status && <p>{text.responseStatus}: {reviewCode(page.response_status, text)}
        <code className="sa-review-meta">{page.response_status}</code></p>}
      <dl className="sa-review-usage">
        <div><dt>{text.model}</dt><dd>{page.model ?? text.unknown}</dd></div>
        <div><dt>{text.inputUsed}</dt><dd>{page.usage?.input_tokens ?? text.unknown}</dd></div>
        <div><dt>{text.outputUsed}</dt><dd>{page.usage?.output_tokens ?? text.unknown}</dd></div>
        <div><dt>{text.actualCost}</dt><dd>{page.usage?.cost_usd ?? text.unknown}</dd></div>
        <div><dt>{text.correctionCount}</dt><dd>{page.correction_count ?? 0}</dd></div>
      </dl>
      <FailureNotice category={page.failure_category} failure={page.failure} />
      {page.feedback && <p>{text.reasonCode}: {reviewCode(page.feedback.code, text)}
        <code className="sa-review-meta">{page.feedback.code}</code>
        {page.feedback.locations.map(path => <code className="sa-review-meta" key={path}>{path}</code>)}</p>}
      {!!page.feedback?.issues?.length && <details>
        <summary>{text.repairDetails}</summary>
        <ul>{page.feedback.issues.map((issue, index) => <li key={index}>
          <span>{reviewCode(issue.rule, text)}</span> <code>{issue.location}</code>
          {issue.limit !== undefined && <span> ({issue.limit})</span>}
          {issue.allowed_fixes?.map(fix => <p key={fix}>{reviewCode(fix, text)}</p>)}
        </li>)}</ul>
        <pre className="sa-review-answer-text">{JSON.stringify(page.feedback.issues, null, 2)}</pre>
      </details>}
      {page.body_status === "absent" ? <p>{text.noAnswerText}</p> : <SAAnswerReader value={page.text ?? ""} references={page.reference_ids} articles={page.source_articles}
        location={{batchId,unitId,round,snapshot:page.snapshot_id ?? undefined}} canTranslate={canTranslate && !!page.snapshot_id}/>}
    </>}
  </section>;
}
export function SAReviewCompletion(props: ReaderProps) {
  return <CompletionReader key={`${props.batchId}:${props.unitId}`} {...props} />;
}
