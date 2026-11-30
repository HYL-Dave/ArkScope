import { useTranslation } from "react-i18next";
import type { IBKRNewsAggregate, IBKRNewsRequests } from "../api";
import type { IBKRNewsHeadlineCounts } from "../marketDataDisplay";
import { formatSystemTimestamp } from "../timeDisplay";
import type { SettingsT } from "./settingsCopy";

export function ibkrNewsStageLabel(stage: unknown, t: SettingsT): string | null {
  switch (stage) {
    case "startup": return t(($) => $.dataSources.schedule.watchdog.stages.starting);
    case "connect": return t(($) => $.dataSources.schedule.watchdog.stages.connecting);
    case "discovery": return t(($) => $.ibkrNews.stages.discovery);
    case "qualification": return t(($) => $.dataSources.schedule.watchdog.stages.qualification);
    case "headlines": return t(($) => $.ibkrNews.stages.headlines);
    case "body": return t(($) => $.ibkrNews.stages.body);
    case "retry": return t(($) => $.ibkrNews.stages.retry);
    case "pacing": return t(($) => $.ibkrNews.stages.pacing);
    case "commit": return t(($) => $.dataSources.schedule.watchdog.stages.committing);
    case "cleanup": return t(($) => $.dataSources.schedule.watchdog.stages.disconnecting);
    case "complete": return t(($) => $.dataSources.schedule.watchdog.stages.complete);
    default: return null;
  }
}

export function IBKRNewsDiagnostics({ diagnostics, headlineCounts }: {
  diagnostics: IBKRNewsRequests;
  headlineCounts?: IBKRNewsHeadlineCounts | null;
}) {
  const { t } = useTranslation("settings");
  const unknown = t(($) => $.ibkrNews.unmeasured);
  const number = (value: number | null | undefined) => typeof value === "number" && Number.isFinite(value) && value >= 0 ? value.toLocaleString(undefined, { maximumFractionDigits: 3 }) : unknown;
  const coverage = diagnostics.coverage === "verified" ? t(($) => $.ibkrNews.verified) : diagnostics.coverage === "incomplete" ? t(($) => $.ibkrNews.incomplete) : diagnostics.coverage === "not_requested" ? t(($) => $.ibkrNews.notRequested) : t(($) => $.ibkrNews.unverified);
  const stage = ibkrNewsStageLabel(diagnostics.stage, t);
  function table(rows: IBKRNewsAggregate[], combined = false) {
    return <div className="ibkr-news-table"><table><thead><tr><th>{t(($) => $.ibkrNews.providers)}</th><th>{t(($) => $.ibkrNews.completed)}</th><th>{t(($) => $.ibkrNews.empty)}</th><th>{t(($) => $.ibkrNews.timeout)}</th><th>{t(($) => $.ibkrNews.denied)}</th><th>{t(($) => $.ibkrNews.samples)}</th><th>{t(($) => $.ibkrNews.median)}</th><th>{t(($) => $.ibkrNews.p95)}</th><th>{t(($) => $.ibkrNews.maximum)}</th><th>{t(($) => $.ibkrNews.bodyCompleted)}</th><th>{t(($) => $.ibkrNews.bodyTimeouts)}</th></tr></thead><tbody>{rows.map((row, index) => <tr key={index}>
      <td>{combined ? row.providers?.join(" + ") : row.provider}{row.not_requested ? <span className="muted tiny"> {t(($) => $.ibkrNews.notRequested)}</span> : null}</td>
      {[row.completed, row.empty, row.timeout, row.denied, row.samples, row.median_seconds, row.p95_seconds, row.max_seconds, row.body_completed, row.body_timeout].map((value, i) => <td key={i}>{number(value)}</td>)}
    </tr>)}</tbody></table></div>;
  }
  return <div className="ibkr-news-diagnostics" data-ibkr-news-diagnostics>
    {stage ? <p className="tiny muted">{t(($) => $.dataSources.schedule.watchdog.stage, { stage })}</p> : null}
    <dl className="ds-kv">
      <dt>{t(($) => $.ibkrNews.snapshot)}</dt><dd>{diagnostics.observed_at ? formatSystemTimestamp(diagnostics.observed_at) : unknown}</dd>
      <dt>{t(($) => $.ibkrNews.coverage)}</dt><dd>{coverage}</dd>
      <dt>{t(($) => $.ibkrNews.runtime)}</dt><dd>{number(diagnostics.elapsed_seconds)}</dd>
      <dt>{t(($) => $.ibkrNews.lockTime)}</dt><dd>{number(diagnostics.gateway_lock_seconds)}</dd>
      <dt>{diagnostics.counts_complete ? t(($) => $.ibkrNews.saved) : t(($) => $.ibkrNews.savedLowerBound)}</dt><dd>{number(diagnostics.committed_counts.articles_inserted)}</dd>
      <dt>{diagnostics.counts_complete ? t(($) => $.ibkrNews.savedBodies) : t(($) => $.ibkrNews.savedBodyLowerBound)}</dt><dd>{number(diagnostics.committed_counts.bodies_fetched)}</dd>
      {headlineCounts ? <>
        <dt>{t(($) => $.ibkrNews.attemptedIncompleteTickers)}</dt><dd>{number(headlineCounts.attemptedIncomplete)}</dd>
        <dt>{t(($) => $.ibkrNews.notRequestedTickers)}</dt><dd>{number(headlineCounts.notRequested)}</dd>
      </> : <><dt>{t(($) => $.ibkrNews.deferredTickers)}</dt><dd>{number(diagnostics.deferred.tickers)}</dd></>}
      <dt>{t(($) => $.ibkrNews.deferredBodies)}</dt><dd>{number(diagnostics.deferred.bodies)}</dd>
    </dl>
    <details><summary>{t(($) => $.ibkrNews.feedDiagnostics)}</summary>
      <h4>{t(($) => $.ibkrNews.combined)}</h4>{table(diagnostics.combined_requests, true)}
      <h4>{t(($) => $.ibkrNews.measuredFeeds)}</h4>{table(diagnostics.providers)}
      <details><summary>{t(($) => $.ibkrNews.tickerTiming)} ({diagnostics.tickers.length})</summary><div className="ibkr-news-table"><table><thead><tr><th>{t(($) => $.ibkrNews.ticker)}</th><th>{t(($) => $.ibkrNews.headlineTime)}</th><th>{t(($) => $.ibkrNews.qualificationTime)}</th><th>{t(($) => $.ibkrNews.bodyTime)}</th><th>{t(($) => $.ibkrNews.pacingTime)}</th></tr></thead><tbody>{diagnostics.tickers.map(row => <tr key={row.ticker}><td>{row.ticker}</td>{[row.headline_seconds, row.qualification_seconds, row.body_seconds, row.pacing_seconds].map((v, i) => <td key={i}>{number(v)}</td>)}</tr>)}</tbody></table></div></details>
      <details><summary>{t(($) => $.ibkrNews.failures)} ({diagnostics.failures.length})</summary><ul>{diagnostics.failures.map((failure, i) => <li key={i}>{failure.ticker ?? ""} {failure.providers.join(" + ")} <code>{failure.stage}</code> <code>{failure.reason}</code> {number(failure.elapsed_seconds)} {failure.ibkr_code ?? ""}</li>)}</ul>{diagnostics.omitted_failure_count > 0 ? <p>{t(($) => $.ibkrNews.omitted, { count: diagnostics.omitted_failure_count })}</p> : null}</details>
    </details>
  </div>;
}
