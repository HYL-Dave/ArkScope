"""Fixed public failure categories, not model accuracy judgments."""

from src.sa.article_review_failures import failure_dict


def failure_category(failure=None, *, diagnostics=None, code=None, uncertain=False):
    value = failure_dict(failure) or {}
    detail = diagnostics or value.get('diagnostics') or {}
    if hasattr(detail, 'model_dump'):
        detail = detail.model_dump(mode='json')
    if detail.get('finish_reason') in {'max_tokens', 'max_output_tokens', 'length'}:
        return 'output_exhausted'
    if value.get('kind') == 'local_admission' and value.get('detail') == 'rate_wait_exhausted':
        return 'rate_wait_exhausted'
    if value.get('kind') == 'local_admission' and value.get('detail') == 'overload_wait_exhausted':
        return 'overload_wait_exhausted'
    if value.get('kind') == 'timeout' or code == 'review_timeout':
        return 'local_timeout'
    if (value.get('http_status') in {408, 504}
            or value.get('provider_type') in {'timeout_error', 'request_timeout'}
            or value.get('provider_code') in {'request_timeout', 'request_timeout_error'}):
        return 'provider_timeout'
    if value.get('overload_rejection', {}).get('reason') == 'overloaded' or code == 'review_overloaded':
        return 'overload_rejected'
    if (value.get('rate_rejection', {}).get('reason') == 'billing_or_quota'
            or value.get('rate_limit_status') == 'rejected' or code == 'review_quota_rejected'):
        return 'quota_rejected'
    if value.get('rate_rejection', {}).get('reason') == 'rate_limited' or code == 'review_rate_limited':
        return 'rate_rejected'
    if uncertain or value.get('kind') in {'network', 'dns', 'tls', 'cleanup', 'transport'}:
        return 'outcome_unknown'
    return value.get('kind')


def step_failure_category(step, code=None):
    if ((step.get('completion_stop') in {'non_content', 'exhausted'} or code in {
                'review_result_incomplete', 'review_dossier_not_validated', 'review_comparison_not_validated'})
            and step.get('response_failure_category') == 'output_exhausted'):
        return 'output_exhausted'
    return failure_category(step.get('failure'), code=code, uncertain=step.get('state') == 'interrupted')


def transport_view(counts):
    if not counts:
        return None
    names = ('physical_calls', 'retries', 'http_429', 'rate_rejections', 'overload_rejections',
        'rate_retries', 'overload_retries', 'wait_seconds', 'rate_wait_seconds', 'overload_wait_seconds',
        'answer_responses', 'capacity', 'exhausted', 'queue_seconds', 'inference_seconds')
    result = {name: counts.get(name) for name in names}
    result['history'] = [{k: row[k] for k in ('category', 'http_status', 'ordinal', 'delay_seconds',
        'waited_seconds', 'status', 'wait_unconfirmed') if k in row} for row in counts.get('history', [])]
    return result
