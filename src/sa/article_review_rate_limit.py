"""Typed evidence for completed API rate rejections, never slow inference."""

from email.utils import parsedate_to_datetime
import math
import random
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

MAX_RESENDS = 6
MAX_WAIT_SECONDS = 900.0
OVERLOAD_DELAYS = (5, 10, 20, 40, 80, 120, 180, 240, 300, 360)
OVERLOAD_MAX_RESENDS = 10
OVERLOAD_MAX_WAIT_SECONDS = 1800.0
API_CHANNELS = frozenset({'openai_api', 'anthropic_api'})


class RateRejection(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True, strict=True)
    reason: Literal['rate_limited', 'billing_or_quota', 'partial_response', 'http_error']
    retry_after_s: float | None = Field(default=None, ge=0, allow_inf_nan=False)

    @property
    def retryable(self):
        return self.reason == 'rate_limited'


class OverloadRejection(BaseModel):
    model_config = ConfigDict(extra='forbid', frozen=True, strict=True)
    reason: Literal['overloaded', 'partial_response']
    retry_after_s: float | None = Field(default=None, ge=0, allow_inf_nan=False)


def _partial(body):
    if type(body) is not dict:
        return True
    pending = [body]
    for _ in range(4096):
        if not pending:
            return False
        value = pending.pop()
        if type(value) is list:
            pending.extend(value)
        elif type(value) is dict:
            if (type(value.get('status')) is str and value['status'] in
                    {'queued', 'in_progress', 'incomplete', 'completed', 'cancelled'}
                    or any(value.get(key) for key in
                        ('output', 'content', 'choices', 'delta', 'text', 'output_text', 'thinking'))):
                return True
            if 'usage' in value:
                usage = value['usage']
                if type(usage) is not dict:
                    return True
                values = list(usage.values())
                for _ in range(4096):
                    if not values:
                        break
                    item = values.pop()
                    if type(item) is dict:
                        values.extend(item.values())
                    elif type(item) not in (int, float) or item != 0:
                        return True
                else:
                    return True
            pending.extend(v for k, v in value.items() if k != 'usage' and type(v) in (dict, list))
    return True


def retry_after(headers, *, now):
    headers = {k.lower(): v for k, v in headers.items()}
    delay = None
    value = headers.get('retry-after')
    if value is not None:
        try:
            delay = float(value)
        except (ValueError, TypeError):
            try:
                delay = max(0.0, parsedate_to_datetime(value).timestamp() - now)
            except (ValueError, TypeError, OverflowError):
                pass
    if delay is None and headers.get('retry-after-ms') is not None:
        try:
            delay = float(headers['retry-after-ms']) / 1000.0
        except (ValueError, TypeError):
            pass
    return delay if delay is not None and math.isfinite(delay) and delay >= 0 else None


def overload_rejection(status, body, headers, *, now):
    error = body.get('error', body) if type(body) is dict else {}
    if (status != 529 or type(error) is not dict
            or error.get('type') != 'overloaded_error'):
        return None
    return OverloadRejection(reason='partial_response' if _partial(body) else 'overloaded',
        retry_after_s=retry_after(headers, now=now))


def rate_limit_rejection(status, body, headers, *, now):
    if type(status) is not int or status not in {400, 409, 429}:
        return None
    error = body.get('error', body) if type(body) is dict else {}
    error = error if type(error) is dict else {}
    codes = {value.lower() for name in ('type', 'code')
             if type(value := error.get(name)) is str}
    message = error.get('message', '')
    message = message.lower() if type(message) is str else ''
    billing = bool(codes & {'insufficient_quota', 'billing_hard_limit_reached', 'billing_not_active',
        'usage_limit_reached', 'credit_balance_too_low', 'spend_limit_exceeded'}) or any(
        phrase in message for phrase in ('credit balance', 'monthly spend', 'spend limit',
            'spending limit', 'billing', 'payment required', 'purchase credits', 'insufficient quota'))
    explicit = bool(codes & {'rate_limit_error', 'rate_limit_exceeded', 'too_many_requests'})
    if status != 429 and not explicit:
        return None
    delay = retry_after(headers, now=now)
    reason = ('partial_response' if _partial(body) else 'billing_or_quota' if billing else
              'rate_limited' if status == 429 or explicit else 'http_error')
    return RateRejection(reason=reason, retry_after_s=delay)


def retry_delay(signal, resend_count, *, jitter=random.random):
    return signal.retry_after_s if signal.retry_after_s is not None else min(60.0, 2.0 ** (resend_count + 1)) + jitter()


def overload_delay(signal, resend_count):
    return max(float(OVERLOAD_DELAYS[min(resend_count, len(OVERLOAD_DELAYS) - 1)]),
               signal.retry_after_s or 0.0)


def require_retry_channel(enabled, adapter):
    if enabled and adapter not in API_CHANNELS:
        raise ValueError('review_transport_retry_api_only')


def retry_policy(enabled=False, *, adapter=None):
    return dict(enabled=enabled, available=adapter is None or adapter in API_CHANNELS,
        rate=dict(max_retries=MAX_RESENDS, max_wait_seconds=MAX_WAIT_SECONDS),
        overload=dict(max_retries=OVERLOAD_MAX_RESENDS, max_wait_seconds=OVERLOAD_MAX_WAIT_SECONDS,
                      delays=list(OVERLOAD_DELAYS)))
