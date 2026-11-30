import { useTranslation } from "react-i18next";

import type { ScheduleSourceState } from "./api";
import { StatusBadge } from "./ui";

export function SourceRunProgress({
  sourceLabel,
  running,
  progress,
}: {
  sourceLabel: string;
  running: boolean;
  progress: ScheduleSourceState["progress"];
}) {
  const { t } = useTranslation("settings");
  if (!running) return null;

  const done = progress?.done ?? 0, total = progress?.total ?? 0;
  const known = progress !== null
    && typeof progress.done === "number" && typeof progress.total === "number"
    && Number.isFinite(progress.done)
    && Number.isFinite(progress.total)
    && total > 0;
  const safeDone = known ? Math.max(0, done) : 0;
  const boundedDone = known ? Math.min(safeDone, total) : 0;
  const percent = known
    ? Math.max(0, Math.min(100, Math.round((boundedDone / total) * 100)))
    : 0;

  return (
    <div className="source-run-progress" data-progress={known ? "known" : "indeterminate"}>
      <StatusBadge state="running" label={t(($) => $.actions.running)} />
      {known ? (
        <>
          <div className="source-run-current">
            {progress.current || t(($) => $.dataSources.schedule.progress)}
          </div>
          <div
            className="source-run-track"
            role="progressbar"
            aria-label={t(($) => $.dataSources.schedule.progressAria, { sourceId: sourceLabel })}
            aria-valuemin={0}
            aria-valuemax={progress.total}
            aria-valuenow={boundedDone}
          >
            <span className="source-run-track-fill" style={{ width: `${percent}%` }} />
          </div>
          <div className="source-run-counts muted tiny">
            {safeDone} / {progress.total} · {percent}%
          </div>
        </>
      ) : null}
    </div>
  );
}
