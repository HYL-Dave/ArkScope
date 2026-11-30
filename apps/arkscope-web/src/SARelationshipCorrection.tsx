import { useEffect, useRef, useState } from "react";
import { Check, X } from "lucide-react";
import { ApiError, getSAArticleReviewCapabilities, previewSAArticleRelationship, decideSAArticleRelationship,
  type ResearchTarget, type SAHumanAction, type SAHumanBefore, type SAReviewCapabilities, type SAFocusSlot, type SAReviewEventDates } from "./api";
import { Button, IconButton } from "./ui/Button";
import { reviewRequestId, useReviewText } from "./saReviewPresentation";
import "./SAArticleReview.css";

export function SARelationshipCorrection({ target, articleId, stockLinkId, backgroundRelationId, decisionId, eventSelection, onDone, onClose }: {
  target: ResearchTarget; articleId?: string; stockLinkId?: number; backgroundRelationId?: string;
  decisionId?: string; eventSelection?: {event: SAReviewEventDates; unitId: string; title: string; source:string}; onDone?: () => void; onClose?: () => void;
}) {
  const text = useReviewText(), inflight = useRef(false), request = useRef<string>();
  const [cap, setCap] = useState<SAReviewCapabilities>(), [reason, setReason] = useState("");
  const [kind, setKind] = useState(eventSelection ? (stockLinkId == null ? "link_event_article" : "replace_link")
    : backgroundRelationId ? "background" : "set_focus");
  const [slot, setSlot] = useState<SAFocusSlot>("entry_main");
  const [replacement, setReplacement] = useState(eventSelection ? articleId ?? "" : "");
  const [prepared, setPrepared] = useState<{ action: SAHumanAction; before: SAHumanBefore }>();
  const [busy, setBusy] = useState(false), [failed, setFailed] = useState(false), [saved, setSaved] = useState(false);
  const [errorCode,setErrorCode] = useState<string | null>(null);
  useEffect(() => { let active = true; void getSAArticleReviewCapabilities().then(value => { if (active) setCap(value); }).catch(() => { if (active) setFailed(true); }); return () => { active = false; }; }, []);
  const change = (value: string, field: "reason" | "kind") => { field === "reason" ? setReason(value) : setKind(value); setPrepared(undefined); request.current = undefined; setSaved(false); };
  const run = async (apply: boolean) => {
    if (inflight.current || !cap?.can_write || !reason.trim()) return;
    inflight.current = true; setBusy(true); setFailed(false); setErrorCode(null);
    try {
      if (apply && prepared) {
        request.current ??= reviewRequestId();
        await decideSAArticleRelationship(prepared.action, prepared.before, request.current);
        setSaved(true); setPrepared(undefined); onDone?.();
      } else {
        const action: SAHumanAction = {
          kind: kind === "background" || kind === "incidental" ? "correct_background" : kind as SAHumanAction["kind"],
          target, article_id: kind === "replace_link" ? replacement.trim() : articleId ?? null, role: null, subtype: null, event_id: null,
          selected_stock_link_ids: stockLinkId == null ? [] : [stockLinkId],
          selected_background_relation_ids: backgroundRelationId ? [backgroundRelationId] : [],
          selected_decision_ids: decisionId ? [decisionId] : [], reason: reason.trim(), actor: cap.actor,
          tier: kind === "background" || kind === "incidental" ? kind : null,
          focus_slot: kind === "set_focus" || kind === "clear_focus_override" ? slot : null,
          ...(eventSelection && {role:eventSelection.event.key.role, subtype:eventSelection.event.action,
            event_id:eventSelection.unitId, lineage_id:eventSelection.event.key.lineage_id,
            event_anchor_date:eventSelection.event.key.event_anchor_date,review_source:eventSelection.source}),
        };
        setPrepared(await previewSAArticleRelationship(action, reviewRequestId()));
      }
    } catch (e) { setFailed(true); setErrorCode(e instanceof ApiError ? e.code : null); }
    finally { inflight.current = false; setBusy(false); }
  };
  return <section className="sa-review-correction" aria-label={text.humanTitle}>
    <header className="sa-review-toolbar"><h3>{text.humanTitle}</h3>{onClose && <IconButton label={text.close} icon={<X size={16} />} onClick={onClose} />}</header>
    {eventSelection ? <><p>{eventSelection.event.symbol} · {eventSelection.event.key.event_anchor_date} · {eventSelection.event.action === "entry" ? text.portfolioEntry : text.portfolioExit}</p>
      <p>{text.currentEventArticle}: {eventSelection.event.current_link?.title || eventSelection.event.current_link?.article_id || text.noEventLink}</p>
      <p>{text.newEventArticle}: {eventSelection.title}</p></> : <p>{target.target_key} · {articleId}</p>}
    {!eventSelection && <label>{text.action}<select value={kind} disabled={busy} onChange={e => change(e.target.value, "kind")}>
      {backgroundRelationId ? <><option value="background">{text.background}</option><option value="incidental">{text.incidental}</option><option value="revoke_background">{text.revokeBackground}</option></>
        : <><option value="set_focus">{text.setFocus}</option><option value="clear_focus_override">{text.clearFocus}</option>{stockLinkId != null && <>
          <option value="accept_proposal">{text.acceptLink}</option><option value="replace_link">{text.replaceLink}</option>
          <option value="reject_relationship">{text.reject}</option></>}</>}
    </select></label>}
    {(kind === "set_focus" || kind === "clear_focus_override") && <label>{text.focusSlot}<select value={slot} disabled={busy}
      onChange={e => { setSlot(e.target.value as SAFocusSlot); setPrepared(undefined); request.current = undefined; setSaved(false); }}>
      <option value="entry_main">{text.entryMain}</option><option value="latest_analysis">{text.latestAnalysis}</option>
      <option value="exit_main">{text.exitMain}</option></select></label>}
    {kind === "replace_link" && !eventSelection && <label>{text.replacementArticle}<input value={replacement} disabled={busy} maxLength={64}
      onChange={e => { setReplacement(e.target.value); setPrepared(undefined); request.current = undefined; setSaved(false); }} /></label>}
    <label>{text.reason}<textarea value={reason} maxLength={2000} onChange={e => change(e.target.value, "reason")} disabled={busy} /></label>
    {failed && <p role="alert">{!eventSelection ? text.error : errorCode === "relationship_review_article_changed" ? text.eventArticleChanged
      : errorCode === "relationship_event_article_protected" ? text.eventArticleProtected
      : errorCode === "relationship_stale_human_before_image" || errorCode === "relationship_link_slot_occupied" ? text.eventSlotChanged
      : text.eventCorrectionFailed}</p>}
    {!cap?.can_write && <p role="status">{text.unavailable}</p>}
    {prepared && <><p>{text.correctionWarning}</p>{!!prepared.before.canonical_entry_ids?.length &&
      <p>{text.priorEntryRef}: {prepared.before.canonical_entry_ids.join(", ")}</p>}{eventSelection
      ? <details><summary>{text.before}</summary><pre className="sa-review-before">{JSON.stringify(prepared, null, 2)}</pre></details>
      : <pre className="sa-review-before">{JSON.stringify(prepared, null, 2)}</pre>}</>}
    {saved && <p role="status">{text.saved}</p>}
    <Button disabled={!!eventSelection && saved || !cap?.can_write || !reason.trim() || (!backgroundRelationId && !target.period_id) || (kind === "replace_link" && !replacement.trim())} busy={busy}
      tone={prepared ? "primary" : "secondary"} icon={<Check size={16} />} onClick={() => void run(!!prepared)}>
      {text[prepared ? "confirm" : "inspect"]}
    </Button>
  </section>;
}
