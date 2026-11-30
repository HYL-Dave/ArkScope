"""Stage B contract tests with synthetic, closed local sources only."""

from copy import deepcopy
from datetime import datetime, timedelta, timezone
import importlib
import io
import json
from zoneinfo import ZoneInfo

from PIL import Image
import pytest

from src.sa.article_review_dossiers import ArticleDossier
from src.sa.article_review_evidence import (
    Coverage, EventInput, EventKey, FrozenReviewInput, IdentityInput, LineageSymbol,
    PeriodInput, ResearchTarget, ReviewScope, RowSnapshot, StockLinkInput, freeze_review_input,
)
from src.sa.article_review_fingerprints import article_units, comparison_key, decision_fingerprint, unit_id_for
from tests.test_sa_article_review_dossiers import (
    assets, make_article, prepare, raw_result, request, snapshot, validate,
)
from src.sa.article_body_capture import encode_capture
from tests.sa_article_review_fixtures import create_review_case, read_snapshot


def api():
    assert importlib.util.find_spec("src.sa.article_review_decisions"), "missing comparison/eligibility contract"
    return importlib.import_module("src.sa.article_review_decisions")


def row(table, key, **data):
    return RowSnapshot(table=table, key=key, data_json=json.dumps(data))


def source(assets, aid="a1", n=0, *, body=None, missing=False, chart_only=False, title="Portfolio Recap"):
    a = make_article(n, body=body or "Acme revenue increased and supports the thesis.\n\nUNCITED ORIGINAL TAIL")
    a = a.model_copy(update={"article_id": aid, "title": title, "article_type": "Recap",
        "images": tuple(r.model_copy(update={"id": aid + r.id}) for r in a.images)})
    images = prepare(a, assets)
    req = request(a, images, assets)
    raw = raw_result(req, a, images)
    raw["claims"][0]["text"] = "A SUMMARY, NOT THE ORIGINAL PASSAGE"
    if chart_only:
        raw["claims"][0]["evidence"] = [raw["claims"][0]["evidence"][-1]]
    if missing:
        raw["coverage"]["gaps"] = ["decisive_chart_unclear"]
    return a, validate(raw, a, images), req


def packet_for(articles, *, event=True, role="entry", state="current", entry="2026-10-19",
               anchor="2026-10-19", targets=None, addition=False):
    target = ResearchTarget(level="stock", target_key="ACME", identity_id="ACME", period_id="period1")
    key = EventKey(lineage_id=7, period_id="period1", role=role, event_anchor_date=anchor)
    ev = EventInput(event_id=key.event_id, key=key, symbol="ACME", company="Acme", reason_code=None,
        canonical_article_ids=(), candidate_article_ids=tuple(a.article_id for a in articles),
        candidate_count=len(articles), coverage=Coverage(complete=True))
    return FrozenReviewInput(profile_id="fixture", source_store_id="store", source_schema_version=13,
        owner_state="installed", scope=ReviewScope(mode="events" if event else "articles",
            event_keys=(key,) if event else (), article_ids=() if event else (articles[0].article_id,),
            targets=tuple(targets) if targets is not None else (target,)),
        identities=(IdentityInput(identity_id="ACME", lineage_ids=(7,), symbols=("ACME",),
            lineage_symbols=(LineageSymbol(lineage_id=7, symbol="ACME"),)),),
        periods=(PeriodInput(period_id="period1", identity_id="ACME",
            facts=row("sa_holding_periods", "period1", period_id="period1", security_key="ACME",
                state=state, entry_date=entry, exit_date=anchor if state == "closed" else None,
                precision="date", source="fixture", tranche_ids=["tranche1"], boundary_reasons=[]),
            tranches=(row("sa_holding_period_members", "tranche1", lineage_ids=[7], security_key="ACME",
                picked_date=anchor if role == "entry" or addition else entry,
                closed_dates=[anchor] if role != "entry" and not addition else [], current=state == "current",
                terminal=state == "closed", identity_tranche_key="tranche1"),), uncertainties=()),),
        events=(ev,) if event else (), articles=tuple(articles), stock_links=(), background_relations=(),
        rejections=(), suppressions=(), overrides=(), owner_decisions=(), selected_before_images=())


def unit(packet):
    return packet.events[0].event_id if packet.events else unit_id_for("article", packet.scope.article_ids[0])


def relation(d, target, *, kind="substantive_update", event_id=None, role=None, subtype=None):
    context = kind in {"background", "incidental", "unrelated"}
    return dict(article_id=d.article_id, target=target.model_dump(mode="json"), relationship=kind,
        event_id=None if context else event_id, role=None if context else role,
        subtype=None if context else subtype, reason="Source supports this target and role.", keypoints=["Revenue evidence."],
        subject_claim_ids=["c1"], role_claim_ids=[] if context or role is None else ["c1"], contradiction_claim_ids=[],
        counterclaim_assessments=[],
        evidence=[c.model_dump(mode="json") for c in d.claims[0].evidence])


def result(packet, dossiers):
    ev = packet.events[0] if packet.events else None
    first = dossiers[0]
    rel = relation(first, packet.scope.targets[0], event_id=ev.event_id if ev else None,
        role=ev.key.role if ev else None, subtype={"entry": "entry", "exit": "full_exit", "update": "trim"}[
            ev.key.role] if ev else None)
    return dict(schema_version=int(api().SCHEMA_VERSION), gap_assessments=[], input_claim_inventory=api().provided_claim_inventory(dossiers),
        relations=[rel], negative_stock_decisions=[],
        event_choice=dict(event_id=ev.event_id, selected_article_id=first.article_id,
            alternatives=[dict(article_id=d.article_id, assessment="supported" if i == 0 else "not_supported",
                reason="Compared original evidence.", counterclaim_assessments=[],
                evidence=[c.model_dump(mode="json") for c in d.claims[0].evidence])
                for i, d in enumerate(dossiers)]) if ev else None)


def build(packet, dossiers, assets):
    return api().build_comparison_request(packet, unit_id=unit(packet), dossiers=tuple(dossiers), assets=assets)


def check(raw, packet, dossiers):
    return api().validate_comparison(raw, packet=packet, unit_id=unit(packet), dossiers=tuple(dossiers))


def test_three_nine_image_candidates_read_separately_then_compare(assets):
    sources = [source(assets, f"a{i}", 9) for i in range(3)]
    articles, dossiers, requests = zip(*sources)
    assert [sum(b["type"] == "image" for b in r["content"]) for r in requests] == [9, 9, 9]
    packet = packet_for(articles)
    before = snapshot(assets.root)
    req = build(packet, dossiers, assets)
    payload = json.loads(req["content"][0]["text"])
    assert [d["article_id"] for d in payload["dossiers"]] == ["a0", "a1", "a2"]
    assert [d["claims"] for d in payload["dossiers"]] == [d.model_dump(mode="json")["claims"] for d in dossiers]
    assert len([b for b in req["content"] if b["type"] == "image"]) == 3
    assert [p["paragraph"]["text"] for p in payload["original_passages"]] == [a.paragraphs[0].text for a in articles]
    assert "UNCITED ORIGINAL TAIL" not in req["content"][0]["text"]
    assert "articles" not in payload["context"] and "provenance" not in payload["dossiers"][0]
    assert "credential_reference" not in req["content"][0]["text"]
    assert req["tools"] == [] and req["stage"] == "comparison"
    assert snapshot(assets.root) == before


@pytest.mark.parametrize("fault", ["missing", "overflow"])
def test_missing_rival_or_decisive_evidence_blocks_only_its_unit(assets, fault):
    a, d, _ = source(assets)
    b, rival, _ = source(assets, "a2")
    packet = packet_for((a, b))
    if fault == "overflow":
        packet = packet.model_copy(update={"events": (packet.events[0].model_copy(update={
            "candidate_count": 3, "coverage": Coverage(complete=False, gaps=("candidate_overflow",))}),)})
    dossiers = (d,) if fault == "missing" else (d, rival)
    with pytest.raises(api().ComparisonError):
        build(packet, dossiers, assets)
    with pytest.raises(api().ComparisonError):
        check(result(packet, (d, rival)), packet, dossiers)
    good = packet_for((a,), event=False)
    assert check(result(good, (d,)), good, (d,)).relations[0].eligibility.outcome == "auto_eligible"


def test_chart_only_choice_retains_original_asset_ref(assets, monkeypatch):
    a, d, _ = source(assets, n=1, chart_only=True)
    packet = packet_for((a,))
    cached = ArticleDossier.model_validate_json(d.model_dump_json())
    read = assets.read_blob
    def pixels_only(digest):
        assert digest == d.provenance.image_versions[0].decoded_pixel_sha256
        return read(digest)
    monkeypatch.setattr(assets, "read_blob", pixels_only)
    req = build(packet, (cached,), assets)
    block = next(b for b in req["content"] if b["type"] == "image")
    with Image.open(io.BytesIO(block["data"])) as im:
        assert im.size == (3, 2)
        assert im.tobytes() == bytes((0, 80, 120, 255)) * 6
    validated = check(result(packet, (cached,)), packet, (cached,))
    assert validated.relations[0].relation.evidence[0] == d.claims[0].evidence[0]
    assert validated.relations[0].eligibility.outcome == "auto_eligible"


@pytest.mark.parametrize("delta", [-1, 1])
def test_cited_pixel_length_is_rechecked(assets, monkeypatch, delta):
    a, d, _ = source(assets, n=1)
    monkeypatch.setattr(assets, "read_blob", lambda _: b"x" * (24 + delta))
    with pytest.raises(api().ComparisonError):
        build(packet_for((a,)), (d,), assets)


@pytest.mark.parametrize("ticker", [None, "All"])
def test_generic_or_absent_provider_ticker_does_not_veto_source_support(assets, ticker):
    a, _, _ = source(assets)
    a = a.model_copy(update={"ticker": ticker, "list_ticker": ticker, "detail_ticker": ticker})
    images = prepare(a, assets)
    d = validate(raw_result(request(a, images, assets), a, images), a, images)
    packet = packet_for((a,), event=False)
    assert check(result(packet, (d,)), packet, (d,)).relations[0].eligibility.outcome == "auto_eligible"


def test_recap_type_is_independent_of_relationship(assets):
    body = "Acme valuation supports an updated thesis.\n\nBeta provides sector context. Gamma appears only in a list."
    a, _, _ = source(assets, n=1, body=body)
    images = prepare(a, assets)
    raw_dossier = raw_result(request(a, images, assets), a, images)
    raw_dossier["named_subjects"].append(dict(id="s3", name="Gamma"))
    for cid, sid, quote in (("c2", "s2", "Beta provides sector context."),
                            ("c3", "s3", "Gamma appears only in a list.")):
        start = body.index(quote)
        raw_dossier["claims"].append(dict(id=cid, kind="assertion", subject_ids=[sid], text=quote,
            evidence=[dict(kind="paragraph", source_version_sha256=raw_dossier["source_version_sha256"],
                paragraph_id=a.paragraphs[1].id, start=start, end=start + len(quote), quote=quote)]))
    d = validate(raw_dossier, a, images)
    targets = tuple(ResearchTarget(level="stock", target_key=symbol, identity_id=symbol, period_id=f"period{i}")
                    for i, symbol in enumerate(("ACME", "BETA", "GAMMA"), 1))
    packet = packet_for((a,), event=False, targets=targets)
    periods, identities = list(packet.periods), list(packet.identities)
    for i, target in enumerate(targets[1:], 2):
        base = packet.periods[0]
        periods.append(base.model_copy(update={"period_id": target.period_id, "identity_id": target.identity_id,
            "facts": row("sa_holding_periods", target.period_id, **{**base.facts.data,
                "period_id": target.period_id, "security_key": target.identity_id, "tranche_ids": [f"tranche{i}"]}),
            "tranches": (row("sa_holding_period_members", f"tranche{i}", **{**base.tranches[0].data,
                "lineage_ids": [i + 6], "security_key": target.identity_id, "identity_tranche_key": f"tranche{i}"}),)}))
        identities.append(IdentityInput(identity_id=target.identity_id, lineage_ids=(i + 6,), symbols=(target.identity_id,),
            lineage_symbols=(LineageSymbol(lineage_id=i + 6, symbol=target.identity_id),)))
    packet = packet.model_copy(update={"periods": tuple(periods), "identities": tuple(identities)})
    raw = result(packet, (d,))
    raw["relations"] += [relation(d, targets[1], kind="background"), relation(d, targets[2], kind="incidental")]
    for rel, claim in zip(raw["relations"][1:], d.claims[1:]):
        rel["subject_claim_ids"] = [claim.id]
        rel["evidence"] = [c.model_dump(mode="json") for c in claim.evidence]
    units = article_units(packet.scope)
    assert len(units) == 3
    outputs = []
    for (uid, aid, scoped_targets), rel in zip(units, raw["relations"]):
        assert aid == a.article_id and scoped_targets == (ResearchTarget(**rel["target"]),)
        req = api().build_comparison_request(packet, unit_id=uid, dossiers=(d,), assets=assets)
        assert req["system"] == api().SYSTEM_PROMPT
        payload = json.loads(req["content"][0]["text"])
        assert payload["context"]["targets"] == [rel["target"]]
        assert payload["dossiers"][0]["named_subjects"] == [
            {"id": "s1", "name": "Acme"}, {"id": "s2", "name": "Beta"}, {"id": "s3", "name": "Gamma"}]
        assert [(claim["id"], claim["subject_ids"]) for claim in payload["dossiers"][0]["claims"]] == [
            ("c1", ["s1"]), ("c2", ["s2"]), ("c3", ["s3"])]
        assert payload["dossiers"][0]["claims"] == raw_dossier["claims"]
        assert [part["paragraph"]["text"] for part in payload["original_passages"]] == body.split("\n\n")
        image = next(part for part in req["content"] if part["type"] == "image")
        assert image["ref_id"] == a.images[0].id
        with Image.open(io.BytesIO(image["data"])) as raster:
            assert raster.tobytes() == bytes((0, 80, 120, 255)) * 6
        with pytest.raises(api().ComparisonError):
            api().validate_comparison(raw, packet=packet, unit_id=uid, dossiers=(d,))
        scoped = {**raw, "relations": [rel]}
        outputs.append(api().validate_comparison(scoped, packet=packet, unit_id=uid, dossiers=(d,)))
    assert all(out.article_kinds[0].kinds == ("mixed",) for out in outputs)
    relations = [r for out in outputs for r in out.relations]
    assert [r.eligibility.action for r in relations] == ["stock_link", "background_relation", "background_relation"]
    for r in relations[1:]:
        assert r.relation.role is None and r.relation.event_id is None
        assert not r.eligibility.pending_event
    assert len({r.relation.evidence[0] for r in relations}) == 3
    assert all(out.negative_stock_decisions == () for out in outputs)


def test_untickered_portfolio_market_targets_remain_queryable(assets):
    a, d, _ = source(assets)
    targets = tuple(ResearchTarget(level=k, target_key=k) for k in ("portfolio", "market", "sector"))
    packet = packet_for((a,), event=False, targets=targets)
    raw = result(packet, (d,))
    raw["relations"] = [relation(d, t, kind=k) for t, k in zip(targets, ("background", "incidental", "unrelated"))]
    out = check(raw, packet, (d,))
    assert [r.relation.target for r in out.relations] == list(targets)
    assert [r.eligibility.action for r in out.relations] == ["background_relation", "background_relation", "none"]
    assert out.relations[-1].eligibility.outcome == "audit_only"


def test_insufficient_and_contradictory_alternatives_still_block_selection(assets):
    a, d, _ = source(assets)
    b, rival, _ = source(assets, "a2")
    packet = packet_for((a, b))
    for status in ("insufficient", "contradictory"):
        raw = result(packet, (d, rival))
        raw["event_choice"]["alternatives"][1]["assessment"] = status
        out = check(raw, packet, (d, rival))
        assert out.event_outcome == "exception"
        assert out.relations[0].eligibility.action == "none"


def test_contradictory_evidence_blocks_supported_subject(assets):
    a, d, _ = source(assets)
    data = d.model_dump(mode="json")
    data["claims"].append({**data["claims"][0], "id": "c2", "kind": "counterevidence", "text": "Contrary evidence."})
    d = ArticleDossier.model_validate_json(json.dumps(data))
    packet = packet_for((a,), event=False)
    raw = result(packet, (d,))
    raw["relations"][0]["contradiction_claim_ids"] = ["c2"]
    raw["relations"][0]["counterclaim_assessments"] = [dict(claim_id="c2", disposition="relationship_conflict",
        reason="This claim contradicts the proposed relationship.", evidence=data["claims"][1]["evidence"])]
    out = check(raw, packet, (d,))
    assert out.relations[0].eligibility.outcome == "exception"
    assert "contradictory_evidence" in out.relations[0].eligibility.reasons


@pytest.mark.parametrize("role,state,entry,subtype,want", [
    ("entry", "current", "2026-10-19", "entry", "stock_link"),
    ("entry", "current", "2026-10-01", "addition", "none"),
    ("update", "current", "2026-10-01", "trim", "stock_link"),
    ("exit", "closed", "2026-10-01", "full_exit", "stock_link"),
    ("exit", "current", "2026-10-01", "full_exit", "none"),
    ("update", "current", "2026-10-01", "full_exit", "none"),
    ("entry", "current", "2026-10-01", "entry", "none"),
])
def test_event_roles_require_admitted_facts_not_headlines(assets, role, state, entry, subtype, want):
    a, d, _ = source(assets, body="We closed a small part of the position.\n\nThe rest remains invested.")
    packet = packet_for((a,), role=role, state=state, entry=entry)
    raw = result(packet, (d,))
    raw["relations"][0]["subtype"] = subtype
    assert check(raw, packet, (d,)).relations[0].eligibility.action == want


def test_old_article_cannot_be_resurrected_into_reentry(assets):
    a, d, _ = source(assets)
    packet = packet_for((a,), entry="2026-11-01", anchor="2026-11-01")
    out = check(result(packet, (d,)), packet, (d,))
    assert out.relations[0].eligibility.action == "none"
    assert "outside_period" in out.relations[0].eligibility.reasons


def test_cached_dossier_reuse_ignores_comment_and_observation_clock_churn(assets):
    a, d, _ = source(assets, n=1)
    packet = packet_for((a,))
    raw = result(packet, (d,))
    before = check(raw, packet, (d,))
    obs = json.loads(a.reference_coverage.observation_json)
    obs["observed_at"] = "later"
    changed = a.model_copy(update={"comment_gaps": ("comment_capture_incomplete",),
        "reference_coverage": a.reference_coverage.model_copy(update={"observation_json": json.dumps(obs)})})
    packet = packet.model_copy(update={"articles": (changed,)})
    build(packet, (d,), assets)
    after = check(raw, packet, (d,))
    assert before == after
    assert after.input_sha256 == decision_fingerprint(packet, unit_id=unit(packet),
        image_versions=d.provenance.fingerprint_image_versions)


@pytest.mark.parametrize("field,value", [("body", "Changed source"), ("title", "Changed title"),
    ("ticker", "OTHER"), ("article_id", "other"), ("publication_value", "2020-01-01")])
def test_cached_dossier_cannot_hide_source_changes(assets, field, value):
    a, d, _ = source(assets)
    packet = packet_for((a.model_copy(update={field: value}),))
    with pytest.raises(api().ComparisonError):
        build(packet, (d,), assets)


@pytest.mark.parametrize("attack", ["authorization", "sql", "local_id", "approval", "confidence",
    "target", "role-evidence", "subject-evidence", "quote", "citation-version", "coverage", "duplicate",
    "rival", "alternative-summary", "context-action", "new-event", "new-subtype", "schema-bool"])
def test_closed_source_and_scope_contract(assets, attack):
    a, d, _ = source(assets)
    packet = packet_for((a,))
    raw = result(packet, (d,))
    rel = raw["relations"][0]
    if attack in {"authorization", "sql", "local_id", "approval", "confidence"}: raw[attack] = "untrusted"
    elif attack == "target": rel["target"]["identity_id"] = "OTHER"
    elif attack == "role-evidence": rel["role_claim_ids"] = []
    elif attack == "subject-evidence": rel["subject_claim_ids"] = []
    elif attack == "quote": rel["evidence"][0]["quote"] = "A SUMMARY, NOT THE ORIGINAL PASSAGE"
    elif attack == "citation-version": rel["evidence"][0]["source_version_sha256"] = "0" * 64
    elif attack == "coverage": raw["input_claim_inventory"] = []
    elif attack == "duplicate": raw["relations"].append(deepcopy(rel))
    elif attack == "rival": raw["event_choice"]["alternatives"] = []
    elif attack == "alternative-summary": raw["event_choice"]["alternatives"][0]["evidence"][0]["quote"] = "Summary"
    elif attack == "context-action": rel["relationship"] = "background"
    elif attack == "new-event": rel["event_id"] = "0" * 64
    elif attack == "new-subtype": rel["subtype"] = "purchase"
    elif attack == "schema-bool": raw["schema_version"] = True
    with pytest.raises(api().ComparisonError):
        check(raw, packet, (d,))


@pytest.mark.parametrize("overflow", ["reason_type", "keypoint_type", "keypoints", "evidence", "decisions", "bytes", "nan"])
def test_output_bounds_fail_without_truncation(assets, overflow):
    a, d, _ = source(assets)
    packet = packet_for((a,))
    raw = result(packet, (d,))
    rel = raw["relations"][0]
    if overflow == "reason_type": rel["reason"] = ["not a string"]
    elif overflow == "keypoint_type": rel["keypoints"] = [123]
    elif overflow == "keypoints": rel["keypoints"] *= 9
    elif overflow == "evidence": rel["evidence"] *= 17
    elif overflow == "decisions": raw["relations"] *= 101
    elif overflow == "bytes": raw["unexpected"] = "x" * api().MAX_RESULT_BYTES
    elif overflow == "nan": raw["unexpected"] = float("nan")
    if overflow == "bytes":
        assert len(json.dumps(raw).encode()) > api().MAX_RESULT_BYTES
    with pytest.raises(api().ComparisonError):
        check(raw, packet, (d,))


def test_validated_result_is_frozen_and_attaches_owner_binding(assets):
    a, d, _ = source(assets)
    packet = packet_for((a,))
    raw = result(packet, (d,))
    out = check(raw, packet, (d,))
    assert out.unit_id == unit(packet)
    assert (out.profile_id, out.source_store_id) == ("fixture", "store")
    assert out.candidate_article_ids == ("a1",)
    assert out.source_versions[0].source_version_sha256 == d.source_version_sha256
    assert len(out.candidate_sha256) == len(out.result_sha256) == len(out.input_sha256) == 64
    assert api().ValidatedDecision.model_validate_json(out.model_dump_json()) == out
    with pytest.raises(ValueError):
        out.unit_id = "x"
    raw["relations"][0]["reason"] = "Caller mutation"
    assert out.relations[0].relation.reason == "Source supports this target and role."


@pytest.mark.parametrize("missing", [None, "evidence", "subject_claim_ids", "role_claim_ids"])
def test_negative_stock_promotion_requires_explicit_source_target_role(assets, missing):
    a, d, _ = source(assets)
    packet = packet_for((a,), event=False)
    raw = result(packet, (d,))
    negative = {k: v for k, v in raw["relations"][0].items() if k not in {"relationship", "keypoints"}}
    negative.update(role="entry", subtype="entry", role_claim_ids=["c1"])
    raw["relations"] = [relation(d, packet.scope.targets[0], kind="background")]
    raw["negative_stock_decisions"] = [negative]
    if missing:
        negative[missing] = []
        with pytest.raises(api().ComparisonError):
            check(raw, packet, (d,))
    else:
        out = check(raw, packet, (d,))
        assert out.negative_stock_decisions[0].eligibility.action == "none"
        assert out.relations[0].eligibility.action == "background_relation"
        raw["relations"].append(relation(d, packet.scope.targets[0], role="entry", subtype="entry"))
        with pytest.raises(api().ComparisonError):
            check(raw, packet, (d,))


@pytest.mark.parametrize("kind", ["rejection", "suppression", "focus", "uncertainty"])
def test_protected_or_uncertain_context_is_not_automatic(assets, kind):
    a, d, _ = source(assets)
    packet = packet_for((a,))
    if kind == "rejection":
        packet = packet.model_copy(update={"rejections": (row("sa_pick_article_decisions", "reject1",
            lineage_id=7, article_id="a1", role="entry", event_anchor_date="2026-10-19",
            decision="rejected", reason_code="human_rejected"),)})
    elif kind == "suppression":
        packet = packet.model_copy(update={"suppressions": (row("sa_article_review_suppressions", "sup1",
            article_id="a1", level="stock", target_key="ACME", identity_id="ACME", period_id="period1",
            kind="stock", role="entry", subtype="entry", event_id=unit(packet), blocks_stock_promotion=1,
            source_version_sha256=d.source_version_sha256, actor="human", released_at=None),)})
    elif kind == "focus":
        packet = packet.model_copy(update={"overrides": (row("sa_article_focus_overrides", "period1",
            period_id="period1", article_id=None, actor="human", revision=1, released_at=None),)})
    else:
        p = packet.periods[0]
        packet = packet.model_copy(update={"periods": (p.model_copy(update={"uncertainties": (
            row("sa_portfolio_period_state", "uncertain1", lineage_ids=[7], security_key="ACME",
                state="uncertain", reason_code="boundary_uncertain"),)}),)})
    assert check(result(packet, (d,)), packet, (d,)).relations[0].eligibility.action == "none"


@pytest.mark.parametrize("retired", [False, True])
@pytest.mark.parametrize("negative", [False, True])
def test_stock_human_protection_is_active_only_but_history_stays_in_both_fences(assets, retired, negative):
    a, d, _ = source(assets)
    packet = packet_for((a,))
    before = row("sa_pick_article_links", "1", link_id=1, lineage_id=7, article_id=a.article_id,
        role="entry", event_anchor_date="2026-10-19", link_source="user", evidence_codes="[]",
        revoked_at="2026-10-19T00:00:00+00:00" if retired else None)
    link = StockLinkInput(link_id="1", article_id=a.article_id, lineage_id=7, period_id="period1",
        role="entry", source="user", human_protected=True, before_image=before, provenance=None)
    packet = packet.model_copy(update={"stock_links": (link,)})
    raw = result(packet, (d,))
    if negative:
        raw["negative_stock_decisions"] = [{k: v for k, v in raw["relations"][0].items()
                                            if k not in {"relationship", "keypoints"}}]
        raw["relations"] = []
        raw["event_choice"]["selected_article_id"] = None
        raw["event_choice"]["alternatives"][0]["assessment"] = "not_supported"
    out = check(raw, packet, (d,))
    eligibility = (out.negative_stock_decisions if negative else out.relations)[0].eligibility
    assert eligibility.outcome == ("auto_eligible" if retired else "exception")
    assert ("protected_stock_link" in eligibility.reasons) is not retired

    changed_row = row(before.table, before.key, **dict(before.data, evidence_codes='["historical-evidence"]'))
    changed = packet.model_copy(update={"stock_links": (link.model_copy(update={"before_image": changed_row}),)})
    assert decision_fingerprint(packet, unit_id=unit(packet), image_versions=()) != decision_fingerprint(
        changed, unit_id=unit(packet), image_versions=())
    args = dict(dossier_hashes=("a" * 64,), generation=json.loads(d.provenance.generation_json))
    assert comparison_key({"packet": packet, "unit_id": unit(packet)}, **args) != comparison_key(
        {"packet": changed, "unit_id": unit(packet)}, **args)


def test_identity_and_candidate_changes_change_fences(assets):
    a, d, _ = source(assets)
    b, rival, _ = source(assets, "a2")
    packet = packet_for((a,))
    before = check(result(packet, (d,)), packet, (d,))
    identity = packet.identities[0]
    changed = packet.model_copy(update={"identities": (identity.model_copy(update={
        "symbols": ("RENAMED",), "lineage_symbols": (LineageSymbol(lineage_id=7, symbol="RENAMED"),)}),)})
    after = check(result(changed, (d,)), changed, (d,))
    assert before.input_sha256 != after.input_sha256
    changed = packet_for((a, b))
    after = check(result(changed, (d, rival)), changed, (d, rival))
    assert before.input_sha256 != after.input_sha256
    assert before.candidate_sha256 != after.candidate_sha256


@pytest.mark.parametrize("tamper", ["pixels", "generation", "quote", "coverage"])
def test_cached_dossier_revalidated_against_semantic_version_and_generation(assets, tamper):
    a, d, _ = source(assets, n=1)
    data = d.model_dump(mode="json")
    if tamper == "pixels":
        data["provenance"]["image_versions"][0]["decoded_pixel_sha256"] = "0" * 64
        data["claims"][0]["evidence"][-1]["decoded_pixel_sha256"] = "0" * 64
    elif tamper == "generation":
        generation = json.loads(data["provenance"]["generation_json"])
        generation["model"] = "other-model"
        data["provenance"]["generation_json"] = json.dumps(generation)
    elif tamper == "quote": data["claims"][0]["evidence"][0]["quote"] = "Forged quote"
    else: data["coverage"]["paragraph_ids"] = []
    cached = ArticleDossier.model_validate_json(json.dumps(data))
    with pytest.raises(api().ComparisonError):
        build(packet_for((a,)), (cached,), assets)


def test_actual_frozen_period_and_implicit_event_target_are_supported(tmp_path, assets):
    path = tmp_path / "fixture.db"
    writer, projection = create_review_case(path)
    body = "QXAT revenue and valuation support the investment thesis."
    capture = dict(schema_version=1, extractor_version=2, links=dict(observed=0, retained=0),
                   images=dict(observed=0, retained=0), unsupported_embeds=0)
    writer.execute("UPDATE sa_articles SET body_markdown=?,body_capture_json=?", (body, encode_capture(body, capture)))
    writer.commit()
    writer.close()
    pid = next(iter(projection.periods))
    key = EventKey(lineage_id=70, period_id=pid, role="entry", event_anchor_date="2026-10-15")
    with read_snapshot(path) as conn:
        packet = freeze_review_input(conn, scope=ReviewScope(mode="events", event_keys=(key,),
            allow_v12_fixture_state=True), profile_id="fixture", source_store_id="fixture-store")
    assert packet.periods[0].facts.data["state"] == "current"
    a = packet.articles[0]
    images = prepare(a, assets)
    d = validate(raw_result(request(a, images, assets), a, images), a, images)
    payload = json.loads(build(packet, (d,), assets)["content"][0]["text"])
    assert payload["context"]["targets"] == [ResearchTarget(level="stock", target_key="QXAT",
        identity_id="QXAT", period_id=pid).model_dump(mode="json")]
    fixture = packet.model_copy(update={"scope": packet.scope.model_copy(update={
        "targets": (ResearchTarget(level="stock", target_key="QXAT", identity_id="QXAT", period_id=pid),)})})
    out = check(result(fixture, (d,)), packet, (d,))
    assert out.relations[0].eligibility.action == "stock_link"


def test_contextual_event_outcome_is_resolved_outside_pending_queue(assets):
    a, d, _ = source(assets)
    packet = packet_for((a,))
    raw = result(packet, (d,))
    raw["event_choice"]["selected_article_id"] = None
    raw["event_choice"]["alternatives"][0]["assessment"] = "not_supported"
    raw["relations"] = [relation(d, packet.scope.targets[0], kind="background")]
    out = check(raw, packet, (d,))
    assert out.event_outcome == "resolved_contextual"
    assert out.relations[0].eligibility.action == "background_relation"
    assert not out.relations[0].eligibility.pending_event


def test_event_unit_cannot_bypass_choice_with_non_event_stock_action(assets):
    a, d, _ = source(assets)
    packet = packet_for((a,))
    raw = result(packet, (d,))
    raw["relations"] = [relation(d, packet.scope.targets[0], role="entry", subtype="entry")]
    with pytest.raises(api().ComparisonError):
        check(raw, packet, (d,))


def test_neighbor_rejection_does_not_affect_unit_or_fingerprint(assets):
    a, d, _ = source(assets)
    packet = packet_for((a,))
    before = check(result(packet, (d,)), packet, (d,))
    changed = packet.model_copy(update={"rejections": (row("sa_pick_article_decisions", "neighbor",
        lineage_id=7, article_id="a1", role="entry", event_anchor_date="2020-01-01",
        decision="rejected", reason_code="human_rejected"),)})
    after = check(result(changed, (d,)), changed, (d,))
    assert after == before


def test_all_cited_images_can_exceed_twenty_across_candidates(assets):
    sources = [source(assets, f"a{i}", 9) for i in range(3)]
    articles = tuple(s[0] for s in sources)
    dossiers = []
    for _, d, _ in sources:
        data = d.model_dump(mode="json")
        data["claims"][0]["evidence"] = [dict(kind="image", source_version_sha256=d.source_version_sha256, **v)
            for v in d.provenance.fingerprint_image_versions]
        dossiers.append(ArticleDossier.model_validate_json(json.dumps(data)))
    req = build(packet_for(articles), tuple(dossiers), assets)
    assert len([b for b in req["content"] if b["type"] == "image"]) == 27


def test_headline_cannot_admit_full_exit(assets):
    a, d, _ = source(assets, title="Sold Our Entire Position", body="We trimmed one tranche; another remains invested.")
    packet = packet_for((a,), role="exit", state="current", entry="2026-10-01")
    out = check(result(packet, (d,)), packet, (d,))
    assert out.relations[0].eligibility.action == "none"
    assert "role_not_admitted" in out.relations[0].eligibility.reasons


def test_old_canonical_article_cannot_supply_later_addition(assets):
    a, d, _ = source(assets)
    packet = packet_for((a,), entry="2026-10-01", anchor="2026-11-01")
    raw = result(packet, (d,))
    raw["relations"][0]["subtype"] = "addition"
    assert check(raw, packet, (d,)).relations[0].eligibility.action == "none"


@pytest.mark.parametrize("kind", ["substantive_update", "unrelated"])
def test_competing_relationship_labels_cannot_duplicate_or_contradict_stock_action(assets, kind):
    a, d, _ = source(assets)
    packet = packet_for((a,), event=False)
    raw = result(packet, (d,))
    raw["relations"].append(relation(d, packet.scope.targets[0], kind=kind))
    with pytest.raises(api().ComparisonError):
        check(raw, packet, (d,))


def test_reason_keypoint_boundaries_count_codepoints_not_utf8_bytes(assets):
    a, d, _ = source(assets)
    packet = packet_for((a,), event=False)
    raw = result(packet, (d,))
    raw["relations"][0].update(reason="\u5206" * 1000, keypoints=["\u5206" * 1000] * 8)
    out = check(raw, packet, (d,))
    assert len(out.relations[0].relation.reason) == 1000
    assert len(out.relations[0].relation.keypoints) == 8


def test_serialized_byte_bound_rejects_otherwise_valid_result(assets, monkeypatch):
    monkeypatch.setattr(api(), "MAX_RESULT_BYTES", 1048576)
    a, d, _ = source(assets)
    targets = tuple(ResearchTarget(level="market", target_key=f"market{i}") for i in range(100))
    packet = packet_for((a,), event=False, targets=targets)
    raw = result(packet, (d,))
    raw["relations"] = [relation(d, t, kind="background") for t in targets]
    assert len(check(raw, packet, (d,)).relations) == 100
    for rel in raw["relations"]:
        rel["reason"] = "\u5206" * 1000
        rel["keypoints"] = ["\u5206" * 1000] * 8
    assert len(json.dumps(raw, ensure_ascii=False).encode()) > 1048576
    with pytest.raises(api().ComparisonError):
        check(raw, packet, (d,))


def test_empty_candidates_are_not_a_resolved_contextual_event(assets):
    packet = packet_for(())
    raw = dict(schema_version=5, gap_assessments=[], input_claim_inventory=[], relations=[], negative_stock_decisions=[],
        event_choice=dict(event_id=unit(packet), selected_article_id=None, alternatives=[]))
    out = check(raw, packet, ())
    assert out.event_outcome == "exception"
    assert out.relations == ()


@pytest.mark.parametrize("month,offset", [(7, "-04:00"), (1, "-05:00")])
@pytest.mark.parametrize("boundary,day_delta,hour,want", [
    ("entry", -1, 23, "none"), ("entry", 0, 0, "stock_link"),
    ("exit", 0, 23, "stock_link"), ("exit", 1, 0, "none"),
    ("window", -4, 23, "none"), ("window", -3, 0, "stock_link"),
    ("window", 3, 23, "stock_link"), ("window", 4, 0, "none"),
])
def test_publication_instants_use_new_york_boundaries(assets, month, offset, boundary, day_delta, hour, want):
    anchor = f"2026-{month:02}-19"
    local_day = datetime.fromisoformat(anchor) + timedelta(days=day_delta)
    local = datetime.fromisoformat(f"{local_day.date()}T{hour:02}:30:00{offset}")
    values = (local.isoformat(), local.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
              local.astimezone(ZoneInfo("Asia/Taipei")).isoformat())
    outcomes = []
    for value in values:
        a = make_article(0).model_copy(update={"publication_value": value, "publication_precision": "timestamp"})
        images = prepare(a, assets)
        d = validate(raw_result(request(a, images, assets), a, images), a, images)
        packet = packet_for((a,), anchor=anchor, entry=anchor if boundary == "entry" else f"2026-{month:02}-01",
            role="exit" if boundary == "exit" else "update" if boundary == "window" else "entry",
            state="closed" if boundary == "exit" else "current", addition=boundary == "window")
        raw = result(packet, (d,))
        if boundary == "window":
            raw["relations"][0]["subtype"] = "addition"
        build(packet, (d,), assets)
        eligibility = check(raw, packet, (d,)).relations[0].eligibility
        outcomes.append((eligibility.action, eligibility.reasons))
    assert [action for action, _ in outcomes] == [want] * 3
    assert outcomes[0] == outcomes[1] == outcomes[2]


@pytest.mark.parametrize("month", [1, 7])
def test_date_only_publication_is_not_shifted_to_previous_new_york_day(assets, month):
    value = f"2026-{month:02}-19"
    a = make_article(0).model_copy(update={"publication_value": value})
    images = prepare(a, assets)
    d = validate(raw_result(request(a, images, assets), a, images), a, images)
    packet = packet_for((a,), entry=value, anchor=value)
    assert check(result(packet, (d,)), packet, (d,)).relations[0].eligibility.action == "stock_link"


def counterclaim_case(assets, mode, *, disposition="qualifying", subjectless=False):
    passages = dict(qualifying="Acme's optimistic margin forecast faces a risk from higher input costs.",
        irrelevant="Beta's margin forecast faces higher input costs, independently of Acme.",
        identity_conflict="The named company was Beta, not Acme; the original identification was incorrect.",
        role_conflict="Correction: we did not add Acme; the earlier transaction statement was incorrect.",
        relationship_conflict="Correction: Acme is only a quoted example, not a subject of our analysis.")
    a = make_article(0, body="We added Acme today; its revenue growth supports our updated analysis.\n\n" + passages[disposition])
    images = prepare(a, assets)
    raw_a = raw_result(request(a, images, assets), a, images)
    raw_a["claims"][0].update(kind="event_language", text=a.paragraphs[0].text)
    p = a.paragraphs[1]
    refs = [dict(kind="paragraph", source_version_sha256=raw_a["source_version_sha256"],
        paragraph_id=p.id, start=p.start, end=p.end, quote=p.text)]
    raw_a["claims"].append(dict(id="risk", kind="counterevidence", text=p.text,
        subject_ids=[] if subjectless else ["s2" if disposition == "irrelevant" else "s1"], evidence=refs))
    d = validate(raw_a, a, images)
    targets = (ResearchTarget(level="market", target_key="US"),) if mode == "market" else None
    packet = packet_for((a,), event=mode == "event", targets=targets)
    raw = result(packet, (d,))
    if mode in {"background", "incidental", "market"}:
        raw["relations"] = [relation(d, packet.scope.targets[0], kind="incidental" if mode == "incidental" else "background")]
    assessment = dict(claim_id="risk", disposition=disposition, reason={
        "qualifying": "Input-cost risk qualifies the forecast, not the identity, reported addition or relationship.",
        "irrelevant": "The counterclaim concerns Beta, not the supplied Acme target.",
        "identity_conflict": "The correction contradicts the selected company identity.",
        "role_conflict": "The correction explicitly denies the proposed addition.",
        "relationship_conflict": "The correction denies the proposed relationship to the target.",
    }[disposition], evidence=deepcopy(refs))
    rel = raw["relations"][0]
    rel["evidence"].extend(deepcopy(refs))
    rel["counterclaim_assessments"] = [deepcopy(assessment)]
    if disposition.endswith("_conflict"):
        rel["contradiction_claim_ids"] = ["risk"]
    if mode == "negative":
        rel.update(role="entry", subtype="entry", role_claim_ids=["c1"])
        raw["negative_stock_decisions"] = [{k: v for k, v in rel.items() if k not in {"relationship", "keypoints"}}]
        raw["relations"] = []
    if raw["event_choice"]:
        alt = raw["event_choice"]["alternatives"][0]
        alt["counterclaim_assessments"] = [deepcopy(assessment)]
        alt["evidence"].extend(deepcopy(refs))
    return packet, d, raw


@pytest.mark.parametrize("mode", ["event", "stock_analysis", "background", "incidental", "market", "negative"])
@pytest.mark.parametrize("subjectless", [False, True])
def test_qualifying_counterclaim_does_not_veto_relationship(assets, mode, subjectless):
    packet, d, raw = counterclaim_case(assets, mode, subjectless=subjectless)
    payload = json.loads(build(packet, (d,), assets)["content"][0]["text"])
    assert len(payload["dossiers"][0]["claims"]) == len(payload["original_passages"]) == 2
    out = check(raw, packet, (d,))
    record = out.negative_stock_decisions[0] if mode == "negative" else out.relations[0]
    expected = "none" if mode == "negative" else "background_relation" if mode in {
        "background", "incidental", "market"} else "stock_link"
    assert record.eligibility.action == expected
    assert not record.eligibility.pending_event
    decision = record.decision if mode == "negative" else record.relation
    assert decision.counterclaim_assessments[0].disposition == "qualifying"
    assert decision.counterclaim_assessments[0].evidence[0] == d.claims[1].evidence[0]
    assert out.input_claim_inventory[0].claim_ids == ("c1", "risk")
    if mode == "event":
        assert out.event_outcome == "resolved"


@pytest.mark.parametrize("mode", ["event", "stock_analysis", "background", "negative"])
@pytest.mark.parametrize("disposition", ["identity_conflict", "role_conflict", "relationship_conflict"])
def test_explicit_counterclaim_conflict_blocks_action(assets, mode, disposition):
    packet, d, raw = counterclaim_case(assets, mode, disposition=disposition)
    out = check(raw, packet, (d,))
    eligibility = (out.negative_stock_decisions[0] if mode == "negative" else out.relations[0]).eligibility
    assert eligibility.action == "none"
    assert "contradictory_evidence" in eligibility.reasons
    assert eligibility.pending_event == (mode == "event")


@pytest.mark.parametrize("event", [False, True])
@pytest.mark.parametrize("mode", ["conflict", "explicit-assertion", "qualifying"])
def test_unrelated_contradiction_is_exception_not_event_resolution(assets, event, mode):
    conflict = mode != "qualifying"
    correction = ("Acme is the subject of our analysis and we added shares today."
                  if conflict else "Acme faces a business risk from higher input costs.")
    a = make_article(0, body="Acme is unrelated to this article.\n\n" + correction)
    images = prepare(a, assets)
    raw_a = raw_result(request(a, images, assets), a, images)
    raw_a["claims"][0]["text"] = a.paragraphs[0].text
    p = a.paragraphs[1]
    refs = [dict(kind="paragraph", source_version_sha256=raw_a["source_version_sha256"],
        paragraph_id=p.id, start=p.start, end=p.end, quote=p.text)]
    raw_a["claims"].append(dict(id="risk", kind="assertion" if mode == "explicit-assertion"
        else "counterevidence", text=p.text, subject_ids=["s1"], evidence=refs))
    d = validate(raw_a, a, images)
    packet = packet_for((a,), event=event)
    raw = result(packet, (d,))
    rel = relation(d, packet.scope.targets[0], kind="unrelated")
    rel["evidence"].extend(deepcopy(refs))
    rel["contradiction_claim_ids"] = ["risk"] if conflict else []
    assessments = [] if mode == "explicit-assertion" else [dict(claim_id="risk",
        disposition="relationship_conflict" if conflict else "qualifying",
        reason="The correction denies unrelatedness." if conflict else
            "Business risk does not contradict the unrelated classification.", evidence=deepcopy(refs))]
    rel["counterclaim_assessments"] = assessments
    raw["relations"] = [rel]
    if event:
        raw["event_choice"]["selected_article_id"] = None
        alt = raw["event_choice"]["alternatives"][0]
        alt.update(assessment="not_supported", counterclaim_assessments=deepcopy(assessments))
        alt["evidence"].extend(deepcopy(refs))
    payload = json.loads(build(packet, (d,), assets)["content"][0]["text"])
    assert len(payload["dossiers"][0]["claims"]) == len(payload["original_passages"]) == 2
    out = check(raw, packet, (d,))
    assert out.event_outcome == ("not_applicable" if not event else
                                 "exception" if conflict else "resolved_contextual")
    eligibility = out.relations[0].eligibility
    assert eligibility.outcome == ("exception" if conflict else "audit_only")
    assert eligibility.reasons == (("contradictory_evidence",) if conflict else ())
    assert eligibility.action == "none" and not eligibility.pending_event
    assert out.negative_stock_decisions == ()
    assert out.relations[0].relation.event_id is None
    assert out.relations[0].relation.role is None and out.relations[0].relation.subtype is None
    assert out.input_claim_inventory[0].claim_ids == ("c1", "risk")
    assert out.relations[0].relation.evidence[-1] == d.claims[1].evidence[0]


@pytest.mark.parametrize("attack", ["missing-field", "omitted", "duplicate", "unknown", "not-counterclaim",
    "disposition", "empty-reason", "reason-type", "extra-field", "forged-quote", "wrong-claim-ref",
    "uncited-in-parent", "coverage-omission", "false-contradiction", "conflict-not-surfaced"])
def test_counterclaim_dispositions_are_exhaustive_closed_and_source_bound(assets, attack):
    packet, d, raw = counterclaim_case(assets, "stock_analysis",
        disposition="role_conflict" if attack == "conflict-not-surfaced" else "qualifying")
    rel = raw["relations"][0]
    item = rel["counterclaim_assessments"][0]
    if attack == "missing-field": del rel["counterclaim_assessments"]
    elif attack == "omitted": rel["counterclaim_assessments"] = []
    elif attack == "duplicate": rel["counterclaim_assessments"] *= 2
    elif attack == "unknown": item["claim_id"] = "unknown"
    elif attack == "not-counterclaim": item["claim_id"] = "c1"
    elif attack == "disposition": item["disposition"] = "ignore"
    elif attack == "empty-reason": item["reason"] = ""
    elif attack == "reason-type": item["reason"] = ["not a string"]
    elif attack == "extra-field": item["approval"] = True
    elif attack == "forged-quote": item["evidence"][0]["quote"] = "Rewritten summary"
    elif attack == "wrong-claim-ref": item["evidence"] = [deepcopy(rel["evidence"][0])]
    elif attack == "uncited-in-parent": rel["evidence"].pop()
    elif attack == "coverage-omission": raw["input_claim_inventory"][0]["claim_ids"] = ["c1"]
    elif attack == "false-contradiction": rel["contradiction_claim_ids"] = ["risk"]
    elif attack == "conflict-not-surfaced": rel["contradiction_claim_ids"] = []
    with pytest.raises(api().ComparisonError):
        check(raw, packet, (d,))


@pytest.mark.parametrize("mode", ["event", "background", "negative"])
def test_omitted_counterclaim_disposition_fails_for_each_surface(assets, mode):
    packet, d, raw = counterclaim_case(assets, mode)
    if mode == "event":
        raw["event_choice"]["alternatives"][0]["counterclaim_assessments"] = []
    elif mode == "negative":
        raw["negative_stock_decisions"][0]["counterclaim_assessments"] = []
    else:
        raw["relations"][0]["counterclaim_assessments"] = []
    with pytest.raises(api().ComparisonError):
        check(raw, packet, (d,))


def test_conflicting_alternative_cannot_be_selected_as_supported(assets):
    packet, d, raw = counterclaim_case(assets, "event", disposition="identity_conflict")
    rel = raw["relations"][0]
    rel["counterclaim_assessments"][0]["disposition"] = "qualifying"
    rel["contradiction_claim_ids"] = []
    out = check(raw, packet, (d,))
    assert out.event_outcome == "exception"
    assert out.relations[0].eligibility.action == "none"


def test_explicit_irrelevance_is_retained_not_silently_omitted(assets):
    packet, d, raw = counterclaim_case(assets, "stock_analysis", disposition="irrelevant")
    out = check(raw, packet, (d,))
    assert out.relations[0].eligibility.outcome == "auto_eligible"
    assert out.relations[0].relation.counterclaim_assessments[0].disposition == "irrelevant"


def test_counterclaim_used_as_context_support_is_not_blanket_conflict(assets):
    packet, d, raw = counterclaim_case(assets, "background")
    raw["relations"][0]["subject_claim_ids"] = ["risk"]
    assert check(raw, packet, (d,)).relations[0].eligibility.action == "background_relation"


def test_non_counterclaim_explicit_contradiction_still_blocks(assets):
    packet, d, raw = counterclaim_case(assets, "stock_analysis")
    raw["relations"][0]["contradiction_claim_ids"] = ["c1"]
    out = check(raw, packet, (d,))
    assert out.relations[0].eligibility.action == "none"
    assert "contradictory_evidence" in out.relations[0].eligibility.reasons
