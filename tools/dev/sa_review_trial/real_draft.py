"""Unsigned real-trial planning from explicit prepared inputs; no acquisition."""

from datetime import datetime, timezone
import hashlib

from src.sa import article_review_decisions, article_review_dossiers
from src.sa.article_review_batches import comparison_units
from src.sa.article_review_fingerprints import _project
from src.sa.article_review_completion import CompletionPolicy
from src.sa.article_review_route import ADAPTER_VERSIONS, AUTH_VERSION, CHANNELS, ReviewLimits
from src.sa.article_review_wire_schema import schema_identity

from .contracts import MATRIX_ROWS, callable_digest, code_identity, value_digest
from .controller import environment_preflight
from .draft import OUTPUT_CAP, account_overrides, completion_budget, planning_budget, runtime_metadata
from .real_budget import _image_coverage
from .real_inputs import PreparedRealInput, inventory
from . import stages


_LIMIT_FIELDS = frozenset({"max_context_bytes", "max_images", "max_image_bytes",
    "max_pixels_per_image", "max_output_bytes", "max_output_tokens"})
_COUNT_FIELDS = frozenset({"cases", "articles", "units"})
_REVIEWED_EXPIRY = datetime(2026, 11, 4, 13, 0, 0, tzinfo=timezone.utc)


def _limits(values):
    try:
        if type(values) is not dict or set(values) != _LIMIT_FIELDS:
            raise ValueError
        result = ReviewLimits(**values)
        if result.max_output_tokens > OUTPUT_CAP:
            raise ValueError
        return result
    except (ValueError, TypeError):
        raise ValueError("trial_real_limits_invalid") from None


def _expiry(created_at, expires_at):
    try:
        if type(created_at) is not str or type(expires_at) is not str:
            raise ValueError
        start, end = datetime.fromisoformat(created_at), datetime.fromisoformat(expires_at)
        if (start.utcoffset() is None or end.utcoffset() is None or end <= start
                or end > _REVIEWED_EXPIRY):
            raise ValueError
    except (ValueError, TypeError):
        raise ValueError("trial_draft_expiry_invalid") from None


def _budget(model, adapter, *, calls, limits):
    budget, usd = planning_budget(model, adapter)
    # Actual B context is unknowable until validated A exists. Plan against the
    # explicitly supplied per-request ceiling rather than manufacture a payload.
    input_estimate = calls * (limits.max_context_bytes + limits.max_images * 4096)
    output_estimate = calls * limits.max_output_tokens
    budget.update(estimated_input_tokens=input_estimate,
        estimated_output_tokens=output_estimate,
        estimate_source=("Conservative real-trial ledger ceiling, NOT expected or billed usage: planned stages * "
            "(approved encoded context byte ceiling at 1 token/byte + approved image "
            "count ceiling * 4096 image tokens). Output: sum of requested stage output "
            "caps. Not measured usage or a tokenizer guarantee; B waits for actual A; "
            "SDK continuations are approximate and retain the existing reservation."))
    for dimension in ("input_tokens", "output_tokens"):
        estimate, reserve = budget["estimated_" + dimension], budget["reservation"][dimension]
        budget[dimension] = 2 * estimate + reserve
        budget[dimension.split("_")[0] + "_calculation"] = f"{estimate} * 2 + {reserve}"
    return budget, usd


def make_real_draft(*, prepared, accounts, limits, created_at, expires_at, expected_counts,
                    completion=None, row_accounts=None):
    """Freeze an unsigned plan, not a source-read, image or model authorization."""
    overrides = account_overrides(accounts, row_accounts, row_ids=[row_id for row_id, _ in MATRIX_ROWS])
    policy = CompletionPolicy.model_validate(completion) if completion is not None else None
    _expiry(created_at, expires_at)
    limits = _limits(limits)
    if type(prepared) is not PreparedRealInput:
        raise ValueError("trial_real_prepared_input_required")
    prepared = PreparedRealInput.model_validate_json(prepared.model_dump_json())
    counted = inventory(prepared.cases)
    if (type(expected_counts) is not dict or set(expected_counts) != _COUNT_FIELDS
            or any(type(value) is not int or value <= 0 for value in expected_counts.values())
            or any(counted[key] != value for key, value in expected_counts.items())):
        raise ValueError("trial_real_inventory_changed")
    calls = counted["articles"] + counted["units"]
    if calls > 200:
        raise ValueError("trial_stage_plan_invalid")
    available = {p.article_id: sum(image.failure_code is None for image in p.images) for p in prepared.images}
    if any(count > limits.max_images for count in available.values()):
        raise ValueError("trial_real_limits_invalid")
    projected_images = max(sum(available[a.article_id] for a in _project(case.packet, unit_id)[1])
        for case in prepared.cases for unit_id in comparison_units(case.packet))
    # Twelve is an article preparation limit, not a multi-article B limit.
    # Larger request ceilings must be explicit and supported by this inventory.
    if limits.max_images > max(12, projected_images):
        raise ValueError("trial_real_limits_invalid")
    versions = runtime_metadata()
    rows = []
    maximum = calls
    for row_id, (model, effort, adapter) in MATRIX_ROWS:
        (provider, auth_mode), (_, package) = next(
            (key, value) for key, value in CHANNELS.items() if value[0] == adapter)
        budget, usd = _budget(model, adapter, calls=calls, limits=limits)
        maximum = completion_budget(budget, completion=policy, calls=calls)
        rows.append(dict(id=row_id, pairing=dict(provider=provider, model=model,
            effort=effort, adapter=adapter, adapter_version=ADAPTER_VERSIONS[adapter],
            sdk_package=package, sdk_version=versions["packages"][package], auth_mode=auth_mode,
            auth_version=AUTH_VERSION, auth_revision=None, registration_revision=None),
            account=dict(overrides.get(row_id, accounts[adapter])), auth_metadata=dict(status="unconfirmed"),
            completion=policy.model_dump(mode="json") if policy is not None else None,
            approval_reference=None, capability_receipt_sha256=None,
            capability_status="requires_reviewed_synthetic_evidence",
            limits={**limits.model_dump(mode="json"), "max_budget_usd": usd},
            budget=budget, max_budget_usd=usd, planned_calls=calls, maximum_calls=maximum,
            generation_sha256=None, input_sha256=None, request_sha256=None,
            wire_schema_identity=schema_identity(adapter),
            builder_sha256=callable_digest(stages.build_request),
            validator_sha256=callable_digest(stages.validate_result)))
    prompts = {label: dict(sha256=hashlib.sha256(module.SYSTEM_PROMPT.encode()).hexdigest(),
        prompt_version=module.PROMPT_VERSION, schema_version=module.SCHEMA_VERSION,
        validator_version=module.VALIDATOR_VERSION) for label, module in (
            ("A", article_review_dossiers), ("B", article_review_decisions))}
    templates = prepared.model_dump(mode="json")
    return dict(format="sa-real-trial-unsigned-draft-v1", status="unsigned_draft", issuable=False,
        phase="real", authorization_id=None, approval_reference=None, ledger_instance_id=None,
        created_at=created_at, proposed_expires_at=expires_at,
        frozen_code=code_identity().model_dump(), runtime_metadata=versions,
        environment_preflight=environment_preflight(), prompts=prompts, inventory=counted,
        image_coverage=_image_coverage(prepared),
        expected_counts=dict(expected_counts), planned_calls_per_row=calls,
        maximum_calls_per_row=maximum, maximum_calls_total=maximum * len(rows),
        planned_calls_total=calls * len(rows), prepared_input_sha256=value_digest(templates),
        input_templates=templates, rows=rows,
        request_hash_status="wait_for_actual_validated_A_and_bound_route",
        blockers=["Separate reviewed source-read and image acquisition approval required",
            "Recount exact inventory and freeze actual numeric ceilings before dispatch",
            "Reviewed synthetic capability evidence and per-row real approval required",
            "Final route-bound generations and actual B requests are not available yet",
            "Private real operator and its audit coverage require separate review"],
        limitations=["No-claim event candidates remain fail-closed; no fabricated evidence",
            "Single-candidate synthetic coverage does not certify competitive selection"],
        expiry_policy="Fixed proposed expiry; no automatic extension or grant issuance.")


def summary(value):
    """Content/account-free planning summary for the operator and reviewer."""
    lines = ["# Real Trial Authorization Draft", "", "Status: unsigned; not issuable.",
        "Code: `" + value["frozen_code"]["revision"] + "`",
        "Proposed expiry: " + value["proposed_expires_at"],
        "Cases/articles/units: " + "/".join(str(value["inventory"][key]) for key in
            ("cases", "articles", "units")),
        "First-pass calls per row: " + str(value["planned_calls_per_row"]),
        "Maximum calls per row including completion: " + str(value.get("maximum_calls_per_row", value["planned_calls_per_row"])), "",
        "Real image coverage: " + str(value["image_coverage"]["available_refs"]) + "/" +
            str(value["image_coverage"]["retained_refs"]) + " available", "",
        "| Model | Channel | Input budget | Output budget | Per-stage SDK USD |",
        "| --- | --- | ---: | ---: | ---: |"]
    for row in value["rows"]:
        pair, budget = row["pairing"], row["budget"]
        lines.append(f'| {pair["model"]} | {pair["adapter"]} | {budget["input_tokens"]} | '
            f'{budget["output_tokens"]} | {row["max_budget_usd"] if row["max_budget_usd"] is not None else "not applicable"} |')
    formula = ("Each budget dimension reserves every maximum new dispatch separately."
               if any(row.get("completion") is not None for row in value["rows"]) else
               "Each budget dimension is 2 * estimated usage + one reservation.")
    lines.extend(["", formula,
        "Conservative ledger ceilings include encoded payload bytes; base64 bytes are not token usage.",
        "Expected usage is a separate scenario; actual usage and total USD are unknown.",
        "B request identity waits for actual validated A and the bound route.",
        "Claude cost is SDK-reported API-equivalent usage, not subscription cash billing.",
        "ChatGPT and Claude reservations retain their APPROXIMATE assurance.", "",
        *["- " + blocker for blocker in value["blockers"]], "",
        *["- " + limitation for limitation in value["limitations"]], ""])
    return "\n".join(lines)
