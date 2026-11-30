"""Unsigned real-trial planning uses fabricated prepared inputs, never stores."""

from copy import deepcopy
import importlib
import json
import socket
import sqlite3
import sys

import pytest

from src.sa.article_review_assets import ReviewAssets, resolve_review_root
from tests.test_sa_article_review_decisions import packet_for
from tests.test_sa_article_review_dossiers import make_article, prepare


def api():
    name = "tools.dev.sa_review_trial.real_draft"
    assert importlib.util.find_spec(name), "missing unsigned real-trial planner"
    return importlib.import_module(name)


def sample(tmp_path):
    from tools.dev.sa_review_trial.real_inputs import PreparedRealInput, RealCase

    assets = ReviewAssets(resolve_review_root(profile_id="fixture", override=tmp_path / "assets"), "fixture")
    article = make_article(0)
    return PreparedRealInput(cases=(RealCase(id="case1", packet=packet_for((article,), event=False)),),
        images=(prepare(article, assets),), assets_root=str(assets.root), profile_id="fixture")


def arguments(tmp_path):
    return dict(prepared=sample(tmp_path),
        accounts={adapter: dict(id=i, alias="private-test-name") for i, adapter in enumerate(
            ("openai_api", "anthropic_api", "chatgpt", "claude"), 101)},
        limits=dict(max_context_bytes=256000, max_images=12, max_image_bytes=1024 * 1024,
            max_pixels_per_image=262144, max_output_bytes=104857600, max_output_tokens=128000),
        created_at="2026-10-30T00:00:00+00:00", expires_at="2026-10-31T15:49:31+00:00",
        expected_counts=dict(cases=1, articles=1, units=1))


def test_real_draft_uses_actual_counts_and_independent_2e_plus_r(tmp_path, monkeypatch):
    module = api()
    from tools.dev.sa_review_trial import controller
    from tools.dev.sa_review_trial.contracts import MATRIX
    from tools.dev.sa_review_trial.draft import planning_budget

    def forbidden(*args, **kwargs):
        pytest.fail("unsigned planner resolved credentials or issued authority")
    monkeypatch.setattr(controller, "issue", forbidden)
    monkeypatch.setattr(controller, "resolve_pair", forbidden)
    args = arguments(tmp_path)
    result = module.make_real_draft(**args)
    assert result["phase"] == "real"
    assert result["status"] == "unsigned_draft" and result["issuable"] is False
    assert all(result[key] is None for key in ("approval_reference", "authorization_id", "ledger_instance_id"))
    assert {tuple(row["pairing"][key] for key in ("model", "effort", "adapter"))
            for row in result["rows"]} == MATRIX
    assert result["inventory"]["cases"] == result["inventory"]["articles"] == result["inventory"]["units"] == 1
    assert result["planned_calls_per_row"] == 2
    assert result["planned_calls_total"] == 24
    estimate_input = 2 * (256000 + 12 * 4096)
    for row in result["rows"]:
        pair, budget = row["pairing"], row["budget"]
        previous, usd = planning_budget(pair["model"], pair["adapter"])
        assert budget["reservation"] == previous["reservation"]
        assert budget["estimated_input_tokens"] == estimate_input
        assert budget["estimated_output_tokens"] == 2 * 128000
        assert budget["input_tokens"] == 2 * estimate_input + budget["reservation"]["input_tokens"]
        assert budget["output_tokens"] == 2 * 2 * 128000 + budget["reservation"]["output_tokens"]
        assert budget["usd_estimate"] is None
        assert row["max_budget_usd"] == usd
        assert row["approval_reference"] is None
        assert row["auth_metadata"]["status"] == "unconfirmed"
        assert row["request_sha256"] is None
        assert row["generation_sha256"] is None
    assert "private-test-name" not in module.summary(result)
    assert "unsigned" in module.summary(result)
    assert "unknown" in module.summary(result)
    assert "actual validated A" in module.summary(result)


@pytest.mark.parametrize("key,value", [("cases", 20), ("articles", 43), ("units", 37)])
def test_real_draft_recounts_declared_inventory_before_freeze(tmp_path, key, value):
    module = api()
    args = arguments(tmp_path)
    args["expected_counts"][key] = value
    with pytest.raises(ValueError, match="trial_real_inventory_changed"):
        module.make_real_draft(**args)


@pytest.mark.parametrize("key,value", [("max_images", 13), ("max_images", -1),
    ("max_context_bytes", 0), ("max_output_tokens", 128001), ("max_output_bytes", 0),
    ("max_image_bytes", 0), ("max_budget_usd", 100.0)])
def test_real_draft_requires_explicit_supported_request_limits(tmp_path, key, value):
    module = api()
    args = arguments(tmp_path)
    args["limits"][key] = value
    with pytest.raises(ValueError, match="trial_real_limits_invalid"):
        module.make_real_draft(**args)


@pytest.mark.parametrize("field,value", [
    ("expires_at", "2026-10-30T00:00:00+00:00"),
    ("expires_at", "2026-10-31T15:49:31"),
    ("created_at", "invalid"),
])
def test_real_draft_rejects_invalid_expiry_without_io(tmp_path, field, value):
    module = api()
    args = arguments(tmp_path)
    args[field] = value
    with pytest.raises(ValueError, match="trial_draft_expiry_invalid"):
        module.make_real_draft(**args)


def test_real_draft_has_no_account_secret_or_extra_pair_acceptance(tmp_path):
    module = api()
    args = arguments(tmp_path)
    for change in ("secret", "extra_pair", "missing"):
        candidate = deepcopy(args)
        if change == "secret":
            candidate["accounts"]["anthropic_api"]["secret"] = "DO_NOT_RECORD"
        elif change == "extra_pair":
            candidate["accounts"]["other"] = dict(id=5, alias="name")
        else:
            candidate["accounts"].pop("claude")
        with pytest.raises(ValueError, match="trial_draft_accounts_invalid"):
            module.make_real_draft(**candidate)


def test_real_draft_freezes_source_and_request_bounds_without_claiming_b_measurement(tmp_path):
    module = api()
    args = arguments(tmp_path)
    first = module.make_real_draft(**args)
    second = module.make_real_draft(**args)
    assert first == second
    assert first["prepared_input_sha256"]
    assert first["input_templates"]
    args["limits"]["max_context_bytes"] += 1
    changed = module.make_real_draft(**args)
    assert changed["rows"][0]["budget"]["input_tokens"] == first["rows"][0]["budget"]["input_tokens"] + 4
    assert first["request_hash_status"] == "wait_for_actual_validated_A_and_bound_route"
    assert "conservative" in first["rows"][0]["budget"]["estimate_source"].lower()
    assert json.loads(json.dumps(first, allow_nan=False)) == first


@pytest.mark.parametrize("expiry,allowed", [
    ("2026-10-31T15:49:31+00:00", True),
    ("2026-10-31T23:49:31+08:00", True),
    ("2026-11-02T13:00:00+00:00", True),
    ("2026-11-02T21:00:00+08:00", True),
    ("2026-11-03T13:00:00+00:00", True),
    ("2026-11-03T13:00:01+00:00", True),
    ("2026-11-04T13:00:00+00:00", True),
    ("2026-11-04T21:00:00+08:00", True),
    ("2026-11-04T13:00:01+00:00", False),
])
def test_real_draft_never_extends_current_user_deadline(expiry, allowed):
    module = api()
    if allowed:
        module._expiry("2026-10-30T00:00:00+00:00", expiry)
    else:
        with pytest.raises(ValueError, match="trial_draft_expiry_invalid"):
            module._expiry("2026-10-30T00:00:00+00:00", expiry)


def test_extended_deadline_builds_only_a_new_unsigned_draft(tmp_path):
    module = api()
    args = arguments(tmp_path)
    old = module.make_real_draft(**args)
    original = deepcopy(old)
    args["expires_at"] = "2026-11-02T13:00:00+00:00"
    new = module.make_real_draft(**args)
    assert old == original
    assert old["proposed_expires_at"] == "2026-10-31T15:49:31+00:00"
    assert new["proposed_expires_at"] == args["expires_at"]
    assert new["status"] == "unsigned_draft" and new["issuable"] is False
    assert all(new[key] is None for key in ("approval_reference", "authorization_id", "ledger_instance_id"))
    assert all(row["approval_reference"] is None for row in new["rows"])
    assert new["input_templates"] == old["input_templates"]
    assert new["rows"] == old["rows"]


def test_real_draft_import_and_planning_never_open_source_or_acquire_assets(tmp_path, monkeypatch):
    api()
    args = arguments(tmp_path)
    from src import model_credentials
    from src.auth_drivers import token_store
    from src.sa import article_review_evidence, article_review_images
    from tools.dev.sa_review_trial import controller, real_inputs

    def forbidden(*args, **kwargs):
        pytest.fail("unsigned real draft crossed an I/O or authority boundary")

    for owner, attribute in ((sqlite3, "connect"), (socket.socket, "connect"),
            (socket, "create_connection"), (model_credentials.CredentialStore, "__init__"),
            (token_store, "get_token_store"), (controller, "issue"),
            (controller, "resolve_pair"), (article_review_evidence, "freeze_review_input"),
            (article_review_images, "prepare_article_images"),
            (real_inputs, "freeze_review_input"), (real_inputs, "prepare_article_images")):
        monkeypatch.setattr(owner, attribute, forbidden)
    monkeypatch.delitem(sys.modules, "tools.dev.sa_review_trial.real_draft")
    module = importlib.import_module("tools.dev.sa_review_trial.real_draft")
    result = module.make_real_draft(**args)
    assert all(row["capability_receipt_sha256"] is None for row in result["rows"])
    assert all(row["approval_reference"] is None for row in result["rows"])
    assert result["issuable"] is False


@pytest.mark.parametrize("image_limit,allowed", [(24, True), (25, False)])
def test_real_draft_request_image_ceiling_is_bound_to_projected_articles(tmp_path, image_limit, allowed):
    module = api()
    from tests.test_sa_article_review_trial_real_budget import sample

    args = arguments(tmp_path)
    prepared, _, _ = sample(tmp_path, articles=2, images=12)
    args.update(prepared=prepared, expected_counts=dict(cases=1, articles=2, units=1))
    args["limits"]["max_images"] = image_limit
    if allowed:
        draft = module.make_real_draft(**args)
        assert all(row["limits"]["max_images"] == image_limit for row in draft["rows"])
        assert all(row["approval_reference"] is None for row in draft["rows"])
        assert draft["issuable"] is False
    else:
        with pytest.raises(ValueError, match="trial_real_limits_invalid"):
            module.make_real_draft(**args)


def test_real_draft_request_image_ceiling_counts_available_preparations(tmp_path):
    module = api()
    from tests.test_sa_article_review_trial_real_budget import sample

    args = arguments(tmp_path)
    prepared, _, _ = sample(tmp_path, images=2)
    preparation = prepared.images[0]
    missing = preparation.images[1].model_copy(update={"failure_code": "image_unavailable"})
    preparation = preparation.model_copy(update={"images": (preparation.images[0], missing)})
    args["prepared"] = prepared.model_copy(update={"images": (preparation,)})
    args["limits"]["max_images"] = 1
    result = module.make_real_draft(**args)
    assert all(row["limits"]["max_images"] == 1 for row in result["rows"])


@pytest.mark.parametrize("image_limit", [0, 1])
def test_real_draft_discloses_zero_real_image_coverage_even_with_synthetic_headroom(tmp_path, image_limit):
    module = api()
    from tests.test_sa_article_review_trial_real_budget import all_unavailable, sample

    args = arguments(tmp_path)
    prepared, _, _ = sample(tmp_path, images=2)
    args["prepared"] = all_unavailable(prepared)
    args["limits"]["max_images"] = image_limit
    result = module.make_real_draft(**args)
    assert result["image_coverage"] == dict(retained_refs=2, available_refs=0,
                                           unavailable_refs=2, status="none_available")
    assert "Real image coverage: 0/2 available" in module.summary(result)
    assert all(row["limits"]["max_images"] == image_limit for row in result["rows"])
    assert result["issuable"] is False and result["approval_reference"] is None
