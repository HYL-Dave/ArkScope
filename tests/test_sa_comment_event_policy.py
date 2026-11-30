"""Policy uses event evidence and keeps wire consumers in agreement."""

import json
from html import escape

import pytest

from src.sa.comment_scope import validate_policy
from tests.test_sa_comment_time_js import node, evidence
from tests.test_sa_comment_recency import dom_scan
from tests.test_sa_comment_backfill_backend import backend, seed
from tests.sa_scope_fixtures import accepted_article_scope
from src import sa_capture_store as store


POLICY_RUNNER = """
require('./extensions/sa_alpha_picks/comment_time.js');
require('./extensions/sa_alpha_picks/comment_capture.js');
const rows=JSON.parse(process.argv[1]);
process.stdout.write(JSON.stringify(SACommentCapture.commentPolicy(rows,'recent',Date.parse('2026-09-24T12:00:00Z'))));
"""


def row(cid, raw, identity="2020-01-01T00:00:00Z", **extra):
    return dict(comment_id=cid, dom_index=cid, comment_date=identity,
                comment_time=evidence(raw=raw, observed_at="2026-09-24T12:00:00Z"), **extra)


def test_event_controls_thirty_day_priority_and_preserves_old_parent_context():
    result = node(POLICY_RUNNER, [
        row("old", "Aug 24, 2026, 9:38 AM"),
        row("parent", "Aug 24, 2026, 9:38 AM"),
        row("reply", "Aug 25, 2026, 9:38 AM", parent_comment_id="parent"),
        row("unknown", "bad"),
        row("future", "2027-01-01T00:00:00Z"),
    ])
    assert result["priorities"] == {"old": 2, "parent": 0, "reply": 0, "unknown": 0, "future": 0}
    assert result["summary"]["older_count"] == 2
    assert result["summary"]["context_count"] == 1
    assert result["summary"]["unknown_date_count"] == 2
    assert result["summary"]["date_basis"] == "comment_event_time_v1"
    assert validate_policy(result["summary"]) == result["summary"]


def test_missing_new_evidence_cannot_use_legacy_identity_as_proof_of_age():
    result = node(POLICY_RUNNER, [{"comment_id": "x", "dom_index": 0, "comment_date": "2001-01-01T00:00:00Z"}])
    assert result["summary"]["unknown_date_count"] == 1
    assert result["priorities"] == {"0": 0}


@pytest.mark.parametrize("basis", ["displayed_date_browser_local_if_unzoned", "comment_event_time_v1"])
def test_js_python_policy_validation_round_trip(basis):
    policy = node(POLICY_RUNNER, [row("new", "Sep 23, 2026, 9:00 AM")])["summary"]
    policy["date_basis"] = basis
    assert validate_policy(policy) == policy
    result = node("""
      require('./extensions/sa_alpha_picks/comment_capture.js');
      const policy=JSON.parse(process.argv[1]);
      process.stdout.write(JSON.stringify(SACommentCapture.validatePolicy(policy)));
    """, policy)
    assert result == policy


def test_policy_serialization_to_native_store_preserves_new_basis(backend, tmp_path):
    from src.sa_native_host import _handle_save_comments_only
    from src.tools.data_access import DataAccessLayer

    captured = dom_scan(boundary_dom(), timezone="Asia/Taipei")
    policy = captured["result"]["recency"]
    seed(backend, count=len(captured["comments"]))
    wire = json.loads(json.dumps({
        "article_id": "a", "comments": captured["comments"], "comment_scan_policy": policy,
        "provider_comments_count": len(captured["comments"]), "comment_scan_mode": "backfill",
        "comment_scan_stop_reason": "stable_bottom", "comment_scan_stable_bottom_rounds": 5,
    }))
    result = _handle_save_comments_only(DataAccessLayer(base_path=tmp_path, backend=backend), wire)
    assert result["status"] == "ok"
    assert validate_policy(result["comment_scan_policy"]) == policy
    with store.connect(backend._sa_db, read_only=True) as conn:
        saved = json.loads(conn.execute("SELECT comment_scan_policy FROM sa_articles WHERE article_id='a'").fetchone()[0])
        comments = {row["commenter"]: dict(row) for row in conn.execute("SELECT * FROM sa_article_comments")}
    assert validate_policy(saved) == policy
    assert saved["traversal_terminal"] is True
    assert saved["provider_count"] == 11
    assert saved["deferred_historical_controls"] == 3
    assert len(comments) == len(captured["comments"]) == 11
    assert comments["boundary"]["comment_event_at"] == "2026-08-25T13:38:00.000000+00:00"
    assert comments["reply"]["parent_comment_id"] == comments["context"]["comment_id"]
    assert comments["gap"]["comment_event_source"] == "unknown_dst_gap"
    assert comments["bare"]["comment_event_source"] == "unknown_shape"


def test_unknown_policy_basis_is_rejected_on_both_sides():
    policy = node(POLICY_RUNNER, [row("new", "Sep 23, 2026, 9:00 AM")])["summary"]
    policy["date_basis"] = "guessed_native_time"
    with pytest.raises(ValueError, match="comment_scan_policy_invalid"):
        validate_policy(policy)
    result = node("""
      require('./extensions/sa_alpha_picks/comment_capture.js');
      let code=null;
      try {SACommentCapture.validatePolicy(JSON.parse(process.argv[1]));}
      catch (error) {code=error.message;}
      process.stdout.write(JSON.stringify(code));
    """, policy)
    assert result == "comment_scan_policy_invalid"


def test_same_dom_and_reference_clock_control_deferral_changes_at_boundary():
    html = ''.join(
        '<div class="border-t-share-separator-thin" data-top="700">'
        f'<a href="/user/{name}">{name}</a><span>{label}</span>'
        f'<div class="break-words">Content<button id="{name}">Show more</button></div></div>'
        for name, label in (("old", "Aug 24, 2026, 9:38 AM"),
                            ("boundary", "Aug 25, 2026, 9:38 AM"), ("unknown", "bad")))
    old = dom_scan(html, timezone="Asia/Taipei", policy="legacy")
    current = dom_scan(html, timezone="Asia/Taipei")
    assert old["comments"] == current["comments"]
    assert old["result"]["recency"]["older_count"] == 2
    assert old["result"]["recency"]["deferred_historical_controls"] == 2
    assert old["clicked"] == ["unknown"]
    assert old["legacy_instants"][1] == "2026-08-25T01:38:00.000Z"
    assert current["result"]["recency"]["older_count"] == 1
    assert current["result"]["recency"]["deferred_historical_controls"] == 1
    assert current["clicked"] == ["boundary", "unknown"]


def control_row(name, label, *, datetime_attr=False, text="Synthetic comment.", controls=None):
    date = (f'<time datetime="{escape(label)}">{escape(label)}</time>' if datetime_attr
            else f'<span>{escape(label)}</span>')
    buttons = controls if controls is not None else [(name, "Show more")]
    return (f'<div class="border-t-share-separator-thin" data-top="700">'
            f'<a href="/user/{name}">{name}</a>{date}'
            f'<div class="break-words">{text}' + ''.join(
                f'<button type="button" id="{name}">{label}</button>' for name, label in buttons
            ) + '</div></div>')


def boundary_dom():
    return ''.join([
        control_row("old", "Aug 24, 2026, 9:38 AM",
                    controls=[("old-text", "Show more"), ("old-text-2", "Read more")]),
        control_row("boundary", "Aug 25, 2026, 9:38 AM"),
        control_row("context", "Aug 20, 2026, 9:38 AM"),
        control_row("reply", "Aug 25, 2026, 9:38 AM", text="@context A boundary reply."),
        control_row("offset-old", "2026-08-25T07:59:59.999999-04:00", datetime_attr=True),
        control_row("offset-equal", "2026-08-25T08:00:00-04:00", datetime_attr=True),
        control_row("relative", "Yesterday, 9:30 AM"),
        control_row("gap", "Mar 8, 2026, 2:30 AM"),
        control_row("future", "2027-01-01T00:00:00Z", datetime_attr=True),
        control_row("bare", "2026-01-01", datetime_attr=True),
        control_row("hidden-replies", "Aug 20, 2026, 9:38 AM",
                    controls=[("hidden-replies", "See More Replies")]),
    ])


def measured_controls(captured):
    controls = captured["accepted_controls"]
    return {"accepted": len(controls), "older_priority": sum(item["priority"] == 2 for item in controls),
            "deferred": sum(item["deferred"] for item in controls), "clicked": len(captured["clicked"])}


def test_frozen_taipei_dom_measures_controls_not_row_counts():
    html = boundary_dom()
    old = dom_scan(html, timezone="Asia/Taipei", policy="legacy")
    current = dom_scan(html, timezone="Asia/Taipei")
    assert old["browser_timezone"] == current["browser_timezone"] == "Asia/Taipei"
    assert old["comments"] == current["comments"]
    assert measured_controls(old) == {"accepted": 12, "older_priority": 9, "deferred": 8, "clicked": 4}
    assert measured_controls(current) == {"accepted": 12, "older_priority": 4, "deferred": 3, "clicked": 9}
    for result, counts in [(old, (2, 8, 1, 0)), (current, (4, 4, 3, 1))]:
        summary = result["result"]["recency"]
        assert tuple(summary[key] for key in ("recent_count", "older_count", "unknown_date_count", "context_count")) == counts
        assert summary["deferred_historical_controls"] == measured_controls(result)["deferred"]
        assert summary["reference_at"] == "2026-09-24T12:00:00.000Z"
        assert summary["cutoff_at"] == "2026-08-25T12:00:00.000Z"
        assert summary["coverage"] == "unverified"
        assert result["result"]["control_audit"]["unresolved_candidates"] == 0
    assert old["clicked"] == ["offset-equal", "relative", "future", "hidden-replies"]
    assert current["clicked"] == ["boundary", "context", "reply", "offset-equal", "relative", "gap", "future", "bare", "hidden-replies"]
    old_controls = {item["id"]: item for item in old["accepted_controls"]}
    new_controls = {item["id"]: item for item in current["accepted_controls"]}
    assert old_controls["context"] == {"id": "context", "priority": 2, "deferred": True}
    assert new_controls["context"] == {"id": "context", "priority": 0, "deferred": False}
    assert new_controls["hidden-replies"] == {"id": "hidden-replies", "priority": 2, "deferred": False}
    by_name = {row["commenter"]: row for row in current["comments"]}
    assert by_name["reply"]["parent_comment_id"] == by_name["context"]["comment_id"]
    assert by_name["boundary"]["comment_date"] == "2026-08-25T09:38:00"
    assert by_name["offset-equal"]["comment_date"] == "2026-08-25T20:00:00"
    assert by_name["relative"]["comment_date"] == "2026-09-23T09:30:00"
    assert old["legacy_instants"][1] == "2026-08-25T01:38:00.000Z"
    assert old["legacy_instants"][5] == "2026-08-25T12:00:00.000Z"


def test_frozen_fold_dom_defers_only_disambiguated_old_offset_control():
    html = ''.join([
        control_row("fold", "Nov 1, 2026, 1:30 AM"),
        control_row("offset-fold", "2026-11-01T01:30:00-05:00", datetime_attr=True),
        control_row("winter-boundary", "Nov 2, 2026, 9:38 AM"),
    ])
    old = dom_scan(html, policy="legacy", timezone="Asia/Taipei", reference="2026-12-02T12:00:00Z")
    current = dom_scan(html, timezone="Asia/Taipei", reference="2026-12-02T12:00:00Z")
    assert old["comments"] == current["comments"]
    assert measured_controls(old) == {"accepted": 3, "older_priority": 3, "deferred": 3, "clicked": 0}
    assert measured_controls(current) == {"accepted": 3, "older_priority": 1, "deferred": 1, "clicked": 2}
    assert current["clicked"] == ["fold", "winter-boundary"]
    assert current["result"]["recency"]["unknown_date_count"] == 1


def test_history_control_behavior_is_identical_for_the_same_frozen_dom():
    html = boundary_dom()
    old = dom_scan(html, policy="legacy", scope="history", timezone="Asia/Taipei")
    current = dom_scan(html, scope="history", timezone="Asia/Taipei")
    assert old["comments"] == current["comments"]
    assert old["clicked"] == current["clicked"]
    assert measured_controls(old) == measured_controls(current) == {
        "accepted": 12, "older_priority": 0, "deferred": 0, "clicked": 12}
    assert current["result"]["recency"]["window_days"] is None
    assert current["result"]["recency"]["cutoff_at"] is None


@pytest.mark.parametrize("raw,priority,kind", [
    ("2026-08-25T11:59:59.999999Z", 2, "older_count"),
    ("2026-08-25T12:00:00.000000Z", 0, "recent_count"),
    ("2026-09-24T12:00:00.000000Z", 0, "recent_count"),
    ("2026-09-24T12:00:00.000001Z", 0, "unknown_date_count"),
])
def test_policy_reference_and_cutoff_respect_microseconds(raw, priority, kind):
    comment = row("boundary", raw)
    comment["comment_time"]["observed_at"] = "2026-09-24T12:00:01Z"
    result = node(POLICY_RUNNER, [comment])
    assert result["priorities"] == {"boundary": priority}
    assert result["summary"][kind] == 1


def test_missing_time_module_is_unknown_not_a_legacy_fallback():
    script = POLICY_RUNNER.replace("require('./extensions/sa_alpha_picks/comment_time.js');", "")
    result = node(script, [row("old", "2026-01-01T00:00:00Z")])
    assert result["priorities"] == {"old": 0}
    assert result["summary"]["unknown_date_count"] == 1


VALIDATE_RUNNER = """
require('./extensions/sa_alpha_picks/comment_capture.js');
process.stdout.write(JSON.stringify(JSON.parse(process.argv[1]).map(value=>{
  try {return {value:SACommentCapture.validatePolicy(value)};}
  catch(error) {return {error:error.message};}
})));
"""


BASE_POLICY = {
    "scope": "recent", "window_days": 30, "reference_at": "2026-09-24T12:00:00Z",
    "cutoff_at": "2026-08-25T12:00:00Z", "date_basis": "comment_event_time_v1",
    "coverage": "unverified", "recent_count": 4, "older_count": 4,
    "unknown_date_count": 3, "context_count": 1, "deferred_historical_controls": 3,
}


@pytest.mark.parametrize("mutation", [
    {"scope": "all"}, {"date_basis": "native_created_on_v1"}, {"coverage": "complete"},
    {"window_days": True}, {"window_days": 29}, {"cutoff_at": None},
    {"reference_at": "2026-09-24T12:00:00"}, {"reference_at": None},
    {"reference_at": "2026-09-24T12:00:00Z", "cutoff_at": "2026-08-25T12:00:01Z"},
    {"reference_at": "2026-02-30T12:00:00Z", "cutoff_at": "2026-01-31T12:00:00Z"},
    {"reference_at": "2026-09-24T24:00:00Z", "cutoff_at": "2026-08-25T24:00:00Z"},
    {"reference_at": "2026-09-24T12:00:00.000001Z", "cutoff_at": "2026-08-25T12:00:00.000000Z"},
    {"recent_count": True}, {"older_count": -1}, {"unknown_date_count": 0.5},
    {"deferred_historical_controls": 1000001}, {"recent_count": "1"}, {"context_count": 5},
    {"scope": "history", "window_days": None},
])
def test_strict_policy_rejections_match_native(mutation):
    value = BASE_POLICY | mutation
    with pytest.raises(ValueError, match="comment_scan_policy_invalid"):
        validate_policy(value)
    assert node(VALIDATE_RUNNER, [value]) == [{"error": "comment_scan_policy_invalid"}]


@pytest.mark.parametrize("value", [None, BASE_POLICY,
    BASE_POLICY | {"scope": "history", "window_days": None, "cutoff_at": None},
    BASE_POLICY | {"extra": "ignored"},
    BASE_POLICY | {"reference_at": "2026-09-24T20:00:00+08:00"},
    BASE_POLICY | {"reference_at": "2026-09-24T12:00:00.123456Z", "cutoff_at": "2026-08-25T12:00:00.123456Z"},
])
def test_valid_policy_values_match_native(value):
    assert node(VALIDATE_RUNNER, [value]) == [{"value": validate_policy(value)}]


@pytest.mark.parametrize("key", list(BASE_POLICY))
def test_missing_policy_fields_rejected_by_both_validators(key):
    value = {name: value for name, value in BASE_POLICY.items() if name != key}
    with pytest.raises(ValueError, match="comment_scan_policy_invalid"):
        validate_policy(value)
    assert node(VALIDATE_RUNNER, [value]) == [{"error": "comment_scan_policy_invalid"}]
