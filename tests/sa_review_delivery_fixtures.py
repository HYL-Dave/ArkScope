"""Synthetic host context and valid delivery values for transport tests only."""

import base64
from contextvars import ContextVar
from copy import deepcopy
import hashlib
import json


class _MemoryAssets:
    def __init__(self):
        self.blobs = {}

    def assert_usable(self):
        pass

    def put_blob(self, data):
        digest = hashlib.sha256(data).hexdigest()
        self.blobs[digest] = data
        return digest

    def read_blob(self, digest):
        return self.blobs[digest]


def synthetic_request(stage="dossier", n=1, *, route):
    from src.sa.article_review_route import review_generation
    from tests.test_sa_article_review_decisions import build, packet_for
    from tests.test_sa_article_review_dossiers import (
        make_article, prepare, raw_result, request, validate,
    )

    assets = _MemoryAssets()
    # Preserve large comparison payloads without exceeding Stage A's per-article image bound.
    counts = (n,) if stage != "comparison" or n <= 20 else tuple(
        min(9, n - offset) for offset in range(0, n, 9))
    articles, dossiers = [], []
    generation = review_generation(route, stage="dossier", max_output_tokens=8192)
    for index, count in enumerate(counts, 1):
        article = make_article(count, body="complete retained text " + "x" * 72500)
        if len(counts) > 1:
            article = article.model_copy(update={"article_id": f"a{index}", "images": tuple(
                ref.model_copy(update={"id": f"a{index}{ref.id}"}) for ref in article.images)})
        images = prepare(article, assets)
        built = request(article, images, assets, generation)
        if stage == "comparison":
            raw = raw_result(built, article, images)
            quote = "complete retained text"
            raw["claims"][0]["evidence"][0].update(quote=quote, end=len(quote))
            citations = raw["claims"][0]["evidence"][:1] + [
                dict(kind="image", source_version_sha256=built["source_version_sha256"], **version)
                for version in images.image_versions
            ]
            raw["claims"] = [dict(raw["claims"][0], id=f"c{offset // 16 + 1}",
                evidence=citations[offset:offset + 16]) for offset in range(0, len(citations), 16)]
            articles.append(article)
            dossiers.append(validate(raw, article, images, generation))
    if stage == "comparison":
        built = build(packet_for(tuple(articles), event=len(articles) > 1), tuple(dossiers), assets)
        built["generation"] = review_generation(route, stage=stage, max_output_tokens=8192)
    elif stage != "dossier":
        raise ValueError("unknown synthetic review stage")
    built["binding"] = {**built.get("binding", {}),
        "approval": "INTERNAL-APPROVAL", "credential_id": "INTERNAL-CREDENTIAL"}
    return built


def canonical_result(request):
    """Small canonical answer bound to the supplied synthetic source context."""
    from src.sa import article_review_dossiers as reading, article_review_decisions as comparison
    payload = json.loads(request["content"][0]["text"])
    if request["stage"] == "dossier":
        return dict(schema_version=int(reading.SCHEMA_VERSION), article_id=payload["article"]["article_id"],
            source_version_sha256=payload["source_version_sha256"], kinds=["mixed"],
            named_subjects=[], claims=[], coverage=dict(paragraph_ids=[], image_ref_ids=[], gaps=[]))
    event = payload["context"].get("event")
    choice = None if event is None else dict(event_id=event["event_id"], selected_article_id=None,
        alternatives=[dict(article_id=d["article_id"], assessment="not_supported",
            reason="No candidate selected.", counterclaim_assessments=[], evidence=d["claims"][0]["evidence"])
            for d in payload["dossiers"]])
    return dict(schema_version=int(comparison.SCHEMA_VERSION), gap_assessments=[],
        input_claim_inventory=[dict(article_id=d["article_id"], claim_ids=[c["id"] for c in d["claims"]],
            status="provided", source="host_input")
                  for d in payload["dossiers"]],
        relations=[], negative_stock_decisions=[], abstentions=[], event_choice=choice)


def delivery_result(canonical, request):
    """Encode valid fixtures only; callers mutate the returned wire for attacks."""
    from src.sa.article_review_delivery import encode_result

    return encode_result(canonical, request)


def delivery_content(request):
    from src.sa.article_review_delivery import project_content

    return project_content(request["stage"], request["content"])


def transport_payload(route, request):
    """Subscription facade callbacks expose only the three provider-facing keys."""
    from src.sa.article_review_route import review_wire_payload

    wire = review_wire_payload(route, request=request, test_only=True)
    return {key: wire[key] for key in ("system", "content", "response_schema")}


class ScriptedDelivery:
    """Bind fake peer replies to the actual request without bypassing admission."""

    def __init__(self, adapter):
        assert adapter in {"openai_api", "chatgpt", "anthropic_api", "claude"}
        self.adapter = adapter
        self._request = ContextVar("scripted_review_request")

    def bind(self, transport, monkeypatch):
        run = transport.run

        async def with_request(*, route, request):
            token = self._request.set(deepcopy(request))
            try:
                return await run(route=route, request=request)
            finally:
                self._request.reset(token)

        monkeypatch.setattr(transport, "run", with_request)

    def request(self, content, schema):
        from src.sa.article_review_wire_schema import provider_schema

        request = self._request.get()
        projected, local_schema = delivery_content(request)
        expected = []
        responses = self.adapter in {"openai_api", "chatgpt"}
        for block in projected:
            if block["type"] == "text":
                expected.append(dict(type="input_text" if responses else "text", text=block["text"]))
            else:
                assert block["type"] == "image" and block["media_type"] == "image/png"
                data = base64.b64encode(block["data"]).decode("ascii")
                expected.append(dict(type="input_image", detail="original",
                    image_url="data:image/png;base64," + data) if responses else
                    dict(type="image", source=dict(type="base64", media_type="image/png", data=data)))
        assert content == expected, "scripted peer did not receive the complete production projection"
        assert schema == provider_schema(local_schema, adapter=self.adapter, stage=request["stage"])
        return request
