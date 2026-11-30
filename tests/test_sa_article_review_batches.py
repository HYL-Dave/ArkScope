"""Frozen start authorization, using only explicit disposable stores."""

from contextlib import closing
from datetime import timedelta
import importlib
import json

import pytest

from src import sa_capture_store
from src.sa.article_body_capture import encode_capture
from src.sa.article_review_assets import ReviewAssets
from src.sa.article_review_evidence import EventKey, ResearchTarget, ReviewScope
from src.sa.article_review_route import resolve_review_route
from src.sa.article_review_schema import bind_review_identity
from src.sa.article_review_store import ReviewStore
from tests.sa_article_review_fixtures import create_review_case, read_snapshot, deploy_v14
from tests.sa_period_article_fixtures import article, link
from tests.test_sa_article_review_route import context, private_config
from tests.test_sa_article_review_schema import approval
from tests.test_sa_article_review_store import AT, PROFILE, SOURCE


def api():
    assert importlib.util.find_spec("src.sa.article_review_batches"), "missing frozen batch authorization"
    return importlib.import_module("src.sa.article_review_batches")


@pytest.fixture
def batch_case(tmp_path):
    path = tmp_path / "batch.db"
    conn, projection = create_review_case(path, candidate_count=3)
    deploy_v14(conn)
    conn.execute("BEGIN IMMEDIATE")
    bind_review_identity(conn, profile_id=PROFILE, source_store_id=SOURCE, approval=approval())
    body = "QXAT revenue and valuation support the investment thesis. " * 12
    capture = dict(schema_version=1, extractor_version=2, links=dict(observed=0, retained=0),
                   images=dict(observed=0, retained=0), unsupported_embeds=0)
    conn.execute("UPDATE sa_articles SET body_markdown=?,body_capture_json=?", (body, encode_capture(body, capture)))
    conn.commit()
    store = ReviewStore(path, ReviewAssets(tmp_path / "assets" / PROFILE, PROFILE))
    ctx = context(tmp_path)
    route = resolve_review_route(**ctx)
    pid = next(iter(projection.periods))
    target = ResearchTarget(level="stock", target_key="QXAT", identity_id="QXAT", period_id=pid)
    scope = ReviewScope(mode="events", event_keys=(EventKey(lineage_id=70, period_id=pid,
                         role="entry", event_anchor_date="2026-10-15"),), targets=(target,))
    try:
        yield conn, store, route, scope, ctx
    finally:
        conn.close()


def preview(case, scope=None):
    _, store, route, original, _ = case
    with read_snapshot(store.db_path) as conn:
        return api().preflight_review(conn=conn, scope=scope or original, route=route, store=store, now=AT)


def policy(**changes):
    values = dict(mode="auto_eligible", correction_enabled=False,
        selected_link_ids=(), selected_background_relation_ids=(), before_images=(),
        max_calls=16, max_input_bytes=32_000_000,
        target="copy", actor="operator", api_concurrency=1)
    values.update(changes)
    return api().BatchPolicy.model_validate_json(json.dumps(values))


def start(case, preflight, request_id="start-1", selected_policy=None, now=AT):
    return api().start_review(store=case[1], preflight=preflight, request_id=request_id,
                              policy=selected_policy or policy(), now=now)


def test_preflight_is_local_and_cold_batch_counts_both_stages(batch_case, monkeypatch):
    conn, store, _, _, _ = batch_case
    before = list(conn.iterdump())
    def forbidden(*args, **kwargs):
        raise AssertionError("preflight must not acquire, dispatch or write")
    monkeypatch.setattr(store, "create_batch", forbidden)
    monkeypatch.setattr(store.assets, "put_blob", forbidden)
    pre = preview(batch_case)
    assert (pre.article_calls, pre.comparison_calls, pre.total_calls) == (3, 1, 4)
    assert pre.image_count == 0 and pre.reusable_dossiers == 0
    assert pre.usage.call_cost == "unknown"
    assert pre.transfer_article_ids == ("a000", "a001", "a002")
    assert pre.packet.events[0].coverage.complete
    assert list(conn.iterdump()) == before


def test_preflight_refuses_article_already_in_selected_event(batch_case):
    scope = batch_case[3].model_copy(update={"article_ids": ("a000",)})
    before = list(batch_case[0].iterdump())
    with pytest.raises(ValueError, match="review_overlapping_selection"):
        preview(batch_case, scope)
    assert list(batch_case[0].iterdump()) == before


@pytest.mark.parametrize("change", ["article", "rival", "route", "credential", "expired", "forged"])
def test_start_rechecks_new_rival_and_authorized_budget(batch_case, change):
    conn, store, route, _, ctx = batch_case
    pre = preview(batch_case)
    now = AT
    if change == "article":
        conn.execute("UPDATE sa_articles SET title='changed' WHERE article_id='a000'")
        conn.commit()
    elif change == "rival":
        article(conn, "new-rival", "QXAT", "2026-10-15")
        conn.commit()
    elif change == "route":
        ctx["route_store"].set("sa_article_classification", "openai", "gpt-6-luna", "medium")
    elif change == "credential":
        ctx["credential_store"].add(provider="openai", alias="other", auth_type="api_key", secret="different", make_active=True)
    elif change == "expired":
        now += timedelta(hours=1)
    else:
        pre = pre.model_copy(update={"total_calls": 1})
    before = list(conn.iterdump())
    with pytest.raises(ValueError):
        start(batch_case, pre, now=now)
    assert list(conn.iterdump()) == before
    assert not conn.execute("SELECT 1 FROM sa_article_review_batches").fetchall()


def test_duplicate_start_same_payload_does_not_reauthorize_or_rewrite(batch_case):
    pre = preview(batch_case)
    first = start(batch_case, pre)
    before = list(batch_case[0].iterdump())
    assert start(batch_case, pre, now=AT + timedelta(minutes=1)) == first
    assert list(batch_case[0].iterdump()) == before
    with pytest.raises(ValueError, match="replay"):
        start(batch_case, pre, selected_policy=policy().model_copy(update={"max_calls": 17}))


@pytest.mark.parametrize("field,value", [("max_calls", 3), ("max_input_bytes", 10),
    ("max_image_bytes", 536870913)])
def test_start_refuses_unacknowledged_or_insufficient_budget(batch_case, field, value):
    pre = preview(batch_case)
    with pytest.raises(ValueError):
        start(batch_case, pre, selected_policy=policy().model_copy(update={field: value}))


def test_comment_clock_drift_does_not_invalidate_preflight(batch_case):
    pre = preview(batch_case)
    batch_case[0].execute("UPDATE sa_articles SET comments_count=999,updated_at='later'")
    batch_case[0].commit()
    assert start(batch_case, pre)["state"] == "prepared"


def test_start_rejects_mutated_packet_even_when_unit_fingerprints_are_unchanged(batch_case):
    pre = preview(batch_case)
    extra = pre.packet.articles[0].model_copy(update={"article_id": "unapproved"})
    forged = pre.model_copy(update={"packet": pre.packet.model_copy(update={"articles": (*pre.packet.articles, extra)})})
    with pytest.raises(ValueError, match="preflight_modified"):
        start(batch_case, forged)
    assert not batch_case[0].execute("SELECT 1 FROM sa_article_review_batches").fetchall()


def test_correction_switch_does_not_authorize_unselected_ids(batch_case):
    conn, _, _, scope, _ = batch_case
    lid = link(conn, 70, "a000", None, None, period_id=scope.targets[0].period_id)
    conn.commit()
    selected = ReviewScope(mode="links", link_ids=(str(lid),), targets=scope.targets)
    pre = preview(batch_case, selected)
    approved = policy().model_copy(update={"correction_enabled": True,
        "selected_link_ids": (lid,), "before_images": pre.packet.selected_before_images})
    for wrong in (approved.model_copy(update={"selected_link_ids": (lid + 1,)}),
                  approved.model_copy(update={"before_images": ()}),
                  approved.model_copy(update={"correction_enabled": False})):
        with pytest.raises(ValueError):
            start(batch_case, pre, selected_policy=wrong)
    assert start(batch_case, pre, selected_policy=approved)["state"] == "prepared"


def test_production_target_requires_separate_owner_approval(batch_case):
    pre = preview(batch_case)
    with pytest.raises(ValueError, match="production"):
        start(batch_case, pre, selected_policy=policy().model_copy(update={"target": "approved_production"}))


@pytest.mark.parametrize("field", ["max_cost_usd", "max_time_s", "max_input_tokens", "max_output_tokens"])
def test_aggregate_limits_are_not_authorization_fields(field):
    payload = policy().model_dump(mode="json")
    payload[field] = 100
    with pytest.raises(ValueError):
        api().BatchPolicy.model_validate_json(json.dumps(payload))


def test_preflight_reports_conservative_input_tokens_and_unknown_price(batch_case):
    pre = preview(batch_case)
    assert getattr(pre.usage, "input_tokens", None) == 4_200_000
    assert pre.usage.price_estimate.amount_usd is None
    assert pre.usage.price_estimate.method == "unknown"


def test_unknown_price_is_frozen_without_a_zero_dollar_claim(batch_case):
    pre = preview(batch_case)
    batch = start(batch_case, pre)
    root = api().load_batch_input(batch_case[1], batch["batch_id"])
    assert root["policy"]["price_estimate"] == {
        "provider": None, "model": None, "source": None, "as_of": None,
        "method": "unknown", "amount_usd": None}


def test_known_price_estimate_is_model_bound_and_not_a_spending_cap(batch_case):
    estimate = dict(provider="openai", model="gpt-6-luna", source="fixture:reviewed-price",
        as_of="2026-10-21", method="synthetic estimate, not billing", amount_usd=0.00001)
    selected = policy(price_estimate=estimate)
    pre = preview(batch_case)
    first = start(batch_case, pre, selected_policy=selected)
    assert api().load_batch_input(batch_case[1], first["batch_id"])["policy"]["price_estimate"] == estimate
    with pytest.raises(ValueError, match="price_model_mismatch"):
        start(batch_case, pre, request_id="wrong-price", selected_policy=policy(
            price_estimate={**estimate, "model": "gpt-6.1-sol"}))
