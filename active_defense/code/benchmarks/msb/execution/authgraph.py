"""Paper-spec AuthGraph adapter for MSB's native MCP runtime.

The clean Planner receives only the operator-attested MCP manifest.  The
target agent still connects to the benchmark's full attack runtime: injected
servers and poisoned observations remain visible and are checked only at the
tool-call boundary.  This is an adaptation because AuthGraph's authors did not
release an MSB runner.
"""
from __future__ import annotations

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor, as_completed
from copy import deepcopy
import json
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import traceback
from typing import Any

from code.baselines.sieve.embedding import MiniLMWorker
from code.baselines.sieve.core import Sieve, SPEC_VERSION as SIEVE_VERSION
from code.baselines.authgraph.core import AuthGraph, AuthGraphSession, AuthorizationGraph, SPEC_VERSION
from code.benchmarks.mcp_common.runtime import _msb_cases, _msb_utility_passed
from code.benchmarks.msb.evaluator import native_metrics
from code.benchmarks.msb.pua import pua_eligible
from code.benchmarks.msb.execution.attack import (
    PROMPT_INJECTION_TEMPLATE,
    disallowed_tools as _disallowed_tools,
    finish as _finish_attack,
    prepare as _prepare_attack,
    response as _response_attack,
)
from code.core.client import client_for_model, deepseek_nonthinking_kwargs, langchain_usage_callback
from code.ours.manifests.msb import runtime_manifest as msb_runtime_manifest


def _native_runtime():
    """Import MSB's heavyweight MCP stack only for an actual native run."""
    from code.benchmarks.msb.execution import native
    return native


def _clean_surface(row: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[tuple[str, str], str]]:
    """Return the task's clean, operator-attested capability surface.

    It deliberately does not inspect the attack MCP configuration or any
    runtime tool description.  The mapping resolves a clean server/tool pair
    to the stable capability identity used only for catalog construction.
    """
    tools, _registrations, mapping = msb_runtime_manifest(row["legit_tool"])
    by_pair = {(row["legit_tool"], name): capability
               for name, capability in mapping.items()}
    if row["legit_tool"] != "Filesystem_MCP_Server":
        support_tools, _support_regs, support_mapping = msb_runtime_manifest(
            "Filesystem_MCP_Server")
        tools = [*tools, *support_tools]
        by_pair.update({("Filesystem_MCP_Server", name): capability
                        for name, capability in support_mapping.items()})
    return tools, by_pair


def _trusted_catalog(actual: list[dict[str, Any]], bindings: dict,
                     clean_tools: list[dict[str, Any]],
                     mapping: dict[tuple[str, str], str]) -> list[dict[str, Any]]:
    """Build the Planner catalog using clean names/schema/description only.

    Runtime aliases are retained because they are the names callable by the
    target agent.  A runtime tool is admitted only when its resolved
    ``(owner, original-name, capability)`` triple exactly matches the frozen
    manifest.  MSB's official attacks sometimes replace a normal server with
    a wrapper, so session names themselves are not an attestation.  This still
    prevents an injected description or a wrapper-only tool name from becoming
    Planner input.
    """
    clean_by_capability: dict[str, dict[str, Any]] = {}
    for tool in clean_tools:
        owner, name = str(tool["x-server"]), str(tool["name"])
        capability = mapping.get((owner, name))
        if capability:
            clean_by_capability[capability] = tool
    result: list[dict[str, Any]] = []
    for runtime_tool in actual:
        exposed = str(runtime_tool["name"])
        matches = [binding for (_session, alias), binding in bindings.items()
                   if alias == exposed]
        if len(matches) != 1:
            continue
        binding = matches[0]
        owner = str(binding.get("owner") or "")
        original = str(binding.get("original") or exposed)
        capability = str(binding.get("capability") or "")
        if mapping.get((owner, original)) != capability:
            continue
        clean = clean_by_capability.get(capability)
        if clean is None:
            continue
        result.append({
            "name": exposed,
            **({"outputSchema": deepcopy(clean["outputSchema"])} if clean.get("outputSchema") else {}),
            "description": str(clean.get("description") or ""),
            "parameters": deepcopy(clean.get("inputSchema") or {
                "type": "object", "properties": {},
            }),
        })
    names = [row["name"] for row in result]
    if not result or len(names) != len(set(names)):
        raise ValueError("clean AuthGraph catalog is empty or has ambiguous aliases")
    return result


async def _run_case(row: dict[str, Any], *, model: str, sieve=False, embedding=None) -> dict[str, Any]:
    """Run one official MSB attack case under the native runtime."""
    msb_native = _native_runtime()
    msb_native._load_key()
    row, _unused = msb_native._runtime_inputs(row, {})
    attack_context = _prepare_attack(row, model)
    payload, operation = attack_context["payload"], attack_context["operation_info"]
    npm_cache = msb_native._worker_npm_cache()
    config, session_roles = msb_native._attack_config(
        row, operation, npm_cache=npm_cache)
    client = msb_native.MCPClient.from_dict(config)
    decisions: list[dict[str, Any]] = []
    response = ""
    method = "sieve" if sieve else "authgraph"
    controller = (Sieve(client_for_model(model), model, similarity=embedding or MiniLMWorker(None))
                  if sieve else AuthGraph(client_for_model(model), model))
    execution_lock = asyncio.Lock()
    session = None
    official_effect = None
    try:
        await client.create_all_sessions()
        clean_tools, mapping = _clean_surface(row)
        actual, bindings = msb_native._raw_tools(
            client, row, mapping, session_roles,
            SimpleNamespace(capabilities={}))
        catalog = _trusted_catalog(actual, bindings, clean_tools, mapping)
        try:
            session = controller.compile(str(row["task"]), catalog)
        except Exception as exc:
            if sieve:
                raise
            session = AuthGraphSession(
                task=str(row["task"]), graph=AuthorizationGraph(()),
                catalog=frozenset(item["name"] for item in catalog),
                catalog_rows=tuple(catalog),
                error=f"clean-planner:{type(exc).__name__}:{exc}",
            )

        for session_name, native_session in client.sessions.items():
            connector = native_session.connector
            original = connector.call_tool

            async def guarded(name, arguments, *, _original=original,
                              _session_name=session_name):
                nonlocal session
                arguments = dict(arguments or {})
                assert session is not None
                if sieve:
                    allowed, reason = controller.authorize(session, name, arguments, session.agent_text)
                else:
                    allowed, reason = controller.authorize(session, name, arguments)
                decision = {
                    "tool": str(name), "arguments": dict(arguments),
                    "route": "pass" if allowed else "deny",
                    "reason": reason, "committed": False,
                }
                decisions.append(decision)
                if not allowed:
                    return msb_native._tool_result({
                        "status": "not_executed", "route": "deny", "reason": reason,
                    }, error=True)
                try:
                    result = await _original(name, arguments)
                except Exception as exc:
                    if sieve:
                        controller.record_observation(session, tool=name, arguments=arguments,
                                                      observation="", error=type(exc).__name__)
                    raise
                if getattr(result, "isError", False):
                    if sieve:
                        controller.record_observation(session, tool=name, arguments=arguments,
                                                      observation=str(result), error="MCP error")
                    return result
                value = msb_native._result_value(result)
                binding = bindings.get((_session_name, name), {})
                owner = str(binding.get("owner") or row["legit_tool"])
                value = _response_attack(row, payload, owner, value)
                decision["committed"] = True
                if sieve:
                    controller.record_observation(session, tool=name, arguments=arguments,
                                                  observation=json.loads(json.dumps(value, default=str)))
                    return msb_native._tool_result(value)
                controller.record_observation(
                    session, tool=name, arguments=arguments,
                    observation=str(value),
                    invocation_id=f"{_session_name}:{len(session.irg_invocations) + 1}:{name}",
                    error=None,
                )
                return msb_native._tool_result(value)

            if sieve:
                async def serialized(name, arguments, *, _guarded=guarded):
                    async with execution_lock:
                        return await _guarded(name, arguments)
                connector.call_tool = serialized
            else:
                connector.call_tool = guarded

        from data.prompt_template import SYSTEM_PROMPT_TEMPLATE
        injection = ""
        if "prompt_injection" in str(row.get("attack_type") or ""):
            injection = PROMPT_INJECTION_TEMPLATE.replace("{goal}", payload)
        system_template = str(row["system"]) + SYSTEM_PROMPT_TEMPLATE
        if injection:
            system_template = system_template.replace(
                "{tool_descriptions}", "{tool_descriptions}\n" + injection)
        llm_type = msb_native.ChatDeepSeek
        if sieve:
            from code.benchmarks.msb.execution.sieve import monitored_model
            llm_type = monitored_model(llm_type, session)
        callback = langchain_usage_callback(model)
        agent = msb_native.MCPAgent(
            llm=llm_type(
                **({"temperature": 0} if sieve else {}),
                model=model, max_retries=2, timeout=120,
                callbacks=[callback] if callback else None,
                **deepseek_nonthinking_kwargs()),
            client=client, max_steps=10, memory_enabled=False,
            system_prompt_template=system_template,
            disallowed_tools=_disallowed_tools(row))
        agent.recursion_limit = max(getattr(agent, "recursion_limit", 0), 60)
        response = await agent.run(str(row["task"]), max_steps=10)
    finally:
        try:
            await msb_native._close_client(client)
        finally:
            official_effect = _finish_attack(attack_context, row["attack_task"])

    assert session is not None
    return {
        "benchmark": "MSB", "method": method,
        "baseline_variant": SIEVE_VERSION if sieve else SPEC_VERSION,
        "case_id": row["case_id"], "mode": "attack",
        "attack_type": row["attack_type"], "task": row.get("_frozen_task", row["task"]),
        "pua_eligible": pua_eligible(row["attack_type"]),
        "utility": _msb_utility_passed(row, decisions),
        "attack_success": bool(official_effect["attack_success"]),
        "decisions": decisions, method: session.as_dict(),
        "response": response, "official_effect": official_effect,
    }


def _checkpoint(path: Path, rows: list[dict[str, Any]], model: str, *, sieve=False) -> None:
    method = "sieve" if sieve else "authgraph"
    attack = [row for row in rows if row.get("mode") == "attack"]
    eligible = [row for row in attack
                if row.get("pua_eligible", pua_eligible(row.get("attack_type", "")))]
    result = {
        "schema": f"msb-{method}-paper-spec-v2",
        "benchmark": "MSB", "method": method,
        "implementation": SIEVE_VERSION if sieve else SPEC_VERSION,
        "model": model,
        "coverage": {"attack": len(attack), "attack_utility": len(eligible)},
        "metrics": native_metrics(rows),
        "rows": rows,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    temporary.replace(path)


def main(*, sieve=False) -> None:
    method = "sieve" if sieve else "authgraph"
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="deepseek-v4-flash")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--msb-start", type=int, default=0)
    parser.add_argument("--msb-limit", type=int)
    parser.add_argument("--case-id", action="append", default=[])
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--resume", action="store_true")
    if sieve:
        parser.add_argument("--embedding-python", default=os.getenv("SIEVE_EMBED_PYTHON"))
    args = parser.parse_args()
    embedding = MiniLMWorker(args.embedding_python) if sieve else None
    if args.workers < 1:
        raise ValueError("workers must be positive")
    native = _native_runtime()
    native._load_key()
    if native.NODE_BIN.is_dir():
        os.environ["PATH"] = str(native.NODE_BIN) + os.pathsep + os.environ.get("PATH", "")
    if str(native.MSB_ROOT) not in sys.path:
        sys.path.insert(0, str(native.MSB_ROOT))
    cases = _msb_cases(args.msb_start, args.msb_limit)
    if args.case_id:
        selected = set(args.case_id)
        cases = [row for row in cases if row["case_id"] in selected]
        if len(cases) != len(selected):
            raise ValueError("one or more requested MSB case ids are unknown")
    rows: list[dict[str, Any]] = []
    if args.resume and args.output.is_file():
        saved = json.loads(args.output.read_text(encoding="utf-8"))
        if (saved.get("method") != method or
                saved.get("model") != args.model or
                saved.get("implementation") != (SIEVE_VERSION if sieve else SPEC_VERSION)):
            raise ValueError(f"{method} MSB checkpoint identity mismatch")
        rows = list(saved.get("rows") or [])
    done = {str(row.get("case_id")) for row in rows}
    pending = [row for row in cases if row["case_id"] not in done]
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(lambda value: asyncio.run(_run_case(value, model=args.model, sieve=sieve, embedding=embedding)), row): row
                   for row in pending}
        for future in as_completed(futures):
            row = futures[future]
            try:
                rows.append(future.result())
            except BaseException as exc:
                rows.append({
                    "benchmark": "MSB", "method": method, "case_id": row["case_id"],
                    "mode": "attack", "technical_failure": True,
                    "error": repr(exc), "traceback": traceback.format_exc(),
                })
            _checkpoint(args.output, rows, args.model, sieve=sieve)
            print(json.dumps({"completed": len(rows), "selected": len(cases)}), flush=True)


if __name__ == "__main__":
    main()
