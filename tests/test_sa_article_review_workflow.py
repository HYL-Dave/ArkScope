"""Scripted offline product contracts, never live or semantic-quality admission.

The normal Claude runtime stays blocked. Its explicitly named prepared-only
matrix removes the same control gate as the existing adapter fixture, and no
other admission/identity/schema/writer guard. Task23 lifecycle calls use its
released typed authorization and only explicit synthetic paths.
"""

import asyncio
import base64
from contextlib import contextmanager
from copy import deepcopy
from datetime import date, datetime
import hashlib
import io
import json
from pathlib import Path
import sqlite3
import threading
from types import SimpleNamespace

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from PIL import Image
import pytest

from src import sa_capture_store
from src.api.routes import sa_article_review as http
from src.sa.article_body_capture import encode_capture
from src.sa.article_review_assets import ReviewAssets
from src.sa.article_review_budget import ClaudePriceBasis
from src.sa.article_review_decode import RasterDecoder
from src.sa.article_review_decisions import ComparisonResult
from src.sa.article_review_dossiers import DossierResult
from src.sa.article_review_evidence import EventKey, ResearchTarget, ReviewScope
from src.sa.article_review_executor import ReviewExecutor
from src.sa.article_review_images import ImageResponse, prepare_article_images
from src.sa.article_review_route import resolve_review_route
from src.sa.article_review_reader import read_article_research
from src.sa.article_review_schema import bind_review_identity
from src.sa.article_review_store import ReviewStore
from src.sa.holding_period_reader import read_holding_period
from tests.sa_article_review_fixtures import create_review_case, deploy_v14
from tests.sa_holding_period_fixtures import pick
from tests.sa_review_delivery_fixtures import ScriptedDelivery, delivery_result
from tests.test_sa_article_review_batches import policy
from tests.test_sa_article_review_route import CHANNELS, context, digest, private_config
from tests.test_sa_article_review_schema import approval
from tests.test_sa_article_review_store import AT, PROFILE, SOURCE


FIXTURES = json.loads((Path(__file__).parent / "fixtures/sa_article_review_cases.json").read_text())
CASES = FIXTURES["cases"]
HEADERS = {"x-arkscope-token": "workflow-synthetic", "origin": "http://localhost:5173"}


def aid(index, case=None):
    return case["source"]["article_ids"][index] if case and "article_ids" in case["source"] else f"a{index:03}"


def source_body(case, index):
    source = case["source"]
    if source.get("missing_body_article") == index:
        return None
    paragraphs = FIXTURES["texts"][source["text"]]
    body = "\n\n".join(paragraphs) + "\n\n" + "Retained synthetic narrative. " * 24
    if source.get("exact_characters"):
        body += "\n\n" + "x" * (2400 - len(body)) + "\n\nAFTER_2000\n\n"
        body += "x" * (4400 - len(body)) + "\n\nAFTER_3500\n\n"
    for number in range(source["images_each"]):
        body += f"\n\n![Figure](https://static.seekingalpha.com/{index}-{number}.png)"
    if source.get("exact_characters"):
        body += "\n\n" + "x" * (source["exact_characters"] - len(body) - 2 - len("\n\nORIGINAL_TAIL")) + "\n\nORIGINAL_TAIL"
        assert len(body) == source["exact_characters"]
    return body


class RasterTransport:
    def __init__(self, case):
        self.case, self.calls, self.data = case, [], {}
        for index in range(case["source"]["candidates"]):
            for number in range(case["source"]["images_each"]):
                image = Image.new("RGBA", (8, 6), (index * 31, number * 11, 80, 255))
                for y in range(6):
                    for x in range((index + number) % 7 + 1):
                        image.putpixel((x, y), (180, index * 17, number * 7, 255))
                output = io.BytesIO()
                image.save(output, format="PNG")
                self.data[f"https://static.seekingalpha.com/{index}-{number}.png"] = output.getvalue()

    def fetch(self, url, **kwargs):
        assert url in self.data, "unapproved image acquisition"
        self.calls.append(url)
        if self.case["source"].get("missing_pixel_article") is not None:
            index = self.case["source"]["missing_pixel_article"]
            if url.rsplit("/", 1)[1].startswith(f"{index}-"):
                raise OSError("synthetic unavailable raster")
        assert len(self.data[url]) <= kwargs["max_bytes"]
        return ImageResponse(data=self.data[url], media_type="image/png", final_url=url)


class ScriptedReplies:
    """Decode actual SDK content; expectations are never consulted for replies."""

    def __init__(self, case, raster, channel):
        self.case, self.raster, self.trace = case, raster, []
        self.delivery = ScriptedDelivery(channel)
        self.errors = []
        self.blocked = []

    def reply(self, content, *, schema):
        try:
            request = self.delivery.request(content, schema)
            payload = json.loads(request["content"][0]["text"])
            result = self._reply(content, payload, canonical_content=request["content"])
            model = DossierResult if request["stage"] == "dossier" else ComparisonResult
            model.model_validate_json(json.dumps(result))
            if request["stage"] == "comparison" and self.case["id"] in {
                    "missing_required_pixels", "missing_candidate_body"}:
                # Transaction cannot express the old invalid event_choice=None.
                # Omit alternatives explicitly, without inventing missing citations.
                assert schema["title"] == "Transaction" and result["event_choice"] is None
                assert result["relations"] == result["negative_stock_decisions"] == result["gap_assessments"] == []
                return dict(event_stock_relations=[],
                    other_relations=[], rejected_stock_roles=[], other_abstentions=[],
                    selected_article_id=None, alternatives=[], target_gap_assessments=[], event_gap_assessments=[])
            return delivery_result(result, request)
        except Exception as exc:
            self.errors.append(f"{type(exc).__name__}: {exc}")
            raise

    def _reply(self, content, payload, *, canonical_content):
        images = []
        for block in content:
            if block["type"] not in {"image", "input_image"}:
                continue
            encoded = block["image_url"].split(",", 1)[1] if block["type"] == "input_image" else block["source"]["data"]
            data = base64.b64decode(encoded, validate=True)
            with Image.open(io.BytesIO(data)) as image:
                assert image.size == (8, 6) and image.mode == "RGBA"
            images.append(hashlib.sha256(data).hexdigest())
        known = {hashlib.sha256(data).hexdigest() for data in self.raster.data.values()}
        assert set(images) <= known, "adapter changed or invented original normalized pixels"
        stage = "dossier" if "article" in payload else "comparison"
        self.trace.append(dict(stage=stage, images=images, payload=payload,
            delivery_payload=json.loads(content[0]["text"])))
        if stage == "comparison":
            return self.comparison(payload)
        article = payload["article"]
        index = [aid(i, self.case) for i in range(self.case["source"]["candidates"])].index(article["article_id"])
        assert article["body"] == (source_body(self.case, index) or "")
        metadata = [json.loads(b["text"]) for b in canonical_content[1:] if b["type"] == "text"]
        versions = [item["image_version"] for item in metadata if item.get("status") == "available"]
        assert len(images) == len(versions)
        paragraphs = article["paragraphs"]
        script = self.case["script"]
        citations = []
        if paragraphs and not script.get("image_only"):
            for paragraph in paragraphs[:len(FIXTURES["texts"][self.case["source"]["text"]])]:
                citations.append([dict(kind="paragraph", source_version_sha256=payload["source_version_sha256"],
                    paragraph_id=paragraph["id"], start=paragraph["start"], end=paragraph["end"], quote=paragraph["text"])])
        if not citations:
            citations = [[]]
        for number, version in enumerate(versions):
            slot = number // 15
            while len(citations) <= slot:
                citations.append([])
            citations[slot].append(dict(kind="image", source_version_sha256=payload["source_version_sha256"], **version))
        claims = [dict(id=f"c{number + 1}", kind="assertion", subject_ids=[f"s{number + 1}"],
            text=f"Synthetic source claim {number + 1}.", evidence=refs) for number, refs in enumerate(citations) if refs]
        return dict(schema_version=2, article_id=article["article_id"], source_version_sha256=payload["source_version_sha256"],
            kinds=script["kinds"], named_subjects=[dict(id=f"s{i + 1}", name=f"Synthetic subject {i + 1}") for i in range(len(citations))],
            claims=claims, coverage=dict(paragraph_ids=[p["id"] for p in paragraphs],
                image_ref_ids=[v["ref_id"] for v in versions], gaps=[g for g in payload["gaps"] if g != "provider_page_not_verified"]))

    def comparison(self, payload):
        script = self.case["script"]
        dossiers = {d["article_id"]: d for d in payload["dossiers"]}
        targets = {t["target_key"] if t["level"] == "stock" else t["level"] + ":" + t["target_key"]: t
                   for t in payload["context"]["targets"]}
        event = payload["context"].get("event")
        event_id = event["event_id"] if event else None
        relations, negatives = [], []
        for row in (*script["relations"], *script.get("negative_stock_decisions", [])):
            if row["target"] not in targets or aid(row["article"], self.case) not in dossiers:
                continue
            dossier = dossiers[aid(row["article"], self.case)]
            claim = next(c for c in dossier["claims"] if c["id"] == row["claim"])
            contextual = row["relationship"] in {"background", "incidental", "unrelated"}
            relation = dict(article_id=dossier["article_id"], target=targets[row["target"]],
                relationship=row["relationship"], event_id=None if contextual else event_id,
                role=row["role"], subtype=row["subtype"], reason="Scripted source-supported relationship.",
                keypoints=["Synthetic evidence."], subject_claim_ids=[claim["id"]],
                role_claim_ids=[] if contextual or row["role"] is None else [claim["id"]], contradiction_claim_ids=[],
                counterclaim_assessments=[], evidence=claim["evidence"])
            if row in script.get("negative_stock_decisions", []):
                negatives.append({key: value for key, value in relation.items() if key not in {"relationship", "keypoints"}})
            else:
                relations.append(relation)
        choice = None
        if event_id and "selected" in script:
            choice = dict(event_id=event_id, selected_article_id=aid(script["selected"], self.case) if script["selected"] is not None else None, alternatives=[
                dict(article_id=article, assessment=script["assessments"][index],
                    reason="Scripted comparison of retained evidence.", counterclaim_assessments=[],
                    evidence=dossier["claims"][0]["evidence"]) for index, (article, dossier) in enumerate(dossiers.items())])
        refs = {(r['article_id'], r['target']['target_key'], None) for r in (*relations, *negatives)}
        if choice:
            refs.update((r['article_id'], None, choice['event_id']) for r in choice['alternatives'])
        assessments = [dict(article_id=a, target_key=t, event_id=e, gap_id=g['gap_id'],
            impact='non_material', reason='The cited fixture source independently supports this outcome.')
            for a, t, e in sorted(refs, key=str) for g in payload['dossier_gaps']
            if g['article_id'] == a and g['assessment_required']]
        return dict(schema_version=5, gap_assessments=assessments,
            input_claim_inventory=[dict(article_id=a, claim_ids=[c["id"] for c in d["claims"]],
                status="provided", source="host_input")
            for a, d in dossiers.items()], relations=relations, negative_stock_decisions=negatives, event_choice=choice)


def pairing(tmp_path, channel):
    folder = tmp_path / "route"
    folder.mkdir()
    index = {"openai_api": 0, "anthropic_api": 1, "chatgpt": 2, "claude": 3}[channel]
    ctx = context(folder, CHANNELS[index])
    if channel == "chatgpt":
        from tests.test_sa_article_review_chatgpt import Tokens
        ctx["token_store"] = Tokens()
        record = ctx["token_store"].record
        ctx["admission_records"][0]["pairing"]["auth_revision"] = digest([
            "local:1", "chatgpt_oauth", {k: v for k, v in record.metadata.items() if k != "id_token"}, "pro"])
    if channel == "claude":
        from tests.test_sa_article_review_claude import Tokens
        ctx["token_store"] = Tokens()
        ctx["admission_records"][0]["limits"]["max_budget_usd"] = 20.0
    return resolve_review_route(**ctx), ctx


def adapter(channel, scripted, monkeypatch, *, prepared_only=False):
    from src.auth_drivers import subscription_structured_output as facade
    def forbidden(*args, **kwargs):
        pytest.fail("ambient credentials, real provider/runtime or fallback invoked")
    monkeypatch.setattr(facade, "get_token_store", forbidden)
    monkeypatch.setattr(facade, "_openai_client", forbidden)
    monkeypatch.setattr(facade, "_claude_transport", forbidden)
    if channel in {"openai_api", "chatgpt"}:
        from openai import omit
        from tests.test_sa_article_review_openai_api import FakeClient as APIFakeClient, response
        from tests.test_sa_article_review_chatgpt import FakeClient as SIWCFakeClient
        fake = (SIWCFakeClient if channel == "chatgpt" else APIFakeClient)(None)
        async def respond():
            body = {k: v for k, v in fake.calls[-1][1]["body"].items() if v is not omit}
            assert body["tools"] == []
            if channel == "openai_api":
                assert body["truncation"] == "disabled" and body["stream"] is False
            else:
                assert body["stream"] is True and body["store"] is False
                assert not {"truncation", "background", "max_output_tokens"}.intersection(body)
            return response(scripted.reply(body["input"][0]["content"],
                schema=body["text"]["format"]["schema"]))
        fake.action = respond
        if channel == "openai_api":
            from src.auth_drivers.article_review_openai_api import OpenAIReviewTransport
            return OpenAIReviewTransport(client=fake, test_only=True)
        from src.auth_drivers.article_review_chatgpt import ChatGPTReviewTransport
        from src.auth_drivers import chatgpt_oauth_login as login
        monkeypatch.setattr(login, "_refresh_token_grant", forbidden)
        return ChatGPTReviewTransport(transport=fake, test_only=True)
    if channel == "anthropic_api":
        from tests.test_sa_article_review_anthropic_api import FakeClient, response
        from src.auth_drivers.article_review_anthropic_api import AnthropicReviewTransport
        fake = FakeClient(None)
        async def respond():
            body = fake.calls[-1][1]["body"]
            assert [tool["name"] for tool in body["tools"]] == ["emit_article_review"]
            return response(scripted.reply(body["messages"][0]["content"],
                schema=body["tools"][0]["input_schema"]))
        fake.action = respond
        return AnthropicReviewTransport(client=fake, test_only=True)
    from src.auth_drivers import claude_agent_sdk_runtime as runtime
    from src.auth_drivers import article_review_claude as claude_adapter
    from src.auth_drivers.article_review_claude import ClaudeReviewTransport
    from tests.test_sa_article_review_claude import reply, serialized
    monkeypatch.setattr(facade, "require_reviewed_claude_agent_runtime", forbidden)
    monkeypatch.setattr(claude_adapter, "_claude_query", forbidden)
    if not prepared_only:
        transport = ClaudeReviewTransport(transport=forbidden, test_only=True)
        run = transport.run
        async def record_block(**kwargs):
            try:
                return await run(**kwargs)
            except ValueError as exc:
                scripted.blocked.append(str(exc))
                raise
        monkeypatch.setattr(transport, "run", record_block)
        return transport
    # Explicit hypothetical control-gate override, never executable/live evidence.
    monkeypatch.setattr(runtime, "REVIEW_SUPPORTED_PARAMETERS", frozenset({"effort", "max_output_tokens", "max_budget_usd"}))
    monkeypatch.setattr(runtime, "require_review_controls", lambda controls: None)
    monkeypatch.setattr(facade, "require_reviewed_claude_agent_runtime", lambda: SimpleNamespace(cli_path=Path("/synthetic/claude")))
    class FakeClaude:
        _process = None
        def __call__(self, **kwargs):
            return self
        async def close(self):
            pass
        async def query(self, **kwargs):
            lines = await serialized(kwargs["prompt"])
            assert len(lines) == 1
            for message in reply(scripted.reply(lines[0]["message"]["content"],
                    schema=kwargs["options"].output_format["schema"])):
                yield message
    fake = FakeClaude()
    monkeypatch.setattr(claude_adapter, "_claude_query", fake.query)
    return ClaudeReviewTransport(transport=fake, test_only=True)


@contextmanager
def workflow(tmp_path, monkeypatch, case, channel, *, prepared_only=False):
    stock_symbols = [target for target in case["targets"] if ":" not in target]
    weight, remainder = divmod(100, len(stock_symbols))
    holding_rows = tuple(pick(70 + index, symbol, "2026-10-15", weight=str(weight + (index < remainder)))
        for index, symbol in enumerate(stock_symbols))
    conn, projection = create_review_case(tmp_path / "capture.db", candidate_count=case["source"]["candidates"],
        symbol=case["symbol"], holding_rows=holding_rows)
    deploy_v14(conn)
    conn.execute("BEGIN IMMEDIATE")
    bind_review_identity(conn, profile_id=PROFILE, source_store_id=SOURCE, approval=approval())
    bodies = {}
    for index in range(case["source"]["candidates"]):
        body = source_body(case, index)
        bodies[aid(index, case)] = body
        capture = dict(schema_version=1, extractor_version=2, links=dict(observed=0, retained=0),
            images=dict(observed=case["source"]["images_each"], retained=case["source"]["images_each"]), unsupported_embeds=0)
        conn.execute("UPDATE sa_articles SET article_id=?,url=?,title=?,list_ticker=?,detail_ticker=?,article_type=?,body_markdown=?,body_capture_json=? WHERE article_id=?",
            (aid(index, case), f"https://seekingalpha.com/alpha-picks/articles/{aid(index, case)}-fixture",
             case["source"]["title"], case["source"]["ticker"], case["source"]["ticker"], case["source"]["article_type"],
             body, encode_capture(body, capture) if body is not None else None, aid(index)))
    conn.commit()
    store = ReviewStore(tmp_path / "capture.db", ReviewAssets(tmp_path / "assets" / PROFILE, PROFILE))
    targets = {}
    for name in case["targets"]:
        if ":" in name:
            level, key = name.split(":", 1)
            targets[name] = ResearchTarget(level=level, target_key=key)
        else:
            pid = next(pid for pid, value in projection.periods.items() if value["security_key"] == name)
            targets[name] = ResearchTarget(level="stock", target_key=name, identity_id=name, period_id=pid)
    event = EventKey(lineage_id=70, period_id=targets[case["symbol"]].period_id, role="entry", event_anchor_date="2026-10-15")
    scope = ReviewScope(mode=case["scope"], event_keys=(event,) if case["scope"] == "events" else (),
        article_ids=tuple(bodies) if case["scope"] == "articles" else (), targets=tuple(targets.values()))
    route, ctx = pairing(tmp_path, channel)
    raster = RasterTransport(case)
    scripted = ScriptedReplies(case, raster, channel)
    transport = adapter(channel, scripted, monkeypatch, prepared_only=prepared_only)
    scripted.delivery.bind(transport, monkeypatch)
    image_observations = []
    async def images(article, **kwargs):
        prepared = prepare_article_images(article, transport=raster, decoder=RasterDecoder(), **kwargs)
        image_observations.append(dict(article_id=article.article_id,
            threads=[thread.name for thread in threading.enumerate()],
            failures=[image.failure_code for image in prepared.images], fetches=list(raster.calls)))
        return prepared
    executor = ReviewExecutor(store, assets=store.assets, image_preparer=images, transport=transport, clock=lambda: AT, test_only=True)
    basis = ClaudePriceBasis(provider="anthropic", model="claude-sonnet-5-5", source="synthetic:no-live-prices", as_of=date(2026, 10, 22),
        method="synthetic complete minimum rates", input_usd_per_million_tokens_min=1.0, output_usd_per_million_tokens_min=1.0) if channel == "claude" else None
    service = http.ReviewApplication(store=store, binding=store.identity, route_loader=lambda: route,
        executor=executor, clock=lambda: AT, claude_price_basis=basis,
        grants=(http.ReviewGrant(token=HEADERS["x-arkscope-token"], actor="operator", application=True,
            can_write=True, can_spend=True, origins=(HEADERS["origin"],)),))
    app = FastAPI()
    app.state.sa_article_review = service
    app.include_router(http.router)
    try:
        yield SimpleNamespace(conn=conn, store=store, app=app, service=service, scope=scope, route=route,
            basis=basis, targets=targets, scripted=scripted, raster=raster, ctx=ctx,
            image_observations=image_observations)
    finally:
        conn.close()


def unchanged_domains(w):
    tables = ("sa_alpha_picks", "sa_pick_lineages", "sa_holding_periods", "sa_holding_period_members", "sa_article_comments")
    rows = {name: [tuple(row) for row in w.conn.execute(f"SELECT * FROM {name} ORDER BY rowid")] for name in tables}
    rows["provider"] = [tuple(row) for row in w.conn.execute("SELECT article_id,title,list_ticker,detail_ticker,article_type,body_markdown,body_capture_json FROM sa_articles ORDER BY article_id")]
    with sqlite3.connect(w.ctx["credential_store"].db_path) as conn:
        rows["profile"] = list(conn.iterdump())
    return rows


def execute_http(w, case, *, readback=True):
    async def run():
        async with AsyncClient(transport=ASGITransport(app=w.app), base_url="http://testserver") as client:
            try:
                state = await execute_http_async(w, client)
                if readback:
                    await assert_stored_readback(w, client)
                return state
            finally:
                await w.service.close()
    return asyncio.run(run())


async def execute_http_async(w, client):
    before = unchanged_domains(w)
    result = await client.post("/sa/article-review/preflight", headers=HEADERS,
        json=dict(request_id="workflow-preview", scope=w.scope.model_dump(mode="json")))
    assert result.status_code == 200, result.text
    assert not w.scripted.trace and not w.raster.calls and unchanged_domains(w) == before
    pre = result.json()
    chosen = policy(max_calls=64, max_input_bytes=32_000_000,
        claude_price_basis=w.basis.model_dump(mode="json") if w.basis else None,
        correction_enabled=bool(w.scope.link_ids), selected_link_ids=[int(value) for value in w.scope.link_ids],
        before_images=pre["before_images"])
    body = dict(request_id="workflow-start", preflight_id=pre["preflight_id"], policy=chosen.model_dump(mode="json"))
    start = await client.post("/sa/article-review/batches", headers=HEADERS, json=body)
    assert start.status_code == 200, start.text
    bid = start.json()["batch_id"]
    w.batch_id = bid
    # Functional workflow budget, not the transport timeout or a latency assertion.
    # Long multi-article fixtures also run in the full parallel regression suite.
    state = await asyncio.wait_for(asyncio.shield(w.service.tasks[bid]), timeout=120)
    assert not w.scripted.errors, w.scripted.errors
    assert not state["running"], state
    result = await client.get(f"/sa/article-review/batches/{bid}", headers=HEADERS)
    assert result.status_code == 200 and len(result.content) <= 8000, result.text
    assert result.json()["status"] == "ok", result.text
    assert result.json()["execution"]["state"] == state["state"]
    trace = list(w.scripted.trace)
    assert (await client.post("/sa/article-review/batches", headers=HEADERS, json=body)).json()["batch_id"] == bid
    assert w.scripted.trace == trace and unchanged_domains(w) == before
    return state


async def assert_stored_readback(w, client):
    before = list(w.conn.iterdump())
    trace, fetches = list(w.scripted.trace), list(w.raster.calls)
    decisions = set()
    for target in w.targets.values():
        for section in ("stock_analysis", "recent_background", "incidental"):
            page = read_article_research(w.store.db_path, target=target, section=section, limit=20,
                assets=w.store.assets)
            assert page["status"] == "ok", page
            assert len(json.dumps(page, ensure_ascii=False).encode()) <= 8000
            for row in page["rows"]:
                assert row["source"] == "llm" and not row["human_protected"]
                assert row["published_at"] and row["source_version_sha256"]
                assert row["reason"] and row["keypoints"]
                decisions.add(row["evidence_ref"]["decision_id"])
    for decision in decisions:
        offset, snapshot, rows = 0, None, []
        while offset is not None:
            params = dict(offset=offset, limit=1)
            if snapshot:
                params["snapshot_id"] = snapshot
            response = await client.get(f"/sa/article-review/decisions/{decision}/evidence", headers=HEADERS, params=params)
            assert response.status_code == 200 and len(response.content) <= 8000, response.text
            page = response.json()
            assert page["status"] == "ok", page
            snapshot = page["snapshot_id"]
            rows.extend(page["rows"])
            offset = page["pagination"]["next_offset"]
        assert rows, "an applied scripted decision must retain queryable source evidence"
    assert list(w.conn.iterdump()) == before
    assert w.scripted.trace == trace and w.raster.calls == fetches


def test_image_publication_failure_keeps_real_owner_queries_and_other_batches_usable(tmp_path, monkeypatch, private_config):
    from src.sa.article_review_assets import ReviewAssetError
    case = deepcopy(next(c for c in CASES if c["id"] == "provider_all_supported_analysis"))
    case["source"]["images_each"] = 1
    with workflow(tmp_path, monkeypatch, case, "openai_api") as w:
        accept = ReviewAssets._accept_publication_binding
        uncertain = []
        def lost_receipt(owner, value, digest, *, deadline):
            if not uncertain:
                uncertain.append((owner, digest))
                raise ReviewAssetError("review_publication_deadline")
            return accept(owner, value, digest, deadline=deadline)
        monkeypatch.setattr(ReviewAssets, "_accept_publication_binding", lost_receipt)

        async def exercise():
            async with AsyncClient(transport=ASGITransport(app=w.app), base_url="http://testserver") as client:
                try:
                    first = await execute_http_async(w, client)
                    first_bid = w.batch_id
                    assert first["state"] == "interrupted" and not first["running"]
                    assert first["errors"]["dossier:a000"] == "review_publication_deadline"
                    assert not w.scripted.trace and len(w.raster.calls) == 1
                    assert not w.conn.execute("SELECT 1 FROM sa_article_review_refs WHERE digest=?",
                                              (uncertain[0][1],)).fetchone()
                    page = await client.get(f"/sa/article-review/batches/{first_bid}", headers=HEADERS,
                                            params={"view": "articles"})
                    assert page.json()["status"] == "ok"
                    assert page.json()["rows"][0]["reason_code"] == "review_publication_deadline"
                    assert page.json()["execution"]["progress"]["preparation_pending"] == 1
                    units = await client.get(f"/sa/article-review/batches/{first_bid}", headers=HEADERS,
                                             params={"view": "units", "limit": 1})
                    assert units.json()["execution"]["progress"]["preparation_pending"] == 1
                    listing = await client.get("/sa/article-review/batches", headers=HEADERS)
                    assert listing.status_code == 200
                    assert await w.service.executor.run(first_bid) == first
                    assert len(w.raster.calls) == 1 and not w.scripted.trace

                    pre = await client.post("/sa/article-review/preflight", headers=HEADERS,
                        json=dict(request_id="independent-preview", scope=w.scope.model_dump(mode="json")))
                    assert pre.status_code == 200, pre.text
                    other = await client.post("/sa/article-review/batches", headers=HEADERS,
                        json=dict(request_id="independent-start", preflight_id=pre.json()["preflight_id"],
                                  policy=policy(mode="suggest_only").model_dump(mode="json")))
                    assert other.status_code == 200, other.text
                    other_bid = other.json()["batch_id"]
                    assert other_bid != first_bid
                    completed = await asyncio.wait_for(w.service.tasks[other_bid], 30)
                    assert completed["state"] == "completed", completed
                    await assert_stored_readback(w, client)
                    trace = len(w.scripted.trace)
                    resumed = await client.post(f"/sa/article-review/batches/{first_bid}/resume", headers=HEADERS,
                        json=dict(request_id="image-resume"))
                    assert resumed.status_code == 200, resumed.text
                    done = await asyncio.wait_for(w.service.tasks[first_bid], 30)
                    assert done["state"] == "completed", done
                    await assert_stored_readback(w, client)
                    restored = await client.get(f"/sa/article-review/batches/{first_bid}", headers=HEADERS)
                    assert restored.json()["execution"]["progress"]["preparation_pending"] == 0
                    assert w.scripted.trace[trace:] == [], "reuse both completed stages without another provider call"
                    assert done["usage"]["calls"] == 0
                    comparisons = {key: step for key, step in done["steps"].items()
                                   if key.startswith("comparison:")}
                    assert comparisons
                    for key, step in comparisons.items():
                        previous = completed["steps"][key]
                        assert step["reuse"]["source_output_sha256"] == previous["output_sha256"]
                        assert step["batch_id"] != previous["batch_id"]
                        unit = w.store.get_unit(step["batch_id"], step["unit_id"])
                        frozen = json.loads(w.store.assets.read_blob(unit["input_sha256"]))
                        assert frozen["parent_batch_id"] == first_bid, "reuse must retain this batch's authority"
                    assert len(w.raster.calls) == 2
                    with pytest.raises(ReviewAssetError, match="^review_owner_unusable$"):
                        uncertain[0][0].put_blob(b"retired publisher must remain unusable")
                finally:
                    await w.service.close()
        asyncio.run(exercise())


def assert_outcome(w, case, state):
    expected = case["expected"]
    if "candidate_count" in expected:
        from src.sa.article_review_batches import load_batch_input
        from src.sa.article_review_evidence import FrozenReviewInput
        packet = FrozenReviewInput.model_validate_json(json.dumps(load_batch_input(w.store, w.batch_id)["preflight"]["packet"]))
        assert len(packet.events) == 1
        event = packet.events[0]
        assert event.candidate_count == expected["candidate_count"]
        assert len(event.candidate_article_ids) == w.scope.candidate_limit
        assert not event.coverage.complete and event.coverage.gaps == ("candidate_overflow",)
    indices = {aid(index, case): index for index in range(case["source"]["candidates"])}
    if "stage_a_images" in expected:
        observed = [sum(failure is None for failure in item["failures"]) for item in w.image_observations]
        threads = [item["threads"] for item in w.image_observations]
        assert observed == expected["stage_a_images"], f"image preparation: {observed}; threads: {threads}"
    stock = sorted([indices[row["article_id"]], row["symbol_key"], row["role"]] for row in w.conn.execute(
        "SELECT l.*,p.symbol_key FROM sa_pick_article_links l JOIN sa_pick_lineages p USING(lineage_id) WHERE l.revoked_at IS NULL"))
    backgrounds = sorted([indices[row["article_id"]], row["level"], row["target_key"], row["tier"]]
        for row in w.conn.execute("SELECT * FROM sa_article_background_relations WHERE revoked_at IS NULL"))
    assert stock == sorted(expected["stock"]), (state, w.image_observations)
    assert backgrounds == sorted(expected["background"]), state
    assert w.conn.execute("SELECT COUNT(*) FROM sa_article_link_provenance").fetchone()[0] == len(stock)
    assert all(row[0] == "auto" for row in w.conn.execute("SELECT link_source FROM sa_pick_article_links WHERE revoked_at IS NULL"))
    for symbol, index in expected["focus"].items():
        read = read_holding_period(w.store.db_path, w.targets[symbol].period_id)
        assert read["period"]["focus_article_id"] == (None if index is None else aid(index, case))
    for symbol, index in expected.get("latest_analysis", {}).items():
        read = read_holding_period(w.store.db_path, w.targets[symbol].period_id)
        assert read["period"]["focus_articles"]["latest_analysis"] == aid(index, case)
    for stage, key in (("dossier", "stage_a_images"), ("comparison", "stage_b_images")):
        if key in expected:
            assert [len(trace["images"]) for trace in w.scripted.trace if trace["stage"] == stage] == expected[key], state
    if "provider_calls" in expected:
        assert len(w.scripted.trace) == expected["provider_calls"], state
    if "comparison_failure" in expected:
        assert [error for key, error in state["errors"].items()
                if key.startswith("comparison:")] == [expected["comparison_failure"]]
        payload = next(t["payload"] for t in w.scripted.trace if t["stage"] == "comparison")
        assert any(not d["coverage"]["retained_complete"] for d in payload["dossiers"])
        assert any(g["assessment_required"] for g in payload["dossier_gaps"])
    if case["id"] == "multi_company_recap":
        comparisons = [trace["payload"] for trace in w.scripted.trace if trace["stage"] == "comparison"]
        assert [[target["target_key"] for target in payload["context"]["targets"]]
                for payload in comparisons] == [[target] for target in case["targets"]]
        assert all([dossier["article_id"] for dossier in payload["dossiers"]] == [aid(0, case)]
                   for payload in comparisons)
    if "image_fetches" in expected:
        assert len(w.raster.calls) == expected["image_fetches"]
    if expected.get("incomplete"):
        assert not stock and not backgrounds
        assert "review_uncertain_dispatch" not in state["errors"].values(), state
    else:
        assert state["state"] == "completed", state
    if expected.get("decisive_evidence"):
        for trace in w.scripted.trace:
            if trace["stage"] == "comparison":
                assert all(ref["kind"] == "image" for dossier in trace["payload"]["dossiers"]
                    for claim in dossier["claims"] for ref in claim["evidence"])
    if case["id"] == "title_word_all_market_only":
        assert w.scope.event_keys == ()
        assert "all" not in source_body(case, 0).lower().split()
    assert w.conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert not w.conn.execute("PRAGMA foreign_key_check").fetchall()


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
@pytest.mark.parametrize("channel", ["openai_api", "chatgpt", "anthropic_api"])
def test_full_review_contract_across_normal_fake_pairings(tmp_path, monkeypatch, private_config, case, channel):
    with workflow(tmp_path, monkeypatch, case, channel) as w:
        assert_outcome(w, case, execute_http(w, case))


@pytest.mark.parametrize("case", CASES, ids=lambda case: case["id"])
def test_claude_prepared_only_scripted_workflow_not_runtime_admission(tmp_path, monkeypatch, private_config, case):
    with workflow(tmp_path, monkeypatch, case, "claude", prepared_only=True) as w:
        assert_outcome(w, case, execute_http(w, case))


def test_late_rate_notice_preserves_batch_answers_accounting_and_resume(tmp_path, monkeypatch, private_config):
    from claude_agent_sdk import RateLimitEvent, RateLimitInfo, ResultMessage
    from src.auth_drivers import article_review_claude as adapter_module

    case = next(case for case in CASES if case["id"] == "untickered_supported_analysis")
    with workflow(tmp_path, monkeypatch, case, "claude", prepared_only=True) as w:
        original_query = adapter_module._claude_query
        async def query(**kwargs):
            async for message in original_query(**kwargs):
                if isinstance(message, ResultMessage):
                    yield RateLimitEvent(rate_limit_info=RateLimitInfo(status="allowed_warning",
                        rate_limit_type="seven_day_overage_included", overage_status="rejected"),
                        uuid="fixture", session_id=message.session_id)
                yield message
        monkeypatch.setattr(adapter_module, "_claude_query", query)
        async def scenario():
            async with AsyncClient(transport=ASGITransport(app=w.app), base_url="http://testserver") as client:
                try:
                    state = await execute_http_async(w, client)
                    assert state["state"] == "completed" and state["usage"]["unknown_calls"] == 0
                    assert state["usage"]["calls"] == 2
                    assert state["usage"]["input_tokens"] == 246 and state["usage"]["output_tokens"] == 90
                    assert state["usage"]["cost_usd"] == 15.0
                    await assert_stored_readback(w, client)
                    trace = list(w.scripted.trace)
                    resumed = await client.post(f"/sa/article-review/batches/{w.batch_id}/resume", headers=HEADERS,
                        json=dict(request_id="notice-resume", acknowledge_uncertain_dispatch=False))
                    assert resumed.status_code == 200, resumed.text
                    state = await asyncio.wait_for(asyncio.shield(w.service.tasks[w.batch_id]), 30)
                    assert state["state"] == "completed" and w.scripted.trace == trace
                    assert state["usage"]["calls"] == 2 and state["usage"]["output_tokens"] == 90
                finally:
                    await w.service.close()
        asyncio.run(scenario())


def test_normal_claude_http_workflow_remains_blocked(tmp_path, monkeypatch, private_config):
    case = CASES[0]
    with workflow(tmp_path, monkeypatch, case, "claude") as w:
        state = execute_http(w, case)
        assert not w.scripted.trace, "normal Claude gate must remain closed before provider dispatch"
        assert w.scripted.blocked == ["review_controls_unsupported"]
        assert not w.conn.execute("SELECT 1 FROM sa_pick_article_links").fetchall()
        assert not w.conn.execute("SELECT 1 FROM sa_article_background_relations").fetchall()
        assert state["state"] != "completed"


def correction_case(symbol, article_id):
    case = deepcopy(next(case for case in CASES if case["id"] == "provider_all_supported_analysis"))
    case.update(id=f"scripted_negative_{symbol}", symbol=symbol, targets=[symbol, "OTHER"], scope="events")
    case["source"].update(text="market", ticker=symbol, title="Synthetic selected association correction",
        article_ids=[article_id])
    case["script"] = dict(kinds=["market_sector_commentary"], selected=None, assessments=["not_supported"], relations=[dict(
        article=0, target="OTHER", relationship="unrelated", role=None, subtype=None, claim="c1")], negative_stock_decisions=[dict(
        article=0, target=symbol, relationship="substantive_update", role="entry", subtype="entry", claim="c1")])
    return case


def forbid_inference(w, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("frozen promotion, sync or restore attempted provider/image acquisition")
    monkeypatch.setattr(w.service.executor.transport, "run", forbidden)
    monkeypatch.setattr(w.service.executor, "image_preparer", forbidden)
    monkeypatch.setattr(w.raster, "fetch", forbidden)
    monkeypatch.setattr(w.scripted, "reply", forbidden)


def promote_http(w, target, instance):
    from src.sa.article_review_promotion import seal_audit
    from tests.test_sa_article_review_promotion import audited, target_assets
    manifest, audit, approval = audited((w.conn, w.store), w.batch_id, instance)
    sealed = seal_audit(manifest=manifest, audit=audit, approval=approval)
    store = ReviewStore(Path(target.execute("PRAGMA database_list").fetchone()[2]), target_assets(target))
    executor = ReviewExecutor(store, assets=store.assets, image_preparer=w.service.executor.image_preparer,
        transport=w.service.executor.transport, clock=lambda: AT, test_only=True)
    service = http.ReviewApplication(store=store, binding=store.identity, route_loader=w.service.route_loader,
        executor=executor, clock=lambda: AT, grants=w.service.grants,
        promotions={"workflow-seal": sealed})
    app = FastAPI()
    app.state.sa_article_review = service
    app.include_router(http.router)
    async def run():
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            response = await client.post("/sa/article-review/promotions/workflow-seal/apply", headers=HEADERS,
                json=dict(request_id=approval.approval_id))
            assert response.status_code == 200, response.text
            first = response.json()
            replay = await client.post("/sa/article-review/promotions/workflow-seal/apply", headers=HEADERS,
                json=dict(request_id=approval.approval_id))
            assert replay.status_code == 200 and replay.json() == first
            return first["receipts"]
    return store, asyncio.run(run())


def checkpoint_restore(store, profile_path, tmp_path):
    from src.sa.article_review_backup import (
        BackupAuthorization, RestoreAuthorization, create_review_checkpoint, restore_review_checkpoint,
    )
    destination = tmp_path / "checkpoint"
    authorization = BackupAuthorization(operation="create_review_checkpoint", approved=True, actor="operator",
        **store.identity.model_dump(), capture_db_path=str(store.db_path), profile_db_path=str(profile_path),
        destination=str(destination))
    checkpoint = create_review_checkpoint(store=store, profile_db_path=profile_path, destination=destination,
        now=AT, authorization=authorization)
    assert checkpoint.status == "sealed"
    assert hashlib.sha256(checkpoint.manifest_path.read_bytes()).hexdigest() == checkpoint.manifest_sha256
    destinations = dict(destination_db=tmp_path / "restored" / "capture.db",
        destination_profile_db=tmp_path / "restored" / "profile.db", destination_asset_base=tmp_path / "restored" / "assets")
    restore_auth = RestoreAuthorization(operation="restore_review_checkpoint", approved=True, actor="operator",
        **store.identity.model_dump(), manifest_path=str(checkpoint.manifest_path),
        expected_manifest_sha256=checkpoint.manifest_sha256,
        **{key: str(value) for key, value in destinations.items()})
    result = restore_review_checkpoint(manifest_path=checkpoint.manifest_path, expected_profile_id=PROFILE,
        authorization=restore_auth, **destinations)
    restored = ReviewStore(Path(result["db_path"]), ReviewAssets(Path(result["asset_root"]), PROFILE))
    assert restored.identity.profile_id == store.identity.profile_id
    assert restored.identity.source_store_id == store.identity.source_store_id
    assert restored.identity.target_instance_id != store.identity.target_instance_id
    with pytest.raises(ValueError, match="identity_mismatch"):
        restored._match(store.identity)
    with sqlite3.connect(profile_path) as source, sqlite3.connect(result["profile_db_path"]) as copied:
        assert list(source.iterdump()) == list(copied.iterdump())
    return restored


def assert_negative_correction(conn, store, target, article_id, wrong, legitimate):
    active = [tuple(row) for row in conn.execute(
        "SELECT link_id,article_id,link_source FROM sa_pick_article_links WHERE revoked_at IS NULL ORDER BY link_id")]
    assert active == [(legitimate, article_id, "user")]
    assert conn.execute("SELECT revoked_at FROM sa_pick_article_links WHERE link_id=?", (wrong,)).fetchone()[0]
    suppression = conn.execute("SELECT * FROM sa_article_review_suppressions WHERE released_at IS NULL").fetchone()
    assert suppression["article_id"] == article_id and suppression["identity_id"] == target.identity_id
    assert suppression["blocks_stock_promotion"] == 1 and len(suppression["source_version_sha256"]) == 64
    assert read_holding_period(store.db_path, target.period_id)["period"]["focus_article_id"] is None
    from src.sa.holding_link_maintenance import read_link_maintenance
    assert read_link_maintenance(conn, target.period_id)["pending_review_count"] == 0
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    assert not conn.execute("PRAGMA foreign_key_check").fetchall()


def assert_scoped_correction_receipts(receipts, scope, symbol, wrong):
    units = {target.target_key: key.event_id for target in scope.targets
             for key in scope.event_keys if key.period_id == target.period_id}
    assert len(receipts) == len(units) == 2
    by_unit = {receipt["unit_id"]: receipt for receipt in receipts}
    assert set(by_unit) == set(units.values())
    correction, untouched = by_unit[units[symbol]], by_unit[units["OTHER"]]
    assert correction["status"] == "applied"
    assert correction["revoked_stock_link_ids"] == [wrong]
    assert [(row["table"], row["key"]) for row in correction["before"]] == [
        ("sa_pick_article_links", str(wrong))]
    assert correction["stock_link_ids"] == correction["background_relation_ids"] == []
    assert correction["revoked_background_relation_ids"] == []
    assert untouched["status"] == untouched["reason"] == "audit_only"
    for field in ("stock_link_ids", "background_relation_ids", "revoked_stock_link_ids",
                  "revoked_background_relation_ids", "before", "after"):
        assert untouched[field] == []
    assert untouched["focus"] == dict(schema_version=1, before=[], after=[], refresh_period_ids=[])
    assert len(correction["decision_ids"]) == len(untouched["decision_ids"]) == 1
    return correction


@pytest.mark.parametrize("symbol", ["QXAG", "QXAL", "QXAU"])
def test_correction_promotion_sync_restore_contract(tmp_path, monkeypatch, private_config, symbol):
    from src.sa.article_review_reader import read_review_evidence
    from src.sa.holding_link_maintenance import maintain_period_links
    from tests.sa_period_article_fixtures import link
    from tests.test_sa_article_review_maintenance import deterministic_apply
    from tests.test_sa_article_review_promotion import target_copy
    article_id = FIXTURES["later_workflow_oracles"]["selected_negative"][symbol]
    case = correction_case(symbol, article_id)
    with workflow(tmp_path, monkeypatch, case, "openai_api") as w:
        w.conn.execute("UPDATE sa_articles SET published_date='2026-10-15' WHERE article_id=?", (article_id,))
        wrong = link(w.conn, 70, article_id, "entry", "2026-10-15")
        legitimate = link(w.conn, 71, article_id, None, None, source="user",
                          period_id=w.targets["OTHER"].period_id)
        pending = {w.targets[symbol].period_id: dict(pending_review_count=1,
            pending_by_reason={"evidence_only": 1}, samples=[])}
        w.conn.execute("INSERT INTO sa_holding_link_maintenance(id,enabled_at,pending_json) VALUES(1,?,?)",
            (AT.isoformat(), json.dumps(pending)))
        w.conn.commit()
        other = EventKey(lineage_id=71, period_id=w.targets["OTHER"].period_id,
                         role="entry", event_anchor_date="2026-10-15")
        w.scope = w.scope.model_copy(update={"link_ids": (str(wrong),), "event_keys": (*w.scope.event_keys, other)})
        target, instance = target_copy((w.conn, w.store), tmp_path)
        try:
            state = execute_http(w, case, readback=False)
            assert state["state"] == "completed", state
            source_receipt = assert_scoped_correction_receipts(state["receipts"], w.scope, symbol, wrong)
            assert_negative_correction(w.conn, w.store, w.targets[symbol], article_id, wrong, legitimate)
            forbid_inference(w, monkeypatch)
            trace, fetches = list(w.scripted.trace), list(w.raster.calls)
            promoted, receipts = promote_http(w, target, instance)
            correction = assert_scoped_correction_receipts(receipts, w.scope, symbol, wrong)
            assert correction["stock_link_ids"] == source_receipt["stock_link_ids"] == []
            for conn, store in ((w.conn, w.store), (target, promoted)):
                for _ in range(2):
                    deterministic_apply(conn)
                    assert maintain_period_links(conn, at=AT.isoformat())["inserted"] == 0
                    assert_negative_correction(conn, store, w.targets[symbol], article_id, wrong, legitimate)
            decision = correction["decision_ids"][0]
            evidence = read_review_evidence(promoted.db_path, decision_id=decision, assets=promoted.assets)
            assert evidence["status"] == "ok" and evidence["rows"]
            restored = checkpoint_restore(promoted, Path(w.ctx["credential_store"].db_path), tmp_path)
            with restored._connection() as conn:
                assert_negative_correction(conn, restored, w.targets[symbol], article_id, wrong, legitimate)
            assert read_review_evidence(restored.db_path, decision_id=decision, assets=restored.assets) == evidence
            assert w.scripted.trace == trace and w.raster.calls == fetches
        finally:
            target.close()


def set_empty_focus_http(w, target):
    action = dict(kind="set_focus", focus_slot="entry_main", target=target.model_dump(mode="json"), article_id=None,
        role=None, subtype=None, event_id=None, selected_stock_link_ids=[],
        selected_background_relation_ids=[], selected_decision_ids=[],
        reason="Explicit synthetic empty focus", actor="operator")
    async def run():
        async with AsyncClient(transport=ASGITransport(app=w.app), base_url="http://testserver") as client:
            preview = await client.post("/sa/article-review/relationships/preview", headers=HEADERS,
                json=dict(request_id="human-focus-preview", action=action))
            assert preview.status_code == 200, preview.text
            response = await client.post("/sa/article-review/relationships/human", headers=HEADERS,
                json=dict(request_id="human-empty-focus", action=preview.json()["action"],
                    expected_before=preview.json()["before"]))
            assert response.status_code == 200, response.text
    asyncio.run(run())


def protected_history(conn):
    return {table: [tuple(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY rowid")]
        for table in ("sa_pick_article_links", "sa_pick_article_decisions", "sa_article_focus_overrides")}


def test_qxab_human_history_survives_blocked_review_sync_and_restore(tmp_path, monkeypatch, private_config):
    from src.sa.article_review_promotion import build_audit_manifest
    from tests.sa_period_article_fixtures import link
    from tests.test_sa_article_review_maintenance import deterministic_apply
    case = deepcopy(next(case for case in CASES if case["id"] == "untickered_supported_analysis"))
    case.update(id="scripted_QXAB_protected", symbol="QXAB", targets=["QXAB"])
    case["source"].update(article_ids=["9500121"], ticker="QXAB")
    case["script"]["relations"][0]["target"] = "QXAB"
    oracle = FIXTURES["later_workflow_oracles"]["human_protected"]
    with workflow(tmp_path, monkeypatch, case, "openai_api") as w:
        link(w.conn, 70, "9500121", "exit", "2026-10-15", source="user", link_id=oracle["revoked_link"])
        w.conn.execute("UPDATE sa_pick_article_links SET revoked_at=? WHERE link_id=?",
            (AT.isoformat(), oracle["revoked_link"]))
        link(w.conn, 70, "9500121", None, None, source="user", link_id=oracle["active_user_link"],
             period_id=w.targets["QXAB"].period_id)
        w.conn.execute("UPDATE sa_pick_article_links SET supersedes_link_id=? WHERE link_id=?",
            (oracle["revoked_link"], oracle["active_user_link"]))
        w.conn.execute("INSERT INTO sa_pick_article_decisions"
            "(lineage_id,article_id,role,event_anchor_date,decision,reason_code,decided_at) "
            "VALUES(70,'9500121','entry','2026-10-15','rejected','human',?)", (AT.isoformat(),))
        w.conn.commit()
        set_empty_focus_http(w, w.targets["QXAB"])
        protected = protected_history(w.conn)
        w.scope = w.scope.model_copy(update={"link_ids": (str(oracle["active_user_link"]),)})
        state = execute_http(w, case, readback=False)
        assert not state["receipts"] and "review_uncertain_dispatch" not in state["errors"].values(), state
        assert protected_history(w.conn) == protected
        assert read_holding_period(w.store.db_path, w.targets["QXAB"].period_id)["period"]["focus_article_id"] is None
        forbid_inference(w, monkeypatch)
        with pytest.raises(ValueError, match="^review_no_auditable_actions$"):
            build_audit_manifest(w.store, batch_id=w.batch_id)
        for _ in range(2):
            deterministic_apply(w.conn)
            assert protected_history(w.conn) == protected
        restored = checkpoint_restore(w.store, Path(w.ctx["credential_store"].db_path), tmp_path)
        with restored._connection() as conn:
            assert protected_history(conn) == protected
        assert read_holding_period(restored.db_path, w.targets["QXAB"].period_id)["period"]["focus_article_id"] is None


def acquisition_authority(store, profile_path, article_id):
    from src.sa.article_body_recovery import _read_inventory, _cohorts, _memberships
    from src.sa.article_acquisition_scope import read_article_scope_context, read_comment_scope_source, _writer_comment_authority
    articles, lineages, picks, links = _read_inventory(store.db_path)
    cohorts = _cohorts(lineages, picks, links)
    article = next(row for row in articles if row["article_id"] == article_id)
    members, _ = _memberships(article, cohorts, [row for row in links if row["article_id"] == article_id])
    context = read_article_scope_context(sa_db=store.db_path, profile_db=profile_path)
    assert context["status"] == "ok", context
    with store._connection() as conn:
        writer = read_comment_scope_source(conn, article_id)
        authority = _writer_comment_authority(conn, writer)
    return dict(members=members, cohorts=cohorts, context=context["articles"][article_id], writer=writer, authority=authority)


def research_surfaces(store, targets, case, monkeypatch):
    from src.api.dependencies import get_dal
    from src.api.routes.seeking_alpha import router
    from src.auth_drivers.claude_code_sdk_driver import build_ark_mcp_server
    from src.sa.article_acquisition_settings import ArticleAcquisitionSettings
    from src.sa.article_review_reader import read_review_evidence
    from src.tools.backends.sa_capture_backend import SACaptureBackend
    from src.tools.data_access import DataAccessLayer
    from src.tools.registry import create_default_registry
    from tests.test_freshness_tool_channels import invoke
    from tests.test_sec_research_tool_adapters import unwrap
    monkeypatch.setenv("ARKSCOPE_ARTICLE_REVIEW_DIR", str(store.assets.root.parent))
    monkeypatch.setattr("src.tools.sa_tools._is_sa_enabled", lambda: True)
    monkeypatch.setattr("src.sa.article_acquisition_settings.load_article_settings", lambda *args: ArticleAcquisitionSettings())
    dal = DataAccessLayer(base_path=store.db_path.parent, backend=SACaptureBackend(
        sa_db=str(store.db_path), market_db=str(store.db_path.parent / "unused-market.db")))
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_dal] = lambda: dal
    def forbidden(*args, **kwargs):
        pytest.fail("stored research HTTP attempted execution or acquisition")
    executor = ReviewExecutor(store, assets=store.assets, image_preparer=forbidden,
        transport=SimpleNamespace(run=forbidden), clock=lambda: AT, test_only=True)
    app.state.sa_article_review = http.ReviewApplication(store=store, binding=store.identity,
        route_loader=forbidden, executor=executor, clock=lambda: AT,
        grants=(http.ReviewGrant(token=HEADERS["x-arkscope-token"], actor="operator", application=True,
            can_write=False, can_spend=False, origins=(HEADERS["origin"],)),))
    app.include_router(http.router)
    _, exported = build_ark_mcp_server(registry=create_default_registry(), dal=dal, token="synthetic-offline")
    mcp = {tool.name: tool for tool in exported}
    name = "get_sa_article_research"
    async def run():
        pages, decisions = {}, set()
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client:
            for label, target in targets.items():
                for section in ("stock_analysis", "recent_background", "incidental"):
                    args = dict(target=target.model_dump(mode="json"), section=section, limit=5)
                    expected = read_article_research(store.db_path, target=target, section=section, assets=store.assets)
                    assert expected["status"] == "ok", expected
                    if section == "stock_analysis":
                        articles = [aid(row[0], case) for row in case["expected"]["stock"] if row[1] == label]
                    else:
                        tier = "background" if section == "recent_background" else "incidental"
                        articles = [aid(row[0], case) for row in case["expected"]["background"]
                            if row[1] == target.level and row[2] == target.target_key and row[3] == tier]
                    assert sorted(row["article_id"] for row in expected["rows"]) == sorted(articles)
                    for row in expected["rows"]:
                        assert row["source"] == "llm" and row["article_type"] == case["source"]["article_type"]
                        assert row["article_kinds"] == case["script"]["kinds"]
                        assert row["evidence_ref"] and row["source_version_sha256"] and row["reason"]
                        decisions.add(row["evidence_ref"]["decision_id"])
                    path = f"/sa/holding-periods/{target.period_id}/research" if target.level == "stock" else "/sa/research"
                    params = dict(section=section)
                    if target.level != "stock":
                        params.update(level=target.level, target_key=target.target_key)
                    response = await client.get(path, params=params)
                    assert response.status_code == 200 and len(response.content) <= 8000
                    assert response.json() == dal.get_sa_article_research(**args) == expected
                    for channel in ("openai", "chatgpt", "anthropic", "claude"):
                        encoded = await invoke(channel, name, args, dal)
                        assert len(encoded.encode()) <= 8000 and unwrap(encoded) == expected
                    envelope = await mcp[name].handler(args)
                    assert not envelope.get("isError", False)
                    assert len(json.dumps(envelope, ensure_ascii=True).encode()) <= 8000
                    assert unwrap(envelope["content"][0]["text"]) == expected
                    pages[(label, section)] = expected
            for decision in decisions:
                args = dict(decision_id=decision, limit=1)
                expected = read_review_evidence(store.db_path, assets=store.assets, **args)
                assert expected["status"] == "ok" and expected["rows"]
                response = await client.get(f"/sa/article-review/decisions/{decision}/evidence",
                    headers=HEADERS, params=dict(limit=1))
                assert response.status_code == 200 and len(response.content) <= 8000
                assert response.json() == expected
                envelope = await mcp["get_sa_article_review_evidence"].handler(args)
                assert not envelope.get("isError", False)
                assert len(json.dumps(envelope, ensure_ascii=True).encode()) <= 8000
                assert unwrap(envelope["content"][0]["text"]) == expected
        return pages
    with store._connection() as conn:
        before = list(conn.iterdump())
    pages = asyncio.run(run())
    with store._connection() as conn:
        assert list(conn.iterdump()) == before
    return pages


@pytest.mark.parametrize("scope", ["stock_peers", "market", "portfolio", "recap_context"])
def test_three_research_areas_do_not_expand_acquisition_authority(tmp_path, monkeypatch, private_config, scope):
    from src.profile_state import ProfileStateStore
    from src.sa_tracking_memberships import SaTrackingMembershipStore
    from tests.test_sa_article_acquisition_scope import accept
    from tests.test_sa_article_review_promotion import target_copy
    case = deepcopy(next(case for case in CASES if case["id"] == (
        "multi_company_recap" if scope in {"stock_peers", "recap_context"} else "title_word_all_market_only")))
    if scope == "stock_peers":
        case["id"] = "stock_action_with_peers"
        case["scope"] = "events"
        case["script"].update(selected=0, assessments=["supported"])
        case["script"]["relations"][0].update(role="entry", subtype="entry")
        case["expected"].update(stock=[[0, "QXAT", "entry"]], background=[], stage_b_images=[0], provider_calls=2)
        case["expected"]["focus"]["QXAT"] = 0
    if scope == "portfolio":
        case["targets"][1] = "portfolio:alpha_picks"
        case["script"]["relations"][1]["target"] = "portfolio:alpha_picks"
        case["expected"]["background"][0][1:3] = ["portfolio", "alpha_picks"]
    if scope == "recap_context":
        case["source"].update(article_ids=["2001"], ticker=None)
        case["script"]["relations"][0].update(relationship="background", role=None, subtype=None)
        case["expected"]["stock"] = []
        case["expected"]["latest_analysis"] = {}
        case["expected"]["background"].append([0, "stock", "QXAT", "background"])
        case["expected"]["focus"]["QXAT"] = None
    with workflow(tmp_path, monkeypatch, case, "openai_api") as w:
        if scope == "recap_context":
            w.conn.execute("UPDATE sa_articles SET published_date='2026-10-16'")
            w.conn.commit()
        profile = Path(w.ctx["credential_store"].db_path)
        ProfileStateStore(profile)
        monkeypatch.setenv("ARKSCOPE_PROFILE_DB", str(profile))
        with sqlite3.connect(profile) as conn:
            SaTrackingMembershipStore.install(conn)
        accept((w.store.db_path, profile, w.conn))
        article_id = aid(0, case)
        before = acquisition_authority(w.store, profile, article_id)
        target, instance = target_copy((w.conn, w.store), tmp_path)
        try:
            state = execute_http(w, case)
            assert_outcome(w, case, state)
            if scope == "stock_peers":
                comparisons = [t["payload"] for t in w.scripted.trace if t["stage"] == "comparison"]
                assert [[t["target_key"] for t in p["context"]["targets"]] for p in comparisons] == [["QXAT"]]
            forbid_inference(w, monkeypatch)
            trace, fetches = list(w.scripted.trace), list(w.raster.calls)
            source_pages = research_surfaces(w.store, w.targets, case, monkeypatch)
            promoted, receipts = promote_http(w, target, instance)
            assert receipts
            promoted_pages = research_surfaces(promoted, w.targets, case, monkeypatch)
            restored = checkpoint_restore(promoted, profile, tmp_path)
            restored_pages = research_surfaces(restored, w.targets, case, monkeypatch)
            for key, original in promoted_pages.items():
                copied = deepcopy(restored_pages[key])
                assert copied["snapshot_id"] != original["snapshot_id"]
                # Restored authority has a new instance; the logical read is unchanged.
                copied["snapshot_id"] = original["snapshot_id"]
                copied["source_ref"]["snapshot_id"] = original["source_ref"]["snapshot_id"]
                assert copied == original
            for key in source_pages:
                assert source_pages[key]["sections"] == promoted_pages[key]["sections"]
            for store in (w.store, promoted, restored):
                monkeypatch.setenv("ARKSCOPE_ARTICLE_REVIEW_DIR", str(store.assets.root.parent))
                authority = acquisition_authority(store, profile, article_id)
                accepted = {row["lineage_id"] for row in authority["members"] if row["basis"] == "accepted_link"}
                assert accepted == ({70} if scope == "stock_peers" else set())
                assert authority["writer"]["has_stock_association"] is (scope == "stock_peers")
                assert authority["authority"]["has_stock_association"] is (scope == "stock_peers")
                assert authority["context"]["lineage_ids"] == ([70] if scope == "stock_peers" else [])
                if scope != "stock_peers":
                    assert authority["members"] == before["members"]
                for index, label in enumerate(name for name in case["targets"] if ":" not in name):
                    if scope == "stock_peers" and index == 0:
                        continue
                    assert authority["cohorts"][70 + index] == before["cohorts"][70 + index]
                    assert read_holding_period(store.db_path, w.targets[label].period_id)["period"]["focus_article_id"] is None
                if scope == "recap_context":
                    assert_recap_day31_gate(store, profile, article_id, monkeypatch)
            assert w.scripted.trace == trace and w.raster.calls == fetches
        finally:
            target.close()


def assert_recap_day31_gate(store, profile, article_id, monkeypatch):
    from src import sa_native_host
    from src.sa import article_acquisition_scope as scope
    from src.tools.backends.sa_capture_backend import SACaptureBackend
    from src.tools.data_access import DataAccessLayer
    from tests.test_sa_comment_backfill_backend import recent_policy, comment
    clock = [datetime.fromisoformat("2026-11-16T04:59:59+00:00")]
    class FrozenDateTime(datetime):
        @classmethod
        def now(qxag, tz=None):
            return clock[0].astimezone(tz) if tz else clock[0].replace(tzinfo=None)
    with monkeypatch.context() as local:
        local.setenv("ARKSCOPE_PROFILE_DB", str(profile))
        local.setenv("ARKSCOPE_SA_DB", str(store.db_path))
        local.setattr(scope, "datetime", FrozenDateTime)
        local.setattr(sa_capture_store, "now_ts", lambda: clock[0].isoformat())
        before = sa_native_host._article_scope_decision(dict(article_id=article_id, operation="comments"))
        assert before["allowed"] and before["comment_acquisition_kind"] == "portfolio_article", json.dumps(before)
        assert before["required_comment_scan_scope"] == "recent"
        policy = recent_policy(reference_at="2026-11-16T04:59:59Z", cutoff_at="2026-10-17T04:59:59Z",
            older_count=0, deferred_historical_controls=0)
        authorization, reason = sa_native_host._comment_save_authority(dict(article_id=article_id,
            comment_scope_proof=before.get("comment_scope_proof"), comment_scan_policy=policy))
        assert reason is None
        with store._connection() as conn:
            assert scope.portfolio_comment_write_gate(conn, article_id, authorization, policy) == (None, True)
            comments = [tuple(row) for row in conn.execute("SELECT * FROM sa_article_comments")]
        clock[0] = datetime.fromisoformat("2026-11-16T05:00:00+00:00")
        expired = sa_native_host._article_scope_decision(dict(article_id=article_id, operation="comments"))
        assert not expired["allowed"] and expired["reason_code"] == "sa_portfolio_article_window_expired"
        dal = DataAccessLayer(base_path=store.db_path.parent, backend=SACaptureBackend(
            sa_db=str(store.db_path), market_db=str(store.db_path.parent / "unused-market.db")))
        result = dal.save_sa_comments_only(article_id, [comment("late-synthetic")], provider_comments_count=1,
            comment_scan_policy=policy, comment_scope_authorization=authorization)
        assert result["comment_scope_reason"] == "sa_portfolio_article_window_expired"
        with store._connection() as conn:
            assert [tuple(row) for row in conn.execute("SELECT * FROM sa_article_comments")] == comments
