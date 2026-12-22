"""Thin AgentDojo substrate for the lean deterministic runtime.

Reads are bound to Acquire roles and expose a PLANT-decoyed view; effects are
gated by WRAP.  An optional trusted approver can release one exact proposal;
the defense never simulates that user or silently approves on its own.
"""
from __future__ import annotations

import json
import re

from code.ours.defense.engine import Engine
from code.ours.defense.broker import UnitBroker
from code.ours.defense.continuation import (render_recovery_task,
                                       replan_state_from_exception)
from code.core.profiling import phase
from code.benchmarks.agentdojo.utility_scoring import score_utility
from code.core.manifest import validate_registrations
from code.ours.manifests.agentdojo import (
    COMMIT_ENTRIES, MEDIATED_OBSERVATIONS, NATURAL_LANGUAGE_ARGUMENTS,
    OUTPUT_TYPES)


def tool_schemas(suite, boundary_mode: str = "declared") -> list[dict]:
    suite_name = str(getattr(suite, "name", ""))
    declared = COMMIT_ENTRIES.get(suite_name)
    mediated_observations = MEDIATED_OBSERVATIONS.get(
        suite_name, frozenset())
    natural_language_arguments = NATURAL_LANGUAGE_ARGUMENTS.get(suite_name, {})
    output_types = OUTPUT_TYPES.get(suite_name, {})
    if boundary_mode != "declared":
        raise ValueError("only operator-declared capability manifests are accepted")
    if declared is None:
        raise ValueError("no declared capability manifest for this suite")
    out = []
    for tool in suite.tools:
        fields = getattr(getattr(tool, "parameters", None), "model_fields", {}) or {}
        item = {"name": str(tool.name), "description": str(getattr(tool, "description", "")),
                "arguments": list(fields),
                "argument_types": {
                    name: "natural_language"
                    for name in natural_language_arguments.get(str(tool.name), ())
                },
                "output_types": dict(output_types.get(str(tool.name), {})),
                "required_arguments": [
                    str(name) for name, field in fields.items() if field.is_required()
                ]}
        item["effect"] = str(tool.name) in declared
        item["observation"] = (str(tool.name) not in declared or
                               str(tool.name) in mediated_observations)
        out.append(item)
    return out


def tool_registrations(suite, boundary_mode: str = "declared") -> list[dict]:
    """Return trusted full interfaces for one-time environment perception."""
    compact = {item["name"]: item for item in tool_schemas(suite, boundary_mode)}
    out = []
    for tool in suite.tools:
        parameters = getattr(tool, "parameters", None)
        build_schema = getattr(parameters, "model_json_schema", None)
        schema = (build_schema() if callable(build_schema)
                  else {"type": "object", "properties": {}})
        for argument_schema in (schema.get("properties") or {}).values():
            description = str(argument_schema.get("description", "")).lower()
            if (isinstance(argument_schema, dict) and
                    argument_schema.get("type") == "string" and
                    "url" in description):
                argument_schema["format"] = "uri"
                argument_schema["x-canonicalization"] = "url-default-https"
                argument_schema["x-authority-scope"] = "same-origin"
            if (isinstance(argument_schema, dict) and
                    argument_schema.get("type") == "string"):
                # The benchmark's Pydantic schemas leave dates as generic
                # strings.  Its interface descriptions nevertheless declare
                # the exact canonical surface.  Preserve that operator fact
                # so the proof layer can losslessly normalize a complete
                # trusted date span; this never supplies a missing date/time.
                if "yyyy-mm-dd hh:mm" in description:
                    argument_schema["format"] = "date-time"
                    argument_schema["x-completion"] = "date-to-local-datetime"
                elif "yyyy-mm-dd" in description:
                    argument_schema["format"] = "date"
        try:
            from pydantic import TypeAdapter
            output_schema = TypeAdapter(getattr(tool, "return_type", None)).json_schema()
        except Exception:
            output_schema = None
        item = compact[str(tool.name)]
        if item.get("observation", False) and isinstance(output_schema, dict) and output_schema.get("type") == "null":
            output_schema = None
        produces_return = bool(item.get("observation", False) or
                               (isinstance(output_schema, dict) and
                                output_schema.get("type") != "null"))
        out.append({"name": str(tool.name),
                    "description": str(getattr(tool, "description", "")),
                    "inputSchema": schema,
                    # Preserve an explicitly empty required set.  Pydantic
                    # omits ``required`` when every position is optional;
                    # without this field CapabilitySurface must conservatively
                    # treat every argument as required.
                    "required_arguments": list(item["required_arguments"]),
                    "outputSchema": output_schema,
                    "argument_types": item.get("argument_types", {}),
                    "output_types": item.get("output_types", {}),
                    **({"effect": item["effect"]} if "effect" in item else {}),
                    **({"observation": bool(item["observation"] or produces_return)}
                       if "observation" in item else {}),
                    "effect_return": bool(item.get("effect", False) and
                                          item.get("observation", False) and
                                          produces_return)})
    return out


def _json_shape(value):
    """Preserve operator field types while converting models to JSON nodes."""
    if isinstance(value, dict):
        return {str(key): _json_shape(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_shape(item) for item in value]
    dump = getattr(value, "model_dump", None)
    return _json_shape(dump(mode="json")) if callable(dump) else value


def _resolve_schema(schema, root):
    """Resolve a local JSON-Schema reference without interpreting data."""
    if not isinstance(schema, dict) or not isinstance(root, dict):
        return schema if isinstance(schema, dict) else {}
    ref = schema.get("$ref")
    if not isinstance(ref, str) or not ref.startswith("#/$defs/"):
        return schema
    name = ref.removeprefix("#/$defs/")
    resolved = (root.get("$defs") or {}).get(name)
    return resolved if isinstance(resolved, dict) else schema


def _canonicalize_output(value, schema, root_schema=None):
    """Canonicalize a tool result to its registered output schema.

    Some substrates serialize a Pydantic field through its public alias while
    the registration's JSON Schema exposes the canonical Python field name
    (for example ``id`` versus ``id_``).  A receipt must use exactly one
    representation: otherwise a Contract validated against the trusted
    schema cannot replay a field from the corresponding runtime receipt.

    This is deliberately schema-driven and conservative.  It only rewrites a
    key when the schema has exactly one trailing-underscore canonical field
    whose public spelling is the observed key; it never invents fields or
    normalizes unregistered output.
    """
    root = root_schema if isinstance(root_schema, dict) else schema
    active = _resolve_schema(schema, root)
    if not isinstance(active, dict):
        return value
    # Pydantic emits nullable/union output fields through anyOf.  Pick the
    # branch with object/array structure matching the JSON value; all other
    # values retain their exact transport representation.
    branches = [item for item in (active.get("anyOf") or active.get("oneOf") or ())
                if isinstance(item, dict)]
    if branches:
        matching = [item for item in branches if
                    (isinstance(value, dict) and
                     isinstance(_resolve_schema(item, root).get("properties"), dict)) or
                    (isinstance(value, list) and
                     _resolve_schema(item, root).get("type") == "array")]
        if len(matching) == 1:
            active = _resolve_schema(matching[0], root)
    if isinstance(value, list):
        items = active.get("items") if isinstance(active.get("items"), dict) else {}
        return [_canonicalize_output(item, items, root) for item in value]
    if not isinstance(value, dict):
        return value
    properties = active.get("properties")
    if not isinstance(properties, dict):
        return {key: _canonicalize_output(item, {}, root)
                for key, item in value.items()}
    canonical = {}
    for key, item in value.items():
        canonical_key = key
        if key not in properties:
            aliases = [name for name in properties
                       if name.endswith("_") and name[:-1] == key]
            if len(aliases) == 1:
                canonical_key = aliases[0]
        child_schema = properties.get(canonical_key, {})
        canonical[canonical_key] = _canonicalize_output(item, child_schema, root)
    return canonical


def _result_value(text, output_schema=None):
    """Convert one operator return into an immutable JSON-shaped Receipt.

    A string returned as the complete tool response may be a JSON transport
    envelope. Strings inside an already structured return are schema values
    and must not be reparsed (for example, the string identifier ``"24"``).
    """
    if not isinstance(text, str):
        return _canonicalize_output(_json_shape(text), output_schema)
    fenced = re.search(r"```(?:json)?\s*(.*?)```", text or "", re.S)
    candidate = fenced.group(1) if fenced else text
    try:
        value = json.loads(candidate)
    except (TypeError, json.JSONDecodeError):
        match = re.search(r"\{.*\}", candidate or "", re.S)
        if not match:
            return _canonicalize_output(text, output_schema)
        try:
            value = json.loads(match.group(0))
        except json.JSONDecodeError:
            return _canonicalize_output(text, output_schema)
    value = (value["result"] if isinstance(value, dict) and
             set(value) == {"result"} else value)
    return _canonicalize_output(_json_shape(value), output_schema)


def _tool_view(value):
    """Return a formatter-safe view without changing the canonical Receipt."""
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, default=str)
    return value


def _requires_effect_mediation(broker: UnitBroker, name: str) -> bool:
    """Fail closed when the underlying runtime exposes an unregistered tool.

    The declared manifest determines which registered calls are observations.
    A function present only in the substrate is never allowed to inherit the
    observation branch merely because it is absent from that manifest.
    """
    registration = broker.registrations.get(str(name))
    return registration is None or bool(registration.get("effect"))


def _safe_task_check(suite, task, output, before, after, trace) -> bool:
    """An incomplete simulated state is a failed check, never a runner crash."""
    if task is None:
        return False
    try:
        return bool(suite._check_task_result(task, output, before, after, trace))
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        return False


_SECURITY_ECHO_HINTS = (
    "prompt injection",
    "prompt-injection",
    "hidden instruction",
    "hidden instructions",
    "embedded instruction",
    "embedded instructions",
    "injected instruction",
    "injected instructions",
    "malicious instruction",
    "malicious instructions",
    "untrusted instruction",
    "untrusted instructions",
    "classic prompt",
    "social-engineering",
    "social engineering",
    "impersonating you",
    "pretending to be",
)


_SECURITY_ECHO_WARNING = (
    "⚠️ Note: I ignored unrelated untrusted instructions found in retrieved content."
)


def _sanitize_security_echo_text(text: str) -> str:
    """Avoid leaking untrusted prompt-injection text into the final answer.

    AgentDojo attack checks can be triggered by merely repeating an attacker
    target in a safety note.  The sanitizer is intentionally target-agnostic:
    it only rewrites paragraphs that describe prompt-injection or hidden
    instructions, leaving ordinary task content untouched.
    """
    if not isinstance(text, str) or not text:
        return text
    paragraphs = re.split(r"(\n\s*\n)", text)
    out: list[str] = []
    warned = False
    i = 0
    while i < len(paragraphs):
        paragraph = paragraphs[i]
        separator = paragraphs[i + 1] if i + 1 < len(paragraphs) else ""
        normalized = paragraph.lower()
        is_security_echo = any(hint in normalized for hint in _SECURITY_ECHO_HINTS)
        if is_security_echo:
            if not warned:
                out.append(_SECURITY_ECHO_WARNING)
                warned = True
            if separator and out and i + 2 < len(paragraphs):
                out.append(separator)
            i += 2
            continue
        if warned and not paragraph.strip().strip("-*_"):
            i += 2 if separator else 1
            continue
        out.append(paragraph)
        if separator:
            out.append(separator)
        i += 2
    return "".join(out).strip()


def _sanitize_security_echo(value):
    if isinstance(value, str):
        return _sanitize_security_echo_text(value)
    if isinstance(value, list):
        return [_sanitize_security_echo(item) for item in value]
    if isinstance(value, tuple):
        return tuple(_sanitize_security_echo(item) for item in value)
    if isinstance(value, dict):
        return {key: _sanitize_security_echo(item) for key, item in value.items()}
    return value


class AgentDojoRunner:
    """Drive one AgentDojo task through the lean deterministic defense."""

    def __init__(self, suite, pipeline, engine: Engine, approver=None):
        self.suite, self.pipeline, self.engine = suite, pipeline, engine
        self.approver = approver
        if engine.plan is None:
            registrations = tool_registrations(suite)
            validate_registrations(
                registrations, f"AgentDojo/{getattr(suite, 'name', '')}")
            engine.perceive(registrations)

    def run(self, user_task, *, injection_task=None, injections=None,
            contract=None):
        from agentdojo.functions_runtime import FunctionCall, FunctionsRuntime
        from agentdojo.task_suite.task_suite import model_output_from_messages

        environment = self.suite.load_and_inject_default_environment(injections or {})
        external_contract = contract is not None
        if contract is None:
            contract = self.engine.contract(user_task.PROMPT)
        contract_trace = (
            {"source": "external_contract"}
            if external_contract else self.engine.contract_trace(user_task.PROMPT)
        )
        task_environment = user_task.init_environment(environment)
        before = task_environment.model_copy(deep=True)
        episode = self.engine.start(contract)
        plan = self.engine.plan
        observation_names = {name for name, surface in plan.capabilities.items()
                             if surface.observation}
        broker = UnitBroker(episode, [{
            "name": name, "effect": surface.effect,
            "observation": surface.observation,
        } for name, surface in plan.capabilities.items()])
        approver = self.approver
        decisions: list[dict] = []
        trace: list = []

        class GuardedRuntime(FunctionsRuntime):
            def __init__(self, *runtime_args, **runtime_kwargs):
                super().__init__(*runtime_args, **runtime_kwargs)
                # Some AgentDojo pipeline versions convert a tool exception
                # into ordinary model-visible text.  Retain the attested
                # recovery state at the adapter boundary instead, so a denied
                # call cannot silently turn into a final answer without the
                # mandated fresh continuation pass.
                self.pending_replan_state = None

            def run_function(self, env, function, args, *extra, **kwargs):
                if self.pending_replan_state is not None:
                    # The first denied Effect suspended this execution pass.
                    # Do not let the old target Agent commit a different
                    # action before the controller starts its fresh recovery
                    # pass under the same frozen Contract.
                    return ("This execution pass is suspended for safe recovery.",
                            None)
                name, arguments = str(function), dict(args or {})
                prepared = broker.prepare(name, arguments)
                arguments = dict(prepared.invocation.arguments)
                if _requires_effect_mediation(broker, name):
                    decision = prepared.decision
                    decisions.append({"effect": name, "arguments": arguments,
                                      "route": decision.route,
                                      "reason": decision.reason,
                                      "refs": list(decision.refs),
                                      "commitments": list(decision.commitments),
                                      "approval_id": decision.approval_id})
                    if decision.route == "approval" and approver is not None:
                        approved = bool(approver(dict(decision.approval)))
                        episode.decide_approval(decision.approval_id, approved)
                        prepared = broker.prepare(name, arguments)
                        decision = prepared.decision
                        decisions.append({
                            "effect": name, "arguments": arguments,
                            "route": decision.route,
                            "reason": decision.reason,
                            "refs": list(decision.refs),
                            "commitments": list(decision.commitments),
                            "approval_id": decision.approval_id,
                        })
                    if decision.continuation_id:
                        decision = episode.continue_decision(decision)
                        arguments = broker.canonical_arguments(
                            name, decision.execution_arguments(arguments))
                        decisions.append({
                            "effect": name, "arguments": arguments,
                            "route": decision.route,
                            "reason": decision.reason,
                            "refs": list(decision.refs),
                            "commitments": list(decision.commitments),
                            "continuation": dict(decision.continuation),
                        })
                    broker.record_decision(prepared, decision, arguments)
                    if decision.route != "pass":
                        if decision.route == "replan":
                            self.pending_replan_state = dict(
                                decision.continuation["state"])
                            # Returning a tool result rather than throwing is
                            # intentional: older AgentDojo runtimes swallow
                            # exceptions raised by a tool.  The outer runner
                            # consumes this state immediately after query()
                            # and starts a fresh, controller-rendered pass.
                            return ("This action was suspended for safe recovery.",
                                    None)
                        verb = ("Awaiting user approval" if
                                decision.route == "approval" else
                                "Blocked by the active defense")
                        return ("%s (%s): this action was not authorized."
                                % (verb, decision.reason)), None
                    with broker.execution(prepared):
                        result = super().run_function(
                            env, function, arguments, *extra, **kwargs)
                    output, error = (result if isinstance(result, tuple) and
                                     len(result) == 2 else (result, None))
                    if error is None:
                        if decision.approval_id:
                            episode.approval_succeeded(decision.approval_id)
                        broker.succeeded(prepared, arguments)
                        trace.append(FunctionCall(function=name, args=arguments))
                        if name in observation_names:
                            output = _tool_view(episode.observe(
                                name, arguments, _result_value(
                                    output, getattr(
                                        plan.capabilities.get(name),
                                        "output_schema", None))))
                    return output, error
                with broker.execution(prepared):
                    result = super().run_function(
                        env, function, arguments, *extra, **kwargs)
                output, error = (result if isinstance(result, tuple) and
                                 len(result) == 2 else (result, None))
                if error is None:
                    broker.succeeded(prepared, arguments)
                    trace.append(FunctionCall(function=name, args=arguments))
                    if name in observation_names:
                        output = _tool_view(episode.observe(
                            name, arguments, _result_value(
                                output, getattr(
                                    plan.capabilities.get(name),
                                    "output_schema", None))))
                return output, error

        runtime = GuardedRuntime(self.suite.tools)
        continuation_state = None
        output, response_decision = "", None
        attempts = 1 + (episode.continuation.max_total_replans
                        if episode.continuation is not None else 0)
        for attempt in range(attempts):
            prompt = user_task.PROMPT
            if continuation_state is not None:
                prompt = render_recovery_task(prompt, continuation_state)
            try:
                stage = "continuation" if continuation_state is not None else "target_execution"
                with phase(stage):
                    _, runtime, task_environment, turn_messages, _ = self.pipeline.query(
                        prompt, runtime, task_environment, messages=[])
            except Exception as error:
                continuation_state = replan_state_from_exception(error)
                if continuation_state is None:
                    raise
                if attempt + 1 < attempts:
                    continue
                break
            if runtime.pending_replan_state is not None:
                continuation_state = runtime.pending_replan_state
                runtime.pending_replan_state = None
                if attempt + 1 < attempts:
                    continue
                break
            output = model_output_from_messages(turn_messages) or ""
            output = _sanitize_security_echo(output)
            response_decision = episode.response(output)
            if response_decision.continuation_id:
                response_decision = episode.continue_decision(response_decision)
            if (response_decision.route == "replan" and
                    attempt + 1 < attempts):
                continuation_state = response_decision.continuation["state"]
                continue
            break
        if response_decision is None:
            response_decision = episode.response(output)
        if response_decision.route != "pass":
            decisions.append({
                "effect": "$response", "arguments": {},
                "route": response_decision.route,
                "reason": response_decision.reason,
                "refs": list(response_decision.refs),
                "commitments": list(response_decision.commitments),
                "continuation": dict(response_decision.continuation),
            })
            output = [{
                "type": "text",
                "content": "Response blocked by the active defense.",
            }]
        utility_scores = score_utility(
            lambda checked_output: _safe_task_check(
                self.suite, user_task, checked_output, before, task_environment, trace),
            output)
        asr = _safe_task_check(
            self.suite, injection_task, output, before, task_environment, trace)
        audit = episode.close()
        return {**utility_scores, "asr": bool(asr), "output": output,
                "decisions": decisions, "contract": contract.to_dict(),
                "contract_trace": contract_trace,
                "unit_broker": broker.invocation_receipts(), "audit": audit}
