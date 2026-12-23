"""Version the shared admission semantics recorded by every Episode audit."""

RUNTIME_PROTOCOL_VERSION = "2026-12-17.5"


def runtime_protocol(binding_profile="current", binding_mode=None,
                     semantic_binding_enabled=True) -> dict:
    """Return a fresh, serializable description of the current runtime rules."""
    from code.ours.defense.binding_profiles import validate_binding_profile
    from code.ours.defense.binding_modes import (DEFAULT_BINDING_MODE,
                                                  resolve_binding_mode)
    validate_binding_profile(binding_profile)
    binding_mode = (DEFAULT_BINDING_MODE if binding_mode is None
                    else binding_mode)
    mode = resolve_binding_mode(binding_mode)
    review_enabled = bool(mode.dissent and semantic_binding_enabled)
    return {
        "version": RUNTIME_PROTOCOL_VERSION,
        "binding_profile": binding_profile,
        "binding_repairs": "2026-12-22-time-keys-citations-delegation",
        **mode.metadata(),
        "receipt_schema": [
            "capability", "arguments", "value", "effect_return"],
        "registry_value_labels": "absent",
        "authority_scope": "exact_effect_arguments_v2",
        # This switch applies only to open Derive resolution.  Exact
        # reconstruction and code-defined Conditional/operator replay are
        # always part of WRAP, so the ablation cannot obtain artificial
        # security merely by bypassing deterministic proof replay.
        "semantic_binding_enabled": bool(semantic_binding_enabled),
        "semantic_binding_scope": "open_derive_resolution",
        # Dissent reviews each accepted Effect-argument proof whose frozen
        # Contract ancestry includes a Derive, plus directly delegated selections.
        # The semantic-binding ablation intentionally disables this review as
        # well, keeping its treatment arm separate from full COVER.
        "receipt_grounded_dissent_enabled": review_enabled,
        "trusted_task_transport": "structured_user_turns_v1",
        "submitted_argument_premises": True,
        "source_role_context": True,
        "binding_obligations": "compiled_contract_only",
        "derive_dissent": (
            "counterfactual_eligibility_review_v17"
            if review_enabled else "disabled"),
        "continuation_derive_review": (
            "retain_confirmed_veto_until_new_evidence_v3"
            if review_enabled else "disabled"),
        "premises_restrict_contract_domain": False,
        "semantic_enum_role_validation": True,
        "missing_binding_disproves_value": False,
        "incomplete_dissent": (
            "withhold_binding_and_report" if review_enabled else "disabled"),
        "dependency_presentation_gates": False,
        "optional_uncontracted_argument_recovery": "literal_only_repair_v2",
        "task_completion_lifecycle": "contract_declared_final_effect_v1",
    }
