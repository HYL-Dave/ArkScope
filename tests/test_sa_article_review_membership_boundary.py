"""Real Recap acquisition guards with separate, owner-written research context."""

from datetime import datetime
import json
import sqlite3
from types import SimpleNamespace

import pytest

from src import sa_capture_store, sa_native_host
from src.profile_state import ProfileStateStore
from src.sa import article_acquisition_scope as scope
from src.sa import holding_link_maintenance as maintenance
from src.sa.article_body_capture import encode_capture
from src.sa.article_acquisition_settings import ArticleAcquisitionSettings
from src.sa.article_body_recovery import _read_inventory, _cohorts, _memberships, build_recovery_manifest
from src.sa.article_body_recovery_jobs import _manifest_for
from src.sa.article_review_evidence import EventKey, ResearchTarget
from src.sa.holding_period_reader import _collections
from src.sa.holding_period_store import load_projection
from src.tools.backends.sa_capture_backend import SACaptureBackend
from src.tools.data_access import DataAccessLayer
from src.sa_tracking_memberships import SaTrackingMembershipStore
from tests.test_sa_article_relationship_owner import current_case as case, apply, journal, active, human
from tests.test_sa_article_review_maintenance import body, projection_api
from tests.test_sa_article_acquisition_scope import accept
from tests.test_sa_comment_backfill_backend import recent_policy, comment
from tests.test_sa_article_review_store import AT
from tests.sa_period_article_fixtures import link


@pytest.fixture
def boundary(case, tmp_path, monkeypatch):
    conn, store, target = case
    capture = conn.execute("PRAGMA database_list").fetchone()[2]
    profile = tmp_path / "profile.db"
    ProfileStateStore(profile)
    with sqlite3.connect(profile) as p:
        SaTrackingMembershipStore.install(p)
    monkeypatch.setenv("ARKSCOPE_PROFILE_DB", str(profile))
    monkeypatch.setenv("ARKSCOPE_SA_DB", capture)
    accept((capture, profile, conn))
    conn.execute("DELETE FROM sa_articles")
    conn.commit()
    body(conn, aid="2001", kind="recap")
    # No real clocks, model calls, browser, or provider acquisition.
    clock = [datetime.fromisoformat("2026-11-16T04:59:59+00:00")]
    class FrozenDateTime(datetime):
        @classmethod
        def now(qxag, tz=None):
            return clock[0].astimezone(tz) if tz else clock[0].replace(tzinfo=None)
    monkeypatch.setattr(scope, "datetime", FrozenDateTime)
    monkeypatch.setattr(sa_capture_store, "now_ts", lambda: clock[0].isoformat())
    backend = SACaptureBackend(sa_db=capture, market_db=str(tmp_path / "market.db"))
    dal = DataAccessLayer(base_path=tmp_path, backend=backend)
    other_pid = next(pid for pid, p in load_projection(conn).periods.items() if p["security_key"] == "OTHER")
    other = ResearchTarget(level="stock", target_key="OTHER", identity_id="OTHER", period_id=other_pid)
    return SimpleNamespace(conn=conn, case=case, capture=capture, profile=profile,
                           dal=dal, clock=clock, target=target, other=other)


def contexts(b):
    inventory = _read_inventory(b.capture)
    articles, lineages, picks, links = inventory
    cohorts = _cohorts(lineages, picks, links)
    return dict(inventory=inventory, cohorts=cohorts,
        memberships=_memberships(articles[0], cohorts, links),
        context=scope.read_article_scope_context(sa_db=b.capture, profile_db=b.profile),
        writer=scope.read_comment_scope_source(b.conn, "2001"),
        writer_authority=scope._writer_comment_authority(b.conn, scope.read_comment_scope_source(b.conn, "2001")))


def research_state(b):
    from src.sa.holding_link_maintenance import read_link_maintenance
    projection = load_projection(b.conn)
    return {pid: (_collections(b.conn, projection, pid), read_link_maintenance(b.conn, pid))
            for pid in projection.periods}


def context_write(b, target):
    receipt = apply(b.case, **journal(b.case, article_id="2001", kind="background", target=target))
    assert receipt.focus.refresh_period_ids == ()
    assert receipt.stock_link_ids == ()


def authorization(b):
    preflight = sa_native_host._article_scope_decision({"article_id":"2001", "operation":"comments"})
    policy = recent_policy(reference_at="2026-11-16T04:59:59Z", cutoff_at="2026-10-17T04:59:59Z",
                           older_count=0, deferred_historical_controls=0)
    auth, reason = sa_native_host._comment_save_authority(dict(article_id="2001",
        comment_scope_proof=preflight.get("comment_scope_proof"), comment_scan_policy=policy))
    assert reason is None
    return preflight, auth, policy


@pytest.mark.parametrize("save_body", [False, True])
def test_contextual_multistock_recap_stays_portfolio_article_until_day31(boundary, save_body):
    b = boundary
    before, research = contexts(b), research_state(b)
    context_write(b, b.target)
    context_write(b, b.other)
    assert contexts(b) == before
    assert research_state(b) == research
    assert not before["context"]["articles"]["2001"]["has_stock_association"]
    assert not before["writer"]["has_stock_association"]
    assert not before["writer_authority"]["has_stock_association"]
    assert before["memberships"] == ([], [])
    assert all(c["accepted_entry_article_ids"] == [] for c in before["cohorts"].values())
    projected = projection_api().relationship_projection(b.conn, projection=load_projection(b.conn))
    assert len(projected["background_relations"]) == 2 and not projected["stock_links"]
    preflight, auth, policy = authorization(b)
    assert preflight["allowed"] and preflight["comment_acquisition_kind"] == "portfolio_article"
    assert preflight["required_comment_scan_scope"] == "recent"
    assert scope.portfolio_comment_write_gate(b.conn, "2001", auth, policy) == (None, True)
    planned = b.dal.save_sa_articles_meta([])
    assert planned["need_comments"][0]["comment_acquisition_kind"] == "portfolio_article"
    kwargs = dict(provider_comments_count=1, comment_scan_policy=policy, comment_scope_authorization=auth,
                  comment_scan_mode="quick", comment_scan_stop_reason="stable_bottom", comment_scan_stable_bottom_rounds=2)
    if save_body:
        text = b.conn.execute("SELECT body_markdown FROM sa_articles WHERE article_id='2001'").fetchone()[0]
        saved = b.dal.save_sa_article_with_comments("2001", text, [comment("day30")], **kwargs)
    else:
        saved = b.dal.save_sa_comments_only("2001", [comment("day30")], **kwargs)
    assert saved["comment_scan_usable"] is True
    b.clock[0] = datetime.fromisoformat("2026-11-16T05:00:00+00:00")
    expired = sa_native_host._article_scope_decision({"article_id":"2001", "operation":"comments"})
    assert not expired["allowed"] and expired["reason_code"] == "sa_portfolio_article_window_expired"
    result = b.dal.save_sa_comments_only("2001", [comment("late")],
        provider_comments_count=1, comment_scan_policy=policy, comment_scope_authorization=auth)
    assert result["comment_scope_reason"] == "sa_portfolio_article_window_expired"
    assert [r[0] for r in b.conn.execute("SELECT comment_id FROM sa_article_comments")] == ["day30"]


def test_a_analysis_contextual_b_changes_no_b_membership_or_acquisition(boundary):
    b = boundary
    body(b.conn, aid="2001", ticker="QXAT", kind="analysis")
    apply(b.case, **journal(b.case, article_id="2001"))
    before, research = contexts(b), research_state(b)
    settings = ArticleAcquisitionSettings(body_lookback_days=365, comment_max_article_age_days=0)
    job = dict(capture_path=b.capture, profile_path=str(b.profile), as_of="2026-11-15", settings=settings.model_dump())
    manifest = _manifest_for(job)
    preflight = {op: sa_native_host._article_scope_decision({"article_id":"2001", "operation":op}) for op in ("body", "comments")}
    context_write(b, b.other)
    assert contexts(b) == before
    assert research_state(b) == research
    assert _manifest_for(job) == manifest
    assert {op: sa_native_host._article_scope_decision({"article_id":"2001", "operation":op}) for op in ("body", "comments")} == preflight
    assert before["context"]["articles"]["2001"]["lineage_ids"] == [70]
    assert {m["lineage_id"] for m in before["memberships"][0]} == {70}
    assert before["cohorts"][80]["accepted_entry_article_ids"] == []
    assert before["inventory"][3][0]["link_source"] == "llm"


def test_recap_substantive_a_does_not_grant_contextual_b_membership(boundary):
    b = boundary
    context_write(b, b.other)
    _, old_auth, policy = authorization(b)
    before = contexts(b)
    assert before["context"]["articles"]["2001"]["lineage_ids"] == []
    apply(b.case, **journal(b.case, article_id="2001"))
    current = contexts(b)
    assert current["context"]["articles"]["2001"]["lineage_ids"] == [70]
    assert current["writer"]["has_stock_association"] is True
    assert current["inventory"][3][0]["link_source"] == "llm"
    assert {m["lineage_id"] for m in current["memberships"][0]} == {70}
    # A stale portfolio permit cannot be used after the substantive stock write.
    assert scope.portfolio_comment_write_gate(b.conn, "2001", old_auth, policy) == ("sa_portfolio_article_source_changed", True)
    preflight = sa_native_host._article_scope_decision({"article_id":"2001", "operation":"comments"})
    assert preflight["allowed"] and preflight["comment_acquisition_kind"] is None
    b.clock[0] = datetime.fromisoformat("2026-11-16T05:00:00+00:00")
    assert sa_native_host._article_scope_decision({"article_id":"2001", "operation":"comments"})["allowed"]
    assert _collections(b.conn, load_projection(b.conn), b.other.period_id)[0]["focus_article_id"] is None


def projected_entry(b):
    text = ("[QXAT](https://seekingalpha.com/symbol/QXAT) is mentioned in this review. "
            + "Revenue and valuation support the investment thesis. " * 12)
    body(b.conn, aid="2001", kind="recap", day="2026-10-15", text=text)
    capture = dict(schema_version=1, extractor_version=2, links=dict(observed=1, retained=1),
                   images=dict(observed=0, retained=0), unsupported_embeds=0)
    with b.conn:
        b.conn.execute("UPDATE sa_articles SET title='QXAT: Weekly Review',body_capture_json=? WHERE article_id='2001'",
                       (encode_capture(text, capture),))
        b.conn.execute("INSERT INTO sa_holding_link_maintenance(id,enabled_at) VALUES(1,?)", (AT.isoformat(),))
    assert maintenance.maintain_period_links(b.conn, at=AT.isoformat())["inserted"] == 1
    entry = active(b.conn)[0]
    assert entry["role"] == "entry" and "period_incremental_v1" in json.loads(entry["evidence_codes"])
    assert b.conn.execute("SELECT canonical_article_id FROM sa_alpha_picks WHERE lineage_id=70").fetchone()[0] == "2001"
    return entry


def reject_entry(b, entry):
    return apply(b.case, **journal(b.case, article_id="2001", event=True, negative=True,
                                  selected=(entry["link_id"],), correction=True))


@pytest.mark.parametrize("changed_source", [False, True])
def test_revoked_projected_entry_cannot_bypass_actual_recap_gates(boundary, changed_source):
    b = boundary
    entry = projected_entry(b)
    holdings = [dict(row) for row in b.conn.execute("SELECT * FROM sa_alpha_picks")]
    receipt = reject_entry(b, entry)
    assert receipt.revoked_stock_link_ids == (entry["link_id"],) and not active(b.conn)
    if changed_source:
        with b.conn:
            b.conn.execute("UPDATE sa_articles SET body_markdown=body_markdown||' New source.', comments_count=91")
    current = contexts(b)
    assert [dict(row) for row in b.conn.execute("SELECT * FROM sa_alpha_picks")] == holdings
    assert current["inventory"][2][0]["canonical_article_id"] == "2001"
    assert current["inventory"][2][0]["canonical_authority_reason"] == "entry_relationship_rejected_projected"
    assert not any(m["basis"] == "canonical_id" for m in current["memberships"][0])
    assert current["cohorts"][70]["canonical_article_ids"] == []
    for item in (current["writer"], current["writer_authority"], current["context"]["articles"]["2001"]):
        assert not item["has_stock_association"]
    b.clock[0] = datetime.fromisoformat("2026-11-15T04:59:59+00:00")
    preflight = sa_native_host._article_scope_decision({"article_id":"2001", "operation":"comments"})
    assert preflight["allowed"] and preflight["comment_acquisition_kind"] == "portfolio_article"
    assert preflight["required_comment_scan_scope"] == "recent"
    assert b.dal.save_sa_articles_meta([])["need_comments"][0]["comment_acquisition_kind"] == "portfolio_article"
    b.clock[0] = datetime.fromisoformat("2026-11-15T05:00:00+00:00")
    assert scope.portfolio_comment_write_gate(b.conn, "2001", None, None) == ("sa_portfolio_article_window_expired", True)
    expired = sa_native_host._article_scope_decision({"article_id":"2001", "operation":"comments"})
    assert not expired["allowed"] and expired["reason_code"] == "sa_portfolio_article_window_expired"
    saved = b.dal.save_sa_comments_only("2001", [comment("forbidden")], provider_comments_count=1)
    assert saved["comment_scope_reason"] == "sa_portfolio_article_window_expired"
    assert not b.conn.execute("SELECT 1 FROM sa_article_comments").fetchone()
    assert maintenance.maintain_period_links(b.conn, at=AT.isoformat())["inserted"] == 0


@pytest.mark.parametrize("independent", ["canonical-other", "provider", "human-other", "new-provider"])
def test_entry_correction_preserves_independent_authority(boundary, independent):
    b = boundary
    entry = projected_entry(b)
    with b.conn:
        if independent == "canonical-other":
            b.conn.execute("UPDATE sa_alpha_picks SET canonical_article_id='2001' WHERE lineage_id=80")
        elif independent == "provider":
            b.conn.execute("UPDATE sa_articles SET list_ticker='OTHER' WHERE article_id='2001'")
        elif independent == "human-other":
            link(b.conn, 80, "2001", "entry", "2026-10-15", source="user")
    holdings = [dict(row) for row in b.conn.execute("SELECT * FROM sa_alpha_picks")]
    reject_entry(b, entry)
    if independent == "new-provider":
        with b.conn:
            b.conn.execute("UPDATE sa_articles SET detail_ticker='OTHER' WHERE article_id='2001'")
    current = contexts(b)
    assert [dict(row) for row in b.conn.execute("SELECT * FROM sa_alpha_picks")] == holdings
    basis = "canonical_id" if independent == "canonical-other" else "accepted_link" if independent == "human-other" else "provider_identity"
    assert any(m["basis"] == basis and m["lineage_id"] == 80 for m in current["memberships"][0])
    assert not any(m["basis"] == "canonical_id" and m["lineage_id"] == 70 for m in current["memberships"][0])
    assert scope.portfolio_comment_window(current["writer"]) is None
    assert scope.portfolio_comment_write_gate(b.conn, "2001", None, None) == (None, False)


def test_unopposed_legacy_canonical_remains_authority_without_invented_origin(boundary):
    b = boundary
    with b.conn:
        b.conn.execute("UPDATE sa_alpha_picks SET canonical_article_id='2001' WHERE lineage_id=70")
    current = contexts(b)
    assert any(m["basis"] == "canonical_id" and m["lineage_id"] == 70 for m in current["memberships"][0])
    assert current["writer"]["has_stock_association"]


def test_unselected_negative_preserves_independent_canonical_authority(boundary):
    b = boundary
    with b.conn:
        b.conn.execute("UPDATE sa_alpha_picks SET canonical_article_id='2001' WHERE lineage_id=70")
    apply(b.case, **journal(b.case, article_id="2001", event=True, negative=True))
    current = contexts(b)
    assert current["inventory"][2][0]["canonical_article_id"] == "2001"
    assert current["inventory"][2][0]["canonical_authority_reason"] is None
    assert current["writer"]["has_stock_association"]
    assert any(m["basis"] == "canonical_id" for m in current["memberships"][0])


def test_unselected_negative_cannot_claim_an_earlier_revocation(boundary):
    b = boundary
    entry = projected_entry(b)
    with b.conn:
        b.conn.execute("UPDATE sa_pick_article_links SET revoked_at=? WHERE link_id=?", (AT.isoformat(), entry["link_id"]))
    receipt = apply(b.case, **journal(b.case, article_id="2001", event=True, negative=True))
    assert not receipt.revoked_stock_link_ids
    current = contexts(b)
    assert current["inventory"][2][0]["canonical_authority_reason"] is None
    assert current["writer"]["has_stock_association"]
    assert any(m["basis"] == "canonical_id" for m in current["memberships"][0])


def test_model_cannot_reject_human_projected_entry(boundary):
    b = boundary
    entry = projected_entry(b)
    event = EventKey(lineage_id=70, period_id=b.target.period_id, role="entry", event_anchor_date="2026-10-15")
    human(b.case, "accept_proposal", article_id="2001", stock=(entry["link_id"],),
          role="entry", subtype="entry", event_id=event.event_id)
    before = [dict(row) for row in b.conn.execute("SELECT * FROM sa_alpha_picks")]
    with pytest.raises(ValueError):
        reject_entry(b, entry)
    assert active(b.conn)[0]["link_source"] == "user"
    assert [dict(row) for row in b.conn.execute("SELECT * FROM sa_alpha_picks")] == before
    assert contexts(b)["writer"]["has_stock_association"]


@pytest.mark.parametrize("corruption", ["identity", "before"])
def test_canonical_correction_proof_rejects_inconsistent_receipt(boundary, corruption):
    b = boundary
    receipt = reject_entry(b, projected_entry(b))
    if corruption == "identity":
        b.conn.execute("PRAGMA foreign_keys=OFF")
    with b.conn:
        if corruption == "identity":
            b.conn.execute("UPDATE sa_article_review_receipts SET source_store_id='other' WHERE receipt_id=?", (receipt.receipt_id,))
        else:
            b.conn.execute("UPDATE sa_article_review_receipts SET before_json='{\"rows\":[]}' WHERE receipt_id=?", (receipt.receipt_id,))
    b.conn.execute("PRAGMA foreign_keys=ON")
    with pytest.raises(ValueError, match="relationship_receipt_corrupt"):
        scope.read_comment_scope_source(b.conn, "2001")
