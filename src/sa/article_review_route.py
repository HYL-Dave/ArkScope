"""Identity-bound review admission. No probes, clients or receipt writes.

Receipts are trusted controller inputs, never model output. Fixture receipts can
exercise payload preparation but cannot authorize a real adapter dispatch.
"""

from __future__ import annotations

from copy import deepcopy
import hashlib
from importlib.metadata import version
import io
import json
from typing import Annotated, Literal

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field, PrivateAttr, StringConstraints, TypeAdapter

from src.agents.config import task_route
from src.auth_drivers.runtime_binding import RuntimeAuthBinding
from src.auth_drivers.sdk_compatibility import assess_sdk, forward_sdk_evidence, SdkCompatibilityError
from src.fixed_task_runtime_config import FixedTaskRuntimeStore, resolve_fixed_task_runtime
from src.model_credentials import _resolve_api_credential, provider_credentials
from src.model_routing import TaskRoute, model_provider, task_route_admission_detail
from src.sa.article_review_evidence import OpaqueKey
from src.sa.article_review_fingerprints import Digest, _generation, reuse_generation

TASK = "sa_article_classification"
CONTRACT_VERSION = AUTH_VERSION = "1"
ADAPTER_VERSIONS = {"openai_api": "9", "anthropic_api": "10", "chatgpt": "11", "claude": "13"}
CHANNELS = {
    ("openai", "api_key"): ("openai_api", "openai"),
    ("anthropic", "api_key"): ("anthropic_api", "anthropic"),
    ("openai", "chatgpt_oauth"): ("chatgpt", "openai"),
    ("anthropic", "claude_code_oauth"): ("claude", "claude-agent-sdk"),
}
Positive = Annotated[int, Field(strict=True, gt=0)]
Budget = Annotated[float, Field(strict=True, gt=0, allow_inf_nan=False)]
Count = Annotated[int, Field(strict=True, ge=0)]
Identifier = Annotated[str, StringConstraints(strict=True, min_length=1, max_length=256,
                                             pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")]


class ReviewUnavailable(ValueError):
    """Only bounded reason codes cross the review boundary."""

    def __init__(self, code, *, failure=None, detail=None):
        from src.sa.article_review_failures import failure_for_code, safe_failure

        super().__init__(code)
        fallback = failure_for_code(code, detail=detail)
        self.failure = safe_failure(failure) or fallback
        if detail is not None:
            self.failure = self.failure.model_copy(update={"detail": fallback.detail})


class ReviewRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)


class ReviewUsage(ReviewRecord):
    input_tokens: Count | None
    output_tokens: Count | None
    image_tokens: Count | None
    # Reported cost; Claude CLI reports USD-equivalent usage, not subscription billing.
    cost_usd: Annotated[float, Field(ge=0)] | None


class ReviewPairing(ReviewRecord):
    schema_version: Literal[1]
    provider: Literal["openai", "anthropic"]
    model: Identifier
    effort: Literal["low", "medium", "high", "xhigh", "max"]
    adapter: Literal["openai_api", "anthropic_api", "chatgpt", "claude"]
    adapter_version: Identifier
    sdk_package: Identifier
    sdk_version: Identifier
    auth_mode: Literal["api_key", "chatgpt_oauth", "claude_code_oauth"]
    credential_id: Identifier
    credential_policy: Literal["api_key", "api_key_pool", "chatgpt_oauth", "claude_code_oauth"]
    auth_version: Identifier
    auth_revision: Digest


class ReviewLimits(ReviewRecord):
    # Context is a tested complete encoded-payload byte ceiling, NOT token cost.
    max_context_bytes: Positive
    max_images: Count
    max_image_bytes: Positive
    max_pixels_per_image: Positive
    max_output_bytes: Positive
    max_output_tokens: Positive
    max_budget_usd: Budget | None = None


class ReviewParameters(ReviewRecord):
    # Per request, including each Claude CLI continuation; not a run token total.
    max_output_tokens: Positive
    effort: Literal["low", "medium", "high", "xhigh", "max"]
    max_budget_usd: Budget | None = None


class SchemaProbe(ReviewRecord):
    stage: Literal["dossier", "comparison"]
    schema_sha256: Digest
    probe_sha256: Digest


class CapabilityReceipt(ReviewRecord):
    schema_version: Literal[1]
    receipt_id: OpaqueKey
    pairing: ReviewPairing
    status: Literal["probe_available", "fixture_passed", "live_passed", "failed", "unknown"]
    pixel_probe_sha256: Digest
    schema_probes: tuple[SchemaProbe, ...]
    limits: ReviewLimits
    observed_usage: ReviewUsage


class PinnedTaskRoute(TaskRoute):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class DispatchAdmission:
    """In-process extension boundary; no configuration or serialized authority.

    The default denies. A caller must explicitly supply a typed implementation
    and own its lifetime; ordinary route resolution never installs one.
    """

    max_provider_turns: int | None = None

    def check(self, route: "ReviewRoute", request: dict) -> None:
        raise ReviewUnavailable("review_live_admission_required")

    def check_controls(self, controls: dict) -> None:
        raise ReviewUnavailable("review_controls_unsupported")


class ReviewRoute(ReviewRecord):
    schema_version: Literal[1] = 1
    task_route: PinnedTaskRoute
    timeout_s: Annotated[float, Field(ge=60, le=3600)]
    provenance: ReviewPairing
    receipt: CapabilityReceipt
    _binding: RuntimeAuthBinding = PrivateAttr()
    _resolution: dict = PrivateAttr(default_factory=dict)
    _dispatch_admission: DispatchAdmission | None = PrivateAttr(default=None)

    @property
    def binding(self) -> RuntimeAuthBinding:
        return self._binding

    @property
    def live_admitted(self) -> bool:
        return self.receipt.status == "live_passed" and _receipt_matches(self.receipt.pairing, self.provenance)

    @property
    def can_confirm_without_probe(self) -> bool:
        return (self.receipt.status == "probe_available" and self.provenance.adapter in {"claude", "chatgpt"}
                and _receipt_matches(self.receipt.pairing, self.provenance))

    @property
    def sdk_compatibility(self) -> dict:
        assessment = assess_sdk(self.provenance.sdk_package, self.provenance.sdk_version)
        if self.receipt.pairing.sdk_version != self.provenance.sdk_version:
            assessment["status"] = "unverified"
        return {**assessment, "evidence_sdk_version": self.receipt.pairing.sdk_version,
                "evidence_status": self.receipt.status}

    def __reduce_ex__(self, protocol):
        raise TypeError("review routes contain memory-only runtime auth")


class ReviewCeiling(ReviewRecord):
    schema_version: Literal[1]
    approved: bool
    pair_sha256: Digest
    request_sha256: Digest
    allow_unknown_cost: bool
    max_context_bytes: Positive
    max_images: Count
    max_image_bytes: Count
    max_output_bytes: Positive
    max_output_tokens: Positive
    max_budget_usd: Budget | None = None


def _json(value) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _digest(value) -> str:
    return hashlib.sha256(_json(value)).hexdigest()


def _stage(stage):
    from src.sa import article_review_dossiers as dossier, article_review_decisions as comparison

    if stage == "dossier":
        return dossier.SYSTEM_PROMPT, dossier.DossierResult.model_json_schema(), dossier.MAX_DOSSIER_BYTES
    if stage == "comparison":
        return comparison.SYSTEM_PROMPT, comparison.ComparisonResult.model_json_schema(), comparison.MAX_RESULT_BYTES
    raise ReviewUnavailable("review_stage_unsupported")


def _oauth_revision(cid, mode, record):
    # Official refresh rotates id_token after revalidating the same subject.
    # Registration identity, scopes and all other metadata still bind the receipt.
    metadata = {key: value for key, value in record.metadata.items() if key != "id_token"}
    return _digest([cid, mode, metadata, record.plan_type])


def _capture_row(provider, row, token_store):
    cid, policy = f"local:{row.id}", row.auth_type
    if row.provider != provider:
        raise ReviewUnavailable("review_auth_unavailable")
    if policy == "api_key" and row.secret:
        return RuntimeAuthBinding(provider, "db_api_key", policy, cid, row.secret), policy, hashlib.sha256(row.secret.encode()).hexdigest()
    if (provider, policy) not in CHANNELS or policy == "api_key":
        raise ReviewUnavailable("review_auth_unavailable")
    record = token_store.load(provider=provider, auth_mode=policy, credential_id=cid)
    if record is None or not record.access_token:
        raise ReviewUnavailable("review_auth_unavailable")
    revision = _oauth_revision(cid, policy, record)
    return RuntimeAuthBinding(provider, "review_oauth", policy, cid, token_store=token_store), policy, revision


def bind_review_credential(*, provider, credential_id, credential_store, token_store):
    """Bind one explicit local account in memory, without admitting a dispatch."""
    try:
        row = credential_store.get(credential_id)
        if row is None or credential_id != f"local:{row.id}":
            raise ReviewUnavailable("review_auth_unavailable")
        return _capture_row(provider, row, token_store)
    except Exception:
        raise ReviewUnavailable("review_auth_unavailable") from None


def _capture(provider, credential_store, token_store, *, allow_env=True):
    # The active DB row is authoritative even when unusable. Never pick a spare.
    active = [row for row in credential_store.list(provider) if row.active]
    if len(active) > 1:
        raise ReviewUnavailable("review_auth_unavailable")
    if active:
        return _capture_row(provider, active[0], token_store)
    if not allow_env:
        raise ReviewUnavailable("review_auth_unavailable")
    inventory = provider_credentials(credential_store, token_store=token_store)[provider]
    selected = next((item for item in inventory if item.active and item.available), None)
    if selected is None or selected.auth_type not in ("api_key", "api_key_pool"):
        raise ReviewUnavailable("review_auth_unavailable")
    resolved = _resolve_api_credential(provider, selected.id, credential_store)
    if resolved is None or not resolved.secret or resolved.id != selected.id:
        raise ReviewUnavailable("review_auth_unavailable")
    binding = RuntimeAuthBinding(provider, "review_env_selection", "api_key", selected.id, resolved.secret)
    return binding, selected.auth_type, hashlib.sha256(resolved.secret.encode()).hexdigest()


def resolve_review_route(*, route_store, credential_store, token_store,
                         admission_records, allow_env=True) -> ReviewRoute:
    try:
        if route_store is None or credential_store is None or token_store is None:
            raise ReviewUnavailable("review_explicit_stores_required")
        selected = task_route(TASK, route_store=route_store)
        if (not selected.model or selected.warning or
                model_provider(selected.model) not in (None, selected.provider) or
                task_route_admission_detail(selected.provider, selected.model, selected.effort, task=TASK)):
            raise ReviewUnavailable("review_route_unavailable")
        binding, policy, revision = _capture(selected.provider, credential_store, token_store, allow_env=allow_env)
        adapter, package = CHANNELS[(binding.provider, binding.auth_mode)]
        pair = ReviewPairing(schema_version=1, provider=selected.provider, model=selected.model,
            effort=selected.effort, adapter=adapter, adapter_version=ADAPTER_VERSIONS[adapter],
            sdk_package=package, sdk_version=version(package), auth_mode=binding.auth_mode,
            credential_id=binding.credential_id, credential_policy=policy,
            auth_version=AUTH_VERSION, auth_revision=revision)
        require_review_sdk(pair, emit_warning=True)
        matches = []
        records = admission_records(pair) if callable(admission_records) else admission_records
        for raw in records:
            receipt = CapabilityReceipt.model_validate_json(_json(raw))
            if _receipt_matches(receipt.pairing, pair):
                matches.append(receipt)
        exact = [receipt for receipt in matches if receipt.pairing == pair]
        if exact:
            matches = exact
        elif matches:
            from packaging.version import Version
            latest = max(Version(receipt.pairing.sdk_version) for receipt in matches)
            matches = [receipt for receipt in matches if Version(receipt.pairing.sdk_version) == latest]
        if len(matches) != 1 or matches[0].status not in ("probe_available", "fixture_passed", "live_passed"):
            raise ReviewUnavailable("review_admission_required")
        receipt = matches[0]
        probes = {p.stage: p.schema_sha256 for p in receipt.schema_probes}
        if len(receipt.schema_probes) != 2 or probes != {
            stage: _digest(_stage(stage)[1]) for stage in ("dossier", "comparison")
        }:
            raise ReviewUnavailable("review_schema_unverified")
        runtime = resolve_fixed_task_runtime(TASK, store=FixedTaskRuntimeStore(credential_store.db_path))
        route = ReviewRoute(task_route=PinnedTaskRoute(**selected.model_dump()), timeout_s=runtime.model_timeout_s,
                            provenance=pair, receipt=receipt)
        route._binding = binding
        route._resolution = dict(route_store=route_store, credential_store=credential_store,
            token_store=token_store, allow_env=allow_env,
            admission_records=admission_records if callable(admission_records) else deepcopy(admission_records))
        return route
    except ReviewUnavailable:
        raise
    except Exception:
        raise ReviewUnavailable("review_route_unavailable") from None


def refresh_review_route(route: ReviewRoute) -> ReviewRoute:
    """Re-resolve explicit local stores; never probe, refresh tokens or use a spare."""
    if not route._resolution:
        raise ReviewUnavailable("review_explicit_stores_required")
    current = resolve_review_route(**route._resolution)
    if current.model_dump() != route.model_dump():
        raise ReviewUnavailable("review_pairing_changed")
    return current


def _check_route(route):
    pair = route.provenance
    binding = route.binding
    require_review_sdk(pair)
    if (not _receipt_matches(route.receipt.pairing, pair) or route.receipt.status not in ("probe_available", "fixture_passed", "live_passed")
            or route.task_route.task != TASK
            or (route.task_route.provider, route.task_route.model, route.task_route.effort) !=
               (pair.provider, pair.model, pair.effort)
            or (binding.provider, binding.auth_mode, binding.credential_id) !=
               (pair.provider, pair.auth_mode, pair.credential_id)
            or CHANNELS[(pair.provider, pair.auth_mode)] != (pair.adapter, pair.sdk_package)
            or ADAPTER_VERSIONS[pair.adapter] != pair.adapter_version
            or pair.auth_version != AUTH_VERSION or version(pair.sdk_package) != pair.sdk_version):
        raise ReviewUnavailable("review_pairing_changed")
    if binding.auth_mode == "api_key":
        revision = hashlib.sha256(binding._api_key.encode()).hexdigest()
    else:
        record = binding.token_store.load(provider=binding.provider, auth_mode=binding.auth_mode,
                                           credential_id=binding.credential_id)
        if record is None or not record.access_token:
            raise ReviewUnavailable("review_auth_unavailable")
        revision = _oauth_revision(binding.credential_id, binding.auth_mode, record)
    if revision != pair.auth_revision:
        raise ReviewUnavailable("review_pairing_changed")


def require_review_sdk(pair, *, emit_warning=False):
    try:
        return assess_sdk(pair.sdk_package, pair.sdk_version, emit_warning=emit_warning)
    except SdkCompatibilityError:
        raise ReviewUnavailable("review_sdk_incompatible") from None


def _receipt_matches(previous, current):
    return (previous.model_dump(exclude={"sdk_version"}) == current.model_dump(exclude={"sdk_version"})
            and forward_sdk_evidence(current.sdk_package, previous.sdk_version, current.sdk_version))


def _credential_reference(pair: ReviewPairing) -> str:
    return _digest(["sa-review-credential-v1", {
        name: getattr(pair, name) for name in (
            "provider", "auth_mode", "credential_policy", "credential_id", "auth_version", "auth_revision")
    }])


def review_generation(route: ReviewRoute, *, stage: str, max_output_tokens: int,
                      max_budget_usd: float | None = None) -> dict:
    """Route-owned Task2/7 generation. Stage B's owner attaches this before approval.

    Output tokens bound each request. Only Claude subscription can carry an
    explicit run USD-equivalent stopping threshold. None grants no run budget;
    it preserves the legacy single-request parameter shape on other channels.
    """
    from src.sa import article_review_dossiers as dossier, article_review_decisions as comparison
    from src.sa.article_review_wire_schema import schema_identity

    try:
        _check_route(route)
        if stage not in ("dossier", "comparison"):
            raise ReviewUnavailable("review_stage_unsupported")
        module = dossier if stage == "dossier" else comparison
        pair = route.provenance
        parameters = ReviewParameters(max_output_tokens=max_output_tokens, effort=pair.effort,
                                      max_budget_usd=max_budget_usd)
        if parameters.max_output_tokens > route.receipt.limits.max_output_tokens:
            raise ReviewUnavailable("review_output_tokens_limit")
        if parameters.max_budget_usd is not None:
            if pair.adapter != "claude":
                raise ReviewUnavailable("review_controls_unsupported")
            bound = route.receipt.limits.max_budget_usd
            if bound is None or parameters.max_budget_usd > bound:
                raise ReviewUnavailable("review_budget_limit")
        return _generation(dict(provider=pair.provider, model=pair.model,
            auth_mode="api_key" if pair.auth_mode == "api_key" else "oauth",
            credential_reference=_credential_reference(pair),
            adapter_version=f"sa-review-generation-v2:{pair.adapter}:{pair.adapter_version}:"
                            f"{pair.auth_version}:wire:{schema_identity(pair.adapter, stage=stage)}",
            sdk_package=pair.sdk_package, sdk_version=pair.sdk_version,
            prompt_version=module.PROMPT_VERSION, schema_version=module.SCHEMA_VERSION,
            validator_version=module.VALIDATOR_VERSION, parameters=parameters.model_dump(exclude_none=True)))
    except ReviewUnavailable:
        raise
    except Exception:
        raise ReviewUnavailable("review_generation_invalid") from None


def _admit_generation(route, request):
    generation = _generation(request["generation"])
    parameters = ReviewParameters.model_validate(generation["parameters"])
    expected = review_generation(route, stage=request["stage"], max_output_tokens=parameters.max_output_tokens,
                                 max_budget_usd=parameters.max_budget_usd)
    if generation != expected:
        raise ReviewUnavailable("review_generation_mismatch")
    return generation


def review_payload_preflight(route: ReviewRoute, *, request: dict) -> dict:
    """Measure complete retained input; no token/cost or provider support inference."""
    try:
        _check_route(route)
        return _measure_review_payload(route, request=request, generation=_admit_generation(route, request))
    except ReviewUnavailable:
        raise
    except Exception:
        raise ReviewUnavailable("review_request_invalid") from None


def retained_payload_preflight(route: ReviewRoute, *, request: dict, provenance: ReviewPairing) -> dict:
    """Verify a historical request, never authorize it for a new dispatch."""
    _check_route(route)
    generation = _generation(request["generation"])
    parameters = ReviewParameters.model_validate(generation["parameters"])
    current = review_generation(route, stage=request["stage"], max_output_tokens=parameters.max_output_tokens,
                                max_budget_usd=parameters.max_budget_usd)
    if (not _receipt_matches(provenance, route.provenance)
            or generation.get("sdk_version") != provenance.sdk_version
            or reuse_generation(generation) != reuse_generation(current)):
        raise ReviewUnavailable("review_completion_history_invalid")
    return _measure_review_payload(route, request=request, generation=generation)


def _measure_review_payload(route, *, request, generation):
    from src.sa.article_review_wire_schema import provider_schema
    from src.sa.article_review_delivery import project_content, wire_output_limit

    try:
        system, schema, output_bytes = _stage(request["stage"])
        if (type(request["schema_version"]) is not int or request["schema_version"] != 1
                or request["system"] != system or request["tools"] != []
                or _json(request["response_schema"]) != _json(schema)
                or type(request["bounds"]["max_serialized_bytes"]) is not int
                or request["bounds"]["max_serialized_bytes"] != output_bytes):
            raise ReviewUnavailable("review_request_invalid")
        probe = next(p for p in route.receipt.schema_probes if p.stage == request["stage"])
        if probe.schema_sha256 != _digest(schema):
            raise ReviewUnavailable("review_schema_unverified")
        limits = route.receipt.limits
        content = request["content"]
        if not isinstance(content, (list, tuple)) or not content:
            raise ReviewUnavailable("review_request_invalid")
        projected, images, image_bytes, encoded_bytes = [], 0, 0, 0
        for block in content:
            if block["type"] == "text":
                if set(block) != {"type", "text"} or type(block["text"]) is not str:
                    raise ReviewUnavailable("review_request_invalid")
                projected.append(block)
            elif block["type"] == "image":
                if (set(block) - {"type", "ref_id", "article_id", "media_type", "data"}
                        or block["media_type"] != "image/png" or type(block["data"]) is not bytes
                        or not block["data"]):
                    raise ReviewUnavailable("review_request_invalid")
                TypeAdapter(OpaqueKey).validate_python(block["ref_id"])
                if "article_id" in block:
                    TypeAdapter(OpaqueKey).validate_python(block["article_id"])
                data = block["data"]
                images += 1
                image_bytes += len(data)
                if images > limits.max_images or image_bytes > limits.max_image_bytes:
                    raise ReviewUnavailable("review_payload_limit")
                with Image.open(io.BytesIO(data)) as raster:
                    if raster.format != "PNG" or raster.mode != "RGBA" or raster.width * raster.height > limits.max_pixels_per_image:
                        raise ReviewUnavailable("review_payload_limit")
                    raster.verify()
                projected.append({**{k: v for k, v in block.items() if k != "data"},
                                  "data_sha256": hashlib.sha256(data).hexdigest()})
                encoded_bytes += 4 * ((len(data) + 2) // 3)
            else:
                raise ReviewUnavailable("review_request_invalid")
        from src.sa.article_review_completion import check_request

        completion = check_request(request)
        source_content = projected[:-1] if completion is not None and completion.round else projected
        delivered, delivery_schema = project_content(request["stage"], source_content)
        if completion is not None and completion.round:
            delivered.append(projected[-1])
        measured = dict(system=system, content=delivered,
                        response_schema=provider_schema(delivery_schema, adapter=route.provenance.adapter, stage=request["stage"]),
                        original_schema_sha256=_digest(schema),
                        canonical_content_sha256=_digest(projected),
                        stage=request["stage"], bounds=request["bounds"], generation=generation)
        if completion is not None:
            measured["completion"] = completion.model_dump()
        output_bytes = wire_output_limit(request["stage"], output_bytes)
        measured["wire_output_bytes"] = output_bytes
        context_bytes = len(_json(measured)) + encoded_bytes
        if context_bytes > limits.max_context_bytes or output_bytes > limits.max_output_bytes:
            raise ReviewUnavailable("review_payload_limit")
        return dict(pair_sha256=_digest(route.provenance.model_dump()), request_sha256=_digest(measured),
                    context_bytes=context_bytes, images=images, image_bytes=image_bytes, output_bytes=output_bytes,
                    max_output_tokens=generation["parameters"]["max_output_tokens"],
                    image_cost="unknown", call_cost="unknown", schema_name=delivery_schema["title"])
    except ReviewUnavailable:
        raise
    except Exception:
        raise ReviewUnavailable("review_request_invalid") from None


def admit_review_payload(route: ReviewRoute, *, request: dict, ceiling: dict) -> dict:
    """Return an isolated internal envelope. Approval is never provider content."""
    try:
        approved = ReviewCeiling.model_validate(ceiling)
        measured = review_payload_preflight(route, request=request)
        budget = request["generation"]["parameters"].get("max_budget_usd")
        if (not approved.approved or not approved.allow_unknown_cost
                or (budget is not None and (approved.max_budget_usd is None or budget > approved.max_budget_usd))
                or approved.pair_sha256 != measured["pair_sha256"]
                or approved.request_sha256 != measured["request_sha256"]
                or any(measured[name] > getattr(approved, limit) for name, limit in (
                    ("context_bytes", "max_context_bytes"), ("images", "max_images"),
                    ("image_bytes", "max_image_bytes"), ("output_bytes", "max_output_bytes"),
                    ("max_output_tokens", "max_output_tokens")))):
            raise ReviewUnavailable("review_ceiling_unapproved")
        admitted = deepcopy(request)
        admitted["response_schema_name"] = measured["schema_name"]
        admitted["_review_ceiling"] = approved.model_dump()
        return admitted
    except ReviewUnavailable:
        raise
    except Exception:
        raise ReviewUnavailable("review_ceiling_unapproved") from None


def _require_dispatch(route, request, test_only):
    admission = route._dispatch_admission
    if admission is not None:
        if not isinstance(admission, DispatchAdmission):
            raise ReviewUnavailable("review_live_admission_required")
        admission.check(route, request)
    elif not test_only and not (route.receipt.status == "live_passed"
                               and _receipt_matches(route.receipt.pairing, route.provenance)):
        raise ReviewUnavailable("review_live_admission_required")


def review_wire_payload(route: ReviewRoute, *, request: dict, test_only: bool = False) -> dict:
    """Adapter gate; test_only is permitted ONLY with an injected fake client.

    Adapters send only system/content/response_schema using their exact SDK.
    Canonical context is an isolated host-only decoding snapshot, never kwargs.
    Sent generation settings come from review_transport_controls, not content.
    """
    _require_dispatch(route, request, test_only)
    admitted = admit_review_payload(route, request=request, ceiling=request.get("_review_ceiling", {}))
    from src.sa.article_review_delivery import project_content

    completion = admitted.get("completion")
    source_content = admitted["content"][:-1] if completion and completion["round"] else admitted["content"]
    content, schema = project_content(admitted["stage"], source_content)
    if completion and completion["round"]:
        content.append(deepcopy(admitted["content"][-1]))
    return dict(system=admitted["system"], content=content, response_schema=schema,
                canonical_content=source_content, canonical_schema=admitted["response_schema"],
                stage=admitted["stage"],
                **({"completion": admitted["completion"]} if "completion" in admitted else {}))


def review_transport_controls(route: ReviewRoute, *, request: dict,
                              supported_parameters: frozenset[str], test_only: bool = False) -> dict:
    """Exact adapter controls, separate from model content; never silently omit.

    Adapters declare enforceable SDK mappings, never request-supplied claims.
    No provider defaults or byte limits substitute for server token controls.
    """
    _require_dispatch(route, request, test_only)
    admitted = admit_review_payload(route, request=request, ceiling=request.get("_review_ceiling", {}))
    controls = {"model": admitted["generation"]["model"], **admitted["generation"]["parameters"]}
    if not set(admitted["generation"]["parameters"]).issubset(supported_parameters):
        admission = route._dispatch_admission
        if not isinstance(admission, DispatchAdmission):
            raise ReviewUnavailable("review_controls_unsupported")
        admission.check_controls(controls)
    return controls
