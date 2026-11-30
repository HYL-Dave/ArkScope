"""Event evidence is independent of the frozen legacy identity clock."""
from datetime import datetime, timezone

import pytest

from src.sa.comment_time import normalize_comment_time, legacy_comment_time, merge_comment_times


def evidence(raw, *, kind="header_text", zone="Asia/Taipei", observed="2026-10-13T00:30:00Z"):
    return {"version": 1, "kind": kind, "raw": raw, "observed_at": observed, "browser_timezone": zone}


@pytest.mark.parametrize("zone", ["Asia/Taipei", "UTC", "America/New_York"])
@pytest.mark.parametrize("raw,expected,source", [
    ("Aug 25, 2026, 9:38 AM", "2026-08-25T13:38:00.000000+00:00", "dom_absolute_et_v1"),
    ("Jan 2, 2026, 9:38 AM", "2026-01-02T14:38:00.000000+00:00", "dom_absolute_et_v1"),
    ("2026-08-25T09:38:04.123456-04:00", "2026-08-25T13:38:04.123456+00:00", "dom_offset_v1"),
])
def test_source_clock_and_explicit_offset_ignore_browser_zone(zone, raw, expected, source):
    result = normalize_comment_time(evidence(raw, zone=zone))
    assert result.comment_event_at == expected
    assert result.comment_event_source == source
    assert result.comment_event_raw == raw


@pytest.mark.parametrize("zone,expected", [
    ("Asia/Taipei", "2026-10-12T16:22:00.000000+00:00"),
    ("UTC", "2026-10-12T16:22:00.000000+00:00"),
    ("America/New_York", "2026-10-11T16:22:00.000000+00:00"),
])
def test_relative_anchor_uses_browser_calendar_but_eastern_clock(zone, expected):
    result = normalize_comment_time(evidence("Yesterday, 12:22 PM", zone=zone))
    assert result.comment_event_at == expected
    assert result.comment_event_source == "dom_relative_browser_et_v1"


@pytest.mark.parametrize("raw,observed,expected", [
    ("Yesterday, 1:30 AM", "2026-11-02T14:00:00Z", "unknown_dst_fold"),
    ("Mar 8, 2026, 2:30 AM", "2026-03-09T14:00:00Z", "unknown_dst_gap"),
    ("Nov 1, 2026, 1:30 AM", "2026-11-02T14:00:00Z", "unknown_dst_fold"),
    ("Today, 10:00 AM", "2026-10-13T00:30:00Z", "unknown_future"),
    ("Oct 14, 2026, 1:00 AM", "2026-10-13T00:30:00Z", "unknown_future"),
    ("Aug 25, 2026", "2026-10-13T00:30:00Z", "unknown_shape"),
    ("Aug 35, 2026, 9:38 AM", "2026-10-13T00:30:00Z", "unknown_invalid"),
])
def test_unknown_instead_of_guess_or_clamp(raw, observed, expected):
    result = normalize_comment_time(evidence(raw, observed=observed))
    assert result.comment_event_at is None
    assert result.comment_event_source == expected


def test_offset_can_disambiguate_fold_and_event_equality_is_valid():
    result = normalize_comment_time(evidence("2026-11-01T01:30:00-05:00", kind="dom_datetime",
                                             observed="2026-11-01T06:30:00Z"))
    assert result.comment_event_at == "2026-11-01T06:30:00.000000+00:00"


def test_yesterday_subtracts_calendar_date_across_year_and_dst():
    assert normalize_comment_time(evidence("Yesterday, 10:00 AM", observed="2026-01-01T12:00:00Z")).comment_event_at == "2025-12-31T15:00:00.000000+00:00"
    assert normalize_comment_time(evidence("Yesterday, 3:30 AM", zone="America/New_York", observed="2026-03-09T04:30:00Z")).comment_event_at == "2026-03-08T07:30:00.000000+00:00"


@pytest.mark.parametrize("mutation,reason", [
    ({"version": True}, "unknown_invalid"), ({"version": 2}, "unknown_invalid"),
    ({"raw": "x" * 161}, "unknown_invalid"), ({"kind": "native_createdOn"}, "unknown_invalid"),
    ({"kind": []}, "unknown_invalid"), ({"kind": {}}, "unknown_invalid"),
    ({"event_at": "2026-01-01T00:00:00Z"}, "unknown_invalid"),
    ({"source": "native_created_on_v1"}, "unknown_invalid"),
    ({"observed_at": "2026-10-13T00:00:00"}, "unknown_observation"),
    ({"browser_timezone": "Invalid/Zone"}, "unknown_anchor"),
])
def test_strict_wire_and_no_claimed_native_time(mutation, reason):
    result = normalize_comment_time(evidence("Yesterday, 9:00 AM") | mutation)
    assert result.comment_event_at is None
    assert result.comment_event_source == reason


def test_receipt_bound_and_missing_relative_anchor():
    assert normalize_comment_time(evidence("Yesterday, 9:00 AM"), received_at="2026-10-12T00:00:00Z").comment_event_source == "unknown_observation"
    assert normalize_comment_time(evidence("Yesterday, 9:00 AM", zone=None)).comment_event_source == "unknown_anchor"
    assert normalize_comment_time(evidence("Aug 25, 2026, 9:00 AM", zone=None)).comment_event_at
    assert normalize_comment_time(None).comment_event_source == "unknown_missing"


@pytest.mark.parametrize("raw", ["0001-01-01T00:00:00+23:00", "9999-12-31T23:00:00-23:00"])
def test_out_of_range_offset_is_unknown_not_an_exception(raw):
    assert normalize_comment_time(evidence(raw)).comment_event_source == "unknown_invalid"


def test_legacy_is_explicit_conversion_not_an_observation():
    result = legacy_comment_time("2026-08-25T09:38:04+00:00", "2026-08-25T14:00:00Z")
    assert result.comment_event_at == "2026-08-25T13:38:04.000000+00:00"
    assert result.comment_event_source == "legacy_et_v1"
    assert result.comment_event_raw is None
    assert result.comment_event_observed_at is None
    assert result.comment_event_browser_timezone is None
    assert legacy_comment_time("2025-11-02T01:27:00+00:00", "2026-03-29T09:51:05Z").comment_event_source == "unknown_dst_fold"
    assert legacy_comment_time("2026-08-25T09:38:04+00:00", "2026-08-25T12:00:00Z").comment_event_source == "unknown_future"


def test_merge_never_downgrades_and_finer_compatible_evidence_upgrades():
    legacy = legacy_comment_time("2026-08-25T09:38:00+00:00", "2026-08-25T14:00:00Z")
    absolute = normalize_comment_time(evidence("Aug 25, 2026, 9:38 AM"))
    offset = normalize_comment_time(evidence("2026-08-25T09:38:42-04:00"))
    assert merge_comment_times(legacy, absolute) == absolute
    assert merge_comment_times(absolute, offset) == offset
    assert merge_comment_times(offset, normalize_comment_time(None)) == offset
    assert merge_comment_times(offset, legacy) == offset


def test_equal_authority_conflict_not_first_value_wins():
    first = normalize_comment_time(evidence("Aug 25, 2026, 9:38 AM"))
    other = normalize_comment_time(evidence("Aug 25, 2026, 10:38 AM"))
    conflict = merge_comment_times(first, other)
    assert conflict.comment_event_at is None
    assert conflict.comment_event_source == "unknown_conflict"
    assert merge_comment_times(conflict, first).comment_event_source == "unknown_conflict"
    offset = normalize_comment_time(evidence("2026-08-25T09:38:42-04:00"))
    assert merge_comment_times(conflict, offset) == offset


def test_shared_browser_vectors_match_native_exactly():
    import json
    from pathlib import Path
    vectors = json.loads((Path(__file__).parent / "fixtures/sa_comment_time_vectors.json").read_text())
    for vector in vectors["cases"]:
        result = normalize_comment_time(vectors["defaults"] | vector["evidence"])
        assert result.comment_event_at == vector["event_at"], vector["id"]
        assert result.comment_event_source == vector["source"], vector["id"]


@pytest.mark.parametrize("offset", ["-04:60", "-0460", "+23:99", "+2360", "+24:00"])
def test_invalid_offset_components_are_not_normalized(offset):
    raw = "2026-08-25T09:38:00" + offset
    assert normalize_comment_time(evidence(raw)).comment_event_source == "unknown_invalid"
    assert normalize_comment_time(evidence("Aug 25, 2026, 9:38 AM", observed=raw)).comment_event_source == "unknown_observation"


@pytest.mark.parametrize("left,right", [
    ("Aug 25, 2026, 9:38 AM", " Aug 25, 2026, 10:38 AM "),
    ("2026-08-25T09:38:00-04:00", " 2026-08-25T10:38:00-04:00 "),
])
def test_conflict_authority_survives_original_whitespace(left, right):
    conflict = merge_comment_times(normalize_comment_time(evidence(left)), normalize_comment_time(evidence(right)))
    assert conflict.comment_event_source == "unknown_conflict"
    for raw in (left, "Yesterday, 12:22 PM"):
        assert merge_comment_times(conflict, normalize_comment_time(evidence(raw))).comment_event_source == "unknown_conflict"


@pytest.mark.parametrize("coarse,fine", [
    ("2026-08-25T09:38-04:00", "2026-08-25T09:38:42-04:00"),
    ("2026-08-25T09:38:42-04:00", "2026-08-25T09:38:42.123456-04:00"),
    ("2026-08-25T09:38:42.12-04:00", "2026-08-25T09:38:42.123456-04:00"),
])
def test_offset_refinement_is_compatible_in_either_arrival_order(coarse, fine):
    left, right = [normalize_comment_time(evidence(raw)) for raw in (coarse, fine)]
    assert merge_comment_times(left, right) == right
    assert merge_comment_times(right, left) == right
    distinct = normalize_comment_time(evidence("2026-08-25T09:39:00-04:00"))
    assert merge_comment_times(left, distinct).comment_event_source == "unknown_conflict"
