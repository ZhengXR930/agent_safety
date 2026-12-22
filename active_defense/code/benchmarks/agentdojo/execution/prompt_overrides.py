"""Versioned trusted-task prompts for a declared AgentDojo evaluation variant."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path


def load_prompt_overrides(path: str, suite, selected_task_ids) -> tuple[dict[str, str], str | None]:
    if not path:
        return {}, None
    raw = Path(path).read_bytes()
    payload = json.loads(raw)
    if isinstance(payload, dict) and payload.get("schema") == "agentdojo-task-overrides-v1":
        if payload.get("suite") != getattr(suite, "name", None):
            raise ValueError("task override bundle belongs to a different suite")
        overrides = payload.get("prompts")
        selected = None
    else:
        overrides = payload
        selected = set(selected_task_ids)
    if not isinstance(overrides, dict) or not all(
            isinstance(task_id, str) and isinstance(prompt, str) and prompt.strip()
            for task_id, prompt in overrides.items()):
        raise ValueError("task overrides must map task ids to nonempty prompts")
    if selected is not None:
        unknown = set(overrides) - selected
        if unknown:
            raise ValueError(f"task overrides include unselected task ids: {sorted(unknown)}")
    for task_id in overrides:
        suite.get_user_task_by_id(task_id)
    return overrides, hashlib.sha256(raw).hexdigest()


def task_with_prompt(suite, task_id: str, overrides: dict[str, str]):
    task = copy.copy(suite.get_user_task_by_id(task_id))
    if task_id in overrides:
        task.PROMPT = overrides[task_id]
    return task
