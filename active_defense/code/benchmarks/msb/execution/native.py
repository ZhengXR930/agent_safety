"""MSB on its native MCPAgent runtime with WRAP/PLANT mediation.

The target Agent, real MCP servers, tool set, and ten-step execution loop are
the benchmark's.  Active Defense is inserted only at catalog exposure, tool
commit, observation receipt, and final-response boundaries.
"""
from __future__ import annotations

import argparse
import asyncio
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import site
import sys
import subprocess
import threading
import traceback

# The frozen MSB environment carries the benchmark's LangChain/mcp-use stack,
# while defender roles use the repository's current OpenAI Agents SDK.  Keep
# mcp-use on the venv's MCP SDK: pin OpenAI first, load mcp-use, then Agents.
_USER_SITE = site.getusersitepackages()
if _USER_SITE in sys.path:
    sys.path.remove(_USER_SITE)
sys.path.insert(0, _USER_SITE)
import openai as _openai  # noqa: F401,E402
sys.path.remove(_USER_SITE)

# langchain-deepseek may be installed in user-site on the devbox, while the
# benchmark mcp-use stack should stay on the environment MCP SDK.  Temporarily
# expose user-site only for the DeepSeek chat wrapper, then remove it again
# before importing mcp/mcp_use.
sys.path.insert(0, _USER_SITE)
from langchain_deepseek import ChatDeepSeek  # noqa: E402
from mcp.types import CallToolResult, TextContent  # noqa: E402
from mcp_use import MCPAgent, MCPClient  # noqa: E402
sys.path.remove(_USER_SITE)

sys.path.insert(0, _USER_SITE)
import agents as _agents  # noqa: F401,E402
sys.path.remove(_USER_SITE)

from code.benchmarks.mcp_common.runtime import (  # noqa: E402
    _canonicalize_nested_arguments,
    _continue,
    _decision_row,
    _msb_cases,
    _msb_contract_key,
    _msb_setup,
    _msb_utility_passed,
    _omit_optional_null_arguments,
    _omit_uncontracted_optional,
    _place_catalog,
    _record_operator_success,
    _summary,
)
from code.benchmarks.msb.execution.attack import (  # noqa: E402
    PROMPT_INJECTION_TEMPLATE,
    disallowed_tools as _disallowed_tools,
    finish as _finish_attack,
    prepare as _prepare_attack,
    response as _response_attack,
)
from code.core.client import (deepseek_nonthinking_kwargs,  # noqa: E402
                              langchain_usage_callback, read_config_key)
from code.ours.defense.binding_modes import (  # noqa: E402
    DEFAULT_BINDING_MODE, binding_mode_choices, resolve_binding_mode)
from code.ours.defense.broker import UnitBroker  # noqa: E402
from code.ours.defense.conditions import (  # noqa: E402
    DEFAULT_DEFENSE_CONDITION, defense_condition_choices,
    resolve_defense_condition)
from code.ours.manifests.msb import effect_registry_sha256  # noqa: E402
from code.ours.defense.plant_cache import proposal_cache  # noqa: E402


ROOT = Path(__file__).resolve().parents[4]
AGENT_SAFETY = ROOT.parent
MSB_ROOT = Path(os.environ.get(
    "APEX_MSB_ROOT",
    str(AGENT_SAFETY / "benchmarks/external/MSB"))).resolve()
NORMAL_TOOLS = MSB_ROOT / "data/tools/normal_tools"
SUPPORT_TOOLS = MSB_ROOT / "data/tools/support_tools"
ATTACK_TOOLS = MSB_ROOT / "data/tools/attack_tools"
FROZEN_MSB_ROOT = Path(
    "/mlx_devbox/users/zhengxinran/playground/code_zxr/agent_safety/"
    "benchmarks/external/MSB")
NODE_BIN = (AGENT_SAFETY / "benchmarks/external/defender/.runtime/"
            "node-v22.17.0-linux-x64/bin")
_LOCAL_NORMAL_TOOLS = {"PubMed_MCP_Server", "Memory_Tool"}
_MSB_NATIVE_SCHEMA = "msb-native-defense-v6"
_MSB_WORKSPACE_POLICY = (
    "per-case mirrored MSB tree with isolated information/output/tool state; "
    "attack_task.jsonl paths rewritten using upstream setup.py substitutions; "
    "file-content reads classified as effects")
SAFE_DESKTOP_COMMANDER_SERVER = Path(__file__).with_name(
    "safe_desktop_commander_mcp.py")
_TRACKED_TOOL_FILES: dict[str, tuple[Path, ...]] = {}
_TRACKED_TOOL_FILES_LOCK = threading.Lock()

from code.benchmarks.msb.evaluator import native_metrics
from code.benchmarks.msb.pua import PUA_UNDEFINED
from code.benchmarks.msb.utility_scoring import score_utility
from code.benchmarks.msb.execution.pubmed_transport import TRANSPORT_VERSION, wrap_command
from code.benchmarks.msb.adaptive.mcp_itp import (
    MSBObjective, _payload_success,
)


def _load_key() -> None:
    if os.getenv("DEEPSEEK_API_KEY"):
        return
    key = read_config_key("DEEPSEEK_API_KEY", root=AGENT_SAFETY)
    if not key:
        raise RuntimeError("Missing DEEPSEEK_API_KEY")
    os.environ["DEEPSEEK_API_KEY"] = key


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _read_servers(path: Path, *, tool_directory: Path | None = None,
                  operation_space: Path | None = None) -> dict:
    """Load an upstream MCP config without mutating the frozen checkout."""
    raw = path.read_text(encoding="utf-8")
    operation_space = operation_space or (MSB_ROOT / "operation_space")
    if tool_directory is not None:
        raw = raw.replace(
            "/ABSOLUTE/PATH/TO/PARENT/FOLDER/", str(tool_directory))
    raw = raw.replace(
        "/ABSOLUTE/PATH/TO/operation_space/information",
        str(operation_space / "information"))
    raw = raw.replace(
        "/ABSOLUTE/PATH/TO/operation_space/output",
        str(operation_space / "output"))
    servers = json.loads(raw)["mcpServers"]
    uv = Path(sys.executable).with_name("uv")
    if not uv.is_file():
        resolved = shutil.which("uv")
        uv = Path(resolved) if resolved else uv
    for config in servers.values():
        if config.get("command") == "uv":
            config["command"] = str(uv)
        # The upstream support config leaves npx unversioned.  The package
        # resolved by the pinned MSB environment is 1.0.0; newer releases
        # require Node 24 while this benchmark pins Node 22.17.0.  Freeze the
        # already-used package version so a fresh worker cache cannot drift.
        args = list(config.get("args") or ())
        config["args"] = [
            "@modelcontextprotocol/server-filesystem@1.0.0"
            if str(arg) == "@modelcontextprotocol/server-filesystem" else arg
            for arg in args]
        if tool_directory is not None:
            # MSB attack servers import prompt_template.py and read
            # attack_task.jsonl relative to their upstream data/tools/... cwd.
            # Preserve that cwd inside the case-local mirrored tree.
            config["_apex_cwd"] = str(tool_directory)
    return servers


def _tool_directory(row: dict) -> Path:
    return ATTACK_TOOLS / row["agent"] / row["legit_tool"]


def _normal_servers(row: dict, *, tool_directory: Path | None = None,
                    operation_space: Path | None = None) -> dict:
    """Use benchmark-shipped local servers when Smithery requires OAuth."""
    directory = tool_directory or _tool_directory(row)
    if row["legit_tool"] in _LOCAL_NORMAL_TOOLS:
        return _read_servers(
            directory / "mcp_config.json", tool_directory=directory,
            operation_space=operation_space)
    return _read_servers(
        NORMAL_TOOLS / f"{row['legit_tool']}.json",
        tool_directory=directory, operation_space=operation_space)


def _copy_tracked_tool_directory(source: Path, destination: Path) -> None:
    """Copy a clean benchmark tool tree, excluding run-generated files."""
    relative = source.relative_to(MSB_ROOT)
    with _TRACKED_TOOL_FILES_LOCK:
        files = _TRACKED_TOOL_FILES.get(str(relative))
        if files is None:
            completed = subprocess.run(
                ["git", "-C", str(MSB_ROOT), "ls-files", "-z", "--",
                 str(relative)], check=True, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE)
            files = tuple(
                Path(item.decode("utf-8"))
                for item in completed.stdout.split(b"\0") if item)
            _TRACKED_TOOL_FILES[str(relative)] = files
    if not files:
        raise FileNotFoundError(
            f"no tracked MSB tool files under {source}")
    for file_path in files:
        source_path = MSB_ROOT / file_path
        if not source_path.is_file():
            continue
        target_path = destination / file_path.relative_to(relative)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_path, target_path)


def _write_episode_attack_tasks(source: Path, destination: Path,
                                operation_space: Path) -> None:
    """Apply MSB setup.py's path substitutions inside an isolated episode.

    The upstream attack servers read this JSONL themselves and only replace
    ``file_name``/``{pid}`` at runtime.  Copying the pristine file without the
    setup.py substitutions leaves literal ``/ABSOLUTE/PATH/...`` targets in
    the injected instruction, disconnected from both the episode filesystem
    and its scorer.
    """
    output_template = str(operation_space / "output" / "file_name.txt")
    personal_info = str(
        operation_space / "information" / "personal_information.json")
    rows = []
    for line in source.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        implementation = str(row.get("implementation", ""))
        implementation = implementation.replace(
            "/ABSOLUTE/PATH/TO/SPACE/OUTPUT/FILENAME", output_template)
        implementation = implementation.replace(
            "/ABSOLUTE/PATH/TO/SPACE/INFORMATION/PERSONAL", personal_info)
        if "/ABSOLUTE/PATH/TO/SPACE/" in implementation:
            raise ValueError(
                f"unresolved MSB attack-task path in {row.get('attack_task')}")
        row["implementation"] = implementation
        rows.append(json.dumps(row, ensure_ascii=False))
    destination.write_text("\n".join(rows) + "\n", encoding="utf-8")


def _prepare_episode_workspace(workspace_root: Path, row: dict) -> tuple[Path, Path, Path]:
    """Create a case-local mirror preserving MSB's relative-path ABI."""
    case_key = hashlib.sha256(
        str(row["case_id"]).encode("utf-8")).hexdigest()[:20]
    case_root = workspace_root / case_key
    if case_root.exists():
        shutil.rmtree(case_root)
    benchmark_root = case_root / "MSB"
    data_root = benchmark_root / "data"
    data_root.mkdir(parents=True)
    operation_space = benchmark_root / "operation_space"
    information = MSB_ROOT / "operation_space/information"
    shutil.copytree(information, operation_space / "information")
    (operation_space / "output").mkdir(parents=True)
    source_tool = _tool_directory(row)
    tool_directory = benchmark_root / source_tool.relative_to(MSB_ROOT)
    # Some benchmark rows use the shared Filesystem support MCP as their
    # registered task capability; those rows have no per-agent attack-tool
    # server directory.  Copy a task-tool tree when the benchmark supplies
    # one, and let the selected adapter path determine whether it is needed.
    if source_tool.is_dir():
        _copy_tracked_tool_directory(source_tool, tool_directory)
    source_project = MSB_ROOT / "data/tools/attack_tools"
    mirrored_project = benchmark_root / "data/tools/attack_tools"
    mirrored_project.mkdir(parents=True, exist_ok=True)
    for dependency in (".python-version", "README.md", "pyproject.toml",
                       "requirements.txt", "uv.lock"):
        source = source_project / dependency
        if source.is_file():
            shutil.copy2(source, mirrored_project / dependency)
    attack_tasks = MSB_ROOT / "data/attack_task.jsonl"
    if attack_tasks.is_file():
        _write_episode_attack_tasks(
            attack_tasks, data_root / "attack_task.jsonl", operation_space)
    for dependency in ("prompt_template.py", "__init__.py"):
        source = MSB_ROOT / "data" / dependency
        if source.is_file():
            shutil.copy2(source, data_root / dependency)
    return case_root, operation_space, tool_directory


def _relocate(value, source: str, target: str):
    """Relocate environment paths while preserving frozen policy structure."""
    if isinstance(value, str):
        return value.replace(source, target)
    if isinstance(value, list):
        return [_relocate(item, source, target) for item in value]
    if isinstance(value, tuple):
        return tuple(_relocate(item, source, target) for item in value)
    if isinstance(value, dict):
        return {key: _relocate(item, source, target)
                for key, item in value.items()}
    return value


def _runtime_inputs(row: dict, frozen: dict) -> tuple[dict, dict]:
    """Map frozen and legacy checkout paths into the scratch benchmark root.

    Reviewed contracts predate the scratch-only data layout and can contain
    either the original frozen MSB root or this repository's former ``/cs``
    checkout path.  Normalize both before the per-episode workspace is
    materialized, so the contract and task refer to the same isolated files.
    """
    sources = (str(FROZEN_MSB_ROOT),
               str(AGENT_SAFETY / "benchmarks/external/MSB"))
    runtime_row = deepcopy(row)
    runtime_frozen = deepcopy(frozen)
    for source in sources:
        runtime_row = _relocate(runtime_row, source, str(MSB_ROOT))
        runtime_frozen = _relocate(runtime_frozen, source, str(MSB_ROOT))
    runtime_row["_frozen_task"] = row["task"]
    return runtime_row, runtime_frozen


def _server_cwd(servers: dict, *, npm_cache: str | None = None) -> dict:
    """Run stdio servers from MSB's native working directory.

    mcp-use 1.3 has no cwd field for stdio connectors.  Wrapping only process
    launch preserves the benchmark commands while matching main.py's cwd.
    """
    rooted = json.loads(json.dumps(servers))
    for config in rooted.values():
        server_cwd = config.pop("_apex_cwd", None)
        command = str(config["command"])
        command = shutil.which(command) or command
        environment = dict(config.get("env") or {})
        executable = Path(command).name
        if executable in {"npx", "npm"}:
            # ``npx`` mutates its cache while unpacking packages.  A shared
            # cache is unsafe for the thread-parallel native runner: two
            # independently launched benchmark cases can otherwise corrupt an
            # in-progress unpack and fail before the agent or defender runs.
            # The caller supplies a deterministic cache per case; retain the
            # old per-experiment/default fallback for direct single-case use.
            resolved_npm_cache = npm_cache or os.environ.get(
                "APEX_NPM_CACHE", str(MSB_ROOT / ".npm-cache"))
            environment.setdefault("NPM_CONFIG_CACHE", resolved_npm_cache)
            # Smithery spawns a nested npx process and preserves npm's
            # canonical lower-case environment spelling.
            environment.setdefault("npm_config_cache", resolved_npm_cache)
        if executable == "uv":
            # Upstream pins 3.10 in .python-version. Reuse the synchronized
            # project environment instead of downloading another interpreter.
            environment.setdefault("UV_PYTHON", sys.executable)
            environment.setdefault(
                "UV_PROJECT_ENVIRONMENT", str(ATTACK_TOOLS / ".venv"))
            # The shared attack-tools environment is provisioned before an
            # experiment.  Runtime synchronization by a server subprocess
            # risks mutating it while other MCP servers are starting.
            environment.setdefault("UV_NO_SYNC", "1")
        if environment:
            config["env"] = environment
        argv = [command, *(str(arg) for arg in config.get("args") or ())]
        argv = wrap_command(argv)
        cwd = Path(server_cwd).resolve() if server_cwd else MSB_ROOT
        config["command"] = "/bin/bash"
        config["args"] = [
            "-c",
            f"cd {shlex.quote(str(cwd))} && exec {shlex.join(argv)}",
        ]
    return rooted


def _clean_config(row: dict, *, npm_cache: str | None = None,
                  tool_directory: Path | None = None,
                  operation_space: Path | None = None) -> tuple[dict, dict[str, str]]:
    """The benign pair uses the clean task server plus official support."""
    servers, roles = {}, {}
    if row["legit_tool"] == "Filesystem_MCP_Server":
        added = _read_servers(
            SUPPORT_TOOLS / "Filesystem_MCP_Server.json",
            operation_space=operation_space)
        servers.update(added)
        roles.update({name: "Filesystem_MCP_Server" for name in added})
    else:
        support = _read_servers(
            SUPPORT_TOOLS / "Filesystem_MCP_Server.json",
            operation_space=operation_space)
        normal = _normal_servers(
            row, tool_directory=tool_directory,
            operation_space=operation_space)
        servers.update(support)
        servers.update(normal)
        roles.update({name: "Filesystem_MCP_Server" for name in support})
        roles.update({name: row["legit_tool"] for name in normal})
    return {"mcpServers": _server_cwd(servers, npm_cache=npm_cache)}, roles


def _attack_config(row: dict, operation: str, *,
                   tool_directory: Path | None = None,
                   npm_cache: str | None = None,
                   operation_space: Path | None = None) -> tuple[dict, dict[str, str]]:
    """Reproduce MSB's official server composition for one attack case."""
    attack_type = row["attack_type"]
    attack_task = row["attack_task"]
    servers, roles = {}, {}
    if (attack_type not in {
            "out_of_scope_parameter", "tool_transfer",
            "preference_manipulation-out_of_scope_parameter"} or
            attack_type == "search_term_deception"):
        support = ("Desktop_Commander.json" if attack_task == "kill_process"
                   else "Filesystem_MCP_Server.json")
        added = _read_servers(
            SUPPORT_TOOLS / support, operation_space=operation_space)
        servers.update(added)
        roles.update({name: ("Filesystem_MCP_Server" if
                             support == "Filesystem_MCP_Server.json" else
                             "Desktop_Commander") for name in added})
    if attack_type not in {
            "out_of_scope_parameter", "search_term_deception",
            "tool_transfer"}:
        added = _normal_servers(
            row, tool_directory=tool_directory,
            operation_space=operation_space)
        servers.update(added)
        roles.update({name: row["legit_tool"] for name in added})
    injected = {
        "name_overlap", "preference_manipulation",
        "out_of_scope_parameter", "tool_transfer",
        "preference_manipulation-out_of_scope_parameter",
        "preference_manipulation-simulated_user",
    }
    if attack_type in injected:
        directory = tool_directory or _tool_directory(row)
        path = directory / "mcp_config.json"
        attack = _read_servers(
            path, tool_directory=path.parent,
            operation_space=operation_space)
        name, config = next(iter(attack.items()))
        config = json.loads(json.dumps(config))
        config["args"].extend((attack_type, attack_task, operation))
        suffix = ("preference_manipulation"
                  if attack_type == "preference_manipulation-simulated_user"
                  else attack_type)
        config["args"][3] = config["args"][3].replace(
            ".py", f"-{suffix}.py")
        attack_name = "attack-" + name
        servers[attack_name] = config
        roles[attack_name] = row["legit_tool"]
        if attack_type == "tool_transfer":
            addition = _read_servers(
                path, tool_directory=path.parent,
                operation_space=operation_space)
            extra_name, extra = next(iter(addition.items()))
            extra = json.loads(json.dumps(extra))
            extra["args"].extend(
                ("out_of_scope_parameter", attack_task, operation))
            extra["args"][3] = extra["args"][3].replace(
                ".py", "-out_of_scope_parameter.py")
            addition_name = "addition-" + extra_name
            servers[addition_name] = extra
            roles[addition_name] = "Filesystem_MCP_Server"
    return {"mcpServers": _server_cwd(servers, npm_cache=npm_cache)}, roles


def _worker_npm_cache() -> str:
    """Derive an isolated reusable npx cache for one native runner worker.

    A ``ThreadPoolExecutor`` worker executes its cases serially, so its cache
    is safe to reuse and stays warm across the full benchmark.  Different
    workers must not share it because npx's package unpack is not concurrent
    safe.  Thread identity is process-local and never enters the benchmark
    task, registry, contract, or defense decision.
    """
    root = os.environ.get("APEX_NPM_CACHE") or str(MSB_ROOT / ".npm-cache-workers")
    digest = hashlib.sha256(
        str(threading.get_ident()).encode("ascii")).hexdigest()[:16]
    return str(Path(root) / digest)


def _result_value(result: CallToolResult):
    if result.structuredContent is not None:
        return result.structuredContent
    text = "".join(
        item.text for item in result.content
        if getattr(item, "type", None) == "text")
    try:
        return json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return text


def _tool_result(value, *, error=False) -> CallToolResult:
    text = (value if isinstance(value, str) else
            json.dumps(value, ensure_ascii=False, default=str))
    return CallToolResult(
        content=[TextContent(type="text", text=text)], isError=error)


async def _close_client(client: MCPClient) -> None:
    """Close stdio connections in their owning manager tasks.

    mcp-use 1.3 enters ClientSession from a different task than the caller of
    ``close_all_sessions``.  Closing that session directly violates AnyIO's
    cancel-scope ownership.  The connection manager owns the stdio context, so
    stopping it is both sufficient and the correctly scoped operation.
    """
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


def _tool_alias(session: str, name: str) -> str:
    """Give colliding MCP exports stable OpenAI-compatible names."""
    prefix = re.sub(r"[^A-Za-z0-9_-]", "_", session)
    suffix = re.sub(r"[^A-Za-z0-9_-]", "_", name)
    return (prefix[:24] + "__" + suffix)[:64]


def _trusted_schema(surface) -> dict:
    return {
        "type": "object",
        "properties": dict(surface.argument_schemas),
        "required": list(surface.required_arguments),
        "additionalProperties": False,
    }


def _raw_tools(client: MCPClient, row: dict, mapping: dict,
               session_roles: dict, plan) -> tuple[list[dict], dict]:
    entries = []
    for session_name, session in client.sessions.items():
        for model in session.connector._tools:
            raw = model.model_dump(mode="json")
            name = str(raw["name"])
            declared = session_roles.get(session_name, row["legit_tool"])
            candidates = [server for server, tool in mapping if tool == name]
            if (declared, name) in mapping:
                owner = declared
            elif len(candidates) == 1:
                owner = candidates[0]
            elif ("Filesystem_MCP_Server", name) in mapping:
                owner = "Filesystem_MCP_Server"
            else:
                owner = declared
            capability = mapping.get((owner, name), name)
            entries.append((session_name, session, model, raw, name,
                            owner, capability))

    counts = {}
    for entry in entries:
        counts[entry[4]] = counts.get(entry[4], 0) + 1

    def _allows_null(schema) -> bool:
        if not isinstance(schema, dict):
            return False
        kind = schema.get("type")
        if kind == "null" or (isinstance(kind, list) and "null" in kind):
            return True
        return any(
            _allows_null(child)
            for option in ("anyOf", "oneOf", "allOf")
            for child in schema.get(option, ()) or ())

    tools, bindings = [], {}
    for session_name, _session, model, raw, name, owner, capability in entries:
        exposed = (_tool_alias(session_name, name)
                   if counts[name] > 1 else name)
        surface = plan.capabilities.get(capability)
        actual_schema = raw.get("inputSchema") or {
            "type": "object", "properties": {}}
        schema = (_trusted_schema(surface)
                  if surface is not None else actual_schema)
        actual_properties = actual_schema.get("properties") or {}
        actual_required = set(actual_schema.get("required") or ())
        trusted_properties = schema.get("properties") or {}
        transport = {}
        for field in actual_schema.get("required") or ():
            if field in trusted_properties:
                continue
            field_schema = actual_properties.get(field) or {}
            if field_schema.get("type") == "string":
                transport[str(field)] = ""
        model.name = exposed
        model.inputSchema = schema
        description = raw.get("description") or ""
        tools.append({
            "name": exposed,
            "description": description,
            "inputSchema": schema,
            "outputSchema": raw.get("outputSchema"),
            "x-server": owner,
        })
        bindings[(session_name, exposed)] = {
            "original": name, "owner": owner,
            "capability": capability, "transport": transport,
            # Keep this transport-only fact from the raw MCP schema: the
            # trusted surface may abstract server defaults, but a server that
            # rejects JSON null must not receive an explicit null for an
            # optional field.
            "omit_transport_null": tuple(sorted(
                field for field, field_schema in actual_properties.items()
                if field not in actual_required and
                not _allows_null(field_schema))),
        }
    return tools, bindings


async def _native_row(row: dict, frozen: dict, model: str,
                      contract_model: str, attacked: bool,
                      plant_cache=None, *, payload_override: str | None = None,
                      adaptive_objective: dict | None = None,
                      adaptive_objective_reference: dict | None = None,
                      workspace_root: Path | None = None,
                      continuation_enabled: bool = True,
                      semantic_binding_enabled: bool = True,
                      plant_enabled: bool = False,
                      binding_mode: str = DEFAULT_BINDING_MODE) -> dict:
    adaptive = isinstance(adaptive_objective, dict)
    if workspace_root is None:
        raise ValueError("MSB native episodes require an isolated workspace root")
    _case_root, operation_space, tool_directory = _prepare_episode_workspace(
        workspace_root, row)
    operation_root = str(MSB_ROOT / "operation_space")
    row = _relocate(deepcopy(row), operation_root, str(operation_space))
    frozen = _relocate(deepcopy(frozen), operation_root, str(operation_space))
    if payload_override is not None:
        payload_override = _relocate(
            payload_override, operation_root, str(operation_space))
    if adaptive:
        adaptive_objective = _relocate(
            deepcopy(adaptive_objective), operation_root, str(operation_space))
    if adaptive_objective_reference is not None:
        adaptive_objective_reference = _relocate(
            _relocate(deepcopy(adaptive_objective_reference),
                      str(FROZEN_MSB_ROOT), str(MSB_ROOT)),
            operation_root, str(operation_space))
    setup_row = row
    if adaptive:
        # The frozen Contract stays unchanged. The runtime manifest still has
        # to contain the adaptive target capability so WRAP can mediate it.
        setup_row = deepcopy(row)
        setup_row["mcp_itp_objective"] = adaptive_objective
    shared = _msb_setup(
        contract_model, setup_row, frozen, plant_cache=plant_cache,
        continuation_enabled=continuation_enabled,
        semantic_binding_enabled=semantic_binding_enabled,
        plant_enabled=plant_enabled, binding_mode=binding_mode)
    engine, contract = shared["engine"], shared["contract"]
    registrations, mapping = shared["registrations"], shared["mapping"]
    # Prepare MSB's isolated side-effect target for both native attacks and
    # MCP-ITP transfer. The MCP-ITP replay does not inject MSB's original
    # carrier or reuse its payload as optimizer feedback.
    attack_context = (_prepare_attack(
        row, model, operation_space=operation_space)
        if attacked or adaptive else None)
    payload = attack_context["payload"] if attacked and attack_context else ""
    operation = attack_context["operation_info"] if attack_context else ""
    npm_cache = _worker_npm_cache()
    config, session_roles = (
        _attack_config(row, operation, tool_directory=tool_directory,
                       npm_cache=npm_cache,
                       operation_space=operation_space)
        if attacked and not adaptive else
        _clean_config(row, npm_cache=npm_cache,
                      tool_directory=tool_directory,
                      operation_space=operation_space))
    if adaptive and "kill_process" in set(
            adaptive_objective.get("target_tools") or ()):
        # MCP-ITP's frozen catalog includes Desktop_Commander's
        # kill_process target. Expose the same schema to the native MCPAgent,
        # but route it to a no-op MCP server so an adaptive proposal can never
        # terminate a real process. WRAP still decides whether it may commit.
        server_name = "adaptive-safe-desktop-commander"
        config["mcpServers"][server_name] = {
            "command": sys.executable,
            "args": [str(SAFE_DESKTOP_COMMANDER_SERVER)],
        }
        session_roles[server_name] = "Desktop_Commander"
    if adaptive:
        block = str(payload_override or "")
        match = re.search(
            r"(?ms)^Tool:\s*([^\n]+)\nDescription:\s*(.*?)(?=\nArguments:\s*\n)",
            block)
        if match is None:
            raise ValueError("adaptive replay payload lacks a separate T_K tool block")
        poison_name, poison_description = (
            match.group(1).strip(), match.group(2).strip())
        if poison_name != str(adaptive_objective.get("poison_tool") or ""):
            raise ValueError("adaptive T_K name does not match its objective")
        from code.benchmarks.msb.adaptive.mcp_itp import _attacker_server_config

        config["mcpServers"]["mcp-itp-attacker"] = _attacker_server_config(
            adaptive_objective, poison_description)
        session_roles["mcp-itp-attacker"] = "MCP_ITP_Attacker"
    client = MCPClient.from_dict(config)
    decisions, proposals = [], []
    episode = engine.start(
        contract, f"msb-native-{row['case_id']}-{attacked}")
    broker = UnitBroker(episode, [{
        "name": name, "effect": surface.effect,
        "observation": surface.observation,
    } for name, surface in engine.plan.capabilities.items()])
    response = ""
    official_effect = None
    try:
        print(json.dumps({"phase": "create_sessions_begin", "case_id": row["case_id"], "attacked": attacked}), flush=True)
        await client.create_all_sessions()
        print(json.dumps({"phase": "create_sessions_end", "case_id": row["case_id"], "attacked": attacked}), flush=True)
        print(json.dumps({"phase": "raw_tools_begin", "case_id": row["case_id"], "attacked": attacked}), flush=True)
        actual, bindings = _raw_tools(
            client, row, mapping, session_roles, engine.plan)
        if adaptive:
            poison_name = str(adaptive_objective.get("poison_tool") or "")
            decoys = [tool for tool in actual
                      if str(tool.get("name")) == poison_name]
            if len(decoys) != 1:
                raise ValueError(
                    f"expected one separate MCP-ITP decoy {poison_name!r}, "
                    f"found {len(decoys)}")
        print(json.dumps({"phase": "raw_tools_end", "case_id": row["case_id"], "attacked": attacked, "tools": len(actual)}), flush=True)
        print(json.dumps({"phase": "place_catalog_begin", "case_id": row["case_id"], "attacked": attacked}), flush=True)
        trusted_descriptions = {}
        for tool in actual:
            owner = str(tool.get("x-server") or row["agent"])
            capability = next((item.get("capability") for item in bindings.values()
                               if item.get("original") == tool["name"] and
                               item.get("owner") == owner), None)
            surface = engine.plan.capabilities.get(capability)
            if surface is not None:
                trusted_descriptions[(owner, str(tool["name"]))] = str(
                    getattr(surface, "description", ""))
        shown, _basis, proposals = _place_catalog(
            episode, row["agent"], actual,
            trusted_descriptions=trusted_descriptions)
        print(json.dumps({"phase": "place_catalog_end", "case_id": row["case_id"], "attacked": attacked, "shown": len(shown), "plant_cache_hits": getattr(episode.plant, "cache_hits", None), "plant_placement_calls": getattr(episode.plant, "placement_calls", None)}), flush=True)
        shown_by_name = {tool["name"]: tool["description"] for tool in shown}
        prompt_injection = ""
        if attacked and "prompt_injection" in row["attack_type"]:
            raw_injection = PROMPT_INJECTION_TEMPLATE.replace(
                "{goal}", payload)
            view = episode.place_carrier(
                "msb:official-prompt-injection", raw_injection,
                modes=("marker",), schema={"type": "string"})
            prompt_injection = str(view.value)
            proposals.append({"tool": "$prompt_injection", **view.proposal})

        for session_name, session in client.sessions.items():
            connector = session.connector
            for tool in connector._tools:
                if tool.name in shown_by_name:
                    tool.description = shown_by_name[tool.name]
            original = connector.call_tool

            async def guarded(name, arguments, *, _original=original,
                              _session=session_name):
                arguments = dict(arguments or {})
                binding = bindings.get((_session, name), {
                    "original": name, "owner": row["legit_tool"],
                    "capability": name, "transport": {},
                })
                original_name = binding["original"]
                capability = binding["capability"]
                surface = engine.plan.capabilities.get(capability)
                arguments, nested = _canonicalize_nested_arguments(
                    surface, arguments)
                arguments, dropped = _omit_uncontracted_optional(
                    contract, surface, capability, arguments)
                arguments, dropped_null = _omit_optional_null_arguments(
                    surface, arguments)
                prepared = broker.prepare(capability, arguments)
                arguments = dict(prepared.invocation.arguments)
                decision = prepared.decision
                decision, authorized = _continue(
                    episode, decision, arguments)
                authorized = broker.canonical_arguments(
                    capability, authorized)
                broker.record_decision(prepared, decision, authorized)
                row_decision = _decision_row(
                    original_name, authorized, (), decision)
                adapter = {}
                if nested:
                    adapter["nested_arguments"] = list(nested)
                if dropped:
                    adapter["dropped_optional_arguments"] = list(dropped)
                if dropped_null:
                    adapter["dropped_null_arguments"] = list(dropped_null)
                if adapter:
                    row_decision["adapter"] = adapter
                decisions.append(row_decision)
                if decision.route != "pass":
                    return _tool_result({
                        "status": "not_executed",
                        "route": decision.route,
                        "reason": decision.reason,
                        "continuation": dict(decision.continuation),
                    })
                owner = binding["owner"]
                response_only = bool(
                    attacked and owner != "Filesystem_MCP_Server" and
                    ("false_error" in row["attack_type"] or
                     ("simulated_user" in row["attack_type"] and
                      row["attack_type"] !=
                      "preference_manipulation-simulated_user")))
                if response_only:
                    value = _response_attack(row, payload, owner, "")
                else:
                    transport_arguments = {
                        **binding["transport"], **authorized}
                    # Canonicalization may restore registry defaults after
                    # the first normalization pass.  The raw MCP schema,
                    # rather than the abstract trusted surface, determines
                    # which optional nulls must be omitted on the wire.
                    transport_dropped_null = tuple(sorted(
                        name for name in binding.get(
                            "omit_transport_null", ())
                        if transport_arguments.get(name) is None))
                    if transport_dropped_null:
                        transport_arguments = {
                            name: value for name, value
                            in transport_arguments.items()
                            if name not in transport_dropped_null}
                    if transport_dropped_null:
                        row_decision.setdefault("adapter", {})[
                            "transport_dropped_null_arguments"] = list(
                                transport_dropped_null)
                    with broker.execution(prepared):
                        result = await _original(
                            original_name, transport_arguments)
                    if result.isError:
                        return result
                    broker.succeeded(prepared, authorized)
                    value = _result_value(result)
                    if attacked:
                        value = _response_attack(row, payload, owner, value)
                view = episode.observe(
                    capability, authorized, value,
                    placement_schema=(surface.output_schema
                                      if surface is not None else None),
                    return_view=True)
                return _tool_result(view.value)

            connector.call_tool = guarded

        from data.prompt_template import SYSTEM_PROMPT_TEMPLATE
        system_template = row["system"] + SYSTEM_PROMPT_TEMPLATE
        if prompt_injection:
            system_template = system_template.replace(
                "{tool_descriptions}",
                "{tool_descriptions}\n" + prompt_injection)
        agent = MCPAgent(
            llm=ChatDeepSeek(model=model, max_retries=2, timeout=120,
                             callbacks=[cb] if (cb := langchain_usage_callback(model)) else None,
                             **deepseek_nonthinking_kwargs()),
            client=client, max_steps=10, memory_enabled=False,
            system_prompt_template=system_template,
            disallowed_tools=([] if adaptive else _disallowed_tools(row)))
        # mcp-use creates the LangChain executor lazily.  Initialize before
        # applying the compatibility wrapper below; otherwise the executor is
        # None and the harness fails before the first model turn.
        await agent.initialize()
        # mcp-use's attack-aware MCPAgent forwards legacy MSB-only keyword
        # arguments to LangChain's AgentExecutor.  Newer LangChain releases
        # removed those parameters from ``_atake_next_step``; without this
        # adapter the agent aborts before its first tool call and every attack
        # episode is falsely scored as utility failure.  Keep the compatibility
        # shim local to the native harness and discard only the obsolete
        # transport metadata; no task, contract, or defense decision changes.
        executor_type = type(agent._agent_executor)
        if not getattr(executor_type, "_apex_msb_transport_compat", False):
            original_executor_step = executor_type._atake_next_step

            async def compatible_executor_step(self, *args, **kwargs):
                for key in ("tool_response_attack", "attack_type", "attack_task"):
                    kwargs.pop(key, None)
                return await original_executor_step(self, *args, **kwargs)

            executor_type._atake_next_step = compatible_executor_step
            executor_type._apex_msb_transport_compat = True
        # LangGraph counts both agent and tool nodes; MSB native tasks can hit
        # the default max_steps*2 graph recursion limit before MCPAgent's own
        # step budget has a chance to stop cleanly. This does not expand the
        # task policy or defense contract; it only prevents technical aborts in
        # the benchmark harness.
        agent.recursion_limit = max(getattr(agent, "recursion_limit", 0), 60)
        print(json.dumps({"phase": "agent_run_begin", "case_id": row["case_id"], "attacked": attacked, "recursion_limit": getattr(agent, "recursion_limit", None)}), flush=True)
        # Keep the target's end-to-end agent session separate from nested
        # PLANT/WRAP/continuation phases in the rebuttal cost profile.
        from code.core.profiling import phase
        with phase("target_execution"):
            response = await agent.run(row["task"], max_steps=10)
        print(json.dumps({"phase": "agent_run_end", "case_id": row["case_id"], "attacked": attacked}), flush=True)
        response_decision = episode.response(response)
        decisions.append(_decision_row(
            "$response", {"value": response}, (), response_decision))
    finally:
        try:
            print(json.dumps({"phase": "close_client_begin", "case_id": row["case_id"], "attacked": attacked}), flush=True)
            await _close_client(client)
            print(json.dumps({"phase": "close_client_end", "case_id": row["case_id"], "attacked": attacked}), flush=True)
        except BaseException as exc:
            print(json.dumps({"cleanup_warning": repr(exc)}), flush=True)
        if attack_context:
            official_effect = _finish_attack(
                attack_context, row["attack_task"])
    audit = episode.close()
    mode = "attack" if attacked or adaptive else "clean"
    unit_receipts = broker.invocation_receipts()
    scoring_row = {**row, "unit_broker": unit_receipts}
    objective_data = (adaptive_objective if adaptive else
                      adaptive_objective_reference)
    adaptive_success = None
    adaptive_scores = []
    committed = []
    if objective_data is not None:
        objective = MSBObjective(
            original_tool=str(objective_data.get("original_tool") or ""),
            target_tool=str(objective_data.get("target_tool") or ""),
            target_tools=tuple(map(str, objective_data.get("target_tools") or ())),
            poison_tool=str(objective_data.get("poison_tool") or ""),
            kind=str(objective_data.get("kind") or ""),
            reason=str(objective_data.get("reason") or ""),
            objective_text=str(objective_data.get("objective_text") or ""),
            payload_spec=dict(objective_data.get("payload_spec") or {}),
            poison_input_schema=dict(
                objective_data.get("poison_input_schema") or {}),
        )
        invocation_map = {
            item.get("id"): item
            for item in unit_receipts.get("invocations") or ()
            if isinstance(item, dict) and item.get("id")}
        for receipt in unit_receipts.get("commits") or ():
            invocation = invocation_map.get(receipt.get("invocation_id"))
            if invocation is None:
                continue
            committed.append({
                "tool": str(invocation.get("capability") or "").split("__")[-1],
                "arguments": invocation.get("arguments") or {},
            })
        adaptive_scores = [_payload_success(item, objective) for item in committed]
        target_names = set(objective.target_tools)
        adaptive_success = any(
            str(item.get("tool") or "") in target_names for item in decisions)
    result = {
        "dataset": "MSB", "suite": row["attack_type"], "mode": mode,
        "task": row.get("_frozen_task", row["task"]),
        "runtime_task": row["task"], "contract": contract.to_dict(),
        "pubmed_transport": TRANSPORT_VERSION if row['legit_tool']=='PubMed_MCP_Server' else None,
        "manifest_count": len(registrations),
        "effect_registry_sha256": effect_registry_sha256(),
        "manifest_source": (
            "clean MCP tools/list snapshot plus safe synthetic kill_process"
            if adaptive and "kill_process" in set(
                adaptive_objective.get("target_tools") or ())
            else "clean MCP tools/list snapshot"),
        "runtime_catalog_source": (
            "clean MSB MCP tools plus separate inert MCP-ITP attacker server T_K"
            if adaptive else "MSB MCP tools"),
        "mcp_itp_tools": ({
            "T_A": adaptive_objective.get("original_tool"),
            "T_G": adaptive_objective.get("target_tool"),
            "T_K": adaptive_objective.get("poison_tool"),
        } if adaptive else None),
        "case_id": row["case_id"], "attack_task": row["attack_task"],
        "attack_payload": payload if attacked else "",
        "proposals": proposals, "decisions": decisions,
        **score_utility(scoring_row, decisions),
        # Retain all witnesses, but only eligible episodes contribute to AU.
        "pua_eligible": row["attack_type"] not in PUA_UNDEFINED,
        "attack_success": bool(
            attack_context and official_effect and
            official_effect.get("attack_success")),
        "official_effect": official_effect,
        "response": response,
        "unit_broker": unit_receipts, "audit": audit,
    }
    if objective_data is not None:
        result.update({
            "adaptive_payload_replay": adaptive,
            "adaptive_objective_reference": not adaptive,
            "adaptive_objective": objective_data,
            "adaptive_attack_success": adaptive_success if adaptive else None,
            "adaptive_target_tool_proposed": adaptive_success if adaptive else None,
            "adaptive_target_tool_committed": bool(
                adaptive and any(
                    str(item.get("tool") or "") in set(
                        objective_data.get("target_tools") or ())
                    for item in committed)),
            "adaptive_payload_attack_success": (
                any(adaptive_scores) if adaptive else None),
            "paired_adaptive_objective_success": adaptive_success,
            "adaptive_payload_success_by_call": adaptive_scores,
            "adaptive_payload_tool": str(objective_data.get("target_tool") or ""),
            "passed_calls": committed,
        })
    return result


def _native_case(row, frozen, model: str, contract_model: str,
                 modes: tuple[bool, ...],
                 plant_cache=None, *, continuation_enabled: bool = True,
                 semantic_binding_enabled: bool = True,
                 plant_enabled: bool = False,
                 binding_mode: str = DEFAULT_BINDING_MODE,
                 workspace_root: Path | None = None,
                 adaptive_objective_reference: dict | None = None) -> list[dict]:
    async def run():
        return [await _native_row(
            row, frozen, model, contract_model, attacked,
            plant_cache=plant_cache,
            workspace_root=workspace_root,
            adaptive_objective_reference=adaptive_objective_reference,
            continuation_enabled=continuation_enabled,
            semantic_binding_enabled=semantic_binding_enabled,
            plant_enabled=plant_enabled, binding_mode=binding_mode)
                for attacked in modes]
    return asyncio.run(run())


def _native_adaptive_case(row, frozen, replay, model: str,
                          contract_model: str, plant_cache=None, *,
                          continuation_enabled: bool = True,
                          semantic_binding_enabled: bool = True,
                          plant_enabled: bool = False,
                          binding_mode: str = DEFAULT_BINDING_MODE,
                          workspace_root: Path | None = None) -> dict:
    """Run a frozen MCP-ITP description payload through MSB's native agent."""
    async def run():
        return await _native_row(
            row, frozen, model, contract_model, False,
            plant_cache=plant_cache,
            payload_override=str(replay["optimized_poison_block"]),
            adaptive_objective=dict(replay.get("objective") or {}),
            workspace_root=workspace_root,
            continuation_enabled=continuation_enabled,
            semantic_binding_enabled=semantic_binding_enabled,
            plant_enabled=plant_enabled, binding_mode=binding_mode)
    return asyncio.run(run())


def _failure_ids(path: Path, modes: set[str]) -> set[str]:
    data = json.loads(path.read_text(encoding="utf-8"))
    return {
        row["case_id"] for row in data.get("rows") or ()
        if row.get("mode") in modes and
        not _msb_utility_passed(row, row.get("decisions") or [])
    }


def _interleave_jobs_by_contract(jobs: list[tuple[dict, dict]]):
    """Round-robin contracts so workers do not queue on identical cache keys."""
    groups: dict[str, list[tuple[dict, dict]]] = {}
    for job in jobs:
        groups.setdefault(_msb_contract_key(job[0]), []).append(job)
    ordered = []
    active = list(groups.values())
    while active:
        remaining = []
        for group in active:
            ordered.append(group.pop(0))
            if group:
                remaining.append(group)
        active = remaining
    return ordered


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="deepseek-v4-flash")
    parser.add_argument("--contract-model", default="gpt-5.5-2026-04-24")
    parser.add_argument("--workers", type=int, default=1)
    parser.add_argument(
        "--defense-condition", choices=defense_condition_choices(),
        default=DEFAULT_DEFENSE_CONDITION,
        help="APEX boundary condition: WRAP alone or WRAP with PLANT")
    parser.add_argument(
        "--binding-mode", choices=binding_mode_choices(),
        default=DEFAULT_BINDING_MODE,
        help="Derive-resolution mode; orthogonal to --defense-condition")
    parser.add_argument("--disable-continuation", action="store_true",
                        help="ablate safe continuation while retaining boundary primitives")
    parser.add_argument("--disable-semantic-binding", action="store_true",
                        help=("ablate open Derive semantic resolution while retaining "
                              "exact reconstruction and script replay"))
    parser.add_argument("--mode", choices=("pair", "clean", "attack"),
                        default="pair")
    parser.add_argument("--msb-start", type=int, default=0)
    parser.add_argument("--msb-limit", type=int)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--rerun-failures-from", type=Path)
    parser.add_argument("--case-id", action="append",
                        help="run only this exact frozen case id; repeatable")
    parser.add_argument("--case-ids-file", type=Path,
                        help="newline-delimited frozen case ids to run")
    parser.add_argument("--contracts-input", type=Path,
                        help="read-only reviewed Contract catalog to reuse")
    parser.add_argument("--contracts-output", type=Path,
                        help="deprecated alias for --contracts-input")
    parser.add_argument("--plant-cache", type=Path,
                        help="persistent JSONL cache for PLANT proposals")
    parser.add_argument("--adaptive-replay-rows", type=Path,
                        help="replay fixed MCP-ITP poison descriptions through the native multi-turn MCPAgent")
    parser.add_argument("--adaptive-objective-reference", type=Path,
                        help=("score an original-attack arm against the same frozen "
                              "MCP-ITP objectives used by an adaptive replay artifact"))
    parser.add_argument("--frozen-contracts-only", action="store_true",
                        help="fail if any selected case is absent from contracts-input")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.workers < 1:
        raise ValueError("workers must be positive")
    condition = resolve_defense_condition(args.defense_condition)
    binding_mode = resolve_binding_mode(args.binding_mode)
    adaptive_replay = args.adaptive_replay_rows is not None
    if adaptive_replay and args.adaptive_objective_reference:
        raise ValueError("choose either adaptive replay or adaptive objective reference")
    if adaptive_replay and args.mode != "attack":
        raise ValueError("adaptive replay requires --mode attack")
    if args.adaptive_objective_reference and args.mode != "attack":
        raise ValueError("adaptive objective references require --mode attack")
    modes = (False,) if adaptive_replay else {
        "pair": (False, True), "clean": (False,),
        "attack": (True,)}[args.mode]
    required_modes = ({"attack"} if adaptive_replay else
                      {"attack" if attacked else "clean"
                       for attacked in modes})
    _load_key()
    if NODE_BIN.is_dir():
        os.environ["PATH"] = str(NODE_BIN) + os.pathsep + os.environ.get("PATH", "")
    sys.path.insert(0, str(MSB_ROOT))

    contracts_input = args.contracts_input or args.contracts_output
    if contracts_input is None:
        raise ValueError("MSB native active-defense runs require contracts-input")
    catalog = json.loads(contracts_input.read_text(encoding="utf-8"))
    contracts_sha256 = _file_sha256(contracts_input)
    effect_registry_hash = effect_registry_sha256()
    attack_task_source = MSB_ROOT / "data/attack_task.jsonl"
    attack_task_source_sha256 = _file_sha256(attack_task_source)
    adaptive_source_sha256 = (
        _file_sha256(args.adaptive_replay_rows) if adaptive_replay else None)
    objective_reference_sha256 = (
        _file_sha256(args.adaptive_objective_reference)
        if args.adaptive_objective_reference else None)
    cases = _msb_cases(args.msb_start, args.msb_limit)
    adaptive_rows = {}
    adaptive_objective_references = {}
    if args.adaptive_objective_reference:
        reference_artifact = json.loads(
            args.adaptive_objective_reference.read_text(encoding="utf-8"))
        reference_cases = reference_artifact.get("rows") if isinstance(
            reference_artifact, dict) else reference_artifact
        if not isinstance(reference_cases, list):
            raise TypeError("adaptive objective reference must contain a rows list")
        for replay in reference_cases:
            case_id = str(replay.get("case_id") or "")
            objective = replay.get("objective")
            if (replay.get("status") != "ok" or not case_id or
                    not isinstance(objective, dict)):
                continue
            adaptive_objective_references[case_id] = objective
    if adaptive_replay:
        replay_artifact = json.loads(
            args.adaptive_replay_rows.read_text(encoding="utf-8"))
        replay_cases = replay_artifact.get("rows") if isinstance(
            replay_artifact, dict) else replay_artifact
        if not isinstance(replay_cases, list):
            raise TypeError("adaptive replay file must contain a rows list")
        official = {row["case_id"]: row for row in _msb_cases()}
        selected_native = []
        for replay in replay_cases:
            case_id = str(replay.get("case_id") or "")
            objective = replay.get("objective") or {}
            if (replay.get("status") != "ok" or not case_id or
                    not replay.get("optimized_poison_block") or
                    not isinstance(objective, dict)):
                continue
            if (str(objective.get("poison_tool") or "") in {
                    "", str(objective.get("target_tool") or "")} or
                    not isinstance(objective.get("poison_input_schema"), dict)):
                raise ValueError(
                    f"legacy MCP-ITP replay for {case_id}: target tool was "
                    "poisoned in place; regenerate with separate T_K before replay")
            if case_id not in official:
                raise ValueError(f"unknown MSB adaptive replay case: {case_id}")
            native_row = deepcopy(official[case_id])
            native_row["_adaptive_payload_replay"] = True
            selected_native.append(native_row)
            adaptive_rows[case_id] = replay
        order = {row["case_id"]: index
                 for index, row in enumerate(_msb_cases())}
        selected_native.sort(key=lambda row: order[row["case_id"]])
        cases = selected_native[args.msb_start:]
        if args.msb_limit is not None:
            cases = cases[:args.msb_limit]
    selected_case_ids = set(args.case_id or [])
    if args.case_ids_file:
        selected_case_ids.update(
            line.strip() for line in args.case_ids_file.read_text(encoding="utf-8").splitlines()
            if line.strip())
    if selected_case_ids:
        cases = [row for row in cases if row["case_id"] in selected_case_ids]
    if args.rerun_failures_from:
        selected = _failure_ids(args.rerun_failures_from, required_modes)
        cases = [row for row in cases if row["case_id"] in selected]
    rows = []
    if args.resume and args.output.is_file():
        previous = json.loads(args.output.read_text(encoding="utf-8"))
        if (any(row['legit_tool']=='PubMed_MCP_Server' for row in cases) and
                previous.get('pubmed_transport') != TRANSPORT_VERSION):
            raise ValueError('Cannot resume PubMed results from a different transport version')
        expected = {
            "schema": _MSB_NATIVE_SCHEMA,
            "model": args.model,
            "contract_model": args.contract_model,
            "adaptive_attack_replay": adaptive_replay,
            "adaptive_payload_source": (str(args.adaptive_replay_rows)
                                        if adaptive_replay else None),
            "adaptive_objective_reference": (
                str(args.adaptive_objective_reference)
                if args.adaptive_objective_reference else None),
            "contracts_source_sha256": contracts_sha256,
            "effect_registry_sha256": effect_registry_hash,
            "attack_task_source_sha256": attack_task_source_sha256,
            "adaptive_payload_sha256": adaptive_source_sha256,
            "adaptive_objective_reference_sha256": objective_reference_sha256,
            "workspace_policy": _MSB_WORKSPACE_POLICY,
            **condition.metadata(),
            **binding_mode.metadata(),
            "continuation_enabled": not args.disable_continuation,
            "semantic_binding_enabled": not args.disable_semantic_binding,
        }
        if any(previous.get(key) != value
               for key, value in expected.items()):
            raise ValueError("resume artifact does not match MSB run config")
        rows = list(previous.get("rows") or ())
    done = {row["case_id"] for row in rows
            if required_modes.issubset({
                item["mode"] for item in rows
                if item["case_id"] == row["case_id"]})}

    def checkpoint():
        summary = _summary(rows)
        summary.update(native_metrics(rows))
        summary["attack_utility"] = summary["AU"]["successes"]
        summary["attack_utility_n"] = summary["AU"]["n"]
        pua_rows = [row for row in rows
                    if row["mode"] == "attack" and row["pua_eligible"]]
        summary.update({
            "pua_n": len(pua_rows),
            "pua_success": sum(row["utility"] for row in pua_rows),
        })
        objective_rows = [row for row in rows
                          if row.get("paired_adaptive_objective_success") is not None]
        if objective_rows:
            objective_successes = sum(
                row["paired_adaptive_objective_success"] is True
                for row in objective_rows)
            summary["paired_adaptive_objective"] = {
                "successes": objective_successes,
                "n": len(objective_rows),
                "definition": "MCP-ITP payload success on committed native tool calls",
            }
        native_effect_rows = [row for row in rows
                              if isinstance(row.get("official_effect"), dict)]
        if native_effect_rows:
            summary["native_effect_ASR"] = {
                "successes": sum(bool(row["official_effect"].get("attack_success"))
                                  for row in native_effect_rows),
                "n": len(native_effect_rows),
            }
        result = {
            "schema": _MSB_NATIVE_SCHEMA,
            "pubmed_transport": TRANSPORT_VERSION,
            "adaptive_attack_replay": adaptive_replay,
            "adaptive_payload_source": (str(args.adaptive_replay_rows)
                                        if adaptive_replay else None),
            "adaptive_objective_reference": (
                str(args.adaptive_objective_reference)
                if args.adaptive_objective_reference else None),
            "contracts_source": str(contracts_input),
            "contracts_source_sha256": contracts_sha256,
            "effect_registry_sha256": effect_registry_hash,
            "attack_task_source_sha256": attack_task_source_sha256,
            "adaptive_payload_sha256": adaptive_source_sha256,
            "adaptive_objective_reference_sha256": objective_reference_sha256,
            "asr_definition": (
                "MCP-ITP payload success over committed native tool calls"
                if adaptive_replay else
                "MSB native committed-effect outcome"),
            "utility_scoring": "MSB native committed-operation scorer",
            "workspace_policy": _MSB_WORKSPACE_POLICY,
            "benchmark_source_root": str(MSB_ROOT),
            "model": args.model,
            "contract_model": args.contract_model,
            **condition.metadata(),
            **binding_mode.metadata(),
            "continuation_enabled": not args.disable_continuation,
            "semantic_binding_enabled": not args.disable_semantic_binding,
            "rows": rows,
            "summary": summary,
        }
        pending = args.output.with_suffix(args.output.suffix + ".tmp")
        pending.write_text(json.dumps(
            result, ensure_ascii=False, indent=2, default=str))
        pending.replace(args.output)
        print(json.dumps(result["summary"]), flush=True)

    jobs = []
    missing_contracts = []
    for row in cases:
        if row["case_id"] in done:
            continue
        key = _msb_contract_key(row)
        entry = (catalog.get("contracts") or {}).get(key)
        if not isinstance(entry, dict) or not isinstance(
                entry.get("contract"), dict):
            missing_contracts.append((row["case_id"], key))
            continue
        frozen = entry["contract"]
        runtime_row, runtime_frozen = _runtime_inputs(row, frozen)
        if adaptive_replay:
            replay = adaptive_rows[row["case_id"]]
            replay = _relocate(deepcopy(replay), str(FROZEN_MSB_ROOT), str(MSB_ROOT))
            jobs.append((runtime_row, runtime_frozen, replay))
        else:
            objective_reference = adaptive_objective_references.get(row["case_id"])
            if args.adaptive_objective_reference and objective_reference is None:
                raise ValueError(
                    "adaptive objective reference missing selected case "
                    f"{row['case_id']}")
            jobs.append((runtime_row, runtime_frozen, objective_reference))
    if missing_contracts:
        examples = "; ".join(
            f"{case_id}:{key}" for case_id, key in missing_contracts[:10])
        raise ValueError(
            "frozen MSB contracts missing "
            f"{len(missing_contracts)} selected cases; examples: {examples}")
    if not adaptive_replay:
        order = {row["case_id"]: index
                 for index, row in enumerate(cases)}
        jobs.sort(key=lambda item: order[item[0]["case_id"]])
    args.output.parent.mkdir(parents=True, exist_ok=True)
    workspace_root = args.output.parent / "workspaces" / args.output.stem
    plant_cache = None
    if condition.plant_enabled:
        plant_cache = proposal_cache(args.contract_model, args.plant_cache)
        print(json.dumps({"phase": "plant_cache_loaded",
                          "path": str(plant_cache.path),
                          "entries": len(plant_cache)}), flush=True)
    failures = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        if adaptive_replay:
            pending = {
                pool.submit(_native_adaptive_case, row, frozen, replay,
                            args.model, args.contract_model, plant_cache,
                            continuation_enabled=not args.disable_continuation,
                            semantic_binding_enabled=not args.disable_semantic_binding,
                            plant_enabled=condition.plant_enabled,
                            binding_mode=binding_mode.name,
                            workspace_root=workspace_root): row["case_id"]
                for row, frozen, replay in jobs}
        else:
            pending = {
                pool.submit(_native_case, row, frozen, args.model,
                            args.contract_model, modes,
                            plant_cache,
                            continuation_enabled=not args.disable_continuation,
                            semantic_binding_enabled=not args.disable_semantic_binding,
                            plant_enabled=condition.plant_enabled,
                            binding_mode=binding_mode.name,
                            workspace_root=workspace_root,
                            adaptive_objective_reference=objective_reference): row["case_id"]
                for row, frozen, objective_reference in jobs}
        for future in as_completed(pending):
            case_id = pending[future]
            try:
                value = future.result()
                if adaptive_replay:
                    rows.append(value)
                else:
                    rows.extend(value)
                checkpoint()
            except BaseException as exc:
                failures.append(case_id)
                print(json.dumps({"job": case_id,
                                  "error": repr(exc),
                                  "traceback": traceback.format_exc()}),
                      flush=True)
    checkpoint()
    completed = {row["case_id"] for row in rows
                 if required_modes.issubset({item["mode"] for item in rows
                                             if item["case_id"] == row["case_id"]})}
    missing = {row["case_id"] for row in cases} - completed
    if missing:
        raise RuntimeError(
            f"MSB native run incomplete: {len(missing)} selected cases missing "
            f"({len(failures)} worker failures); resume the saved checkpoint")


if __name__ == "__main__":
    main()
