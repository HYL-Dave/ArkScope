"""Behavioral checkpoint guards, using only disposable stores and typed frames."""

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from uuid import uuid4

import pytest
from claude_agent_sdk import AssistantMessage, TextBlock, ThinkingBlock, ToolUseBlock

from src.auth_drivers import article_review_claude as claude
from src.sa import article_review_executor as execution
from src.sa import article_review_promotion as promotion
from src.sa.article_relationship_owner import ApplyReceipt
from src.sa.article_review_evidence import ResearchTarget, ReviewScope
from src.sa.article_review_route import ReviewUnavailable
from src.sa.article_review_store import _bytes, _sha
from tests.test_sa_article_review_batches import batch_case, policy, private_config, preview
from tests.test_sa_article_review_claude import reply
from tests.test_sa_article_review_executor import setup
from tests.test_sa_article_review_images import article as image_article
from tests.test_sa_article_review_promotion import audited
from tests.test_sa_article_review_store import AT


@pytest.fixture
def context_copy(batch_case):
    scope = ReviewScope(mode="articles", article_ids=("a000",),
        targets=(ResearchTarget(level="market", target_key="US"),))
    executor, _, bid = setup(batch_case, scope=scope, kind="background")
    report = asyncio.run(executor.run(bid))
    assert report["state"] == "completed", report
    manifest, audit, approval = audited(batch_case, bid, str(uuid4()), persist=False)
    assert len(manifest.units) == 1
    promotion._audit_gate(manifest, audit, approval)
    return batch_case[1], bid, manifest, audit, approval


def rebound(manifest, audit, approval):
    """Keep signatures valid when changing exactly one gate input."""
    audit = audit.model_copy(update={"manifest_sha256": manifest.digest})
    approval = approval.model_copy(update={"manifest_sha256": manifest.digest, "audit_sha256": audit.digest})
    return manifest, audit, approval


def test_audit_gate_requires_independent_approval_actor(context_copy):
    _, _, manifest, audit, approval = context_copy
    assert approval.actor != audit.actor
    promotion._audit_gate(manifest, audit, approval)
    self_approved = approval.model_copy(update={"actor": audit.actor})
    with pytest.raises(ValueError, match="^review_audit_not_passed$"):
        promotion._audit_gate(manifest, audit, self_approved)


def test_audit_gate_requires_distinct_target_instance(context_copy):
    _, _, manifest, audit, approval = context_copy
    assert manifest.copy_instance_id != approval.target_instance_id
    promotion._audit_gate(manifest, audit, approval)
    same_copy = approval.model_copy(update={"target_instance_id": manifest.copy_instance_id})
    with pytest.raises(ValueError, match="^review_audit_not_passed$"):
        promotion._audit_gate(manifest, audit, same_copy)


def test_audit_gate_rejects_acquisition_change_outside_stock_articles(batch_case):
    executor, _, bid = setup(batch_case)
    report = asyncio.run(executor.run(bid))
    assert report["state"] == "completed", report
    manifest, audit, approval = audited(batch_case, bid, str(uuid4()), persist=False)
    assert manifest.units[0].receipt.stock_link_ids
    # The stock winner's acquisition change is allowed; a losing candidate's is not.
    assert manifest.boundary_deltas["acquisition_source_changed"] == ("a000",)
    promotion._audit_gate(manifest, audit, approval)
    outside = manifest.model_copy(update={"boundary_deltas": {
        **manifest.boundary_deltas, "acquisition_source_changed": ("a000", "a001")}})
    with pytest.raises(ValueError, match="^review_acquisition_boundary_changed$"):
        promotion._audit_gate(*rebound(outside, audit, approval))


@pytest.mark.parametrize("state,running", [
    ("completed", True), ("completed_with_exceptions", True),
    ("ready", False), ("cancelled", False), ("interrupted", False),
    ("deferred", False), ("failed", False), ("unknown-future-state", False), ("", False),
])
def test_build_audit_manifest_rejects_nonquiescent_or_noncompleted_copy(context_copy, state, running):
    store, bid, manifest, _, _ = context_copy
    # Preserve real applied steps, receipts and evidence: only status is invalid.
    for accepted in ("completed", "completed_with_exceptions"):
        execution._change(store, bid, AT, lambda s, c: s.update(state=accepted, running=False))
        assert promotion.build_audit_manifest(store, batch_id=bid).units == manifest.units
    execution._change(store, bid, AT, lambda s, c: s.update(state=state, running=running))
    with pytest.raises(ValueError, match="^review_copy_execution_incomplete$"):
        promotion.build_audit_manifest(store, batch_id=bid)
    execution._change(store, bid, AT, lambda s, c: s.update(state="completed", running=False))
    assert promotion.build_audit_manifest(store, batch_id=bid).units == manifest.units


@pytest.mark.parametrize("effect", ["stock_link_ids", "revoked_stock_link_ids", "focus.after"])
def test_context_exception_cannot_hide_high_impact_receipt(context_copy, effect):
    _, _, manifest, audit, approval = context_copy
    unit = manifest.units[0]
    action = unit.actions[0]
    exception = promotion.ContextException(unit_id=unit.unit_id, action_sha256=_sha(_bytes(action)),
        target=action["relation"]["target"], error="minor context emphasis", disposition="accept_as_is",
        evidence_sha256=unit.output_sha256, zero_event_focus_effect=True,
        zero_membership_acquisition_effect=True)
    audit = audit.model_copy(update={"contextual_errors": (exception.action_sha256,), "exceptions": (exception,)})
    promotion._audit_gate(*rebound(manifest, audit, approval))
    payload = unit.receipt.model_dump(mode="json")
    assert not payload["stock_link_ids"] and not payload["revoked_stock_link_ids"] and not payload["focus"]["after"]
    if effect == "stock_link_ids":
        payload[effect] = [dict(logical_id="a" * 64, link_id=17)]
    elif effect == "revoked_stock_link_ids":
        payload[effect] = [17]
    else:
        payload["focus"]["after"] = [dict(table="sa_holding_period_focus", key="fixture-period",
            data_json='{"article_id":"a000"}')]
    receipt = ApplyReceipt.model_validate_json(_bytes(payload))
    changed = manifest.model_copy(update={"units": (unit.model_copy(update={"receipt": receipt}),)})
    with pytest.raises(ValueError, match="^review_context_exception_invalid$"):
        promotion._audit_gate(*rebound(changed, audit, approval))


def read_frames(frame):
    messages = reply(raw={"accepted": True})
    messages.insert(1, frame)

    async def read():
        async def stream():
            for message in messages:
                yield message
        return await claude._read_result(stream(),
            wire={"response_schema": {"type": "object", "properties": {"accepted": {"type": "boolean"}},
                                      "required": ["accepted"], "additionalProperties": False}},
            controls={"model": "claude-sonnet-5-5", "max_budget_usd": 10.0},
            limit=65536, deadline=asyncio.get_running_loop().time() + 5)
    return asyncio.run(read())


@pytest.mark.parametrize("text_count", [1, 2])
def test_claude_output_limit_all_text_cannot_continue(text_count):
    frame = AssistantMessage(model="claude-sonnet-5-5", error="max_output_tokens",
        content=[TextBlock(text="partial narrative") for _ in range(text_count)])
    envelope = read_frames(replace(frame, error=None))
    assert envelope["status"] == "completed" and envelope["value"] == {"accepted": True}
    assert envelope["usage"]["output_tokens"] == 45
    with pytest.raises(ReviewUnavailable, match="^review_result_invalid$") as caught:
        read_frames(frame)
    assert caught.value.failure.detail == "claude_assistant_error"


@pytest.mark.parametrize("content", [
    [ToolUseBlock(id="truncated", name="StructuredOutput", input={"accepted": True})],
    [TextBlock(text="partial"), ToolUseBlock(id="truncated", name="StructuredOutput", input={"accepted": True})],
    [ThinkingBlock(thinking="partial reasoning", signature="fixture-signature")],
    [TextBlock(text="partial"), ThinkingBlock(thinking="partial reasoning", signature="fixture-signature")],
    [],
], ids=["structured", "mixed-structured", "thinking", "mixed-thinking", "empty"])
def test_claude_output_limit_never_accepts_nontext_or_empty_continuation(content):
    frame = AssistantMessage(model="claude-sonnet-5-5", content=content)
    # These same typed blocks and the following terminal result are valid without truncation.
    assert read_frames(frame)["value"] == {"accepted": True}
    with pytest.raises(ReviewUnavailable, match="^review_result_invalid$"):
        read_frames(replace(frame, error="max_output_tokens"))


def prepare_images_in_run(executor, bid, article, bound):
    async def prepare():
        token = execution._image_publisher.set(executor.assets.publication_owner())
        try:
            return await executor._prepare_images(bid, article, bound)
        finally:
            execution._image_publisher.reset(token)
    return asyncio.run(prepare())


def test_prepare_images_overrun_keeps_reserved_download_bytes(batch_case):
    bound = policy(max_image_bytes=11)
    executor, fake, bid = setup(batch_case, selected_policy=bound)
    article = image_article(2)
    execution._change(batch_case[1], bid, AT,
        lambda s, c: s["usage"].update(image_download_bytes=3))
    sizes = [3, 5]
    reservations = []

    async def prepared(article, *, authorization, assets, now):
        reservations.append(authorization["max_bytes"])
        # Test the executor's accounting of an acquisition result, without image I/O.
        return SimpleNamespace(complete=True, images=tuple(SimpleNamespace(compressed_bytes=n) for n in sizes))

    executor.image_preparer = prepared
    assert len(prepare_images_in_run(executor, bid, article, bound).images) == 2
    assert execution.execution_state(batch_case[1], bid)["usage"]["image_download_bytes"] == 11
    execution._change(batch_case[1], bid, AT,
        lambda s, c: s["usage"].update(image_download_bytes=3))
    sizes[:] = [4, 5]
    with pytest.raises(ValueError, match="^review_image_budget_exceeded$"):
        prepare_images_in_run(executor, bid, article, bound)
    assert execution.execution_state(batch_case[1], bid)["usage"]["image_download_bytes"] == 11
    with pytest.raises(ValueError, match="^review_image_budget_exhausted$"):
        prepare_images_in_run(executor, bid, article, bound)
    assert reservations == [8, 8] and not fake.calls


def test_no_images_need_no_download_reservation_when_budget_is_spent(batch_case):
    bound = policy(max_image_bytes=11)
    executor, fake, bid = setup(batch_case, selected_policy=bound)
    execution._change(batch_case[1], bid, AT,
        lambda s, c: s["usage"].update(image_download_bytes=11))
    authorizations = []

    async def prepared(article, *, authorization, assets, now):
        assert not article.images
        authorizations.append(authorization["max_bytes"])
        return SimpleNamespace(complete=True, images=())

    executor.image_preparer = prepared
    assert not prepare_images_in_run(executor, bid, image_article(0), bound).images
    assert execution.execution_state(batch_case[1], bid)["usage"]["image_download_bytes"] == 11
    assert authorizations == [1] and not fake.calls
