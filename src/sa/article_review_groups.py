"""Shared conflict grouping for copy execution and frozen-result promotion."""

from src.sa.article_review_evidence import ResearchTarget
from src.sa.article_review_fingerprints import _project
from src.sa.article_review_store import _bytes, _sha


def potential_conflict_keys(packet, unit_id):
    """Frozen write slots, including units without a validated result.

    Union these with actual ``conflict_keys`` before grouping. Stock identity,
    period and event authority is shared; non-stock articles share only exact
    article-target slots and explicitly selected relationship rows.
    """
    context, articles = _project(packet, unit_id)
    keys = {"period:" + p["period_id"] for p in context["periods"]}
    keys.update("identity:" + p["identity_id"] for p in context["periods"])
    targets = {ResearchTarget.model_validate(target) for target in context["targets"]}
    if context["kind"] == "event":
        event = context["event"]
        keys.add("event:" + event["event_id"])
        period = next(p for p in context["periods"] if p["period_id"] == event["key"]["period_id"])
        targets.add(ResearchTarget(level="stock", target_key=period["identity_id"],
                                  identity_id=period["identity_id"], period_id=period["period_id"]))
    for target in targets:
        data = target.model_dump(mode="json")
        if target.identity_id:
            keys.add("identity:" + target.identity_id)
            keys.add("target:" + _sha(_bytes(data)))
        if target.period_id:
            keys.add("period:" + target.period_id)
        keys.update("article-target:" + _sha(_bytes([article.article_id, data])) for article in articles)
    keys.update(selected_conflict_keys(context))
    return tuple(sorted(keys))


def selected_conflict_keys(context):
    for row in context["selected_before_images"]:
        prefix = "stock:" if row["table"] == "sa_pick_article_links" else "background:"
        yield prefix + row["key"]


def conflict_keys(decision, frozen):
    context, _ = _project(frozen.packet, decision.unit_id)
    keys = {"period:" + p["period_id"] for p in context["periods"]}
    for item in (*decision.relations, *decision.negative_stock_decisions):
        rel = item.relation if hasattr(item, "relation") else item.decision
        target = rel.target
        if target.identity_id:
            keys.add("target:" + _sha(_bytes(target.model_dump(mode="json"))))
        if target.period_id:
            keys.add("period:" + target.period_id)
        if target.identity_id:
            keys.add("identity:" + target.identity_id)
        if rel.event_id:
            keys.add("event:" + rel.event_id)
        keys.add("article-target:" + _sha(_bytes([rel.article_id, target.model_dump(mode="json")])))
    keys.update(selected_conflict_keys(context))
    return tuple(sorted(keys))


def conflict_groups(keys_by_unit):
    pending = [{uid} for uid in keys_by_unit]
    keys = {uid: set(value) for uid, value in keys_by_unit.items()}
    merged = []
    while pending:
        group = pending.pop(0)
        changed = True
        while changed:
            changed = False
            owned = set().union(*(keys[u] for u in group))
            for other in tuple(pending):
                if owned & set().union(*(keys[u] for u in other)):
                    group |= other
                    pending.remove(other)
                    changed = True
        merged.append(tuple(sorted(group)))
    return tuple(sorted(merged))
