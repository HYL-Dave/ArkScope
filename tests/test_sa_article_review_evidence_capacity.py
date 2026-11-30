"""B must be able to cite the full union of a valid A's claims."""

from copy import deepcopy
import json

import pytest
from pydantic import TypeAdapter, ValidationError

from src.sa import article_review_decisions as comparison
from src.sa import article_review_comparison_delivery as delivery
from src.sa import article_review_dossiers as dossier
from src.sa.article_review_evidence import ParagraphRef
from tests.test_sa_article_review_dossiers import assets, make_article, prepare, raw_result, request, validate
from tests.test_sa_article_review_decisions import packet_for, result, build, check


@pytest.mark.parametrize("count", [17, 20, 64])
@pytest.mark.parametrize("event", [False, True])
def test_full_counterclaim_union_round_trip(assets, count, event):
    article = make_article(0, body="\n\n".join(
        ["Acme revenue supports the analysis."] +
        [f"Acme has exposure to risk number {i}." for i in range(1, count)]))
    paragraphs, offset = [], 0
    for i, text in enumerate(article.body.split("\n\n")):
        paragraphs.append(ParagraphRef(id=f"p{i}", start=offset, end=offset + len(text), text=text))
        offset += len(text) + 2
    article = article.model_copy(update={"paragraphs": tuple(paragraphs)})
    images = prepare(article, assets)
    draft = raw_result(request(article, images, assets), article, images)
    for i, paragraph in enumerate(article.paragraphs[1:], 1):
        citation = dict(kind="paragraph", source_version_sha256=draft["source_version_sha256"],
            paragraph_id=paragraph.id, start=paragraph.start, end=paragraph.end, quote=paragraph.text)
        draft["claims"].append(dict(id=f"risk{i}", kind="counterevidence", subject_ids=[],
            text=paragraph.text, evidence=[citation]))
    accepted = validate(draft, article, images)
    packet = packet_for((article,), event=event)
    raw = result(packet, (accepted,))
    rows = raw["relations"] + (raw["event_choice"]["alternatives"] if event else [])
    for row in rows:
        for claim in draft["claims"][1:]:
            row["counterclaim_assessments"].append(dict(claim_id=claim["id"], disposition="qualifying",
                reason="This risk qualifies the conclusion.", evidence=deepcopy(claim["evidence"])))
            row["evidence"].extend(deepcopy(claim["evidence"]))
    payload = json.loads(build(packet, (accepted,), assets)["content"][0]["text"])
    encoded = delivery.encode(raw, payload)
    decoded = delivery.decode(encoded, payload)
    checked = check(decoded, packet, (accepted,))
    assert len(checked.relations[0].relation.evidence) == count
    assert len(decoded["relations"][0]["counterclaim_assessments"]) == count - 1


def test_parent_limit_derives_from_full_dossier_capacity():
    claim_max = next(m.max_length for m in dossier.DossierResult.model_fields["claims"].metadata
                     if hasattr(m, "max_length"))
    cite_max = next(m.max_length for m in dossier.DossierClaim.model_fields["evidence"].metadata
                    if hasattr(m, "max_length"))
    expected = claim_max * cite_max
    schema = comparison.Relation.model_json_schema()
    assert schema["properties"]["evidence"]["maxItems"] == expected == 1024
    assert TypeAdapter(delivery.AdditionalEvidence).json_schema()["maxItems"] == expected
    assert TypeAdapter(delivery.Refs).json_schema()["maxItems"] == cite_max
    assert "16-reference total" not in comparison.SYSTEM_PROMPT
    refs = [f"cite-{i}" for i in range(1, expected + 1)]
    assert len(TypeAdapter(delivery.AdditionalEvidence).validate_json(json.dumps(refs))) == expected
    with pytest.raises(ValidationError):
        TypeAdapter(delivery.AdditionalEvidence).validate_json(json.dumps(refs + ["cite-1025"]))
