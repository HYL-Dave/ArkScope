"""Application commands require separate read/write/spend grants and frozen input."""

import asyncio
from contextlib import contextmanager
import importlib
import json
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from tests.test_sa_article_review_batches import batch_case, private_config, policy
from tests.test_sa_article_review_readers import research_case
from tests.test_sa_article_review_store import AT


HEADERS = {"x-arkscope-token": "desktop-test-only-token", "origin": "http://localhost:5173"}


def product_app(**kwargs):
    from src.api.app import create_app

    async def create():
        # Match the API server's running loop during optional IBKR imports.
        return create_app(**kwargs)
    return asyncio.run(create())


def test_product_runtime_isolates_setup_failure_and_explicit_retry(batch_case, monkeypatch):
    from src.api.sa_article_review_runtime import ReviewRuntime
    from threading import Event

    with client_for(batch_case) as (_, service, executor):
        ready, release = Event(), Event()
        attempts = []
        class Capability:
            async def close(self):
                pass
        def compose(grants):
            attempts.append(True)
            assert grants == service.grants
            if len(attempts) == 1:
                raise ValueError("private filesystem details must not reach UI")
            ready.set()
            assert release.wait(5)
            return service, Capability()
        app = product_app(article_review_application=None)
        runtime = ReviewRuntime(app, grants=service.grants, composer=compose)
        async def begin():
            runtime.start()
            await runtime.task
        with TestClient(app) as client:
            app.state.sa_article_review_runtime = runtime
            client.portal.call(begin)
            result = client.get("/sa/article-review/runtime", headers=HEADERS)
            assert result.status_code == 200
            assert result.json()["reason_code"] == "review_setup_unavailable"
            assert client.get("/healthz").status_code == 200
            assert client.post("/sa/article-review/runtime/retry", headers={
                **HEADERS, "origin": "https://untrusted.invalid"}, json={"request_id": "retry"}).status_code == 403
            result = client.post("/sa/article-review/runtime/retry", headers=HEADERS, json={"request_id": "retry"})
            assert result.json()["state"] == "starting"
            assert ready.wait(5)
            assert client.get("/healthz").status_code == 200
            release.set()
            async def settle():
                await runtime.task
            client.portal.call(settle)
            assert client.get("/sa/article-review/capabilities", headers=HEADERS).status_code == 200
            assert not executor.calls
            assert client.get("/sa/article-review/runtime", headers=HEADERS).json()["state"] == "ready"
            client.portal.call(runtime.close)


def test_desktop_grants_require_trusted_origin_and_never_expose_token(monkeypatch):
    from src.api.sa_article_review_runtime import desktop_grants
    monkeypatch.setenv("ARKSCOPE_API_TOKEN", HEADERS["x-arkscope-token"])
    monkeypatch.delenv("ARKSCOPE_REVIEW_ORIGIN", raising=False)
    assert not desktop_grants()[0].can_spend
    monkeypatch.setenv("ARKSCOPE_REVIEW_ORIGIN", HEADERS["origin"])
    assert desktop_grants()[0].can_spend
    assert HEADERS["x-arkscope-token"] not in repr(desktop_grants())
    monkeypatch.setenv("ARKSCOPE_REVIEW_ORIGIN", "https://untrusted.invalid")
    assert not desktop_grants()[0].can_write


@pytest.mark.parametrize("alternative", ["claude-opus-5-5", "claude-sonnet-5-5", "gpt-6-astra", "gpt-6.2-astra"])
def test_product_lifespan_probe_and_batch_use_real_owners_without_startup_dispatch(batch_case, tmp_path, monkeypatch, alternative):
    from src.api import dependencies
    from src.sa import article_review_product_transport as dispatch
    from src.sa.article_review_route import review_wire_payload, review_transport_controls
    from tests.test_sa_article_review_route import context, CHANNELS, TASK
    from tests.test_sa_article_review_claude import Tokens
    from tests.test_sa_article_review_capabilities import Peer
    from tests.test_sa_article_review_executor import FakeTransport

    ctx = context(tmp_path / "product-route", CHANNELS[3])
    ctx["route_store"].set(TASK, "anthropic", "claude-fable-5-2", "high")
    ctx["token_store"] = Tokens()
    reads = []
    def credentials():
        reads.append(True)
        return ctx["credential_store"]
    monkeypatch.setattr(dependencies, "get_credential_store", credentials)
    monkeypatch.setattr(dependencies, "get_oauth_token_store", lambda: ctx["token_store"])
    monkeypatch.setenv("ARKSCOPE_PROFILE_DB", str(ctx["credential_store"].db_path))
    monkeypatch.setenv("ARKSCOPE_SA_DB", str(batch_case[1].db_path))
    monkeypatch.setenv("ARKSCOPE_ARTICLE_REVIEW_DIR", str(batch_case[1].assets.root.parent))
    monkeypatch.setenv("ARKSCOPE_LOCK_DIR", str(tmp_path / "locks"))
    monkeypatch.setenv("ARKSCOPE_API_TOKEN", HEADERS["x-arkscope-token"])
    monkeypatch.setenv("ARKSCOPE_REVIEW_ORIGIN", HEADERS["origin"])
    monkeypatch.setenv("ARKSCOPE_DISABLE_SCHEDULER", "1")
    transport = dispatch.ProductReviewTransport()
    peer = Peer()
    calls = []
    dispatched = []
    class Adapter:
        batch = None
        async def run(self, *, route, request):
            review_wire_payload(route, request=request)
            supported = {"effort"} if route.provenance.adapter == "claude" else {"effort", "max_output_tokens"}
            controls = review_transport_controls(route, request=request, supported_parameters=frozenset(supported))
            dispatched.append((controls["model"], controls["effort"], route.provenance.adapter))
            calls.append(request["stage"])
            return (peer.answer(route, request) if self.batch is None
                    else await self.batch.run(route=route, request=request))
    adapter = Adapter()
    transport.adapters["claude"] = adapter
    monkeypatch.setattr(dispatch, "ProductReviewTransport", lambda: transport)
    before = list(batch_case[0].iterdump())
    app = product_app()
    with TestClient(app) as client:
        runtime = app.state.sa_article_review_runtime
        async def initialized():
            await runtime.task
        client.portal.call(initialized)
        assert runtime.state == "ready", runtime.reason
        service = runtime.application
        assert not service.executor.test_only
        assert not reads and not calls
        assert list(batch_case[0].iterdump()) == before
        assert service.executor.admission_root == tmp_path / "locks" / "sa-review-admission-v2"
        assert client.get("/sa/article-review/runtime", headers=HEADERS).json()["state"] == "ready"
        assert reads and not calls
        # A selected-route read resolves identity, but availability is not live proof.
        pre = preflight(client, batch_case).json()
        chosen = policy(actor="desktop",
            claude_price_basis=pre["claude_price_basis"]).model_dump(mode="json")
        blocked = client.post("/sa/article-review/batches", headers=HEADERS,
            json=dict(request_id="before-proof", preflight_id=pre["preflight_id"], policy=chosen))
        assert blocked.status_code == 409 and blocked.json()["detail"]["code"] == "review_live_admission_required"
        assert not calls and not batch_case[0].execute("SELECT 1 FROM sa_article_review_batches").fetchall()
        prepared = client.post("/sa/article-review/capability-checks/preview", headers=HEADERS,
            json={"request_id": "cap-preview"})
        assert prepared.status_code == 200, prepared.text
        preview = prepared.json()
        peer.bind(runtime.capabilities, preview)
        body = dict(request_id="cap-start", preview_id=preview["preview_id"])
        assert client.post("/sa/article-review/capability-checks", headers={**HEADERS, "origin": "https://untrusted.invalid"},
            json=body).status_code == 403
        assert not calls
        started = client.post("/sa/article-review/capability-checks", headers=HEADERS, json=body)
        assert started.status_code == 200, started.text
        async def checked():
            await runtime.capabilities._tasks[preview["preview_id"]]
        client.portal.call(checked)
        final = client.get("/sa/article-review/capability-checks/" + preview["preview_id"], headers=HEADERS).json()
        assert final["status"] == "passed", final
        assert calls == ["dossier", "comparison"]
        assert list(batch_case[0].iterdump()) == before
        assert client.post("/sa/article-review/capability-checks", headers=HEADERS, json=body).json()["status"] == "passed"
        assert len(calls) == 2
        # A separate article batch uses the live private proof, real executor,
        # image preparer, account lease, budget, database writer and HTTP reader.
        pre = preflight(client, batch_case, request_id="after-proof").json()
        retained = service.preflights[pre["preflight_id"]][1]
        adapter.batch = FakeTransport(batch_case, retained.packet)
        real_images = service.executor.image_preparer
        async def images(article, **kwargs):
            value = await real_images(article, **kwargs)
            adapter.batch.images[article.article_id] = value
            return value
        service.executor.image_preparer = images
        started = client.post("/sa/article-review/batches", headers=HEADERS,
            json=dict(request_id="after-proof", preflight_id=pre["preflight_id"], policy=chosen))
        assert started.status_code == 200, started.text
        bid = started.json()["batch_id"]
        async def completed():
            return await asyncio.wait_for(asyncio.shield(service.tasks[bid]), timeout=120)
        state = client.portal.call(completed)
        assert state["state"] == "completed", state
        assert calls == ["dossier", "comparison", "dossier", "dossier", "dossier", "comparison"]
        response = client.get(f"/sa/article-review/batches/{bid}", headers=HEADERS)
        assert response.status_code == 200 and response.json()["execution"]["state"] == "completed"
        assert batch_case[0].execute("SELECT COUNT(*) FROM sa_article_link_provenance").fetchone()[0] == 1

        # A real batch pins the selected route, not the model from the last successful probe.
        is_claude = alternative.startswith("claude-")
        provider, channel = ("anthropic", "claude") if is_claude else ("openai", "chatgpt")
        if not is_claude:
            from tests.test_sa_article_review_chatgpt import Tokens as ChatGPT
            record = ChatGPT().record
            login = ctx["credential_store"].add_oauth_credential(provider=provider, alias="synthetic-subscription",
                auth_mode="chatgpt_oauth", make_active=True)
            class SelectedLogin:
                def load(self, *, provider, auth_mode, credential_id):
                    assert (provider, auth_mode, credential_id) == ("openai", "chatgpt_oauth", f"local:{login.id}")
                    return record
            ctx["token_store"] = SelectedLogin()
            transport.adapters[channel] = adapter
        ctx["route_store"].set(TASK, provider, alternative, "high")
        capability = client.get("/sa/article-review/runtime", headers=HEADERS).json()["capability"]
        assert (capability["status"], capability["model"]) == ("not_checked", alternative)
        other = preflight(client, batch_case, request_id="another-model").json()
        assert other["route"]["status"] == "probe_available" and other["route"]["can_confirm_without_probe"]
        assert other["reusable_dossiers"] == 0 and other["article_calls"] == 3
        if is_claude:
            assert other["claude_price_basis"] is None and other["usage"]["token_assurance"] == "APPROXIMATE"
        body = dict(request_id="selected-model", preflight_id=other["preflight_id"],
                    policy=policy(actor="desktop", mode="suggest_only").model_dump(mode="json"))
        denied = client.post("/sa/article-review/batches", headers=HEADERS, json=body)
        assert denied.json()["detail"]["code"] == "review_live_admission_required" and len(calls) == 6
        body["policy"]["allow_unchecked_model"] = True
        assert client.post("/sa/article-review/batches", headers={**HEADERS, "origin": "https://untrusted.invalid"},
                           json=body).status_code == 403
        assert len(calls) == 6
        adapter.batch = FakeTransport(batch_case, service.preflights[other["preflight_id"]][1].packet)
        started = client.post("/sa/article-review/batches", headers=HEADERS, json=body)
        assert started.status_code == 200, started.text
        bid = started.json()["batch_id"]
        assert client.portal.call(completed)["state"] in ("completed", "completed_with_exceptions")
        assert adapter.batch.calls == ["dossier"] * 3 + ["comparison"]
        assert dispatched[6:] == [(alternative, "high", channel)] * 4
        assert client.get("/sa/article-review/runtime", headers=HEADERS).json()["capability"]["status"] == "not_checked"
        assert client.post("/sa/article-review/batches", headers=HEADERS, json=body).json()["batch_id"] == bid
        body["policy"]["allow_unchecked_model"] = False
        conflict = client.post("/sa/article-review/batches", headers=HEADERS, json=body)
        assert conflict.json()["detail"]["code"] == "review_request_replay_conflict" and len(calls) == 10


def api():
    assert importlib.util.find_spec("src.api.routes.sa_article_review"), "missing authenticated review HTTP owner"
    return importlib.import_module("src.api.routes.sa_article_review")


class IdleExecutor:
    def __init__(self, store):
        from src.sa.article_review_executor import ReviewExecutor
        self.store, self.calls = store, []
        self.assets, self.clock = store.assets, lambda: AT
        self._quiescent = ReviewExecutor._quiescent
        self.release = None

    def recover_transport_archives(self, bid):
        from src.sa.article_review_executor import ReviewExecutor
        return ReviewExecutor.recover_transport_archives(self, bid)

    def _recover_transport_refusals(self, bid):
        from src.sa.article_review_executor import ReviewExecutor
        return ReviewExecutor._recover_transport_refusals(self, bid)

    def _recover_unsent(self, bid):
        from src.sa.article_review_executor import ReviewExecutor
        return ReviewExecutor._recover_unsent(self, bid)

    async def run(self, bid):
        self.calls.append(("run", bid))
        self.release = asyncio.Event()
        await self.release.wait()

    def authorize_admission_retry(self, bid, *, action, request_id):
        # This fixture does not own admission. Real-owner tests cover the audit.
        pass

    def cancel(self, bid, *, request_id):
        self.calls.append(("cancel", bid, request_id))
        return {"state": "cancelled"}

    def stop(self, bid, *, request_id):
        self.calls.append(("stop", bid, request_id))
        return {"state": "draining"}

    def resume(self, bid, *, request_id, acknowledge_uncertain_dispatch=False):
        self.calls.append(("resume", bid, request_id))
        return {"state": "ready"}


@contextmanager
def client_for(case, *, grant_changes=None):
    module = api()
    _, store, route, _, _ = case
    executor = IdleExecutor(store)
    granted = dict(token=HEADERS["x-arkscope-token"], actor="operator", application=True,
                   can_write=True, can_spend=True, origins=(HEADERS["origin"],))
    granted.update(grant_changes or {})
    service = module.ReviewApplication(store=store, binding=store.identity, route_loader=lambda: route,
        executor=executor, clock=lambda: AT, grants=(module.ReviewGrant(**granted),
        module.ReviewGrant(token="readonly-test-only-token", actor="reader", application=False,
                          can_write=False, can_spend=False, origins=())))
    app = FastAPI()
    app.state.sa_article_review = service
    app.include_router(module.router)
    with TestClient(app) as client:
        try:
            yield client, service, executor
        finally:
            client.portal.call(service.close)


def preflight(client, case, **extra):
    return client.post("/sa/article-review/preflight", headers=HEADERS,
        json={"request_id": "preview-1", "scope": case[3].model_dump(mode="json"), **extra})


def start_body(pre, **changes):
    return dict(request_id="start-http", preflight_id=pre["preflight_id"],
                policy=policy(**changes).model_dump(mode="json"))


def test_preflight_is_readonly_and_requires_auth(batch_case):
    before = list(batch_case[0].iterdump())
    with client_for(batch_case) as (client, service, executor):
        assert client.post("/sa/article-review/preflight", json={}).status_code == 401
        response = preflight(client, batch_case)
        assert response.status_code == 200, response.text
        result = response.json()
        assert result["article_calls"] == 3 and result["comparison_calls"] == 1
        assert result["usage"]["call_cost"] == "unknown"
        assert result["concurrency"] == dict(default=4, minimum=1, maximum=12)
        assert result["execution_state_bound_bytes"] < result["execution_capacity"]["limit_bytes"]
        assert "packet" not in result and "secret" not in response.text
        assert list(batch_case[0].iterdump()) == before and executor.calls == []


@pytest.mark.parametrize("check_later", [False, True])
def test_resume_rebinds_only_the_subscription_authorized_by_the_batch(batch_case, tmp_path, check_later):
    from tests.test_sa_article_review_capabilities import finish, preview, setup

    selected = setup(tmp_path / "selected", model="claude-opus-5-5")
    different = setup(tmp_path / "different", model="claude-sonnet-5-5")
    with client_for(batch_case) as (client, service, executor):
        service.require_product_route, service.route_loader = True, selected.loader
        frozen = preflight(client, batch_case).json()
        body = start_body(frozen, allow_unchecked_model=True)
        response = client.post("/sa/article-review/batches", headers=HEADERS, json=body)
        assert response.status_code == 200, response.text
        bid = response.json()["batch_id"]
    if check_later:
        _, checked = asyncio.run(finish(selected, preview(selected)))
        assert checked["status"] == "passed"
        assert selected.loader().live_admitted
    batch_case[1]._batch_routes.clear()
    with client_for(batch_case) as (client, service, executor):
        service.require_product_route, service.route_loader = True, different.loader
        url = f"/sa/article-review/batches/{bid}/resume"
        resume = {"request_id": "resume-selected"}
        refused = client.post(url, headers=HEADERS, json=resume)
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "review_pairing_changed"
        assert not executor.calls
        service.route_loader = selected.loader
        assert client.post(url, headers=HEADERS, json=resume).status_code == 200
        assert executor.calls[0] == ("resume", bid, "resume-selected")
        assert batch_case[1]._batch_routes[bid].provenance.model == "claude-opus-5-5"
        assert batch_case[1]._batch_routes[bid].receipt.status == "probe_available"


def test_explicit_unchecked_batch_consent_cannot_turn_a_fixture_into_product_access(batch_case):
    with client_for(batch_case) as (client, service, executor):
        service.require_product_route = True
        frozen = preflight(client, batch_case).json()
        assert frozen["route"]["status"] == "fixture_passed" and not frozen["route"]["can_confirm_without_probe"]
        result = client.post("/sa/article-review/batches", headers=HEADERS, json=start_body(frozen, allow_unchecked_model=True))
        assert result.status_code == 409 and result.json()["detail"]["code"] == "review_live_admission_required"
        assert not executor.calls


def test_preflight_reports_unverified_upgrade_without_relabeling_receipt(batch_case, monkeypatch):
    from src.sa import article_review_route as routing
    from tests.test_sa_article_review_route import unverified_sdk_successor

    route = batch_case[2]
    old = route.receipt.model_dump(mode="json")
    newer = unverified_sdk_successor(route.provenance)
    route = route.model_copy(update={"provenance": route.provenance.model_copy(update={"sdk_version": newer})})
    batch_case = (*batch_case[:2], route, *batch_case[3:])
    monkeypatch.setattr(routing, "version", lambda _: newer)
    with client_for(batch_case) as (client, service, executor):
        result = preflight(client, batch_case)
        assert result.status_code == 200, result.text
        compatibility = result.json()["route"]["sdk_compatibility"]
        assert compatibility["status"] == "unverified"
        assert compatibility["version"] == newer
        assert compatibility["evidence_sdk_version"] == old["pairing"]["sdk_version"]
        assert route.receipt.model_dump(mode="json") == old
        assert not executor.calls


def test_capabilities_read_never_resolves_model_or_exposes_grant(batch_case):
    with client_for(batch_case) as (client, service, executor):
        def forbidden():
            raise AssertionError("capabilities are local grant metadata, not model admission")
        service.route_loader = forbidden
        result = client.get("/sa/article-review/capabilities", headers=HEADERS)
        assert result.status_code == 200
        assert result.json() == dict(actor="operator", can_write=True, can_spend=True, target="copy")
        # Same-origin browser GETs omit Origin; this is nominal grant metadata,
        # not authorization to execute an origin-less POST.
        same_origin = client.get("/sa/article-review/capabilities", headers={"x-arkscope-token": HEADERS["x-arkscope-token"]})
        assert same_origin.json() == result.json()
        readonly = client.get("/sa/article-review/capabilities", headers={"x-arkscope-token": "readonly-test-only-token"})
        assert readonly.json() == dict(actor="reader", can_write=False, can_spend=False, target="copy")
        assert executor.calls == []


@pytest.mark.parametrize('channel', ['chatgpt', 'claude'])
def test_subscription_rejects_transport_resend_at_start(batch_case, tmp_path, channel):
    from src.sa.article_review_route import resolve_review_route
    from tests.test_sa_article_review_route import CHANNELS, context
    from tests.test_sa_article_review_batches import preview, start
    ctx = context(tmp_path / channel, next(value for value in CHANNELS if value[2] == channel))
    case = (*batch_case[:2], resolve_review_route(**ctx), batch_case[3], ctx)
    with client_for(case) as (client, service, executor):
        pre = preflight(client, case).json()
        assert pre['transport_retry']['available'] is False
        assert pre['transport_retry']['enabled'] is False
        assert pre['concurrency'] == dict(default=1, minimum=1, maximum=1)
        before = list(case[0].iterdump())
        result = client.post('/sa/article-review/batches', headers=HEADERS,
            json=start_body(pre, transport_retry_enabled=True))
        assert result.status_code == 409, result.text
        assert result.json()['detail']['code'] == 'review_transport_retry_api_only'
        assert not executor.calls and list(case[0].iterdump()) == before
    with pytest.raises(ValueError, match='^review_transport_retry_api_only$'):
        start(case, preview(case), selected_policy=policy(transport_retry_enabled=True))
    assert list(case[0].iterdump()) == before


@pytest.mark.parametrize("changes", [{"can_write": False}, {"can_spend": False}, {"application": False}])
def test_application_write_and_spend_grants_are_independent(batch_case, changes):
    before = list(batch_case[0].iterdump())
    with client_for(batch_case, grant_changes=changes) as (client, _, executor):
        pre = preflight(client, batch_case).json()
        response = client.post("/sa/article-review/batches", headers=HEADERS, json=start_body(pre))
        assert response.status_code == 403
        assert list(batch_case[0].iterdump()) == before and executor.calls == []


def test_readonly_external_and_untrusted_origin_cannot_write(batch_case):
    with client_for(batch_case) as (client, _, executor):
        pre = preflight(client, batch_case).json()
        for headers in ({**HEADERS, "x-arkscope-token": "readonly-test-only-token"},
                        {**HEADERS, "origin": "https://untrusted.invalid"},
                        {"x-arkscope-token": HEADERS["x-arkscope-token"]}):
            result = client.post("/sa/article-review/batches", headers=headers, json=start_body(pre))
            assert result.status_code == 403
        assert executor.calls == []


@pytest.mark.parametrize("change", [{"profile_id": "forged"}, {"scope": {}}, {"extra": True}])
def test_start_rejects_client_added_authority(batch_case, change):
    with client_for(batch_case) as (client, _, executor):
        pre = preflight(client, batch_case).json()
        assert client.post("/sa/article-review/batches", headers=HEADERS,
                           json={**start_body(pre), **change}).status_code == 422
        assert executor.calls == []


def test_start_lost_response_replay_wakes_once_and_keeps_owner_idempotency(batch_case):
    with client_for(batch_case) as (client, service, executor):
        pre = preflight(client, batch_case).json()
        body = start_body(pre)
        first = client.post("/sa/article-review/batches", headers=HEADERS, json=body)
        assert first.status_code == 200, first.text
        second = client.post("/sa/article-review/batches", headers=HEADERS, json=body)
        assert first.json() == second.json()
        assert executor.calls == [("run", first.json()["batch_id"])]
        invalid_opt_in = client.post(f'/sa/article-review/batches/{first.json()["batch_id"]}/resume',
            headers=HEADERS, json={"request_id": "invalid-opt-in", "use_per_request_limits": "yes"})
        assert invalid_opt_in.status_code == 422 and len(executor.calls) == 1
        forged = {**body, "policy": policy(actor="other").model_dump(mode="json")}
        assert client.post("/sa/article-review/batches", headers=HEADERS, json=forged).status_code == 403
        # Same request ID cannot silently authorize a different budget.
        changed = {**body, "policy": policy(max_calls=17).model_dump(mode="json")}
        assert client.post("/sa/article-review/batches", headers=HEADERS, json=changed).status_code == 409
        cancelled = client.post(f'/sa/article-review/batches/{first.json()["batch_id"]}/cancel',
            headers=HEADERS, json={"request_id": "cancel-http"})
        assert cancelled.status_code == 200 and cancelled.json()["state"] == "cancelled"


def test_unknown_pairing_is_bounded_and_does_not_create_batch(batch_case):
    with client_for(batch_case) as (client, service, executor):
        def unavailable():
            raise ValueError("review_admission_required")
        service.route_loader = unavailable
        result = preflight(client, batch_case)
        assert result.status_code == 409
        assert result.json() == {"detail": {"code": "review_admission_required"}}
        assert executor.calls == []
        assert batch_case[0].execute("SELECT count(*) FROM sa_article_review_batches").fetchone()[0] == 0


def test_http_normal_stop_does_not_cancel_inflight_task(batch_case):
    with client_for(batch_case) as (client, service, executor):
        body = start_body(preflight(client, batch_case).json())
        started = client.post("/sa/article-review/batches", headers=HEADERS, json=body).json()
        bid = started["batch_id"]
        response = client.post(f"/sa/article-review/batches/{bid}/stop", headers=HEADERS,
                               json={"request_id": "drain-http"})
        assert response.status_code == 200 and response.json()["state"] == "draining"
        assert ("stop", bid, "drain-http") in executor.calls
        assert not service.tasks[bid].done() and not service.tasks[bid].cancelled()
        denied = client.post(f"/sa/article-review/batches/{bid}/stop",
            headers={"x-arkscope-token": "readonly-test-only-token"}, json={"request_id": "unapproved"})
        assert denied.status_code == 403


@pytest.mark.parametrize("execution", [None, "ready", "interrupted"])
def test_lost_start_can_be_read_after_process_recreation_without_implicit_resume(batch_case, execution):
    from src.sa.article_review_executor import _change
    with client_for(batch_case) as (client, _, _):
        body = start_body(preflight(client, batch_case).json())
        first = client.post("/sa/article-review/batches", headers=HEADERS, json=body).json()
        if execution is not None:
            _change(batch_case[1], first["batch_id"], AT,
                    lambda s, _: s.update(state=execution, running=False, pid=None))
    with client_for(batch_case) as (client, service, executor):
        assert not service.tasks and not service.woken_requests and not service.preflights
        before = list(batch_case[0].iterdump())
        result = client.post("/sa/article-review/batches", headers=HEADERS, json=body)
        assert result.status_code == 200, result.text
        client.portal.call(asyncio.sleep, 0)
        assert result.json() == first and executor.calls == []
        assert not service.tasks and not service.woken_requests
        assert list(batch_case[0].iterdump()) == before


def test_preflight_request_id_conflicts_for_different_scope(batch_case):
    with client_for(batch_case) as (client, service, executor):
        original = preflight(client, batch_case)
        assert original.status_code == 200
        before = list(batch_case[0].iterdump())
        other = dict(mode="articles", article_ids=["a000"],
                     targets=[t.model_dump(mode="json") for t in batch_case[3].targets])
        conflict = preflight(client, batch_case, scope=other)
        assert conflict.status_code == 409
        assert conflict.json() == {"detail": {"code": "review_request_replay_conflict"}}
        assert preflight(client, batch_case).json() == original.json()
        assert len(service.preflights) == 1 and executor.calls == []
        assert list(batch_case[0].iterdump()) == before
        accepted = preflight(client, batch_case, request_id="other-scope", scope=other)
        assert accepted.status_code == 200 and accepted.json()["scope"]["mode"] == "articles"


def test_http_preflight_rejects_fixture_scope(batch_case):
    with client_for(batch_case) as (client, service, executor):
        before = list(batch_case[0].iterdump())
        scope = batch_case[3].model_dump(mode="json")
        scope["allow_v12_fixture_state"] = True
        result = preflight(client, batch_case, scope=scope)
        assert result.status_code == 409
        assert result.json() == {"detail": {"code": "review_fixture_scope_forbidden"}}
        assert not service.preflights and not executor.calls
        assert list(batch_case[0].iterdump()) == before
        assert preflight(client, batch_case).status_code == 200


@pytest.mark.parametrize("state", ["interrupted", "cancelled", "completed", "deferred"])
def test_wake_ignores_nonready_journal(batch_case, state):
    from src.sa.article_review_executor import _change
    with client_for(batch_case) as (client, service, _):
        body = start_body(preflight(client, batch_case).json())
        bid = client.post("/sa/article-review/batches", headers=HEADERS, json=body).json()["batch_id"]
    _change(batch_case[1], bid, AT, lambda s, _: s.update(state=state))
    with client_for(batch_case) as (client, service, executor):
        before = list(batch_case[0].iterdump())
        async def wake():
            service._wake(bid, "fresh-wake")
            await asyncio.sleep(0)
        client.portal.call(wake)
        assert executor.calls == [] and not service.tasks and not service.woken_requests
        assert list(batch_case[0].iterdump()) == before


def test_changed_store_binding_rejects_authenticated_request(batch_case, monkeypatch):
    with client_for(batch_case) as (client, service, executor):
        path = "/sa/article-review/capabilities"
        assert client.get(path, headers=HEADERS).status_code == 200
        before = list(batch_case[0].iterdump())
        wrong = service.store.identity.model_copy(update={"source_store_id": "00000000-0000-0000-0000-000000000001"})
        monkeypatch.setattr(service.store, "identity", wrong)
        result = client.get(path, headers=HEADERS)
        assert result.status_code == 409
        assert result.json() == {"detail": {"code": "review_application_binding_changed"}}
        assert list(batch_case[0].iterdump()) == before and executor.calls == []


def test_concurrent_double_click_uses_one_durable_batch_and_worker(batch_case):
    from concurrent.futures import ThreadPoolExecutor
    with client_for(batch_case) as (client, _, executor):
        body = start_body(preflight(client, batch_case).json())
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(client.post, "/sa/article-review/batches", headers=HEADERS, json=body) for _ in range(2)]
            responses = [future.result() for future in futures]
        assert all(r.status_code == 200 for r in responses)
        assert responses[0].json() == responses[1].json()
        assert len(executor.calls) == 1


def test_startup_recovery_marks_dead_journal_without_waking(batch_case):
    from src.sa.article_review_executor import ReviewExecutor, _change, execution_state
    with client_for(batch_case) as (client, service, executor):
        body = start_body(preflight(client, batch_case).json())
        bid = client.post("/sa/article-review/batches", headers=HEADERS, json=body).json()["batch_id"]
        client.portal.call(service.close)
        _change(batch_case[1], bid, AT, lambda s, _: s.update(running=True, pid=999999999))
        executor._quiescent = ReviewExecutor._quiescent
        calls = list(executor.calls)
        service.recover()
        state = execution_state(batch_case[1], bid)
        assert state["state"] == "interrupted" and not state["running"]
        assert state["errors"]["execution"] == "review_process_interrupted"
        assert executor.calls == calls


def test_startup_pins_crashed_transport_prefix_without_dispatch(batch_case):
    from src.sa.article_review_executor import _change, execution_state
    from src.sa.article_review_store import _bytes
    from src.sa.article_review_transport_journal import AttemptJournal, read_private_attempts
    from tests.test_sa_article_review_executor import setup
    executor, fake, bid = setup(batch_case)
    asyncio.run(executor.run(bid))
    store = executor.store
    state = execution_state(store, bid)
    key, step = next((k, s) for k, s in state['steps'].items() if k.startswith('dossier:'))
    identity = {field: step[field] for field in ('batch_id', 'unit_id', 'request_sha256')}
    journal = AttemptJournal(store.assets, {**identity, 'round': 0}, step['transport_archive'])
    journal.append({'kind': 'attempt_start'}, None, 'synthetic')
    start = store.assets.put_blob(_bytes(journal.descriptor()))
    store.prepare_objects((dict(digest=start, kind='output'),))
    def crashed(value, conn):
        from src.sa.article_review_execution_state import queue_cleanup
        value.update(state='ready', running=True, pid=999999999, process_identity=None)
        value['steps'][key].update(state='interrupted', transport_archive=start)
        store.pin(conn, owner_type='batch', owner_id=step['batch_id'], digests=(start,))
        queue_cleanup(conn, batch_id=bid, stage_key=key, descriptor=journal.descriptor(), head=start, now=AT.isoformat())
    _change(store, bid, executor.clock(), crashed)
    journal.append({'kind': 'raw_chunk'}, b'prefix before synthetic process death', 'synthetic')
    journal.close()
    service = api().ReviewApplication(store=store, binding=store.identity,
        route_loader=lambda: batch_case[2], executor=executor, clock=lambda: AT, grants=())
    calls = len(fake.calls)
    service.recover()
    state = execution_state(store, bid)
    head = state['steps'][key]['transport_archive']
    assert state['state'] == 'interrupted' and not state['running']
    assert head != start
    assert json.loads(store.assets.read_blob(head))['status'] == 'sealed_unfinished'
    rows = list(read_private_attempts(store.assets, head))
    assert rows[-2]['data'] == b'prefix before synthetic process death'
    assert rows[-1]['event']['kind'] == 'archive_unfinished'
    service.recover()
    assert execution_state(store, bid) == state
    assert len(fake.calls) == calls and not service.tasks and not service.recovery_issues


def local_process_identity(pid=None):
    # /proc's comm may contain spaces and parentheses; fields follow its last ')'.
    pid = os.getpid() if pid is None else pid
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return dict(pid=pid, start_ticks=fields[19],
                boot_id=Path("/proc/sys/kernel/random/boot_id").read_text().strip(),
                instance_nonce="fixture-instance")


@pytest.mark.parametrize("condition", ["live", "reused", "old_boot", "foreign", "legacy", "dead"])
def test_startup_process_identity_preserves_progress_and_continues(batch_case, monkeypatch, condition):
    from src.sa.article_review_executor import ReviewExecutor, _change, execution_state, create_stage
    with client_for(batch_case) as (client, service, executor):
        body = start_body(preflight(client, batch_case).json())
        bids = [client.post("/sa/article-review/batches", headers=HEADERS,
                json={**body, "request_id": "identity-" + str(i)}).json()["batch_id"] for i in range(2)]
        client.portal.call(service.close)
        bid, later = sorted(bids)
        identity = local_process_identity()
        if condition == "reused":
            identity["start_ticks"] = str(int(identity["start_ticks"]) + 1)
        if condition == "old_boot":
            identity["boot_id"] = "previous-boot"
        pid = 999999999 if condition == "dead" else os.getpid()
        identity["pid"] = pid
        uid = batch_case[0].execute("SELECT unit_id FROM sa_article_review_units WHERE batch_id=? LIMIT 1", (bid,)).fetchone()[0]
        child, _ = create_stage(batch_case[1], root_batch_id=bid, unit_id=uid, stage="dossier",
            value={"operation": "read_article"}, dependencies=(), attempt=1, now=AT)
        def running(state, _):
            state.update(running=True, pid=pid, process_identity=None if condition == "legacy" else identity)
            state["steps"]["dossier:identity"] = dict(state="dispatching", batch_id=child["batch_id"], unit_id=uid)
            state["errors"]["previous-unit"] = "review_candidate_incomplete"
        before = _change(batch_case[1], bid, AT, running)
        assert batch_case[1].claim_dispatch(child["batch_id"], uid, expected_state="queued", parent_batch_id=bid)
        _change(batch_case[1], later, AT, lambda s, _: s.update(running=True, pid=999999999))
        if condition == "foreign":
            kill = os.kill
            def foreign(pid, signal):
                if pid == os.getpid():
                    raise PermissionError("private foreign process details")
                return kill(pid, signal)
            monkeypatch.setattr(os, "kill", foreign)
        executor._quiescent = ReviewExecutor._quiescent
        calls = list(executor.calls)
        service.recover()
        after = execution_state(batch_case[1], bid)
        for key in ("steps", "usage", "receipts", "requests", "token_reservations"):
            assert after[key] == before[key]
        assert after["errors"]["previous-unit"] == before["errors"]["previous-unit"]
        if condition in {"dead", "reused", "old_boot"}:
            assert after["state"] == "interrupted" and not after["running"]
            assert after["errors"]["execution"] == "review_process_interrupted"
            assert batch_case[1].get_unit(child["batch_id"], uid)["state"] == "interrupted"
        else:
            assert after["state"] == before["state"] and after["running"]
            assert after["pid"] == pid and after["process_identity"] == before["process_identity"]
            assert batch_case[1].get_unit(child["batch_id"], uid)["state"] == "running"
            if condition == "live":
                assert after == before
            else:
                assert after["recovery"] == dict(status="manual_intervention", reason="review_process_identity_uncertain")
        assert execution_state(batch_case[1], later)["state"] == "interrupted"
        service.recover()
        assert execution_state(batch_case[1], bid) == after
        assert executor.calls == calls


def test_executor_claim_records_process_identity_before_work(batch_case):
    from src.sa.article_review_executor import execution_state
    from tests.test_sa_article_review_executor import setup
    executor, _, bid = setup(batch_case)
    observed = []
    prepare = executor.image_preparer
    async def inspect_claim(article, **kwargs):
        observed.append(execution_state(batch_case[1], bid))
        return await prepare(article, **kwargs)
    executor.image_preparer = inspect_claim
    result = asyncio.run(executor.run(bid))
    assert result["state"] == "completed"
    assert observed
    expected = local_process_identity()
    for state in observed:
        identity = state.get("process_identity")
        assert identity, "claim must persist more than a recyclable PID"
        assert state["running"] and state["pid"] == identity["pid"] == expected["pid"]
        assert identity["start_ticks"] == expected["start_ticks"]
        assert identity["boot_id"] == expected["boot_id"]
        assert identity["instance_nonce"]
    assert len({s["process_identity"]["instance_nonce"] for s in observed}) == 1


@pytest.mark.parametrize("corruption", ["missing_running", "missing_revision", "revision_type",
                                      "errors_type", "steps_type", "step_type", "empty_object", "step_batch_type"])
def test_startup_corrupt_checkpoint_is_isolated_and_preserved(batch_case, corruption):
    from copy import deepcopy
    from src.sa.article_review_executor import ReviewExecutor, _change, execution_state
    with client_for(batch_case) as (client, service, executor):
        body = start_body(preflight(client, batch_case).json())
        bids = [client.post("/sa/article-review/batches", headers=HEADERS,
                json={**body, "request_id": "corrupt-" + str(i)}).json()["batch_id"] for i in range(2)]
        client.portal.call(service.close)
        bid, later = sorted(bids)
        state = _change(batch_case[1], bid, AT, lambda s, _: s.update(running=True, pid=999999999))
        state["revision"] += 1
        state["steps"]["dossier:retained"] = dict(state="validated", output_sha256="a" * 64)
        state["errors"]["retained"] = "review_candidate_incomplete"
        if corruption.startswith("missing_"):
            state.pop(corruption.removeprefix("missing_"))
        elif corruption == "revision_type":
            state["revision"] = "private malformed revision"
        elif corruption == "errors_type":
            state["errors"] = None
        elif corruption == "steps_type":
            state["steps"] = []
        elif corruption == "step_type":
            state["steps"]["dossier:retained"] = None
        elif corruption == "empty_object":
            state = {}
        elif corruption == "step_batch_type":
            state["steps"]["dossier:retained"]["batch_id"] = ["private malformed child"]
        original = deepcopy(state)
        store = batch_case[1]
        with store._connection(write=True) as conn:
            sha = conn.execute("SELECT manifest_sha256 FROM sa_article_review_batches WHERE batch_id=?", (bid,)).fetchone()[0]
            checkpoint = conn.execute("SELECT checkpoint_id FROM sa_article_review_execution_heads WHERE batch_id=?", (bid,)).fetchone()[0]
            encoded = json.dumps(state)
            conn.execute("UPDATE sa_article_review_checkpoints SET state_json=? WHERE checkpoint_id=?", (encoded, checkpoint))
        _change(store, later, AT, lambda s, _: s.update(running=True, pid=999999999))
        executor._quiescent = ReviewExecutor._quiescent
        calls = list(executor.calls)
        service.recover()
        assert service.recovery_issues[bid] == "review_recovery_unavailable"
        if corruption == "empty_object":
            with pytest.raises(ValueError, match="^review_execution_state_invalid$"):
                execution_state(store, bid)
            after = None
        else:
            after = execution_state(store, bid)
        if corruption != "empty_object":
            assert after == original
        assert batch_case[0].execute("SELECT state_json FROM sa_article_review_checkpoints WHERE checkpoint_id=?",
                                     (checkpoint,)).fetchone()[0] == encoded
        assert execution_state(store, later)["state"] == "interrupted"
        with store._connection() as conn:
            retained = tuple(conn.iterdump())
        service.recover()
        if corruption == "empty_object":
            with pytest.raises(ValueError, match="^review_execution_state_invalid$"):
                execution_state(store, bid)
        else:
            assert execution_state(store, bid) == after
        with store._connection() as conn:
            assert tuple(conn.iterdump()) == retained
        assert executor.calls == calls


def test_quiescence_uses_independent_process_lifetime():
    import subprocess
    import sys
    from src.sa.article_review_executor import ReviewExecutor
    with subprocess.Popen([sys.executable, "-c", "import sys; print('ready', flush=True); sys.stdin.read()"],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as child:
        try:
            assert child.stdout.readline().strip() == "ready"
            state = dict(running=True, pid=child.pid, process_identity=local_process_identity(child.pid))
            with pytest.raises(ValueError, match="^review_executor_not_quiescent$"):
                ReviewExecutor._quiescent(state)
            child.stdin.close()
            assert child.wait(timeout=5) == 0
            assert ReviewExecutor._quiescent(state) is None
        finally:
            if child.poll() is None:
                child.stdin.close()
                child.wait(timeout=5)


@pytest.mark.parametrize("pid", [None, -1, 0, True, "123", 2**70])
def test_quiescence_invalid_pid_is_uncertain_without_signalling(monkeypatch, pid):
    from src.sa.article_review_executor import ReviewExecutor
    def forbidden(*args):
        pytest.fail("invalid PID must not address a process or process group")
    monkeypatch.setattr(os, "kill", forbidden)
    with pytest.raises(ValueError, match="^review_process_identity_uncertain$"):
        ReviewExecutor._quiescent(dict(running=True, pid=pid))


@pytest.mark.parametrize("error", [PermissionError, FileNotFoundError, ValueError, IndexError])
def test_quiescence_unreadable_process_stamp_is_uncertain(monkeypatch, error):
    from src.sa import article_review_process as process
    from src.sa.article_review_executor import ReviewExecutor
    identity = local_process_identity()
    def unavailable(pid):
        raise error("private process detail")
    monkeypatch.setattr(process, "_stamp", unavailable)
    with pytest.raises(ValueError, match="^review_process_identity_uncertain$"):
        ReviewExecutor._quiescent(dict(running=True, pid=os.getpid(), process_identity=identity))


def test_claim_without_reliable_identity_cannot_dispatch(batch_case, monkeypatch):
    from src.sa import article_review_process as process
    from src.sa.article_review_executor import execution_state
    from tests.test_sa_article_review_executor import setup
    executor, fake, bid = setup(batch_case)
    def unavailable(pid):
        raise PermissionError("private process detail")
    monkeypatch.setattr(process, "_stamp", unavailable)
    before = list(batch_case[0].iterdump())
    with pytest.raises(ValueError, match="^review_process_identity_uncertain$"):
        asyncio.run(executor.run(bid))
    assert not fake.calls and execution_state(batch_case[1], bid) is None
    assert list(batch_case[0].iterdump()) == before


def test_service_requires_exact_explicit_binding(batch_case):
    module = api()
    store = batch_case[1]
    wrong = store.identity.model_copy(update={"profile_id": "00000000-0000-0000-0000-000000000001"})
    with pytest.raises(ValueError, match="binding"):
        module.ReviewApplication(store=store, binding=wrong, route_loader=lambda: batch_case[2],
            executor=IdleExecutor(store), clock=lambda: AT, grants=())


def test_stored_http_reads_equal_canonical_reader_and_do_not_wake(research_case, batch_case, monkeypatch):
    from src.sa.article_review_reader import read_review, read_review_evidence, read_article_research
    conn, store, target, bid, _ = research_case
    before = list(conn.iterdump())
    with client_for(batch_case) as (client, service, executor):
        def forbidden(*args):
            raise AssertionError("stored HTTP read must not wake an executor")
        monkeypatch.setattr(service, "_wake", forbidden)
        response = client.get(f"/sa/article-review/batches/{bid}?limit=1", headers=HEADERS)
        assert response.json() == read_review(store.db_path, batch_id=bid, limit=1)
        did = read_article_research(store.db_path, target=target)["rows"][0]["evidence_ref"]["decision_id"]
        response = client.get(f"/sa/article-review/decisions/{did}/evidence?limit=1&text_limit=50", headers=HEADERS)
        assert response.json() == read_review_evidence(store.db_path, decision_id=did, limit=1, text_limit=50)
        assert len(response.content) <= 8000 and executor.calls == []
        assert list(conn.iterdump()) == before


def test_uninstalled_application_is_closed_even_when_legacy_api_auth_optional():
    app = FastAPI()
    app.include_router(api().router)
    with TestClient(app) as client:
        assert client.get("/sa/article-review/batches/missing", headers=HEADERS).status_code == 503


def human_action(target, **changes):
    result = dict(kind="set_focus", target=target.model_dump(mode="json"), article_id=None,
        role=None, subtype=None, event_id=None, selected_stock_link_ids=[], selected_background_relation_ids=[],
        selected_decision_ids=[], reason="Explicit application correction", actor="operator")
    result.update(changes)
    if result["kind"] in {"set_focus", "clear_focus_override"}:
        result.setdefault("focus_slot", "entry_main")
    return result


def test_human_focus_uses_same_owner_and_checks_before_image_and_actor(batch_case):
    with client_for(batch_case) as (client, _, executor):
        action = human_action(batch_case[3].targets[0])
        before = dict(stock_links=[], background_relations=[], focus_overrides=[])
        body = dict(request_id="human-focus", action=action, expected_before=before)
        response = client.post("/sa/article-review/relationships/human", headers=HEADERS, json=body)
        assert response.status_code == 200, response.text
        assert client.post("/sa/article-review/relationships/human", headers=HEADERS, json=body).json() == response.json()
        saved = list(batch_case[0].iterdump())
        assert client.post("/sa/article-review/relationships/human", headers=HEADERS,
            json={**body, "request_id": "stale-before"}).status_code == 409
        assert client.post("/sa/article-review/relationships/human", headers=HEADERS,
            json={**body, "action": {**action, "actor": "not-granted"}}).status_code == 403
        assert client.post("/sa/article-review/relationships/human", headers={**HEADERS,
            "x-arkscope-token": "readonly-test-only-token"}, json=body).status_code == 403
        assert list(batch_case[0].iterdump()) == saved and executor.calls == []


def test_background_correction_uses_preview_and_preserves_model_origin(research_case, batch_case):
    conn, _, target, _, _ = research_case
    old = dict(conn.execute("SELECT * FROM sa_article_background_relations WHERE tier='background'").fetchone())
    action = human_action(target, kind="correct_background", article_id=old["article_id"], tier="incidental",
        selected_background_relation_ids=[old["relation_id"]], selected_decision_ids=[old["model_decision_id"]])
    with client_for(batch_case) as (client, _, executor):
        original = list(conn.iterdump())
        preview = client.post("/sa/article-review/relationships/preview", headers=HEADERS,
            json=dict(request_id="human-preview", action=action))
        assert preview.status_code == 200, preview.text
        assert list(conn.iterdump()) == original
        response = client.post("/sa/article-review/relationships/human", headers=HEADERS,
            json=dict(request_id="human-context", action=preview.json()["action"], expected_before=preview.json()["before"]))
        assert response.status_code == 200, response.text
        active = dict(conn.execute("SELECT * FROM sa_article_background_relations WHERE supersedes_relation_id=?",
                                  (old["relation_id"],)).fetchone())
        assert active["tier"] == "incidental" and active["model_decision_id"] == old["model_decision_id"]
        assert active["human_decision_id"] and executor.calls == []
        next_action = {**action, "tier": "background", "selected_background_relation_ids": [active["relation_id"]]}
        next_preview = client.post("/sa/article-review/relationships/preview", headers=HEADERS,
            json=dict(request_id="second-preview", action=next_action)).json()
        assert set(next_preview["action"]["selected_decision_ids"]) == {active["human_decision_id"], active["model_decision_id"]}
        second = client.post("/sa/article-review/relationships/human", headers=HEADERS,
            json=dict(request_id="second-correction", action=next_preview["action"], expected_before=next_preview["before"]))
        assert second.status_code == 200, second.text


@pytest.mark.parametrize("kind", ["set_focus", "reject_relationship"])
def test_minimal_ui_correction_preview_carries_actual_role_and_provenance(research_case, batch_case, kind):
    conn, _, target, _, _ = research_case
    link = dict(conn.execute("SELECT * FROM sa_pick_article_links WHERE article_id='a000' AND revoked_at IS NULL").fetchone())
    action = human_action(target, kind=kind, article_id="a000", selected_stock_link_ids=[link["link_id"]])
    with client_for(batch_case) as (client, _, executor):
        original = list(conn.iterdump())
        preview = client.post("/sa/article-review/relationships/preview", headers=HEADERS,
            json=dict(request_id="ui-preview", action=action))
        assert preview.status_code == 200, preview.text
        assert list(conn.iterdump()) == original
        data = preview.json()
        assert data["action"]["target"] == action["target"]
        assert data["action"]["selected_stock_link_ids"] == action["selected_stock_link_ids"]
        assert data["action"]["article_id"] == action["article_id"]
        assert data["action"]["role"] == link["role"]
        assert data["action"]["selected_decision_ids"]
        for field, invalid in [("role", "exit"), ("selected_decision_ids", ["not-selected"] )]:
            rejected = client.post("/sa/article-review/relationships/preview", headers=HEADERS,
                json=dict(request_id="invalid-" + field, action={**action, field: invalid}))
            assert rejected.status_code == 409, rejected.text
            assert list(conn.iterdump()) == original
        response = client.post("/sa/article-review/relationships/human", headers=HEADERS,
            json=dict(request_id="ui-apply", action=data.get("action", action), expected_before=data.get("before", data)))
        assert response.status_code == 200, response.text
        assert executor.calls == []


def test_promotion_uses_server_held_seal_not_uploaded_approval(batch_case, tmp_path):
    from dataclasses import replace
    from src.sa.article_review_store import ReviewStore
    from src.sa.article_review_promotion import seal_audit
    from tests.test_sa_article_review_promotion import target_copy, target_assets, audited
    from tests.test_sa_article_review_executor import setup
    target, instance = target_copy(batch_case, tmp_path)
    try:
        executor, fake, bid = setup(batch_case)
        asyncio.run(executor.run(bid))
        manifest, audit, approval = audited(batch_case, bid, instance)
        sealed = seal_audit(manifest=manifest, audit=audit, approval=approval)
        store = ReviewStore(tmp_path / "target.db", target_assets(target))
        case = (target, store, *batch_case[2:])
        with client_for(case) as (client, service, idle):
            body = dict(request_id=approval.approval_id)
            path = f"/sa/article-review/promotions/{sealed.seal_sha256}/apply"
            assert client.post(path, headers=HEADERS, json=body).status_code == 403
            service.promotions[sealed.seal_sha256] = sealed
            assert client.post(path, headers=HEADERS, json={**body, "sealed": sealed.model_dump(mode="json")}).status_code == 422
            assert client.post(path, headers=HEADERS, json={"request_id": "wrong-approval"}).status_code == 409
            original_grants = service.grants
            service.grants = (replace(original_grants[0], actor="different-operator"), *original_grants[1:])
            before = list(target.iterdump())
            rejected = client.post(path, headers=HEADERS, json=body)
            assert rejected.status_code == 403
            assert rejected.json() == {"detail": {"code": "review_promotion_not_authorized"}}
            assert list(target.iterdump()) == before
            service.grants = original_grants
            response = client.post(path, headers=HEADERS, json=body)
            assert response.status_code == 200, response.text
            assert response.json()["receipts"][0]["status"] == "applied"
            assert client.post(path, headers=HEADERS, json=body).json() == response.json()
            assert idle.calls == [] and target.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        target.close()


def test_human_preview_rejects_actor_other_than_grant(batch_case):
    with client_for(batch_case) as (client, _, executor):
        action = human_action(batch_case[3].targets[0])
        before = list(batch_case[0].iterdump())
        path = "/sa/article-review/relationships/preview"
        accepted = client.post(path, headers=HEADERS, json=dict(request_id="preview-good", action=action))
        assert accepted.status_code == 200, accepted.text
        rejected = client.post(path, headers=HEADERS,
            json=dict(request_id="preview-other", action={**action, "actor": "other"}))
        assert rejected.status_code == 403
        assert rejected.json() == {"detail": {"code": "review_actor_mismatch"}}
        assert list(batch_case[0].iterdump()) == before and executor.calls == []


def test_private_asset_http_is_referenced_raster_only(research_case, batch_case):
    from io import BytesIO
    from PIL import Image
    from src.sa.article_review_reader import read_article_research, read_review_evidence
    _, store, target, _, _ = research_case
    did = read_article_research(store.db_path, target=target)["rows"][0]["evidence_ref"]["decision_id"]
    evidence = read_review_evidence(store.db_path, decision_id=did)
    raster = next(r for r in evidence["rows"] if r["kind"] == "image")
    with client_for(batch_case) as (client, _, executor):
        path = f'/sa/article-review/assets/{raster["decoded_pixel_sha256"]}?decision_id={did}'
        assert client.get(path).status_code == 401
        response = client.get(path, headers=HEADERS)
        assert response.status_code == 200, response.text
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["content-type"] == "image/png"
        image = Image.open(BytesIO(response.content))
        assert image.size == (raster["width"], raster["height"])
        assert client.get(path.replace(did, "unreferenced"), headers=HEADERS).status_code == 404
        assert client.get(f'/sa/article-review/assets/{"a" * 64}?decision_id={did}', headers=HEADERS).status_code == 404
        assert executor.calls == []


def test_bound_http_reader_never_switches_to_ambient_asset_root(research_case, batch_case, monkeypatch, tmp_path):
    _, _, _, bid, _ = research_case
    with client_for(batch_case) as (client, _, _):
        first = client.get(f"/sa/article-review/batches/{bid}?limit=1", headers=HEADERS)
        monkeypatch.setenv("ARKSCOPE_ARTICLE_REVIEW_DIR", str(tmp_path / "wrong-assets"))
        assert client.get(f"/sa/article-review/batches/{bid}?limit=1", headers=HEADERS).json() == first.json()
        assert not (tmp_path / "wrong-assets").exists()


def test_claude_http_requires_server_approved_reservation_basis(batch_case, tmp_path):
    from tests.test_sa_article_review_executor import claude_case
    from tests.test_sa_article_review_token_budget import basis
    case = claude_case(batch_case, tmp_path)
    with client_for(case) as (client, service, executor):
        pre = preflight(client, case).json()
        body = start_body(pre,
                          claude_price_basis=basis().model_dump(mode="json"))
        before = list(case[0].iterdump())
        rejected = client.post("/sa/article-review/batches", headers=HEADERS, json=body)
        assert rejected.status_code == 409
        assert rejected.json()["detail"]["code"] == "review_approved_token_basis_required"
        assert not executor.calls and list(case[0].iterdump()) == before
        service.claude_price_basis = basis()
        pre = preflight(client, case).json()
        assert pre["usage"]["token_assurance"] == "APPROXIMATE"
        assert pre["usage"]["input_tokens"] == 36_000_000
        body["policy"]["claude_price_basis"]["input_usd_per_million_tokens_min"] = 200.0
        assert client.post("/sa/article-review/batches", headers=HEADERS, json=body).status_code == 409
        body["policy"]["claude_price_basis"] = pre["claude_price_basis"]
        accepted = client.post("/sa/article-review/batches", headers=HEADERS, json=body)
        assert accepted.status_code == 200, accepted.text
        client.portal.call(asyncio.sleep, 0)
        assert len(executor.calls) == 1
