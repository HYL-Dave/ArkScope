"""Full evidence, bounded admission and fail-closed read-only snapshots."""

import hashlib
import importlib
import json
import socket

import pytest
from pydantic import ValidationError

from src import sa_article_reconciliation_store as reconciliation
from src.sa.article_body_capture import encode_capture
from tests.sa_article_review_fixtures import (
    accepted_link, create_review_case, create_same_identity_period_case,
    install_owner_read_fixture, long_body, read_snapshot,
)
from tests.sa_period_article_fixtures import article


@pytest.fixture
def api(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("snapshot attempted networking")
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    # Import inside the fixture keeps RED a named assertion, not collection failure.
    assert importlib.util.find_spec("src.sa.article_review_evidence"), "missing complete evidence snapshot"
    return importlib.import_module("src.sa.article_review_evidence")


def scope_for(api, projection, **kwargs):
    pid = next(iter(projection.periods))
    defaults = dict(mode="events", event_keys=(api.EventKey(
        lineage_id=70, period_id=pid, role="entry", event_anchor_date="2026-10-15"),),
        targets=(api.ResearchTarget(level="stock", target_key="QXAT", identity_id="QXAT", period_id=pid),),
        allow_v12_fixture_state=True)
    defaults.update(kwargs)
    return api.ReviewScope(**defaults)


def freeze(api, conn, scope):
    return api.freeze_review_input(conn, scope=scope, profile_id="fixture-profile", source_store_id="fixture-store")


def test_full_body_and_reference_order(api, tmp_path):
    path = tmp_path / "capture.db"
    writer, projection = create_review_case(path, body=long_body())
    writer.close()
    with read_snapshot(path) as conn:
        packet = freeze(api, conn, scope_for(api, projection))
    evidence = packet.articles[0]
    assert len(evidence.body) == 72500
    assert evidence.body.index("AFTER_2000") > 2000
    assert evidence.body.index("AFTER_3500") > 3500
    assert evidence.body_sha256 == hashlib.sha256(long_body().encode()).hexdigest()
    assert len(evidence.images) == 18
    assert [ref.url for ref in evidence.images] == [
        f"https://staticseekingalpha.a.ssl.fastly.net/chart-{i}.png" for i in range(18)]
    assert [ref.caption for ref in evidence.images] == [f"Caption {i}" for i in range(18)]
    assert len({ref.id for ref in evidence.images}) == 18
    assert all(ref.paragraph_ids for ref in evidence.images)
    assert all(evidence.body[p.start:p.end] == p.text for p in evidence.paragraphs)
    assert [p.start for p in evidence.paragraphs] == sorted(p.start for p in evidence.paragraphs)
    assert "unsupported_embeds" in evidence.reference_coverage.gaps
    assert evidence.body_coverage.completeness == "not_verified"
    assert "comments_not_included" in evidence.comment_gaps
    assert api.FrozenReviewInput.model_validate_json(packet.model_dump_json()) == packet


def test_candidate_21_is_overflow_not_twenty_complete(api, tmp_path):
    path = tmp_path / "overflow.db"
    writer, projection = create_review_case(path, candidate_count=21)
    selected = accepted_link(writer)
    writer.close()
    with read_snapshot(path) as conn:
        assert reconciliation.list_review_queue(conn, limit=100)["total"] == 0
        packet = freeze(api, conn, scope_for(api, projection, link_ids=(selected,)))
    event = packet.events[0]
    assert event.candidate_count == 21
    assert len(event.candidate_article_ids) == 20
    assert event.coverage.complete is False
    assert "candidate_overflow" in event.coverage.gaps
    assert "accepted" in {a.article_id for a in packet.articles}
    assert packet.selected_before_images[0].key == selected
    assert packet.stock_links[0].source == "user"
    assert packet.stock_links[0].human_protected is True


def test_counted_query_uses_existing_predicate_and_exact_limit(tmp_path):
    conn, _ = create_review_case(tmp_path / "candidates.db", candidate_count=21)
    article(conn, "canonical", "OTHER", "2020-01-01")
    article(conn, "outside", "QXAT", "2020-01-01")
    conn.execute("UPDATE sa_alpha_picks SET canonical_article_id='canonical'")
    conn.commit()
    event = reconciliation.list_events(conn)[0]
    assert hasattr(reconciliation, "review_candidate_rows"), "missing counted candidate query"
    rows, total = reconciliation.review_candidate_rows(conn, event, limit=7)
    assert total == 22 and len(rows) == 7
    assert [r["article_id"] for r in rows] == [r["article_id"] for r in reconciliation._candidate_rows(conn, event, limit=7)]
    rows, total = reconciliation.review_candidate_rows(conn, event, article_ids=("canonical", "outside", "a000"))
    assert total == 2 and {r["article_id"] for r in rows} == {"canonical", "a000"}
    assert reconciliation.review_candidate_rows(conn, event, article_ids=()) == ([], 0)
    assert reconciliation.review_candidate_rows(conn, dict(event, event_anchor_date=None)) == ([], 0)
    for invalid in (0, -1, 21, True, 1.5, "2"):
        with pytest.raises(ValueError):
            reconciliation.review_candidate_rows(conn, event, limit=invalid)
    conn.close()


@pytest.mark.parametrize("publication,precision", [(None, "unknown"), ("nonsense", "unknown"),
    ("2026-10-15T12:00:00", "unknown"), ("2026-10-15", "date"),
    ("2026-10-15T12:00:00+08:00", "timestamp")])
def test_article_mode_does_not_manufacture_events(api, tmp_path, publication, precision):
    path = tmp_path / "publication.db"
    conn, projection = create_review_case(path)
    conn.execute("UPDATE sa_articles SET published_date=?", (publication,))
    conn.commit()
    conn.close()
    with read_snapshot(path) as conn:
        packet = freeze(api, conn, scope_for(api, projection, mode="articles", event_keys=(), article_ids=("a000",)))
    assert packet.articles[0].publication_value == publication
    assert packet.articles[0].publication_precision == precision
    assert packet.events == ()


@pytest.mark.parametrize("capture", [None, "invalid", "mismatch", "inconsistent"])
def test_capture_gaps_are_not_laundered(api, tmp_path, capture):
    path = tmp_path / "coverage.db"
    conn, projection = create_review_case(path, body=long_body())
    value = capture
    if capture == "mismatch":
        value = encode_capture("other body", {"schema_version": 1, "extractor_version": 2,
            "links": {"observed": 0, "retained": 0}, "images": {"observed": 18, "retained": 18}, "unsupported_embeds": 0})
    if capture == "inconsistent":
        value = encode_capture(long_body(), {"schema_version": 1, "extractor_version": 2,
            "links": {"observed": 0, "retained": 0}, "images": {"observed": 17, "retained": 17}, "unsupported_embeds": 0})
    conn.execute("UPDATE sa_articles SET body_capture_json=?", (value,))
    conn.commit()
    conn.close()
    with read_snapshot(path) as conn:
        evidence = freeze(api, conn, scope_for(api, projection)).articles[0]
    assert evidence.reference_coverage.complete is False
    assert evidence.reference_coverage.gaps
    if capture == "inconsistent":
        assert "image_count_mismatch" in evidence.reference_coverage.gaps


def test_scope_and_records_are_closed_frozen_and_bounded(api, tmp_path):
    conn, projection = create_review_case(tmp_path / "records.db")
    scope = scope_for(api, projection)
    with pytest.raises(ValidationError):
        scope.mode = "links"
    for invalid in ("../profile", "/tmp/profile", "a/b", "a\\b", "a..b", "", "a" * 65):
        with pytest.raises(ValueError):
            api.ResearchTarget(level="portfolio", target_key=invalid)
    for changes in ({"unknown": 1}, {"max_articles": 101}, {"max_decision_units": 101},
                    {"candidate_limit": 21}, {"article_ids": tuple(f"a{i}" for i in range(101))}):
        with pytest.raises(ValueError):
            api.ReviewScope(**(scope.model_dump() | changes))
    for changes in ({"level": "stock"}, {"level": "market", "identity_id": "QXAT"},
                    {"level": "sector", "period_id": "period"}):
        with pytest.raises(ValueError):
            api.ResearchTarget(target_key="scope", **changes)
    with pytest.raises(ValueError):
        api.RowSnapshot(table="fixture", key="x", data_json='{"score":NaN}')
    conn.close()


def test_requires_transaction_and_explicit_v12_exception(api, tmp_path):
    conn, projection = create_review_case(tmp_path / "historical.db")
    scope = scope_for(api, projection)
    with pytest.raises(ValueError, match="transaction"):
        freeze(api, conn, scope)
    conn.execute("BEGIN")
    with pytest.raises(ValueError, match="owner_state"):
        freeze(api, conn, scope_for(api, projection, allow_v12_fixture_state=False))
    assert freeze(api, conn, scope).owner_state == "v12_fixture_empty"
    conn.rollback()
    conn.execute("PRAGMA user_version=13")
    conn.execute("BEGIN")
    with pytest.raises(ValueError, match="owner_state"):
        freeze(api, conn, scope)
    conn.close()


def test_unknown_selection_and_incompatible_targets_fail_closed(api, tmp_path):
    conn, projection = create_review_case(tmp_path / "invalid.db")
    conn.execute("BEGIN")
    for kwargs in ({"article_ids": ("missing",)}, {"link_ids": ("9999",)},
                   {"background_relation_ids": ("missing",)},
                   {"targets": (api.ResearchTarget(level="stock", target_key="OTHER", identity_id="OTHER",
                                                    period_id=next(iter(projection.periods))),)}):
        with pytest.raises(ValueError):
            freeze(api, conn, scope_for(api, projection, **kwargs))
    key = scope_for(api, projection).event_keys[0]
    with pytest.raises(ValueError, match="event"):
        freeze(api, conn, scope_for(api, projection, event_keys=(key.model_copy(update={"event_anchor_date": "2026-10-16"}),)))
    conn.close()


def test_distinct_article_bound_is_enforced_after_candidate_expansion(api, tmp_path):
    conn, projection = create_review_case(tmp_path / "bound.db", candidate_count=3)
    conn.execute("BEGIN")
    with pytest.raises(ValueError, match="article_bound"):
        freeze(api, conn, scope_for(api, projection, max_articles=2))
    conn.close()


def test_historical_fixture_does_not_follow_moving_schema_constant(tmp_path, monkeypatch):
    from src import sa_capture_store
    monkeypatch.setattr(sa_capture_store, "SCHEMA_VERSION", 13)
    conn, _ = create_review_case(tmp_path / "still-v12.db")
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 12
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    conn.close()


def test_installed_owner_state_preserves_provenance_rejections_and_before_images(api, tmp_path):
    path = tmp_path / "owner.db"
    writer, projection = create_review_case(path, install_review_schema=install_owner_read_fixture)
    lid = accepted_link(writer, source="auto")
    pid = next(iter(projection.periods))
    writer.execute("INSERT INTO sa_article_link_provenance VALUES (?,'model-1','human-1')", (lid,))
    writer.execute("INSERT INTO sa_pick_article_decisions(lineage_id,article_id,role,event_anchor_date,decision,reason_code,decided_at) "
                   "VALUES (70,'a000','entry','2026-10-15','rejected','human-rejected','2026-10-19')")
    writer.execute("INSERT INTO sa_article_background_relations VALUES "
                   "('bg-1','a000','portfolio','alpha-picks',NULL,NULL,'background','Portfolio context',"
                   "'[\"point\"]','[]','[]','model-1',?,'human-1',NULL,'2026-10-19',NULL)", ("a" * 64,))
    writer.execute("INSERT INTO sa_article_review_suppressions VALUES "
                   "('sup-1','article','a000','stock','QXAT','QXAT',?,'primary_thesis','entry',NULL,NULL,?,1,"
                   "'human','human-1',NULL)", (pid, "a" * 64))
    writer.execute("INSERT INTO sa_article_focus_overrides VALUES (?,NULL,'human',2,NULL)", (pid,))
    writer.commit()
    writer.close()
    with read_snapshot(path) as conn:
        packet = freeze(api, conn, scope_for(api, projection, link_ids=(lid,), background_relation_ids=("bg-1",),
                                            allow_v12_fixture_state=False))
    assert packet.owner_state == "installed"
    assert packet.stock_links[0].source == "llm"
    assert packet.stock_links[0].human_protected
    assert packet.stock_links[0].provenance.data["model_decision_id"] == "model-1"
    assert packet.stock_links[0].before_image.data["link_source"] == "auto"
    assert len(packet.background_relations) == len(packet.rejections) == len(packet.suppressions) == len(packet.overrides) == 1
    assert packet.background_relations[0].data["tier"] == "background"
    assert packet.suppressions[0].data["blocks_stock_promotion"] == 1
    assert packet.overrides[0].data["article_id"] is None
    assert {r.key for r in packet.owner_decisions} == {"human-1", "model-1"}
    assert [r.key for r in packet.selected_before_images] == [lid, "bg-1"]
    data = packet.overrides[0].data
    data["revision"] = 900
    assert packet.overrides[0].data["revision"] == 2


@pytest.mark.parametrize("damage", ["missing_table", "missing_column", "binding", "missing_decision", "partial_v12"])
def test_partial_owner_state_never_becomes_empty(api, tmp_path, damage):
    path = tmp_path / "partial.db"
    writer, projection = create_review_case(path, install_review_schema=install_owner_read_fixture)
    lid = accepted_link(writer)
    if damage == "missing_table":
        writer.execute("DROP TABLE sa_article_focus_overrides")
    elif damage == "missing_column":
        writer.execute("ALTER TABLE sa_article_link_provenance RENAME COLUMN human_decision_id TO wrong_column")
    elif damage == "binding":
        writer.execute("UPDATE sa_article_review_identity SET profile_id='other-profile'")
    elif damage == "missing_decision":
        writer.execute("INSERT INTO sa_article_link_provenance VALUES (?,'absent',NULL)", (lid,))
    else:
        writer.execute("PRAGMA user_version=12")
    writer.commit()
    writer.close()
    with read_snapshot(path) as conn:
        with pytest.raises(ValueError, match="owner_state"):
            freeze(api, conn, scope_for(api, projection))


def test_background_only_selection_never_creates_stock_membership_or_events(api, tmp_path):
    path = tmp_path / "background.db"
    writer, projection = create_review_case(path, install_review_schema=install_owner_read_fixture)
    writer.execute("INSERT INTO sa_article_background_relations VALUES "
                   "('bg-1','a000','market','us-equities',NULL,NULL,'incidental','Market context',"
                   "'[]','[]','[]','model-1',?,NULL,NULL,'2026-10-19',NULL)", ("a" * 64,))
    writer.commit()
    writer.close()
    with read_snapshot(path) as conn:
        packet = freeze(api, conn, api.ReviewScope(mode="links", background_relation_ids=("bg-1",),
            targets=(api.ResearchTarget(level="market", target_key="us-equities"),)))
    assert len(packet.background_relations) == len(packet.articles) == 1
    assert packet.stock_links == packet.events == packet.identities == packet.periods == ()


def test_one_read_transaction_preserves_snapshot_during_writer_change(api, tmp_path):
    path = tmp_path / "snapshot.db"
    writer, projection = create_review_case(path)
    scope = scope_for(api, projection)
    with read_snapshot(path) as conn:
        before = freeze(api, conn, scope)
        article(writer, "later", "QXAT", "2026-10-15")
        writer.commit()
        assert freeze(api, conn, scope) == before
    with read_snapshot(path) as conn:
        assert freeze(api, conn, scope).events[0].candidate_count == 2
    writer.close()


def test_canonical_query_inputs_are_distinct_sorted_and_lineage_scoped(api, tmp_path):
    path = tmp_path / "canonical-inputs.db"
    writer, projection = create_review_case(path, candidate_count=2)
    writer.execute("UPDATE sa_alpha_picks SET canonical_article_id='a001'")
    writer.executemany("INSERT INTO sa_alpha_picks "
        "(lineage_id,symbol,company,picked_date,portfolio_status,is_stale,canonical_article_id) "
        "VALUES (70,?,'QXAT Company','2026-10-15','current',1,?)",
        (("OLD1", "a000"), ("OLD2", "a001"), ("OLD3", None)))
    writer.execute("INSERT INTO sa_pick_lineages VALUES (99,'OTHER','2020-01-01','clock')")
    writer.execute("INSERT INTO sa_alpha_picks(lineage_id,symbol,company,picked_date,canonical_article_id) "
                   "VALUES (99,'OTHER','Other','2020-01-01','foreign')")
    writer.commit()
    with read_snapshot(path) as conn:
        packet = freeze(api, conn, scope_for(api, projection))
    writer.close()
    assert packet.events[0].model_dump().get("canonical_article_ids") == ("a000", "a001")
    assert api.FrozenReviewInput.model_validate_json(packet.model_dump_json()) == packet
    payload = packet.events[0].model_dump()
    payload.pop("canonical_article_ids")
    with pytest.raises(ValueError):
        api.EventInput.model_validate(payload)


def test_canonical_query_inputs_share_the_candidate_read_snapshot(api, tmp_path):
    path = tmp_path / "canonical-snapshot.db"
    writer, projection = create_review_case(path, candidate_count=2)
    writer.execute("UPDATE sa_alpha_picks SET canonical_article_id='a000'")
    writer.commit()
    scope = scope_for(api, projection)
    with read_snapshot(path) as conn:
        before = freeze(api, conn, scope)
        writer.execute("UPDATE sa_alpha_picks SET canonical_article_id='a001'")
        writer.commit()
        assert freeze(api, conn, scope) == before
    with read_snapshot(path) as conn:
        after = freeze(api, conn, scope)
    writer.close()
    assert before.events[0].candidate_article_ids == after.events[0].candidate_article_ids
    assert before.events[0].candidate_count == after.events[0].candidate_count
    assert before.events[0].model_dump().get("canonical_article_ids") == ("a000",)
    assert after.events[0].model_dump().get("canonical_article_ids") == ("a001",)


def test_identity_preserves_lineage_symbol_provenance_in_mixed_period_snapshot(api, tmp_path):
    path = tmp_path / "aliases.db"
    writer, projection = create_same_identity_period_case(path)
    writer.close()
    keys = tuple(api.EventKey(lineage_id=lid, period_id=pid, role="entry", event_anchor_date=anchor)
        for lid, anchor in ((69, "2020-01-01"), (70, "2026-10-15"))
        for pid, period in projection.periods.items()
        if any(lid in projection.tranches[tid]["lineage_ids"] for tid in period["tranche_ids"]))
    scope = api.ReviewScope(mode="events", event_keys=keys, allow_v12_fixture_state=True)
    with read_snapshot(path) as conn:
        packet = freeze(api, conn, scope)
    assert len(packet.periods) == 2
    assert len(packet.identities) == 1
    identity = packet.identities[0]
    assert identity.lineage_ids == (69, 70, 71)
    assert identity.symbols == ("LOCAL", "OLD", "QXAT")
    assert identity.model_dump().get("lineage_symbols") == (
        {"schema_version": 1, "lineage_id": 69, "symbol": "OLD"},
        {"schema_version": 1, "lineage_id": 70, "symbol": "QXAT"},
        {"schema_version": 1, "lineage_id": 71, "symbol": "LOCAL"},
    )
    assert api.FrozenReviewInput.model_validate_json(packet.model_dump_json()) == packet


@pytest.mark.parametrize("defect", ["missing", "omitted_lineage", "duplicate", "wrong_summary"])
def test_identity_provenance_cannot_be_missing_or_disagree_with_legacy_summary(api, tmp_path, defect):
    path = tmp_path / "identity-contract.db"
    writer, projection = create_review_case(path)
    writer.close()
    with read_snapshot(path) as conn:
        identity = freeze(api, conn, scope_for(api, projection)).identities[0].model_dump()
    if defect == "missing":
        identity.pop("lineage_symbols", None)
    elif defect == "omitted_lineage":
        identity["lineage_symbols"] = ()
    elif defect == "duplicate":
        identity["lineage_symbols"] = ({"lineage_id": 70, "symbol": "QXAT"},) * 2
    else:
        identity["symbols"] = ("WRONG",)
    with pytest.raises(ValueError):
        api.IdentityInput.model_validate(identity)


def test_unusable_body_stays_disclosed_without_admitting_comment_text(api, tmp_path):
    path = tmp_path / "comments.db"
    writer, projection = create_review_case(path, body="Comments (12)\n\nThis is a commenter, not an article.")
    writer.close()
    with read_snapshot(path) as conn:
        evidence = freeze(api, conn, scope_for(api, projection)).articles[0]
    assert evidence.body == ""
    assert evidence.body_coverage.reason_code == "sa_article_body_comment_thread"


def test_uncertain_projection_cannot_admit_stock_target(api, tmp_path):
    path = tmp_path / "uncertain.db"
    writer, projection = create_review_case(path)
    row = writer.execute("SELECT projection_json FROM sa_portfolio_period_state").fetchone()
    value = json.loads(row[0])
    value["uncertainties"] = [{"lineage_ids": [70], "security_key": "QXAT", "state": "uncertain", "reason_code": "fixture_uncertain"}]
    writer.execute("UPDATE sa_portfolio_period_state SET projection_json=?", (json.dumps(value),))
    writer.commit()
    writer.close()
    with read_snapshot(path) as conn:
        with pytest.raises(ValueError, match="not_admitted"):
            freeze(api, conn, scope_for(api, projection, mode="articles", event_keys=(), article_ids=("a000",)))


def test_background_stock_target_requires_compatible_admitted_identity(api, tmp_path):
    path = tmp_path / "bad-background.db"
    writer, projection = create_review_case(path, install_review_schema=install_owner_read_fixture)
    writer.execute("INSERT INTO sa_article_background_relations VALUES "
                   "('bg-1','a000','stock','OTHER','OTHER',?,'background','Invalid binding',"
                   "'[]','[]','[]','model-1',?,NULL,NULL,'2026-10-19',NULL)", (next(iter(projection.periods)), "a" * 64))
    writer.commit()
    writer.close()
    with read_snapshot(path) as conn:
        with pytest.raises(ValueError, match="target_not_admitted"):
            freeze(api, conn, scope_for(api, projection, mode="links", event_keys=(), background_relation_ids=("bg-1",)))


def test_retired_identity_history_is_retained_without_admitting_its_old_target(api, tmp_path):
    from tests.test_sa_article_review_schema import renamed_retirement_case, PROFILE, SOURCE, AT

    conn, pid = renamed_retirement_case(tmp_path)
    try:
        conn.execute("UPDATE sa_article_background_relations SET revoked_at=?", (AT,))
        conn.execute("UPDATE sa_article_review_suppressions SET released_at=?", (AT,))
        conn.commit()
        scope = api.ReviewScope(mode="articles", article_ids=("a000",), targets=(
            api.ResearchTarget(level="stock", target_key="NEW", identity_id="NEW", period_id=pid),))
        conn.execute("BEGIN")
        packet = api.freeze_review_input(conn, scope=scope, profile_id=PROFILE, source_store_id=SOURCE)
        assert packet.background_relations[0].data["identity_id"] == "QXAT"
        assert packet.background_relations[0].data["revoked_at"] == AT
        assert packet.suppressions[0].data["identity_id"] == "QXAT"
        assert packet.suppressions[0].data["released_at"] == AT
        assert {p.identity_id for p in packet.periods} == {"NEW"}
        assert {d.key for d in packet.owner_decisions} == {"model-1"}
        assert not packet.stock_links and not packet.events
    finally:
        conn.close()


def test_raw_lineage_edit_does_not_manufacture_admitted_event(api, tmp_path):
    path = tmp_path / "unadmitted.db"
    writer, projection = create_review_case(path)
    writer.execute("UPDATE sa_pick_lineages SET picked_date='2026-10-16'")
    writer.commit()
    writer.close()
    key = api.EventKey(lineage_id=70, period_id=next(iter(projection.periods)),
                       role="entry", event_anchor_date="2026-10-16")
    with read_snapshot(path) as conn:
        with pytest.raises(ValueError, match="event_not_admitted"):
            freeze(api, conn, scope_for(api, projection, event_keys=(key,)))


def test_v12_fixture_exception_rejects_partial_owner_install(api, tmp_path):
    path = tmp_path / "partial-v12.db"
    writer, projection = create_review_case(path)
    writer.execute("CREATE TABLE sa_article_review_batches(batch_id TEXT PRIMARY KEY)")
    writer.commit()
    writer.close()
    with read_snapshot(path) as conn:
        with pytest.raises(ValueError, match="owner_state"):
            freeze(api, conn, scope_for(api, projection))


def test_reference_offsets_follow_markdown_lines_not_unicode_separators(api, tmp_path):
    path = tmp_path / "offsets.db"
    first = "First \u6f22\u2028still the same Markdown paragraph.\r\n"
    second = "Second paragraph ![chart](https://example.invalid/chart.png).\r\n"
    writer, projection = create_review_case(path, body=first + "\r\n" + second)
    writer.close()
    with read_snapshot(path) as conn:
        evidence = freeze(api, conn, scope_for(api, projection)).articles[0]
    assert [p.text for p in evidence.paragraphs] == [first, second]
    assert evidence.paragraphs[1].start == len(first) + 2


def test_selected_link_retains_holding_uncertainty_without_creating_event(api, tmp_path):
    path = tmp_path / "uncertain-link.db"
    writer, projection = create_review_case(path)
    lid = accepted_link(writer)
    value = json.loads(writer.execute("SELECT projection_json FROM sa_portfolio_period_state").fetchone()[0])
    value["uncertainties"] = [{"lineage_ids": [70], "security_key": "QXAT", "state": "uncertain", "reason_code": "fixture_uncertain"}]
    writer.execute("UPDATE sa_portfolio_period_state SET projection_json=?", (json.dumps(value),))
    writer.commit()
    writer.close()
    with read_snapshot(path) as conn:
        packet = freeze(api, conn, api.ReviewScope(mode="links", link_ids=(lid,), allow_v12_fixture_state=True))
    assert packet.events == ()
    assert len(packet.periods[0].uncertainties) == 1
    assert packet.periods[0].uncertainties[0].data["reason_code"] == "fixture_uncertain"


def test_selected_stock_background_retains_context_without_membership(api, tmp_path):
    path = tmp_path / "stock-background.db"
    writer, projection = create_review_case(path, install_review_schema=install_owner_read_fixture)
    pid = next(iter(projection.periods))
    writer.execute("INSERT INTO sa_article_background_relations VALUES "
                   "('bg-1','a000','stock','QXAT','QXAT',?,'background','Stock context',"
                   "'[]','[]','[]','model-1',?,NULL,NULL,'2026-10-19',NULL)", (pid, "a" * 64))
    writer.commit()
    writer.close()
    with read_snapshot(path) as conn:
        packet = freeze(api, conn, api.ReviewScope(mode="links", background_relation_ids=("bg-1",)))
    assert [p.period_id for p in packet.periods] == [pid]
    assert [i.identity_id for i in packet.identities] == ["QXAT"]
    assert packet.stock_links == packet.events == ()


@pytest.mark.parametrize("identity", ["QXBC.B", "QXBC B", "QXBC-B"])
@pytest.mark.parametrize("mode", ["events", "links"])
@pytest.mark.parametrize("explicit_target", [True, False])
def test_owner_identity_domain_survives_target_event_link_round_trip(api, tmp_path, identity, mode, explicit_target):
    path = tmp_path / "owner-identity.db"
    writer, projection = create_review_case(path, symbol=identity)
    lid = accepted_link(writer, symbol=identity)
    writer.close()
    pid = next(iter(projection.periods))
    targets = (api.ResearchTarget(level="stock", target_key=identity, identity_id=identity, period_id=pid),) if explicit_target else ()
    key = api.EventKey(lineage_id=70, period_id=pid, role="entry", event_anchor_date="2026-10-15")
    scope = api.ReviewScope(mode=mode, targets=targets, event_keys=(key,) if mode == "events" else (),
                            link_ids=(lid,), allow_v12_fixture_state=True)
    with read_snapshot(path) as conn:
        packet = freeze(api, conn, scope)
    restored = api.FrozenReviewInput.model_validate_json(packet.model_dump_json())
    assert restored == packet
    assert [i.identity_id for i in restored.identities] == [identity]
    assert [p.identity_id for p in restored.periods] == [identity]
    assert restored.periods[0].facts.data["security_key"] == identity
    assert restored.stock_links[0].link_id == lid
    assert restored.stock_links[0].source == "user"
    assert restored.stock_links[0].period_id == pid
    if mode == "events":
        assert restored.events[0].symbol == identity
        assert restored.events[0].key == key
    if explicit_target:
        assert restored.scope.targets[0].identity_id == restored.scope.targets[0].target_key == identity


@pytest.mark.parametrize("key", ["../QXBC.B", "BRK/B", "BRK\\B", "/QXBC.B", "BRK..B", "QXBC.B\n"])
def test_owner_identity_domain_does_not_admit_paths(api, key):
    with pytest.raises(ValueError):
        api.ResearchTarget(level="stock", target_key="stock-target", identity_id=key)
    with pytest.raises(ValueError):
        api.ResearchTarget(level="stock", target_key=key, identity_id="QXBC.B")


def test_owner_identity_domain_does_not_widen_allocated_or_nonstock_keys(api, tmp_path):
    for level in ("sector", "portfolio", "market"):
        with pytest.raises(ValueError):
            api.ResearchTarget(level=level, target_key="QXBC.B")
    with pytest.raises(ValueError):
        api.ReviewScope(mode="articles", article_ids=("QXBC.B",))
    with pytest.raises(ValueError):
        api.EventKey(lineage_id=70, period_id="QXBC.B", role="entry", event_anchor_date="2026-10-15")
    conn, projection = create_review_case(tmp_path / "ids.db")
    conn.execute("BEGIN")
    for profile_id, source_store_id in (("QXBC.B", "fixture-store"), ("fixture-profile", "QXBC.B")):
        with pytest.raises(ValueError):
            api.freeze_review_input(conn, scope=scope_for(api, projection), profile_id=profile_id, source_store_id=source_store_id)
    conn.close()


MISSING_AUTHORITY_COLUMNS = (
    [("sa_article_review_suppressions", column) for column in (
        "scope", "kind", "role", "subtype", "event_id", "source_version_sha256",
        "blocks_stock_promotion", "actor", "decision_id")]
    + [("sa_article_focus_overrides", column) for column in ("actor", "revision")]
    + [("sa_article_review_decisions", column) for column in (
        "unit_id", "decision_key", "schema_version", "origin", "output_json", "output_sha256",
        "logical_action_sha256", "human_accepted_at", "supersedes_decision_id", "revoked_at")]
)


def seed_review_authority(conn, projection):
    pid = next(iter(projection.periods))
    conn.execute("INSERT INTO sa_article_review_suppressions VALUES "
                 "('sup-1','article','a000','stock','QXAT','QXAT',?,'primary_thesis','entry',NULL,NULL,?,1,"
                 "'human','human-1',NULL)", (pid, "a" * 64))
    conn.execute("INSERT INTO sa_article_focus_overrides VALUES (?,NULL,'human',3,NULL)", (pid,))
    conn.commit()


@pytest.mark.parametrize("table,column", MISSING_AUTHORITY_COLUMNS)
@pytest.mark.parametrize("populated", [False, True])
def test_missing_authority_column_fails_installed_admission(api, tmp_path, table, column, populated):
    path = tmp_path / "missing-authority.db"
    writer, projection = create_review_case(path, install_review_schema=install_owner_read_fixture)
    if populated:
        seed_review_authority(writer, projection)
    else:
        writer.execute("DELETE FROM sa_article_review_decisions")
    writer.execute(f'ALTER TABLE "{table}" RENAME COLUMN "{column}" TO "missing_authority"')
    writer.commit()
    writer.close()
    with read_snapshot(path) as conn:
        with pytest.raises(ValueError, match="sa_review_owner_state_incomplete"):
            freeze(api, conn, scope_for(api, projection, allow_v12_fixture_state=True))


def test_declared_authority_is_retained_without_future_owner_tables(api, tmp_path):
    path = tmp_path / "authority.db"
    writer, projection = create_review_case(path, install_review_schema=install_owner_read_fixture)
    seed_review_authority(writer, projection)
    writer.close()
    with read_snapshot(path) as conn:
        assert conn.execute("SELECT name FROM sqlite_master WHERE name IN "
                            "('sa_article_review_batches','sa_article_review_objects','sa_article_review_receipts')").fetchall() == []
        packet = freeze(api, conn, scope_for(api, projection, allow_v12_fixture_state=False))
    assert packet.owner_state == "installed"
    assert packet.suppressions[0].data["decision_id"] == "human-1"
    assert packet.suppressions[0].data["blocks_stock_promotion"] == 1
    assert packet.overrides[0].data["actor"] == "human"
    assert packet.overrides[0].data["revision"] == 3
    assert len(packet.owner_decisions) == 1
    decision = packet.owner_decisions[0]
    assert decision.key == "human-1"
    assert decision.data["decision_key"] == "decision-human"
    assert decision.data["schema_version"] == 1
    assert decision.data["origin"] == "human"
    assert decision.data["output_json"] == "{}"
    assert decision.data["output_sha256"] == hashlib.sha256(b"{}").hexdigest()
    assert decision.data["logical_action_sha256"] == hashlib.sha256(b"fixture-action-human").hexdigest()
    assert decision.data["human_accepted_at"] == "2026-10-19T00:00:00+00:00"
    assert decision.data["supersedes_decision_id"] is None
    assert decision.data["revoked_at"] is None
    assert api.FrozenReviewInput.model_validate_json(packet.model_dump_json()) == packet
