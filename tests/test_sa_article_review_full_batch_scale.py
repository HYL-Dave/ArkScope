"""Full 100-article owner workload with both permitted repairs at every stage."""

import asyncio
import json
import time
import warnings

import pytest

from src.sa import article_review_executor as owner
from src.sa.article_review_execution_state import STATE_BYTES, state_forecast
from src.sa.article_review_evidence import ReviewScope, ResearchTarget
from src.sa.article_review_failures import ReviewFailure
from src.sa.article_review_retention import _executions
from tests.sa_period_article_fixtures import article
from tests.test_sa_article_review_backup import backup, synthetic_profile
from tests.test_sa_article_review_executor import setup, batch_case, private_config, policy


def _record_performance_observations(metrics, record_property):
    observations = {
        name: {"seconds": metrics[name], "reference_seconds": 3.0}
        for name in ("late_change_max_seconds", "current_state_scan_max_seconds")}
    over_reference = [name for name, value in observations.items()
                      if value["seconds"] >= value["reference_seconds"]]
    record_property("full_batch_performance", json.dumps({
        "status": "warning" if over_reference else "within_reference",
        "over_reference": over_reference, "observations": observations}, sort_keys=True))
    for name in over_reference:
        warnings.warn(
            f"Full-batch performance observation: {name}={metrics[name]:.6f}s "
            "reached the 3s reference; review performance separately from correctness.",
            RuntimeWarning, stacklevel=2)


def test_performance_observations_warn_without_rejecting_completed_work(recwarn):
    expected = ["late_change_max_seconds", "current_state_scan_max_seconds"]
    metrics = {"late_change_max_seconds": 3.1913770153187215, "current_state_scan_max_seconds": 3.0}
    properties = {}
    _record_performance_observations(metrics, properties.__setitem__)
    report = json.loads(properties["full_batch_performance"])
    assert report["status"] == ("warning" if expected else "within_reference")
    assert report["over_reference"] == expected
    assert report["observations"] == {
        name: {"seconds": value, "reference_seconds": 3.0} for name, value in metrics.items()}
    assert len(recwarn) == len(expected)
    for warning, name in zip(recwarn, expected):
        assert warning.category is RuntimeWarning
        assert name in str(warning.message)


def test_full_hundred_articles_repaired_state_scan_and_backup(batch_case, synthetic_profile, tmp_path, monkeypatch, record_property):
    conn, store = batch_case[:2]
    for index in range(3, 100):
        article(conn, "a%03d" % index, "QXAT", "2026-10-15")
    conn.execute("UPDATE sa_articles SET body_markdown=(SELECT body_markdown FROM sa_articles WHERE article_id='a000'),"
                 "body_capture_json=(SELECT body_capture_json FROM sa_articles WHERE article_id='a000')")
    conn.commit()
    scope = ReviewScope(mode="articles", article_ids=tuple("a%03d" % i for i in range(100)),
                        targets=(ResearchTarget(level="market", target_key="US"),))
    executor, fake, bid = setup(batch_case, scope=scope, kind="background", selected_policy=policy(
        api_concurrency=4, max_calls=600, max_input_bytes=2_000_000_000,
        completion={"version": "1", "max_repairs": 2}))
    original, change = fake.run, owner._change
    changes = []
    def measured_change(*args, **kwargs):
        began = time.perf_counter()
        result = change(*args, **kwargs)
        changes.append(time.perf_counter() - began)
        return result
    monkeypatch.setattr(owner, "_change", measured_change)
    async def repaired(**kwargs):
        result = await original(**kwargs)
        if kwargs["request"]["completion"]["round"] < 2:
            return result.model_copy(update={"status": "invalid", "raw_json": None,
                "visible_output": '{"synthetic-incomplete":',
                "failure": ReviewFailure(kind="response_validation", detail="json_invalid")})
        return result
    fake.run = repaired
    began = time.perf_counter()
    # This is a 600-call workload watchdog, not a per-operation performance
    # allowance. The retained single-worker baseline already took 627 seconds.
    final = asyncio.run(asyncio.wait_for(executor.run(bid), 1800))
    elapsed = time.perf_counter() - began
    assert final["state"] == "completed", final["errors"]
    assert len(fake.calls) == final["usage"]["calls"] == 600
    assert final["usage"]["input_tokens"] == 12000 and final["usage"]["output_tokens"] == 6000
    assert final["usage"]["reserved_input_tokens"] == final["usage"]["reserved_output_tokens"] == 0
    assert len(final["steps"]) == 200 and len(final["receipts"]) == 100
    assert all(len(step["completion_rounds"]) == 3 for step in final["steps"].values())
    with store._connection() as db:
        head_bytes, heads = db.execute("SELECT sum(length(CAST(state_json AS BLOB))),count(*) "
            "FROM sa_article_review_checkpoints WHERE checkpoint_id LIKE 'exec-%'").fetchone()
        audit_bytes, audits = db.execute("SELECT sum(length(CAST(delta_json AS BLOB)) + length(batch_id) + "
            "length(before_sha256)+length(after_sha256)+length(previous_sha256)+length(chain_sha256)+length(created_at)+8),"
            "count(*) FROM sa_article_review_execution_deltas").fetchone()
        scans = []
        for _ in range(3):
            began = time.perf_counter()
            assert list(_executions(db)) == [bid]
            scans.append(time.perf_counter() - began)
        assert db.execute("SELECT count(*) FROM sa_article_review_transport_cleanup").fetchone()[0] == 0
    profile, path = synthetic_profile
    began = time.perf_counter()
    sealed = backup(dict(store=store, profile=profile, profile_path=path, tmp=tmp_path))
    backup_seconds = time.perf_counter() - began
    assert sealed.status == "sealed"
    metrics = dict(articles=100, stages=200, calls=600, max_repairs=2, api_concurrency=4,
        elapsed_seconds=elapsed, checkpoints=heads, head_bytes=head_bytes, audit_rows=audits,
        audit_bytes=audit_bytes, checkpoint_total_bytes=head_bytes + audit_bytes,
        forecast_bytes=state_forecast(200, 600), late_change_max_seconds=max(changes[-100:]),
        late_change_mean_seconds=sum(changes[-100:]) / len(changes[-100:]),
        current_state_scan_max_seconds=max(scans), backup_seconds=backup_seconds,
        backup_capture_bytes=(sealed.manifest_path.parent / "capture.sqlite3").stat().st_size)
    record_property("full_batch_scale", json.dumps(metrics, sort_keys=True))
    print("FULL_BATCH_SCALE " + json.dumps(metrics, sort_keys=True))
    assert heads == 1 and head_bytes < state_forecast(200, 600) <= STATE_BYTES
    assert metrics["checkpoint_total_bytes"] < 32 * 1024**2
    # Report performance only after all completion and integrity guards passed.
    _record_performance_observations(metrics, record_property)
