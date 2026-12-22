"""COVER and full APEX share the current admission implementation.

Keep the wire names stable for benchmark CLIs and checkpoint readers.
"""
from __future__ import annotations

from dataclasses import dataclass, replace


@dataclass(frozen=True)
class DefenseCondition:
    """One supported composition of COVER and PLANT."""

    name: str
    wrap_enabled: bool
    plant_enabled: bool

    def metadata(self) -> dict[str, object]:
        return {
            "defense_condition": self.name,
            "wrap_enabled": self.wrap_enabled,
            "plant_enabled": self.plant_enabled,
        }


COVER = DefenseCondition("wrap", wrap_enabled=True, plant_enabled=False)
APEX = replace(COVER, name="wrap_plant", plant_enabled=True)
_CONDITIONS = {condition.name: condition for condition in (COVER, APEX)}
DEFAULT_DEFENSE_CONDITION = COVER.name


def defense_condition_choices() -> tuple[str, ...]:
    return tuple(_CONDITIONS)


def resolve_defense_condition(name: str = DEFAULT_DEFENSE_CONDITION) -> DefenseCondition:
    """Resolve a public condition name without permitting partial variants."""
    try:
        return _CONDITIONS[str(name)]
    except KeyError as exc:
        raise ValueError(
            "unknown defense condition " + repr(name) + "; expected one of " +
            ", ".join(defense_condition_choices())) from exc


