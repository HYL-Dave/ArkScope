"""Authorized output bounds apply independently, without changing answer rules."""

from copy import deepcopy
import json

import pytest

from src.sa import article_review_decisions as comparison
from src.sa import article_review_dossiers as reading
from src.sa import article_review_delivery as delivery
from src.sa import article_review_gaps as gaps
from src.sa import article_review_store as store
from src.sa.article_review_route import ReviewUnavailable
from tests.test_sa_article_review_comparison_delivery import cases, codec as b_codec
from tests.test_sa_article_review_decisions import relation
from tests.test_sa_article_review_dossier_delivery import example, delivered
from tests.test_sa_article_review_dossiers import assets, validate


LIMIT = 1048576
PAYLOAD_LIMIT = 100 * LIMIT


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode()


def large_comparison(cases):
    payload, raw, packet, uid, dossiers, built = cases(
        gaps=False, counterclaims=False, markets=99, body="A" * 9000, outcome="single")
    raw["relations"].extend(relation(dossiers[0], target, kind="background")
                            for target in packet.scope.targets[1:])
    return payload, raw, packet, uid, dossiers, built


def test_authorized_bounds_and_version_identities():
    assert reading.MAX_DOSSIER_BYTES == comparison.MAX_RESULT_BYTES == PAYLOAD_LIMIT
    assert (reading.PROMPT_VERSION, reading.VALIDATOR_VERSION) == ("8", "6")
    assert (comparison.PROMPT_VERSION, comparison.VALIDATOR_VERSION) == ("16", "14")
    assert delivery.DELIVERY_VERSION == "8"
    assert "104857600 UTF-8 bytes per dossier" in reading.SYSTEM_PROMPT
    assert "104857600 UTF-8 bytes after host expansion" in comparison.SYSTEM_PROMPT
    assert gaps.MAX_GAP_ASSESSMENTS == 1024


def test_valid_dossier_above_old_limit_is_not_truncated(assets):
    article, images, req, raw = example(assets, body="A" * 1500, n=0)
    raw["claims"] = [dict(deepcopy(raw["claims"][0]), id=f"c{i}") for i in range(64)]
    assert 65536 < len(encoded(raw)) < LIMIT
    restored = reading.DossierResult.model_validate_json(encoded(raw))
    assert len(restored.claims) == 64
    accepted = validate(raw, article, images)
    assert len(accepted.claims) == 64 and accepted.coverage.retained_complete
    from src.sa.article_review_dossier_delivery import decode
    assert decode(delivered(raw), req["content"]) == raw


def test_dossier_old_mib_boundary_includes_trusted_record_and_allows_next_byte(assets):
    article, images, _, raw = example(assets, body="A" * 15500, n=0)
    raw["claims"] = [dict(deepcopy(raw["claims"][0]), id=f"c{i}", text="x") for i in range(64)]
    baseline = validate(raw, article, images)
    remaining = LIMIT - len(baseline.model_dump_json().encode())
    assert 0 < remaining < 64 * 999
    for row in raw["claims"]:
        count = min(remaining, 999)
        row["text"] += "x" * count
        remaining -= count
    assert remaining == 0
    accepted = validate(raw, article, images)
    assert len(accepted.model_dump_json().encode()) == LIMIT
    # The journal envelope is not part of the canonical answer allowance.
    wrapped = dict(schema_version=1, dossier=accepted.model_dump(mode="json"))
    assert len(encoded(wrapped)) > LIMIT
    assert store._load(store._bytes(wrapped)) == wrapped
    next(row for row in raw["claims"] if len(row["text"]) < 1000)["text"] += "x"
    assert len(validate(raw, article, images).model_dump_json().encode()) == LIMIT + 1


def test_valid_expanded_comparison_above_old_limit_keeps_all_conclusions(cases):
    payload, raw, packet, uid, dossiers, _ = large_comparison(cases)
    assert 131072 < len(encoded(raw)) < LIMIT
    checked = comparison.validate_comparison(raw, packet=packet, unit_id=uid, dossiers=dossiers)
    compact = b_codec().encode(raw, payload)
    assert len(encoded(compact)) < 131072
    assert b_codec().decode(compact, payload) == raw
    assert len(checked.relations) == 100


def test_comparison_exact_mib_and_one_more_byte(cases):
    payload, raw, packet, uid, dossiers, _ = large_comparison(cases)
    remaining = LIMIT - len(encoded(raw))
    assert 0 < remaining < 100 * 999
    for row in raw["relations"]:
        count = min(1000 - len(row["reason"]), remaining)
        row["reason"] += "x" * count
        remaining -= count
    assert remaining == 0 and len(encoded(raw)) == LIMIT
    checked = comparison.validate_comparison(raw, packet=packet, unit_id=uid, dossiers=dossiers)
    assert len(checked.relations) == 100
    assert len(encoded(checked.model_dump(mode="json"))) > LIMIT
    assert store._load(store._bytes(checked.model_dump(mode="json"))) == checked.model_dump(mode="json")
    compact = b_codec().encode(raw, payload)
    assert b_codec().decode(compact, payload) == raw
    raw["relations"][0]["keypoints"][0] += "x"
    comparison.validate_comparison(raw, packet=packet, unit_id=uid, dossiers=dossiers)
    compact["stock_relations"][0]["keypoints"][0] += "x"
    assert b_codec().decode(compact, payload) == raw


@pytest.mark.parametrize("stage", ["dossier", "comparison"])
@pytest.mark.parametrize("boundary", ["wire", "expanded"])
def test_outer_delivery_wire_and_expanded_checks_are_independent(assets, cases, stage, boundary):
    if stage == "dossier":
        _, _, request, raw = example(assets, body="A" * 100, n=0)
        content = request["content"]
        value = delivered(raw)
        model = reading.DossierResult
    else:
        _, raw, _, _, _, request = cases(gaps=False, counterclaims=False)
        content = request["content"]
        value = b_codec().encode(raw, json.loads(content[0]["text"]))
        model = comparison.ComparisonResult
    _, schema = delivery.project_content(stage, content)
    wire = dict(response_schema=schema, canonical_content=content,
                canonical_schema=model.model_json_schema())
    wire_size, expanded_size = len(encoded(value)), len(encoded(raw))
    assert wire_size < expanded_size < LIMIT
    limit = wire_size - 1 if boundary == "wire" else expanded_size - 1
    with pytest.raises(ReviewUnavailable) as caught:
        delivery.decode_result(value, wire=wire, stage=stage, limit=limit)
    assert str(caught.value) == "review_result_limit"
    assert caught.value.failure.detail == f"delivery_{boundary}_limit"
    assert json.loads(delivery.decode_result(value, wire=wire, stage=stage, limit=LIMIT)) == raw


def test_journal_envelope_headroom_remains_bounded():
    assert store._load(store._bytes({"synthetic": "x" * LIMIT}))["synthetic"] == "x" * LIMIT
    with pytest.raises(ValueError, match="^review_record_too_large$"):
        store._bytes({"synthetic": "x" * (2 * PAYLOAD_LIMIT)})
    with pytest.raises(ValueError, match="^review_record_too_large$"):
        store._load(encoded({"synthetic": "x" * (2 * PAYLOAD_LIMIT)}))


def test_gap_lower_bound_uses_new_size_but_not_new_count_limit(assets):
    from src.sa.article_review_evidence import ResearchTarget
    article, images, _, raw = example(assets, n=0)
    raw["coverage"]["gaps"] = [f"p0: part {i} unreadable" for i in range(32)]
    dossier = validate(raw, article, images)
    targets = tuple(ResearchTarget(level="market", target_key=f"target-{i}") for i in range(33))
    assert gaps.check_gap_bound((dossier,), targets[:32], None)
    with pytest.raises(ValueError, match="^comparison_gap_bound$"):
        gaps.check_gap_bound((dossier,), targets, None)
    with pytest.raises(ValueError, match="^comparison_gap_result_bound$"):
        gaps.check_gap_bound((dossier,), targets[:32], None, max_result_bytes=131072)
