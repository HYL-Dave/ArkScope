import hashlib
import json
import sqlite3

import pytest

from src.sa.holding_period_articles import apply_period_article_links, article_evidence_sha256, plan_period_article_links
from src.sa.holding_period_reader import read_holding_period
from src.sa.article_reader import read_article
from src.sa.article_associations import pick_articles
from src.sa.article_acquisition_settings import ArticleAcquisitionSettings
from tests.sa_period_article_fixtures import article, create_case, link


@pytest.fixture
def captured(tmp_path):
    path = tmp_path / "capture.db"
    conn, projection = create_case(path)
    conn.execute("BEGIN IMMEDIATE")
    apply_period_article_links(conn, plan_period_article_links(conn, projection),
                               expected_evidence_sha256=article_evidence_sha256(conn, projection))
    conn.commit()
    pid = next(k for k, p in projection.periods.items() if p["security_key"] == "QXAT")
    yield path, conn, pid
    conn.close()


def test_period_views_are_bounded_distinct_and_read_only(captured, monkeypatch):
    path, conn, pid = captured
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    original = sqlite3.connect
    statements = []
    def connect(url, **kw):
        assert url.endswith("?mode=ro") and kw["uri"] is True
        c = original(url, **kw)
        c.set_trace_callback(statements.append)
        return c
    monkeypatch.setattr(sqlite3, "connect", connect)
    articles = read_holding_period(path, pid, view="articles")
    assert articles["status"] == "ok"
    assert articles["period"]["focus_article_id"] is None
    assert articles["period"]["focus_articles"] == {
        "entry_main": None, "latest_analysis": "9500138", "exit_main": None}
    assert articles["period"]["member_count"] == 2
    assert len(articles["rows"]) == 2
    assert all(r["roles"] == ["update"] and r["update_subtypes"] == ["trim"] for r in articles["rows"])
    timeline = read_holding_period(path, pid)
    assert timeline["pagination"]["total"] > 5
    assert len(timeline["rows"]) == 5
    assert "membership_delta" not in json.dumps(timeline)
    assert all(r["first_observed_at"] and r["precision"] == "date" for r in timeline["rows"])
    tranches = read_holding_period(path, pid, view="tranches")
    assert len(tranches["rows"]) == 2
    assert "PRAGMA query_only=ON" in statements and "BEGIN" in statements
    assert not any(s.startswith(("INSERT", "UPDATE", "DELETE", "ALTER", "CREATE")) for s in statements)
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before


@pytest.mark.parametrize("args", [{"offset":True}, {"offset":"1"}, {"offset":-1}, {"limit":0},
    {"limit":21}, {"limit":1.5}, {"limit":False}, {"view":"all"}])
def test_strict_page_arguments(captured, args):
    path, _, pid = captured
    assert read_holding_period(path, pid, **args)["error_code"] == "sa_holding_period_pagination_invalid"


def test_out_of_period_manual_link_remains_visible_but_cannot_be_focus(captured):
    path, conn, _ = captured
    pid = conn.execute("SELECT period_id FROM sa_holding_period_members WHERE lineage_id=80").fetchone()[0]
    article(conn, "9996", "QXAV", "2054-10-14")
    link(conn, 80, "9996", "update", "2054-10-14", source="user")
    conn.commit()
    result = read_holding_period(path, pid, view="articles")
    assert result["period"]["focus_article_id"] == "9500130"
    assert result["period"]["focus_articles"]["exit_main"] == "9500130"
    row = next(r for r in result["rows"] if r["article_id"] == "9996")
    assert row["roles"] == ["update"] and row["focus_exclusion"] == "period_evidence_unresolved"
    assert conn.execute("SELECT role FROM sa_pick_article_links WHERE article_id='9996'").fetchone()[0] == "update"


def test_timeline_orders_timestamps_by_instant_not_offset_text(captured):
    path, conn, pid = captured
    for aid, stamp in [("9990","2054-10-14T11:00:00-04:00"),("9991","2054-10-14T14:30:00+00:00")]:
        article(conn, aid, "QXAT", stamp)
        link(conn, 70, aid, "update", "2054-10-14")
    conn.commit()
    result = read_holding_period(path, pid, limit=20)
    rows = [r["article_id"] for r in result["rows"] if r.get("article_id") in {"9990","9991"}]
    assert rows == ["9991","9990"]


def test_snapshot_full_semantics_not_refresh_proof(captured):
    path, conn, pid = captured
    first = read_holding_period(path, pid, limit=1)
    assert read_holding_period(path, pid, offset=1)["error_code"] == "sa_holding_period_snapshot_required"
    stored = json.loads(conn.execute("SELECT projection_json FROM sa_portfolio_period_state").fetchone()[0])
    stored["last_pair"]["observed_at"] = "2054-10-15T16:00:00+00:00"
    for t in stored["tranches"].values():
        t["last_current_at"] = "2054-10-15T16:00:00+00:00"
    conn.execute("UPDATE sa_portfolio_period_state SET projection_json=?", (json.dumps(stored),))
    conn.commit()
    again = read_holding_period(path, pid, offset=1, snapshot_id=first["snapshot_id"])
    assert again["status"] == "ok"
    assert again["observation"]["last_admitted_at"] != first["observation"]["last_admitted_at"]
    stored["semantic_revision"] += 1
    stored["uncertainties"] = [{"lineage_ids":[70], "security_key":"QXAT", "reason_code":"sa_holding_exit_evidence_missing"}]
    conn.execute("UPDATE sa_portfolio_period_state SET projection_json=?,semantic_revision=?", (json.dumps(stored), stored["semantic_revision"]))
    conn.commit()
    assert read_holding_period(path, pid, offset=1, snapshot_id=first["snapshot_id"])["error_code"] == "sa_holding_period_snapshot_changed"
    new = read_holding_period(path, pid)
    assert "sa_holding_exit_evidence_missing" in new["period"]["boundary_reasons"]
    assert set(new["research_sections"]) == {"stock_analysis", "recent_background", "incidental"}
    for descriptor in new["research_sections"].values():
        assert descriptor["status"] == "unavailable" and descriptor["count"] is None
        assert descriptor["reason_code"] == "sa_review_target_not_admitted"
        assert descriptor["source_ref"]["target"]["period_id"] == pid
    from src.sa.article_review_reader import read_article_research
    research = read_article_research(path, target=new["research_sections"]["stock_analysis"]["source_ref"]["target"])
    assert research["status"] == "unavailable"


def test_article_and_pick_references_do_not_apply_proposals(captured):
    path, conn, pid = captured
    article(conn, "9999", "QXAT", "2054-10-14")
    conn.commit()
    period = read_holding_period(path, pid, view="articles")
    assert "9999" not in [r["article_id"] for r in period["rows"]]
    picked = pick_articles(conn, 70, "QXAT")
    assert picked["update"]["total"] == 2
    assert picked["update"]["source_ref"]["period_id"] == pid
    assert all(r["article_id"] != "9500138" for r in picked["related"])
    result = read_article(path, "9500138", comment_settings=ArticleAcquisitionSettings())
    association = result["associations"][0]
    assert association["role"] == "update" and association["update_subtype"] == "trim"
    assert association["period_id"] == pid
    assert result["pagination"]["total_associations"] == 2


def test_unknown_unavailable_missing_and_association_continuation(captured, tmp_path):
    path, conn, pid = captured
    assert read_holding_period(path, "missing")["error_code"] == "sa_holding_period_not_found"
    empty = tmp_path / "empty.db"
    with sqlite3.connect(empty):
        pass
    assert read_holding_period(empty, pid)["error_code"] == "sa_holding_period_unavailable"
    first = read_article(path, "9500138", association_limit=1, comment_settings=ArticleAcquisitionSettings())
    assert len(first["associations"]) == 1 and first["pagination"]["next_association_offset"] == 1
    assert read_article(path, "9500138", association_offset=1, comment_settings=ArticleAcquisitionSettings())["error_code"] == "sa_article_snapshot_required"
    second = read_article(path, "9500138", association_offset=1, association_limit=1,
                          snapshot_id=first["snapshot_id"], comment_settings=ArticleAcquisitionSettings())
    assert second["associations"][0]["link_id"] != first["associations"][0]["link_id"]


def test_many_rows_and_long_titles_paginate_without_losing_ids(captured):
    path, conn, pid = captured
    for i in range(40):
        article(conn, str(8000+i), "QXAT", "2054-10-01", title="Long title " * 200)
        link(conn, 70, str(8000+i), "update", "2054-10-01")
    conn.commit()
    first = read_holding_period(path, pid, view="articles")
    assert len(json.dumps(first, ensure_ascii=False)) < 7744
    assert first["pagination"]["total"] == 42
    ids, page = [], first
    while True:
        ids.extend(r["article_id"] for r in page["rows"])
        offset = page["pagination"]["next_offset"]
        if offset is None:
            break
        page = read_holding_period(path, pid, view="articles", offset=offset, snapshot_id=first["snapshot_id"])
    assert len(ids) == len(set(ids)) == 42
    conn.execute("UPDATE sa_articles SET title='changed' WHERE article_id='8039'")
    conn.commit()
    assert read_holding_period(path, pid, view="articles", offset=5, snapshot_id=first["snapshot_id"])["error_code"] == "sa_holding_period_snapshot_changed"


def test_semantic_revision_alone_changes_snapshot(captured):
    path, conn, pid = captured
    first = read_holding_period(path, pid)
    stored = json.loads(conn.execute("SELECT projection_json FROM sa_portfolio_period_state").fetchone()[0])
    stored["semantic_revision"] += 1
    conn.execute("UPDATE sa_portfolio_period_state SET projection_json=?,semantic_revision=?", (json.dumps(stored), stored["semantic_revision"]))
    conn.commit()
    assert read_holding_period(path, pid)["snapshot_id"] != first["snapshot_id"]


def test_article_snapshot_includes_other_focus_article_changes_not_observation(captured):
    path, conn, pid = captured
    settings = ArticleAcquisitionSettings()
    first = read_article(path, "9500123", comment_settings=settings)
    conn.execute("UPDATE sa_articles SET body_markdown='We reduced the position.' WHERE article_id='9500138'")
    conn.commit()
    second = read_article(path, "9500123", comment_settings=settings)
    assert second["snapshot_id"] != first["snapshot_id"]
    assert second["associations"][0]["focus_article_id"] is None
    period = read_holding_period(path, pid, view="articles")
    assert period["period"]["focus_articles"]["latest_analysis"] == "9500123"


def test_oversize_period_request_keeps_snapshot(captured):
    path, conn, pid = captured
    from src.tools.retained_read_results import retained_read_reducer
    first = read_holding_period(path, pid)
    oversized = json.dumps({**first, "rows":[{"text":"x"*12000}]})
    reduced, _ = retained_read_reducer("get_sa_holding_period")(oversized, budget=8000)
    failure = json.loads(reduced)
    assert failure["error_code"] == "sa_holding_period_page_too_large"
    assert failure["snapshot_id"] == first["snapshot_id"] and failure["period_id"] == pid


def test_actual_twenty_article_page_is_bounded_and_retry_keeps_snapshot(captured, monkeypatch):
    from src.sa import holding_period_reader
    monkeypatch.setattr(holding_period_reader, "_LIMIT", 8000)
    path, conn, pid = captured
    for i in range(20):
        article(conn, str(9100+i), "QXAT", "2054-10-01", title="Long title " * 200)
        link(conn, 70, str(9100+i), "update", "2054-10-01")
    conn.commit()
    first = read_holding_period(path, pid, view="articles", limit=1)
    result = read_holding_period(path, pid, view="articles", limit=20)
    assert len(json.dumps(result, ensure_ascii=False)) <= 8000
    assert result["status"] == "unavailable"
    assert result["error_code"] == "sa_holding_period_page_too_large"
    assert result["period_id"] == pid and result["snapshot_id"] == first["snapshot_id"]
    retry = read_holding_period(path, pid, view="articles", limit=5, snapshot_id=result["snapshot_id"])
    assert retry["status"] == "ok" and retry["snapshot_id"] == first["snapshot_id"]
    assert len(json.dumps(retry, ensure_ascii=False)) < 7744


def test_default_byte_capacity_keeps_twenty_article_rows(captured):
    path, conn, pid = captured
    for i in range(20):
        article(conn, str(9200+i), "QXAT", "2054-10-01", title="Long title " * 200)
        link(conn, 70, str(9200+i), "update", "2054-10-01")
    conn.commit()
    before = list(conn.iterdump())
    result = read_holding_period(path, pid, view="articles", limit=20)
    assert result["status"] == "ok"
    assert len(result["rows"]) == result["pagination"]["limit"] == 20
    assert result["pagination"]["total"] == 22 and result["pagination"]["next_offset"] == 20
    assert len(json.dumps(result, ensure_ascii=False).encode()) > 8000
    assert all(len(row["title"]) <= 180 and row["link_count"] for row in result["rows"])
    assert list(conn.iterdump()) == before


def test_multisecurity_article_pages_every_reference_and_keeps_body(captured):
    path, conn, _ = captured
    for lid in (2, 3, 16, 80, 81):
        link(conn, lid, "9500138", "update", "2054-09-08")
    conn.execute("UPDATE sa_articles SET body_markdown=? WHERE article_id='9500138'", ("Revenue valuation outlook. "*1000,))
    conn.commit()
    settings = ArticleAcquisitionSettings()
    first = read_article(path, "9500138", comment_settings=settings)
    assert len(first["body_markdown"]) == 2000 and len(json.dumps(first)) < 7744
    assert first["pagination"]["total_associations"] == 7
    seen, page = [], first
    while True:
        seen.extend(a["link_id"] for a in page["associations"])
        offset = page["pagination"]["next_association_offset"]
        if offset is None:
            break
        page = read_article(path, "9500138", association_offset=offset, snapshot_id=first["snapshot_id"], comment_settings=settings)
    assert len(set(seen)) == 7
