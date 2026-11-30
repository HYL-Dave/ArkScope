"""Logical answer history and new physical calls have distinct accounting."""

import json

from src.sa.article_review_completion import CompletionFeedback, CompletionMeta, _digest


def answer_attempts(attempt):
    history = attempt.get("rounds", [])
    if type(history) is not list or len(history) > 2 or any(type(a) is not dict or "rounds" in a for a in history):
        raise ValueError("trial_completion_history_invalid")
    values = [*history, attempt]
    for index, value in enumerate(values):
        if value.get("kind") == "historical_seed":
            from .seeds import check_seed_event

            if index or "completion" not in attempt:
                raise ValueError("trial_completion_history_invalid")
            seed = check_seed_event(value)
            if seed.mode == "validated_dependency" and len(values) != 1:
                raise ValueError("trial_completion_history_invalid")
        elif "kind" in value or "seed" in value:
            raise ValueError("trial_completion_history_invalid")
    if "completion" not in attempt:
        if history:
            raise ValueError("trial_completion_history_invalid")
        return values
    first = CompletionMeta.model_validate(values[0]["completion"])
    for index, value in enumerate(values):
        meta = CompletionMeta.model_validate(value["completion"])
        if (meta.round != index or meta.source_sha256 != first.source_sha256
                or meta.max_repairs != first.max_repairs or value["row_id"] != attempt["row_id"]
                or value["stage"] != attempt["stage"]
                or index and meta.parent_request_sha256 != values[index - 1]["request_sha256"]
                or index < len(values) - 1 and value["status"] != "failed"):
            raise ValueError("trial_completion_history_invalid")
        if index:
            previous = values[index - 1]
            answer = (previous.get("result") or {}).get("visible_output")
            feedback = previous.get("completion_feedback")
            if (type(answer) is not str or type(feedback) is not dict
                    or _digest(answer) != meta.previous_answer_sha256
                    or _digest(feedback) != meta.feedback_sha256):
                raise ValueError("trial_completion_history_invalid")
            CompletionFeedback.model_validate_json(json.dumps(feedback))
    return values


def physical_attempts(attempt):
    return [value for value in answer_attempts(attempt) if value.get("kind") != "historical_seed"]


def _historical_usage(event):
    seed = event["seed"]
    if seed.get("carrier") == "diagnostic_delivery":
        usage = seed["diagnostic"]["summary"].get("usage", {})
        return {name: usage.get(name) for name in ("input_tokens", "output_tokens", "image_tokens", "cost_usd")}
    return seed["response"]["usage"]


def round_summary(attempt):
    if not attempt or "completion" not in attempt:
        return {}
    from .diagnostics import diagnostic_fields
    from src.sa.article_review_failures import failure_dict
    from src.sa.article_review_answer_changes import comparison_changes

    values = answer_attempts(attempt)
    historical = values[0] if values[0].get("kind") == "historical_seed" else None
    physical = physical_attempts(attempt)
    return dict(completion_version=attempt["completion"]["version"],
        completion_stop=attempt.get("completion_stop"), physical_calls=len(physical),
        historical_seed_count=int(historical is not None),
        historical_seed_mode=historical["seed"]["mode"] if historical else None,
        historical_seed_carrier=historical["seed"].get("carrier", "native_result") if historical else None,
        historical_usage=_historical_usage(historical) if historical else None,
        historical_accounting=(historical["seed"]["diagnostic"]["accounting"] if historical
            and historical["seed"].get("carrier") == "diagnostic_delivery" else None),
        historical_sdk_turns=historical["seed"]["historical_sdk_turns"] if historical else None,
        first_answer_status=values[0]["status"], final_answer_status=values[-1]["status"],
        repairs_performed=len(values) - 1,
        rounds=[dict(round=value["completion"]["round"], status=value["status"],
            kind=value.get("kind", "physical_call"),
            request_sha256=value["request_sha256"], seconds=value.get("seconds"),
            **({name: value[name] for name in ("original_request_sha256", "original_response_sha256",
                "new_validation_request_sha256")} if value.get("kind") == "historical_seed" else {}),
            failure=failure_dict(value.get("failure")), feedback=value.get("completion_feedback"),
            usage=(_historical_usage(value) if value.get("kind") == "historical_seed" else
                {name: value.get(name) for name in ("input_tokens", "output_tokens", "image_tokens", "cost_usd")}),
            decision_changes=(comparison_changes((values[index - 1].get("result") or {}).get("raw_json"),
                (value.get("result") or {}).get("raw_json"))
                if index and value["stage"] == "comparison" else None),
            **diagnostic_fields(value)) for index, value in enumerate(values)])
