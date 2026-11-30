"""Incident discovery and leftover bodies remain durable within the approved bounds."""

import pytest
import json

from src.sa.market_news_recovery import MarketNewsRecoveryService, MarketNewsRecoveryError
from tests.test_sa_market_news_recovery import _service, _manifest, _row
from tests.test_sa_extension_popup import _run_background_probe


def discovery(*, reached=True, count=0):
    return {
        "newly_discovered_metadata_count": count,
        "newly_discovered_detail_saved_count": 0,
        "reached_interval_start": reached,
        "stop_reason": "window_start_reached" if reached else "round_limit",
        "unresolved_interval": None if reached else {
            "start_at": "2026-07-24T12:00:00+00:00", "end_at": "2026-07-25T12:00:00+00:00",
        },
    }


def test_unreached_interval_is_not_complete_even_with_no_frozen_targets(tmp_path):
    service, _ = _service(tmp_path)
    manifest = _manifest(kind="incident_window")
    from src.sa.market_news_recovery import manifest_hash
    started = service.start(manifest, manifest_hash(manifest))
    final = service.finalize(started["run_id"], started["manifest_hash"], discovery=discovery(reached=False))
    assert final["derived_outcome"] == "degraded"
    assert final["status"] == "running"
    assert final["resumable"] is True
    assert final["discovery"]["unresolved_interval"] == discovery(reached=False)["unresolved_interval"]


def test_discovered_ids_survive_restart_and_skip_bodies_saved_by_another_run(tmp_path):
    service, store = _service(tmp_path, [_row(str(i)) for i in range(100)])
    manifest = _manifest(kind="incident_window")
    from src.sa.market_news_recovery import manifest_hash
    started = service.start(manifest, manifest_hash(manifest))
    args = started["run_id"], started["manifest_hash"]
    service.checkpoint_discovery(*args, news_ids=[str(i) for i in range(100)], discovery=discovery(count=100))
    for i in range(80):
        service.dal.rows[str(i)]["body_present"] = True
    continued = MarketNewsRecoveryService(service.dal, store)
    state = continued.state(args[0])
    assert len(state["pending_targets"]) == 20
    assert state["manifest"] == manifest
    partial = continued.finalize(*args)
    assert partial["status"] == "running"
    assert partial["resumable"] is True
    assert partial["pending_detail_count"] == 20
    for row in service.dal.rows.values():
        row["body_present"] = True
    done = continued.finalize(*args)
    assert done["status"] == "succeeded"
    assert done["derived_outcome"] == "complete"
    assert done["counts"]["target_total"] == 100


def test_discovered_target_accepts_checkpoint_but_other_id_does_not(tmp_path):
    service, _ = _service(tmp_path, [_row("new")])
    from src.sa.market_news_recovery import manifest_hash
    manifest = _manifest(kind="incident_window")
    start = service.start(manifest, manifest_hash(manifest))
    args = start["run_id"], start["manifest_hash"]
    service.checkpoint_discovery(*args, news_ids=["new"], discovery=discovery(count=1))
    service.checkpoint(*args, news_id="new", attempt_id="attempt", state="failed_retryable", reason_code="detail_timeout")
    with pytest.raises(MarketNewsRecoveryError, match="target_not_in_manifest"):
        service.checkpoint(*args, news_id="outside", attempt_id="outside", state="failed_retryable", reason_code="detail_timeout")
    state = service.state(start["run_id"])
    assert state["progress"]["discovered_targets"][0]["news_id"] == "new"


def test_partial_day_is_not_a_proven_interval_start():
    result = _run_background_probe(r"""
      return {
        oldest: oldestPublishedAt([{published_at:null,published_date:'2026-10-05',
          published_precision:'date',published_timezone:'UTC'}]),
        actual: oldestPublishedAt([{published_at:'2026-10-05T05:00:00Z'}])
      };
    """)
    # A whole date may overlap the cutoff. Only its exclusive end proves that
    # every possible time on that date precedes the requested boundary.
    from datetime import datetime, timezone
    assert result["oldest"] == datetime(2026, 10, 6, tzinfo=timezone.utc).timestamp() * 1000
    assert result["actual"] == datetime(2026, 10, 5, 5, tzinfo=timezone.utc).timestamp() * 1000


def test_actual_background_resumes_capped_work_without_repeating_saved_bodies():
    result = _run_background_probe(r"""
      var saved = new Set(['0']);
      var attempts = [], calls = [], closed = 0, scans = 0;
      var targets = Array.from({length:100}, (_,i) => ({news_id:String(i),pathname:'/news/'+i,body_present:false}));
      var state = {status:'running',run_id:1,manifest_hash:'a'.repeat(64),
        manifest:{kind:'incident_window',targets:[],interval:{}},progress:{attempts:[]}};
      function read() { return {...state, pending_targets:targets.filter(t=>!saved.has(t.news_id))}; }
      sendMarketNewsRecoveryNative = async function(action, payload) {
        calls.push(action);
        if (action === 'market_news_recovery_checkpoint') {
          if (payload.discovery) state.discovery = payload.discovery;
          else state.progress.attempts.push(payload);
        }
        if (action === 'market_news_recovery_finalize') state.status = 'succeeded';
        return read();
      };
      discoverMarketNewsIncident = async function() { scans++; return {news_ids:targets.map(t=>t.news_id),discovery:{reached_interval_start:true}}; };
      recoverMarketNewsTarget = async function(_, target) {
        if (saved.has(target.news_id)) throw new Error('duplicate body fetch');
        saved.add(target.news_id); attempts.push(target.news_id);
        return {state:'repaired',reason_code:'body_saved'};
      };
      cleanupCollectorTabs = async function() {};
      managedSaTabs = {create:async()=>({id:12})};
      registerCollectorTab = unregisterCollectorTab = async function() {};
      safeRemoveTab = async function() {closed++;};
      var first = await executeMarketNewsRecovery({run_id:1,manifest_hash:state.manifest_hash});
      var firstCount = attempts.length;
      saved.add('99'); // A regular sync saved this body between passes.
      var second = await executeMarketNewsRecovery({run_id:1,manifest_hash:state.manifest_hash});
      return {firstCount,firstStatus:first.status,total:attempts.length,secondStatus:second.status,scans,closed};
    """)
    assert result == {"firstCount": 80, "firstStatus": "running", "total": 98,
                      "secondStatus": "succeeded", "scans": 1, "closed": 2}


def test_discovery_cannot_expand_frozen_interval(tmp_path):
    service, _ = _service(tmp_path, [_row("outside", published_at="2026-07-26T00:00:00+00:00")])
    from src.sa.market_news_recovery import manifest_hash
    manifest = _manifest(kind="incident_window")
    state = service.start(manifest, manifest_hash(manifest))
    result = service.checkpoint_discovery(state["run_id"], state["manifest_hash"], news_ids=["outside"], discovery=discovery())
    assert result["pending_targets"] == []
    with pytest.raises(MarketNewsRecoveryError, match="discovery_invalid"):
        service.checkpoint_discovery(state["run_id"], state["manifest_hash"], news_ids=[], discovery={
            **discovery(reached=False), "unresolved_interval":{"start_at":"2020-01-01T00:00:00Z", "end_at":"2026-07-25T00:00:00Z"}})


def test_real_js_discovery_checkpoint_roundtrip_through_native_route_and_store(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.api.routes import seeking_alpha as route
    from src.api.dependencies import get_dal
    from src import sa_native_host
    from src.sa.market_news_recovery import manifest_hash
    service, _ = _service(tmp_path, [_row("new")])
    manifest = _manifest(kind="incident_window")
    state = service.start(manifest, manifest_hash(manifest))
    state["pending_targets"] = []
    payload = _run_background_probe("var state=" + json.dumps(state) + "; var found=" + json.dumps({
        "news_ids":["new"], "new_news_ids":["new"], "discovery":discovery(count=1)
    }) + r""";
      var emitted;
      sendMarketNewsRecoveryNative = async function(action, payload) {
        if (action === 'market_news_recovery_checkpoint') { emitted={action,...payload}; return {status:'error'}; }
        return state;
      };
      discoverMarketNewsIncident = async function() {return found;};
      cleanupCollectorTabs = registerCollectorTab = unregisterCollectorTab = safeRemoveTab = async function() {};
      managedSaTabs = {create:async()=>({id:12})};
      await executeMarketNewsRecovery({run_id:state.run_id,manifest_hash:state.manifest_hash});
      return emitted;
    """)
    app = FastAPI()
    app.include_router(route.router)
    app.dependency_overrides[get_dal] = lambda: service.dal
    monkeypatch.setattr(route, "_recovery_service", lambda _: service)
    with TestClient(app) as client:
        def post(path, body):
            response = client.post(path, json=body)
            assert response.status_code == 200, response.text
            return response.json()
        monkeypatch.setattr(sa_native_host, "_post_recovery_action_to_sidecar", post)
        result = sa_native_host._handle_market_news_recovery_action(payload["action"], payload)
    assert [item["news_id"] for item in result["pending_targets"]] == ["new"]
    service.dal.rows["new"]["body_present"] = True
    final = service.finalize(state["run_id"], state["manifest_hash"])
    assert final["discovery"]["newly_discovered_detail_saved_count"] == 1
    assert final["status"] == "succeeded"


def test_discovery_does_not_accept_partial_metadata_save():
    result = _run_background_probe(r"""
      managedSaTabs={update:async()=>{}};
      waitForMarketNewsPageLoad=async()=>{};
      waitForMarketNewsReady=async()=>({ok:true});
      getMarketNewsRecentIds=async()=>[];
      injectMarketNewsScraper=async()=>[{news_id:'new',published_at:'2026-07-24T12:00:00Z'}];
      sendNativeMessage2=async()=>({status:'ok',saved:0});
      try {await discoverMarketNewsIncident(12,{interval:{start_at:'2026-07-24T12:00:00Z',end_at:'2026-07-25T12:00:00Z'}});return 'accepted';}
      catch(error){return error.message;}
    """)
    assert result == "metadata_save_failed"


def test_checkpoint_rejects_missing_metadata_before_accepting_coverage(tmp_path):
    service, _ = _service(tmp_path)
    from src.sa.market_news_recovery import manifest_hash
    manifest = _manifest(kind="incident_window")
    state = service.start(manifest, manifest_hash(manifest))
    with pytest.raises(MarketNewsRecoveryError, match="discovery_metadata_unverified"):
        service.checkpoint_discovery(state["run_id"], state["manifest_hash"], news_ids=["absent"], discovery=discovery(count=1))
    assert service.state(state["run_id"])["status"] == "running"


def test_finalize_cannot_overwrite_newly_acknowledged_discovery(tmp_path, monkeypatch):
    service, store = _service(tmp_path, [_row("new")])
    from src.sa.market_news_recovery import manifest_hash
    manifest = _manifest(kind="incident_window")
    state = service.start(manifest, manifest_hash(manifest))
    service.checkpoint_discovery(state["run_id"], state["manifest_hash"], news_ids=[], discovery=discovery())
    finish = store.finish_market_news_repair
    def race(**kwargs):
        service.checkpoint_discovery(state["run_id"], state["manifest_hash"], news_ids=["new"], discovery=discovery(count=1))
        return finish(**kwargs)
    monkeypatch.setattr(store, "finish_market_news_repair", race)
    with pytest.raises(MarketNewsRecoveryError, match="repair_progress_changed"):
        service.finalize(state["run_id"], state["manifest_hash"])
    current = service.state(state["run_id"])
    assert current["status"] == "running"
    assert [target["news_id"] for target in current["pending_targets"]] == ["new"]


def test_invalidated_body_is_not_complete_based_on_frozen_presence(tmp_path):
    service, _ = _service(tmp_path, [_row("old", body_present=False)])
    from src.sa.market_news_recovery import manifest_hash
    manifest = _manifest(_row("old", body_present=True))
    state = service.start(manifest, manifest_hash(manifest))
    final = service.finalize(state["run_id"], state["manifest_hash"])
    assert final["derived_outcome"] == "degraded"
    assert final["counts"]["already_present"] == 0
