"""Synthetic source-ID and claim/citation binding regressions."""

from copy import deepcopy
import hashlib
import json

import pytest

from src.sa import article_review_decisions as canonical
from src.sa import article_review_comparison_delivery as comparison
from src.sa import article_review_dossier_delivery as dossier
from tests.test_sa_article_review_comparison_delivery import assets, cases, semantic
from tests.test_sa_article_review_dossier_delivery import example
from tests.test_sa_article_review_decisions import packet_for, result, unit
from tests.test_sa_article_review_dossiers import make_article, prepare, raw_result, request, validate


def serialized_size(value):
    return len(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8"))


def test_dossier_wire_uses_request_scoped_source_ids(assets):
    _, _, request, raw = example(assets)
    before = deepcopy(request["content"])
    encoded = dossier.encode(raw, request["content"])
    assert encoded["claims"][0]["evidence"][0]["paragraph_id"] == "p1"
    assert encoded["claims"][0]["evidence"][1]["ref_id"] == "i1"
    assert encoded["coverage"]["paragraph_ids"] == ["p1", "p2"]
    assert encoded["coverage"]["image_ref_ids"] == ["i1"]
    assert dossier.decode(encoded, request["content"]) == raw
    assert request["content"] == before


def test_comparison_wire_binds_each_claim_to_selected_evidence(cases):
    payload, raw, *_ = cases()
    raw["relations"][0].update(role="entry", subtype="entry", role_claim_ids=["c1"])
    encoded = comparison.encode(raw, payload)
    row = encoded["stock_relations"][0]
    assert "subject_claims" in row
    assert row["subject_claims"] == [{"claim_ref": "clm-1", "evidence": ["cite-1"]}]
    assert row["role_claims"] == row["subject_claims"]
    assert row["additional_evidence"] == ["cite-1"]
    assert row["target_ref"] == "tgt-1"
    assert "coverage" not in encoded
    assert comparison.decode(encoded, payload)["input_claim_inventory"] == raw["input_claim_inventory"]
    assert comparison.decode(encoded, payload) == raw


@pytest.mark.parametrize("event", [False, True])
def test_projected_claim_index_exposes_only_host_refs_without_changing_evidence(cases, event):
    payload, raw, packet, uid, dossiers, _ = cases(event=event, images=True,
        body='The source mentions "c1", "c2", and "c3" literally.\n\nEvidence remains unchanged.')
    before = deepcopy((payload, raw))
    projected = comparison.project(payload)
    index = comparison.Index(payload)
    claims = {row["ref"]: row for row in projected["host_index"]["claims"]}
    citations = {row["ref"]: row["citation"] for row in projected["host_index"]["citations"]}
    for row in claims.values():
        assert set(row) == {"ref", "article_id", "evidence"}
    for source, shown in zip(payload["dossiers"], projected["dossiers"]):
        for original, claim in zip(source["claims"], shown["claims"]):
            assert "id" not in claim and "claim_id" not in claim
            ref = claim["claim_ref"]
            assert index.resolve_claim(source["article_id"], ref) == original["id"]
            assert claims[ref]["article_id"] == source["article_id"]
            restored = {key: deepcopy(value) for key, value in claim.items() if key != "claim_ref"}
            restored.update(id=original["id"], evidence=[citations[citation] for citation in claim["evidence"]])
            assert restored == original
    assert projected["context"] == payload["context"]
    assert projected["original_passages"] == payload["original_passages"]
    assert projected["dossier_gaps"] == payload["dossier_gaps"]
    decoded = comparison.decode(comparison.encode(raw, payload), payload)
    assert semantic(decoded) == semantic(raw)
    canonical.validate_comparison(decoded, packet=packet, unit_id=uid, dossiers=dossiers)
    assert (payload, raw) == before


@pytest.fixture
def dense_claim_binding_case(cases, assets):
    _, raw, packet, uid, dossiers, _ = cases(gaps=False, counterclaims=False, markets=97)
    source = dossiers[0]
    claims = tuple(source.claims[0].model_copy(update={"id": f"note_{i:02}"}) for i in range(64))
    dossiers = (source.model_copy(update={"claims": claims}),)
    ids = [claim.id for claim in claims]
    raw["input_claim_inventory"][0]["claim_ids"] = ids[:]
    for row in raw["relations"]:
        row["subject_claim_ids"] = ids[:]
        if row["role_claim_ids"]:
            row["role_claim_ids"] = ids[:1]
        row["keypoints"] = [f"Synthetic detail {i}: ".ljust(1000, "q") for i in range(8)]
    canonical.validate_comparison(raw, packet=packet, unit_id=uid, dossiers=dossiers)
    built = canonical.build_comparison_request(packet, unit_id=uid, dossiers=dossiers, assets=assets)
    payload = json.loads(built["content"][0]["text"])
    table = comparison.project(payload)["host_index"]
    target_refs = {row["target"]["target_key"]: row["ref"] for row in table["targets"]}
    claim_refs = [row["ref"] for row in table["claims"]]
    citation_ref, = [row["ref"] for row in table["citations"]]
    wire = dict(stock_relations=[], other_relations=[], rejected_stock_roles=[],
                abstentions=[], target_gap_assessments=[])
    for row in raw["relations"]:
        item = {key: deepcopy(row[key]) for key in ("relationship", "reason", "keypoints")}
        item.update(target_ref=target_refs[row["target"]["target_key"]],
            subject_claims=[dict(claim_ref=ref, evidence=[citation_ref]) for ref in claim_refs],
            contradiction_claims=[], counterclaim_assessments=[], additional_evidence=[])
        stock = row["target"]["level"] == "stock"
        if stock:
            item.update(role=row["role"], subtype=row["subtype"],
                        role_claims=[dict(claim_ref=claim_refs[0], evidence=[citation_ref])] if row["role"] else [])
        wire["stock_relations" if stock else "other_relations"].append(item)
    comparison.response_model(payload).model_validate_json(json.dumps(wire))

    assert serialized_size(raw) <= canonical.MAX_RESULT_BYTES
    # Even singleton claim evidence and empty additional evidence exceed the old wire cap.
    assert serialized_size(wire) > 1048576
    return payload, raw, wire, packet, uid, dossiers


@pytest.mark.parametrize("entrypoint", ["encode", "decode"])
def test_dense_valid_canonical_claim_bindings_remain_representable(dense_claim_binding_case, entrypoint, record_property):
    payload, raw, minimum_wire, packet, uid, dossiers = dense_claim_binding_case
    before = deepcopy((payload, raw, minimum_wire))
    record_property("canonical_bytes", serialized_size(raw))
    record_property("minimum_wire_bytes", serialized_size(minimum_wire))
    wire = comparison.encode(raw, payload) if entrypoint == "encode" else minimum_wire
    record_property("wire_bytes", serialized_size(wire))
    decoded = comparison.decode(wire, payload)
    assert decoded == raw
    canonical.validate_comparison(decoded, packet=packet, unit_id=uid, dossiers=dossiers)
    assert (payload, raw, minimum_wire) == before


@pytest.mark.parametrize("size,code", [
    (1048576, "compact_schema_invalid"),
    (1048577, "compact_schema_invalid"),
    (6 * 1048576 - 1, "compact_schema_invalid"),
    (6 * 1048576, "compact_schema_invalid"),
    (6 * 1048576 + 1, "compact_result_bound"),
])
def test_comparison_wire_byte_gate_uses_its_own_utf8_limit(cases, size, code, record_property, monkeypatch):
    monkeypatch.setattr(comparison, "MAX_WIRE_BYTES", 6 * 1048576)
    payload, *_ = cases()
    value = {"padding": ""}
    remaining = size - serialized_size(value)
    value["padding"] = "\u754c" * (remaining // 3) + "x" * (remaining % 3)
    assert serialized_size(value) == size
    record_property("wire_bytes", size)
    # Admission at the byte gate must not admit this deliberately invalid schema.
    with pytest.raises(ValueError, match="^" + code + "$") as caught:
        comparison.decode(value, payload)
    assert caught.value.__context__ is None and caught.value.__cause__ is None


def test_large_comparison_wire_still_enforces_exact_canonical_byte_limit(dense_claim_binding_case, record_property, monkeypatch):
    monkeypatch.setattr(canonical, "MAX_RESULT_BYTES", 1048576)
    payload, raw, wire, packet, uid, dossiers = dense_claim_binding_case
    remaining = 1048576 - serialized_size(raw)
    assert remaining > 0
    for row, wire_row in zip(raw["relations"], wire["stock_relations"] + wire["other_relations"]):
        for i, text in enumerate(row["keypoints"]):
            added = min(remaining, 2 * len(text))
            count, extra = divmod(added, 2)
            padded = "\u754c" * count + ("\u00e9" if extra else "") + text[count + extra:]
            row["keypoints"][i] = wire_row["keypoints"][i] = padded
            remaining -= added
    assert remaining == 0 and serialized_size(raw) == 1048576
    assert 1048576 < serialized_size(wire) < 6 * 1048576
    canonical.validate_comparison(raw, packet=packet, unit_id=uid, dossiers=dossiers)
    record_property("canonical_at_limit_bytes", serialized_size(raw))
    record_property("minimum_wire_at_canonical_limit_bytes", serialized_size(wire))
    encoded = comparison.encode(raw, payload)
    record_property("encoded_wire_at_canonical_limit_bytes", serialized_size(encoded))
    assert comparison.decode(encoded, payload) == comparison.decode(wire, payload) == raw
    text = raw["relations"][-1]["keypoints"][-1]
    assert text[0].isascii()
    larger = "\u00e9" + text[1:]
    raw["relations"][-1]["keypoints"][-1] = wire["other_relations"][-1]["keypoints"][-1] = larger
    assert serialized_size(raw) == 1048577
    record_property("canonical_over_limit_bytes", serialized_size(raw))
    record_property("wire_over_canonical_limit_bytes", serialized_size(wire))
    with pytest.raises(ValueError, match="^compact_result_bound$"):
        comparison.encode(raw, payload)
    with pytest.raises(ValueError, match="^compact_result_bound$"):
        comparison.decode(wire, payload)


@pytest.mark.parametrize("fault,code", [
    ("unknown_claim", "compact_reference_invalid"),
    ("unknown_citation", "compact_reference_invalid"),
    ("duplicate_claim", "compact_duplicate_reference"),
    ("duplicate_citation", "compact_duplicate_reference"),
    ("target_kind", "compact_target_kind"),
    ("decision_count", "compact_decision_bound"),
])
def test_large_wire_does_not_relax_reference_or_decision_rules(dense_claim_binding_case, fault, code):
    payload, _, wire, *_ = dense_claim_binding_case
    row = wire["stock_relations"][0]
    if fault == "unknown_claim":
        row["subject_claims"][0]["claim_ref"] = "clm-999999"
    elif fault == "unknown_citation":
        row["subject_claims"][0]["evidence"] = ["cite-999999"]
    elif fault == "duplicate_claim":
        row["subject_claims"][1] = deepcopy(row["subject_claims"][0])
    elif fault == "duplicate_citation":
        row["subject_claims"][0]["evidence"] *= 2
    elif fault == "target_kind":
        row["target_ref"] = wire["other_relations"][0]["target_ref"]
    else:
        negative = {key: deepcopy(value) for key, value in row.items() if key not in {"relationship", "keypoints"}}
        negative.update(role="entry", subtype="entry", role_claims=[deepcopy(row["subject_claims"][0])])
        wire["rejected_stock_roles"] = [deepcopy(negative) for _ in range(3)]
    assert 1048576 < serialized_size(wire) < 6 * 1048576
    with pytest.raises(ValueError, match="^" + code + "$"):
        comparison.decode(wire, payload)


def test_large_wire_citation_expansion_keeps_the_canonical_budget(cases, record_property, monkeypatch):
    monkeypatch.setattr(canonical, "MAX_RESULT_BYTES", 1048576)
    payload, raw, *_ = cases(gaps=False, counterclaims=False, markets=40,
                             body="\u754c" * 9000, outcome="single")
    wire = comparison.encode(raw, payload)
    base = deepcopy(wire["stock_relations"][0])
    for key in ("role", "subtype", "role_claims"):
        del base[key]
    base.update(relationship="background", keypoints=["\U0001f680" * 1000] * 8)
    wire["other_relations"] = [dict(deepcopy(base), target_ref=row["ref"])
        for row in comparison.project(payload)["host_index"]["targets"] if row["target"]["level"] == "market"]
    comparison.response_model(payload).model_validate_json(json.dumps(wire))
    assert 1048576 < serialized_size(wire) < 6 * 1048576
    citation_bytes = sum(serialized_size(citation) for citation in raw["relations"][0]["evidence"])
    expanded_citation_bytes = citation_bytes * (len(wire["other_relations"]) + 1)
    assert expanded_citation_bytes > 1048576
    record_property("wire_bytes", serialized_size(wire))
    record_property("expanded_citation_bytes", expanded_citation_bytes)
    with pytest.raises(ValueError, match="^compact_result_bound$"):
        comparison.decode(wire, payload)


def hashed_article():
    article = make_article(2)
    paragraphs = tuple(p.model_copy(update={"id": hashlib.sha256(p.id.encode()).hexdigest()})
                       for p in article.paragraphs)
    images = tuple(ref.model_copy(update={"id": hashlib.sha256(ref.id.encode()).hexdigest(),
        "paragraph_ids": (paragraphs[0].id,)}) for ref in article.images)
    return article.model_copy(update={"paragraphs": paragraphs, "images": images})


@pytest.mark.parametrize("missing", [(), (0,), (1,)])
def test_projection_remaps_64_character_ids_everywhere_without_changing_sources(assets, missing):
    article = hashed_article()
    images = prepare(article, assets, missing=missing)
    req = request(article, images, assets)
    raw = raw_result(req, article, images)
    before = deepcopy((req["content"], raw))
    projected = dossier.project(req["content"])
    assert projected == dossier.project(deepcopy(req["content"]))
    payload = json.loads(projected[0]["text"])
    original = json.loads(req["content"][0]["text"])
    assert payload["article"]["body"] == article.body
    assert payload["source_version_sha256"] == original["source_version_sha256"]
    assert payload["article"]["reference_coverage"] == original["article"]["reference_coverage"]
    assert [p["id"] for p in payload["article"]["paragraphs"]] == ["p1", "p2"]
    assert [im["id"] for im in payload["article"]["images"]] == ["i1", "i2"]
    assert all(im["paragraph_ids"] == ["p1"] for im in payload["article"]["images"])
    for block, source in zip(projected[1:], req["content"][1:]):
        if block["type"] == "image":
            assert block["data"] == source["data"] and block["media_type"] == source["media_type"]
            assert block["ref_id"] in {"i1", "i2"}
        else:
            metadata = json.loads(block["text"])
            expected = deepcopy(json.loads(source["text"]))
            offset = next(j for j, ref in enumerate(article.images) if ref.id == expected["image_reference"]["id"])
            expected["image_reference"].update(id=f"i{offset + 1}", paragraph_ids=["p1"])
            if expected["image_version"] is not None:
                expected["image_version"]["ref_id"] = f"i{offset + 1}"
            assert metadata == expected
    for i in missing:
        assert f"image_unavailable:i{i + 1}" in payload["gaps"]
    encoded = dossier.encode(raw, req["content"])
    assert encoded["coverage"]["image_ref_ids"] == [f"i{i + 1}" for i in range(2) if i not in missing]
    for ref in (*article.paragraphs, *article.images):
        assert len(ref.id) == 64 and ref.id not in json.dumps(encoded)
        assert all(ref.id not in block["text"] for block in projected if block["type"] == "text")
    assert dossier.decode(encoded, req["content"]) == raw
    assert (req["content"], raw) == before
    projected[0]["text"] = "changed"
    assert req["content"] == before[0]


@pytest.mark.parametrize("field,bad", [("paragraph_id", "p0"), ("paragraph_id", "p01"),
    ("paragraph_id", "i1"), ("paragraph_id", "f" * 64), ("paragraph_id", "p1\n"),
    ("ref_id", "p1"), ("ref_id", "i0"), ("ref_id", "f" * 64)])
def test_dossier_wire_schema_rejects_canonical_or_wrong_namespace_ids(assets, field, bad):
    _, _, req, raw = example(assets)
    encoded = dossier.encode(raw, req["content"])
    encoded["claims"][0]["evidence"][int(field == "ref_id")][field] = bad
    with pytest.raises(ValueError, match="^delivery_schema_invalid$") as caught:
        dossier.decode(encoded, req["content"])
    assert caught.value.__context__ is None and caught.value.__cause__ is None


@pytest.mark.parametrize("field,bad", [("paragraph_ids", "p999"), ("image_ref_ids", "i2")])
def test_dossier_coverage_cannot_reference_unknown_or_unavailable_sources(assets, field, bad):
    _, _, req, raw = example(assets, n=2, missing=(1,))
    encoded = dossier.encode(raw, req["content"])
    encoded["coverage"][field] = [bad]
    with pytest.raises(ValueError, match="^delivery_reference_invalid$") as caught:
        dossier.decode(encoded, req["content"])
    assert caught.value.diagnostic_location == ("coverage", field, 0)


@pytest.fixture
def distinct_case(assets):
    def make(*, event=False, count=3):
        articles, dossiers = [], []
        for i in range(2 if event else 1):
            article = make_article(1, body="Support for the thesis.\n\n" + " ".join(f"Fact-{j:02}." for j in range(count)))
            article = article.model_copy(update={"article_id": f"a{i}", "images": tuple(
                ref.model_copy(update={"id": f"a{i}-{ref.id}"}) for ref in article.images)})
            images = prepare(article, assets)
            draft = raw_result(request(article, images, assets), article, images)
            for j in range(1, count):
                quote = f"Fact-{j:02}."
                start = article.body.index(quote)
                citation = dict(kind="paragraph", source_version_sha256=draft["source_version_sha256"],
                    paragraph_id=article.paragraphs[1].id, start=start, end=start + len(quote), quote=quote)
                draft["claims"].append(dict(id=f"chosen-{j}", kind="counterevidence" if j == 1 else "assertion",
                    subject_ids=[], text=f"Synthetic claim {j}.", evidence=[citation]))
            articles.append(article)
            dossiers.append(validate(draft, article, images))
        packet = packet_for(articles, event=event)
        uid = unit(packet)
        raw = result(packet, dossiers)
        if not event:
            # Codec tests retain a claimed action; the canonical admission layer
            # correctly marks it non-writable without an event binding.
            raw["relations"][0].update(role="entry", subtype="entry", role_claim_ids=[dossiers[0].claims[0].id])
        by_article = {d.article_id: d for d in dossiers}
        rows = raw["relations"] + (raw["event_choice"]["alternatives"] if event else [])
        for row in rows:
            counter = by_article[row["article_id"]].claims[1]
            refs = [c.model_dump(mode="json") for c in counter.evidence]
            row["counterclaim_assessments"] = [dict(claim_id=counter.id, disposition="qualifying",
                reason="A bounded counterclaim.", evidence=refs)]
            row["evidence"].extend(deepcopy(refs))
        raw = canonical.ComparisonResult.model_validate_json(json.dumps(raw)).model_dump(mode="json")
        canonical.validate_comparison(raw, packet=packet, unit_id=uid, dossiers=tuple(dossiers))
        built = canonical.build_comparison_request(packet, unit_id=uid, dossiers=tuple(dossiers), assets=assets)
        return json.loads(built["content"][0]["text"]), raw, packet, uid, tuple(dossiers)
    return make


@pytest.mark.parametrize("field", ["subject_claims", "role_claims", "contradiction_claims", "counterclaim_assessments"])
def test_citations_from_another_claim_in_the_same_article_are_rejected(distinct_case, field):
    payload, raw, *_ = distinct_case()
    encoded = comparison.encode(raw, payload)
    row = encoded["stock_relations"][0]
    use = row["counterclaim_assessments"][0] if field == "counterclaim_assessments" else {
        "claim_ref": "clm-1", "evidence": ["cite-1"]}
    use["evidence"] = ["cite-4"]
    row[field] = [use]
    with pytest.raises(ValueError, match="^compact_reference_invalid$") as caught:
        comparison.decode(encoded, payload)
    assert caught.value.diagnostic_location == ("stock_relations", 0, field, 0, "evidence", 0)
    assert caught.value.diagnostic_reference_kind == "citation"
    assert caught.value.__context__ is None and caught.value.__cause__ is None


def test_decode_unions_only_selected_references_and_keeps_parent_order(distinct_case):
    payload, raw, packet, uid, dossiers = distinct_case()
    raw["relations"][0]["evidence"].reverse()
    encoded = comparison.encode(raw, payload)
    assert comparison.decode(encoded, payload) == raw
    row = encoded["stock_relations"][0]
    row["additional_evidence"] = []
    row["subject_claims"][0]["evidence"] = ["cite-2"]
    row["role_claims"][0]["evidence"] = ["cite-2"]
    decoded = comparison.decode(encoded, payload)
    assert decoded["relations"][0]["evidence"] == [raw["relations"][0]["evidence"][1], raw["relations"][0]["evidence"][0]]
    assert [c["kind"] for c in decoded["relations"][0]["evidence"]] == ["image", "paragraph"]
    canonical.validate_comparison(decoded, packet=packet, unit_id=uid, dossiers=dossiers)
    row["additional_evidence"] = ["cite-4", "cite-2"]
    decoded = comparison.decode(encoded, payload)
    assert [c.get("quote", "image") for c in decoded["relations"][0]["evidence"]] == ["Fact-02.", "image", "Fact-01."]


@pytest.mark.parametrize("field", ["subject_claims", "role_claims", "contradiction_claims", "counterclaim_assessments"])
@pytest.mark.parametrize("duplicate", ["claim", "evidence"])
def test_duplicates_within_claim_use_are_rejected_but_overlap_between_uses_is_valid(distinct_case, field, duplicate):
    payload, raw, *_ = distinct_case()
    encoded = comparison.encode(raw, payload)
    row = encoded["stock_relations"][0]
    if field == "contradiction_claims":
        row[field] = deepcopy(row["subject_claims"])
    if duplicate == "claim":
        row[field] *= 2
    else:
        row[field][0]["evidence"] *= 2
    with pytest.raises(ValueError, match="^compact_duplicate_reference$"):
        comparison.decode(encoded, payload)


@pytest.mark.parametrize("field", ["subject_claims", "role_claims", "contradiction_claims", "counterclaim_assessments"])
def test_host_claim_references_are_article_scoped(distinct_case, field):
    payload, raw, *_ = distinct_case(event=True)
    encoded = comparison.encode(raw, payload)
    row = encoded["event_stock_relations"][0]
    if field == "contradiction_claims":
        row[field] = deepcopy(row["subject_claims"])
    row[field][0]["claim_ref"] = "clm-5" if field == "counterclaim_assessments" else "clm-4"
    with pytest.raises(ValueError, match="^compact_cross_article_reference$") as caught:
        comparison.decode(encoded, payload)
    assert caught.value.diagnostic_reference_kind == "claim"


@pytest.mark.parametrize("bad", ["cite-1", "tgt-1", "gap-1", "clm-0", "clm-01", "clm-1\n", "chosen-1"])
def test_claim_namespaces_cannot_be_confused_with_citations_or_canonical_ids(distinct_case, bad):
    payload, raw, *_ = distinct_case()
    encoded = comparison.encode(raw, payload)
    encoded["stock_relations"][0]["subject_claims"][0]["claim_ref"] = bad
    with pytest.raises(ValueError, match="^compact_schema_invalid$"):
        comparison.decode(encoded, payload)


def test_counterclaim_assessment_must_name_a_counterevidence_claim(distinct_case):
    payload, raw, *_ = distinct_case()
    encoded = comparison.encode(raw, payload)
    cc = encoded["stock_relations"][0]["counterclaim_assessments"][0]
    cc.update(claim_ref="clm-1", evidence=["cite-1"])
    with pytest.raises(ValueError, match="^compact_reference_invalid$"):
        comparison.decode(encoded, payload)


def test_union_limit_applies_across_claim_lists_and_additional_evidence(distinct_case, monkeypatch):
    monkeypatch.setattr(canonical, "MAX_PARENT_EVIDENCE", 16)
    payload, raw, *_ = distinct_case(count=17)
    encoded = comparison.encode(raw, payload)
    row = encoded["stock_relations"][0]
    row["subject_claims"] = [dict(claim_ref=f"clm-{i}", evidence=[f"cite-{i + 1}"]) for i in range(1, 16)]
    row["role_claims"] = []
    row["additional_evidence"] = ["cite-17"]
    assert len(comparison.decode(encoded, payload)["relations"][0]["evidence"]) == 16
    row["additional_evidence"].append("cite-18")
    with pytest.raises(ValueError, match="^compact_schema_invalid$"):
        comparison.decode(encoded, payload)


def test_event_alternative_has_no_extra_subject_claim_obligation(distinct_case):
    payload, raw, *_ = distinct_case(event=True)
    encoded = comparison.encode(raw, payload)
    for row in encoded["alternatives"]:
        assert not set(row).intersection({"subject_claims", "role_claims", "contradiction_claims"})
        row["additional_evidence"] = []
    decoded = comparison.decode(encoded, payload)
    for row in decoded["event_choice"]["alternatives"]:
        assert row["evidence"] == row["counterclaim_assessments"][0]["evidence"]


@pytest.mark.parametrize("field", ["subject_claims", "role_claims", "contradiction_claims", "counterclaim_assessments"])
def test_each_selected_claim_requires_explicit_nonempty_evidence(distinct_case, field):
    payload, raw, *_ = distinct_case()
    encoded = comparison.encode(raw, payload)
    row = encoded["stock_relations"][0]
    if field == "contradiction_claims":
        row[field] = deepcopy(row["subject_claims"])
    row[field][0]["evidence"] = []
    with pytest.raises(ValueError, match="^compact_schema_invalid$"):
        comparison.decode(encoded, payload)


def test_no_evidence_is_invented_for_an_event_alternative(cases):
    payload, raw, *_ = cases(event=True, counterclaims=False)
    encoded = comparison.encode(raw, payload)
    encoded["alternatives"][0]["additional_evidence"] = []
    with pytest.raises(ValueError, match="^compact_schema_invalid$") as caught:
        comparison.decode(encoded, payload)
    assert caught.value.diagnostic_location == ("alternatives", 0, "additional_evidence")


@pytest.mark.parametrize("fault", ["target", "gap", "citation"])
def test_typed_reference_namespaces_are_disjoint(cases, fault):
    payload, raw, *_ = cases()
    encoded = comparison.encode(raw, payload)
    if fault == "gap":
        encoded["target_gap_assessments"][0]["gap_ref"] = "tgt-1"
    elif fault == "target":
        encoded["stock_relations"][0]["target_ref"] = "gap-1"
    else:
        encoded["stock_relations"][0]["subject_claims"][0]["evidence"] = ["clm-1"]
    with pytest.raises(ValueError, match="^compact_schema_invalid$"):
        comparison.decode(encoded, payload)


def test_combined_target_and_event_gap_assessment_limit(cases):
    payload, raw, *_ = cases(event=True)
    encoded = comparison.encode(raw, payload)
    encoded["target_gap_assessments"] = encoded["target_gap_assessments"][:1] * 1024
    encoded["event_gap_assessments"] = encoded["event_gap_assessments"][:1]
    with pytest.raises(ValueError, match="^compact_result_bound$"):
        comparison.decode(encoded, payload)


def test_schema_size_does_not_grow_with_number_of_source_claims(distinct_case):
    small, *_ = distinct_case()
    large, *_ = distinct_case(count=64)
    schema = comparison.response_model(small).model_json_schema()
    assert schema == comparison.response_model(large).model_json_schema()
    assert len(json.dumps(schema)) < 20000
    claim_use = schema["$defs"]["ClaimUse"]
    assert not set(claim_use).intersection({"oneOf", "anyOf"})
    assert claim_use["properties"]["evidence"]["minItems"] == 1


@pytest.mark.parametrize("fault", ["missing_claim_support", "wrong_counterclaim_citation", "counterclaim_outside_parent"])
def test_encode_cannot_synthesize_missing_canonical_bindings(distinct_case, fault):
    payload, raw, *_ = distinct_case()
    row = raw["relations"][0]
    if fault == "missing_claim_support":
        row["subject_claim_ids"] = ["chosen-2"]
    elif fault == "wrong_counterclaim_citation":
        row["counterclaim_assessments"][0]["evidence"] = row["evidence"][:1]
    else:
        row["evidence"].pop()
    with pytest.raises(ValueError, match="^compact_reference_invalid$"):
        comparison.encode(raw, payload)


@pytest.mark.parametrize("fault", ["unknown_reference", "missing_quote", "ambiguous_quote", "schema", "context"])
def test_dossier_errors_keep_only_fixed_codes_and_safe_paths(assets, fault):
    _, _, req, raw = example(assets, n=0, body="alpha alpha" if fault == "ambiguous_quote" else None)
    encoded = dossier.encode(raw, req["content"])
    citation = encoded["claims"][0]["evidence"][0]
    if fault == "unknown_reference":
        citation["paragraph_id"] = "p999"
    elif fault == "missing_quote":
        citation["quote"] = "PRIVATE_SYNTHETIC_QUOTE"
    elif fault == "ambiguous_quote":
        citation["quote"] = "alpha"
    elif fault == "schema":
        citation["PRIVATE_SYNTHETIC_KEY"] = "PRIVATE_SYNTHETIC_VALUE"
    else:
        req["content"][0]["text"] = "PRIVATE_SYNTHETIC_INVALID_JSON"
    with pytest.raises(ValueError, match=r"^delivery_[a-z_]+$") as caught:
        dossier.decode(encoded, req["content"])
    error = caught.value
    assert "PRIVATE" not in str(error) + repr(error) + repr(error.diagnostic_location)
    assert error.__context__ is None and error.__cause__ is None
    if fault in {"unknown_reference", "missing_quote", "ambiguous_quote"}:
        assert error.diagnostic_location == ("claims", 0, "evidence", 0,
                                             "paragraph_id" if fault == "unknown_reference" else "quote")
        assert error.diagnostic_reference_kind == "paragraph"
