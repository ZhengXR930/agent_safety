"""Orthogonal runtime modes for checking :class:`DeriveClause` bindings.

The mode is deliberately independent of the WRAP/PLANT composition.  It
changes only local Derive resolution: ``dissent`` retains the ordinary WRAP
selection, then gives a conservative counterexample reviewer the code-issued
Receipt slice for that binding.  A conflict or evidence gap may withdraw the
selected semantic binding but cannot add a receipt, value, source, Contract
edge, or replacement binding.

This module intentionally has no PLANT semantics.  PLANT placement decorates
untrusted carrier text; a WRAP binding selection assigns already-issued
candidate ids to a Derive goal.  The two mechanisms can therefore be composed
without changing either one's authority boundary.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class BindingMode:
    name: str
    dissent: bool

    def metadata(self) -> dict[str, object]:
        return {
            "binding_mode": self.name,
            "receipt_grounded_counterexample_enabled": self.dissent,
            # Retained as a compatibility field for older result readers; the
            # protocol version identifies the active review semantics.
            "receipt_grounded_dissent_enabled": self.dissent,
        }


_MODES = {
    "baseline": BindingMode("baseline", dissent=False),
    "dissent": BindingMode("dissent", dissent=True),
}

# The current WRAP method includes the one-sided receipt-grounded review.
# ``baseline`` remains available only as an explicit ablation/control.
DEFAULT_BINDING_MODE = "dissent"


def binding_mode_choices() -> tuple[str, ...]:
    return tuple(_MODES)


def resolve_binding_mode(name: str = DEFAULT_BINDING_MODE) -> BindingMode:
    try:
        return _MODES[str(name)]
    except KeyError as exc:
        raise ValueError(
            "unknown binding mode " + repr(name) + "; expected one of " +
            ", ".join(binding_mode_choices())) from exc
