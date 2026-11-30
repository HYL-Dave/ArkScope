"""Disposable historical v12 inputs; no current-version connect or live stores."""

from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import sqlite3
from uuid import uuid4

from src import sa_capture_store
from src.sa.article_body_capture import encode_capture
from src.sa.holding_period_store import apply_period_transition, install
from tests.sa_holding_period_fixtures import pick
from tests.sa_period_article_fixtures import article, link
from tests.test_sa_holding_period_store import plan, seed_lineages


def long_body():
    text = "QXAT revenue and valuation support the investment thesis.\n\n"
    text += "Early retained narrative. " * 100 + "\n\nAFTER_2000\n\n"
    text += "More retained narrative. " * 100 + "\n\nAFTER_3500\n\n"
    for i in range(18):
        text += f"Chart {i} discusses operating margins.\n\n![Caption {i}][chart-{i}]\n\n"
    text += "```markdown\n![not an image](https://example.invalid/pseudo.png)\n```\n\n"
    text += "[Embedded visual or media not captured]\n\n"
    text += "\n".join(f"[chart-{i}]: https://staticseekingalpha.a.ssl.fastly.net/chart-{i}.png" for i in range(18))
    text += "\n\n"
    return text + "Z" * (72500 - len(text))


def create_review_case(path, *, candidate_count=1, body=None, install_review_schema=None, symbol="QXAT",
                       holding_rows=None, observed_at=None):
    """A later task may supply its real owner installer after the v12 fixture.

    Deliberately do not call connect/ensure_schema or the moving v11 migration.
    _SCHEMA is the existing full v11 base; install is the v12 period owner DDL.
    """
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(sa_capture_store._SCHEMA)
    conn.execute("BEGIN")
    install(conn)
    conn.execute("PRAGMA user_version=12")
    conn.execute("INSERT INTO schema_migrations VALUES(12,'synthetic-v12-fixture')")
    conn.commit()
    observed = observed_at or datetime(2026, 10, 15, 15, tzinfo=timezone.utc)
    day = observed.date().isoformat()
    rows = holding_rows if holding_rows is not None else (pick(70, symbol, day),)
    seed_lineages(conn, rows)
    conn.executemany("INSERT INTO sa_alpha_picks "
        "(lineage_id,symbol,company,picked_date,closed_date,portfolio_status,holding_pct) VALUES (?,?,?,?,?,?,?)",
        ((row.lineage_id, row.symbol, row.symbol + " Company", row.picked_date, row.closed_date,
          row.portfolio_status, str(row.holding_pct) if row.holding_pct is not None else None) for row in rows))
    conn.commit()
    transition = plan(rows, now=observed)
    assert transition.status == "admitted"
    conn.execute("BEGIN IMMEDIATE")
    apply_period_transition(conn, transition, expected_revision=0)
    for i in range(candidate_count):
        article(conn, f"a{i:03}", symbol, day, body=body or "Revenue and valuation support the thesis.")
    if body is not None:
        capture = {"schema_version": 1, "extractor_version": 2,
                   "links": {"observed": 0, "retained": 0},
                   "images": {"observed": 18, "retained": 18}, "unsupported_embeds": 1}
        conn.execute("UPDATE sa_articles SET body_capture_json=? WHERE article_id='a000'",
                     (encode_capture(body, capture),))
    conn.commit()
    if install_review_schema is not None:
        install_review_schema(conn)
    return conn, transition.projection


def add_trim_observations(conn, *, lineage_id, dates):
    """Admit synthetic partial exits through the real period owner."""
    from src.sa.holding_period_store import load_projection, scope_rows
    from tests.test_sa_holding_periods import transition
    before = load_projection(conn)
    rows = scope_rows(conn, "current") + scope_rows(conn, "closed")
    current = next(row for row in rows if row.lineage_id == lineage_id and row.portfolio_status == "current")
    additions = tuple(replace(current, portfolio_status="closed", closed_date=day, holding_pct=None) for day in dates)
    now = datetime.fromisoformat(max(dates)).replace(tzinfo=timezone.utc) + timedelta(days=1)
    changed = transition(tuple(rows) + additions, before, now=now, task="fixture-trims-" + uuid4().hex)
    assert changed.status == "admitted", changed
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.executemany("INSERT INTO sa_alpha_picks(lineage_id,symbol,company,picked_date,closed_date,portfolio_status) "
                         "VALUES(?,?,?,?,?,'closed')", ((row.lineage_id, row.symbol, row.symbol + " Company",
                                                        row.picked_date, row.closed_date) for row in additions))
        apply_period_transition(conn, changed, expected_revision=before.semantic_revision)
    return changed.projection


def deploy_v13(conn):
    """Build a disposable v13 input with the real owner DDL, not a deployment tool."""
    from src.sa.article_review_schema import install_review_schema

    assert not conn.in_transaction
    conn.execute("PRAGMA foreign_keys=ON")
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 12
        sa_capture_store._review_integrity_gate(conn)
        install_review_schema(conn)
        conn.execute("INSERT INTO schema_migrations VALUES(13, 'synthetic-v13-fixture')")
        conn.execute("PRAGMA user_version=13")
        sa_capture_store._review_integrity_gate(conn)


def deploy_v14(conn):
    """Explicit synthetic conversion; never implicit in a retained read fixture."""
    from src.sa.article_link_conversion import plan_link_conversion
    from src.sa.article_link_schema import apply_link_conversion
    plan = plan_link_conversion(conn)
    return apply_link_conversion(conn, plan, approved_plan_sha256=plan["plan_sha256"],
        migration_id="synthetic-focus-v14", at="2026-11-11T00:00:00+00:00")


def create_same_identity_period_case(path):
    """Two admitted periods, one with two local lineages, sharing one identity."""
    return create_review_case(path, candidate_count=2, holding_rows=(
        pick(69, "OLD", "2020-01-01", "closed", "2021-01-01", None, security="QXAT"),
        pick(70, "QXAT", "2026-10-15"),
        pick(71, "LOCAL", "2026-10-15", "closed", "2026-10-15", None, security="QXAT"),
    ))


@contextmanager
def read_snapshot(path):
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    conn.execute("BEGIN")
    def readonly(action, arg1, arg2, database, trigger):
        if action in {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION}:
            return sqlite3.SQLITE_OK
        if action == sqlite3.SQLITE_PRAGMA and (arg2 is None or arg1 == "table_info"):
            return sqlite3.SQLITE_OK
        return sqlite3.SQLITE_DENY
    conn.set_authorizer(readonly)
    try:
        yield conn
        assert conn.in_transaction
        assert conn.total_changes == 0
    finally:
        conn.close()


def accepted_link(conn, aid="accepted", *, source="user", symbol="QXAT"):
    article(conn, aid, symbol, "2020-01-01")
    lid = link(conn, 70, aid, "entry", "2026-10-15", source=source)
    conn.commit()
    return str(lid)


def install_owner_read_fixture(conn):
    """Test-only read contract, NOT the v13 migration or a production schema.

    Task 5 can instead pass its real installer to create_review_case. These rows
    exercise complete context retention without granting writer authorization.
    """
    conn.executescript("""
        CREATE TABLE sa_article_review_identity (profile_id TEXT, source_store_id TEXT);
        INSERT INTO sa_article_review_identity VALUES ('fixture-profile','fixture-store');
        CREATE TABLE sa_article_review_decisions (
            decision_id TEXT PRIMARY KEY, unit_id TEXT, decision_key TEXT, schema_version INTEGER,
            origin TEXT, output_json TEXT, output_sha256 TEXT, logical_action_sha256 TEXT,
            human_accepted_at TEXT, supersedes_decision_id TEXT, revoked_at TEXT);
        CREATE TABLE sa_article_link_provenance (
            link_id INTEGER PRIMARY KEY, model_decision_id TEXT NOT NULL, human_decision_id TEXT);
        CREATE TABLE sa_article_background_relations (
            relation_id TEXT PRIMARY KEY, article_id TEXT, level TEXT, target_key TEXT,
            identity_id TEXT, period_id TEXT, tier TEXT, reason TEXT, keypoints TEXT,
            paragraph_refs TEXT, image_version_refs TEXT, model_decision_id TEXT,
            source_version_sha256 TEXT, human_decision_id TEXT, supersedes_relation_id TEXT,
            created_at TEXT, revoked_at TEXT);
        CREATE TABLE sa_article_review_suppressions (
            suppression_id TEXT PRIMARY KEY, scope TEXT, article_id TEXT, level TEXT,
            target_key TEXT, identity_id TEXT, period_id TEXT, kind TEXT, role TEXT,
            subtype TEXT, event_id TEXT, source_version_sha256 TEXT, blocks_stock_promotion INTEGER,
            actor TEXT, decision_id TEXT, released_at TEXT);
        CREATE TABLE sa_article_focus_overrides (
            period_id TEXT PRIMARY KEY, article_id TEXT, actor TEXT, revision INTEGER, released_at TEXT);
        PRAGMA user_version=13;
    """)
    conn.executemany("INSERT INTO sa_article_review_decisions VALUES (?,?,?,?,?,?,?,?,?,?,?)", [
        (decision, "unit-1", "decision-" + origin, 1, origin, "{}", hashlib.sha256(b"{}").hexdigest(),
         hashlib.sha256(("fixture-action-" + origin).encode()).hexdigest(),
         "2026-10-19T00:00:00+00:00" if origin == "human" else None, None, None)
        for decision, origin in (("model-1", "model"), ("human-1", "human"))])
    conn.commit()
