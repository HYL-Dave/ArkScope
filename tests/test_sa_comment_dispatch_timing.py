import json
import os
import subprocess

import pytest

from tests.test_sa_comment_capture import DOM_RUNNER, _thread
from tests.test_sa_comment_repair_protocol import assert_matching, assert_rejected, payload
from tests.test_sa_comment_scan_metrics import TIMING_KEYS, metrics
from tests.test_sa_extension_reconciliation_flow import ROOT, _run_background


PAGE = {'time_origin_ms': 1000500, 'entry_ms': 580, 'exit_ms': 680}
BOUNDARY = {'time_origin_ms': 1000000, 'receipt_time_origin_ms': 1000000,
            'dispatch_ms': 1000, 'receipt_ms': 1250}


def timed_metrics():
    return {**metrics(), 'timing_measured_rounds': 1, 'timing_unavailable_rounds': 0,
            'timed_round_ms_total': 100, 'dispatch_to_entry_ms_total': 20,
            'page_execution_ms_total': 50, 'exit_to_receipt_ms_total': 30}


def observe(page=PAGE, boundary=BOUNDARY):
    return _run_background('const m=SACommentCapture.createScanMetrics();m.observe('
        + json.dumps({'page_timing': page}) + ',250,' + json.dumps(boundary)
        + ');return m.summary();')


def test_different_clock_origins_are_translated_into_three_intervals():
    result = observe()
    assert {key: result[key] for key in TIMING_KEYS} == {
        'timing_measured_rounds': 1, 'timing_unavailable_rounds': 0,
        'timed_round_ms_total': 250, 'dispatch_to_entry_ms_total': 80,
        'page_execution_ms_total': 100, 'exit_to_receipt_ms_total': 70,
    }
    assert all(type(value) is int and value >= 0 for value in result.values())
    assert 'time_origin_ms' not in result


@pytest.mark.parametrize('page,boundary', [
    (None, BOUNDARY), ({}, BOUNDARY),
    ({**PAGE, 'time_origin_ms': None}, BOUNDARY),
    ({**PAGE, 'time_origin_ms': 0}, BOUNDARY),
    ({**PAGE, 'time_origin_ms': True}, BOUNDARY),
    ({**PAGE, 'time_origin_ms': '1000500'}, BOUNDARY),
    ({**PAGE, 'time_origin_ms': 2**53}, BOUNDARY),
    ({**PAGE, 'entry_ms': -1}, BOUNDARY),
    ({**PAGE, 'exit_ms': 579}, BOUNDARY),
    ({**PAGE, 'entry_ms': 499}, BOUNDARY),
    ({**PAGE, 'entry_ms': 499.9}, BOUNDARY),
    ({**PAGE, 'exit_ms': 751}, BOUNDARY),
    ({**PAGE, 'exit_ms': 750.1}, BOUNDARY),
    (PAGE, None), (PAGE, {**BOUNDARY, 'time_origin_ms': None}),
    (PAGE, {**BOUNDARY, 'receipt_time_origin_ms': 1000001}),
    (PAGE, {**BOUNDARY, 'receipt_ms': 999}),
    (PAGE, {**BOUNDARY, 'receipt_ms': 1249}),
    (PAGE, {**BOUNDARY, 'dispatch_ms': True}),
    ({**PAGE, 'entry_ms': '580'}, BOUNDARY),
    ({**PAGE, 'exit_ms': 2**53}, BOUNDARY),
])
def test_incomparable_or_missing_clocks_are_unknown_not_zero_cost(page, boundary):
    result = observe(page, boundary)
    assert result['timing_measured_rounds'] == 0
    assert result['timing_unavailable_rounds'] == result['rounds'] == 1
    assert all(result[key] == 0 for key in TIMING_KEYS[2:])
    assert result['round_ms_total'] == 250


def test_fractional_clocks_keep_rounding_loss_bounded():
    result = observe({**PAGE, 'entry_ms': 580.9, 'exit_ms': 680.1})
    assert result['timing_measured_rounds'] == 1
    assert result['timed_round_ms_total'] == 250
    assert [result[key] for key in TIMING_KEYS[3:]] == [80, 99, 69]
    assert result['timed_round_ms_total'] - sum(result[key] for key in TIMING_KEYS[3:]) < 3


def test_summary_size_and_privacy_are_constant_for_measured_rounds():
    result = _run_background('''
      const m=SACommentCapture.createScanMetrics();
      for(let i=0;i<10000;i++)m.observe({page_timing:PAGE,title:'private',url:'private',author:'private'},250,BOUNDARY);
      return m.summary();
    '''.replace('PAGE', json.dumps(PAGE)).replace('BOUNDARY', json.dumps(BOUNDARY)))
    assert result['timing_measured_rounds'] == 10000
    assert result['timed_round_ms_total'] == 2500000
    assert result['dispatch_to_entry_ms_total'] == 800000
    assert result['page_execution_ms_total'] == 1000000
    assert result['exit_to_receipt_ms_total'] == 700000
    assert set(result) == set(metrics()) | set(TIMING_KEYS)
    assert len(json.dumps(result)) < 1024
    assert all(type(value) is int and value >= 0 for value in result.values())


def test_partial_measurements_keep_their_own_round_trip_denominator():
    result = _run_background('''
      const m=SACommentCapture.createScanMetrics();
      m.observe({page_timing:PAGE},250,BOUNDARY);
      m.observe(null,900);
      return m.summary();
    '''.replace('PAGE', json.dumps(PAGE)).replace('BOUNDARY', json.dumps(BOUNDARY)))
    assert result['round_ms_total'] == 1150
    assert result['timed_round_ms_total'] == 250
    assert result['timing_measured_rounds'] == result['timing_unavailable_rounds'] == 1


@pytest.mark.parametrize('options', [{}, {'deadlineMs': 0}, {'token': 'not-this-document'}])
def test_actual_page_function_times_normal_and_early_returns(options):
    injected = _run_background('return {func:SACommentCapture.scanPage.toString(),args:[]};')
    runner = DOM_RUNNER.replace('w.clicked=[];', '''
      let clock=0;w.performance.now=()=>++clock;
      Object.defineProperty(w.performance,'timeOrigin',{value:1000500});w.clicked=[];
    ''')
    completed = subprocess.run(['node', '-e', runner, json.dumps({**injected,
        'args': [options], 'html': _thread('<button id="expand">See More Replies</button>')})],
        cwd=ROOT, capture_output=True, text=True, check=True, timeout=10)
    result = json.loads(completed.stdout)
    timing = result['result']['page_timing']
    assert set(timing) == {'time_origin_ms', 'entry_ms', 'exit_ms'}
    assert timing['time_origin_ms'] == 1000500
    assert timing['entry_ms'] == 1
    assert timing['exit_ms'] > timing['entry_ms']
    assert result['clicked'] == ([] if options else ['expand'])


@pytest.mark.parametrize('correction', [-1000, 1000])
def test_background_orchestration_uses_monotonic_stamps_and_keeps_settle_outside(correction):
    result = _run_background('''
      let clock=1000,wall=0,round=0;
      globalThis.performance={timeOrigin:1000000,now:()=>clock};
      Date.now=()=>wall;sleep=async ms=>{clock+=ms;wall+=ms;};
      chrome.scripting.executeScript=async()=>{
        const before=clock;clock+=250;wall+=250;
        if(++round===2)wall+=CORRECTION;
        return [{result:{comments:1,atBottom:true,clicked:false,loading:false,
          page_timing:{time_origin_ms:1000500,entry_ms:before-500+80,exit_ms:before-500+180}}}];
      };
      return await scrollToComments(1,{repairSeconds:600});
    '''.replace('CORRECTION', str(correction)))
    observed = result['scan_metrics']
    assert result['stop_reason'] == 'stable_bottom'
    assert result['rounds'] == observed['timing_measured_rounds'] == 6
    assert observed['timing_unavailable_rounds'] == 0
    assert observed['dispatch_to_entry_ms_total'] == 480
    assert observed['page_execution_ms_total'] == 600
    assert observed['exit_to_receipt_ms_total'] == 420
    assert observed['round_ms_total'] == observed['timed_round_ms_total'] == 1500
    assert result['elapsed_ms'] > observed['timed_round_ms_total']


def test_new_and_historical_metric_shapes_survive_both_protocols(tmp_path):
    for value in (metrics(), timed_metrics()):
        result = assert_matching(tmp_path, payload(scan_metrics=value))
        assert result['comment_repair']['scan_metrics'] == value


@pytest.mark.parametrize('shape', ['legacy', 'current'])
@pytest.mark.parametrize('state', ['complete', 'partial', 'failed'])
def test_saved_outbox_replay_keeps_metric_shape_and_receipt_identity(tmp_path, shape, state):
    from src.sa.extension_run_protocol import derive_run_result
    from tests.test_sa_extension_telemetry_outbox import repair_event, replay_event

    event = repair_event(state)
    value = metrics() if shape == 'legacy' else timed_metrics()
    event['result']['comment_repair']['scan_metrics'] = value
    result = replay_event(tmp_path, event)
    assert result['submitted']['delivery'] == 'pending'
    assert result['flushed'][0]['delivery'] == 'persisted'
    assert result['queue'] == []
    assert len(result['delivered']) == 2
    assert result['delivered'][0] == result['delivered'][1]
    for record in [*result['pending'], *result['delivered']]:
        assert record['client_event_id'] == event['client_event_id']
        assert record['result']['comment_repair']['scan_metrics'] == value
        assert derive_run_result(record['result'])['comment_repair']['scan_metrics'] == value
    for summary in (result['pendingSummary'], result['summary']):
        assert summary['comment_repair']['scan_metrics'] == value


@pytest.mark.parametrize('key', TIMING_KEYS)
def test_partial_timing_group_is_rejected_by_both_validators(tmp_path, key):
    value = timed_metrics()
    del value[key]
    assert_rejected(tmp_path, payload(scan_metrics=value))


@pytest.mark.parametrize('changes', [
    {'timing_measured_rounds': 2}, {'timing_unavailable_rounds': 1},
    {'timed_round_ms_total': 101}, {'dispatch_to_entry_ms_total': 101},
    {'page_execution_ms_total': -1}, {'exit_to_receipt_ms_total': True},
    {'timed_round_ms_total': 2**53}, {'page_execution_ms_total': 1.5},
    {'dispatch_to_entry_ms_total': '20'}, {'private': 'secret'},
    {'dispatch_to_entry_ms_total': 21},
    {'timing_measured_rounds': 0, 'timing_unavailable_rounds': 1},
])
def test_invalid_timing_group_is_rejected_by_both_validators(tmp_path, changes):
    assert_rejected(tmp_path, payload(scan_metrics={**timed_metrics(), **changes}))


@pytest.mark.parametrize('browser_name', ['chromium', 'firefox'])
@pytest.mark.skipif(os.environ.get('ARKSCOPE_BROWSER_ACCEPTANCE') != '1', reason='isolated installed-browser gate')
def test_real_browser_context_origins_fit_the_measured_round_trip(browser_name):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = getattr(pw, browser_name).launch(headless=True, proxy={'server': 'http://127.0.0.1:9'})
        try:
            page = browser.new_page()
            page.route('**/*', lambda route: route.fulfill(body='<html><body>Fixture</body></html>', content_type='text/html'))
            page.goto('https://seekingalpha.com/article/123-fixture')
            page.add_script_tag(path=str(ROOT / 'extensions/sa_alpha_picks/comment_capture.js'))
            result = page.evaluate('''async()=>{
              await new Promise(resolve=>setTimeout(resolve,30));
              const frame=document.createElement('iframe');document.body.append(frame);
              const scan=frame.contentWindow.eval('('+SACommentCapture.scanPage.toString()+')');
              const origin=performance.timeOrigin,before=performance.now();
              await new Promise(resolve=>setTimeout(resolve,30));
              const check=await scan({deadlineMs:0});
              await new Promise(resolve=>setTimeout(resolve,30));
              const after=performance.now(),metrics=SACommentCapture.createScanMetrics();
              metrics.observe(check,Math.floor(after-before),{time_origin_ms:origin,
                receipt_time_origin_ms:performance.timeOrigin,dispatch_ms:before,receipt_ms:after});
              return {metrics:metrics.summary(),different_origins:origin!==check.page_timing.time_origin_ms};
            }''')
            assert result['different_origins'] is True
            value = result['metrics']
            assert value['timing_measured_rounds'] == 1
            assert value['timing_unavailable_rounds'] == 0
            assert value['dispatch_to_entry_ms_total'] > 0
            assert value['exit_to_receipt_ms_total'] > 0
        finally:
            browser.close()
