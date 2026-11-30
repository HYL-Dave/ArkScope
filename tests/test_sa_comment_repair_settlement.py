"""Native persistence outcomes must not masquerade as an uncertain browser task."""

import pytest

from tests.test_sa_comment_repair_extension import WORKER_SETUP, _run_background


SETUP = WORKER_SETUP + r'''
const local={};let finished=[],recovery=[];
const authority=SAAcquisition.create({
  storage:{get:async key=>({[key]:local[key]}),set:async value=>Object.assign(local,value)},
  control:async(operation,payload)=>{
    if(operation==='status')return {status:'ok',policy:{},is_owner:true,generation:1,ledger_id:'d'.repeat(32)};
    if(operation==='begin_task')return {status:'ok',token:'a'.repeat(32),task_id:'b'.repeat(32),generation:1,active:{started_at:started}};
    if(operation==='require_recovery'){recovery.push(payload);return {status:'ok'};}
    if(operation==='finish_task'){finished.push(payload.result);return {status:'ok',acquisition:{task_id:'b'.repeat(32)}};}
    return {status:'ok'};
  },
});
managedSaTabs.create=async()=>{saAcquisitionTask.ownedTabs.add(1);return {id:1};};
unregisterCollectorTab=async()=>{unregistered++;saAcquisitionTask.ownedTabs.delete(1);};
async function execute(){
  const result=await authority.runTask({operation:'alpha_picks_comment_repair',mode:'manual'},async task=>{
    saAcquisitionTask=task;return captureCommentRepair(target,settings,true,null);
  });
  return {result,finished,recovery,pending:!!local.saAcquisitionPending,removed,unregistered};
}
'''


@pytest.mark.parametrize("failure_rejected", [False, True])
def test_explicit_save_rejection_finishes_even_when_failure_record_rejected(failure_rejected):
    result = _run_background(SETUP + r'''
      const native=sendNativeMessage2;
      sendNativeMessage2=async m=>{
        if(m.action==='save_comment_repair' || (FAILURE && m.action==='record_comment_repair_failure'))
          return {status:'deferred',error_code:'sa_comment_repair_target_invalid',write_outcome:'rejected'};
        return native(m);
      };
      return execute();
    '''.replace("FAILURE", str(failure_rejected).lower()))
    assert result["pending"] is False
    assert result["removed"] == result["unregistered"] == 1
    assert result["result"]["status"] == "error"
    assert result["finished"][0]["error_code"] == "sa_comment_repair_target_invalid"
    assert not result["recovery"]
    if failure_rejected:
        assert "comment_repair" not in result["finished"][0]


@pytest.mark.parametrize("state", ["complete", "partial"])
def test_lost_save_reply_reads_back_actual_durable_evidence_and_releases(state):
    result = _run_background(SETUP + r'''
      const native=sendNativeMessage2;let persisted;
      sendNativeMessage2=async m=>{
        if(m.action==='save_comment_repair'){
          persisted={...m.comment_repair,net_new_comments:7,traversal_terminal:STATE==='complete',
            stop_reason:STATE==='complete'?'stable_bottom':'timeout'};
          return {status:'error',error_code:'native_host_unavailable'};
        }
        if(m.action==='get_comment_repair_attempt')return {status:'ok',attempt_state:STATE,comment_repair:persisted};
        return native(m);
      };
      return execute();
    '''.replace("STATE", repr(state)))
    assert result["pending"] is False
    assert result["result"]["status"] == ("ok" if state == "complete" else "partial")
    assert result["finished"][0]["comment_repair"]["net_new_comments"] == 7
    assert not result["recovery"]


def test_unknown_save_with_running_readback_atomically_records_failure_before_release():
    result = _run_background(SETUP + r'''
      const native=sendNativeMessage2;let order=[];
      sendNativeMessage2=async m=>{
        order.push(m.action);
        if(m.action==='save_comment_repair')return null;
        if(m.action==='get_comment_repair_attempt')return {status:'ok',attempt_state:'running'};
        return native(m);
      };
      return {...await execute(),order};
    ''')
    assert result["pending"] is False
    assert result["finished"][0]["status"] == "error"
    assert result["order"].index("get_comment_repair_attempt") < result["order"].index("record_comment_repair_failure")
    assert not result["recovery"]


def test_lost_failure_reply_reads_back_saved_failure_without_holding_collector():
    result = _run_background(SETUP + r'''
      const native=sendNativeMessage2;let persisted;
      captureArticle=async()=>{throw new TypeError('reader failed');};
      sendNativeMessage2=async m=>{
        if(m.action==='record_comment_repair_failure'){persisted=m.comment_repair;return null;}
        if(m.action==='get_comment_repair_attempt')return {status:'ok',attempt_state:'failed',comment_repair:persisted};
        return native(m);
      };
      return execute();
    ''')
    assert result["pending"] is False
    assert result["finished"][0]["status"] == "error"
    assert result["finished"][0]["comment_repair"]["error_type"] == "TypeError"


@pytest.mark.parametrize("cleanup", [False, True])
def test_unknown_persistence_or_cleanup_remains_visible_recovery_required(cleanup):
    result = _run_background(SETUP + r'''
      const native=sendNativeMessage2;
      if(CLEANUP)safeRemoveTab=async()=>false;
      else sendNativeMessage2=async m=>['save_comment_repair','get_comment_repair_attempt','record_comment_repair_failure'].includes(m.action)?null:native(m);
      return execute();
    '''.replace("CLEANUP", str(cleanup).lower()))
    assert result["pending"] is True
    assert not result["finished"]
    assert result["recovery"]
    assert result["result"]["acquisition_stop"]["reason"] == "collector_recovery_required"
