"""Bounded, content-free evidence from the real comment scroll loop."""

from __future__ import annotations

import json

import pytest

from tests.test_sa_comment_capture import _round, _thread
from tests.test_sa_extension_reconciliation_flow import _run_background


@pytest.mark.parametrize("terminal", [
    {"budget_exhausted": True}, {"comments": 1054, "budget_exhausted": True}, None,
    {"budget_exhausted": True, "comments": 1054, "atBottom": False,
     "progress": {"scroll_y_before": 105000, "scroll_y_after": 110000, "document_height": 330000}},
    {"budget_exhausted": True, "comments": 1054, "atBottom": False,
     "progress": {"scroll_y_before": 105000, "scroll_y_after": 110000, "document_height": None, "viewport_height": 900}},
])
def test_timeout_does_not_replace_last_valid_geometry_with_an_incomplete_result(terminal):
    result = _run_background(r"""
      let now=0,round=0;
      Date.now=()=>now;
      globalThis.performance={now:()=>now};
      sleep=async ms=>{now+=ms;};
      chrome.scripting.executeScript=async()=>{
        round++;
        if(round===1) {
          now+=25;
          return [{result:{comments:1054,atBottom:false,clicked:false,loading:false,
            click_count:0,traversal_steps:8,render_wait_incomplete:false,
            visibility_state:'hidden',document_has_focus:false,
            progress:{scroll_y_before:100000,scroll_y_after:105000,document_height:330000,viewport_height:900},
            control_audit:{unresolved_candidates:0,items:[],omitted_count:0}}}];
        }
        now=609839;
        return [{result:TERMINAL}];
      };
      return await scrollToComments(1,{mode:'backfill',repairSeconds:600,articleId:'9500131'});
    """.replace("TERMINAL", json.dumps(terminal)))
    assert result["stop_reason"] == "timeout"
    assert result["comments_loaded"] == 1054
    assert result["last_observation"]["progress"] == {
        "scroll_y_before": 100000, "scroll_y_after": 105000,
        "document_height": 330000, "viewport_height": 900,
    }
    assert result["last_observation"]["elapsed_ms"] == 25
    assert result["last_observation"]["round_ms"] == 25
    diagnostic = result["diagnostics"]
    assert diagnostic["incomplete_observations"] == 1
    assert diagnostic["hidden_rounds"] == 1
    assert diagnostic["observations"][-1]["complete"] is False
    assert diagnostic["observations"][-1]["loading"] is None
    assert diagnostic["observations"][-1]["progress"] is None


def test_budget_expiry_before_any_dom_observation_is_unknown_not_zero_or_false():
    result = _run_background(r"""
      chrome.scripting.executeScript=async()=>[{result:{budget_exhausted:true}}];
      return await scrollToComments(1,{mode:'quick',articleId:'1'});
    """)
    assert result["last_observation"] is None
    assert result["stop_reason"] == "timeout"
    observation = result["diagnostics"]["observations"][0]
    assert observation["complete"] is False
    for key in ("comments", "at_bottom", "loading", "render_wait_incomplete", "visibility_state"):
        assert observation[key] is None


def test_diagnostic_window_is_bounded_and_does_not_change_scroll_limit_or_unresolved_outcome():
    result = _run_background(r"""
      let now=0,round=0;
      const logs=[];
      Date.now=()=>now;
      globalThis.performance={now:()=>now};
      sleep=async()=>{};
      console.info=(_label,payload)=>logs.push(JSON.parse(payload));
      chrome.scripting.executeScript=async()=>{
        now+=40;round++;
        return [{result:{comments:1200,atBottom:false,clicked:false,loading:round>1,
          click_count:0,traversal_steps:round===1?8:1,render_wait_incomplete:round>1,
          visibility_state:round===1?'visible':'hidden',document_has_focus:round===1,
          progress:{scroll_y_before:round*675,scroll_y_after:(round+1)*675,document_height:300000,viewport_height:900},
          control_audit:{unresolved_candidates:round===1?1:0,omitted_count:0,
            items:round===1?[{unresolved:true,tag:'button',label:'Show comments',href:null,
              reason:'outside_comment_controls',in_comment_scope:false,ancestors:[{tag:'section'}]}]:[]}}}];
      };
      const scroll=await scrollToComments(1,{mode:'backfill',articleId:'9500126'});
      return {scroll,logs,round};
    """)
    scroll = result["scroll"]
    diagnostic = scroll["diagnostics"]
    assert result["round"] == scroll["rounds"] == 140
    assert scroll["stop_reason"] == "controls_unresolved"
    assert scroll["stable_bottom_rounds"] == 0
    assert len(diagnostic["observations"]) == 12
    assert [row["round"] for row in diagnostic["observations"]] == [1, *range(130, 141)]
    assert diagnostic["omitted_observations"] == 128
    assert diagnostic["hidden_rounds"] == 139
    assert diagnostic["render_wait_incomplete_rounds"] == 139
    assert diagnostic["max_round_ms"] == 40
    assert diagnostic["observations"][0]["unresolved_count"] == 1
    assert diagnostic["observations"][-1]["progress"]["scroll_y_after"] == 95175
    assert result["logs"] == [scroll]
    assert len(json.dumps(scroll).encode()) < 16384


def test_unresolved_diagnostics_preserve_structure_without_page_text_or_urls():
    result = _run_background(r"""
      sleep=async()=>{};
      chrome.scripting.executeScript=async()=>[{result:{comments:0,atBottom:true,clicked:false,loading:false,
        click_count:0,traversal_steps:1,render_wait_incomplete:false,
        visibility_state:'visible',document_has_focus:false,
        progress:{scroll_y_before:100,scroll_y_after:100,document_height:900,viewport_height:800},
        control_audit:{unresolved_candidates:20,omitted_count:16,
          items:Array.from({length:20},(_,index)=>({unresolved:true,index,tag:'button',label:'Show comments',
            href:'https://seekingalpha.com/SECRET_PATH?token=SECRET_TOKEN',
            reason:'outside_comment_controls',in_comment_scope:false,
            ancestors:[{tag:'section',role:'SECRET_ROLE',classes:['SECRET_CLASS']}],
            text:'SECRET_COMMENT',author:'SECRET_AUTHOR'}))}}}];
      return await scrollToComments(1,{mode:'quick',articleId:'9500126'});
    """)
    assert result["stop_reason"] == "controls_unresolved"
    observation = result["diagnostics"]["observations"][0]
    assert observation["unresolved_count"] == 20
    assert len(observation["unresolved_controls"]) == 4
    assert observation["unresolved_controls"][0] == {
        "tag": "button", "intent": "comments", "reason": "outside_comment_controls",
        "in_comment_scope": False, "has_href": True, "ancestor_tags": ["section"],
    }
    assert observation["unresolved_controls_truncated"] is True
    assert "SECRET_" not in json.dumps(result)


def test_page_scan_exposes_visibility_and_resolved_vs_unresolved_controls_without_new_clicks():
    result = _round(_thread('<button id="accepted" type="button">Show 2 replies</button>')
                    + '<button id="unknown" type="button">Show comments</button>')
    assert result["clicked"] == ["accepted"]
    scan = result["result"]
    assert scan["visibility_state"] == "visible"
    assert scan["document_has_focus"] is False
    items = scan["control_audit"]["items"]
    accepted = next(item for item in items if item["guarded"])
    rejected = next(item for item in items if item["reason"] == "outside_comment_controls")
    assert accepted["unresolved"] is False
    assert rejected["unresolved"] is True


def test_transient_unresolved_evidence_survives_the_bounded_history():
    result = _run_background(r"""
      sleep=async()=>{};
      let round=0;
      chrome.scripting.executeScript=async()=>{
        round++;
        return [{result:{comments:129,atBottom:false,clicked:false,loading:false,
          progress:{scroll_y_before:0,scroll_y_after:100,document_height:2000,viewport_height:800},
          control_audit:{unresolved_candidates:round===2?1:0,omitted_count:0,
            items:round===2?[{unresolved:true,tag:'a',label:'View newest replies',
              reason:'label_unrecognized',in_comment_scope:true,href:'/SECRET',ancestors:[]}]:[]}}}];
      };
      return await scrollToComments(1,{mode:'backfill',articleId:'1'});
    """)
    assert result["rounds"] == 140
    assert result["stop_reason"] == "controls_unresolved"
    diagnostic = result["diagnostics"]
    assert 2 not in [row["round"] for row in diagnostic["observations"]]
    first = diagnostic["first_unresolved_observation"]
    assert first["round"] == 2
    assert first["unresolved_controls"][0]["intent"] == "replies"
    assert first["unresolved_controls"][0]["reason"] == "label_unrecognized"
    assert "SECRET" not in json.dumps(result)


def test_diagnostics_never_treat_absent_budget_flag_as_observed_false():
    result = _run_background(r"""
      const recorder=SACommentCapture.createScrollDiagnostics();
      return recorder.observe(null,1,10,10);
    """)
    assert result["budget_exhausted"] is None


def test_maximum_retained_control_metadata_stays_under_32_kib_and_filters_unknown_fields():
    result = _run_background(r"""
      sleep=async()=>{};
      const large=Number.MAX_SAFE_INTEGER;
      chrome.scripting.executeScript=async()=>[{result:{comments:large,atBottom:false,clicked:false,loading:false,
        click_count:large,traversal_steps:large,render_wait_incomplete:false,
        visibility_state:'SECRET_VISIBILITY',document_has_focus:false,
        progress:{scroll_y_before:large,scroll_y_after:large,document_height:large,viewport_height:large},
        control_audit:{unresolved_candidates:large,omitted_count:large,
          items:Array.from({length:64},()=>({unresolved:true,tag:'SECRET_TAG',label:'SECRET_LABEL',
            href:'SECRET_HREF',reason:'SECRET_REASON',in_comment_scope:false,
            ancestors:Array.from({length:20},()=>({tag:'SECRET_ANCESTOR'}))}))}}}];
      return await scrollToComments(1,{mode:'backfill',articleId:'1'});
    """)
    assert result["rounds"] == 140
    assert result["stop_reason"] == "controls_unresolved"
    assert len(result["diagnostics"]["observations"]) == 12
    encoded = json.dumps(result)
    assert "SECRET" not in encoded
    assert len(encoded.encode()) < 32768


def test_truncated_mixed_control_audit_does_not_claim_there_are_no_unresolved_controls():
    result = _run_background(r"""
      const recorder=SACommentCapture.createScrollDiagnostics();
      return recorder.observe({control_audit:{unresolved_candidates:2,omitted_count:2,
        items:Array.from({length:64},()=>({unresolved:false,tag:'button',label:'Show more'}))}},1,10,10);
    """)
    assert result["unresolved_count"] == 2
    assert result["unresolved_controls"] == []
    assert result["unresolved_controls_truncated"] is True
