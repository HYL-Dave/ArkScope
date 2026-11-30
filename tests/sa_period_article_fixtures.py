"""Synthetic retained articles with fictitious identifiers, dates and bodies."""

from dataclasses import replace

from src import sa_capture_store
from src.sa.holding_period_store import apply_period_transition
from tests.sa_holding_period_fixtures import AT, pick
from tests.test_sa_holding_period_store import seed_lineages
from tests.test_sa_holding_periods import transition


RATIONALE = "Revenue and earnings support the business. Valuation and price target reflect a stronger outlook."


def article(conn, aid, symbol, published, *, title=None, body=RATIONALE, article_type="analysis", detail=None):
    conn.execute("INSERT INTO sa_articles(article_id,url,title,published_date,list_ticker,detail_ticker,body_markdown,article_type) VALUES (?,?,?,?,?,?,?,?)",
                 (aid, f"https://seekingalpha.com/alpha-picks/articles/{aid}-fixture", title or f"{symbol}: Thesis Update",
                  published, symbol, detail, body, article_type))


def link(conn, lid, aid, role, anchor, *, source="auto", link_id=None, period_id=None):
    if role is None:
        assert period_id is not None and anchor is None
        cur = conn.execute("INSERT INTO sa_pick_article_links "
            "(link_id,lineage_id,article_id,role,event_anchor_date,link_source,evidence_codes,linked_at,relationship_kind,period_id) "
            "VALUES (?,?,?,NULL,NULL,?,?,?,'analysis',?)",
            (link_id, lid, aid, source, '["fixture_evidence"]', AT.isoformat(), period_id))
        return cur.lastrowid
    cur = conn.execute("INSERT INTO sa_pick_article_links(link_id,lineage_id,article_id,role,event_anchor_date,link_source,evidence_codes,linked_at) VALUES (?,?,?,?,?,?,?,?)",
                       (link_id, lid, aid, role, anchor, source, '["fixture_evidence"]', AT.isoformat()))
    return cur.lastrowid


def create_case(path):
    conn = sa_capture_store.connect(str(path))
    current = (pick(70, "QXAT", "2051-01-01", weight="20"), pick(71, "QXAT", "2052-01-01", weight="20"),
               pick(2, "QXAB", "2051-02-01", weight="20"), pick(16, "QXAF", "2052-01-01", weight="20"),
               pick(3, "QXAG", "2052-05-01", weight="20"))
    corrections = [(70,"9500123","2054-03-11"), (71,"9500123","2054-03-11"),
                   (70,"9500138","2054-09-08"), (71,"9500138","2054-09-08"),
                   (2,"9500134","2054-07-17"), (16,"9500120","2053-12-17"),
                   (2,"9500121","2054-01-20")]
    by_lid = {r.lineage_id:r for r in current}
    rows = current + tuple(replace(by_lid[lid], portfolio_status="closed", closed_date=day, holding_pct=None)
                           for lid, _, day in corrections)
    rows += (replace(by_lid[3], portfolio_status="closed", closed_date="2053-10-31", holding_pct=None),
             pick(80, "QXAV", "2052-01-01", "closed", "2054-06-30", None),
             pick(81, "QXAQ", "2051-01-01", "closed", "2052-06-01", None))
    seed_lineages(conn, rows)
    for r in rows:
        conn.execute("INSERT INTO sa_alpha_picks(lineage_id,symbol,company,picked_date,portfolio_status,closed_date,holding_pct) VALUES (?,?,?,?,?,?,?)",
                     (r.lineage_id, r.symbol, r.symbol+" Company", r.picked_date, r.portfolio_status, r.closed_date,
                      str(r.holding_pct) if r.holding_pct is not None else None))
    conn.commit()
    initial = transition(rows)
    assert initial.status == "admitted" and not initial.projection.uncertainties
    conn.execute("BEGIN IMMEDIATE")
    apply_period_transition(conn, initial, expected_revision=0)
    conn.commit()
    added = set()
    for lid, aid, day in corrections:
        if aid not in added:
            article(conn, aid, by_lid[lid].symbol, day, title=f"{by_lid[lid].symbol}: Locking In More Profit")
            added.add(aid)
        link(conn, lid, aid, "exit", day, source="user" if aid == "9500121" else "auto",
             link_id=117 if aid == "9500121" else None)
    article(conn, "9500118", "QXAG", "2053-10-31", title="Trimming QXAG: An Illustrative Partial Sale")
    link(conn, 3, "9500118", "update", "2053-10-31")
    article(conn, "9500130", "QXAV", "2054-06-30", title="QXAV Exit")
    article(conn, "9500106", "QXAQ", "2052-06-01", title="QXAQ: Removal From AP Portfolio")
    conn.commit()
    return conn, initial.projection
