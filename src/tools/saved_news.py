"""Stable references to an exact local feed row and its retained text."""

from hashlib import sha256
import json
import re

from src.tools.retained_read_results import page_integer


def capture_key(row_id, source, ticker, published_at, title):
    identity = json.dumps([source, ticker, published_at, title], ensure_ascii=False, separators=(",", ":"))
    return f"{row_id}-{sha256(identity.encode()).hexdigest()[:32]}"


def row_number(key):
    if not isinstance(key, str) or not re.fullmatch(r"[1-9][0-9]{0,18}-[a-f0-9]{32}", key):
        return None
    value = int(key.split("-", 1)[0])
    return value if value < 2**63 else None


def retained_text(row):
    return "\n\n".join(part for part in (row.get("summary"), row.get("body_markdown")) if part and part.strip())


def text_digest(row):
    return sha256(retained_text(row).encode()).hexdigest()


def research_page(row, ticker, offset=0, snapshot_id=None):
    if "error_code" in row:
        return row
    if (row["ticker"] or "").strip().upper() != ticker.strip().upper():
        return {"error_code": "news_capture_not_found"}
    text = retained_text(row)
    edition = row["text_sha256"]
    if not page_integer(offset) or (offset and not snapshot_id):
        return {"error_code": "news_capture_page_invalid"}
    if snapshot_id and snapshot_id != edition:
        return {"error_code": "news_capture_changed"}
    if offset > len(text):
        return {"error_code": "news_capture_page_invalid"}
    end = min(offset + 2000, len(text))
    return {k: row[k] for k in ("capture_id", "ticker", "source", "title", "published_at", "url")} | {
        "has_body": bool(row.get("body_markdown")), "has_summary": bool(row.get("summary")),
        "text": text[offset:end], "snapshot_id": edition, "next_offset": end if end < len(text) else None,
    }
