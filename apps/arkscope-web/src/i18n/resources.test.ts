import { existsSync, readFileSync } from "node:fs";
import { resolve } from "node:path";

import { createInstance } from "i18next";
import { describe, expect, it } from "vitest";

import { initializeI18n, resourceNamespaces, resources } from "./resources";
type ResourceTree = Record<string, unknown>;
const secScheduleKeys = [
  "title", "lastAttempt", "lastAcquisition", "lastCompleted", "nextEligible", "eligible", "disabled",
  "succeeded", "failed", "running", "universe", "attempted", "confirmed", "failedIssuers", "deferred",
  "filings", "facts", "requests", "unresolved", "stop", "unavailable",
];
const secFormGroupKeys = ["reports", "events", "ownership", "offering", "other"];
const secFormNameKeys = [
  "annual", "quarterly", "foreignAnnual", "canadianAnnual", "historicalAnnual", "lateAnnual", "lateQuarterly",
  "current", "foreignCurrent", "proxy", "preliminaryProxy", "additionalProxy", "revisedProxy", "nonManagementProxy",
  "exemptProxy", "rollupProxy", "specialized", "iran", "initialOwnership", "ownershipChanges", "annualOwnership",
  "proposedSale", "beneficialOwnership", "shortOwnership", "registration", "shelf", "businessCombination", "employeePlan",
  "employeePlanAmendment", "prospectus", "freeWritingProspectus", "issuerTender", "listedRegistration", "delisting",
  "exchangeDelisting", "listingCertification", "nyseCertification", "correspondence", "secLetter", "noAction",
];
const secResearchKeys = [
  "title", "symbol", "symbolExample", "load", "refresh", "resume", "reread", "budget", "unit", "bytes", "gib",
  "administration", "identified", "issuerError", "issuerNotFound", "issuerAmbiguous", "directoryUnavailable", "updateDirectory",
  "save", "saved", "reloadConfig", "invalidBudget", "configError", "saveError", "readError", "confirmationMismatch",
  "refreshError", "unconfirmed", "errorDetail", "loading", "unknown", "ok", "empty", "partial",
  "unavailable", "objects", "reservations", "orphans", "charged", "remaining", "overBudget",
  "byteCount", "confirmedBudget", "storedStatus", "receipt", "observed", "coverage", "gaps",
  "snapshots", "catalog", "facts", "views", "forms", "filedFrom", "filedTo", "amendments",
  "concepts", "asOf", "revisions", "latest", "all", "previous", "next", "page", "filingId",
  "factId", "accession", "form", "filedDate", "reportDate", "acceptedAt", "document",
  "catalogUrl", "namespace", "concept", "value", "factUnit", "start", "end",
  "unclassifiedForm", "amendedForm",
] as const;

interface PortfolioSourceClaim {
  signature: string;
  count: number;
  claimType: "exact" | "shared_exact" | "plural_exact" | "compound_plural"
    | "template_prefix" | "template_suffix" | "excluded";
  path?: string;
  paths?: string[];
  reason?: string;
  sharedContext?: string;
}

interface PortfolioOwnershipContract {
  version: 2;
  sourceClaims: PortfolioSourceClaim[];
  directUiClaims: Array<{
    claimType: "direct_ui";
    id: string;
    path: string;
    sourceFile: string;
    selector: string;
  }>;
  presenterClaims: Array<{
    claimType: "presenter";
    id: string;
    path: string;
  }>;
  referenceClaims: Array<{
    claimType: "presenter_reference";
    id: string;
    path: string;
    sourceSignature: string;
  }>;
}

function normalizePortfolioCopy(value: string): string {
  const input = value.replaceAll("&amp;", "&").replaceAll("&gt;", ">");
  let output = "";
  for (let index = 0; index < input.length;) {
    if (input.startsWith("{{", index)) {
      const end = input.indexOf("}}", index + 2);
      output += "{{value}}";
      index = end < 0 ? input.length : end + 2;
    } else if (input.startsWith("${", index)) {
      let depth = 1;
      let end = index + 2;
      while (end < input.length && depth > 0) {
        if (input[end] === "{") depth += 1;
        if (input[end] === "}") depth -= 1;
        end += 1;
      }
      output += "{{value}}";
      index = end;
    } else {
      output += input[index];
      index += 1;
    }
  }
  return output;
}

function flattenResource(tree: ResourceTree, prefix = ""): Map<string, string> {
  const flattened = new Map<string, string>();
  for (const [key, value] of Object.entries(tree)) {
    const path = prefix ? `${prefix}.${key}` : key;
    if (typeof value === "string") {
      flattened.set(path, value);
    } else if (value && typeof value === "object" && !Array.isArray(value)) {
      for (const [nestedPath, nestedValue] of flattenResource(
        value as ResourceTree,
        path,
      )) {
        flattened.set(nestedPath, nestedValue);
      }
    } else {
      throw new Error(`Non-string resource leaf at ${path}`);
    }
  }
  return flattened;
}

describe("bundled i18n resources", () => {
  it("labels seed-only discovery as built-in candidates without claiming a provider limitation", () => {
    expect(resources.en.settings.models.catalog.seedOnly).toBe("Showing built-in model candidates.");
    expect(resources["zh-Hant"].settings.models.catalog.seedOnly).toBe("目前顯示內建候選模型。");
  });

  it("contains the exact Explore subtree inventory in both locales", () => {
    const expectedSubtreeCounts = {
      errors: 62,
      home: 23,
      watchlist: 71,
      universe: 38,
      lifecycle: 622,
      alphaTracking: 34,
        news: 88,
      tickerDetail: 89,
      aiCard: 70,
      tags: 7,
      saReview: 421,
      saResearch: 197,
    } as const;
    const expectedArticleSubtreePaths = {
      saReview: [
        "portfolioReentry", "priorEntryRef", "eventArticleChanged", "eventArticleProtected", "eventSlotChanged",
        "reviewedEvent", "latestMembership", "holdingsAsOf", "firstObserved",
        "noVerifiedMembership", "portfolioEntry", "portfolioExit", "portfolioAddition",
        "portfolioTrim", "sameDayOrder", "currentEventArticle", "newEventArticle",
        "noEventLink", "eventCorrectionFailed", "chooseEventArticle", "noChosenMain",
        "candidateChronology", "sourcePublished", "publicationUnknown", "sourceTimestamp",
        "onEventDay", "beforeEventDays", "afterEventDays", "eventSupported",
        "eventNotSupported", "eventContradicted", "eventInconclusive", "modelMain",
        "modelNomination", "kindCompany", "kindReview", "kindMarket",
        "kindNotice", "kindWebinar", "kindMixed",
        "runtimeTitle", "runtimeReady", "runtimeStarting", "runtimeUnavailable", "runtimeRetry",
        "runtimeSetup", "runtimeStore", "runtimeAuth", "runtimePermission", "runtimeRoute", "probePreview", "probeRun", "probeEffort",
        "probeConfirmTitle", "probeConfirm", "probeInitialCalls", "probeMaximumCalls", "probeCheckedAt", "probeCheckedSdk",
        "probeRequired", "probeOptional", "plannedCalls", "callBreakdown", "callsWithRepairs", "probeReading", "probeComparison", "probeAttempt",
        "combinationNotOpen", "subscriptionOutputLimitUnknown", "reusedReadings", "reusedComparisons", "allResultsReused",
        "channelClaude", "channelChatGPT", "channelAnthropicApi", "channelOpenAIApi", "sdkEvidence",
        "probePreviewReady", "probePassed", "probeAvailable", "probeUnavailable", "probeQuotaWarning", "probeNoWrite",
        "checkStatusUnavailable", "checkInReviewPanel",
        "probeFailed", "probeChanged", "probeExpired", "probeStatusUnavailable",
        "sdkUnverified", "sdkIncompatible", "reusedSdk",
        "shorterExcerpt",
        "markResult", "newArticleScope",
        "translationRoute", "translationSettings",
        "historyFilter", "allStates", "noRecord", "hasResult", "checkAttempt",
        "selectPage", "selectMatches", "clearSelection", "groupSize", "selectedGroup",
        "matches", "stageFilter", "outcomeFilter", "reviewNeeded", "savedResult",
        "stageAttention", "noMain", "roleDenied", "keepProtected", "answerReader",
        "originalAnswer", "sourceArticle", "retainedSource", "unresolvedSource", "sourceClaim",
        "roundLabel", "translateExcerpt", "translationPreview", "translationUnavailable", "translationHint",
        "translatedExcerpt", "sourceSelection", "readerAlternatives", "readerEvidence", "readerReason",
        "readerClaims", "readerAssessment", "readerCounterclaims", "readerKeypoints", "readerArticle",
        "sourceImage",
        "imagePreparationPending", "imageStorageFailure", "imagePublicationDeadline", "imagePublicationUncertain", "imageAssetIdentityChanged",
        "concurrency", "observedCapacity", "inFlight", "queuedArticles", "queuedComparisons", "progress",
        "dependency_pending", "dependencyPending", "transportPendingCount", "stateBound", "stateBoundAmount",
        "stateCapacityExceeded", "stateCapacityCounts", "waitingForBudget", "reservationWait",
        "admissionRetryHint", "admissionRetryRecorded",
        "queueSeconds", "inferenceSeconds", "stop", "draining", "stopped", "overloadWaitExhausted",
        "modelAccessRejected", "accountAuthRejected",
        "focusSlot", "entryMain", "latestAnalysis", "exitMain", "convertedUnreviewed", "manualUnreviewed",
        "conversionDiff", "analysisNoAction", "reviewedLink", "acceptLink", "replaceLink", "replacementArticle", "mainMissing",
        "roleAndSubtype", "repairDetails", "attemptStatus", "completionStop",
        "stopNonContent", "stopExhausted", "stopCallLimit", "stopRateLimited",
        "responseInvalid", "responseIncomplete", "responseRefused", "transportTimeout", "transportNetwork",
        "transportFailure", "transportAdmission", "transportProvider", "ruleMaxLength", "ruleMinLength",
        "ruleMaxItems", "ruleMinItems", "ruleType", "ruleRequired", "ruleExtraFields", "ruleEnum", "rulePattern",
        "ruleGapRequired", "ruleGapUnexpected", "ruleGapConflict", "fixNonMaterialJudgment", "fixNonMaterialConclusion",
        "fixInsufficient", "fixAbstain", "feedbackJson", "feedbackSchema", "feedbackQuote", "feedbackReference",
        "feedbackDuplicate", "feedbackContract", "feedbackGapSelection", "feedbackGapCoverage", "transportCalls",
        "transportRetries", "transport429", "transportWait", "modelResponses", "operationalFailure", "transportPartial",
        "autoTransportRetry", "retryOn", "retryOff", "retryApiOnly", "rateWaitExhausted", "providerHttpStatus", "rateRetryLimit", "overloadRetryLimit",
        "waitSeconds", "requestTimeout", "transportPending", "confirmStartTitle", "confirmStart", "retryHistory",
        "plannedWait", "recordedWait", "retryWaiting", "retrySent", "retryStopped", "retryWaitUnconfirmed",
        "rateRetries", "overloadRetries", "transportOverload", "transportRetryExhausted", "localTimeout",
        "providerTimeout", "outputExhausted", "rateRejected", "quotaRejected", "overloadRejected", "outcomeUnknown",
        "failureCause", "rateNoticeInvalid", "batchTimeLimit", "executorError", "executorInterrupted",
        "executionIncomplete", "noBatchCause", "noStageExceptions", "readProgress", "progressDetails",
        "perRequestLimits", "archivedBatch", "elapsedWall", "progressUpdated", "readingNow", "comparingNow",
        "outputLimitNotTime", "timeoutUnknown",
        "title", "close", "events", "articles", "links", "selection", "search", "preview", "start", "retryStart",
        "refresh", "previous", "next", "empty", "loading", "target", "stock", "portfolio", "market", "sector", "targetKey",
        "correction", "suggestOnly", "selected", "before", "model", "channel", "calls", "images", "transfer", "copy",
        "inputTokens", "outputTokens", "callLimit", "repairRounds", "inputBytes", "imageBytes", "seconds", "dollars", "unknown", "approximate",
        "conservative", "missingBody", "pendingImages", "unavailable", "error", "pageGap", "smaller", "expires",
        "history", "openBatch", "units", "decisions", "exceptions", "cancel", "resume", "acknowledge",
        "evidence", "paragraph", "chart", "nextText", "previousText", "commentsGap", "commentsNotUsed", "commentCaptureIncomplete", "imageUnavailable", "usage",
        "inputUsed", "outputUsed", "inputReserved", "outputReserved", "callsUsed", "elapsed", "humanTitle", "action",
        "setFocus", "clearFocus", "reject", "background", "incidental", "revokeBackground", "reason", "inspect",
        "confirm", "saved", "correctionWarning", "ready", "running", "interrupted", "cancelled", "completed",
        "completed_with_exceptions", "applied", "reused", "suggested", "failed", "not_attempted", "validated", "prepared",
        "needsEvidence", "contextOnly", "ambiguous", "protected", "source", "date",
        "budget_paused", "finalized_partial", "finalizing_budget", "not_run_budget", "not_run_budget_group",
        "manualIntervention",
        "unable_to_judge", "unableToJudgeReason", "not_answered", "undecidedTargets", "noRelationshipWrite",
        "undecidedCount", "summaryExcerpt", "reasonExcerpt", "missingEvidenceExcerpt", "fullAnswers", "modelAnswer",
        "reasonCode", "missingEvidence", "subject_ambiguous", "key_evidence_missing", "conflicting_evidence", "other",
        "evidenceGap", "gapAssessment", "gapId", "systemOrigin", "assessmentRequired", "noAssessmentRequired",
        "non_material", "material", "unresolved",
        "answerAttempts", "previousAnswer", "nextAnswer", "actualCost", "correctionCount", "responseStatus", "noAnswerText",
      ],
      saResearch: [
        "viewOriginalImage", "openSourceImage", "imageNotSaved", "originalImages", "closeImage", "loadingImage",
        "attachedImageLink", "localImageFailed", "noArticleText",
        "alphaPicks", "browseNews", "bookmarks", "searchBookmarks", "noBookmarks", "selectSource", "addMatches", "clearSelection",
        "bulkConfirmTitle", "bulkConfirmText", "refineSearch", "confirmMatches", "readWarning", "defaultToolEstimate", "coverageTitle", "sendAnyway",
        "bulkFailed", "providerWebsite", "openFailed", "openCancelled", "largerText", "smallerText", "expandReader",
        "restoreReader", "readEstimate", "copyLink", "linkCopied", "copyManually", "capturedSummary", "capturedBody", "summaryOnly",
        "metadataOnly", "allDates", "shortlist", "shortlistCount", "toResearch", "reviewSelected", "removeFromReview",
        "newsResearchOnly", "sessionOnly", "selectedTitles", "star", "unstar", "removeAttachment", "questionSources",
        "savedOriginal", "sourceWebsite", "missingWebsite", "savedEdition",
        "frozenEdition", "noBody", "bodyChanged", "readFailure", "stockSymbol",
        "researchScopeEmpty", "summaryTab", "sourceTab", "translationTab",
        "nothingSaved", "generateSummary", "generateTranslation", "regenerate", "deleteVersion",
        "deleteVersionConfirm", "versionSelect", "confirmGeneration", "generateCost", "configureSummary",
        "configureTranslation", "versionFailed", "viewBoth", "plannedCalls", "segmentSummary",
        "roundSources", "olderOriginMissing", "versionCreated", "quotedByReview", "noQuotedPassage",
        "findInOriginal", "previousMatch", "nextMatch", "noLiteralMatch",
        "summaryEstimate", "summaryStrategy", "wholeOnce", "sectionsThenSynthesis", "splitSynthesis", "longSynthesis",
        "savedProgress", "resumeVersion", "replanSections", "contextRejected", "unknownPart", "invalidPart",
        "unsentPart", "checkingProgress", "waitingForResponse", "progressUnavailable", "confirmRetryPart", "noReadableFields", "splitQuote", "cannotSplit", "translationCap",
        "attemptStarted", "attemptWaited", "attemptTimeout", "attemptFailure", "failureReasons.timeout", "failureReasons.auth",
        "failureReasons.route", "failureReasons.model", "failureReasons.format", "failureReasons.quota", "failureReasons.rate",
        "failureReasons.resource", "failureReasons.connection", "failureReasons.incomplete", "failureReasons.unclassified",
        "failureHttpStatus", "failureReasons.turn_limit", "failureReasons.schema_retries", "failureReasons.execution",
        "failureReasons.billing", "failureReasons.invalid_request", "failureReasons.server", "failureReasons.unexpected_tool",
        "failureReasons.http", "failureReasons.cli_process", "failureReasons.protocol",
        "translationStrategy", "translateSections", "wholeTranslationRisk", "outputCutShort", "translationPlanningCap", "translationEstimate", "unsentCredentials", "unsentAdmission",
        "issueFilter",
        "title", "sectionNavigation", "review",
        "sections.stock_analysis", "sections.recent_background", "sections.incidental",
        "target",
        "scopes.identity", "scopes.period", "scopes.sector", "scopes.portfolio", "scopes.market",
        "sources.llm", "sources.user", "sources.auto", "sources.provider", "sources.legacy", "sources.unknown",
        "humanProtected", "relationships.substantive_update", "relationships.background", "relationships.incidental",
        "relationships.entry", "relationships.exit", "relationships.update", "relationships.related",
        "unknownDate", "unknownScope", "loading", "empty", "noTargets", "unavailable", "snapshotChanged",
        "tooLarge", "smallerPage", "singleRowTooLarge", "search", "publishedFrom", "publishedTo", "pageSize",
        "previous", "next", "refresh", "retry", "page", "count_one", "count_other", "evidence", "correct",
        "sourceVersionMismatch",
      ],
    } as const;
    const expectedCountCopy = {
      "zh-Hant": {
        watchlist: {
          renderedTickerCount: { one: "{{count}} 檔", other: "{{count}} 檔" },
          customListCount: { one: "· {{count}} 個自訂清單", other: "· {{count}} 個自訂清單" },
          noteCount: { one: "{{count}} 筆筆記", other: "{{count}} 筆筆記" },
          consensusAnalystSummary: {
            one: "共 {{total}} 位分析師 · 更新 {{when}}",
            other: "共 {{total}} 位分析師 · 更新 {{when}}",
          },
        },
        universe: {
          noteCount: { one: "{{count}} 筆記", other: "{{count}} 筆記" },
          summaryCounts: {
            one: "{{total}} 檔 · {{summarized}} 有摘要 · {{withoutSummary}} 無摘要",
            other: "{{total}} 檔 · {{summarized}} 有摘要 · {{withoutSummary}} 無摘要",
          },
        },
      },
      en: {
        watchlist: {
          renderedTickerCount: { one: "{{count}} ticker", other: "{{count}} tickers" },
          customListCount: { one: "· {{count}} custom list", other: "· {{count}} custom lists" },
          noteCount: { one: "{{count}} note", other: "{{count}} notes" },
          consensusAnalystSummary: {
            one: "{{total}} analyst · Updated {{when}}",
            other: "{{total}} analysts · Updated {{when}}",
          },
        },
        universe: {
          noteCount: { one: "{{count}} note", other: "{{count}} notes" },
          summaryCounts: {
            one: "{{total}} ticker · {{summarized}} with summary · {{withoutSummary}} without summary",
            other: "{{total}} tickers · {{summarized}} with summary · {{withoutSummary}} without summary",
          },
        },
      },
    } as const;
    const expectedNewsCopy = {
      "zh-Hant": {
        marketSearchSummary: "· 搜尋「{{query}}」（按相關性排序，標題加權）",
        seekingAlphaSearchSummary: "· 搜尋「{{query}}」",
        loadMoreProgress: "載入更多（{{visible}}/{{total}}）",
        modeLabel: "新聞來源",
        marketProviderLabel: "市場新聞 Provider",
        dayWindowLabel: "時間範圍",
      },
      en: {
        marketSearchSummary: "· Search “{{query}}” (sorted by relevance with title weighting)",
        seekingAlphaSearchSummary: "· Search “{{query}}”",
        loadMoreProgress: "Load more ({{visible}}/{{total}})",
        modeLabel: "News source",
        marketProviderLabel: "Market News provider",
        dayWindowLabel: "Time window",
      },
    } as const;
    const expectedTask7Copy = {
      "zh-Hant": {
        tickerDetail: {
          statementSummary: {
            one: "{{title}}（{{count}} 期）",
            other: "{{title}}（{{count}} 期）",
          },
          retry: "重試",
          sourceStoredSec: "已儲存的 SEC 基本面",
          kvLabels: {
            latestClose: "最新收盤價",
            changePercent: "漲跌幅",
            periodHigh: "區間高點",
            periodLow: "區間低點",
            rangePercent: "區間振幅",
            volume: "成交量",
            bars: "K 線筆數",
            dates: "日期範圍",
            snapshotDate: "快照日期",
            marketCap: "市值",
            pe: "P/E",
            forwardPe: "Forward P/E",
            ps: "P/S",
            pb: "P/B",
            roe: "ROE",
            roa: "ROA",
            debtToEquity: "D/E",
            currentRatio: "流動比率",
            grossMargin: "毛利率",
            operatingMargin: "營業利益率",
            netMargin: "淨利率",
            revenueGrowth: "營收成長",
            earningsGrowth: "獲利成長",
            dividendYield: "股息殖利率",
            beta: "Beta",
            freeCashFlow: "自由現金流",
            cashAndEquivalents: "現金及約當現金",
            totalDebt: "總債務",
          },
        },
        aiCard: {
          evidenceSummary: "引用證據摘要（{{shown}} / {{total}}）",
          daysSuffix: { one: "天", other: "天" },
          recentArticlesSuffix: { one: "篇（最近期）", other: "篇（最近期）" },
          sourcesSeparator: { one: "源 ·", other: "源 ·" },
          citationsSuffix: { one: "引用）", other: "引用）" },
          itemCount: { one: "[{{count}} 項]", other: "[{{count}} 項]" },
        },
      },
      en: {
        tickerDetail: {
          statementSummary: {
            one: "{{title}} ({{count}} period)",
            other: "{{title}} ({{count}} periods)",
          },
          retry: "Retry",
          sourceStoredSec: "Stored SEC fundamentals",
          kvLabels: {
            latestClose: "Latest close",
            changePercent: "Change %",
            periodHigh: "Period high",
            periodLow: "Period low",
            rangePercent: "Range %",
            volume: "Volume",
            bars: "Bars",
            dates: "Dates",
            snapshotDate: "Snapshot date",
            marketCap: "Market cap",
            pe: "P/E",
            forwardPe: "Forward P/E",
            ps: "P/S",
            pb: "P/B",
            roe: "ROE",
            roa: "ROA",
            debtToEquity: "D/E",
            currentRatio: "Current ratio",
            grossMargin: "Gross margin",
            operatingMargin: "Operating margin",
            netMargin: "Net margin",
            revenueGrowth: "Revenue growth",
            earningsGrowth: "Earnings growth",
            dividendYield: "Dividend yield",
            beta: "Beta",
            freeCashFlow: "Free cash flow",
            cashAndEquivalents: "Cash & equiv.",
            totalDebt: "Total debt",
          },
        },
        aiCard: {
          evidenceSummary: "Evidence citation summary ({{shown}} / {{total}})",
          daysSuffix: { one: "day", other: "days" },
          recentArticlesSuffix: {
            one: "article (most recent)",
            other: "articles (most recent)",
          },
          sourcesSeparator: { one: "source ·", other: "sources ·" },
          citationsSuffix: { one: "citation)", other: "citations)" },
          itemCount: { one: "[{{count}} item]", other: "[{{count}} items]" },
        },
      },
    } as const;

    expect(resourceNamespaces).toContain("explore");
    for (const locale of ["zh-Hant", "en"] as const) {
      const explore = (resources[locale] as Record<string, unknown>).explore;
      expect.soft(explore, `${locale}.explore`).toBeDefined();
      if (!explore || typeof explore !== "object" || Array.isArray(explore)) continue;
      const flattened = flattenResource(explore as ResourceTree);
      expect(flattened.size, `${locale}.explore`).toBe(1841);
      for (const path of [
        "errors.operations.watchlistDeleteList",
        "watchlist.emptyListWithArchivedHint",
        "watchlist.emptyListWithoutArchivedHint",
        "watchlist.emptyActiveListWithArchivedHint",
        "watchlist.emptyActiveListWithoutArchivedHint",
        "watchlist.consensusRatingsSummary",
        "watchlist.renderedTickerCount.one",
        "watchlist.renderedTickerCount.other",
        "watchlist.customListCount.one",
        "watchlist.customListCount.other",
        "watchlist.noteCount.one",
        "watchlist.noteCount.other",
        "watchlist.consensusAnalystSummary.one",
        "watchlist.consensusAnalystSummary.other",
        "universe.allListsCount",
        "universe.noteCount.one",
        "universe.noteCount.other",
        "universe.summaryCounts.one",
        "universe.summaryCounts.other",
        "universe.importSummarySeparator",
        "lifecycle.sections.auditDetails",
        "lifecycle.sections.manualSupplement",
        "lifecycle.states.llmDerived",
        "lifecycle.trackingSources.saAlphaPicksFormer",
        "lifecycle.translation.viewMode",
        "lifecycle.activity.scheduledDate",
        "lifecycle.activity.decision.details",
        "lifecycle.activity.decision.noLlm",
        "lifecycle.activity.decision.methods.llm_investigation",
        "lifecycle.activity.decision.gaps.record_invalid",
        "lifecycle.activity.decision.gaps.model_missing",
        "lifecycle.activity.decision.gaps.legacy_assessment_unsealed",
        "news.marketSearchSummary",
        "news.seekingAlphaSearchSummary",
        "news.loadMoreProgress",
        "news.modeLabel",
        "news.marketProviderLabel",
        "news.dayWindowLabel",
        "news.sources.massive",
        "tickerDetail.statementSummary.one",
        "tickerDetail.statementSummary.other",
        "tickerDetail.retry",
        "tickerDetail.sourceStoredSec",
        "aiCard.evidenceSummary",
        "aiCard.daysSuffix.one",
        "aiCard.daysSuffix.other",
        "aiCard.recentArticlesSuffix.one",
        "aiCard.recentArticlesSuffix.other",
        "aiCard.sourcesSeparator.one",
        "aiCard.sourcesSeparator.other",
        "aiCard.citationsSuffix.one",
        "aiCard.citationsSuffix.other",
        "aiCard.itemCount.one",
        "aiCard.itemCount.other",
      ]) {
        expect.soft(flattened.has(path), `${locale}.explore.${path}`).toBe(true);
      }
      for (const path of [
        "errors.operations.tickerLoadIv",
        "errors.operations.tickerLoadIvHistory",
        "tickerDetail.ivSignalSuffix",
        "tickerDetail.atmIv",
        "tickerDetail.hv30",
        "tickerDetail.ivHistorySummary.one",
        "tickerDetail.ivHistorySummary.other",
        "tickerDetail.quotes",
        "tickerDetail.spot",
        "tickerDetail.vrp",
        "tickerDetail.noIv",
        "tickerDetail.impliedVolatility",
        "tickerDetail.ivLocalCoverage",
        "tickerDetail.ivCurrentSource",
        "tickerDetail.ivHistory",
        "tickerDetail.kvLabels.currentAtmIv",
        "tickerDetail.kvLabels.hv30d",
        "tickerDetail.kvLabels.vrp",
        "tickerDetail.kvLabels.ivRank",
        "tickerDetail.kvLabels.ivPercentile",
        "tickerDetail.kvLabels.spot",
        "tickerDetail.kvLabels.historyDays",
        "watchlist.emptyList",
        "watchlist.maybeTryArchived",
        "watchlist.tryArchived",
        "watchlist.emptyActiveList",
        "watchlist.consensusBuySummary",
        "watchlist.consensusSellSummary",
        "watchlist.filesSuffix",
        "watchlist.customListCount",
        "watchlist.noteCount",
        "watchlist.consensusAnalystSummary",
        "universe.allListsPrefix",
        "universe.filesSeparator",
        "universe.noteCount",
        "universe.summaryCounts",
        "universe.withSummary",
        "news.searchPrefix",
        "news.searchSuffix",
        "news.loadMore",
        "news.openTickerChip",
        "news.analysisArticleRuntime",
        "news.marketNewsRuntime",
        "tickerDetail.ivHistoryPrefix",
        "tickerDetail.rowsSource",
        "tickerDetail.periodsSuffix",
        "aiCard.evidenceSummaryPrefix",
      ]) {
        expect.soft(flattened.has(path), `${locale}.explore.${path}`).toBe(false);
      }
      expect.soft(explore, `${locale}.explore count copy`).toMatchObject(expectedCountCopy[locale]);
      expect.soft((explore as ResourceTree).news, `${locale}.explore news copy`)
        .toMatchObject(expectedNewsCopy[locale]);
      expect.soft(explore, `${locale}.explore Task 7 copy`)
        .toMatchObject(expectedTask7Copy[locale]);
      for (const [subtree, count] of Object.entries(expectedSubtreeCounts)) {
        expect(
          flattenResource((explore as ResourceTree)[subtree] as ResourceTree).size,
          `${locale}.explore.${subtree}`,
        ).toBe(count);
      }
      for (const [subtree, paths] of Object.entries(expectedArticleSubtreePaths)) {
        expect(
          [...flattenResource((explore as ResourceTree)[subtree] as ResourceTree).keys()].sort(),
          `${locale}.explore.${subtree} exact keys`,
        ).toEqual([...paths].sort());
      }
    }
  });

  it("keeps Explore resources statically bundled and free of source values", () => {
    const root = resolve(import.meta.dirname, "resources");
    const resourceSource = readFileSync(resolve(import.meta.dirname, "resources.ts"), "utf8");
    const paths = [
      resolve(root, "zh-Hant/explore.ts"),
      resolve(root, "en/explore.ts"),
    ];

    expect(resourceSource).not.toMatch(/import\s*\(|fetch\s*\(/);
    for (const path of paths) {
      expect.soft(existsSync(path), path).toBe(true);
      if (!existsSync(path)) continue;
      const source = readFileSync(path, "utf8");
      expect(source).not.toMatch(/NVDA|gpt-[\w.-]+|sk-(?:ant-)?[\w-]+|https?:\/\//i);
      expect(source).not.toMatch(/\[[^\]]+\]\s*:/);
      expect(source).not.toMatch(/import\s*\(|fetch\s*\(/);
    }
  });

  it("keeps locale namespace and recursive key paths identical", () => {
    const zhNamespaces = Object.keys(resources["zh-Hant"]).sort();
    const enNamespaces = Object.keys(resources.en).sort();
    expect(enNamespaces).toEqual(zhNamespaces);

    for (const namespace of resourceNamespaces) {
      const zhKeys = [...flattenResource(resources["zh-Hant"][namespace]).keys()].sort();
      const enKeys = [...flattenResource(resources.en[namespace]).keys()].sort();
      expect(enKeys).toEqual(zhKeys);
    }
  });

  it("requires every resource leaf to be a non-empty string", () => {
    for (const locale of ["zh-Hant", "en"] as const) {
      for (const namespace of resourceNamespaces) {
        for (const value of flattenResource(resources[locale][namespace]).values()) {
          expect(value.trim()).not.toBe("");
        }
      }
    }
  });

  it("initializes bundled zh-Hant resources synchronously", () => {
    const instance = createInstance();

    initializeI18n(instance, "zh-Hant");

    expect(instance.isInitialized).toBe(true);
    expect(instance.language).toBe("zh-Hant");
    expect(instance.t(($) => $.i18n.missingTranslation)).toBe(
      "此文字暫時無法顯示。",
    );
  });

  it("switches to bundled English without loading resources", async () => {
    const instance = createInstance();
    initializeI18n(instance, "zh-Hant");

    await instance.changeLanguage("en");

    expect(instance.language).toBe("en");
    expect(instance.t(($) => $.i18n.missingTranslation)).toBe(
      "This text is temporarily unavailable.",
    );
    expect(instance.hasResourceBundle("zh-Hant", "settings")).toBe(true);
    expect(instance.hasResourceBundle("en", "settings")).toBe(true);
  });

  it("returns localized safe copy instead of a raw missing key", async () => {
    const instance = createInstance();
    initializeI18n(instance, "zh-Hant");

    // @ts-expect-error Unknown selectors must fail statically while runtime remains safe.
    expect(instance.t(($) => $.i18n.notARealKey)).toBe("此文字暫時無法顯示。");
    await instance.changeLanguage("en");
    // @ts-expect-error Unknown selectors must fail statically while runtime remains safe.
    expect(instance.t(($) => $.i18n.notARealKey)).toBe(
      "This text is temporarily unavailable.",
    );
  });

  it("supports exactly one reviewed typed translation-key style", () => {
    const instance = createInstance();
    initializeI18n(instance, "en");

    const translated: string = instance.t(
      ($) => $.locale.writeFailed,
      { ns: "settings" },
    );
    expect(translated).toBe(
      "Could not save the interface language. The previous setting was restored.",
    );
  });

  it("resolves the reviewed common and shell copy in both locales", () => {
    const cases = [
      {
        locale: "zh-Hant" as const,
        close: "關閉",
        result: "結果：AI 研究對話",
        universe: "全部標的",
        running: "執行中 2",
      },
      {
        locale: "en" as const,
        close: "Close",
        result: "Result: AI Research conversation",
        universe: "Universe",
        running: "Running 2",
      },
    ];

    for (const expected of cases) {
      const instance = createInstance();
      initializeI18n(instance, expected.locale);
      const commonT = instance.getFixedT(expected.locale, "common");
      const shellT = instance.getFixedT(expected.locale, "shell");
      expect(commonT(($) => $.actions.close)).toBe(expected.close);
      expect(commonT(($) => $.boundedProgress.result, {
        destination: expected.locale === "en"
          ? "AI Research conversation"
          : "AI 研究對話",
      })).toBe(expected.result);
      expect(shellT(($) => $.navigation.views.universe)).toBe(expected.universe);
      expect(shellT(($) => $.backgroundWork.activeCount, { count: 2 }))
        .toBe(expected.running);
    }
  });

  it("resolves the reviewed Settings copy inventory in both locales", () => {
    const cases = [
      {
        locale: "zh-Hant" as const,
        localeLabel: "介面語言",
        localeSelfName: "繁體中文",
        action: "儲存",
        workspace: "設定",
        section: "資料來源與排程",
        task: "AI 研究",
        provider: "IBKR Gateway",
        schedule: "IBKR 股價",
        coverage: "交易日 / 價格覆蓋",
        coverageDescription: "以正規交易時段的預期 15 分鐘格線比對本地觀測；沒有獨立證據時，未觀測到的格子只標為未知。",
        coverageReadOnly: "覆蓋診斷為唯讀；補抓須另行確認。",
        coverageMarketScope: "美國上市股票代理範圍",
        coverageSession: "正規交易時段（RTH）",
        storedFundamentals: "已驗證且 TTL 未到期的 SEC 年度投影",
        financialCache: "財務快取",
        news: "新聞資料",
        macro: "總經資料",
        investor: "風險意願高於承受能力",
        investorRiskCapacity: "風險承受能力(1-10)",
        investorAvoidances: "想避開的(逗號分隔)",
        investorFlags: "行為傾向(供助手校準,非診斷)",
        investorNotes: "自由描述(目標、自我觀察、想被怎麼協助)",
        investorDraftSuccess: "草稿已產生(未儲存)",
        investorUpdating: "正在更新投資人設定",
        investorUnset: "未設定",
        investorRiskComparison: "風險意願與風險承受能力:",
        investorSkillMode: "技能模式:off(技能建議屬後續階段,尚未啟用)",
        calibrationStarted: "校準對話已開始",
        calibrationUpdated: "校準回覆已更新",
        proposalPending: "待核准校準提案",
        proposalApply: "套用校準提案",
        investorSaveAction: "儲存設定",
        backlog: "內文佇列：待處理",
        earliest: "最早 2026-07-21T03:04:05Z",
        catalogFailure: "無法載入 AI 模型設定。請重新整理，或到 System / Health 檢查連線。",
        routeBlocked: "本次變更尚未儲存：請先到 Provider 登入與憑證完成 AI 研究所選 provider 的登入。",
        missingModel: "儲存前，請為 AI 研究選擇或輸入模型。",
        environmentRoute: "目前由環境變數控制；可以儲存到 DB，但 runtime 仍以 env 為準。",
        unavailable: "不可選：缺少任務能力",
        maximumEffort: "所選模型支援時，使用最高推理強度。",
        fixedDescription: "較高 effort 的模型可能需要更久；這裡只控制最長等待時間，不會變更模型或 effort。",
        fixedSaved: "固定 AI 任務執行限制已儲存到 profile DB。",
        fixedReset: "固定 AI 任務執行限制已重設為環境變數／內建預設。",
        researchDescription: "控制單次 AI 研究的工具輪數與 subscription driver timeout。API-key 路徑目前只套用 max turns；切頁不中斷與並行會由 server-owned run manager 解決。",
        maxToolCalls: "模型可連續呼叫工具的最大輪數；API-key 與 subscription Research 都會套用。",
        researchSaved: "AI 研究執行限制已儲存到 profile DB。",
        researchReset: "AI 研究執行限制已重設為設定檔／內建預設。",
      },
      {
        locale: "en" as const,
        localeLabel: "Interface language",
        localeSelfName: "English",
        action: "Save",
        workspace: "Settings",
        section: "Data Sources and Schedules",
        task: "AI Research",
        provider: "IBKR Gateway",
        schedule: "IBKR Prices",
        coverage: "Trading-day / Price Coverage",
        coverageDescription: "Compares local observations with the expected 15-minute RTH grid; absent observations remain unknown without independent evidence.",
        coverageReadOnly: "Coverage is read-only. Backfill requires separate confirmation.",
        coverageMarketScope: "US-listed equity proxy",
        coverageSession: "Regular trading hours (RTH)",
        storedFundamentals: "Validated, TTL-unexpired annual SEC projections",
        financialCache: "Financial Cache",
        news: "News Data",
        macro: "Macro Data",
        investor: "Risk appetite above capacity",
        investorRiskCapacity: "Risk capacity (1-10)",
        investorAvoidances: "Avoidances (comma-separated)",
        investorFlags: "Behavioral tendencies (for calibration, not diagnosis)",
        investorNotes: "Free-form notes (goals, observations, and preferred assistance)",
        investorDraftSuccess: "Draft generated (not saved)",
        investorUpdating: "Updating Investor Profile",
        investorUnset: "Not set",
        investorRiskComparison: "Risk appetite and risk capacity:",
        investorSkillMode: "Skill mode: off (skill recommendations are a later phase and are not yet enabled)",
        calibrationStarted: "Calibration conversation started",
        calibrationUpdated: "Calibration response updated",
        proposalPending: "Calibration proposal awaiting approval",
        proposalApply: "Apply calibration proposal",
        investorSaveAction: "Save settings",
        backlog: "Body queue: Pending",
        earliest: "Earliest retry: 2026-07-21T03:04:05Z",
        catalogFailure: "Could not load AI model settings. Refresh the page, or check the connection under System / Health.",
        routeBlocked: "These changes were not saved. Complete the selected provider sign-in for AI Research under Provider Sign-in and Credentials first.",
        missingModel: "Select or enter a model for AI Research before saving.",
        environmentRoute: "The environment currently controls this route. You can save a DB value, but runtime continues to follow the environment override.",
        unavailable: "Unavailable: Task capability is missing",
        maximumEffort: "Use maximum reasoning effort when supported by the selected model.",
        fixedDescription: "Higher-effort models may need more time. These limits only control the maximum wait; they do not change the model or effort.",
        fixedSaved: "Fixed AI task runtime limits were saved to the profile DB.",
        fixedReset: "Fixed AI task runtime limits were reset to the environment or built-in defaults.",
        researchDescription: "Controls tool turns and subscription-driver timeouts for one AI Research run. The API-key path currently applies only the maximum turn limit; page navigation continuity and concurrency remain owned by the server run manager.",
        maxToolCalls: "The maximum number of consecutive tool-call turns; applies to both API-key and subscription Research.",
        researchSaved: "AI Research runtime limits were saved to the profile DB.",
        researchReset: "AI Research runtime limits were reset to the profile file or built-in defaults.",
      },
    ];

    for (const expected of cases) {
      const instance = createInstance();
      initializeI18n(instance, expected.locale);
      const t = instance.getFixedT(expected.locale, "settings");
      const commonT = instance.getFixedT(expected.locale, "common");
      expect(t(($) => $.locale.label)).toBe(expected.localeLabel);
      expect(t(($) => $.locale.selfName)).toBe(expected.localeSelfName);
      expect(t(($) => $.actions.save)).toBe(expected.action);
      expect(t(($) => $.workspace.title)).toBe(expected.workspace);
      expect(t(($) => $.registry.sections.dataSources.title)).toBe(expected.section);
      expect(t(($) => $.models.tasks.aiResearch.label)).toBe(expected.task);
      expect(t(($) => $.dataSources.providers.names.ibkr)).toBe(expected.provider);
      expect(t(($) => $.dataSources.schedule.sources.ibkrPrices.label)).toBe(expected.schedule);
      expect(t(($) => $.dataStorage.coverage.title)).toBe(expected.coverage);
      expect(t(($) => $.dataStorage.coverage.description)).toBe(expected.coverageDescription);
      expect(t(($) => $.dataStorage.coverage.readOnly)).toBe(expected.coverageReadOnly);
      expect(t(($) => $.dataStorage.coverage.facts.marketScopeValue))
        .toBe(expected.coverageMarketScope);
      expect(t(($) => $.dataStorage.coverage.facts.sessionValue)).toBe(expected.coverageSession);
      expect(t(($) => $.dataStorage.labels.fundamentals)).toBe(expected.storedFundamentals);
      expect(t(($) => $.dataStorage.labels.financialCache)).toBe(expected.financialCache);
      expect(t(($) => $.newsStorage.title)).toBe(expected.news);
      expect(t(($) => $.macroStorage.title)).toBe(expected.macro);
      expect.soft(commonT(($) => $.personalization.mismatch.appetiteAboveCapacity))
        .toBe(expected.investor);
      const investor = resources[expected.locale].settings.investor;
      expect.soft((investor as Record<string, unknown>).stances).toBeUndefined();
      expect.soft((investor as Record<string, unknown>).mismatch).toBeUndefined();
      expect.soft(investor.fields.riskCapacity).toBe(expected.investorRiskCapacity);
      expect.soft(investor.fields.avoidances).toBe(expected.investorAvoidances);
      expect.soft(investor.fields.flags).toBe(expected.investorFlags);
      expect.soft(investor.fields.notes).toBe(expected.investorNotes);
      expect.soft(investor.draft.success).toBe(expected.investorDraftSuccess);
      expect(t(($) => $.investor.panel.updating)).toBe(expected.investorUpdating);
      expect(t(($) => $.investor.fields.unset)).toBe(expected.investorUnset);
      expect(t(($) => $.investor.fields.riskComparison)).toBe(expected.investorRiskComparison);
      expect(t(($) => $.investor.fields.skillMode)).toBe(expected.investorSkillMode);
      expect(t(($) => $.investor.calibration.started)).toBe(expected.calibrationStarted);
      expect(t(($) => $.investor.calibration.updated)).toBe(expected.calibrationUpdated);
      expect(t(($) => $.investor.proposal.pending)).toBe(expected.proposalPending);
      expect(t(($) => $.investor.proposal.apply)).toBe(expected.proposalApply);
      expect(t(($) => $.investor.saveAction)).toBe(expected.investorSaveAction);
      expect(t(($) => $.dataSources.schedule.backlog.queue, { value: expected.locale === "en" ? "Pending" : "待處理" }))
        .toBe(expected.backlog);
      expect(t(($) => $.dataSources.schedule.backlog.earliest, { timestamp: "2026-07-21T03:04:05Z" }))
        .toBe(expected.earliest);
      expect(t(($) => $.workspace.catalog.failure)).toBe(expected.catalogFailure);
      expect(t(($) => $.workspace.routes.saveBlocked, { value: expected.task }))
        .toBe(expected.routeBlocked);
      expect(t(($) => $.workspace.routes.missingModel, { taskLabel: expected.task }))
        .toBe(expected.missingModel);
      expect(t(($) => $.models.route.envOverrideDetail)).toBe(expected.environmentRoute);
      expect(t(($) => $.models.compatibility.unavailableReasons, {
        value: expected.locale === "en" ? "Task capability is missing" : "缺少任務能力",
      })).toBe(expected.unavailable);
      expect(t(($) => $.models.effortDescriptions.openai.max))
        .toBe(expected.maximumEffort);
      expect(t(($) => $.runtime.fixed.description)).toBe(expected.fixedDescription);
      expect(t(($) => $.runtime.fixed.saved)).toBe(expected.fixedSaved);
      expect(t(($) => $.runtime.fixed.reset)).toBe(expected.fixedReset);
      expect(t(($) => $.runtime.research.description)).toBe(expected.researchDescription);
      expect(t(($) => $.runtime.research.help.maxToolCalls)).toBe(expected.maxToolCalls);
      expect(t(($) => $.runtime.research.saved)).toBe(expected.researchSaved);
      expect(t(($) => $.runtime.research.reset)).toBe(expected.researchReset);
    }
  });

  it("resolves the Slice 5 Investor workspace copy in both locales", () => {
    const cases = [
      {
        locale: "zh-Hant" as const,
        summary: "投資人設定摘要",
        calibration: "引導式校準",
        topic: "遇到虧損時怎麼做",
        prompt: "假設一個重要持股在短期內下跌 18%，但長期 thesis 尚未明確失效，你通常會怎麼處理？",
        effect: "優先檢視下行風險、部位大小與風控紀律。",
        researchTitle: "本次執行的個人化情境",
        researchNotice: "這是本次研究實際使用的歷史快照，不是目前的投資人設定。",
      },
      {
        locale: "en" as const,
        summary: "Investor Profile summary",
        calibration: "Guided calibration",
        topic: "How you respond to losses",
        prompt: "Suppose an important holding falls 18% over a short period while its long-term thesis is not clearly broken. What would you usually do?",
        effect: "Prioritizes downside, position sizing, and risk limit discipline.",
        researchTitle: "Personalization context for this run",
        researchNotice: "This is the historical snapshot used by this Research run, not your current Investor Profile.",
      },
    ];

    for (const expected of cases) {
      const instance = createInstance();
      initializeI18n(instance, expected.locale);
      const settingsT = instance.getFixedT(expected.locale, "settings");
      const researchT = instance.getFixedT(expected.locale, "research");
      expect(settingsT(($) => $.investor.workspace.summary.title)).toBe(expected.summary);
      expect(settingsT(($) => $.investor.workspace.calibration.title)).toBe(expected.calibration);
      expect(settingsT(($) => $.investor.workspace.topics.lossResponse.label)).toBe(expected.topic);
      expect(settingsT(($) => $.investor.workspace.prompts.lossResponseOpeningV1)).toBe(expected.prompt);
      expect(settingsT(($) => $.investor.workspace.effects.strictRiskControl)).toBe(expected.effect);
      expect(researchT(($) => $.personalization.title)).toBe(expected.researchTitle);
      expect(researchT(($) => $.personalization.runNotice)).toBe(expected.researchNotice);
    }
  });

  it("contains the reviewed remaining-surface namespace inventory in both locales", () => {
    const portfolioResourceOwnership = JSON.parse(readFileSync(resolve(
      import.meta.dirname,
      "../../scripts/i18n/fixtures/portfolio-resource-ownership.json",
    ), "utf8")) as PortfolioOwnershipContract;
    const expectedCounts = {
      common: 80,
      shell: 55,
      settings: 1574,
      research: 251,
      explore: 1841,
      portfolio: 374,
      system: 24,
    } as const;

    const expectedCoveragePaths = [
      ...[
        "scope", "preview", "gaps", "ticker", "reason", "firstBar", "missingDates", "none",
        "beforeFirst", "noHistory", "missing", "partialBars", "confirmTitle", "confirm", "close",
        "nothingToRepair", "consequence", "blocked", "accepted", "succeeded", "partial", "failed",
        "skipped", "unconfirmed", "error",
        "historyTitle", "refreshHistory", "historyEmpty", "historyReadError", "historyComplete",
        "historyIncomplete", "historyBlocked", "historyUnavailable", "historyWindow", "requestsSent",
        "responsesReceived", "requestsUnanswered", "remainingDays", "unconfirmedRequests", "responseIncomplete",
        "scopeChanged", "coverageUnavailable", "journalUnavailable", "collectionRunning", "collectionUnknown",
        "resume", "resumeTitle", "confirmResume", "resumeScope", "cacheOnlyResume", "resumeBudget",
        "historyPage", "previousPage", "nextPage",
      ].map((path) => `repair.${path}`),
      "title",
      "description",
      "readOnly",
      "generatedAt",
      "lookback",
      "lookbackLabel",
      "facts.universe",
      "facts.interval",
      "facts.marketScope",
      "facts.marketScopeValue",
      "facts.session",
      "facts.sessionValue",
      "facts.reviewedThrough",
      "facts.horizonMonths",
      "headings.date",
      "headings.status",
      "headings.expectedSlots",
      "headings.complete",
      "headings.partial",
      "headings.unknown",
      "status.weekend",
      "status.marketClosed",
      "status.inProgress",
      "status.complete",
      "status.partial",
      "status.indeterminateTickers",
      "status.unknown",
      "status.unavailable",
      "reasons.calendarUnavailable",
      "reasons.dateUnreviewed",
      "reasons.observationUnavailable",
      "reasons.noObservations",
      "health.fixtureHorizonLow",
      "health.dateUnreviewed",
      "health.calendarUnavailable",
      "health.marketDbMissing",
      "health.marketDbUnreadable",
      "health.pricesSchemaMissing",
      "drilldown.partialTitle",
      "drilldown.partialDetail",
      "drilldown.unknownTitle",
      "drilldown.unknownDetail",
      "drilldown.unmatched",
      "drilldown.providerIssues",
      "drilldown.securityDefinition",
      "drilldown.priceUnresolvedReview",
      "drilldown.providerAttemptFailed",
      "drilldown.issueRecordedAt",
      "drilldown.issueTimeUnknown",
      "drilldown.sessionWindow",
    ].map((path) => `dataStorage.coverage.${path}`).sort();

    expect(resourceNamespaces).toEqual(Object.keys(expectedCounts));
    const flattenedPortfolioByLocale = new Map<string, Map<string, string>>();
    for (const locale of ["zh-Hant", "en"] as const) {
      const localeResources = resources[locale] as Record<string, unknown>;
      let total = 0;
      for (const [namespace, count] of Object.entries(expectedCounts)) {
        const resource = localeResources[namespace];
        expect.soft(resource, `${locale}.${namespace}`).toBeDefined();
        if (resource && typeof resource === "object" && !Array.isArray(resource)) {
          const actual = flattenResource(resource as ResourceTree).size;
          expect.soft(actual, `${locale}.${namespace}`).toBe(count);
          total += actual;
        }
      }
      expect(total, `${locale}.total`).toBe(4199);
      const research = flattenResource(localeResources.research as ResourceTree);
      expect(research.get("workspace.chooseSupportedEffort")).toBeTruthy();
      expect(research.get("workspace.stopping")).toBeTruthy();
      expect(research.get("workspace.stopUnconfirmed")).toBeTruthy();
      expect([...research.keys()].filter((path) => /^errors\.(?:contextThreshold|contextConfiguration|historyProvenance|compactionUnavailable|outputLimit)/u.test(path)).sort())
        .toEqual([
          "errors.compactionUnavailableDetail", "errors.compactionUnavailableTitle",
          "errors.contextConfigurationDetail", "errors.contextConfigurationTitle",
          "errors.contextThresholdDetail", "errors.contextThresholdTitle",
          "errors.historyProvenanceDetail", "errors.historyProvenanceTitle",
          "errors.outputLimitDetail", "errors.outputLimitTitle",
        ]);
      expect([...research.keys()].filter((path) => /^errors\.(?:persistence|completionUnverified)/u.test(path)).sort())
        .toEqual([
          "errors.completionUnverifiedDetail", "errors.completionUnverifiedTitle",
          "errors.persistenceDetail", "errors.persistenceTitle",
        ]);
      expect(Object.keys(resources[locale].settings.secResearch).sort()).toEqual([...secResearchKeys, "schedule", "formGroups", "formNames"].sort());
      expect(Object.keys(resources[locale].settings.secResearch.schedule).sort()).toEqual([...secScheduleKeys].sort());
      expect(Object.keys(resources[locale].settings.secResearch.formGroups).sort()).toEqual([...secFormGroupKeys].sort());
      expect(Object.keys(resources[locale].settings.secResearch.formNames).sort()).toEqual([...secFormNameKeys].sort());

      const settings = flattenResource(localeResources.settings as ResourceTree);
      expect(
        [...settings.keys()].filter((path) => /dataSources\.schedule\.(?:labels\.(?:readOnly|retired)|sources\.(?:ivHistory|localIncremental|priceBackfill|secCorporateActions))/u.test(path)),
        `${locale}.settings.retiredScheduleCopy`,
      ).toEqual([]);
      expect(settings.has("dataStorage.labels.iv"), `${locale}.settings.dataStorage.labels.iv`)
        .toBe(false);
      expect(settings.has("dataStorage.summary.iv"), `${locale}.settings.dataStorage.summary.iv`)
        .toBe(false);
      expect(
        [...settings.keys()]
          .filter((path) => path.startsWith("dataStorage.coverage."))
          .sort(),
        `${locale}.settings.dataStorage.coverage`,
      ).toEqual(expectedCoveragePaths);

      const portfolio = flattenResource(localeResources.portfolio as ResourceTree);
      flattenedPortfolioByLocale.set(locale, portfolio);
      const expectedPortfolioFamilies = {
        holdings: 69,
        activity: 142,
        capture: 68,
        accountOverview: 36,
        recentActivity: 37,
        tableLabels: 22,
      } as const;
      for (const [family, expected] of Object.entries(expectedPortfolioFamilies)) {
        expect(
          [...portfolio.keys()].filter((key) => key.startsWith(`${family}.`)),
          `${locale}.portfolio.${family}`,
        ).toHaveLength(expected);
      }
      expect([...portfolio.keys()].filter((key) => /(?:^|\.)(?:inventory|copy[0-9]+)(?:\.|$)/u.test(key)))
        .toEqual([]);
    }

    const portfolioSourceFiles = new Map([
      ["src/Holdings.tsx", "holdings"],
      ["src/PortfolioActivity.tsx", "activity"],
      ["src/PortfolioCapturePanel.tsx", "capture"],
      ["src/PortfolioAccountOverview.tsx", "accountOverview"],
      ["src/PortfolioRecentActivity.tsx", "recentActivity"],
    ]);
    const debt = JSON.parse(readFileSync(resolve(
      import.meta.dirname,
      "../../scripts/i18n/visible-literal-debt.json",
    ), "utf8")) as { signatures: Array<{ signature: string; count: number }> };
    expect(portfolioResourceOwnership.version).toBe(2);
    const ownershipSignatures = portfolioResourceOwnership.sourceClaims.map(({ signature }) => signature);
    expect(new Set(ownershipSignatures).size).toBe(portfolioResourceOwnership.sourceClaims.length);
    expect(debt.signatures).toEqual([]);
    expect(portfolioResourceOwnership.sourceClaims).toHaveLength(372);
    expect(portfolioResourceOwnership.sourceClaims.reduce((sum, entry) => sum + entry.count, 0))
      .toBe(391);
    expect(new Set(portfolioResourceOwnership.sourceClaims.map(({ signature }) => (
      (JSON.parse(signature) as [string, string, string])[0]
    )))).toEqual(new Set(portfolioSourceFiles.keys()));

    const reviewedExclusions = new Map([
      ['["src/Holdings.tsx","jsx_attribute","NVDA"]', "holdings-calibration-example"],
      ['["src/PortfolioActivity.tsx","presenter_return","broker_day_gap"]', "broker-day-gap-machine-operand"],
      ['["src/PortfolioRecentActivity.tsx","presenter_return","broker_day_gap"]', "broker-day-gap-machine-operand"],
    ]);
    expect(portfolioResourceOwnership.sourceClaims.filter((entry) => entry.claimType === "excluded")
      .map((entry) => [entry.signature, entry.reason]))
      .toEqual([...reviewedExclusions]);

    const expectedDirectUiClaims = [[
      "holdings.page_header.eyebrow",
      "holdings.surface.eyebrow",
      "src/Holdings.tsx",
      "$.holdings.surface.eyebrow",
    ]];
    const directUiClaims = portfolioResourceOwnership.directUiClaims ?? [];
    expect(directUiClaims.map(({ claimType, id, path, sourceFile, selector }) => [
      claimType,
      id,
      path,
      sourceFile,
      selector,
    ])).toEqual(expectedDirectUiClaims.map(([id, path, sourceFile, selector]) => [
      "direct_ui",
      id,
      path,
      sourceFile,
      selector,
    ]));
    for (const claim of directUiClaims) {
      expect(claim.path.startsWith("holdings.")).toBe(true);
      for (const [locale, portfolio] of flattenedPortfolioByLocale) {
        expect(portfolio.has(claim.path), `${locale}.portfolio.${claim.path}`).toBe(true);
      }
      const consumer = readFileSync(resolve(import.meta.dirname, "../..", claim.sourceFile), "utf8");
      expect(consumer, `${claim.sourceFile} -> ${claim.selector}`).toContain(claim.selector);
    }

    const expectedPresenterClaims = [
      ["operation.holding_create", "holdings.operations.holdingCreate"],
      ["operation.holding_update", "holdings.operations.holdingUpdate"],
      ["operation.holding_close", "holdings.operations.holdingClose"],
      ["operation.overview_load", "accountOverview.operations.overviewLoad"],
      ["operation.overview_toggle_aggregate", "accountOverview.operations.overviewToggleAggregate"],
      ["activity.field.quantity", "activity.fields.quantity"],
      ["activity.field.avg_cost", "activity.fields.avgCost"],
      ["activity.field.currency", "activity.fields.currency"],
      ["activity.field.notes", "activity.fields.notes"],
      ["activity.field.thesis", "activity.fields.thesis"],
      ["activity.field.tags", "activity.fields.tags"],
      ["activity.field.market_value", "activity.fields.marketValue"],
      ["activity.field.unrealized_pnl", "activity.fields.unrealizedPnl"],
      ["activity.unknown.stable_id", "activity.unknown.stableId"],
      ["activity.unknown.field", "activity.unknown.field"],
      ["activity.position_context.complete", "activity.surface.positionContextComplete"],
      ["activity.gross_notional_kind.deterministic_arithmetic", "activity.surface.grossNotionalKind"],
      ["developer.code", "capture.diagnostics.code"],
      ["developer.route", "capture.diagnostics.route"],
    ];
    expect(portfolioResourceOwnership.presenterClaims
      .map(({ claimType, id, path }) => [claimType, id, path]))
      .toEqual(expectedPresenterClaims.map(([id, path]) => ["presenter", id, path]));
    const expectedReferenceClaims = [[
      "developer.status",
      "capture.surface.runsStateHeader",
      '["src/PortfolioCapturePanel.tsx","runtime_cjk","狀態"]',
    ]];
    expect(portfolioResourceOwnership.referenceClaims
      .map(({ claimType, id, path, sourceSignature }) => [claimType, id, path, sourceSignature]))
      .toEqual(expectedReferenceClaims.map(([id, path, sourceSignature]) => [
        "presenter_reference",
        id,
        path,
        sourceSignature,
      ]));

    const sourcePathClaims = new Map<string, PortfolioSourceClaim[]>();
    for (const entry of portfolioResourceOwnership.sourceClaims) {
      const [sourceFile, kind, sourceCopy] = JSON.parse(entry.signature) as [string, string, string];
      const isTableLabel = (sourceFile === "src/Holdings.tsx" && kind === "object_property"
          && ["Account", "Symbol", "Asset", "Qty", "Currency", "Avg Cost", "Market Value", "Notes", "Status"].includes(sourceCopy))
        || (sourceFile === "src/PortfolioCapturePanel.tsx" && kind === "object_property"
          && ["Avg Cost", "Market Value", "Unrealized P&L"].includes(sourceCopy))
        || (sourceFile === "src/PortfolioAccountOverview.tsx"
          && ((kind === "object_property" && ["Capture Run", "Base Currency"].includes(sourceCopy))
            || kind === "tuple_column_label"));
      const expectedFamily = isTableLabel ? "tableLabels" : portfolioSourceFiles.get(sourceFile);
      if (entry.claimType === "excluded") {
        expect(reviewedExclusions.has(entry.signature), entry.signature).toBe(true);
        expect(entry.path).toBeUndefined();
        expect(entry.paths).toBeUndefined();
        continue;
      }
      const paths = entry.paths ?? (entry.path ? [entry.path] : []);
      expect(paths.length, entry.signature).toBeGreaterThan(0);
      if (entry.claimType === "plural_exact") expect(paths).toHaveLength(2);
      if (entry.claimType === "compound_plural") {
        expect(entry.signature).toBe('["src/PortfolioRecentActivity.tsx","runtime_cjk","${manualActionLabel(item.action)} · ${item.changes.length} 項欄位"]');
        expect(paths).toEqual([
          "recentActivity.surface.manualFact",
          "recentActivity.fieldCount.one",
          "recentActivity.fieldCount.other",
        ]);
      }
      if (!["plural_exact", "compound_plural"].includes(entry.claimType)) expect(paths).toHaveLength(1);
      const normalizedSource = normalizePortfolioCopy(sourceCopy);
      for (const path of paths) {
        expect(path.startsWith(`${expectedFamily}.`), `${entry.signature} -> ${path}`).toBe(true);
        for (const [locale, portfolio] of flattenedPortfolioByLocale) {
          expect(portfolio.has(path), `${locale}.portfolio.${path}`).toBe(true);
        }
        const normalizedResource = normalizePortfolioCopy(flattenedPortfolioByLocale.get("zh-Hant")!.get(path)!);
        if (["exact", "shared_exact", "plural_exact"].includes(entry.claimType)) {
          expect(normalizedResource, `${entry.signature} -> ${path}`).toBe(normalizedSource);
        } else if (entry.claimType === "template_prefix") {
          expect(normalizedResource.startsWith(normalizedSource), `${entry.signature} -> ${path}`).toBe(true);
        } else if (entry.claimType === "template_suffix") {
          expect(normalizedResource.endsWith(normalizedSource), `${entry.signature} -> ${path}`).toBe(true);
        } else {
          expect(path === paths[0] ? normalizedResource === normalizedSource : normalizedSource.endsWith(normalizedResource), `${entry.signature} -> ${path}`).toBe(true);
        }
        const claims = sourcePathClaims.get(path) ?? [];
        claims.push(entry);
        sourcePathClaims.set(path, claims);
      }
    }
    for (const [path, pathClaims] of sourcePathClaims) {
      const exactClaims = pathClaims.filter(({ claimType }) => claimType === "shared_exact");
      if (exactClaims.length === 0) continue;
      expect(exactClaims).toHaveLength(pathClaims.length);
      expect(new Set(exactClaims.map(({ sharedContext }) => sharedContext))).toEqual(new Set([path]));
    }

    for (const reference of portfolioResourceOwnership.referenceClaims) {
      expect(sourcePathClaims.get(reference.path)?.map(({ signature }) => signature))
        .toContain(reference.sourceSignature);
      for (const [locale, portfolio] of flattenedPortfolioByLocale) {
        expect(portfolio.has(reference.path), `${locale}.portfolio.${reference.path}`).toBe(true);
      }
    }

    const presenterPaths = new Set(portfolioResourceOwnership.presenterClaims.map(({ path }) => path));
    expect(new Set(presenterPaths).size).toBe(expectedPresenterClaims.length);
    expect([...presenterPaths].filter((path) => sourcePathClaims.has(path))).toEqual([]);
    const directUiPaths = new Set(directUiClaims.map(({ path }) => path));
    expect(new Set(directUiPaths).size).toBe(expectedDirectUiClaims.length);
    expect([...directUiPaths].filter((path) => sourcePathClaims.has(path) || presenterPaths.has(path))).toEqual([]);
    const allPortfolioPaths = [...flattenedPortfolioByLocale.get("zh-Hant")!.keys()].sort();
    const claimedPaths = new Set([...sourcePathClaims.keys(), ...presenterPaths, ...directUiPaths]);
    expect(allPortfolioPaths.filter((path) => !claimedPaths.has(path))).toEqual([]);
    expect([...claimedPaths].sort()).toEqual(allPortfolioPaths);
    expect(claimedPaths.size).toBe(374);

    const familyClaimCounts = Object.fromEntries(["holdings", "activity", "capture", "accountOverview", "recentActivity", "tableLabels"]
      .map((family) => [family, [...claimedPaths].filter((path) => path.startsWith(`${family}.`)).length]));
    expect(familyClaimCounts).toEqual({
      holdings: 69,
      activity: 142,
      capture: 68,
      accountOverview: 36,
      recentActivity: 37,
      tableLabels: 22,
    });
    expect(resources["zh-Hant"].portfolio.holdings.validation.tickerQuantityRequired)
      .toBe("Ticker and non-zero quantity are required");
  });

  it("moves shared model chrome to one Common owner without Settings duplicates", () => {
    const expectedModels = {
      "zh-Hant": {
        blockedOption: "{{model}}（{{reason}}）",
        reasons: {
          missingActiveCredential: "尚未設定此 provider 的登入",
          modelAuthUnverified: "Claude OAuth 尚未開放；需經受控 live 驗證與版本更新",
          modelEntitlementUnverified: "尚未確認此登入可用此模型；請重新驗證模型清單",
          taskAuthModeUnsupported: "此登入方式不支援這個任務",
          reviewAdmissionRequired: "儲存後，到「審查文章關聯」查看此模型與登入方式的能力檢查。",
          taskTestUnsupported: "此登入方式尚不支援實際測試",
          taskCapabilityMissing: "缺少任務能力",
          modelNotVisible: "此登入的探索清單未顯示此模型",
          modelNotInRegistry: "這個模型不在目錄中，請重新選擇現行模型再執行。",
          discoveryUnavailable: "暫時無法讀取模型探索狀態",
          providerCallFailed: "provider 實際呼叫失敗",
          reauthRequired: "登入已失效，請重新登入",
          subscriptionPlanRequired: "需要 ChatGPT Pro 方案",
          subscriptionPlanUnverified: "尚未確認 ChatGPT 方案；請先同步帳戶用量，再重試",
          modelTaskUnsupported: "此模型不支援這個任務",
          modelOutputLimitUnknown: "此路由尚不知道該模型的輸出上限",
          protocolIncompatible: "內附的模型 adapter 不相容",
          protocolResourceExhausted: "模型 adapter 已超出受限資源",
          contextWindowExceeded: "內容超出此模型的 context window",
          versionIncompatible: "內附的模型 runtime 版本不相容",
          subscriptionUsageUnavailable: "目前無法使用 ChatGPT 訂閱額度",
          subscriptionUsageLimit: "已達 ChatGPT 方案用量限制；請至管理用量確認",
          adapterUnavailable: "內附的模型 adapter 無法使用",
          timeout: "模型請求逾時",
          modelRetired: "此模型已退出新執行",
          modelRequired: "尚未選擇模型",
        },
        authModes: {
          apiKey: "API key",
          apiKeyPool: "API key pool",
          chatgptOauth: "ChatGPT 訂閱登入",
          claudeCodeOauth: "Claude 訂閱登入",
        },
        thinkingModes: {
          none: "無特殊 thinking 行為",
          manualBudget: "使用手動 thinking budget",
          adaptiveOptIn: "可選擇 adaptive thinking",
          adaptiveDefaultOn: "預設開啟 adaptive thinking",
          adaptiveAlwaysOn: "固定開啟 adaptive thinking",
        },
      },
      en: {
        blockedOption: "{{model}} ({{reason}})",
        reasons: {
          missingActiveCredential: "No sign-in is configured for this provider",
          modelAuthUnverified: "Claude OAuth is not enabled; controlled live validation and a version update are required",
          modelEntitlementUnverified: "This model is not yet confirmed for this sign-in. Verify the model list again",
          taskAuthModeUnsupported: "This sign-in method does not support the task",
          reviewAdmissionRequired: "After saving, open Review article links to check this model and sign-in method.",
          taskTestUnsupported: "This sign-in method does not yet support live testing",
          taskCapabilityMissing: "Task capability is missing",
          modelNotVisible: "This model does not appear in the discovery list for this sign-in",
          modelNotInRegistry: "Model not in the catalog. Select a current model before running.",
          discoveryUnavailable: "Model discovery status is temporarily unavailable",
          providerCallFailed: "The live provider call failed",
          reauthRequired: "The sign-in has expired. Sign in again",
          subscriptionPlanRequired: "Requires a ChatGPT Pro plan",
          subscriptionPlanUnverified: "The ChatGPT plan has not been verified. Sync account usage, then try again",
          modelTaskUnsupported: "This model does not support this task",
          modelOutputLimitUnknown: "This model's output limit is unknown for this route",
          protocolIncompatible: "The bundled model adapter is incompatible",
          protocolResourceExhausted: "The model adapter exceeded its bounded resources",
          contextWindowExceeded: "The content exceeds this model's context window",
          versionIncompatible: "The bundled model runtime version is incompatible",
          subscriptionUsageUnavailable: "ChatGPT subscription usage is currently unavailable",
          subscriptionUsageLimit: "ChatGPT plan usage limit reached; check Manage usage",
          adapterUnavailable: "The bundled model adapter is unavailable",
          timeout: "The model request timed out",
          modelRetired: "This model is retired for new runs",
          modelRequired: "No model selected",
        },
        authModes: {
          apiKey: "API key",
          apiKeyPool: "API key pool",
          chatgptOauth: "ChatGPT subscription sign-in",
          claudeCodeOauth: "Claude subscription sign-in",
        },
        thinkingModes: {
          none: "No special thinking behavior",
          manualBudget: "Uses a manual thinking budget",
          adaptiveOptIn: "Adaptive thinking available",
          adaptiveDefaultOn: "Adaptive thinking on by default",
          adaptiveAlwaysOn: "Adaptive thinking always on",
        },
      },
    } as const;
    const removedSettingsPaths = [
      "models.catalog.unavailable",
      "models.credentials.missing",
      "models.credentials.apiKey",
      "models.credentials.apiKeyPool",
      "models.credentials.chatgptOAuth",
      "models.credentials.claudeCodeOAuth",
      "models.compatibility.legacyMode",
      "models.compatibility.missingCapability",
      "models.compatibility.unsupported",
      "models.compatibility.modelNotVisible",
      "models.groups.available",
      "models.groups.visibleDisabled",
      "models.groups.advanced",
      "models.groups.current",
      "models.custom.unknown",
      "models.thinking.none",
      "models.thinking.manualBudget",
      "models.thinking.adaptiveOptIn",
      "models.thinking.adaptiveDefaultOn",
      "models.thinking.adaptiveAlwaysOn",
      "models.test.failed",
      "models.test.unsupported",
      "providers.openAI.tokenExpired",
    ] as const;

    for (const locale of ["zh-Hant", "en"] as const) {
      const commonModels = (resources[locale].common as ResourceTree).models as ResourceTree;
      expect(commonModels, `${locale}.common.models`).toEqual(expectedModels[locale]);
      expect(flattenResource(commonModels).size, `${locale}.common.models`).toBe(36);
      const settings = flattenResource(resources[locale].settings as ResourceTree);
      for (const path of removedSettingsPaths) {
        expect.soft(settings.has(path), `${locale}.settings.${path}`).toBe(false);
      }
    }
  });

  it("preserves the reviewed pre-Slice-5 Settings-origin inventory across the Common move", () => {
    const postSliceCommonModelPaths = [
      "blockedOption",
      "reasons.subscriptionUsageLimit",
      "reasons.modelRetired",
      "reasons.modelRequired",
      "reasons.subscriptionPlanUnverified",
      "reasons.modelEntitlementUnverified",
      "reasons.reviewAdmissionRequired",
    ] as const;
    const postSliceSettingsPaths = [
      "errors.noActiveLogin",
      "models.route.clearSaved", "models.route.sources.unconfigured",
      "models.tasks.saReviewSummary.label", "models.tasks.saReviewSummary.description",
      "models.tasks.saArticleClassification.label",
      "models.tasks.saArticleClassification.description",
      "runtime.fixed.fields.saArticleClassification",
      ...Array.from(flattenResource(resources.en.settings.ibkrNews).keys()).map((key) => `ibkrNews.${key}`),
      ...["title", "refresh", "save", "undo", "defaults", "threshold", "unavailable", "invalidSaved", "saveError"]
        .map((key) => `dataSources.financialCapture.${key}`),
      ...["title", "refresh", "save", "undo", "defaults", "limit", "age", "bodyScope", "commentScope", "failureLimit", "retryDelay", "commentBudget",
        "commentMaxArticleAge", "commentRepairArchived", "commentRepairAgeExcluded",
        "bodyGroup", "routineGroup", "repairGroup", "bodyAgeNote", "commentScopeNote", "alphaPicksOnly", "alphaPicksOnlyNote", "commentAgeRange", "commentAgeUnlimited",
        "largeThreadNote", "repairIntervalValue", "repairIntervalOff", "repairBudgetValue", "repairBudgetManual",
        "largeThreadCount", "quickSyncBudget", "commentRepairInterval", "commentRepairBudget",
        "commentRepairNoProgress",
        "commentRepairBackoffAfter", "commentRepairBackoff", "commentRepairBackoffMax",
        "commentRepairProgress", "commentRepairUnavailable", "commentRepairCounts", "commentRepairArticle", "commentRepairCoolingUntil",
        "commentRepairNoYield_one", "commentRepairNoYield_other", "commentRepairOmitted_one", "commentRepairOmitted_other",
        "commentRepairWindowStart", "commentRepairWindowEnd", "commentRepairTimezone",
        "allRetained", "current", "tracked", "unavailable", "invalidSaved", "saveError", "progress",
        "progressUnavailable", "next", "counts", "states.not_started", "states.pending", "states.running",
        "states.waiting", "states.paused", "states.cancelling", "states.cancelled", "states.partial", "states.complete",
      ].map((key) => `dataSources.articles.${key}`),
      ...Array.from(flattenResource(resources.en.settings.financialCoverage).keys()).map((key) => `financialCoverage.${key}`),
      ...[
        "title", "limited", "chars", "unlimited", "modelLimit", "history", "statement", "annual", "quarterly",
        "income", "balance", "cashflow", "periodLabel", "pages", "costBasis", "save", "undo", "defaults", "invalid", "invalidSaved",
      ].map((key) => `dataSources.routing.read.${key}`),
      "dataSources.providers.health.noAcquisition",
      "dataSources.providers.health.localAcquired",
      "dataSources.providers.health.acquisitionTimeUnknown",
      "dataSources.providers.health.acquisitionUnavailable",
      "macroStorage.frequency.daily",
      "macroStorage.frequency.monthly",
      "macroStorage.frequency.quarterly",
      "dataSources.providers.health.activity.recentCapture",
      "dataSources.providers.health.activity.refreshIssue",
      "dataSources.providers.health.activity.pending",
      "dataSources.providers.health.activity.latestAttempt",
      "dataSources.providers.health.activity.lastComplete",
      "dataSources.providers.health.activity.outcomes.complete",
      "dataSources.providers.health.activity.outcomes.succeeded",
      "dataSources.providers.health.activity.outcomes.degraded",
      "dataSources.providers.health.activity.outcomes.failed",
      "dataSources.providers.health.activity.outcomes.deferred",
      "dataSources.providers.health.activity.outcomes.pending",
      "dataSources.providers.health.activity.outcomes.skipped",
      "dataSources.providers.health.activity.outcomes.unknown",
      "dataSources.providers.health.activity.scopes.alphaPicks",
      "dataSources.providers.health.activity.scopes.marketNews",
      "dataSources.providers.health.activity.scopes.current",
      "dataSources.providers.health.activity.scopes.closed",
      "dataSources.providers.health.activity.scopes.unknown",
      "dataSources.schedule.macroErrors.scoped",
      "dataSources.schedule.macroErrors.requests",
      "dataSources.schedule.macroErrors.stored",
      "dataSources.schedule.macroErrors.symbolReason",
      "dataSources.schedule.macroErrors.forbidden",
      "dataSources.schedule.macroErrors.unauthorized",
      "dataSources.schedule.macroErrors.rateLimited",
      "dataSources.schedule.macroErrors.transportFailed",
      "dataSources.schedule.macroErrors.responseInvalid",
      "dataSources.schedule.macroErrors.rowsRejected",
      "dataSources.schedule.macroErrors.generic",
      "dataSources.catalog.methods.browser_page_capture",
      "dataSources.routing.datasets.saCompany",
      "dataSources.routing.datasets.saValuation",
      "dataSources.routing.datasets.saEstimates",
      "dataSources.catalog.title",
      "dataSources.catalog.seekingAlpha",
      "dataSources.catalog.category",
      "dataSources.catalog.provider",
      "dataSources.catalog.integration",
      "dataSources.catalog.acquisition",
      "dataSources.catalog.access",
      "dataSources.catalog.management",
      "dataSources.catalog.implemented",
      "dataSources.catalog.candidate",
      "dataSources.catalog.integratedElsewhere",
      "dataSources.catalog.notIntegrated",
      "dataSources.catalog.routeScope",
      "dataSources.catalog.massiveFinancialMissing",
      "dataSources.catalog.saCaptureScope",
      "dataSources.catalog.credentials.configured",
      "dataSources.catalog.credentials.missing",
      "dataSources.catalog.credentials.unknown",
      "dataSources.catalog.credentials.notUsed",
      "dataSources.catalog.reload",
      "dataSources.catalog.empty",
      "dataSources.catalog.loadFailed",
      "dataSources.catalog.openControl",
      "dataSources.catalog.categories.financial_statements",
      "dataSources.catalog.categories.valuation_ratings",
      "dataSources.catalog.categories.earnings_estimates",
      "dataSources.catalog.categories.current_quotes",
      "dataSources.catalog.categories.price_history",
      "dataSources.catalog.categories.news",
      "dataSources.catalog.categories.company_events",
      "dataSources.catalog.categories.macro",
      "dataSources.catalog.categories.recommendations",
      "dataSources.catalog.categories.research_content",
      "dataSources.catalog.categories.holdings",
      "dataSources.catalog.categories.filings",
      "dataSources.catalog.methods.on_demand_api",
      "dataSources.catalog.methods.not_implemented",
      "dataSources.catalog.methods.gateway_snapshot",
      "dataSources.catalog.methods.app_job",
      "dataSources.catalog.methods.price_worker",
      "dataSources.catalog.methods.browser_extension",
      "dataSources.catalog.methods.app_job_and_on_demand",
      "dataSources.catalog.methods.account_capture",
      "dataSources.catalog.methods.local_and_opt_in_update",
      "dataSources.catalog.requirements.public_identity",
      "dataSources.catalog.requirements.metered_requests",
      "dataSources.catalog.requirements.endpoint_entitlement_unverified",
      "dataSources.catalog.requirements.signed_in_browser_subscription",
      "dataSources.catalog.requirements.gateway_market_access",
      "dataSources.catalog.requirements.gateway_news_access",
      "dataSources.catalog.requirements.gateway_account_access",
      "dataSources.catalog.requirements.api_key",
      "dataSources.catalog.controls.financial_sources",
      "dataSources.catalog.controls.source_schedules",
      "dataSources.catalog.controls.macro_schedules",
      "dataSources.catalog.controls.sa_extension",
      "dataSources.catalog.controls.connections",
      "dataSources.catalog.controls.price_coverage",
      "dataSources.catalog.controls.sec_research",
      "dataSources.routing.title",
      "dataSources.routing.dataset",
      "dataSources.routing.selectionOrder",
      "dataSources.routing.datasets.fundamentals",
      "dataSources.routing.datasets.detailed",
      "dataSources.routing.datasets.earnings",
      "dataSources.routing.choose",
      "dataSources.routing.moveUp",
      "dataSources.routing.moveDown",
      "dataSources.routing.save",
      "dataSources.routing.undo",
      "dataSources.routing.noSources",
      "dataSources.routing.defaultSelection",
      "dataSources.routing.savedSelection",
      "dataSources.routing.invalid",
      "dataSources.routing.publicSource",
      "dataSources.routing.metered",
      "dataSources.routing.entitlementUnknown",
      "dataSources.routing.notImplemented",
      "dataSources.routing.loadFailed",
      "dataSources.routing.saveFailed",
      "dataSources.routing.budget.title",
      "dataSources.routing.budget.allowPaid",
      "dataSources.routing.budget.daily",
      "dataSources.routing.budget.minute",
      "dataSources.routing.budget.save",
      "dataSources.routing.budget.undo",
      "dataSources.routing.budget.enabled",
      "dataSources.routing.budget.disabled",
      "dataSources.routing.budget.unconfigured",
      "dataSources.routing.budget.invalidLimits",
      "dataSources.routing.budget.confirmTitle",
      "dataSources.routing.budget.confirmLimits",
      "dataSources.routing.budget.notDollarCap",
      "dataSources.routing.budget.confirm",
      "dataSources.schedule.controls.schedule",
      "dataSources.schedule.controls.interval",
      "dataSources.schedule.controls.apply",
      "dataSources.schedule.controls.run",
      "dataSources.schedule.watchdog.deadline",
      "dataSources.schedule.watchdog.deadlineAria",
      "dataSources.schedule.watchdog.apply",
      "dataSources.schedule.watchdog.elapsed",
      "dataSources.schedule.watchdog.suspectedStuck",
      "dataSources.schedule.watchdog.stage",
      "dataSources.schedule.watchdog.gatewayBusy",
      "dataSources.schedule.watchdog.unknownOwner",
      "dataSources.schedule.watchdog.acquiredAt",
      "dataSources.schedule.watchdog.startedAt",
      ...["starting", "connecting", "preparing", "qualification", "history", "fetching", "committing", "disconnecting", "complete"]
        .map((stage) => `dataSources.schedule.watchdog.stages.${stage}`),
      ...secScheduleKeys.map((key) => `secResearch.schedule.${key}`),
      ...secFormGroupKeys.map((key) => `secResearch.formGroups.${key}`),
      ...secFormNameKeys.map((key) => `secResearch.formNames.${key}`),
      "dataSources.schedule.sources.secResearch.label",
      "dataSources.schedule.sources.secResearch.description",
      "dataSources.schedule.sources.fredSeries.label",
      "dataSources.schedule.sources.fredSeries.description",
      "dataSources.schedule.sources.fredReleaseDates.label",
      "dataSources.schedule.sources.fredReleaseDates.description",
      "dataSources.schedule.sources.finnhubEconomic.label",
      "dataSources.schedule.sources.finnhubEconomic.description",
      "dataSources.schedule.sources.finnhubEarnings.label",
      "dataSources.schedule.sources.finnhubEarnings.description",
      "dataSources.schedule.sources.finnhubIpo.label",
      "dataSources.schedule.sources.finnhubIpo.description",
      ...secResearchKeys.map((key) => `secResearch.${key}`),
      "workspace.routes.savedRefreshFailed",
      "workspace.routes.saveUnknown",
      "workspace.routes.saveSuperseded",
      "workspace.routes.saveRejected",
      "workspace.routes.readSavedState",
      "dataStorage.coverage.drilldown.providerAttemptFailed",
      "dataStorage.coverage.drilldown.issueRecordedAt",
      "dataStorage.coverage.drilldown.issueTimeUnknown",
      "dataStorage.storedPriceCoverage",
      "dataStorage.cacheDiagnostics",
      "dataStorage.cacheScope",
      "dataStorage.secProjectionScope",
      "newsStorage.anyProviderSuccess",
      "newsStorage.freshnessScope",
      "newsStorage.latestRunCounts",
      "newsStorage.runCounts",
      "newsStorage.tickerIssues",
      "newsStorage.completenessUnknown",
      "newsStorage.subscriptionDenied",
      "newsStorage.requestTimeout",
      "newsStorage.collectionFailed",
      "dataStorage.lifecycle.summary.diagnostics",
      "dataStorage.lifecycle.automation.schedule",
      "dataStorage.lifecycle.automation.scheduleLabels.scheduled",
      "dataStorage.lifecycle.automation.scheduleLabels.due",
      "dataStorage.lifecycle.automation.scheduleLabels.disabled",
      "dataStorage.lifecycle.automation.scheduleLabels.invalid",
      "dataStorage.lifecycle.automation.advancedSettings",
      "models.tasks.lifecycleInvestigation.label",
      "models.tasks.lifecycleInvestigation.description",
      "models.test.connectionAndFormat",
      "models.test.connectionAndFormatSucceeded",
      ...[
        "scope", "preview", "gaps", "ticker", "reason", "firstBar", "missingDates", "none",
        "beforeFirst", "noHistory", "missing", "partialBars", "confirmTitle", "confirm", "close",
        "nothingToRepair", "consequence", "blocked", "accepted", "succeeded", "partial", "failed",
        "skipped", "unconfirmed", "error",
        "historyTitle", "refreshHistory", "historyEmpty", "historyReadError", "historyComplete",
        "historyIncomplete", "historyBlocked", "historyUnavailable", "historyWindow", "requestsSent",
        "responsesReceived", "requestsUnanswered", "remainingDays", "unconfirmedRequests", "responseIncomplete",
        "scopeChanged", "coverageUnavailable", "journalUnavailable", "collectionRunning", "collectionUnknown",
        "resume", "resumeTitle", "confirmResume", "resumeScope", "cacheOnlyResume", "resumeBudget",
        "historyPage", "previousPage", "nextPage",
      ].map((path) => `dataStorage.coverage.repair.${path}`),
      "workspace.routes.effortRequired",
      "workspace.routes.modelRetired",
      "models.route.effortRequired",
      "models.route.modelRetired",
      "models.catalog.selectEffort",
      "models.catalog.viewLastResult",
      "models.catalog.sdkCandidates",
      "models.credentials.plan",
      "models.compatibility.notInLastModelList",
      "models.metrics.modelListObservedAt",
      "models.metrics.officialPricing",
      "actions.refreshStatus",
      "dataStorage.coverage.generatedAt",
      "dataStorage.coverage.drilldown.securityDefinition",
      "dataStorage.coverage.drilldown.priceUnresolvedReview",
      "dataSources.schedule.history.gatewayUnavailable",
      "dataSources.schedule.history.priceUnresolved_one",
      "dataSources.schedule.history.priceUnresolved_other",
      "dataSources.schedule.history.newsCoverageIncomplete_one",
      "dataSources.schedule.history.newsCoverageIncomplete_other",
      "dataSources.schedule.history.newsCoverageCounts",
      "providers.accountUsage.syncFailedNoSnapshot",
      "providers.accountUsage.manageUsage",
      "providers.openAI.officialDescription",
      "providers.openAI.official",
      "providers.openAI.legacy",
      "providers.openAI.planMissing",
      "providers.openAI.signedOut",
      "providers.openAI.signOut",
      "providers.openAI.signOutConfirmed",
      "providers.openAI.signOutUnconfirmed",
      "providers.openAI.signOutBeforeDelete",
      "providers.openAI.usageUnverified",
      "providers.probe.officialCapabilities",
      "providers.probe.officialWebSearch",
      "dataSources.extension.readFailed",
      "dataSources.extension.readFailedRetained",
      "providers.accountUsage.syncTransportFailed",
      "providers.accountUsage.cachedReadFailedStale",
      "providers.accountUsage.cachedReadFailedNone",
      "providers.accountUsage.retryLocalRead",
      "providers.accountUsage.syncClaudeCost",
      "providers.accountUsage.fiveHourWindow",
      "providers.accountUsage.sevenDayWindow",
      "providers.discovery.drawerTitle",
      "dataSources.extension.degraded",
      "dataSources.extension.workloads.alphaPicks",
      "dataSources.extension.workloads.marketNews",
      "dataSources.extension.workloads.financials",
      "dataSources.extension.segments.acquisition",
      "dataSources.extension.status.captureDeferred",
      "dataSources.extension.status.taskStarted",
      "dataSources.extension.status.recoverySince",
      "dataSources.extension.status.capturePartial",
      "dataSources.extension.status.partial",
      "dataSources.extension.status.captureDegraded",
      "dataSources.extension.status.legacyCauseAbsent",
      "dataSources.extension.status.diagnosticsRejected",
      "dataSources.extension.status.additionalDiagnostics",
      "dataSources.extension.status.captureCounts",
      "dataSources.extension.commentBacklog.mainComplete",
      "dataSources.extension.commentBacklog.pending_one",
      "dataSources.extension.commentBacklog.pending_other",
      "dataSources.extension.commentBacklog.coverageUnverified",
      "dataSources.extension.commentProgress.saved_one",
      "dataSources.extension.commentProgress.saved_other",
      "dataSources.extension.commentProgress.pending_one",
      "dataSources.extension.commentProgress.pending_other",
      "dataSources.extension.commentProgress.stops.timeout",
      "dataSources.extension.commentProgress.stops.maxScrolls",
      "dataSources.extension.commentProgress.stops.stableBottom",
      "dataSources.extension.commentProgress.stops.controlsUnresolved",
      "dataSources.extension.commentProgress.stops.unknown",
      "dataSources.extension.stages.tabNavigation",
      "dataSources.extension.stages.pageReadiness",
      "dataSources.extension.stages.scriptInjection",
      "dataSources.extension.stages.contentParse",
      "dataSources.extension.stages.nativeTransport",
      "dataSources.extension.stages.localPersistence",
      "dataSources.extension.stages.reconciliation",
      "dataSources.extension.stages.extensionRuntime",
      "dataSources.extension.reasons.accessRestricted",
      "dataSources.extension.reasons.loginRequired",
      "dataSources.extension.reasons.verificationRequired",
      "dataSources.extension.reasons.rateLimited",
      "dataSources.extension.reasons.collectorRecoveryRequired",
      "dataSources.extension.reasons.modalBlocked",
      "dataSources.extension.reasons.navigationTimeout",
      "dataSources.extension.reasons.detailTimeout",
      "dataSources.extension.reasons.domNotReady",
      "dataSources.extension.reasons.parserEmpty",
      "dataSources.extension.reasons.articleBodyMissing",
      "dataSources.extension.reasons.articleBodyCommentThread",
      "dataSources.extension.reasons.articleBodyDisclosureOnly",
      "dataSources.extension.reasons.articleBodyMetadataOnly",
      "dataSources.extension.reasons.nativeHostUnavailable",
      "dataSources.extension.reasons.extensionDependencyMissing",
      "dataSources.extension.reasons.reconciliationFailed",
      "dataSources.extension.reasons.commentScanFailed",
      "dataSources.extension.reasons.articleContextChanged",
      "dataSources.extension.reasons.unknownFailure",
      "dataSources.extension.reasons.tabClosed",
      "dataSources.extension.reasons.browserApiFailed",
      "dataSources.extension.reasons.scriptInjectionFailed",
      "dataSources.extension.reasons.nativeResponseInvalid",
      "dataSources.extension.reasons.databaseBusy",
      "dataSources.extension.reasons.databaseIntegrityFailed",
      "dataSources.extension.reasons.databaseWriteFailed",
      "dataSources.extension.developer.jobName",
      "dataSources.extension.developer.stage",
      "dataSources.extension.developer.reason",
      "dataSources.extension.developer.target",
      "dataSources.extension.developer.occurredAt",
      "dataSources.extension.developer.retryable",
      "dataSources.extension.developer.attemptCount",
      "dataSources.extension.developer.recurrence",
      "dataSources.extension.developer.omittedCount",
      "macroStorage.schedule.disabled",
      "macroStorage.schedule.enabledCount_one",
      "macroStorage.schedule.enabledCount_other",
      "macroStorage.schedule.unknown",
      "macroStorage.schedule.title",
      "macroStorage.schedule.historyNote",
      "macroStorage.headings.units",
      "macroStorage.counts.coverageUnknown",
      "macroStorage.counts.coverageNote",
      "macroStorage.guide.open",
      "macroStorage.guide.frequency",
      "macroStorage.guide.adjustment",
      "macroStorage.guide.periodNote",
      "macroStorage.guide.initialRelease",
      "macroStorage.guide.vintages",
      "macroStorage.guide.revisionUnknown",
      "macroStorage.guide.interpretationNote",
      "macroStorage.guide.source",
      "macroStorage.guide.series.FEDFUNDS",
      "macroStorage.guide.series.DGS10",
      "macroStorage.guide.series.DGS2",
      "macroStorage.guide.series.T10Y2Y",
      "macroStorage.guide.series.CPIAUCNS",
      "macroStorage.guide.series.CPILFESL",
      "macroStorage.guide.series.UNRATE",
      "macroStorage.guide.series.PAYEMS",
      "macroStorage.guide.series.GDP",
      "macroStorage.guide.series.GDPC1",
      "macroStorage.guide.series.VIXCLS",
      "dataStorage.lifecycle.title",
      "dataStorage.lifecycle.openWorkflow",
      "dataStorage.lifecycle.summary.activeCases",
      "dataStorage.lifecycle.summary.sourceMissing",
      "dataStorage.lifecycle.automation.title",
      "dataStorage.lifecycle.automation.mode",
      "dataStorage.lifecycle.automation.modes.off",
      "dataStorage.lifecycle.automation.modes.check_only",
      "dataStorage.lifecycle.automation.modes.automatic",
      "dataStorage.lifecycle.automation.legacyConflict",
      "dataStorage.lifecycle.automation.interval",
      "dataStorage.lifecycle.automation.intervalMinutes",
      "dataStorage.lifecycle.automation.runDue",
      "dataStorage.lifecycle.automation.runningCommand",
      "dataStorage.lifecycle.automation.invalidConfig",
      "dataStorage.lifecycle.automation.state",
      "dataStorage.lifecycle.automation.currentStage",
      "dataStorage.lifecycle.automation.lastResult",
      "dataStorage.lifecycle.automation.lastAttempt",
      "dataStorage.lifecycle.automation.nextScheduled",
      "dataStorage.lifecycle.automation.notScheduled",
      "dataStorage.lifecycle.automation.noResult",
      "dataStorage.lifecycle.automation.resultSummary",
      "dataStorage.lifecycle.automation.incidentCases_one",
      "dataStorage.lifecycle.automation.incidentCases_other",
      "dataStorage.lifecycle.automation.incidentScheduler",
      "dataStorage.lifecycle.automation.stateLabels.running",
      "dataStorage.lifecycle.automation.stateLabels.failed",
      "dataStorage.lifecycle.automation.stateLabels.succeeded",
      "dataStorage.lifecycle.automation.stateLabels.partial",
      "dataStorage.lifecycle.automation.stateLabels.unavailable",
      "dataStorage.lifecycle.automation.stateLabels.not_installed",
      "dataStorage.lifecycle.automation.stateLabels.skipped",
      "dataStorage.lifecycle.automation.stateLabels.absent",
      "dataStorage.lifecycle.automation.stateLabels.invalid",
      "dataStorage.lifecycle.automation.stages.preparing",
      "dataStorage.lifecycle.automation.stages.sec",
      "dataStorage.lifecycle.automation.stages.listing",
      "dataStorage.lifecycle.automation.stages.ibkr",
      "dataStorage.lifecycle.automation.stages.evaluate",
      "dataStorage.lifecycle.automation.stages.persist",
      "dataStorage.lifecycle.automation.stages.approve",
      "dataStorage.lifecycle.automation.stages.finalize",
    ] as const;
    const currentOwnerSettingsPaths = new Set([
      "workspace.routes.effortRequired",
      "workspace.routes.modelRetired",
      "models.route.effortRequired",
      "models.route.modelRetired",
      "models.catalog.selectEffort",
    ]);
    const retiredCommonModelPaths = [
      "groups.available", "groups.visibleDisabled", "groups.advanced", "groups.current",
      "compatibility.decoratedSuffix", "compatibility.settingsNotice",
    ];
    const retiredSettingsPaths = [
      "models.compatibility.unverified",
      "models.custom.label", "models.custom.placeholder", "models.custom.use",
      "models.custom.guidance", "models.custom.returnToList",
      "newsStorage.routing.directEnvOn",
      "newsStorage.routing.directEnvOff",
      "newsStorage.routing.localCompatibility",
      "newsStorage.routing.directExplicit",
      "newsStorage.routing.directDefault",
      "providers.discovery.useForSynthesis",
      "providers.discovery.useForTranslation",
      "providers.discovery.directIdAllowed",
      "dataStorage.update.title",
      "dataStorage.update.never",
      "dataStorage.update.succeeded",
      "dataStorage.update.failed",
      "dataStorage.update.generatedAt",
      "macroStorage.snapshot.autoEnabled",
      "macroStorage.snapshot.autoDisabled",
      "dataSources.extension.status.detailFailuresRecorded_one",
      "dataSources.extension.status.detailFailuresRecorded_other",
    ] as const;
    const expectedSubtreeCounts = {
      actions: 18,
      workspace: 31,
      registry: 30,
      errors: 13,
      models: 70,
      runtime: 21,
      providers: 134,
      dataSources: 157,
      dataStorage: 65,
      newsStorage: 27,
      macroStorage: 31,
      investor: 140,
    } as const;

    expect(new Set(postSliceSettingsPaths).size).toBe(postSliceSettingsPaths.length);
    expect(new Set(postSliceCommonModelPaths).size).toBe(postSliceCommonModelPaths.length);
    for (const locale of ["zh-Hant", "en"] as const) {
      const settings = resources[locale].settings as ResourceTree;
      const workspaceCount = flattenResource(
        (settings.investor as ResourceTree).workspace as ResourceTree,
      ).size;
      const flattenedSettings = flattenResource(settings);
      for (const path of postSliceSettingsPaths) {
        expect(flattenedSettings.has(path), `${locale}.settings.${path}`).toBe(true);
      }
      for (const path of retiredSettingsPaths) {
        expect(flattenedSettings.has(path), `${locale}.settings.${path}`).toBe(false);
      }
      const physicalPreSliceCount = flattenedSettings.size
        - workspaceCount
        + 5
        - postSliceSettingsPaths.length
        + retiredSettingsPaths.length;
      const commonModels = (resources[locale].common as ResourceTree).models as ResourceTree;
      expect(commonModels, `${locale}.common.models`).toBeDefined();
      if (!commonModels) continue;
      const flattenedCommonModels = flattenResource(commonModels);
      for (const path of postSliceCommonModelPaths) {
        expect(flattenedCommonModels.has(path), `${locale}.common.models.${path}`).toBe(true);
      }
      for (const path of retiredCommonModelPaths) expect(flattenedCommonModels.has(path)).toBe(false);
      const movedModelCount = flattenedCommonModels.size - postSliceCommonModelPaths.length + retiredCommonModelPaths.length;
      expect(physicalPreSliceCount).toBe(645);
      expect(movedModelCount).toBe(35);
      expect(physicalPreSliceCount + movedModelCount).toBe(680);
      expect(flattenResource(settings.locale as ResourceTree).size).toBe(3);
      expect(workspaceCount).toBe(95);
      for (const [subtree, count] of Object.entries(expectedSubtreeCounts)) {
        const currentAddedCount = postSliceSettingsPaths
          .filter((path) => (
            !currentOwnerSettingsPaths.has(path) && path.startsWith(`${subtree}.`)
          )).length;
        const currentRetiredCount = retiredSettingsPaths
          .filter((path) => path.startsWith(`${subtree}.`)).length;
        expect(
          flattenResource(settings[subtree] as ResourceTree).size
            - currentAddedCount
            + currentRetiredCount,
          `${locale}.${subtree}`,
        )
          .toBe(count);
      }
    }
  });
});
