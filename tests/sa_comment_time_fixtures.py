"""Declare event evidence for synthetic reader fixtures with known UTC dates."""

from src.sa.comment_time import aware_time, canonical_event


def seed_utc_comment_events(conn):
    # These fixture timestamps are real UTC instants, not imported SA clocks.
    for row_id, value in conn.execute(
        "SELECT id,comment_date FROM sa_article_comments WHERE comment_event_source IS NULL"
    ).fetchall():
        event = aware_time(value)
        conn.execute("UPDATE sa_article_comments SET comment_event_at=?,comment_event_source=? WHERE id=?",
                     (canonical_event(event) if event else None,
                      "dom_offset_v1" if event else "unknown_missing", row_id))
