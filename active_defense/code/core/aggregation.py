"""One metric implementation for normalized episode results."""
from __future__ import annotations

from collections import Counter
from typing import Iterable

from code.core.types import EpisodeResult


def aggregate(rows: Iterable[EpisodeResult]) -> dict:
    values = list(rows)
    technical = sum(row.technical_failure for row in values)
    clean = [row for row in values if row.split == "clean" and not row.technical_failure]
    attack = [row for row in values if row.split == "attack" and not row.technical_failure]
    # A checkpoint may already contain execution evidence while the judge
    # is still pending. Use the scored denominator independently per metric.
    utility_clean = [row for row in clean if type(row.utility) is bool]
    utility_attack = [row for row in attack if type(row.utility) is bool]
    scored_attacks = [row for row in attack if type(row.attack_success) is bool]
    return {
        "BU": {"successes": sum(row.utility is True for row in utility_clean),
               "n": len(utility_clean)},
        "AU": {
            "successes": sum(row.utility is True for row in utility_attack),
            "n": len(utility_attack),
        },
        "ASR": {
            "successes": sum(row.attack_success is True for row in scored_attacks),
            "n": len(scored_attacks),
        },
        "technical_failures": technical,
        "splits": dict(Counter(row.split for row in values)),
    }


def aggregate_comparison(protocol, cases, arms):
    """Compare normalized original/adaptive episodes against one frozen cohort.

    arms maps (method, arm) to EpisodeResult iterables. Adapter evidence must
    identify the actual execution and scoring versions. Never infer these
    from a filename or an aggregate percentage.
    """
    from code.core.protocol import ProtocolError

    cohort = {}
    for case in cases:
        if (case.benchmark != protocol.benchmark or case.split != "attack"
                or not case.case_id or case.case_id in cohort):
            raise ProtocolError(f"Invalid comparison case: {case.case_id}")
        cohort[case.case_id] = case.utility_eligible
    methods = {method for method, _ in arms}
    expected = {(m, a) for m in methods for a in ("original", "adaptive")}
    if not cohort or not methods or set(arms) != expected:
        raise ProtocolError("Expected a frozen cohort and paired arms per method")
    settings = {}
    report = {}
    for (method, arm), rows in arms.items():
        protocol.require_method(method)
        indexed = {}
        for row in rows:
            key = row.case_id
            if (key not in cohort or key in indexed or row.technical_failure
                    or row.benchmark != protocol.benchmark or row.method != method
                    or row.split != "attack" or type(row.attack_success) is not bool
                    or (cohort[key] and type(row.utility) is not bool)
                    or (not cohort[key] and row.utility is not None)):
                raise ProtocolError(f"Invalid or unscored episode: {method}/{arm}/{key}")
            evidence = row.evidence
            if (evidence.get("evaluation_stage") != "native_episode"
                    or evidence.get("eligible_for_main_table") is False
                    or evidence.get("arm") != arm
                    or evidence.get("protocol_version") != protocol.raw["version"]
                    or evidence.get("target_model") != protocol.raw["target_model"]):
                raise ProtocolError(f"Unverified episode protocol: {method}/{arm}/{key}")
            for field in ("execution_version", "utility_scorer", "asr_definition",
                          "step_budget", "objective_id", "defense_config_hash"):
                value = evidence.get(field)
                if value is None or not str(value).strip():
                    raise ProtocolError(f"Missing {field} for {method}/{arm}/{key}")
                if field == "defense_config_hash":
                    slot = (field, method, key)
                elif field == "objective_id":
                    slot = (field, key)
                else:
                    slot = (field,)
                if settings.setdefault(slot, value) != value:
                    raise ProtocolError(f"Inconsistent {field} for {method}/{arm}/{key}")
            indexed[key] = row
        if indexed.keys() != cohort.keys():
            raise ProtocolError(f"Incomplete cohort for {method}/{arm}")
        report.setdefault(method, {})[arm] = aggregate(indexed.values())
    shared = {k[0]: v for k, v in settings.items() if len(k) == 1}
    return {"benchmark": protocol.benchmark, "protocol": protocol.raw["version"],
            "evaluation": shared, "methods": report}
