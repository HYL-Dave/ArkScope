# Alpha Picks discussion capture trial

Decision (2026-11-28): keep gathering recent discussions, including replies. Member
mentions can surface research ideas not found in news or article text. Repeated
whole-thread scans of old, unchanged discussions cost time without necessarily
collecting anything new. A stock association is not proof that a thread is useful.

Trial settings: comment article age limit 30 days; automatic repair interval
28,800 seconds across all articles; budget 600 seconds per full-thread attempt.
The interval controls how often a job starts, not how long it can run. This change does not save
settings, clear pending flags, remove comments, or migrate the database.

* A matching Alpha Picks article URL and stored article ID identify the source.
  Analysis, exits, recaps and webinars qualify without a ticker or current holding.
  The optional **All Alpha Picks articles (including those without a ticker)**
  setting excludes other article discussions, even for a current holding.
  It does not change article text, market news, previously stored comments or the
  selected setting in existing profiles. Current/tracked modes keep their old rules.
* Use the newest trustworthy list count. A first positive count, or a change up
  or down since the last handled count, calls for a quick recent scan. Unknown is
  not zero; an unobserved decrease cannot be inferred. A queue item skipped for
  lack of navigation time remains due. Repeated changes coalesce to the latest
  count; no request is made just to recheck unchanged comment text.
  When the same article lacks an in-scope body or enrichment, get that detail
  first without scanning comments on the visit. A comment-only list job cannot
  take its slot. After detail capture the latest unhandled count is still due.
* A partial recent scan may queue one automatic full-thread attempt for that
  target. The interval is shared, not per article. A timeout is not completion
  and does not buy another automatic attempt for the same target. An explicit
  manual repair is separate. A crash before a recent receipt is stored does not
  count as a confirmed scan.
* The publication day is day 0 in New York. Day 30 is included; from day 31,
  the 30-day trial setting excludes even waiting work. A smaller configured age
  limit takes effect sooner. In current/tracked modes, with 0 (no global age
  limit) or a value above 30, day 31 and later revert to the pre-existing
  eligibility rules: eligible threads can again receive repeated deep repairs.
  In Alpha Picks-only mode the count-driven rule follows the selected age:
  60 includes day 60; 0 has no article-age ceiling. A valid publication date is
  still required. Changing the scope or age never deletes stored work or comments.
* Only changes seen on ordinary list visits can trigger capture. Equal totals
  can conceal edits or a deletion offset by a new comment. An active thread
  inside the window can continue to change; a small or empty backlog is not a
  promise of zero resource use or of complete coverage.

Assess on days 3 and 14 after deployment using automatic starts, minutes,
newly stored comments, and timeouts. Compare against the pre-trial period.

## Rollout after review and authorization

1. Wait for acquisition and repair to become idle. Disable the capturing
   extension before changing the live checkout; do not discard pending work.
2. Only then install the approved commit. The native host runs directly from
   the checkout: the next invocation is new even if the browser is still old.
3. Rebuild the Firefox package from that same commit with
   `python3 extensions/sa_alpha_picks/build_firefox.py --source extensions/sa_alpha_picks --output extensions/sa_alpha_picks/build/firefox`.
   Enable and reload the rebuilt extension (use its generated `manifest.json`
   if Firefox requests a path). Compare the loaded background and protocol file
   hashes to the **generated** package, not the source; see the Firefox
   verification in [the deployment guide](SA_PORTFOLIO_COMMENT_DEPLOYMENT.md).
4. Resume normal scheduling without opening the popup or starting manual recovery.
   In the native host log, verify consecutive minute-level scheduler requests when that
   heartbeat is enabled. At each enabled source's next due run, check for a successful
   list save or a confirmed successful empty check. A ping or a save from the other
   source is not confirmation; mark the unobserved source unverified.
   An extension
   that predates list-driven capture cannot acquire list-specific comment authority, acknowledge a
   recent scan, or claim or settle a list-specific deep repair. Its skipped
   comment work remains outstanding; unrelated captures and valid body-only
   saves are not rejected just for coming from an older extension.
5. The previous list-capable extension already speaks the list protocol.
   Reload the matching package before saving the new Alpha Picks-only scope,
   so the browser recognizes a job skipped because its source is now excluded.
   To see and select the option, use the matching App build. Saving is optional.
