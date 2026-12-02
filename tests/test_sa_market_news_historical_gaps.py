"""Operator-selected gaps use structured receipts and never launch a live collector."""
from datetime import datetime, timedelta, timezone

import pytest

from src.sa.market_news_recovery import MarketNewsRecoveryError, build_repair_manifest, manifest_hash
from tests.test_sa_market_news_recovery import NOW, _record_extension_run, _row, _service
from tests.test_sa_news_publication_recovery import discovery
from tests.test_sa_extension_popup import _run_background_probe, _preview, _run


def anchors(store, ages):
    return [_record_extension_run(store, {"derived_outcome": "complete", "healthy_anchor_eligible": True},
                                  finished_at=(NOW - timedelta(hours=h)).isoformat()) for h in ages]


def test_historical_api_preview_and_rejected_start_do_not_initialize_job_database(tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.api.dependencies import get_dal
    from src.api.routes import seeking_alpha as route

    path = tmp_path / "absent" / "jobs.db"
    monkeypatch.setenv("ARKSCOPE_PROFILE_DB", str(path))
    app = FastAPI()
    app.include_router(route.router)
    app.dependency_overrides[get_dal] = lambda: object()
    with TestClient(app) as client:
        endpoint = route.router.prefix + "/market-news-recovery/"
        empty = client.post(endpoint + "preview", json={"kind": "historical_gaps"})
        assert empty.json() == {"status": "ok", "gaps": []}
        stale = build_repair_manifest(kind="incident_window", targets=[], source_run_ids=[1, 2], depth_days=1,
            interval={"start_at":"2000-01-01T00:00:00Z","end_at":"2000-01-02T00:00:00Z","anchor_verified":True})
        rejected = client.post(endpoint + "start", json={"manifest": stale, "manifest_hash": manifest_hash(stale)})
        assert rejected.status_code == 400 and rejected.json()["detail"]["code"] == "window_expired"
    assert not path.parent.exists()


def test_rank_and_select_past_gap_after_more_healthy_runs(tmp_path):
    service, store = _service(tmp_path)
    expired, first, second, third = anchors(store, [170, 49, 9, 1])
    _record_extension_run(store, {"derived_outcome": "degraded", "healthy_anchor_eligible": False},
                          finished_at=(NOW - timedelta(hours=35)).isoformat())
    options = service.historical_gaps()["gaps"]
    assert [gap["source_run_ids"] for gap in options] == [[first, second], [second, third]]
    assert options[0]["duration_seconds"] == 40 * 3600
    assert store.list_runs(job_name="sa_market_news_repair") == []
    preview = service.historical_gaps([first, second])
    manifest = preview["manifest"]
    assert manifest["interval"]["start_at"] == options[0]["start_at"]
    assert manifest["interval"]["end_at"] == options[0]["end_at"]
    assert 60 < manifest["bounds"]["max_list_scroll_rounds"] <= 240
    assert 600000 < manifest["bounds"]["max_list_elapsed_ms"] <= 1500000
    anchors(store, [0])
    started = service.start(manifest, preview["manifest_hash"])
    assert started["manifest"] == manifest
    service._now = lambda: NOW + timedelta(days=8)
    assert service.state(started["run_id"])["manifest_hash"] == preview["manifest_hash"]
    for ids in ([first, third], [expired, first]):
        with pytest.raises(MarketNewsRecoveryError):
            service.historical_gaps(ids)


def test_seven_days_enforced_again_at_start_no_writes(tmp_path):
    service, store = _service(tmp_path)
    ids = anchors(store, [168, 80])
    preview = service.historical_gaps(ids)
    service._now = lambda: NOW + timedelta(seconds=1)
    with pytest.raises(MarketNewsRecoveryError, match="window_expired"):
        service.start(preview["manifest"], preview["manifest_hash"])
    with pytest.raises(MarketNewsRecoveryError):
        service.historical_gaps(ids)
    assert store.list_runs(job_name="sa_market_news_repair") == []
    for h in (-3, 169):
        at = (NOW - timedelta(hours=h)).isoformat()
        manifest = build_repair_manifest(kind="incident_window", targets=[], interval={
            "start_at": at, "end_at": at, "anchor_verified": False})
        with pytest.raises(MarketNewsRecoveryError, match="window_expired"):
            service.start(manifest, manifest_hash(manifest))


def test_historical_suggestions_require_an_hour_between_consecutive_receipts(tmp_path):
    service, store = _service(tmp_path)
    start = NOW - timedelta(hours=6)
    # Include routine 15-minute syncs and both sides of the one-hour boundary.
    offsets = [0, 3599, 7199, 14399, 15299, 16199, 17099, 17999, 18899]
    ids = [_record_extension_run(store, {"derived_outcome": "complete", "healthy_anchor_eligible": True},
                                 finished_at=(start + timedelta(seconds=s)).isoformat()) for s in offsets]
    options = service.historical_gaps()["gaps"]
    assert [(g["source_run_ids"], g["duration_seconds"]) for g in options] == [
        ([ids[2], ids[3]], 7200), ([ids[1], ids[2]], 3600)]
    assert service.historical_gaps(ids[1:3])["manifest"]["source_run_ids"] == ids[1:3]
    for pair in (ids[:2], ids[-2:], [ids[3], ids[7]]):
        with pytest.raises(MarketNewsRecoveryError, match="historical_gap_unavailable"):
            service.historical_gaps(pair)
    assert store.list_runs(job_name="sa_market_news_repair") == []


@pytest.mark.parametrize(("field", "age_hours"), [("start_at", 61), ("end_at", 19)])
def test_start_rejects_shifted_receipt_interval_without_creating_a_job(tmp_path, field, age_hours):
    service, store = _service(tmp_path)
    pair = anchors(store, [60, 20])
    approved = service.historical_gaps(pair)["manifest"]
    shifted = {**approved["interval"], field: (NOW - timedelta(hours=age_hours)).isoformat()}
    request = build_repair_manifest(kind="incident_window", targets=[], source_run_ids=pair,
                                    interval=shifted, depth_days=approved["bounds"]["depth_days"])
    with pytest.raises(MarketNewsRecoveryError, match="^manifest_invalid$"):
        service.start(request, manifest_hash(request))
    assert store.list_runs(job_name="sa_market_news_repair") == []


def test_start_rejects_depth_beyond_server_budget_without_creating_a_job(tmp_path):
    service, store = _service(tmp_path)
    pair = anchors(store, [60, 20])
    approved = service.historical_gaps(pair)["manifest"]
    assert approved["bounds"]["depth_days"] == 3
    request = build_repair_manifest(kind="incident_window", targets=[], source_run_ids=pair,
                                    interval=approved["interval"], depth_days=4)
    with pytest.raises(MarketNewsRecoveryError, match="^manifest_invalid$"):
        service.start(request, manifest_hash(request))
    assert store.list_runs(job_name="sa_market_news_repair") == []


@pytest.mark.parametrize("stop", ["source_bottom", "stable_no_growth", "round_limit", "elapsed_limit"])
def test_historical_discovery_can_end_normally_but_incomplete(tmp_path, stop):
    service, store = _service(tmp_path)
    ids = anchors(store, [48, 8])
    preview = service.historical_gaps(ids)
    manifest = preview["manifest"]
    run = service.start(manifest, preview["manifest_hash"])
    info = discovery(reached=False) | {"stop_reason": stop, "unresolved_interval": {
        k: manifest["interval"][k] for k in ("start_at", "end_at")}}
    service.checkpoint_discovery(run["run_id"], run["manifest_hash"], news_ids=[], discovery=info)
    state = service.state(run["run_id"])
    assert state["discovery_finished"] is True
    final = service.finalize(run["run_id"], run["manifest_hash"])
    assert (final["status"], final["derived_outcome"], final["resumable"]) == ("succeeded", "degraded", False)
    assert final["discovery"]["stop_reason"] == stop
    assert final["discovery"]["unresolved_interval"] == info["unresolved_interval"]


def test_final_counts_use_exact_interval_after_detail_refines_date(tmp_path):
    service, store = _service(tmp_path)
    ids = anchors(store, [48, 8])
    preview = service.historical_gaps(ids)
    started = service.start(preview["manifest"], preview["manifest_hash"])
    args = started["run_id"], started["manifest_hash"]
    inside = (NOW - timedelta(hours=24)).isoformat()
    outside = (NOW - timedelta(hours=60)).isoformat()
    service.dal.rows = {n: _row(n, published_at=inside) for n in ("new", "later_outside", "boundary", "old")}
    service.dal.rows["foreign"] = _row("foreign", published_at=outside)
    service.checkpoint_discovery(*args, news_ids=list(service.dal.rows),
        new_news_ids=["new", "new", "later_outside", "boundary", "foreign"], discovery=discovery(count=5))
    for row in service.dal.rows.values():
        row["body_present"] = True
    service.dal.rows["later_outside"]["published_at"] = outside
    service.dal.rows["boundary"].update(published_at=None,
        published_window_start=(NOW-timedelta(hours=60)).isoformat(),
        published_window_end=(NOW-timedelta(hours=36)).isoformat())
    final = service.finalize(*args)
    assert final["discovery"]["newly_discovered_metadata_count"] == 1
    assert final["discovery"]["newly_discovered_detail_saved_count"] == 1
    assert final["discovery"]["existing_metadata_detail_saved_count"] == 1
    assert final["discovery"]["boundary_unresolved_count"] == 1
    assert final["counts"]["repaired"] == 2
    assert final["derived_outcome"] == "degraded"
    assert not final["resumable"]


@pytest.mark.parametrize("hops", [45, 75])
def test_historical_browser_depth_and_scoped_insert_receipts(hops):
    result = _run_background_probe("const hops=" + str(hops) + r""";
      var pages=0, saved=[], limit={depth_days:2,max_list_scroll_rounds:90,max_list_elapsed_ms:750000};
      var interval={start_at:'2040-04-10T12:00:00Z',end_at:'2040-04-11T23:00:00Z'};
      var day=(id,d)=>({news_id:id,published_precision:'date',published_date:d,published_timezone:'UTC'});
      managedSaTabs={update:async()=>{}};
      waitForMarketNewsPageLoad=inspectSaAccess=async()=>{}; waitForMarketNewsReady=async()=>({ok:true});
      getMarketNewsRecentIds=async()=>{throw Error('not an insertion receipt');};
      sleep=async()=>{}; chrome.scripting={executeScript:async()=>[{result:{at_bottom:false}}]};
      injectMarketNewsScraper=async()=>{
        pages++;
        if (pages<hops-1) return [day('later'+pages,'2040-04-12')];
        if (pages===hops-1) return [day('edge','2040-04-10'),{news_id:'existing',published_at:'2040-04-11T03:00:00Z'}];
        return [day('older','2040-04-09')];
      };
      sendNativeMessage2=async msg=>{
        if (!msg.return_inserted_ids) throw Error('missing receipt request');
        saved=msg.items.map(r=>r.news_id); return {status:'ok',saved:saved.length,inserted_news_ids:['edge']};
      };
      const res=await discoverMarketNewsIncident(12,{interval:interval,bounds:limit});
      return {pages,saved,ids:res.news_ids,newIds:res.new_news_ids,reason:res.discovery.stop_reason};
    """)
    assert result == {"pages": hops, "saved": ["edge", "existing"], "ids": ["edge", "existing"],
                      "newIds": ["edge"], "reason": "window_start_reached"}


def test_confirming_a_different_scope_never_executes_an_existing_repair():
    result = _run_background_probe(r"""
      var calls=[];
      sendMarketNewsRecoveryNative=async action=>{
        calls.push(action); if(calls.length>1) throw Error('wrong run executed');
        return {status:'running',run_id:3,manifest_hash:'existing',manifest:{kind:'incident_window',targets:[]}};
      };
      const result=await executeMarketNewsRecovery({manifest_hash:'selected',manifest:{}});
      return [result.run_id,calls];
    """)
    assert result == [3, ["market_news_recovery_start"]]


def test_resume_drops_a_missing_body_now_known_to_be_outside_its_frozen_interval(tmp_path):
    service, store = _service(tmp_path)
    ids = anchors(store, [48, 8])
    service.dal.rows = {"edge": _row("edge", published_at=(NOW - timedelta(hours=24)).isoformat())}
    preview = service.historical_gaps(ids)
    run = service.start(preview["manifest"], preview["manifest_hash"])
    assert [r["news_id"] for r in service.state(run["run_id"])["pending_targets"]] == ["edge"]
    service.dal.rows["edge"]["published_at"] = (NOW - timedelta(hours=2)).isoformat()
    returned = service.state(run["run_id"])
    assert returned["pending_targets"] == []
    assert returned["manifest_hash"] == preview["manifest_hash"]


def test_explicit_resume_after_source_stop_does_not_scroll_the_same_list_again():
    result = _run_background_probe(r"""
      var manifest={kind:'incident_window',targets:[]};
      var state={status:'running',run_id:8,manifest_hash:'pinned',manifest,pending_targets:[],
        discovery_finished:true,discovery:{reached_interval_start:false,stop_reason:'source_bottom'}};
      discoverMarketNewsIncident=async()=>{throw Error('repeated scan');};
      managedSaTabs={create:async()=>{throw Error('unexpected tab');}};
      sendMarketNewsRecoveryNative=async action=>action.endsWith('_finalize')?{status:'succeeded'}:state;
      return await executeMarketNewsRecovery({run_id:8,manifest_hash:'pinned'});
    """)
    assert result["status"] == "succeeded"


def test_historical_discovery_stops_after_access_changes_mid_list():
    result = _run_background_probe(r"""
      managedSaTabs={update:async()=>{}}; waitForMarketNewsPageLoad=sleep=async()=>{};
      waitForMarketNewsReady=async()=>({ok:true});
      var rounds=0, saved=0; inspectSaAccess=async()=>{if(rounds) throw new Error('access stopped');};
      chrome.scripting={executeScript:async()=>[{result:{at_bottom:false}}]};
      injectMarketNewsScraper=async()=>[{news_id:String(++rounds),published_at:'2040-04-13T02:00:00Z'}];
      sendNativeMessage2=async()=>{saved++;};
      try { await discoverMarketNewsIncident(1,{interval:{start_at:'2040-04-10T12:00:00Z',end_at:'2040-04-11T12:00:00Z'},
        bounds:{depth_days:2,max_list_scroll_rounds:90,max_list_elapsed_ms:750000}}); }
      catch (e) {return [e.message,rounds,saved];}
    """)
    assert result == ["access stopped", 1, 0]


def test_receipts_are_checkpointed_before_saving_the_next_batch():
    result = _run_background_probe(r"""
      var events=[], target={start_at:'2040-04-10T00:00:00Z',end_at:'2040-04-11T00:00:00Z'};
      managedSaTabs={update:async()=>{}}; waitForMarketNewsPageLoad=inspectSaAccess=async()=>{};
      waitForMarketNewsReady=async()=>({ok:true}); const bounds={depth_days:2,max_list_scroll_rounds:90,max_list_elapsed_ms:750000};
      injectMarketNewsScraper=async()=>Array.from({length:52},(_,i)=>({
        news_id:String(i),published_at:i===51?'2040-04-09T00:00:00Z':'2040-04-10T12:00:00Z'}));
      sendNativeMessage2=async ({items})=>{
        events.push('save:'+items.length);
        if (items.length===1) throw Error('interrupted');
        return {status:'ok',saved:items.length,inserted_news_ids:items.map(i=>i.news_id)};
      };
      try { await discoverMarketNewsIncident(1,{interval:target,bounds},async(ids,added)=>{
        events.push('checkpoint:'+ids.length+':'+added.length);
      }); } catch(e){events.push(e.message);}
      return events;
    """)
    assert result == ["save:50", "checkpoint:50:50", "save:1", "interrupted"]


def test_native_only_passes_recognized_application_rejections(monkeypatch):
    import io
    import json
    import urllib.error
    from src import sa_native_host as host

    for code in ("window_expired", "historical_gap_unavailable", "private_diagnostic"):
        def reject(*_):
            payload = io.BytesIO(json.dumps({"detail":{"code":code}}).encode())
            http = urllib.error.HTTPError("http://fixture.invalid", 400, "rejected", {}, payload)
            raise host._SidecarPostError("rejected", target=None, source=None) from http
        monkeypatch.setattr(host, "_post_recovery_action_to_sidecar", reject)
        actual = host._handle_market_news_recovery_action("market_news_recovery_start", {})
        assert actual["error_code"] == ("sidecar_unavailable" if code == "private_diagnostic" else code)


@pytest.mark.parametrize("kind,reason", [
    ("bottom","source_bottom"), ("stall","stable_no_growth"), ("round","round_limit"), ("clock","elapsed_limit"),
])
def test_browser_distinguishes_why_list_ended(kind, reason):
    result = _run_background_probe("const kind=" + repr(kind) + r""";
      const interval={start_at:'2040-04-10T00:00:00Z',end_at:'2040-04-11T00:00:00Z'};
      const bounds={depth_days:2,max_list_scroll_rounds:kind==='round'?3:90,max_list_elapsed_ms:750000};
      var time=0,rounds=0; Date.now=()=>time;
      managedSaTabs={update:async()=>{}}; waitForMarketNewsPageLoad=inspectSaAccess=async()=>{};
      waitForMarketNewsReady=async()=>({ok:true}); sleep=async()=>{if(kind==='clock') time+=750000;};
      injectMarketNewsScraper=async()=>{rounds++;return [{news_id:'later',published_at:'2040-04-12T12:00:00Z'}];};
      chrome.scripting={executeScript:async()=>[{result:{at_bottom:kind==='bottom'}}]};
      var found=await discoverMarketNewsIncident(1,{interval,bounds});
      return [found.discovery.stop_reason,found.discovery.reached_interval_start,rounds];
    """)
    assert result[:2] == [reason, False]
    assert result[2] == {"bottom":6,"stall":6,"round":3,"clock":1}[kind]


def test_historical_discovery_rechecks_operator_cancellation_before_metadata_writes():
    result = _run_background_probe(r"""
      const interval={start_at:'2040-04-10T00:00:00Z',end_at:'2040-04-11T00:00:00Z'};
      const bounds={depth_days:2,max_list_scroll_rounds:90,max_list_elapsed_ms:750000};
      managedSaTabs={update:async()=>{}}; waitForMarketNewsPageLoad=inspectSaAccess=sleep=async()=>{};
      waitForMarketNewsReady=async()=>({ok:true}); var saves=0;
      injectMarketNewsScraper=async()=>[{news_id:'one',published_at:'2040-04-10T12:00:00Z'},
        {news_id:'before',published_at:'2040-04-09T12:00:00Z'}];
      sendNativeMessage2=async()=>{saves++;return {status:'ok',saved:1,inserted_news_ids:['one']};};
      var checks=0;
      const result=await discoverMarketNewsIncident(1,{interval,bounds},null,async()=>++checks<2);
      return [result===null, saves];
    """)
    assert result == [True, 0]


def test_popup_historical_gap_previews_then_confirms_only_the_selected_pair():
    selected = _preview("incident_window", targets=2)
    selected["manifest"]["source_run_ids"] = [31, 33]
    selected["manifest"]["bounds"]["depth_days"] = 3
    selected["manifest_hash"] = "b" * 64
    selected["discovery"]["max_list_scroll_rounds"] = 120
    interval = selected["manifest"]["interval"]
    fixture = {"gapPreview": selected, "gaps": [dict(interval, source_run_ids=[31,33], duration_seconds=94000)]}
    for scenario, starts in (("history_preview", 0), ("history_confirm", 1), ("history_change", 0)):
        result = _run(scenario, **fixture)
        calls = [r for r in result["sent"] if r["action"] == "market_news_recovery_start"]
        assert len(calls) == starts
        assert any(r.get("source_run_ids") == [31, 33] for r in result["sent"])
        if calls:
            assert calls[0]["manifest_hash"] == selected["manifest_hash"]
        elif scenario == "history_preview":
            assert "120 list rounds" in result["confirmation"]["text"]
            assert "at most 80 bodies" in result["confirmation"]["text"]
            assert "Resume Active Repair" in result["confirmation"]["text"]
            assert "5 passes" not in result["confirmation"]["text"]
        else:
            assert result["confirmation"]["hidden"]


def test_real_capture_store_reconciles_both_days_and_separates_preexisting_bodies(tmp_path):
    from src.sa.market_news_recovery import MarketNewsRecoveryService
    from src.sa_native_host import _handle_save_market_news, _handle_save_market_news_detail
    from src.service.job_runs_store import JobRunsLocalStore
    from src.tools.backends.sa_capture_backend import SACaptureBackend
    from src.tools.data_access import DataAccessLayer

    db = SACaptureBackend(sa_db=str(tmp_path / "capture.db"), market_db=str(tmp_path / "market.db"))
    dal = DataAccessLayer(backend=db)
    store = JobRunsLocalStore(tmp_path / "jobs.db")
    service = MarketNewsRecoveryService(dal, store, now=lambda: datetime(2040, 4, 13, tzinfo=timezone.utc))
    dates = ("2040-04-10T12:00:00Z", "2040-04-12T12:00:00Z")
    pair = [_record_extension_run(store, {"derived_outcome":"complete", "healthy_anchor_eligible":True},
                                  finished_at=date) for date in dates]
    def listed(key, day):
        return {"news_id":key, "url":f"https://seekingalpha.com/news/{key}-fixture", "title":"Synthetic entry",
                "published_date":day, "published_precision":"date", "published_source":"card_date",
                "published_timezone":"America/New_York", "published_observed_at":"2040-04-13T16:00:00Z"}
    def save(items):
        return _handle_save_market_news(dal, {"items":items,"detail_current_limit":0,"return_inserted_ids":True})
    # A previewed missing body and four list insertions, one on each side of the bounds.
    rows = [listed(f"90000{i}", day) for i, day in enumerate(
        ["2040-04-11", "2040-04-10", "2040-04-11", "2040-04-12", "2040-04-12"])]
    save(rows[:1])
    preview = service.historical_gaps(pair)
    assert preview["target_count"] == 1
    run = service.start(preview["manifest"], preview["manifest_hash"])
    args = run["run_id"], run["manifest_hash"]
    echo = save(rows)
    assert echo["inserted_news_ids"] == [row["news_id"] for row in rows[1:]]
    service.checkpoint_discovery(*args,news_ids=[row["news_id"] for row in rows],
                                 new_news_ids=echo["inserted_news_ids"],discovery=discovery(count=4))
    for i, exact in enumerate([None, "2040-04-10T11:00:00Z", None, "2040-04-12T11:00:00Z", None]):
        msg = {"news_id":rows[i]["news_id"], "body_markdown":"Synthetic body."}
        if exact:
            msg["publication"] = {"published_at":exact,"published_precision":"timestamp","published_source":"detail_time",
                                  "published_timezone":"America/New_York","published_observed_at":"2040-04-13T16:00:00Z"}
        assert _handle_save_market_news_detail(dal,msg)["status"] == "ok"
    result = service.finalize(*args)
    assert result["counts"]["repaired"] == 3
    assert result["discovery"]["newly_discovered_metadata_count"] == 2
    assert result["discovery"]["newly_discovered_detail_saved_count"] == 2
    assert result["discovery"]["existing_metadata_detail_saved_count"] == 1
    assert result["discovery"]["boundary_unresolved_count"] == 1
    assert result["status"] == "succeeded" and result["derived_outcome"] == "degraded"
