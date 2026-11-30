(function (root) {
  "use strict";

  function objectValue(value) {
    return value && typeof value === "object" && !Array.isArray(value) ? value : {};
  }

  function integer(value) {
    return Number.isInteger(value) && value >= 0 ? value : "unavailable";
  }

  function seconds(value) {
    return Number.isInteger(value) && value >= 0
      ? Math.round(value / 1000)
      : "unavailable";
  }

  function configuredBatch(value, suffix) {
    if (!Number.isInteger(value) || value <= 0) {
      return "configured limit unavailable";
    }
    return value + " configured pending comment rows" + (suffix || "");
  }

  function buildCatalog(response) {
    var limits = objectValue(response && response.limits);
    var alpha = objectValue(limits.alpha_picks);
    var quick = objectValue(alpha.quick);
    var full = objectValue(alpha.full);
    var backfill = objectValue(alpha.backfill);
    var market = objectValue(limits.market_news);
    var marketQuick = objectValue(market.quick);
    var catchup = objectValue(market.catchup);
    var quickCommentBudget = quick.comment_scroll_ms === 0
      ? "no extra time or round limit (Settings)"
      : integer(quick.comment_scroll_rounds) + " comment-scroll rounds within " + seconds(quick.comment_scroll_ms) + " seconds (Settings)";

    return [
      {
        id: "quick",
        group: "alpha-picks",
        label: "Quick Update",
        description: "Refresh picks and recent articles; prioritize comments from the last 30 days.",
        scope: "Up to " + integer(quick.article_list_rounds) +
          " article-list rounds; missing-body, changed-count work and up to " +
          integer(quick.detail_enrichment_limit) +
          " reconciliation enrichments share the shared quick navigation budget; routine comment scans use " +
          quickCommentBudget + "; eligible first captures use up to " +
          integer(backfill.comment_scroll_rounds) + " comment-scroll rounds within " +
          seconds(backfill.comment_scroll_ms) + " seconds; historical repair uses Deep Repair Scan; unfinished recent scans retry after the Settings delay.",
        whenToUse: "Routine updates, including Current discussions with separate repair pending.",
        nonGuarantee: "Does not prove older article or comment history is complete.",
      },
      {
        id: "full",
        group: "alpha-picks",
        label: "Full Article Scan",
        description: "Scan the reachable article list; prioritize the last 30 days of comments and their context.",
        scope: "Up to " + integer(full.article_list_rounds) +
          " article-list rounds; all normal detail work returned by that scan, with no " +
          "separate global Alpha detail cap; " + integer(full.detail_enrichment_limit) +
          " additional reconciliation enrichments; routine comment scans are capped at " +
          integer(full.comment_scroll_rounds) + " comment-scroll rounds within " +
          seconds(full.comment_scroll_ms) + " seconds; plus " +
          configuredBatch(full.configured_comment_recovery_batch) +
          "; eligible first or pending captures use up to " +
          integer(backfill.comment_scroll_rounds) + " comment-scroll rounds within " +
          seconds(backfill.comment_scroll_ms) + " seconds.",
        whenToUse: "Periodic review or a pending continuity warning that is not parked.",
        nonGuarantee: "Bounded scanning may leave older provider history unreachable.",
      },
      {
        id: "backfill",
        group: "alpha-picks",
        label: "Deep Repair Scan",
        description: "Include historical comment expansion and repair within the deep scan budget.",
        scope: "Up to " + integer(backfill.article_list_rounds) +
          " article-list rounds; all normal detail work returned by that scan, with no " +
          "separate global Alpha detail cap; " + integer(backfill.detail_enrichment_limit) +
          " additional reconciliation enrichments; each comment scan is capped at " +
          integer(backfill.comment_scroll_rounds) + " comment-scroll rounds within " +
          seconds(backfill.comment_scroll_ms) + " seconds with " +
          integer(backfill.comment_stable_rounds) + " stable-bottom rounds; plus " + configuredBatch(
            backfill.configured_comment_recovery_batch,
            ", including parked rows"
          ) + ".",
        whenToUse: "Manual repair after Full scans cannot reconnect a comment baseline.",
        nonGuarantee: "It records unreachable history honestly; it cannot recreate content removed by the source.",
      },
      {
        id: "market-news",
        group: "market-news",
        label: "Sync Latest News",
        description: "Collect the newest Market News metadata and a bounded set of detail pages.",
        scope: "Up to " + integer(marketQuick.list_rounds) +
          " list rounds and " + integer(marketQuick.detail_attempts) +
          " Market News detail attempts.",
        whenToUse: "Routine Market News updates.",
        nonGuarantee: "Does not recover a missed interval or details outside the current queue.",
      },
      {
        id: "market-news-catchup",
        group: "market-news",
        label: "Catch Up News (24h)",
        description: "Retry recent Market News metadata and details within the routine 24-hour horizon.",
        scope: "Last " + integer(catchup.window_hours) + " hours; up to " +
          integer(catchup.list_rounds) + " list rounds and " +
          integer(catchup.total_detail_attempts) + " total detail attempts (" +
          integer(catchup.current_detail_attempts) + " current + " +
          integer(catchup.backlog_detail_attempts) + " backlog).",
        whenToUse: "A short interruption that remains inside the recent-news window.",
        nonGuarantee: "Does not recover details or missing metadata older than 24 hours.",
      },
    ];
  }

  var outcomeLabels = Object.freeze({
    complete: "Complete",
    degraded: "Needs attention",
    failed: "Failed",
    skipped: "Skipped",
    deferred: "Waiting",
  });
  var reasonLabels = Object.freeze({
    telemetry_unavailable: "Audit recording is unavailable",
    detail_timeout: "One or more detail pages timed out",
    access_restricted: "Source access is restricted",
    login_required: "Seeking Alpha sign-in is required",
    human_verification_required: "Seeking Alpha requires verification",
    rate_limited: "Seeking Alpha cooldown is active",
    capacity_exhausted: "Navigation allowance is exhausted",
    waiting_for_priority_work: "Waiting for routine updates",
    collector_unavailable: "The selected collector is unavailable",
    collector_other_installation: "Another installation is selected",
    site_paused: "Acquisition is paused",
    parser_empty: "A detail page could not be parsed",
    detail_save_failed: "A detail page could not be saved",
    extension_dependency_missing: "An extension runtime file is missing",
    interrupted: "The operation was interrupted and can be retried",
    unknown_failure: "The operation needs attention",
    company_layout_unrecognized: "The financial table structure needs review",
    company_capture_rejected: "The financial capture was not accepted",
  });
  var auditLabels = Object.freeze({
    persisted: "Audit recorded",
    pending: "Audit pending",
    unavailable: "Audit unavailable",
  });
  var commentStopLabels = Object.freeze({
    timeout: "time budget reached",
    max_scrolls: "scroll budget reached",
    stable_bottom: "backfill still pending after stable bottom",
    controls_unresolved: "unresolved controls",
    unknown: "stop reason unavailable",
  });

  root.SAExtensionPopupActions = Object.freeze({
    buildCatalog: buildCatalog,
    outcomeLabel: function (value) {
      return outcomeLabels[value] || "Unknown state";
    },
    reasonLabel: function (value) {
      return reasonLabels[value] || "Additional details are available in ArkScope";
    },
    commentStopLabel: function (value) {
      return commentStopLabels[value] || commentStopLabels.unknown;
    },
    auditLabel: function (value) {
      return auditLabels[value] || "Audit state unavailable";
    },
  });
})(typeof globalThis !== "undefined" ? globalThis : this);
