from __future__ import annotations

import json

import pytest


def parse(value=None):
    from src.news_normalized.ibkr_settings import parse_ibkr_news_settings

    return parse_ibkr_news_settings(value)


def test_defaults_and_roundtrip():
    settings = parse()
    assert settings.to_dict() == {
        "headline_initial_results": 50,
        "headline_timeout_seconds": 30,
        "body_timeout_seconds": 10,
        "request_retry_count": 1,
        "retry_delay_seconds": 2,
        "request_spacing_seconds": 0.5,
        "job_timeout_seconds": 3600,
        "provider_codes": None,
    }
    assert parse(json.dumps(settings.to_dict())) == settings


def test_legacy_settings_use_initial_headline_default():
    settings = parse('{"headline_timeout_seconds":45}')
    assert settings.headline_initial_results == 50
    assert settings.headline_timeout_seconds == 45


@pytest.mark.parametrize("value", [1, 50, 300])
def test_initial_headline_batch_roundtrip(value):
    settings = parse({"headline_initial_results": value})
    assert settings.headline_initial_results == value
    assert parse(json.dumps(settings.to_dict())) == settings


@pytest.mark.parametrize("value", [0, -1, 301, 1.5, 50.0, True, False, "50", None])
def test_initial_headline_batch_requires_bounded_integer(value):
    with pytest.raises(ValueError, match="ibkr_news_settings_invalid"):
        parse({"headline_initial_results": value})


@pytest.mark.parametrize("field,value", [
    ("headline_timeout_seconds", 0), ("headline_timeout_seconds", True),
    ("headline_timeout_seconds", 3601), ("body_timeout_seconds", 1.5),
    ("body_timeout_seconds", False), ("job_timeout_seconds", 0),
    ("job_timeout_seconds", 86401), ("request_retry_count", -1),
    ("request_retry_count", 11), ("request_retry_count", True),
    ("retry_delay_seconds", -1), ("retry_delay_seconds", float("nan")),
    ("retry_delay_seconds", float("inf")), ("request_spacing_seconds", 0),
    ("request_spacing_seconds", 0.49), ("request_spacing_seconds", False),
    ("headline_timeout_seconds", "30"), ("unknown", 1),
    ("provider_codes", "BRFG"), ("provider_codes", ["BRFG", "BRFG"]),
    ("provider_codes", ["BRFG", "../secret"]), ("provider_codes", [None]),
])
def test_numeric_bounds_and_provider_selection(field, value):
    with pytest.raises(ValueError, match="ibkr_news_settings_invalid"):
        parse({field: value})


@pytest.mark.parametrize("value", ["", "{", "null", "[]", True, 5])
def test_malformed_stored_settings_fail_visibly(value):
    with pytest.raises(ValueError, match="ibkr_news_settings_invalid"):
        parse(value)


def test_zero_retry_and_backoff_are_valid_but_do_not_remove_spacing():
    settings = parse({"request_retry_count": 0, "retry_delay_seconds": 0})
    assert settings.request_retry_count == 0
    assert settings.retry_delay_seconds == 0
    assert settings.request_spacing_seconds == 0.5
    assert parse({"provider_codes": []}).provider_codes == ()
    assert parse({"provider_codes": ["BRFG", "DJ-N"]}).provider_codes == ("BRFG", "DJ-N")


def test_defaults_do_not_write_or_create_storage(tmp_path, monkeypatch):
    import src.api.routes.news as routes

    class Store:
        db_path = str(tmp_path / "missing.db")
        writes = []

        def get_setting(self, key):
            assert key == "news.ibkr.collection_settings"
            return None

        def set_setting(self, *args):
            self.writes.append(args)

    monkeypatch.setattr("data_sources.ibkr_source.IBKRDataSource.connect", lambda *_: pytest.fail("Gateway access"))
    out = routes.ibkr_news_settings(store=Store())
    assert out["settings"] == parse().to_dict()
    assert out["provider_snapshot"] is None
    assert Store.writes == []
    assert not (tmp_path / "missing.db").exists()


def test_settings_write_permission_and_route_order(tmp_path, monkeypatch):
    import src.api.routes.news as routes

    calls = []
    values = {}

    class Store:
        db_path = str(tmp_path / "missing.db")

        def get_setting(self, key):
            return values.get(key)

        def set_setting(self, key, value):
            values[key] = value

    monkeypatch.setattr(routes, "require_profile_state_write", lambda action, details: calls.append((action, details)))
    out = routes.set_ibkr_news_settings({"headline_timeout_seconds": 45, "provider_codes": []}, store=Store())
    assert out["settings"]["headline_timeout_seconds"] == 45
    assert json.loads(values["news.ibkr.collection_settings"])["provider_codes"] == []
    assert calls[0][0] == "set_ibkr_news_settings"
    paths = [r.path for r in routes.router.routes]
    assert paths.index("/news/settings/ibkr") < paths.index("/news/{ticker}")


def test_permission_failure_does_not_write(tmp_path, monkeypatch):
    import src.api.routes.news as routes
    from fastapi import HTTPException

    class Store:
        db_path = str(tmp_path / "missing.db")

        def set_setting(self, *_):
            pytest.fail("write before authorization")

    def deny(*_):
        raise HTTPException(status_code=403, detail="denied")

    monkeypatch.setattr(routes, "require_profile_state_write", deny)
    with pytest.raises(HTTPException) as exc:
        routes.set_ibkr_news_settings({}, store=Store())
    assert exc.value.status_code == 403
