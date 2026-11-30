"""Versioned, immutable local review inputs. This module never acquires or writes.

The caller supplies one open read transaction. v12 is accepted only with the
explicit historical-fixture flag; this is not migration or write authority.
Owner rows retain lossless JSON before-images so later owner tasks can consume
their complete state without introducing a second schema/writer here.
"""

from __future__ import annotations

from datetime import date, datetime
import hashlib
import json
import re
import sqlite3
from typing import Annotated, Literal

from markdown_it import MarkdownIt
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, TypeAdapter, field_validator, model_validator

from src.sa.article_body_capture import reference_coverage
from src.sa.article_body_quality import assess_body, usable_body
from src.sa.holding_period_store import load_projection
from src.sa_article_reconciliation_store import list_events, review_candidate_rows


OpaqueKey = Annotated[str, StringConstraints(strict=True, pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]
# Existing admitted security keys use the tracking owner's symbol domain, not paths.
IdentityKey = Annotated[str, StringConstraints(strict=True, pattern=r"^[A-Z][A-Z0-9]*(?:[ .-][A-Z0-9]+)*$")]
PositiveInt = Annotated[int, Field(strict=True, gt=0)]
Role = Literal["entry", "exit", "update"]
_MARKDOWN = MarkdownIt("commonmark")


def _json(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)


def _invalid_constant(value):
    raise ValueError("non-finite JSON: " + value)


def _load_json(value):
    result = json.loads(value, parse_constant=_invalid_constant)
    _json(result)  # Also rejects overflow such as 1e999.
    return result


def _digest(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


class ReviewRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    schema_version: Literal[1] = 1


class ResearchTarget(ReviewRecord):
    level: Literal["stock", "sector", "portfolio", "market"]
    target_key: OpaqueKey | IdentityKey
    identity_id: IdentityKey | None = None
    period_id: OpaqueKey | None = None

    @model_validator(mode="after")
    def compatible_shape(self):
        if self.level == "stock":
            if self.identity_id is None:
                raise ValueError("stock target requires identity")
        else:
            TypeAdapter(OpaqueKey).validate_python(self.target_key)
            if self.identity_id is not None or self.period_id is not None:
                raise ValueError("non-stock target cannot carry stock identity or period")
        return self


class EventKey(ReviewRecord):
    lineage_id: PositiveInt
    period_id: OpaqueKey
    role: Role
    event_anchor_date: str

    @field_validator("event_anchor_date")
    @classmethod
    def calendar_day(cls, value):
        if date.fromisoformat(value).isoformat() != value:
            raise ValueError("event anchor requires a canonical calendar date")
        return value

    @property
    def event_id(self):
        return _digest(["sa-review-event-v1", self.lineage_id, self.period_id, self.role, self.event_anchor_date])


class ReviewScope(ReviewRecord):
    mode: Literal["events", "articles", "links"]
    event_keys: tuple[EventKey, ...] = ()
    article_ids: tuple[OpaqueKey, ...] = ()
    link_ids: tuple[OpaqueKey, ...] = ()
    background_relation_ids: tuple[OpaqueKey, ...] = ()
    targets: tuple[ResearchTarget, ...] = ()
    max_decision_units: Annotated[int, Field(strict=True, ge=1, le=100)] = 100
    max_articles: Annotated[int, Field(strict=True, ge=1, le=100)] = 100
    candidate_limit: Annotated[int, Field(strict=True, ge=1, le=20)] = 20
    allow_v12_fixture_state: bool = False

    @model_validator(mode="after")
    def bounded_selection(self):
        selections = (self.event_keys, self.article_ids, self.link_ids, self.background_relation_ids)
        if any(len(set(values)) != len(values) for values in selections):
            raise ValueError("duplicate review selection")
        if len(set(self.targets)) != len(self.targets) or len(self.targets) > 100:
            raise ValueError("invalid review targets")
        if len(self.article_ids) > self.max_articles:
            raise ValueError("sa_review_article_bound")
        units = sum(len(values) for values in selections)
        if not units or units > self.max_decision_units:
            raise ValueError("sa_review_decision_unit_bound")
        if (self.mode == "events" and not self.event_keys
                or self.mode == "articles" and not self.article_ids
                or self.mode == "links" and not (self.link_ids or self.background_relation_ids)):
            raise ValueError("review mode requires explicit selection")
        return self


class RowSnapshot(ReviewRecord):
    """Lossless immutable source record; data returns a caller-owned dictionary."""
    table: str
    key: OpaqueKey
    data_json: str

    @field_validator("data_json")
    @classmethod
    def object_json(cls, value):
        data = _load_json(value)
        if not isinstance(data, dict):
            raise ValueError("row snapshot requires a JSON object")
        return _json(data)

    @property
    def data(self):
        return _load_json(self.data_json)


class Coverage(ReviewRecord):
    complete: bool
    gaps: tuple[str, ...] = ()


class BodyCoverage(ReviewRecord):
    status: Literal["available", "not_captured", "unusable"]
    reason_code: str | None
    assessment_version: int
    completeness: Literal["not_verified"]


class ReferenceCoverage(Coverage):
    status: str
    image_storage: str
    observation_json: str

    @field_validator("observation_json")
    @classmethod
    def valid_json(cls, value):
        return _json(_load_json(value))


class ParagraphRef(ReviewRecord):
    id: OpaqueKey
    start: Annotated[int, Field(ge=0)]
    end: Annotated[int, Field(ge=0)]
    text: str


class ImageRef(ReviewRecord):
    id: OpaqueKey
    url: str
    caption: str
    paragraph_ids: tuple[OpaqueKey, ...]


class ArticleInput(ReviewRecord):
    article_id: OpaqueKey
    url: str
    body: str
    body_sha256: OpaqueKey
    title: str
    article_type: str | None
    ticker: str | None
    list_ticker: str | None
    detail_ticker: str | None
    author: str | None
    publication_value: str | None
    publication_precision: Literal["date", "timestamp", "unknown"]
    paragraphs: tuple[ParagraphRef, ...]
    images: tuple[ImageRef, ...]
    body_coverage: BodyCoverage
    reference_coverage: ReferenceCoverage
    comment_gaps: tuple[str, ...]


class LineageSymbol(ReviewRecord):
    lineage_id: PositiveInt
    symbol: str


class IdentityInput(ReviewRecord):
    identity_id: IdentityKey
    lineage_ids: tuple[PositiveInt, ...]
    symbols: tuple[str, ...]
    lineage_symbols: tuple[LineageSymbol, ...]

    @model_validator(mode="after")
    def consistent_lineage_symbols(self):
        ids = tuple(binding.lineage_id for binding in self.lineage_symbols)
        if ids != tuple(sorted(set(ids))) or ids != self.lineage_ids:
            raise ValueError("identity requires one ordered symbol binding per lineage")
        if self.symbols != tuple(sorted({binding.symbol for binding in self.lineage_symbols})):
            raise ValueError("identity symbol summary disagrees with lineage bindings")
        return self


class PeriodInput(ReviewRecord):
    period_id: OpaqueKey
    identity_id: IdentityKey
    facts: RowSnapshot
    tranches: tuple[RowSnapshot, ...]
    uncertainties: tuple[RowSnapshot, ...]


class EventInput(ReviewRecord):
    event_id: OpaqueKey
    key: EventKey
    symbol: str
    company: str
    reason_code: str | None
    canonical_article_ids: tuple[OpaqueKey, ...]
    candidate_article_ids: tuple[OpaqueKey, ...]
    candidate_count: Annotated[int, Field(ge=0)]
    coverage: Coverage


class StockLinkInput(ReviewRecord):
    link_id: OpaqueKey
    article_id: OpaqueKey
    lineage_id: PositiveInt
    period_id: OpaqueKey | None
    role: Role | None
    source: Literal["auto", "user", "llm"]
    human_protected: bool
    before_image: RowSnapshot
    provenance: RowSnapshot | None


class FrozenReviewInput(ReviewRecord):
    profile_id: OpaqueKey
    source_store_id: OpaqueKey
    source_schema_version: int
    owner_state: Literal["v12_fixture_empty", "installed"]
    scope: ReviewScope
    identities: tuple[IdentityInput, ...]
    periods: tuple[PeriodInput, ...]
    events: tuple[EventInput, ...]
    articles: tuple[ArticleInput, ...]
    stock_links: tuple[StockLinkInput, ...]
    background_relations: tuple[RowSnapshot, ...]
    rejections: tuple[RowSnapshot, ...]
    suppressions: tuple[RowSnapshot, ...]
    overrides: tuple[RowSnapshot, ...]
    owner_decisions: tuple[RowSnapshot, ...]
    selected_before_images: tuple[RowSnapshot, ...]


def _row(table, key, value):
    data = dict(value)
    for name, cell in data.items():
        if cell is not None and (name.endswith("_json") or name == "evidence_codes"):
            _load_json(cell)
    return RowSnapshot(table=table, key=str(key), data_json=_json(data))


def _publication_precision(value):
    if not value:
        return "unknown"
    try:
        if len(value) == 10 and date.fromisoformat(value).isoformat() == value:
            return "date"
        timestamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if timestamp.tzinfo is not None and timestamp.utcoffset() is not None:
            return "timestamp"
    except ValueError:
        pass
    return "unknown"


def review_article_identity(article):
    return _digest(["sa-review-event-article-v1", article.article_id, article.title, article.url,
                    article.publication_value, article.publication_precision, article.body_sha256])


def _article(row):
    title = row["title"] or ""
    body = usable_body(row["body_markdown"], title=title)
    body_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()
    tokens = _MARKDOWN.parse(body)
    # Markdown normalizes CR/LF, not Python's other Unicode line separators.
    offsets = [0, *(match.end() for match in re.finditer(r"\r\n?|\n", body))]
    if offsets[-1] != len(body):
        offsets.append(len(body))
    paragraphs, images = [], []
    image_tokens = []
    links = 0
    for token in tokens:
        if token.type != "inline" or token.map is None:
            continue
        start, end = offsets[token.map[0]], offsets[token.map[1]]
        pid = _digest(["paragraph-v1", row["article_id"], body_hash, start, end])
        paragraphs.append(ParagraphRef(id=pid, start=start, end=end, text=body[start:end]))
        for child in token.children or ():
            if child.type == "image":
                image_tokens.append((len(paragraphs) - 1, child))
            elif child.type == "link_open":
                links += 1
    for index, (position, token) in enumerate(image_tokens):
        neighbors = paragraphs[max(0, position - 1):position + 2]
        images.append(ImageRef(id=_digest(["image-v1", row["article_id"], body_hash, index]),
            url=token.attrGet("src") or "", caption=token.content,
            paragraph_ids=tuple(p.id for p in neighbors)))
    observed = reference_coverage(row["body_markdown"], row["body_capture_json"])
    gaps = []
    if observed["status"] in {"not_recorded", "unavailable"}:
        gaps.append("reference_capture_" + observed["status"])
    for kind, count in (("images", len(images)), ("links", links)):
        if kind in observed:
            if observed[kind]["retained"] != count:
                gaps.append("image_count_mismatch" if kind == "images" else "link_count_mismatch")
            if observed[kind]["retained"] < observed[kind]["observed"]:
                gaps.append(kind + "_not_retained")
    if observed.get("unsupported_embeds") or any(t.type in {"html_block"} for t in tokens) or any(
            t.type == "inline" and ("[Embedded visual or media not captured]" in t.content
                or any(c.type == "html_inline" for c in t.children or ())) for t in tokens):
        gaps.append("unsupported_embeds")
    if images:
        gaps.append("image_pixels_not_read")
    comments = ["comments_not_included"]
    if row["comment_backfill_pending"] or row["comment_recovery_state"] != "repaired":
        comments.append("comment_capture_incomplete")
    return ArticleInput(article_id=row["article_id"], url=row["url"], title=title,
        body=body, body_sha256=body_hash, article_type=row["article_type"], ticker=row["ticker"],
        list_ticker=row["list_ticker"], detail_ticker=row["detail_ticker"], author=row["author"],
        publication_value=row["published_date"], publication_precision=_publication_precision(row["published_date"]),
        paragraphs=tuple(paragraphs), images=tuple(images),
        body_coverage=BodyCoverage(**assess_body(row["body_markdown"], title=title)),
        reference_coverage=ReferenceCoverage(complete=not gaps, gaps=tuple(gaps),
            status=observed["status"], image_storage=observed["image_storage"], observation_json=_json(observed)),
        comment_gaps=tuple(comments))


# Read-side contracts only. Task 5 owns installation and durable column layouts.
_OWNER_KEYS = {
    "sa_article_link_provenance": "link_id",
    "sa_article_background_relations": "relation_id",
    "sa_article_review_suppressions": "suppression_id",
    "sa_article_focus_overrides": "period_id",
    "sa_article_review_decisions": "decision_id",
}


def _owner_rows(conn, scope, profile_id, source_store_id):
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    required = set(_OWNER_KEYS) | {"sa_article_review_identity"}
    owner_tables_present = required.intersection(tables) or any(t.startswith("sa_article_review_") for t in tables)
    if version == 12 and scope.allow_v12_fixture_state and not owner_tables_present:
        return version, "v12_fixture_empty", {table: [] for table in _OWNER_KEYS}
    if version not in (13, 14) or not required.issubset(tables):
        raise ValueError("sa_review_owner_state_unavailable")
    try:
        identities = conn.execute("SELECT profile_id,source_store_id FROM sa_article_review_identity").fetchall()
        if len(identities) != 1 or tuple(identities[0]) != (profile_id, source_store_id):
            raise ValueError("sa_review_owner_state_binding_mismatch")
        rows = {table: [dict(row) for row in conn.execute(f'SELECT * FROM "{table}" ORDER BY "{key}"')]
                for table, key in _OWNER_KEYS.items()}
        required_columns = {
            "sa_article_link_provenance": {"link_id", "model_decision_id", "human_decision_id"},
            "sa_article_background_relations": {"relation_id", "article_id", "level", "target_key", "identity_id", "period_id",
                "tier", "model_decision_id", "human_decision_id", "source_version_sha256", "revoked_at"},
            "sa_article_review_suppressions": {"suppression_id", "scope", "article_id", "level", "target_key", "identity_id",
                "period_id", "kind", "role", "subtype", "event_id", "source_version_sha256", "blocks_stock_promotion",
                "actor", "decision_id", "released_at"},
            "sa_article_focus_overrides": {"period_id", "article_id", "actor", "revision", "released_at"},
            "sa_article_review_decisions": {"decision_id", "unit_id", "decision_key", "schema_version", "origin",
                "output_json", "output_sha256", "logical_action_sha256", "human_accepted_at", "supersedes_decision_id", "revoked_at"},
        }
        for table, columns in required_columns.items():
            if not columns.issubset({r[1] for r in conn.execute(f'PRAGMA table_info("{table}")')}):
                raise ValueError("sa_review_owner_state_incomplete")
    except sqlite3.Error as exc:
        raise ValueError("sa_review_owner_state_incomplete") from exc
    return version, "installed", rows


def _validate_target(target, projection):
    if target.level != "stock":
        return
    uncertain_lids = {lid for item in projection.uncertainties for lid in item["lineage_ids"]}
    matching = [p for p in projection.periods.values() if p["security_key"] == target.identity_id
                and (target.period_id is None or p["period_id"] == target.period_id)]
    if not matching or any(p["state"] == "uncertain" or any(
            lid in uncertain_lids for tid in p["tranche_ids"]
            for lid in projection.tranches[tid]["lineage_ids"]) for p in matching):
        raise ValueError("sa_review_target_not_admitted")


def freeze_review_input(conn: sqlite3.Connection, *, scope: ReviewScope,
                        profile_id: str, source_store_id: str) -> FrozenReviewInput:
    """Freeze explicitly selected evidence without owning/ending the transaction."""
    if not conn.in_transaction:
        raise ValueError("sa_review_read_transaction_required")
    # Revalidate even model_copy/model_construct inputs at this trust boundary.
    scope = ReviewScope.model_validate(scope.model_dump())
    ResearchTarget(level="portfolio", target_key=profile_id)
    ResearchTarget(level="portfolio", target_key=source_store_id)
    version, owner_state, owner = _owner_rows(conn, scope, profile_id, source_store_id)
    projection = load_projection(conn)
    if projection is None:
        raise ValueError("sa_review_admitted_projection_required")
    members = {lid: pid for pid, period in projection.periods.items()
               for tid in period["tranche_ids"] for lid in projection.tranches[tid]["lineage_ids"]}
    tranches_by_lineage = {lid: tranche for tranche in projection.tranches.values() for lid in tranche["lineage_ids"]}
    uncertain = {lid for item in projection.uncertainties for lid in item["lineage_ids"]}
    for target in scope.targets:
        _validate_target(target, projection)
    admitted_events = {}
    for event in list_events(conn):
        lid = event["lineage_id"]
        if lid not in members or lid in uncertain or not event["event_anchor_date"]:
            continue
        if event["reason_code"] in {"holding_exit_unconfirmed", "missing_event_anchor"}:
            continue
        tranche, period = tranches_by_lineage[lid], projection.periods[members[lid]]
        anchor = event["event_anchor_date"]
        from src.sa.portfolio_action_roles import portfolio_action
        action = portfolio_action(period, tranche, anchor, role=event["role"])
        if action is None or event["role"] != action[0]:
            continue
        key = EventKey(lineage_id=lid, period_id=members[lid], role=event["role"],
                       event_anchor_date=event["event_anchor_date"])
        admitted_events[key] = event
    if any(key not in admitted_events for key in scope.event_keys):
        raise ValueError("sa_review_event_not_admitted")
    all_links = [dict(r) for r in conn.execute("SELECT * FROM sa_pick_article_links ORDER BY link_id")]
    by_link = {str(r["link_id"]): r for r in all_links}
    backgrounds = owner["sa_article_background_relations"]
    by_background = {str(r["relation_id"]): r for r in backgrounds}
    if any(key not in by_link for key in scope.link_ids) or any(key not in by_background for key in scope.background_relation_ids):
        raise ValueError("sa_review_selected_relation_not_found")
    article_ids = set(scope.article_ids)
    selected = []
    for keys, rows, table in ((scope.link_ids, by_link, "sa_pick_article_links"),
                              (scope.background_relation_ids, by_background, "sa_article_background_relations")):
        for key in keys:
            article_ids.add(str(rows[key]["article_id"]))
            selected.append(_row(table, key, rows[key]))
    events = []
    for key in scope.event_keys:
        event = admitted_events[key]
        # The predicate consumes a set of non-null pointers, not pick-row metadata.
        canonical_ids = tuple(row[0] for row in conn.execute(
            "SELECT DISTINCT canonical_article_id FROM sa_alpha_picks "
            "WHERE lineage_id=? AND canonical_article_id IS NOT NULL ORDER BY canonical_article_id",
            (key.lineage_id,)))
        candidates, count = review_candidate_rows(conn, event, limit=scope.candidate_limit)
        ids = tuple(str(row["article_id"]) for row in candidates)
        article_ids.update(ids)
        complete = count == len(candidates)
        events.append(EventInput(event_id=key.event_id, key=key, symbol=event["symbol"], company=event["company"],
            reason_code=event["reason_code"], canonical_article_ids=canonical_ids,
            candidate_article_ids=ids, candidate_count=count,
            coverage=Coverage(complete=complete, gaps=() if complete else ("candidate_overflow",))))
    if len(article_ids) > scope.max_articles:
        raise ValueError("sa_review_article_bound")
    articles = []
    for aid in sorted(article_ids):
        row = conn.execute("SELECT * FROM sa_articles WHERE article_id=?", (aid,)).fetchone()
        if row is None:
            raise ValueError("sa_review_article_not_found")
        articles.append(_article(row))
    pids = {key.period_id for key in scope.event_keys} | {t.period_id for t in scope.targets if t.period_id}
    pids.update(pid for pid, period in projection.periods.items()
                if any(t.level == "stock" and t.identity_id == period["security_key"] and t.period_id is None for t in scope.targets))
    # Retain background target facts as context, never as new stock membership.
    for row in backgrounds:
        if row["revoked_at"] is not None:
            continue
        if str(row["article_id"]) not in article_ids and not any(
                (row["level"], row["target_key"]) == (t.level, t.target_key) for t in scope.targets):
            continue
        target = ResearchTarget(**{key: row[key] for key in ("level", "target_key", "identity_id", "period_id")})
        _validate_target(target, projection)
        if target.level == "stock":
            pids.update(pid for pid, period in projection.periods.items()
                if period["security_key"] == target.identity_id and (target.period_id is None or target.period_id == pid))
    pids.update(members[r["lineage_id"]] for r in all_links
                if (str(r["article_id"]) in article_ids or str(r["link_id"]) in scope.link_ids) and r["lineage_id"] in members)
    lids = {lid for lid, pid in members.items() if pid in pids}
    links = [r for r in all_links if r["lineage_id"] in lids or str(r["article_id"]) in article_ids]
    provenance = {str(r["link_id"]): r for r in owner["sa_article_link_provenance"]}
    stock_links = []
    decision_ids = set()
    for row in links:
        key = str(row["link_id"])
        sidecar = provenance.get(key)
        if sidecar:
            if not sidecar["model_decision_id"]:
                raise ValueError("sa_review_owner_state_invalid_provenance")
            decision_ids.update(str(sidecar[k]) for k in ("model_decision_id", "human_decision_id") if sidecar[k])
        stock_links.append(StockLinkInput(link_id=key, article_id=str(row["article_id"]), lineage_id=row["lineage_id"],
            period_id=members.get(row["lineage_id"]), role=row["role"], source="llm" if sidecar else row["link_source"],
            human_protected=row["link_source"] == "user" or bool(sidecar and sidecar["human_decision_id"]),
            before_image=_row("sa_pick_article_links", key, row),
            provenance=_row("sa_article_link_provenance", key, sidecar) if sidecar else None))
    identities = {projection.periods[pid]["security_key"] for pid in pids}
    def relevant(row):
        return (str(row.get("article_id")) in article_ids or row.get("period_id") in pids
                or row.get("identity_id") in identities or any(
                    (row.get("level"), row.get("target_key")) == (t.level, t.target_key) for t in scope.targets))
    retained = {}
    for table in ("sa_article_background_relations", "sa_article_review_suppressions", "sa_article_focus_overrides"):
        rows = [r for r in owner[table] if relevant(r)]
        for row in rows:
            if table == "sa_article_background_relations" and row["revoked_at"] is None:
                _validate_target(ResearchTarget(**{key: row[key] for key in
                    ("level", "target_key", "identity_id", "period_id")}), projection)
            decision_ids.update(str(row[k]) for k in ("model_decision_id", "human_decision_id", "decision_id") if row.get(k))
        retained[table] = tuple(_row(table, row.get("override_id", row[_OWNER_KEYS[table]]), row) for row in rows)
    decisions = {str(r["decision_id"]): r for r in owner["sa_article_review_decisions"]}
    if not decision_ids.issubset(decisions):
        raise ValueError("sa_review_owner_state_missing_decision")
    names = {r["lineage_id"]: r["symbol_key"] for r in conn.execute("SELECT lineage_id,symbol_key FROM sa_pick_lineages")}
    periods = tuple(PeriodInput(period_id=pid, identity_id=projection.periods[pid]["security_key"],
        facts=_row("sa_holding_periods", pid, projection.periods[pid]),
        tranches=tuple(_row("sa_holding_period_members", tid, projection.tranches[tid])
                       for tid in projection.periods[pid]["tranche_ids"]),
        uncertainties=tuple(_row("sa_portfolio_period_state", _digest(item), item)
            for item in projection.uncertainties if item.get("security_key") == projection.periods[pid]["security_key"]
            or any(members.get(lid) == pid for lid in item["lineage_ids"]))) for pid in sorted(pids))
    identity_records = []
    for identity in sorted(identities):
        identity_lids = tuple(sorted(lid for lid in lids if projection.periods[members[lid]]["security_key"] == identity))
        identity_records.append(IdentityInput(identity_id=identity, lineage_ids=identity_lids,
            symbols=tuple(sorted({names[lid] for lid in identity_lids})),
            lineage_symbols=tuple(LineageSymbol(lineage_id=lid, symbol=names[lid]) for lid in identity_lids)))
    rejections = tuple(_row("sa_pick_article_decisions", r["decision_id"], r)
        for r in conn.execute("SELECT * FROM sa_pick_article_decisions ORDER BY decision_id")
        if r["lineage_id"] in lids or str(r["article_id"]) in article_ids)
    return FrozenReviewInput(profile_id=profile_id, source_store_id=source_store_id,
        source_schema_version=version, owner_state=owner_state, scope=scope, identities=tuple(identity_records),
        periods=periods, events=tuple(events), articles=tuple(articles), stock_links=tuple(stock_links),
        background_relations=retained["sa_article_background_relations"], rejections=rejections,
        suppressions=retained["sa_article_review_suppressions"], overrides=retained["sa_article_focus_overrides"],
        owner_decisions=tuple(_row("sa_article_review_decisions", key, decisions[key]) for key in sorted(decision_ids)),
        selected_before_images=tuple(selected))
