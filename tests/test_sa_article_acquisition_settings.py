import json

import pytest

from src.data_source_routing import DataSourcePolicyFailure


def settings_module():
    from src.sa import article_acquisition_settings
    return article_acquisition_settings


def test_default_article_settings():
    assert settings_module().parse_article_settings(None).model_dump() == {
        "max_articles_per_job": 0, "body_scope": "all_retained",
        "body_lookback_days": 0, "comment_scope": "current",
        "comment_max_article_age_days": 60,
        "body_max_failures_per_item": 3, "body_retry_delay_seconds": 60,
        "comment_recent_scan_seconds": 60,
        "comment_large_thread_count": 200, "quick_sync_budget_seconds": 120,
        "comment_repair_interval_seconds": 900, "comment_repair_budget_seconds": 300,
        "comment_repair_no_progress_seconds": 60,
        "comment_repair_window_start": "00:00", "comment_repair_window_end": "06:00",
        "comment_repair_backoff_after": 3, "comment_repair_backoff_seconds": 7200,
        "comment_repair_backoff_max_seconds": 86400,
    }


def test_retired_comment_retry_control_is_not_a_profile_setting():
    module = settings_module()
    assert "comment_recent_retry_seconds" not in module.parse_article_settings(None).model_dump()
    with pytest.raises(DataSourcePolicyFailure, match="sa_article_settings_invalid"):
        module.parse_article_settings('{"comment_recent_retry_seconds":3600}')


@pytest.mark.parametrize("key", ["max_articles_per_job", "body_lookback_days", "body_max_failures_per_item",
                                 "comment_recent_scan_seconds", "comment_max_article_age_days",
                                 "comment_large_thread_count", "quick_sync_budget_seconds",
                                 "comment_repair_interval_seconds", "comment_repair_budget_seconds"])
@pytest.mark.parametrize("value", [True, False, 1.5, -1, 2**53, "1", None])
def test_rejects_invalid_limits(key, value):
    with pytest.raises(DataSourcePolicyFailure, match="sa_article_settings_invalid"):
        settings_module().parse_article_settings(json.dumps({key: value}))


@pytest.mark.parametrize("raw", ["{", "[]", "null", '{"unknown": 1}',
                                 '{"body_scope":"former"}', '{"comment_scope":true}'])
def test_invalid_saved_settings_never_become_unlimited(raw):
    module = settings_module()
    with pytest.raises(DataSourcePolicyFailure, match="sa_article_settings_invalid"):
        module.parse_article_settings(raw)
    view = module.article_settings_view(raw)
    assert view["values"] is None
    assert view["error_code"] == "sa_article_settings_invalid"


def test_explicit_roundtrip_and_safe_integer_boundary():
    module = settings_module()
    value = dict(max_articles_per_job=8, body_lookback_days=2**53 - 1,
                 body_scope="current", comment_scope="tracked",
                 comment_max_article_age_days=0,
                 body_max_failures_per_item=0, body_retry_delay_seconds=120,
                 comment_recent_scan_seconds=0,
                 comment_large_thread_count=0, quick_sync_budget_seconds=2**53 - 1,
                 comment_repair_interval_seconds=0, comment_repair_budget_seconds=0,
                 comment_repair_no_progress_seconds=0,
                 comment_repair_window_start="23:59", comment_repair_window_end="00:00",
                 comment_repair_backoff_after=3, comment_repair_backoff_seconds=7200,
                 comment_repair_backoff_max_seconds=86400)
    assert module.parse_article_settings(json.dumps(value)).model_dump() == value


def test_load_uses_readonly_profile_setting(monkeypatch):
    module = settings_module()
    calls = []
    def read(key, dal):
        calls.append((key, dal))
        return '{"max_articles_per_job":9}'
    monkeypatch.setattr(module, "read_setting", read)
    assert module.load_article_settings("private-dal").max_articles_per_job == 9
    assert calls == [("data_sources.sa_article_acquisition.settings", "private-dal")]


@pytest.mark.parametrize("value", [True, False, 1.5, 0, -1, 86401, "60", None])
def test_rejects_invalid_retry_delays(value):
    with pytest.raises(DataSourcePolicyFailure, match="sa_article_settings_invalid"):
        settings_module().parse_article_settings(json.dumps({"body_retry_delay_seconds": value}))


def test_old_profile_settings_receive_controlled_retry_defaults():
    settings = settings_module().parse_article_settings('{"max_articles_per_job":0}')
    assert settings.body_max_failures_per_item == 3
    assert settings.body_retry_delay_seconds == 60


@pytest.mark.parametrize("key", ["comment_repair_window_start", "comment_repair_window_end"])
@pytest.mark.parametrize("value", ["0:00", "24:00", "12:60", "12:00:00", " 00:00", "00:00\n", "", True, 0, None, "１２:００"])
def test_rejects_noncanonical_local_window_times(key, value):
    with pytest.raises(DataSourcePolicyFailure, match="sa_article_settings_invalid"):
        settings_module().parse_article_settings(json.dumps({key: value}))


@pytest.mark.parametrize("start,end", [("00:00", "00:00"), ("22:30", "05:45"), ("23:59", "23:59")])
def test_local_window_all_day_and_midnight_wrap_roundtrip(start, end):
    settings = settings_module().parse_article_settings(json.dumps({
        "comment_repair_window_start": start, "comment_repair_window_end": end}))
    assert settings.comment_repair_window_start == start
    assert settings.comment_repair_window_end == end
