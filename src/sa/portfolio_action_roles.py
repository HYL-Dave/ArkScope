"""Review action roles derived from admitted period/tranche facts, without IO."""


def portfolio_action(period, tranche, anchor, *, role=None):
    """Return (role, subtype), or None when no recorded action matches."""
    if not anchor:
        return None
    actions = []
    if anchor == tranche.get("picked_date"):
        actions.append(("entry", "entry") if anchor == period.get("entry_date") else ("update", "addition"))
    if anchor in tranche.get("closed_dates", ()):
        if period.get("state") == "closed" and anchor == period.get("exit_date"):
            actions.append(("exit", "full_exit"))
        else:
            actions.append(("update", "trim"))
    matches = [action for action in actions if role is None or action[0] == role]
    # EventKey has date precision and no subtype; never conflate two update actions.
    if len(matches) != len({action[0] for action in matches}):
        return None
    return next(iter(matches), None)


def action_aliases(role, subtype):
    """Old addition links used entry; aliases protect history, not new output."""
    return {"entry", "update"} if subtype == "addition" else {role}
