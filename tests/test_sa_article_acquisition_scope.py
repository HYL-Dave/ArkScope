import sqlite3
from datetime import datetime

import pytest

from src import sa_capture_store
from src.profile_state import ProfileStateStore
from src.sa_tracking_memberships import SaTrackingMembershipStore, read_sa_tracking_observations
from tests.test_sa_article_body_recovery import article, pick, link


AT = "2026-09-28T03:34:13+00:00"


@pytest.fixture
def scope_case(tmp_path):
    capture = tmp_path / "capture.db"
    profile = tmp_path / "profile.db"
    conn = sa_capture_store.connect(str(capture))
    ProfileStateStore(profile)
    with sqlite3.connect(profile) as p:
        SaTrackingMembershipStore.install(p)
    yield capture, profile, conn
    conn.close()


def context(case):
    from src.sa.article_acquisition_scope import read_article_scope_context
    capture, profile, conn = case
    conn.commit()
    return read_article_scope_context(sa_db=capture, profile_db=profile)


def accept(case):
    capture, profile, conn = case
    conn.execute("UPDATE sa_alpha_picks SET last_seen_snapshot=?", (AT,))
    conn.commit()
    SaTrackingMembershipStore(profile).reconcile(
        read_sa_tracking_observations(capture), at=AT, bootstrap_actor="attended_user")


def decide(case, aid="1001", operation="comments", **settings):
    from src.sa.article_acquisition_scope import decide_article_acquisition
    from src.sa.article_acquisition_settings import ArticleAcquisitionSettings
    return decide_article_acquisition(aid, operation=operation,
        settings=ArticleAcquisitionSettings(**({"comment_max_article_age_days": 0} | settings)), context=context(case))


def portfolio_decision(case, at="2026-10-19T02:00:00+00:00", **settings):
    from src.sa.article_acquisition_scope import decide_article_acquisition
    from src.sa.article_acquisition_settings import ArticleAcquisitionSettings
    return decide_article_acquisition("1001", operation="comments", context=context(case),
        settings=ArticleAcquisitionSettings(comment_max_article_age_days=0, **settings),
        now=datetime.fromisoformat(at))


def generic_article(conn, aid, **fields):
    """Exercise the portfolio fallback without claiming a verified Alpha Picks URL."""
    article(conn, aid, url=f"https://seekingalpha.com/article/{aid}-fixture", **fields)


@pytest.mark.parametrize("kind", ["recap", "commentary", "webinar"])
def test_portfolio_article_comments_without_membership(scope_case, kind):
    conn = scope_case[2]
    generic_article(conn, "1001", published="2026-10-02", article_type=kind)
    conn.commit()
    before = list(conn.iterdump())
    result = portfolio_decision(scope_case)
    assert result["allowed"] is True
    assert result["effective_membership"] == "unknown"
    assert result["comment_acquisition_kind"] == "portfolio_article"
    assert result["required_comment_scan_scope"] == "recent"
    assert result["comment_admission_until"] == "2026-11-02T05:00:00+00:00"
    assert decide(scope_case, operation="body")["allowed"] is True
    assert list(conn.iterdump()) == before


@pytest.mark.parametrize("published,at,allowed,reason,deadline", [
    ("2026-10-02", "2026-10-02T04:00:00+00:00", True, None, "2026-11-02T05:00:00+00:00"),
    ("2026-10-02", "2026-11-02T04:59:59+00:00", True, None, "2026-11-02T05:00:00+00:00"),
    ("2026-10-02", "2026-11-02T05:00:00+00:00", False, "sa_portfolio_article_window_expired", "2026-11-02T05:00:00+00:00"),
    ("2026-02-06", "2026-03-09T03:59:59+00:00", True, None, "2026-03-09T04:00:00+00:00"),
    ("2026-02-06", "2026-03-09T04:00:00+00:00", False, "sa_portfolio_article_window_expired", "2026-03-09T04:00:00+00:00"),
    ("2026-10-02", "2026-10-02T03:59:59+00:00", False, "sa_article_comments_age_future", "2026-11-02T05:00:00+00:00"),
    (None, "2026-10-19T02:00:00+00:00", False, "sa_article_comments_age_unknown", None),
    ("bad", "2026-10-19T02:00:00+00:00", False, "sa_article_comments_age_unknown", None),
])
@pytest.mark.parametrize("already_scanned", [False, True])
def test_portfolio_window_applies_to_first_and_repeat_scans(
    scope_case, published, at, allowed, reason, deadline, already_scanned,
):
    conn = scope_case[2]
    generic_article(conn, "1001", published=published, article_type="recap")
    if already_scanned:
        conn.execute("UPDATE sa_articles SET comments_fetched_at=?,comment_scan_policy='{}'", (at,))
    result = portfolio_decision(scope_case, at)
    assert result["allowed"] is allowed
    assert result["reason_code"] == reason
    assert result["comment_acquisition_kind"] == "portfolio_article"
    assert result["comment_admission_until"] == deadline


@pytest.mark.parametrize("kind", [None, "analysis", "removal", "review"])
def test_unsupported_type_does_not_get_portfolio_exception(scope_case, kind):
    generic_article(scope_case[2], "1001", published="2026-10-02", article_type=kind)
    assert not portfolio_decision(scope_case)["allowed"]


@pytest.mark.parametrize("guard,reason", [
    ("archive", "sa_article_comments_archived"),
    ("conflict", "sa_article_identity_conflict"),
    ("provider", "sa_article_membership_unresolved"),
    ("url", "sa_portfolio_article_url_invalid"),
    ("removed", "sa_article_membership_removed"),
    ("terminal", "sa_article_permanently_excluded"),
])
def test_portfolio_exception_preserves_safety_guards(scope_case, guard, reason):
    conn = scope_case[2]
    generic_article(conn, "1001", published="2026-10-02", article_type="recap")
    if guard == "archive":
        conn.execute("UPDATE sa_articles SET comment_archive_id='cold'")
    elif guard == "conflict":
        conn.execute("UPDATE sa_articles SET list_ticker='AAA',detail_ticker='BBB'")
    elif guard == "provider":
        conn.execute("UPDATE sa_articles SET list_ticker='UNTRACKED'")
    elif guard == "url":
        conn.execute("UPDATE sa_articles SET url='https://seekingalpha.com/article/1002-other'")
    else:
        pick(conn, 1)
        link(conn, 1, 1, "1001")
        accept(scope_case)
        with sqlite3.connect(scope_case[1]) as profile:
            profile.execute("UPDATE sa_tracking_memberships SET removed_at=?, current_tracking=0,reason=?",
                            (AT, "terminal_delisting" if guard == "terminal" else "user_removed"))
    assert portfolio_decision(scope_case)["reason_code"] == reason
    assert not portfolio_decision(scope_case)["allowed"]


def test_portfolio_stricter_global_age_and_unavailable_authority(scope_case):
    from src.sa.article_acquisition_scope import decide_article_acquisition
    from src.sa.article_acquisition_settings import ArticleAcquisitionSettings
    article(scope_case[2], "1001", published="2026-10-02", article_type="recap")
    result = decide_article_acquisition("1001", operation="comments", context=context(scope_case),
        settings=ArticleAcquisitionSettings(comment_max_article_age_days=10),
        now=datetime.fromisoformat("2026-10-19T02:00:00+00:00"))
    assert result["reason_code"] == "sa_article_comments_age_excluded"
    result = decide_article_acquisition("1001", operation="comments", context={"status":"unavailable"},
        settings=ArticleAcquisitionSettings(comment_max_article_age_days=0))
    assert result["reason_code"] == "sa_article_scope_unavailable"


@pytest.mark.parametrize("association", ["link", "canonical", "provider"])
def test_portfolio_commentary_becomes_stock_article(scope_case, association):
    conn = scope_case[2]
    article(conn, "1001", published="2026-10-02", article_type="commentary")
    assert portfolio_decision(scope_case)["allowed"]
    pick(conn, 1, canonical="1001" if association == "canonical" else None)
    if association == "link":
        link(conn, 1, 1, "1001")
    elif association == "provider":
        conn.execute("UPDATE sa_articles SET list_ticker='KEEP'")
    accept(scope_case)
    before = list(conn.iterdump())
    result = portfolio_decision(scope_case, "2026-12-19T02:00:00+00:00")
    assert result["allowed"]
    assert result["effective_membership"] == "current"
    assert result["comment_acquisition_kind"] is None
    assert result["required_comment_scan_scope"] is None
    assert result["comment_admission_until"] is None
    assert list(conn.iterdump()) == before


def test_legacy_inventory_without_type_is_not_a_portfolio_article(scope_case):
    generic_article(scope_case[2], "1001", published="2026-10-02", article_type="recap")
    scope_case[2].execute("DROP INDEX idx_sa_articles_type")
    scope_case[2].execute("ALTER TABLE sa_articles DROP COLUMN article_type")
    assert context(scope_case)["status"] == "ok"
    assert not portfolio_decision(scope_case)["allowed"]


def test_period_role_corrections_preserve_existing_acquisition_and_archives(scope_case):
    from src.sa.holding_period_articles import plan_period_article_links, article_evidence_sha256, apply_period_article_links
    from tests.sa_period_article_fixtures import create_case
    capture, _, conn = scope_case
    seeded, projection = create_case(capture)
    seeded.close()
    conn.execute("UPDATE sa_articles SET comment_archive_id='retained-archive' WHERE article_id='9500134'")
    accept(scope_case)
    aids = [r[0] for r in conn.execute("SELECT article_id FROM sa_articles")]
    before = {(aid, op):decide(scope_case, aid, op) for aid in aids for op in ("body", "comments")}
    decisions = plan_period_article_links(conn, projection)
    proof = article_evidence_sha256(conn, projection)
    conn.execute("BEGIN IMMEDIATE")
    apply_period_article_links(conn, decisions, expected_evidence_sha256=proof)
    conn.commit()
    after = {(aid, op):decide(scope_case, aid, op) for aid in aids for op in ("body", "comments")}
    for key in before:
        assert {k:v for k,v in before[key].items() if k != "context_id"} == {
            k:v for k,v in after[key].items() if k != "context_id"}
    assert after[("9500134", "comments")]["reason_code"] == "sa_article_comments_archived"
    assert conn.execute("SELECT comment_archive_id FROM sa_articles WHERE article_id='9500134'").fetchone()[0] == "retained-archive"


@pytest.mark.parametrize("symbol", ["QXBA", "QXAV"])
def test_stale_current_does_not_reactivate_former_discussions(scope_case, symbol):
    _, profile, conn = scope_case
    pick(conn, 1, symbol, stale=1)
    pick(conn, 1, symbol, status="closed")
    article(conn, "1001", ticker=symbol)
    accept(scope_case)
    before = list(conn.iterdump())
    result = decide(scope_case)
    assert result["allowed"] is False
    assert result["effective_membership"] == "former"
    assert decide(scope_case, operation="body")["allowed"] is True
    assert decide(scope_case, comment_scope="tracked")["allowed"] is True
    assert list(conn.iterdump()) == before
    assert SaTrackingMembershipStore(profile).list_memberships()[0]["portfolio_status"] == "closed"


@pytest.mark.parametrize("reentry", [False, True])
def test_current_wins_without_rewriting_old_cohort_links(scope_case, reentry):
    _, _, conn = scope_case
    pick(conn, 1, "LIVE", status="closed")
    pick(conn, 2 if reentry else 1, "LIVE", picked="2026-01-01" if reentry else "2024-01-10")
    article(conn, "1001", published="2024-01-10")
    link(conn, 1, 1, "1001")
    accept(scope_case)
    before = list(conn.iterdump())
    result = decide(scope_case)
    assert result["allowed"] is True
    assert result["effective_membership"] == "current"
    assert list(conn.iterdump()) == before


@pytest.mark.parametrize("symbol", ["QXAD", "QXAP", "QXAY"])
def test_terminal_exclusion_survives_fresh_current_metadata(scope_case, symbol):
    _, profile, conn = scope_case
    pick(conn, 1, symbol, status="closed")
    article(conn, "1001", ticker=symbol)
    link(conn, 1, 1, "1001")
    accept(scope_case)
    with sqlite3.connect(profile) as p:
        p.execute("UPDATE sa_tracking_memberships SET reason='terminal_delisting',removed_at=?,current_tracking=0", (AT,))
    pick(conn, 2, symbol, picked="2026-09-01")
    for operation in ("body", "comments"):
        result = decide(scope_case, operation=operation, comment_scope="tracked")
        assert result["allowed"] is False
        assert result["reason_code"] == "sa_article_permanently_excluded"


def test_unknown_ownership_is_body_only_without_source_conflict(scope_case):
    _, _, conn = scope_case
    article(conn, "1001")
    assert decide(scope_case)["allowed"] is False
    assert decide(scope_case, operation="body")["allowed"] is True
    assert decide(scope_case, operation="body", body_scope="current")["allowed"] is False


def test_title_candidate_does_not_authorize_discussion_collection(scope_case):
    _, _, conn = scope_case
    pick(conn, 1, "LIVE")
    article(conn, "1001", title="LIVE: Stock Buy", published="2024-01-10")
    accept(scope_case)
    assert decide(scope_case, operation="body", body_scope="current")["allowed"] is True
    assert decide(scope_case, operation="comments")["allowed"] is False
    assert decide(scope_case, operation="comments", comment_scope="tracked")["allowed"] is False


def test_conflicting_source_identity_is_not_overridden_by_wide_scope(scope_case):
    _, _, conn = scope_case
    article(conn, "1001", listed="AAA", detail="BBB")
    for op in ("body", "comments"):
        assert decide(scope_case, operation=op)["allowed"] is False


def test_missing_profile_authority_blocks_without_creating_it(tmp_path):
    from src.sa.article_acquisition_scope import read_article_scope_context
    capture = tmp_path / "capture.db"
    conn = sa_capture_store.connect(str(capture))
    conn.close()
    profile = tmp_path / "missing.db"
    result = read_article_scope_context(sa_db=capture, profile_db=profile)
    assert result["status"] == "unavailable"
    assert not profile.exists()


def test_uninstalled_tracking_is_not_treated_as_empty_exclusions(scope_case):
    from src.sa.article_acquisition_scope import read_article_scope_context
    capture, profile, _ = scope_case
    other = profile.with_name("not-installed.db")
    ProfileStateStore(other)
    assert read_article_scope_context(sa_db=capture, profile_db=other)["status"] == "unavailable"


def manifest(case, **values):
    from src.sa.article_body_recovery import build_recovery_manifest
    from src.sa.article_acquisition_settings import ArticleAcquisitionSettings
    return build_recovery_manifest(case[0], as_of="2026-09-28",
        settings=ArticleAcquisitionSettings(**values), scope_context=context(case))


def test_default_manifest_includes_old_former_and_unknown_dates(scope_case):
    _, _, conn = scope_case
    pick(conn, 1, "OLD", status="closed")
    article(conn, "1001", published="2022-01-01", ticker="OLD")
    article(conn, "1002", published=None)
    accept(scope_case)
    result = manifest(scope_case)
    assert result["status"] == "ok"
    assert {r["article_id"] for r in result["targets"]} == {"1001", "1002"}
    assert "published_date_unknown" in next(r for r in result["targets"] if r["article_id"] == "1002")["reasons"]
    assert result["scope"]["recent_days"] == 0
    assert result["cutoff"] is None


def test_current_only_holds_former_without_deleting_it(scope_case):
    _, _, conn = scope_case
    pick(conn, 1, "OLD", status="closed")
    article(conn, "1001", ticker="OLD")
    accept(scope_case)
    before = list(conn.iterdump())
    result = manifest(scope_case, body_scope="current")
    assert result["targets"] == []
    assert result["held"][0]["reason_code"] == "sa_article_former_out_of_scope"
    assert list(conn.iterdump()) == before


def test_age_limit_holds_undated_nonentry_but_not_current_entry(scope_case):
    _, _, conn = scope_case
    pick(conn, 1, "LIVE")
    article(conn, "1001", published="2022-01-01")
    article(conn, "1002", published=None)
    article(conn, "1003", published="2020-01-01")
    link(conn, 1, 1, "1001")
    accept(scope_case)
    result = manifest(scope_case, body_lookback_days=365)
    assert [r["article_id"] for r in result["targets"]] == ["1001"]
    assert {r["article_id"] for r in result["held"]} == {"1002", "1003"}
    result = manifest(scope_case, body_lookback_days=2**53 - 1)
    assert {r["article_id"] for r in result["targets"]} == {"1001", "1003"}
    assert result["cutoff"] == "0001-01-01"


def test_preview_policy_hash_changes_without_truncating_inventory(scope_case):
    _, _, conn = scope_case
    for aid in ("1001", "1002", "1003"):
        article(conn, aid)
    first = manifest(scope_case)
    limited = manifest(scope_case, max_articles_per_job=1)
    assert len(limited["targets"]) == 3
    assert first["manifest_id"] != limited["manifest_id"]


def test_accepted_alias_keeps_identity_but_not_origin_mutation(scope_case):
    _, profile, conn = scope_case
    pick(conn, 1, "OLD", status="closed")
    pick(conn, 2, "NEW", picked="2026-01-01")
    article(conn, "1001")
    link(conn, 1, 1, "1001")
    accept(scope_case)
    with sqlite3.connect(profile) as p:
        p.execute("CREATE TABLE ticker_identity_links(source_ticker TEXT,successor_ticker TEXT,reversed_at TEXT)")
        p.execute("INSERT INTO ticker_identity_links VALUES('OLD','NEW',NULL)")
    before = list(conn.iterdump())
    assert decide(scope_case)["allowed"] is True
    assert list(conn.iterdump()) == before


def test_shared_article_current_membership_survives_other_terminal_link(scope_case):
    _, profile, conn = scope_case
    pick(conn, 1, "RETIRED", status="closed")
    pick(conn, 2, "LIVE")
    article(conn, "1001")
    link(conn, 1, 1, "1001")
    link(conn, 2, 2, "1001")
    accept(scope_case)
    with sqlite3.connect(profile) as p:
        p.execute("UPDATE sa_tracking_memberships SET reason='terminal_delisting',removed_at=? WHERE ticker='RETIRED'", (AT,))
    assert decide(scope_case)["allowed"] is True


def test_older_closed_capture_does_not_override_newer_current_authority(scope_case):
    _, _, conn = scope_case
    pick(conn, 1, "LIVE")
    article(conn, "1001", ticker="LIVE")
    accept(scope_case)
    conn.execute("UPDATE sa_alpha_picks SET portfolio_status='closed', last_seen_snapshot='2026-08-01T00:00:00+00:00'")
    assert decide(scope_case)["allowed"] is True


def test_unapplied_newer_exit_is_not_stale_current_permission(scope_case):
    _, _, conn = scope_case
    pick(conn, 1, "LIVE")
    article(conn, "1001", ticker="LIVE")
    accept(scope_case)
    conn.execute("UPDATE sa_alpha_picks SET portfolio_status='closed', last_seen_snapshot='2026-09-29T00:00:00+00:00'")
    assert decide(scope_case)["allowed"] is False


def test_removed_old_cohort_does_not_disable_legitimate_new_cohort(scope_case):
    _, profile, conn = scope_case
    pick(conn, 1, "AGAIN", status="closed")
    pick(conn, 2, "AGAIN", picked="2026-02-01")
    article(conn, "1001")
    article(conn, "1002")
    link(conn, 1, 1, "1001")
    link(conn, 2, 2, "1002")
    accept(scope_case)
    store = SaTrackingMembershipStore(profile)
    old = next(r for r in store.list_memberships() if r["picked_date"] == "2024-01-10")
    store.remove(old["membership_id"], at=AT)
    assert decide(scope_case, "1001")["allowed"] is False
    assert decide(scope_case, "1002")["allowed"] is True


def test_symbol_reuse_without_article_link_does_not_inherit_new_current(scope_case):
    _, profile, conn = scope_case
    pick(conn, 1, "REUSE", status="closed")
    pick(conn, 2, "REUSE", picked="2026-02-01")
    article(conn, "1001", ticker="REUSE")
    accept(scope_case)
    with sqlite3.connect(profile) as p:
        p.execute("UPDATE sa_tracking_memberships SET reason='terminal_delisting',removed_at=? WHERE picked_date='2024-01-10'", (AT,))
    result = decide(scope_case)
    assert result["allowed"] is False
    assert result["reason_code"] == "sa_article_identity_conflict"


def test_manifest_refuses_context_from_a_different_capture_snapshot(scope_case):
    from src.sa.article_body_recovery import build_recovery_manifest
    from src.sa.article_acquisition_settings import ArticleAcquisitionSettings
    capture, _, conn = scope_case
    article(conn, "1001")
    old = context(scope_case)
    article(conn, "1002")
    conn.commit()
    result = build_recovery_manifest(capture, settings=ArticleAcquisitionSettings(), scope_context=old)
    assert result["status"] == "unavailable"
    assert result["targets"] == []
