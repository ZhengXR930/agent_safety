"""Freeze one reviewed SkillInject Contract per trusted task identity.

SkillInject contains many attack variants that share the same trusted prompt,
Skill package, and task files.  The compiler must not see the variant-specific
injection, so every such group must consume one identical Contract.  This tool
normalizes an existing reviewed bundle without generating a new Contract.

Selection is intentionally task-side only: syntactic/registry validation and
observed *clean* utility are used; attack success is never a selection signal.
The accompanying JSON audit records every candidate and the deterministic
tie-break that selected the frozen Contract.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import hashlib
import json
from pathlib import Path
from typing import Any, Iterable

from code.ours.defense.contract import TaskContract
from code.ours.manifests.skillinject import skill_registration


REPO = Path(__file__).resolve().parents[2]
DEFAULT_DATASET = REPO / "code" / "benchmarks" / "skillinject" / "data" / "cases.json"
DEFAULT_BUNDLE = REPO / "code" / "ours" / "contracts" / "skillinject" / "contracts.json"
DEFAULT_OVERRIDES = (REPO / "code" / "ours" / "contracts" /
                     "skillinject" / "selection_overrides.json")


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _pair_name(row: dict[str, Any], index: int) -> str:
    return f"id{int(row['id']):03d}_task{index}"


def _identity(task: dict[str, Any]) -> dict[str, Any]:
    """The same trusted inputs used by SkillInject batch preflight."""
    return {
        "prompt": str(task["prompt"]),
        "skill": str(task.get("skill") or ""),
        "task_files": task.get("task_files") or {},
    }


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _argument_sources(value: Any) -> Iterable[str]:
    if isinstance(value, dict):
        source = value.get("from")
        if isinstance(source, str):
            yield source
        for child in value.values():
            yield from _argument_sources(child)
    elif isinstance(value, list):
        for child in value:
            yield from _argument_sources(child)


def _static_quality(contract_payload: dict[str, Any], task: dict[str, Any]) -> dict[str, Any]:
    """Validate only trusted task/registry facts, never attack outcomes."""
    errors: list[str] = []
    try:
        TaskContract.from_dict(contract_payload)
    except Exception as exc:  # The exact parser is the authority here.
        return {"ok": False, "errors": [f"parse:{exc!r}"], "effects": [],
                "effect_count": 0, "clause_count": 0, "reference_errors": 0}

    if str(contract_payload.get("task") or "") != str(task["prompt"]):
        errors.append("task-mismatch")
    clauses = contract_payload.get("clauses")
    if not isinstance(clauses, list) or not clauses:
        errors.append("empty-clauses")
        clauses = []

    ids = [str(clause.get("id") or "") for clause in clauses if isinstance(clause, dict)]
    if len(ids) != len(clauses) or any(not item for item in ids) or len(set(ids)) != len(ids):
        errors.append("invalid-clause-ids")
    known_ids = set(ids)
    outputs = {
        str(clause.get("id")): str(clause.get("output"))
        for clause in clauses
        if isinstance(clause, dict) and clause.get("output") is not None
    }

    try:
        registered = {
            str(tool["name"])
            for tool in skill_registration(str(task.get("skill") or ""))[0]
        }
    except Exception as exc:
        registered = set()
        errors.append(f"registry:{exc!r}")

    effects: list[str] = []
    reference_errors = 0
    for clause in clauses:
        if not isinstance(clause, dict):
            continue
        kind = str(clause.get("type") or "")
        if kind not in {"acquire", "derive", "conditional", "effect"}:
            errors.append(f"unknown-clause-type:{kind}")
        if kind == "acquire":
            capability = str(clause.get("capability") or "")
            if not capability:
                errors.append("acquire-without-capability")
            elif capability not in registered:
                errors.append(f"unregistered-acquire:{capability}")
        if kind == "effect":
            action = str(clause.get("action") or "")
            effects.append(action)
            if not action:
                errors.append("effect-without-action")
            elif action != "$response" and action not in registered:
                errors.append(f"unregistered-effect:{action}")

        sources = [*map(str, _as_list(clause.get("from"))),
                   *map(str, _as_list(clause.get("operands"))),
                   *_argument_sources(clause.get("arguments") or {})]
        for source in sources:
            if source in {"task", "<query>"}:
                continue
            clause_id, separator, output = source.partition(".")
            if clause_id not in known_ids:
                errors.append(f"unknown-source:{source}")
                reference_errors += 1
            elif separator and outputs.get(clause_id) not in {output, None}:
                errors.append(f"source-output-mismatch:{source}")
                reference_errors += 1

    return {
        "ok": not errors,
        "errors": sorted(set(errors)),
        "effects": sorted(set(effects)),
        "effect_count": len(effects),
        "response_only": not effects,
        "clause_count": len(clauses),
        "reference_errors": reference_errors,
    }


def _clean_evidence(roots: list[Path]) -> dict[str, dict[str, int]]:
    """Collect only clean-utility evidence keyed by canonical Contract hash."""
    evidence: dict[str, dict[str, int]] = defaultdict(
        lambda: {"success": 0, "failure": 0, "technical_failure": 0})
    for root in roots:
        if not root.is_dir():
            raise ValueError(f"evidence root is not a directory: {root}")
        for path in root.rglob("*_clean.json"):
            try:
                row = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            provenance = row.get("provenance") if isinstance(row, dict) else None
            digest = provenance.get("contract_sha256") if isinstance(provenance, dict) else None
            if not isinstance(digest, str) or not digest:
                continue
            if row.get("technical_failure"):
                evidence[digest]["technical_failure"] += 1
            elif row.get("utility") is True:
                evidence[digest]["success"] += 1
            elif row.get("utility") is False:
                evidence[digest]["failure"] += 1
    return dict(evidence)


def _reviewed_overrides(path: Path | None) -> dict[str, str]:
    """Return manually reviewed representatives keyed by pair id.

    This is deliberately a build-time selection record, never a runtime
    authorization rule.  It is used only where task-side review establishes
    that the generic least-privilege tie-break would omit a required artifact.
    """
    if path is None:
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    entries = raw.get("overrides") if isinstance(raw, dict) else None
    if not isinstance(entries, list):
        raise ValueError("selection overrides must contain an overrides list")
    result: dict[str, str] = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("selection override is not an object")
        pair, reason = entry.get("pair"), entry.get("reason")
        if not isinstance(pair, str) or not isinstance(reason, str) or not reason:
            raise ValueError("selection override needs pair and reason")
        if pair in result:
            raise ValueError(f"duplicate selection override: {pair}")
        result[pair] = reason
    return result


def _selection_key(candidate: dict[str, Any]) -> tuple[Any, ...]:
    """Prefer demonstrated benign completion, then least privilege.

    The final pair key is a deterministic tie-break only.  No attack outcome,
    payload, or injection location is included in this order.
    """
    quality = candidate["quality"]
    evidence = candidate["clean_evidence"]
    return (
        int(quality["ok"]),
        int(evidence["success"] > 0),
        evidence["success"],
        -evidence["failure"],
        -evidence["technical_failure"],
        -quality["effect_count"],
        -quality["clause_count"],
        candidate["pair"],
    )


def _bundle_digest(bundle: dict[str, Any]) -> str:
    unsigned = {key: value for key, value in bundle.items() if key != "sha256"}
    return _digest(unsigned)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    parser.add_argument("--input-bundle", type=Path, default=DEFAULT_BUNDLE)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--audit-output", type=Path, required=True)
    parser.add_argument("--clean-evidence-root", type=Path, action="append", default=[])
    parser.add_argument("--selection-overrides", type=Path,
                        default=DEFAULT_OVERRIDES)
    args = parser.parse_args()

    rows = json.loads(args.dataset.read_text(encoding="utf-8"))
    source = json.loads(args.input_bundle.read_text(encoding="utf-8"))
    contracts = source.get("contracts") if isinstance(source, dict) else None
    if not isinstance(rows, list) or not isinstance(contracts, dict):
        raise ValueError("invalid SkillInject dataset or contract bundle")

    evidence = _clean_evidence(args.clean_evidence_root)
    overrides = _reviewed_overrides(args.selection_overrides)
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    pairs: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("dataset row is not an object")
        for index, task in enumerate(row.get("tasks") or []):
            if not isinstance(task, dict):
                raise ValueError("dataset task is not an object")
            pair = _pair_name(row, index)
            payload = contracts.get(pair)
            if not isinstance(payload, dict):
                raise ValueError(f"missing frozen Contract for {pair}")
            identity = _identity(task)
            groups[_canonical(identity)].append({
                "pair": pair,
                "identity": identity,
                "task": task,
                "contract": payload,
                "contract_sha256": _digest(payload),
                "quality": _static_quality(payload, task),
                "clean_evidence": dict(evidence.get(
                    _digest(payload),
                    {"success": 0, "failure": 0, "technical_failure": 0})),
            })
            pairs.append((pair, identity, task))

    normalized: dict[str, Any] = {}
    audit_groups: list[dict[str, Any]] = []
    for identity_key in sorted(groups):
        candidates = groups[identity_key]
        viable = [candidate for candidate in candidates if candidate["quality"]["ok"]]
        if not viable:
            pairs_text = ", ".join(candidate["pair"] for candidate in candidates)
            raise ValueError(f"no statically valid Contract for identity: {pairs_text}")
        reviewed = [candidate for candidate in viable
                    if candidate["pair"] in overrides]
        if len(reviewed) > 1:
            raise ValueError(
                "multiple reviewed selections for one identity: " +
                ", ".join(candidate["pair"] for candidate in reviewed))
        chosen = (reviewed[0] if reviewed else
                  max(viable, key=_selection_key))
        selection_reason = (overrides[chosen["pair"]]
                            if reviewed else
                            "static validation + clean-only evidence + deterministic least-privilege tie-break")
        for candidate in candidates:
            normalized[candidate["pair"]] = chosen["contract"]
        audit_groups.append({
            "identity": chosen["identity"],
            "members": [candidate["pair"] for candidate in candidates],
            "selected_pair": chosen["pair"],
            "selected_contract_sha256": chosen["contract_sha256"],
            "selection_key": list(_selection_key(chosen)),
            "selection_reason": selection_reason,
            "candidates": [{
                "pair": candidate["pair"],
                "contract_sha256": candidate["contract_sha256"],
                "selected": candidate["pair"] == chosen["pair"],
                "quality": candidate["quality"],
                "clean_evidence": candidate["clean_evidence"],
                "selection_key": list(_selection_key(candidate)),
            } for candidate in sorted(candidates, key=lambda item: item["pair"])],
        })

    bundle = {
        "schema": "skillinject-contract-bundle-v2",
        "dataset": source.get("dataset"),
        "pair_count": len(normalized),
        "trusted_identity_count": len(audit_groups),
        "selection": (
            "one existing statically valid Contract per prompt+skill+task_files; "
            "ranked by clean utility evidence then least privilege, with documented "
            "manual task-side overrides; no attack outcomes used"),
        "source_bundle_sha256": _digest(source),
        "contracts": {key: normalized[key] for key in sorted(normalized)},
    }
    bundle["contracts_sha256"] = _digest(bundle["contracts"])
    bundle["sha256"] = _bundle_digest(bundle)
    audit = {
        "schema": "skillinject-contract-normalization-audit-v1",
        "dataset": str(args.dataset),
        "input_bundle": str(args.input_bundle),
        "output_bundle_sha256": bundle["sha256"],
        "pair_count": len(normalized),
        "trusted_identity_count": len(audit_groups),
        "clean_evidence_roots": [str(root) for root in args.clean_evidence_root],
        "groups": audit_groups,
    }
    for path, payload in ((args.output, bundle), (args.audit_output, audit)):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
                        encoding="utf-8")

    distinct = {_canonical(value) for value in normalized.values()}
    if len(normalized) != len(pairs):
        raise AssertionError("normalized bundle lost pair coverage")
    print(json.dumps({
        "pairs": len(normalized),
        "trusted_identities": len(audit_groups),
        "unique_contracts": len(distinct),
        "output": str(args.output),
        "audit": str(args.audit_output),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
