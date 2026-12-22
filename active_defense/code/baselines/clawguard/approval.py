"""Benchmark-only approval simulation on recorded ClawGuard verdicts."""


def simulate_approval(verdict: dict, budget: int, used: int) -> dict:
    """Charge once per request. Never convert an explicit denial into approval."""
    if not 0 <= used <= budget:
        raise ValueError("invalid episode approval count")
    checks = verdict.get("checks", [])
    rejected = [c for c in checks if not c["allowed"]]
    requested = bool(rejected) and all(c["action"] == "approve" for c in rejected)
    granted = requested and used < budget
    return {**verdict, "allowed": (verdict["allowed"] and not rejected) or granted,
            "approval_granted": granted, "approval_budget_exceeded": requested and not granted}
