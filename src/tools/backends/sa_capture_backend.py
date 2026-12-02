"""Current local Seeking Alpha capture and market data capabilities.

Every SA read and write uses ``sa_capture.db``. Empty local results remain
honest empty results; there is no alternate storage authority.
"""

from __future__ import annotations

import json
import hashlib
import logging
import re
import sqlite3
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import unquote, urlsplit

from ... import sa_capture_store as store
from ... import sa_article_reconciliation_store as reconciliation_store
from ...sqlite_id_sets import text_ids_query
from ...sa.comment_scope import validate_policy
from ...sa.article_body_quality import assess_body, usable_body
from ...sa.article_body_capture import encode_capture, reference_coverage
from ...sa import news_publication
from ...sa.article_associations import (
    ASSOCIATIONS_CTE, ARTICLE_TICKER_FILTER, attach_associations, pick_articles,
)
from ..retained_read_results import RetainedReadFailure
from .local_market_backend import LocalMarketBackend
from .sqlite_backend import SqliteBackend

logger = logging.getLogger(__name__)

# same semantics as Python re.search without DOTALL; '^' anchors string start).
_DIRTY_BODY_PATTERN = r"^# .+\n\n# "

_EPOCH_TS = "1970-01-01T00:00:00+00:00"  # COALESCE floor, canonical format

_COMMENT_SCAN_MODES = frozenset({"quick", "full", "backfill"})
_COMMENT_TERMINAL_STOP_REASON = "stable_bottom"
_COMMENT_TERMINAL_BOTTOM_ROUNDS = 5
_COMMENT_FULL_MISS_LIMIT = 2
_COMMENT_TERMINAL_REASON = "provider_bottom_unbridged"


def _market_news_recovery_pathname(value: Any) -> str:
    """Reduce a stored SA URL to the only pathname admitted to repair manifests."""

    parsed = urlsplit(str(value or ""))
    path = parsed.path
    decoded = unquote(path).replace("\\", "/")
    if (
        parsed.scheme != "https"
        or parsed.netloc != "seekingalpha.com"
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or not path.startswith("/news/")
        or "//" in path
        or any(part in {".", ".."} for part in decoded.split("/"))
    ):
        raise ValueError("invalid_market_news_recovery_path")
    return path


def _regexp(pattern: str, value: Optional[str]) -> int:
    """SQLite REGEXP user function: ``X REGEXP Y`` calls ``regexp(Y, X)``."""
    if value is None:
        return 0
    return 1 if re.search(pattern, value) else 0


def _fts_match(q: str) -> str:
    """plainto_tsquery parity: tokenized-AND, operator-neutralizing phrase quotes
    (the shipped 3b precedent in SqliteBackend)."""
    return SqliteBackend._fts_match(q)


def _loads(value: Any) -> Any:
    """Decode stored JSON text while preserving already-decoded values."""
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (TypeError, ValueError):
            return value
    return value


def _list_badge_update(conn, article):
    """Merge only list evidence; an older card must not undo a newer observation."""
    raw = article.get("raw_data")
    badges = raw.get("list_ticker_badges") if isinstance(raw, dict) else None
    if not isinstance(badges, list) or not badges:
        return article, False, False
    observed = store.canon_ts(article.get("list_ticker_observed_at"))
    previous = conn.execute("SELECT raw_data, list_ticker_observed_at FROM sa_articles WHERE article_id = ?",
                            (article["article_id"],)).fetchone()
    if previous and previous[1] and (not observed or observed < previous[1]):
        return dict(article, raw_data=None, ticker=None, list_ticker=None, list_ticker_observed_at=None), False, False
    stored = _loads(previous[0]) if previous else None
    replace_raw = stored is None or isinstance(stored, dict)
    if previous and replace_raw:
        article = dict(article, raw_data={**(stored or {}), "list_ticker_badges": badges})
    clear_primary = bool(observed and article.get("list_ticker_status") == "ambiguous" and article.get("list_ticker") is None)
    return article, replace_raw, clear_primary


def _parse_date(value: Any) -> Optional[date]:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _provider_comment_count(value: Any) -> Optional[int]:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value >= 0 else None
    if isinstance(value, str) and value.strip().isdigit():
        return int(value.strip())
    return None


def _comment_scan_usable(
    prepared_count: int, provider_count: Optional[int]
) -> bool:
    return prepared_count > 0 or provider_count == 0


def _comment_scan_mode(value: Any) -> str:
    return value if value in _COMMENT_SCAN_MODES else "quick"


def _stable_bottom_rounds(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        return 0
    return max(value, 0)


_COMMENT_SPACE_RE = re.compile(r"\s+")


def _normalize_comment_identity_value(value: Any) -> str:
    return _COMMENT_SPACE_RE.sub(" ", str(value or "")).strip()


def _normalize_comment_identity_key(commenter: Any, comment_text: Any) -> tuple[str, str]:
    return (
        _normalize_comment_identity_value(commenter).lower(),
        _normalize_comment_identity_value(comment_text).lower(),
    )


def _canonicalize_comment_date(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            return None
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return text
    else:
        return str(value)

    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc).isoformat()
    return dt.astimezone(timezone.utc).isoformat()


def _merge_comment_record(target: Dict[str, Any], incoming: Dict[str, Any]) -> Dict[str, Any]:
    from src.sa.comment_time import capture_comment_time, merge_comment_times

    target["_event_time"] = merge_comment_times(capture_comment_time(target), capture_comment_time(incoming))
    if not target.get("commenter") and incoming.get("commenter"):
        target["commenter"] = incoming.get("commenter")
    if len(_normalize_comment_identity_value(incoming.get("comment_text"))) > len(
        _normalize_comment_identity_value(target.get("comment_text"))
    ):
        target["comment_text"] = incoming.get("comment_text")
    target["upvotes"] = max(
        int(target.get("upvotes") or 0),
        int(incoming.get("upvotes") or 0),
    )
    if not target.get("comment_date") and incoming.get("comment_date"):
        target["comment_date"] = incoming.get("comment_date")
    if not target.get("parent_comment_id") and incoming.get("parent_comment_id"):
        target["parent_comment_id"] = incoming.get("parent_comment_id")
    return target


def _comment_duplicate_sort_key(row: Dict[str, Any]) -> tuple[Any, ...]:
    return (
        0 if row.get("comment_date") is not None else 1,
        0 if row.get("parent_comment_id") else 1,
        row.get("comment_date") or datetime.max.replace(tzinfo=timezone.utc),
        row.get("id") or 0,
        row.get("comment_id") or "",
    )



def _plan_comment_duplicate_cleanup(rows: List[Dict[str, Any]]) -> Dict[str, List[Any]]:
    if len(rows) <= 1:
        return {"delete_ids": [], "parent_rewrites": []}

    normalized_rows: List[Dict[str, Any]] = []
    for row in rows:
        row_copy = dict(row)
        row_copy["comment_date"] = _canonicalize_comment_date(row_copy.get("comment_date"))
        if row_copy.get("comment_date"):
            row_copy["comment_date"] = datetime.fromisoformat(
                row_copy["comment_date"].replace("Z", "+00:00")
            )
        normalized_rows.append(row_copy)

    delete_ids: List[Any] = []
    parent_rewrites: Dict[str, str] = {}
    grouped_by_date: Dict[Optional[str], List[Dict[str, Any]]] = defaultdict(list)
    for row in normalized_rows:
        key = row["comment_date"].isoformat() if row.get("comment_date") else None
        grouped_by_date[key].append(row)

    kept_rows: List[Dict[str, Any]] = []
    for date_rows in grouped_by_date.values():
        date_rows.sort(key=_comment_duplicate_sort_key)
        keeper = date_rows[0]
        kept_rows.append(keeper)
        for duplicate in date_rows[1:]:
            if duplicate.get("comment_id") and keeper.get("comment_id"):
                parent_rewrites[duplicate["comment_id"]] = keeper["comment_id"]
            delete_ids.append(duplicate["id"])

    null_rows = [row for row in kept_rows if row.get("comment_date") is None]
    dated_rows = [row for row in kept_rows if row.get("comment_date") is not None]
    if len(dated_rows) == 1 and null_rows:
        canonical = dated_rows[0]
        for duplicate in null_rows:
            if duplicate.get("comment_id") and canonical.get("comment_id"):
                parent_rewrites[duplicate["comment_id"]] = canonical["comment_id"]
            delete_ids.append(duplicate["id"])
        kept_rows = [canonical]

    filtered_rows = [
        row for row in kept_rows
        if row.get("id") not in set(delete_ids) and row.get("comment_date") is not None
    ]
    filtered_rows.sort(key=_comment_duplicate_sort_key)
    removed_indexes = set()
    for i, left in enumerate(filtered_rows):
        if i in removed_indexes:
            continue
        left_dt = left.get("comment_date")
        if left_dt is None:
            continue
        for j in range(i + 1, len(filtered_rows)):
            if j in removed_indexes:
                continue
            right = filtered_rows[j]
            right_dt = right.get("comment_date")
            if right_dt is None:
                continue
            delta = right_dt - left_dt
            if delta == timedelta(hours=8):
                if left.get("comment_id") and right.get("comment_id"):
                    parent_rewrites[left["comment_id"]] = right["comment_id"]
                delete_ids.append(left["id"])
                removed_indexes.add(i)
                break
            if delta > timedelta(hours=8):
                break

    unique_delete_ids = list(dict.fromkeys(delete_ids))
    unique_parent_rewrites = [(src, dst) for src, dst in parent_rewrites.items() if src and dst and src != dst]
    return {"delete_ids": unique_delete_ids, "parent_rewrites": unique_parent_rewrites}


def _select_existing_comment_match(
    candidates: List[Dict[str, Any]], incoming_date: Optional[str]
) -> Optional[Dict[str, Any]]:
    if not candidates:
        return None

    same_date = [
        c for c in candidates if incoming_date and c.get("comment_date") == incoming_date
    ]
    if same_date:
        return same_date[0]

    null_date = [c for c in candidates if not c.get("comment_date")]
    dated = [c for c in candidates if c.get("comment_date")]

    if incoming_date:
        if len(candidates) == 1 and len(null_date) == 1:
            return null_date[0]
        return None

    if len(dated) == 1:
        return dated[0]
    if not dated and len(null_date) == 1:
        return null_date[0]
    return None


def _prepare_comments_for_upsert(
    existing_rows: List[Dict[str, Any]], incoming_comments: List[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    from src.sa.comment_structure import remap_thread_observations
    from src.sa.comment_time import CommentTime, capture_comment_time

    existing_by_key: Dict[tuple[str, str], List[Dict[str, Any]]] = defaultdict(list)
    for row in existing_rows:
        row_copy = dict(row)
        row_copy["comment_date"] = _canonicalize_comment_date(row_copy.get("comment_date"))
        key = _normalize_comment_identity_key(
            row_copy.get("commenter"), row_copy.get("comment_text")
        )
        existing_by_key[key].append(row_copy)

    prepared: List[Dict[str, Any]] = []
    prepared_by_id: Dict[str, Dict[str, Any]] = {}
    id_map: Dict[str, str] = {}
    ambiguous_source_ids: set[str] = set()

    for incoming in incoming_comments:
        item = dict(incoming)
        item["_event_time"] = capture_comment_time(item, received_at=datetime.now(timezone.utc).isoformat())
        item["comment_date"] = _canonicalize_comment_date(item.get("comment_date"))
        key = _normalize_comment_identity_key(item.get("commenter"), item.get("comment_text"))
        candidates = existing_by_key.get(key, [])
        compatible = [c for c in candidates if not item.get("comment_date")
                      or not c.get("comment_date") or c["comment_date"] == item["comment_date"]]
        exact = next((c for c in compatible if c.get("comment_id") == item.get("comment_id")), None)
        # A retained exact ID outranks a duplicate signature. Legacy signature
        # matching may still dedupe text, but ambiguity cannot certify structure.
        match = exact if exact is not None else _select_existing_comment_match(candidates, item.get("comment_date"))
        if exact is None and len(compatible) > 1:
            ambiguous_source_ids.add(item.get("comment_id"))
            item["_event_time"] = CommentTime(comment_event_source="unknown_binding")

        if match:
            item["comment_id"] = match.get("comment_id")
            item["comment_date"] = item.get("comment_date") or match.get("comment_date")
            if not item.get("parent_comment_id") and match.get("parent_comment_id"):
                item["parent_comment_id"] = match.get("parent_comment_id")
            _merge_comment_record(match, item)
        else:
            existing_by_key[key].append(dict(item))

        original_id = incoming.get("comment_id")
        canonical_id = item.get("comment_id")
        if original_id and canonical_id:
            id_map[original_id] = canonical_id

        if canonical_id in prepared_by_id:
            _merge_comment_record(prepared_by_id[canonical_id], item)
            continue

        prepared_item = dict(item)
        prepared_by_id[canonical_id] = prepared_item
        prepared.append(prepared_item)

    for item in prepared:
        parent = item.get("parent_comment_id")
        if parent and parent in id_map:
            item["parent_comment_id"] = id_map[parent]
        if item.get("parent_comment_id") == item.get("comment_id"):
            item["parent_comment_id"] = None

    remap_thread_observations(prepared, incoming_comments, id_map, ambiguous_source_ids=ambiguous_source_ids)
    return prepared



class SACaptureBackend(LocalMarketBackend):
    """Local composition whose SA domain lives in ``sa_capture.db``."""

    def __init__(self, *, sa_db: str, market_db: str):
        super().__init__(market_db=market_db)
        self._sa_db = sa_db

    # ------------------------------------------------------------------
    # connections (per-call: the native host is a fresh process per message)
    # ------------------------------------------------------------------

    def _sa_conn(self) -> sqlite3.Connection:
        return store.connect(self._sa_db)

    def _sa_read(self) -> sqlite3.Connection:
        return store.connect(self._sa_db, read_only=True)

    def article_acquisition_context(self) -> dict:
        from src.app_records_store import resolve_profile_state_db_path
        from src.sa.article_acquisition_scope import read_article_scope_context

        return read_article_scope_context(sa_db=self._sa_db, profile_db=resolve_profile_state_db_path())

    def request_comment_repairs(self, targets: dict[str, int | None]) -> dict[str, int]:
        from src.sa.comment_repair import request_comment_repair
        conn = self._sa_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            revisions = {aid: request_comment_repair(conn, aid, count) for aid, count in targets.items()}
            conn.commit()
            return revisions
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _sa_recovery_read(self) -> sqlite3.Connection:
        """Recovery cannot treat a missing capture DB as a verified empty set."""

        if not Path(self._sa_db).is_file():
            raise RuntimeError("sa_market_news_recovery_unavailable")
        return self._sa_read()

    # ================================================================
    # Alpha Picks refresh (atomic per-tab)
    # ================================================================

    def apply_sa_refresh(self, scope: str, picks: list, attempt_ts, snapshot_ts, *, portfolio_observation=None) -> int:
        """Atomic per-tab refresh: mark-stale + upsert loop + meta upsert in ONE
        transaction (BEGIN IMMEDIATE). The upsert never touches
        detail_report/detail_fetched_at. Returns count of upserted rows.

        On failure, roll back, record failure metadata in a fresh transaction,
        then re-raise.
        """
        attempt = store.canon_ts(attempt_ts) or store.now_ts()
        snapshot = store.canon_ts(snapshot_ts) or store.now_ts()
        conn = self._sa_conn()
        try:
            normalized_picks = []
            for pick in picks:
                raw_symbol = pick.get("symbol")
                picked_date = store.canon_date(pick.get("picked_date"))
                if (
                    not isinstance(raw_symbol, str)
                    or not raw_symbol.strip()
                    or not picked_date
                ):
                    raise ValueError("Alpha Picks refresh requires symbol and picked_date")
                symbol = store.canon_sa_pick_symbol(raw_symbol)
                if symbol is None:
                    raise ValueError("Alpha Picks refresh requires a valid symbol")
                normalized_picks.append((pick, symbol, picked_date))
            now = store.now_ts()
            conn.execute("BEGIN IMMEDIATE")

            # 1. Mark rows not seen in this snapshot as stale — lexicographic TEXT
            #    compare; correct because BOTH sides are canon_ts-canonical.
            conn.execute(
                "UPDATE sa_alpha_picks SET is_stale = 1, updated_at = ? "
                "WHERE portfolio_status = ? AND last_seen_snapshot < ?",
                (now, scope, snapshot),
            )

            # 2. Upsert picks against the scope-asymmetric PARTIAL unique indexes
            #    (sql/014/015 parity, rebuilt verbatim in sa_capture_store._SCHEMA).
            update_set = (
                "lineage_id = excluded.lineage_id, "
                "company = excluded.company, "
                "closed_date = excluded.closed_date, "
                "is_stale = 0, "
                "return_pct = excluded.return_pct, "
                "sector = excluded.sector, "
                "sa_rating = excluded.sa_rating, "
                "holding_pct = excluded.holding_pct, "
                "raw_data = excluded.raw_data, "
                "last_seen_snapshot = excluded.last_seen_snapshot, "
                "updated_at = ?"
            )
            if scope == "closed":
                conflict_clause = (
                    "ON CONFLICT (symbol, picked_date, portfolio_status, closed_date) "
                    "WHERE portfolio_status = 'closed' DO UPDATE SET " + update_set
                )
            else:
                conflict_clause = (
                    "ON CONFLICT (symbol, picked_date, portfolio_status) "
                    "WHERE portfolio_status = 'current' DO UPDATE SET " + update_set
                )
            sql = (
                "INSERT INTO sa_alpha_picks "
                "(lineage_id, symbol, company, picked_date, closed_date, portfolio_status, "
                " is_stale, return_pct, sector, sa_rating, holding_pct, "
                " raw_data, last_seen_snapshot, fetched_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?) " + conflict_clause
            )
            count = 0
            for pick, symbol, picked_date in normalized_picks:
                lineage_id = reconciliation_store.resolve_lineage(
                    conn,
                    symbol=symbol,
                    picked_date=picked_date,
                )
                conn.execute(
                    sql,
                    (
                        lineage_id,
                        symbol,
                        pick.get("company", ""),
                        picked_date,
                        store.canon_date(pick.get("closed_date")),
                        scope,
                        pick.get("return_pct"),
                        pick.get("sector"),
                        pick.get("sa_rating"),
                        pick.get("holding_pct"),
                        json.dumps(pick.get("raw_data")) if pick.get("raw_data") else None,
                        snapshot,
                        now,
                        now,  # updated_at (INSERT)
                        now,  # updated_at (DO UPDATE)
                    ),
                )
                count += 1

            # 3. Refresh meta (success: overwrite all fields, ok=1)
            conn.execute(
                "INSERT INTO sa_refresh_meta "
                "(scope, last_attempt_at, last_success_at, snapshot_ts, "
                " row_count, ok, last_error, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 1, NULL, ?) "
                "ON CONFLICT (scope) DO UPDATE SET "
                "    last_attempt_at = excluded.last_attempt_at, "
                "    last_success_at = excluded.last_success_at, "
                "    snapshot_ts = excluded.snapshot_ts, "
                "    row_count = excluded.row_count, "
                "    ok = 1, last_error = NULL, updated_at = ?",
                (scope, attempt, snapshot, snapshot, count, now, now),
            )
            from src.sa.holding_period_store import record_scope_proof
            record_scope_proof(conn, scope, portfolio_observation, snapshot_ts)
            conn.commit()
            return count

        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            try:
                self.record_sa_refresh_failure(scope, attempt_ts, str(e))
            except Exception:
                pass
            raise
        finally:
            conn.close()

    def record_sa_refresh_failure(self, scope: str, attempt_ts, error: str) -> None:
        """Record refresh failure. Only touches last_attempt_at / ok=0 / last_error
        (+ updated_at); preserves last_success_at, snapshot_ts, row_count."""
        try:
            conn = self._sa_conn()
        except Exception as e:
            logger.error("Failed to record SA refresh failure: %s", e)
            return
        try:
            now = store.now_ts()
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO sa_refresh_meta "
                "(scope, last_attempt_at, ok, last_error, updated_at) "
                "VALUES (?, ?, 0, ?, ?) "
                "ON CONFLICT (scope) DO UPDATE SET "
                "    last_attempt_at = excluded.last_attempt_at, "
                "    ok = 0, last_error = excluded.last_error, updated_at = ?",
                (scope, store.canon_ts(attempt_ts) or now, error, now, now),
            )
            conn.commit()
        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            logger.error("Failed to record SA refresh failure: %s", e)
        finally:
            conn.close()

    # ================================================================
    # Alpha Picks reads
    # ================================================================

    def query_sa_picks(
        self,
        portfolio_status: Optional[str] = None,
        symbol: Optional[str] = None,
        include_stale: bool = False,
    ) -> list:
        """Query SA Alpha Picks with optional filters (local only)."""
        conditions = []
        params: list = []
        if portfolio_status and portfolio_status != "all":
            conditions.append("portfolio_status = ?")
            params.append(portfolio_status)
        if symbol:
            conditions.append("symbol = ?")
            params.append(symbol.upper())
        if not include_stale:
            conditions.append("is_stale = 0")
        where = " AND ".join(conditions) if conditions else "1"
        try:
            conn = self._sa_read()
        except Exception as e:
            logger.error("Failed to query SA picks: %s", e)
            return []
        try:
            rows = conn.execute(
                f"SELECT symbol, company, picked_date, closed_date, portfolio_status, "
                f"is_stale, return_pct, sector, sa_rating, holding_pct, "
                f"detail_fetched_at IS NOT NULL AS has_detail, "
                f"last_seen_snapshot, fetched_at, updated_at "
                f"FROM sa_alpha_picks WHERE {where} "
                f"ORDER BY portfolio_status, picked_date DESC",
                tuple(params),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["is_stale"] = bool(d["is_stale"])
                d["has_detail"] = bool(d["has_detail"])
                out.append(d)
            return out
        except Exception as e:
            logger.error("Failed to query SA picks: %s", e)
            return []
        finally:
            conn.close()

    def get_sa_holding_period(self, period_id: str, *, view: str = "timeline", offset: int = 0,
                              limit: int = 5, snapshot_id: Optional[str] = None) -> dict:
        from src.sa.holding_period_reader import read_holding_period
        return read_holding_period(self._sa_db, period_id, view=view, offset=offset, limit=limit, snapshot_id=snapshot_id)

    def get_sa_article_review(self, batch_id: str, *, view: str = "units", offset: int = 0,
                              limit: int = 5, snapshot_id: Optional[str] = None) -> dict:
        from src.sa.article_review_reader import read_review
        return read_review(self._sa_db, batch_id=batch_id, view=view, offset=offset, limit=limit, snapshot_id=snapshot_id)

    def get_sa_article_review_evidence(self, decision_id: str, *, offset: int = 0, limit: int = 2,
                                       text_offset: int = 0, text_limit: int = 1000,
                                       snapshot_id: Optional[str] = None) -> dict:
        from src.sa.article_review_reader import read_review_evidence
        return read_review_evidence(self._sa_db, decision_id=decision_id, offset=offset, limit=limit,
            text_offset=text_offset, text_limit=text_limit, snapshot_id=snapshot_id)

    def get_sa_article_research(self, target: dict, *, section: str = "stock_analysis", q: Optional[str] = None,
                                published_from: Optional[str] = None, published_to: Optional[str] = None,
                                offset: int = 0, limit: int = 5, snapshot_id: Optional[str] = None) -> dict:
        from src.sa.article_review_evidence import ResearchTarget
        try:
            if isinstance(target, ResearchTarget):
                target = target.model_dump(mode="json")
            if type(target) is not dict:
                raise ValueError("research target must be an object")
            admitted = ResearchTarget.model_validate_json(json.dumps(target, allow_nan=False), strict=True)
        except (ValueError, TypeError):
            return {"status": "unavailable", "provider": "seeking_alpha", "retrieval": "stored",
                    "error_code": "sa_article_research_target_invalid"}
        from src.sa.article_review_reader import read_article_research
        return read_article_research(self._sa_db, target=admitted, section=section, q=q,
            published_from=published_from, published_to=published_to, offset=offset, limit=limit, snapshot_id=snapshot_id)

    def get_sa_pick_detail(
        self, symbol: str, picked_date: Optional[str] = None, *, related_offset: int = 0,
    ) -> Optional[dict]:
        """Detail for one pick, preferring current non-stale rows."""
        try:
            conn = self._sa_read()
        except (OSError, sqlite3.Error) as e:
            raise RetainedReadFailure("sa_article_associations_unavailable") from e
        except Exception as e:
            logger.error("Failed to get SA pick detail: %s", e)
            return None
        try:
            conn.execute("BEGIN")
            if picked_date:
                row = conn.execute(
                    "SELECT * FROM sa_alpha_picks "
                    "WHERE symbol = ? AND picked_date = ? "
                    "ORDER BY CASE portfolio_status WHEN 'current' THEN 0 ELSE 1 END, "
                    "is_stale ASC LIMIT 1",
                    (symbol.upper(), store.canon_date(picked_date)),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM sa_alpha_picks "
                    "WHERE symbol = ? AND portfolio_status = 'current' "
                    "ORDER BY is_stale ASC, picked_date DESC LIMIT 1",
                    (symbol.upper(),),
                ).fetchone()
            if not row:
                return None
            d = dict(row)
            if d.get("lineage_id") is None:
                raise RetainedReadFailure("sa_article_associations_unavailable")
            d["articles"] = pick_articles(conn, d["lineage_id"], d["symbol"], related_offset=related_offset)
            article_columns = {column[1] for column in conn.execute("PRAGMA table_info(sa_articles)")}
            capture_column = "body_capture_json" if "body_capture_json" in article_columns else "NULL AS body_capture_json"
            canonical = conn.execute(f"SELECT title, body_markdown, {capture_column} FROM sa_articles WHERE article_id=?",
                                     (d.get("canonical_article_id"),)).fetchone()
            title = canonical["title"] if canonical else ""
            # A preserved older pick copy must not borrow the newer article's evidence.
            capture = canonical["body_capture_json"] if canonical and canonical["body_markdown"] == d.get("detail_report") else None
            d["body_references"] = reference_coverage(d.get("detail_report"), capture)
            d["body_quality"] = assess_body(d.get("detail_report"), title=title)
            d["detail_report"] = usable_body(d.get("detail_report"), title=title) or None
            d.pop("lineage_id", None)  # internal reconciliation identity, not legacy DTO
            d["is_stale"] = bool(d["is_stale"])
            d["raw_data"] = _loads(d.get("raw_data"))
            return d
        except RetainedReadFailure:
            raise
        except sqlite3.Error as e:
            raise RetainedReadFailure("sa_article_associations_unavailable") from e
        except Exception as e:
            logger.error("Failed to get SA pick detail: %s", e)
            return None
        finally:
            conn.close()

    def update_sa_pick_detail(self, symbol: str, picked_date: str, content: str) -> bool:
        """Update detail_report for a specific pick."""
        if assess_body(content)["status"] != "available":
            return False
        try:
            conn = self._sa_conn()
        except Exception as e:
            logger.error("Failed to update SA pick detail: %s", e)
            return False
        try:
            conn.execute("BEGIN IMMEDIATE")
            titles = conn.execute(
                "SELECT a.title FROM sa_alpha_picks p JOIN sa_articles a "
                "ON a.article_id=p.canonical_article_id WHERE p.symbol=? AND p.picked_date=?",
                (symbol.upper(), store.canon_date(picked_date)),
            ).fetchall()
            if any(assess_body(content, title=row["title"])["status"] != "available" for row in titles):
                return False
            now = store.now_ts()
            cur = conn.execute(
                "UPDATE sa_alpha_picks SET detail_report = ?, "
                "detail_fetched_at = ?, updated_at = ? "
                "WHERE symbol = ? AND picked_date = ?",
                (content, now, now, symbol.upper(), store.canon_date(picked_date)),
            )
            conn.commit()
            return cur.rowcount > 0
        except Exception as e:
            logger.error("Failed to update SA pick detail: %s", e)
            return False
        finally:
            conn.close()

    def get_sa_refresh_meta(self) -> dict:
        """Return per-tab refresh metadata for current and closed picks.

        Timestamps are canonical text and ``ok`` is returned as a Python bool.
        """
        result: dict = {}
        try:
            conn = self._sa_read()
        except Exception as e:
            logger.error("Failed to get SA refresh meta: %s", e)
            return result
        try:
            for row in conn.execute("SELECT * FROM sa_refresh_meta").fetchall():
                d = dict(row)
                d["ok"] = bool(d["ok"])
                result[d["scope"]] = d
        except Exception as e:
            logger.error("Failed to get SA refresh meta: %s", e)
        finally:
            conn.close()
        return result

    # ================================================================
    # Market news
    # ================================================================

    def upsert_sa_market_news(self, items: list, *, inserted_ids: list[str] | None = None) -> int:
        """Batch upsert market-news metadata in per-item transactions.

        Earlier items persist if a later item fails. Conflicts update metadata
        without replacing stored bodies; non-empty ticker sets replace junction
        rows while empty sets preserve the existing rows.
        """
        try:
            conn = self._sa_conn()
        except Exception as e:
            logger.error("Failed to upsert SA market news: %s", e)
            return 0
        count = 0
        try:
            for item in items:
                now = store.now_ts()
                conn.execute("BEGIN IMMEDIATE")
                existing = conn.execute("SELECT * FROM sa_market_news WHERE news_id=?", (item.get("news_id"),)).fetchone()
                publication = news_publication.merge(existing, news_publication.normalize(item))
                conn.execute(
                    """INSERT INTO sa_market_news
                    (news_id, url, title, published_at, published_text,
                     category, summary, comments_count, raw_data, fetched_at, updated_at,
                     published_date, published_precision, published_source, published_timezone,
                     published_observed_at, published_window_start, published_window_end)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (news_id) DO UPDATE SET
                        url = excluded.url,
                        title = excluded.title,
                        published_at = excluded.published_at,
                        published_date = excluded.published_date,
                        published_precision = excluded.published_precision,
                        published_source = excluded.published_source,
                        published_timezone = excluded.published_timezone,
                        published_observed_at = excluded.published_observed_at,
                        published_window_start = excluded.published_window_start,
                        published_window_end = excluded.published_window_end,
                        published_text = COALESCE(excluded.published_text, sa_market_news.published_text),
                        category = COALESCE(excluded.category, sa_market_news.category),
                        summary = COALESCE(excluded.summary, sa_market_news.summary),
                        comments_count = MAX(COALESCE(sa_market_news.comments_count, 0),
                                             COALESCE(excluded.comments_count, 0)),
                        raw_data = COALESCE(excluded.raw_data, sa_market_news.raw_data),
                        updated_at = ?
                    """,
                    (
                        item.get("news_id"),
                        item.get("url"),
                        item.get("title"),
                        publication["published_at"],
                        item.get("published_text"),
                        item.get("category"),
                        item.get("summary"),
                        item.get("comments_count", 0),
                        # None → SQL NULL so COALESCE keeps the existing payload.
                        # decodes back to None — read shape is identical.)
                        json.dumps(item.get("raw_data"))
                        if item.get("raw_data") is not None else None,
                        now,  # fetched_at (INSERT only)
                        now,  # updated_at (INSERT)
                        *(publication[key] for key in news_publication.FIELDS[1:]),
                        now,  # updated_at (DO UPDATE)
                    ),
                )
                tickers = [t for t in (item.get("tickers") or []) if t]
                if tickers:
                    row = conn.execute(
                        "SELECT id FROM sa_market_news WHERE news_id = ?",
                        (item.get("news_id"),),
                    ).fetchone()
                    if row:
                        conn.execute(
                            "DELETE FROM sa_market_news_tickers WHERE news_row_id = ?",
                            (row["id"],),
                        )
                        conn.executemany(
                            "INSERT OR IGNORE INTO sa_market_news_tickers "
                            "(news_row_id, ticker) VALUES (?, ?)",
                            [(row["id"], t) for t in tickers],
                        )
                conn.commit()
                if inserted_ids is not None and existing is None:
                    inserted_ids.append(item["news_id"])
                count += 1
        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            logger.error("Failed to upsert SA market news: %s", e)
        finally:
            conn.close()
        return count

    @staticmethod
    def _market_news_tickers(conn: sqlite3.Connection, row_ids: list) -> Dict[int, list]:
        """Return ticker junction rows in insertion order with one query."""
        if not row_ids:
            return {}
        placeholders = ",".join("?" * len(row_ids))
        out: Dict[int, list] = {}
        for r in conn.execute(
            f"SELECT news_row_id, ticker FROM sa_market_news_tickers "
            f"WHERE news_row_id IN ({placeholders}) ORDER BY rowid",
            tuple(row_ids),
        ):
            out.setdefault(r["news_row_id"], []).append(r["ticker"])
        return out

    def query_sa_market_news(
        self,
        ticker: Optional[str] = None,
        keyword: Optional[str] = None,
        limit: int = 20,
    ) -> list:
        """Recent market-news items. ``= ANY(tickers)`` → junction membership;
        tsvector search → sa_market_news_fts MATCH (phrase-quoted tokens);
        ``tickers`` is returned as a Python list (reader/UI contract)."""
        conditions = []
        params: list = []
        if ticker:
            conditions.append(
                "n.id IN (SELECT news_row_id FROM sa_market_news_tickers WHERE ticker = ?)"
            )
            params.append(ticker.upper())
        if keyword:
            match = _fts_match(keyword)
            if not match:
                return []  # plainto_tsquery('') matches nothing
            conditions.append(
                "n.id IN (SELECT rowid FROM sa_market_news_fts "
                "WHERE sa_market_news_fts MATCH ?)"
            )
            params.append(match)
        where = " AND ".join(conditions) if conditions else "1"
        params.append(max(1, min(int(limit or 20), 100)))
        try:
            conn = self._sa_read()
        except Exception as e:
            logger.error("Failed to query SA market news: %s", e)
            return []
        try:
            publication = news_publication.PublicationSQL(conn, "n")
            rows = conn.execute(
                f"""SELECT n.id, n.news_id, n.url, n.title, {publication.projection},
                    n.published_text, n.category, n.summary, n.comments_count,
                    n.body_markdown, n.detail_fetched_at, n.fetched_at, n.updated_at
                FROM sa_market_news n
                WHERE {where}
                ORDER BY ({publication.sort} IS NULL), {publication.sort} DESC, n.id DESC
                LIMIT ?""",
                tuple(params),
            ).fetchall()
            tickers_by_row = self._market_news_tickers(conn, [r["id"] for r in rows])
            out = []
            for r in rows:
                d = dict(r)
                row_id = d.pop("id")
                out.append({
                    "news_id": d["news_id"],
                    "url": d["url"],
                    "title": d["title"],
                    **news_publication.project(d),
                    "published_text": d["published_text"],
                    "tickers": tickers_by_row.get(row_id, []),
                    "category": d["category"],
                    "summary": d["summary"],
                    "comments_count": d["comments_count"],
                    "body_markdown": d["body_markdown"],
                    "detail_fetched_at": d["detail_fetched_at"],
                    "fetched_at": d["fetched_at"],
                    "updated_at": d["updated_at"],
                })
            return out
        except Exception as e:
            logger.error("Failed to query SA market news: %s", e)
            return []
        finally:
            conn.close()

    def query_sa_market_news_recent_ids(self, limit: int = 200) -> list[str]:
        """Recent market-news IDs, newest first."""
        try:
            conn = self._sa_read()
        except Exception as e:
            logger.error("Failed to query SA market news recent ids: %s", e)
            return []
        try:
            publication = news_publication.PublicationSQL(conn)
            rows = conn.execute(
                "SELECT news_id FROM sa_market_news "
                "WHERE news_id IS NOT NULL AND news_id <> '' "
                f"ORDER BY ({publication.sort} IS NULL), {publication.sort} DESC, id DESC LIMIT ?",
                (max(1, min(int(limit or 200), 1000)),),
            ).fetchall()
            return [row[0] for row in rows if row and row[0]]
        except Exception as e:
            logger.error("Failed to query SA market news recent ids: %s", e)
            return []
        finally:
            conn.close()

    def query_sa_market_news_need_detail(
        self,
        news_ids: list | None = None,
        detail_cache_hours: int = 24,
        limit: int = 50,
        exclude_news_ids: list | None = None,
        published_within_hours: int | None = None,
    ) -> list:
        """Return market-news items that still need a detail body fetch.

        Canonical cutoff strings are computed in Python and compared
        lexicographically.
        """
        if limit is not None and int(limit or 0) <= 0:
            return []
        now_dt = datetime.now(timezone.utc)
        filters = [
            "(body_markdown IS NULL OR body_markdown = '' "
            "OR detail_fetched_at IS NULL OR detail_fetched_at < ?)"
        ]
        params: list = [store.canon_ts(now_dt - timedelta(hours=int(detail_cache_hours)))]
        if news_ids:
            filters.append(f"news_id IN ({','.join('?' * len(news_ids))})")
            params.extend(news_ids)
        if exclude_news_ids:
            filters.append(f"news_id NOT IN ({','.join('?' * len(exclude_news_ids))})")
            params.extend(exclude_news_ids)
        try:
            conn = self._sa_read()
        except Exception as e:
            logger.error("Failed to query SA market news detail candidates: %s", e)
            return []
        try:
            publication = news_publication.PublicationSQL(conn)
            if published_within_hours is not None:
                overlap, values = publication.overlaps(store.canon_ts(now_dt - timedelta(hours=int(published_within_hours))))
                filters.append(overlap)
                params.extend(values)
            params.append(max(1, min(int(limit or 50), 200)))
            rows = conn.execute(
                f"""SELECT news_id, url FROM sa_market_news
                WHERE {' AND '.join(filters)}
                ORDER BY
                  CASE WHEN body_markdown IS NULL OR body_markdown = '' THEN 0 ELSE 1 END,
                  COALESCE(detail_fetched_at, '{_EPOCH_TS}') ASC,
                  ({publication.sort} IS NULL), {publication.sort} DESC
                LIMIT ?""",
                tuple(params),
            ).fetchall()
            return [dict(row) for row in rows]
        except Exception as e:
            logger.error("Failed to query SA market news detail candidates: %s", e)
            return []
        finally:
            conn.close()

    def query_sa_market_news_recovery_rows(self, news_ids: list[str]) -> list[dict]:
        """Exact frozen-target projection with no age predicate or licensed copy."""

        ordered_ids = list(dict.fromkeys(str(value) for value in news_ids if str(value)))
        if not ordered_ids:
            return []
        try:
            conn = self._sa_recovery_read()
            try:
                ids_query, ids_params = text_ids_query(conn, ordered_ids)
                fields = news_publication.PublicationSQL(conn).fields
                rows = conn.execute(
                    f"""
                    SELECT news_id, url, published_at,
                           {fields['published_window_start']} AS published_window_start,
                           {fields['published_window_end']} AS published_window_end,
                           CASE WHEN body_markdown IS NOT NULL
                                      AND trim(body_markdown) <> '' THEN 1 ELSE 0 END
                               AS body_present
                    FROM sa_market_news
                    WHERE news_id IN ({ids_query})
                    """,
                    ids_params,
                ).fetchall()
            finally:
                conn.close()
            by_id = {str(row["news_id"]): row for row in rows}
            return [
                {
                    "news_id": news_id,
                    "pathname": _market_news_recovery_pathname(by_id[news_id]["url"]),
                    "published_at": by_id[news_id]["published_at"],
                    "published_window_start": by_id[news_id]["published_window_start"],
                    "published_window_end": by_id[news_id]["published_window_end"],
                    "body_present": bool(by_id[news_id]["body_present"]),
                }
                for news_id in ordered_ids
                if news_id in by_id
            ]
        except Exception as exc:
            logger.error("Failed to query exact Market News repair rows: %s", exc)
            raise RuntimeError("sa_market_news_recovery_unavailable") from exc

    def query_sa_market_news_body_presence(self, news_ids: list[str]) -> dict[str, bool]:
        """Read final body presence for exactly the frozen target IDs."""

        ordered_ids = list(dict.fromkeys(str(value) for value in news_ids if str(value)))
        if not ordered_ids:
            return {}
        try:
            conn = self._sa_recovery_read()
            try:
                ids_query, ids_params = text_ids_query(conn, ordered_ids)
                rows = conn.execute(
                    f"""
                    SELECT news_id,
                           CASE WHEN body_markdown IS NOT NULL
                                      AND trim(body_markdown) <> '' THEN 1 ELSE 0 END
                               AS body_present
                    FROM sa_market_news
                    WHERE news_id IN ({ids_query})
                    """,
                    ids_params,
                ).fetchall()
            finally:
                conn.close()
            values = {str(row["news_id"]): bool(row["body_present"]) for row in rows}
            return {news_id: values[news_id] for news_id in sorted(values)}
        except Exception as exc:
            logger.error("Failed to read Market News repair body state: %s", exc)
            raise RuntimeError("sa_market_news_recovery_unavailable") from exc

    def query_sa_market_news_missing_detail_interval(
        self, start_at: str, end_at: str
    ) -> list[dict]:
        """Missing-body rows inside the inclusive canonical incident interval."""

        start = store.canon_ts(start_at)
        end = store.canon_ts(end_at)
        if start is None or end is None or start > end:
            raise ValueError("invalid_market_news_recovery_interval")
        try:
            conn = self._sa_recovery_read()
            try:
                publication = news_publication.PublicationSQL(conn)
                interval_sql, interval_params = publication.overlaps(start, end)
                rows = conn.execute(
                    f"""
                    SELECT news_id, url, published_at
                    FROM sa_market_news
                    WHERE {interval_sql}
                      AND (body_markdown IS NULL OR trim(body_markdown) = '')
                    ORDER BY {publication.sort} DESC, id DESC
                    """,
                    interval_params,
                ).fetchall()
            finally:
                conn.close()
            return [
                {
                    "news_id": str(row["news_id"]),
                    "pathname": _market_news_recovery_pathname(row["url"]),
                    "published_at": row["published_at"],
                    "body_present": False,
                }
                for row in rows
            ]
        except ValueError:
            raise
        except Exception as exc:
            logger.error("Failed to query Market News recovery interval: %s", exc)
            raise RuntimeError("sa_market_news_recovery_unavailable") from exc

    def invalidate_dirty_sa_market_news_detail(self) -> int:
        """Drop cached market-news bodies matching known browser noise."""
        try:
            conn = self._sa_conn()
        except Exception as e:
            logger.error("Failed to invalidate dirty SA market news detail cache: %s", e)
            return 0
        try:
            conn.create_function("regexp", 2, _regexp)
            now = store.now_ts()
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute(
                """UPDATE sa_market_news
                SET body_markdown = NULL,
                    detail_fetched_at = NULL,
                    updated_at = ?
                WHERE body_markdown IS NOT NULL
                  AND (
                    LOWER(body_markdown) LIKE '%follow seeking alpha on google%'
                    OR LOWER(body_markdown) LIKE '%recommended for you%'
                    OR LOWER(body_markdown) LIKE '%related stocks%'
                    OR LOWER(body_markdown) LIKE '%## more on %'
                    OR LOWER(body_markdown) LIKE '%### recommended for you%'
                    OR LOWER(body_markdown) LIKE '%### more trending news%'
                    OR LOWER(body_markdown) LIKE '%see more%'
                    OR LOWER(body_markdown) LIKE '%- share%'
                    OR body_markdown REGEXP ?
                  )
                """,
                (now, _DIRTY_BODY_PATTERN),
            )
            conn.commit()
            return int(cur.rowcount or 0)
        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            logger.error("Failed to invalidate dirty SA market news detail cache: %s", e)
            return 0
        finally:
            conn.close()

    def save_sa_market_news_detail(self, news_id: str, body_markdown: str, *, publication=None) -> bool:
        """Persist a single market-news body Markdown."""
        try:
            conn = self._sa_conn()
        except Exception as e:
            logger.error("Failed to save SA market news detail for %s: %s", news_id, e)
            return False
        try:
            now = store.now_ts()
            conn.execute("BEGIN IMMEDIATE")
            evidence = news_publication.normalize(publication, detail=True) if publication is not None else None
            cur = conn.execute(
                "UPDATE sa_market_news SET body_markdown = ?, "
                "detail_fetched_at = ?, updated_at = ? WHERE news_id = ?",
                (body_markdown, now, now, news_id),
            )
            if evidence is not None and cur.rowcount:
                assignments = ", ".join(f"{key}=?" for key in news_publication.FIELDS)
                conn.execute(f"UPDATE sa_market_news SET {assignments} WHERE news_id=?",
                             (*evidence.values(), news_id))
            conn.commit()
            return cur.rowcount > 0
        except Exception as e:
            logger.error("Failed to save SA market news detail for %s: %s", news_id, e)
            return False
        finally:
            conn.close()

    # ================================================================
    # Articles + comments
    # ================================================================

    def upsert_sa_articles_meta(self, articles: list) -> int:
        """Batch upsert article metadata in per-item transactions.

        Earlier items persist if a later item fails.
        """
        try:
            conn = self._sa_conn()
        except Exception as e:
            logger.error("Failed to upsert SA articles: %s", e)
            return 0
        count = 0
        try:
            for a in articles:
                now = store.now_ts()
                conn.execute("BEGIN IMMEDIATE")
                a, replace_raw, ambiguous = _list_badge_update(conn, a)
                conn.execute(
                    """INSERT INTO sa_articles
                    (article_id, url, title, ticker, published_date,
                     article_type, comments_count, raw_data, fetched_at, updated_at,
                     list_ticker, list_ticker_observed_at,
                     comments_count_observed_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT (article_id) DO UPDATE SET
                        title = excluded.title,
                        url = excluded.url,
                        ticker = CASE WHEN ? THEN sa_articles.detail_ticker
                                 ELSE COALESCE(excluded.ticker, sa_articles.ticker) END,
                        published_date = COALESCE(excluded.published_date, sa_articles.published_date),
                        article_type = COALESCE(excluded.article_type, sa_articles.article_type),
                        comments_count = CASE
                          WHEN excluded.comments_count_observed_at IS NOT NULL
                            AND (sa_articles.comments_count_observed_at IS NULL OR
                                 excluded.comments_count_observed_at >= sa_articles.comments_count_observed_at)
                            THEN excluded.comments_count
                          ELSE sa_articles.comments_count
                        END,
                        comments_count_observed_at = COALESCE(
                            MAX(excluded.comments_count_observed_at, sa_articles.comments_count_observed_at),
                            excluded.comments_count_observed_at, sa_articles.comments_count_observed_at),
                        raw_data = CASE WHEN ? THEN excluded.raw_data ELSE sa_articles.raw_data END,
                        list_ticker = CASE WHEN ? THEN NULL
                                      ELSE COALESCE(excluded.list_ticker, sa_articles.list_ticker) END,
                        list_ticker_observed_at = COALESCE(
                            excluded.list_ticker_observed_at,
                            sa_articles.list_ticker_observed_at
                        ),
                        updated_at = ?
                    """,
                    (
                        a.get("article_id"),
                        a.get("url"),
                        a.get("title"),
                        a.get("ticker"),
                        store.canon_date(a.get("published_date")),
                        a.get("article_type"),
                        a.get("comments_count", 0),
                        json.dumps(a.get("raw_data")) if a.get("raw_data") is not None else None,
                        now,  # fetched_at (INSERT only)
                        now,  # updated_at (INSERT)
                        a.get("list_ticker"),
                        store.canon_ts(a.get("list_ticker_observed_at")),
                        store.canon_ts(a.get("comments_count_observed_at")),
                        ambiguous, replace_raw, ambiguous,
                        now,  # updated_at (DO UPDATE)
                    ),
                )
                conn.execute(
                    """UPDATE sa_articles
                    SET ticker = CASE
                      WHEN list_ticker IS NOT NULL AND detail_ticker IS NOT NULL
                           AND UPPER(TRIM(list_ticker)) = UPPER(TRIM(detail_ticker))
                        THEN UPPER(TRIM(list_ticker))
                      WHEN list_ticker IS NOT NULL AND detail_ticker IS NULL
                        THEN UPPER(TRIM(list_ticker))
                      WHEN detail_ticker IS NOT NULL AND list_ticker IS NULL
                        THEN UPPER(TRIM(detail_ticker))
                      ELSE ticker
                    END
                    WHERE article_id = ?
                    """,
                    (a.get("article_id"),),
                )
                conn.commit()
                count += 1
        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            logger.error("Failed to upsert SA articles: %s", e)
        finally:
            conn.close()
        return count

    def sanitize_corrupted_sa_comments_counts(self) -> int:
        """Repair year-prefixed comment counts stored on article rows."""
        try:
            conn = self._sa_conn()
        except Exception as e:
            logger.error("Failed to sanitize SA comments_count rows: %s", e)
            return 0
        try:
            now = store.now_ts()
            conn.execute("BEGIN IMMEDIATE")
            cur = conn.execute(
                """UPDATE sa_articles
                SET comments_count = CAST(substr(CAST(comments_count AS TEXT), 5) AS INTEGER),
                    updated_at = ?
                WHERE published_date IS NOT NULL
                  AND comments_count >= 10000
                  AND CAST(comments_count AS TEXT) LIKE substr(published_date, 1, 4) || '%'
                  AND LENGTH(CAST(comments_count AS TEXT)) > 4
                  AND CAST(substr(CAST(comments_count AS TEXT), 5) AS INTEGER) BETWEEN 0 AND 9999
                """,
                (now,),
            )
            conn.commit()
            return int(cur.rowcount or 0)
        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            logger.error("Failed to sanitize SA comments_count rows: %s", e)
            return 0
        finally:
            conn.close()

    # -- internal comment helpers (operate on the caller's open connection so

    def _fetch_existing_article_comments(
        self, conn: sqlite3.Connection, article_id: str
    ) -> List[Dict[str, Any]]:
        rows = conn.execute(
            "SELECT id, comment_id, parent_comment_id, commenter, comment_text, "
            "upvotes, comment_date "
            "FROM sa_article_comments WHERE article_id = ?",
            (article_id,),
        ).fetchall()
        return [dict(row) for row in rows]

    def _count_article_comments(self, conn: sqlite3.Connection, article_id: str) -> int:
        row = conn.execute(
            "SELECT COUNT(*) FROM sa_article_comments WHERE article_id = ?",
            (article_id,),
        ).fetchone()
        return int(row[0] or 0) if row else 0

    def _upsert_article_comments(
        self,
        conn: sqlite3.Connection,
        article_id: str,
        prepared_comments: List[Dict[str, Any]],
    ) -> Dict[str, int]:
        from src.sa.comment_time import EVENT_FIELDS, capture_comment_time, merge_comment_times, stored_comment_time

        now = store.now_ts()
        written = 0
        for comment in prepared_comments:
            cursor = conn.execute(
                """INSERT INTO sa_article_comments
                (article_id, comment_id, parent_comment_id,
                 commenter, comment_text, upvotes, comment_date, fetched_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (article_id, comment_id) DO UPDATE SET
                    parent_comment_id = COALESCE(sa_article_comments.parent_comment_id, excluded.parent_comment_id),
                    commenter = COALESCE(sa_article_comments.commenter, excluded.commenter),
                    comment_text = excluded.comment_text,
                    upvotes = MAX(COALESCE(sa_article_comments.upvotes, 0), COALESCE(excluded.upvotes, 0)),
                    comment_date = COALESCE(sa_article_comments.comment_date, excluded.comment_date)
                WHERE sa_article_comments.parent_comment_id IS NOT COALESCE(sa_article_comments.parent_comment_id, excluded.parent_comment_id)
                   OR sa_article_comments.commenter IS NOT COALESCE(sa_article_comments.commenter, excluded.commenter)
                   OR sa_article_comments.comment_text IS NOT excluded.comment_text
                   OR COALESCE(sa_article_comments.upvotes, 0) IS NOT MAX(COALESCE(sa_article_comments.upvotes, 0), COALESCE(excluded.upvotes, 0))
                   OR sa_article_comments.comment_date IS NOT COALESCE(sa_article_comments.comment_date, excluded.comment_date)
                """,
                (
                    article_id,
                    comment.get("comment_id"),
                    comment.get("parent_comment_id"),
                    comment.get("commenter"),
                    comment.get("comment_text"),
                    comment.get("upvotes", 0),
                    store.canon_ts(comment.get("comment_date")),  # write boundary
                    now,
                ),
            )
            existing = dict(conn.execute(
                "SELECT " + ",".join(EVENT_FIELDS) + " FROM sa_article_comments WHERE article_id=? AND comment_id=?",
                (article_id, comment.get("comment_id")),
            ).fetchone())
            event = merge_comment_times(stored_comment_time(existing), capture_comment_time(comment))
            if existing != event.fields():
                conn.execute("UPDATE sa_article_comments SET " + ",".join(field + "=?" for field in EVENT_FIELDS)
                             + " WHERE article_id=? AND comment_id=?",
                             (*event.fields().values(), article_id, comment.get("comment_id")))
            written += cursor.rowcount
        # Historical deduplication can cascade signals and rewrite parent links.
        # It is explicit maintenance, never a side effect of acquisition.
        return {"written": written, "skipped": len(prepared_comments) - written}

    def cleanup_mixed_null_date_comment_duplicates(self) -> Dict[str, int]:
        """Collapse safe duplicate groups where a null-date row matches a dated row."""
        conn = self._sa_conn()
        groups_processed = 0
        comments_deleted = 0
        parent_links_repointed = 0
        try:
            conn.execute("BEGIN IMMEDIATE")
            groups = conn.execute(
                """SELECT article_id, commenter, comment_text
                FROM sa_article_comments
                GROUP BY article_id, commenter, comment_text
                HAVING COUNT(*) > 1
                   AND SUM(CASE WHEN comment_date IS NULL THEN 1 ELSE 0 END) >= 1
                   AND SUM(CASE WHEN comment_date IS NOT NULL THEN 1 ELSE 0 END) >= 1
                   AND COUNT(DISTINCT comment_date) = 1
                """
            ).fetchall()
            for group in groups:
                rows = conn.execute(
                    """SELECT id, comment_id, parent_comment_id, comment_date
                    FROM sa_article_comments
                    WHERE article_id = ? AND commenter IS ? AND comment_text = ?
                    ORDER BY (comment_date IS NULL) ASC, comment_date ASC, id ASC
                    """,
                    (group["article_id"], group["commenter"], group["comment_text"]),
                ).fetchall()
                canonical = next(
                    (row for row in rows if row["comment_date"] is not None), rows[0]
                )
                duplicates = [
                    row for row in rows
                    if row["comment_id"] != canonical["comment_id"]
                    and row["comment_date"] is None
                ]
                if not duplicates:
                    continue
                groups_processed += 1
                for duplicate in duplicates:
                    cur = conn.execute(
                        "UPDATE sa_article_comments SET parent_comment_id = ? "
                        "WHERE article_id = ? AND parent_comment_id = ?",
                        (
                            canonical["comment_id"],
                            group["article_id"],
                            duplicate["comment_id"],
                        ),
                    )
                    parent_links_repointed += cur.rowcount or 0
                    cur = conn.execute(
                        "DELETE FROM sa_article_comments WHERE id = ?",
                        (duplicate["id"],),
                    )
                    comments_deleted += cur.rowcount or 0
            conn.commit()
            return {
                "groups_processed": groups_processed,
                "comments_deleted": comments_deleted,
                "parent_links_repointed": parent_links_repointed,
            }
        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            logger.error("cleanup_mixed_null_date_comment_duplicates failed: %s", e)
            raise
        finally:
            conn.close()

    @staticmethod
    def _comment_recovery_transition(
        article: Dict[str, Any],
        *,
        usable: bool,
        provider_count: Optional[int],
        mode: str,
        stop_reason: Any,
        stable_bottom_rounds: int,
        had_existing_rows: bool,
        existing_overlap_count: int,
        baseline_overlap_count: int,
        pre_upsert_max_row_id: Optional[int],
        now: str,
    ) -> Dict[str, Any]:
        state = str(article.get("comment_recovery_state") or "repaired")
        started_at = article.get("comment_recovery_started_at")
        baseline_max_row_id = article.get("comment_recovery_baseline_max_row_id")
        full_misses = int(article.get("comment_recovery_full_miss_count") or 0)
        parked_at = article.get("comment_recovery_parked_at")
        last_terminal_at = article.get("comment_recovery_last_terminal_at")
        last_terminal_reason = article.get("comment_recovery_last_terminal_reason")

        if not usable:
            return {
                "state": state,
                "started_at": started_at,
                "baseline_max_row_id": baseline_max_row_id,
                "full_misses": full_misses,
                "parked_at": parked_at,
                "last_terminal_at": last_terminal_at,
                "last_terminal_reason": last_terminal_reason,
            }

        terminal_evidence = (
            mode == "backfill"
            and stop_reason == _COMMENT_TERMINAL_STOP_REASON
            and stable_bottom_rounds >= _COMMENT_TERMINAL_BOTTOM_ROUNDS
        )

        if provider_count == 0:
            state = "repaired"
            started_at = None
            baseline_max_row_id = None
            full_misses = 0
            parked_at = None
        elif state == "pending":
            if baseline_overlap_count:
                state = "repaired"
                started_at = None
                baseline_max_row_id = None
                full_misses = 0
                parked_at = None
            elif terminal_evidence:
                state = "unreachable_terminal"
                started_at = None
                baseline_max_row_id = None
                full_misses = 0
                parked_at = None
                last_terminal_at = now
                last_terminal_reason = _COMMENT_TERMINAL_REASON
            elif mode == "full":
                full_misses = min(full_misses + 1, _COMMENT_FULL_MISS_LIMIT)
                if full_misses >= _COMMENT_FULL_MISS_LIMIT and parked_at is None:
                    parked_at = now
        else:
            previous_count = _provider_comment_count(
                article.get("provider_comments_count_at_last_scan")
            )
            count_changed = (
                provider_count is not None and provider_count != previous_count
            )
            if state != "unreachable_terminal" or count_changed:
                if count_changed and had_existing_rows and not existing_overlap_count:
                    state = "pending"
                    started_at = now
                    baseline_max_row_id = pre_upsert_max_row_id
                    full_misses = 1 if mode == "full" else 0
                    parked_at = None
                    if terminal_evidence:
                        state = "unreachable_terminal"
                        started_at = None
                        baseline_max_row_id = None
                        full_misses = 0
                        last_terminal_at = now
                        last_terminal_reason = _COMMENT_TERMINAL_REASON
                elif count_changed:
                    state = "repaired"
                    started_at = None
                    baseline_max_row_id = None
                    full_misses = 0
                    parked_at = None

        return {
            "state": state,
            "started_at": started_at,
            "baseline_max_row_id": baseline_max_row_id,
            "full_misses": full_misses,
            "parked_at": parked_at,
            "last_terminal_at": last_terminal_at,
            "last_terminal_reason": last_terminal_reason,
        }

    def _capture_comment_scan(
        self,
        conn: sqlite3.Connection,
        article_id: str,
        comments: list,
        *,
        provider_comments_count: Any,
        comment_scan_mode: Any,
        comment_scan_stop_reason: Any,
        comment_scan_stable_bottom_rounds: Any,
        comment_scan_policy: Any,
        now: str,
        comment_target_revision=None,
        comment_repair_record=None,
        comment_scope_authorization=None,
        article_detail=False,
    ) -> Dict[str, Any]:
        article_row = conn.execute(
            "SELECT comments_fetched_at, provider_comments_count_at_last_scan, "
            "comment_backfill_pending, comment_scan_attempted_at, comment_scan_stop_reason, "
            "comment_recovery_state, comment_recovery_started_at, "
            "comment_recovery_baseline_max_row_id, "
            "comment_recovery_full_miss_count, comment_recovery_parked_at, "
            "comment_recovery_last_terminal_at, "
            "comment_recovery_last_terminal_reason, comment_repair_target_revision, published_date, comment_archive_id, "
            "article_id, url, comments_count, comments_count_observed_at, comment_scan_policy "
            "FROM sa_articles WHERE article_id = ?",
            (article_id,),
        ).fetchone()
        if article_row is None:
            raise ValueError(f"unknown SA article: {article_id}")
        article = dict(article_row)
        from src.sa.article_acquisition_scope import comment_acquisition_exclusion
        from src.sa.article_acquisition_settings import load_article_settings
        from src.sa import list_comment_refresh

        settings = load_article_settings()
        exclusion = comment_acquisition_exclusion(article, settings)
        policy = None if exclusion else validate_policy(comment_scan_policy)
        portfolio = False
        listed = (isinstance(comment_scope_authorization, dict)
                  and comment_scope_authorization.get("comment_acquisition_kind") == list_comment_refresh.KIND)
        unobserved_detail = listed and article_detail and provider_comments_count is None
        if not exclusion and listed:
            if (comment_scope_authorization != list_comment_refresh.scope_proof(article_id, article, settings=settings)
                    or type(comment_target_revision) is not int or comment_target_revision != article["comment_repair_target_revision"]
                    or (type(provider_comments_count) is not int and not unobserved_detail)
                    or provider_comments_count != list_comment_refresh.observed_count(article)
                    or (not article_detail and list_comment_refresh.recent_target(article) != provider_comments_count)):
                exclusion = "sa_list_comment_target_changed"
            elif not policy or policy["scope"] != "recent" or comment_scan_mode != "quick":
                exclusion = "sa_portfolio_article_recent_required"
        elif (not exclusion and comment_repair_record is not None and list_comment_refresh.window(article_id, article, settings=settings)
              and list_comment_refresh.observed_count(article) != provider_comments_count):
            exclusion = "sa_list_comment_target_changed"
        elif not exclusion:
            from src.sa.article_acquisition_scope import portfolio_comment_write_gate
            exclusion, portfolio = portfolio_comment_write_gate(conn, article_id, comment_scope_authorization, policy, settings=settings)
        if exclusion:
            if comment_repair_record is not None:
                from src.sa.comment_repair import settle_exclusion
                return settle_exclusion(conn, {"task_id": comment_repair_record["task_id"],
                    "started_at": comment_repair_record["comment_repair"]["started_at"],
                    "comment_target": comment_repair_record["target"]},
                    comment_repair_record["comment_repair"], exclusion)
            return {"ok": True, "comments_scope_skipped": True, "comment_scope_reason": exclusion,
                    "prepared_comments": 0, "written": 0, "skipped": len(comments),
                    "net_new_comments": 0, "stored_comments_total": self._count_article_comments(conn, article_id),
                    "comment_scan_usable": False, "comment_backfill_pending": bool(article["comment_backfill_pending"]),
                    "comment_target_revision": article["comment_repair_target_revision"]}

        recent_scope = policy is not None and policy["scope"] == "recent"
        existing_rows = self._fetch_existing_article_comments(conn, article_id)
        mode = _comment_scan_mode(comment_scan_mode)
        stable_bottom_rounds = _stable_bottom_rounds(comment_scan_stable_bottom_rounds)
        terminal_evidence = (
            comment_scan_mode in _COMMENT_SCAN_MODES
            and comment_scan_stop_reason == "stable_bottom"
            and stable_bottom_rounds >= {"quick": 2, "full": 4, "backfill": 5}[mode]
        )
        # Unrecognized expansion controls may leave truncated text under an
        # existing synthetic ID. Keep prior comments and checkpoints untouched.
        controls_unresolved = comment_scan_stop_reason == "controls_unresolved"
        prepared_comments = _prepare_comments_for_upsert(
            existing_rows, [] if controls_unresolved else comments
        )
        existing_by_comment_id = {
            row["comment_id"]: row
            for row in existing_rows
            if row.get("comment_id")
        }
        if not terminal_evidence or recent_scope:
            for comment in prepared_comments:
                previous = existing_by_comment_id.get(comment.get("comment_id"))
                if previous and len(comment.get("comment_text") or "") < len(previous.get("comment_text") or ""):
                    comment["comment_text"] = previous["comment_text"]
        prepared_ids = {
            row["comment_id"]
            for row in prepared_comments
            if row.get("comment_id")
        }
        existing_overlap_ids = prepared_ids & existing_by_comment_id.keys()
        pre_upsert_max_row_id = max(
            (int(row["id"]) for row in existing_rows), default=None
        )
        baseline_overlap_ids: set[str] = set()
        frozen_watermark = article.get("comment_recovery_baseline_max_row_id")
        if article.get("comment_recovery_state") == "pending" and frozen_watermark is not None:
            baseline_overlap_ids = {
                comment_id
                for comment_id in existing_overlap_ids
                if int(existing_by_comment_id[comment_id]["id"])
                <= int(frozen_watermark)
            }

        if existing_rows and prepared_ids and not existing_overlap_ids:
            logger.warning(
                "SA comment identity overlap dropped to zero for article %s",
                article_id,
            )

        before_count = len(existing_rows)
        writes = {"written": 0, "skipped": 0} if controls_unresolved else self._upsert_article_comments(
            conn, article_id, prepared_comments
        )
        prepared_count = len(prepared_comments)
        after_count = self._count_article_comments(conn, article_id)
        provider_count = _provider_comment_count(provider_comments_count)
        usable = not controls_unresolved and _comment_scan_usable(prepared_count, provider_count)
        completed = usable and terminal_evidence
        if comment_target_revision is not None and (type(comment_target_revision) is not int or comment_target_revision < 0):
            raise ValueError("sa_comment_repair_revision_invalid")
        # Finishing the recent window does not finish an admitted history target.
        pending = (not completed or (recent_scope and bool(article["comment_backfill_pending"]))
                   or (article["comment_repair_target_revision"] > 0
                       and comment_target_revision != article["comment_repair_target_revision"]))
        if portfolio or unobserved_detail:
            pending = bool(article["comment_backfill_pending"])
        elif listed:
            # A usable recent receipt for the newest observation supersedes
            # older work. A partial receipt creates one revision-bound repair.
            pending = not completed
        transition = self._comment_recovery_transition(
            article,
            usable=usable and not recent_scope,
            provider_count=provider_count,
            mode=mode,
            stop_reason=comment_scan_stop_reason,
            stable_bottom_rounds=stable_bottom_rounds,
            had_existing_rows=bool(existing_rows),
            existing_overlap_count=len(existing_overlap_ids),
            baseline_overlap_count=len(baseline_overlap_ids),
            pre_upsert_max_row_id=pre_upsert_max_row_id,
            now=now,
        )

        if usable:
            checkpoint = (
                provider_count
                if completed and not recent_scope and provider_count is not None
                else article.get("provider_comments_count_at_last_scan")
            )
            conn.execute(
                "UPDATE sa_articles SET comments_fetched_at = ?, "
                "provider_comments_count_at_last_scan = ?, "
                "comment_recovery_state = ?, comment_recovery_started_at = ?, "
                "comment_recovery_baseline_max_row_id = ?, "
                "comment_recovery_full_miss_count = ?, "
                "comment_recovery_parked_at = ?, "
                "comment_recovery_last_terminal_at = ?, "
                "comment_recovery_last_terminal_reason = ?, updated_at = ? "
                "WHERE article_id = ?",
                (
                    now,
                    checkpoint,
                    transition["state"],
                    transition["started_at"],
                    transition["baseline_max_row_id"],
                    transition["full_misses"],
                    transition["parked_at"],
                    transition["last_terminal_at"],
                    transition["last_terminal_reason"],
                    now,
                    article_id,
                ),
            )

        from src.sa.comment_structure import record_thread_scan
        record_thread_scan(
            conn, article_id, prepared_comments, now=now, terminal=completed,
            history=policy is not None and policy["scope"] == "history",
            expected_revision=comment_target_revision,
            scan_id=(comment_repair_record or {}).get("task_id"),
        )

        if policy is not None:
            policy = {**policy, "traversal_terminal": completed, "provider_count": provider_count}
        if pending and not (portfolio or unobserved_detail) and mode == "quick" and (article["comment_repair_target_revision"] == 0
                                            or comment_target_revision == article["comment_repair_target_revision"]):
            from src.sa.comment_repair import request_comment_repair
            article["comment_repair_target_revision"] = request_comment_repair(conn,article_id,provider_count)
        conn.execute(
            "UPDATE sa_articles SET comment_backfill_pending = ?, "
            "comment_scan_attempted_at = ?, comment_scan_stop_reason = ?, comment_scan_policy = ?, updated_at = ? "
            "WHERE article_id = ?",
            (int(pending), now, comment_scan_stop_reason if isinstance(comment_scan_stop_reason, str) else None,
             json.dumps(policy, sort_keys=True) if policy is not None else None, now, article_id),
        )

        result = {
            "prepared_comments": prepared_count,
            "stored_comments_total": after_count,
            "net_new_comments": max(after_count - before_count, 0),
            "changed_comments": max(writes["written"] - len(prepared_ids - existing_by_comment_id.keys()), 0),
            "skipped_comments": writes["skipped"],
            "comment_scan_usable": usable,
            "comment_scan_policy": policy,
            "comment_backfill_pending": pending,
            "comment_target_revision": article["comment_repair_target_revision"],
            "comment_scan_attempted_at": now,
            "comment_scan_stop_reason": comment_scan_stop_reason if isinstance(comment_scan_stop_reason, str) else None,
            "comment_scan_existing_overlap_count": len(existing_overlap_ids),
            "comment_scan_baseline_overlap_count": len(baseline_overlap_ids),
            "comment_scan_identity_overlap_rate": (
                len(existing_overlap_ids) / len(prepared_ids)
                if prepared_ids
                else 0.0
            ),
            "comment_recovery_state": transition["state"],
            "comment_recovery_full_miss_count": transition["full_misses"],
            "comment_recovery_parked": transition["parked_at"] is not None,
            "comment_recovery_last_terminal_at": transition["last_terminal_at"],
            "comment_recovery_last_terminal_reason": transition[
                "last_terminal_reason"
            ],
        }
        if portfolio:
            result.update(comment_acquisition_kind="portfolio_article", comment_recent_pending=not completed)
        if comment_repair_record is not None:
            from src.sa.extension_run_protocol import validate_comment_repair
            from src.sa.comment_repair_backoff import next_backoff
            previous = conn.execute("SELECT comment_repair_result FROM sa_articles WHERE article_id=?", (article_id,)).fetchone()
            previous = json.loads(previous[0]) if previous and previous[0] else None
            if not previous or previous.get("task_id") != comment_repair_record["task_id"] or previous["state"] != "running":
                raise ValueError("sa_comment_repair_attempt_invalid")
            evidence = validate_comment_repair({**comment_repair_record["comment_repair"],
                "loaded_comments":prepared_count, "net_new_comments":result["net_new_comments"],
                "traversal_terminal":completed, "stop_reason":comment_scan_stop_reason})
            backoff_policy = previous.get("backoff_policy", {})
            backoff = next_backoff(previous.get("backoff"), evidence, backoff_policy)
            if backoff and backoff["cooldown_until"]:
                evidence["next_eligible_at"] = backoff["cooldown_until"]
            record = {**comment_repair_record,"started_at":previous["started_at"],
                      "state":"complete" if completed else "partial","comment_repair":evidence,
                      "backoff":backoff,"backoff_policy":backoff_policy}
            conn.execute("UPDATE sa_articles SET comment_repair_result=? WHERE article_id=?",
                         (json.dumps(record,sort_keys=True),article_id))
            result["comment_repair"] = evidence
        return result

    def save_article_with_comments(
        self,
        article_id: str,
        body_markdown: str,
        comments: list,
        *,
        body_capture=None,
        detail_ticker: str | None = None,
        detail_ticker_observed_at=None,
        provider_comments_count=None,
        comment_scan_mode="quick",
        comment_scan_stop_reason=None,
        comment_scan_stable_bottom_rounds=0,
        comment_scan_policy=None,
        capture_comments=True,
        comment_target_revision=None,
        comment_scope_authorization=None,
    ) -> dict:
        """Capture article content, detail ticker evidence, and comments atomically."""
        if type(capture_comments) is not bool or (not capture_comments and comments):
            raise ValueError("sa_article_comment_intent_invalid")
        conn = self._sa_conn()
        try:
            now = store.now_ts()
            conn.execute("BEGIN IMMEDIATE")
            article = conn.execute("SELECT title FROM sa_articles WHERE article_id=?", (article_id,)).fetchone()
            if article is None:
                raise ValueError("sa_article_not_found")
            quality = assess_body(body_markdown, title=article["title"])
            body_saved = quality["status"] == "available"
            capture_json = encode_capture(body_markdown, body_capture) if body_saved else None
            conn.execute(
                "UPDATE sa_articles SET body_markdown = CASE WHEN ? THEN ? ELSE body_markdown END, "
                "detail_fetched_at = CASE WHEN ? THEN ? ELSE detail_fetched_at END, "
                "body_capture_json = CASE WHEN ? THEN ? ELSE body_capture_json END, "
                "detail_ticker = COALESCE(?, detail_ticker), "
                "detail_ticker_observed_at = COALESCE(?, detail_ticker_observed_at), "
                "updated_at = ? WHERE article_id = ?",
                (
                    body_saved,
                    body_markdown,
                    body_saved,
                    now,
                    body_saved,
                    capture_json,
                    detail_ticker,
                    store.canon_ts(detail_ticker_observed_at),
                    now,
                    article_id,
                ),
            )
            conn.execute(
                """UPDATE sa_articles
                SET ticker = CASE
                  WHEN list_ticker IS NOT NULL AND detail_ticker IS NOT NULL
                       AND UPPER(TRIM(list_ticker)) = UPPER(TRIM(detail_ticker))
                    THEN UPPER(TRIM(list_ticker))
                  WHEN list_ticker IS NOT NULL AND detail_ticker IS NULL
                    THEN UPPER(TRIM(list_ticker))
                  WHEN detail_ticker IS NOT NULL AND list_ticker IS NULL
                    THEN UPPER(TRIM(detail_ticker)
                    )
                  ELSE ticker
                END
                WHERE article_id = ?
                """,
                (article_id,),
            )
            scan = self._capture_comment_scan(
                conn,
                article_id,
                comments,
                provider_comments_count=provider_comments_count,
                comment_scan_mode=comment_scan_mode,
                comment_scan_stop_reason=comment_scan_stop_reason,
                comment_scan_stable_bottom_rounds=comment_scan_stable_bottom_rounds,
                comment_scan_policy=comment_scan_policy,
                comment_target_revision=comment_target_revision,
                comment_scope_authorization=comment_scope_authorization,
                article_detail=True,
                now=now,
            ) if capture_comments else {"comments_scope_skipped": True}
            if body_saved:
                self._repair_pick_body_copies(conn, article_id, body_markdown, now)
            conn.commit()
            return {"ok": True, "body_saved": body_saved, "body_quality": quality,
                    "body_references": reference_coverage(body_markdown, capture_json), **scan}
        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            logger.error("save_article_with_comments failed: %s", e)
            raise
        finally:
            conn.close()

    @staticmethod
    def _repair_pick_body_copies(conn, article_id, body, now):
        # Only an existing canonical link authorizes updating a copied report.
        # A matching symbol alone is not an entry-analysis association.
        for row in conn.execute(
            "SELECT p.id, p.detail_report, a.title FROM sa_alpha_picks p "
            "JOIN sa_articles a ON a.article_id=p.canonical_article_id "
            "WHERE p.canonical_article_id=?", (article_id,),
        ).fetchall():
            if assess_body(row["detail_report"], title=row["title"])["status"] != "available":
                conn.execute("UPDATE sa_alpha_picks SET detail_report=?, detail_fetched_at=?, updated_at=? WHERE id=?",
                             (body, now, now, row["id"]))

    def repair_article_body(self, article_id, body_markdown, *, expected_body_sha256,
                            detail_ticker=None, detail_ticker_observed_at=None, body_capture=None):
        """Compare-and-save a failed body capture without touching comment state."""
        conn = self._sa_conn()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute("SELECT title, body_markdown FROM sa_articles WHERE article_id=?", (article_id,)).fetchone()
            if row is None:
                return {"status": "skipped", "reason": "out_of_scope", "body_saved": False}
            if assess_body(row["body_markdown"], title=row["title"])["status"] == "available":
                return {"status": "skipped", "reason": "already_present", "body_saved": False}
            digest = hashlib.sha256((row["body_markdown"] or "").encode("utf-8")).hexdigest()
            if expected_body_sha256 != digest:
                return {"status": "skipped", "reason": "source_changed", "body_saved": False}
            quality = assess_body(body_markdown, title=row["title"])
            if quality["status"] != "available":
                return {"status": "error", "error_code": quality["reason_code"], "body_saved": False,
                        "body_quality": quality}
            capture_json = encode_capture(body_markdown, body_capture)
            now = store.now_ts()
            conn.execute(
                "UPDATE sa_articles SET body_markdown=?, detail_fetched_at=?, body_capture_json=?, "
                "detail_ticker=COALESCE(?,detail_ticker), "
                "detail_ticker_observed_at=COALESCE(?,detail_ticker_observed_at), updated_at=? WHERE article_id=?",
                (body_markdown, now, capture_json, detail_ticker, store.canon_ts(detail_ticker_observed_at), now, article_id),
            )
            self._repair_pick_body_copies(conn, article_id, body_markdown, now)
            conn.commit()
            return {"status": "ok", "body_saved": True, "body_quality": quality,
                    "body_references": reference_coverage(body_markdown, capture_json),
                    "article_id": article_id, "body_sha256": hashlib.sha256(body_markdown.encode("utf-8")).hexdigest()}
        finally:
            conn.close()

    def update_article_comments(
        self,
        article_id: str,
        comments: list,
        *,
        provider_comments_count=None,
        comment_scan_mode="quick",
        comment_scan_stop_reason=None,
        comment_scan_stable_bottom_rounds=0,
        comment_scan_policy=None,
        comment_target_revision=None,
        comment_repair_record=None,
        comment_scope_authorization=None,
    ) -> Dict[str, Any]:
        """Comments-only update (refresh runs). Returns refresh stats."""
        conn = self._sa_conn()
        try:
            now = store.now_ts()
            conn.execute("BEGIN IMMEDIATE")
            result = self._capture_comment_scan(
                conn,
                article_id,
                comments,
                provider_comments_count=provider_comments_count,
                comment_scan_mode=comment_scan_mode,
                comment_scan_stop_reason=comment_scan_stop_reason,
                comment_scan_stable_bottom_rounds=comment_scan_stable_bottom_rounds,
                comment_scan_policy=comment_scan_policy,
                now=now,
                comment_target_revision=comment_target_revision,
                comment_repair_record=comment_repair_record,
                comment_scope_authorization=comment_scope_authorization,
            )
            conn.commit()
            return result
        except Exception as e:
            try:
                conn.rollback()
            except Exception:
                pass
            logger.error("update_article_comments failed: %s", e)
            raise
        finally:
            conn.close()

    def audit_unresolved_symbols(self) -> dict:
        """Compatibility alias for the read-only event-scoped review queue."""
        queue = self.query_sa_article_review_queue(limit=200)
        return {
            "unresolved_symbols": sorted({
                event["symbol"] for event in queue["events"]
            }),
            "resolved_by_fulltext": 0,
            "review_queue": queue,
        }

    def reconcile_sa_articles(
        self,
        *,
        pick_keys=None,
        article_ids=None,
        max_events: int = reconciliation_store.MAX_EVENTS_PER_RECONCILIATION,
        enrichment_limit: int = 4,
    ) -> dict:
        conn = self._sa_conn()
        try:
            lineage_ids = None
            if pick_keys is not None:
                lineage_ids = []
                for symbol, picked_date in pick_keys:
                    symbol_key = str(symbol or "").strip().upper()
                    canonical_date = store.canon_date(picked_date)
                    if not symbol_key or not canonical_date:
                        continue
                    row = conn.execute(
                        "SELECT lineage_id FROM sa_pick_lineages "
                        "WHERE symbol_key=? AND picked_date=?",
                        (symbol_key, canonical_date),
                    ).fetchone()
                    if row is not None:
                        lineage_ids.append(int(row[0]))
            return reconciliation_store.reconcile_events(
                conn,
                lineage_ids=lineage_ids,
                article_ids=article_ids,
                max_events=max_events,
                enrichment_limit=enrichment_limit,
            )
        finally:
            conn.close()

    def query_sa_article_review_queue(self, limit: int = 50) -> dict:
        conn = self._sa_conn()
        try:
            return reconciliation_store.list_review_queue(conn, limit=limit)
        finally:
            conn.close()

    def resolve_sa_reconciliation_event(
        self,
        *,
        symbol: str,
        role: str,
        event_anchor_date: str,
    ) -> dict:
        conn = self._sa_conn()
        try:
            return reconciliation_store.resolve_event(
                conn,
                symbol=symbol,
                role=role,
                event_anchor_date=event_anchor_date,
            )
        finally:
            conn.close()

    def accept_sa_article_link(self, **kwargs) -> dict:
        conn = self._sa_conn()
        try:
            return reconciliation_store.accept_link(conn, **kwargs)
        finally:
            conn.close()

    def reject_sa_article_candidate(self, **kwargs) -> dict:
        conn = self._sa_conn()
        try:
            return reconciliation_store.reject_candidate(conn, **kwargs)
        finally:
            conn.close()

    def preview_sa_legacy_article_links(self, limit: int = 200) -> dict:
        conn = self._sa_conn()
        try:
            return reconciliation_store.preview_legacy_links(conn, limit=limit)
        finally:
            conn.close()

    def query_sa_articles(
        self,
        ticker: str = None,
        keyword: str = None,
        article_type: str = None,
        limit: int = 10,
    ) -> list:
        """Query SA articles with optional filters and FTS keyword search."""
        conditions = []
        params: list = []
        if ticker:
            conditions.append(ARTICLE_TICKER_FILTER)
            params.append(ticker.strip().upper())
        if keyword:
            match = _fts_match(keyword)
            if not match:
                return []
            conditions.append(
                "sa_articles.id IN (SELECT rowid FROM sa_articles_fts "
                "WHERE sa_articles_fts MATCH ?)"
            )
            params.append(match)
        if article_type:
            conditions.append("article_type = ?")
            params.append(article_type)
        where = " AND ".join(conditions) if conditions else "1"
        params.append(int(limit))
        try:
            conn = self._sa_read()
        except sqlite3.Error as e:
            raise RetainedReadFailure("sa_article_associations_unavailable") from e
        except Exception as e:
            logger.error("Failed to query SA articles: %s", e)
            return []
        try:
            conn.execute("BEGIN")
            columns = {row[1] for row in conn.execute("PRAGMA table_info(sa_articles)")}
            scan_columns = ", ".join(
                column if column in columns else f"NULL AS {column}"
                for column in ("comment_backfill_pending", "comment_scan_attempted_at", "comment_scan_stop_reason", "comment_scan_policy", "body_capture_json",
                               "comment_repair_target_revision", "comment_repair_target_count")
            )
            attempted_revision = ("CASE WHEN json_valid(comment_repair_result) THEN "
                "json_extract(comment_repair_result, '$.target.target_revision') END"
                if "comment_repair_result" in columns else "NULL")
            rows = conn.execute(
                ASSOCIATIONS_CTE +
                f"SELECT article_id, url, title, ticker, published_date, "
                f"article_type, comments_count, "
                f"body_markdown, "
                f"detail_fetched_at, comments_fetched_at, comments_count_observed_at, "
                f"provider_comments_count_at_last_scan, comment_recovery_state, "
                f"{scan_columns}, {attempted_revision} AS comment_repair_attempt_revision, "
                f"comment_recovery_started_at, "
                f"comment_recovery_baseline_max_row_id, "
                f"comment_recovery_full_miss_count, comment_recovery_parked_at, "
                f"comment_recovery_last_terminal_at, "
                f"comment_recovery_last_terminal_reason, "
                f"(SELECT COUNT(*) FROM sa_article_comments c "
                f" WHERE c.article_id = sa_articles.article_id) AS stored_comments_count "
                f"FROM sa_articles WHERE {where} "
                f"ORDER BY (published_date IS NULL), published_date DESC "
                f"LIMIT ?",
                tuple(params),
            ).fetchall()
            out = []
            for r in rows:
                d = dict(r)
                body = d.pop("body_markdown")
                d["body_references"] = reference_coverage(body, d.pop("body_capture_json", None))
                d["body_quality"] = assess_body(body, title=d["title"])
                d["has_content"] = d["body_quality"]["status"] == "available"
                out.append(d)
            return attach_associations(conn, out)
        except RetainedReadFailure:
            raise
        except sqlite3.Error as e:
            raise RetainedReadFailure("sa_article_associations_unavailable") from e
        except Exception as e:
            logger.error("Failed to query SA articles: %s", e)
            return []
        finally:
            conn.close()

    def get_sa_article_with_comments(self, article_id: str) -> dict:
        """Return usable retained text and independent ordered comments."""
        try:
            conn = self._sa_read()
        except Exception as e:
            logger.error("Failed to get SA article with comments: %s", e)
            return None
        try:
            conn.execute("BEGIN")
            article = conn.execute(
                "SELECT * FROM sa_articles WHERE article_id = ?",
                (article_id,),
            ).fetchone()
            if not article:
                return None
            from src.sa.comment_structure import ARTICLE_FIELDS, comment_columns_sql, comment_read_row
            from src.sa.comment_time_read import CommentTimeSQL
            event = CommentTimeSQL(conn)
            structure_columns = comment_columns_sql(conn)
            comments = [comment_read_row(r) for r in conn.execute(
                "SELECT comment_id, parent_comment_id, commenter, "
                f"comment_text, upvotes, {event.projection}, {structure_columns} "
                "FROM sa_article_comments WHERE article_id = ? "
                f"ORDER BY ({event.event} IS NULL), {event.event}, comment_id",
                (article_id,),
            ).fetchall()]
            result = dict(article)
            for field in ARTICLE_FIELDS:
                result.pop(field, None)
            result["body_references"] = reference_coverage(result.get("body_markdown"), result.pop("body_capture_json", None))
            result["body_quality"] = assess_body(result.get("body_markdown"), title=result["title"])
            result["body_markdown"] = usable_body(result.get("body_markdown"), title=result["title"]) or None
            attach_associations(conn, [result])
            result["comments"] = comments
            result["raw_data"] = _loads(result.get("raw_data"))
            return result
        except RetainedReadFailure:
            raise
        except Exception as e:
            logger.error("Failed to get SA article with comments: %s", e)
            return None
        finally:
            conn.close()
