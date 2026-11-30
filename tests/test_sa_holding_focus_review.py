"""Review regressions use synthetic prose, not retained private article bodies."""

import json

import pytest

from src.sa.holding_period_articles import plan_period_article_links, select_focus, select_focus_slots
from src.sa.holding_period_reader import read_holding_period
from src.sa_article_reconciliation import ArticleEvidence, article_substantive
from tests.sa_period_article_fixtures import RATIONALE, article, link
from tests.test_sa_holding_period_articles import period_articles, apply
from tests.test_sa_article_relationship_owner import case


ONE_FAMILY = "Earnings reflect durable customer relationships and a disciplined operating model across a broad set of customers. " * 8


def linked_prose(symbols):
    return RATIONALE + "\n\n" + " ".join(f"[{s}](https://seekingalpha.com/symbol/{s})" for s in symbols)


@pytest.mark.parametrize("count", [2, 3])
@pytest.mark.parametrize("stored", [False, True])
def test_body_only_multisecurity_is_candidate_mention_not_update(period_articles, count, stored):
    conn, projection = period_articles
    symbols = ["QXAT", "QXAB", "QXAF"][:count] + ["SPY", "QQQ"]
    article(conn, "9000", None, "2054-10-01", title="Quarterly developments", body=linked_prose(symbols))
    if stored:
        link(conn, 70, "9000", "update", "2054-10-01")
        conn.execute("UPDATE sa_pick_article_links SET evidence_codes=? WHERE article_id='9000'",
                     (json.dumps(["body_symbol_link", "accepted_period_link", "substantive_true"]),))
    conn.commit()
    decisions = plan_period_article_links(conn, projection)
    selected = [d for d in decisions if d.article_id == "9000" and d.lineage_id in {70,71}]
    assert selected
    if count == 3:
        assert {(d.role, d.update_subtype, d.outcome) for d in selected} == {("related", None, "candidate")}
        assert all("body_multi_security_mention" in d.evidence_codes for d in selected)
        assert select_focus_slots(decisions, period_id=selected[0].period_id)["latest_analysis"] == "9500138"
    else:
        # Two QXAT tranches still count as one security; index links are not holdings.
        assert {(d.role, d.outcome) for d in selected} == ({("update", "accepted")} if stored else {(None, "accepted")})
        assert select_focus_slots(decisions, period_id=selected[0].period_id)["latest_analysis"] == "9000"
    assert select_focus(decisions, period_id=selected[0].period_id) is None
    apply(conn, projection)
    if count == 3 and not stored:
        assert conn.execute("SELECT count(*) FROM sa_pick_article_links WHERE article_id='9000'").fetchone()[0] == 0


@pytest.mark.parametrize("evidence", ["body_only", "provider", "title", "event_link", "trim_link", "manual_update"])
def test_reader_and_plan_agree_on_multisecurity_focus_with_strong_evidence_exceptions(period_articles, evidence):
    conn, projection = period_articles
    apply(conn, projection)
    article(conn, "9000", "QXAT" if evidence == "provider" else None, "2054-10-01",
            title="QXAT earnings follow-up" if evidence == "title" else "Quarterly developments",
            body=linked_prose(["QXAT", "QXAB", "QXAF"]))
    role = "entry" if evidence == "event_link" else "update"
    link(conn, 70, "9000", role, "2051-01-01" if role == "entry" else "2054-10-01",
         source="user" if evidence == "manual_update" else "auto")
    if evidence == "trim_link":
        conn.execute("UPDATE sa_pick_article_links SET evidence_codes='[\"update_trim\"]', event_anchor_date='2054-09-08' WHERE article_id='9000'")
    conn.commit()
    decisions = plan_period_article_links(conn, projection)
    chosen = next(d for d in decisions if d.article_id == "9000" and d.lineage_id == 70)
    assert chosen.outcome == ("candidate" if evidence == "body_only" else "accepted")
    expected = "9500138" if evidence == "body_only" else "9000"
    assert select_focus_slots(decisions, period_id=chosen.period_id)["latest_analysis"] == expected
    expected_main = "9000" if evidence == "event_link" else None
    assert select_focus(decisions, period_id=chosen.period_id) == expected_main
    # Readers must reject an already-stored body-only update as a focus too.
    path = conn.execute("PRAGMA database_list").fetchone()[2]
    result = read_holding_period(path, chosen.period_id, view="articles")
    assert result["period"]["focus_article_id"] == expected_main
    assert result["period"]["focus_articles"]["latest_analysis"] == expected
    row = next(r for r in result["rows"] if r["article_id"] == "9000")
    assert row["focus_exclusion"] == ("body_multi_security_mention" if evidence == "body_only" else None)
    # Inspection alone never changes an accepted link or a user choice.
    assert conn.execute("SELECT role FROM sa_pick_article_links WHERE article_id='9000'").fetchone()[0] == role


def test_multisecurity_title_without_body_or_provider_support_stays_candidate(period_articles):
    conn, projection = period_articles
    article(conn, "9000", None, "2054-10-01", title="QXAT earnings follow-up",
            body=linked_prose(["QXAB", "QXAF", "QXAG"]))
    conn.commit()
    decisions = [d for d in plan_period_article_links(conn, projection) if d.article_id == "9000" and d.lineage_id in {70,71}]
    assert decisions and all(d.outcome == "candidate" for d in decisions)
    assert all("title_symbol" in d.evidence_codes for d in decisions)


@pytest.mark.parametrize("symbol,aid,sale", [
    ("QXAW", "9500111", "2053-02-18"), ("QXAV", "9500117", "2053-10-29"),
    ("QXAX", "9500103", "2052-03-19"),
])
def test_historical_trim_stays_trim_after_the_period_has_closed(tmp_path, symbol, aid, sale):
    from src import sa_capture_store
    from src.sa.holding_period_store import apply_period_transition
    from tests.sa_holding_period_fixtures import pick
    from tests.test_sa_holding_period_store import seed_lineages
    from tests.test_sa_holding_periods import transition

    # Reviewed trim dates/IDs; the entry/final sale and prose are synthetic.
    rows = (pick(1, "QXAT", "2051-01-01", weight="100"),
            pick(2, symbol, "2051-01-01", "closed", sale, None),
            pick(2, symbol, "2051-01-01", "closed", "2054-10-01", None))
    conn = sa_capture_store.connect(str(tmp_path / "sa.db"))
    try:
        seed_lineages(conn, rows)
        initial = transition(rows)
        conn.execute("BEGIN IMMEDIATE")
        apply_period_transition(conn, initial, expected_revision=0)
        conn.commit()
        article(conn, aid, symbol, sale)
        link(conn, 2, aid, "exit", sale)
        conn.commit()
        decisions = plan_period_article_links(conn, initial.projection)
        chosen = next(d for d in decisions if d.article_id == aid)
        assert (chosen.role, chosen.update_subtype, chosen.outcome) == ("update", "trim", "accepted")
        assert initial.projection.periods[chosen.period_id]["state"] == "closed"
        assert apply(conn, initial.projection)["corrected"] == 1
        assert apply(conn, initial.projection)["corrected"] == 0
    finally:
        conn.close()


def test_shared_selection_date_does_not_make_body_mentions_entry_analysis(period_articles):
    conn, projection = period_articles
    article(conn, "9000", None, "2052-01-01", title="Quarterly developments",
            body=linked_prose(["QXAT", "QXAB", "QXAF"]))
    conn.commit()
    decisions = [d for d in plan_period_article_links(conn, projection) if d.article_id == "9000"]
    assert decisions and all((d.role, d.outcome) == ("related", "candidate") for d in decisions)


@pytest.mark.parametrize("role,body,kind,expected", [
    ("entry", ONE_FAMILY, "analysis", True),
    ("update", ONE_FAMILY, "analysis", None),
    ("entry", None, "analysis", None),
    ("entry", ONE_FAMILY, "webinar", False),
    ("entry", ONE_FAMILY, "transcript", False),
    ("entry", ONE_FAMILY, "recap", False),
])
def test_entry_analysis_does_not_require_update_keyword_families(role, body, kind, expected):
    evidence = ArticleEvidence("9000", "2054-10-15", "A Fictional Network Supplier: Stock Buy",
                               body, kind, "QXAI", "QXAI", bool(body))
    assert article_substantive(evidence, role) is expected


@pytest.mark.parametrize("addition", [False, True])
def test_one_family_entry_or_addition_becomes_focus_in_plan_and_reader(period_articles, addition):
    conn, projection = period_articles
    conn.execute("UPDATE sa_articles SET body_markdown=NULL")
    day, lid = ("2052-01-01", 71) if addition else ("2051-01-01", 70)
    article(conn, "9000", "QXAT", day, title="Industrial Network: Stock Buy", body=ONE_FAMILY)
    if addition:
        # Same article, earlier update link: substantive caching must include role.
        link(conn, 70, "9000", "update", day)
    link(conn, lid, "9000", "entry", day)
    conn.commit()
    decisions = plan_period_article_links(conn, projection)
    chosen = next(d for d in decisions if d.article_id == "9000" and d.lineage_id == lid)
    assert chosen.substantive is True and chosen.role == "entry"
    assert chosen.update_subtype == ("addition" if addition else None)
    assert select_focus_slots(decisions, period_id=chosen.period_id)["latest_analysis"] == "9000"
    assert select_focus(decisions, period_id=chosen.period_id) == (None if addition else "9000")
    apply(conn, projection)
    path = conn.execute("PRAGMA database_list").fetchone()[2]
    result = read_holding_period(path, chosen.period_id, view="articles")
    assert result["period"]["focus_article_id"] == (None if addition else "9000")
    assert result["period"]["focus_articles"]["latest_analysis"] == "9000"
    assert next(r for r in result["rows"] if r["article_id"] == "9000")["substantive"] is True


@pytest.mark.parametrize("case", [14], indirect=True)
def test_explicit_none_chosen_and_released_focus_share_reader_and_preview(case, tmp_path):
    from datetime import timedelta
    from src.sa.holding_period_preview import preview_holding_periods
    from src.sa.holding_period_store import scope_rows, load_projection
    from tests.test_sa_holding_period_preview import profile_for
    from tests.test_sa_article_relationship_owner import apply as owner_apply, human, journal
    from tests.test_sa_article_review_maintenance import body, projection_api
    from tests.test_sa_article_review_store import AT as review_clock

    conn, _, target = case
    body(conn, ticker="QXAT", text=RATIONALE)
    from src.sa.article_link_writer import insert_stock_link
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        first = insert_stock_link(conn, lineage_id=70, article_id="a000", role=None, anchor=None,
            source="user", codes=[], at=review_clock.isoformat(), period_id=target.period_id, writer="human")
    body(conn, aid="9001", day=(review_clock - timedelta(days=2)).date().isoformat())
    owner_apply(case, **journal(case, article_id="9001"))
    path = conn.execute("PRAGMA database_list").fetchone()[2]
    profile = tmp_path / "focus-profile.db"
    profile_for(profile, scope_rows(conn, "current") + scope_rows(conn, "closed"))

    def check(expected):
        summary = read_holding_period(path, target.period_id)["period"]
        assert summary["focus_articles"]["latest_analysis"] == expected
        assert summary["focus_article_id"] == "9001"
        preview = preview_holding_periods(sa_db=path, profile_db=profile, observed_at=review_clock.replace(hour=12).isoformat())
        assert [r["article_id"] for r in preview["articles"] if target.period_id in r["focus_proposed"]] == ["9001"]
        assert target.period_id not in {p["period_id"] for p in preview["focus_missing_periods"]}
        decisions = plan_period_article_links(conn, load_projection(conn))
        assert projection_api().effective_focus(conn, period_id=target.period_id, candidates=decisions) == "9001"

    check("9001")
    human(case, "set_focus", article_id=None, focus_slot="latest_analysis")
    check(None)
    human(case, "set_focus", stock=(first,), focus_slot="latest_analysis")
    check("a000")
    human(case, "clear_focus_override", article_id=None, focus_slot="latest_analysis")
    check("9001")


@pytest.mark.parametrize("case", [14], indirect=True)
def test_focus_override_cannot_select_context_only_or_retired_stock(case):
    from tests.test_sa_article_relationship_owner import apply as owner_apply, journal
    from tests.test_sa_article_review_maintenance import projection_api
    from src.sa.holding_period_store import load_projection

    conn, _, target = case
    owner_apply(case, **journal(case, kind="background"))
    from src.sa.article_link_schema import focus_key
    conn.execute("INSERT INTO sa_article_focus_overrides VALUES (?, ?, 'entry_main', 'a000', 0, 'operator', 1, NULL)",
                 (focus_key(target.period_id, "entry_main"), target.period_id))
    conn.commit()
    assert projection_api().effective_focus(conn, period_id=target.period_id,
        candidates=plan_period_article_links(conn, load_projection(conn))) is None
