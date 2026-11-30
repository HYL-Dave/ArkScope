"""Count-driven work for positively identified Alpha Picks discussions."""

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from src.sa.article_body_recovery import _safe_url
from src.sa.comment_scope import read_policy
from src.sa_article_reconciliation import parse_alpha_picks_article_id


KIND = "alpha_picks_list"
_EASTERN = ZoneInfo("America/New_York")


def supports_client(message):
    version = message.get("list_comment_refresh_version")
    return type(version) is int and version == 1


def matches_source(article_id, url):
    safe = _safe_url(url, article_id)
    return safe is not None and parse_alpha_picks_article_id(safe) == article_id


def window(article_id, article, now=None, *, settings):
    if not matches_source(article_id, article.get("url")):
        return None
    try:
        published = date.fromisoformat(article["published_date"])
    except (KeyError, TypeError, ValueError):
        return None
    today = (now or datetime.now(timezone.utc)).astimezone(_EASTERN).date()
    limit = settings.comment_max_article_age_days if settings is not None and settings.comment_scope == "alpha_picks_only" else 30
    age = (today - published).days
    if age < 0 or (limit and age > limit):
        return None
    # An unlimited article age still gives the browser a finite, renewable authorization.
    last_day = published + timedelta(days=limit) if limit else today
    end = datetime.combine(last_day + timedelta(days=1), time(), _EASTERN)
    return end.astimezone(timezone.utc).isoformat()


def observed_count(row):
    count = row.get("comments_count")
    return count if row.get("comments_count_observed_at") and type(count) is int and count >= 0 else None


def scope_proof(article_id, row, *, settings):
    until = window(article_id, row, settings=settings)
    return {"comment_acquisition_kind": KIND, "article_id": article_id, "source_url": row["url"],
            "comment_admission_until": until, "provider_count": observed_count(row)} if until else None


def recent_target(row):
    observed = observed_count(row)
    if observed is None:
        return None
    policy = read_policy(row.get("comment_scan_policy"))
    previous = policy["provider_count"] if policy else None
    if previous is None:
        previous = row.get("provider_comments_count_at_last_scan")
    if previous == observed or (previous is None and observed == 0):
        return None
    return observed


def deep_due(row, attempted_revision):
    """At most one automatic history attempt per unfinished observed target."""
    count = observed_count(row)
    revision = row.get("comment_repair_target_revision")
    if (count is None or count != row.get("comment_repair_target_count")
            or not row.get("comment_backfill_pending")
            or type(revision) is not int or revision <= 0 or attempted_revision == revision):
        return False
    policy = read_policy(row.get("comment_scan_policy"))
    return bool(policy and policy["scope"] == "recent" and not policy["traversal_terminal"]
                and policy["provider_count"] == count)
