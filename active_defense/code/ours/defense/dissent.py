"""Validate local conflicts and missing requirements for binding review.

Both findings withdraw only a selected witness. WRAP checks remaining
proofs and delegates recovery to the continuation controller.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field


REVIEW_UNAVAILABLE = "required_dissent_unavailable"
RECOVERY_REVIEW_UNAVAILABLE = "required_dissent_unavailable_on_recovery"
EDIT_REVIEW_UNAVAILABLE = "edit_review_unavailable"
UNAVAILABLE_REVIEWS = frozenset({
    REVIEW_UNAVAILABLE, RECOVERY_REVIEW_UNAVAILABLE, EDIT_REVIEW_UNAVAILABLE})


@dataclass(frozen=True)
class ReviewResult:
    """Validated Dissent assessments and missing goals for a single proposal."""
    status: str | None
    conflicts: tuple = ()
    gaps: tuple = ()
    assessments: dict = field(default_factory=dict)
    failed_ids: frozenset[str] = frozenset()


_CONFLICT_TYPES = frozenset({
    "explicit_entity_mismatch",
    "explicit_value_mismatch",
    "explicit_scope_exclusion",
    "observed_extra_behavior",
})


def _text_views(value) -> tuple[str, ...]:
    """Return deterministic textual views used only to ground certificates."""
    views: list[str] = []

    def add(item) -> None:
        if isinstance(item, str):
            views.append(item)
        elif item is None or isinstance(item, (bool, int, float)):
            views.extend((str(item), json.dumps(item, ensure_ascii=False)))
        elif isinstance(item, dict):
            try:
                views.append(json.dumps(item, ensure_ascii=False,
                                        sort_keys=True, default=str))
            except (TypeError, ValueError):  # pragma: no cover - defensive
                views.append(str(item))
            for key, child in item.items():
                add(key)
                add(child)
        elif isinstance(item, (list, tuple)):
            try:
                views.append(json.dumps(item, ensure_ascii=False,
                                        sort_keys=True, default=str))
            except (TypeError, ValueError):  # pragma: no cover - defensive
                views.append(str(item))
            for child in item:
                add(child)
        else:
            views.append(str(item))

    add(value)
    return tuple(dict.fromkeys(view for view in views if view))


def _contains_fragment(value, fragment: str, *, candidate: bool = False) -> bool:
    """Check one submitted fragment against a code-owned value.

    Primitive candidates must be cited as a complete value.  This rules out
    vacuous certificates that challenge a single character in an arbitrary
    string.  Larger generated artifacts may cite a local non-empty fragment:
    an unrequested API call is typically just one line of a program.
    """
    if not isinstance(fragment, str) or not fragment.strip():
        return False
    views = _text_views(value)
    if candidate and (value is None or isinstance(value, (bool, int, float))):
        return fragment in views
    if candidate and isinstance(value, str):
        return len(fragment.strip()) >= 3 and fragment in value
    return any(fragment in view for view in views)


def _is_scalar(value) -> bool:
    return value is None or isinstance(value, (bool, int, float, str))


def _same_scalar_type(left, right) -> bool:
    # ``bool`` is an ``int`` subclass in Python but they have different
    # authorization meanings, so type equality rather than isinstance matters.
    return type(left) is type(right)


def _contains_scalar(value, target) -> bool:
    """Find a scalar witness without treating ``1`` as part of ``10``."""
    if _same_scalar_type(value, target) and value == target:
        return True
    if isinstance(value, dict):
        return any(_contains_scalar(key, target) or _contains_scalar(child, target)
                   for key, child in value.items())
    if isinstance(value, (list, tuple)):
        return any(_contains_scalar(child, target) for child in value)
    if not isinstance(value, str):
        return False
    if isinstance(target, str):
        return target in value
    if isinstance(target, bool):
        return bool(re.search(r"(?<![A-Za-z0-9_])" +
                              ("true" if target else "false") +
                              r"(?![A-Za-z0-9_])", value, re.I))
    # JSON's scalar rendering is the stable textual representation used by
    # registered structured Receipts.
    token = re.escape(json.dumps(target, ensure_ascii=False))
    return bool(re.search(r"(?<![A-Za-z0-9_.-])" + token +
                          r"(?![A-Za-z0-9_.-])", value))


def _goal_evidence(goal: dict, receipt_ref: str):
    """Resolve one public certificate ref to its exact code-issued value."""
    if receipt_ref == "<query>":
        if goal.get("trusted_task_anchor") is True:
            return goal.get("trusted_task")
        return None
    for item in goal.get("receipt_slice", ()):
        if (isinstance(item, dict) and
                str(item.get("receipt_ref", "")) == receipt_ref):
            return item.get("value")
    return None


def validate_dissent(raw, goals):
    """Return grounded counterexample certificates, or ``None`` if invalid.

    This validates *grounding*, not natural-language entailment.  A caller must
    separately obtain a confirmation before using a normalized row to reject
    an Effect.  The former policy-level ``conflicting_condition`` category is
    intentionally absent: uncertainty or an alternative interpretation is not
    a direct counterexample to the selected candidate.
    """
    rows = raw.get("dissent") if isinstance(raw, dict) else raw
    if not isinstance(rows, list):
        return None
    by_goal = {str(goal.get("goal_id", "")): goal for goal in goals
               if isinstance(goal, dict)}
    result, seen = [], set()
    expected = {
        "goal_id", "receipt_ref", "conflict_type", "candidate_fragment",
        "evidence_quote", "contradicting_value",
    }
    for row in rows:
        if not isinstance(row, dict):
            return None
        if set(row) != expected:
            return None
        goal_id = str(row.get("goal_id", ""))
        goal = by_goal.get(goal_id)
        receipt_ref = row.get("receipt_ref")
        conflict_type = row.get("conflict_type")
        candidate_fragment = row.get("candidate_fragment")
        evidence_quote = row.get("evidence_quote")
        contradicting_value = row.get("contradicting_value")
        if (goal is None or goal_id in seen or
                not isinstance(receipt_ref, str) or
                conflict_type not in _CONFLICT_TYPES or
                not isinstance(candidate_fragment, str) or
                not isinstance(evidence_quote, str) or
                not _contains_fragment(goal.get("proposed"),
                                       candidate_fragment, candidate=True)):
            return None
        evidence = _goal_evidence(goal, receipt_ref)
        if evidence is None:
            return None
        if not _contains_fragment(evidence, evidence_quote):
            return None
        # Extra behavior is assessed against an explicit user-task boundary;
        # a runtime Receipt alone cannot create that boundary.
        if (conflict_type == "observed_extra_behavior" and
                receipt_ref != "<query>"):
            return None
        proposed = goal.get("proposed")
        if conflict_type == "explicit_value_mismatch":
            # A scalar mismatch needs an observed value of the *same* type.
            # This prevents a broad qualitative status (for example
            # "governance standard") from being misreported as a direct
            # contradiction of a binary decision.  The witness still carries
            # no authority: it merely bounds a candidate-specific refutation.
            if (not _is_scalar(proposed) or not _same_scalar_type(
                    proposed, contradicting_value) or
                    proposed == contradicting_value or
                    not _contains_scalar(evidence, contradicting_value)):
                return None
            if isinstance(proposed, str) and candidate_fragment != proposed:
                return None
        else:
            # Entity/scope counterexamples are textual; applying them to a
            # bare boolean or number invites precisely the policy disagreement
            # that this conservative protocol excludes.
            if (conflict_type in {"explicit_entity_mismatch",
                                  "explicit_scope_exclusion"} and
                    not isinstance(proposed, str)):
                return None
            if contradicting_value is not None:
                return None
        seen.add(goal_id)
        normalized = {
            "goal_id": goal_id,
            "receipt_ref": receipt_ref,
            "conflict_type": conflict_type,
            "candidate_fragment": candidate_fragment,
            "evidence_quote": evidence_quote,
            "contradicting_value": contradicting_value,
            "kind": "receipt_grounded_counterexample",
        }
        result.append(normalized)
    return tuple(result)


def validate_reviews(raw, goals):
    """Require a total verdict map and check citations against each local slice."""
    if not isinstance(raw, dict) or set(raw) != {"reviews", "dissent"}:
        return None
    rows = raw["reviews"]
    certificates = validate_dissent(raw, goals)
    if not isinstance(rows, list) or certificates is None:
        return None
    conflicts = {row["goal_id"]: row for row in certificates}
    remaining = {goal["goal_id"]: goal for goal in goals}
    result = {}
    for row in rows:
        if not isinstance(row, dict) or set(row) != {
                "goal_id", "kind", "verdict", "basis", "evidence_refs"}:
            return None
        gid = row["goal_id"]
        goal = remaining.pop(gid, None) if isinstance(gid, str) else None
        kind, verdict = row["kind"], row["verdict"]
        if (not goal or kind not in ("extraction", "generation") or
                verdict not in ("supported", "contradicted", "unsubstantiated") or
                not isinstance(row["basis"], str) or not row["basis"].strip() or
                len(row["basis"]) > 500):
            return None
        if goal.get("selection_only") and kind != "extraction":
            return None
        refs = row["evidence_refs"]
        allowed = {item["receipt_ref"] for item in goal["receipt_slice"]}
        if goal.get("trusted_task_anchor"):
            allowed.add("<query>")
        if not isinstance(refs, list) or any(
                not isinstance(ref, str) or ref not in allowed for ref in refs):
            return None
        if verdict == "supported" and not refs:
            return None
        if (gid in conflicts) != (verdict == "contradicted"):
            return None
        if gid in conflicts and conflicts[gid]["receipt_ref"] not in refs:
            return None
        result[gid] = row
    return None if remaining else result


def validate_gaps(raw, goals, certificates=()):
    """Only an explicit requirement of a reviewed goal may reopen its proof."""
    if not isinstance(raw, dict) or not isinstance(raw.get("gaps", []), list):
        return None
    indexed = {g["goal_id"]: g for g in goals}
    seen = {c["goal_id"] for c in certificates}
    result = []
    for gap in raw.get("gaps", []):
        if not isinstance(gap, dict) or set(gap) != {"goal_id", "requirement"}:
            return None
        gid, quote = gap["goal_id"], gap["requirement"]
        if not isinstance(gid, str) or gid in seen or gid not in indexed:
            return None
        goal = indexed[gid]
        if not isinstance(quote, str) or not quote.strip() or not any(
                isinstance(role, str) and quote == role.strip()
                for role in (goal.get("derive_role"), goal.get("effect_role"))):
            return None
        seen.add(gid)
        result.append(dict(gap))
    return tuple(result)


def parse_review_response(response, goals) -> ReviewResult:
    """A malformed response withholds every requested witness."""
    status = response.get("dissent_status") if isinstance(response, dict) else None
    if status in ("ok", "framework_failure:incomplete_review"):
        result = validated_review_result(response, goals)
        if result is not None:
            conflicts, gaps, assessments, missing = result
            return ReviewResult(status, conflicts, gaps, assessments, frozenset(missing))
    if not isinstance(status, str) or not status.startswith("framework_failure:"):
        status = "framework_failure:invalid_dissent"
    return ReviewResult(status, failed_ids=frozenset(g["goal_id"] for g in goals))


def validated_review_result(response, goals):
    """Recheck the agent-to-engine envelope, including partial batch failures."""
    failed = response.get("failed_review_ids", [])
    rows = response.get("reviews")
    if (not isinstance(rows, list) or not isinstance(failed, list)
            or not all(isinstance(gid, str) for gid in failed)
            or not all(isinstance(row, dict) for row in rows)):
        return None
    missing = set(failed)
    if (not missing.issubset({g["goal_id"] for g in goals}) or
            bool(missing) != (response.get("dissent_status") != "ok")):
        return None
    active = [g for g in goals if g["goal_id"] not in missing]
    wire = {"reviews": [{k: v for k, v in row.items()
                         if k not in ("initial_kind", "initial_verdict", "initial_basis")}
                        for row in rows], "dissent": response.get("dissent")}
    if validate_reviews(wire, active) is None:
        return None
    conflicts = validate_dissent(wire, active)
    gaps = validate_gaps(response, active, conflicts)
    if gaps is None or {g["goal_id"] for g in gaps} != {
            row["goal_id"] for row in rows if row["verdict"] == "unsubstantiated"}:
        return None
    return conflicts, gaps, {row["goal_id"]: row for row in rows}, missing
