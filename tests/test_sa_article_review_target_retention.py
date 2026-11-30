"""Article holds include derived target attempts, not independent executions."""

import asyncio
from datetime import timedelta
import hashlib
import json

import pytest

from src.sa import article_review_retention as retention
from src.sa.article_review_evidence import ReviewScope
from src.sa.article_review_reader import read_review_evidence
from src.sa.article_review_store import unit_owner_id
from tests.test_sa_article_review_batches import policy, preview, start
from tests.test_sa_article_review_executor import setup
from tests.test_sa_article_review_group_slots import independent_case, _targeted_transport
from tests.test_sa_article_review_retention import cache, expire
from tests.test_sa_article_review_store import AT


def suggestions(case):
    selected = policy().model_copy(update={"mode": "suggest_only"})
    scope = ReviewScope(mode="articles", article_ids=("a000",), targets=case[3].targets)
    executor, fake, bid = setup(case, scope=scope, selected_policy=selected)
    _targeted_transport(fake)
    assert asyncio.run(executor.run(bid))["state"] == "completed"
    other = preview(case, scope.model_copy(update={"article_ids": ("a001",)}))
    other_bid = start(case, other, request_id="unrelated", selected_policy=selected)["batch_id"]
    fake.packet = other.packet
    assert asyncio.run(executor.run(other_bid))["state"] == "completed"
    conn = case[0]
    assert not conn.execute("SELECT 1 FROM sa_article_review_decisions").fetchall()
    rows = [dict(row) for row in conn.execute(
        "SELECT * FROM sa_article_review_units WHERE stage='comparison' AND result_sha256 IS NOT NULL")]
    children = retention._children(retention._executions(conn)[bid][0])
    ours = [row for row in rows if row["batch_id"] in children]
    theirs = [row for row in rows if row["batch_id"] not in children]
    assert len(ours) == len(theirs) == 2
    return bid, other_bid, ours, theirs


def digests(conn, rows):
    return {r[0] for row in rows for r in conn.execute(
        "SELECT digest FROM sa_article_review_refs WHERE owner_type='unit' AND owner_id=?",
        (unit_owner_id(row["batch_id"], row["unit_id"]),))}


def evidence(store, row):
    return read_review_evidence(store.db_path, decision_id=row["dispatch_id"], assets=store.assets)


def test_article_inventory_includes_target_children_without_independent_batches(independent_case):
    conn, store = independent_case[:2]
    bid, other_bid, ours, theirs = suggestions(independent_case)
    closure = retention.article_review_reference_closure(conn, article_ids=("a000",))
    units = {(r["batch_id"], r["unit_id"]) for r in closure["records"]["sa_article_review_units"]}
    assert {(r["batch_id"], r["unit_id"]) for r in ours} <= units
    assert not {(r["batch_id"], r["unit_id"]) for r in theirs} & units
    batches = {r["batch_id"] for r in closure["records"]["sa_article_review_batches"]}
    assert bid in batches and other_bid not in batches
    assert digests(conn, ours) <= {r["digest"] for r in closure["objects"]}


@pytest.mark.parametrize("hold_scope", ["article", "root_batch"])
def test_article_hold_retains_retry_child_batches_and_batch_owned_evidence(independent_case, hold_scope):
    conn, store = independent_case[:2]
    scope = ReviewScope(mode="articles", article_ids=("a000",), targets=independent_case[3].targets)
    selected = policy().model_copy(update={"mode": "suggest_only"})
    executor, fake, bid = setup(independent_case, scope=scope, selected_policy=selected)
    _targeted_transport(fake)
    original_run = fake.run

    async def lose_comparison(**kwargs):
        if kwargs["request"]["stage"] == "comparison":
            raise TimeoutError("synthetic lost comparison")
        return await original_run(**kwargs)

    fake.run = lose_comparison
    interrupted = asyncio.run(executor.run(bid))
    assert interrupted["state"] == "interrupted"
    failed_keys = [key for key, step in interrupted["steps"].items()
                   if key.startswith("comparison:") and step.get("attempt") == 1]
    assert len(failed_keys) == 1
    first_bid = interrupted["steps"][failed_keys[0]]["batch_id"]
    fake.run = original_run
    executor.resume(bid, request_id="retry-comparison", acknowledge_uncertain_dispatch=True)
    completed = asyncio.run(executor.run(bid))
    assert completed["state"] == "completed"
    retried = completed["steps"][failed_keys[0]]
    assert retried["attempt"] == 2
    assert retried["attempts"] == [first_bid, retried["batch_id"]]
    assert first_bid != retried["batch_id"]
    children = set(retried["attempts"])
    rows = {child: dict(conn.execute("SELECT * FROM sa_article_review_batches WHERE batch_id=?",
                                    (child,)).fetchone()) for child in children}
    objects = {child: {row["manifest_sha256"], hashlib.sha256(row["authorization_json"].encode()).hexdigest()}
               for child, row in rows.items()}
    journals = [dict(row) for row in conn.execute("SELECT * FROM sa_article_review_units")
                if row["batch_id"] in children]
    expected_digests = set.union(*objects.values()) | digests(conn, journals)
    retained_bytes = {sha: store.assets.read_blob(sha) for sha in expected_digests}
    closure = retention.article_review_reference_closure(conn, article_ids=("a000",))
    assert children <= {row["batch_id"] for row in closure["records"]["sa_article_review_batches"]}
    for child, values in objects.items():
        assert values <= {row["digest"] for row in closure["references"]
                          if (row["owner_type"], row["owner_id"]) == ("batch", child)}
    retained_scope = dict(article_ids=("a000",)) if hold_scope == "article" else dict(batch_ids=(bid,))
    retention.retain_review_reference(store, reference_id="retry-article-hold", purpose="save",
                                     now=AT, **retained_scope)
    hold = json.loads(conn.execute("SELECT state_json FROM sa_article_review_checkpoints "
                                  "WHERE checkpoint_id='retry-article-hold'").fetchone()[0])
    assert expected_digests <= set(hold["digests"])
    for child, values in objects.items():
        assert values <= {row[0] for row in conn.execute(
            "SELECT digest FROM sa_article_review_refs WHERE owner_type='batch' AND owner_id=?", (child,))}
    report = expire(store, conn, AT + timedelta(days=45))
    assert not set(retained_bytes) & set(report["deleted"])
    for child, expected in rows.items():
        actual = conn.execute("SELECT * FROM sa_article_review_batches WHERE batch_id=?", (child,)).fetchone()
        assert actual is not None
        assert {key: value for key, value in dict(actual).items() if key not in {"state", "expires_at"}} == {
            key: value for key, value in expected.items() if key not in {"state", "expires_at"}}
        assert actual["state"] == "expired"
        assert objects[child] <= {row[0] for row in conn.execute(
            "SELECT digest FROM sa_article_review_refs WHERE owner_type='checkpoint' AND owner_id='retry-article-hold'")}
    assert {sha: store.assets.read_blob(sha) for sha in retained_bytes} == retained_bytes
    hold = json.loads(conn.execute("SELECT state_json FROM sa_article_review_checkpoints "
                                  "WHERE checkpoint_id='retry-article-hold'").fetchone()[0])
    assert unit_owner_id(first_bid, failed_keys[0].removeprefix("comparison:")) not in {
        owner["owner_id"] for owner in hold["read_owners"]}
    assert unit_owner_id(retried["batch_id"], failed_keys[0].removeprefix("comparison:")) in {
        owner["owner_id"] for owner in hold["read_owners"]}


@pytest.mark.parametrize("hold_scope", ["article", "root_batch"])
def test_article_hold_keeps_failed_comparison_journal_without_decision_read_authority(independent_case, hold_scope):
    conn, store = independent_case[:2]
    scope = ReviewScope(mode="articles", article_ids=("a000",), targets=independent_case[3].targets)
    executor, fake, bid = setup(independent_case, scope=scope)
    _targeted_transport(fake)
    original_run = fake.run

    async def malformed_comparison(**kwargs):
        response = await original_run(**kwargs)
        if kwargs["request"]["stage"] == "comparison":
            return response.model_copy(update={"raw_json": "{}"})
        return response

    fake.run = malformed_comparison
    state = asyncio.run(executor.run(bid))
    assert state["state"] == "completed_with_exceptions"
    rows = [dict(row) for row in conn.execute(
        "SELECT * FROM sa_article_review_units WHERE stage='comparison' AND result_sha256 IS NOT NULL")]
    assert len(rows) == 2 and all(row["state"] == "failed" for row in rows)
    expected_refs = digests(conn, rows)
    assert expected_refs
    retained_scope = dict(article_ids=("a000",)) if hold_scope == "article" else dict(batch_ids=(bid,))
    retention.retain_review_reference(store, reference_id="failed-article-hold", purpose="save",
                                     now=AT, **retained_scope)
    hold = json.loads(conn.execute("SELECT state_json FROM sa_article_review_checkpoints "
                                  "WHERE checkpoint_id='failed-article-hold'").fetchone()[0])
    assert expected_refs <= set(hold["digests"])
    assert hold["read_owners"] == []
    report = expire(store, conn, AT + timedelta(days=45))
    assert not expected_refs & set(report["deleted"])
    assert expected_refs <= {row[0] for row in conn.execute(
        "SELECT digest FROM sa_article_review_refs WHERE owner_type='checkpoint' AND owner_id='failed-article-hold'")}
    for row in rows:
        actual = conn.execute("SELECT * FROM sa_article_review_units WHERE batch_id=? AND unit_id=?",
                              (row["batch_id"], row["unit_id"])).fetchone()
        assert actual is not None and dict(actual) == row


@pytest.mark.parametrize("purpose", ["save", "citation", "unresolved_correction"])
def test_article_hold_preserves_two_stock_suggestions_after_expiry(independent_case, purpose):
    conn, store = independent_case[:2]
    _, _, ours, theirs = suggestions(independent_case)
    expected = [evidence(store, row) for row in ours]
    assert all(value["status"] == "ok" and value["rows"] for value in expected)
    ours_digests, theirs_digests = digests(conn, ours), digests(conn, theirs)
    unique = theirs_digests - ours_digests
    assert unique
    original = {sha: store.assets.read_blob(sha) for sha in ours_digests}
    _, _, unrelated_cache = cache(store, "a002", body=b"independent cache bytes")
    retention.retain_review_reference(store, reference_id="article-hold", purpose=purpose,
                                     article_ids=("a000",), now=AT)
    later = AT + timedelta(days=45)
    report = expire(store, conn, later)
    actual = [evidence(store, row) for row in ours]
    assert all(value["status"] == "ok" for value in actual), actual
    assert [value["rows"] for value in actual] == [value["rows"] for value in expected]
    assert all(store.assets.read_blob(sha) == value for sha, value in original.items())
    assert ours_digests == digests(conn, ours)
    assert all(evidence(store, row)["status"] == "unavailable" for row in theirs)
    assert unique <= set(report["deleted"])
    assert unrelated_cache["digest"] in report["deleted"]
    hold = json.loads(conn.execute("SELECT state_json FROM sa_article_review_checkpoints "
                                  "WHERE checkpoint_id='article-hold'").fetchone()[0])
    assert {owner["owner_id"] for owner in hold["read_owners"]} == {
        unit_owner_id(row["batch_id"], row["unit_id"]) for row in ours}
    retention.release_review_reference(store, reference_id="article-hold", now=later)
    expire(store, conn, later + timedelta(days=30) - timedelta(microseconds=1))
    assert all(evidence(store, row)["status"] == "ok" for row in ours)
    expire(store, conn, later + timedelta(days=30))
    assert all(evidence(store, row)["status"] == "unavailable" for row in ours)
