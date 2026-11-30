"""Unresolved targets cannot authorize corrections, even through direct owner calls."""

import asyncio
import json

import pytest

from src.sa.article_relationship_owner import preview_review_unit
from src.sa.article_review_evidence import ResearchTarget, ReviewScope
from src.sa.article_review_reader import read_review
from tests.sa_period_article_fixtures import link
from tests.test_sa_article_relationship_owner import case as owner_case, journal, apply, dump
from tests.test_sa_article_review_answer_states import abstention
from tests.test_sa_article_review_batches import batch_case, private_config, policy, preview
from tests.test_sa_article_review_executor import setup
from tests.test_sa_article_review_group_slots import independent_case, _targeted_transport
from tests.test_sa_article_review_store import AT


def no_answer(raw, target, *, explicit):
    raw["relations"] = []
    raw["negative_stock_decisions"] = []
    if explicit:
        raw["abstentions"] = [abstention(raw["input_claim_inventory"][0]["article_id"], target)]


@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("correction", ["none", "stock", "background"])
def test_owner_and_preview_refuse_pure_unresolved_result_without_any_database_changes(owner_case, explicit, correction):
    conn, store, target = owner_case
    selected, backgrounds = (), ()
    if correction == "stock":
        selected = (link(conn, 70, "a000", "update", None, link_id=117),)
        conn.commit()
    elif correction == "background":
        receipt = apply(owner_case, **journal(owner_case, kind="background"))
        backgrounds = (receipt.background_relation_ids[0].relation_id,)
    args = journal(owner_case, selected=selected, backgrounds=backgrounds, correction=correction != "none",
                   mutate_result=lambda raw: no_answer(raw, target, explicit=explicit), event=False)
    before = dump(conn)
    conn.execute("BEGIN")
    try:
        with pytest.raises(ValueError, match="relationship_no_decidable_actions"):
            preview_review_unit(conn, **{k: v for k, v in args.items() if k != "replay_key"})
    finally:
        conn.rollback()
    assert dump(conn) == before
    with pytest.raises(ValueError, match="relationship_no_decidable_actions"):
        apply(owner_case, **args)
    assert dump(conn) == before


@pytest.mark.parametrize("explicit", [False, True])
def test_owner_applies_answered_stock_without_revoking_unresolved_selected_background(owner_case, explicit):
    conn, store, stock = owner_case
    market = ResearchTarget(level="market", target_key="US")
    receipt = apply(owner_case, **journal(owner_case, kind="background", target=market))
    rid = receipt.background_relation_ids[0].relation_id
    before = dict(conn.execute("SELECT * FROM sa_article_background_relations WHERE relation_id=?", (rid,)).fetchone())
    def missing_market(raw):
        if explicit:
            raw["abstentions"] = [abstention("a000", market)]
    args = journal(owner_case, targets=(stock, market), backgrounds=(rid,), correction=True,
                   mutate_result=missing_market)
    output = apply(owner_case, **args)
    assert len(output.stock_link_ids) == 1
    assert not output.revoked_stock_link_ids and not output.revoked_background_relation_ids
    assert dict(conn.execute("SELECT * FROM sa_article_background_relations WHERE relation_id=?", (rid,)).fetchone()) == before


def silence_transport(fake, target, *, explicit, keep_stock=False):
    original = fake.run
    async def answer(**kwargs):
        reply = await original(**kwargs)
        if kwargs["request"]["stage"] == "comparison":
            raw = json.loads(reply.raw_json)
            if keep_stock:
                if explicit:
                    raw["abstentions"] = [abstention(raw["input_claim_inventory"][0]["article_id"], target)]
            else:
                no_answer(raw, target, explicit=explicit)
            reply = reply.model_copy(update={"raw_json": json.dumps(raw)})
        return reply
    fake.run = answer


def single_event_scope(case, targets):
    case[0].execute("DELETE FROM sa_articles WHERE article_id != 'a000'")
    case[0].commit()
    return case[3].model_copy(update={"targets": tuple(targets)})


@pytest.mark.parametrize("explicit", [False, True])
def test_executor_keeps_selected_stock_and_reads_explicit_or_missing_status(batch_case, explicit):
    conn, store, _, original, _ = batch_case
    target = original.targets[0]
    lid = link(conn, 70, "a000", None, None, link_id=117, period_id=target.period_id)
    conn.commit()
    before = dict(conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (lid,)).fetchone())
    scope = ReviewScope(mode="articles", article_ids=("a000",), targets=(target,), link_ids=(str(lid),))
    pre = preview(batch_case, scope)
    selected = policy(correction_enabled=True, selected_link_ids=(lid,),
                      before_images=[s.model_dump(mode="json") for s in pre.packet.selected_before_images])
    executor, fake, bid = setup(batch_case, scope=scope, selected_policy=selected)
    silence_transport(fake, target, explicit=explicit)
    state = asyncio.run(executor.run(bid))
    assert not state["receipts"] and not state["errors"], state
    assert state["state"] == "completed"
    assert dict(conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (lid,)).fetchone()) == before
    assert conn.execute("SELECT COUNT(*) FROM sa_article_review_receipts").fetchone()[0] == 0
    expected = "unable_to_judge" if explicit else "not_answered"
    for view in ("units", "decisions", "exceptions"):
        page = read_review(store.db_path, batch_id=bid, view=view, assets=store.assets)
        assert page["status"] == "ok", page
        assert len(page["rows"]) == 1, page
        row = page["rows"][0]
        assert row["decision_status"] == expected
        item = row["undecided_targets"][0]
        assert item["decision_status"] == expected and item["article_id"] == "a000"
        assert item["reason_code"] == ("subject_ambiguous" if explicit else None)
        assert item["reason"] == (abstention("a000", target)["reason"] if explicit else None)
        assert item["missing_evidence"] == (abstention("a000", target)["missing_evidence"] if explicit else None)


@pytest.mark.parametrize("explicit", [False, True])
def test_executor_preserves_a_valid_peer_and_reports_only_the_unanswered_target(batch_case, explicit):
    stock = batch_case[3].targets[0]
    market = ResearchTarget(level="market", target_key="US")
    scope = single_event_scope(batch_case, (stock, market))
    executor, fake, bid = setup(batch_case, scope=scope)
    silence_transport(fake, market, explicit=explicit, keep_stock=True)
    state = asyncio.run(executor.run(bid))
    assert state["state"] == "completed" and len(state["receipts"]) == 1, state
    assert len(state["receipts"][0]["stock_link_ids"]) == 1
    assert not state["receipts"][0]["revoked_stock_link_ids"]
    page = read_review(batch_case[1].db_path, batch_id=bid, view="decisions", assets=batch_case[1].assets)
    assert page["status"] == "ok", page
    assert [r["target"] for r in page["rows"][0]["relations"]] == [stock.model_dump(mode="json")]
    assert [r["target"] for r in page["rows"][0]["undecided_targets"]] == [market.model_dump(mode="json")]


def test_abstention_original_citations_are_readable_without_relationship_writes(batch_case):
    from src.sa.article_review_reader import read_review_evidence

    store, target = batch_case[1], batch_case[3].targets[0]
    scope = ReviewScope(mode="articles", article_ids=("a000",), targets=(target,))
    executor, fake, bid = setup(batch_case, scope=scope)
    original = fake.run
    cited = []
    async def abstain_with_sources(**kwargs):
        response = await original(**kwargs)
        if kwargs["request"]["stage"] == "comparison":
            raw = json.loads(response.raw_json)
            cited.extend(raw["relations"][0]["evidence"])
            no_answer(raw, target, explicit=True)
            raw["abstentions"][0]["evidence"] = cited
            response = response.model_copy(update={"raw_json": json.dumps(raw)})
        return response
    fake.run = abstain_with_sources
    state = asyncio.run(executor.run(bid))
    assert state["state"] == "completed" and not state["receipts"]
    row = read_review(store.db_path, batch_id=bid, view="decisions", assets=store.assets)["rows"][0]
    page = read_review_evidence(store.db_path, decision_id=row["decision_id"], assets=store.assets)
    assert page["status"] == "ok", page
    assert page["rows"] and cited
    for citation in cited:
        shown = next(r for r in page["rows"] if r["kind"] == citation["kind"])
        assert shown["source_version_sha256"] == citation["source_version_sha256"]
        if citation["kind"] == "paragraph":
            assert citation["quote"] in shown["text"]


@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("channel", ["openai", "anthropic", "chatgpt", "claude", "mcp"])
def test_all_read_channels_preserve_unresolved_pair_status_without_writes(batch_case, monkeypatch, explicit, channel):
    from src.tools import sa_tools
    from src.tools.backends.sa_capture_backend import SACaptureBackend
    from src.tools.data_access import DataAccessLayer
    from tests.test_freshness_tool_channels import invoke
    from tests.test_sec_research_tool_adapters import unwrap

    conn, store, _, original, _ = batch_case
    target = original.targets[0]
    scope = ReviewScope(mode="articles", article_ids=("a000",), targets=(target,))
    executor, fake, bid = setup(batch_case, scope=scope)
    silence_transport(fake, target, explicit=explicit)
    state = asyncio.run(executor.run(bid))
    assert state["state"] == "completed" and not state["receipts"], state
    monkeypatch.setattr(sa_tools, "_is_sa_enabled", lambda: True)
    monkeypatch.setenv("ARKSCOPE_ARTICLE_REVIEW_DIR", str(store.assets.root.parent))
    dal = DataAccessLayer(backend=SACaptureBackend(sa_db=str(store.db_path),
                                                 market_db=str(store.db_path.parent / "unused-market.db")))
    args = dict(batch_id=bid, view="decisions", limit=1)
    before, calls = dump(conn), list(fake.calls)
    if channel == "mcp":
        from src.auth_drivers.claude_code_sdk_driver import build_ark_mcp_server
        from src.tools.registry import create_default_registry
        _, tools = build_ark_mcp_server(registry=create_default_registry(), dal=dal, token="offline-placeholder")
        tool = next(t for t in tools if t.name == "get_sa_article_review")
        envelope = asyncio.run(tool.handler(args))
        assert not envelope.get("isError", False)
        assert len(json.dumps(envelope, ensure_ascii=True).encode()) <= 8000
        payload = envelope["content"][0]["text"]
    else:
        payload = asyncio.run(invoke(channel, "get_sa_article_review", args, dal))
    assert len(payload.encode()) <= 8000
    page = unwrap(payload)
    assert page == read_review(store.db_path, assets=store.assets, **args)
    shown = page["rows"][0]["undecided_targets"][0]
    assert shown["decision_status"] == ("unable_to_judge" if explicit else "not_answered")
    assert shown["reason_code"] == ("subject_ambiguous" if explicit else None)
    assert dump(conn) == before and fake.calls == calls


@pytest.mark.parametrize("mode", ["links", "articles"])
def test_unresolved_stock_aliases_remain_suggestions_not_failed_calls(batch_case, mode):
    conn, store, _, original, _ = batch_case
    target = original.targets[0]
    alias = target.model_copy(update={"target_key": "ACME-alias"})
    lid = link(conn, 70, "a000", None, None, link_id=117, period_id=target.period_id)
    conn.commit()
    scope = ReviewScope(mode=mode, article_ids=("a000",) if mode == "articles" else (),
                        link_ids=(str(lid),), targets=(target, alias))
    pre = preview(batch_case, scope)
    selected = policy(correction_enabled=True, selected_link_ids=(lid,),
                      before_images=[s.model_dump(mode="json") for s in pre.packet.selected_before_images])
    executor, fake, bid = setup(batch_case, scope=scope, selected_policy=selected)
    _targeted_transport(fake)
    original_run = fake.run
    async def unresolved_alias(**kwargs):
        response = await original_run(**kwargs)
        if kwargs["request"]["stage"] == "comparison":
            payload = json.loads(kwargs["request"]["content"][0]["text"])
            targets = payload["context"]["targets"]
            if mode == "links" or targets[0]["target_key"] == alias.target_key:
                raw = json.loads(response.raw_json)
                no_answer(raw, target, explicit=False)
                response = response.model_copy(update={"raw_json": json.dumps(raw)})
        return response
    fake.run = unresolved_alias
    before = dict(conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (lid,)).fetchone())
    state = asyncio.run(executor.run(bid))
    assert state["state"] == "completed" and not state["errors"] and not state["receipts"], state
    assert {s["state"] for k, s in state["steps"].items() if k.startswith("comparison:")} == {"suggested"}
    assert dict(conn.execute("SELECT * FROM sa_pick_article_links WHERE link_id=?", (lid,)).fetchone()) == before
    if mode == "links":
        from src.sa.article_review_decisions import ValidatedDecision
        from src.sa.article_relationship_owner import _check_review_group_consistency
        step = next(s for k, s in state["steps"].items() if k.startswith("comparison:"))
        decision = ValidatedDecision.model_validate_json(store.assets.read_blob(step["output_sha256"]))
        assert len(decision.missing_targets) >= 2
        _check_review_group_consistency((decision,))


def test_maximum_unicode_abstention_has_complete_recoverable_read_pages(batch_case):
    from src.sa.article_review_reader import read_review_evidence
    from tests.test_sa_article_review_routes import client_for, HEADERS

    store = batch_case[1]
    targets = tuple(ResearchTarget(level="market", target_key=f"market{i}") for i in range(3))
    scope = ReviewScope(mode="articles", article_ids=("a000",), targets=targets)
    executor, fake, bid = setup(batch_case, scope=scope)
    original = fake.run
    full_reason, full_missing = "\u4e3b" * 1000, "\U00020000" * 1000
    async def long_abstention(**kwargs):
        response = await original(**kwargs)
        if kwargs["request"]["stage"] == "comparison":
            raw = json.loads(response.raw_json)
            raw["relations"] = []
            raw["abstentions"] = [dict(abstention("a000", target),
                reason=full_reason, missing_evidence=full_missing) for target in targets]
            response = response.model_copy(update={"raw_json": json.dumps(raw, ensure_ascii=False)})
        return response
    fake.run = long_abstention
    state = asyncio.run(executor.run(bid))
    assert state["state"] == "completed" and not state["receipts"], state
    for view in ("units", "decisions", "exceptions"):
        options = dict(limit=1)
        while True:
            page = read_review(store.db_path, batch_id=bid, view=view, assets=store.assets, **options)
            assert page["status"] == "ok", page
            assert len(json.dumps(page, ensure_ascii=True).encode()) < 7744
            row = page["rows"][0]
            if row.get("evidence_ref"):
                break
            assert page["pagination"]["next_offset"] is not None
            options.update(offset=page["pagination"]["next_offset"], snapshot_id=page["snapshot_id"])
        assert row["decision_status"] == "unable_to_judge"
        assert row["undecided_count"] == 3 and row["undecided_truncated"]
        assert len(row["undecided_targets"]) == 2
        assert row["undecided_targets"][0]["reason_truncated"]
    did = row["evidence_ref"]["decision_id"]
    recovered = {}
    offset, text_offset, snapshot = 0, 0, None
    while offset is not None:
        page = read_review_evidence(store.db_path, decision_id=did, offset=offset, limit=1,
            text_offset=text_offset, text_limit=200, snapshot_id=snapshot, assets=store.assets)
        assert page["status"] == "ok", page
        assert len(json.dumps(page, ensure_ascii=True).encode()) < 7744
        snapshot = page["snapshot_id"]
        answer = page["rows"][0]
        assert answer["kind"] == "target_answer"
        assert answer["decision_status"] == "unable_to_judge" and answer["reason_code"] == "subject_ambiguous"
        key = answer["target"]["target_key"], answer["field"]
        recovered[key] = recovered.get(key, "") + answer["text"]
        text_offset = answer["text_pagination"]["next_offset"]
        if text_offset is None:
            offset, text_offset = page["pagination"]["next_offset"], 0
    assert recovered == {(t.target_key, field): text for t in targets for field, text in (
        ("reason", full_reason), ("missing_evidence", full_missing))}


def test_unrelated_and_missing_peer_does_not_defer_other_valid_stock_write(batch_case):
    from tests.test_sa_article_review_decisions import relation

    stock = batch_case[3].targets[0]
    market = ResearchTarget(level="market", target_key="US")
    batch_case[0].execute("DELETE FROM sa_articles WHERE article_id='a002'")
    batch_case[0].execute("UPDATE sa_articles SET published_date='2026-11-15' WHERE article_id='a000'")
    batch_case[0].commit()
    scope = batch_case[3].model_copy(update={"article_ids": ("a000",), "targets": (stock, market)})
    executor, fake, bid = setup(batch_case, scope=scope)
    original = fake.run
    async def audit_and_apply(**kwargs):
        response = await original(**kwargs)
        if kwargs["request"]["stage"] == "comparison":
            raw = json.loads(response.raw_json)
            aid = raw["input_claim_inventory"][0]["article_id"]
            if aid == "a000":
                raw["relations"] = [relation(fake.dossiers[aid], stock, kind="unrelated")]
                raw["event_choice"] = None
            else:
                raw["relations"].append(relation(fake.dossiers[aid], market, kind="unrelated"))
            response = response.model_copy(update={"raw_json": json.dumps(raw)})
        return response
    fake.run = audit_and_apply
    state = asyncio.run(executor.run(bid))
    assert state["state"] == "completed" and not state["errors"] and len(state["receipts"]) == 2, state
    assert sum(len(r["stock_link_ids"]) for r in state["receipts"]) == 1
    assert batch_case[0].execute("SELECT COUNT(*) FROM sa_article_background_relations").fetchone()[0] == 0
    page = read_review(batch_case[1].db_path, batch_id=bid, view="decisions", assets=batch_case[1].assets)
    row = next(row for row in page["rows"] if row["relations"][0]["article_id"] == "a000")
    assert row["relations"][0]["relationship"] == "unrelated"
    assert row["undecided_targets"][0]["target"] == market.model_dump(mode="json")
    assert row["decision_status"] == "not_answered"


@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("mixed", [False, True])
def test_unresolved_answers_survive_retention_and_never_gain_promotion_actions(batch_case, tmp_path, monkeypatch, explicit, mixed):
    from datetime import timedelta
    from src.sa import article_review_promotion as promotion, article_review_retention as retention
    from src.sa.article_review_reader import read_review_evidence
    from tests.test_sa_article_review_promotion import target_copy, target_assets, audited
    from tests.test_sa_article_review_retention import expire

    conn, store = batch_case[:2]
    stock = batch_case[3].targets[0]
    market = ResearchTarget(level="market", target_key="US")
    targets = (stock, market) if mixed else (stock,)
    unresolved = market if mixed else stock
    scope = (single_event_scope(batch_case, targets) if mixed else
             ReviewScope(mode="articles", article_ids=("a000",), targets=targets))
    target, instance = target_copy(batch_case, tmp_path)
    try:
        executor, fake, bid = setup(batch_case, scope=scope)
        silence_transport(fake, unresolved, explicit=explicit, keep_stock=mixed)
        state = asyncio.run(executor.run(bid))
        assert state["state"] == "completed" and len(state["receipts"]) == int(mixed)
        row = read_review(store.db_path, batch_id=bid, view="decisions", assets=store.assets)["rows"][0]
        did = row["evidence_ref"]["decision_id"]
        before = read_review_evidence(store.db_path, decision_id=did, assets=store.assets, limit=20)
        assert before["status"] == "ok" and any(r["kind"] == "target_answer" for r in before["rows"])
        def forbidden(**kwargs):
            raise AssertionError("stored retention/promotion cannot call providers or prepare images")
        monkeypatch.setattr(fake, "run", forbidden)
        monkeypatch.setattr(executor, "image_preparer", forbidden)
        if mixed:
            manifest, audit, approval = audited(batch_case, bid, instance)
            sealed = promotion.seal_audit(manifest=manifest, audit=audit, approval=approval)
            receipts = promotion.promote_verified_results(target, sealed=sealed, assets=target_assets(target), now=AT)
            assert len(receipts) == 1 and len(receipts[0].stock_link_ids) == 1
            assert not receipts[0].background_relation_ids and not receipts[0].revoked_stock_link_ids
            assert not receipts[0].revoked_background_relation_ids
            readback = read_review_evidence(tmp_path / "target.db", decision_id=receipts[0].decision_ids[0],
                                           assets=target_assets(target), limit=20)
            assert readback["status"] == "ok", readback
            assert [r for r in readback["rows"] if r["kind"] == "target_answer"] == [
                r for r in before["rows"] if r["kind"] == "target_answer"]
        else:
            original_rows = list(target.iterdump())
            with pytest.raises(ValueError, match="review_no_auditable_actions"):
                promotion.build_audit_manifest(store, batch_id=bid)
            assert list(target.iterdump()) == original_rows
        retention.retain_review_reference(store, reference_id="unresolved-hold", purpose="save",
                                          now=AT, article_ids=("a000",))
        expire(store, conn, AT + timedelta(days=45))
        after = read_review_evidence(store.db_path, decision_id=did, assets=store.assets, limit=20)
        assert after["status"] == "ok" and after["rows"] == before["rows"], after
    finally:
        target.close()


@pytest.mark.parametrize("explicit", [False, True])
def test_direct_owner_cannot_revoke_an_unresolved_alias_of_selected_link(batch_case, explicit):
    from src.sa.article_relationship_owner import apply_review_unit
    from src.sa.article_review_decisions import ValidatedDecision

    conn, store = batch_case[:2]
    stock = batch_case[3].targets[0]
    alias = stock.model_copy(update={"target_key": "ACME-alias"})
    lid = link(conn, 70, "a000", None, None, link_id=117, period_id=stock.period_id)
    conn.commit()
    scope = ReviewScope(mode="links", link_ids=(str(lid),), targets=(stock, alias))
    pre = preview(batch_case, scope)
    selected = policy(correction_enabled=True, selected_link_ids=(lid,),
                      before_images=[s.model_dump(mode="json") for s in pre.packet.selected_before_images])
    executor, fake, bid = setup(batch_case, scope=scope, selected_policy=selected)
    original = fake.run
    async def negative_with_unresolved_alias(**kwargs):
        response = await original(**kwargs)
        if kwargs["request"]["stage"] == "comparison":
            raw = json.loads(response.raw_json)
            raw["relations"][0].update(role="entry", subtype="entry",
                role_claim_ids=raw["relations"][0]["subject_claim_ids"])
            raw["negative_stock_decisions"] = [{k: v for k, v in raw["relations"][0].items()
                                                if k not in {"relationship", "keypoints"}}]
            raw["relations"] = []
            if explicit:
                raw["abstentions"] = [abstention("a000", alias)]
            response = response.model_copy(update={"raw_json": json.dumps(raw)})
        return response
    fake.run = negative_with_unresolved_alias
    state = asyncio.run(executor.run(bid))
    assert not state["receipts"] and set(state["errors"].values()) == {"relationship_group_conflicting_decisions"}
    step = next(s for k, s in state["steps"].items() if k.startswith("comparison:"))
    decision = ValidatedDecision.model_validate_json(store.assets.read_blob(step["output_sha256"]))
    args = dict(decision=decision, authorization=dict(store=store, batch_id=step["batch_id"]),
                expected_fingerprint=decision.input_sha256, now=AT)
    before = dump(conn)
    conn.execute("BEGIN")
    try:
        with pytest.raises(ValueError, match="relationship_group_conflicting_decisions"):
            preview_review_unit(conn, **args)
    finally:
        conn.rollback()
    assert dump(conn) == before
    with pytest.raises(ValueError, match="relationship_group_conflicting_decisions"):
        apply_review_unit(conn, replay_key="blocked-alias-owner", **args)
    assert dump(conn) == before
