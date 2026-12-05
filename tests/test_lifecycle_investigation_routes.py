import json
import sqlite3

from fastapi.testclient import TestClient
import pytest

from tests.api_helpers import iter_app_routes
from tests.lifecycle_archive_fixture import archived_decision
from tests.test_security_lifecycle_terminal_workflow import setup_workflow


def test_real_app_has_no_case_web_or_web_run_routes():
    from src.api.app import create_app

    paths = {route.path for route in iter_app_routes(create_app())}
    assert not {path for path in paths if "/cases/{case_id}/web-" in path or "/web-runs/" in path}


@pytest.fixture
def client(tmp_path, monkeypatch, request):
    from src.api.app import create_app
    from src.api.routes import lifecycle_investigation as api, ticker_identity as transitions
    variant = getattr(request, "param", None)
    c = archived_decision(tmp_path, variant) if variant else setup_workflow(tmp_path, assess=False, event_available=False)
    app = create_app()
    app.dependency_overrides[api.get_ticker_identity_service] = lambda: c["service"]
    monkeypatch.setattr(api, "require_db_write", lambda *a: None)
    monkeypatch.setattr(api, "require_profile_state_write", lambda *a: None)
    monkeypatch.setattr(transitions, "require_profile_state_write", lambda *a: None)
    connection = TestClient(app)
    try:
        yield {**c, "client": connection}
    finally:
        connection.close()


@pytest.mark.parametrize("client", ["openai_key"], indirect=True)
def test_new_confirmation_cannot_use_an_archived_model_result(client, monkeypatch):
    from src.api.routes import ticker_identity

    monkeypatch.setattr(ticker_identity, "require_db_write", lambda *args: None)
    packet = client["packet"]
    with sqlite3.connect(client["profile"]) as conn:
        before = list(conn.iterdump())
        response = client["client"].post(f"/security-lifecycle/cases/{packet['case_id']}/confirm-review",
            json={"assessment_id": packet["assessment_id"], "packet_sha256": "0" * 64,
                  "action": packet["action"], **packet["options"]})
        assert response.status_code == 422
        assert response.json()["detail"]["code"] == "archived_investigation_read_only"
        assert list(conn.iterdump()) == before


@pytest.mark.parametrize("client", ["openai_key"], indirect=True)
def test_archived_result_is_readable_but_cannot_be_adopted(client):
    base = "/security-lifecycle/investigations"
    path = base + "/runs/" + client["run_id"]
    assert client["client"].get(path).status_code == 404
    response = client["client"].get(base + "/targets/OLD/latest")
    assert response.status_code == 200 and response.json()["status"] == "succeeded"
    assert response.json()["action"] is None and response.json()["finding"]
    assert "local:" not in response.text and "header_json" not in response.text
    assert response.json()["run_id"] == client["run_id"]
    assert client["client"].post(path + "/confirm", json={}).status_code == 404


@pytest.mark.parametrize("client", ["openai_key"], indirect=True)
@pytest.mark.parametrize("later_change", ("none", "unrelated", "affected"))
def test_investigation_activity_reports_current_reverse_readiness_without_legacy_cases(client, later_change):
    from src.profile_state import ProfileStateStore
    c = client
    base = "/security-lifecycle/investigations/targets/OLD/latest"
    if later_change != "none":
        ProfileStateStore(c["profile"]).set_priority("OLD" if later_change == "affected" else "LIVE", "high")
    response = c["client"].get("/security-lifecycle/transition-activity")
    assert response.status_code == 200
    item, = response.json()["items"]
    assert item["reverse_readiness"] == {
        "reversible": later_change != "affected",
        "block_reasons": ["reverse_state_changed"] if later_change == "affected" else [],
    }
    reversed_response = c["client"].post("/security-lifecycle/transitions/" + item["transition_id"] + "/reverse")
    assert reversed_response.status_code == 200
    assert reversed_response.json()["status"] == ("blocked" if later_change == "affected" else "reversed")
    assert ("OLD" in c["sources"]()) is (later_change != "affected")
    assert "LIVE" in c["sources"]()
    if later_change != "affected":
        history = c["client"].get("/security-lifecycle/transition-activity").json()["items"]
        assert {row["activity_type"] for row in history} == {"applied", "reversed"}
        assert all(row["reverse_readiness"] == {"reversible": False, "block_reasons": []} for row in history)
        assert c["client"].get(base).json()["action"] is None


def test_saved_provider_observations_are_dated_readonly_and_refresh_is_target_scoped(client, monkeypatch):
    from src.api.routes import lifecycle_investigation as api
    c = client
    reads = []
    monkeypatch.setattr(api, "run_provider_scan", lambda **kw: reads.append(kw))
    url = "/security-lifecycle/investigations/targets/OLD/providers"
    response = c["client"].get(url)
    assert response.status_code == 200
    assert response.json()["observations"]["observed_at"] == c["now"][0]
    assert reads == []
    assert c["client"].post(url + "/check").status_code == 200
    assert len(reads) == 1 and reads[0]["tickers"] == ("OLD",) and reads[0]["target_ticker"] == "OLD"
    assert c["client"].post(url.replace("OLD", "UNKNOWN") + "/check").status_code == 409
    assert len(reads) == 1


@pytest.mark.parametrize("client", ["scheduled"], indirect=True)
def test_pending_confirmed_actions_remain_visible_without_the_legacy_queue(client):
    c = client
    response = c["client"].get("/security-lifecycle/investigations/actions")
    assert response.status_code == 200
    action, = response.json()["actions"]
    assert action["transition_id"] == c["transition_id"]
    assert action["state"] == "scheduled" and action["execute_on"] == c["packet"]["execute_on"]
    assert "approved_preview" not in action
    c["service"].cancel_transition(c["transition_id"], before_write=lambda: None)
    assert c["client"].get("/security-lifecycle/investigations/actions").json()["actions"] == []


def test_provider_preparation_api_is_bound_to_the_selected_snapshot_without_dispatch(client, monkeypatch):
    from dataclasses import replace
    import sqlite3
    from src.api.routes import lifecycle_investigation as api
    from src.security_lifecycle_listing_evidence import _evidence
    from tests.test_security_lifecycle_provider_authority import terminal_records
    c = client
    c["now"][0] = "2026-09-08T01:00:01Z"
    material = tuple(_evidence(replace(row, retrieved_at=c["now"][0])) for row in terminal_records())
    c["checks"].record(ticker="OLD", at=c["now"][0], evidence=material, diagnostics={})
    monkeypatch.setattr(api, "run_provider_scan", lambda **kwargs: pytest.fail("preparation must use only saved observations"))
    url = "/security-lifecycle/investigations/targets/OLD/providers"
    decision = c["client"].get(url).json()["decision"]
    assert decision["action"] == "terminal_delisting"
    response = c["client"].post(url + "/prepare", json={"check_sha256": decision["check_sha256"]})
    assert response.status_code == 200 and response.json()["ready"], response.text
    assert response.json()["source_ticker"] == "OLD"
    assert "OLD" in c["sources"]()
    with sqlite3.connect(c["profile"]) as conn:
        assert conn.execute("SELECT COUNT(*) FROM ticker_identity_transitions").fetchone()[0] == 0
    changed = c["client"].post(url + "/prepare", json={"check_sha256": "0" * 64})
    assert changed.status_code == 409 and changed.json()["detail"]["code"] == "provider_snapshot_changed"
    invalid = c["client"].post(url + "/prepare", json={"check_sha256": decision["check_sha256"], "execute_on": "September 8"})
    assert invalid.status_code == 422


def test_reading_a_target_with_no_archive_does_not_install_or_update_anything(client):
    import sqlite3
    db = client["profile"]
    with sqlite3.connect(db) as reader:
        before = reader.execute("SELECT type,name,sql FROM sqlite_schema ORDER BY name,type").fetchall()
        version = reader.execute("PRAGMA data_version").fetchone()
        assert not any(name == "lifecycle_investigation_installation" for _, name, _ in before)
        result = client["client"].get("/security-lifecycle/investigations/targets/OLD/latest")
        assert result.status_code == 200 and result.json() is None
        assert reader.execute("SELECT type,name,sql FROM sqlite_schema ORDER BY name,type").fetchall() == before
        assert reader.execute("PRAGMA data_version").fetchone() == version
