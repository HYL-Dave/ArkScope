"""Opt-in archival finish; default output boundaries remain unchanged."""

import pytest

from src.agents.shared.output_boundary import OutputGuard, OutputBoundaryError


@pytest.mark.parametrize('split', range(24))
@pytest.mark.parametrize('suffix', ['selected-secret', 'selected-', 'safe tail'])
def test_private_finish_retains_safe_text_and_masks_only_matching_suffix(split, suffix):
    guard = OutputGuard(('selected-secret',))
    stream = guard.stream()
    value = 'answer: ' + suffix
    result = stream.feed(value[:split]) + stream.feed(value[split:])
    result += stream.finish(redact_incomplete_prefixes=True)
    assert result == 'answer: ' + ('safe tail' if suffix == 'safe tail' else '[REDACTED]')
    assert stream.finish(redact_incomplete_prefixes=True) == ''


def test_default_finish_and_abort_are_unchanged():
    guard = OutputGuard(('selected-secret',))
    stream = guard.stream()
    assert stream.feed('selected-') + stream.finish() == 'selected-'
    stream = guard.stream()
    assert stream.feed('selected-') == ''
    stream.abort()
    assert stream.finish(redact_incomplete_prefixes=True) == ''


def test_overlapping_suffix_and_completed_redaction_merge():
    guard = OutputGuard(('abcdef', 'defxyz', 'xyzw'))
    stream = guard.stream()
    assert stream.feed('safe abcdefxyz') + stream.finish(redact_incomplete_prefixes=True) == 'safe [REDACTED]'


def test_late_credentials_and_encoded_prefixes_are_protected():
    guard = OutputGuard(('long sentinel value to keep pending bytes',))
    stream = guard.stream()
    first = stream.feed('retained token%20with')
    guard.add_secret('token with space')
    assert first + stream.finish(redact_incomplete_prefixes=True) == 'retained [REDACTED]'


def test_unsafe_redaction_marker_is_still_rejected():
    guard = OutputGuard(('REDACTED',))
    stream = guard.stream()
    stream.feed('REDA')
    with pytest.raises(OutputBoundaryError, match='redaction_marker_conflict'):
        stream.finish(redact_incomplete_prefixes=True)
