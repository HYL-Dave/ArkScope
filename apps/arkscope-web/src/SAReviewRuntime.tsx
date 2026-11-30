import { useEffect, useRef, useState } from "react";
import { Play, RefreshCw, ShieldCheck } from "lucide-react";
import {
  ApiError, getSAArticleReviewRuntime, retrySAArticleReviewRuntime,
  previewSAArticleReviewCapability, startSAArticleReviewCapability, getSAArticleReviewCapability,
  type SAReviewRuntime as Runtime, type SAReviewCapabilityCheck,
} from "./api";
import { Button } from "./ui/Button";
import { ConfirmDialog } from "./ui/ConfirmDialog";
import { reviewChannel, reviewCode, reviewRequestId, useReviewText } from "./saReviewPresentation";
import { FailureNotice } from "./SAReviewTransport";

export function SAReviewRuntime({ onReady }: { onReady: () => void }) {
  const text = useReviewText();
  const [runtime, setRuntime] = useState<Runtime>(), [revision, setRevision] = useState(0);
  const [probe, setProbe] = useState<SAReviewCapabilityCheck>(), [confirm, setConfirm] = useState(false);
  const [busy, setBusy] = useState(false), [errorCode, setErrorCode] = useState<string>();
  const busyRef = useRef(false), ready = useRef(false), changed = useRef(onReady);
  const command = useRef<{ preview_id: string; request_id: string }>();
  changed.current = onReady;
  useEffect(() => {
    let active = true, timer: number | undefined;
    const read = async () => {
      try {
        const value = await getSAArticleReviewRuntime();
        if (!active) return;
        setRuntime(value);
        if (value.state === "ready" && !ready.current) changed.current();
        ready.current = value.state === "ready";
        if (value.state === "starting") timer = window.setTimeout(() => { void read(); }, 1000);
      } catch (failure) {
        if (active) setErrorCode(failure instanceof ApiError ? failure.code ?? "review_setup_unavailable" : "review_setup_unavailable");
      }
    };
    void read();
    return () => { active = false; window.clearTimeout(timer); };
  }, [revision]);
  useEffect(() => {
    if (!probe || probe.status !== "running") return;
    let active = true, timer: number | undefined;
    const read = async () => {
      try {
        const value = await getSAArticleReviewCapability(probe.preview_id);
        if (!active) return;
        setProbe(value);
        if (value.status === "passed") { changed.current(); setRevision(old => old + 1); }
        if (value.status === "running") timer = window.setTimeout(() => { void read(); }, 2000);
      } catch (failure) {
        if (active) setErrorCode(failure instanceof ApiError ? failure.code ?? "review_probe_status_unavailable" : "review_probe_status_unavailable");
      }
    };
    timer = window.setTimeout(() => { void read(); }, 2000);
    return () => { active = false; window.clearTimeout(timer); };
  }, [probe?.preview_id, probe?.status, revision]);
  const perform = async (action: () => Promise<void>) => {
    if (busyRef.current) return;
    busyRef.current = true; setBusy(true); setErrorCode(undefined);
    try { await action(); }
    catch (failure) { setErrorCode(failure instanceof ApiError ? failure.code ?? "review_setup_unavailable" : "review_setup_unavailable"); }
    finally { busyRef.current = false; setBusy(false); }
  };
  const preview = () => perform(async () => {
    const value = await previewSAArticleReviewCapability(reviewRequestId());
    command.current = undefined; setProbe(value);
  });
  const start = () => perform(async () => {
    if (!probe || probe.status !== "preview" || !runtime?.can_spend) return;
    command.current ??= { preview_id: probe.preview_id, request_id: reviewRequestId() };
    // A lost HTTP response is replayed with the same command, never a new spend.
    const value = await startSAArticleReviewCapability(command.current);
    setProbe(value); setConfirm(false);
    if (value.status === "passed") { changed.current(); setRevision(old => old + 1); }
  });
  const reason = errorCode ?? runtime?.reason_code;
  const combinationClosed = runtime?.capability?.status === "unavailable";
  const details = probe && <dl className="sa-review-summary">
    <div><dt>{text.model}</dt><dd>{probe.model}</dd></div>
    <div><dt>{text.channel}</dt><dd>{reviewChannel(probe.adapter, text)}</dd></div>
    <div><dt>{text.probeEffort}</dt><dd>{probe.effort}</dd></div>
    <div><dt>{text.probeInitialCalls}</dt><dd>{probe.initial_calls}</dd></div>
    <div><dt>{text.probeMaximumCalls}</dt><dd>{probe.max_calls}</dd></div>
  </dl>;
  const status = probe && ({ preview: text.probePreviewReady, running: text.running, passed: text.probePassed,
    failed: text.failed, unknown: text.outcomeUnknown }[probe.status]);
  return <section className="sa-review-runtime" aria-label={text.runtimeTitle}>
    <div className="sa-review-toolbar">
      <strong>{runtime?.state === "ready" ? text.runtimeReady : runtime?.state === "starting" ? text.runtimeStarting : text.runtimeUnavailable}</strong>
      {runtime?.state !== "ready" && <Button disabled={busy || !runtime?.can_write || runtime.state === "starting"}
        onClick={() => { void perform(async () => {
          await retrySAArticleReviewRuntime(reviewRequestId()); setRevision(value => value + 1);
        }); }}><RefreshCw size={16} />{text.runtimeRetry}</Button>}
      <Button disabled={busy || !runtime?.can_write || runtime.state !== "ready" || probe?.status === "running" || combinationClosed}
        onClick={() => { void preview(); }}><ShieldCheck size={16} />{text.probePreview}</Button>
    </div>
    {!!runtime?.channels.length && <dl className="sa-review-summary">{runtime.channels.map(channel => <div key={channel.adapter}>
      <dt>{reviewChannel(channel.adapter, text)}</dt><dd>{channel.status === "capability_check_available" ? text.probeAvailable : text.probeUnavailable}</dd>
    </div>)}</dl>}
    {runtime?.capability && <div role="status">
      <p>{runtime.capability.status === "passed" ? text.probePassed
        : runtime.capability.status === "not_checked" ? text.probeOptional
        : runtime.capability.status === "required" ? text.probeRequired : text.probeUnavailable}</p>
      {runtime.capability.model && <p>{reviewChannel(runtime.capability.adapter, text)} · {runtime.capability.model} · {runtime.capability.effort}</p>}
      {runtime.capability.status === "passed" && <dl className="sa-review-summary">
        <div><dt>{text.probeCheckedAt}</dt><dd>{runtime.capability.checked_at}</dd></div>
        <div><dt>{text.probeCheckedSdk}</dt><dd>{runtime.capability.sdk_version}</dd></div>
      </dl>}
      {runtime.capability.reason_code && <p>{reviewCode(runtime.capability.reason_code, text)} <code>{runtime.capability.reason_code}</code></p>}
    </div>}
    {reason && <p role="alert" className="sa-review-notice">{reviewCode(reason, text)} <code>{reason}</code></p>}
    {probe && <>
      <p role="status">{status}</p>{details}
      {probe.reason_code && <p role="alert">{reviewCode(probe.reason_code, text)} <code>{probe.reason_code}</code></p>}
      {probe.failure_stage && <p>{probe.failure_stage === "dossier" ? text.probeReading : text.probeComparison}; {text.probeAttempt}: {probe.failure_attempt ?? text.unknown}</p>}
      <FailureNotice failure={probe.failure} />
      <p>{text.callsUsed}: {probe.dispatched_calls} / {probe.max_calls}</p>
      {(probe.status === "passed" || probe.calls_completed > 0) && <p>{text.inputUsed}: {probe.usage.input_tokens ?? text.unknown}; {text.outputUsed}: {probe.usage.output_tokens ?? text.unknown}; {text.actualCost}: {probe.usage.cost_usd ?? text.unknown}</p>}
      {probe.status === "preview" && <Button disabled={busy || !runtime?.can_spend} onClick={() => setConfirm(true)}>
        <Play size={16} />{text.probeRun}</Button>}
      {probe.status === "running" && errorCode && <Button onClick={() => setRevision(value => value + 1)}>
        <RefreshCw size={16} />{text.refresh}</Button>}
    </>}
    <ConfirmDialog open={confirm} title={text.probeConfirmTitle} confirmLabel={text.probeConfirm}
      tone="primary" busy={busy} onCancel={() => setConfirm(false)} onConfirm={() => { void start(); }}
      consequence={<div className="sa-review-start-consequence">{details}<p>{text.probeQuotaWarning}</p><p>{text.probeNoWrite}</p></div>} />
  </section>;
}
