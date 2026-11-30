"""Round 5I: informational events do not replace strict result validation."""

import asyncio
from copy import deepcopy
import json

import pytest
from claude_agent_sdk._internal.message_parser import parse_message

from src.sa.article_review_failures import failure_dict, provider_detail
from src.sa.article_review_route import ReviewUnavailable
from tests.test_sa_article_review_chatgpt_sse import Bytes, call, closed, delta, terminal, wire
from tests.test_sa_article_review_claude_diagnostics import frames, read
from tests.test_sa_article_review_claude_sdk_cleanup import sdk_peer
from tests.test_sa_article_review_regex_dialect import patterns


def notice(subtype="thinking_tokens", **extra):
    return parse_message(dict(type="system", subtype=subtype, session_id="fixture-session", **extra))


@pytest.mark.parametrize("subtype,cls", [("thinking_tokens", "SystemMessage"),
    ("future_notice", "SystemMessage"), ("task_started", "TaskStartedMessage"),
    ("task_progress", "TaskProgressMessage"), ("task_notification", "TaskNotificationMessage"),
    ("task_updated", "TaskUpdatedMessage"), ("mirror_error", "MirrorErrorMessage")])
def test_real_claude_parser_informational_notes(subtype, cls):
    item = notice(subtype, uuid="fixture", task_id="fixture", description="PRIVATE-CANARY",
        usage={}, status="completed", output_file="PRIVATE-CANARY", summary="PRIVATE-CANARY", patch={})
    items = frames()
    items[1:1] = [item, item]
    result = read(items)
    assert result["value"] == {"ok": True}
    assert result["stream_notes"] == [dict(type=cls, subtype=subtype, count=2)]
    assert "PRIVATE-CANARY" not in json.dumps(result)


@pytest.mark.parametrize("kind", ["stream_event", "hook_started"])
def test_non_system_information_is_recorded_not_interpreted(kind):
    item = parse_message(dict(type="system" if kind == "hook_started" else kind,
        subtype=kind, uuid="fixture", session_id="fixture-session",
        event={"private": "PRIVATE-CANARY"}, hook_id="fixture", hook_name="fixture",
        hook_event="fixture", data={}))
    result = read([frames()[0], item, *frames()[1:]])
    assert result["stream_notes"][0]["type"] == type(item).__name__
    assert result["stream_notes"][0]["count"] == 1


@pytest.mark.parametrize("fault", ["duplicate_init", "reset", "data_session", "attribute_session",
                                  "tool", "result", "not_dataclass", "before_init"])
def test_informational_policy_does_not_relax_result_guards(fault):
    items = frames()
    items.insert(1, notice())
    if fault == "duplicate_init": items.insert(2, deepcopy(items[0]))
    elif fault == "reset":
        from claude_agent_sdk import ConversationResetMessage
        items.insert(2, ConversationResetMessage(session_id="fixture-session", uuid="fixture",
                                                new_conversation_id="new"))
    elif fault == "data_session": items[1].data["session_id"] = "wrong"
    elif fault == "attribute_session":
        from claude_agent_sdk import StreamEvent
        items.insert(2, StreamEvent(uuid="fixture", session_id="wrong", event={}))
    elif fault == "tool": items[2].content[0].name = "Read"
    elif fault == "result": items[-1].structured_output = {"ok": "not a boolean"}
    elif fault == "not_dataclass": items.insert(2, object())
    elif fault == "before_init": items[0], items[1] = items[1], items[0]
    with pytest.raises(ReviewUnavailable) as caught:
        read(items)
    if fault not in {"before_init", "data_session"}:
        assert failure_dict(caught.value.failure)["stream_notes"][0]["subtype"] == "thinking_tokens"


@pytest.mark.parametrize("late_failure", [False, True])
def test_real_sdk_unknown_event_is_skipped_before_strict_parse(wire, late_failure):
    events = [dict(type="response.future_notice", private="PRIVATE-CANARY")] * 2
    if late_failure:
        malformed = delta("PRIVATE-CANARY")
        malformed.pop("logprobs")
        events.append(malformed)
    events.append(terminal())
    wire.replies.append(Bytes(events))
    if late_failure:
        with pytest.raises(ReviewUnavailable) as caught:
            asyncio.run(call(wire))
        result = failure_dict(caught.value.failure)
        assert result["detail"] == "sdk_response_validation"
        assert any(e["loc"].endswith("logprobs") for e in result["validation_errors"])
    else:
        result = asyncio.run(call(wire))
        assert result["value"] == {"value": "ok"}
    assert result["stream_notes"] == [dict(type="response.future_notice", count=2)]
    assert "PRIVATE-CANARY" not in json.dumps(result)
    assert wire.clients[0]._strict_response_validation is True
    closed(wire)


@pytest.mark.parametrize("tail,detail", [([], "siwc_terminal_missing"),
    ([terminal(), terminal()], "siwc_terminal_duplicate"),
    ([{**terminal(), "response": {**terminal()["response"], "model": "wrong"}}], "model_mismatch")])
def test_unknown_sse_cannot_supply_or_replace_a_terminal(wire, tail, detail):
    wire.replies.append(Bytes([dict(type="response.future_notice", response=terminal()["response"]), *tail]))
    with pytest.raises(ReviewUnavailable) as caught:
        asyncio.run(call(wire))
    assert caught.value.failure.detail == detail
    assert caught.value.failure.stream_notes
    closed(wire)


def test_stream_notes_names_counts_and_cardinality_are_bounded(wire):
    from src.agents.shared.output_boundary import output_scope
    events = [dict(type=f"response.notice_{i}") for i in range(25)]
    events += [dict(type="private@example.invalid"), dict(type="KnownSecretCanary"), terminal()]
    wire.replies.append(Bytes(events))
    with output_scope("KnownSecretCanary"):
        result = asyncio.run(call(wire))
    notes = result["stream_notes"]
    assert len(notes) <= 16 and sum(note["count"] for note in notes) == 27
    assert "@" not in json.dumps(notes) and "KnownSecretCanary" not in json.dumps(notes)
    closed(wire)


@pytest.mark.parametrize("notes", [[dict(type="notice", count=1)] * 17,
    [dict(type="notice", count=0)], [dict(type="notice", count=True)],
    [dict(type="notice", count=2147483648)], [dict(type="notice", count=1, content="PRIVATE-CANARY")]])
def test_stored_notes_reject_unbounded_or_raw_data(notes):
    assert failure_dict(dict(kind="transport", stream_notes=notes)) is None


def test_note_names_pass_current_and_explicit_output_guards():
    from src.agents.shared.output_boundary import output_scope
    from src.sa.article_review_failures import StreamNoteCollector
    notes = StreamNoteCollector(secrets=("ExplicitSecretCanary",))
    notes.add("ExplicitSecretCanary")
    with output_scope("CurrentSecretCanary"):
        notes.add("SystemMessage", "CurrentSecretCanary")
    assert notes.snapshot() == [dict(type="unknown", count=1),
                                dict(type="SystemMessage", subtype="unknown", count=1)]


@pytest.mark.parametrize("channel_index,previous", [(2, "9"), (3, "10")])
def test_previous_subscription_adapter_pairing_is_rejected(tmp_path, channel_index, previous):
    from src.sa.article_review_route import resolve_review_route
    from tests.test_sa_article_review_route import CHANNELS, context
    ctx = context(tmp_path, CHANNELS[channel_index])
    resolve_review_route(**ctx)
    ctx["admission_records"][0]["pairing"]["adapter_version"] = previous
    with pytest.raises(ReviewUnavailable, match="review_admission_required"):
        resolve_review_route(**ctx)


@pytest.mark.parametrize("mode", ["unknown_system", "unknown_message", "informational"])
def test_real_sdk_fake_cli_skips_notices_and_reaps(sdk_peer, mode):
    result = asyncio.run(sdk_peer.run(mode))
    assert result["value"] == {"ok": True}
    assert result["stream_notes"]
    if mode == "informational":
        assert any(n.get("subtype") == "thinking_tokens" for n in result["stream_notes"])
        assert any(n["type"] == "TaskStartedMessage" for n in result["stream_notes"])
    assert not sdk_peer.errors
    assert sdk_peer.children[0].owned_process.returncode is not None


@pytest.mark.parametrize("adapter", ["openai_api", "anthropic_api", "chatgpt", "claude"])
@pytest.mark.parametrize("stage", ["A", "B"])
def test_patterns_are_local_only_for_anthropic(adapter, stage):
    from src.sa.article_review_dossiers import DossierResult
    from src.sa.article_review_decisions import ComparisonResult
    from src.sa.article_review_wire_schema import provider_schema
    canonical = (DossierResult if stage == "A" else ComparisonResult).model_json_schema()
    converted = provider_schema(canonical, adapter=adapter)
    if adapter in {"anthropic_api", "claude"}:
        assert not list(patterns(converted))
        assert "Original local constraints" in json.dumps(converted)
    else:
        assert sorted(patterns(canonical)) == sorted(patterns(converted))


@pytest.mark.parametrize("message", ["Compiled grammar is too large", "Schema is too big",
    "Grammar size exceeds internal constraints", "Schema complexity limit", "too large compiled grammar"])
def test_grammar_size_fixed_classification_never_retains_prose(message):
    from src.sa.article_review_failures import provider_failure
    raw = dict(type="invalid_request_error", message=message + " PRIVATE-CANARY")
    assert provider_detail(raw["message"]) == "schema_too_complex"
    result = provider_failure(raw, http_status=400)
    assert result.detail == "schema_too_complex"
    assert "PRIVATE-CANARY" not in result.model_dump_json()
