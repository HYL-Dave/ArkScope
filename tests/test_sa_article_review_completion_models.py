"""New trial pairs use exact registry capabilities, not fallback identities."""

import pytest
import json

from src.model_capabilities import capability_for
from src.model_routing import task_route_admission_detail
from tools.dev.sa_review_trial.contracts import MATRIX


@pytest.mark.parametrize("model,provider,adapter,effort", [
    ("gpt-6.1-terra", "openai", "openai_api", "medium"),
    ("gpt-6.1-terra", "openai", "chatgpt", "medium"),
    ("claude-opus-5-5", "anthropic", "anthropic_api", "high"),
    ("claude-opus-5-5", "anthropic", "claude", "high"),
])
def test_new_model_pairs_are_explicitly_admitted(model, provider, adapter, effort):
    assert (model, effort, adapter) in MATRIX
    cap = capability_for(model)
    assert cap.id == model and cap.provider == provider and effort in cap.effort_options
    assert not task_route_admission_detail(provider, model, effort, task="sa_article_classification")
    if model == "gpt-6.1-terra":
        assert cap.cost_tier == "medium" and cap.max_output == 128000
        assert cap.exact_model_id
        assert {"api_key", "chatgpt_oauth"} <= set(cap.account_catalog_auth_modes)


def test_trial_matrix_is_twelve_exact_pairs():
    assert len(MATRIX) == 12


def test_explicit_new_four_synthetic_scope_is_exact(tmp_path):
    from tests.test_sa_article_review_trial_entry import setup_trial
    from tools.dev.sa_review_trial.contracts import TrialAuthorization
    _, _, auth, _, _, _ = setup_trial(tmp_path, phase="real")
    raw = auth.model_dump(mode="json")
    raw.update(phase="synthetic", row_approval_references={})
    rows = []
    seen = set()
    for row in raw["rows"]:
        pair = row["receipt"]["pairing"]
        if pair["adapter"] in seen:
            continue
        seen.add(pair["adapter"])
        pair["model"] = "gpt-6.1-terra" if pair["provider"] == "openai" else "claude-opus-5-5"
        row["receipt"]["limits"]["max_budget_usd"] = None
        row["claude_price_basis"] = None
        rows.append(row)
    raw["rows"] = rows
    raw["synthetic_pairings"] = [[r["receipt"]["pairing"][k] for k in ("model", "effort", "adapter")]
                                 for r in rows]
    assert len(TrialAuthorization.model_validate_json(json.dumps(raw)).rows) == 4
    raw["synthetic_pairings"].pop()
    with pytest.raises(ValueError, match="trial_scope_invalid"):
        TrialAuthorization.model_validate_json(json.dumps(raw))
