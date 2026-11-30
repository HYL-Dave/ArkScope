"""Explicit, bounded official-grant capability checks. No cached admission writes."""

import asyncio

from src.model_capabilities import registered_model_for

from .chatgpt_oauth_login import refresh_if_needed
from .chatgpt_oauth_probe import _PROBE_MODEL, _to_dict
from . import chatgpt_official_transport as transport
from .probe_harness import ProbeResult
from .subscription_structured_output import run_subscription_structured_output_async


async def _web_probe(record, model):
    client = transport.official_client(record.access_token, timeout_s=30)
    stream = None
    try:
        stream = await client.responses.create(model=model,
            input=[{'role': 'user', 'content': 'Use web search once to find the official OpenAI website. Return its URL.'}],
            tools=[{'type': 'web_search'}], stream=True, store=False)
        completed, searched = False, False
        async for event in stream:
            raw = _to_dict(event)
            if raw.get('type') in {'error', 'response.failed', 'response.incomplete'}:
                raise transport.OfficialTransportError(transport.official_error(raw))
            if raw.get('type') == 'response.completed':
                completed = True
                searched = any(item.get('type') == 'web_search_call' and item.get('status') == 'completed'
                    for item in (raw.get('response') or {}).get('output', []))
        return completed and searched
    finally:
        if stream is not None:
            await stream.close()
        await client.close()


def run_official_probe(*, credential_id, token_store, model=_PROBE_MODEL, include_web_search=False):
    """Settings checks schema/function/effort. Web search is a separate opt-in probe."""
    async def run():
        capability = registered_model_for(model)
        if capability is None or capability.provider != "openai" or not capability.new_execution_allowed:
            raise transport.OfficialTransportError("model_not_in_registry")
        rows = []
        record = await asyncio.to_thread(refresh_if_needed, credential_id=credential_id, token_store=token_store)
        models = await transport.official_models(record)
        if model not in {row.id for row in models}:
            raise transport.OfficialTransportError('model_unavailable')
        transport.require_current_registration(record, token_store, credential_id)
        payload = await run_subscription_structured_output_async(provider='openai', auth_mode='chatgpt_oauth',
            credential_id=credential_id, model=model, token_store=token_store, timeout_s=30,
            system='Return the requested result through emit_check.', user='Return ok=true.',
            output_name='emit_check', output_description='Emit the availability check.', effort='low',
            schema={'type': 'object', 'properties': {'ok': {'type': 'boolean'}},
                    'required': ['ok'], 'additionalProperties': False})
        rows.append(ProbeResult(name='Official schema tool and effort', passed=payload.get('ok') is True,
            expected='Selected model, namespaced function, schema, low effort, completed stream',
            observed='Completed schema result' if payload.get('ok') is True else 'Unexpected result').model_dump())
        if include_web_search:
            transport.require_current_registration(record, token_store, credential_id)
            ok = await _web_probe(record, model)
            rows.append(ProbeResult(name='Official Web search', passed=ok,
                expected='Completed Web search call and completed response',
                observed='Completed' if ok else 'No completed search evidence').model_dump())
        return {'passed': all(row['passed'] for row in rows), 'probes': rows}

    async def bounded():
        return await asyncio.wait_for(run(), timeout=90 if include_web_search else 55)

    try:
        return asyncio.run(bounded())
    except Exception as exc:
        code = getattr(exc, 'code', None) or getattr(exc, 'error_code', None)
        safe = code if isinstance(code, str) and code.replace('_', '').isalnum() else 'probe_failed'
        row = ProbeResult(name='Official ChatGPT', passed=False,
            expected='Selected account and model on the public Responses endpoint', error=safe)
        return {'passed': False, 'probes': [row.model_dump()]}
