"""Closed transport failures are not unresolved account executions."""

import asyncio
from types import SimpleNamespace

import httpx2
import pytest

from src.sa.article_review_failures import classify_failure, safe_failure
from src.sa.article_review_route import ReviewUnavailable
from tests.test_sa_article_review_chatgpt_sse import wire, Bytes, call, closed, delta


@pytest.mark.parametrize('error', [httpx2.ReadTimeout('private'), asyncio.TimeoutError('private')])
def test_direct_runtime_timeout_retains_typed_kind(error):
    assert classify_failure(error).kind == 'timeout'


@pytest.mark.parametrize('done,closed_ok', [(False, True), (True, False)])
def test_unclosed_task_or_client_never_gets_positive_cleanup_proof(done, closed_ok):
    from src.auth_drivers.article_review_openai_api import record_cleanup
    error = ReviewUnavailable('review_timeout')
    record_cleanup(error, task=SimpleNamespace(done=lambda: done), closed=closed_ok)
    assert error.failure.cleanup_failed is True
    assert error.failure.cleanup_confirmed is None


@pytest.mark.parametrize('outer_timeout', [False, True])
def test_closed_chatgpt_timeout_is_positive_cleanup_evidence(wire, outer_timeout):
    wire.replies.append(Bytes([delta('still working')], hang=True))
    async def run():
        try:
            if outer_timeout:
                await asyncio.wait_for(call(wire, timeout=1), timeout=.1)
            else:
                await call(wire, timeout=.1)
        except (ReviewUnavailable, TimeoutError, asyncio.TimeoutError) as exc:
            return classify_failure(exc)
        raise AssertionError('timeout missing')
    failure = asyncio.run(run())
    assert failure.kind == 'timeout'
    assert getattr(failure, 'cleanup_confirmed', None) is True
    assert not failure.cleanup_failed
    closed(wire)
    assert len(wire.requests) == 1


def test_cleanup_conflict_is_not_accepted():
    assert safe_failure(dict(kind='timeout', cleanup_failed=True, cleanup_confirmed=True)) is None


@pytest.mark.parametrize('module', ['article_review_openai_api', 'article_review_anthropic_api'])
def test_api_timeout_cleanup_is_carried_through_outer_cancel(tmp_path, module):
    from importlib import import_module
    from tests.test_sa_article_review_route import CHANNELS, context, request, ceiling
    from src.sa.article_review_route import resolve_review_route
    from src.sa.article_review_transport import run_review_transport
    from src.sa.article_review_diagnostics import diagnostic_scope

    index = 0 if module.endswith('openai_api') else 1
    route = resolve_review_route(**context(tmp_path, CHANNELS[index])).model_copy(update={'timeout_s': .1})
    req = request(route=route)
    observed = dict(calls=0, closed=0)
    async def send(**kwargs):
        observed['calls'] += 1
        await asyncio.Event().wait()
    async def close():
        observed['closed'] += 1
    fake = SimpleNamespace(close=close, responses=SimpleNamespace(create=send), messages=SimpleNamespace(create=send))
    cls = getattr(import_module('src.auth_drivers.' + module), 'OpenAIReviewTransport' if index == 0 else 'AnthropicReviewTransport')
    transport = cls(client=lambda **_: fake, test_only=True)
    with diagnostic_scope():
        with pytest.raises(ReviewUnavailable) as caught:
            asyncio.run(run_review_transport(route=route, request=req, ceiling=ceiling(route, req), transport=transport, test_only=True))
    assert caught.value.failure.kind == 'timeout'
    assert getattr(caught.value.failure, 'cleanup_confirmed', None) is True
    assert observed == dict(calls=1, closed=1)
