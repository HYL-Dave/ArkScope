"""SA publication evidence: exact instants, local calendar days, and unknowns."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
import re
from typing import Mapping
from zoneinfo import ZoneInfo

FIELDS = ("published_at", "published_date", "published_precision", "published_source",
          "published_timezone", "published_observed_at", "published_window_start", "published_window_end")
PUBLIC_FIELDS = FIELDS[:6]


def _instant(value):
    if not isinstance(value, str) or "T" not in value:
        raise ValueError("invalid_news_publication")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("invalid_news_publication")
    return parsed.astimezone(timezone.utc)


def _canonical(value):
    return value.astimezone(timezone.utc).isoformat(timespec="seconds")


def normalize(value: Mapping, *, detail: bool = False) -> dict:
    """Validate new evidence. Absent precision denotes an unchanged legacy writer."""
    from src.sa_capture_store import canon_ts

    result = dict.fromkeys(FIELDS)
    if "published_precision" not in value:
        if detail:
            raise ValueError("invalid_news_publication")
        result["published_at"] = canon_ts(value.get("published_at"))
        return result
    precision, source = value.get("published_precision"), value.get("published_source")
    allowed = {("unknown", "unknown"), ("date", "card_date"), ("timestamp", "card_time")}
    if detail:
        allowed = {("timestamp", "detail_time")}
    if (precision, source) not in allowed:
        raise ValueError("invalid_news_publication")
    observed = _instant(value.get("published_observed_at"))
    zone = value.get("published_timezone")
    if not isinstance(zone, str) or not zone or len(zone) > 100:
        raise ValueError("invalid_news_publication")
    try:
        tz = ZoneInfo(zone)
    except (KeyError, ValueError) as exc:
        raise ValueError("invalid_news_publication") from exc
    result.update(published_precision=precision, published_source=source,
                  published_timezone=zone, published_observed_at=_canonical(observed))
    if precision == "timestamp":
        if value.get("published_date") is not None:
            raise ValueError("invalid_news_publication")
        instant = _instant(value.get("published_at"))
        if instant > observed:
            raise ValueError("invalid_news_publication")
        result["published_at"] = _canonical(instant)
        result["published_window_start"] = result["published_window_end"] = result["published_at"]
    elif precision == "date":
        day = value.get("published_date")
        if value.get("published_at") is not None or not isinstance(day, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day):
            raise ValueError("invalid_news_publication")
        parsed = date.fromisoformat(day)
        if parsed > observed.astimezone(tz).date():
            raise ValueError("invalid_news_publication")
        start = datetime.combine(parsed, time.min, tz)
        end = datetime.combine(parsed + timedelta(days=1), time.min, tz)
        if start.astimezone(timezone.utc).astimezone(tz).date() != parsed:
            raise ValueError("invalid_news_publication")
        result.update(published_date=day, published_window_start=_canonical(start),
                      published_window_end=_canonical(end))
    elif value.get("published_at") is not None or value.get("published_date") is not None:
        raise ValueError("invalid_news_publication")
    return result


def merge(stored: Mapping | None, incoming: dict) -> dict:
    """A detail instant cannot be replaced by a list or legacy observation."""
    if stored is None:
        return incoming
    old = {key: stored[key] for key in FIELDS}
    if old["published_precision"] is not None and incoming["published_precision"] is None:
        return old
    if old["published_source"] == "detail_time" and incoming["published_source"] != "detail_time":
        return old
    if incoming["published_precision"] == "unknown" or (
        incoming["published_precision"] is None and incoming["published_at"] is None
    ):
        return old if old["published_at"] or old["published_date"] else incoming
    if old["published_precision"] == "timestamp" and incoming["published_precision"] == "date":
        return old
    if old["published_observed_at"] and incoming["published_observed_at"] and (
        incoming["published_observed_at"] < old["published_observed_at"]
        and incoming["published_source"] != "detail_time"
    ):
        return old
    return incoming


class PublicationSQL:
    """Read-only compatible expressions; calendar bounds are never publication times."""

    def __init__(self, conn, alias=""):
        if alias and not re.fullmatch(r"[a-z_]+", alias):
            raise ValueError("invalid_news_alias")
        prefix = alias + "." if alias else ""
        columns = {row[1] for row in conn.execute("PRAGMA table_info(sa_market_news)")}
        self.fields = {key: prefix + key if key in columns else "NULL" for key in FIELDS}
        self.fields["published_precision"] = (
            f"COALESCE({self.fields['published_precision']}, CASE WHEN {prefix}published_at IS NULL THEN 'unknown' ELSE 'timestamp' END)"
        )
        self.fields["published_source"] = f"COALESCE({self.fields['published_source']}, 'legacy')"
        captured = prefix + "fetched_at" if "fetched_at" in columns else "NULL"
        self.sort = f"COALESCE({self.fields['published_window_start']}, {prefix}published_at, {captured})"

    @property
    def projection(self):
        return ", ".join(f"{self.fields[key]} AS {key}" for key in PUBLIC_FIELDS)

    def overlaps(self, start=None, end=None):
        conditions, params = [], []
        if start is not None:
            conditions.append(f"(CASE WHEN {self.fields['published_precision']}='date' "
                              f"THEN {self.fields['published_window_end']}>? "
                              f"ELSE {self.fields['published_at']}>=? END)")
            params.extend((start, start))
        if end is not None:
            conditions.append(f"COALESCE({self.fields['published_window_start']}, {self.fields['published_at']})<=?")
            params.append(end)
        return " AND ".join(conditions) or "1", params


def project(row):
    return {key: row[key] for key in PUBLIC_FIELDS}
