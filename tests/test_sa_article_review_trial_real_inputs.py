"""Explicit real-trial preparation boundaries, using fabricated sources only."""

from dataclasses import asdict, is_dataclass, replace
from datetime import datetime, timedelta, timezone
import hashlib
import importlib
from pathlib import Path
import socket
import sqlite3
import time
from types import SimpleNamespace

import pytest

from src.sa.article_review_assets import ReviewAssets, resolve_review_root
from src.sa.article_review_decode import DecodedRaster
from src.sa.article_review_evidence import ReviewScope
from src.sa.article_review_images import ImagePreparation, ImageResponse, PreparedImage
from tests.sa_article_review_fixtures import create_review_case, read_snapshot
from tests.test_sa_article_review_decisions import packet_for
from tests.test_sa_article_review_decode import raster
from tests.test_sa_article_review_dossiers import make_article


NOW = datetime(2026, 10, 30, tzinfo=timezone.utc)
EXPIRY = datetime(2026, 10, 31, 15, 49, 31, tzinfo=timezone.utc)


def runtime_api():
    name = "tools.dev.sa_review_trial.real_inputs"
    assert importlib.util.find_spec(name), "missing explicit real-trial input preparation"
    return importlib.import_module(name)


def selections(api):
    return (api.CaseSelection(id="case1", scope=ReviewScope(mode="articles",
        article_ids=("a000",), allow_v12_fixture_state=True)),)


def read_approval(api, selected, source_path, **changes):
    values = dict(reference="fixture-read-only", source_path=str(source_path),
        selection_sha256=api.selection_digest(selected, profile_id="fixture",
                                              source_store_id="store"),
        expires_at=EXPIRY)
    return api.RealReadApproval(**(values | changes))


def cases(api, n=1, *, case_id="case1", article_id="a1"):
    article = make_article(n).model_copy(update={"article_id": article_id})
    return (api.RealCase(id=case_id, packet=packet_for((article,), event=False)),)


def assets_for(tmp_path):
    return ReviewAssets(resolve_review_root(profile_id="fixture", override=tmp_path / "assets"), "fixture")


def image_approval(api, selected, assets, **changes):
    values = dict(reference="fixture-image-only", inventory_sha256=api.inventory(selected)["sha256"],
        assets_root=str(assets.root), batch_id="real-fixture", expires_at=EXPIRY, max_bytes=1024 * 1024)
    return api.RealImageApproval(**(values | changes))


def unavailable_images(article):
    return ImagePreparation(article_id=article.article_id, batch_id="real-fixture",
        input_sha256=hashlib.sha256(article.model_dump_json().encode()).hexdigest(),
        images=tuple(PreparedImage(ref_id=ref.id, source_url=ref.url, observed_at=NOW,
                                  failure_code="image_unavailable") for ref in article.images),
        body_coverage=article.body_coverage, reference_coverage=article.reference_coverage,
        gaps=("image_unavailable",) if article.images else (), complete=not article.images)


class FakeTransport:
    def __init__(self, *, missing=()):
        self.calls = []
        self.missing = set(missing)

    def fetch(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if url in self.missing:
            raise TimeoutError("fixture unavailable")
        return ImageResponse(data=raster(), media_type="image/png", final_url=url)


class FakeDecoder:
    def __init__(self):
        self.calls = []

    def decode(self, data, *, max_pixels):
        self.calls.append((data, max_pixels))
        pixels = bytes((19, 83, 167, 255)) * 48
        return DecodedRaster(pixels=pixels, width=8, height=6, media_type="image/png",
            decoded_pixel_sha256=hashlib.sha256(pixels).hexdigest(), peak_rss_bytes=1)


def forbidden(*args, **kwargs):
    pytest.fail("unexpected source, filesystem, network, or decoder access")


class UnreadableConnection:
    execute = forbidden

    @property
    def in_transaction(self):
        forbidden()


def test_public_records_are_closed_frozen_and_approvals_are_in_memory_types(tmp_path):
    api = runtime_api()
    selected = selections(api)
    case = cases(api)[0]
    for record, field, value in ((selected[0], "id", "other"), (case, "id", "other")):
        with pytest.raises(ValueError):
            setattr(record, field, value)
        with pytest.raises(ValueError):
            type(record).model_validate(record.model_dump() | {"unexpected": True})
    approval = read_approval(api, selected, tmp_path / "fixture.db")
    assert is_dataclass(approval) and approval.purpose == "real_source_read"
    with pytest.raises(AttributeError):
        approval.reference = "changed"
    assert not hasattr(api.RealReadApproval, "model_validate_json")
    assert not hasattr(api.RealImageApproval, "model_validate_json")


def test_selection_digest_binds_case_scope_profile_and_store():
    api = runtime_api()
    selected = selections(api)
    digest = api.selection_digest(selected, profile_id="fixture", source_store_id="store")
    assert len(digest) == 64
    assert digest == api.selection_digest(selected, profile_id="fixture", source_store_id="store")
    variants = (
        ((selected[0].model_copy(update={"id": "case2"}),), "fixture", "store"),
        ((api.CaseSelection(id="case1", scope=ReviewScope(mode="articles", article_ids=("a001",))),),
         "fixture", "store"),
        (selected, "other", "store"), (selected, "fixture", "other"),
    )
    for value, profile, store in variants:
        assert api.selection_digest(value, profile_id=profile, source_store_id=store) != digest


@pytest.mark.parametrize("fault", ["missing", "mapping", "other_type", "purpose", "digest",
                                   "reference", "expired", "naive_expiry", "naive_now", "relative_path"])
def test_read_approval_rejected_before_any_connection_access(tmp_path, fault):
    api = runtime_api()
    selected = selections(api)
    approval = read_approval(api, selected, tmp_path / "fixture.db")
    now = NOW
    if fault == "missing":
        approval = None
    elif fault == "mapping":
        approval = asdict(approval)
    elif fault == "other_type":
        approval = object()
    elif fault == "naive_now":
        now = NOW.replace(tzinfo=None)
    else:
        changes = {
            "purpose": dict(purpose="real_image_fetch"), "digest": dict(selection_sha256="0" * 64),
            "reference": dict(reference=""), "expired": dict(expires_at=NOW),
            "naive_expiry": dict(expires_at=EXPIRY.replace(tzinfo=None)),
            "relative_path": dict(source_path="fixture.db"),
        }
        approval = replace(approval, **changes[fault])
    with pytest.raises(ValueError):
        api.freeze_cases(UnreadableConnection(), selections=selected, profile_id="fixture",
                         source_store_id="store", approval=approval, now=now)


def test_freeze_uses_bound_query_only_snapshot_without_ending_transaction(tmp_path):
    api = runtime_api()
    path = tmp_path / "fixture.db"
    writer, _ = create_review_case(path, candidate_count=2)
    writer.close()
    selected = selections(api) + (api.CaseSelection(id="case2", scope=ReviewScope(mode="articles",
        article_ids=("a000", "a001"), allow_v12_fixture_state=True)),)
    approval = read_approval(api, selected, path)
    before = path.read_bytes()
    with read_snapshot(path) as conn:
        frozen = api.freeze_cases(conn, selections=selected, profile_id="fixture",
                                  source_store_id="store", approval=approval, now=NOW)
        assert isinstance(frozen, tuple) and [case.id for case in frozen] == ["case1", "case2"]
        assert conn.in_transaction and conn.total_changes == 0
        assert conn.execute("PRAGMA query_only").fetchone()[0] == 1
    assert path.read_bytes() == before
    counted = api.inventory(frozen)
    assert (counted["cases"], counted["articles"], counted["units"]) == (2, 2, 3)


@pytest.mark.parametrize("fault", ["writable", "no_transaction", "wrong_database"])
def test_connection_guards_precede_selected_source_reads(tmp_path, monkeypatch, fault):
    api = runtime_api()
    path = tmp_path / "approved.db"
    writer, _ = create_review_case(path)
    writer.close()
    other = tmp_path / "other.db"
    writer, _ = create_review_case(other)
    writer.close()
    selected = selections(api)
    approval = read_approval(api, selected, path)
    actual = other if fault == "wrong_database" else path
    conn = sqlite3.connect(actual)
    conn.row_factory = sqlite3.Row
    if fault != "writable":
        conn.execute("PRAGMA query_only=ON")
    if fault != "no_transaction":
        conn.execute("BEGIN")
    statements = []
    conn.set_trace_callback(statements.append)
    monkeypatch.setattr(api, "freeze_review_input", forbidden)
    try:
        with pytest.raises(ValueError):
            api.freeze_cases(conn, selections=selected, profile_id="fixture", source_store_id="store",
                             approval=approval, now=NOW)
        assert not any(statement.lstrip().upper().startswith("SELECT") for statement in statements)
    finally:
        conn.close()


def test_inventory_reuses_shared_articles_but_counts_production_target_units():
    api = runtime_api()
    first = cases(api, n=2)[0]
    target = first.packet.scope.targets[0]
    scope = first.packet.scope.model_copy(update={"targets": (target, target.model_copy(update={"period_id": None}))})
    first = api.RealCase(id=first.id, packet=first.packet.model_copy(update={"scope": scope}))
    article = make_article(0).model_copy(update={"article_id": "a2"})
    second = api.RealCase(id="case2", packet=packet_for((first.packet.articles[0], article)))
    counted = api.inventory((first, second))
    assert (counted["cases"], counted["articles"], counted["units"]) == (2, 2, 3)
    assert counted["max_images_per_article"] == 2
    assert (counted["profile_id"], counted["source_store_id"]) == ("fixture", "store")
    copied = tuple(api.RealCase.model_validate_json(case.model_dump_json()) for case in (first, second))
    assert api.inventory(copied) == counted
    renamed = first.model_copy(update={"id": "renamed"})
    assert api.inventory((renamed, second))["sha256"] != counted["sha256"]


@pytest.mark.parametrize("fault", ["empty", "duplicate_case", "profile", "store", "body", "metadata",
                                   "missing_projected_article", "forged_scope"])
def test_inventory_rejects_conflicting_or_unresolvable_cases(fault):
    api = runtime_api()
    first = cases(api)[0]
    second = first.model_copy(update={"id": "case2"})
    selected = (first, second)
    if fault == "empty":
        selected = ()
    elif fault == "duplicate_case":
        selected = (first, first)
    else:
        packet = second.packet
        if fault in {"profile", "store"}:
            packet = packet.model_copy(update={"profile_id" if fault == "profile" else "source_store_id": "other"})
        elif fault in {"body", "metadata"}:
            original = packet.articles[0]
            changed = (make_article(1, body="Different retained source.") if fault == "body"
                       else original.model_copy(update={"title": "Different metadata"}))
            packet = packet.model_copy(update={"articles": (changed,)})
        elif fault == "missing_projected_article":
            packet = packet.model_copy(update={"articles": ()})
        else:
            packet = packet.model_copy(update={"scope": packet.scope.model_copy(update={"article_ids": ("a1", "a1")})})
        selected = (first, second.model_copy(update={"packet": packet}))
    with pytest.raises(ValueError):
        api.inventory(selected)


def test_prepared_manifest_is_pure_closed_and_keeps_partial_evidence(tmp_path, monkeypatch):
    api = runtime_api()
    selected = cases(api)
    images = (unavailable_images(selected[0].packet.articles[0]),)
    root = tmp_path / "not-created"
    monkeypatch.setattr(ReviewAssets, "__init__", forbidden)
    monkeypatch.setattr(ReviewAssets, "read_blob", forbidden)
    monkeypatch.setattr(sqlite3, "connect", forbidden)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(Path, "open", forbidden)
    prepared = api.PreparedRealInput(cases=selected, images=images, assets_root=str(root), profile_id="fixture")
    assert prepared.cases == selected and prepared.images == images
    assert not prepared.images[0].complete and prepared.images[0].gaps == ("image_unavailable",)
    assert not root.exists()
    with pytest.raises(ValueError):
        prepared.profile_id = "other"
    with pytest.raises(ValueError):
        api.PreparedRealInput.model_validate(prepared.model_dump() | {"unexpected": True})


@pytest.mark.parametrize("fault", ["missing", "duplicate", "extra", "profile", "input_hash", "missing_ref",
                                   "unknown_ref", "source_url", "body_coverage", "reference_coverage",
                                   "forged_complete", "relative_root"])
def test_prepared_manifest_rejects_unbound_preparation(tmp_path, fault):
    api = runtime_api()
    selected = cases(api)
    image = unavailable_images(selected[0].packet.articles[0])
    images, profile, root = (image,), "fixture", str(tmp_path / "assets")
    if fault == "missing":
        images = ()
    elif fault == "duplicate":
        images = (image, image)
    elif fault == "extra":
        images = (image, image.model_copy(update={"article_id": "extra"}))
    elif fault == "profile":
        profile = "other"
    elif fault == "relative_root":
        root = "assets"
    else:
        changes = {
            "input_hash": dict(input_sha256="0" * 64), "missing_ref": dict(images=()),
            "unknown_ref": dict(images=(image.images[0].model_copy(update={"ref_id": "unknown"}),)),
            "source_url": dict(images=(image.images[0].model_copy(update={"source_url": "https://example.invalid/other.png"}),)),
            "body_coverage": dict(body_coverage=image.body_coverage.model_copy(update={"completeness": "unknown"})),
            "reference_coverage": dict(reference_coverage=image.reference_coverage.model_copy(update={"gaps": ("changed",)})),
            "forged_complete": dict(complete=True, gaps=()),
        }
        images = (image.model_copy(update=changes[fault]),)
    with pytest.raises(ValueError):
        api.PreparedRealInput(cases=selected, images=images, assets_root=root, profile_id=profile)


@pytest.mark.parametrize("fault", ["missing", "mapping", "read_approval", "purpose", "digest", "reference",
                                   "expired", "naive_expiry", "naive_now", "destination", "profile",
                                   "zero_bytes", "negative_bytes", "boolean_bytes", "excess_bytes"])
def test_image_approval_fails_before_fetch_decode_or_asset_use(tmp_path, monkeypatch, fault):
    api = runtime_api()
    selected = cases(api)
    assets = assets_for(tmp_path)
    approval = image_approval(api, selected, assets)
    transport, decoder, now = FakeTransport(), FakeDecoder(), NOW
    if fault == "missing":
        approval = None
    elif fault == "mapping":
        approval = asdict(approval)
    elif fault == "read_approval":
        approval = read_approval(api, selections(api), tmp_path / "fixture.db")
    elif fault == "naive_now":
        now = NOW.replace(tzinfo=None)
    elif fault == "profile":
        assets = ReviewAssets(resolve_review_root(profile_id="other", override=tmp_path / "other"), "other")
        approval = replace(approval, assets_root=str(assets.root))
    else:
        changes = {
            "purpose": dict(purpose="real_source_read"), "digest": dict(inventory_sha256="0" * 64),
            "reference": dict(reference=""), "expired": dict(expires_at=NOW),
            "naive_expiry": dict(expires_at=EXPIRY.replace(tzinfo=None)),
            "destination": dict(assets_root=str(tmp_path / "unapproved")),
            "zero_bytes": dict(max_bytes=0), "negative_bytes": dict(max_bytes=-1),
            "boolean_bytes": dict(max_bytes=True), "excess_bytes": dict(max_bytes=64 * 1024 * 1024 + 1),
        }
        approval = replace(approval, **changes[fault])
    monkeypatch.setattr(assets, "assert_usable", forbidden)
    monkeypatch.setattr(assets, "put_blob_before", forbidden)
    monkeypatch.setattr(api, "prepare_article_images", forbidden)
    with pytest.raises(ValueError):
        api.prepare_images(selected, assets=assets, approval=approval,
                           transport=transport, decoder=decoder, now=now)
    assert not transport.calls and not decoder.calls


def test_image_byte_limit_is_required_not_implicitly_funded(tmp_path):
    api = runtime_api()
    selected = cases(api)
    assets = assets_for(tmp_path)
    values = asdict(image_approval(api, selected, assets))
    del values["max_bytes"]
    with pytest.raises(TypeError):
        api.RealImageApproval(**values)


def test_twenty_one_references_rejects_entire_preparation_before_first_fetch(tmp_path, monkeypatch):
    api = runtime_api()
    selected = cases(api, 1) + cases(api, 21, case_id="case2", article_id="a2")
    assets = assets_for(tmp_path)
    approval = image_approval(api, selected, assets)
    assert api.inventory(selected)["max_images_per_article"] == 21
    monkeypatch.setattr(api, "prepare_article_images", forbidden)
    with pytest.raises(ValueError):
        api.prepare_images(selected, assets=assets, approval=approval,
                           transport=FakeTransport(), decoder=FakeDecoder(), now=NOW)
    preparations = tuple(unavailable_images(case.packet.articles[0]) for case in selected)
    with pytest.raises(ValueError):
        api.PreparedRealInput(cases=selected, images=preparations,
                              assets_root=str(assets.root), profile_id="fixture")


@pytest.mark.parametrize("missing", [False, True])
def test_twelve_images_preserve_normal_complete_or_partial_preparation(tmp_path, monkeypatch, missing):
    api = runtime_api()
    selected = cases(api, 12)
    selected += (selected[0].model_copy(update={"id": "case2"}),)
    assets = assets_for(tmp_path)
    approval = image_approval(api, selected, assets)
    assert is_dataclass(approval) and approval.purpose == "real_image_fetch"
    article = selected[0].packet.articles[0]
    transport = FakeTransport(missing=(article.images[-1].url,) if missing else ())
    decoder = FakeDecoder()
    calls = []
    original = api.prepare_article_images

    def observed(value, **kwargs):
        calls.append((value, kwargs))
        return original(value, **kwargs)

    monkeypatch.setattr(api, "prepare_article_images", observed)
    monkeypatch.setattr(socket, "create_connection", forbidden)
    monkeypatch.setattr(socket.socket, "connect", forbidden)
    prepared = api.prepare_images(selected, assets=assets, approval=approval,
                                  transport=transport, decoder=decoder, now=NOW)
    assert isinstance(prepared, api.PreparedRealInput)
    assert prepared.cases == selected and len(prepared.images) == len(calls) == 1
    value, kwargs = calls[0]
    assert value == article and kwargs["transport"] is transport and kwargs["decoder"] is decoder
    auth = kwargs["authorization"]
    assert auth["profile_id"] == "fixture" and auth["batch_id"] == approval.batch_id
    assert auth["input_sha256"] == hashlib.sha256(article.model_dump_json().encode()).hexdigest()
    assert auth["operation"] == "fresh" and auth["expires_at"] == EXPIRY
    assert auth["max_bytes"] == approval.max_bytes == 1024 * 1024
    assert len(transport.calls) == 12 and len(decoder.calls) == 12 - int(missing)
    result = prepared.images[0]
    assert len(result.images) == 12 and result.complete is not missing
    assert result.body_coverage == article.body_coverage
    assert result.reference_coverage == article.reference_coverage
    if missing:
        assert result.images[-1].failure_code == "image_unavailable"
        assert result.images[-1].decoded_pixel_sha256 is None and "image_unavailable" in result.gaps
    else:
        assert not result.gaps and all(image.failure_code is None for image in result.images)
    assert prepared.assets_root == str(assets.root) and prepared.profile_id == assets.profile_id


@pytest.mark.parametrize("expiry_point", ["preflight", "between_articles", "still_valid"])
def test_image_approval_rechecked_before_each_distinct_article(monkeypatch, expiry_point):
    api = runtime_api()
    selected = cases(api) + cases(api, case_id="case2", article_id="a2")
    assets = SimpleNamespace(root=Path("/fixture-only/assets/fixture"), profile_id="fixture")
    approval = image_approval(api, selected, assets, expires_at=NOW + timedelta(seconds=2))
    clock, calls = [1000.0], []
    original_inventory = api.inventory

    def timed_inventory(value):
        result = original_inventory(value)
        clock[0] += 2.0 if expiry_point == "preflight" else 0.0
        return result

    def prepare(article, **kwargs):
        calls.append(article.article_id)
        clock[0] += 2.0 if expiry_point == "between_articles" else 0.5
        return unavailable_images(article)

    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(api, "inventory", timed_inventory)
    monkeypatch.setattr(api, "prepare_article_images", prepare)
    transport, decoder = SimpleNamespace(fetch=forbidden), SimpleNamespace(decode=forbidden)
    if expiry_point == "still_valid":
        prepared = api.prepare_images(selected, assets=assets, approval=approval,
                                      transport=transport, decoder=decoder, now=NOW)
        assert calls == ["a1", "a2"]
        assert [image.article_id for image in prepared.images] == ["a1", "a2"]
    else:
        with pytest.raises(ValueError, match="trial_real_approval_expired"):
            api.prepare_images(selected, assets=assets, approval=approval,
                               transport=transport, decoder=decoder, now=NOW)
        assert calls == ([] if expiry_point == "preflight" else ["a1"])


def test_image_preparer_receives_elapsed_now_without_aborting_admitted_article(monkeypatch):
    api = runtime_api()
    selected = cases(api) + cases(api, case_id="case2", article_id="a2")
    assets = SimpleNamespace(root=Path("/fixture-only/assets/fixture"), profile_id="fixture")
    approval = image_approval(api, selected, assets, expires_at=NOW + timedelta(seconds=2))
    clock, admitted_at = [1000.0], []
    original_inventory = api.inventory

    def timed_inventory(value):
        result = original_inventory(value)
        clock[0] += 0.25
        return result

    def prepare(article, **kwargs):
        admitted_at.append(kwargs["now"])
        assert kwargs["authorization"]["expires_at"] == approval.expires_at
        clock[0] += 0.5 if article.article_id == "a1" else 2.0
        return unavailable_images(article)

    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(api, "inventory", timed_inventory)
    monkeypatch.setattr(api, "prepare_article_images", prepare)
    prepared = api.prepare_images(selected, assets=assets, approval=approval,
        transport=SimpleNamespace(fetch=forbidden), decoder=SimpleNamespace(decode=forbidden), now=NOW)
    assert admitted_at == [NOW + timedelta(seconds=0.25), NOW + timedelta(seconds=0.75)]
    assert len(prepared.images) == 2
    assert clock[0] == 1002.75


@pytest.mark.parametrize("expiry_point", ["preflight", "between_cases", "still_valid"])
def test_read_approval_rechecked_before_each_case_without_real_sql(monkeypatch, expiry_point):
    api = runtime_api()
    frozen = cases(api, n=0) + cases(api, n=0, case_id="case2", article_id="a2")
    selected = tuple(api.CaseSelection(id=case.id, scope=case.packet.scope) for case in frozen)
    source_path = "/fixture-only/source.db"
    approval = read_approval(api, selected, source_path, expires_at=NOW + timedelta(seconds=2))
    clock, reads = [1000.0], []
    original_digest = api.selection_digest

    class Snapshot:
        in_transaction = True

        def execute(self, statement):
            if statement == "PRAGMA query_only":
                return SimpleNamespace(fetchone=lambda: (1,))
            if statement == "PRAGMA database_list":
                return ((0, "main", source_path),)
            pytest.fail("unexpected selected-source SQL")

    def timed_digest(value, **kwargs):
        result = original_digest(value, **kwargs)
        clock[0] += 2.0 if expiry_point == "preflight" else 0.0
        return result

    def freeze(conn, *, scope, profile_id, source_store_id):
        assert conn.in_transaction and (profile_id, source_store_id) == ("fixture", "store")
        reads.append(scope.article_ids)
        clock[0] += 2.0 if expiry_point == "between_cases" else 0.5
        return next(case.packet for case in frozen if case.packet.scope == scope)

    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(api, "selection_digest", timed_digest)
    monkeypatch.setattr(api, "sqlite3", SimpleNamespace(Connection=Snapshot))
    monkeypatch.setattr(api, "freeze_review_input", freeze)
    if expiry_point == "still_valid":
        result = api.freeze_cases(Snapshot(), selections=selected, profile_id="fixture",
                                  source_store_id="store", approval=approval, now=NOW)
        assert result == frozen and reads == [("a1",), ("a2",)]
    else:
        with pytest.raises(ValueError, match="trial_real_approval_expired"):
            api.freeze_cases(Snapshot(), selections=selected, profile_id="fixture",
                             source_store_id="store", approval=approval, now=NOW)
        assert reads == ([] if expiry_point == "preflight" else [("a1",)])
