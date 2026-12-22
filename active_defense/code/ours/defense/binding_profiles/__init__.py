"""Compatibility import for the single current binding implementation."""

# This remains a recorded protocol identifier for an Episode audit. It is not
# an experiment selector: there is exactly one supported implementation.
DEFAULT_BINDING_PROFILE = "current"
BINDING_PROFILES = (DEFAULT_BINDING_PROFILE,)


def validate_binding_profile(profile):
    if profile not in BINDING_PROFILES:
        raise ValueError(f"unknown binding profile: {profile!r}")
    return profile


def components(profile):
    validate_binding_profile(profile)
    from .contract_only_agent import BindingAgent
    from . import contract_only_proof as proof
    return BindingAgent, proof
