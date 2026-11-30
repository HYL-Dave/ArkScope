"""Offline retained review adapters expose reads, never execution authority."""

import asyncio
import json

import pytest

from src.tools.backends.sa_capture_backend import SACaptureBackend
from src.tools.data_access import DataAccessLayer
from tests.test_freshness_tool_channels import invoke
from tests.test_sec_research_tool_adapters import unwrap
from tests.test_sa_article_review_readers import batch_case, private_config, make_research_case


TOOLS = {
    "get_sa_article_review": {"batch_id", "view", "offset", "limit", "snapshot_id"},
    "get_sa_article_review_evidence": {"decision_id", "offset", "limit", "text_offset", "text_limit", "snapshot_id"},
    "get_sa_article_research": {"target", "section", "q", "published_from", "published_to", "offset", "limit", "snapshot_id"},
}


@pytest.hookimpl(tryfirst=True)
def pytest_cmdline_main(config):
    """Opt-in baseline subprocess under the existing outer offline flock."""
    import os
    from pathlib import Path
    import subprocess
    import sys

    root = os.environ.get("ARKSCOPE_TASK19_SIDECAR_BASELINE")
    if not root:
        return None
    root = Path(root).resolve(strict=True)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    assert head == "76c3b9e35181b007c79527a7c373837bc8b61f09", "unexpected A/B baseline"
    args = list(config.invocation_params.args)
    plugin = args.index("tests.test_sa_article_review_tool_channels")
    assert args[plugin - 1] == "-p"
    del args[plugin - 1:plugin + 1]
    env = dict(os.environ)
    env.pop("ARKSCOPE_TASK19_SIDECAR_BASELINE")
    env.pop("ARKSCOPE_TASK19_SIDECAR_MUTANT", None)
    print("TASK19 A/B BASELINE", root, head, flush=True)
    return subprocess.run([sys.executable, str(root / "tests/offline_runner.py"), *args], cwd=root, env=env).returncode


def pytest_configure(config):
    """Opt-in, process-local mutation probes; load explicitly with pytest -p."""
    import hashlib
    import inspect
    import os
    import textwrap
    from src.tools import retained_read_results as retained

    name = os.environ.get("ARKSCOPE_TASK19_SIDECAR_MUTANT")
    if not name:
        return
    cases = {
        "byte-characters": (retained._reduce, 'len(payload.encode("utf-8"))', "len(payload)"),
        "failure-unbounded": (retained._bounded_failure, "if fits(failure):", "if True:"),
        "mcp-escapes": (retained._review_page_fits,
                        'return len(json.dumps(envelope, ensure_ascii=True).encode("utf-8")) <= MAX_ENVELOPE_BYTES', "return True"),
        "query-dropped": (SACaptureBackend.get_sa_article_research, "section=section, q=q,", "section=section, q=None,"),
        "nonstock-dropped": (SACaptureBackend.get_sa_article_research,
                             'if type(target) is not dict:', 'if type(target) is not dict or target.get("level") != "stock":'),
    }
    function, old, new = cases[name]
    source = textwrap.dedent(inspect.getsource(function))
    assert source.count(old) == 1, (name, "mutation anchor drift")
    source = source.replace(old, new)
    namespace = dict(function.__globals__)
    exec(compile(source, "<task19-sidecar-mutant:" + name + ">", "exec"), namespace)
    patch = pytest.MonkeyPatch()
    patch.setattr(function, "__code__", namespace[function.__name__].__code__)
    config._task19_sidecar_mutation = patch
    print("TASK19 PROCESS-LOCAL MUTANT", name, hashlib.sha256(source.encode()).hexdigest(), flush=True)


def pytest_unconfigure(config):
    patch = getattr(config, "_task19_sidecar_mutation", None)
    if patch is not None:
        patch.undo()


def test_review_tools_export_readonly_schemas_and_reducers():
    from src.agents.anthropic_agent.tools import get_anthropic_tools
    from src.agents.openai_agent.tools import create_openai_tools
    from src.agents.shared.subagent import SUBAGENT_REGISTRY
    from src.auth_drivers.chatgpt_oauth_driver import OpenAIChatGPTOAuthDriver, _RESEARCH_READONLY_TOOLS as chatgpt
    from src.auth_drivers.claude_code_sdk_driver import build_ark_mcp_server, _RESEARCH_READONLY_TOOLS as claude
    from src.tools.registry import create_default_registry
    from src.tools.result_policy import PUBLIC_JSON
    from src.tools.retained_read_results import RETAINED_READ_TOOLS

    registry = create_default_registry()
    assert set(TOOLS) <= {t.name for t in registry.list_all()}
    assert set(TOOLS) <= chatgpt == claude
    assert len(chatgpt) == 31
    assert set(TOOLS) <= RETAINED_READ_TOOLS
    forbidden = {"start_sa_article_review", "apply_sa_article_review", "cancel_sa_article_review",
                 "resume_sa_article_review", "get_sa_article_review_start"}
    assert not forbidden & {t.name for t in registry.list_all()}
    for name in ("deep_researcher", "data_summarizer"):
        assert set(TOOLS) <= set(SUBAGENT_REGISTRY[name].tool_names)
        assert not forbidden & set(SUBAGENT_REGISTRY[name].tool_names)
    native = {t.name.removeprefix("tool_"): t.params_json_schema for t in create_openai_tools(object())}
    anthropic = {t["name"]: t["input_schema"] for t in get_anthropic_tools()}
    exported = {t["function"]["name"]: t["function"]["parameters"] for t in registry.to_openai_schema()}
    chatgpt_schemas = {t["name"]: t["parameters"] for t in OpenAIChatGPTOAuthDriver(registry=registry, dal=object())._build_tools()}
    _, sdk_tools = build_ark_mcp_server(registry=registry, dal=object(), token="offline-placeholder")
    mcp = {t.name: t.input_schema for t in sdk_tools}
    for name, parameters in TOOLS.items():
        assert registry.get(name).result_policy == PUBLIC_JSON
        for schemas in (native, anthropic, exported, chatgpt_schemas, mcp):
            assert name in schemas
            schema = schemas[name]
            assert set(schema["properties"]) == parameters
            assert schema["properties"]["offset"]["type"] == "integer"
            assert "limit" not in schema.get("required", []) or schemas is native
        assert next(p.default for p in registry.get(name).parameters if p.name == "limit") == (
            2 if name.endswith("evidence") else 5)
        if name.endswith("research"):
            assert exported[name]["properties"]["target"]["type"] == "object"
            assert exported[name]["properties"]["section"]["enum"] == ["stock_analysis", "recent_background", "incidental"]
        if name == "get_sa_article_review":
            assert exported[name]["properties"]["view"]["enum"] == ["units", "articles", "decisions", "exceptions"]


def test_review_schema_includes_frozen_article_coverage():
    from src.tools.registry import create_default_registry

    tool = create_default_registry().get("get_sa_article_review")
    assert next(p.enum for p in tool.parameters if p.name == "view") == ["units", "articles", "decisions", "exceptions"]


@pytest.mark.parametrize("target", [
    {"level": "stock", "target_key": "QXAT"},
    {"level": "stock", "target_key": "QXAT", "identity_id": True},
    {"level": "stock", "target_key": "QXAT", "identity_id": "QXAT", "period_id": 4},
    {"level": "market", "target_key": "us", "identity_id": "QXAT"},
    {"level": "portfolio", "target_key": "mine", "ticker": "QXAT"},
    {"level": "sector", "target_key": "tech", "schema_version": "1"},
    "QXAT", ["QXAT"], None,
])
def test_research_target_is_strict_before_storage(tmp_path, target):
    dal = DataAccessLayer(backend=SACaptureBackend(sa_db=str(tmp_path / "missing.db"),
                                                 market_db=str(tmp_path / "market.db")))
    assert hasattr(dal, "get_sa_article_research")
    result = dal.get_sa_article_research(target)
    assert result["error_code"] == "sa_article_research_target_invalid"
    assert result["status"] == "unavailable" and result["retrieval"] == "stored"
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("name,args", [
    ("get_sa_article_review", {"batch_id": "fixture-batch"}),
    ("get_sa_article_review_evidence", {"decision_id": "fixture-decision"}),
    ("get_sa_article_research", {"target": {"level": "market", "target_key": "us"}}),
])
@pytest.mark.parametrize("channel", ["openai", "anthropic", "chatgpt", "claude"])
def test_disabled_review_tools_are_stored_failures_without_dal_access(monkeypatch, channel, name, args):
    from src.tools import sa_tools
    from src.tools.registry import create_default_registry

    assert create_default_registry().get(name) is not None
    monkeypatch.setattr(sa_tools, "_is_sa_enabled", lambda: False)
    result = unwrap(asyncio.run(invoke(channel, name, args, object())))
    assert result == {"status": "unavailable", "provider": "seeking_alpha",
                      "retrieval": "stored", "error_code": "sa_disabled"}


@pytest.fixture
def channel_case(batch_case, monkeypatch, request):
    from src.sa.article_review_evidence import ResearchTarget
    from src.sa.article_review_assets import ReviewAssets
    from src.sa.article_review_executor import ReviewExecutor
    from src.sa.article_acquisition_settings import ArticleAcquisitionSettings

    scope = getattr(request, "param", "period")
    if scope in {"sector", "portfolio", "market"}:
        selected = ResearchTarget(level=scope, target_key="explicit-target")
        kinds = {"a000": "unrelated", "a001": "background", "a002": "incidental"}
    elif scope == "identity":
        selected = batch_case[3].targets[0].model_copy(update={"period_id": None})
        kinds = {"a000": "background", "a001": "background", "a002": "incidental"}
    else:
        selected, kinds = None, None
    if scope.startswith("wide-"):
        kind = {"stock_analysis": "substantive_update", "recent_background": "background", "incidental": "incidental"}[scope[5:]]
        kinds = {"a000": kind, "a001": kind, "a002": kind}
    conn, store, target, bid, fake = make_research_case(batch_case, monkeypatch, target=selected, kinds=kinds,
                                                     multiple_actions=scope == "wide-stock_analysis")
    if scope.startswith("wide-"):
        conn.execute("UPDATE sa_articles SET title=?", ("\u5e02\u5834\U0001f4c8" * 90 + '\\"\n' * 20,))
        conn.commit()
    if scope == "large-single":
        conn.execute("UPDATE sa_articles SET title=? WHERE article_id='a000'",
            ("\u5e02\u5834\U0001f4c8" * 1000 + '\\"\n' * 100,))
        conn.commit()
    if scope == "protected":
        from src.sa.article_review_reader import read_article_research
        from tests.test_sa_article_relationship_owner import human
        row = read_article_research(store.db_path, target=target)["rows"][0]
        human((conn, store, target), "accept_proposal", stock=(row["link_id"],),
              decision_ids=(row["evidence_ref"]["decision_id"],))
    monkeypatch.setattr("src.tools.sa_tools._is_sa_enabled", lambda: True)
    monkeypatch.setattr("src.sa.article_acquisition_settings.load_article_settings", lambda *a: ArticleAcquisitionSettings())
    def forbidden(*args, **kwargs):
        raise AssertionError("stored channel attempted acquisition, execution or write")
    monkeypatch.setattr(ReviewAssets, "put_blob", forbidden)
    monkeypatch.setattr(ReviewExecutor, "run", forbidden)
    monkeypatch.setattr("src.sa.article_review_transport.run_review_transport", forbidden)
    monkeypatch.setattr("src.sa.article_review_images.prepare_article_images", forbidden)
    monkeypatch.setattr("src.sa.article_relationship_owner.apply_review_unit", forbidden)
    monkeypatch.setattr(SACaptureBackend, "_sa_conn", forbidden)
    before, calls = list(conn.iterdump()), list(fake.calls)
    dal = DataAccessLayer(backend=SACaptureBackend(sa_db=str(store.db_path),
                                                 market_db=str(store.db_path.parent / "market.db")))
    yield conn, store, target, bid, dal
    assert list(conn.iterdump()) == before
    assert fake.calls == calls


@pytest.mark.parametrize("channel", ["openai", "anthropic", "chatgpt", "claude"])
def test_four_channels_share_research_review_and_evidence_pages(channel_case, channel):
    from src.sa.article_review_reader import read_article_research, read_review, read_review_evidence

    _, store, target, bid, dal = channel_case
    def call(name, args):
        payload = asyncio.run(invoke(channel, name, args, dal))
        assert len(payload.encode("utf-8")) <= 8000
        return unwrap(payload)
    for section, aid in (("stock_analysis", "a000"), ("recent_background", "a001"), ("incidental", "a002")):
        day = "2026-10-15" if section == "stock_analysis" else "2026-11-01"
        args = dict(target=target.model_dump(mode="json"), section=section, limit=1,
                    q="Revenue evidence", published_from=day, published_to=day)
        first = call("get_sa_article_research", args)
        assert first == read_article_research(store.db_path, **{**args, "target": target})
        assert first["status"] == "ok" and first["retrieval"] == "stored"
        assert [r["article_id"] for r in first["rows"]] == [aid]
        row = first["rows"][0]
        assert row["source"] == "llm" and row["human_protected"] is False
        assert row["scope"] == "period" and row["reason"] and row["keypoints"]
        assert row["published_at"] == day and row["precision"] == "date"
        assert row["source_version_sha256"] and row["evidence_ref"]["decision_id"]
        continuation = {**args, "offset": 1, "snapshot_id": first["snapshot_id"]}
        last = call("get_sa_article_research", continuation)
        assert last == read_article_research(store.db_path, **continuation)
        assert last["snapshot_id"] == first["snapshot_id"] and not last["rows"]
        assert call("get_sa_article_research", {**args, "q": "never-cited-in-fixture"})["rows"] == []
        assert call("get_sa_article_research", {**args, "published_to": "2026-10-14", "published_from": None})["rows"] == []
    review = call("get_sa_article_review", dict(batch_id=bid, limit=1))
    assert review == read_review(store.db_path, batch_id=bid, limit=1)
    assert review["pagination"]["total"] == 3
    later = call("get_sa_article_review", dict(batch_id=bid, limit=1, offset=1, snapshot_id=review["snapshot_id"]))
    assert later["rows"][0]["unit_id"] != review["rows"][0]["unit_id"]
    assert call("get_sa_article_review", dict(batch_id=bid, view="exceptions"))["rows"] == []
    articles = call("get_sa_article_review", dict(batch_id=bid, view="articles", limit=1))
    assert articles == read_review(store.db_path, batch_id=bid, view="articles", limit=1)
    assert articles["pagination"]["total"] == 3
    decisions = call("get_sa_article_review", dict(batch_id=bid, view="decisions", limit=1))
    did = decisions["rows"][0]["decision_id"]
    first = call("get_sa_article_review_evidence", dict(decision_id=did, limit=1, text_limit=100))
    assert first == read_review_evidence(store.db_path, decision_id=did, limit=1, text_limit=100)
    assert first["rows"][0]["kind"] == "paragraph"
    pieces, current = [], first
    while True:
        row = current["rows"][0]
        pieces.append(row["text"])
        next_offset = row["text_pagination"]["next_offset"]
        if next_offset is None:
            break
        current = call("get_sa_article_review_evidence", dict(decision_id=did, limit=1, text_limit=100,
            text_offset=next_offset, snapshot_id=first["snapshot_id"]))
    assert "".join(pieces) == "QXAT revenue and valuation support the investment thesis. " * 12 + "\n"
    image = call("get_sa_article_review_evidence", dict(decision_id=did, offset=1, limit=1, snapshot_id=first["snapshot_id"]))
    assert image["rows"][0]["kind"] == "image"
    assert image["rows"][0]["asset_ref"]["digest"] == image["rows"][0]["decoded_pixel_sha256"]
    assert str(store.assets.root) not in json.dumps(image) and "base64" not in json.dumps(image)


def test_actual_local_claude_mcp_handler_matches_stored_reader(channel_case):
    from src.auth_drivers.claude_code_sdk_driver import build_ark_mcp_server
    from src.sa.article_review_reader import read_article_research, read_review, read_review_evidence
    from src.tools.registry import create_default_registry

    _, store, target, bid, dal = channel_case
    _, exported = build_ark_mcp_server(registry=create_default_registry(), dal=dal, token="offline-placeholder")
    tools = {tool.name: tool for tool in exported}
    queries = [("get_sa_article_review", dict(batch_id=bid, view="decisions", limit=1), read_review)]
    queries += [("get_sa_article_research", dict(target=target.model_dump(mode="json"), section=section), read_article_research)
                for section in ("stock_analysis", "recent_background", "incidental")]
    did = read_article_research(store.db_path, target=target)["rows"][0]["evidence_ref"]["decision_id"]
    queries.append(("get_sa_article_review_evidence", dict(decision_id=did, limit=1, text_limit=50), read_review_evidence))
    for name, args, reader in queries:
        envelope = asyncio.run(tools[name].handler(args))
        assert envelope.get("isError", False) is False
        for ascii_only in (False, True):
            assert len(json.dumps(envelope, ensure_ascii=ascii_only).encode("utf-8")) <= 8000
        assert unwrap(envelope["content"][0]["text"]) == reader(store.db_path, **args)


def test_dal_accepts_validated_research_target_without_ticker_inference(channel_case):
    from src.sa.article_review_reader import read_article_research

    _, store, target, _, dal = channel_case
    assert dal.get_sa_article_research(target) == read_article_research(store.db_path, target=target)


def test_legacy_stock_lists_remain_separate_from_contextual_sections(channel_case):
    from src.sa.holding_period_reader import read_holding_period

    _, store, target, _, dal = channel_case
    period = read_holding_period(store.db_path, target.period_id, view="articles")
    assert period["status"] == "ok"
    assert [r["article_id"] for r in period["rows"]] == ["a000"]
    assert period["period"]["article_count"] == 1
    assert set(period["research_sections"]) == {"stock_analysis", "recent_background", "incidental"}
    assert all(descriptor["count"] == 1 for descriptor in period["research_sections"].values())
    pick = dal.get_sa_pick_detail("QXAT", "2026-10-15")
    assert pick["articles"]["research_sections"] == period["research_sections"]
    assert len(pick["articles"]["entry"]) == 1
    assert pick["articles"]["update"]["total"] == 0


@pytest.mark.parametrize("channel_case", ["sector", "portfolio", "market"], indirect=True)
@pytest.mark.parametrize("channel", ["openai", "anthropic", "chatgpt", "claude"])
def test_four_channels_keep_nonstock_and_unrelated_scopes_distinct(channel_case, channel):
    _, _, target, bid, dal = channel_case
    query = dict(target=target.model_dump(mode="json"), section="incidental", q="Revenue evidence")
    page = unwrap(asyncio.run(invoke(channel, "get_sa_article_research", query, dal)))
    assert page["status"] == "ok" and [r["article_id"] for r in page["rows"]] == ["a002"]
    assert page["rows"][0]["scope"] == target.level
    assert page["sections"]["stock_analysis"]["count"] == 0
    assert page["target"]["identity_id"] is None and page["target"]["period_id"] is None
    wrong = {**query, "target": {"level": target.level, "target_key": "other-target"}}
    assert unwrap(asyncio.run(invoke(channel, "get_sa_article_research", wrong, dal)))["rows"] == []
    decisions = unwrap(asyncio.run(invoke(channel, "get_sa_article_review", dict(batch_id=bid, view="decisions", limit=1), dal)))
    assert decisions["status"] == "ok"
    all_relations = []
    while True:
        all_relations += [r["relationship"] for row in decisions["rows"] for r in row["relations"]]
        offset = decisions["pagination"]["next_offset"]
        if offset is None:
            break
        decisions = unwrap(asyncio.run(invoke(channel, "get_sa_article_review", dict(batch_id=bid, view="decisions",
            limit=1, offset=offset, snapshot_id=decisions["snapshot_id"]), dal)))
    assert sorted(all_relations) == ["background", "incidental", "unrelated"]


@pytest.mark.parametrize("channel", ["openai", "anthropic", "chatgpt", "claude"])
@pytest.mark.parametrize("channel_case", ["protected", "identity"], indirect=True)
def test_four_channels_preserve_human_protection_and_identity_wide_scope(channel_case, channel):
    _, _, target, _, dal = channel_case
    period_id = target.period_id
    section = "stock_analysis" if period_id else "recent_background"
    page = unwrap(asyncio.run(invoke(channel, "get_sa_article_research", dict(
        target=target.model_dump(mode="json"), section=section, limit=1), dal)))
    assert page["status"] == "ok"
    row = page["rows"][0]
    assert row["source"] == "llm"
    if period_id:
        assert row["human_protected"] is True and row["scope"] == "period"
    else:
        assert row["scope"] == "identity" and row["target"]["period_id"] is None
        assert row["human_protected"] is False


@pytest.mark.parametrize("channel_case,section", [("wide-" + section, section)
    for section in ("stock_analysis", "recent_background", "incidental")], indirect=["channel_case"])
@pytest.mark.parametrize("channel", ["openai", "anthropic", "chatgpt", "claude", "mcp"])
def test_long_unicode_pages_recover_whole_rows_in_channels_and_actual_mcp(channel_case, section, channel, monkeypatch):
    from src.auth_drivers.claude_code_sdk_driver import build_ark_mcp_server
    from src.sa.article_review_reader import read_article_research
    from src.tools.registry import create_default_registry
    from src.tools import retained_read_results

    _, store, target, _, dal = channel_case
    name = "get_sa_article_research"
    complete = read_article_research(store.db_path, target=target, section=section)
    assert complete["status"] == "ok"
    # Keep the small row budget, but separately allow the required, unabridged
    # focus metadata. Production payload/envelope limits are not changed.
    focus_json = retained_read_results.canonical_json({"focus_periods": complete["focus_periods"]})
    envelope_budget = 8000 + len(json.dumps(focus_json, ensure_ascii=True).encode("utf-8"))
    monkeypatch.setattr("src.sa.article_review_reader._LIMIT", envelope_budget - 256)
    monkeypatch.setattr(retained_read_results, "MAX_ENVELOPE_BYTES", envelope_budget)
    for period in complete["focus_periods"]:
        for focused in period["articles"].values():
            if focused:
                assert focused["title"] == "\u5e02\u5834\U0001f4c8" * 90 + '\\"\n' * 20
                assert "title_excerpted" not in focused
    if channel == "mcp":
        _, exported = build_ark_mcp_server(registry=create_default_registry(), dal=dal, token="offline-placeholder")
        tool = next(t for t in exported if t.name == name)
    def call(args):
        if channel == "mcp":
            envelope = asyncio.run(tool.handler(args))
            assert envelope.get("isError", False) is False
            for ascii_only in (False, True):
                assert len(json.dumps(envelope, ensure_ascii=ascii_only).encode("utf-8")) <= envelope_budget
            payload = envelope["content"][0]["text"]
        else:
            payload = asyncio.run(invoke(channel, name, args, dal))
        assert len(payload.encode("utf-8")) <= envelope_budget
        result = unwrap(payload)
        assert result == read_article_research(store.db_path, **args)
        return result
    args = dict(target=target.model_dump(mode="json"), section=section)
    large = call({**args, "limit": 5})
    assert large["error_code"] == "sa_article_research_page_too_large"
    assert large["required_action"] == "retry_same_snapshot_with_smaller_page"
    assert large["snapshot_id"] and "rows" not in large
    seen, offset = [], 0
    while True:
        page = call({**args, "limit": 1, "offset": offset, "snapshot_id": large["snapshot_id"]})
        assert page["status"] == "ok" and page["snapshot_id"] == large["snapshot_id"]
        assert len(page["rows"]) == 1
        row = page["rows"][0]
        assert row["title"] == "\u5e02\u5834\U0001f4c8" * 90 + '\\"\n' * 20
        assert row["source"] == "llm" and row["reason"] and row["keypoints"] and row["evidence_ref"]
        seen.append(row["article_id"])
        offset = page["pagination"]["next_offset"]
        if offset is None:
            break
    assert sorted(seen) == ["a000", "a001", "a002"]


@pytest.mark.parametrize("channel_case", ["large-single"], indirect=True)
@pytest.mark.parametrize("channel", ["openai", "anthropic", "chatgpt", "claude", "mcp"])
def test_large_single_unicode_row_survives_all_model_channels(channel_case, channel):
    from src.auth_drivers.claude_code_sdk_driver import build_ark_mcp_server
    from src.sa.article_review_reader import read_article_research
    from src.tools.registry import create_default_registry
    from src.tools.retained_read_results import MAX_ENVELOPE_BYTES

    _, store, target, _, dal = channel_case
    name = "get_sa_article_research"
    args = dict(target=target.model_dump(mode="json"), section="stock_analysis", limit=1)
    if channel == "mcp":
        _, exported = build_ark_mcp_server(registry=create_default_registry(), dal=dal, token="offline-placeholder")
        envelope = asyncio.run(next(t for t in exported if t.name == name).handler(args))
        assert envelope.get("isError", False) is False
        assert 8000 < len(json.dumps(envelope, ensure_ascii=True).encode()) <= MAX_ENVELOPE_BYTES
        payload = envelope["content"][0]["text"]
    else:
        payload = asyncio.run(invoke(channel, name, args, dal))
    assert len(payload.encode()) > 8000
    page = unwrap(payload)
    assert page == read_article_research(store.db_path, **args)
    assert page["status"] == "ok" and len(page["rows"]) == 1
    assert page["rows"][0]["title"] == "\u5e02\u5834\U0001f4c8" * 1000 + '\\"\n' * 100
    assert page["rows"][0]["reason"] and page["rows"][0]["evidence_ref"]
    assert page["pagination"]["limit"] == 1 and page["pagination"]["next_offset"] is None
