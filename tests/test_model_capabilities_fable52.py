from types import SimpleNamespace

import pytest

from src.model_capabilities import capability_for, model_auth_admission_detail


@pytest.mark.parametrize('mode', ['api_key', 'claude_code_oauth'])
def test_fable52_card_admission_without_auth_hint(monkeypatch, mode):
    from src import card_execution
    from src.model_routing import TaskRoute

    def capture(_provider):
        return SimpleNamespace(auth_mode=mode)
    monkeypatch.setattr(card_execution, 'capture_runtime_auth', capture)
    result = card_execution.capture_card_execution('card_synthesis', TaskRoute(
        task='card_synthesis', provider='anthropic', model='claude-fable-5-2', effort='high', source='db'))
    assert result.receipt.model == 'claude-fable-5-2'
    assert result.receipt.auth_mode == mode
    assert model_auth_admission_detail(result.model, mode) is None


def test_fable52_settings_model_test_reaches_selected_model(monkeypatch):
    from src.api.routes import config_routes

    def fake_test(provider, model, **kwargs):
        return SimpleNamespace(model_dump=lambda: {'provider': provider, 'model': model})
    monkeypatch.setattr(config_routes, '_credential_store', lambda store: store)
    monkeypatch.setattr(config_routes, 'test_model', fake_test)
    result = config_routes.run_provider_model_test(config_routes.ModelTestRequest(
        provider='anthropic', model='claude-fable-5-2', effort='high'), store=object())
    assert result == {'provider': 'anthropic', 'model': 'claude-fable-5-2'}


def test_opus55_also_requires_append_only_history():
    cap = capability_for("claude-opus-5-5")
    assert not cap.supports_client_compaction
    assert "append-only" in cap.notes
    assert cap.verified_at == "2026-11-13"
