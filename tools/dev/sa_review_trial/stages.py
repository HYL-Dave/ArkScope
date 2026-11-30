"""Read prepared private evidence through the existing builders and validators.

No acquisition, database, relationship owner, apply, promotion or product receipt
store is reachable here. Source validation is not a semantic pixel-probe pass.
"""

import json
from pathlib import Path

from src.sa.article_review_assets import ReviewAssets
from src.sa.article_review_decisions import build_comparison_request, validate_comparison
from src.sa.article_review_dossiers import ArticleDossier, build_dossier_request, validate_dossier
from src.sa.article_review_evidence import ArticleInput, FrozenReviewInput
from src.sa.article_review_images import ImagePreparation

from .contracts import StageEvidence


def _model(cls, value):
    return cls.model_validate_json(json.dumps(value))


def _reading(inputs):
    return _model(ArticleInput, inputs["article"]), _model(ImagePreparation, inputs["images"])


def _comparison(inputs, dependencies):
    return (_model(FrozenReviewInput, inputs["packet"]),
            tuple(_model(ArticleDossier, value) for value in dependencies.values()))


def build_request(route, inputs, dependencies):
    assets = ReviewAssets(Path(inputs["assets_root"]), inputs["profile_id"])
    generation = inputs["generation"]
    if inputs["stage"] == "dossier":
        if dependencies:
            raise ValueError("trial_reading_dependencies_invalid")
        article, images = _reading(inputs)
        return build_dossier_request(article, images, assets=assets, generation=generation)
    if inputs["stage"] != "comparison":
        raise ValueError("trial_stage_not_authorized")
    packet, dossiers = _comparison(inputs, dependencies)
    request = build_comparison_request(packet, unit_id=inputs["unit_id"], dossiers=dossiers, assets=assets)
    request["generation"] = generation
    return request


def validate_result(inputs, dependencies, result):
    if result.status != "completed" or result.raw_value is None:
        raise ValueError("trial_result_not_completed")
    if inputs["stage"] == "dossier":
        article, images = _reading(inputs)
        value = validate_dossier(result.raw_value, article=article, images=images,
                                 generation=inputs["generation"])
    elif inputs["stage"] == "comparison":
        packet, dossiers = _comparison(inputs, dependencies)
        value = validate_comparison(result.raw_value, packet=packet, unit_id=inputs["unit_id"], dossiers=dossiers)
    else:
        raise ValueError("trial_stage_not_authorized")
    return StageEvidence(value=value.model_dump(mode="json"))
