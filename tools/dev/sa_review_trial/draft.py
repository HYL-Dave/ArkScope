"""Non-executable private planning only. No credential store or grant issuer."""

from datetime import date, datetime
import hashlib
from importlib import metadata
from types import SimpleNamespace

from src.auth_drivers import claude_agent_sdk_runtime
from src.model_capabilities import capability_for
from src.sa import article_review_decisions, article_review_dossiers
from src.sa.article_review_assets import ReviewAssets, resolve_review_root
from src.sa.article_review_budget import ClaudePriceBasis, token_reservation
from src.sa.article_review_completion import CompletionPolicy
from src.sa.article_review_route import ADAPTER_VERSIONS, AUTH_VERSION, CHANNELS
from src.sa.article_review_wire_schema import schema_identity

from .contracts import MATRIX, MATRIX_ROWS, PROBE_MATRIX, callable_digest, code_identity, value_digest
from .controller import environment_preflight
from . import probe, synthetic

PRICE_SOURCE = "https://platform.claude.com/docs/en/about-claude/pricing"
PRICE_AS_OF = date(2026, 10, 24)
OUTPUT_CAP = 128000


def runtime_metadata():
    def observed(call):
        try:
            return call()
        except Exception:
            return None
    return dict(packages={name: observed(lambda: metadata.version(name)) for name in
                          ("openai", "anthropic", "claude-agent-sdk", "Pillow")},
        claude_sdk_module_version=observed(claude_agent_sdk_runtime._sdk_module_version),
        claude_cli_metadata_version=observed(claude_agent_sdk_runtime._cli_metadata_version),
        cli_executable_verified=False, codex_cli="not_used_official_chatgpt_responses",
        method="installed package metadata through existing runtime helpers; no CLI execution or auth store")


def planning_budget(model, adapter):
    cap = capability_for(model)
    sdk_budget = None
    price = None
    if adapter == "claude":
        price = ClaudePriceBasis(provider="anthropic", model=model, source=PRICE_SOURCE, as_of=PRICE_AS_OF,
            method="Published standard synchronous rates; minimum includes cache hits, writes and both context tiers. Conservative API-equivalent planning basis accepted in the Opus 5B review; not measured subscription cash billing.",
            input_usd_per_million_tokens_min=.01 if "haiku" in model else .10,
            output_usd_per_million_tokens_min=.50 if "haiku" in model else 10.0)
    # token_reservation only inspects capability/rate fields. This is not a
    # ReviewRoute, has no credential binding, and cannot dispatch or issue.
    estimate_route = SimpleNamespace(provenance=SimpleNamespace(model=model, provider=cap.provider, adapter=adapter),
        receipt=SimpleNamespace(limits=SimpleNamespace(max_budget_usd=sdk_budget)))
    reservation = token_reservation(estimate_route, max_output_tokens=OUTPUT_CAP, claude_price_basis=price)
    estimated_input, estimated_output = 2 * (65536 + 4096), 2 * OUTPUT_CAP
    return dict(estimated_input_tokens=estimated_input, estimated_output_tokens=estimated_output,
        reservation=reservation.model_dump(),
        input_tokens=2 * estimated_input + reservation.input_tokens,
        output_tokens=2 * estimated_output + reservation.output_tokens,
        formula="limit[dimension] = estimated_usage[dimension] * 2 + reservation[dimension]",
        input_calculation=f"{estimated_input} * 2 + {reservation.input_tokens}",
        output_calculation=f"{estimated_output} * 2 + {reservation.output_tokens}",
        estimate_source=f"5B proposal: 2 initial stages * (65536 text/schema UTF-8 bytes at a planning ratio of 1 token/byte + 4096 image tokens). Output: 2 * {OUTPUT_CAP} requested tokens. Not measured, not a tokenizer guarantee; SDK continuations can exceed the approximate reservation and remain subject to the approved batch totals.",
        reservation_source="src/sa/article_review_budget.py:token_reservation; src/model_capabilities.py exact model context limit" +
            ("; ChatGPT SIWC does not accept max_output_tokens; streaming byte-limit abort plus post-response token check "
             "are local safeguards with no server output token cap. Requested output tokens remain an approved local control; "
             "this APPROXIMATE reservation is not a bound on generated or billed tokens." if adapter == "chatgpt" else
             "; Claude has no whole SDK-run ceiling: no per-call monetary cap. This APPROXIMATE reservation "
             "is a planning estimate, not a per-stage usage limit; actual usage is charged against approved batch totals."
             if adapter == "claude" else ""),
        context_limit=cap.context_limit, registry_verified_at=cap.verified_at,
        price_basis=price.model_dump(mode="json") if price else None,
        price_basis_status="accepted_conservative_planning_basis" if price else "not_required_for_tokens",
        usd_estimate=None, usd_estimate_status="unknown"), sdk_budget


def account_overrides(accounts, row_accounts, *, row_ids):
    adapters = {a for _, _, a in MATRIX}
    overrides = {} if row_accounts is None else row_accounts
    def valid(value):
        return (type(value) is dict and set(value) == {"id", "alias"}
            and type(value["id"]) is int and value["id"] > 0 and type(value["alias"]) is str)
    if (type(accounts) is not dict or set(accounts) != adapters
            or any(not valid(value) for value in accounts.values())
            or type(overrides) is not dict or not set(overrides) <= set(row_ids)
            or any(not valid(value) for value in overrides.values())):
        raise ValueError("trial_draft_accounts_invalid")
    return overrides


def completion_budget(budget, *, completion, calls):
    """Reserve each possible new dispatch; SDK reservations remain approximate."""
    if completion is None:
        return calls
    policy = CompletionPolicy.model_validate(completion)
    maximum = calls * (1 + policy.max_repairs)
    for dimension in ("input_tokens", "output_tokens"):
        reserve = budget["reservation"][dimension]
        budget[dimension] = maximum * reserve
        budget[dimension.split("_")[0] + "_calculation"] = f"{maximum} * {reserve}"
    budget.update(formula="limit[dimension] = maximum_new_dispatches * reservation[dimension]",
        maximum_new_dispatches=maximum,
        completion_assurance="Per-adapter reservations; SDK internal turns are not new adapter dispatches. "
            "Approximate subscription reservations are not generation or billing guarantees.")
    return maximum


def make_draft(*, accounts, assets_root, created_at, expires_at, phase="synthetic", event_coverage=False,
               completion=None, row_accounts=None):
    if phase not in ("synthetic", "probe"):
        raise ValueError("trial_draft_phase_invalid")
    if type(event_coverage) is not bool or event_coverage and phase != "synthetic":
        raise ValueError("trial_draft_event_phase_invalid")
    selected = [(row_id, pair) for row_id, pair in MATRIX_ROWS
                if phase != "probe" or pair in PROBE_MATRIX]
    overrides = account_overrides(accounts, row_accounts, row_ids=[row_id for row_id, _ in selected])
    policy = CompletionPolicy.model_validate(completion) if completion is not None else None
    start, end = datetime.fromisoformat(created_at), datetime.fromisoformat(expires_at)
    if start.tzinfo is None or end.tzinfo is None or end <= start:
        raise ValueError("trial_draft_expiry_invalid")
    assets = ReviewAssets(resolve_review_root(profile_id="synthetic", override=assets_root), "synthetic")
    entry = probe if phase == "probe" else synthetic
    templates = entry.prepare_templates(assets=assets, **({"event_coverage": True} if event_coverage else {}))
    versions = runtime_metadata()
    rows = []
    maximum = 2
    for row_id, (model, effort, adapter) in selected:
        (provider, auth_mode), (_, package) = next((k, v) for k, v in CHANNELS.items() if v[0] == adapter)
        pairing = dict(provider=provider, model=model, effort=effort, adapter=adapter,
            adapter_version=ADAPTER_VERSIONS[adapter], sdk_package=package,
            sdk_version=versions["packages"][package], auth_mode=auth_mode, auth_version=AUTH_VERSION,
            auth_revision=None, registration_revision=None)
        budget, sdk_budget = planning_budget(model, adapter)
        maximum = completion_budget(budget, completion=policy, calls=2)
        rows.append(dict(id=row_id, pairing=pairing, account=dict(overrides.get(row_id, accounts[adapter])),
            completion=policy.model_dump(mode="json") if policy is not None else None,
            planned_calls=2, maximum_calls=maximum,
            auth_metadata=dict(status="unconfirmed", official_registration_status="unconfirmed" if adapter == "chatgpt" else "not_applicable",
                reason="No existing metadata-only inventory API: CredentialStore initializes/migrates and get/list select secrets; route binding loads secrets. Not invoked in this offline round."),
            wire_schema_evidence=dict(identity=schema_identity(adapter), live_support="unverified_no_live_probe",
                cli_internal_mapping="unverified" if adapter == "claude" else "not_applicable"),
            budget=budget, max_output_tokens={"A": OUTPUT_CAP, "B": OUTPUT_CAP}, max_budget_usd=sdk_budget,
            input_template_sha256={sid: value_digest(value) for sid, value in templates.items()},
            input_sha256={"A": None, "B": None}, generation_sha256={"A": None, "B": None},
            request_sha256={"A": None, "B": None},
            input_modes={"A": "synthetic_pixels", "B": "fixed_synthetic_dossier" if phase == "probe" else "live_a_dossier"},
            dependencies={"A": [], "B": [] if phase == "probe" else ["A"]},
            fixed_dossier_pins=templates["B"]["fixed_dossier_pins"] if phase == "probe" else None,
            builder_sha256=callable_digest(entry.build_request),
            validator_sha256=callable_digest(entry.validate_result),
            probe=synthetic.fixture_pins().model_dump(mode="json")))
    prompts = {name: dict(sha256=hashlib.sha256(mod.SYSTEM_PROMPT.encode()).hexdigest(),
        prompt_version=mod.PROMPT_VERSION, schema_version=mod.SCHEMA_VERSION, validator_version=mod.VALIDATOR_VERSION)
        for name, mod in (("A", article_review_dossiers), ("B", article_review_decisions))}
    return dict(format="sa-trial-unsigned-draft-v1", status="unsigned_draft", issuable=False,
        phase=phase, live_capability_eligible=phase == "synthetic",
        authorization_id=None, approval_reference=None, ledger_instance_id=None, created_at=created_at,
        proposed_expires_at=expires_at, frozen_code=code_identity().model_dump(),
        runtime_metadata=versions, environment_preflight=environment_preflight(), prompts=prompts,
        rows=rows, input_templates=templates,
        planned_calls_per_row=2, planned_calls_total=2 * len(rows),
        maximum_calls_per_row=maximum, maximum_calls_total=maximum * len(rows),
        blockers=["Opus review and separate user go required", "Resolve auth/registration revisions without settings writes before final freeze",
                  "Claude CLI-internal schema mapping remains unverified; SDK forwarding alone is not live-support evidence",
                  "Bind ledger instance, approval reference and final input/generation digests",
                  ("Stage B uses a fixed fixture, not live Stage A; final input/generation/request hashes await auth revision"
                   if phase == "probe" else "Stage B request hash can only be measured from the same row's actual validated Stage A result")],
        expiry_policy="Proposed fixed expiry only. If review finishes after expiry, produce a new unsigned draft for approval, never extend an issued grant.")


def summary(value):
    minimal = value.get("phase") == "probe"
    lines = ["# " + ("Minimal Probe" if minimal else "Synthetic") + " Authorization Draft", "", "Status: unsigned; not issuable. No authorization has been issued.",
             "Code: `" + value["frozen_code"]["revision"] + "`", "Proposed expiry: " + value["proposed_expires_at"], "",
             "| Model | Channel | Adapter version | Input tokens | Output tokens | Per-stage SDK USD | Auth metadata |",
             "| --- | --- | --- | ---: | ---: | ---: | --- |"]
    for row in value["rows"]:
        pair, budget = row["pairing"], row["budget"]
        lines.append(f'| {pair["model"]} {pair["effort"]} | {pair["adapter"]} | {pair["adapter_version"]} | {budget["input_tokens"]:,} | {budget["output_tokens"]:,} | {row["max_budget_usd"] if row["max_budget_usd"] is not None else "not applicable"} | unconfirmed |')
    completed = any(row.get("completion") is not None for row in value["rows"])
    formula = ("Each dimension reserves every maximum new dispatch separately." if completed else
               "Both dimensions use estimate * 2 + reservation.")
    if "maximum_calls_total" in value:
        lines += ["", f'First-pass dispatches: {value["planned_calls_total"]}; maximum including completion: {value["maximum_calls_total"]}.']
    lines += ["", f"Each stage retains an approved {OUTPUT_CAP:,}-output-token control. {formula}",
              f"Estimates per row: input 139,264; output {2 * OUTPUT_CAP:,}. These are planning assumptions, not measured usage.",
              "ChatGPT SIWC reservations are APPROXIMATE: SIWC does not accept max_output_tokens; streaming byte-limit abort plus post-response token check "
              "are local safeguards with no server output token cap, not a generation or usage guarantee.",
              "Claude reservations are APPROXIMATE planning estimates with no whole SDK-run ceiling or per-call monetary cap. Actual usage remains subject to approved batch totals. USD total estimates are unknown.",
              "Conservative planning price basis accepted in Opus 5B review, not subscription billing: " + PRICE_SOURCE + " (2026-10-24).", "",
              "Input template hashes are frozen; final route-bound input/generation/request hashes are unconfirmed, not fabricated.",
              ("Stage B uses the fixed validated synthetic dossier, independent of live Stage A. No live A-to-B capability receipt or promotion."
               if minimal else "The Stage B request hash waits for actual Stage A output.") + " Account references remain in the private JSON only.", "",
              *["- " + b for b in value["blockers"]], ""]
    if value.get("input_templates", {}).get("B", {}).get("event_coverage"):
        lines += ["Synthetic coverage: one event candidate plus an independent target, both with gap accounting.",
                  "Limitation: single candidate only; multi-candidate competitive selection is not accepted online.", ""]
    return "\n".join(lines)
