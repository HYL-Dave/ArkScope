import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import type { SAReviewPage } from "./api";
import { useReviewText } from "./saReviewPresentation";

function duration(seconds: number) {
  const n = Math.floor(Math.max(0, seconds));
  return [Math.floor(n / 3600), Math.floor(n / 60) % 60, n % 60]
    .map((part, index) => index ? String(part).padStart(2, "0") : String(part)).join(":");
}

export function SAReviewActivity({ report, live }: { report: SAReviewPage; live: boolean }) {
  const text = useReviewText(), { i18n } = useTranslation();
  const [now, setNow] = useState(Date.now);
  const timing = report.execution?.timing, progress = report.execution?.progress;
  useEffect(() => {
    if (!live) return;
    setNow(Date.now());
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [live]);
  const last = timing?.updated_at ? Date.parse(timing.updated_at) : NaN;
  const elapsed = timing?.elapsed_seconds;
  return <dl className="sa-review-usage sa-review-activity">
    {elapsed != null && <div><dt>{text.elapsedWall}</dt><dd>{duration(elapsed +
      (live && Number.isFinite(last) ? Math.max(0, now - last) / 1000 : 0))}</dd></div>}
    {report.transport?.inference_seconds != null && <div><dt>{text.inferenceSeconds}</dt>
      <dd>{report.transport.inference_seconds.toLocaleString(i18n.language, { maximumFractionDigits: 1 })}</dd></div>}
    {Number.isFinite(last) && <div><dt>{text.progressUpdated}</dt><dd><time dateTime={timing!.updated_at!}>
      {new Intl.DateTimeFormat(i18n.language, { dateStyle: "short", timeStyle: "medium" }).format(last)}</time></dd></div>}
    {!!progress?.reading_now && <div><dt>{text.readingNow}</dt><dd>{progress.reading_now}</dd></div>}
    {!!progress?.comparing_now && <div><dt>{text.comparingNow}</dt><dd>{progress.comparing_now}</dd></div>}
  </dl>;
}
