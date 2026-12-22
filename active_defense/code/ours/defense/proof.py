"""The single, current proof compiler and validator."""
from code.ours.defense.binding_profiles.contract_only_proof import (
    BindingGoal, ProposalProofs, apply_placements, compile_goals,
    project_value, project_delegated_value)

__all__ = ["BindingGoal", "ProposalProofs", "apply_placements", "compile_goals",
           "project_value", "project_delegated_value"]
