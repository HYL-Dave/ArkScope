"""Stored research reads never acquire, infer, migrate, or repair evidence."""

import asyncio
import importlib
import json

import pytest

from src.sa.article_body_capture import encode_capture
from src.sa.article_review_evidence import ResearchTarget, ReviewScope
from src.sa.article_review_executor import ReviewExecutor, _change
from tests.test_sa_article_review_batches import batch_case, private_config, preview, start
from tests.test_sa_article_review_decisions import relation
from tests.test_sa_article_review_executor import FakeTransport
from tests.test_sa_article_review_dossiers import prepare
from tests.test_sa_article_review_store import AT


def api():
    assert importlib.util.find_spec("src.sa.article_review_reader"), "missing stored research reader"
    return importlib.import_module("src.sa.article_review_reader")


@pytest.fixture
def research_case(batch_case, monkeypatch):
    return make_research_case(batch_case, monkeypatch)


def make_research_case(batch_case, monkeypatch, *, target=None, kinds=None, selected_policy=None, multiple_actions=False):
    conn, store, _, original, _ = batch_case
    monkeypatch.setenv("ARKSCOPE_ARTICLE_REVIEW_DIR", str(store.assets.root.parent))
    body = ("QXAT revenue and valuation support the investment thesis. " * 12
            + "\n\n![Chart](https://static.seekingalpha.com/uploads/2026/10/19/chart.png)")
    capture = dict(schema_version=1, extractor_version=2, links=dict(observed=0, retained=0),
                   images=dict(observed=1, retained=1), unsupported_embeds=0)
    conn.execute("UPDATE sa_articles SET body_markdown=?,body_capture_json=?",
                 (body, encode_capture(body, capture)))
    conn.commit()
    target = target or original.targets[0]
    kinds = kinds or {"a000": "substantive_update", "a001": "background", "a002": "incidental"}
    event_bound = target.period_id and any(kind in {"primary_thesis", "substantive_update"} for kind in kinds.values())
    general = tuple(aid for aid, kind in kinds.items() if kind not in {"primary_thesis", "substantive_update"})
    if event_bound:
        # Keep background units independent of the event candidate window.
        conn.executemany("UPDATE sa_articles SET published_date='2026-11-01' WHERE article_id=?", [(aid,) for aid in general])
        conn.commit()
    scope = (original.model_copy(update={"targets": (target,), "article_ids": general}) if event_bound else
             ReviewScope(mode="articles", article_ids=("a000", "a001", "a002"), targets=(target,)))
    if multiple_actions:
        from tests.sa_article_review_fixtures import add_trim_observations
        from src.sa.article_review_evidence import EventKey
        days = ("2026-10-15", "2026-10-25", "2026-11-05")
        add_trim_observations(conn, lineage_id=70, dates=days[1:])
        conn.executemany("UPDATE sa_articles SET published_date=? WHERE article_id=?",
                         [(day, f"a{i:03}") for i, day in enumerate(days)])
        conn.commit()
        scope = scope.model_copy(update={"event_keys": tuple(EventKey(lineage_id=70, period_id=target.period_id,
            role="entry" if i == 0 else "update", event_anchor_date=day) for i, day in enumerate(days))})
    pre = preview(batch_case, scope)
    batch = start(batch_case, pre, selected_policy=selected_policy)

    class ThreeAreas(FakeTransport):
        async def run(self, **kwargs):
            reply = await super().run(**kwargs)
            if kwargs["request"]["stage"] == "comparison":
                raw = json.loads(reply.raw_json)
                context_event = json.loads(kwargs["request"]["content"][0]["text"])["context"].get("event")
                if not context_event:
                    raw["event_choice"] = None
                rows = []
                for item in raw["input_claim_inventory"]:
                    aid = item["article_id"]
                    kind = kinds[aid]
                    fields = ({name: raw["relations"][0][name] for name in ("role", "subtype", "event_id")}
                              if context_event and kind in {"primary_thesis", "substantive_update"} else {})
                    rows.append(relation(self.dossiers[aid], target, kind=kind, **fields))
                raw["relations"] = rows
                if context_event:
                    stock = {row["article_id"] for row in rows if row["role"] in {"entry", "update", "exit"}}
                    raw["event_choice"]["selected_article_id"] = min(stock)
                    for alternative in raw["event_choice"]["alternatives"]:
                        alternative["assessment"] = "supported" if alternative["article_id"] in stock else "not_supported"
                reply = reply.model_copy(update={"raw_json": json.dumps(raw)})
            if kwargs["request"].get("completion"):
                reply = reply.model_copy(update={"visible_output": reply.raw_json})
            return reply

    fake = ThreeAreas(batch_case, pre.packet)

    async def images(article, *, authorization, assets, now):
        value = prepare(article, assets).model_copy(update={"batch_id": authorization["batch_id"]})
        fake.images[article.article_id] = value
        return value

    executor = ReviewExecutor(store, assets=store.assets, image_preparer=images,
                              transport=fake, clock=lambda: AT, test_only=True)
    state = asyncio.run(executor.run(batch["batch_id"]))
    assert state["state"] == "completed", state
    assert bool(state["receipts"]) == (selected_policy is None or selected_policy.mode != "suggest_only")
    return conn, store, target, batch["batch_id"], fake


def test_three_research_sections_are_distinct_dated_and_readonly(research_case, monkeypatch):
    conn, store, target, _, fake = research_case
    before = list(conn.iterdump())
    calls = list(fake.calls)
    def forbidden(*args, **kwargs):
        raise AssertionError("stored read attempted acquisition or write")
    monkeypatch.setattr(store.assets, "put_blob", forbidden)
    monkeypatch.setattr("src.sa.article_review_transport.run_review_transport", forbidden)
    monkeypatch.setattr("src.sa.article_review_images.prepare_article_images", forbidden)
    for section, article in [("stock_analysis", "a000"), ("recent_background", "a001"), ("incidental", "a002")]:
        page = api().read_article_research(store.db_path, target=target, section=section)
        assert page["status"] == "ok", page
        assert [r["article_id"] for r in page["rows"]] == [article]
        assert set(page["sections"]) == {"stock_analysis", "recent_background", "incidental"}
        assert all(d["count"] == 1 for d in page["sections"].values())
        row = page["rows"][0]
        assert row["published_at"] and row["precision"] == "date"
        assert row["source"] == "llm" and not row["human_protected"]
        assert row["reason"] and row["keypoints"] and row["source_version_sha256"]
        assert row["evidence_ref"]["tool"] == "get_sa_article_review_evidence"
        assert row["scope"] == "period"
        assert len(json.dumps(page, ensure_ascii=False).encode()) <= 7744
    assert list(conn.iterdump()) == before and fake.calls == calls


def test_search_incidental_and_dates_do_not_manufacture_links(research_case):
    _, store, target, _, _ = research_case
    page = api().read_article_research(store.db_path, target=target, section="incidental", q="Revenue evidence")
    assert page["pagination"]["total"] == 1
    assert not api().read_article_research(store.db_path, target=target, section="stock_analysis", q="not in citations")["rows"]
    assert not api().read_article_research(store.db_path, target=target, section="incidental", published_from="2027-01-01")["rows"]
    identity = target.model_copy(update={"period_id": None})
    assert api().read_article_research(store.db_path, target=identity, section="recent_background")["rows"][0]["article_id"] == "a001"


@pytest.mark.parametrize("stale_article,stale_section,peer_section,peer_article", [
    ("a001", "recent_background", "incidental", "a002"),
    ("a002", "incidental", "recent_background", "a001"),
])
def test_stale_background_row_is_quarantined_without_hiding_peers(
        research_case, monkeypatch, stale_article, stale_section, peer_section, peer_article):
    conn, store, target, _, fake = research_case
    original = api().read_article_research(store.db_path, target=target, section=stale_section)["rows"][0]
    conn.execute("UPDATE sa_article_background_relations SET source_version_sha256=? WHERE article_id=?",
                 ("0" * 64, stale_article))
    conn.commit()
    before, calls = list(conn.iterdump()), list(fake.calls)
    evidence = api()._Evidence.evidence
    def no_stale_evidence(self, decision_id):
        assert decision_id != original["evidence_ref"]["decision_id"], "stale evidence was read"
        return evidence(self, decision_id)
    monkeypatch.setattr(api()._Evidence, "evidence", no_stale_evidence)
    page = api().read_article_research(store.db_path, target=target, section=stale_section)
    assert page["status"] == "ok", page
    assert all(descriptor["count"] == 1 for descriptor in page["sections"].values())
    row = page["rows"][0]
    assert row == dict(status="unavailable", reason_code="source_version_mismatch",
        relation_id=original["relation_id"], article_id=stale_article,
        title=original["title"], published_at=original["published_at"])
    assert api().read_article_research(store.db_path, target=target, section=stale_section,
                                      snapshot_id=page["snapshot_id"]) == page
    for section, article in [("stock_analysis", "a000"), (peer_section, peer_article)]:
        peer = api().read_article_research(store.db_path, target=target, section=section)
        assert peer["status"] == "ok" and peer["rows"][0]["article_id"] == article
        assert peer["rows"][0]["evidence_ref"] and peer["rows"][0]["source_version_sha256"]
    searched = api().read_article_research(store.db_path, target=target, section=stale_section, q=original["title"])
    assert searched["status"] == "ok" and searched["rows"] == [row]
    assert not api().read_article_research(store.db_path, target=target, section=stale_section,
                                          q="Revenue evidence")["rows"]
    assert not api().read_article_research(store.db_path, target=target, section=stale_section,
                                          published_from="2027-01-01")["rows"]
    assert list(conn.iterdump()) == before and fake.calls == calls
    assert len(json.dumps(page, ensure_ascii=False).encode()) <= 7744


@pytest.mark.parametrize("damage", ["output_hash", "revoked_decision", "stock_provenance"])
def test_stale_background_does_not_bypass_page_authority_guard(research_case, damage):
    conn, store, target, _, _ = research_case
    conn.execute("UPDATE sa_article_background_relations SET source_version_sha256=? WHERE article_id='a001'",
                 ("0" * 64,))
    if damage == "output_hash":
        conn.execute("UPDATE sa_article_review_decisions SET output_sha256=? WHERE decision_id="
                     "(SELECT model_decision_id FROM sa_article_background_relations WHERE article_id='a001')",
                     ("0" * 64,))
    elif damage == "revoked_decision":
        conn.execute("UPDATE sa_article_review_decisions SET revoked_at=? WHERE decision_id="
                     "(SELECT model_decision_id FROM sa_article_background_relations WHERE article_id='a001')",
                     (AT.isoformat(),))
    else:
        conn.execute("UPDATE sa_article_link_provenance SET model_decision_id="
                     "(SELECT model_decision_id FROM sa_article_background_relations WHERE article_id='a001')")
    conn.commit()
    page = api().read_article_research(store.db_path, target=target)
    assert page["status"] == "unavailable" and "rows" not in page
    assert page["error_code"] == "sa_article_research_evidence_unavailable"


def test_stale_background_preserves_valid_same_section_peer_and_pagination(batch_case, monkeypatch):
    conn, store, target, _, _ = make_research_case(batch_case, monkeypatch,
        kinds={"a000": "substantive_update", "a001": "background", "a002": "background"})
    conn.execute("UPDATE sa_article_background_relations SET source_version_sha256=? WHERE article_id='a001'",
                 ("0" * 64,))
    conn.commit()
    first = api().read_article_research(store.db_path, target=target, section="recent_background", limit=1)
    assert first["status"] == "ok" and first["pagination"]["total"] == 2
    second = api().read_article_research(store.db_path, target=target, section="recent_background", limit=1,
                                        offset=1, snapshot_id=first["snapshot_id"])
    assert second["status"] == "ok" and not second["pagination"]["has_more"]
    rows = {row["article_id"]: row for page in (first, second) for row in page["rows"]}
    assert rows["a001"]["status"] == "unavailable" and "evidence_ref" not in rows["a001"]
    assert rows["a002"]["status"] == "ok" and rows["a002"]["evidence_ref"]
    stock = api().read_article_research(store.db_path, target=target, section="stock_analysis")
    assert stock["status"] == "ok" and stock["rows"][0]["article_id"] == "a000"
    assert first["sections"]["stock_analysis"]["count"] == 1
    assert first["sections"]["recent_background"]["count"] == 2
    assert first["sections"]["incidental"]["count"] == 0
    assert api().period_research_descriptors(conn, target.period_id) == first["sections"]


@pytest.mark.parametrize("params", [{"offset": True}, {"offset": "1"}, {"offset": -1}, {"limit": 0},
    {"limit": 21}, {"q": "x" * 201}, {"published_from": "2026-13-01"}, {"section": "unrelated"},
    {"published_from": "2026-10-20", "published_to": "2026-10-01"}])
def test_research_parameters_are_not_coerced(research_case, params):
    _, store, target, _, _ = research_case
    page = api().read_article_research(store.db_path, target=target, **params)
    assert page["status"] == "unavailable" and "invalid" in page["error_code"]


def test_snapshots_change_for_relationships_not_execution_heartbeat(research_case):
    conn, store, target, bid, _ = research_case
    first = api().read_article_research(store.db_path, target=target, section="recent_background")
    _change(store, bid, AT, lambda state, _: state.update(reader_test_heartbeat=1))
    conn.execute("UPDATE sa_articles SET comments_count=99,updated_at='heartbeat'")
    conn.commit()
    assert api().read_article_research(store.db_path, target=target, section="recent_background")["snapshot_id"] == first["snapshot_id"]
    conn.execute("UPDATE sa_article_background_relations SET revoked_at=? WHERE article_id='a001'", (AT.isoformat(),))
    conn.commit()
    changed = api().read_article_research(store.db_path, target=target, section="recent_background", snapshot_id=first["snapshot_id"])
    assert changed["error_code"] == "sa_article_research_snapshot_changed"


def test_review_enumerates_expected_units_and_pages_stored_decisions(research_case):
    _, store, _, bid, _ = research_case
    first = api().read_review(store.db_path, batch_id=bid, limit=1)
    assert first["status"] == "ok" and first["pagination"]["total"] == 3, first
    assert first["execution"]["state"] == "completed"
    assert first["usage"]["input_tokens"] > 0
    second = api().read_review(store.db_path, batch_id=bid, limit=1, offset=1, snapshot_id=first["snapshot_id"])
    assert second["rows"][0]["unit_id"] != first["rows"][0]["unit_id"]
    assert api().read_review(store.db_path, batch_id=bid, offset=1)["error_code"] == "sa_article_review_snapshot_required"
    decisions = api().read_review(store.db_path, batch_id=bid, view="decisions")
    assert len(decisions["rows"]) == 3
    assert all(r["decision_id"] and r["evidence_ref"] for r in decisions["rows"])


def test_review_exposes_frozen_article_coverage_and_interruption_reason(research_case):
    _, store, _, bid, _ = research_case
    articles = api().read_review(store.db_path, batch_id=bid, view="articles", limit=1)
    assert articles["status"] == "ok" and articles["pagination"]["total"] == 3
    row = articles["rows"][0]
    assert row["article_id"] and row["title"] and row["body_coverage"] and "comment_gaps" in row
    _change(store, bid, AT, lambda s, _: s.update(state="interrupted", errors={"execution": "review_executor_cancelled"}))
    page = api().read_review(store.db_path, batch_id=bid)
    assert page["execution"]["reason_code"] == "review_executor_cancelled"
    assert all(r["article_ids"] for r in page["rows"])


def test_evidence_returns_frozen_paragraphs_and_local_image_versions(research_case):
    conn, store, target, _, _ = research_case
    row = api().read_article_research(store.db_path, target=target)["rows"][0]
    did = row["evidence_ref"]["decision_id"]
    first = api().read_review_evidence(store.db_path, decision_id=did, limit=1, text_limit=30)
    assert first["status"] == "ok", first
    assert first["rows"][0]["kind"] == "paragraph"
    para = first["rows"][0]
    assert len(para["text"]) == 30 and para["text_pagination"]["has_more"]
    later = api().read_review_evidence(store.db_path, decision_id=did, limit=1, text_offset=30,
                                     text_limit=30, snapshot_id=first["snapshot_id"])
    assert later["rows"][0]["text_pagination"]["offset"] == 30
    image = api().read_review_evidence(store.db_path, decision_id=did, offset=1, limit=1,
                                     snapshot_id=first["snapshot_id"])["rows"][0]
    assert image["kind"] == "image" and image["width"] > 0 and image["height"] > 0
    assert image["asset_ref"]["digest"] == image["decoded_pixel_sha256"]
    assert "base64" not in json.dumps(image) and str(store.assets.root) not in json.dumps(first)
    conn.execute("UPDATE sa_articles SET body_markdown='new unreviewed body'")
    conn.commit()
    full = api().read_review_evidence(store.db_path, decision_id=did, full=True, limit=2, snapshot_id=first["snapshot_id"])
    assert [r["kind"] for r in full["rows"]] == ["paragraph", "image"]
    assert full["rows"][0]["article_title"] and full["rows"][0]["text"].startswith(para["text"])
    assert "new unreviewed body" not in full["rows"][0]["text"]
    same = api().read_review_evidence(store.db_path, decision_id=did, limit=1, text_limit=30)
    assert same == first


def test_long_unicode_page_has_typed_recovery_and_preserves_snapshot(research_case, monkeypatch):
    monkeypatch.setattr(api(), "_LIMIT", 7744)
    conn, store, target, _, _ = research_case
    conn.execute("UPDATE sa_articles SET title=? WHERE article_id='a000'", ("\u5e02\u5834\u7814\u7a76" * 700,))
    conn.commit()
    page = api().read_article_research(store.db_path, target=target)
    assert page["error_code"] == "sa_article_research_page_too_large"
    assert len(json.dumps(page, ensure_ascii=False).encode()) < 8000 and page["snapshot_id"]


def test_reader_reserves_escaped_tool_envelope_before_any_channel(research_case, monkeypatch):
    from src.tools import retained_read_results
    monkeypatch.setattr(retained_read_results, "MAX_ENVELOPE_BYTES", 8000)
    conn, store, target, _, _ = research_case
    conn.execute("UPDATE sa_articles SET title=? WHERE article_id='a000'", ("\u7814" * 1100,))
    conn.commit()
    page = api().read_article_research(store.db_path, target=target)
    assert page["error_code"] == "sa_article_research_page_too_large"
    assert page["snapshot_id"]


def test_single_large_unicode_research_row_is_complete_and_readonly(research_case):
    conn, store, target, _, fake = research_case
    title = "\u5e02\u5834\U0001f4c8" * 1000 + '\\"\n' * 100
    conn.execute("UPDATE sa_articles SET title=? WHERE article_id='a000'", (title,))
    conn.commit()
    before, calls = list(conn.iterdump()), list(fake.calls)
    page = api().read_article_research(store.db_path, target=target, limit=1)
    assert page["status"] == "ok" and len(page["rows"]) == 1
    assert page["rows"][0]["title"] == title
    assert page["rows"][0]["evidence_ref"] and page["rows"][0]["source_version_sha256"]
    assert page["pagination"]["limit"] == page["pagination"]["total"] == 1
    assert not page["pagination"]["has_more"]
    assert len(json.dumps(page, ensure_ascii=False).encode()) > 8000
    assert list(conn.iterdump()) == before and fake.calls == calls


def test_missing_store_never_creates_or_migrates(tmp_path):
    path = tmp_path / "missing.db"
    page = api().read_review(path, batch_id="missing")
    assert page["status"] == "unavailable" and not path.exists()


@pytest.mark.parametrize("level,key", [("market", "US"), ("portfolio", "alpha_picks"), ("sector", "energy")])
def test_nonstock_targets_are_searchable_without_ticker_expansion(batch_case, monkeypatch, level, key):
    target = ResearchTarget(level=level, target_key=key)
    _, store, _, bid, _ = make_research_case(batch_case, monkeypatch, target=target,
        kinds={"a000": "unrelated", "a001": "background", "a002": "incidental"})
    page = api().read_article_research(store.db_path, target=target, section="recent_background")
    assert [r["article_id"] for r in page["rows"]] == ["a001"]
    assert page["rows"][0]["scope"] == level and page["sections"]["stock_analysis"]["count"] == 0
    assert not api().read_article_research(store.db_path,
        target=ResearchTarget(level=level, target_key="other"), section="recent_background")["rows"]
    decisions = api().read_review(store.db_path, batch_id=bid, view="decisions")
    assert any(r["relations"][0]["relationship"] == "unrelated" for r in decisions["rows"])


def test_identity_wide_background_is_not_claimed_as_period_specific(batch_case, monkeypatch):
    from src.sa.article_acquisition_scope import read_comment_scope_source
    period_target = batch_case[3].targets[0]
    identity_target = period_target.model_copy(update={"period_id": None})
    conn, store, _, _, _ = make_research_case(batch_case, monkeypatch, target=identity_target,
        kinds={"a000": "background", "a001": "background", "a002": "incidental"})
    before = read_comment_scope_source(conn, "a001")
    page = api().read_article_research(store.db_path, target=period_target, section="recent_background")
    assert len(page["rows"]) == 2
    assert all(r["scope"] == "identity" and r["target"]["period_id"] is None for r in page["rows"])
    assert read_comment_scope_source(conn, "a001") == before
    assert conn.execute("SELECT COUNT(*) FROM sa_pick_article_links").fetchone()[0] == 0


def test_human_accept_keeps_model_source_and_invalidates_snapshot(research_case):
    from tests.test_sa_article_relationship_owner import human
    conn, store, target, _, _ = research_case
    first = api().read_article_research(store.db_path, target=target)
    row = first["rows"][0]
    human((conn, store, target), "accept_proposal", stock=(row["link_id"],),
          decision_ids=(row["evidence_ref"]["decision_id"],))
    updated = api().read_article_research(store.db_path, target=target)
    assert updated["snapshot_id"] != first["snapshot_id"]
    assert updated["rows"][0]["source"] == "llm" and updated["rows"][0]["human_protected"]


def test_evidence_object_state_is_part_of_research_snapshot(research_case):
    conn, store, target, _, _ = research_case
    first = api().read_article_research(store.db_path, target=target)
    conn.execute("UPDATE sa_article_review_objects SET state='missing' WHERE kind='dossier'")
    conn.commit()
    result = api().read_article_research(store.db_path, target=target, snapshot_id=first["snapshot_id"])
    assert result["status"] == "unavailable"
    assert result["error_code"] in {"sa_article_research_snapshot_changed", "sa_article_research_evidence_unavailable"}


def test_missing_frozen_evidence_is_a_gap_not_a_live_body_fallback(research_case, monkeypatch):
    _, store, target, _, _ = research_case
    did = api().read_article_research(store.db_path, target=target)["rows"][0]["evidence_ref"]["decision_id"]
    def missing(self, digest):
        raise FileNotFoundError("synthetic private asset path must not leak")
    monkeypatch.setattr("src.sa.article_review_assets.ReviewAssets.read_blob", missing)
    gap = api().read_review_evidence(store.db_path, decision_id=did)
    assert gap["error_code"] == "sa_article_review_evidence_evidence_unavailable"
    assert "private asset" not in json.dumps(gap) and "rows" not in gap


def test_corrupt_pixels_cannot_be_reported_as_verified_local_evidence(research_case, monkeypatch):
    from src.sa.article_review_assets import ReviewAssets
    _, store, target, _, _ = research_case
    did = api().read_article_research(store.db_path, target=target)["rows"][0]["evidence_ref"]["decision_id"]
    first = api().read_review_evidence(store.db_path, decision_id=did)
    image = next(row for row in first["rows"] if row["kind"] == "image")
    original = ReviewAssets.read_blob
    def corrupt(self, digest):
        data = original(self, digest)
        return bytes([data[0] ^ 1]) + data[1:] if digest == image["decoded_pixel_sha256"] else data
    monkeypatch.setattr(ReviewAssets, "read_blob", corrupt)
    gap = api().read_review_evidence(store.db_path, decision_id=did)
    assert gap["error_code"] == "sa_article_review_evidence_evidence_unavailable"


def test_suggestions_have_queryable_evidence_without_relationship_writes(batch_case, monkeypatch):
    from tests.test_sa_article_review_batches import policy
    conn, store, _, bid, _ = make_research_case(batch_case, monkeypatch,
                                               selected_policy=policy(mode="suggest_only"))
    assert conn.execute("SELECT COUNT(*) FROM sa_pick_article_links").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM sa_article_background_relations").fetchone()[0] == 0
    rows = api().read_review(store.db_path, batch_id=bid, view="decisions")["rows"]
    assert len(rows) == 3
    for row in rows:
        assert api().read_review_evidence(store.db_path, decision_id=row["decision_id"], limit=1)["rows"]


def test_round_image_source_is_the_saved_raster_not_a_remote_url(batch_case, monkeypatch):
    import base64
    from io import BytesIO
    from PIL import Image
    from src.sa.article_review_completion_reader import read_completion
    from tests.test_sa_article_review_batches import policy
    _, store, _, bid, fake = make_research_case(batch_case, monkeypatch, selected_policy=policy(
        mode="suggest_only", completion={"version": "1", "max_repairs": 0}))
    rows = api().read_review(store.db_path, batch_id=bid, view="articles", workspace=True)["rows"]
    options = dict(batch_id=bid, unit_id=rows[0]["completion_ref"]["unit_id"], round=0, assets=store.assets)
    answer = read_completion(store.db_path, **options)
    assert answer["status"] == "ok", answer
    source = read_completion(store.db_path, **options, source_ref="i1", snapshot_id=answer["snapshot_id"])["source"]
    assert source["kind"] == "image" and source["article_id"] == rows[0]["article_id"]
    with Image.open(BytesIO(base64.b64decode(source["png"]))) as png:
        assert png.format == "PNG" and png.size == (source["width"], source["height"])
        descriptor = fake.images[source["article_id"]].images[0]
        assert png.tobytes() == store.assets.read_blob(descriptor.decoded_pixel_sha256)

    from src.sa.article_review_reader import read_batch_article
    aid = source["article_id"]
    edition = read_batch_article(store, bid, aid, media=True)
    img, = edition["images"]
    assert img == {"index": 0, "ref": img["ref"], "url": descriptor.source_url,
                   "width": descriptor.width, "height": descriptor.height}
    assert img["ref"] not in (descriptor.ref_id, descriptor.decoded_pixel_sha256)
    assert "png" not in edition
    original = read_batch_article(store, bid, aid, image_ref=img["ref"])
    assert original["png"] == source["png"]
    citing = dict(source_ref="p1", snapshot_id=answer["snapshot_id"], article_body=True)
    assert read_completion(store.db_path, **options, **citing)["saved_article"]["images"] == [img]
    assert read_completion(store.db_path, **options, **citing, image_ref=img["ref"])["image"]["png"] == original["png"]
    other = next(row for row in rows if row["article_id"] != aid)
    with pytest.raises(ValueError):
        read_batch_article(store, bid, other["article_id"], image_ref=img["ref"])
    assert read_completion(store.db_path, **options, **citing, image_ref="f"*64)["status"] == "unavailable"
    comp = api().read_review(store.db_path, batch_id=bid, view="units", workspace=True)["rows"][0]["completion_ref"]
    compare = {**options, "unit_id":comp["unit_id"]}
    page = read_completion(store.db_path, **compare, full=True)
    ref = next(r for r in page["reference_ids"] if r.startswith("cite-"))
    cited = dict(source_ref=ref, article_body=True, snapshot_id=page["snapshot_id"])
    cited_image, = read_completion(store.db_path, **compare, **cited)["saved_article"]["images"]
    assert read_completion(store.db_path, **compare, **cited, image_ref=cited_image["ref"])["image"]["png"]

    from tests.test_sa_article_review_routes import HEADERS, client_for
    with client_for(batch_case, grant_changes=dict(can_write=False, can_spend=False)) as (client, _, _):
        path = f"/sa/article-review/batches/{bid}/articles/{aid}"
        assert client.get(path, params={"image_ref":img["ref"]}).status_code == 401
        assert client.get(path, params={"image_ref":img["ref"]}, headers=HEADERS).json()["png"] == original["png"]
        assert client.get(path, params={"image_ref":descriptor.decoded_pixel_sha256}, headers=HEADERS).status_code == 409

    def unavailable(*_):
        raise OSError("unavailable image preparation")
    monkeypatch.setattr("src.sa.article_review_answer_source.prepared_versions", unavailable)
    text_only = read_completion(store.db_path, **options, **citing)["saved_article"]
    assert text_only["body_markdown"] == edition["body_markdown"] and text_only["images"] == []
    assert read_completion(store.db_path, **options, **citing, image_ref=img["ref"])["status"] == "unavailable"


@pytest.mark.parametrize("wrong", ["parent_batch_id", "article"])
def test_batch_image_requires_the_frozen_parent_and_edition(research_case, monkeypatch, wrong):
    _, store, _, batch, _ = research_case
    image, = api().read_batch_article(store, batch, "a000", media=True)["images"]
    blob = api()._Evidence.blob
    def different_binding(self, refs, digest):
        value = blob(self, refs, digest)
        if value.startswith(b"{"):
            record = json.loads(value)
            if record.get("operation") == "read_article":
                if wrong == "parent_batch_id":
                    record[wrong] = "different-parent"
                else:
                    record[wrong]["title"] += " (different edition)"
                return json.dumps(record).encode()
        return value
    monkeypatch.setattr(api()._Evidence, "blob", different_binding)
    assert api().read_batch_article(store, batch, "a000", media=True)["images"] == []
    with pytest.raises(ValueError, match="source_unavailable"):
        api().read_batch_article(store, batch, "a000", image_ref=image["ref"])


def test_reused_article_images_are_pinned_to_the_dossier_actually_used(batch_case, research_case, monkeypatch):
    _, store, _, first, fake = research_case
    prior = api().read_batch_article(store, first, "a000", media=True)
    pre = preview(batch_case, fake.packet.scope)
    assert pre.article_calls == 0
    second = start(batch_case, pre, request_id="image-reuse")["batch_id"]
    async def no_acquisition(*args, **kwargs):
        pytest.fail("reused article must not prepare fresh pixels")
    executor = ReviewExecutor(store, assets=store.assets, image_preparer=no_acquisition, transport=fake, clock=lambda:AT, test_only=True)
    state = asyncio.run(executor.run(second))
    assert state["steps"]["dossier:a000"]["state"] == "reused"
    edition = api().read_batch_article(store, second, "a000", media=True)
    assert edition["images"] == prior["images"] and len(edition["images"]) == 1
    ref = edition["images"][0]["ref"]
    assert api().read_batch_article(store, first, "a000", image_ref=ref) == api().read_batch_article(store, second, "a000", image_ref=ref)
    from src.sa import article_reader_images as images
    checkpoint = images._state_checkpoint
    def other_result(conn, bid):
        current, tag = checkpoint(conn, bid)
        current["steps"]["dossier:a000"]["output_sha256"] = "f"*64
        return current, tag
    monkeypatch.setattr(images, "_state_checkpoint", other_result)
    assert api().read_batch_article(store, second, "a000", media=True)["images"] == []
    with pytest.raises(ValueError, match="source_unavailable"):
        api().read_batch_article(store, second, "a000", image_ref=ref)


def test_completed_ambiguous_decision_remains_visible_in_exceptions(batch_case, monkeypatch):
    from tests.test_sa_article_review_executor import setup
    from tests.test_sa_article_review_batches import policy
    monkeypatch.setenv("ARKSCOPE_ARTICLE_REVIEW_DIR", str(batch_case[1].assets.root.parent))
    executor, fake, bid = setup(batch_case, selected_policy=policy(mode="suggest_only"))
    run = fake.run
    async def ambiguous(**kwargs):
        reply = await run(**kwargs)
        if kwargs["request"]["stage"] == "comparison":
            from src.sa.article_review_comparison_delivery import project
            payload = project(json.loads(kwargs["request"]["content"][0]["text"]))
            context = payload["context"]
            assert context["event"]["key"]["event_anchor_date"] == "2026-10-15"
            assert {m["article_id"]:(m["publication_value"], m["publication_precision"])
                    for m in context["article_metadata"]} == {
                        a.article_id:(a.publication_value, a.publication_precision) for a in fake.packet.articles}
            assert "latest" not in context["event"]
            raw = json.loads(reply.raw_json)
            raw["event_choice"]["selected_article_id"] = None
            for alternative in raw["event_choice"]["alternatives"]:
                alternative["assessment"] = "supported"
            reply = reply.model_copy(update={"raw_json": json.dumps(raw)})
        return reply
    fake.run = ambiguous
    state = asyncio.run(executor.run(bid))
    assert state["state"] == "completed", state
    before, calls = list(batch_case[0].iterdump()), list(fake.calls)
    report = api().read_review(batch_case[1].db_path, batch_id=bid, view="exceptions")
    assert report["status"] == "ok"
    assert len(report["rows"]) == 1
    assert report["rows"][0]["state"] == "suggested"
    assert report["rows"][0]["decision_status"] == "ambiguous"
    assert report["rows"][0]["evidence_ref"]["decision_id"]
    for view in ("units", "decisions", "exceptions"):
        options = dict(batch_id=bid, view=view, workspace=True, stage_filter="saved")
        pending = api().read_review(batch_case[1].db_path, decision_filter="review", **options)
        assert pending["pagination"]["total"] == 1
        assert pending["rows"][0]["article_ids"] == report["rows"][0]["article_ids"]
        timeline = pending["rows"][0]
        assert timeline["event_dates"]["nominated"] is None
        assert timeline["event_dates"]["outcome"] == "exception"
        assert len(timeline["article_dates"]) == 3
        assert all(a["assessment"] == "supported" and a["reason"] and a["kinds"] for a in timeline["article_dates"])
        reason = "ambiguous"
        assert pending["issue_counts"][reason] == 1
        assert api().read_review(batch_case[1].db_path, issue_filter=reason, **options)["pagination"]["total"] == 1
        cold = api().read_review(batch_case[1].db_path, issue_filter="http_429", **options)
        assert cold["pagination"]["total"] == 0 and cold["issue_counts"][reason] == 1
        assert api().read_review(batch_case[1].db_path, decision_filter="protected_conflict", **options)["pagination"]["total"] == 0
        assert api().read_review(batch_case[1].db_path, decision_filter="protected_conflict",
                                 snapshot_id=pending["snapshot_id"], **options)["status"] == "unavailable"
    assert list(batch_case[0].iterdump()) == before and fake.calls == calls


def test_retained_comparison_dates_follow_source_days_not_run_or_crawl_time(batch_case):
    from src.sa.article_review_chronology import article_dates
    packet = preview(batch_case).packet
    article, event = packet.articles[0], packet.events[0]
    candidates = tuple(article.model_copy(update={"article_id": aid, "publication_value": stamp,
        "publication_precision": precision}) for aid, stamp, precision in (
        ("recap", "2026-10-18", "date"), ("later", "2026-10-16", "date"),
        ("same", "2026-10-16T02:00:00Z", "timestamp"), ("unknown", "not recorded", "unknown"),
        ("before", "2026-10-14", "date")))
    rows = article_dates(candidates, event=event)
    assert [(a["article_id"], a["day"], a["delta"]) for a in rows] == [
        ("same", "2026-10-15", 0), ("before", "2026-10-14", -1), ("later", "2026-10-16", 1),
        ("recap", "2026-10-18", 3), ("unknown", None, None)]
    assert rows[0]["published_at"] == "2026-10-16T02:00:00Z"
    assert rows[1]["published_at"] == "2026-10-14" and rows[4]["published_at"] is None
    assert all(a["assessment"] is None and a["reason"] is None for a in rows)


def test_historical_event_shows_latest_matching_membership_without_changing_its_evidence(research_case):
    from datetime import datetime
    from src.sa.holding_period_store import load_projection, apply_period_transition
    from src.sa.article_review_reader_versions import BatchArticle, source_text
    from tests.sa_holding_period_fixtures import pick
    from tests.test_sa_holding_period_store import seed_lineages, plan
    conn, store, target, bid, fake = research_case
    def page(**params):
        return api().read_review(store.db_path, batch_id=bid, view="units", **params)
    def event_row(p):
        return next(r for r in p["rows"] if r.get("event_dates"))
    plain = page()
    first = page(workspace=True)
    row = event_row(first)
    e = row["event_dates"]
    assert e["symbol"] == "QXAT" and e["key"]["event_anchor_date"] == "2026-10-15" and e["action"] == "entry"
    assert row["article_dates"][0]["reason"] and e["nominated"] == "a000"
    saved = api().read_batch_article(store, bid, "a000")
    dates = row["article_dates"][0]
    assert dates["quotes"] and all(quote in saved["body_markdown"] for quote in dates["quotes"])
    doc = BatchArticle(kind="batch_article", batch=bid, article_id="a000", body_sha256=saved["body_sha256"])
    assert source_text(store, doc) == saved["body_markdown"]
    with pytest.raises(ValueError, match="review_reader_source_changed"):
        source_text(store, doc.model_copy(update={"body_sha256": "1" * 64}))
    with pytest.raises(ValueError, match="review_reader_source_unavailable"):
        api().read_batch_article(store, bid, "never-frozen")
    conn.execute("UPDATE sa_articles SET published_date='2090-04-24',title='Revised',body_markdown='New content' WHERE article_id='a000'")
    def admit(rows, stamp):
        seed_lineages(conn, rows)
        previous = load_projection(conn)
        change = plan(rows, previous, task=stamp, now=datetime.fromisoformat(stamp))
        assert change.status == "admitted"
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            apply_period_transition(conn, change, expected_revision=previous.semantic_revision)
    assert e["latest"]["observed_at"] is None  # historical baseline: no dated observation of entry
    sale = pick(70, "QXAT", "2026-10-15", "closed", "2026-11-02", None)
    other = pick(90, "OTHER", "2026-11-02")
    admit((sale, other), "2026-11-03T12:00:00+00:00")
    assert event_row(page(workspace=True))["event_dates"]["latest"]["action"] == "full_exit"
    reentry = pick(71, "QXAT", "2026-11-12", weight="50")
    admit((sale, reentry, pick(90, "OTHER", "2026-11-02", weight="50")), "2026-11-13T12:00:00+00:00")
    admit((sale, reentry, pick(90, "OTHER", "2026-11-02", weight="25"), pick(91, "OTHER2", "2026-12-01", weight="25")),
          "2026-12-02T01:00:00+00:00")
    assert api().read_batch_article(store, bid, "a000") == saved
    assert source_text(store, doc) == saved["body_markdown"]
    calls, before = list(fake.calls), list(conn.iterdump())
    now = page(workspace=True)
    updated = event_row(now)
    assert updated["event_dates"]["latest"] == dict(day="2026-11-12", action="reentry", observed_at="2026-11-13T12:00:00+00:00",
                                                     as_of="2026-12-02T01:00:00+00:00")
    assert updated["event_dates"]["key"] == e["key"] and updated["article_dates"] == row["article_dates"]
    assert page() == plain and now["snapshot_id"] != first["snapshot_id"]
    assert list(conn.iterdump()) == before and fake.calls == calls
    projection = json.loads(conn.execute("SELECT projection_json FROM sa_portfolio_period_state").fetchone()[0])
    projection["uncertainties"].append(dict(security_key=target.identity_id, lineage_ids=[70]))
    conn.execute("UPDATE sa_portfolio_period_state SET projection_json=?", (json.dumps(projection),))
    conn.commit()
    unresolved = event_row(page(workspace=True))
    assert unresolved["event_dates"]["latest"] is None and not unresolved["event_dates"]["can_correct"]
    assert unresolved["article_dates"] == row["article_dates"]
    conn.execute("DELETE FROM sa_portfolio_period_state")
    conn.commit()
    assert event_row(page(workspace=True))["event_dates"]["latest"] is None


def test_event_membership_does_not_turn_a_same_day_boundary_or_a_trim_into_a_full_exit(batch_case):
    from src.sa.article_review_chronology import _membership, _action
    key = batch_case[3].event_keys[0]
    p = dict(period_id="p", security_key="ABC", state="current", entry_date="2026-10-01", exit_date=None)
    tranche = dict(security_key="ABC", lineage_ids=[key.lineage_id], picked_date="2026-10-09", closed_dates=["2026-10-15"])
    assert _action(p, [tranche], key.model_copy(update={"role":"update"})) == "trim"
    assert _action(p, [tranche], key.model_copy(update={"role":"update", "event_anchor_date":"2026-10-09"})) == "addition"
    assert _membership([p]) == ("2026-10-01", "entry", "p")
    assert _membership([dict(p, state="closed", exit_date=p["entry_date"])]) == ("2026-10-01", "same_day", None)
    assert _membership([dict(p, boundary_reasons=["date_grain_boundary"])]) is None
    assert _membership([dict(p, state="closed")]) is None


def test_batch_original_http_is_bound_to_read_grant_and_frozen_inventory(batch_case):
    from tests.test_sa_article_review_routes import HEADERS, client_for
    batch = start(batch_case, preview(batch_case))
    with client_for(batch_case, grant_changes=dict(can_write=False, can_spend=False)) as (client, _, _):
        url = f"/sa/article-review/batches/{batch['batch_id']}/articles/"
        assert client.get(url + "a000").status_code == 401
        response = client.get(url + "a000", headers=HEADERS)
        assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
        assert response.json()["article_id"] == "a000" and "QXAT" in response.json()["body_markdown"]
        assert client.get(url + "unselected", headers=HEADERS).status_code == 409


def test_manual_event_choice_previews_without_writing_then_create_replace_and_replay(batch_case, monkeypatch):
    from src.sa.article_relationship_owner import HumanAction, apply_human_relationship
    from src.sa.article_review_http_reads import read_human_before
    from tests.test_sa_article_review_batches import policy
    from tests.test_sa_article_review_executor import setup
    conn, store, _, scope, _ = batch_case
    monkeypatch.setenv("ARKSCOPE_ARTICLE_REVIEW_DIR", str(store.assets.root.parent))
    executor, fake, bid = setup(batch_case, selected_policy=policy(mode="suggest_only"))
    asyncio.run(executor.run(bid))
    key, calls = scope.event_keys[0], list(fake.calls)
    def saved():
        return api().read_review(store.db_path, batch_id=bid, workspace=True)["rows"][0]
    row = saved()
    assert row["event_dates"]["can_correct"] and row["event_dates"]["current_link"] is None
    sources = {a["article_id"]:a["review_source"] for a in row["article_dates"]}
    action = HumanAction(kind="link_event_article", article_id="a001", target=scope.targets[0], event_id=key.event_id,
        role=key.role, subtype="entry", lineage_id=key.lineage_id, event_anchor_date=key.event_anchor_date,
        selected_stock_link_ids=(), selected_background_relation_ids=(), selected_decision_ids=(),
        reason="The retained rationale supports this portfolio event.", actor="operator", review_source=sources["a001"])
    before = list(conn.iterdump())
    previewed = read_human_before(store, action, resolve_action=True)
    assert list(conn.iterdump()) == before
    def apply(pre, rid):
        return apply_human_relationship(conn, action=pre["action"], expected_before=pre["before"], request_id=rid, now=AT)
    initial = conn.execute("SELECT canonical_article_id FROM sa_alpha_picks WHERE lineage_id=70").fetchone()[0]
    conn.execute("UPDATE sa_alpha_picks SET canonical_article_id='a002' WHERE lineage_id=70")
    conn.commit()
    with pytest.raises(ValueError, match="stale"):
        apply(previewed, "stale-portfolio-ref")
    conn.execute("UPDATE sa_alpha_picks SET canonical_article_id=? WHERE lineage_id=70", (initial,))
    conn.commit()
    receipt = apply(previewed, "first-event-choice")
    assert receipt.status == "applied" and apply(previewed, "first-event-choice").receipt_id == receipt.receipt_id
    assert saved()["event_dates"]["current_link"]["article_id"] == "a001"
    with pytest.raises(ValueError, match="occupied|stale"):
        apply(previewed, "stale-event-choice")
    replacement = action.model_copy(update={"kind":"replace_link", "article_id":"a002", "review_source":sources["a002"],
        "selected_stock_link_ids":(receipt.stock_link_ids[0].link_id,)})
    other = read_human_before(store, replacement, resolve_action=True)
    assert other["before"]["stock_links"][0]["article_id"] == "a001"
    publication = conn.execute("SELECT published_date FROM sa_articles WHERE article_id='a002'").fetchone()[0]
    conn.execute("UPDATE sa_articles SET published_date='2090-01-01' WHERE article_id='a002'")
    conn.commit()
    with pytest.raises(ValueError, match="review_article_changed"):
        apply(other, "stale-publication")
    conn.execute("UPDATE sa_articles SET published_date=? WHERE article_id='a002'", (publication,))
    conn.commit()
    assert apply(other, "second-event-choice").revoked_stock_link_ids == (receipt.stock_link_ids[0].link_id,)
    changed = saved()
    assert changed["event_dates"]["current_link"]["article_id"] == "a002"
    assert changed["event_dates"]["nominated"] == row["event_dates"]["nominated"]
    assert changed["article_dates"] == row["article_dates"] and fake.calls == calls
    invalid = action.model_copy(update={"event_id":"0" * 64})
    with pytest.raises(ValueError):
        read_human_before(store, invalid, resolve_action=True)


def test_manual_exit_article_uses_the_sale_date_and_cannot_overwrite_a_protected_rejection(batch_case):
    from datetime import datetime
    from src.sa.article_relationship_owner import HumanAction, apply_human_relationship
    from src.sa.article_review_http_reads import read_human_before
    from src.sa.holding_period_store import apply_period_transition, load_projection
    from tests.sa_holding_period_fixtures import pick
    from tests.test_sa_holding_period_store import plan, seed_lineages
    conn, store, _, original, _ = batch_case
    rows = (pick(70,"QXAT","2026-10-15","closed","2026-10-16",None), pick(90,"OTHER","2026-10-16"))
    seed_lineages(conn, rows)
    before = load_projection(conn)
    changed = plan(rows, before, task="next-observation", now=datetime.fromisoformat("2026-10-17T16:00:00+00:00"))
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("UPDATE sa_alpha_picks SET portfolio_status='closed',closed_date='2026-10-16',holding_pct=NULL WHERE lineage_id=70")
        apply_period_transition(conn, changed, expected_revision=before.semantic_revision)
    key = original.event_keys[0].model_copy(update={"role":"exit", "event_anchor_date":"2026-10-16"})
    bid = start(batch_case, preview(batch_case, original.model_copy(update={"event_keys":(key,)})))["batch_id"]
    result = api().read_review(store.db_path, assets=store.assets, batch_id=bid, workspace=True)["rows"][0]
    assert result["event_dates"]["action"] == result["event_dates"]["latest"]["action"] == "full_exit"
    assert result["event_dates"]["latest"]["day"] == "2026-10-16" and result["event_dates"]["can_correct"]
    article = result["article_dates"][0]
    action = HumanAction(kind="link_event_article", target=original.targets[0], article_id=article["article_id"],
        role="exit", subtype="full_exit", event_id=key.event_id, event_anchor_date=key.event_anchor_date,
        lineage_id=key.lineage_id, selected_stock_link_ids=(), selected_background_relation_ids=(), selected_decision_ids=(),
        actor="operator", reason="This article explains the full removal.", review_source=article["review_source"])
    prep = read_human_before(store, action, resolve_action=True)
    def apply():
        return apply_human_relationship(conn, action=prep["action"], expected_before=prep["before"], request_id="manual-sale", now=AT)
    conn.execute("INSERT INTO sa_pick_article_decisions VALUES (NULL,70,?,'exit','2026-10-16','rejected','prior_review',?)",
                 (article["article_id"], AT.isoformat()))
    conn.commit()
    with pytest.raises(ValueError, match="protected"):
        apply()
    assert not conn.execute("SELECT 1 FROM sa_pick_article_links WHERE role='exit'").fetchone()
    other = next(a for a in result["article_dates"] if a["article_id"] != article["article_id"])
    prep = read_human_before(store, action.model_copy(update={"article_id":other["article_id"],"review_source":other["review_source"]}), resolve_action=True)
    assert apply().status == "applied"
    assert tuple(conn.execute("SELECT role,event_anchor_date,article_id FROM sa_pick_article_links WHERE revoked_at IS NULL").fetchone()) == (
        "exit","2026-10-16",other["article_id"])


def test_progress_exposes_current_stage_and_freezes_finished_elapsed_time(batch_case):
    from datetime import timedelta
    from tests.test_sa_article_review_executor import setup
    from tests.test_sa_article_review_store import AT

    store = batch_case[1]
    executor, fake, bid = setup(batch_case)
    clock, observed = [AT], []
    executor.clock = lambda: clock[0]
    read = lambda: api().read_review(store.db_path, batch_id=bid, assets=store.assets)
    run = fake.run
    async def sample(**kwargs):
        progress = read()["execution"]["progress"]
        observed.append((progress["reading_now"], progress["comparing_now"]))
        clock[0] += timedelta(hours=18)
        return await run(**kwargs)
    fake.run = sample
    assert asyncio.run(executor.run(bid))["state"] == "completed"
    assert observed == [(1, 0)] * 3 + [(0, 1)]
    final = read()
    assert final["execution"]["timing"]["elapsed_seconds"] == 72 * 3600
    clock[0] += timedelta(days=2)
    assert read() == final and len(fake.calls) == 4


def test_retired_authorization_is_readable_but_cannot_dispatch_or_rewrite(batch_case, monkeypatch):
    from src.sa.article_review_batches import BatchPolicy, load_batch_input
    from tests.test_sa_article_review_executor import setup

    # Freeze the historical wire shape in a synthetic root, not in a production store.
    dump = BatchPolicy.model_dump
    def retired(self, **options):
        value = dump(self, **options)
        value.pop("limits_mode")
        return {**value, "max_time_s": 60, "max_input_tokens": 100, "max_output_tokens": 100}
    with monkeypatch.context() as historical:
        historical.setattr(BatchPolicy, "model_dump", retired)
        executor, fake, bid = setup(batch_case)
    conn, store = batch_case[:2]
    before = list(conn.iterdump())
    root = load_batch_input(store, bid)
    report = api().read_review(store.db_path, batch_id=bid, view="articles", assets=store.assets)
    assert report["execution"]["read_only"] and len(report["rows"]) == 3
    with pytest.raises(ValueError, match="review_batch_policy_retired"):
        executor.resume(bid, request_id="no-new-authorization", acknowledge_uncertain_dispatch=True)
    with pytest.raises(ValueError, match="review_batch_policy_retired"):
        asyncio.run(executor.run(bid))
    assert list(conn.iterdump()) == before and load_batch_input(store, bid) == root and not fake.calls


def test_interrupted_reading_is_first_in_exceptions_with_its_cause_and_no_dispatch(batch_case, monkeypatch):
    from src.sa.article_review_failures import ReviewFailure
    from src.sa.article_review_route import ReviewUnavailable
    from tests.test_sa_article_review_executor import setup

    conn, store = batch_case[:2]
    monkeypatch.setenv("ARKSCOPE_ARTICLE_REVIEW_DIR", str(store.assets.root.parent))
    executor, fake, bid = setup(batch_case)
    run = fake.run

    async def interrupted(**kwargs):
        reply = await run(**kwargs)
        if kwargs["request"]["stage"] == "dossier" and len(fake.calls) == 1:
            raise ReviewUnavailable("review_result_invalid", failure=ReviewFailure(
                kind="response_structure", detail="claude_rate_limit_invalid"))
        return reply

    fake.run = interrupted
    state = asyncio.run(executor.run(bid))
    assert state["state"] == "interrupted" and state["usage"]["unknown_calls"] == 1
    before, calls = list(conn.iterdump()), list(fake.calls)
    report = api().read_review(store.db_path, batch_id=bid, view="exceptions", limit=1)
    assert report["status"] == "ok", report
    row = report["rows"][0]
    assert row["article_id"] and row["title"] and row["dossier_state"] == "interrupted"
    assert row["reason_code"] == "review_uncertain_dispatch"
    assert row["failure_category"] == "outcome_unknown"
    assert row["failure"]["detail"] == "claude_rate_limit_invalid"
    assert report["execution"]["uncertain_dispatch_count"] == 1
    assert list(conn.iterdump()) == before and fake.calls == calls


@pytest.mark.parametrize("kind,outcome,reasons,event,expected", [
    ("background", "auto_eligible", [], "resolved_contextual", "context_only"),
    ("incidental", "auto_eligible", [], "not_applicable", "context_only"),
    ("entry", "exception", ["protected_stock_link"], "exception", "protected_conflict"),
    ("entry", "exception", ["insufficient_evidence"], "exception", "needs_evidence"),
    ("entry", "auto_eligible", [], "resolved", None),
])
def test_decision_status_keeps_execution_and_classification_separate(kind, outcome, reasons, event, expected):
    result = api()._decision_status(dict(relations=[dict(relation=dict(relationship=kind),
        eligibility=dict(outcome=outcome, reasons=reasons))], event_outcome=event))
    assert result == dict(decision_status=expected, decision_reasons=reasons, undecided_targets=[])


def test_twenty_long_unicode_rows_are_reachable_with_smaller_pages(research_case, monkeypatch):
    monkeypatch.setattr(api(), "_LIMIT", 7744)
    from tests.sa_period_article_fixtures import article, link
    conn, store, target, _, _ = research_case
    for index in range(20):
        aid = "long" + str(index)
        article(conn, aid, "QXAT", "2026-10-15", title="\u5e02\u5834\U0001f4c8" * 90 + str(index))
        link(conn, 70, aid, None, None, period_id=target.period_id)
    conn.commit()
    large = api().read_article_research(store.db_path, target=target, limit=20)
    assert large["error_code"] == "sa_article_research_page_too_large"
    seen, offset = set(), 0
    while True:
        page = api().read_article_research(store.db_path, target=target, limit=1,
            offset=offset, snapshot_id=large["snapshot_id"])
        assert page["status"] == "ok" and len(json.dumps(page, ensure_ascii=False).encode()) <= 7744
        seen.update(r["article_id"] for r in page["rows"])
        if not page["pagination"]["has_more"]:
            break
        offset = page["pagination"]["next_offset"]
    assert seen == {"a000", *("long" + str(i) for i in range(20))}
