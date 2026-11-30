"""Bounded stored review/research pages. Reads never acquire, bind, or migrate.

Relationship authority stays separate from acquisition membership. Evidence is
read from the decision's retained closure, not today's mutable article body.
Journal dispatch IDs also address validated suggestions that were never applied.
"""

from contextlib import contextmanager
from datetime import date, datetime
import json
from pathlib import Path
import re
import sqlite3

from src.llm_payload_limits import MAX_MODEL_PAYLOAD_BYTES
from src.sa.article_relationship_projection import authority_inventory, relationship_projection
from src.sa.article_review_assets import ReviewAssets, resolve_review_root
from src.sa.article_review_batches import comparison_units
from src.sa.article_review_decisions import ValidatedDecision, undecided_targets, summarize_undecided_targets
from src.sa.article_review_dossiers import ArticleDossier
from src.sa.article_review_gaps import dossier_gap_index
from src.sa.article_review_evidence import FrozenReviewInput, ResearchTarget, _validate_target
from src.sa.article_review_store import (
    BatchManifest, HOST_RECORD_BYTES, ResultRecord, _bytes, _identity, _load, _sha, unit_owner_id,
)
from src.sa.holding_period_store import load_projection
from src.tools.retained_read_results import bounded_result, content_id, page_integer, valid_snapshot_id


SECTIONS = ("stock_analysis", "recent_background", "incidental")
_KEY = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z")
_LIMIT = MAX_MODEL_PAYLOAD_BYTES


class _Gap(ValueError):
    pass


def _need(condition, reason):
    if not condition:
        raise _Gap(reason)


def _failure(prefix, reason, **refs):
    return {"status": "unavailable", "provider": "seeking_alpha", "retrieval": "stored",
            "error_code": prefix + "_" + reason,
            "required_action": "retry_same_snapshot_with_smaller_page" if reason == "page_too_large"
                               else "read_first_page" if reason in {"snapshot_changed", "snapshot_required"}
                               else "inspect_stored_evidence",
            **{k: v for k, v in refs.items() if isinstance(v, str) and len(v) <= 64}}


def _bounded(prefix, result):
    return bounded_result("get_" + prefix, result, max_bytes=_LIMIT)


def _page(offset, limit, snapshot_id, *, text_offset=0, max_limit=20):
    _need(page_integer(offset) and page_integer(limit, minimum=1) and limit <= max_limit
          and page_integer(text_offset) and valid_snapshot_id(snapshot_id), "parameters_invalid")
    _need(not (offset or text_offset) or snapshot_id is not None, "snapshot_required")


def _pagination(total, offset, limit):
    more = offset + limit < total
    return dict(offset=offset, limit=limit, total=total, has_more=more,
                next_offset=offset + limit if more else None)


def _snapshot(expected, actual):
    _need(expected is None or expected == actual, "snapshot_changed")


@contextmanager
def _open(path):
    path = Path(path).absolute()
    conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, isolation_level=None)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        yield conn
    finally:
        conn.close()


class _Evidence:
    def __init__(self, conn, *, assets=None):
        self.conn = conn
        self.identity = _identity(conn)
        self.assets = assets or ReviewAssets(resolve_review_root(profile_id=self.identity.profile_id), self.identity.profile_id)
        _need(self.assets.profile_id == self.identity.profile_id, "evidence_unavailable")
        self.assets.assert_usable()

    def refs(self, owner_type, owner_id):
        return {r["digest"]: dict(r) for r in self.conn.execute(
            "SELECT o.* FROM sa_article_review_refs r JOIN sa_article_review_objects o USING(digest) "
            "WHERE r.owner_type=? AND r.owner_id=? ORDER BY o.digest", (owner_type, owner_id))}

    def blob(self, refs, digest):
        meta = refs.get(digest)
        _need(meta is not None and meta["state"] in {"retained", "sealed"}, "evidence_unavailable")
        data = self.assets.read_blob(digest)
        _need(len(data) == meta["size"] and _sha(data) == digest, "evidence_unavailable")
        return data

    def check_identity(self, record, *, digest, owner_type, owner_id):
        if all(getattr(record, key) == getattr(self.identity, key)
               for key in ("profile_id", "source_store_id", "target_instance_id")):
            return
        from src.sa.article_review_backup import authorize_historical_read
        authorize_historical_read(self.conn, assets=self.assets, record=record, digest=digest,
                                  owner_type=owner_type, owner_id=owner_id)

    def root(self, batch_id):
        row = self.conn.execute("SELECT * FROM sa_article_review_batches WHERE batch_id=?", (batch_id,)).fetchone()
        _need(row is not None, "batch_not_found")
        refs = self.refs("batch", batch_id)
        manifest = BatchManifest.model_validate_json(self.blob(refs, row["manifest_sha256"]))
        self.check_identity(manifest, digest=row["manifest_sha256"], owner_type="batch", owner_id=batch_id)
        inputs = {u.input.digest for u in manifest.units}
        _need(len(inputs) == 1, "batch_invalid")
        root = _load(self.blob(refs, next(iter(inputs))), max_bytes=HOST_RECORD_BYTES)
        _need(root.get("operation") == "review_batch", "batch_invalid")
        packet = FrozenReviewInput.model_validate_json(_bytes(root["preflight"]["packet"], max_bytes=HOST_RECORD_BYTES))
        return dict(row), root, packet

    def decision(self, decision_id):
        row = self.conn.execute("SELECT * FROM sa_article_review_decisions WHERE decision_id=?", (decision_id,)).fetchone()
        if row is not None:
            from src.sa.article_relationship_owner import _ModelOutput, _HumanOutput
            row = dict(row)
            _need(_sha(row["output_json"].encode()) == row["output_sha256"], "evidence_unavailable")
            record = (_ModelOutput if row["origin"] == "model" else _HumanOutput).model_validate_json(row["output_json"])
            refs = self.refs("decision", decision_id)
            _need(set(refs) == set(record.evidence_digests), "evidence_unavailable")
            return row, record.model_dump(mode="json"), refs
        # Suggestions/abstentions have a validated journal but no relationship row.
        unit = self.conn.execute("SELECT * FROM sa_article_review_units WHERE dispatch_id=?", (decision_id,)).fetchone()
        _need(unit is not None and unit["stage"] == "comparison" and unit["result_sha256"], "decision_not_found")
        refs = self.refs("unit", unit_owner_id(unit["batch_id"], unit["unit_id"]))
        record = ResultRecord.model_validate_json(self.blob(refs, unit["result_sha256"]))
        _need((record.dispatch_id, record.batch_id, record.unit_id) ==
              (decision_id, unit["batch_id"], unit["unit_id"]), "evidence_unavailable")
        self.check_identity(record, digest=unit["result_sha256"], owner_type="unit",
                      owner_id=unit_owner_id(unit["batch_id"], unit["unit_id"]))
        decision = ValidatedDecision.model_validate_json(self.blob(refs, record.output_sha256))
        row = dict(decision_id=decision_id, batch_id=unit["batch_id"], unit_id=unit["unit_id"],
                   origin="model", created_at=None, revoked_at=None, output_sha256=record.output_sha256)
        return row, dict(validated_decision=decision.model_dump(mode="json"),
                         provenance=record.provenance.model_dump(mode="json"), evidence_digests=sorted(refs)), refs

    def evidence(self, decision_id, *, sources=None):
        row, output, refs = self.decision(decision_id)
        packets, dossiers = [], {}
        for sha, meta in refs.items():
            if meta["kind"] not in {"input", "dossier"}:
                continue
            if meta["kind"] == "dossier":
                value = _load(self.blob(refs, sha))
                dossier = ArticleDossier.model_validate_json(_bytes(value))
                dossiers[(dossier.article_id, dossier.source_version_sha256)] = dossier
            else:
                value = _load(self.blob(refs, sha), max_bytes=HOST_RECORD_BYTES)
                if value.get("operation") == "apply_relationships":
                    packets.append(FrozenReviewInput.model_validate_json(_bytes(value["packet"], max_bytes=HOST_RECORD_BYTES)))
        articles = {a.article_id: a for packet in packets for a in packet.articles}
        if sources is not None:
            from src.sa.article_review_reader_origin import frozen_stamp
            sources.update({aid: {"article_title": a.title, "article_url": a.url,
                                  "article_published": frozen_stamp(a)["published"]} for aid, a in articles.items()})
        decisions = [output["validated_decision"]] if "validated_decision" in output else []
        if not decisions:
            for did in output["action"]["selected_decision_ids"]:
                _, inherited, inherited_refs = self.decision(did)
                _need(set(inherited_refs) <= set(refs), "evidence_unavailable")
                if "validated_decision" in inherited:
                    decisions.append(inherited["validated_decision"])
        citations = {}
        for decision in decisions:
            relations = [r["relation"] for r in decision["relations"]]
            relations += [r["decision"] for r in decision["negative_stock_decisions"]]
            relations += decision.get("abstentions", [])
            if decision["event_choice"]:
                relations += decision["event_choice"]["alternatives"]
            for rel in relations:
                for cite in rel["evidence"]:
                    key = (rel["article_id"], cite["kind"], cite.get("paragraph_id") or cite.get("ref_id"),
                           cite["source_version_sha256"])
                    citations.setdefault(key, []).append(cite)
        rows = []
        for (aid, kind, refid, version), cited in sorted(citations.items(), key=lambda p:
                (p[0][0], 0 if p[0][1] == "paragraph" else 1, p[0][2], p[0][3])):
            article, dossier = articles.get(aid), dossiers.get((aid, version))
            _need(article is not None and dossier is not None, "evidence_unavailable")
            item = dict(article_id=aid, kind=kind, source_version_sha256=version)
            if kind == "paragraph":
                paragraph = next((p for p in article.paragraphs if p.id == refid), None)
                _need(paragraph is not None and article.body[paragraph.start:paragraph.end] == paragraph.text,
                      "evidence_unavailable")
                for c in cited:
                    _need(paragraph.start <= c["start"] < c["end"] <= paragraph.end
                          and article.body[c["start"]:c["end"]] == c["quote"], "evidence_unavailable")
                item.update(paragraph_id=refid, paragraph_start=paragraph.start, paragraph_end=paragraph.end,
                            text=paragraph.text, citations=[{k: c[k] for k in ("start", "end")} for c in cited])
            else:
                descriptor = next((v for v in dossier.provenance.image_versions if v.ref_id == refid), None)
                _need(descriptor is not None, "evidence_unavailable")
                for c in cited:
                    _need(all(c[k] == getattr(descriptor, k) for k in
                              ("blob_sha256", "decoded_pixel_sha256", "decoder_version")), "evidence_unavailable")
                item.update(descriptor.model_dump(mode="json"),
                    asset_ref={"digest": descriptor.decoded_pixel_sha256, "decision_id": decision_id})
            rows.append(item)
        semantic = dict(decision=row, output=output, objects=[{k: r[k] for k in ("digest", "kind", "size", "state")}
                                                            for r in refs.values()])
        for decision in decisions:
            indexed = {}
            for version in decision["source_versions"]:
                dossier = dossiers.get((version["article_id"], version["source_version_sha256"]))
                _need(dossier is not None and _sha(dossier.model_dump_json().encode()) == version["dossier_sha256"],
                      "evidence_unavailable")
                if not dossier.coverage.retained_complete:
                    for gap in dossier_gap_index((dossier,)):
                        indexed[gap["gap_id"]] = gap
                        rows.append(dict(kind="dossier_gap", **{k: v for k, v in gap.items() if k != "description"},
                            evidence_mode=dossier.evidence_mode, text=gap["description"]))
            for assessment in decision["gap_assessments"]:
                _need(assessment["gap_id"] in indexed, "evidence_unavailable")
                rows.append(dict(kind="gap_assessment", **{k: v for k, v in assessment.items() if k != "reason"},
                                 text=assessment["reason"]))
            for pair in undecided_targets(decision):
                fields = ("reason", "missing_evidence") if pair["decision_status"] == "unable_to_judge" else (None,)
                for field in fields:
                    rows.append(dict(kind="target_answer", article_id=pair["article_id"], target=pair["target"],
                        decision_status=pair["decision_status"], reason_code=pair["reason_code"],
                        field=field, text=pair[field] if field else None))
        return rows, semantic, refs


def _model_bits(conn, decision_id, article_id):
    if decision_id is None:
        return {}, None, []
    from src.sa.article_relationship_owner import _decision_output
    output = _decision_output(conn, decision_id)
    decision = output.get("validated_decision", {})
    source = next((v["source_version_sha256"] for v in decision.get("source_versions", [])
                   if v["article_id"] == article_id), None)
    kinds = next((v["kinds"] for v in decision.get("article_kinds", []) if v["article_id"] == article_id), [])
    return decision, source, kinds


def _base_row(article, *, target, relation_id, source, protected, version, kinds, decision_id,
              reason, keypoints, kind, scope):
    from src.sa.holding_period_articles import _day
    pub = article.get("published_date")
    precision = "date" if _day(pub) and len(pub) == 10 else "timestamp" if _day(pub) else "unknown"
    return dict(status="ok", relation_id=relation_id, article_id=str(article["article_id"]), title=article.get("title") or "",
        article_type=article.get("article_type"), article_kinds=kinds, published_at=pub, precision=precision,
        target=target, relationship=kind, scope=scope, reason=reason, keypoints=keypoints,
        source=source, human_protected=protected, source_version_sha256=version,
        evidence_ref={"tool": "get_sa_article_review_evidence", "decision_id": decision_id} if decision_id else None,
        source_ref={"tool": "get_sa_article_detail", "article_id": str(article["article_id"])})


def _collections(conn, target):
    from src.sa.holding_period_reader import _linked_articles
    projection = load_projection(conn)
    _need(projection is not None, "target_unavailable")
    _validate_target(target, projection)
    authority = relationship_projection(conn, projection=projection)
    inventory = authority_inventory(conn)
    collections = {key: [] for key in SECTIONS}
    focus_periods = []
    article_rows = {str(r["article_id"]): dict(r) for r in conn.execute(
        "SELECT article_id,title,published_date,article_type FROM sa_articles")}
    if target.level == "stock":
        for pid, period in sorted(projection.periods.items()):
            if period["security_key"] != target.identity_id or target.period_id not in (None, pid):
                continue
            articles, _ = _linked_articles(conn, projection, pid, authority=authority)
            from src.sa.holding_period_reader import _focus_summary
            summary = _focus_summary(articles, period)
            focus_periods.append(dict(period_id=pid, state=period["state"], **summary,
                articles={slot: {"article_id": aid, "title": article_rows[aid]["title"] or ""} if aid else None
                          for slot, aid in summary["focus_articles"].items()}))
            for a in articles:
                for link in a["links"]:
                    stock = authority["stock_links"][link["link_id"]]
                    decision, version, kinds = _model_bits(conn, stock["model_decision_id"], a["article_id"])
                    rel = next((r["relation"] for r in decision.get("relations", [])
                        if r["relation"]["article_id"] == a["article_id"] and
                           r["relation"]["target"]["identity_id"] == target.identity_id), {})
                    row = _base_row(article_rows[a["article_id"]],
                        target={**target.model_dump(mode="json"), "period_id": pid}, relation_id="stock-" + str(link["link_id"]),
                        source=stock["effective_source"], protected=stock["human_protected"], version=version,
                        kinds=kinds, decision_id=stock["model_decision_id"], reason=rel.get("reason", "Accepted stock relationship"),
                        keypoints=rel.get("keypoints", []), kind=rel.get("relationship", link["role"] or "analysis"), scope="period")
                    row.update(link_id=link["link_id"], role=link["role"], evidence_codes=link["evidence_codes"],
                               is_focus=a["is_focus"], focus_exclusion=a["focus_exclusion"],
                               focus_slots=a["focus_slots"], conversion=link.get("conversion"))
                    collections["stock_analysis"].append(row)
    for r in authority["background_relations"]:
        matches = (r["level"] == target.level and
            (r["identity_id"] == target.identity_id and (target.period_id is None or r["period_id"] in (None, target.period_id))
             if target.level == "stock" else r["target_key"] == target.target_key))
        if not matches:
            continue
        _, version, kinds = _model_bits(conn, r["model_decision_id"], str(r["article_id"]))
        rows = collections["recent_background" if r["tier"] == "background" else "incidental"]
        if version != r["source_version_sha256"]:
            # Authority was validated above. Quarantine only the stale evidence
            # binding, without publishing its claims or actionable references.
            article = article_rows[str(r["article_id"])]
            rows.append(dict(status="unavailable", reason_code="source_version_mismatch",
                relation_id=r["relation_id"], article_id=str(r["article_id"]),
                title=article.get("title") or "", published_at=article.get("published_date")))
            continue
        rows.append(_base_row(
            article_rows[str(r["article_id"])], target={k: r[k] for k in ("level", "target_key", "identity_id", "period_id")},
            relation_id=r["relation_id"], source="llm", protected=r["human_decision_id"] is not None,
            version=version, kinds=kinds, decision_id=r["model_decision_id"], reason=r["reason"],
            keypoints=json.loads(r["keypoints"]), kind=r["tier"],
            scope="period" if r["period_id"] else "identity" if r["level"] == "stock" else r["level"]))
    for rows in collections.values():
        rows.sort(key=lambda r: (r["published_at"] or "", r["article_id"], r["relation_id"]), reverse=True)
    if inventory["bound"]:
        inventory = {**inventory, "evidence_objects": [dict(r) for r in conn.execute(
            "SELECT digest,kind,size,state FROM sa_article_review_objects o WHERE EXISTS "
            "(SELECT 1 FROM sa_article_review_refs r WHERE r.digest=o.digest AND r.owner_type='decision') ORDER BY digest")]}
    inventory = dict(inventory, focus_periods=focus_periods)
    return collections, inventory


def _descriptors(target, collections):
    return {section: {"count": len(rows), "source_ref": {
        "tool": "get_sa_article_research", "target": target.model_dump(mode="json"), "section": section}}
        for section, rows in collections.items()}


def period_research_descriptors(conn, period_id):
    projection = load_projection(conn)
    if projection is None or period_id not in projection.periods:
        return {}
    identity = projection.periods[period_id]["security_key"]
    target = ResearchTarget(level="stock", target_key=identity, identity_id=identity, period_id=period_id)
    try:
        _validate_target(target, projection)
    except ValueError as exc:
        if str(exc) != "sa_review_target_not_admitted":
            raise
        # Optional research admission must not hide the retained holding timeline.
        return {section: dict(status="unavailable", count=None, reason_code=str(exc), source_ref=dict(
            tool="get_sa_article_research", target=target.model_dump(mode="json"), section=section)) for section in SECTIONS}
    collections, _ = _collections(conn, target)
    return _descriptors(target, collections)


def read_article_research(db_path, *, target: ResearchTarget, section="stock_analysis", q=None,
                          published_from=None, published_to=None, offset=0, limit=5, snapshot_id=None, assets=None):
    prefix, snapshot = "sa_article_research", None
    try:
        _page(offset, limit, snapshot_id)
        _need(section in SECTIONS and (q is None or type(q) is str and len(q) <= 200), "parameters_invalid")
        for value in (published_from, published_to):
            if value is not None:
                try:
                    _need(type(value) is str and date.fromisoformat(value).isoformat() == value, "parameters_invalid")
                except ValueError:
                    raise _Gap("parameters_invalid") from None
        _need(not (published_from and published_to) or published_from <= published_to, "parameters_invalid")
        target = ResearchTarget.model_validate_json(_bytes(target.model_dump(mode="json") if isinstance(target, ResearchTarget) else target))
        with _open(db_path) as conn:
            collections, inventory = _collections(conn, target)
            query = q.casefold().strip() if q else ""
            evidence = _Evidence(conn, assets=assets) if query and inventory["bound"] else None
            passages = {}
            for key, rows in collections.items():
                filtered = []
                for row in rows:
                    day = (row["published_at"] or "")[:10]
                    if (published_from and (not day or day < published_from)) or (published_to and (not day or day > published_to)):
                        continue
                    if query:
                        did = (row.get("evidence_ref") or {}).get("decision_id")
                        passage_key = (did, row["article_id"])
                        if evidence and did and passage_key not in passages:
                            citations, _, _ = evidence.evidence(did)
                            passages[passage_key] = " ".join(r.get("text", "") for r in citations if r["article_id"] == row["article_id"])
                        searchable = " ".join([row["title"], row.get("reason", ""),
                            *row.get("keypoints", []), passages.get(passage_key, "")])
                        if query not in searchable.casefold():
                            continue
                    filtered.append(row)
                collections[key] = filtered
            snapshot = content_id(["research-v1", target.model_dump(mode="json"), collections, inventory,
                                   q, published_from, published_to])
            _snapshot(snapshot_id, snapshot)
            rows = collections[section]
            return _bounded(prefix, dict(status="ok", provider="seeking_alpha", retrieval="stored",
                target=target.model_dump(mode="json"), section=section, snapshot_id=snapshot,
                focus_contract_version=2, focus_periods=inventory["focus_periods"],
                sections=_descriptors(target, collections), rows=rows[offset:offset + limit],
                pagination=_pagination(len(rows), offset, limit), source_ref=dict(tool="get_sa_article_research",
                    target=target.model_dump(mode="json"), section=section, q=q, published_from=published_from,
                    published_to=published_to, offset=offset, limit=limit, snapshot_id=snapshot)))
    except _Gap as exc:
        return _failure(prefix, str(exc), snapshot_id=snapshot)
    except (ValueError, TypeError, KeyError, OSError, sqlite3.Error):
        return _failure(prefix, "evidence_unavailable", snapshot_id=snapshot)


def _state_checkpoint(conn, batch_id):
    from src.sa.article_review_execution_state import latest, STATE_BYTES
    row = latest(conn, batch_id)
    if row:
        return _load(row[0].encode(), max_bytes=STATE_BYTES), row[1]
    return {"state": "prepared", "running": False, "steps": {}, "usage": {}, "errors": {}}, None


def _decision_status(decision):
    eligibility = [r["eligibility"] for r in (*decision.get("relations", []), *decision.get("negative_stock_decisions", []))]
    reasons = sorted({reason for item in eligibility for reason in item.get("reasons", [])})
    if decision.get("missing_targets"):
        status = "not_answered"
    elif decision.get("abstentions"):
        status = "unable_to_judge"
    elif any(reason.startswith("protected_") for reason in reasons):
        status = "protected_conflict"
    elif decision.get("event_outcome") == "exception" and sum(
            r.get("assessment") == "supported" for r in (decision.get("event_choice") or {}).get("alternatives", [])) > 1:
        status = "ambiguous"
    elif decision.get("event_outcome") == "exception" or any(item["outcome"] == "exception" for item in eligibility):
        status = "needs_evidence"
    elif decision.get("relations") and all(r["relation"]["relationship"] in {"background", "incidental"}
            for r in decision["relations"]) and not decision.get("negative_stock_decisions"):
        status = "context_only"
    else:
        status = None
    return dict(decision_status=status, decision_reasons=reasons,
                **summarize_undecided_targets(decision))


def _summary(decision_id, row, output):
    decision = output.get("validated_decision", {})
    return dict(decision_id=decision_id, unit_id=row["unit_id"], origin=row["origin"],
        created_at=row.get("created_at"), revoked_at=row.get("revoked_at"),
        relations=[dict(article_id=r["relation"]["article_id"], target=r["relation"]["target"],
            relationship=r["relation"]["relationship"], reason=r["relation"]["reason"], keypoints=r["relation"]["keypoints"],
            role=r["relation"]["role"], subtype=r["relation"]["subtype"], event_id=r["relation"]["event_id"],
            eligibility=r["eligibility"]) for r in decision.get("relations", [])],
        event_choice=decision.get("event_choice"),
        event_outcome=decision.get("event_outcome"), **_decision_status(decision),
        evidence_ref={"tool": "get_sa_article_review_evidence", "decision_id": decision_id})


def _reuse_view(step):
    source = step.get("reuse")
    return {key: source.get(key) for key in ("source_sdk_package", "source_sdk_version", "current_sdk_version")} if source else None


_REVIEW_OUTCOMES = {"ambiguous", "needs_evidence", "protected_conflict", "unable_to_judge", "not_answered"}


def _issue_keys(row):
    issues = {value for value in (row.get("failure_category"), row.get("reason_code"), *(row.get("decision_reasons") or ()))
              if isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,79}", value)}
    if row.get("decision_status") in _REVIEW_OUTCOMES:
        issues.add(row["decision_status"])
    status = (row.get("failure") or {}).get("http_status")
    if type(status) is int and 400 <= status <= 599:
        issues.add(f"http_{status}")
    return issues


def _match_work(row, stage_filter, decision_filter, running):
    state = row.get("state") or row.get("dossier_state")
    outcome = row.get("decision_status")
    unknown = row.get("failure_category") == "outcome_unknown" or (
        state == "dispatching" and not running and not row.get("failure_category"))
    if decision_filter == "review" and outcome not in _REVIEW_OUTCOMES:
        return False
    if decision_filter not in ("all", "review") and outcome != decision_filter:
        return False
    return {"all": True, "not_attempted": state == "not_attempted" and not row.get("reason_code"),
            "active": state == "dispatching" and running, "uncertain": unknown,
            "reused": state == "reused" or bool(row.get("reuse")),
            "saved": state in {"validated", "applied", "suggested", "reused"},
            "attention": unknown or state in {"failed", "interrupted", "transport_pending", "preparation_pending",
                                              "dependency_pending"} or bool(row.get("reason_code"))}[stage_filter]


def read_review(db_path, *, batch_id, view="units", offset=0, limit=5, snapshot_id=None, assets=None,
                stage_filter="all", decision_filter="all", issue_filter="all", workspace=False):
    from src.sa.article_review_execution_state import uncertain_dispatches
    from src.sa.article_review_failures import failure_dict
    from src.sa.article_review_failure_view import step_failure_category, transport_view
    from src.sa.article_review_completion_reader import completion_reference
    prefix, snapshot = "sa_article_review", None
    try:
        _page(offset, limit, snapshot_id, max_limit=100 if workspace else 20)
        _need(isinstance(issue_filter, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,79}", issue_filter), "parameters_invalid")
        _need(type(batch_id) is str and _KEY.fullmatch(batch_id) and view in {"units", "decisions", "exceptions", "articles"}, "parameters_invalid")
        _need(stage_filter in {"all", "not_attempted", "active", "saved", "reused", "attention", "uncertain"}
              and decision_filter in _REVIEW_OUTCOMES | {"all", "review", "context_only"}, "parameters_invalid")
        with _open(db_path) as conn:
            evidence = _Evidence(conn, assets=assets)
            _, root, packet = evidence.root(batch_id)
            state, checkpoint_at = _state_checkpoint(conn, batch_id)
            units, decisions = [], []
            if workspace:
                from src.sa.article_review_chronology import article_dates, event_dates, live_events
                events = {e.event_id: e for e in packet.events}
                periods = {p.period_id: p for p in packet.periods}
                live = live_events(conn, packet) if (packet.profile_id, packet.source_store_id) == (
                    evidence.identity.profile_id, evidence.identity.source_store_id) else {}
            for uid in comparison_units(packet):
                from src.sa.article_review_decisions import _project
                _, articles = _project(packet, uid)
                key = "comparison:" + uid
                step = state["steps"].get(key, {})
                entry = dict(unit_id=uid, state=step.get("state", "not_attempted"),
                             failure_domain=step.get("failure_domain"),
                             completion_ref=completion_reference(step),
                             failure=failure_dict(step.get("failure")),
                             failure_category=step_failure_category(step, state["errors"].get(key)),
                             transport=transport_view(step.get("transport")),
                             reuse=_reuse_view(step),
                             reason_code=state["errors"].get(key, step.get("review_reason_code")),
                             article_ids=[a.article_id for a in articles], evidence_ref=None)
                if workspace:
                    entry["article_titles"] = [a.title for a in articles]
                decision = validated = None
                child = conn.execute("SELECT dispatch_id FROM sa_article_review_units WHERE batch_id=? AND unit_id=? "
                    "AND stage='comparison' AND state IN ('validated','applied','reused') AND result_sha256 IS NOT NULL",
                    (step.get("batch_id"), uid)).fetchone()
                if child and child[0]:
                    row, output, _ = evidence.decision(child[0])
                    decision = _summary(child[0], row, output)
                    validated = output.get("validated_decision")
                    if workspace:
                        decision.update(state=entry["state"], article_ids=entry["article_ids"],
                                        article_titles=entry["article_titles"], completion_ref=entry["completion_ref"])
                    decisions.append(decision)
                    entry["evidence_ref"] = decision["evidence_ref"]
                    entry.update({k: decision[k] for k in ("decision_status", "decision_reasons", "undecided_targets")})
                    entry.update({k: decision[k] for k in ("undecided_count", "undecided_truncated") if k in decision})
                if workspace:
                    event = events.get(uid)
                    dates = dict(article_dates=article_dates(articles, event=event, decision=validated))
                    if event:
                        dates["event_dates"] = event_dates(event, periods[event.key.period_id], live, validated)
                    entry.update(dates)
                    if decision is not None:
                        decision.update(dates)
                units.append(entry)
            article_rows = [dict(article_id=a.article_id, title=a.title, published_at=a.publication_value,
                precision=a.publication_precision, article_type=a.article_type, body_coverage=a.body_coverage.model_dump(mode="json"),
                comment_gaps=list(a.comment_gaps), image_count=len(a.images),
                dossier_state=state["steps"].get("dossier:" + a.article_id, {}).get("state", "not_attempted"),
                reason_code=state["errors"].get("dossier:" + a.article_id),
                failure_domain=state["steps"].get("dossier:" + a.article_id, {}).get("failure_domain"),
                failure=failure_dict(state["steps"].get("dossier:" + a.article_id, {}).get("failure")),
                failure_category=step_failure_category(state["steps"].get("dossier:" + a.article_id, {}),
                    state["errors"].get("dossier:" + a.article_id)),
                transport=transport_view(state["steps"].get("dossier:" + a.article_id, {}).get("transport")),
                completion_ref=completion_reference(state["steps"].get("dossier:" + a.article_id, {})),
                reuse=_reuse_view(state["steps"].get("dossier:" + a.article_id, {})),
                source_ref=dict(tool="get_sa_article_detail", article_id=a.article_id)) for a in packet.articles]
            def stage_exception(stage, reason):
                return (stage in {"failed", "interrupted", "transport_pending", "preparation_pending",
                                  "dependency_pending", "not_run_budget", "not_run_budget_group"}
                        or stage == "not_attempted" and bool(reason)
                        or stage == "dispatching" and not state["running"] and state["state"] == "interrupted")

            exceptions = [row for row in article_rows if stage_exception(row["dossier_state"], row["reason_code"])]
            exceptions.extend(row for row in units if stage_exception(row["state"], row["reason_code"])
                or row.get("decision_status") in {"ambiguous", "needs_evidence", "protected_conflict", "unable_to_judge", "not_answered"})
            rows = (units if view == "units" else decisions if view == "decisions" else article_rows if view == "articles"
                    else exceptions)
            issue_counts = {}
            if workspace or stage_filter != "all" or decision_filter != "all" or issue_filter != "all":
                by_unit = {row["unit_id"]: row for row in units}
                matches = []
                for row in rows:
                    stage = by_unit[row["unit_id"]] if view == "decisions" else row
                    if not _match_work(stage, stage_filter, decision_filter, state["running"]):
                        continue
                    issues = _issue_keys(stage)
                    for issue in issues:
                        issue_counts[issue] = issue_counts.get(issue, 0) + 1
                    if issue_filter == "all" or issue_filter in issues:
                        matches.append(row)
                rows = matches
            execution = {key: state.get(key) for key in ("state", "running")}
            execution["failure"] = failure_dict(state.get("failure"))
            execution["reason_code"] = state["errors"].get("execution")
            execution["uncertain_dispatch_count"] = len(uncertain_dispatches(state))
            if state.get("recovery"):
                execution["recovery"] = state["recovery"]
            # Reading a retained result never interprets its original policy as new spend authority.
            stored = root["policy"]
            execution["read_only"] = stored.get("limits_mode") != "per_request"
            started = state.get("first_run_at") or (state.get("started_at") if state.get("generation") else None)
            ended = state.get("run_ended_at") or checkpoint_at
            try:
                elapsed = (datetime.fromisoformat(ended) - datetime.fromisoformat(started)).total_seconds() if ended and started else None
            except (ValueError, TypeError):
                elapsed = None
            execution["timing"] = dict(started_at=started, updated_at=checkpoint_at,
                elapsed_seconds=elapsed if elapsed is not None and elapsed >= 0 else None)
            execution["scheduler"] = {k: v for k, v in state.get("scheduler", {}).items() if k in {
                "capacity", "in_flight", "queued_articles", "queued_comparisons", "observed_account_capacity", "waiting_for_budget"}}
            known_blocks = {"review_account_auth_rejected", "review_model_access_rejected"}
            execution["admission_blocks"] = sorted({step.get("transport", {}).get("admission_block_reason")
                for step in state["steps"].values() if step.get("state") in {"failed", "interrupted", "retry_authorized", "dispatching"}}
                & known_blocks)
            if (state.get("admission_retry") or {}).get("reason_codes"):
                execution["admission_retry"] = {k: state["admission_retry"][k] for k in ("action", "at", "reason_codes")}
            execution["progress"] = dict(
                readings_saved=sum(row["dossier_state"] in {"validated", "reused"} for row in article_rows),
                readings_total=len(article_rows),
                reading_now=sum(bool(state["running"] and key.startswith("dossier:") and step.get("state") == "dispatching")
                                for key, step in state["steps"].items()),
                comparing_now=sum(bool(state["running"] and key.startswith("comparison:") and step.get("state") == "dispatching")
                                  for key, step in state["steps"].items()),
                completed=sum(row.get("state") in {"applied", "suggested", "validated"} for row in units),
                total=len(units), dependency_pending=sum(row.get("state") == "dependency_pending" for row in units),
                preparation_pending=sum(step.get("state") == "preparation_pending" for step in state["steps"].values()),
                transport_pending=sum(step.get("state") == "transport_pending" for step in state["steps"].values()))
            # Aggregate counters only. Private raw archive references never enter this projection.
            measured = [step["transport"] for step in state["steps"].values() if "transport" in step]
            transport = None
            if measured:
                transport = {name: sum(counts.get(name, 0) for counts in measured)
                    for name in ("physical_calls", "retries", "http_429", "rate_rejections", "overload_rejections",
                        "rate_retries", "overload_retries", "rate_wait_seconds", "overload_wait_seconds",
                        "wait_seconds", "answer_responses", "queue_seconds", "inference_seconds")}
                transport["exhausted_units"] = sum(bool(counts.get("exhausted")) for counts in measured)
                transport["unmeasured_stages"] = sum("transport" not in step and not step.get("local_reuse") and step.get("attempt", 0) > 0
                                                     for step in state["steps"].values())
            snapshot = content_id(["review-v1", root["preflight"]["packet_sha256"], execution, units, decisions, article_rows,
                                   state["usage"], transport, stage_filter, decision_filter, issue_filter])
            _snapshot(snapshot_id, snapshot)
            from src.sa.article_review_rate_limit import retry_policy
            result = dict(status="ok", provider="seeking_alpha", retrieval="stored", batch_id=batch_id,
                view=view, execution=execution, usage=state["usage"], transport=transport, price_estimate=root["policy"].get("price_estimate"),
                transport_retry=retry_policy(stored.get("transport_retry_enabled", False),
                    adapter=root['preflight']['route']['provenance']['adapter']),
                request_timeout_s=root["preflight"]["route"]["timeout_s"],
                api_concurrency=stored.get("api_concurrency", 1) if root['preflight']['route']['provenance']['adapter']
                    in {"openai_api", "anthropic_api"} else 1,
                snapshot_id=snapshot, rows=rows[offset:offset + limit], pagination=_pagination(len(rows), offset, limit),
                source_ref=dict(tool="get_sa_article_review", batch_id=batch_id, view=view, offset=offset, limit=limit, snapshot_id=snapshot))
            if workspace:
                result["issue_counts"] = issue_counts
                return result
            return _bounded(prefix, result)
    except _Gap as exc:
        return _failure(prefix, str(exc), batch_id=batch_id, snapshot_id=snapshot)
    except (ValueError, TypeError, KeyError, OSError, sqlite3.Error):
        return _failure(prefix, "evidence_unavailable", batch_id=batch_id, snapshot_id=snapshot)


def read_batch_article(store, batch_id, article_id, *, media=False, image_ref=None):
    """Read one original from the authenticated batch manifest, not the mutable news feed."""
    try:
        with _open(store.db_path) as conn:
            evidence = _Evidence(conn, assets=store.assets)
            _, _, packet = evidence.root(batch_id)
            article = next((a for a in packet.articles if a.article_id == article_id), None)
            _need(article is not None and _sha(article.body.encode()) == article.body_sha256, "evidence_unavailable")
            result = dict(article_id=article.article_id, title=article.title, url=article.url,
                        published_date=article.publication_value if article.publication_precision != "unknown" else None,
                        body_markdown=article.body, body_sha256=article.body_sha256)
            if media or image_ref is not None:
                from src.sa.article_reader_images import article_images, batch_images
                try:
                    refs, versions = batch_images(evidence, batch_id, article) if article.images else ({}, ())
                    images = article_images(evidence, refs, article, versions, image_ref)
                except (ValueError, TypeError, KeyError, OSError, sqlite3.Error):
                    if image_ref is not None:
                        raise
                    images = []  # Missing pixels must not hide the frozen text.
                if image_ref is not None:
                    return images
                result["images"] = images
            return result
    except (ValueError, TypeError, KeyError, OSError, sqlite3.Error):
        raise ValueError("review_reader_source_unavailable") from None


def read_review_evidence(db_path, *, decision_id, offset=0, limit=2, text_offset=0, text_limit=1000, snapshot_id=None, assets=None, full=False):
    prefix, snapshot = "sa_article_review_evidence", None
    try:
        _page(offset, limit, snapshot_id, text_offset=text_offset)
        _need(not full or not text_offset, "parameters_invalid")
        _need(type(decision_id) is str and _KEY.fullmatch(decision_id) and
              page_integer(text_limit, minimum=1) and text_limit <= 4000, "parameters_invalid")
        with _open(db_path) as conn:
            evidence = _Evidence(conn, assets=assets)
            sources = {} if full else None
            rows, semantic, refs = (evidence.evidence(decision_id, sources=sources) if full else evidence.evidence(decision_id))
            snapshot = content_id(["review-evidence-v1", semantic, rows])
            _snapshot(snapshot_id, snapshot)
            selected = []
            for row in rows[offset:offset + limit]:
                row = dict(row)
                if row["kind"] in {"paragraph", "target_answer", "dossier_gap", "gap_assessment"}:
                    text = row["text"] or ""
                    row["text"] = text if full else text[text_offset:text_offset + text_limit]
                    row["text_pagination"] = None if full else _pagination(len(text), text_offset, text_limit)
                else:
                    pixels = evidence.blob(refs, row["decoded_pixel_sha256"])
                    _need(len(pixels) == row["width"] * row["height"] * 4, "evidence_unavailable")
                if sources:
                    row.update(sources.get(row.get("article_id"), {}))
                selected.append(row)
            result = dict(status="ok", provider="seeking_alpha", retrieval="stored",
                decision_id=decision_id, snapshot_id=snapshot, rows=selected,
                pagination=_pagination(len(rows), offset, limit), source_ref=dict(tool="get_sa_article_review_evidence",
                    decision_id=decision_id, offset=offset, limit=limit, text_offset=text_offset, text_limit=text_limit, snapshot_id=snapshot))
            return result if full else _bounded(prefix, result)
    except _Gap as exc:
        return _failure(prefix, str(exc), decision_id=decision_id, snapshot_id=snapshot)
    except (ValueError, TypeError, KeyError, OSError, sqlite3.Error):
        return _failure(prefix, "evidence_unavailable", decision_id=decision_id, snapshot_id=snapshot)
