"""Recovery is explicit, task-bound, durable and visible without disclosing tokens."""

import json
from uuid import uuid4

import pytest

from tests.test_sa_acquisition_authority import activate, authority, begin, call, CHROME
from tests.test_sa_acquisition_queue import CLIENT_SETUP
from tests.test_sa_extension_popup import _run_background_probe


def test_recovery_uses_clock_after_waiting_for_another_writer(authority, monkeypatch):
    obj, clock = authority
    activate(obj)
    permit = begin(obj)
    connect = obj._connect

    def intervening_writer(message, sampled_at):
        if message['operation'] == 'recover':
            # A popup reconciliation commits while recovery waits for the ledger.
            clock[0] += 1
            marked = call(obj, 'require_recovery', token=permit['token'], generation=1,
                          reason='sa_acquisition_interrupted')
            assert marked['status'] == 'ok', marked
        return connect(message, sampled_at)

    monkeypatch.setattr(obj, '_connect', intervening_writer)
    recovered = call(obj, 'recover', expected_generation=1, confirm_stopped=True)
    assert recovered['status'] == 'ok', recovered
    assert recovered['active'] is None
    clock[0] -= 2
    regressed = begin(obj)
    assert regressed['error_code'] == 'sa_company_clock_regressed'


@pytest.mark.parametrize("pending_auth", [False, True])
def test_recovery_marker_is_task_bound_and_never_releases_work(authority, pending_auth):
    obj, clock = authority
    state = activate(obj)
    request_id = uuid4().hex
    permit = begin(obj, request_id=request_id)
    auth = ({"request_id": request_id, "ledger_id": state["ledger_id"], "generation": 1}
            if pending_auth else {"token": permit["token"], "generation": 1})
    assert obj.public_status()["recovery_required"] is False
    assert call(obj, "require_recovery", CHROME, **auth, reason="sa_acquisition_cleanup_unconfirmed")["status"] == "error"
    assert call(obj, "require_recovery", **auth, reason="secret-api-key")["status"] == "error"
    clock[0] += 7
    marked = call(obj, "require_recovery", **auth, reason="sa_acquisition_cleanup_unconfirmed")
    assert marked["status"] == "ok"
    assert marked["active"]["task_id"] == permit["task_id"]
    public = obj.public_status()
    assert public["recovery_required"] is True
    assert public["recovery_since"] != public["unfinished_task"]["started_at"]
    assert public["recovery_reason"] == "sa_acquisition_cleanup_unconfirmed"
    assert permit["token"] not in json.dumps(public)
    assert permit["task_id"] not in json.dumps(public)
    clock[0] += 86400
    assert call(obj, "require_recovery", **auth, reason="sa_acquisition_interrupted")["recovery_since"] == public["recovery_since"]
    blocked = begin(obj)
    assert blocked["status"] == "deferred"
    assert blocked["reason"] == "collector_recovery_required"
    assert call(obj, "recover", expected_generation=1, confirm_stopped=True)["active"] is None
    assert obj.public_status()["recovery_required"] is False
    assert call(obj, "require_recovery", **auth, reason="sa_acquisition_interrupted")["status"] == "error"


def test_runtime_loss_marks_recovery_and_preserves_request_identity():
    result = _run_background_probe(CLIENT_SETUP + r'''
      const custom=SAAcquisition.create({storage,control:async(op,payload)=>{
        if(op==='begin_task')return {status:'error',error_code:'native_host_unavailable'};
        return control(op,payload);
      }});
      let ran=0;const first=await custom.runTask(descriptor,async()=>{ran++;});
      const second=await custom.runTask(descriptor,async()=>{ran++;});
      return {first,second,ran,pending:saved.saAcquisitionPending,calls};
    ''')
    assert result["ran"] == 0
    assert result["pending"]["request_id"]
    assert result["first"]["reason"] == result["second"]["reason"] == "collector_recovery_required"


def test_confirmed_rejection_does_not_hold_admission_or_navigation():
    result = _run_background_probe(CLIENT_SETUP + r'''
      const rejected=SAAcquisition.create({storage,control:async(op,payload)=>{
        if(op==='begin_task')return {status:'error',error_code:'sa_company_control_invalid',write_outcome:'rejected'};
        return control(op,payload);
      }});
      await rejected.runTask(descriptor,async()=>{throw Error('must not run');});
      const admission=saved.saAcquisitionPending;
      navReply={status:'error',error_code:'sa_acquisition_navigation_invalid',navigation_started:false};
      let pages=0;
      const value=await client.runTask(descriptor,async task=>{
        await task.navigate({kind:'create',destinationClass:'news'},async()=>{pages++;});
      });
      return {admission,value,pages,pending:saved.saAcquisitionPending,calls};
    ''')
    assert result["admission"] is None
    assert result["pages"] == 0
    assert result["pending"] is None
    assert any(c["operation"] == "finish_task" for c in result["calls"])
    assert not any(c["operation"] == "require_recovery" for c in result["calls"])


def test_recovery_reason_survives_job_protocol_projection():
    result = _run_background_probe(r'''
      return attachExtensionRunProtocol('alpha_picks_sync','quick',{status:'deferred',reason:'collector_recovery_required'}).extension_run;
    ''')
    assert result["derived_outcome"] == "deferred"
    assert all(p["reason_code"] == "collector_recovery_required" for p in result["phases"].values())
    from src.sa.extension_run_protocol import derive_run_result
    wire = {key: result[key] for key in ("schema_version", "operation", "mode", "phases", "item_outcomes")}
    assert derive_run_result(wire)["derived_outcome"] == "deferred"
