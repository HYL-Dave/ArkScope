"""Regression cases from independent recovery review, including real producers."""

import base64
import json
import subprocess

import pytest

from tests.test_sa_acquisition_queue import CLIENT_SETUP
from tests.test_sa_extension_popup import _run_background_probe, _BACKGROUND_PROBE, BACKGROUND, ROOT


def test_financial_route_rejection_explicitly_proves_no_task_was_admitted(monkeypatch):
    from src.sa_native_host import handle_message
    from src.data_source_routing import DataSourcePolicyFailure

    def reject(*args, **kwargs):
        raise DataSourcePolicyFailure('data_source_disabled')

    monkeypatch.setattr('src.data_source_routing.load_route', reject)
    reply = handle_message({'action':'sa_acquisition_control', 'operation':'begin_task',
                            'task_operation':'company_financial_capture', 'mode':'scheduled'})
    assert reply['error_code'] == 'data_source_disabled'
    assert reply['write_outcome'] == 'rejected'


@pytest.mark.parametrize('hook', ['startup', 'installed'])
def test_startup_reconciles_stopped_work_without_open_popup_or_enabled_schedule(hook):
    runner = _BACKGROUND_PROBE.replace('onInstalled: listener, onStartup: listener,',
        'onInstalled: {addListener(fn){context.installed=fn;}}, onStartup: {addListener(fn){context.startup=fn;}},')
    body = r'''
      let order=[],done;
      const completed=new Promise(resolve=>{done=resolve;});
      cleanupCollectorTabs=async()=>{};
      extensionTelemetryController.flush=async()=>{};
      saAcquisition.reconcilePending=async()=>{order.push('reconcile');return {pending:{}};};
      companyCollectorControl=async()=>{order.push('status');return {status:'ok'};};
      syncAcquisitionBadge=async()=>{};
      syncAllAutoSyncAlarms=async()=>{done();};
      HOOK();await completed;return order;
    '''.replace('HOOK', hook)
    result = subprocess.run(['node','-e',runner,str(BACKGROUND),base64.b64encode(body.encode()).decode()],
                            cwd=ROOT,capture_output=True,text=True,timeout=10)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == ['reconcile', 'status']


def test_stale_popup_reconciliation_does_not_replace_a_new_running_task():
    result = _run_background_probe(CLIENT_SETUP + r'''
      saved.saAcquisitionPending={request_id:'old',ledger_id:'a'.repeat(32),generation:1};
      let releaseOld,enterOld,enterNew,releaseNew;
      const oldStarted=new Promise(r=>{enterOld=r;});
      const newStarted=new Promise(r=>{enterNew=r;});
      const custom=SAAcquisition.create({storage,control:async(op,payload)=>{
        if(op==='reconcile_task'){
          enterOld();await new Promise(r=>{releaseOld=r;});
          return {status:'ok',ledger_id:'a'.repeat(32),pending_task:{request_id:'old',generation:1,state:'terminal'}};
        }
        return control(op,payload);
      }});
      const popup=custom.reconcilePending();await oldStarted;
      // A confirmed operator recovery/another reconciliation has cleared A.
      saved.saAcquisitionPending=null;
      const task=custom.runTask(descriptor,async()=>{
        enterNew();await new Promise(r=>{releaseNew=r;});return {status:'ok'};
      });
      await newStarted;const expected={...saved.saAcquisitionPending};
      releaseOld();await popup;const current={...saved.saAcquisitionPending};
      releaseNew();await task;return {expected,current};
    ''')
    assert result['current'] == result['expected']
    assert result['current']['request_id'] != 'old'


def test_recovery_phase_projects_to_health_without_fabricated_diagnostics():
    from src.sa.extension_run_protocol import derive_run_result
    from src.service.sa_extension_health import _telemetry_last_segment
    from tests.test_sa_extension_health import _FakeJobStore

    result = _run_background_probe(r'''
      return attachExtensionRunProtocol('market_news_sync','quick',{
        status:'deferred',reason:'collector_recovery_required'}).extension_run;
    ''')
    result = derive_run_result({key: result[key] for key in ('schema_version','operation','mode','phases','item_outcomes')})
    row = {'id': 1, 'job_name': 'sa_market_news_refresh', 'status': 'deferred',
           'started_at': '2026-10-06T15:00:00Z', 'finished_at': '2026-10-06T15:00:01Z', 'result': result}
    store = _FakeJobStore([row], summary={row['job_name']: {'latest_attempt': row}})
    segment = _telemetry_last_segment(store)
    assert segment['deferred_reason'] == 'collector_recovery_required'
    assert not segment.get('diagnostics')


def test_recovery_marker_cannot_rewrite_a_newer_local_admission():
    result = _run_background_probe(CLIENT_SETUP + r'''
      saved.saAcquisitionPending={request_id:'old',ledger_id:'a'.repeat(32),generation:1};
      const newer={request_id:'new',ledger_id:'a'.repeat(32),generation:1};
      let reads=0;
      const custom=SAAcquisition.create({storage:{
        get:async key=>{
          const snapshot=await storage.get(key);
          if(key==='saAcquisitionPending' && ++reads===2) saved.saAcquisitionPending=newer;
          return snapshot;
        },set:storage.set,
      },control:async(op,payload)=>{
        if(op==='reconcile_task')return {status:'ok',ledger_id:'a'.repeat(32),
          pending_task:{request_id:'old',generation:1,state:'active'}};
        return {status:'error',error_code:'sa_company_reservation_invalid'};
      }});
      await custom.reconcilePending();return saved.saAcquisitionPending;
    ''')
    assert result['request_id'] == 'new'


def test_comment_preflight_distinguishes_stopped_collector_from_ordinary_queue_wait():
    result = _run_background_probe(r'''
      acquisitionUpgradeHeld=async()=>false;
      companyCollectorControl=async()=>({status:'ok',is_owner:true,policy:{},recovery_required:true,active:{task_id:'old'}});
      readAutoSyncIntent=async()=>({enabled:true});nextEffectiveRoutineAt=async()=>null;
      return commentRepairAdmission({settings:{comment_repair_interval_seconds:900,comment_repair_budget_seconds:300,
        comment_repair_window_start:'00:00',comment_repair_window_end:'06:00'}},true);
    ''')
    assert result['allowed'] is False
    assert result['reason'] == 'collector_recovery_required'
