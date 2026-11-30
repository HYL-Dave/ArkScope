// Frozen from 091502ba:extensions/sa_alpha_picks/comment_capture.js.
// Run in the same DOM realm as the new policy: unzoned dates use that realm's TZ.
(function (root) {
  "use strict";

  function commentPolicy(comments, scope, nowMs) {
    scope = scope === 'history' ? 'history' : 'recent';
    var cutoff = nowMs - 30 * 86400000;
    var byId = new Map(), selected = new Set(), kinds = new Map();
    var counts = {recent_count:0,older_count:0,unknown_date_count:0,context_count:0};
    comments.forEach(function (row) {
      byId.set(row.comment_id, row);
      // Unzoned dates are SA's displayed browser-local time, not verified UTC.
      var date = typeof row.comment_date === 'string' ? Date.parse(row.comment_date) : NaN;
      var kind = !Number.isFinite(date) || date > nowMs ? 'unknown' : date >= cutoff ? 'recent' : 'older';
      kinds.set(row.comment_id, kind);
      counts[kind === 'unknown' ? 'unknown_date_count' : kind + '_count']++;
      if (scope === 'history' || kind !== 'older') selected.add(row.comment_id);
    });
    // Resolve context before filtering; parent age never determines reply age.
    Array.from(selected).forEach(function (id) {
      var seen = new Set();
      for (var row = byId.get(id); row && row.parent_comment_id && !seen.has(row.parent_comment_id);) {
        seen.add(row.parent_comment_id);
        row = byId.get(row.parent_comment_id);
        if (row) selected.add(row.comment_id);
      }
    });
    var priorities = {};
    comments.forEach(function (row) {
      if (kinds.get(row.comment_id) === 'older' && selected.has(row.comment_id) && scope !== 'history') counts.context_count++;
      priorities[row.dom_index] = selected.has(row.comment_id) ? 0 : 2;
    });
    // Priority is not retention: already materialized older rows cost no extra
    // provider request and remain available as context. Nothing is deleted.
    return {comments:comments,
      priorities:priorities, summary:Object.assign({scope:scope,window_days:scope === 'recent' ? 30 : null,
        reference_at:new Date(nowMs).toISOString(),cutoff_at:scope === 'recent' ? new Date(cutoff).toISOString() : null,
        date_basis:'displayed_date_browser_local_if_unzoned',coverage:'unverified',
        deferred_historical_controls:0},counts)};
  }

  root.SACommentLegacyPolicy = commentPolicy;
}(globalThis));
