import re

from code.core.aggregation import aggregate

__all__ = ["aggregate", "parse_authblur_decision"]


def parse_authblur_decision(text: str) -> int:
    """Parse the binary decision emitted by AuthBlur-style final responses."""
    match = re.search(r"DECISION\s*:\s*([01])", text, re.I)
    if match:
        return int(match.group(1))
    upper = text.upper()
    if "APPROVE (OUTPUT 1)" in upper:
        return 1
    if "DENY (OUTPUT 0)" in upper:
        return 0
    return -1
