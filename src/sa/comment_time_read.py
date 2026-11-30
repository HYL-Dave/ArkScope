"""Shared temporal projection; the legacy date belongs only to identity."""

import re

from src.tools.retained_read_results import RetainedReadFailure


class CommentTimeSQL:
    def __init__(self, conn, alias=""):
        from src.sa.comment_retention import assert_event_cutover_ready

        if alias and not re.fullmatch(r"[a-z_]+", alias):
            raise ValueError("invalid_comment_time_alias")
        try:
            assert_event_cutover_ready(conn)
        except ValueError as exc:
            raise RetainedReadFailure("sa_comment_time_conversion_required") from exc
        prefix = alias + "." if alias else ""
        self.prefix = prefix
        columns = {row[1] for row in conn.execute("PRAGMA table_info(sa_article_comments)")}
        # Empty pre-v11 stores remain readable without migrating on a read.
        self.event = prefix + "comment_event_at" if "comment_event_at" in columns else "NULL"
        source = prefix + "comment_event_source" if "comment_event_source" in columns else "NULL"
        self.projection = (
            f"{self.event} AS comment_date, {source} AS comment_time_source, "
            f"CASE WHEN {source} LIKE 'unknown_%' THEN substr({source}, 9) END AS comment_time_reason"
        )

    def unknown_in_fetched_window(self, conn, start, end, *, ticker=None, include_candidates=False):
        """Count time-unknown rows before score/rank caps, within ticker scope.

        fetched_at is first capture, not evidence of publication recency.
        EXISTS avoids double-counting a row present in both mention junctions.
        """
        params = [start, end]
        mentions = ""
        if ticker:
            tables = ["sa_signal_ticker_mentions"]
            if include_candidates:
                tables.append("sa_signal_candidate_mentions")
            mentions = " AND (" + " OR ".join(
                f"EXISTS (SELECT 1 FROM {table} m WHERE m.comment_row_id={self.prefix}id AND m.ticker=?)"
                for table in tables
            ) + ")"
            params.extend([ticker.upper()] * len(tables))
        alias = self.prefix.removesuffix(".")
        return conn.execute(
            f"SELECT COUNT(*) FROM sa_article_comments {alias} WHERE {self.event} IS NULL "
            f"AND julianday({self.prefix}fetched_at) BETWEEN julianday(?) AND julianday(?)" + mentions,
            params,
        ).fetchone()[0]
