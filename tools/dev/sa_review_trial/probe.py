"""Four channels, two independent one-shot stages; never live A-to-B evidence."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path

from src.sa.article_review_assets import ReviewAssets
from src.sa import article_review_dossiers
from src.sa.article_review_dossiers import build_dossier_request, validate_dossier
from src.sa.article_review_evidence import ImageRef, ReferenceCoverage
from src.sa.article_review_images import PreparedImage
from src.sa.article_review_route import review_generation

from .contracts import FixedDossierPins, StagePlan, callable_digest, value_digest
from . import stages, synthetic


def _fixture_generation():
    return dict(provider="fixture", model="fixed-synthetic-dossier", auth_mode="none",
        credential_reference=None, adapter_version="1", prompt_version=article_review_dossiers.PROMPT_VERSION,
        schema_version=article_review_dossiers.SCHEMA_VERSION,
        validator_version=article_review_dossiers.VALIDATOR_VERSION, parameters=dict(max_output_tokens=8192))


def build_fixed_dossier(inputs):
    """Build a labelled local fixture and validate it through the original rules."""
    generation = _fixture_generation()
    if inputs["generation"] != generation or inputs["stage"] != "dossier":
        raise ValueError("trial_probe_changed")
    synthetic._check_probe(inputs)
    article, images = stages._reading(inputs)
    assets = ReviewAssets(Path(inputs["assets_root"]), inputs["profile_id"])
    request = build_dossier_request(article, images, assets=assets, generation=generation)
    raw = dict(schema_version=int(article_review_dossiers.SCHEMA_VERSION), article_id=article.article_id,
        source_version_sha256=request["source_version_sha256"], kinds=["company_analysis"],
        named_subjects=[dict(id="s1", name="Tavren")],
        claims=[dict(id="c1", kind="assertion", subject_ids=["s1"], text="Tavren shipped 82,731 units.",
            evidence=[dict(kind="image", source_version_sha256=request["source_version_sha256"],
                           **images.image_versions[0])])],
        coverage=dict(paragraph_ids=[p.id for p in article.paragraphs],
                      image_ref_ids=[r.ref_id for r in images.images if r.failure_code is None], gaps=[]))
    value = validate_dossier(raw, article=article, images=images, generation=generation)
    return dict(inputs=deepcopy(inputs), raw=raw, value=value.model_dump(mode="json"))


def _fixed_pins(fixed):
    return FixedDossierPins(artifact_sha256=value_digest(fixed["value"]),
        input_sha256=value_digest(fixed["inputs"]), builder_sha256=callable_digest(build_fixed_dossier),
        validator_sha256=callable_digest(validate_dossier))


def prepare_templates(*, assets):
    """Prepare unsigned local inputs. No auth, acquisition, grant or dispatch."""
    templates = synthetic.prepare_templates(assets=assets)
    fixed_inputs = deepcopy(templates["A"])
    article, images = stages._reading(fixed_inputs)
    missing = ImageRef(id="r1", url="https://example.invalid/unavailable-chart.png",
                       caption="Additional operating chart", paragraph_ids=("p0",))
    observation = json.loads(article.reference_coverage.observation_json)
    observation["images"] = dict(observed=2, retained=2)
    coverage = ReferenceCoverage.model_validate({**article.reference_coverage.model_dump(),
                                                "observation_json": json.dumps(observation)})
    article = article.model_copy(update={"images": (*article.images, missing), "reference_coverage": coverage})
    images = images.model_copy(update={
        "input_sha256": hashlib.sha256(article.model_dump_json().encode()).hexdigest(),
        "reference_coverage": coverage, "complete": False, "gaps": ("image_unavailable:r1",),
        "images": (*images.images, PreparedImage(ref_id=missing.id, source_url=missing.url,
            observed_at=images.images[0].observed_at, failure_code="image_unavailable"))})
    fixed_inputs.update(article=article.model_dump(mode="json"), images=images.model_dump(mode="json"))
    fixed_inputs["generation"] = _fixture_generation()
    fixed = build_fixed_dossier(fixed_inputs)
    templates["A"]["input_mode"] = "synthetic_pixels"
    templates["B"].update(input_mode="fixed_synthetic_dossier", fixed_dossier=fixed,
                          fixed_dossier_pins=_fixed_pins(fixed).model_dump(mode="json"))
    templates["B"]["packet"]["articles"] = [article.model_dump(mode="json")]
    return templates


def prepare_inputs(route, *, assets, max_output_tokens):
    inputs = prepare_templates(assets=assets)
    for value in inputs.values():
        value["generation"] = review_generation(route, stage=value["stage"],
            max_output_tokens=max_output_tokens, max_budget_usd=route.receipt.limits.max_budget_usd)
    return inputs


def _check_input(inputs):
    pins = synthetic._check_probe(inputs)
    if inputs["stage"] == "dossier":
        if inputs.get("input_mode") != "synthetic_pixels" or any(
                key in inputs for key in ("fixed_dossier", "fixed_dossier_pins")):
            raise ValueError("trial_probe_changed")
    elif inputs["stage"] == "comparison":
        if inputs.get("input_mode") != "fixed_synthetic_dossier":
            raise ValueError("trial_probe_changed")
        try:
            fixed = inputs["fixed_dossier"]
            if (build_fixed_dossier(fixed["inputs"]) != fixed or
                    inputs["fixed_dossier_pins"] != _fixed_pins(fixed).model_dump(mode="json")):
                raise ValueError("changed")
        except (KeyError, TypeError, ValueError, OSError):
            raise ValueError("trial_probe_changed") from None
    else:
        raise ValueError("trial_stage_not_authorized")
    return pins


def stage_plans(inputs):
    return tuple(StagePlan(id=sid, stage=inputs[sid]["stage"], input_sha256=value_digest(inputs[sid]),
        builder_sha256=callable_digest(build_request), validator_sha256=callable_digest(validate_result),
        dependencies=(), max_output_tokens=inputs[sid]["generation"]["parameters"]["max_output_tokens"],
        probe=_check_input(inputs[sid]), input_mode=inputs[sid]["input_mode"],
        fixed_dossier=_fixed_pins(inputs[sid]["fixed_dossier"]) if sid == "B" else None)
        for sid in ("A", "B"))


def check_stage(stage, *, inputs, build, validate):
    pins = _check_input(inputs)
    fixed = _fixed_pins(inputs["fixed_dossier"]) if inputs["stage"] == "comparison" else None
    if (stage.probe != pins or stage.fixed_dossier != fixed or stage.dependencies
            or stage.input_mode != inputs["input_mode"] or stage.stage != inputs["stage"]
            or build is not build_request or validate is not validate_result):
        raise ValueError("trial_probe_changed")
    if value_digest(inputs) != stage.input_sha256:
        raise ValueError("trial_input_changed")


def _dependencies(inputs, dependencies):
    if dependencies:
        raise ValueError("trial_probe_dependencies_invalid")
    _check_input(inputs)
    return {"A": deepcopy(inputs["fixed_dossier"]["value"])} if inputs["stage"] == "comparison" else {}


def build_request(route, inputs, dependencies):
    fixed_dependencies = _dependencies(inputs, dependencies)
    return stages.build_request(route, inputs, fixed_dependencies)


def validate_result(inputs, dependencies, result):
    fixed_dependencies = _dependencies(inputs, dependencies)
    if inputs["stage"] == "dossier":
        return synthetic.validate_result(inputs, fixed_dependencies, result)
    return stages.validate_result(inputs, fixed_dependencies, result)
