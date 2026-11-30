"""Read actual recorded judgments independently of link-write eligibility."""

import asyncio
import json

from src.sa.article_review_delivery import encode_result
from src.sa.article_review_evidence import ReviewScope
from src.sa.article_review_reader import read_review
from src.sa.article_review_route import review_wire_payload
from tests.test_sa_article_review_executor import setup, batch_case, private_config, policy


def test_role_null_analysis_is_visible_through_public_reader_with_analysis_link(batch_case):
    target = batch_case[3].targets[0]
    executor, fake, bid = setup(batch_case,
        scope=ReviewScope(mode="articles", article_ids=("a000",), targets=(target,)),
        kind="primary_thesis")
    original = fake.run

    async def analysis(**kwargs):
        response = await original(**kwargs)
        raw = response.raw_value
        if kwargs["request"]["stage"] == "comparison":
            raw["relations"][0].update(role=None, subtype=None, event_id=None, role_claim_ids=[])
        return response.model_copy(update={"raw_json": json.dumps(raw)})

    fake.run = analysis
    state = asyncio.run(executor.run(bid))
    assert state["state"] == "completed", state
    before, calls = executor.store.db_path.read_bytes(), list(fake.calls)
    report = read_review(executor.store.db_path, batch_id=bid, view="decisions", assets=executor.assets)
    assert report["status"] == "ok", report
    relation = report["rows"][0]["relations"][0]
    assert relation["relationship"] == "primary_thesis" and relation["role"] is None
    assert relation["eligibility"]["outcome"] == "auto_eligible"
    assert relation["eligibility"]["action"] == "stock_link"
    assert report["rows"][0]["event_choice"] is None
    with executor.store._connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sa_article_link_provenance").fetchone()[0] == 1
        assert conn.execute("SELECT role FROM sa_pick_article_links").fetchone()[0] is None
        assert conn.execute("SELECT COUNT(*) FROM sa_article_background_relations").fetchone()[0] == 0
    assert executor.store.db_path.read_bytes() == before and fake.calls == calls


def test_completion_reader_preserves_feedback_and_exposes_changed_type(batch_case):
    from src.sa.article_review_completion_reader import read_completion
    from tests.test_sa_article_review_completion_executor import one_article_scope

    executor, fake, bid = setup(batch_case, scope=one_article_scope(), kind="background",
        selected_policy=policy(completion={"version": "1", "max_repairs": 2}))
    original = fake.run
    answers = []

    async def changed_answer(*, route, request):
        response = await original(route=route, request=request)
        raw = response.raw_value
        if request["stage"] == "comparison":
            if request["completion"]["round"]:
                raw["relations"][0]["relationship"] = "incidental"
        wire = review_wire_payload(route, request=request, test_only=True)
        delivered = encode_result(raw, {**request, "content": wire["canonical_content"]})
        if request["stage"] == "comparison" and request["completion"]["round"] == 0:
            raw["relations"].append(raw["relations"][0])
            delivered["other_relations"].append(delivered["other_relations"][0])
        visible = json.dumps(delivered)
        if request["stage"] == "comparison":
            answers.append(visible)
        return response.model_copy(update={"raw_json": json.dumps(raw), "visible_output": visible})

    fake.run = changed_answer
    state = asyncio.run(executor.run(bid))
    assert state["state"] == "completed" and len(answers) == 2, state
    step = next(step for key, step in state["steps"].items() if key.startswith("comparison:"))
    before = executor.store.db_path.read_bytes()
    first = read_completion(executor.store.db_path, batch_id=bid, unit_id=step["unit_id"],
        round=0, text_limit=4000, assets=executor.assets)
    final = read_completion(executor.store.db_path, batch_id=bid, unit_id=step["unit_id"],
        round=1, text_limit=4000, assets=executor.assets)
    assert first["status"] == final["status"] == "ok"
    assert first["feedback"] and final["feedback"] is None
    assert first["text"] == answers[0] and final["text"] == answers[1]
    assert final["decision_changes"]["changed_dimensions"] == ["content_types"]
    assert final["decision_changes"]["correctness"] == "not_assessed"
    assert final["decision_changes"]["semantic_equivalence"] == "not_assessed"
    assert executor.store.db_path.read_bytes() == before
