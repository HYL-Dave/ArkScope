"""Revision-scoped retry state, committed with the source-store repair receipt."""

from datetime import datetime, timedelta

from src.sa.article_acquisition_settings import ArticleAcquisitionSettings


POLICY_KEYS = ("comment_repair_backoff_after", "comment_repair_backoff_seconds",
               "comment_repair_backoff_max_seconds")


def next_backoff(previous, evidence, policy):
    revision = evidence["target_revision"]
    old = previous if previous and previous.get("target_revision") == revision else None
    progress = evidence.get("progress")
    # Old receipts lack frontier evidence. Do not infer a no-yield attempt.
    if progress is None:
        return {**old, "consecutive_no_yield": 0, "cooldown_until": None} if old else None
    count, position = evidence["loaded_comments"], progress["max_scroll_y"]
    improved = (old is None or evidence["net_new_comments"] > 0
                or count > old["best_loaded_comments"] or position > old["best_scroll_y"])
    no_yield = not improved and not evidence["traversal_terminal"] and evidence["stop_reason"] in {"timeout", "no_progress"}
    streak = min(old["consecutive_no_yield"] + 1, 9007199254740991) if no_yield else 0
    settings = ArticleAcquisitionSettings(**policy)
    until = None
    if streak >= settings.comment_repair_backoff_after:
        delay = settings.comment_repair_backoff_seconds
        # Saturate without computing an unbounded exponent from persisted state.
        for _ in range(min(streak - settings.comment_repair_backoff_after, 13)):
            delay = min(delay * 3, settings.comment_repair_backoff_max_seconds)
        finished = datetime.fromisoformat(evidence["finished_at"].replace("Z", "+00:00"))
        until = (finished + timedelta(seconds=delay)).isoformat()
    return {"target_revision": revision, "best_loaded_comments": max(count, old["best_loaded_comments"] if old else 0),
            "best_scroll_y": max(position, old["best_scroll_y"] if old else 0),
            "consecutive_no_yield": streak, "cooldown_until": until}
