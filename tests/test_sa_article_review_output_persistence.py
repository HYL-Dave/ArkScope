"""Large valid answers survive journaling, application and bounded read pages."""

import asyncio
from copy import deepcopy
import json

from src.sa import article_review_reader as reader
from src.sa.article_body_capture import encode_capture
from src.sa.article_review_dossiers import validate_dossier
from src.sa.article_review_evidence import ResearchTarget, ReviewScope
from tests.test_sa_article_review_executor import batch_case, setup
from tests.test_sa_article_review_decisions import relation


def compact(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def test_long_model_text_survives_app_execution_storage_and_read_api(batch_case, monkeypatch):
    conn, store = batch_case[:2]
    target = ResearchTarget(level="market", target_key="US")
    scope = ReviewScope(mode="articles", article_ids=("a000",), targets=(target,))
    executor, fake, bid = setup(batch_case, scope=scope, kind="background")
    monkeypatch.setenv("ARKSCOPE_ARTICLE_REVIEW_DIR", str(store.assets.root.parent))
    long_text = "\u5206\u6790" * 3000 + " END-OF-ANSWER"
    original = fake.run

    async def long_reply(*, route, request):
        response = await original(route=route, request=request)
        raw = response.raw_value
        if request["stage"] == "dossier":
            raw["claims"][0]["text"] = long_text
            article = fake.packet.articles[0]
            fake.dossiers[article.article_id] = validate_dossier(raw, article=article,
                images=fake.images[article.article_id], generation=request["generation"])
        else:
            raw["relations"][0]["reason"] = long_text
            raw["relations"][0]["keypoints"] = [long_text]
        return response.model_copy(update={"raw_json": compact(raw)})

    monkeypatch.setattr(fake, "run", long_reply)
    report = asyncio.run(executor.run(bid))
    assert report["state"] == "completed", report
    assert fake.calls == ["dossier", "comparison"]
    retained = conn.execute("SELECT output_json FROM sa_article_review_decisions").fetchone()[0]
    relation = json.loads(retained)["validated_decision"]["relations"][0]["relation"]
    assert relation["reason"] == long_text and relation["keypoints"] == [long_text]
    before = list(conn.iterdump())
    page = reader.read_review(store.db_path, batch_id=bid, view="decisions", limit=1)
    assert page["status"] == "ok", page
    shown = page["rows"][0]["relations"][0]
    assert shown["reason"] == long_text and shown["keypoints"] == [long_text]
    research = reader.read_article_research(store.db_path, target=target, section="recent_background", limit=1)
    assert research["status"] == "ok", research
    assert research["rows"][0]["reason"] == long_text
    from tests.test_sa_article_review_routes import client_for, HEADERS
    with client_for(batch_case) as (client, _, idle):
        response = client.get(f"/sa/article-review/batches/{bid}", headers=HEADERS,
            params={"view": "decisions", "limit": 1})
        assert response.status_code == 200, response.text
        assert response.json()["rows"][0]["relations"][0]["reason"] == long_text
        assert not idle.calls
    assert list(conn.iterdump()) == before
    assert asyncio.run(executor.run(bid)) == report
    assert fake.calls == ["dossier", "comparison"]


def test_mib_answer_is_persisted_applied_and_read_without_redispatch(batch_case, monkeypatch):
    conn, store = batch_case[:2]
    body = "A" * 9000
    capture = dict(schema_version=1, extractor_version=2,
        links=dict(observed=0, retained=0), images=dict(observed=0, retained=0), unsupported_embeds=0)
    conn.execute("UPDATE sa_articles SET body_markdown=?,body_capture_json=?",
                 (body, encode_capture(body, capture)))
    conn.commit()
    targets = tuple(ResearchTarget(level="market", target_key=f"market-{i}") for i in range(100))
    scope = ReviewScope(mode="articles", article_ids=("a000",), targets=targets)
    executor, fake, bid = setup(batch_case, scope=scope, kind="background")
    monkeypatch.setenv("ARKSCOPE_ARTICLE_REVIEW_DIR", str(store.assets.root.parent))
    original = fake.run
    sizes = {}

    async def large_reply(*, route, request):
        response = await original(route=route, request=request)
        raw = response.raw_value
        if request["stage"] == "dossier":
            raw["claims"] = [dict(deepcopy(raw["claims"][0]), id=f"c{i}") for i in range(1, 65)]
            article = fake.packet.articles[0]
            fake.dossiers[article.article_id] = validate_dossier(raw, article=article,
                images=fake.images[article.article_id], generation=request["generation"])
        else:
            raw["abstentions"] = []
            raw["relations"] = [relation(fake.dossiers["a000"], target, kind="background")
                                for target in targets]
            remaining = 1048576 - len(compact(raw).encode())
            assert 0 < remaining < 100 * 900
            for row in raw["relations"]:
                count = min(1000 - len(row["reason"]), remaining)
                row["reason"] += "x" * count
                remaining -= count
            assert remaining == 0
        sizes[request["stage"]] = len(compact(raw).encode())
        return response.model_copy(update={"raw_json": compact(raw)})

    monkeypatch.setattr(fake, "run", large_reply)
    report = asyncio.run(executor.run(bid))
    assert report["state"] == "completed" and report["receipts"], report
    assert not report["errors"]
    assert 65536 < sizes["dossier"] < 1048576 and sizes["comparison"] == 1048576
    assert fake.calls == ["dossier", "comparison"]
    did, retained = conn.execute("SELECT decision_id,output_json FROM sa_article_review_decisions").fetchone()
    assert len(retained.encode()) > 1048576
    assert len(json.loads(retained)["validated_decision"]["relations"]) == 100
    before = list(conn.iterdump())
    page = reader.read_review_evidence(store.db_path, decision_id=did, limit=1, text_limit=30)
    assert page["status"] == "ok", page
    assert len(json.dumps(page, ensure_ascii=False).encode()) <= 7744
    assert page["rows"][0]["text"] == "A" * 30
    later = reader.read_review_evidence(store.db_path, decision_id=did, limit=1,
        text_offset=30, text_limit=30, snapshot_id=page["snapshot_id"])
    assert later["status"] == "ok" and later["rows"][0]["text"] == "A" * 30
    assert list(conn.iterdump()) == before
    assert asyncio.run(executor.run(bid)) == report
    assert fake.calls == ["dossier", "comparison"]
