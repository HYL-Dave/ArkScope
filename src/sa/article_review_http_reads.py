"""Store-only HTTP helpers. No acquisition, migration, authorization or writes.

The controller owns request admission and private response headers. Selection
rows carry admitted keys, never ticker-derived identities or invented events.
"""

from collections import OrderedDict
from io import BytesIO
from hashlib import sha256
import json
import re
import sqlite3
from threading import RLock

from PIL import Image

from src.sa.article_relationship_owner import HumanAction, _human_rows, _target
from src.sa.article_relationship_projection import relationship_projection
from src.sa.article_review_batches import load_batch_input
from src.sa.article_review_evidence import EventKey, ResearchTarget
from src.sa.article_review_reader import _Evidence, _open, _pagination, _state_checkpoint
from src.sa.article_review_store import read_link_authority
from src.sa.holding_period_store import load_projection
from src.sa_article_reconciliation_store import list_events
from src.tools.retained_read_results import content_id, page_integer, valid_snapshot_id


_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_DIGEST = re.compile(r"[a-f0-9]{64}\Z")
_READ_ERRORS = (ValueError, TypeError, KeyError, OSError, sqlite3.Error)
_BATCH_SNAPSHOTS = OrderedDict()
_BATCH_SNAPSHOT_LOCK = RLock()
_BATCH_SNAPSHOT_LIMIT = 64


class _ReadError(ValueError):
    """Only fixed, non-sensitive reason codes cross the HTTP boundary."""


def _require(condition, code):
    if not condition:
        raise _ReadError(code)


def _json_size(value):
    return len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8"))


def _canonical_target(conn, *, identity_id=None, period_id=None):
    projection = load_projection(conn)
    _require(projection is not None, "review_target_unavailable")
    if period_id is not None:
        _require(type(period_id) is str and _KEY.fullmatch(period_id), "review_target_unavailable")
        period = projection.periods.get(period_id)
        _require(period is not None, "review_target_unavailable")
        _require(identity_id in (None, period["security_key"]), "review_target_unavailable")
        identity_id = period["security_key"]
    try:
        target = ResearchTarget(level="stock", target_key=identity_id, identity_id=identity_id, period_id=period_id)
        _target(conn, target)
    except _READ_ERRORS:
        raise _ReadError("review_target_unavailable") from None
    return target


def read_canonical_target(db_path, *, identity_id=None, period_id=None) -> ResearchTarget:
    """Resolve a supplied canonical stock/period key in the provided DB only.

    This metadata read does not depend on an article/tranche response fitting a
    page, and never resolves a symbol alias or discovers a default database.
    """
    try:
        with _open(db_path) as conn:
            return _canonical_target(conn, identity_id=identity_id, period_id=period_id)
    except _READ_ERRORS:
        raise ValueError("review_target_unavailable") from None


def stock_targets_for_symbol(db_path, symbol):
    """Resolve current and closed holdings using stored identities, not an article title or price feed."""
    from src.sa.holding_period_articles import holding_symbol_groups
    from src.sa.holding_period_reader import stored_projection
    with _open(db_path) as conn:
        projection = stored_projection(conn)
        if projection is None:
            return []
        names = dict(conn.execute("SELECT lineage_id,symbol_key FROM sa_pick_lineages"))
        identities = {key for key, aliases in holding_symbol_groups(projection, names).items()
                      if symbol.upper() in {alias.upper() for alias in aliases}}
        result = []
        for identity in sorted(identities):
            periods = [pid for pid, p in projection.periods.items() if p["security_key"] == identity]
            for period in [None, *sorted(periods)]:
                try:
                    target = _canonical_target(conn, identity_id=identity, period_id=period)
                except _ReadError:
                    continue
                result.append(target.model_dump(mode="json"))
        return result


def _members(projection):
    members, ambiguous = {}, set()
    for pid, period in projection.periods.items():
        for tid in period["tranche_ids"]:
            tranche = projection.tranches[tid]
            for lid in tranche["lineage_ids"]:
                if lid in members:
                    ambiguous.add(lid)
                members[lid] = (pid, tranche)
    return {lid: value for lid, value in members.items() if lid not in ambiguous}


def _targets(conn, projection):
    rows, identities = [], set()
    for pid in sorted(projection.periods):
        try:
            target = _canonical_target(conn, period_id=pid)
        except _ReadError:
            continue
        identities.add(target.identity_id)
        rows.append(dict(target=target.model_dump(mode="json"), scope="period",
            entry_date=projection.periods[pid]["entry_date"], exit_date=projection.periods[pid]["exit_date"],
            source_ref=dict(tool="get_sa_holding_period", period_id=pid, view="tranches")))
    for identity in sorted(identities):
        try:
            target = _canonical_target(conn, identity_id=identity)
        except _ReadError:
            continue
        rows.append(dict(target=target.model_dump(mode="json"), scope="identity",
            source_ref=dict(tool="get_sa_article_research", target=target.model_dump(mode="json"))))
    return rows


def _events(conn, projection):
    members, rows = _members(projection), []
    for event in list_events(conn):
        member = members.get(event["lineage_id"])
        anchor = event["event_anchor_date"]
        if member is None or not anchor or event["reason_code"] in {"holding_exit_unconfirmed", "missing_event_anchor"}:
            continue
        pid, tranche = member
        period = projection.periods[pid]
        from src.sa.portfolio_action_roles import portfolio_action
        action = portfolio_action(period, tranche, anchor, role=event["role"])
        if action is None or event["role"] != action[0]:
            continue
        try:
            target = _canonical_target(conn, period_id=pid)
        except _ReadError:
            continue
        key = EventKey(lineage_id=event["lineage_id"], period_id=pid,
                       role=event["role"], event_anchor_date=anchor)
        rows.append(dict(event_id=key.event_id, event_key=key.model_dump(mode="json"), subtype=action[1],
            target=target.model_dump(mode="json"), symbol=event["symbol"], company=event["company"],
            source_ref=dict(tool="get_sa_holding_period", period_id=pid, view="timeline")))
    return rows


def _articles(conn):
    return {str(r["article_id"]): dict(article_id=str(r["article_id"]), title=r["title"] or "",
        published_at=r["published_date"], article_type=r["article_type"],
        source_ref=dict(tool="get_sa_article_detail", article_id=str(r["article_id"])))
        for r in conn.execute("SELECT article_id,title,published_date,article_type FROM sa_articles "
                              "ORDER BY published_date DESC,article_id")}


def _links(conn, projection):
    authority = relationship_projection(conn, projection=projection)
    members, articles = _members(projection), _articles(conn)
    stock, background = [], []
    for link in authority["stock_links"].values():
        member = members.get(link["lineage_id"])
        if member is None:
            continue
        try:
            target = _canonical_target(conn, period_id=member[0])
        except _ReadError:
            continue
        stock.append(dict(**articles[str(link["article_id"])], link_id=link["link_id"],
            target=target.model_dump(mode="json"), lineage_id=link["lineage_id"], role=link["role"],
            event_anchor_date=link["event_anchor_date"], subtype=link["update_subtype"],
            source=link["effective_source"], human_protected=link["human_protected"],
            model_decision_id=link["model_decision_id"], human_decision_id=link["human_decision_id"]))
    for relation in authority["background_relations"]:
        target = ResearchTarget(**{k: relation[k] for k in ("level", "target_key", "identity_id", "period_id")})
        background.append(dict(**articles[str(relation["article_id"])], relation_id=relation["relation_id"],
            target=target.model_dump(mode="json"), tier=relation["tier"],
            source="llm" if relation["model_decision_id"] else "user",
            human_protected=relation["human_decision_id"] is not None,
            model_decision_id=relation["model_decision_id"], human_decision_id=relation["human_decision_id"]))
    return stock, background


def _mark_history(conn, mode, rows):
    from src.sa.article_review_fingerprints import unit_id_for

    # Only retained dispatch rows, not a queued parent or an inference inferred from a link.
    stage = "dossier" if mode == "articles" else "comparison"
    latest = dict(conn.execute("""
        SELECT unit_id,state FROM (
          SELECT u.unit_id,u.state,row_number() OVER (
            PARTITION BY u.unit_id ORDER BY b.created_at DESC,b.rowid DESC) AS sequence
          FROM sa_article_review_units u JOIN sa_article_review_batches b USING(batch_id)
          WHERE u.stage=? AND u.dispatch_id IS NOT NULL)
        WHERE sequence=1""", (stage,)))
    for row in rows:
        if mode == "articles":
            uid = sha256(("dossier:" + row["article_id"]).encode()).hexdigest()
        elif mode == "events":
            uid = row["event_id"]
        elif "link_id" in row:
            uid = unit_id_for("stock_link", str(row["link_id"]))
        else:
            uid = unit_id_for("background_relation", row["relation_id"])
        state = latest.get(uid)
        row["history_status"] = ("no_record" if state is None else
            "has_result" if state in ("applied", "validated", "reused") else "check_attempt")


def read_selection(store, mode, q=None, offset=0, limit=5, snapshot_id=None, *, identity_id=None, period_id=None,
                   history=None, workspace=False) -> dict:
    """Bounded selector pages; background never enters stock/event rows.

    Links mode has independent stock and background pagination at the supplied
    offset. Continue while either pagination reports more rows. No body text or
    relationship evidence is silently truncated to make a selection page fit.
    """
    prefix = "review_selection_"
    try:
        _require(mode in ("events", "articles", "links", "targets") and page_integer(offset)
            and page_integer(limit, minimum=1) and limit <= (100 if workspace else 20) and valid_snapshot_id(snapshot_id)
            and (q is None or type(q) is str and len(q) <= 200)
            and (history is None or mode != "targets" and history in {"all", "no_record", "has_result", "check_attempt"}),
            prefix + "parameters_invalid")
        _require(not offset or snapshot_id is not None, prefix + "snapshot_required")
        with store._connection() as conn:
            projection = load_projection(conn)
            _require(projection is not None, prefix + "target_unavailable")
            if identity_id is not None or period_id is not None:
                try:
                    selected = _canonical_target(conn, identity_id=identity_id, period_id=period_id)
                except _ReadError:
                    raise _ReadError(prefix + "target_unavailable") from None
                identity_id = selected.identity_id
            background = []
            if mode == "links":
                rows, background = _links(conn, projection)
            elif mode == "events":
                rows = _events(conn, projection)
            elif mode == "targets":
                rows = _targets(conn, projection)
            else:
                rows = list(_articles(conn).values())
            query = q.casefold().strip() if q else ""

            def matches(row):
                target = row.get("target")
                if target and (identity_id is not None and target["identity_id"] != identity_id
                               or period_id is not None and target["period_id"] != period_id):
                    return False
                return not query or query in json.dumps(row, ensure_ascii=False).casefold()

            rows, background = [r for r in rows if matches(r)], [r for r in background if matches(r)]
            if history is not None:
                _mark_history(conn, mode, [*rows, *background])
                if history != "all":
                    rows, background = ([r for r in group if r["history_status"] == history]
                                        for group in (rows, background))
            snapshot = content_id(["review-selection-v1", store.identity.model_dump(mode="json"),
                                   mode, q, identity_id, period_id, history, rows, background])
            _require(snapshot_id is None or snapshot_id == snapshot, prefix + "snapshot_changed")
            result = dict(status="ok", provider="seeking_alpha", retrieval="stored", mode=mode,
                snapshot_id=snapshot, rows=rows[offset:offset + limit], pagination=_pagination(len(rows), offset, limit))
            if mode == "links":
                result.update(background_relations=background[offset:offset + limit],
                              background_pagination=_pagination(len(background), offset, limit))
            if _json_size(result) > (512_000 if workspace else 8000):
                return dict(status="unavailable", provider="seeking_alpha", retrieval="stored",
                    error_code="sa_article_review_selection_page_too_large", snapshot_id=snapshot,
                    required_action="retry_same_snapshot_with_smaller_page")
            return result
    except _ReadError:
        raise
    except _READ_ERRORS:
        raise ValueError(prefix + "unavailable") from None


def _resolve_human_action(conn, action, before, projection):
    """Fill factual bindings from the explicit selection, never choose a link."""
    if action.review_source is not None or action.kind == "link_event_article":
        from src.sa.article_relationship_owner import _check_review_source, _empty_event_slot
        try:
            if action.review_source is not None:
                _check_review_source(conn, action, before["stock_links"], projection)
            if action.kind == "link_event_article":
                _empty_event_slot(conn, action, projection)
        except ValueError as exc:
            if str(exc) in {"relationship_review_article_changed", "relationship_event_article_protected",
                            "relationship_stale_human_before_image", "relationship_link_slot_occupied"}:
                raise _ReadError(str(exc)) from None
            raise
    stock, background = before["stock_links"], before["background_relations"]
    references, changes = set(), {}
    for row in stock:
        authority = read_link_authority(conn, link_id=row["link_id"])
        references.update(value for value in (authority.model_decision_id, authority.human_decision_id) if value)
    for row in background:
        references.update(value for value in (row["model_decision_id"], row["human_decision_id"]) if value)
    _require(set(action.selected_decision_ids) <= references, "review_human_preview_stale_provenance")
    changes["selected_decision_ids"] = sorted(references)
    if stock and action.kind in {"set_focus", "clear_focus_override", "reject_relationship", "replace_link", "accept_proposal"}:
        _require(len(stock) == 1, "review_human_preview_single_stock_required")
        row = stock[0]
        _require(action.role in (None, row["role"]), "review_human_preview_role_mismatch")
        changes["role"] = row["role"]
        if action.kind in {"reject_relationship", "replace_link", "accept_proposal"}:
            _require(action.target.period_id is not None, "review_human_preview_period_required")
            period = projection.periods[action.target.period_id]
            tranches = [projection.tranches[tid] for tid in period["tranche_ids"]
                        if row["lineage_id"] in projection.tranches[tid]["lineage_ids"]]
            from src.sa.portfolio_action_roles import portfolio_action
            factual = portfolio_action(period, tranches[0], row["event_anchor_date"], role=row["role"]) if len(tranches) == 1 else None
            if row["role"] is None:
                subtype, event_id = None, None
            elif row["role"] == "update" and factual is None:
                subtype, event_id = "thesis_update", None
            else:
                subtype = factual[1] if factual else ("addition" if row["role"] == "entry" else "full_exit")
                event_id = EventKey(lineage_id=row["lineage_id"], period_id=action.target.period_id,
                    role=row["role"], event_anchor_date=row["event_anchor_date"]).event_id
            _require(action.subtype in (None, subtype) and action.event_id in (None, event_id),
                     "review_human_preview_event_mismatch")
            changes.update(subtype=subtype, event_id=event_id, lineage_id=row["lineage_id"], event_anchor_date=row["event_anchor_date"])
    if action.kind == "set_focus" and action.article_id is not None:
        from src.sa.article_link_schema import FOCUS_SLOTS
        _require(action.focus_slot in FOCUS_SLOTS, "relationship_focus_slot_required")
        roles = {"entry"} if action.focus_slot == "entry_main" else {"exit"} if action.focus_slot == "exit_main" else {None, "entry", "exit", "update"}
        _require(any(r["article_id"] == action.article_id and r["role"] in roles for r in stock),
                 "review_human_preview_selected_focus_required")
    return HumanAction.model_validate_json(json.dumps({**action.model_dump(mode="json"), **changes})).model_dump(mode="json")


def read_human_before(store, action: HumanAction, *, resolve_action=False) -> dict:
    """Return exact before-images; UI preview can add factual action bindings."""
    try:
        _require(isinstance(action, HumanAction), "review_human_before_parameters_invalid")
        action = HumanAction.model_validate_json(action.model_dump_json())
        with store._connection() as conn:
            try:
                projection = _target(conn, action.target)
            except _READ_ERRORS:
                raise _ReadError("review_human_before_target_unavailable") from None
            result = _human_rows(conn, action).model_dump(mode="json")
            if resolve_action:
                result = dict(action=_resolve_human_action(conn, action, result, projection), before=result)
            _require(_json_size(result) <= 8000, "review_human_before_page_too_large")
            return result
    except _ReadError:
        raise
    except _READ_ERRORS:
        raise ValueError("review_human_before_unavailable") from None


def _batch_snapshot(store, rows, catalog, snapshot_id):
    # Retain immutable serialized rows, scoped to the validated store/catalog.
    # Eviction or process restart requires a fresh first page if state changed.
    scope = content_id([str(store.db_path), str(store.assets.root),
                        store.identity.model_dump(mode="json"), catalog])
    snapshot = content_id(["review-batches-v2", scope, rows])
    with _BATCH_SNAPSHOT_LOCK:
        if snapshot_id is not None:
            retained = _BATCH_SNAPSHOTS.get((scope, snapshot_id))
            if retained is not None:
                _BATCH_SNAPSHOTS.move_to_end((scope, snapshot_id))
                return snapshot_id, json.loads(retained)
            _require(snapshot_id == snapshot, "review_batches_snapshot_changed")
        _BATCH_SNAPSHOTS[(scope, snapshot)] = json.dumps(rows, ensure_ascii=False)
        _BATCH_SNAPSHOTS.move_to_end((scope, snapshot))
        while len(_BATCH_SNAPSHOTS) > _BATCH_SNAPSHOT_LIMIT:
            _BATCH_SNAPSHOTS.popitem(last=False)
    return snapshot, rows


def read_batches(store, offset=0, limit=5, snapshot_id=None) -> dict:
    """Reopen roots with pinned execution rows; always revalidate live roots."""
    prefix = "review_batches_"
    try:
        _require(page_integer(offset) and page_integer(limit, minimum=1) and limit <= 20
                 and valid_snapshot_id(snapshot_id), prefix + "parameters_invalid")
        _require(not offset or snapshot_id is not None, prefix + "snapshot_required")
        with store._connection() as conn:
            rows, catalog = [], []
            for batch in conn.execute("SELECT * FROM sa_article_review_batches ORDER BY created_at DESC,batch_id DESC"):
                if json.loads(batch["authorization_json"]).get("operation") != "start_review":
                    continue
                try:
                    load_batch_input(store, batch["batch_id"])
                except ValueError as exc:
                    if str(exc) == "review_root_manifest_invalid":
                        continue
                    raise
                catalog.append({key: batch[key] for key in (
                    "batch_id", "request_id", "authorization_json", "manifest_sha256", "created_at", "expires_at")})
                state, _ = _state_checkpoint(conn, batch["batch_id"])
                rows.append(dict(batch_id=batch["batch_id"], created_at=batch["created_at"],
                    state="running" if state.get("running") else state.get("state", batch["state"]),
                    source_ref=dict(tool="get_sa_article_review", batch_id=batch["batch_id"])))
            snapshot, rows = _batch_snapshot(store, rows, catalog, snapshot_id)
            result = dict(status="ok", provider="seeking_alpha", retrieval="stored", snapshot_id=snapshot,
                rows=rows[offset:offset + limit], pagination=_pagination(len(rows), offset, limit))
            if _json_size(result) > 8000:
                return dict(status="unavailable", provider="seeking_alpha", retrieval="stored",
                    error_code="sa_article_review_batches_page_too_large", snapshot_id=snapshot,
                    required_action="retry_same_snapshot_with_smaller_page")
            return result
    except _ReadError:
        raise
    except _READ_ERRORS:
        raise ValueError(prefix + "unavailable") from None


def read_asset_png(store, digest, decision_id) -> bytes:
    """Encode only referenced, hash-verified retained RGBA; never decode a URL."""
    try:
        _require(type(digest) is str and _DIGEST.fullmatch(digest)
            and type(decision_id) is str and _KEY.fullmatch(decision_id), "review_asset_parameters_invalid")
        with store._connection() as conn:
            evidence = _Evidence(conn, assets=store.assets)
            rows, _, refs = evidence.evidence(decision_id)
            images = [r for r in rows if r["kind"] == "image" and r["decoded_pixel_sha256"] == digest]
            _require(bool(images) and refs.get(digest, {}).get("kind") == "image", "review_asset_unavailable")
            geometry = {(r["width"], r["height"], r["pixel_format"]) for r in images}
            _require(len(geometry) == 1, "review_asset_unavailable")
            width, height, mode = geometry.pop()
            _require(mode == "RGBA" and type(width) is int and type(height) is int
                and width > 0 and height > 0 and width * height <= 40_000_000, "review_asset_unavailable")
            pixels = evidence.blob(refs, digest)
            _require(len(pixels) == width * height * 4, "review_asset_unavailable")
        with Image.frombytes("RGBA", (width, height), pixels) as image, BytesIO() as output:
            image.save(output, format="PNG")
            return output.getvalue()
    except _ReadError:
        raise
    except _READ_ERRORS:
        raise ValueError("review_asset_unavailable") from None
