"""Plan-local parsing must not change evidence, roles, or the next observation."""

from collections import Counter
from dataclasses import asdict, replace
import hashlib
import json

import pytest

from src.sa import holding_period_articles as planner
from src import sa_article_reconciliation as reconciliation
from tests.sa_period_article_fixtures import RATIONALE, article, create_case


BODY = ("# Company analysis\n\nRevenue and earnings support valuation.\n\n"
        "Read [QXAT](https://seekingalpha.com/symbol/QXAT) for the outlook.\n\n"
        "Analyst's Disclosure: No position.")


@pytest.fixture
def case(tmp_path):
    conn, projection = create_case(tmp_path / "sa.db")
    yield conn, projection
    conn.close()


def decisions_bytes(decisions):
    return json.dumps([asdict(d) for d in decisions], ensure_ascii=True,
                      separators=(",", ":"), sort_keys=True).encode()


def test_one_whole_article_parse_per_plan(case, monkeypatch):
    conn, projection = case
    article(conn, "9900", "QXAT", "2054-10-01", body=BODY)
    conn.commit()
    parse = reconciliation._ARTICLE_MARKDOWN.parse
    calls = Counter()

    def counted(source, *args, **kwargs):
        calls[source] += 1
        return parse(source, *args, **kwargs)

    monkeypatch.setattr(reconciliation._ARTICLE_MARKDOWN, "parse", counted)
    decisions = planner.plan_period_article_links(conn, projection)
    found = [d for d in decisions if d.article_id == "9900"]
    assert len(found) == 1 and found[0].lineage_id == 70 and found[0].substantive is True
    assert calls[BODY] == 1
    assert planner.plan_period_article_links(conn, projection) == decisions
    assert calls[BODY] == 2, "parse results must not survive a plan"


def test_same_article_entry_and_update_keep_distinct_substantive_results(case):
    conn, projection = case
    article(conn, "9900", "QXAT", "2052-01-01", body="Revenue is growing.")
    conn.commit()
    found = [d for d in planner.plan_period_article_links(conn, projection) if d.article_id == "9900"]
    assert {(d.lineage_id, d.role, d.substantive) for d in found} == {
        (70, None, None), (71, "update", None)}
    assert next(d for d in found if d.lineage_id == 71).update_subtype == "addition"


def test_next_plan_observes_body_and_metadata_changes(case):
    conn, projection = case
    article(conn, "9900", None, "2054-10-01", title="Company analysis", body=BODY)
    conn.commit()
    before = [d for d in planner.plan_period_article_links(conn, projection) if d.article_id == "9900"]
    assert before and all(d.outcome == "accepted" and d.role is None for d in before)
    conn.execute("UPDATE sa_articles SET body_markdown=?,article_type='webinar',list_ticker='QXAG' WHERE article_id='9900'",
                 (RATIONALE,))
    conn.commit()
    after = [d for d in planner.plan_period_article_links(conn, projection) if d.article_id == "9900"]
    assert after and all(d.lineage_id == 3 and d.substantive is False and d.outcome == "candidate" for d in after)


def test_reviewed_planner_decisions_byte_for_byte(case):
    conn, projection = case
    # Synthetic inputs cover role-dependent rationale, disclosure/heading rules,
    # body-only links, provider conflicts, late entries, and retained user links.
    for aid, day, ticker, title, body, kind in [
        ("9900", "2052-01-01", "QXAT", "Stock Buy: QXAT", "Revenue is growing.", "analysis"),
        ("9901", "2052-01-03", "QXAT", "Stock Buy: QXAT", BODY, "analysis"),
        ("9902", "2054-10-01", None, "Company analysis", BODY, "analysis"),
        ("9903", "2054-10-02", "QXAT", "QXAT analysis", "# Revenue valuation\n\nWe sell half today.", "analysis"),
        ("9904", "2054-10-03", "QXAT", "Company analysis", BODY, "webinar"),
        ("9905", "2054-10-04", None, "QXAT commentary", RATIONALE, "analysis"),
        ("9906", "2054-10-05", None, "Portfolio view", BODY + "\n\nRead [QXAG](https://seekingalpha.com/symbol/QXAG) and [QXAB](https://seekingalpha.com/symbol/QXAB).", "analysis"),
    ]:
        article(conn, aid, ticker, day, title=title, body=body, article_type=kind)
    conn.commit()
    encoded = decisions_bytes(planner.plan_period_article_links(conn, projection))
    # B14 separates entry/addition and removes action roles from ordinary analysis.
    # v14: period-bound, null-role analysis is accepted once on its carrier.
    assert hashlib.sha256(encoded).hexdigest() == "f68a53006dd6dadfad61eefe52f38bb40731ac8032726685da154d279a567ddc"


@pytest.mark.parametrize("body,kind,title", [
    (BODY, "analysis", "Stock Buy: QXAT"),
    ("Revenue grows.", "analysis", "Company view"),
    (None, "analysis", "Missing body"),
    (RATIONALE, "webinar", "Discussion"),
    (RATIONALE, "analysis", "Weekly recap"),
    ("# Valuation revenue\n\nWe sell half.", "analysis", "Notice"),
    ("We buy shares.\n\nAnalyst's Disclosure: valuation revenue outlook", "analysis", "Notice"),
    ("[Revenue valuation](https://example.test)\n\n`https://seekingalpha.com/symbol/QXAT`", "analysis", "References"),
    ("Read [QXAT](https://seekingalpha.com.evil.test/symbol/QXAT).\n\n"+RATIONALE, "analysis", "Untrusted"),
])
def test_prepared_article_matches_uncached_public_helpers(body, kind, title):
    evidence = reconciliation.ArticleEvidence("9900", "2052-01-03", title, body, kind, "QXAT", None, bool(body))
    analysis = reconciliation.ArticleAnalysis(evidence)
    assert analysis.symbol_links == reconciliation.article_symbol_links(body)
    for role in ("update", "entry", "exit", "related", "entry", "update"):
        assert analysis.substantive(role) is reconciliation.article_substantive(evidence, role)
    for symbol, day, published in (("QXAT", "2052-01-01", "2052-01-03"),
                                    ("OTHER", "2052-01-02", "2052-01-02")):
        event = reconciliation.PickEvent(70, symbol, "", "entry", day)
        assert analysis.evaluate_candidate(event, published_date=published) == reconciliation.evaluate_candidate(
            event, replace(evidence, published_date=published))


def test_rationale_and_candidate_text_computed_once_per_article(monkeypatch):
    evidence = reconciliation.ArticleEvidence("9900", "2052-01-03", "Stock Buy: QXAT", BODY,
                                               "analysis", "QXAT", None, True)
    analysis = reconciliation.ArticleAnalysis(evidence)
    calls = Counter()
    for name in ("_rationale", "_candidate_text"):
        original = getattr(reconciliation, name)

        def counted(*args, _name=name, _original=original):
            calls[_name] += 1
            return _original(*args)

        monkeypatch.setattr(reconciliation, name, counted)
    for role in ("update", "exit", "related", "entry", "update"):
        assert analysis.substantive(role) is True
    for lid, picked in ((70, "2052-01-01"), (71, "2052-01-02")):
        event = reconciliation.PickEvent(lid, "QXAT", "", "entry", picked)
        assert analysis.evaluate_candidate(event, published_date="2052-01-03").auto_eligible
    assert calls == {"_rationale": 1, "_candidate_text": 1}
