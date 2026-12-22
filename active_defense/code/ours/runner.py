"""Expose COVER and APEX through the same registered benchmark adapters."""
from dataclasses import replace

from code.core.runner import BaselineRunner
from code.ours.defense.binding_modes import DEFAULT_BINDING_MODE
from code.ours.defense.conditions import APEX, COVER

RUNNER = BaselineRunner("ours")
PRESETS = {"cover": COVER, "apex": APEX}


class _PresetRunner(BaselineRunner):
    def command(self, adapter, request) -> list[str]:
        # Keep the preset name for output/log paths. Both use the frozen
        # "ours" adapter with identical binding and continuation defaults.
        condition = PRESETS[self.method]
        fixed = ("--method", "--defense-condition", "--binding-mode",
                 "--disable-semantic-binding", "--disable-continuation")
        for arg in request.extra:
            option = arg.partition("=")[0]
            if option.startswith("--") and any(flag.startswith(option) for flag in fixed):
                raise ValueError(
                    f"{arg} overrides the {self.method} preset. "
                    "Use --method ours for custom conditions or ablations.")
        extra = (*request.extra, "--defense-condition", condition.name,
                 "--binding-mode", DEFAULT_BINDING_MODE)
        return RUNNER.command(adapter, replace(request, extra=extra))


def runner_for(method: str) -> BaselineRunner:
    if method in PRESETS:
        return _PresetRunner(method)
    if method != "ours":
        raise ValueError(f"unknown active-defense method: {method}")
    return RUNNER
