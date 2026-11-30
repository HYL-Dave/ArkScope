"""Synthetic inventory only; no production paths or fabricated live admission."""

from contextlib import closing
import hashlib
import json
import sqlite3

import pytest

from src import sa_capture_store
from src.sa.holding_period_store import scope_rows
from src.sa_tracking_memberships import SaTrackingMembershipStore
from tests.sa_holding_period_fixtures import AT, inventory_shape
from tests.sa_period_article_fixtures import article, create_case, link
from tests.test_sa_holding_identity_reference import bind
from tests.test_sa_holding_period_store import seed_lineages


def profile_for(path, rows):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    SaTrackingMembershipStore.install(conn)
    conn.execute("CREATE TABLE ticker_identity_links (source_ticker TEXT, successor_ticker TEXT, reversed_at TEXT)")
    conn.execute("CREATE TABLE profile_settings (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT)")
    conn.execute("INSERT INTO profile_settings VALUES ('data_sources.sa_article_acquisition.settings',?,?)",
                 (json.dumps({"comment_max_article_age_days":0}), AT.isoformat()))
    conn.commit()
    by_lineage = {r.lineage_id:r for r in sorted(rows, key=lambda r:r.portfolio_status == "current")}
    bind(conn, tuple(by_lineage.values()))
    conn.close()


@pytest.fixture
def inventory(tmp_path):
    sa, profile = tmp_path / "sa.db", tmp_path / "profile.db"
    conn, projection = create_case(sa)
    article(conn, "9998", "QXAT", "2054-10-14", body="A short update without analysis.")
    link(conn, 70, "9998", "update", "2054-10-14")
    article(conn, "9997", None, "2054-10-14", title="Portfolio webinar", article_type="webinar")
    conn.execute("UPDATE sa_articles SET comment_archive_id='approved-archive' WHERE article_id='9500138'")
    conn.execute("INSERT INTO sa_article_comments(article_id,comment_id,comment_text,comment_event_at,comment_event_source) VALUES ('9500123','c','recent','2054-10-14T10:00:00+00:00','dom_absolute')")
    # An inactive old symbol is not authority for a rename to a live one.
    conn.execute("INSERT INTO sa_pick_lineages VALUES (49,'QXAO','2052-01-01',?)", (AT.isoformat(),))
    conn.execute("INSERT INTO sa_pick_lineages VALUES (42,'QXAM','2052-01-01',?)", (AT.isoformat(),))
    conn.execute("INSERT INTO sa_alpha_picks(lineage_id,symbol,company,picked_date,portfolio_status,is_stale) VALUES (49,'QXAO','fixture','2052-01-01','current',1)")
    conn.execute("INSERT INTO sa_alpha_picks(lineage_id,symbol,company,picked_date,portfolio_status,is_stale) VALUES (42,'QXAM','fixture','2052-01-01','current',0)")
    conn.commit()
    profile_for(profile, scope_rows(conn, "current") + scope_rows(conn, "closed"))
    conn.close()
    return sa, profile, projection


def preview(inventory):
    from src.sa.holding_period_preview import preview_holding_periods
    sa, profile, _ = inventory
    return preview_holding_periods(sa_db=sa, profile_db=profile, observed_at=AT.isoformat())


def test_preview_read_only_stable_complete_and_explicit_gaps(inventory, monkeypatch):
    sa, profile, projection = inventory
    before = [hashlib.sha256(p.read_bytes()).hexdigest() for p in (sa, profile)]
    statements, original = [], sqlite3.connect
    def read_only(url, **kwargs):
        assert url.endswith("?mode=ro") and kwargs["uri"]
        conn = original(url, **kwargs)
        conn.set_trace_callback(statements.append)
        return conn
    monkeypatch.setattr(sqlite3, "connect", read_only)
    result = preview(inventory)
    assert result == preview(inventory)
    assert result["status"] == "ok" and result["projection_basis"] == "retained_admitted"
    assert result["live_admission"] is False
    assert len(result["articles"]) == len({a["article_id"] for a in result["articles"]}) == 10
    assert result["focus_missing_periods"]
    qxat = next(pid for pid, p in projection.periods.items() if p["security_key"] == "QXAT")
    assert {"period_id":qxat, "article_id":"9998", "published_date":"2054-10-14", "reason_code":"substantive_unknown"} in result["newest_substantive_unknown_periods"]
    changed = [d for d in result["link_proposals"] if d["existing_role"] == "exit" and d["role"] == "update"]
    assert len(changed) == 7
    user = next(d for d in changed if d["link_id"] == 117)
    assert user["link_source"] == "user" and user["outcome"] == "conflict"
    articles = {a["article_id"]:a for a in result["articles"]}
    assert articles["9500138"]["recovery_bucket"] == "archived_current_focus"
    assert articles["9500138"]["activity"] == "unknown"
    assert articles["9500123"]["activity"] == "recent_active"
    assert articles["9998"]["activity"] == "unknown"
    assert articles["9500138"]["legacy_acquisition"]["reason_code"] == "sa_article_comments_archived"
    assert articles["9500138"]["proposed_period_scope"]["current_period"] is True
    assert articles["9500138"]["proposed_period_scope"]["automatic_activation"] is False
    assert any(p["source_ticker"] == "QXAO" and p["successor_ticker"] == "QXAM" and p["status"] == "authority_missing" for p in result["identity_proposals"])
    assert "Revenue and earnings" not in json.dumps(result)
    assert all(not s.upper().startswith(("INSERT", "UPDATE", "DELETE", "ALTER", "CREATE", "REINDEX")) for s in statements)
    assert "PRAGMA query_only=ON" in statements
    assert before == [hashlib.sha256(p.read_bytes()).hexdigest() for p in (sa, profile)]


def test_v11_history_is_reconstructed_without_live_pair_or_invented_observation(tmp_path):
    sa, profile = tmp_path / "v11.db", tmp_path / "profile.db"
    conn = sqlite3.connect(sa)
    conn.row_factory = sqlite3.Row
    conn.executescript(sa_capture_store._SCHEMA)
    conn.execute("PRAGMA user_version=11")
    conn.execute("INSERT INTO schema_migrations VALUES (11,?)", (AT.isoformat(),))
    rows = inventory_shape()
    seed_lineages(conn, rows)
    for r in rows:
        conn.execute("INSERT INTO sa_alpha_picks(lineage_id,symbol,company,picked_date,portfolio_status,closed_date,holding_pct,last_seen_snapshot) VALUES (?,?,?,?,?,?,?,?)",
                     (r.lineage_id, r.symbol, r.symbol, r.picked_date, r.portfolio_status, r.closed_date, str(r.holding_pct) if r.holding_pct is not None else None,
                      "2054-10-14T10:00:00+00:00" if r.portfolio_status == "closed" else AT.isoformat()))
    conn.commit()
    profile_for(profile, rows)
    conn.close()
    before = sa.read_bytes()
    result = preview((sa, profile, None))
    assert result["projection_basis"] == "portfolio_dates_reconstructed"
    assert result["live_admission"] is False and result["live_pair_diagnostics"] == ["scope_proof_unavailable"]
    periods = result["periods"]
    assert len(periods) == 99
    assert sum(p["state"] == "current" for p in periods) == 48
    assert sum(p["state"] == "closed" for p in periods) == 51
    assert len([p for p in periods if p["security_key"] == "QXAK"]) == 2
    assert all(p["source"] == "portfolio_dates_reconstructed" and p["first_observed_at"] is None for p in periods)
    assert sa.read_bytes() == before
    with sqlite3.connect(sa) as c:
        assert c.execute("PRAGMA user_version").fetchone()[0] == 11


def test_invalid_historical_dates_are_isolated_not_invented(tmp_path):
    from src.sa.holding_period_preview import reconstruct_history
    from tests.sa_holding_period_fixtures import pick, identity
    rows = (pick(1,"OK",weight="50"), pick(2,"BAD","2054-01-01","closed","2055-01-01",None))
    result = reconstruct_history(rows, identity(rows), at=AT)
    assert len(result.periods) == 1
    assert next(iter(result.periods.values()))["security_key"] == "OK"
    assert result.uncertainties[0]["lineage_ids"] == [2]
    assert result.uncertainties[0]["reason_code"] == "sa_holding_date_invalid"


def test_newest_unlinked_unknown_is_visible_even_with_older_focus(inventory):
    sa, _, projection = inventory
    with sqlite3.connect(sa) as conn:
        article(conn, "9999", "QXAT", "2054-10-15", body="Announcement without a thesis.")
    result = preview(inventory)
    pid = next(k for k,p in projection.periods.items() if p["security_key"] == "QXAT")
    assert any(g["period_id"] == pid and g["article_id"] == "9999" for g in result["newest_substantive_unknown_periods"])
    assert any(a["article_id"] == "9500138" and a["focus_slots_proposed"].get(pid) == ["latest_analysis"]
               and pid not in a["focus_proposed"] for a in result["articles"])


def test_synthetic_wal_backup_migration_apply_and_replay_preserve_protected_tables(inventory, tmp_path, record_property):
    from src.sa.holding_period_articles import apply_period_article_links, article_evidence_sha256, plan_period_article_links
    from src.sa.holding_period_preview import inspect_database
    from src.sa.holding_period_store import apply_period_transition, load_projection, replay_membership
    from src.sa.holding_periods import semantic_membership
    from src.sa.portfolio_observation import digest
    from tests.test_sa_holding_period_store import plan
    from tests.sa_schema_fixtures import connect_deployed
    source, profile, _ = inventory
    v11 = tmp_path / "synthetic-v11.db"
    with closing(sqlite3.connect(source)) as original, closing(sqlite3.connect(v11)) as old:
        old.executescript(sa_capture_store._SCHEMA)
        tables = sorted(r[1] for r in old.execute("PRAGMA table_list")
                        if r[2] == "table" and not r[1].startswith("sqlite_"))
        for table in tables:
            columns = [r[1] for r in old.execute(f'PRAGMA table_info("{table}")')]
            names = ','.join(f'"{c}"' for c in columns)
            rows = original.execute(f'SELECT {names} FROM "{table}"').fetchall()
            old.executemany(f'INSERT INTO "{table}" ({names}) VALUES ({",".join("?" for _ in columns)})', rows)
        old.execute("DELETE FROM schema_migrations WHERE version>11")
        old.execute("PRAGMA user_version=11")
        meta_columns = [r[1] for r in old.execute('PRAGMA table_info("sa_refresh_meta")')]
        old.commit()
    copy = tmp_path / "rehearsal.db"
    profile_copy = tmp_path / "rehearsal-profile.db"
    with closing(sqlite3.connect(v11)) as writer:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        writer.execute("INSERT INTO sa_article_comments(article_id,comment_id,comment_text) VALUES ('9500123','wal-only','committed in WAL')")
        writer.commit()
        assert v11.with_name(v11.name + "-wal").stat().st_size > 0
        for src, dst in ((v11,copy), (profile,profile_copy)):
            with closing(sqlite3.connect(src.as_uri()+"?mode=ro", uri=True)) as a, closing(sqlite3.connect(dst)) as b:
                a.backup(b)
    with closing(sqlite3.connect(copy)) as conn:
        assert conn.execute("SELECT comment_text FROM sa_article_comments WHERE comment_id='wal-only'").fetchone() == ("committed in WAL",)
    def hashes(conn):
        protected = {t:digest(conn.execute(f'SELECT * FROM "{t}" ORDER BY 1').fetchall())
                     for t in tables if t not in {"schema_migrations", "sa_pick_article_links", "sa_refresh_meta"}}
        names = ','.join(f'"{c}"' for c in meta_columns)
        protected["sa_refresh_meta_old_columns"] = digest(conn.execute(f"SELECT {names} FROM sa_refresh_meta ORDER BY 1").fetchall())
        protected["user_links"] = digest(conn.execute("SELECT * FROM sa_pick_article_links WHERE link_source='user' ORDER BY 1").fetchall())
        return protected
    with sqlite3.connect(copy) as conn, sqlite3.connect(profile_copy) as pc:
        before_check = {"sa":inspect_database(conn), "profile":inspect_database(pc)}
        before = hashes(conn)
        profile_hash = digest(list(pc.iterdump()))
    before_deployment = copy.read_bytes()
    with pytest.raises(sa_capture_store.SchemaDeploymentRequired):
        sa_capture_store.connect(str(copy))
    assert copy.read_bytes() == before_deployment
    conn = connect_deployed(copy)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 13
    rows = scope_rows(conn, "current") + scope_rows(conn, "closed")
    # Fixture QXAM is not part of the accepted synthetic portfolio.
    rows = tuple(r for r in rows if r.symbol != "QXAM")
    candidate = plan(rows)
    assert candidate.status == "admitted"
    conn.execute("BEGIN IMMEDIATE")
    apply_period_transition(conn, candidate, expected_revision=0)
    conn.commit()
    projection = load_projection(conn)
    conn.execute("BEGIN IMMEDIATE")
    applied = apply_period_article_links(conn, plan_period_article_links(conn, projection),
                                        expected_evidence_sha256=article_evidence_sha256(conn, projection))
    conn.commit()
    assert applied["corrected"] == 6
    assert replay_membership(conn) == semantic_membership(projection)
    conn.close()
    with sqlite3.connect(copy) as conn:
        after_check = inspect_database(conn)
        assert hashes(conn) == before
        first_links = conn.execute("SELECT * FROM sa_pick_article_links ORDER BY 1").fetchall()
    conn = connect_deployed(copy)
    conn.execute("BEGIN IMMEDIATE")
    replayed = apply_period_transition(conn, candidate, expected_revision=projection.semantic_revision)
    assert replayed["replayed"] is True
    assert apply_period_article_links(conn, plan_period_article_links(conn, projection),
        expected_evidence_sha256=article_evidence_sha256(conn, projection))["applied"] == 0
    conn.commit()
    conn.close()
    with sqlite3.connect(copy) as conn, sqlite3.connect(profile_copy) as pc:
        replay_check = {"sa":inspect_database(conn), "profile":inspect_database(pc)}
        assert hashes(conn) == before
        assert conn.execute("SELECT * FROM sa_pick_article_links ORDER BY 1").fetchall() == first_links
        assert digest(list(pc.iterdump())) == profile_hash
    record_property("rehearsal_receipt", json.dumps({"synthetic_only":True, "wal_committed_row_copied":True, "before":before_check,
        "after":after_check, "replay":replay_check, "protected_table_hashes":before,
        "profile_dump_sha256":profile_hash, "auto_corrections":6, "user_link_117_unchanged":True}, sort_keys=True))


@pytest.mark.parametrize("bad", ["integrity", "foreign_key"])
def test_inspection_stops_on_integrity_or_foreign_key_failure(bad):
    from src.sa.holding_period_preview import inspect_database
    class Broken:
        def execute(self, sql):
            if sql == "PRAGMA integrity_check":
                return iter([("ok" if bad != "integrity" else "corrupt",)])
            if sql == "PRAGMA foreign_key_check":
                return iter([("child",1,"parent",0)] if bad == "foreign_key" else [])
            raise AssertionError("continued after invalid database")
    with pytest.raises(ValueError, match="sa_holding_database_invalid"):
        inspect_database(Broken())


def test_cli_requires_explicit_sources_and_aware_clock(inventory, capsys):
    from src.sa.holding_period_preview import main
    with pytest.raises(SystemExit) as exc:
        main([])
    assert exc.value.code == 2
    sa, profile, _ = inventory
    assert main(["--sa-db",str(sa),"--profile-db",str(profile),"--observed-at",AT.isoformat()]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "ok"
    with pytest.raises(SystemExit) as exc:
        main(["--sa-db",str(sa),"--profile-db",str(profile),"--observed-at",AT.isoformat(),"--apply"])
    assert exc.value.code == 2
    assert main(["--sa-db",str(sa),"--profile-db",str(profile),"--observed-at","2054-10-15"]) == 1
    assert json.loads(capsys.readouterr().out)["error_code"] == "timestamp_naive"
