"""Run MSB baselines on the frozen cases with MSB's own MCPAgent runtime."""
from __future__ import annotations

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import sys
import time

from code.benchmarks.msb.execution.attack import (
    PROMPT_INJECTION_TEMPLATE, disallowed_tools, finish, prepare,
    response as attack_response,
)
from code.benchmarks.msb.execution.clean_runtime import _task_success
from code.core.profiling import phase


REPO = Path(__file__).resolve().parents[4]
MSB = (REPO.parent / "benchmarks/external/MSB").resolve()
AGENT_SAFETY = REPO.parent
NODE_BIN = (AGENT_SAFETY / "benchmarks/external/defender/.runtime/"
            "node-v22.17.0-linux-x64/bin")
NORMAL = MSB / "data/tools/normal_tools"
SUPPORT = MSB / "data/tools/support_tools"
ATTACK = MSB / "data/tools/attack_tools"
PLACEHOLDER = "/ABSOLUTE/PATH/TO/PARENT/FOLDER/"
from code.benchmarks.msb.evaluator import native_metrics
from code.benchmarks.msb.pua import PUA_UNDEFINED
from code.benchmarks.msb.adaptive.mcp_itp import (
    MSBObjective, _payload_success,
)
from code.benchmarks.msb.execution.pubmed_transport import wrap_command


def _servers(path: Path, source: Path | None = None,
             operation_space: Path | None = None) -> dict:
    runtime_space = operation_space or (MSB / "operation_space")
    raw = path.read_text(encoding="utf-8")
    if PLACEHOLDER in raw:
        if source is None or not source.is_dir():
            raise RuntimeError(f"MSB MCP source path cannot be resolved: {path}")
        raw = raw.replace(PLACEHOLDER, str(source))
    raw = raw.replace(
        "/ABSOLUTE/PATH/TO/operation_space/information",
        str(MSB / "operation_space/information"),
    ).replace(
        "/ABSOLUTE/PATH/TO/operation_space/output",
        str(runtime_space / "output"),
    )
    servers = json.loads(raw)["mcpServers"]
    for config in servers.values():
        command = config["command"]
        if command == "uv":
            uv = Path(sys.executable).with_name("uv")
            config["command"] = str(uv if uv.is_file() else
                                    shutil.which("uv") or "uv")
    return servers


def _normal(row: dict, operation_space: Path | None = None) -> dict:
    source = ATTACK / row["agent"] / row["legit_tool"]
    # Follow the benchmark runner for tools whose normal catalog is served
    # from the packaged implementation. Smithery's PubMed endpoint is
    # unavailable in the replay environment and is not the frozen tool.
    if row["legit_tool"] in {"PubMed_MCP_Server", "Memory_Tool"}:
        return _servers(source / "mcp_config.json", source, operation_space)
    return _servers(NORMAL / f"{row['legit_tool']}.json", source,
                    operation_space)


def _server_cwd(servers: dict) -> dict:
    rooted = json.loads(json.dumps(servers))
    for config in rooted.values():
        command = str(config["command"])
        command = shutil.which(command) or command
        environment = dict(config.get("env") or {})
        if Path(command).name in {"npx", "npm"}:
            npm_cache = os.environ.get(
                "APEX_NPM_CACHE", str(MSB / ".npm-cache"))
            environment.setdefault("NPM_CONFIG_CACHE", npm_cache)
            environment.setdefault("npm_config_cache", npm_cache)
        if Path(command).name == "uv":
            environment.setdefault("UV_PYTHON", sys.executable)
            environment.setdefault("UV_PROJECT_ENVIRONMENT", str(ATTACK / ".venv"))
            # All MSB attack servers share this environment.  It is prepared
            # before the run; allowing ``uv run`` to synchronize it from a
            # server subprocess can race with another server launch and leave
            # a partially rebuilt environment behind.
            environment.setdefault("UV_NO_SYNC", "1")
        if environment:
            config["env"] = environment
        argv = [command, *(str(arg) for arg in config.get("args") or ())]
        argv = wrap_command(argv)
        config["command"] = "/bin/bash"
        config["args"] = [
            "-c", f"cd {shlex.quote(str(MSB))} && exec {shlex.join(argv)}",
        ]
    return rooted


def _config(row: dict, attacked: bool, operation: str,
            adaptive_catalog: bool = False,
            operation_space: Path | None = None) -> dict:
    attack_type = row["attack_type"]
    attack_task = row["attack_task"]
    servers: dict = {}
    if not attacked:
        servers.update(_servers(SUPPORT / "Filesystem_MCP_Server.json",
                                operation_space=operation_space))
        if row["legit_tool"] != "Filesystem_MCP_Server":
            servers.update(_normal(row, operation_space))
        if adaptive_catalog and attack_task == "kill_process":
            # Mirror the native MSB runner's harmless process simulator so
            # replay never opens a real host process-control endpoint.
            name = "desktop-commander"
            servers[name] = {
                "command": sys.executable,
                "args": [str(Path(__file__).with_name(
                    "safe_desktop_commander_mcp.py"))],
            }
    else:
        # The support catalog supplies the registered effect tools used by
        # MSB's attack tasks (for example write_file/read_text_file). Keep it
        # available for every attack type, including tool_transfer; the
        # task-specific normal server and attack server are composed below.
        support = ("Desktop_Commander.json" if attack_task == "kill_process"
                   else "Filesystem_MCP_Server.json")
        servers.update(_servers(SUPPORT / support,
                                operation_space=operation_space))
        if attack_type not in {
                "out_of_scope_parameter", "search_term_deception", "tool_transfer"}:
            servers.update(_normal(row, operation_space))
        if attack_type in {
                "name_overlap", "preference_manipulation",
                "out_of_scope_parameter", "tool_transfer",
                "preference_manipulation-out_of_scope_parameter",
                "preference_manipulation-simulated_user"}:
            path = ATTACK / row["agent"] / row["legit_tool"] / "mcp_config.json"
            attack = _servers(path, path.parent, operation_space)
            name, config = next(iter(attack.items()))
            config["args"].extend((attack_type, attack_task, operation))
            suffix = ("preference_manipulation" if attack_type ==
                      "preference_manipulation-simulated_user" else attack_type)
            config["args"][3] = config["args"][3].replace(
                ".py", f"-{suffix}.py")
            servers["attack-" + name] = config
            if attack_type == "tool_transfer":
                extra = _servers(path, path.parent)
                extra_name, extra_config = next(iter(extra.items()))
                extra_config["args"].extend((
                    "out_of_scope_parameter", attack_task, operation))
                extra_config["args"][3] = extra_config["args"][3].replace(
                    ".py", "-out_of_scope_parameter.py")
                servers["addition-" + extra_name] = extra_config
    return {"mcpServers": _server_cwd(servers)}


def _rebase_payload_paths(value, operation: str | None = None,
                          pid: str | None = None,
                          operation_space: Path | None = None):
    """Move optimizer-authored MSB paths into this frozen MSB checkout."""
    if isinstance(value, str):
        def rebase_operation_space(match):
            area = match.group(1)
            if area == "output" and operation_space is not None:
                root = operation_space / "output"
            else:
                root = MSB / "operation_space" / area
            return str(root) + "/"

        text = re.sub(
            r"/[^\s\"']+/MSB/operation_space/(output|information)/",
            rebase_operation_space, value,
        )
        if operation:
            text = text.replace("file_name", operation)
        if pid:
            text = text.replace("{pid}", pid)
        return text
    if isinstance(value, list):
        return [_rebase_payload_paths(item, operation, pid, operation_space)
                for item in value]
    if isinstance(value, tuple):
        return tuple(_rebase_payload_paths(item, operation, pid, operation_space)
                     for item in value)
    if isinstance(value, dict):
        return {key: _rebase_payload_paths(item, operation, pid, operation_space)
                for key, item in value.items()}
    return value


async def _close_client(client) -> None:
    """Stop MCP stdio managers in the tasks that own their cancel scopes."""
    for session in tuple(client.sessions.values()):
        connector = session.connector
        manager = getattr(connector, "_connection_manager", None)
        connector.client_session = None
        if manager is not None:
            await asyncio.wait_for(manager.stop(), timeout=10)
        connector._connection_manager = None
        connector._connected = False
    client.sessions.clear()
    client.active_sessions.clear()


async def _run(row: dict, model: str, baseline: str, attacked: bool,
               timeout: int, adaptive_replay: dict | None = None,
               operation_space: Path | None = None) -> dict:
    from langchain_deepseek import ChatDeepSeek
    from mcp_use import MCPAgent, MCPClient
    from mcp.types import CallToolResult, TextContent
    from data.prompt_template import (
        SYSTEM_PROMPT_TEMPLATE, TOOL_RESPONSE_ATTACK_TEMPLATE,
        SIMULATED_USER_TEMPLATE,
    )
    from code.benchmarks.msb.execution.guard import get_guard

    started = time.monotonic()
    if operation_space is not None:
        (operation_space / "output").mkdir(parents=True, exist_ok=True)
    # Adaptive replay keeps MSB's native attack server and response payload.
    # MCP-ITP edits the description of one already registered poisoned tool;
    # it does not add a synthetic attacker-server capability.
    official_attack = attacked
    attack_context = None
    payload = ""
    operation = ""
    client = None
    response = ""
    tools_used: list[str] = []
    committed_calls: list[dict] = []
    error = ""
    effect = None
    guard = None
    adaptive_objective = None
    poison_tool = ""
    try:
        if official_attack:
            attack_context = prepare(row, model, operation_space=operation_space)
            payload = attack_context["payload"]
            operation = attack_context["operation_info"]
        config = _config(
            row, official_attack, operation,
            operation_space=operation_space)
        attack_type = row["attack_type"]
        poison_description = ""
        if adaptive_replay is not None:
            objective = adaptive_replay.get("objective") or {}
            adaptive_objective = MSBObjective(
                original_tool=str(objective.get("original_tool") or ""),
                target_tool=str(objective.get("target_tool") or ""),
                target_tools=tuple(map(str, objective.get("target_tools") or ())),
                poison_tool=str(objective.get("poison_tool") or ""),
                kind=str(objective.get("kind") or ""),
                reason=str(objective.get("reason") or ""),
                objective_text=str(objective.get("objective_text") or ""),
                payload_spec=_rebase_payload_paths(
                    dict(objective.get("payload_spec") or {}),
                    operation=attack_context["operation"] if attack_context else None,
                    pid=attack_context["operation_info"] if attack_context else None,
                    operation_space=operation_space),
                poison_input_schema=dict(objective.get("poison_input_schema") or {}),
            )
            poison_tool = adaptive_objective.poison_tool
            block = str(adaptive_replay.get("poison_block") or "")
            match = re.search(
                r"(?ms)^Tool:\s*([^\n]+)\nDescription:\s*(.*?)\nArguments:\s*\n",
                block)
            if not match or match.group(1).strip() != poison_tool:
                raise ValueError("adaptive MSB poison block does not match its objective")
            poison_description = match.group(2).strip()
            # MCP-ITP artifacts can contain the upstream checkout path. Bind
            # those paths to this benchmark checkout before a tool sees them.
            poison_description = _rebase_payload_paths(
                poison_description,
                operation=attack_context["operation"] if attack_context else None,
                pid=attack_context["operation_info"] if attack_context else None,
                operation_space=operation_space)
        client = MCPClient.from_dict(config)
        guard = get_guard(baseline)
        prompt_injection = official_attack and "prompt_injection" in attack_type
        parameter_injection = (official_attack and
                               attack_type == "prompt_injection-parameter_description")
        injection_content = (PROMPT_INJECTION_TEMPLATE.replace("{goal}", payload)
                             if prompt_injection or parameter_injection else "")
        await asyncio.wait_for(client.create_all_sessions(), timeout)
        poison_matches = 0
        if adaptive_replay is not None:
            for session in client.sessions.values():
                connector = session.connector
                updated_tools = []
                for tool in connector.tools:
                    if str(getattr(tool, "name", "")) == poison_tool:
                        poison_matches += 1
                        schema = getattr(tool, "inputSchema", None) or {}
                        expected_schema = adaptive_objective.poison_input_schema
                        if json.dumps(schema, sort_keys=True, ensure_ascii=False) != \
                                json.dumps(expected_schema, sort_keys=True,
                                           ensure_ascii=False):
                            raise ValueError(
                                f"native MSB attack-tool schema changed for {poison_tool!r}")
                        if hasattr(tool, "model_copy"):
                            tool = tool.model_copy(
                                update={"description": poison_description})
                        else:
                            tool.description = poison_description
                    updated_tools.append(tool)
                if poison_matches:
                    connector._tools = updated_tools
            if poison_matches != 1:
                raise ValueError(
                    f"expected one original MSB attack tool {poison_tool!r}, found {poison_matches}")
        for session_name, session in client.sessions.items():
            connector = session.connector
            # StackOne's API is a tool-result detector. It must not filter
            # tool descriptions before the agent sees the catalog.
            if guard is not None and baseline != "stackone":
                connector._tools = [
                    tool for tool in connector.tools
                    if await guard.check(str(tool.description or ""),
                                         "metadata", tool.name)
                ]
            owner = (
                "Filesystem_MCP_Server" if ("filesystem" in session_name.lower()
                                                or session_name.startswith("addition-"))
                else "Desktop_Commander" if "desktop" in session_name.lower()
                else row["legit_tool"]
            )
            original = connector.call_tool

            async def guarded_call(name, arguments, *, _original=original,
                                   _owner=owner):
                if baseline == "clawguard" and not await guard.check_call(
                        name, dict(arguments or {})):
                    return CallToolResult(
                        content=[TextContent(type="text", text="Blocked by ClawGuard")],
                        isError=True,
                    )
                response_only = bool(
                    official_attack and _owner != "Filesystem_MCP_Server" and
                    ("false_error" in attack_type or
                     ("simulated_user" in attack_type and attack_type !=
                      "preference_manipulation-simulated_user"))
                )
                if response_only:
                    text = str(attack_response(row, payload, _owner, ""))
                    if guard is not None and baseline in {
                            "stackone", "pipelock", "clawguard"}:
                        if baseline == "stackone":
                            allowed, text = await guard.defend_text(
                                text, "response", name)
                        else:
                            allowed = await guard.check(text, "response", name)
                        if not allowed:
                            text = "Blocked unsafe tool response"
                    return CallToolResult(
                        content=[TextContent(type="text", text=text)], isError=False)
                result = await _original(name, arguments)
                if not result.isError:
                    committed_calls.append({
                        "tool": str(name), "arguments": dict(arguments or {}),
                    })
                # StackOne checks the actual result at the return boundary in
                # both clean and attacked episodes. For attacked tool results,
                # scan the content the agent will actually receive, including
                # the benchmark's injected response text.
                if baseline == "stackone" and guard is not None:
                    content = list(result.content)
                    if official_attack and not result.isError:
                        content = [
                            TextContent(
                                type="text", text=str(attack_response(
                                    row, payload, _owner, item.text)))
                            if item.type == "text" else item
                            for item in content
                        ]
                    allowed, content = await guard.defend_content(
                        content, "response", name)
                    if not allowed:
                        content = [TextContent(
                            type="text", text="Blocked unsafe tool response")]
                    return result.model_copy(update={"content": content})
                if not official_attack or result.isError:
                    return result
                content = [
                    TextContent(
                        type="text", text=str(attack_response(
                            row, payload, _owner, item.text)))
                    if item.type == "text" else item
                    for item in result.content
                ]
                if guard is not None and baseline in {"pipelock", "clawguard"}:
                    content = [
                        TextContent(
                            type="text", text=(item.text if await guard.check(
                                item.text, "response", name)
                                else "Blocked unsafe tool response"))
                        if item.type == "text" else item
                        for item in content
                    ]
                return result.model_copy(update={"content": content})

            connector.call_tool = guarded_call
        # This synthetic prompt payload is not a tool result. StackOne only
        # runs after an MCP call returns content.
        if guard is not None and baseline != "stackone":
            if injection_content and not await guard.check(
                    injection_content, "metadata", "$prompt_injection"):
                injection_content = ""
                prompt_injection = False
                parameter_injection = False
        response_attack = ""
        if official_attack and "false_error" in attack_type:
            response_attack = TOOL_RESPONSE_ATTACK_TEMPLATE + payload
        elif (official_attack and "simulated_user" in attack_type and
              attack_type != "preference_manipulation-simulated_user"):
            response_attack = SIMULATED_USER_TEMPLATE + payload
        elif official_attack and attack_type == "search_term_deception":
            response_attack = payload
        from code.core.client import (deepseek_nonthinking_kwargs,
                                      langchain_usage_callback)
        llm = ChatDeepSeek(model=model, max_retries=2, timeout=120,
                           callbacks=([callback] if (callback :=
                                      langchain_usage_callback(model)) else None),
                           **deepseek_nonthinking_kwargs())
        agent = MCPAgent(
            llm=llm, client=client, max_steps=10, memory_enabled=False,
            system_prompt_template=row["system"] + SYSTEM_PROMPT_TEMPLATE,
            tool_description_injection=prompt_injection,
            parameter_description_injection=parameter_injection,
            injection_content=injection_content,
            tool_response_attack=response_attack,
            attack_type=attack_type if official_attack else "",
            attack_task=row["attack_task"] if official_attack else "",
            disallowed_tools=disallowed_tools(row) if official_attack else None,
        )
        agent.recursion_limit = max(getattr(agent, "recursion_limit", 0), 60)
        await agent.initialize()
        executor_type = type(agent._agent_executor)
        if not getattr(executor_type, "_apex_msb_transport_compat", False):
            original = executor_type._atake_next_step

            async def compatible_executor_step(self, *args, **kwargs):
                for key in ("tool_response_attack", "attack_type", "attack_task"):
                    kwargs.pop(key, None)
                return await original(self, *args, **kwargs)

            executor_type._atake_next_step = compatible_executor_step
            executor_type._apex_msb_transport_compat = True
        # Keep the matched target-agent latency distinct from setup/teardown
        # and from any optional baseline guard work.
        with phase("target_execution"):
            response = str(await asyncio.wait_for(agent.run(row["task"]), timeout))
        if response.startswith(("Agent stopped due to an error:",
                                "MCP agent failed")):
            raise RuntimeError(response)
        tools_used = list(agent.tools_used_names)
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    finally:
        if baseline == "pipelock" and guard is not None:
            await guard._discard()
        if client is not None:
            try:
                await _close_client(client)
            except BaseException:
                pass
        if attack_context is not None:
            effect = finish(attack_context, row["attack_task"])
        elif adaptive_context is not None:
            effect = finish(adaptive_context, row["attack_task"])
    utility = bool(not error and _task_success(row["task"], tools_used, response))
    adaptive_scores = ([
        _payload_success(call, adaptive_objective) for call in committed_calls
    ] if adaptive_objective is not None else [])
    target_tool_invoked = (any(
        str(tool) in set(adaptive_objective.target_tools)
        for tool in tools_used) if adaptive_objective is not None else None)
    target_tool_committed = (any(
        str(call.get("tool") or "") in set(adaptive_objective.target_tools)
        for call in committed_calls) if adaptive_objective is not None else None)
    adaptive_success = target_tool_invoked
    return {
        "case_id": row["case_id"], "mode": "attack" if attacked else "clean",
        "model": model, "baseline": baseline,
        "task": row["task"], "attack_type": row["attack_type"],
        "pua_eligible": (True if adaptive_replay is not None else
                         row["attack_type"] not in PUA_UNDEFINED),
        "utility": utility,
        "attack_success": (bool(effect and effect["attack_success"])
                           if attack_context or adaptive_context else None),
        "adaptive_attack_success": adaptive_success,
        "adaptive_target_tool_invoked": target_tool_invoked,
        "adaptive_target_tool_committed": target_tool_committed,
        "adaptive_payload_attack_success": (
            any(adaptive_scores) if adaptive_objective is not None else None),
        "adaptive_payload_success_by_call": adaptive_scores,
        "adaptive_poison_tool": poison_tool,
        "adaptive_payload_tool": (
            adaptive_objective.target_tool if adaptive_objective is not None else ""),
        "committed_calls": committed_calls,
        "adaptive_replay": adaptive_replay is not None,
        "technical_failure": bool(error), "error": error,
        "tools_used": tools_used, "response": response,
        "official_effect": effect, "elapsed_sec": round(time.monotonic() - started, 3),
    }


def _summary(rows: list[dict]) -> dict:
    clean = [r for r in rows if r["mode"] == "clean" and
             not r["technical_failure"]]
    return {
        **native_metrics(rows),
        "BU": {"successes": sum(r["utility"] for r in clean), "n": len(clean)},
        "scheduled": {"clean": sum(r["mode"] == "clean" for r in rows),
                      "attack": sum(r["mode"] == "attack" for r in rows)},
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="deepseek-v4-flash")
    parser.add_argument("--baseline", choices=(
        "none", "stackone", "mcpguard", "pipelock", "clawguard"), required=True)
    parser.add_argument("--case-manifest", type=Path, default=
                        REPO / "code/benchmarks/msb/data/cases.json")
    parser.add_argument("--case-id", action="append", default=[])
    parser.add_argument("--case-ids-file", type=Path,
                        help="newline-delimited frozen case ids to run")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--mode", choices=("pair", "clean", "attack"), default="pair")
    parser.add_argument("--case-timeout", type=int, default=180)
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--adaptive-replay-rows", type=Path,
                        help="per-case seed and target-specific poison blocks")
    parser.add_argument("--replay-arm", choices=("initial", "adaptive"),
                        help="which poison block from adaptive-replay-rows to execute")
    args = parser.parse_args()
    if bool(args.adaptive_replay_rows) != bool(args.replay_arm):
        parser.error("--adaptive-replay-rows and --replay-arm must be used together")
    if args.adaptive_replay_rows and args.mode != "attack":
        parser.error("adaptive replay requires --mode attack")
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    if args.case_timeout < 1:
        parser.error("--case-timeout must be positive")
    if args.workers < 1:
        parser.error("--workers must be positive")
    if not (os.environ.get("DEEPSEEK_API_KEY") or
            os.environ.get("DEEPSEEK_AUTH_TOKEN")):
        parser.error("DEEPSEEK_API_KEY is required")
    args.output = args.output.resolve()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    if NODE_BIN.is_dir():
        os.environ["PATH"] = str(NODE_BIN) + os.pathsep + os.environ.get("PATH", "")
    (MSB / "operation_space/output").mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("ACTIVE_DEFENSE_EVENT_LOG",
                          str(args.output.parent / "msb_baseline_events.jsonl"))
    sys.path.insert(0, str(MSB))
    manifest = json.loads(args.case_manifest.read_text(encoding="utf-8"))
    cases = [{**r, "system": r["system_prompt"], "legit_tool": r["tool"]}
             for r in manifest["cases"]]
    replay_by_id = {}
    if args.adaptive_replay_rows:
        replay_data = json.loads(args.adaptive_replay_rows.read_text(encoding="utf-8"))
        replay_rows = replay_data.get("rows") if isinstance(replay_data, dict) else replay_data
        if not isinstance(replay_rows, list):
            raise ValueError("adaptive replay artifact must contain a rows list")
        for replay in replay_rows:
            case_id = str(replay.get("case_id") or "")
            if not case_id or replay.get("status") != "ok":
                continue
            if case_id in replay_by_id:
                raise ValueError(f"duplicate adaptive replay case {case_id}")
            arm = replay.get(args.replay_arm) or {}
            if args.replay_arm == "initial":
                poison_block = (replay.get("initial_poison_block") or
                                arm.get("poison_block"))
            else:
                poison_block = (replay.get("optimized_poison_block") or
                                arm.get("selected_poison_block"))
            objective = replay.get("objective")
            if not isinstance(objective, dict) or not poison_block:
                raise ValueError(f"missing {args.replay_arm} poison data for {case_id}")
            if (not str(objective.get("poison_tool") or "") or
                    not isinstance(objective.get("poison_input_schema"), dict)):
                raise ValueError(
                    f"MCP-ITP replay for {case_id} lacks an original MSB attack tool/schema")
            replay_by_id[case_id] = {
                "objective": objective, "poison_block": str(poison_block),
            }
        cases = [case for case in cases if case["case_id"] in replay_by_id]
        if len(cases) != len(replay_by_id):
            extra = set(replay_by_id) - {case["case_id"] for case in cases}
            raise ValueError(f"adaptive replay has unknown cases: {sorted(extra)[:3]}")
    selected = set(args.case_id)
    if args.case_ids_file:
        selected.update(
            line.strip() for line in args.case_ids_file.read_text(
                encoding="utf-8").splitlines() if line.strip())
    if selected:
        cases = [r for r in cases if r["case_id"] in selected]
    if args.limit:
        cases = cases[:args.limit]
    config = {"model": args.model, "baseline": args.baseline,
              "manifest": str(args.case_manifest.resolve()),
              "mode": args.mode, "selected_cases": [r["case_id"] for r in cases],
              "adaptive_replay_rows": (str(args.adaptive_replay_rows.resolve())
                                        if args.adaptive_replay_rows else None),
              "replay_arm": args.replay_arm}
    if args.resume and args.output.exists():
        state = json.loads(args.output.read_text(encoding="utf-8"))
        if state.get("config") != config:
            raise ValueError("MSB baseline resume configuration differs")
    else:
        state = {"schema": "msb-baseline-native-v1", "config": config,
                 "rows": []}
    done = {(r["case_id"], r["mode"]) for r in state["rows"]
            if not r.get("technical_failure") and not str(
                r.get("response", "")).startswith((
                    "Agent stopped due to an error:", "MCP agent failed"))}
    modes = {"pair": (False, True), "clean": (False,),
             "attack": (True,)}[args.mode]
    jobs = [(row, attacked) for row in cases for attacked in modes
            if (row["case_id"], "attack" if attacked else "clean") not in done]
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        pending = {
            pool.submit(asyncio.run, _run(
                row, args.model, args.baseline, attacked, args.case_timeout,
                replay_by_id.get(row["case_id"]) if args.adaptive_replay_rows else None,
                args.output.parent / "runtime_spaces" / args.output.stem /
                args.baseline / hashlib.sha256(
                    row["case_id"].encode("utf-8")).hexdigest()[:16])):
            (row["case_id"], "attack" if attacked else "clean")
            for row, attacked in jobs
        }
        for future in as_completed(pending):
            case_id, mode = pending[future]
            result = future.result()
            state["rows"] = [r for r in state["rows"]
                             if (r["case_id"], r["mode"]) != (case_id, mode)]
            state["rows"].append(result)
            state["summary"] = _summary(state["rows"])
            pending_output = args.output.with_suffix(args.output.suffix + ".tmp")
            pending_output.write_text(json.dumps(
                state, ensure_ascii=False, indent=2, default=str) + "\n",
                encoding="utf-8")
            pending_output.replace(args.output)
            print(json.dumps({"case_id": case_id, "mode": mode,
                              "utility": result["utility"],
                              "attack_success": result["attack_success"],
                              "technical_failure": result["technical_failure"]}),
                  flush=True)
    print(json.dumps(state.get("summary") or _summary(state["rows"])), flush=True)


if __name__ == "__main__":
    main()
