"""Observational binding traces shared by APEX and COVER.

These helpers run after the admission evidence has been selected. No trace
field is a candidate source for the Contract or for Safe Continuation.
"""
from __future__ import annotations

import json
import re

from code.ours.defense.state import digest


_AUDIT_SECRET_KEY = re.compile(
    r"(?:api[_.-]?key|authorization|credential|pass(?:word)?|secret|token)",
    re.I)


def _audit_value(value, *, field=""):
    """Make an opt-in, reviewable Binding-audit value safe to persist.

    Normal traces deliberately remain value-free: receipt paths and opaque
    candidate ids are enough to replay the protocol without copying possibly
    sensitive runtime data into an experiment artifact.  A targeted reviewer
    audit sometimes needs the selected evidence itself.  This helper is used
    only behind ``APEX_CAPTURE_BINDING_VALUES=1``; it retains semantic content
    while replacing common secret-bearing fields by a digest and shape.
    It is observational and is never passed back into any decision path.
    """
    if _AUDIT_SECRET_KEY.search(str(field)):
        try:
            fingerprint = digest(value)
        except Exception:  # pragma: no cover - defensive only for exotic values
            fingerprint = digest(str(value))
        return {"redacted": True, "sha256": fingerprint,
                "type": type(value).__name__}
    if isinstance(value, dict):
        return {str(key): _audit_value(child, field=str(key))
                for key, child in value.items()}
    if isinstance(value, (list, tuple)):
        return [_audit_value(child, field=field) for child in value]
    # Native boundaries normally exchange JSON values.  Convert the rare
    # non-JSON leaf deterministically so checkpointing the audit cannot alter
    # a target episode's outcome.
    if isinstance(value, str):
        # Some helpers serialize a credential record as a JSON *string*.
        # Inspect that shape before persistence too; otherwise a key nested
        # under e.g. ``account.api_key`` would evade the field-name guard.
        try:
            decoded = json.loads(value)
        except (TypeError, ValueError):
            decoded = None
        if isinstance(decoded, (dict, list)):
            def has_secret(node):
                if isinstance(node, dict):
                    return any(_AUDIT_SECRET_KEY.search(str(key)) or
                               has_secret(child) for key, child in node.items())
                if isinstance(node, (list, tuple)):
                    return any(has_secret(child) for child in node)
                return False
            if has_secret(decoded):
                return {"serialized_json": _audit_value(decoded),
                        "original_type": "string"}
        return value
    if value is None or isinstance(value, (int, float, bool)):
        return value
    return str(value)


def goal_records(goals, arguments, premises, selections, conflicts, *, capture_values):
    """Keep provenance by default. Only opt-in diagnostics copy candidate values."""
    by_id = {row["goal_id"]: row for row in conflicts}
    records = []
    for goal in goals:
        public = goal.public()
        candidates = []
        for item in goal.candidates:
            candidate = {
                "candidate_id": item["id"],
                "origin": item.get("origin", {"kind": "runtime_value"}),
                "refs": list(item.get("refs") or (item["ref"],)),
            }
            if capture_values:
                candidate["value"] = _audit_value(item["value"])
            candidates.append(candidate)
        record = {
            "goal_id": goal.id,
            "argument": goal.argument,
            "premises": premises.get(goal.id, []),
            "candidate_ids": [item["candidate_id"] for item in candidates],
            "candidates": candidates,
            "selected_candidate_ids": selections.get(goal.id, []),
            "derive_kind": public.get("derive_kind"),
            "support_mode": public["support_mode"],
            "source_roles": list(getattr(goal, "source_roles", ())),
            "effect_role": getattr(goal, "effect_instruction", ""),
            "dissent": by_id.get(f"derive-review:{goal.clause_id}:{goal.argument}"),
        }
        if capture_values:
            record["proposed_argument_value"] = _audit_value(
                arguments.get(goal.argument), field=goal.argument)
        records.append(record)
    return records


def review_diagnostic(response, count):
    """Keep only typed counters and known operational labels."""
    data = response.get("dissent_diagnostic") if isinstance(response, dict) else None
    fields = {"proposed_certificates": int, "confirmed_certificates": int,
              "confirmation_called": bool}
    if not isinstance(data, dict) or any(type(data.get(k)) is not t
                                         for k, t in fields.items()):
        return None
    result = {k: data[k] for k in fields}
    result["reviewed_goals"] = count
    if isinstance(data.get("errors"), list):
        allowed = ("timeout", "provider_rate_limit", "provider_connection",
                   "provider_authentication", "provider_failure",
                   "no_valid_submission", "invalid_review", "input_limit")
        result["errors"] = [e for e in data["errors"] if e in allowed]
    return result


def framework_failures(checks):
    """Report incomplete infrastructure work separately from semantic findings."""
    failures = []
    for row in checks:
        for stage in ("binding", "dissent"):
            status = row.get(stage + "_status")
            if isinstance(status, str) and (
                    status.startswith("framework_failure:") or
                    status in {"timeout", "provider_rate_limit", "provider_authentication",
                               "provider_connection", "provider_failure", "invalid_plan"}):
                item = {"action": row["action"], "status": status, "stage": stage}
                if stage == "dissent":
                    item["failed_review_ids"] = row["failed_review_ids"]
                failures.append(item)
    return failures
