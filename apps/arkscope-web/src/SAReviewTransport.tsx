import type { SAReviewFailure, SAReviewRetryPolicy, SAReviewTransportCounts } from "./api";
import { reviewCode, useReviewText } from "./saReviewPresentation";

export function RetrySummary({ policy, enabled = policy?.enabled, applicable = policy?.available !== false }: {
  policy?: SAReviewRetryPolicy; enabled?: boolean; applicable?: boolean;
}) {
  const text = useReviewText();
  if (!applicable) return null;
  return <div className="sa-review-retry-summary">
    <p>{text.autoTransportRetry}: <strong>{enabled === undefined ? text.unknown : enabled ? text.retryOn : text.retryOff}</strong></p>
    {policy && <dl className="sa-review-summary">
      <dt>{text.rateRetryLimit}</dt><dd>{policy.rate.max_retries} / {policy.rate.max_wait_seconds} {text.waitSeconds}</dd>
      <dt>{text.overloadRetryLimit}</dt><dd>{policy.overload.max_retries} / {policy.overload.max_wait_seconds} {text.waitSeconds}</dd>
    </dl>}
  </div>;
}

export function RetryHistory({ counts }: { counts?: SAReviewTransportCounts | null }) {
  const text = useReviewText();
  if (!counts?.history?.length) return null;
  return <details><summary>{text.retryHistory}</summary><ol>{counts.history.map((entry, index) =>
    <li key={index}>
      <p>{entry.category === "rate" ? text.rateRejected : text.overloadRejected} · {text.providerHttpStatus}: {entry.http_status} · {entry.ordinal}</p>
      <p>{text.plannedWait}: {entry.delay_seconds} {text.waitSeconds} · {text.recordedWait}: {entry.waited_seconds} {text.waitSeconds}</p>
      <p>{text[entry.status === "waiting" ? "retryWaiting" : entry.status === "sent" ? "retrySent" : "retryStopped"]}</p>
      {entry.wait_unconfirmed && <p>{text.retryWaitUnconfirmed}</p>}
    </li>)}</ol></details>;
}

export function FailureNotice({ category, failure }: { category?: string | null; failure?: SAReviewFailure | null }) {
  const text = useReviewText();
  if (!category && !failure) return null;
  const detailLabel = reviewCode(failure?.detail, text);
  return <div className="sa-review-notice">
    {category && <p>{reviewCode(category, text)} <code>{category}</code></p>}
    {failure && <p>{text.failureCause}: {detailLabel === text.unknown ? reviewCode(failure.kind, text) : detailLabel}
      {" "}<code>{failure.detail ?? failure.kind}</code></p>}
    {failure?.http_status != null && <p>{text.providerHttpStatus}: {failure.http_status}</p>}
    {category === "output_exhausted" && <p>{text.outputLimitNotTime}</p>}
    {category && ["local_timeout", "provider_timeout", "outcome_unknown"].includes(category) && <p>{text.timeoutUnknown}</p>}
  </div>;
}
