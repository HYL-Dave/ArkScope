"""Private, synthetic article editions; the SDK event stream never uses the network."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
import asyncio
import json
import os
from pathlib import Path
from threading import Event
from types import SimpleNamespace

from claude_agent_sdk import AssistantMessage, ProcessError, ResultError, ResultMessage, SystemMessage, ToolUseBlock
import pytest

from src.auth_drivers import subscription_structured_output as subscription
from src.auth_drivers.runtime_binding import RuntimeAuthBinding
from src.card_execution import CardExecution
from src.sa import article_review_reader_versions as reader
from src.sa.article_review_reader import read_batch_article
from tests.test_sa_article_review_executor import batch_case, setup
from tests.test_sa_article_review_completion_executor import one_article_scope
from tests.test_sa_article_review_output_transport_limits import cli_peer


def test_article_translation_transports_prose_not_media_or_destinations(article, cli_peer, monkeypatch):
    from tests.test_sa_article_review_completion_reader import sample_source
    store, doc, execution = article
    fixture = Path(__file__).resolve().parents[1] / "apps/arkscope-web/src/test/fixtures/saArticleTranslationLayout.json"
    case = json.loads(fixture.read_text())
    monkeypatch.setattr(reader, "read_source", lambda *_: sample_source(case["body"]))
    calls = []
    def transport(*, prompt, options):
        passages = json.loads(prompt)
        calls.append(passages)
        return cli_peer.factory({"translations":case["translations"]})(prompt=prompt, options=options)
    monkeypatch.setattr(subscription, "_claude_transport", transport)
    service = reader.ReaderVersions(store, capture=lambda _: execution)
    quote = service.preview("u", doc, "translation")
    assert calls == [] and quote["parts"] == 1
    result = service.confirm("u", doc, "translation", quote["ticket"])
    assert calls == [case["passages"]]
    reopened = service.read(service.scope("u", doc), "translation", result["id"])
    assert {k:reopened[k] for k in case["result"]} == case["result"]
    assert len(calls) == 1


@pytest.mark.parametrize(("raw","expected"), [
    ("Price ([SYN](<https://example.test/p>)) rose.", "Price (SYN) rose."),
    ("Read **[this](https://example.test/r)**.", "Read **this**."),
    ("[One](a) and [two](b) and [three](c).", "One and two and three."),
    ("The data comes from [the regulator](<https://example.test/r>).", "The data comes from the regulator."),
    ("See https://example.test/q?a=1#t for details.", "See https://example.test/q?a=1#t for details."),
    ("See <https://example.test/q> for details.", "See https://example.test/q for details."),
    ("Read [report][r] and [again][].\n\n[r]: /private\n[again]: /hidden", "Read report and again."),
    ("Before![decoration](<https://cdn.example.test/pic>)after.", "Before after."),
    ("Before[![decoration](p)](gallery)[after](private).", "Before after."),
    ("In this paragraph\n![decoration](photo)\nthe sentence continues.", "In this paragraph\n\nthe sentence continues."),
])
def test_links_and_inline_media_do_not_break_a_sentence(raw, expected):
    from src.sa.article_review_reader_plan import TranslationPlan, reading_fields
    plan = TranslationPlan(reading_fields(raw, article_translation=True), 9000)
    assert plan.parts == [[expected]]


def test_punctuation_between_standalone_figures_survives_without_requesting_a_translation():
    from src.sa.article_review_reader_plan import TranslationPlan, reading_fields
    raw = "First.\n\n![one](a)\n\n---\n\n![two](a)\n\nLast."
    plan = TranslationPlan(reading_fields(raw, article_translation=True), 9000)
    assert plan.parts == [["First.", "Last."]]
    assert "\n\n---\n\n" in plan.render([["One", "Two"]])[0]["text"]


def test_article_length_resplit_keeps_punctuation_with_a_readable_segment():
    from src.sa.article_review_reader_plan import TranslationPlan, reading_fields
    raw = "ab" + "."*24
    plan = TranslationPlan(reading_fields(raw, article_translation=True), 9000)
    plan.split_part(0)
    assert plan.parts == [["a"], ["b" + "."*24]]


def test_single_passage_with_many_links_uses_the_single_text_sdk_contract(article, cli_peer, monkeypatch):
    from tests.test_sa_article_review_completion_reader import sample_source
    store, doc, execution = article
    text = "Compare [one](private1), [two](private2), and [three](private3)."
    monkeypatch.setattr(reader, "read_source", lambda *_: sample_source(text))
    seen = []
    def transport(*, prompt, options):
        seen.append(json.loads(prompt)["text"])
        return cli_peer.factory({"translated_text":"Compared."})(prompt=prompt, options=options)
    monkeypatch.setattr(subscription, "_claude_transport", transport)
    svc = reader.ReaderVersions(store, capture=lambda _:execution)
    preview = svc.preview("actor", doc, "translation")
    assert seen == [] and preview["parts"] == 1
    saved = svc.confirm("actor", doc, "translation", preview["ticket"])
    assert saved["text"] == "Compared." and saved["image_positions"] == []
    assert seen == ["Compare one, two, and three."]


def test_resuming_inside_an_old_link_destination_keeps_the_paid_boundary():
    from src.sa.article_review_reader_plan import reading_fields
    raw = "x"*2370 + "[label](<https://source.example.test/" + "private"*15 + ">)remaining."
    fields = reading_fields(raw, article_translation=True)
    _, inputs, _ = reader.plan_parts("translation", fields,
        {"provider":"anthropic","model":"claude-sonnet-5-5","auth_mode":"claude_code_oauth"},
        recovered=False, journal_version=2, splits=())
    assert inputs == [["x"*2370 + "label"], ["remaining."]]


@pytest.mark.parametrize("body", [
    "![decorative][picture]\n\n[picture]: https://example.test/x.png",
    "![decorative](data:image/png;base64,aGVsbG8=)",
    "[Image reference unavailable: decorative]",
    "---\n\n![same](a)\n\n...",
])
def test_image_only_article_needs_no_translation_or_transport(article, monkeypatch, body):
    from tests.test_sa_article_review_completion_reader import sample_source
    store, doc, execution = article
    monkeypatch.setattr(reader, "read_source", lambda *_: sample_source(body))
    service = reader.ReaderVersions(store, capture=lambda _: execution, send=lambda *_: pytest.fail("dispatch"))
    with pytest.raises(ValueError, match="no_readable_fields"):
        service.preview("u", doc, "translation")


@pytest.mark.parametrize("tail", ["", "\n\nLast sentence"])
def test_media_does_not_replay_paid_legacy_parts_or_send_a_url_only_checkpoint(article, monkeypatch, tail):
    from tests.test_sa_article_review_completion_reader import sample_source
    store, doc, execution = article
    image = "![old alt](<https://cdn.example.test/photo.jpg?sig=A%2Fb>)"
    raw = "A"*2400 + image + tail
    monkeypatch.setattr(reader, "read_source", lambda *_: sample_source(raw))
    sent = []
    def send(_kind, passages, _execution, **_):
        sent.append(passages)
        return ["Last translated"]
    svc = reader.ReaderVersions(store, capture=lambda _:execution, send=send)
    version = "e"*32
    journal = svc.journal(svc.scope("actor",doc),"translation")
    journal.put(version,"json",dict(id=version,created_at="test",route=execution.receipt.model_dump(mode="json"),
        parts=2,mode="translation",journal=2,binding=svc._identity("translation")[2],source=reader._digest(raw),recovered=False))
    journal.put(version,"intent-0-1",True)
    journal.put(version,"part-0",["Paid translation"])
    plan = svc.preview("actor", doc, "translation", previous=version)
    assert plan["parts"] == int(bool(tail)) and sent == []
    result = svc.confirm("actor", doc, "translation", plan["ticket"])
    assert result["id"] == version
    assert result["text"].strip() == "Paid translation" + ("\n\nLast translated" if tail else "")
    assert sent == ([["Last sentence"]] if tail else [])


@pytest.fixture
def execution():
    store = SimpleNamespace(load=lambda **_: SimpleNamespace(access_token="synthetic", expires_at=None))
    auth = RuntimeAuthBinding("anthropic", "oauth_driver_unwired", "claude_code_oauth", "local:1", token_store=store)
    return CardExecution("card_translation", "anthropic", "claude-sonnet-5-5", "max", auth)


@pytest.fixture
def article(batch_case, execution, request):
    if getattr(request, "param", "batch") == "cited":
        from tests.test_sa_article_review_completion_reader import reader as completion_reader, run_case
        executor, batch, state, _ = run_case(batch_case)
        unit = state["steps"]["dossier:a000"]["unit_id"]
        snapshot = completion_reader()(executor.store.db_path, batch_id=batch, unit_id=unit,
                                       round=1, assets=executor.assets)["snapshot_id"]
        doc = reader.Answer(kind="cited_article", batch=batch, unit=unit, round=1, snapshot_id=snapshot, ref="p1")
    else:
        executor, _, batch = setup(batch_case, scope=one_article_scope())
        edition = read_batch_article(executor.store, batch, "a000")
        doc = reader.BatchArticle(kind="batch_article", batch=batch, article_id="a000", body_sha256=edition["body_sha256"])
    return executor.store, doc, execution


@pytest.mark.parametrize("response", ["structured", "text_only", "stream_ended"])
@pytest.mark.parametrize("article", ["batch", "cited"], indirect=True)
def test_sonnet_translation_of_saved_article_requires_terminal_structured_result(article, monkeypatch, response):
    store, doc, execution = article
    options_seen = []
    async def query(*, prompt, options, transport):
        options_seen.append(options)
        yield SystemMessage(subtype="init", data={"apiKeySource": "none"})
        if response != "stream_ended":
            yield ResultMessage(subtype="success", is_error=False, num_turns=2, duration_ms=12,
                duration_api_ms=10, session_id="fixture", result="private assistant text",
                structured_output={"translated_text": "保存的譯文"} if response == "structured" else None)
    monkeypatch.setattr(subscription, "_claude_query", query)
    service = reader.ReaderVersions(store, capture=lambda _: execution)
    plan = service.preview("user", doc, "translation")
    result = service.confirm("user", doc, "translation", plan["ticket"])
    reopened = reader.ReaderVersions(store, capture=lambda _: execution)
    scope = reopened.scope("user", doc)
    row, = reopened.list_versions(scope, "translation")
    saved = reopened.read(scope, "translation", row["id"])
    assert len(options_seen) == 1
    options, = options_seen
    assert (options.model, options.effort, options.tools, options.mcp_servers) == (execution.model, "max", [], {})
    assert set(options.output_format["schema"]["properties"]) == {"translated_text"}
    assert row["status"] == saved["status"] == result["status"]
    if response == "structured":
        assert row["completed_parts"] == 1 and saved["text"].strip() == "保存的譯文"
        assert "StructuredOutput" in options.system_prompt and "do not call tools" not in options.system_prompt.lower()
    else:
        assert row["status"] == ("invalid_response" if response == "text_only" else "outcome_unknown")
        assert saved["failure"]["category"] == ("format" if response == "text_only" else "incomplete")
        assert "text" not in saved and "private assistant text" not in json.dumps(saved)
        again = reopened.preview("user", doc, "translation", previous=row["id"])
        assert again["retry_uncertain"] and not again["confirmed_before"]
        with pytest.raises(ValueError, match="confirmation_required"):
            reopened.confirm("user", doc, "translation", again["ticket"])
    assert len(options_seen) == 1


def test_four_distinct_frozen_articles_reopen_their_own_translations_without_new_calls(batch_case, execution, cli_peer, monkeypatch):
    from src import fixed_task_runtime_config as runtime
    from tests.sa_period_article_fixtures import article as add_article
    from src.sa.article_body_capture import encode_capture
    monkeypatch.setattr(runtime, "resolve_fixed_task_runtime", lambda _: SimpleNamespace(model_timeout_s=10))
    conn = batch_case[0]
    ids = tuple(f"a{i:03}" for i in range(4))
    add_article(conn, ids[3], "TEST", "2026-10-15")
    translated = {}
    for i, aid in enumerate(ids):
        text = f"Synthetic saved passage number {i}."
        capture = dict(schema_version=1, extractor_version=2, links=dict(observed=0, retained=0),
                       images=dict(observed=0, retained=0), unsupported_embeds=0)
        conn.execute("UPDATE sa_articles SET body_markdown=?, body_capture_json=? WHERE article_id=?",
                     (text, encode_capture(text, capture), aid))
        translated[text] = f"合成譯文 {i}"
    conn.commit()
    executor, _, batch = setup(batch_case, scope=one_article_scope().model_copy(update={"article_ids": ids}))
    docs = [reader.BatchArticle(kind="batch_article", batch=batch, article_id=aid,
              body_sha256=read_batch_article(executor.store, batch, aid)["body_sha256"]) for aid in ids]
    calls = []
    def transport(*, prompt, options):
        text = json.loads(prompt)["text"]
        calls.append(text)
        return cli_peer.factory({"translated_text": translated[text]})(prompt=prompt, options=options)
    monkeypatch.setattr(subscription, "_claude_transport", transport)
    make = lambda: reader.ReaderVersions(executor.store, capture=lambda _: execution)
    svc = make()
    for i, doc in enumerate(docs):
        assert svc.list_versions(svc.scope("user", doc), "translation") == []
        plan = svc.preview("user", doc, "translation")
        assert plan["parts"] == 1 and len(calls) == i
        assert svc.confirm("user", doc, "translation", plan["ticket"])["status"] == "completed"
    svc = make()
    for i, doc in enumerate(docs):
        scope = svc.scope("user", doc)
        version, = svc.list_versions(scope, "translation")
        assert svc.read(scope, "translation", version["id"])["text"] == f"合成譯文 {i}"
    assert calls == list(translated) and len(cli_peer.launches) == 4
    assert all(child.owned_process.returncode is not None for child in cli_peer.children)


def test_verified_but_stalled_stream_exits_at_the_actual_wire_timeout(article, monkeypatch):
    from src import fixed_task_runtime_config as runtime
    store, doc, execution = article
    monkeypatch.setattr(runtime, "resolve_fixed_task_runtime", lambda _: SimpleNamespace(model_timeout_s=1))
    calls = []
    async def query(**_):
        calls.append(True)
        yield SystemMessage(subtype="init", data={"apiKeySource":"none"})
        await asyncio.Event().wait()
    monkeypatch.setattr(subscription, "_claude_query", query)
    svc = reader.ReaderVersions(store, capture=lambda _: execution)
    plan = svc.preview("user", doc, "translation")
    result = svc.confirm("user", doc, "translation", plan["ticket"])
    assert result["status"] == "outcome_unknown" and result["failure"]["category"] == "timeout"
    assert result["attempt"]["timeout_s"] == 1 and result["failure"]["elapsed_s"] >= 1 and calls == [True]


def test_card_generation_uses_the_internal_result_tool_on_the_claude_sdk_wire(execution, cli_peer, monkeypatch):
    from src.auth_drivers.runtime_binding import activate_runtime_auth
    from src.card_synthesis import _synthesize_anthropic
    from tests.test_card_synthesis import _packet, _synth

    expected = _synth()
    monkeypatch.setattr(subscription, "_claude_transport", cli_peer.factory(expected.model_dump()))
    with activate_runtime_auth(execution.auth):
        card, _ = _synthesize_anthropic(_packet(), execution.model, effort=execution.effort, model_timeout_s=10)
    assert card == expected
    capture, = cli_peer.captures
    argv = json.loads(capture.read_text())["argv"]
    prompt = argv[argv.index("--system-prompt") + 1]
    assert "StructuredOutput" in prompt and "exactly once" in prompt
    assert "do not call tools" not in prompt.lower() and "emit_result_card" not in prompt
    assert argv[argv.index("--tools") + 1] == "" and argv[argv.index("--max-turns") + 1] == "2"
    child, = cli_peer.children
    assert child.owned_process.returncode is not None


@pytest.mark.parametrize(("exception","category"), [
    (TimeoutError("PRIVATE exception message"), "timeout"),
    (ConnectionError("PRIVATE exception message"), "connection"),
    (subscription.SubscriptionStructuredOutputError("reauth_required","PRIVATE remote message"), "auth"),
    (RuntimeError("PRIVATE exception message"), "unclassified"),
])
def test_waiting_and_failed_attempts_reopen_without_dispatching_or_exposing_provider_text(article, monkeypatch, exception, category):
    store, doc, execution = article
    from src import fixed_task_runtime_config as runtime
    monkeypatch.setattr(runtime, "resolve_fixed_task_runtime", lambda _: SimpleNamespace(model_timeout_s=127))
    entered, release = Event(), Event()
    clock = [100.]
    monkeypatch.setattr(reader, "monotonic", lambda: clock[0])
    calls = []
    def send(*args, **kwargs):
        calls.append(kwargs)
        entered.set()
        assert release.wait(5)
        clock[0] += 13
        raise exception
    svc = reader.ReaderVersions(store, capture=lambda _: execution, send=send)
    plan = svc.preview("user", doc, "translation")
    scope = svc.scope("user", doc)
    with ThreadPoolExecutor(max_workers=1) as pool:
        job = pool.submit(svc.confirm, "user", doc, "translation", plan["ticket"])
        try:
            assert entered.wait(5)
            active, = svc.list_versions(scope, "translation")
            assert active["status"] == "running"
            assert datetime.fromisoformat(active["attempt"]["started_at"]).utcoffset() is not None
            assert active["attempt"]["timeout_s"] == calls[0]["model_timeout_s"] == 127
        finally:
            release.set()
        result = job.result(timeout=5)
    assert result["status"] == "outcome_unknown"
    assert result["failure"] == {"category": category, "elapsed_s": 13}
    reopened = reader.ReaderVersions(store, capture=lambda _: execution, send=send)
    listed, = reopened.list_versions(scope, "translation")
    detail = reopened.read(scope, "translation", result["id"])
    assert listed["failure"] == detail["failure"] == result["failure"]
    assert listed["attempt"] == active["attempt"] and "PRIVATE" not in json.dumps(detail)
    journal = reopened.journal(scope, "translation")
    with store.assets._directory(journal.path, create=False) as (_, fd):
        assert all(b"PRIVATE" not in store.assets._read(fd, name) for name in os.listdir(fd))
    again = reopened.preview("user", doc, "translation", previous=result["id"])
    assert again["retry_uncertain"] and len(calls) == 1


@pytest.mark.parametrize(("subtype","assistant","http","fault","category","details"), [
    ("error_max_turns", None, None, None, "turn_limit", {"result_subtype":"error_max_turns"}),
    ("error_max_structured_output_retries", None, None, None, "schema_retries",
     {"result_subtype":"error_max_structured_output_retries"}),
    ("error_during_execution", None, None, None, "execution", {"result_subtype":"error_during_execution"}),
    ("error_during_execution", None, 429, None, "rate", {"result_subtype":"error_during_execution","http_status":429}),
    ("success", None, 503, None, "server", {"result_subtype":"success","http_status":503}),
    ("error_during_execution", "rate_limit", 429, None, "rate",
     {"result_subtype":"error_during_execution","assistant_error":"rate_limit","http_status":429}),
    (None, "billing_error", None, None, "billing", {"assistant_error":"billing_error"}),
    (None, "rate_limit", None, None, "rate", {"assistant_error":"rate_limit"}),
    (None, "server_error", None, None, "server", {"assistant_error":"server_error"}),
    (None, "invalid_request", None, None, "invalid_request", {"assistant_error":"invalid_request"}),
    (None, "authentication_failed", None, None, "auth", {"assistant_error":"authentication_failed"}),
    (None, None, None, "tool", "unexpected_tool", {"unexpected_tool":True}),
    (None, None, None, "process", "cli_process", {"sdk_exception":"ProcessError"}),
    (None, "rate_limit", None, "process", "cli_process",
     {"assistant_error":"rate_limit","sdk_exception":"ProcessError"}),
    ("error_max_turns", None, None, "result_exception", "turn_limit",
     {"sdk_exception":"ResultError","result_subtype":"error_max_turns"}),
    ("PRIVATE-subtype", "PRIVATE-assistant", "429", None, "unclassified", {}),
    ("PRIVATE-subtype", None, True, None, "unclassified", {}),
    (None, None, None, "lookalike", "unclassified", {}),
])
def test_reader_reports_only_fixed_claude_signals_and_never_replays(article, monkeypatch, subtype, assistant, http, fault, category, details):
    store, doc, execution = article
    calls = []
    async def query(**_):
        calls.append(True)
        yield SystemMessage(subtype="init", data={"apiKeySource":"none"})
        if fault == "result_exception":
            raise ResultError("PRIVATE", {"subtype":subtype,"result":"PRIVATE"})
        if fault == "lookalike":
            raise type("ProcessError", (RuntimeError,), {})("PRIVATE")
        if fault == "tool" or assistant:
            blocks = [ToolUseBlock(id="PRIVATE", name="PRIVATE-tool", input={"private":"PRIVATE"})] if fault == "tool" else []
            yield AssistantMessage(model=execution.model, content=blocks, error=assistant)
        if fault == "process":
            raise ProcessError("PRIVATE", stderr="PRIVATE stderr")
        if subtype:
            yield ResultMessage(subtype=subtype, is_error=True, num_turns=2, duration_ms=1, duration_api_ms=1,
                session_id="PRIVATE", result="PRIVATE", errors=["PRIVATE"], api_error_status=http)
    monkeypatch.setattr(subscription, "_claude_query", query)
    service = reader.ReaderVersions(store, capture=lambda _: execution)
    plan = service.preview("actor", doc, "translation")
    result = service.confirm("actor", doc, "translation", plan["ticket"])
    assert result["status"] == "outcome_unknown" and result["failure"]["category"] == category
    assert result["failure"].get("claude", {}) == details and "text" not in result
    reopened = reader.ReaderVersions(store, capture=lambda _: execution)
    scope = reopened.scope("actor", doc)
    listed, = reopened.list_versions(scope, "translation")
    assert reopened.read(scope, "translation", listed["id"])["failure"] == listed["failure"] == result["failure"]
    with store.assets._directory(reopened.journal(scope, "translation").path, create=False) as (_, fd):
        assert all(b"PRIVATE" not in store.assets._read(fd, name) for name in os.listdir(fd))
    again = reopened.preview("actor", doc, "translation", previous=listed["id"])
    with pytest.raises(ValueError, match="confirmation_required"):
        reopened.confirm("actor", doc, "translation", again["ticket"])
    assert again["retry_uncertain"] and len(calls) == 1


@pytest.mark.parametrize("payload", [{"translated_text":"Saved"}, None])
def test_terminal_translation_result_takes_precedence_over_transient_claude_errors(article, monkeypatch, payload):
    store, doc, execution = article
    async def query(**_):
        yield SystemMessage(subtype="init", data={"apiKeySource":"none"})
        yield AssistantMessage(model=execution.model, content=[], error="rate_limit")
        yield ResultMessage(subtype="success", is_error=False, num_turns=2, duration_ms=1, duration_api_ms=1,
                            session_id="fixture", structured_output=payload)
    monkeypatch.setattr(subscription, "_claude_query", query)
    service = reader.ReaderVersions(store, capture=lambda _: execution)
    plan = service.preview("actor", doc, "translation")
    result = service.confirm("actor", doc, "translation", plan["ticket"])
    if payload:
        assert result["status"] == "completed" and result["text"].strip() == "Saved" and "failure" not in result
    else:
        assert result["status"] == "invalid_response" and result["failure"]["category"] == "format"


def test_reopening_failure_metadata_drops_unrecognized_values_and_fields():
    from src.sa.article_review_reader_diagnostics import public_failure

    receipt = {"elapsed_s": 2, "category": "rate", "claude": {
        "sdk_exception": "PRIVATE", "assistant_error": {"foo": "PRIVATE"}, "result_subtype": "PRIVATE",
        "http_status": True, "unexpected_tool": "PRIVATE", "unrelated": "PRIVATE"}}
    assert public_failure(receipt) == {"elapsed_s": 2, "category": "rate"}


@pytest.mark.parametrize(("wire","expected"), [
    ({"subtype":"error_max_turns"}, "turn_limit"),
    ({"subtype":"error_max_structured_output_retries"}, "schema_retries"),
    ({"subtype":"error_during_execution","http_status":429}, "rate"),
    ({"subtype":"error_during_execution","assistant_error":"billing_error"}, "billing"),
])
def test_terminal_failure_from_a_real_sdk_and_disposable_cli(article, cli_peer, monkeypatch, wire, expected):
    store, doc, execution = article
    monkeypatch.setattr(subscription, "_claude_transport", cli_peer.factory(wire, mode="terminal_error"))
    svc = reader.ReaderVersions(store, capture=lambda _: execution)
    plan = svc.preview("actor", doc, "translation")
    result = svc.confirm("actor", doc, "translation", plan["ticket"])
    assert result["status"] == "outcome_unknown"
    assert result["failure"]["category"] == expected
    assert result["failure"]["claude"]["result_subtype"] == wire["subtype"]
    for key in ("http_status", "assistant_error"):
        if key in wire:
            assert result["failure"]["claude"][key] == wire[key]
    assert "PRIVATE" not in json.dumps(result) and len(cli_peer.launches) == 1
    child, = cli_peer.children
    assert child.owned_process.returncode is not None
