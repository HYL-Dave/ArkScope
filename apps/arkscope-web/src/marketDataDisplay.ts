import {
  IBKR_GATEWAY_UNAVAILABLE,
  type CalendarHealthReason,
  type ClosureReasonCode,
  type CoverageCalendarHealth,
  type CoverageDayReason,
  type CoverageObservationHealth,
  type CoverageSession,
  type MacroStatus,
  type MarketScope,
  type MarketDataStatus,
  type NewsStatus,
  type ObservationHealthReason,
  type ProviderSyncIssue,
  type ProviderHealth,
  type ScheduleRunResult,
  type ScheduleSourceState,
  type TradingDayRow,
} from "./api";
import {
  providerHealthCopy,
  scheduleBodyBacklogCopy,
} from "./settings/settingsBackendCopy";
import type { SettingsT } from "./settings/settingsCopy";
import { formatSystemTimestamp } from "./timeDisplay";

export function providerHealthStatusLabel<T extends {
  id: string;
  status: Parameters<typeof providerHealthCopy>[1];
  signals?: ProviderHealth["signals"];
}>(p: T, t: SettingsT): string {
  if (p.status === "connected" && p.signals?.acquisition_evidence === "recorded") {
    return t(($) => $.dataSources.providers.health.localAcquired);
  }
  if (p.status === "no_signal") {
    switch (p.signals?.acquisition_evidence) {
      case "empty": return t(($) => $.dataSources.providers.health.noAcquisition);
      case "timestamp_unknown": return t(($) => $.dataSources.providers.health.acquisitionTimeUnknown);
      case "unavailable": return t(($) => $.dataSources.providers.health.acquisitionUnavailable);
    }
  }
  return providerHealthCopy(p.id, p.status, t).label;
}

export function marketRoutingLabel(status: MarketDataStatus, t: SettingsT): string {
  if (status.routing_enabled) return t(($) => $.dataStorage.routing.localAuthority);
  if (status.use_local_market_setting) {
    return t(($) => $.dataStorage.routing.settingEnabledPendingDatabase);
  }
  return t(($) => $.dataStorage.routing.localAuthorityDefault);
}

export function macroRoutingLabel(status: MacroStatus, t: SettingsT): string {
  // The store is created on first use. Until the first collection completes,
  // reads return an honest empty result from the local store.
  if (!status.local_first_active) return t(($) => $.macroStorage.routing.snapshotOnly);
  const envNote = status.env_override ? t(($) => $.macroStorage.routing.envForced) : "";
  return status.exists
    ? t(($) => $.macroStorage.routing.active, { value: envNote })
    : t(($) => $.macroStorage.routing.activePending, { value: envNote });
}

export function newsWriteRouteLabel(status: NewsStatus, t: SettingsT): string {
  switch (status.write_route) {
    case "normalized":
      return t(($) => $.newsStorage.routing.write.normalized);
    case "legacy_local":
      return t(($) => $.newsStorage.routing.write.legacyLocal);
    case "blocked":
      return t(($) => $.newsStorage.routing.write.blocked);
    default:
      unreachableCoverageValue(status.write_route);
      return t(($) => $.newsStorage.routing.write.blocked);
  }
}

export function newsAuthorityLabel(_status: NewsStatus, t: SettingsT): string {
  return t(($) => $.newsStorage.routing.authority.current);
}

export function newsReadSurfaceLabel(status: NewsStatus, t: SettingsT): string {
  if (status.write_route === "normalized") {
    return t(($) => $.newsStorage.routing.read.compatibility);
  }
  return t(($) => $.newsStorage.routing.read.localDirect);
}

function unreachableCoverageValue(value: never): void {
  void value;
}

function unavailableCoverageLabel(t: SettingsT): string {
  return t(($) => $.dataStorage.coverage.status.unavailable);
}

export function coverageMarketScopeLabel(value: MarketScope, t: SettingsT): string {
  switch (value) {
    case "us_listed_equity_proxy":
      return t(($) => $.dataStorage.coverage.facts.marketScopeValue);
    default:
      unreachableCoverageValue(value);
      return unavailableCoverageLabel(t);
  }
}

export function coverageSessionLabel(value: CoverageSession, t: SettingsT): string {
  switch (value) {
    case "rth":
      return t(($) => $.dataStorage.coverage.facts.sessionValue);
    default:
      unreachableCoverageValue(value);
      return unavailableCoverageLabel(t);
  }
}

const WEEKEND_CLOSURE_REASON = {
  label: "weekend",
} as const satisfies { label: ClosureReasonCode };
const COVERAGE_UNAVAILABLE_TONE = "bad" as const;

function closureReasonLabel(reason: ClosureReasonCode | null, t: SettingsT): string | null {
  switch (reason) {
    case WEEKEND_CLOSURE_REASON.label:
      return t(($) => $.dataStorage.coverage.status.weekend);
    case "market_closed":
      return t(($) => $.dataStorage.coverage.status.marketClosed);
    case null:
      return null;
    default:
      unreachableCoverageValue(reason);
      return unavailableCoverageLabel(t);
  }
}

export function coverageStatusLabel(
  row: Pick<TradingDayRow, "coverage_status" | "closure_reason_code">,
  t: SettingsT,
): { label: string; tone: "ok" | "warn" | "muted" | "bad" } {
  switch (row.coverage_status) {
    case "unknown":
      return { label: t(($) => $.dataStorage.coverage.status.unknown), tone: "muted" };
    case "non_trading": {
      const label = closureReasonLabel(row.closure_reason_code, t);
      return {
        label: label ?? unavailableCoverageLabel(t),
        tone: label ? "muted" : COVERAGE_UNAVAILABLE_TONE,
      };
    }
    case "in_progress":
      return { label: t(($) => $.dataStorage.coverage.status.inProgress), tone: "muted" };
    case "partial":
      return { label: t(($) => $.dataStorage.coverage.status.partial), tone: "warn" };
    case "indeterminate_tickers":
      return {
        label: t(($) => $.dataStorage.coverage.status.indeterminateTickers),
        tone: "warn",
      };
    case "complete":
      return { label: t(($) => $.dataStorage.coverage.status.complete), tone: "ok" };
    default:
      unreachableCoverageValue(row.coverage_status);
      return { label: unavailableCoverageLabel(t), tone: "bad" };
  }
}

export function coverageDayReasonLabel(
  reason: CoverageDayReason | null,
  t: SettingsT,
): string | null {
  switch (reason) {
    case "calendar_unavailable":
      return t(($) => $.dataStorage.coverage.reasons.calendarUnavailable);
    case "date_unreviewed":
      return t(($) => $.dataStorage.coverage.reasons.dateUnreviewed);
    case "observation_unavailable":
      return t(($) => $.dataStorage.coverage.reasons.observationUnavailable);
    case "no_observations":
      return t(($) => $.dataStorage.coverage.reasons.noObservations);
    case null:
      return null;
    default:
      unreachableCoverageValue(reason);
      return unavailableCoverageLabel(t);
  }
}

function calendarHealthReasonLabel(reason: CalendarHealthReason, t: SettingsT): string {
  switch (reason) {
    case "fixture_horizon_low":
      return t(($) => $.dataStorage.coverage.health.fixtureHorizonLow);
    case "date_unreviewed":
      return t(($) => $.dataStorage.coverage.health.dateUnreviewed);
    case "calendar_unavailable":
      return t(($) => $.dataStorage.coverage.health.calendarUnavailable);
    default:
      unreachableCoverageValue(reason);
      return unavailableCoverageLabel(t);
  }
}

export function coverageCalendarHealthLabels(
  health: Pick<CoverageCalendarHealth, "status" | "reason_codes">,
  t: SettingsT,
): string[] {
  switch (health.status) {
    case "ok":
      return [];
    case "degraded":
    case "unavailable":
      return health.reason_codes.length > 0
        ? health.reason_codes.map((reason) => calendarHealthReasonLabel(reason, t))
        : [unavailableCoverageLabel(t)];
    default:
      unreachableCoverageValue(health.status);
      return [unavailableCoverageLabel(t)];
  }
}

function observationHealthReasonLabel(reason: ObservationHealthReason, t: SettingsT): string {
  switch (reason) {
    case "market_db_missing":
      return t(($) => $.dataStorage.coverage.health.marketDbMissing);
    case "market_db_unreadable":
      return t(($) => $.dataStorage.coverage.health.marketDbUnreadable);
    case "prices_schema_missing":
      return t(($) => $.dataStorage.coverage.health.pricesSchemaMissing);
    default:
      unreachableCoverageValue(reason);
      return unavailableCoverageLabel(t);
  }
}

export function coverageObservationHealthLabel(
  health: Pick<CoverageObservationHealth, "status" | "reason_code">,
  t: SettingsT,
): string | null {
  switch (health.status) {
    case "ok":
      return null;
    case "unavailable":
      return health.reason_code === null
        ? unavailableCoverageLabel(t)
        : observationHealthReasonLabel(health.reason_code, t);
    default:
      unreachableCoverageValue(health.status);
      return unavailableCoverageLabel(t);
  }
}

export interface CoverageTickerFactsPresentation {
  partialTitle: string | null;
  partialDetails: string[];
  unknownTitle: string | null;
  unknownDetail: string | null;
}

export function coverageTickerFactsPresentation(
  row: Pick<TradingDayRow, "partial_tickers" | "unknown_tickers">,
  t: SettingsT,
): CoverageTickerFactsPresentation {
  const hasPartial = row.partial_tickers.length > 0;
  const hasUnknown = row.unknown_tickers.length > 0;
  return {
    partialTitle: hasPartial
      ? t(($) => $.dataStorage.coverage.drilldown.partialTitle)
      : null,
    partialDetails: row.partial_tickers.map((ticker) =>
      t(($) => $.dataStorage.coverage.drilldown.partialDetail, {
        ticker: ticker.ticker,
        observed: ticker.observed_slot_count,
        expected: ticker.expected_slot_count,
      })),
    unknownTitle: hasUnknown
      ? t(($) => $.dataStorage.coverage.drilldown.unknownTitle)
      : null,
    unknownDetail: hasUnknown
      ? t(($) => $.dataStorage.coverage.drilldown.unknownDetail, {
        count: row.unknown_tickers.length,
      })
      : null,
  };
}

export function coverageDataQualityPresentation(
  row: Pick<TradingDayRow, "unmatched_rth_row_count">,
  providerIssueCount: number,
  t: SettingsT,
): { unmatched: string | null; providerIssues: string | null } {
  const unmatchedCount = row.unmatched_rth_row_count ?? 0;
  return {
    unmatched: unmatchedCount > 0
      ? t(($) => $.dataStorage.coverage.drilldown.unmatched, {
        count: unmatchedCount,
      })
      : null,
    providerIssues: providerIssueCount > 0
      ? t(($) => $.dataStorage.coverage.drilldown.providerIssues, {
        count: providerIssueCount,
      })
      : null,
  };
}

function issueTickerList(issues: ProviderSyncIssue[]): string {
  const tickers = [...new Set(issues.map((issue) => issue.ticker))].sort();
  const visible = tickers.slice(0, 8);
  return tickers.length > visible.length
    ? `${visible.join(", ")} +${tickers.length - visible.length}`
    : visible.join(", ");
}

function recordedIssueLabel(message: string, issues: ProviderSyncIssue[], t: SettingsT): string {
  const timestamps = issues.map((issue) => issue.updated_at ? Date.parse(issue.updated_at) : NaN);
  const time = timestamps.every(Number.isFinite)
    ? formatSystemTimestamp(new Date(Math.max(...timestamps)).toISOString())
    : t(($) => $.dataStorage.coverage.drilldown.issueTimeUnknown);
  return t(($) => $.dataStorage.coverage.drilldown.issueRecordedAt, { message, time });
}

export function coverageProviderIssueLabels(
  issues: ProviderSyncIssue[],
  t: SettingsT,
): string[] {
  const securityDefinition = issues.filter(
    (issue) => issue.reason_code === "security_definition_unavailable",
  );
  const unresolved = issues.filter(
    (issue) => issue.reason_code === "price_data_unresolved",
  );
  const other = issues.filter((issue) => issue.reason_code !== "security_definition_unavailable"
    && issue.reason_code !== "price_data_unresolved");
  const labels: string[] = [];
  if (securityDefinition.length > 0) {
    labels.push(recordedIssueLabel(t(($) => $.dataStorage.coverage.drilldown.securityDefinition, {
      count: securityDefinition.length,
      tickers: issueTickerList(securityDefinition),
    }), securityDefinition, t));
  }
  if (unresolved.length > 0) {
    labels.push(recordedIssueLabel(t(($) => $.dataStorage.coverage.drilldown.priceUnresolvedReview, {
      count: unresolved.length,
      tickers: issueTickerList(unresolved),
    }), unresolved, t));
  }
  if (other.length > 0) {
    labels.push(recordedIssueLabel(t(($) => $.dataStorage.coverage.drilldown.providerAttemptFailed, {
      count: other.length,
      tickers: issueTickerList(other),
    }), other, t));
  }
  return labels;
}

type SchedulerDurablePresentation = Pick<
  NonNullable<ScheduleSourceState["durable_state"]>,
  | "last_status"
  | "continuation"
  | "last_result"
  | "running_stale"
  | "running_stale_reason"
> & { last_error?: string | null };

function positiveCount(value: unknown): number {
  if (typeof value !== "number" || !Number.isInteger(value) || value <= 0) return 0;
  return value;
}

export interface SchedulerBodyBacklogPresentation {
  label: string;
  tone: "muted" | "warn";
  earliestNextRetryAt: string | null;
}

export interface IBKRNewsHeadlineCounts {
  attemptedIncomplete: number;
  notRequested: number;
}

export function ibkrNewsHeadlineCounts(
  result: Pick<ScheduleRunResult, "source" | "status" | "ticker_count" | "collect"> | null | undefined,
): IBKRNewsHeadlineCounts | null {
  if (result?.source !== "ibkr_news" || !["succeeded", "partial", "failed"].includes(result.status)) return null;
  const collect = result.collect;
  if (collect?.counts_complete === false || collect?.news_requests?.counts_complete === false) return null;
  const total = result.ticker_count;
  const scanned = collect?.tickers_scanned;
  const incomplete = collect?.headline_incomplete_tickers;
  const count = (value: unknown): value is number => typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
  if (!count(total) || !count(scanned) || !count(incomplete) || scanned > total || incomplete > scanned) return null;
  const deferred = collect?.continuation?.deferred_ticker_count;
  if (deferred !== undefined && (!count(deferred) || deferred > total - scanned + incomplete)) return null;
  // Continuation overlaps incomplete tickers; it is not an unrequested count.
  return { attemptedIncomplete: incomplete, notRequested: total - scanned };
}

export function schedulerBodyBacklogPresentation(
  durable: SchedulerDurablePresentation | null,
  t: SettingsT,
): SchedulerBodyBacklogPresentation | null {
  return scheduleBodyBacklogCopy(durable?.last_result ?? null, t);
}

export function schedulerStateLabel(
  durable: SchedulerDurablePresentation | null,
  t: SettingsT,
): { label: string; tone: "ok" | "warn" | "muted" | "bad"; needsContinue: boolean } {
  const st = durable?.last_status ?? null;
  switch (st) {
    case "succeeded":
      return {
        label: t(($) => $.dataSources.schedule.history.succeeded),
        tone: "ok",
        needsContinue: false,
      };
    case "partial": {
      const actionable = durable?.continuation?.deferred?.length ?? 0;
      if (actionable > 0) {
        return {
          label: t(($) => $.dataSources.schedule.history.partialActionable, {
            count: actionable,
          }),
          tone: "warn",
          needsContinue: true,
        };
      }
      const collect = durable?.last_result?.collect;
      const unresolved = positiveCount(collect?.unresolved_after_fetch_count);
      const unresolvedTickers = Array.isArray(collect?.unresolved_after_fetch_tickers)
        ? collect.unresolved_after_fetch_tickers
          .filter((ticker): ticker is string => typeof ticker === "string" && ticker.length > 0)
          .slice(0, 25)
        : [];
      let priceLabel: string | null = null;
      if (
        durable?.last_result?.source === "ibkr_prices"
        && collect?.status === "partial"
        && unresolved > 0
        && unresolvedTickers.length > 0
      ) {
        priceLabel = unresolved === 1
          ? t(($) => $.dataSources.schedule.history.priceUnresolved_one, {
            count: unresolved,
            tickers: unresolvedTickers.join(", "),
          })
          : t(($) => $.dataSources.schedule.history.priceUnresolved_other, {
            count: unresolved,
            tickers: unresolvedTickers.join(", "),
          });
      }
      const incompleteNewsTickers =
        durable?.last_result?.source === "ibkr_news"
          ? positiveCount(collect?.headline_incomplete_tickers)
          : 0;
      const headlineCounts = ibkrNewsHeadlineCounts(durable?.last_result);
      if (incompleteNewsTickers > 0 || (headlineCounts?.notRequested ?? 0) > 0) {
        return {
          label: headlineCounts
            ? t(($) => $.dataSources.schedule.history.newsCoverageCounts, {
              incomplete: headlineCounts.attemptedIncomplete,
              notRequested: headlineCounts.notRequested,
            })
            : incompleteNewsTickers === 1
            ? t(($) => $.dataSources.schedule.history.newsCoverageIncomplete_one, {
              count: incompleteNewsTickers,
            })
            : t(($) => $.dataSources.schedule.history.newsCoverageIncomplete_other, {
              count: incompleteNewsTickers,
            }),
          tone: "warn",
          needsContinue: false,
        };
      }
      const observed = priceLabel === null ? collect?.continuation : undefined;
      const tickers = positiveCount(observed?.deferred_ticker_count);
      const bodies = collect?.body_backlog === undefined
        ? positiveCount(observed?.deferred_body_count)
        : 0;
      if (tickers > 0 && bodies > 0) {
        return {
          label: t(($) => $.dataSources.schedule.history.partialTickersAndBodies, {
            count: tickers,
            value: bodies,
          }),
          tone: "warn",
          needsContinue: false,
        };
      }
      if (bodies > 0) {
        return {
          label: t(($) => $.dataSources.schedule.history.partialBodies, { count: bodies }),
          tone: "warn",
          needsContinue: false,
        };
      }
      if (tickers > 0) {
        return {
          label: t(($) => $.dataSources.schedule.history.partialTickers, {
            count: tickers,
          }),
          tone: "warn",
          needsContinue: false,
        };
      }
      if (observed?.has_cursor === true) {
        return {
          label: t(($) => $.dataSources.schedule.history.partialCursor),
          tone: "warn",
          needsContinue: false,
        };
      }
      return {
        label: priceLabel ?? t(($) => $.dataSources.schedule.history.partial),
        tone: "warn",
        needsContinue: false,
      };
    }
    case "failed":
      return {
        label: durable?.last_error === IBKR_GATEWAY_UNAVAILABLE
          ? t(($) => $.dataSources.schedule.history.gatewayUnavailable)
          : t(($) => $.dataSources.schedule.history.failed),
        tone: "bad",
        needsContinue: false,
      };
    case "skipped":
      return {
        label: t(($) => $.dataSources.schedule.history.skipped),
        tone: "muted",
        needsContinue: false,
      };
    case "running":
      if (durable?.running_stale) {
        return {
          label: t(($) => $.dataSources.schedule.history.runningStale),
          tone: "warn",
          needsContinue: false,
        };
      }
      return {
        label: t(($) => $.dataSources.schedule.history.running),
        tone: "muted",
        needsContinue: false,
      };
    default:
      return {
        label: t(($) => $.dataSources.schedule.history.notRun),
        tone: "muted",
        needsContinue: false,
      };
  }
}
