"""Retained failed answers remain inspectable without another model call."""

import asyncio
import importlib
import json

import pytest

from tests.test_sa_article_review_completion_executor import terminal_answers, one_article_scope
from tests.test_sa_article_review_executor import setup, batch_case, private_config, policy
from src.sa.article_review_reader import read_review
from src.sa.article_review_reader_origin import ReaderSource


def sample_source(text):
    return ReaderSource(text, {"basis":"article","articles":[{"id":"local","title":"Source","published":"2025-01-02"}]})


def reader():
    name = "src.sa.article_review_completion_reader"
    assert importlib.util.find_spec(name), "completion answer reader is missing"
    return importlib.import_module(name).read_completion


def run_case(batch_case):
    executor, fake, bid = setup(batch_case, scope=one_article_scope(), selected_policy=policy(
        completion={"version": "1", "max_repairs": 2}))
    calls = terminal_answers(fake)
    state = asyncio.run(executor.run(bid))
    assert state["state"] == "completed", state
    return executor, bid, state, calls


def test_failed_and_successful_answers_can_be_read_from_ordinary_batch_reference(batch_case):
    read = reader()
    executor, bid, state, calls = run_case(batch_case)
    report = read_review(executor.store.db_path, batch_id=bid, view="articles", assets=executor.assets)
    ref = report["rows"][0]["completion_ref"]
    assert ref["round_count"] == 2 and ref["stop"] == "validated"
    before = executor.store.db_path.read_bytes()
    first = read(executor.store.db_path, batch_id=bid, unit_id=ref["unit_id"], round=0, assets=executor.assets)
    assert first["status"] == "ok" and first["answer_status"] == "failed"
    assert first["text"] == '{"incomplete":'
    assert first["feedback"]["code"] == "json_invalid"
    assert first["usage"]["input_tokens"] == 20 and first["usage"]["cost_usd"] == 0.001
    assert "credential_reference" not in json.dumps(first)
    second = read(executor.store.db_path, batch_id=bid, unit_id=ref["unit_id"], round=1,
                  text_limit=10, assets=executor.assets)
    assert second["status"] == "ok" and second["answer_status"] == "validated"
    assert second["text_pagination"]["has_more"] is True
    continuation = read(executor.store.db_path, batch_id=bid, unit_id=ref["unit_id"], round=1,
                        text_limit=10, text_offset=10, snapshot_id=second["snapshot_id"], assets=executor.assets)
    assert len(continuation["text"]) == 10
    assert first["request_sha256"] != second["request_sha256"]
    full = read(executor.store.db_path, batch_id=bid, unit_id=ref["unit_id"], round=1, full=True, assets=executor.assets)
    assert len(full["text"]) == second["text_pagination"]["total"] and full["text"].startswith(second["text"])
    source = read(executor.store.db_path, batch_id=bid, unit_id=ref["unit_id"], round=1,
                  source_ref="p1", snapshot_id=full["snapshot_id"], assets=executor.assets)["source"]
    assert source["article_id"] == "a000" and source["kind"] == "paragraph" and source["quote"]
    comparison = next(step for key, step in state["steps"].items() if key.startswith("comparison:"))
    key = dict(batch_id=bid, unit_id=comparison["unit_id"], round=0, assets=executor.assets)
    snapshot = read(executor.store.db_path, **key)["snapshot_id"]
    claim = read(executor.store.db_path, **key, source_ref="clm-1", snapshot_id=snapshot)["source"]
    assert claim["text"] and claim["related"]
    citation = read(executor.store.db_path, **key, source_ref=claim["related"][0], snapshot_id=snapshot)["source"]
    assert citation["article_id"] == source["article_id"] and citation["quote"] in source["quote"]
    assert claim["related"][0] in read(executor.store.db_path, **key, full=True)["reference_ids"]
    body = read(executor.store.db_path, **key, source_ref=claim["related"][0], article_body=True,
                snapshot_id=snapshot)["saved_article"]
    assert body["article_id"] == citation["article_id"] and citation["quote"] in body["body_markdown"]
    for token, bound in [("cite-99999", snapshot), ("cite-1", full["snapshot_id"]), ("cite-1", None)]:
        assert read(executor.store.db_path, **key, source_ref=token, snapshot_id=bound)["status"] == "unavailable"
    assert executor.store.db_path.read_bytes() == before and len(calls) == 3


@pytest.mark.parametrize("change", ["round", "unit", "snapshot", "offset", "unpin"])
def test_completion_reader_rejects_unbound_or_unretained_answer(batch_case, change):
    read = reader()
    executor, bid, state, _ = run_case(batch_case)
    step = state["steps"]["dossier:a000"]
    options = dict(batch_id=bid, unit_id=step["unit_id"], round=0, assets=executor.assets)
    if change == "round":
        options["round"] = 3
    elif change == "unit":
        options["unit_id"] = "f" * 64
    elif change == "snapshot":
        options["snapshot_id"] = "f" * 64
    elif change == "offset":
        options["text_offset"] = 1
    else:
        entry = step["completion_rounds"][0]
        with executor.store._connection(write=True) as conn:
            conn.execute("DELETE FROM sa_article_review_refs WHERE owner_type='batch' AND owner_id=? AND digest=?",
                         (entry["batch_id"], entry["sha256"]))
    assert read(executor.store.db_path, **options)["status"] == "unavailable"


@pytest.mark.parametrize("status", ["refused", "incomplete", "failed"])
def test_noncontent_terminal_metadata_is_readable_without_an_answer(batch_case, status):
    executor, fake, bid = setup(batch_case, scope=one_article_scope(), selected_policy=policy(
        completion={"version": "1", "max_repairs": 2}))
    run = fake.run

    async def terminal(**kwargs):
        response = await run(**kwargs)
        return response.model_copy(update={"status": status, "raw_json": None,
            "visible_output": None, "refusal": status == "refused", "truncated": status == "incomplete"})

    fake.run = terminal
    state = asyncio.run(executor.run(bid))
    assert len(fake.calls) == 1 and not state["receipts"]
    step = state["steps"]["dossier:a000"]
    assert step["completion_stop"] == "non_content"
    before = executor.store.db_path.read_bytes()
    page = reader()(executor.store.db_path, batch_id=bid, unit_id=step["unit_id"], round=0, assets=executor.assets)
    assert page["status"] == "ok"
    assert page["response_status"] == status and page["body_status"] == "absent"
    assert page["text"] is None and page["text_pagination"] is None
    assert page["usage"]["input_tokens"] == 20 and page["usage"]["cost_usd"] == 0.001
    assert executor.store.db_path.read_bytes() == before


def test_filtered_selection_and_saved_work_are_scoped_before_paging(batch_case):
    from src.sa.article_review_http_reads import read_selection
    executor, bid, state, calls = run_case(batch_case)
    store = executor.store
    read = read_selection(store, "articles", history="has_result", limit=1)
    assert read["pagination"]["total"] == 1 and read["rows"][0]["article_id"] == "a000"
    pending = read_selection(store, "articles", history="no_record", limit=1)
    assert pending["pagination"]["total"] >= 2
    assert pending["rows"][0]["history_status"] == "no_record"
    next_page = read_selection(store, "articles", history="no_record", limit=1, offset=1, snapshot_id=pending["snapshot_id"])
    assert next_page["rows"][0]["article_id"] != pending["rows"][0]["article_id"]
    report = lambda **kw: read_review(store.db_path, batch_id=bid, assets=executor.assets, workspace=True, **kw)
    assert report(view="articles", stage_filter="saved")["pagination"]["total"] == 1
    assert report(view="articles", stage_filter="not_attempted")["pagination"]["total"] == 0
    assert report(view="decisions", stage_filter="saved")["rows"][0]["article_ids"] == ["a000"]
    assert len(calls) == 3


def test_translation_previews_the_saved_route_and_never_dispatches_twice(batch_case, tmp_path, monkeypatch):
    from src.api import dependencies
    from src.agents import config
    from src import card_synthesis
    from tests.test_sa_article_review_routes import HEADERS, client_for
    from tests.test_sa_article_review_route import CHANNELS, context
    executor, bid, state, upstream = run_case(batch_case)
    unit = state["steps"]["dossier:a000"]["unit_id"]
    ctx = context(tmp_path / "translation", CHANNELS[3])
    ctx["route_store"].set("card_translation", "anthropic", "claude-fable-5-2", "high")
    monkeypatch.setattr(config, "_default_route_store", lambda: ctx["route_store"])
    monkeypatch.setattr(config, "ensure_env_loaded", lambda: pytest.fail("translation read dotenv"))
    monkeypatch.setenv("ARKSCOPE_CARD_TRANSLATION_MODEL", "wrong-environment-model")
    monkeypatch.setattr(dependencies, "get_credential_store", lambda: ctx["credential_store"])
    monkeypatch.setattr(dependencies, "get_oauth_token_store", lambda: ctx["token_store"])
    calls = []
    def transport(execution, _system, message, *_args, **kwargs):
        calls.append((execution.receipt.model_dump(), json.loads(message)))
        return {"translated_text": "合成翻譯"}
    monkeypatch.setattr(card_synthesis, "_dispatch_translation", transport)
    with client_for(batch_case) as (client, service, _):
        url = f"/sa/article-review/batches/{bid}/completion/{unit}/1"
        original = client.get(url, headers=HEADERS, params={"full": True}).json()
        prose = json.loads(original["text"])["claims"][0]["text"]
        body = dict(snapshot_id=original["snapshot_id"], path=["claims",0,"text"], excerpt=prose[:8])
        path = url + "/translation"
        assert client.post(path, headers={**HEADERS, "origin": "https://elsewhere.invalid"}, json=body).status_code == 403
        assert client.post(path, headers=HEADERS, json={**body, "excerpt":"not retained here"}).status_code == 409
        preview = client.post(path, headers=HEADERS, json=body)
        assert preview.status_code == 200, preview.json()
        ticket = preview.json()["ticket"]
        assert preview.json()["route"]["model"] == "claude-fable-5-2" and not calls
        assert client.post(path, headers={"x-arkscope-token":"readonly-test-only-token"}, json={"ticket":ticket}).status_code == 403
        assert client.post(path, headers=HEADERS, json={"ticket":ticket}).json()["translated_text"] == "合成翻譯"
        assert client.post(path, headers=HEADERS, json={"ticket":ticket}).status_code == 409
        cached = client.post(path, headers=HEADERS, json=body).json()
        assert cached["cached"] and cached["translated_text"] == "合成翻譯" and "ticket" not in cached
        changed = client.post(path, headers=HEADERS, json={**body, "excerpt":prose}).json()["ticket"]
        ctx["route_store"].set("card_translation", "anthropic", "claude-sonnet-5-5", "high")
        assert client.post(path, headers=HEADERS, json={"ticket":changed}).status_code == 409
        assert len(calls) == 1 and calls[0][1] == {"text":prose[:8]}
        assert client.get(url, headers=HEADERS, params={"full":True}).json() == original
        assert len(upstream) == 3


def test_reader_versions_keep_sources_and_route_consent_separate_after_restart(batch_case, tmp_path, monkeypatch):
    from src.auth_drivers import subscription_structured_output
    from src.api import dependencies
    from src.agents import config
    from src.sa.article_review_reader_versions import ReaderVersions
    from tests.test_sa_article_review_routes import HEADERS, client_for
    from tests.test_sa_article_review_route import CHANNELS, context
    _, bid, state, upstream = run_case(batch_case)
    step = state["steps"]["dossier:a000"]
    ctx = context(tmp_path / "reader", CHANNELS[3])
    ctx["route_store"].set("card_translation", "anthropic", "claude-fable-5-2", "high")
    monkeypatch.setattr(config, "_default_route_store", lambda: ctx["route_store"])
    monkeypatch.setattr(config, "ensure_env_loaded", lambda: pytest.fail("reader tried dotenv"))
    monkeypatch.setenv("ARKSCOPE_SA_REVIEW_SUMMARY_MODEL", "not-the-chosen-model")
    monkeypatch.setattr(dependencies, "get_credential_store", lambda: ctx["credential_store"])
    monkeypatch.setattr(dependencies, "get_oauth_token_store", lambda: ctx["token_store"])
    calls = []
    def send(**request):
        assert request["task"] == "sa_review_summary" and set(request["schema"]["properties"]) == {"summary"}
        assert request["auth_mode"] == "claude_code_oauth" and request["output_name"] == "emit_summary"
        calls.append((request["model"],json.loads(request["user"])["source"]))
        return {"summary": "Derived " + str(len(calls))}
    monkeypatch.setattr(subscription_structured_output, "run_subscription_structured_output", send)
    with client_for(batch_case) as (client, service, _):
        url = f"/sa/article-review/batches/{bid}/completion/{step['unit_id']}/1"
        original = client.get(url, headers=HEADERS, params={"full":True}).json()
        doc = dict(kind="answer",batch=bid,unit=step["unit_id"],round=1,snapshot_id=original["snapshot_id"])
        def action(action, headers=HEADERS, **kwargs):
            return client.post("/sa/article-review/reader/versions",headers=headers,json={
                "action":action,"kind":"summary","document":doc,**kwargs})
        assert action("list").json() == {"versions":[]}
        assert action("preview").json()["detail"]["code"] == "review_summary_route_unavailable"
        ctx["route_store"].set("sa_review_summary","anthropic","claude-opus-5-5","high")
        plan = action("preview").json()
        assert not plan["confirmed_before"] and plan["route"]["model"] == "claude-opus-5-5" and not calls
        assert action("confirm",headers={**HEADERS,"origin":"https://unexpected.invalid"},ticket=plan["ticket"]).status_code == 403
        first = action("confirm",ticket=plan["ticket"]).json()
        assert first["origin"] == plan["origin"] == {"basis":"answer","articles":original["source_articles"]}
        assert len(first["origin"]["articles"]) == 1
        assert first["origin"]["articles"][0]["id"] == "a000" and first["origin"]["articles"][0]["published"]
        assert action("confirm",ticket=plan["ticket"]).status_code == 409
        assert len(calls)==1 and calls[0][0]=="claude-opus-5-5"
        assert json.loads(original["text"])["claims"][0]["text"] in calls[0][1]
        assert '"claims"' not in calls[0][1] and '"evidence"' not in calls[0][1]
        service.reader_versions = ReaderVersions(service.store)
        assert action("read",version=first["id"]).json()["origin"] == first["origin"]
        assert action("read",version=first["id"]).json()["text"] == first["text"]
        other = action("preview").json()
        assert not other["confirmed_before"]  # Summary previews always confirm the plan.
        ctx["route_store"].set("sa_review_summary","anthropic","claude-sonnet-5-5","medium")
        assert action("confirm",ticket=other["ticket"]).status_code == 409
        plan = action("preview").json()
        assert not plan["confirmed_before"]
        second = action("confirm",ticket=plan["ticket"]).json()
        assert [v["id"] for v in action("list").json()["versions"]] == [second["id"],first["id"]]
        assert action("delete",headers={**HEADERS,"origin":"https://unexpected.invalid"},version=first["id"]).status_code == 403
        assert action("delete",version=first["id"]).json() == {"deleted":True}
        assert action("read",version=first["id"]).status_code == 409
        assert action("read",version=second["id"]).json()["text"] == "Derived 2"
        assert client.get(url,headers=HEADERS,params={"full":True}).json() == original
        assert len(upstream) == 3 and len(calls) == 2


@pytest.mark.parametrize(("provider", "model", "auth", "target"), [
    ("openai", "gpt-6-luna", "chatgpt_oauth", 258_000),
    ("openai", "gpt-6.2-astra", "chatgpt_oauth", 258_000),
    ("openai", "gpt-6.2-sol", "api_key", 258_000),
    ("anthropic", "claude-fable-5-2", "claude_code_oauth", 400_000),
])
def test_summary_recommends_a_plan_for_the_selected_route(batch_case, monkeypatch, provider, model, auth, target):
    from types import SimpleNamespace
    from src.card_execution import ExecutionReceipt
    from src.sa import article_review_reader_versions as versions

    executor, _, _ = setup(batch_case, scope=one_article_scope())
    receipt = ExecutionReceipt(provider=provider, model=model, effort="high", auth_mode=auth)
    execution = SimpleNamespace(receipt=receipt, auth=SimpleNamespace(credential_id="local"))
    service = versions.ReaderVersions(executor.store, capture=lambda _: execution,
                                      send=lambda *_: pytest.fail("preview dispatched a request"))
    doc = versions.NewsCapture(kind="provider_news", capture_id="local", text_sha256="1"*64)
    for size in (70_950, 300_000, target, target + 1):
        monkeypatch.setattr(versions, "read_source", lambda *_, n=size: sample_source("abc" * n))
        preview = service.preview("operator", doc, "summary")
        assert (preview["estimated_tokens"], preview["target_tokens"]) == (size, target)
        if size <= target:
            assert (preview["mode"], preview["choices"]) == ("whole", {"whole": 1})
        else:
            assert (preview["mode"], preview["choices"]) == ("sections", {"whole": 1, "sections": 3})


def test_publication_change_requires_new_preview_but_does_not_redate_saved_summary(batch_case, monkeypatch):
    from types import SimpleNamespace
    from src.card_execution import ExecutionReceipt
    from src.sa import article_review_reader_versions as v
    from src.sa.article_review_reader_origin import article_stamp
    from src.tools import sa_tools
    from src.tools.saved_news import text_digest
    executor, _, _ = setup(batch_case, scope=one_article_scope())
    row = dict(title="Wire note", summary="Short retained preview.", body_markdown=None,
        published_precision="date", published_date="2025-01-02", published_at=None, fetched_at="2030-01-01")
    monkeypatch.setattr(sa_tools, "read_market_news_path", lambda *_: row.copy())
    doc = v.NewsCapture(kind="market_news", capture_id="nw1", text_sha256=text_digest(row))
    receipt = ExecutionReceipt(provider="openai",model="gpt-6-luna",effort="high",auth_mode="chatgpt_oauth")
    execution = SimpleNamespace(receipt=receipt, auth=SimpleNamespace(credential_id="fixture"))
    sent = []
    def send(_, source, __, *, model_timeout_s):
        sent.append(source)
        return "Fixture digest"
    service = v.ReaderVersions(executor.store, capture=lambda _:execution, send=send)
    plan = service.preview("me",doc,"summary")
    origin = {"basis":"summary_only","articles":[{"id":"nw1","title":"Wire note","published":"2025-01-02"}]}
    assert plan["origin"] == origin and not sent
    record = service.confirm("me",doc,"summary", plan["ticket"])
    another = service.preview("me",doc,"summary")
    row.update(published_precision="unknown", published_date=None, published_at="2030-01-01T00:00:00Z")
    assert v.read_source(executor.store, doc).origin["articles"][0]["published"] is None
    with pytest.raises(ValueError,match="review_reader_source_changed"):
        service.confirm("me",doc,"summary",another["ticket"])
    assert service.read(service.scope("me",doc),"summary",record["id"])["origin"] == origin
    assert sent == [row["summary"]]
    assert article_stamp("x","Title","not a date")["published"] is None


def test_summary_uses_the_smaller_channel_window_without_reducing_the_other_route(monkeypatch):
    from dataclasses import replace
    from src.sa import article_review_reader_plan as plan

    model = "gpt-6-luna"
    cap = replace(plan.capability_for(model), subscription_context_limit=128_000, max_output=8_192)
    monkeypatch.setattr(plan, "capability_for", lambda _: cap)
    assert plan.translation_capacity({"model":model, "auth_mode":"chatgpt_oauth"})[1] == 8192
    text = "abc" * 128_000
    def options(mode):
        info, sections = plan.summary_options(text, {"provider": "openai", "model": model, "auth_mode": mode})
        assert "".join(sections) == text
        return info["target_tokens"], len(sections)
    assert options("chatgpt_oauth") == (128_000 - plan.SUMMARY_RESERVE, 2)
    assert options("api_key") == (258_000, 1)


def test_summary_preview_choice_refusal_and_real_synthesis(batch_case, monkeypatch):
    from types import SimpleNamespace
    from src.sa import article_review_reader_versions as versions
    from src.card_execution import ExecutionReceipt
    from src.auth_drivers.subscription_structured_output import SubscriptionStructuredOutputError
    executor, _, _ = setup(batch_case, scope=one_article_scope())
    route=ExecutionReceipt(provider="openai",model="gpt-6-luna",effort="low",auth_mode="chatgpt_oauth")
    execution=SimpleNamespace(receipt=route,auth=SimpleNamespace(credential_id="local-fixture"))
    text=("A sufficiently long paragraph about demand. "*21_000).strip()
    monkeypatch.setattr(versions, "read_source", lambda *_: sample_source(text))
    calls=[]
    def send(kind, source, _, *, model_timeout_s):
        calls.append((kind,source))
        if source == text:
            raise SubscriptionStructuredOutputError("context_length_exceeded","fixture")
        if kind == "synthesis":
            assert source==[f"section {i}" for i in range(2,len(calls))]
            return "A single newly synthesized summary"
        return f"section {len(calls)}"
    service=versions.ReaderVersions(executor.store,capture=lambda _:execution,send=send)
    doc=versions.NewsCapture(kind="provider_news",capture_id="local",text_sha256="1"*64)
    preview=lambda **kw:service.preview("operator",doc,"summary",**kw)
    confirm=lambda p, **kw:service.confirm("operator",doc,"summary",p["ticket"],**kw)
    p=preview()
    assert p["mode"]=="sections" and p["choices"]["whole"]==1
    assert p["choices"]["sections"]==p["section_count"]+1 > 2 and not calls
    rejected=confirm(p,mode="whole")
    assert len(calls)==1 and rejected["status"]=="context_rejected"
    with pytest.raises(ValueError,match="preview_required"):
        confirm(p)
    p=preview(previous=rejected["id"])
    assert not p["confirmed_before"] and not p["choices"].get("whole") and len(calls)==1
    complete=confirm(p)
    assert complete["status"]=="completed" and complete["text"]=="A single newly synthesized summary"
    assert complete["section_summaries"]==calls[-1][1]
    assert "".join(source for kind,source in calls[1:] if kind=="summary")==text
    assert len(calls)==1+p["choices"]["sections"]


def test_translation_restart_reuses_checkpoints_and_never_sends_identifiers(batch_case, monkeypatch):
    from types import SimpleNamespace
    from src.sa import article_review_reader_versions as versions
    from src.card_execution import ExecutionReceipt
    executor, _, _ = setup(batch_case, scope=one_article_scope())
    route=ExecutionReceipt(provider="anthropic",model="claude-sonnet-5-5",effort="high",auth_mode="claude_code_oauth")
    monkeypatch.setattr(versions, "translation_capacity", lambda _: (2050, 8192))
    execution=SimpleNamespace(receipt=route,auth=SimpleNamespace(credential_id="local-fixture"))
    answer={"article_id":"585551","counterclaims":[{"claim_ref":"clm-2","reason":"Revenue grew. cite-7 See 585551."}],
            "evidence":["p9"],"keypoints":[("Profit increased. "*355).strip() for _ in range(3)]}
    monkeypatch.setattr(versions,"read_source",lambda *_: sample_source(json.dumps(answer)))
    calls=[]
    def send(kind, parts, _, *, output_token_limit, model_timeout_s):
        assert kind=="translation"
        calls.append(parts)
        if len(calls)==2:
            raise ConnectionError("fixture")
        return ["譯文" for _ in parts]
    make=lambda:versions.ReaderVersions(executor.store,capture=lambda _:execution,send=send)
    service=make()
    doc=versions.Answer(kind="answer",batch="b",unit="u",round=1,snapshot_id="a"*64)
    preview=service.preview("operator",doc,"translation")
    first=service.confirm("operator",doc,"translation",preview["ticket"])
    assert first["status"]=="outcome_unknown" and first["completed_parts"]==1 and len(calls)==2
    service=make()
    scope=service.scope("operator",doc)
    assert service.read(scope,"translation",first["id"])["retained_parts"]==first["retained_parts"]
    again=service.preview("operator",doc,"translation",previous=first["id"])
    assert again["retry_uncertain"] and not again["confirmed_before"] and again["parts"]==preview["parts"]-1
    with pytest.raises(ValueError,match="confirmation_required"):
        service.confirm("operator",doc,"translation",again["ticket"])
    assert len(calls)==2
    result=service.confirm("operator",doc,"translation",again["ticket"],retry_uncertain=True)
    assert result["id"]==first["id"] and result["status"]=="completed"
    assert len(calls)==preview["parts"]+1 and calls[1]==calls[2]
    outbound=json.dumps(calls)
    assert not any(x in outbound for x in ("claim_ref","article_id","reason","585551","cite-7","clm-2","p9"))
    field=next(f for f in result["fields"] if f["path"]==["counterclaims",0,"reason"])
    assert "cite-7" in field["text"] and "585551" in field["text"]
    assert service.list_versions(scope,"translation")[0]["status"]=="completed"
    assert service.read(scope,"translation",result["id"],remove=True)=={"deleted":True}
    assert service.list_versions(scope,"translation")==[]


def test_long_final_synthesis_needs_only_one_new_confirmation_not_another_reading(batch_case, monkeypatch):
    from types import SimpleNamespace
    from src.card_execution import ExecutionReceipt
    from src.sa import article_review_reader_plan as planning, article_review_reader_versions as versions
    executor, _, _ = setup(batch_case, scope=one_article_scope())
    route=ExecutionReceipt(provider="anthropic",model="fixture",effort="low",auth_mode="claude_code_oauth")
    execution=SimpleNamespace(receipt=route,auth=SimpleNamespace(credential_id="local"))
    monkeypatch.setattr(versions,"read_source",lambda *_: sample_source("Some report text. "*40))
    monkeypatch.setitem(planning.SUMMARY_TARGETS, "anthropic", 100)
    calls=[]
    def send(kind, source, _, *, model_timeout_s):
        calls.append(kind)
        return "Long section result. "*10 if kind=="summary" else "Combined conclusion"
    make=lambda:versions.ReaderVersions(executor.store,capture=lambda _:execution,send=send)
    doc=versions.NewsCapture(kind="market_news",capture_id="news",text_sha256="a"*64)
    service=make()
    p=service.preview("operator",doc,"summary")
    partial=service.confirm("operator",doc,"summary",p["ticket"])
    assert partial["status"]=="synthesis_review" and partial["completed_parts"]==p["section_count"]
    assert partial["origin"] == p["origin"] == sample_source("").origin
    assert len(partial["retained_parts"])==len(calls) and "synthesis" not in calls
    service=make()
    remaining=service.preview("operator",doc,"summary",previous=partial["id"])
    assert remaining["choices"]=={"sections":1} and not remaining["retry_uncertain"]
    assert remaining["estimated_tokens"]>remaining["target_tokens"] and "synthesis" not in calls
    result=service.confirm("operator",doc,"summary",remaining["ticket"])
    assert result["text"]=="Combined conclusion" and result["section_summaries"]==partial["retained_parts"]
    assert result["origin"] == partial["origin"]
    assert calls==["summary"]*p["section_count"]+["synthesis"]


@pytest.mark.parametrize("provider,model,mode", [
    ("openai","gpt-6.2-sol","chatgpt_oauth"), ("anthropic","claude-opus-5-5","claude_code_oauth"),
])
def test_whole_translation_expands_output_only_after_confirming_the_preview(batch_case, monkeypatch, provider, model, mode):
    from types import SimpleNamespace
    from src.card_execution import ExecutionReceipt
    from src.sa import article_review_reader_versions as v
    executor, _, _ = setup(batch_case, scope=one_article_scope())
    route = ExecutionReceipt(provider=provider, model=model, effort="high", auth_mode=mode)
    execution = SimpleNamespace(receipt=route, auth=SimpleNamespace(credential_id="local:fixture"))
    calls = []
    def send(kind, parts, _, *, output_token_limit, model_timeout_s):
        calls.append((parts, output_token_limit))
        return parts
    svc = v.ReaderVersions(executor.store, capture=lambda _: execution, send=send)
    doc = v.NewsCapture(kind="market_news",capture_id="fixture",text_sha256="a"*64)
    text = "short"
    monkeypatch.setattr(v, "read_source", lambda *_: sample_source(text))
    first = svc.preview("actor",doc,"translation")
    svc.confirm("actor",doc,"translation",first["ticket"])
    assert svc.preview("actor",doc,"translation")["confirmed_before"]
    text = "abc"*10_000
    quote = svc.preview("actor",doc,"translation")
    assert not quote["confirmed_before"] and quote["parts"] == 1 and len(calls) == 1
    assert 16_384 < quote["estimated_output_tokens"] <= quote["output_tokens"] <= 128_000
    assert quote["output_limit_enforced"] == (mode != "chatgpt_oauth")
    result = svc.confirm("actor",doc,"translation",quote["ticket"])
    assert result["text"] == text and calls[-1] == ([text],quote["output_tokens"])
    text = "財" * 30_000
    cjk = svc.preview("actor",doc,"translation")
    assert cjk["parts"] == 1 and quote["output_tokens"] < cjk["output_tokens"] <= 128_000
    assert not cjk["confirmed_before"]
    text *= 8
    long = svc.preview("actor",doc,"translation")
    assert long["parts"] > 1 and long["output_tokens"] <= 128_000
    assert not long["confirmed_before"] and len(calls) == 2


def test_reader_estimate_accounts_for_script_and_translation_splits_preserve_source():
    from src.sa.article_review_reader_plan import TranslationPlan, reading_fields, token_estimate

    en = "abc" * 10_000
    assert token_estimate(en) == 10_000
    assert token_estimate("文章" * 5000) == 15_000
    assert token_estimate(en + "文章") == 10_003
    assert token_estimate("1/2;") > token_estimate("abcd")
    plan = TranslationPlan(reading_fields(en), 12_000)
    assert plan.parts == [[en]]
    plan.split_part(0)
    assert [len(group[0]) for group in plan.parts] == [15_000,15_000]
    assert plan.render(plan.parts)[0]["text"] == en
    raw = json.dumps({"reason":"Revenue rose cite-7 during the year; see https://example.invalid/ for context."})
    plan = TranslationPlan(reading_fields(raw, answer=True), 12_000)
    plan.split_part(0)
    assert plan.render(plan.parts)[0]["text"] == json.loads(raw)["reason"]
    assert all("cite-7" not in s and "https://" not in s for part in plan.parts for s in part)


def test_operator_can_choose_one_call_with_truncation_risk_then_separately_approve_a_smaller_plan(batch_case, monkeypatch):
    from dataclasses import replace
    from types import SimpleNamespace
    from src.card_execution import ExecutionReceipt
    from src.auth_drivers.subscription_structured_output import SubscriptionStructuredOutputError
    from src.sa import article_review_reader_plan as planning, article_review_reader_versions as v

    executor, _, _ = setup(batch_case, scope=one_article_scope())
    route = ExecutionReceipt(provider="openai", model="gpt-6-luna", effort="high", auth_mode="chatgpt_oauth")
    cap = replace(planning.capability_for(route.model), context_limit=30_000, subscription_context_limit=25_000, max_output=8_192)
    monkeypatch.setattr(planning, "capability_for", lambda _: cap)
    execution = SimpleNamespace(receipt=route, auth=SimpleNamespace(credential_id="local:fixture"))
    raw = "abc" * 7_000
    monkeypatch.setattr(v, "read_source", lambda *_: sample_source(raw))
    calls = []
    def send(kind, parts, _, *, output_token_limit, model_timeout_s):
        calls.append((parts, output_token_limit))
        if len(calls) == 1:
            raise SubscriptionStructuredOutputError("output_limit_reached", "fixture")
        return parts
    def service():
        return v.ReaderVersions(executor.store, capture=lambda _: execution, send=send)
    svc = service()
    doc = v.NewsCapture(kind="market_news", capture_id="fixture", text_sha256="a"*64)
    p = svc.preview("actor", doc, "translation")
    assert p["choices"] == {"whole": 1, "translation": 2}
    assert p["whole_estimated_output_tokens"] > p["whole_output_tokens"] == 8_192
    assert not p["confirmed_before"] and not calls
    rejected = svc.confirm("actor", doc, "translation", p["ticket"], mode="whole")
    assert rejected["status"] == "context_rejected" and rejected["length_reason"] == "output"
    assert calls == [([raw], 8_192)]
    svc = service()
    retry = svc.preview("actor", doc, "translation", previous=rejected["id"])
    assert retry["choices"] == {"translation": 2} and len(calls) == 1
    final = svc.confirm("actor", doc, "translation", retry["ticket"])
    assert final["text"] == raw and len(calls) == 3
    raw *= 4  # Now even the input does not fit the subscription window.
    oversized = svc.preview("actor", doc, "translation")
    assert "whole" not in oversized["choices"]
    with pytest.raises(ValueError, match="confirmation_required"):
        svc.confirm("actor", doc, "translation", oversized["ticket"], mode="whole")
    assert len(calls) == 3


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize("kind,source,limit", [
    ("translation", ["first"], 21_032), ("translation", ["first","second"], 32_768),
    ("summary", "source", 4_096),
])
def test_reader_sends_the_approved_output_limit_to_the_direct_sdk(monkeypatch, provider, kind, source, limit):
    import httpx
    import httpx2
    import anthropic
    import openai
    from src.auth_drivers import live_resolver
    from src.auth_drivers.runtime_binding import RuntimeAuthBinding
    from src.card_execution import CardExecution
    from src.sa.article_review_reader_versions import generate, length_refusal
    seen=[]
    http = httpx if provider=="openai" else httpx2
    def wire(request):
        seen.append(json.loads(request.content))
        return http.Response(400,json={"error":{"type":"invalid_request_error","code":"context_length_exceeded",
                                               "message":"prompt is too long: 2 tokens > 1 maximum"}})
    model = "gpt-6-luna" if provider=="openai" else "claude-fable-5-2"
    execution=CardExecution("card_translation" if kind=="translation" else "sa_review_summary",provider,model,"low",
                            RuntimeAuthBinding(provider,"db_api_key","api_key","local:fixture","synthetic"))
    sdk = openai.OpenAI if provider=="openai" else anthropic.Anthropic
    with sdk(api_key="synthetic",base_url="https://fixture.invalid/",max_retries=0,
             http_client=http.Client(transport=http.MockTransport(wire),trust_env=False)) as client:
        monkeypatch.setattr(live_resolver,f"live_{provider}_client",lambda:client)
        with pytest.raises((openai.BadRequestError,anthropic.BadRequestError)) as error:
            generate(kind,source,execution, **({"output_token_limit":limit} if kind=="translation" else {}))
    assert length_refusal(error.value)
    assert len(seen)==1 and seen[0]["model"]==model
    assert seen[0]["max_output_tokens" if provider=="openai" else "max_tokens"]==limit


@pytest.mark.parametrize("provider,model", [("openai","gpt-6-luna"), ("anthropic","claude-fable-5-2")])
def test_cutoff_is_not_a_complete_translation_even_with_well_formed_output(monkeypatch, provider, model):
    import httpx
    import httpx2
    import anthropic
    import openai
    from src.auth_drivers import live_resolver
    from src.auth_drivers.runtime_binding import RuntimeAuthBinding
    from src.card_execution import CardExecution
    from src.sa.article_review_reader_versions import generate, length_refusal

    calls = []
    payload = {"translated_text":"partial"}
    http = httpx if provider == "openai" else httpx2
    def wire(request):
        calls.append(request)
        if provider == "openai":
            return http.Response(200,json={"id":"r","object":"response","model":model,"status":"incomplete",
                "incomplete_details":{"reason":"max_output_tokens"},"error":None,"output":[{"type":"function_call",
                "name":"emit_translation","status":"completed","call_id":"c","arguments":json.dumps(payload)}]})
        return http.Response(200,json={"id":"r","type":"message","model":model,"role":"assistant","stop_reason":"max_tokens",
            "usage":{"input_tokens":10,"output_tokens":20},"content":[{"type":"tool_use","name":"emit_translation","id":"c","input":payload}]})
    execution = CardExecution("card_translation",provider,model,"high",RuntimeAuthBinding(provider,"db_api_key","api_key","local:1","fixture"))
    sdk = openai.OpenAI if provider == "openai" else anthropic.Anthropic
    with sdk(api_key="fixture",base_url="https://fixture.invalid/",max_retries=0,
             http_client=http.Client(transport=http.MockTransport(wire),trust_env=False)) as client:
        monkeypatch.setattr(live_resolver, f"live_{provider}_client", lambda:client)
        with pytest.raises(ValueError) as failure:
            generate("translation",["text"],execution,output_token_limit=21032)
    assert length_refusal(failure.value) == "output" and len(calls) == 1


@pytest.mark.parametrize("kind", ["translation", "summary"])
def test_rejected_reader_segment_needs_new_quote_and_keeps_paid_prefix(batch_case, monkeypatch, kind):
    from types import SimpleNamespace
    from src.card_execution import ExecutionReceipt
    from src.auth_drivers.subscription_structured_output import SubscriptionStructuredOutputError
    from src.sa import article_review_reader_plan as planning, article_review_reader_versions as v

    executor, _, _ = setup(batch_case, scope=one_article_scope())
    route = ExecutionReceipt(provider="openai",model="gpt-6-luna",effort="low",auth_mode="chatgpt_oauth")
    execution = SimpleNamespace(receipt=route,auth=SimpleNamespace(credential_id="synthetic"))
    text = "A"*6000 + "B"*6000 + "C"*6000
    monkeypatch.setattr(v, "translation_capacity", lambda _: (2004, 5120))
    monkeypatch.setattr(v,"read_source",lambda *_: sample_source(text))
    monkeypatch.setitem(planning.SUMMARY_TARGETS,"openai",2000)
    calls = []
    def send(operation, source, _, **options):
        calls.append((operation,source))
        if len(calls)==2:
            raise SubscriptionStructuredOutputError("context_length_exceeded","fixture")
        return source if kind=="translation" else "retained"
    make = lambda:v.ReaderVersions(executor.store,capture=lambda _:execution,send=send)
    doc = v.NewsCapture(kind="provider_news",capture_id="fixture",text_sha256="d"*64)
    svc = make()
    plan = svc.preview("user",doc,kind)
    first = svc.confirm("user",doc,kind,plan["ticket"])
    assert first["status"]=="context_rejected" and first["can_split"] and first["completed_parts"]==1
    svc = make()
    quote = svc.preview("user",doc,kind,previous=first["id"])
    stale = svc.preview("user",doc,kind,previous=first["id"])
    assert not quote["confirmed_before"] and not quote["retry_uncertain"]
    assert (quote["split_part"],quote["additional_calls"],quote["parts"])==(2,1,plan["parts"])
    assert len(calls)==2 and svc.read(svc.scope("user",doc),kind,first["id"])["parts"]==plan["parts"]
    final = svc.confirm("user",doc,kind,quote["ticket"])
    assert final["status"]=="completed" and final["parts"]==plan["parts"]+1
    assert len(calls)==2+quote["parts"]
    with pytest.raises(ValueError,match="plan_changed"):
        svc.confirm("user",doc,kind,stale["ticket"])
    assert len(calls)==2+quote["parts"]
    content = [s for k,s in calls if k==kind]
    if kind=="translation":
        content = [s[0] for s in content]
        assert final["text"]==text
    else:
        assert calls[-1]==("synthesis",["retained"]*4) and len(final["section_summaries"])==4
    assert content==["A"*6000,"B"*6000,"B"*3000,"B"*3000,"C"*6000]


@pytest.mark.parametrize("journal,unit", [(2, 2400), (3, 6000)])
def test_smaller_quote_can_reopen_a_partly_paid_older_translation_without_replaying_it(batch_case, monkeypatch, journal, unit):
    from types import SimpleNamespace
    from src.card_execution import ExecutionReceipt
    from src.sa import article_review_reader_versions as v
    executor, _, _ = setup(batch_case, scope=one_article_scope())
    route=ExecutionReceipt(provider="openai",model="gpt-6-luna",effort="low",auth_mode="chatgpt_oauth")
    execution=SimpleNamespace(receipt=route,auth=SimpleNamespace(credential_id="fixture"))
    doc=v.NewsCapture(kind="provider_news",capture_id="local",text_sha256="a"*64)
    raw="A"*unit + "B"*unit + "C"*(unit//2)
    monkeypatch.setattr(v,"read_source",lambda *_: sample_source(raw))
    sent=[]
    def send(_,source,__, **options):
        sent.append(source[0])
        if len(sent)==2:
            raise ConnectionError("synthetic lost response")
        return source
    make=lambda:v.ReaderVersions(executor.store,capture=lambda _:execution,send=send)
    svc=make()
    j=svc.journal(svc.scope("actor",doc),"translation")
    vid="0"*32
    j.put(vid,"json",dict(id=vid,created_at="fixture",route=route.model_dump(mode="json"),parts=3,mode="translation",
        journal=journal,binding=svc._identity("translation")[2],source=v._digest(raw),recovered=False))
    j.put(vid,"intent-0-1",True)
    j.put(vid,"part-0",["saved prefix"])
    j.put(vid,"intent-1-1",True)
    j.put(vid,"length-1-1",True)
    plan=svc.preview("actor",doc,"translation",previous=vid)
    assert (plan["parts"],plan["split_part"],len(sent))==(3,2,0)
    stopped=svc.confirm("actor",doc,"translation",plan["ticket"])
    assert stopped["status"]=="outcome_unknown" and stopped["completed_parts"]==2
    svc=make()
    retry=svc.preview("actor",doc,"translation",previous=vid)
    assert retry["retry_uncertain"] and retry["additional_calls"]==0 and retry["parts"]==2
    with pytest.raises(ValueError,match="confirmation_required"):
        svc.confirm("actor",doc,"translation",retry["ticket"])
    assert sent==["B"*(unit//2)]*2
    done=svc.confirm("actor",doc,"translation",retry["ticket"],retry_uncertain=True)
    assert done["text"]=="saved prefix" + "B"*unit + "C"*(unit//2)
    assert sent==["B"*(unit//2)]*3 + ["C"*(unit//2)]


@pytest.mark.parametrize("where", ["preflight_login","preflight_admission","remote_auth","connection_lost"])
def test_reader_reports_only_proven_predispatch_failures_as_unsent(batch_case, monkeypatch, where):
    from types import SimpleNamespace
    from src.card_execution import CardExecutionAdmissionError, ExecutionReceipt
    from src.auth_drivers.subscription_structured_output import SubscriptionStructuredOutputError
    from src.sa import article_review_reader_versions as v
    executor, _, _ = setup(batch_case, scope=one_article_scope())
    route = ExecutionReceipt(provider="openai",model="gpt-6-luna",effort="high",auth_mode="chatgpt_oauth")
    execution = SimpleNamespace(receipt=route,auth=SimpleNamespace(credential_id="synthetic"))
    calls=[]
    def fail(*_, **options):
        calls.append(True)
        if where=="preflight_admission":
            raise CardExecutionAdmissionError({"code":"private fixture text"})
        if where=="connection_lost":
            raise ConnectionError("private fixture text")
        raise SubscriptionStructuredOutputError("reauth_required","private fixture text",
            not_sent_reason="credentials" if where=="preflight_login" else None)
    monkeypatch.setattr(v,"read_source",lambda *_: sample_source("source"))
    doc=v.NewsCapture(kind="market_news",capture_id="fixture",text_sha256="a"*64)
    service=v.ReaderVersions(executor.store,capture=lambda _:execution,send=fail)
    plan=service.preview("u",doc,"translation")
    result=service.confirm("u",doc,"translation",plan["ticket"])
    again=service.preview("u",doc,"translation",previous=result["id"])
    if where.startswith("preflight"):
        assert result["status"]=="not_sent" and not again["retry_uncertain"]
        assert result["not_sent_reason"]==("credentials" if where=="preflight_login" else "admission")
    else:
        assert result["status"]=="outcome_unknown" and again["retry_uncertain"] and "not_sent_reason" not in result
    assert "private fixture text" not in json.dumps(result) and len(calls)==1


def test_retained_answer_has_json_escape_headroom_without_expanding_answer_limit(batch_case):
    from src.sa.article_review_failures import ReviewFailure

    executor, fake, bid = setup(batch_case, scope=one_article_scope(), selected_policy=policy(
        completion={"version": "1", "max_repairs": 0}))
    run = fake.run
    text = "\x00" * (3 * 1024 * 1024)

    async def escaped_answer(**kwargs):
        response = await run(**kwargs)
        return response.model_copy(update={"status": "invalid", "raw_json": None,
            "visible_output": text, "failure": ReviewFailure(kind="response_validation", detail="json_invalid")})

    fake.run = escaped_answer
    state = asyncio.run(executor.run(bid))
    assert len(fake.calls) == state["usage"]["calls"] == 1 and not state["receipts"]
    step = state["steps"]["dossier:a000"]
    _, response, _ = executor._retained_completion(bid, step["completion_rounds"][0])
    assert response.visible_output == text
    page = reader()(executor.store.db_path, batch_id=bid, unit_id=step["unit_id"], round=0,
                    text_limit=3, assets=executor.assets)
    assert page["status"] == "ok" and page["body_status"] == "retained"
    assert page["text"] == "\x00\x00\x00"
    assert page["text_pagination"]["total"] == len(text)
    assert reader()(executor.store.db_path, batch_id=bid, unit_id=step["unit_id"], round=0,
                    full=True, assets=executor.assets)["text"] == text
