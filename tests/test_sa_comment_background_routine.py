from tests.test_sa_extension_reconciliation_flow import _DETAIL_FLOW_SETUP, _run_background

import pytest
import json


@pytest.mark.parametrize("parent", ["quick", "full", "backfill"])
def test_portfolio_capture_forces_recent_and_caps_expiry(parent):
    result = _run_background(_DETAIL_FLOW_SETUP + r'''
      const deadline=Date.now()+10000;
      let closed=0,options=null;
      beginArticleCapture=async()=>({assert:async()=>{},close:async()=>{closed++;}});
      articleCommentEligibility=async()=>({status:'ok',allowed:true,comment_acquisition_kind:'portfolio_article',
        required_comment_scan_scope:'recent',comment_admission_until:new Date(deadline).toISOString(),
        comment_recent_scan_seconds:37,comment_scope_proof:{source_fingerprint:'proof'}});
      scrollToComments=async(_tab,opts)=>{options=opts;return {mode:opts.mode,stop_reason:'timeout'};};
      const captured=await captureArticle(1,{article_id:'2001',comment_scan_mode:'backfill'},PARENT,false,{scope:'history',deadlineMs:deadline+50000});
      return {mode:options.mode,scope:options.scope,seconds:options.recentSeconds,deadline:options.deadlineMs,
        expected:deadline,proof:captured.comment_scope_proof,closed};
    '''.replace("PARENT",json.dumps(parent)))
    assert result == {"mode":"quick", "scope":"recent", "seconds":37,
                      "deadline":result["expected"], "expected":result["expected"],
                      "proof":{"source_fingerprint":"proof"}, "closed":1}


def test_portfolio_crossing_expiry_discards_scan_and_releases_guard():
    result = _run_background(_DETAIL_FLOW_SETUP + r'''
      let now=Date.now(),closed=0;const deadline=now+1000;Date.now=()=>now;
      beginArticleCapture=async()=>({assert:async()=>{},close:async()=>{closed++;}});
      articleCommentEligibility=async()=>({status:'ok',allowed:true,comment_acquisition_kind:'portfolio_article',
        required_comment_scan_scope:'recent',comment_admission_until:new Date(deadline).toISOString()});
      scrollToComments=async()=>{now=deadline;return {mode:'quick',stop_reason:'timeout'};};
      const capture=await captureArticle(1,{article_id:'2001'},'backfill',false);
      return {capture,closed};
    ''')
    assert result["capture"]["scroll"]["scope_reason"] == "sa_portfolio_article_window_expired"
    assert result["capture"]["comments"] == []
    assert result["closed"] == 1


def test_portfolio_budget_exhaustion_never_hands_off_history():
    result = _run_background(_DETAIL_FLOW_SETUP + r'''
      sendNativeMessage2=async message=>{
        calls.push(message);
        if(message.action==='save_articles_meta')return {status:'ok',saved:1,article_settings:{quick_sync_budget_seconds:1},
          need_content:[],need_comments:[{article_id:'2001',url:'https://seekingalpha.com/article/2001',
          comment_acquisition_kind:'portfolio_article',comment_scan_scope:'recent'}],reconciliation:{status:'ok',enrichment:[]}};
        return {status:'ok',review_queue:{total:0}};
      };
      const details=await doDetailFetch(1,[],'quick',null,{startedAt:Date.now()-2000});
      return {details,handed:calls.filter(x=>x.action==='handoff_comment_repairs'),
        run:attachExtensionRunProtocol('alpha_picks_sync','quick',{current:{status:'ok'},closed:{status:'ok'},details}).extension_run};
    ''')
    assert result["handed"] == []
    assert not result["details"].get("comment_backlog")
    assert result["run"]["derived_outcome"] == "deferred"
    assert result["run"]["phases"]["article_details"]["reason_code"] == "quick_budget_exhausted"


def test_portfolio_quick_partial_reports_recent_pending_separately_from_stock_backlog():
    result = _run_background(_DETAIL_FLOW_SETUP + r'''
      sendNativeMessage2=async msg=>{
        if(msg.action==='save_articles_meta')return {status:'ok',need_content:[],need_comments:[
          {article_id:'2001',url:'https://seekingalpha.com/article/2001',comment_acquisition_kind:'portfolio_article'},
          {article_id:'2002',url:'https://seekingalpha.com/article/2002'}]};
        if(msg.action==='save_comments_only')return {status:'ok',comment_scan_usable:true,net_new_comments:2,
          comment_backfill_pending:true,...(msg.article_id==='2001'?{comment_acquisition_kind:'portfolio_article',comment_recent_pending:true}:{})};
        return {status:'ok',review_queue:{total:0}};
      };
      scrollToComments=async()=>({mode:'quick',stop_reason:'timeout',stable_bottom_rounds:0});
      const details=await doDetailFetch(1,[],'quick');
      return {details,run:attachExtensionRunProtocol('alpha_picks_sync','quick',{current:{status:'ok'},closed:{status:'ok'},details}).extension_run};
    ''')
    assert result["run"]["derived_outcome"] == "deferred"
    assert result["details"]["comment_progress"]["pending_articles"] == 1
    assert result["details"]["comment_backlog"]["pending_articles"] == 1
    assert result["details"]["net_new_comments"] == 4


def test_portfolio_queued_expiry_releases_collector_and_preserves_receipt():
    from src.sa.extension_run_protocol import derive_run_result
    result = _run_background(_DETAIL_FLOW_SETUP + r'''
      let finishes=0,navigations=0;
      authorityReply=async operation=>{if(operation==='finish_task')finishes++;return null;};
      managedSaTabs.update=async(_tab,opts)=>{if(opts.url.includes('/article/'))navigations++;};
      extensionTelemetryController={flush:async()=>[],submit:async()=>({delivery:'persisted',run_id:1})};
      sendNativeMessage2=async msg=>{
        if(msg.action==='save_articles_meta')return {status:'ok',saved:1,need_content:[],need_comments:[{
          article_id:'2001',url:'https://seekingalpha.com/article/2001',comment_acquisition_kind:'portfolio_article'}]};
        if(msg.action==='get_article_acquisition_eligibility')return {status:'ok',allowed:false,reason_code:'sa_portfolio_article_window_expired'};
        return {status:'ok',review_queue:{total:0}};
      };
      const job=await enqueueSaSyncJob({operation:'alpha_picks_sync',mode:'quick'},async diagnostics=>({
        current:{status:'ok'},closed:{status:'ok'},details:await doDetailFetch(1,[],'quick',diagnostics)}));
      return {job,finishes,navigations,active:saAcquisitionTask};
    ''', real_scope=True)
    assert result["finishes"] == 1
    assert result["navigations"] == 0
    assert result["active"] is None
    protocol = result["job"]["extension_run"]
    assert protocol["comment_exclusions"] == {"sa_portfolio_article_window_expired":1}
    assert protocol["derived_outcome"] == "complete"
    assert derive_run_result({k:v for k,v in protocol.items() if k not in {"job_name","db_status"}}) == protocol


def test_portfolio_interrupted_navigation_does_not_persist_failure_attempt():
    result = _run_background(_DETAIL_FLOW_SETUP + r'''
      let finishes=0;
      authorityReply=async operation=>{if(operation==='finish_task')finishes++;return null;};
      extensionTelemetryController={flush:async()=>[],submit:async()=>({delivery:'persisted',run_id:1})};
      waitForTabLoad=async(_tab,_timeout,path)=>{
        if(path.includes('/2001')) {
          saAcquisitionTask.interrupt({status:'error',reason:'collector_unavailable',error_code:'interrupted'});
          throw new Error('Capture tab closed');
        }
      };
      sendNativeMessage2=async msg=>{
        calls.push(msg);
        if(msg.action==='save_articles_meta')return {status:'ok',need_content:[],need_comments:[{
          article_id:'2001',url:'https://seekingalpha.com/article/2001',comment_acquisition_kind:'portfolio_article'}]};
        if(msg.action==='get_article_acquisition_eligibility')return {status:'ok',allowed:true,comment_acquisition_kind:'portfolio_article'};
        return {status:'ok',review_queue:{total:0}};
      };
      await enqueueSaSyncJob({operation:'alpha_picks_sync',mode:'quick'},async diagnostics=>({
        current:{status:'ok'},closed:{status:'ok'},details:await doDetailFetch(1,[],'quick',diagnostics)}));
      return {finishes,active:saAcquisitionTask,saves:calls.filter(x=>x.action==='save_comments_only')};
    ''', real_scope=True)
    assert result["saves"] == []
    assert result["finishes"] == 1
    assert result["active"] is None


def test_quick_body_only_capture_never_runs_comment_scraper_or_fakes_empty_scan():
    result = _run_background(_DETAIL_FLOW_SETUP + r"""
      let comments=0;
      injectCommentsScraper=async()=>{comments++;throw new Error('body must not scan comments');};
      const captured=await captureArticle(1,{article_id:'9500136',url:'https://seekingalpha.com/article/9500136',comments_allowed:false},'quick',true);
      return {comments,captured};
    """)
    assert result["comments"] == 0
    assert result["captured"]["scroll"]["scope_skipped"] is True
    assert "stop_reason" not in result["captured"]["scroll"]


def test_admitted_quick_deadline_never_navigates_another_required_body_and_stays_deferred():
    result = _run_background(_DETAIL_FLOW_SETUP + r"""
      const stamp=Date.now();
      sendNativeMessage2=async message=>{
        calls.push(message);
        if(message.action==='save_articles_meta')return {status:'ok',saved:2,article_settings:{quick_sync_budget_seconds:1},
          need_content:[{article_id:'9500143',url:'https://seekingalpha.com/article/9500143',comments_allowed:false}],need_comments:[],
          reconciliation:{status:'ok',enrichment:[]}};
        return {status:'ok',review_queue:{total:0}};
      };
      const details=await doDetailFetch(1,[],'quick',null,{startedAt:stamp-2000});
      const run=attachExtensionRunProtocol('alpha_picks_sync','quick',{current:{status:'ok'},closed:{status:'ok'},details});
      return {details,run:run.extension_run,saves:calls.filter(m=>m.action==='save_article_content').length};
    """)
    assert result["saves"] == 0
    assert result["run"]["derived_outcome"] == "deferred"
    assert result["run"]["phases"]["article_details"]["reason_code"] == "quick_budget_exhausted"


def test_partial_small_probe_durably_hands_off_without_deferring_main_sync():
    result = _run_background(_DETAIL_FLOW_SETUP + r"""
      scrollToComments=async()=>({mode:'quick',stop_reason:'timeout',stable_bottom_rounds:0});
      sendNativeMessage2=async message=>{
        if(message.action==='save_articles_meta')return {status:'ok',saved:1,need_content:[],need_comments:[{article_id:'9500138',url:'https://seekingalpha.com/article/9500138'}],reconciliation:{status:'ok',enrichment:[]}};
        if(message.action==='save_comments_only')return {status:'ok',comment_scan_usable:true,comment_backfill_pending:true,comment_target_revision:1,net_new_comments:2};
        return {status:'ok',review_queue:{total:0}};
      };
      const details=await doDetailFetch(1,[],'quick');
      return {details,run:attachExtensionRunProtocol('alpha_picks_sync','quick',{current:{status:'ok'},closed:{status:'ok'},details}).extension_run};
    """)
    assert result["run"]["derived_outcome"] == "complete"
    assert result["details"]["comment_backlog"]["pending_articles"] == 1
    assert result["details"]["net_new_comments"] == 2


def test_repair_timed_profile_has_no_legacy_140_round_ceiling():
    result = _run_background("const p=getCommentScrollProfile('repair',300);return {roundsFinite:Number.isFinite(p.maxScrolls),duration:p.maxDurationMs,stable:p.staleRounds};")
    assert result == {"roundsFinite":False,"duration":300000,"stable":5}


def test_waiting_eligibility_is_not_operator_cancellation():
    result = _run_background("const q=SAQueue.create();return await q.enqueue({key:'repair',priority:'background',eligible:async()=>({allowed:false,reason:'waiting_for_routine_window'}),run:async()=>{throw new Error('must not run')}});")
    assert result["status"] == "deferred"
    assert result["reason"] == "waiting_for_routine_window"


def test_small_probe_uses_whole_sync_deadline_not_a_separate_full_minute():
    result = _run_background(_DETAIL_FLOW_SETUP + r"""
      let deadline=null;
      captureArticle=async(_tab,_item,_mode,_body,options)=>{deadline=options && options.deadlineMs;return {comments:[],scroll:{mode:'quick',stop_reason:'timeout',stable_bottom_rounds:0}};};
      sendNativeMessage2=async message=>{
        if(message.action==='save_articles_meta')return {status:'ok',saved:1,article_settings:{quick_sync_budget_seconds:120},need_content:[],need_comments:[{article_id:'9500138',url:'https://seekingalpha.com/article/9500138'}],reconciliation:{status:'ok',enrichment:[]}};
        if(message.action==='save_comments_only')return {status:'ok',comment_scan_usable:true,comment_backfill_pending:true,comment_target_revision:1,net_new_comments:0};
        return {status:'ok',review_queue:{total:0}};
      };
      const start=Date.now();
      await doDetailFetch(1,[],'quick',null,{startedAt:start});
      return {deadline,expected:start+120000};
    """)
    assert result["deadline"] == result["expected"]


def test_unselected_required_body_does_not_become_false_routine_completion():
    result = _run_background(_DETAIL_FLOW_SETUP + r"""
      sendNativeMessage2=async m=>m.action==='save_articles_meta'?{status:'ok',saved:6,need_content:[],need_comments:[],required_body_pending:2,reconciliation:{status:'ok',enrichment:[]}}:{status:'ok',review_queue:{total:0}};
      const details=await doDetailFetch(1,[],'quick');
      return attachExtensionRunProtocol('alpha_picks_sync','quick',{current:{status:'ok'},closed:{status:'ok'},details}).extension_run;
    """)
    assert result["derived_outcome"] == "deferred"
    assert result["phases"]["article_details"]["reason_code"] == "quick_budget_exhausted"


def test_detail_readiness_receives_only_remaining_admitted_budget():
    result = _run_background(_DETAIL_FLOW_SETUP + r"""
      const start=Date.now()-110000;
      let readyMs=null;
      waitForArticleReady=async(_tab,timeout)=>{readyMs=timeout;return {ok:true};};
      sendNativeMessage2=async m=>{
        if(m.action==='save_articles_meta')return {status:'ok',saved:1,article_settings:{quick_sync_budget_seconds:120},need_content:[{article_id:'9500143',url:'https://seekingalpha.com/article/9500143',comments_allowed:false}],need_comments:[],reconciliation:{status:'ok',enrichment:[]}};
        if(m.action==='save_article_content')return {ok:true,body_saved:true};
        return {status:'ok',review_queue:{total:0}};
      };
      await doDetailFetch(1,[],'quick',null,{startedAt:start});
      return {readyMs};
    """)
    assert 0 < result["readyMs"] <= 10_000


def test_comment_navigation_using_remaining_budget_hands_off_without_false_failure():
    result = _run_background(_DETAIL_FLOW_SETUP + r"""
      let base=Date.now(),offset=0,scans=0;
      Date.now=()=>base+offset;
      waitForArticleReady=async()=>{offset=130000;return {ok:false,reason_code:'detail_timeout'};};
      captureArticle=async()=>{scans++;throw new Error('no budget');};
      sendNativeMessage2=async m=>{
        calls.push(m);
        if(m.action==='save_articles_meta')return {status:'ok',saved:1,article_settings:{quick_sync_budget_seconds:120},need_content:[],need_comments:[{article_id:'9500138',url:'https://seekingalpha.com/article/9500138'}],reconciliation:{status:'ok',enrichment:[]}};
        return {status:'ok',review_queue:{total:0}};
      };
      const details=await doDetailFetch(1,[],'quick',null,{startedAt:base});
      return {details,scans,handed:calls.filter(m=>m.action==='handoff_comment_repairs'),run:attachExtensionRunProtocol('alpha_picks_sync','quick',{current:{status:'ok'},closed:{status:'ok'},details}).extension_run};
    """)
    assert result["scans"] == 0
    assert result["handed"][0]["article_ids"] == ["9500138"]
    assert result["run"]["derived_outcome"] == "complete"
    assert result["details"]["comment_backlog"]["pending_articles"] == 1


@pytest.mark.parametrize("selected", [None, 2])
def test_capture_keeps_revision_from_before_traversal_even_if_new_work_arrives(selected):
    result = _run_background(_DETAIL_FLOW_SETUP + r"""
      let revision=3;
      articleCommentEligibility=async()=>({status:'ok',allowed:true,comment_target_revision:revision});
      scrollToComments=async()=>{revision=4;return {mode:'backfill',stop_reason:'stable_bottom',stable_bottom_rounds:5};};
      const item={article_id:'9500136',url:'https://seekingalpha.com/article/9500136'};
    """ + (f"item.comment_target_revision={selected};" if selected is not None else "") + r"""
      const captured=await captureArticle(1,item,'backfill',true,{scope:'history'});
      return {captured,revision};
    """)
    assert result["captured"]["comment_target_revision"] == (3 if selected is None else selected)
    assert result["revision"] == 4


def test_manual_combined_save_uses_captured_not_postscan_metadata_revision():
    result = _run_background(_DETAIL_FLOW_SETUP + r"""
      cleanupCollectorTabs=registerCollectorTab=unregisterCollectorTab=safeRemoveTab=async()=>{};
      chrome.tabs.create=async()=>({id:1});
      captureArticle=async()=>({detail:await injectDetailScraper(),comments:[],comment_target_revision:7,
        scroll:{mode:'backfill',stop_reason:'stable_bottom',stable_bottom_rounds:5}});
      sendNativeMessage2=async message=>{
        calls.push(message);
        if(message.action==='save_articles_meta')return {status:'ok',need_comments:[{article_id:'9500136',comment_target_revision:8}]};
        if(message.action==='save_article_content')return {ok:true,body_saved:true};
        return {status:'ok'};
      };
      const summary=await doManualFetch([{symbol:'QXAE',role:'entry',event_anchor_date:'2054-07-15',lineage_id:7,
        url:'https://seekingalpha.com/alpha-picks/articles/9500136'}]);
      return {summary,save:calls.find(message=>message.action==='save_article_content')};
    """)
    assert result["summary"]["fetched"] == 1
    assert result["save"]["comment_target_revision"] == 7
