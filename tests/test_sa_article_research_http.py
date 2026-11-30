"""Research HTTP is the same local retained read as the DAL and tools."""

from contextlib import contextmanager
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from src.api.dependencies import get_dal
from src.api.routes.seeking_alpha import router
from src.sa.article_acquisition_settings import ArticleAcquisitionSettings
from src.sa.article_review_evidence import ResearchTarget
from src.tools.backends.sa_capture_backend import SACaptureBackend
from src.tools.data_access import DataAccessLayer
from src.tools.sa_tools import get_sa_article_detail, get_sa_article_research
from tests.sa_comment_time_fixtures import seed_utc_comment_events
from tests.test_sa_article_review_batches import batch_case, private_config
from tests.test_sa_article_review_readers import make_research_case, research_case


@contextmanager
def http(store, monkeypatch):
    monkeypatch.setattr("src.tools.sa_tools._is_sa_enabled", lambda: True)
    monkeypatch.setattr("src.sa.article_acquisition_settings.load_article_settings", lambda *a: ArticleAcquisitionSettings())
    dal = DataAccessLayer(backend=SACaptureBackend(sa_db=str(store.db_path), market_db=str(store.db_path.parent / "unused.db")))
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_dal] = lambda: dal
    with TestClient(app) as client:
        yield client, dal


def test_http_stock_period_and_nonstock_research_match_tools(research_case, monkeypatch):
    conn, store, target, _, fake = research_case
    before, calls = list(conn.iterdump()), list(fake.calls)
    with http(store, monkeypatch) as (client, dal):
        alias = conn.execute("SELECT symbol_key FROM sa_pick_lineages WHERE lineage_id=70").fetchone()[0]
        stock = client.get("/sa/research-targets", params={"symbol":alias.lower()})
        assert stock.status_code == 200
        assert {t["period_id"] for t in stock.json()["targets"] if t["identity_id"] == target.identity_id} >= {None,target.period_id}
        assert client.get("/sa/research-targets",params={"symbol":"MISSING"}).json() == {"targets":[]}
        for path, expected_target in (
            (f"/sa/stocks/{target.identity_id}/research", target.model_copy(update={"period_id": None})),
            (f"/sa/holding-periods/{target.period_id}/research", target),
        ):
            for section, article in (("stock_analysis", "a000"), ("recent_background", "a001"), ("incidental", "a002")):
                params = dict(section=section, q="Revenue evidence", published_from="2026-01-01", published_to="2026-12-31", limit=1)
                response = client.get(path, params=params)
                assert response.status_code == 200, response.text
                result = response.json()
                expected = get_sa_article_research(dal, expected_target.model_dump(mode="json"), **params)
                assert result == expected == dal.get_sa_article_research(expected_target.model_dump(mode="json"), **params)
                assert [r["article_id"] for r in result["rows"]] == [article]
                row = result["rows"][0]
                assert row["source"] == "llm" and row["published_at"] and row["reason"] and row["keypoints"]
                assert row["evidence_ref"]["decision_id"] and set(result["sections"]) == {"stock_analysis", "recent_background", "incidental"}
                assert len(response.content) <= 8000
                later = {**params, "offset": 1, "snapshot_id": result["snapshot_id"]}
                assert client.get(path, params=later).json() == get_sa_article_research(dal, expected_target.model_dump(mode="json"), **later)
        invalid = client.get("/sa/stocks/UNKNOWN/research")
        assert invalid.status_code == 404 and invalid.json()["detail"]["code"] == "sa_article_research_target_unavailable"
        assert client.get("/sa/holding-periods/unknown/research").status_code == 404
    assert list(conn.iterdump()) == before and fake.calls == calls


@pytest.mark.parametrize("level,key", [("market", "US"), ("portfolio", "alpha_picks"), ("sector", "energy")])
def test_http_nonstock_targets_keep_explicit_scope(batch_case, monkeypatch, level, key):
    target = ResearchTarget(level=level, target_key=key)
    conn, store, _, _, _ = make_research_case(batch_case, monkeypatch, target=target,
        kinds={"a000": "unrelated", "a001": "background", "a002": "incidental"})
    before = list(conn.iterdump())
    with http(store, monkeypatch) as (client, dal):
        for section, articles in (("stock_analysis", []), ("recent_background", ["a001"]), ("incidental", ["a002"])):
            result = client.get("/sa/research", params=dict(level=level, target_key=key, section=section)).json()
            assert result == get_sa_article_research(dal, target.model_dump(mode="json"), section=section)
            assert [r["article_id"] for r in result["rows"]] == articles
            assert all(r["scope"] == level and r["target"]["identity_id"] is None for r in result["rows"])
    assert list(conn.iterdump()) == before


def test_period_identity_lookup_does_not_depend_on_full_article_or_first_page(research_case, monkeypatch):
    conn, store, target, _, _ = research_case
    conn.execute("UPDATE sa_articles SET title=?", ("\u7814\u7a76" * 3000,))
    conn.commit()
    with http(store, monkeypatch) as (client, dal):
        result = client.get(f"/sa/holding-periods/{target.period_id}/research", params={"q": "no such text"})
        assert result.status_code == 200, result.text
        assert result.json() == get_sa_article_research(dal, target.model_dump(mode="json"), q="no such text")
        oversized = client.get(f"/sa/holding-periods/{target.period_id}/research")
        assert oversized.status_code == 200
        assert oversized.json()["status"] == "ok"
        assert len(oversized.content) > 8000
        monkeypatch.setattr("src.sa.article_review_reader._LIMIT", 8000)
        oversized = client.get(f"/sa/holding-periods/{target.period_id}/research")
        assert oversized.json()["error_code"] == "sa_article_research_page_too_large"
        assert oversized.json()["snapshot_id"] and len(oversized.content) <= 8000


@pytest.mark.parametrize("params", [{"limit": "true"}, {"offset": "1.0"}, {"offset": "-1"},
    {"limit": "0"}, {"limit": "21"}, {"section": "unrelated"}, {"q": "x" * 201}])
def test_http_research_rejects_invalid_parameters(research_case, monkeypatch, params):
    _, store, target, _, _ = research_case
    with http(store, monkeypatch) as (client, _):
        assert client.get(f"/sa/stocks/{target.identity_id}/research", params=params).status_code == 422


def test_article_http_exposes_body_comment_and_text_continuations(research_case, monkeypatch):
    conn, store, _, _, _ = research_case
    for i in range(3):
        conn.execute("INSERT INTO sa_article_comments(article_id,comment_id,comment_text) VALUES ('a000',?,?)",
                     (f"c{i}", "Retained comment " * 60))
    seed_utc_comment_events(conn)
    conn.commit()
    before = list(conn.iterdump())
    with http(store, monkeypatch) as (client, dal):
        params = dict(body_limit=30, comment_limit=1, comment_text_limit=20)
        first = client.get("/sa/articles/a000", params=params).json()
        expected = get_sa_article_detail(dal, "a000", **params)
        assert expected["status"] == "ok", expected
        assert first == expected
        assert len(first["body_markdown"]) == 30 and len(first["comments"]) == 1
        later = {**params, "body_offset": 30, "comment_offset": 1, "snapshot_id": first["snapshot_id"]}
        assert client.get("/sa/articles/a000", params=later).json() == get_sa_article_detail(dal, "a000", **later)
        text = {**params, "comment_id": "c0", "comment_text_offset": 20, "snapshot_id": first["snapshot_id"]}
        assert client.get("/sa/articles/a000", params=text).json() == get_sa_article_detail(dal, "a000", **text)
        assert len(json.dumps(first, ensure_ascii=False).encode()) <= 8000
    assert list(conn.iterdump()) == before


def test_http_protected_acceptance_preserves_llm_and_snapshot_changes(research_case, monkeypatch):
    from tests.test_sa_article_relationship_owner import human
    conn, store, target, _, _ = research_case
    path = f"/sa/holding-periods/{target.period_id}/research"
    with http(store, monkeypatch) as (client, dal):
        first = client.get(path).json()
        row = first["rows"][0]
        human((conn, store, target), "accept_proposal", stock=(row["link_id"],),
              decision_ids=(row["evidence_ref"]["decision_id"],))
        before = list(conn.iterdump())
        current = client.get(path).json()
        assert current == get_sa_article_research(dal, target.model_dump(mode="json"))
        assert current["rows"][0]["source"] == "llm" and current["rows"][0]["human_protected"]
        stale = client.get(path, params=dict(offset=1, snapshot_id=first["snapshot_id"])).json()
        assert stale["error_code"] == "sa_article_research_snapshot_changed"
        assert list(conn.iterdump()) == before


def test_http_period_background_keeps_identity_wide_scope_and_complete_pages(batch_case, monkeypatch):
    period = batch_case[3].targets[0]
    identity = period.model_copy(update={"period_id": None})
    conn, store, _, _, _ = make_research_case(batch_case, monkeypatch, target=identity,
        kinds={"a000": "background", "a001": "background", "a002": "incidental"})
    before = list(conn.iterdump())
    with http(store, monkeypatch) as (client, dal):
        path = f"/sa/holding-periods/{period.period_id}/research"
        params = dict(section="recent_background", limit=1)
        first = client.get(path, params=params).json()
        params.update(offset=1, snapshot_id=first["snapshot_id"])
        second = client.get(path, params=params).json()
        assert second == get_sa_article_research(dal, period.model_dump(mode="json"), **params)
        assert {r["article_id"] for r in first["rows"] + second["rows"]} == {"a000", "a001"}
        assert all(r["scope"] == "identity" and r["target"]["period_id"] is None for r in first["rows"] + second["rows"])
    assert list(conn.iterdump()) == before


def test_http_unknown_or_ambiguous_target_is_not_a_ticker_fallback(batch_case, monkeypatch):
    conn, store, _, scope, _ = batch_case
    value = json.loads(conn.execute("SELECT projection_json FROM sa_portfolio_period_state").fetchone()[0])
    value["uncertainties"] = [dict(lineage_ids=[70], security_key="QXAT", state="uncertain", reason_code="fixture_uncertain")]
    conn.execute("UPDATE sa_portfolio_period_state SET projection_json=?", (json.dumps(value),))
    conn.commit()
    with http(store, monkeypatch) as (client, _):
        for path in ("/sa/stocks/QXAT/research", f"/sa/holding-periods/{scope.targets[0].period_id}/research"):
            response = client.get(path)
            assert response.status_code == 404
            assert response.json()["detail"]["code"] == "sa_article_research_target_unavailable"
