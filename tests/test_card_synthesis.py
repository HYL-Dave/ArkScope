"""Tests for card synthesis: packet → validated ResultCard merge + rendering.

The live provider call is mocked — these lock the merge contract (metadata
stamped from the packet, per-claim citations carried into traceability,
single-model flag) and the markdown promotion path.
"""

from __future__ import annotations

import pytest
from unittest.mock import MagicMock

from src.card_synthesis import (
    CardSynthesis,
    _SynthClaim,
    render_card_markdown,
    synthesize_card,
)
from src.evidence_packet import EvidenceItem, EvidencePacket
from src.result_card import ResultCard, Traceability


@pytest.fixture
def configured_cards(tmp_path, monkeypatch):
    from src.model_route_store import ModelRouteStore
    from src.model_credentials import CredentialStore
    monkeypatch.setenv("ARKSCOPE_PROFILE_DB", str(tmp_path / "profile.db"))
    for provider in ("openai", "anthropic"):
        CredentialStore().add(provider=provider, auth_type="api_key", alias="fixture", secret="synthetic")
    for task in ("card_synthesis", "card_translation"):
        ModelRouteStore().set(task,"anthropic","claude-opus-5-5","high")


def _packet() -> EvidencePacket:
    return EvidencePacket(
        ticker="AAPL",
        generated_at="2026-06-05T00:00:00Z",
        question="thesis into the print?",
        items=[
            EvidenceItem(evidence_id="E1", source="price_summary", source_type="observed_market",
                         as_of="2026-06-04", data={"latest_close": 124.0}),
            EvidenceItem(evidence_id="E2", source="technical_metrics", source_type="deterministic_metric",
                         data={"return_20d_pct": 19.2}),
            EvidenceItem(evidence_id="E3", source="news_rows", source_type="observed_news",
                         data={"count": 2}),
            EvidenceItem(evidence_id="C", source="coverage", source_type="coverage",
                         data={"present": ["price", "technicals", "news"], "missing": ["iv", "fundamentals"]}),
        ],
    )


def _synth() -> CardSynthesis:
    return CardSynthesis(
        conclusion="Constructive but data is thin.",
        primary_reasons=["20d momentum positive"],
        counter_thesis=["No fundamentals in packet — low conviction"],
        risks=["IV unavailable"],
        confidence_level="low",
        confidence_rationale="fundamentals + iv missing",
        claims=[
            _SynthClaim(claim="20d momentum positive", evidence_ids=["E2"]),
            _SynthClaim(claim="thin data", evidence_ids=["C"]),
        ],
    )


def test_synthesize_merges_metadata_and_citations(monkeypatch, configured_cards):
    monkeypatch.setattr(
        "src.card_synthesis._synthesize_anthropic",
        lambda packet, model, effort="default", model_timeout_s=None: (
            _synth(), {"effort": effort}
        ),
    )
    card, meta = synthesize_card(
        _packet(), now_iso="2026-06-05T00:00:00Z", provider="anthropic",
        question="thesis into the print?", horizon="swing", model_timeout_s=900,
    )
    assert isinstance(card, ResultCard)
    assert card.ticker == "AAPL"
    assert card.horizon == "swing"
    assert card.analysis_time == "2026-06-05T00:00:00Z"
    assert card.card_type == "analysis"
    assert card.confidence_level == "low"
    # traceability: one DataSourceRef per non-coverage evidence item
    assert len(card.traceability.data_sources) == 3
    assert {d.name for d in card.traceability.data_sources} == {
        "price_summary", "technical_metrics", "news_rows"
    }
    assert card.traceability.is_single_model_inference is True
    # per-claim citations carried through
    assert len(card.traceability.claims) == 2
    assert card.traceability.claims[0].evidence_ids == ["E2"]
    # completeness derived from source types present
    assert card.traceability.completeness.news is True
    assert card.traceability.completeness.technicals is True
    assert card.traceability.completeness.fundamentals is False
    assert "iv" in (card.traceability.completeness.note or "")
    assert meta == {"provider": "anthropic", "model": meta["model"], "effort": "high"}


def test_synthesize_rejects_unknown_provider():
    with pytest.raises(ValueError):
        synthesize_card(
            _packet(), now_iso="t", provider="grok", model_timeout_s=900
        )  # type: ignore[arg-type]


def test_translation_validation_rejects_list_count_change():
    from src.card_synthesis import _validate_translation

    card = ResultCard(
        ticker="AAPL", analysis_time="t", conclusion="c",
        primary_reasons=["a", "b"], counter_thesis=["x"],
        confidence_level="low", traceability=Traceability(),
    ).model_dump()
    # same structure → ok
    _validate_translation(card, {**card, "conclusion": "結論", "primary_reasons": ["甲", "乙"]})
    # dropped a list item → reject (would silently lose a reason)
    with pytest.raises(ValueError):
        _validate_translation(card, {**card, "primary_reasons": ["只剩一條"]})


def test_translate_text_uses_fixed_translation_shape_without_card_model(monkeypatch, configured_cards):
    from types import SimpleNamespace

    from src import card_synthesis as cs

    calls = []
    monkeypatch.setattr(
        cs,
        "task_route",
        lambda _task: SimpleNamespace(
            source="db", provider="anthropic",
            model="claude-sonnet-5-5",
            effort="low",
        ),
    )
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.resolve_live_auth",
        lambda _provider: SimpleNamespace(source="oauth_driver_unwired"),
    )
    monkeypatch.setattr(
        cs,
        "_translate_anthropic",
        lambda *args, **kwargs: calls.append((args, kwargs))
        or {"translated_text": "發行人將以 EA2 交易。"},
    )

    result = cs.translate_text(
        "The issuer will trade as EA2.",
        lang="zh-Hant",
        model_timeout_s=123,
    )

    assert result == {
        "translated_text": "發行人將以 EA2 交易。",
        "provider": "anthropic",
        "model": "claude-sonnet-5-5",
        "harness": "claude_subscription_structured_output",
    }
    args, kwargs = calls[0]
    assert args[0] == "claude-sonnet-5-5"
    assert args[2] == '{"text":"The issuer will trade as EA2."}'
    assert args[3] == {
        "type": "object",
        "additionalProperties": False,
        "properties": {"translated_text": {"type": "string"}},
        "required": ["translated_text"],
    }
    assert kwargs["model_timeout_s"] == 123


@pytest.mark.parametrize("task", ["card_synthesis","card_translation","sa_article_classification","sa_review_summary","lifecycle_investigation"])
def test_fixed_route_requires_saved_model_and_effort(task, tmp_path, monkeypatch):
    from src.agents import config
    from src.model_route_store import ModelRouteStore
    store = ModelRouteStore(tmp_path / "route.db")
    monkeypatch.setattr(config, "ensure_env_loaded", lambda: pytest.fail("consulted env"))
    monkeypatch.setattr(config, "get_agent_config", lambda: pytest.fail("consulted profile/default"))
    route = lambda: config.task_route(task, route_store=store)
    assert (route().source, route().model, route().effort, route().warning) == ("unconfigured","","","model_required")
    store.set(task,"openai","gpt-6-luna","default")
    assert route().warning == "effort_required"
    store.set(task,"openai","gpt-6-luna","high")
    assert (route().model,route().effort,route().source,route().warning) == ("gpt-6-luna","high","db",None)
    store.delete(task)
    assert route().warning == "model_required"


def test_render_card_markdown_has_core_sections(monkeypatch, configured_cards):
    monkeypatch.setattr(
        "src.card_synthesis._synthesize_anthropic",
        lambda packet, model, effort="default", model_timeout_s=None: (
            _synth(), {"effort": effort}
        ),
    )
    card, _ = synthesize_card(
        _packet(),
        now_iso="2026-06-05T00:00:00Z",
        provider="anthropic",
        model_timeout_s=900,
    )
    md = render_card_markdown(card)
    assert "## Conclusion" in md
    assert "Counter-thesis" in md
    assert "## Confidence" in md
    assert "LOW" in md
    assert "## Data sources" in md


# ── P2.7 Task 5B: structured refusal handling (card seams) ────────


def _refusal_response():
    response = MagicMock()
    response.stop_reason = "refusal"
    response.content = []
    response.stop_details = {"category": "safety"}
    return response


def test_card_synthesis_raises_structured_refusal(monkeypatch, configured_cards):
    from src import card_synthesis as cs
    from src.anthropic_refusal import AnthropicRefusalError

    client = MagicMock()
    client.with_options.return_value = client
    client.messages.create.return_value = _refusal_response()
    # Function-local import → patch the SOURCE module.
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.live_anthropic_client",
        lambda **kw: client,
    )
    with pytest.raises(AnthropicRefusalError):
        cs._synthesize_anthropic(
            _packet(), "claude-fable-5-2", model_timeout_s=900
        )


def test_card_translation_raises_structured_refusal(monkeypatch, configured_cards):
    # _translate_anthropic shares the refusal error (same forced-tool pattern).
    from src import card_synthesis as cs
    from src.anthropic_refusal import AnthropicRefusalError

    client = MagicMock()
    client.with_options.return_value = client
    client.messages.create.return_value = _refusal_response()
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.live_anthropic_client",
        lambda **kw: client,
    )
    with pytest.raises(AnthropicRefusalError):
        cs._translate_anthropic(
            "claude-fable-5-2",
            "sys",
            "user",
            {},
            "zh-TW",
            model_timeout_s=900,
        )


def test_refusal_never_triggers_effort_fallback(monkeypatch, configured_cards):
    # Review MF6: AnthropicRefusalError's text/category can contain "effort",
    # which the effort-fallback heuristic matches — a refusal must NEVER retry
    # (zero-fallback contract); pin exactly one provider call.
    from src import card_synthesis as cs
    from src.anthropic_refusal import AnthropicRefusalError

    client = MagicMock()
    client.with_options.return_value = client
    refusal = _refusal_response()
    refusal.stop_details = {"category": "effort_extraction"}
    client.messages.create.return_value = refusal
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.live_anthropic_client",
        lambda **kw: client,
    )
    with pytest.raises(AnthropicRefusalError):
        cs._synthesize_anthropic(
            _packet(), "claude-fable-5-2", effort="xhigh", model_timeout_s=900
        )
    assert client.messages.create.call_count == 1

    client.messages.create.reset_mock()
    with pytest.raises(AnthropicRefusalError):
        cs._translate_anthropic(
            "claude-fable-5-2",
            "sys",
            "user",
            {},
            "zh-TW",
            effort="xhigh",
            model_timeout_s=900,
        )
    assert client.messages.create.call_count == 1


# ── 2026-07-12: subscription-backed card tasks ────────────────────────────


def _oauth_resolution(provider: str, credential_id: str):
    from src.auth_drivers.live_resolver import LiveAuthResolution

    return LiveAuthResolution(
        provider=provider,
        source="oauth_driver_unwired",
        credential_id=credential_id,
    )


def test_openai_synthesis_uses_chatgpt_subscription_when_oauth_is_active(monkeypatch):
    from src import card_synthesis as cs

    calls = []
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.resolve_live_auth",
        lambda provider: _oauth_resolution(provider, "local:7"),
    )
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.live_openai_client",
        lambda: (_ for _ in ()).throw(AssertionError("API-key client must not be built")),
    )
    monkeypatch.setattr(
        "src.auth_drivers.subscription_structured_output.run_subscription_structured_output",
        lambda **kwargs: calls.append(kwargs) or _synth().model_dump(),
    )

    result, meta = cs._synthesize_openai(
        _packet(), "gpt-6-luna", effort="high", model_timeout_s=321
    )

    assert result == _synth()
    assert meta == {"effort": "high"}
    assert calls[0]["provider"] == "openai"
    assert calls[0]["auth_mode"] == "chatgpt_oauth"
    assert calls[0]["credential_id"] == "local:7"
    assert calls[0]["model"] == "gpt-6-luna"
    assert calls[0]["output_name"] == "emit_result_card"
    assert calls[0]["effort"] == "high"
    assert calls[0]["timeout_s"] == 321.0


def test_openai_translation_uses_chatgpt_subscription_when_oauth_is_active(monkeypatch):
    from src import card_synthesis as cs

    calls = []
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.resolve_live_auth",
        lambda provider: _oauth_resolution(provider, "local:7"),
    )
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.live_openai_client",
        lambda: (_ for _ in ()).throw(AssertionError("API-key client must not be built")),
    )
    monkeypatch.setattr(
        "src.auth_drivers.subscription_structured_output.run_subscription_structured_output",
        lambda **kwargs: calls.append(kwargs) or {"conclusion": "結論"},
    )

    result = cs._translate_openai(
        "gpt-6-luna",
        "system",
        '{"conclusion":"view"}',
        {"type": "object"},
        "Traditional Chinese",
        effort="medium",
        model_timeout_s=322,
    )

    assert result == {"conclusion": "結論"}
    assert calls[0]["auth_mode"] == "chatgpt_oauth"
    assert calls[0]["output_name"] == "emit_translation"
    assert calls[0]["effort"] == "medium"
    assert calls[0]["timeout_s"] == 322.0


def test_anthropic_synthesis_uses_claude_subscription_when_oauth_is_active(monkeypatch):
    from src import card_synthesis as cs

    calls = []
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.resolve_live_auth",
        lambda provider: _oauth_resolution(provider, "local:2"),
    )
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.live_anthropic_client",
        lambda: (_ for _ in ()).throw(AssertionError("API-key client must not be built")),
    )
    monkeypatch.setattr(
        "src.auth_drivers.subscription_structured_output.run_subscription_structured_output",
        lambda **kwargs: calls.append(kwargs) or _synth().model_dump(),
    )

    result, meta = cs._synthesize_anthropic(
        _packet(), "claude-sonnet-5-5", effort="low", model_timeout_s=323
    )

    assert result == _synth()
    assert meta == {"effort": "low"}
    assert calls[0]["provider"] == "anthropic"
    assert calls[0]["auth_mode"] == "claude_code_oauth"
    assert calls[0]["credential_id"] == "local:2"
    assert calls[0]["output_name"] == "emit_result_card"
    assert "emit_result_card tool" not in calls[0]["system"]
    assert "JSON" in calls[0]["system"]
    assert "StructuredOutput" in calls[0]["system"] and "do not call tools" not in calls[0]["system"].lower()
    assert calls[0]["timeout_s"] == 323.0


def test_anthropic_translation_uses_claude_subscription_when_oauth_is_active(monkeypatch):
    from src import card_synthesis as cs

    calls = []
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.resolve_live_auth",
        lambda provider: _oauth_resolution(provider, "local:2"),
    )
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.live_anthropic_client",
        lambda: (_ for _ in ()).throw(AssertionError("API-key client must not be built")),
    )
    monkeypatch.setattr(
        "src.auth_drivers.subscription_structured_output.run_subscription_structured_output",
        lambda **kwargs: calls.append(kwargs) or {"conclusion": "結論"},
    )

    result = cs._translate_anthropic(
        "claude-sonnet-5-5",
        "Respond ONLY via the emit_translation tool.",
        '{"conclusion":"view"}',
        {"type": "object"},
        "Traditional Chinese",
        effort="medium",
        model_timeout_s=324,
        subscription_system="Return ONLY one JSON object matching the schema.",
    )

    assert result == {"conclusion": "結論"}
    assert calls[0]["auth_mode"] == "claude_code_oauth"
    assert calls[0]["output_name"] == "emit_translation"
    assert "emit_translation tool" not in calls[0]["system"]
    assert "JSON" in calls[0]["system"]
    assert calls[0]["timeout_s"] == 324.0


@pytest.mark.parametrize("seam", ["synthesis", "translation"])
def test_unregistered_oauth_fixed_tasks_fail_before_subscription_dispatch(
    monkeypatch, seam
):
    from src import card_synthesis as cs

    calls = []
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.resolve_live_auth",
        lambda provider: _oauth_resolution(provider, "local:51"),
    )
    monkeypatch.setattr(
        "src.auth_drivers.subscription_structured_output.run_subscription_structured_output",
        lambda **kwargs: calls.append(kwargs) or {},
    )

    with pytest.raises(ValueError) as exc:
        if seam == "synthesis":
            cs._synthesize_anthropic(
                _packet(), "claude-fixture-unlisted-1", effort="low", model_timeout_s=45
            )
        else:
            cs._translate_anthropic(
                "claude-fixture-unlisted-1",
                "Use emit_translation exactly once.",
                "translate",
                {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {"translated_text": {"type": "string"}},
                    "required": ["translated_text"],
                },
                "zh-Hant",
                effort="low",
                model_timeout_s=45,
            )

    assert exc.value.args[0] == {"code": "model_not_in_registry", "field": "model"}
    assert calls == []


@pytest.mark.parametrize(
    ("provider", "invoke"),
    [
        (
            "openai",
            lambda cs: cs._synthesize_openai(
                _packet(), "gpt-6-luna", effort="high", model_timeout_s=900
            ),
        ),
        (
            "openai",
            lambda cs: cs._translate_openai(
                "gpt-6-luna",
                "system",
                '{"conclusion":"view"}',
                {"type": "object"},
                "Traditional Chinese",
                effort="high",
                model_timeout_s=900,
            ),
        ),
        (
            "anthropic",
            lambda cs: cs._synthesize_anthropic(
                _packet(), "claude-sonnet-5-5", effort="high", model_timeout_s=900
            ),
        ),
        (
            "anthropic",
            lambda cs: cs._translate_anthropic(
                "claude-sonnet-5-5",
                "system",
                '{"conclusion":"view"}',
                {"type": "object"},
                "Traditional Chinese",
                effort="high",
                model_timeout_s=900,
            ),
        ),
    ],
)
def test_subscription_effort_errors_never_retry_with_default(
    monkeypatch,
    provider,
    invoke,
):
    from src import card_synthesis as cs
    from src.auth_drivers.subscription_structured_output import (
        SubscriptionStructuredOutputError,
    )

    calls = []
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.resolve_live_auth",
        lambda selected_provider: _oauth_resolution(
            selected_provider,
            "local:7" if selected_provider == "openai" else "local:2",
        ),
    )

    def fail(**kwargs):
        calls.append(kwargs)
        raise SubscriptionStructuredOutputError(
            "provider_call_failed",
            "Provider rejected the selected effort parameter.",
        )

    monkeypatch.setattr(
        "src.auth_drivers.subscription_structured_output.run_subscription_structured_output",
        fail,
    )

    with pytest.raises(SubscriptionStructuredOutputError):
        invoke(cs)

    assert [call["provider"] for call in calls] == [provider]
    assert calls[0]["effort"] == "high"


@pytest.mark.parametrize(
    "invoke",
    [
        lambda cs: cs._synthesize_openai(
            _packet(), "gpt-6-luna", effort="high", model_timeout_s=900,
        ),
        lambda cs: cs._synthesize_anthropic(
            _packet(), "claude-opus-5-5", effort="high", model_timeout_s=900,
        ),
        lambda cs: cs._translate_openai(
            "gpt-6-luna", "system", '{"conclusion":"view"}',
            {"type": "object"}, "Traditional Chinese", effort="medium", model_timeout_s=900,
        ),
        lambda cs: cs._translate_anthropic(
            "claude-opus-5-5", "system", '{"conclusion":"view"}',
            {"type": "object"}, "Traditional Chinese", effort="medium", model_timeout_s=900,
        ),
    ],
)
def test_task_provider_effort_rejection_is_not_retried_with_default(monkeypatch, invoke):
    from src import card_synthesis as cs

    efforts = []

    def reject_effort(**kwargs):
        efforts.append(kwargs["effort"])
        raise RuntimeError("provider rejected reasoning effort")

    monkeypatch.setattr(cs, "_subscription_structured_output_if_active", reject_effort)

    with pytest.raises(RuntimeError, match="provider rejected reasoning effort"):
        invoke(cs)

    assert efforts in (["high"], ["medium"])
    assert "default" not in efforts


@pytest.mark.parametrize(
    ("provider", "model"),
    [("openai", "gpt-6-luna"), ("anthropic", "claude-opus-5-5")],
)
def test_synthesis_rejects_unsaved_provider_override(monkeypatch, provider, model):
    from src import card_synthesis as cs
    from src.model_routing import TaskRoute

    monkeypatch.setattr(
        cs,
        "task_route",
        lambda task: TaskRoute(
            task="card_synthesis", provider="anthropic" if provider == "openai" else "openai",
            model="claude-opus-5-5" if provider == "openai" else "gpt-6-astra",
            effort="xhigh", source="db",
        ),
    )
    calls = []

    def synthesize(packet, selected_model, effort, *, model_timeout_s, **kwargs):
        calls.append((selected_model, effort))
        return _synth(), {"effort": effort}

    monkeypatch.setattr(
        cs,
        "_synthesize_openai" if provider == "openai" else "_synthesize_anthropic",
        synthesize,
    )

    with pytest.raises(ValueError, match="model_route_mismatch"):
        cs.synthesize_card(
            _packet(), now_iso="2026-08-27T00:00:00Z", provider=provider,
            model=model, model_timeout_s=900,
        )
    assert not calls


@pytest.mark.parametrize(
    ("provider", "model"),
    [("openai", "gpt-6-luna"), ("anthropic", "claude-opus-5-5")],
)
@pytest.mark.parametrize("seam", ["translate_text", "translate_card"])
def test_translation_rejects_unsaved_provider_override(
    monkeypatch, provider, model, seam
):
    from src import card_synthesis as cs
    from src.model_routing import TaskRoute

    monkeypatch.setattr(
        cs,
        "task_route",
        lambda task: TaskRoute(
            task="card_translation", provider="anthropic" if provider == "openai" else "openai",
            model="claude-opus-5-5" if provider == "openai" else "gpt-6-astra",
            effort="xhigh", source="db",
        ),
    )
    monkeypatch.setattr(
        cs,
        "translation_harness",
        lambda selected_provider, selected_model=None: "fake",
    )
    calls = []

    def translate(selected_model, system, user, schema, target, effort, **kwargs):
        calls.append((selected_model, effort))
        return (
            {"translated_text": "translated"}
            if seam == "translate_text"
            else {"conclusion": "translated"}
        )

    monkeypatch.setattr(
        cs,
        "_translate_openai" if provider == "openai" else "_translate_anthropic",
        translate,
    )

    with pytest.raises(ValueError, match="model_route_mismatch"):
        _invoke_fixed_task_seam(cs, seam, provider=provider)
    assert not calls


def _invoke_fixed_task_seam(cs, seam, *, provider=None):
    if seam == "synthesize_card":
        return cs.synthesize_card(
            _packet(), now_iso="2026-08-28T00:00:00Z", model_timeout_s=900,
            **({"provider": provider} if provider is not None else {}),
        )
    if seam == "translate_text":
        return cs.translate_text(
            "source", lang="zh-Hant", model_timeout_s=900, provider=provider,
        )
    return cs.translate_card(
        ResultCard(
            ticker="AAPL", analysis_time="2026-08-28T00:00:00Z",
            conclusion="source", confidence_level="low",
            traceability=Traceability(),
        ).model_dump(),
        lang="zh-Hant",
        model_timeout_s=900, provider=provider,
    )


@pytest.mark.parametrize("seam", ["synthesize_card", "translate_text", "translate_card"])
@pytest.mark.parametrize(
    ("provider", "model", "effort", "detail"),
    [
        ("openai", "gpt-6-luna", "", {"code": "effort_required", "field": "effort"}),
        ("openai", "gpt-6-luna", "default", {"code": "effort_required", "field": "effort"}),
        ("openai", "gpt-6-luna", "none", {"code": "effort_required", "field": "effort"}),
        ("openai", "gpt-6-luna", "future", {"code": "effort_not_supported", "field": "effort"}),
        ("openai", "claude-opus-5-5", "high", {"code": "effort_not_supported", "field": "effort"}),
        ("openai", "gpt-fixture-unlisted-20-2026-08-01", "high", {"code": "model_not_in_registry", "field": "model"}),
    ],
)
def test_fixed_task_seams_reject_invalid_effective_routes_before_provider_dispatch(
    monkeypatch, seam, provider, model, effort, detail
):
    from src import card_synthesis as cs
    from src.model_routing import TaskRoute

    task = "card_synthesis" if seam == "synthesize_card" else "card_translation"
    monkeypatch.setattr(
        cs,
        "task_route",
        lambda _task: TaskRoute(
            task=task, provider=provider, model=model, effort=effort, source="db",
        ),
    )
    provider_calls = []
    monkeypatch.setattr(cs, "_synthesize_openai", lambda *a, **k: provider_calls.append((a, k)))
    monkeypatch.setattr(cs, "_synthesize_anthropic", lambda *a, **k: provider_calls.append((a, k)))
    monkeypatch.setattr(cs, "_translate_openai", lambda *a, **k: provider_calls.append((a, k)))
    monkeypatch.setattr(cs, "_translate_anthropic", lambda *a, **k: provider_calls.append((a, k)))
    monkeypatch.setattr(
        cs,
        "translation_harness",
        lambda _provider, _model=None: "fake",
    )

    with pytest.raises(ValueError) as exc:
        _invoke_fixed_task_seam(cs, seam, provider=provider)

    assert exc.value.args == (detail,)
    assert provider_calls == []


@pytest.mark.parametrize("seam", ["synthesize_card", "translate_text", "translate_card"])
@pytest.mark.parametrize("model", ["gpt-6-luna", "gpt-6-astra"])
def test_fixed_task_dispatches_selected_registered_route(
    monkeypatch, seam, model, configured_cards
):
    from src import card_synthesis as cs
    from src.model_routing import TaskRoute

    task = "card_synthesis" if seam == "synthesize_card" else "card_translation"
    monkeypatch.setattr(
        cs,
        "task_route",
        lambda _task: TaskRoute(
            task=task, provider="openai", model=model, effort="high", source="db",
        ),
    )
    calls = []

    def synthesize(_packet_value, selected_model, effort, **_kwargs):
        calls.append((selected_model, effort))
        return _synth(), {"effort": effort}

    def translate(selected_model, _system, _user, _schema, _target, effort, **_kwargs):
        calls.append((selected_model, effort))
        return {"translated_text": "translated"} if seam == "translate_text" else {
            "conclusion": "translated",
        }

    monkeypatch.setattr(cs, "_synthesize_openai", synthesize)
    monkeypatch.setattr(cs, "_translate_openai", translate)
    monkeypatch.setattr(
        cs,
        "translation_harness",
        lambda _provider, _model=None: "fake",
    )

    _invoke_fixed_task_seam(cs, seam, provider="openai")

    assert calls == [(model, "high")]


@pytest.mark.parametrize("model", ["gpt-6.1-terra", "gpt-6-astra", "gpt-6.1-sol", "gpt-6-luna"])
def test_openai_api_key_synthesis_preserves_schema_on_responses(monkeypatch, model):
    from types import SimpleNamespace

    from src import card_synthesis as cs
    from src.auth_drivers.live_resolver import LiveAuthResolution

    response = SimpleNamespace(
        model=model, status="completed", error=None,
        output=[
            SimpleNamespace(
                type="function_call", name="emit_result_card", status="completed",
                arguments=_synth().model_dump_json(exclude_none=True),
            )
        ]
    )
    client = MagicMock()
    bounded = MagicMock()
    bounded.responses.create.return_value = response
    client.with_options.return_value = bounded
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.resolve_live_auth",
        lambda provider: LiveAuthResolution(provider, "db_api_key", "local:3"),
    )
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.live_openai_client",
        lambda: client,
    )
    monkeypatch.setattr(
        "src.auth_drivers.subscription_structured_output.run_subscription_structured_output",
        lambda **kwargs: (_ for _ in ()).throw(
            AssertionError("API-key route must not call the subscription adapter")
        ),
    )

    result, meta = cs._synthesize_openai(
        _packet(), model, effort="high", model_timeout_s=456
    )

    assert result == _synth() and meta == {"effort": "high"}
    client.with_options.assert_called_once_with(timeout=456, max_retries=0)
    kwargs = bounded.responses.create.call_args.kwargs
    assert kwargs["model"] == model
    bounded.chat.completions.create.assert_not_called()
    assert kwargs["reasoning"] == {"effort": "high"}
    assert kwargs["max_output_tokens"] == 8192
    assert kwargs["tools"][0]["parameters"] == cs._CARD_TOOL_SCHEMA
    assert kwargs["tool_choice"] == {
        "type": "function", "name": "emit_result_card",
    }


@pytest.mark.parametrize("model", ["claude-opus-5-5", "claude-fable-5-2"])
def test_anthropic_api_key_synthesis_keeps_existing_messages_shape(monkeypatch, model):
    from types import SimpleNamespace

    from src import card_synthesis as cs
    from src.auth_drivers.live_resolver import LiveAuthResolution

    response = SimpleNamespace(
        stop_reason="tool_use",
        content=[
            SimpleNamespace(
                type="tool_use",
                name="emit_result_card",
                input=_synth().model_dump(),
            )
        ],
    )
    client = MagicMock()
    bounded = MagicMock()
    bounded.messages.create.return_value = response
    client.with_options.return_value = bounded
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.resolve_live_auth",
        lambda provider: LiveAuthResolution(provider, "db_api_key", "local:4"),
    )
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.live_anthropic_client",
        lambda: client,
    )
    monkeypatch.setattr(
        "src.auth_drivers.subscription_structured_output.run_subscription_structured_output",
        lambda **kwargs: (_ for _ in ()).throw(
            AssertionError("API-key route must not call the subscription adapter")
        ),
    )

    result, meta = cs._synthesize_anthropic(
        _packet(), model, effort="high", model_timeout_s=457
    )

    assert result == _synth() and meta == {"effort": "high"}
    client.with_options.assert_called_once_with(timeout=457, max_retries=0)
    kwargs = bounded.messages.create.call_args.kwargs
    assert kwargs["model"] == model
    assert kwargs["max_tokens"] == 8192
    assert kwargs["output_config"] == {"effort": "high"}
    assert len(kwargs["tools"]) == 1
    assert kwargs["tools"][0]["name"] == "emit_result_card"
    assert kwargs["tools"][0]["input_schema"] == cs._CARD_TOOL_SCHEMA
    assert kwargs["tool_choice"] == {"type": "auto"}
    assert kwargs["tools"][0]["strict"] is True


@pytest.mark.parametrize("seam", ["synthesis", "translation"])
def test_fable_5_2_api_key_fixed_tasks_use_auto_with_one_strict_tool(
    monkeypatch, seam
):
    from types import SimpleNamespace

    from src import card_synthesis as cs
    from src.auth_drivers.live_resolver import LiveAuthResolution

    name = "emit_result_card" if seam == "synthesis" else "emit_translation"
    payload = _synth().model_dump() if seam == "synthesis" else {
        "translated_text": "譯文"
    }
    response = SimpleNamespace(
        stop_reason="tool_use",
        content=[SimpleNamespace(type="tool_use", name=name, input=payload)],
    )
    bounded = MagicMock()
    bounded.messages.create.return_value = response
    client = MagicMock()
    client.with_options.return_value = bounded
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.resolve_live_auth",
        lambda provider: LiveAuthResolution(provider, "db_api_key", "local:51"),
    )
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.live_anthropic_client", lambda: client
    )
    monkeypatch.setattr(
        "src.auth_drivers.subscription_structured_output.run_subscription_structured_output",
        lambda **kwargs: (_ for _ in ()).throw(
            AssertionError("API-key route must not call the subscription adapter")
        ),
    )

    if seam == "synthesis":
        result, _meta = cs._synthesize_anthropic(
            _packet(), "claude-fable-5-2", effort="low", model_timeout_s=45
        )
        assert result == _synth()
    else:
        result = cs._translate_anthropic(
            "claude-fable-5-2",
            "Call emit_translation exactly once.",
            "translate",
            {
                "type": "object",
                "additionalProperties": False,
                "properties": {"translated_text": {"type": "string"}},
                "required": ["translated_text"],
            },
            "zh-Hant",
            effort="low",
            model_timeout_s=45,
        )
        assert result == payload

    assert bounded.messages.create.call_count == 1
    kwargs = bounded.messages.create.call_args.kwargs
    assert kwargs["tool_choice"] == {"type": "auto"}
    assert len(kwargs["tools"]) == 1
    assert kwargs["tools"][0]["name"] == name
    assert kwargs["tools"][0]["strict"] is True


@pytest.mark.parametrize("seam", ("synthesis", "translation"))
def test_fable_5_2_text_only_response_is_an_explicit_failure(monkeypatch, seam):
    from types import SimpleNamespace

    from src import card_synthesis as cs
    from src.auth_drivers.live_resolver import LiveAuthResolution

    bounded = MagicMock()
    bounded.messages.create.return_value = SimpleNamespace(
        stop_reason="end_turn",
        content=[SimpleNamespace(type="text", text="plain text is not accepted")],
    )
    client = MagicMock()
    client.with_options.return_value = bounded
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.resolve_live_auth",
        lambda provider: LiveAuthResolution(provider, "db_api_key", "local:51"),
    )
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.live_anthropic_client", lambda: client
    )

    expected_tool = "emit_result_card" if seam == "synthesis" else "emit_translation"
    with pytest.raises(RuntimeError, match=f"did not return (?:the )?{expected_tool}"):
        if seam == "synthesis":
            cs._synthesize_anthropic(
                _packet(), "claude-fable-5-2", effort="low", model_timeout_s=45
            )
        else:
            cs._translate_anthropic(
                "claude-fable-5-2",
                "Call emit_translation exactly once.",
                "translate",
                {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {"translated_text": {"type": "string"}},
                    "required": ["translated_text"],
                },
                "zh-Hant",
                effort="low",
                model_timeout_s=45,
            )

    assert bounded.messages.create.call_count == 1


def test_openai_api_timeout_uses_one_attempt(monkeypatch):
    import httpx
    from openai import OpenAI

    from src import card_synthesis as cs
    from src.auth_drivers.live_resolver import LiveAuthResolution

    attempts = []

    def timeout(request):
        attempts.append(request)
        raise httpx.ReadTimeout("timed out", request=request)

    client = OpenAI(
        api_key="sk-test",
        base_url="https://openai.invalid/v1",
        http_client=httpx.Client(transport=httpx.MockTransport(timeout)),
    )
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.resolve_live_auth",
        lambda provider: LiveAuthResolution(provider, "env_fallback"),
    )
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.live_openai_client", lambda: client
    )

    try:
        with pytest.raises(cs.ModelExecutionTimeout):
            cs._synthesize_openai(
                _packet(), "gpt-6-luna", effort="high", model_timeout_s=0.01
            )
    finally:
        client.close()

    assert len(attempts) == 1


def test_anthropic_api_timeout_uses_one_attempt(monkeypatch):
    import httpx2
    from anthropic import Anthropic

    from src import card_synthesis as cs
    from src.auth_drivers.live_resolver import LiveAuthResolution

    attempts = []

    def timeout(request):
        attempts.append(request)
        raise httpx2.ReadTimeout("timed out", request=request)

    client = Anthropic(
        api_key="test-key",
        base_url="https://anthropic.invalid",
        http_client=httpx2.Client(transport=httpx2.MockTransport(timeout)),
    )
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.resolve_live_auth",
        lambda provider: LiveAuthResolution(provider, "env_fallback"),
    )
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.live_anthropic_client", lambda: client
    )

    try:
        with pytest.raises(cs.ModelExecutionTimeout):
            cs._synthesize_anthropic(
                _packet(), "claude-opus-5-5", effort="high", model_timeout_s=0.01
            )
    finally:
        client.close()

    assert len(attempts) == 1


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
def test_subscription_sdk_timeout_cause_is_typed(monkeypatch, provider):
    import httpx
    import httpx2
    import openai
    import anthropic

    from src import card_synthesis as cs
    from src.auth_drivers.subscription_structured_output import (
        SubscriptionStructuredOutputError,
    )

    credential_id = "local:7" if provider == "openai" else "local:2"
    timeout_type = openai.APITimeoutError if provider == "openai" else anthropic.APITimeoutError
    request_type = httpx.Request if provider == "openai" else httpx2.Request
    monkeypatch.setattr(
        "src.auth_drivers.live_resolver.resolve_live_auth",
        lambda selected: _oauth_resolution(selected, credential_id),
    )

    def fail(**kwargs):
        try:
            raise timeout_type(request=request_type("POST", "https://provider.invalid"))
        except timeout_type as exc:
            raise SubscriptionStructuredOutputError(
                "provider_call_failed", "provider timed out"
            ) from exc

    monkeypatch.setattr(
        "src.auth_drivers.subscription_structured_output.run_subscription_structured_output",
        fail,
    )

    with pytest.raises(cs.ModelExecutionTimeout) as caught:
        cs._subscription_structured_output_if_active(
            provider=provider,
            model="gpt-6-luna" if provider == "openai" else "claude-sonnet-5-5",
            system="system",
            user="user",
            output_name="emit_result_card",
            output_description="Emit a card",
            schema={"type": "object"},
            effort="high",
            model_timeout_s=123,
        )

    assert caught.value.effective_seconds == 123.0


def test_shared_text_translation_has_no_legacy_16000_character_boundary(monkeypatch, configured_cards):
    from src import card_synthesis as cs
    from src.model_routing import TaskRoute

    source = "s" * 16_001
    translated = "t" * 16_001
    monkeypatch.setattr(
        cs,
        "task_route",
        lambda _task: TaskRoute(
            task="card_translation",
            provider="openai",
            model="gpt-6-luna",
            effort="medium",
            source="db",
        ),
    )
    monkeypatch.setattr(
        cs,
        "_translate_openai",
        lambda *_args, **_kwargs: {"translated_text": translated},
    )
    monkeypatch.setattr(
        cs,
        "translation_harness",
        lambda _provider, _model=None: "fake",
    )

    result = cs.translate_text(source, lang="zh-Hant", model_timeout_s=30.0)

    assert result["translated_text"] == translated


def test_unregistered_text_translation_rejects_before_dispatch(monkeypatch):
    from src import card_synthesis as cs
    from src.model_routing import TaskRoute

    monkeypatch.setattr(
        cs,
        "task_route",
        lambda _task: TaskRoute(
            task="card_translation",
            provider="openai",
            model="gpt-fixture-unlisted-23",
            effort="medium",
            source="db",
        ),
    )
    monkeypatch.setattr(
        cs,
        "_translate_openai",
        lambda *_args, **_kwargs: pytest.fail("retired model dispatched"),
    )

    with pytest.raises(cs.CardExecutionAdmissionError) as caught:
        cs.translate_text("source", lang="zh-Hant", model_timeout_s=30.0)
    assert caught.value.detail == {"code": "model_not_in_registry", "field": "model"}
