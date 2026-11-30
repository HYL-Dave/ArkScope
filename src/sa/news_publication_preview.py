"""Read-only historical SA publication proposals. There is deliberately no apply path."""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from zoneinfo import ZoneInfo

from src.sa.news_publication import PUBLIC_FIELDS, normalize

_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_WEEKDAYS = "mon tue wed thu fri sat sun".split()
_DATE = re.compile(r"^(?:(Sun|Mon|Tue|Wed|Thu|Fri|Sat),?\s+)?"
                   r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\.?\s+(\d{1,2})"
                   r"(?:,\s*(\d{4}))?(?:,?\s+(\d{1,2}):(\d{2})\s*(AM|PM))?$", re.I)
_RELATIVE = re.compile(r"^(Today|Yesterday),?\s+(\d{1,2}):(\d{2})\s*(AM|PM)$", re.I)


def _instant(value):
    result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("observation_unproven")
    return result


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=True).encode()).hexdigest()


def preview_row(row, *, confirmed_timezone=None):
    """An externally confirmed historical zone is optional, never inferred from this host."""
    row = dict(row)
    try:
        raw = json.loads(row.get("raw_data") or "{}")
    except (ValueError, TypeError):
        raw = {}
    if not isinstance(raw, dict):
        raw = {}
    lines = [line.strip() for line in str(raw.get("card_text") or "").splitlines()
             if line.strip() != row.get("title") and (_DATE.fullmatch(line.strip()) or _RELATIVE.fullmatch(line.strip()))]
    lines = list(dict.fromkeys(lines))
    false_now = str(row.get("published_text") or "").strip().lower().rstrip("!") == "now" and bool(lines)
    if row.get("published_source") == "detail_time" or (row.get("published_at") and not false_now):
        return None
    before = {key: row.get(key) for key in (*PUBLIC_FIELDS, "published_text", "fetched_at", "updated_at", "detail_fetched_at")}
    before.update(raw_data_sha256=_digest(row.get("raw_data")), body_sha256=_digest(row.get("body_markdown")))
    proposed = dict.fromkeys(PUBLIC_FIELDS)
    proposed.update(published_precision="unknown", published_source="unknown")
    result = {"news_id":row["news_id"], "before":before, "before_sha256":_digest(before), "proposed":proposed,
              "date_lines":lines, "reason":"date_line_ambiguous", "needs_body":not bool(str(row.get("body_markdown") or "").strip()),
              "write_authorized":False}
    if len(lines) != 1:
        return result
    zone = raw.get("publication_timezone") or confirmed_timezone
    result["timezone_evidence"] = "raw_observation" if raw.get("publication_timezone") else "operator_confirmed" if confirmed_timezone else "none"
    if not zone:
        result["reason"] = "timezone_unproven"
        return result
    try:
        tz = ZoneInfo(zone)
        if raw.get("publication_observed_at"):
            observed = _instant(raw["publication_observed_at"])
        else:
            captured = _instant(row.get("fetched_at"))
            updated = _instant(row.get("updated_at"))
            if captured.astimezone(tz).date() != updated.astimezone(tz).date():
                result["reason"] = "observation_unproven"
                return result
            observed = captured
        local = observed.astimezone(tz)
        relative = _RELATIVE.fullmatch(lines[0])
        absolute = _DATE.fullmatch(lines[0])
        if relative:
            day = local.date() - timedelta(days=int(relative[1].lower() == "yesterday"))
            hour, minute, ampm = relative.group(2, 3, 4)
        else:
            month, day = _MONTHS.index(absolute[2].lower()) + 1, int(absolute[3])
            year = int(absolute[4]) if absolute[4] else local.year - int((month, day) > (local.month, local.day))
            day = date(year, month, day)
            if absolute[1] and absolute[1].lower() != _WEEKDAYS[day.weekday()]:
                raise ValueError("weekday_mismatch")
            hour, minute, ampm = absolute.group(5, 6, 7)
        if day > local.date():
            raise ValueError("future_date")
        evidence = {**proposed, "published_timezone":zone, "published_observed_at":observed.isoformat()}
        if hour is None:
            evidence.update(published_date=day.isoformat(), published_precision="date", published_source="card_date")
        else:
            hour, minute = int(hour), int(minute)
            if not 1 <= hour <= 12 or not 0 <= minute <= 59:
                raise ValueError("clock_invalid")
            hour = hour % 12 + (12 if ampm.lower() == "pm" else 0)
            instant = datetime(day.year, day.month, day.day, hour, minute, tzinfo=tz)
            roundtrip = instant.astimezone(timezone.utc).astimezone(tz)
            if roundtrip.replace(tzinfo=None) != instant.replace(tzinfo=None) or instant.utcoffset() != instant.replace(fold=1).utcoffset():
                raise ValueError("clock_ambiguous")
            evidence.update(published_at=instant.isoformat(), published_precision="timestamp", published_source="card_time")
        normalized = normalize(evidence)
        result.update(proposed={key:normalized[key] for key in PUBLIC_FIELDS}, reason="reviewable")
    except (ValueError, TypeError, KeyError):
        result["reason"] = "publication_unproven"
    return result


def preview_database(path, *, confirmed_timezone=None):
    candidates = []
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        for row in conn.execute("SELECT * FROM sa_market_news ORDER BY news_id"):
            candidate = preview_row(row, confirmed_timezone=confirmed_timezone)
            if candidate:
                candidates.append(candidate)
    return {"observed_at":datetime.now(timezone.utc).isoformat(), "schema_version":version,
            "write_authorized":False, "counts":dict(Counter(item["reason"] for item in candidates)),
            "missing_body_count":sum(item["needs_body"] for item in candidates), "candidates":candidates}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--confirmed-legacy-timezone", help="Only for a historically proven browser zone; not the current machine zone")
    args = parser.parse_args()
    print(json.dumps(preview_database(args.db, confirmed_timezone=args.confirmed_legacy_timezone), ensure_ascii=True, indent=2))


if __name__ == "__main__":
    main()
