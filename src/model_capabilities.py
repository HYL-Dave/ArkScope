"""Code-reviewed model capability registry (P2.7).

The single source for model FACTS: context/output limits, thinking mode, effort
options, compaction, context mode, structured-output/tool support, picker
visibility, and compat-view membership. Discovery entitlement (which credential
can SEE a model) lives in the DB cache (src/model_discovery_cache.py) — never
here. Membership rule: an entry requires an official per-model documentation
page AND ArkScope relevance (picker policy, compat view, or an existing pin);
documented-but-irrelevant models do not enter.

This registry describes current models, not the contents of historical
requests. Readers of stored records display the recorded model ID verbatim.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from src.subscription_plan import normalize_subscription_plan

# OpenAI effort support is model-specific. ``default`` remains a route sentinel
# in model_routing; these tuples contain only values accepted by each model.
_OPENAI_EFFORTS_WITH_NONE = ("none", "low", "medium", "high", "xhigh", "max")
_OPUS_EFFORTS = ("max", "xhigh", "high", "medium", "low")

MODEL_REASON_CODES = frozenset(
    {
        "adapter_unavailable",
        "context_window_exceeded",
        "discovery_unavailable",
        "missing_active_credential",
        "model_auth_unverified",
        "model_entitlement_unverified",
        "model_not_in_registry",
        "model_not_visible",
        "model_output_limit_unknown",
        "model_required",
        "model_retired",
        "model_task_unsupported",
        "protocol_incompatible",
        "protocol_resource_exhausted",
        "provider_call_failed",
        "reauth_required",
        "subscription_plan_required",
        "subscription_plan_unverified",
        "subscription_usage_unavailable",
        "subscription_sharing_usage_limit_exceeded",
        "task_auth_mode_unsupported",
        "task_capability_missing",
        "task_test_unsupported",
        "review_admission_required",
        "timeout",
        "version_incompatible",
    }
)


@dataclass(frozen=True)
class ModelCapability:
    id: str
    provider: str                     # "anthropic" | "openai"
    label: str
    picker_visibility: str            # "default" | "advanced" | "pinned_only"
    thinking_mode: str                # none | manual_budget | adaptive_opt_in |
                                      # adaptive_default_on | adaptive_always_on
    effort_options: tuple[str, ...]   # model-supported set; () = unsupported
    # Reviewed API-key request compaction, for both Anthropic and OpenAI.
    # False also includes not-yet-verified support; it is not an execution ban.
    supports_compaction: bool
    context_mode: str                 # "standard" | "ga_1m" | "beta_1m"
    context_limit: int
    max_output: int | None
    supports_structured_output: bool = True
    supports_tool_calling: bool = True
    runtime_ready: bool = True
    # A disabled entry cannot start work even if it still appears in saved history.
    new_execution_allowed: bool = True
    supports_client_compaction: bool = True
    # Additional verified subscription modes. Transport-specific gates still
    # apply; chatgpt_oauth here covers the official transport, not legacy grants.
    subscription_compaction_auth_modes: tuple[str, ...] = ()
    subscription_context_limit: int | None = None
    # Auth modes that ArkScope has not live-verified for this exact model.
    # This is an admission fact, not a provider-wide compatibility claim.
    unverified_auth_modes: tuple[str, ...] = ()
    allowed_tasks: tuple[str, ...] = ()
    allowed_auth_modes: tuple[str, ...] = ()
    required_plans: tuple[str, ...] = ()
    exact_model_id: bool = False
    account_catalog_auth_modes: tuple[str, ...] = ()
    execution_adapter: str = "provider_native"
    task_route_status: str = "retired"  # current | retired; independent of adapter readiness
    in_routing_seed: bool = False
    aliases: tuple[str, ...] = ()      # Official aliases only.
    quality: str = "high"             # frontier | high | balanced | fast
    speed: str = "medium"             # slow | medium | fast
    cost_tier: str = "medium"         # high | medium | low
    recommended_for: tuple[str, ...] = ()
    source_url: str = ""
    verified_at: str = ""
    notes: str = ""


_REGISTRY: tuple[ModelCapability, ...] = (
    # ── Anthropic ────────────────────────────────────────────────
    ModelCapability(
        id="claude-fable-5-2", provider="anthropic", label="Claude Fable 5.2",
        picker_visibility="default", thinking_mode="adaptive_always_on",
        effort_options=_OPUS_EFFORTS,
        supports_compaction=True, context_mode="ga_1m",
        context_limit=1_000_000, max_output=128_000,
        supports_structured_output=True, supports_tool_calling=True,
        runtime_ready=True, new_execution_allowed=True,
        supports_client_compaction=False,
        unverified_auth_modes=(),
        allowed_tasks=(), required_plans=(),
        exact_model_id=True, account_catalog_auth_modes=(),
        execution_adapter="provider_native", task_route_status="current",
        in_routing_seed=True, aliases=(),
        quality="frontier", speed="medium", cost_tier="high", recommended_for=(),
        source_url="https://platform.claude.com/docs/en/models/fable-5-2/overview",
        verified_at="2026-11-14",
        notes="Adaptive thinking always on; default effort high. No forced tool "
              "choice; use auto plus strict tools. History must remain append-only. "
              "API-key (including compaction and continuation) and Claude subscription "
              "live-verified 2026-11-14; reviewer accepted append-only thinking replay evidence. "
              "USD/MTok: input 8, output 40, cache write 5m 10/1h 16, cache read 0.20.",
    ),
    ModelCapability(
        id="claude-sonnet-5-5", provider="anthropic", label="Claude Sonnet 5.5",
        picker_visibility="default", thinking_mode="adaptive_default_on",
        effort_options=_OPUS_EFFORTS,
        supports_compaction=True, context_mode="ga_1m",
        context_limit=1_000_000, max_output=128_000,
        supports_client_compaction=False,
        unverified_auth_modes=("api_key",),
        task_route_status="current", in_routing_seed=True,
        quality="balanced", speed="fast", cost_tier="medium",
        source_url="https://platform.claude.com/docs/en/models/sonnet-5-5/overview",
        verified_at="2026-10-02",
        notes="Adaptive thinking is on by default; default effort high. "
              "Use between_tools (not disabled) to disable up-front thinking at "
              "low/medium/high; xhigh/max require adaptive. No manual thinking "
              "budgets or forced tool choice; fixed tasks use auto plus strict tools. "
              "Keep thinking history append-only. $2/$10 per MTok. "
              "SDK 0.2.163/CLI 2.1.286 subscription admission and real Research/MCP "
              "product smoke proved on 2026-10-02; API-key channel not live-verified.",
    ),
    ModelCapability(
        id="claude-opus-5-5", provider="anthropic", label="Claude Opus 5.5",
        picker_visibility="default", thinking_mode="adaptive_always_on",
        effort_options=_OPUS_EFFORTS,
        supports_compaction=True, context_mode="ga_1m",
        context_limit=1_000_000, max_output=128_000,
        supports_client_compaction=False,
        task_route_status="current", in_routing_seed=True,
        quality="frontier", speed="medium", cost_tier="high",
        source_url="https://platform.claude.com/docs/en/models/opus-5-5/migration-guide",
        verified_at="2026-11-13",
        notes="Adaptive thinking always on; no disabled/manual thinking or forced "
              "tool choice. Use auto plus strict tools. Default effort medium. "
              "History must remain append-only; client-side rewriting is unsupported.",
    ),
    ModelCapability(
        id="claude-haiku-5-5", provider="anthropic", label="Claude Haiku 5.5",
        picker_visibility="default", thinking_mode="adaptive_default_on",
        effort_options=_OPUS_EFFORTS,
        supports_compaction=True, context_mode="ga_1m",
        context_limit=1_000_000, max_output=128_000,
        supports_client_compaction=False, exact_model_id=True,
        account_catalog_auth_modes=("api_key", "api_key_pool"),
        task_route_status="current", in_routing_seed=True,
        quality="fast", speed="fast", cost_tier="low",
        source_url="https://platform.claude.com/docs/en/models/haiku-5-5/overview",
        verified_at="2026-10-09",
        notes="Adaptive thinking defaults on; default effort medium. "
              "Explicit disabled supports low/medium/high, not xhigh/max. "
              "No manual budgets, sampling parameters or prefill. "
              "Forced tool choice supported; keep thinking history append-only. "
              "Fixed ID without aliases. API streamed tool call and SDK "
              "0.2.165/CLI 2.1.294 subscription Research/MCP path verified "
              "2026-10-09. $0.10/$0.50 per MTok through 100K input, "
              "$0.50/$2.50 above 100K.",
    ),
    # ── OpenAI ───────────────────────────────────────────────────
    ModelCapability(
        id="gpt-6.2-astra", provider="openai", label="GPT-6.2 Astra",
        picker_visibility="default", thinking_mode="none",
        effort_options=("low", "medium", "high", "xhigh", "max"),
        supports_compaction=False, context_mode="standard",
        context_limit=1_050_000, max_output=128_000,
        exact_model_id=True, account_catalog_auth_modes=("api_key", "api_key_pool", "chatgpt_oauth"),
        task_route_status="current", in_routing_seed=True,
        quality="frontier", speed="medium", cost_tier="high",
        source_url="https://developers.openai.com/api/docs/models/gpt-6.2-astra",
        verified_at="2026-11-21",
        notes="Responses tools and structured outputs. Provider documentation is not an account entitlement.",
    ),
    ModelCapability(
        id="gpt-6.2-sol", provider="openai", label="GPT-6.2 Sol",
        picker_visibility="default", thinking_mode="none",
        effort_options=("low", "medium", "high", "xhigh", "max"),
        supports_compaction=False, context_mode="standard",
        context_limit=1_050_000, max_output=128_000,
        exact_model_id=True, account_catalog_auth_modes=("api_key", "api_key_pool", "chatgpt_oauth"),
        task_route_status="current", in_routing_seed=True,
        quality="high", speed="medium", cost_tier="medium",
        source_url="https://developers.openai.com/api/docs/models/gpt-6.2-sol",
        verified_at="2026-11-21",
        notes="Responses tools and structured outputs. Provider documentation is not an account entitlement.",
    ),
    ModelCapability(
        id="gpt-6-astra", provider="openai", label="GPT-6 Astra",
        picker_visibility="default", thinking_mode="none",
        effort_options=("low", "medium", "high", "xhigh", "max"),
        supports_compaction=False,
        context_mode="standard", context_limit=1_050_000, max_output=128_000,
        task_route_status="current", in_routing_seed=True,
        quality="frontier", speed="medium", cost_tier="high",
        source_url="https://developers.openai.com/api/docs/models/gpt-6-astra",
        verified_at="2026-09-08",
        notes="Tool calls require Responses API. No none/minimal effort or "
              "sampling parameters. Existing task defaults remain unchanged.",
    ),
    ModelCapability(
        id="gpt-6.1-sol", provider="openai", label="GPT-6.1 Sol",
        picker_visibility="default", thinking_mode="none",
        effort_options=("low", "medium", "high", "xhigh", "max"),
        supports_compaction=False,
        context_mode="standard", context_limit=1_050_000, max_output=128_000,
        exact_model_id=True,
        account_catalog_auth_modes=("api_key", "api_key_pool", "chatgpt_oauth"),
        task_route_status="current", in_routing_seed=True,
        quality="frontier", speed="medium", cost_tier="medium",
        source_url="https://developers.openai.com/api/docs/models/gpt-6.1-sol",
        verified_at="2026-10-02",
        notes="API default effort medium; no none/minimal effort. Tool calls require "
              "Responses API; Chat Completions supports requests without tools only. "
              "Text/image input, text output, streaming and structured outputs. "
              "Exact credential discovery required; API metadata is not OAuth "
              "entitlement or OAuth effort metadata. Built-in advanced OpenAI default.",
    ),
    ModelCapability(
        id="gpt-6.1-terra", provider="openai", label="GPT-6.1 Terra",
        picker_visibility="default", thinking_mode="none",
        effort_options=_OPENAI_EFFORTS_WITH_NONE, supports_compaction=False,
        context_mode="standard", context_limit=1_050_000, max_output=128_000,
        exact_model_id=True,
        account_catalog_auth_modes=("api_key", "api_key_pool", "chatgpt_oauth"),
        task_route_status="current", in_routing_seed=True,
        quality="high", speed="fast", cost_tier="medium",
        source_url="https://developers.openai.com/api/docs/models/gpt-6.1-terra",
        verified_at="2026-11-02",
        notes="API default effort medium; supports none through max, not minimal. "
              "Tool calls require Responses API. Text/image input, text output, "
              "streaming and structured outputs. Exact credential discovery required; "
              "API metadata is not OAuth entitlement or OAuth effort metadata. "
              "Built-in general OpenAI default; saved selections remain unchanged.",
    ),
    ModelCapability(
        id="gpt-6-luna", provider="openai", label="GPT-6 Luna",
        picker_visibility="default", thinking_mode="none",
        effort_options=_OPENAI_EFFORTS_WITH_NONE, supports_compaction=False,
        subscription_compaction_auth_modes=("chatgpt_oauth",),
        subscription_context_limit=272_000,
        context_mode="standard", context_limit=1_050_000, max_output=128_000,
        task_route_status="current", in_routing_seed=True,
        quality="fast", speed="fast", cost_tier="low",
        source_url="https://developers.openai.com/api/docs/models/gpt-6-luna",
        verified_at="2026-11-14",
        notes="Tool calls with reasoning use Responses API. Existing task defaults remain unchanged. "
              "Official ChatGPT OAuth compaction and continuation live-verified 2026-11-14 "
              "with low effort. API-key compaction remains unverified; legacy grants are excluded. "
              "Subscription context_window=272000 from local Codex models_cache.json, "
              "checked 2026-11-14; conservatively excludes max_context_window=872000.",
    ),
)

# Exact alias/id lookup first; longest-prefix fallback second (structural
# precedence — never list-order luck).
_BY_EXACT: dict[str, ModelCapability] = {}
for _cap in _REGISTRY:
    _BY_EXACT[_cap.id] = _cap
    for _alias in _cap.aliases:
        if _alias in _BY_EXACT:
            raise ValueError(f"duplicate model alias/id: {_alias!r}")
        _BY_EXACT[_alias] = _cap

_BY_PREFIX: tuple[ModelCapability, ...] = tuple(
    sorted(_REGISTRY, key=lambda c: len(c.id), reverse=True)
)


def registered_model_for(model: str) -> ModelCapability | None:
    """Only exact, registered IDs can start new work. History may contain snapshots."""
    return _BY_EXACT.get((model or "").strip())


def capability_for(model: str) -> ModelCapability | None:
    """Look up metadata for a recorded model; never use this to admit a request."""
    query = (model or "").strip()
    if not query:
        return None
    exact = _BY_EXACT.get(query) or _BY_EXACT.get(query.lower())
    if exact is not None:
        return exact
    lowered = query.lower()
    for cap in _BY_PREFIX:
        if not cap.exact_model_id and _matches_reviewed_variant(cap.id, lowered):
            return cap
    return None


_VARIANT_CHARS = re.compile(r"-[a-z0-9][a-z0-9-]*$")
_DATED_VARIANT = re.compile(
    r"-[12][0-9]{3}(?:[0-9]{4}|(?:-[a-z0-9][a-z0-9-]*)?)$"
)


def _matches_reviewed_variant(canonical_id: str, query: str) -> bool:
    """Match a canonical model's reviewed variant forms without sibling bleed.

    Alphabetic suffixes retain the registry's legacy custom/snapshot behavior.
    Numeric suffixes are accepted only in the established dated-snapshot shape;
    this prevents a sibling model from inheriting unrelated capabilities.
    """
    if not query.startswith(canonical_id):
        return False
    suffix = query[len(canonical_id):]
    if not suffix:
        return True
    if not suffix.startswith("-"):
        return False
    if len(suffix) == 1:
        return False
    if _VARIANT_CHARS.fullmatch(suffix) is None:
        return False
    if "0" <= suffix[1] <= "9":
        return _DATED_VARIANT.fullmatch(suffix) is not None
    return True


def model_execution_admission_detail(
    model: str,
    *,
    task: str | None = None,
    auth_mode: str | None = None,
    plan_type: str | None = None,
) -> dict[str, str] | None:
    """Return a typed block when a model cannot execute in this context."""
    if not (model or "").strip():
        return {"code": "model_required", "field": "model"}
    capability = registered_model_for(model)
    if capability is None:
        return {"code": "model_not_in_registry", "field": "model"}
    if not capability.new_execution_allowed:
        return {"code": "model_retired", "field": "model"}
    normalized_task = (task or "").strip().lower()
    if capability.allowed_tasks and normalized_task not in capability.allowed_tasks:
        return {"code": "model_task_unsupported", "field": "task"}
    normalized_auth_mode = (auth_mode or "").strip().lower()
    if (
        capability.allowed_auth_modes
        and normalized_auth_mode not in capability.allowed_auth_modes
    ):
        return {"code": "task_auth_mode_unsupported", "field": "credential"}
    if capability.required_plans:
        normalized_plan = normalize_subscription_plan(plan_type)
        if normalized_plan is None:
            return {"code": "subscription_plan_unverified", "field": "credential"}
        if normalized_plan not in capability.required_plans:
            return {"code": "subscription_plan_required", "field": "credential"}
    return None


def model_entitlement_admission_detail(
    model: str,
    *,
    discovery_status: str,
    discovered_model_ids: set[str] | frozenset[str],
    auth_mode: str | None = None,
) -> dict[str, str] | None:
    """Keep exact identity separate from auth-specific account catalog policy."""
    capability = capability_for(model)
    if capability is None:
        return None
    requested_model = (model or "").strip()
    if capability.exact_model_id and requested_model != capability.id:
        return {"code": "model_not_visible", "field": "model"}
    required = capability.account_catalog_auth_modes
    if not required or (auth_mode is not None and auth_mode not in required):
        return None
    if discovery_status != "ok":
        return {"code": "model_entitlement_unverified", "field": "model"}
    if requested_model not in discovered_model_ids:
        return {"code": "model_not_visible", "field": "model"}
    return None


def model_auth_admission_detail(
    model: str, auth_mode: str | None
) -> dict[str, str] | None:
    """Guard direct channel callers as well as routed calls."""
    capability = registered_model_for(model)
    if capability is None:
        return {"code": "model_not_in_registry" if (model or "").strip() else "model_required", "field": "model"}
    if not capability.new_execution_allowed:
        return {"code": "model_retired", "field": "model"}
    if (
        capability is not None
        and auth_mode is not None
        and auth_mode in capability.unverified_auth_modes
    ):
        return {"code": "model_auth_unverified", "field": "model"}
    return None


def client_compaction_admission_detail(
    model: str, enabled: bool
) -> dict[str, object] | None:
    """Block model/client-compaction pairs whose message rewriting is unverified."""
    capability = capability_for(model)
    if enabled and capability is not None and not capability.supports_client_compaction:
        return {
            "code": "model_client_compaction_incompatible",
            "field": "compaction.enabled",
            "message": (
                f"{capability.label} has not been validated with ArkScope client-side "
                "compaction. Disable client-side compaction or choose another model."
            ),
            "actions": ["disable_client_compaction", "choose_another_model"],
        }
    return None


def all_models(provider: str | None = None) -> tuple[ModelCapability, ...]:
    if provider is None:
        return _REGISTRY
    return tuple(c for c in _REGISTRY if c.provider == provider)


def default_picker_models(provider: str) -> tuple[ModelCapability, ...]:
    """Default-visibility, runtime-ready models for the effective picker."""
    return tuple(
        c for c in _REGISTRY
        if c.provider == provider
        and c.picker_visibility == "default"
        and c.runtime_ready
    )
