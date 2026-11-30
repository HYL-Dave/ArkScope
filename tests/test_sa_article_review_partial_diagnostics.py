"""Diagnostic collection cannot replace a transport error with a parser error."""
from tools.dev.sa_review_trial.controller import _gap_accounting


def test_no_diagnostic_failure_on_generic_legacy_stage_input():
    request = dict(stage='comparison', content=[dict(type='text', text='opaque fixture payload')])
    assert _gap_accounting(request, None, None, 'failed') is None
