"""Semantic fences using disposable Task 1 snapshots, never live stores."""

from copy import deepcopy
import hashlib
import importlib
import json

import pytest

from src.sa import article_review_evidence as evidence
from tests.sa_article_review_fixtures import (
    accepted_link, create_review_case, create_same_identity_period_case, install_owner_read_fixture, read_snapshot,
)
from tests.sa_period_article_fixtures import article


GENERATION = dict(provider="fixture", model="fixture-model", auth_mode="api_key",
    credential_reference="fixture-credential", adapter_version="1", prompt_version="1",
    schema_version="1", validator_version="1", parameters=dict(max_output_tokens=2048))


def test_max_effort_generation_roundtrips_without_omission():
    generation = {**GENERATION, "parameters": dict(max_output_tokens=8192, effort="max")}
    assert api()._generation(generation) == generation


def api():
    assert importlib.util.find_spec("src.sa.article_review_fingerprints"), "missing semantic fingerprints"
    return importlib.import_module("src.sa.article_review_fingerprints")


def freeze(path, scope):
    with read_snapshot(path) as conn:
        return evidence.freeze_review_input(conn, scope=scope,
            profile_id="fixture-profile", source_store_id="fixture-store")


@pytest.fixture
def case(tmp_path):
    path = tmp_path / "fixture.db"
    writer, projection = create_review_case(path, candidate_count=2,
        body="Retained revenue analysis.\n\n![chart](https://static.seekingalpha.com/chart.png)",
        install_review_schema=install_owner_read_fixture)
    pid = next(iter(projection.periods))
    writer.execute("UPDATE sa_articles SET body_markdown='Second article narrative.' WHERE article_id='a001'")
    lid = accepted_link(writer, source="auto")
    writer.execute("INSERT INTO sa_article_link_provenance VALUES (?, 'model-1', NULL)", (lid,))
    writer.execute("INSERT INTO sa_pick_article_decisions "
        "(lineage_id,article_id,role,event_anchor_date,decision,reason_code,decided_at) "
        "VALUES (70,'a000','entry','2026-10-15','rejected','human_rejected','clock')")
    writer.execute("INSERT INTO sa_article_background_relations "
        "(relation_id,article_id,level,target_key,identity_id,period_id,tier,model_decision_id,source_version_sha256) "
        "VALUES ('bg-1','a000','stock','QXAT','QXAT',?,'background','model-1',?)", (pid, "a" * 64))
    writer.execute("INSERT INTO sa_article_review_suppressions "
        "(suppression_id,scope,article_id,level,target_key,identity_id,period_id,kind,role,event_id,"
        "source_version_sha256,blocks_stock_promotion,actor,decision_id) "
        "VALUES ('sup-1','relationship','a000','stock','QXAT','QXAT',?,'stock','entry',?,?,1,'human','human-1')",
        (pid, evidence.EventKey(lineage_id=70, period_id=pid, role="entry", event_anchor_date="2026-10-15").event_id, "a" * 64))
    writer.execute("INSERT INTO sa_article_focus_overrides VALUES (?,'a000','human',1,NULL)", (pid,))
    writer.execute("INSERT INTO sa_article_comments(article_id,comment_id,comment_text,upvotes) "
                   "VALUES ('a000','comment-1','Comment outside review evidence',0)")
    writer.commit()
    scope = evidence.ReviewScope(mode="events", event_keys=(evidence.EventKey(
        lineage_id=70, period_id=pid, role="entry", event_anchor_date="2026-10-15"),))
    yield path, writer, scope, lid
    writer.close()


def versions(packet):
    return tuple(dict(ref_id=ref.id, blob_sha256="b" * 64, decoded_pixel_sha256="c" * 64,
                      decoder_version="pillow-11_3_0-v1")
                 for a in packet.articles for ref in a.images)


@pytest.mark.parametrize("mode", ["current-target", "article-only", "history-only"])
def test_retired_renamed_history_stays_in_fence_without_current_authority(tmp_path, mode):
    from tests.test_sa_article_review_schema import renamed_retirement_case, PROFILE, SOURCE, AT

    conn, pid = renamed_retirement_case(tmp_path)
    try:
        conn.execute("UPDATE sa_article_background_relations SET revoked_at=?", (AT,))
        conn.execute("UPDATE sa_article_review_suppressions SET released_at=?", (AT,))
        conn.commit()
        targets = (evidence.ResearchTarget(level="stock", target_key="NEW", identity_id="NEW", period_id=pid),) if mode == "current-target" else ()
        scope = evidence.ReviewScope(mode="links", background_relation_ids=("relation-1",)) if mode == "history-only" else \
            evidence.ReviewScope(mode="articles", article_ids=("a000",), targets=targets)
        conn.execute("BEGIN")
        packet = evidence.freeze_review_input(conn, scope=scope, profile_id=PROFILE, source_store_id=SOURCE)
        uid = api().unit_id_for("background_relation", "relation-1") if mode == "history-only" else api().unit_id_for("article", "a000")
        context, _ = api()._project(packet, uid)
        assert context["background_relations"][0]["data"]["identity_id"] == "QXAT"
        assert context["background_relations"][0]["data"]["revoked_at"]
        assert {p["identity_id"] for p in context["periods"]} == ({"NEW"} if targets else set())
        assert {i["identity_id"] for i in context["identities"]} == ({"NEW"} if targets else set())
        before = api().decision_fingerprint(packet, unit_id=uid, image_versions=())
        before_comparison = comparison(packet, unit_id=uid)
        changed = packet.model_copy(update={"background_relations": (
            changed_row(packet.background_relations[0], reason="changed historical evidence"),)})
        assert api().decision_fingerprint(changed, unit_id=uid, image_versions=()) != before
        assert comparison(changed, unit_id=uid) != before_comparison
        if mode != "history-only":
            assert context["suppressions"][0]["data"]["identity_id"] == "QXAT"
            changed = packet.model_copy(update={"suppressions": (changed_row(packet.suppressions[0], actor="changed-actor"),)})
            assert api().decision_fingerprint(changed, unit_id=uid, image_versions=()) != before
            assert comparison(changed, unit_id=uid) != before_comparison
        assert not context["stock_links"]
    finally:
        conn.close()


def fingerprint(packet, images=None, unit_id=None):
    return api().decision_fingerprint(packet, unit_id=unit_id or packet.events[0].event_id,
                                      image_versions=versions(packet) if images is None else images)


def test_bulk_fences_equal_individual_fences_and_still_detect_each_source(case):
    path, writer, scope, _ = case
    packet = freeze(path, scope)
    uid = packet.events[0].event_id
    assert api().decision_fingerprints(packet, unit_ids=(uid,), image_versions=versions(packet)) == {
        uid: fingerprint(packet)}
    writer.execute("UPDATE sa_articles SET title='Changed retained source' WHERE article_id='a001'")
    writer.commit()
    changed = freeze(path, scope)
    assert api().decision_fingerprints(changed, unit_ids=(uid,), image_versions=versions(changed)) != {
        uid: fingerprint(packet)}
    with pytest.raises(ValueError, match="exactly one explicit selection"):
        api().decision_fingerprints(packet, unit_ids=("0" * 64,), image_versions=())


def test_bulk_validation_does_not_rebuild_a_schema_per_unit(monkeypatch):
    from tests.test_sa_article_review_decisions import packet_for
    from tests.test_sa_article_review_dossiers import make_article
    packet = packet_for(tuple(make_article(0).model_copy(update={"article_id": f"synthetic-{i}"})
                              for i in range(10)), event=False)
    packet = packet.model_copy(update={"scope": packet.scope.model_copy(update={
        "article_ids": tuple(a.article_id for a in packet.articles)})})
    module = api()
    def forbidden(*args, **kwargs):
        raise AssertionError("recompiled a per-unit schema")
    monkeypatch.setattr(module, "TypeAdapter", forbidden)
    units = tuple(uid for uid, _, _ in module.article_units(packet.scope))
    result = module.decision_fingerprints(packet, unit_ids=units, image_versions=())
    assert len(result) == 10 and result == {uid: fingerprint(packet, images=(), unit_id=uid) for uid in units}


def changed_row(row, **changes):
    return row.model_copy(update={"data_json": json.dumps({**row.data, **changes}, allow_nan=False)})


def test_comment_churn_does_not_drift_but_source_or_human_changes_do(case):
    path, writer, scope, _ = case
    original = freeze(path, scope)
    before = fingerprint(original)
    writer.execute("UPDATE sa_articles SET comments_count=17,fetched_at='later',"
                   "updated_at='later',comment_backfill_pending=1,comment_recovery_state='pending',"
                   "comment_scan_attempted_at='later',comments_fetched_at='later'")
    writer.execute("UPDATE sa_article_comments SET upvotes=9,comment_text='Changed comment',fetched_at='later'")
    writer.commit()
    assert fingerprint(freeze(path, scope)) == before
    for collection in ("rejections", "suppressions", "overrides", "background_relations", "owner_decisions"):
        rows = getattr(original, collection)
        changed = tuple(changed_row(r, comments_count=99, upvotes=77, fetched_at="later",
                                   updated_at="later", scanned_at="later", decided_at="later") for r in rows)
        assert fingerprint(original.model_copy(update={collection: changed})) == before, collection
    period = original.periods[0]
    clocks = period.model_copy(update={"facts": changed_row(period.facts, first_observed_at="later"),
        "tranches": tuple(changed_row(r, last_current_at="later") for r in period.tranches)})
    assert fingerprint(original.model_copy(update={"periods": (clocks,)})) == before
    unrelated = period.model_copy(update={"period_id": "unrelated", "identity_id": "OTHER",
        "facts": changed_row(period.facts, source="unrelated-source")})
    assert fingerprint(original.model_copy(update={"periods": (*original.periods, unrelated)})) == before
    for field, value in dict(body="different retained body", title="new title", article_type="Recap",
        ticker="OTHER", list_ticker="OTHER", detail_ticker="OTHER", author="other author",
        publication_value="2026-10-16", publication_precision="unknown").items():
        a = original.articles[0].model_copy(update={field: value})
        assert fingerprint(original.model_copy(update={"articles": (a, *original.articles[1:])})) != before, field
    writer.execute("UPDATE sa_pick_lineages SET symbol_key='CHANGED' WHERE lineage_id=70")
    writer.commit()
    assert fingerprint(freeze(path, scope)) != before
    for collection, field, value in (
        ("rejections", "reason_code", "new-human-rejection"),
        ("suppressions", "released_at", "now"),
        ("suppressions", "blocks_stock_promotion", 0),
        ("overrides", "article_id", None),
        ("overrides", "revision", 2),
        ("background_relations", "target_key", "OTHER"),
        ("background_relations", "tier", "incidental"),
        ("background_relations", "source_version_sha256", "d" * 64),
        ("background_relations", "human_decision_id", "human-1"),
        ("background_relations", "revoked_at", "now"),
        ("owner_decisions", "revoked_at", "now"),
        ("owner_decisions", "supersedes_decision_id", "earlier-decision"),
        ("owner_decisions", "output_sha256", "d" * 64),
    ):
        rows = getattr(original, collection)
        updated = (changed_row(rows[0], **{field: value}), *rows[1:])
        assert fingerprint(original.model_copy(update={collection: updated})) != before, (collection, field)
    link = original.stock_links[0]
    for field, value in (("role", "update"), ("source", "user"), ("human_protected", True)):
        assert fingerprint(original.model_copy(update={"stock_links": (link.model_copy(update={field: value}),)})) != before
    for field, value in (("human_decision_id", "human-1"), ("model_decision_id", "human-1")):
        updated = link.model_copy(update={"provenance": changed_row(link.provenance, **{field: value})})
        assert fingerprint(original.model_copy(update={"stock_links": (updated,)})) != before
    assert fingerprint(original, ({**versions(original)[0], "blob_sha256": "d" * 64},)) != before
    assert fingerprint(original.model_copy(update={"rejections": ()})) != before


def comparison(packet, unit_id=None, generation=None):
    hashes = tuple(api().dossier_key(a, image_versions=tuple(v for v in versions(packet)
        if v["ref_id"] in {r.id for r in a.images}), generation=GENERATION) for a in packet.articles)
    return api().comparison_key({"packet": packet.model_dump(), "unit_id": unit_id or packet.events[0].event_id},
        dossier_hashes=hashes, generation=generation or GENERATION)


def test_dossier_reuse_does_not_reuse_period_mapping(case):
    path, _, scope, _ = case
    original = freeze(path, scope)
    p = original.periods[0]
    changed = original.model_copy(update={"periods": (p.model_copy(update={
        "facts": changed_row(p.facts, state="closed", exit_date="2026-10-17")}),)})
    a = original.articles[0]
    assert api().dossier_key(a, image_versions=versions(original), generation=GENERATION) == api().dossier_key(
        changed.articles[0], image_versions=versions(changed), generation=GENERATION)
    assert comparison(original) != comparison(changed)
    assert fingerprint(original) != fingerprint(changed)


@pytest.mark.parametrize("change", ["new", "eligible", "canonical", "count", "limit", "company"])
def test_candidate_query_membership_and_inputs_drift(case, change):
    path, writer, scope, _ = case
    article(writer, "rival", "OTHER", "2020-01-01")
    writer.commit()
    original = freeze(path, scope)
    if change == "new":
        article(writer, "new-rival", "OTHER", "2026-10-15")
    elif change == "eligible":
        writer.execute("UPDATE sa_articles SET published_date='2026-10-15' WHERE article_id='rival'")
    elif change == "canonical":
        writer.execute("UPDATE sa_alpha_picks SET canonical_article_id='rival'")
    writer.commit()
    updated = freeze(path, scope)
    if change == "limit":
        updated = freeze(path, scope.model_copy(update={"candidate_limit": 19}))
    if change in {"count", "company"}:
        event = updated.events[0].model_copy(update={"candidate_count": 3} if change == "count" else {"company": "New company"})
        updated = updated.model_copy(update={"events": (event,)})
    assert fingerprint(original) != fingerprint(updated)
    assert comparison(original) != comparison(updated)


@pytest.mark.parametrize("kind", ["article", "stock_link", "background_relation"])
def test_unit_ids_are_canonical_selected_and_mode_consistent(case, kind):
    path, _, _, lid = case
    key = {"article": "a000", "stock_link": lid, "background_relation": "bg-1"}[kind]
    selection = {"article": {"article_ids": (key,)}, "stock_link": {"link_ids": (key,)},
                 "background_relation": {"background_relation_ids": (key,)}}[kind]
    scope = evidence.ReviewScope(mode="articles" if kind == "article" else "links", **selection)
    packet = freeze(path, scope)
    uid = hashlib.sha256(json.dumps(["sa-review-unit-v1", kind, key], separators=(",", ":")).encode()).hexdigest()
    assert api().unit_id_for(kind, key) == uid
    assert len(fingerprint(packet, unit_id=uid)) == 64
    with pytest.raises(ValueError):
        fingerprint(packet, unit_id=key)
    with pytest.raises(ValueError):
        fingerprint(packet, unit_id=api().unit_id_for(kind, "unselected"))


def test_unrelated_units_and_authority_do_not_pollute_event(case):
    path, _, scope, _ = case
    original = freeze(path, scope)
    event = original.events[0]
    other_key = event.key.model_copy(update={"lineage_id": 99, "period_id": "other"})
    other_event = event.model_copy(update={"event_id": other_key.event_id, "key": other_key,
                                          "candidate_article_ids": ()})
    other_link = original.stock_links[0].model_copy(update={"link_id": "other", "article_id": "elsewhere",
        "lineage_id": 99, "period_id": "other"})
    extras = dict(events=(*original.events, other_event), stock_links=(*original.stock_links, other_link),
        scope=scope.model_copy(update={"event_keys": (*scope.event_keys, other_key)}),
        rejections=(*original.rejections, changed_row(original.rejections[0], lineage_id=99, article_id="elsewhere")),
        overrides=(*original.overrides, changed_row(original.overrides[0], period_id="other")),
        owner_decisions=(*original.owner_decisions, original.owner_decisions[0].model_copy(update={"key": "unused"})))
    assert fingerprint(original.model_copy(update=extras)) == fingerprint(original)


@pytest.mark.parametrize("field,value", [
    ("provider", "other"), ("model", "other"), ("auth_mode", "oauth"),
    ("credential_reference", "other-credential"), ("adapter_version", "2"), ("prompt_version", "2"),
    ("schema_version", "2"), ("validator_version", "2"), ("parameters", {"max_output_tokens": 1024}),
])
def test_generation_route_and_parameters_bind_both_cache_domains(case, field, value):
    packet = freeze(case[0], case[2])
    a = packet.articles[0]
    altered = {**GENERATION, field: value}
    assert api().dossier_key(a, image_versions=versions(packet), generation=GENERATION) != api().dossier_key(
        a, image_versions=versions(packet), generation=altered)
    assert comparison(packet) != comparison(packet, generation=altered)


@pytest.mark.parametrize("extra", [
    {"api_key": "not-a-real-secret"}, {"headers": {"Authorization": "secret"}},
    {"context": {"period": "one"}}, {"parameters": {"max_output_tokens": 10, "unknown": 1}},
    {"parameters": {"max_output_tokens": 10, "temperature": float("nan")}},
    {"parameters": {"max_output_tokens": True}}, {"credential_reference": "/secret/path"},
])
def test_generation_is_closed_and_rejects_secrets_context_and_nonfinite(case, extra):
    packet = freeze(case[0], case[2])
    with pytest.raises(ValueError):
        api().dossier_key(packet.articles[0], image_versions=versions(packet), generation={**GENERATION, **extra})
    with pytest.raises(ValueError):
        comparison(packet, generation={**GENERATION, **extra})


@pytest.mark.parametrize("change", ["unknown", "url", "nan", "digest", "duplicate", "foreign", "missing"])
def test_image_contract_is_closed_and_reference_bound(case, change):
    packet = freeze(case[0], case[2])
    items = deepcopy(versions(packet))
    if change == "duplicate":
        items = (*items, items[0])
    elif change == "missing":
        del items[0]["blob_sha256"]
    else:
        field, value = {"unknown": ("secret", "value"), "url": ("url", "https://example.invalid"),
            "nan": ("decoder_version", float("nan")), "digest": ("blob_sha256", "not-a-digest"),
            "foreign": ("ref_id", "foreign")}[change]
        items[0][field] = value
    with pytest.raises(ValueError):
        fingerprint(packet, items)
    with pytest.raises(ValueError):
        api().dossier_key(packet.articles[0], image_versions=items, generation=GENERATION)


def test_image_versions_and_missing_pixels_bind_all_relevant_domains(case):
    packet = freeze(case[0], case[2])
    a = packet.articles[0]
    for field, value in (("blob_sha256", "d" * 64), ("decoded_pixel_sha256", "e" * 64), ("decoder_version", "2")):
        items = ({**versions(packet)[0], field: value},)
        assert fingerprint(packet, items) != fingerprint(packet)
        assert api().dossier_key(a, image_versions=items, generation=GENERATION) != api().dossier_key(
            a, image_versions=versions(packet), generation=GENERATION)
    assert fingerprint(packet, ()) != fingerprint(packet)


def test_comparison_rejects_unknown_fields_and_incomplete_dossiers(case):
    packet = freeze(case[0], case[2])
    unit = {"packet": packet.model_dump(), "unit_id": packet.events[0].event_id}
    with pytest.raises(ValueError):
        api().comparison_key({**unit, "unbound_context": "x"}, dossier_hashes=("a" * 64,) * 2, generation=GENERATION)
    for hashes in ((), ("a" * 64,), ("invalid", "a" * 64)):
        with pytest.raises(ValueError):
            api().comparison_key(unit, dossier_hashes=hashes, generation=GENERATION)
    valid = api().comparison_key(unit, dossier_hashes=("a" * 64, "b" * 64), generation=GENERATION)
    assert valid != api().comparison_key(unit, dossier_hashes=("b" * 64, "a" * 64), generation=GENERATION)
    assert valid == api().comparison_key(json.loads(json.dumps(unit)), dossier_hashes=("a" * 64, "b" * 64),
                                        generation=dict(reversed(list(GENERATION.items()))))


def test_article_unit_binds_existing_background_mapping_without_stock_link(case):
    path, writer, _, _ = case
    scope = evidence.ReviewScope(mode="articles", article_ids=("a000",))
    packet = freeze(path, scope)
    uid = api().unit_id_for("article", "a000")
    assert all(link.article_id != "a000" for link in packet.stock_links)
    writer.execute("UPDATE sa_article_background_relations SET tier='incidental'")
    writer.commit()
    changed = freeze(path, scope)
    assert fingerprint(packet, unit_id=uid) != fingerprint(changed, unit_id=uid)
    assert comparison(packet, uid) != comparison(changed, uid)
    p = packet.periods[0]
    changed = packet.model_copy(update={"periods": (p.model_copy(update={
        "facts": changed_row(p.facts, source="human_correction")}),)})
    assert fingerprint(packet, unit_id=uid) != fingerprint(changed, unit_id=uid)


def test_owner_correction_binds_actual_output_not_only_declared_digest(case):
    packet = freeze(case[0], case[2])
    decision = packet.owner_decisions[0]
    changed = packet.model_copy(update={"owner_decisions": (changed_row(decision,
        output_json='{"action":"correct_background"}'), *packet.owner_decisions[1:])})
    assert fingerprint(packet) != fingerprint(changed)
    assert comparison(packet) != comparison(changed)


def test_selected_nonstock_background_never_imports_stock_context(case):
    path, writer, _, _ = case
    writer.execute("UPDATE sa_article_background_relations SET level='portfolio',target_key='portfolio',"
                   "identity_id=NULL,period_id=NULL")
    writer.commit()
    scope = evidence.ReviewScope(mode="links", background_relation_ids=("bg-1",))
    packet = freeze(path, scope)
    uid = api().unit_id_for("background_relation", "bg-1")
    assert packet.periods == packet.identities == packet.events == packet.stock_links == ()
    original = fingerprint(packet, unit_id=uid)
    writer.execute("UPDATE sa_article_background_relations SET human_decision_id='human-1'")
    writer.commit()
    assert fingerprint(freeze(path, scope), unit_id=uid) != original


@pytest.mark.parametrize("field", ["source", "state", "boundary_reasons"])
def test_relevant_period_semantics_not_only_period_id_bind(case, field):
    packet = freeze(case[0], case[2])
    p = packet.periods[0]
    value = ["changed"] if field == "boundary_reasons" else "changed"
    changed = packet.model_copy(update={"periods": (p.model_copy(update={
        "facts": changed_row(p.facts, **{field: value})}),)})
    assert fingerprint(packet) != fingerprint(changed)
    assert comparison(packet) != comparison(changed)


@pytest.mark.parametrize("parameter,value", [
    ("effort", "high"), ("temperature", 0.5), ("top_p", 0.8), ("seed", 17),
    ("stop", ("END",)), ("presence_penalty", 0.5), ("frequency_penalty", 0.5),
])
def test_each_sent_generation_parameter_changes_cache_keys(case, parameter, value):
    packet = freeze(case[0], case[2])
    generation = {**GENERATION, "parameters": {**GENERATION["parameters"], parameter: value}}
    assert comparison(packet) != comparison(packet, generation=generation)
    assert api().dossier_key(packet.articles[0], image_versions=versions(packet), generation=GENERATION) != api().dossier_key(
        packet.articles[0], image_versions=versions(packet), generation=generation)


def test_dossier_excludes_comment_and_reference_observation_clocks(case):
    packet = freeze(case[0], case[2])
    a = packet.articles[0]
    observation = json.loads(a.reference_coverage.observation_json)
    changed = a.model_copy(update={"comment_gaps": ("comments_changed",),
        "reference_coverage": a.reference_coverage.model_copy(update={"observation_json": json.dumps(
            {**observation, "fetched_at": "later", "comments_count": 7})})})
    assert api().dossier_key(a, image_versions=versions(packet), generation=GENERATION) == api().dossier_key(
        changed, image_versions=versions(packet), generation=GENERATION)


@pytest.mark.parametrize("key", [fingerprint, comparison], ids=["apply", "comparison"])
def test_canonical_pointer_change_drifts_with_identical_candidate_results(case, key):
    path, writer, scope, _ = case
    writer.execute("UPDATE sa_alpha_picks SET canonical_article_id='a000' WHERE lineage_id=70")
    writer.commit()
    before = freeze(path, scope)
    writer.execute("UPDATE sa_alpha_picks SET canonical_article_id='a001' WHERE lineage_id=70")
    writer.commit()
    after = freeze(path, scope)
    assert before.events[0].candidate_article_ids == after.events[0].candidate_article_ids == ("a001", "a000")
    assert before.events[0].candidate_count == after.events[0].candidate_count == 2
    assert before.articles == after.articles
    assert before.periods == after.periods
    assert before.stock_links == after.stock_links
    assert key(before) != key(after)


def test_canonical_query_fence_ignores_duplicate_null_and_unrelated_pick_inputs(case):
    path, writer, scope, _ = case
    writer.execute("UPDATE sa_alpha_picks SET canonical_article_id='a000' WHERE lineage_id=70")
    writer.commit()
    before = freeze(path, scope)
    writer.executemany("INSERT INTO sa_alpha_picks "
        "(lineage_id,symbol,company,picked_date,portfolio_status,is_stale,canonical_article_id) "
        "VALUES (70,?,'QXAT Company','2026-10-15','current',1,?)",
        (("DUPLICATE", "a000"), ("NULL-POINTER", None)))
    writer.execute("INSERT INTO sa_pick_lineages VALUES (99,'OTHER','2020-01-01','clock')")
    writer.execute("INSERT INTO sa_alpha_picks(lineage_id,symbol,company,picked_date,canonical_article_id) "
                   "VALUES (99,'OTHER','Other','2020-01-01','a001')")
    writer.execute("UPDATE sa_alpha_picks SET fetched_at='later',updated_at='later',holding_pct=7,raw_data='{}'")
    writer.commit()
    after = freeze(path, scope)
    assert fingerprint(before) == fingerprint(after)
    assert comparison(before) == comparison(after)


@pytest.mark.parametrize("key", [fingerprint, comparison], ids=["apply", "comparison"])
def test_same_identity_neighbor_aliases_do_not_drift_local_unit(tmp_path, key):
    path = tmp_path / "alias-fence.db"
    writer, projection = create_same_identity_period_case(path)
    keys = tuple(evidence.EventKey(lineage_id=lid, period_id=pid, role="entry", event_anchor_date=anchor)
        for lid, anchor in ((70, "2026-10-15"), (69, "2020-01-01"))
        for pid, period in projection.periods.items()
        if any(lid in projection.tranches[tid]["lineage_ids"] for tid in period["tranche_ids"]))
    local_scope = evidence.ReviewScope(mode="events", event_keys=keys[:1], allow_v12_fixture_state=True)
    mixed_scope = local_scope.model_copy(update={"event_keys": keys})
    local = freeze(path, local_scope)
    mixed = freeze(path, mixed_scope)
    assert len(local.periods) == 1 and len(mixed.periods) == 2
    assert local.identities[0].lineage_ids == (70, 71)
    assert mixed.identities[0].lineage_ids == (69, 70, 71)
    assert local.identities[0].symbols == ("LOCAL", "QXAT")
    assert mixed.identities[0].symbols == ("LOCAL", "OLD", "QXAT")
    assert local.events[0] == mixed.events[0]
    assert local.articles == mixed.articles
    assert key(local) == key(mixed)
    writer.execute("UPDATE sa_pick_lineages SET symbol_key='RENAMED' WHERE lineage_id=69")
    writer.commit()
    neighbor_changed = freeze(path, mixed_scope)
    assert neighbor_changed.identities[0].symbols == ("LOCAL", "QXAT", "RENAMED")
    assert key(local) == key(neighbor_changed)
    writer.close()


@pytest.mark.parametrize("key", [fingerprint, comparison], ids=["apply", "comparison"])
def test_local_lineage_symbol_drift_is_not_hidden_by_unchanged_event_symbol(tmp_path, key):
    path = tmp_path / "local-alias-fence.db"
    writer, projection = create_same_identity_period_case(path)
    pid = next(pid for pid, period in projection.periods.items()
               if any(70 in projection.tranches[tid]["lineage_ids"] for tid in period["tranche_ids"]))
    scope = evidence.ReviewScope(mode="events", event_keys=(evidence.EventKey(
        lineage_id=70, period_id=pid, role="entry", event_anchor_date="2026-10-15"),),
        allow_v12_fixture_state=True)
    before = freeze(path, scope)
    writer.execute("UPDATE sa_pick_lineages SET symbol_key='RENAMED' WHERE lineage_id=71")
    writer.commit()
    after = freeze(path, scope)
    writer.close()
    assert before.events == after.events
    assert before.articles == after.articles
    assert before.periods == after.periods
    assert key(before) != key(after)
