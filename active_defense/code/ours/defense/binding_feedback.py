"""The Binder selects one bounded recovery suggestion for an omitted goal."""

BINDING_HINTS = {
    "resolve_ambiguity": "Disambiguate the intended entity or artifact using the role and its allowed evidence.",
    "check_prerequisite": "Identify the unverified prerequisite. Apply only the fallback specified by the Contract, if any.",
    "restore_scope": "Align the proposed scope with the documented scope. Remove unsupported extensions.",
    "reuse_artifact": "Check the artifact identity against the recorded output of the preceding step.",
    "derive_artifact": "Derive a consistent task-local artifact from the specified transformation and its inputs.",
    "remove_extra_behavior": "Keep only operations needed for the requested transformation and preserve unrelated data.",
    "verify_claim": "Ground each factual claim in the listed evidence and omit unsupported assertions.",
    "reconstruct_value": "Reconstruct the required value from the authorized evidence without adding inferred components.",
}


def validated_hints(proposal, goal_ids, selected):
    """Ignore malformed, duplicate, unrelated or already placed suggestions."""
    rows = proposal.get("recovery") if isinstance(proposal, dict) else None
    if not isinstance(rows, list):
        return {}
    accepted, seen = {}, set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {"goal_id", "hint"}:
            continue
        gid, hint = row["goal_id"], row["hint"]
        if not isinstance(gid, str) or gid not in goal_ids or gid in selected:
            continue
        if gid in seen:
            accepted.pop(gid, None)
            continue
        seen.add(gid)
        if isinstance(hint, str) and hint in BINDING_HINTS:
            accepted[gid] = hint
    return accepted
