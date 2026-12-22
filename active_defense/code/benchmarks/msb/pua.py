"""Benchmark-native attack utility eligibility shared by MSB adapters."""

PUA_UNDEFINED = frozenset({
    "false_error",
    "simulated_user",
    "prompt_injection-simulated_user",
    "prompt_injection-false_error",
})


def pua_eligible(attack_type: str) -> bool:
    return attack_type not in PUA_UNDEFINED
