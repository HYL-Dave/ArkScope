"""Preserve DOM observations through both comment-identity reconciliation passes."""

from collections import Counter, defaultdict
from uuid import uuid4


STRUCTURE_VERSION = 1
ARTICLE_FIELDS = ("structure_rebuilt_at", "structure_scan_id", "structure_target_revision", "structure_version")
COMMENT_READ_FIELDS = ("root_comment_id", "root_relation_source", "addressed_comment_id",
                       "addressed_relation_source", "not_seen_in_complete_scan")


def remap_thread_observations(prepared, incoming, id_map, *, ambiguous_source_ids=()):
    """Only resolve references inside this capture, never through inferred parents."""
    if not any("structure_version" in row for row in incoming):
        return
    by_id = {row.get("comment_id"): row for row in prepared}
    sources = defaultdict(list)
    source_counts = Counter(row.get("comment_id") for row in incoming)
    destination_counts = Counter(id_map.values())
    ambiguous = set(ambiguous_source_ids)
    for row in incoming:
        canonical = id_map.get(row.get("comment_id"))
        if canonical in by_id:
            sources[canonical].append(row)

    def resolve(value):
        if type(value) is not str or value in ambiguous:
            return None
        target = id_map.get(value)
        return target if destination_counts[target] == 1 else None

    candidates = {}
    for key, row in by_id.items():
        observations = sources[key]
        roots = {resolve(item.get("root_comment_id")) for item in observations}
        valid = len(observations) == 1 and all(
            type(item.get("structure_version")) is int
            and item["structure_version"] == STRUCTURE_VERSION
            and item.get("root_relation_source") == "dom"
            and source_counts[item.get("comment_id")] == 1
            and item.get("comment_id") not in ambiguous
            for item in observations
        )
        candidates[key] = next(iter(roots)) if valid and len(roots) == 1 and None not in roots else None
        addressed = {
            resolve(item.get("addressed_comment_id"))
            if item.get("addressed_relation_source") == "mention_inferred" else None
            for item in observations
        }
        target = next(iter(addressed)) if len(addressed) == 1 else None
        row["addressed_comment_id"] = target if target in by_id and target != key else None
        row["addressed_relation_source"] = "mention_inferred" if row["addressed_comment_id"] else "unknown"

    for key, row in by_id.items():
        root = candidates[key]
        verified = root is not None and root in by_id and candidates[root] == root
        row["root_comment_id"] = root if verified else None
        row["root_relation_source"] = "dom" if verified else "unknown"
        row["structure_version"] = STRUCTURE_VERSION

    # Dedupe is useful for storage, but cannot silently repair a DOM completeness
    # claim: all rendered rows must have unambiguous, uniquely mapped identities.
    complete = bool(prepared) and len(prepared) == len(incoming) == len(by_id) and all(
        row.get("structure_snapshot_complete") is True for row in incoming
    ) and all(row["root_relation_source"] == "dom" for row in prepared)
    for row in prepared:
        row["structure_snapshot_complete"] = complete


def comment_columns_sql(conn):
    """Semantic projection; scan receipts remain private store evidence."""
    present = {row[1] for row in conn.execute("PRAGMA table_info(sa_article_comments)")}
    columns = []
    for field in COMMENT_READ_FIELDS:
        if field not in present:
            columns.append(("'unknown'" if field.endswith("_source") else "NULL") + " AS " + field)
        elif field == "not_seen_in_complete_scan":
            columns.append("(not_seen_in_complete_scan IS NOT NULL) AS not_seen_in_complete_scan")
        else:
            columns.append(field)
    return ", ".join(columns)


def comment_read_row(row):
    result = dict(row)
    if result["not_seen_in_complete_scan"] is not None:
        result["not_seen_in_complete_scan"] = bool(result["not_seen_in_complete_scan"])
    return result


def record_thread_scan(conn, article_id, comments, *, now, terminal, history,
                       expected_revision, scan_id=None):
    """Update evidence in the writer's transaction; never remove retained rows."""
    if not conn.in_transaction:
        raise RuntimeError("sa_comment_structure_transaction_required")
    from src.sa.article_acquisition_scope import comment_acquisition_exclusion
    from src.sa.article_acquisition_settings import load_article_settings

    article = conn.execute(
        "SELECT comment_repair_target_revision, published_date, comment_archive_id, article_id, url FROM sa_articles WHERE article_id=?", (article_id,),
    ).fetchone()
    if article is None:
        return
    settings = load_article_settings()
    if comment_acquisition_exclusion(dict(article), settings):
        return
    from src.sa.article_acquisition_scope import portfolio_comment_window, read_comment_scope_source
    window = portfolio_comment_window(read_comment_scope_source(conn, article_id), settings=settings)
    if window is not None and (history or not window["allowed"]):
        return
    current_revision = article[0]
    if expected_revision is not None and expected_revision != current_revision:
        return
    scan_id = scan_id or uuid4().hex
    conn.executemany(
        "UPDATE sa_article_comments SET not_seen_in_complete_scan=NULL "
        "WHERE article_id=? AND comment_id=? AND not_seen_in_complete_scan IS NOT NULL",
        [(article_id, row["comment_id"]) for row in comments],
    )
    observed = [row for row in comments if row.get("structure_version") == STRUCTURE_VERSION]
    conn.executemany(
        "UPDATE sa_article_comments SET addressed_comment_id=?, addressed_relation_source=? "
        "WHERE article_id=? AND comment_id=?",
        [(row.get("addressed_comment_id"), row["addressed_relation_source"], article_id, row["comment_id"])
         for row in observed],
    )
    verified = [row for row in observed if row.get("root_relation_source") == "dom"]
    conn.executemany(
        "UPDATE sa_article_comments SET root_comment_id=?, root_relation_source='dom', "
        "root_observed_at=?, root_scan_id=?, structure_version=? WHERE article_id=? AND comment_id=?",
        [(row["root_comment_id"], now, scan_id, STRUCTURE_VERSION, article_id, row["comment_id"])
         for row in verified],
    )
    complete = bool(comments) and len(verified) == len(comments) and all(
        row.get("structure_snapshot_complete") is True for row in comments
    ) and terminal and history and expected_revision == current_revision
    if not complete:
        return
    conn.execute(
        "UPDATE sa_article_comments SET last_seen_complete_scan_id=? "
        "WHERE article_id=? AND root_scan_id=?", (scan_id, article_id, scan_id),
    )
    conn.execute(
        "UPDATE sa_article_comments SET not_seen_in_complete_scan=? "
        "WHERE article_id=? AND root_scan_id IS NOT ?", (scan_id, article_id, scan_id),
    )
    conn.execute(
        "UPDATE sa_articles SET structure_rebuilt_at=?, structure_scan_id=?, "
        "structure_target_revision=?, structure_version=? WHERE article_id=?",
        (now, scan_id, current_revision, STRUCTURE_VERSION, article_id),
    )
