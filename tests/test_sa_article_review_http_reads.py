"""Offline selector, before-image and private raster contracts for HTTP owners."""

import importlib
from io import BytesIO
import json

from PIL import Image
import pytest

from src.sa.article_relationship_owner import HumanAction, _HumanBefore
from src.sa.article_review_assets import ReviewAssets
from src.sa.article_review_evidence import ReviewScope, freeze_review_input
from src.sa.article_review_reader import read_article_research, read_review_evidence
from tests.test_sa_article_review_batches import batch_case, private_config, preview, start
from tests.test_sa_article_review_readers import research_case
from tests.test_sa_article_review_store import AT


def api():
    assert importlib.util.find_spec("src.sa.article_review_http_reads"), "missing HTTP stored helpers"
    return importlib.import_module("src.sa.article_review_http_reads")


def action_for(target, *, stock=(), background=(), article="a000", decisions=()):
    return HumanAction(kind="accept_proposal", target=target, article_id=article,
        role="update", subtype="thesis_update", event_id=None,
        selected_stock_link_ids=stock, selected_background_relation_ids=background,
        selected_decision_ids=decisions, reason="Explicit review", actor="operator")


def retained_image(store, target):
    row = read_article_research(store.db_path, target=target)["rows"][0]
    did = row["evidence_ref"]["decision_id"]
    evidence = read_review_evidence(store.db_path, decision_id=did)
    return did, next(r for r in evidence["rows"] if r["kind"] == "image")


def test_selection_events_are_admitted_keys_and_targets_are_canonical(batch_case):
    conn, store, _, scope, _ = batch_case
    before = list(conn.iterdump())
    page = api().read_selection(store, mode="events")
    assert page["status"] == "ok"
    row = page["rows"][0]
    assert row["event_key"] == scope.event_keys[0].model_dump(mode="json")
    assert row["event_id"] == scope.event_keys[0].event_id
    assert row["target"] == scope.targets[0].model_dump(mode="json")
    with store._connection() as snapshot:
        packet = freeze_review_input(snapshot, scope=ReviewScope.model_validate({
            "mode": "events", "event_keys": [row["event_key"]], "targets": [row["target"]]}),
            profile_id=store.identity.profile_id, source_store_id=store.identity.source_store_id)
    assert packet.events[0].key == scope.event_keys[0]
    targets = api().read_selection(store, mode="targets", identity_id="QXAT")
    assert {r["target"]["period_id"] for r in targets["rows"]} == {None, scope.targets[0].period_id}
    period = api().read_selection(store, mode="targets", period_id=scope.targets[0].period_id)
    assert [r["target"] for r in period["rows"]] == [scope.targets[0].model_dump(mode="json")]
    assert list(conn.iterdump()) == before


def test_selection_pages_articles_without_guessing_targets(batch_case):
    conn, store, _, _, _ = batch_case
    first = api().read_selection(store, mode="articles", limit=1)
    second = api().read_selection(store, mode="articles", limit=1, offset=1, snapshot_id=first["snapshot_id"])
    assert first["pagination"]["total"] == 3
    assert first["rows"][0]["article_id"] != second["rows"][0]["article_id"]
    assert second["pagination"]["next_offset"] == 2
    for row in first["rows"] + second["rows"]:
        assert row["title"] and row["published_at"] and row["source_ref"]["article_id"] == row["article_id"]
        assert "target" not in row
    found = api().read_selection(store, mode="articles", q=first["rows"][0]["article_id"])
    assert found["pagination"]["total"] == 1
    conn.execute("UPDATE sa_articles SET title='changed title' WHERE article_id=?", (first["rows"][0]["article_id"],))
    conn.commit()
    with pytest.raises(ValueError, match="^review_selection_snapshot_changed$"):
        api().read_selection(store, mode="articles", offset=1, snapshot_id=first["snapshot_id"])


def test_accepted_links_outside_pending_events_and_background_are_separate(research_case):
    conn, store, target, _, fake = research_case
    before, calls = list(conn.iterdump()), list(fake.calls)
    page = api().read_selection(store, mode="links", period_id=target.period_id)
    assert [r["article_id"] for r in page["rows"]] == ["a000"]
    stock = page["rows"][0]
    assert stock["role"] == "entry" and stock["source"] == "llm"
    assert stock["target"] == target.model_dump(mode="json")
    assert stock["link_id"] == conn.execute("SELECT link_id FROM sa_pick_article_links").fetchone()[0]
    assert {r["article_id"] for r in page["background_relations"]} == {"a001", "a002"}
    assert {r["tier"] for r in page["background_relations"]} == {"background", "incidental"}
    first = api().read_selection(store, mode="links", limit=1)
    second = api().read_selection(store, mode="links", limit=1, offset=1, snapshot_id=first["snapshot_id"])
    assert first["background_pagination"]["next_offset"] == 1
    assert first["background_relations"][0]["relation_id"] != second["background_relations"][0]["relation_id"]
    assert list(conn.iterdump()) == before and fake.calls == calls


@pytest.mark.parametrize("kwargs", [{"mode": "unknown"}, {"limit": 0}, {"limit": 21},
    {"offset": True}, {"offset": "1"}, {"offset": -1}, {"q": "x" * 201}, {"snapshot_id": "bad"}])
def test_selection_rejects_invalid_parameters(batch_case, kwargs):
    with pytest.raises(ValueError, match="^review_selection_parameters_invalid$"):
        api().read_selection(batch_case[1], **dict({"mode": "articles"}, **kwargs))


def test_selection_requires_snapshot_and_never_silently_truncates(batch_case):
    conn, store, _, _, _ = batch_case
    with pytest.raises(ValueError, match="^review_selection_snapshot_required$"):
        api().read_selection(store, mode="articles", offset=1)
    conn.execute("UPDATE sa_articles SET title=?", ("\u7814\u7a76" * 3000,))
    conn.commit()
    page = api().read_selection(store, mode="articles", limit=1)
    assert page["error_code"] == "sa_article_review_selection_page_too_large"
    assert page["snapshot_id"] and "rows" not in page
    assert len(json.dumps(page, ensure_ascii=False).encode()) <= 8000


def test_human_before_is_typed_exact_bounded_and_readonly(research_case):
    conn, store, target, _, _ = research_case
    row = dict(conn.execute("SELECT * FROM sa_pick_article_links").fetchone())
    action = action_for(target, stock=(row["link_id"],))
    before = list(conn.iterdump())
    result = api().read_human_before(store, action)
    assert type(result) is dict
    assert _HumanBefore.model_validate_json(json.dumps(result)).stock_links == (row,)
    assert result == dict(schema_version=1, stock_links=[row], background_relations=[], focus_overrides=[])
    background = dict(conn.execute("SELECT * FROM sa_article_background_relations WHERE article_id='a001'").fetchone())
    result = api().read_human_before(store, action_for(target, article="a001", background=(background["relation_id"],)))
    assert result["background_relations"] == [background]
    assert len(json.dumps(result).encode()) <= 8000
    assert list(conn.iterdump()) == before
    invalid = action.model_copy(update={"target": target.model_copy(update={"identity_id": "UNKNOWN"})})
    with pytest.raises(ValueError, match="^review_human_before_target_unavailable$"):
        api().read_human_before(store, invalid)
    conn.execute("UPDATE sa_pick_article_links SET evidence_codes=?", (json.dumps(["x" * 9000]),))
    conn.commit()
    with pytest.raises(ValueError, match="^review_human_before_page_too_large$"):
        api().read_human_before(store, action)


def test_batch_reopen_lists_only_roots_newest_first_without_waking_work(research_case, batch_case, monkeypatch):
    from src.sa.article_review_executor import _change
    from tests.test_sa_article_relationship_owner import human
    conn, store, target, bid, fake = research_case
    accepted = read_article_research(store.db_path, target=target)["rows"][0]
    human((conn, store, target), "accept_proposal", stock=(accepted["link_id"],),
          decision_ids=(accepted["evidence_ref"]["decision_id"],))
    second = start(batch_case, preview(batch_case, ReviewScope(mode="articles", article_ids=("a001",), targets=(target,))),
                   request_id="second-root")
    conn.execute("UPDATE sa_article_review_batches SET created_at='2026-10-19T00:00:00+00:00' WHERE batch_id=?", (bid,))
    conn.execute("UPDATE sa_article_review_batches SET created_at='2026-10-20T00:00:00+00:00' WHERE batch_id=?",
                 (second["batch_id"],))
    conn.commit()
    _change(store, second["batch_id"], AT, lambda state, _: state.update(state="interrupted"))
    assert conn.execute("SELECT count(*) FROM sa_article_review_batches").fetchone()[0] > 2
    before, calls = list(conn.iterdump()), list(fake.calls)
    def forbidden(*args, **kwargs):
        raise AssertionError("batch listing tried to run, bind, or write")
    monkeypatch.setattr(store.assets, "put_blob", forbidden)
    monkeypatch.setattr("src.sa.article_review_batches.bind_batch_route", forbidden)
    monkeypatch.setattr("src.sa.article_review_executor.ReviewExecutor.run", forbidden)
    first = api().read_batches(store, limit=1)
    assert first["pagination"]["total"] == 2
    assert first["rows"][0]["batch_id"] == second["batch_id"]
    assert first["rows"][0]["state"] == "interrupted"
    assert first["rows"][0]["created_at"] == "2026-10-20T00:00:00+00:00"
    older = api().read_batches(store, limit=1, offset=1, snapshot_id=first["snapshot_id"])
    assert older["rows"][0]["batch_id"] == bid and older["rows"][0]["state"] == "completed"
    assert older["rows"][0]["source_ref"] == dict(tool="get_sa_article_review", batch_id=bid)
    assert len(json.dumps(first).encode()) <= 8000
    assert list(conn.iterdump()) == before and fake.calls == calls
    conn.execute("UPDATE sa_article_review_batches SET created_at='2026-10-21T00:00:00+00:00' WHERE batch_id=?", (bid,))
    conn.commit()
    with pytest.raises(ValueError, match="^review_batches_snapshot_changed$"):
        api().read_batches(store, offset=1, snapshot_id=first["snapshot_id"])


@pytest.mark.parametrize("kwargs,code", [({"offset": True}, "parameters_invalid"),
    ({"limit": 0}, "parameters_invalid"), ({"limit": 21}, "parameters_invalid"),
    ({"offset": 1}, "snapshot_required"), ({"snapshot_id": "bad"}, "parameters_invalid")])
def test_batch_reopen_validates_paging(batch_case, kwargs, code):
    with pytest.raises(ValueError, match="^review_batches_" + code + "$"):
        api().read_batches(batch_case[1], **kwargs)


def test_batch_snapshot_retains_pages_across_execution_changes(batch_case):
    from src.sa.article_review_executor import _change
    from src.sa.article_review_store import ReviewStore
    conn, store, _, _, _ = batch_case
    first_batch = start(batch_case, preview(batch_case))
    second_batch = start(batch_case, preview(batch_case), request_id="snapshot-second")
    first = api().read_batches(store, limit=1)
    second = api().read_batches(store, limit=1, offset=1, snapshot_id=first["snapshot_id"])
    assert first["pagination"]["total"] == 2
    assert {first["rows"][0]["batch_id"], second["rows"][0]["batch_id"]} == {
        first_batch["batch_id"], second_batch["batch_id"]}
    for batch in (first_batch, second_batch):
        _change(store, batch["batch_id"], AT, lambda state, _: state.update(state="interrupted"))
    before = list(conn.iterdump())
    reopened = ReviewStore(store.db_path, store.assets)
    assert api().read_batches(reopened, limit=1, snapshot_id=first["snapshot_id"]) == first
    assert api().read_batches(reopened, limit=1, offset=1, snapshot_id=first["snapshot_id"]) == second
    current = api().read_batches(store, limit=2)
    assert current["snapshot_id"] != first["snapshot_id"]
    assert all(row["state"] == "interrupted" for row in current["rows"])
    assert api().read_batches(store, limit=1, snapshot_id=first["snapshot_id"]) == first
    first["rows"][0]["state"] = "caller-corruption"
    assert api().read_batches(store, limit=1, snapshot_id=first["snapshot_id"])["rows"][0]["state"] != "caller-corruption"
    assert list(conn.iterdump()) == before


@pytest.mark.parametrize("damage", ["identity", "manifest"])
def test_retained_batch_snapshot_still_validates_live_store(batch_case, damage):
    conn, store, _, _, _ = batch_case
    start(batch_case, preview(batch_case))
    page = api().read_batches(store)
    if damage == "identity":
        conn.execute("UPDATE sa_article_review_identity SET source_store_id='another-store'")
    else:
        conn.execute("UPDATE sa_article_review_batches SET manifest_sha256=?", ("0" * 64,))
    conn.commit()
    with pytest.raises(ValueError, match="^review_batches_(unavailable|snapshot_changed)$"):
        api().read_batches(store, snapshot_id=page["snapshot_id"])


def test_batch_snapshot_survives_oversized_page_retry(batch_case):
    from src.sa.article_review_executor import _change
    conn, store, _, _, _ = batch_case
    batches = [start(batch_case, preview(batch_case), request_id="large-" + str(index)) for index in range(2)]
    for index, batch in enumerate(batches):
        conn.execute("UPDATE sa_article_review_batches SET created_at=? WHERE batch_id=?",
                     ("x" * 3900 + str(index), batch["batch_id"]))
    conn.commit()
    oversized = api().read_batches(store, limit=2)
    assert oversized["error_code"] == "sa_article_review_batches_page_too_large"
    assert oversized["required_action"] == "retry_same_snapshot_with_smaller_page"
    assert "rows" not in oversized and len(json.dumps(oversized).encode()) <= 8000
    pinned = oversized["snapshot_id"]
    pages = [api().read_batches(store, limit=1, offset=index, snapshot_id=pinned) for index in range(2)]
    assert all(page["status"] == "ok" and len(json.dumps(page).encode()) <= 8000 for page in pages)
    for batch in batches:
        _change(store, batch["batch_id"], AT, lambda state, _: state.update(state="interrupted"))
    assert [api().read_batches(store, limit=1, offset=index, snapshot_id=pinned) for index in range(2)] == pages


@pytest.mark.parametrize("state_name", ["interrupted", "completed_with_exceptions"])
def test_batch_snapshot_keeps_original_execution_state(batch_case, state_name):
    from src.sa.article_review_executor import _change
    from src.sa.article_review_reader import read_review
    _, store, _, _, _ = batch_case
    batch = start(batch_case, preview(batch_case))
    first = api().read_batches(store)
    _change(store, batch["batch_id"], AT, lambda state, _: state.update(state=state_name))
    assert api().read_batches(store, snapshot_id=first["snapshot_id"]) == first
    current = api().read_batches(store)
    assert current["snapshot_id"] != first["snapshot_id"]
    assert current["rows"][0]["state"] == state_name
    assert read_review(store.db_path, batch_id=batch["batch_id"], assets=store.assets)["execution"]["state"] == state_name


def test_evicted_batch_snapshot_fails_closed_instead_of_returning_current_rows(batch_case, monkeypatch):
    from src.sa.article_review_executor import _change
    _, store, _, _, _ = batch_case
    batch = start(batch_case, preview(batch_case))
    monkeypatch.setattr(api(), "_BATCH_SNAPSHOT_LIMIT", 1)
    first = api().read_batches(store)
    _change(store, batch["batch_id"], AT, lambda state, _: state.update(state="interrupted"))
    current = api().read_batches(store)
    assert current["rows"][0]["state"] == "interrupted"
    with pytest.raises(ValueError, match="^review_batches_snapshot_changed$"):
        api().read_batches(store, snapshot_id=first["snapshot_id"])


def test_batch_reopen_redacts_missing_root_assets_and_never_repairs(batch_case, monkeypatch):
    conn, store, _, _, _ = batch_case
    start(batch_case, preview(batch_case))
    before = list(conn.iterdump())
    def missing(*args, **kwargs):
        raise FileNotFoundError("private root path must not leak")
    monkeypatch.setattr(store.assets, "read_blob", missing)
    with pytest.raises(ValueError, match="^review_batches_unavailable$"):
        api().read_batches(store)
    assert list(conn.iterdump()) == before


def test_target_picker_never_maps_uncertain_identity_or_unknown_period(batch_case):
    conn, store, _, scope, _ = batch_case
    with pytest.raises(ValueError, match="^review_selection_target_unavailable$"):
        api().read_selection(store, mode="targets", period_id="unknown")
    with pytest.raises(ValueError, match="^review_selection_target_unavailable$"):
        api().read_selection(store, mode="targets", identity_id="OTHER", period_id=scope.targets[0].period_id)
    projection = json.loads(conn.execute("SELECT projection_json FROM sa_portfolio_period_state").fetchone()[0])
    projection["uncertainties"] = [dict(lineage_ids=[70], security_key="QXAT", state="uncertain", reason_code="fixture_uncertain")]
    conn.execute("UPDATE sa_portfolio_period_state SET projection_json=?", (json.dumps(projection),))
    conn.commit()
    assert api().read_selection(store, mode="targets")["rows"] == []
    assert api().read_selection(store, mode="events")["rows"] == []
    with pytest.raises(ValueError, match="^review_target_unavailable$"):
        api().read_canonical_target(store.db_path, identity_id="QXAT")


def test_asset_never_serves_nonprivate_files_or_database_from_another_profile(research_case, monkeypatch):
    conn, store, target, _, _ = research_case
    did, image = retained_image(store, target)
    digest = image["decoded_pixel_sha256"]
    path = store.assets.root / "blobs" / "sha256" / digest
    path.chmod(0o644)
    try:
        with pytest.raises(ValueError, match="^review_asset_unavailable$"):
            api().read_asset_png(store, digest, did)
    finally:
        path.chmod(0o600)
    monkeypatch.setattr(store, "identity", store.identity.model_copy(update={"source_store_id": "another-store"}))
    with pytest.raises(ValueError, match="^review_asset_unavailable$"):
        api().read_asset_png(store, digest, did)


def test_asset_png_uses_explicit_store_and_verified_retained_pixels(research_case, monkeypatch, tmp_path):
    conn, store, target, _, fake = research_case
    did, row = retained_image(store, target)
    before, calls = list(conn.iterdump()), list(fake.calls)
    files = {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in store.assets.root.rglob("*")}
    monkeypatch.setenv("ARKSCOPE_ARTICLE_REVIEW_DIR", str(tmp_path / "unused-other-profile-root"))
    def forbidden(*args, **kwargs):
        raise AssertionError("stored read attempted acquisition or writing")
    monkeypatch.setattr(store.assets, "put_blob", forbidden)
    monkeypatch.setattr("src.sa.article_review_images.prepare_article_images", forbidden)
    monkeypatch.setattr("src.sa.article_review_transport.run_review_transport", forbidden)
    data = api().read_asset_png(store, row["decoded_pixel_sha256"], did)
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    with Image.open(BytesIO(data)) as image:
        assert image.mode == "RGBA" and image.size == (row["width"], row["height"])
        assert image.tobytes() == store.assets.read_blob(row["decoded_pixel_sha256"])
    assert list(conn.iterdump()) == before and fake.calls == calls
    assert {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in store.assets.root.rglob("*")} == files
    assert not (tmp_path / "unused-other-profile-root").exists()


@pytest.mark.parametrize("case", ["unknown", "unreferenced", "original", "corrupt", "missing", "profile", "path", "decision", "not_image"])
def test_asset_refuses_unknown_unreferenced_and_unverified_bytes(research_case, monkeypatch, case):
    conn, store, target, _, _ = research_case
    did, row = retained_image(store, target)
    digest = row["decoded_pixel_sha256"]
    if case == "unknown":
        digest = "0" * 64
    elif case == "unreferenced":
        digest = store.assets.put_blob(b"unreferenced bytes")
    elif case == "original":
        digest = row["blob_sha256"]
    elif case == "corrupt":
        original = store.assets.read_blob
        monkeypatch.setattr(store.assets, "read_blob", lambda key: b"bad" if key == digest else original(key))
    elif case == "missing":
        conn.execute("UPDATE sa_article_review_objects SET state='missing' WHERE digest=?", (digest,))
        conn.commit()
    elif case == "profile":
        monkeypatch.setattr(store, "assets", ReviewAssets(store.assets.root.parent / "different-profile", "different-profile"))
    elif case == "path":
        digest = "../../private"
    elif case == "decision":
        did = "not-a-decision"
    elif case == "not_image":
        conn.execute("UPDATE sa_article_review_objects SET kind='output' WHERE digest=?", (digest,))
        conn.commit()
    before = list(conn.iterdump())
    with pytest.raises(ValueError, match=r"^review_asset_(parameters_invalid|unavailable)$"):
        api().read_asset_png(store, digest, did)
    assert list(conn.iterdump()) == before
