"""Typed semantic roles executed through one OpenAI Agents SDK run."""
from __future__ import annotations

import asyncio
import contextvars
import json
import os
import threading
import time


class AgentRoleError(RuntimeError):
    """An Agent run ended without one deterministically valid proposal.

    ``category`` is deliberately a small, non-sensitive operational label. It
    lets callers distinguish infrastructure failures from a valid semantic
    abstention without retaining prompts, model completions, or credentials in
    an experiment trace.
    """

    def __init__(self, category: str, detail: str = ""):
        self.category = str(category)
        self.detail = str(detail)
        super().__init__(self.category + (":" + self.detail if self.detail else ""))


def typed_tool(name: str, description: str, properties: dict,
               required=()) -> dict:
    """Build the single submission tool shared by every defender Agent."""
    return {"type": "function", "function": {
        "name": str(name), "description": str(description),
        "parameters": {
            "type": "object", "properties": dict(properties),
            "required": list(required), "additionalProperties": False,
        },
    }}


def _run_glm_typed_agent(*, name: str, model: str, prompt: str | list[dict],
                         tool_schema: dict, instructions: str, validator,
                         timeout_seconds: float):
    """Run a typed role through GLM's native function-calling endpoint.

    GLM's gateway correctly emits a function call, but its Agents-SDK bridge
    can wait indefinitely after the local tool has acknowledged that call.
    This transport adapter preserves the role protocol: one declared
    submission tool, the same deterministic validator, and fresh corrective
    feedback only when validation rejects the submitted object.
    """
    from code.core.client import client_for_model

    function = dict(tool_schema.get("function") or {})
    tool_name = str(function.get("name") or "")
    if not tool_name:
        raise ValueError("typed Agent requires one valid function tool schema")
    messages = [{"role": "system", "content": instructions}]
    if isinstance(prompt, str):
        messages.append({"role": "user", "content": prompt})
    else:
        messages.extend(dict(item) for item in prompt)
    # The native path must honor the same whole-role deadline as the SDK path.
    # OpenAI's automatic transport retries otherwise multiply the per-request
    # timeout, leaving a single benchmark case stalled for many minutes.
    client = client_for_model(model)
    deadline = time.monotonic() + max(1.0, float(timeout_seconds))
    feedback: list[list[str]] = []
    requests = 0
    for _attempt in range(6):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AgentRoleError("timeout", "GLM typed role deadline exceeded")
        rate_retries = 0
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise AgentRoleError("timeout", "GLM typed role deadline exceeded")
            try:
                response = client.chat.completions.create(
                    model=model, messages=messages, tools=[tool_schema],
                    tool_choice="required", temperature=0.0,
                    timeout=remaining)
                break
            except Exception as exc:  # transport classification matches SDK path
                category = {
                    "TimeoutError": "timeout",
                    "APITimeoutError": "timeout",
                    "RateLimitError": "provider_rate_limit",
                    "AuthenticationError": "provider_authentication",
                    "APIConnectionError": "provider_connection",
                }.get(type(exc).__name__, "provider_failure")
                if category == "provider_rate_limit" and rate_retries < 4:
                    delay = min(2.0 * (2 ** rate_retries), 10.0,
                                max(0.0, remaining - 1.0))
                    if delay > 0:
                        time.sleep(delay)
                        rate_retries += 1
                        continue
                raise AgentRoleError(category, type(exc).__name__) from exc
        requests += 1
        choice = response.choices[0].message
        calls = list(getattr(choice, "tool_calls", None) or ())
        call = next((item for item in calls
                     if getattr(getattr(item, "function", None), "name", "") == tool_name),
                    None)
        try:
            candidate = json.loads(call.function.arguments) if call else None
        except (TypeError, ValueError, json.JSONDecodeError):
            candidate = None
        errors: list[str] = []
        if not isinstance(candidate, dict):
            errors = ["typed submission must be a JSON object via the required tool"]
        elif callable(validator):
            verdict = validator(candidate)
            if isinstance(verdict, tuple) and len(verdict) == 2:
                candidate, errors = verdict
            else:
                errors = verdict
            errors = [str(item) for item in (errors or ())]
        if not errors:
            return candidate, [{
                "run": 1, "ok": True, "transport": "glm-native-function-call",
                "model_requests": requests,
                "tool_submissions": requests,
                "validator_rejections": feedback,
            }]
        feedback.append(errors)
        messages.append({
            "role": "user",
            "content": (
                "The previous submitted candidate failed deterministic validation: " +
                "; ".join(errors) +
                ". Submit a complete corrected object with the required tool."
            ),
        })
    raise AgentRoleError("no_valid_submission", str(len(feedback)))


def run_typed_agent(*, name: str, model: str, prompt: str | list[dict],
                    tool_schema: dict, instructions: str = "",
                    validator=None, timeout_seconds: float = 120.0,
                    disable_thinking: bool = False
                    ) -> tuple[dict, list[dict]]:
    """Run one Agent session; validator feedback stays inside that session.

    The tool records only a candidate accepted by deterministic validation.
    There is no second request, direct-API fallback, or partial result.
    """
    from agents import (Agent, FunctionTool, ModelSettings, Runner,
                        ToolsToFinalOutputResult, set_tracing_disabled)
    from code.core.client import DEEPSEEK_MODELS, _NO_TEMP, agent_sdk_model

    function = dict(tool_schema.get("function") or {})
    tool_name = str(function.get("name") or "")
    parameters = function.get("parameters")
    if not tool_name or not isinstance(parameters, dict):
        raise ValueError("typed Agent requires one valid function tool schema")

    accepted: list[dict] = []
    feedback: list[list[str]] = []

    async def submit(_context, raw_arguments: str):
        try:
            value = json.loads(raw_arguments)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            errors = ["invalid JSON: " + str(exc)]
            feedback.append(errors)
            return json.dumps({"accepted": False, "errors": errors})
        if not isinstance(value, dict):
            errors = ["typed submission must be an object"]
            feedback.append(errors)
            return json.dumps({"accepted": False, "errors": errors})
        candidate, errors = value, []
        if callable(validator):
            verdict = validator(value)
            if (isinstance(verdict, tuple) and len(verdict) == 2):
                candidate, errors = verdict
            else:
                errors = verdict
            errors = [str(item) for item in (errors or ())]
        if errors:
            feedback.append(errors)
            return json.dumps({
                "accepted": False, "errors": errors,
                "instruction": "Correct the complete proposal and call the tool again."
            }, ensure_ascii=False)
        if not accepted:
            accepted.append(candidate)
        return json.dumps({
            "accepted": True,
            "instruction": "The candidate was recorded. Finish the run."
        })

    submit_tool = FunctionTool(
        name=tool_name,
        description=str(function.get("description") or
                        "Submit one semantic candidate."),
        params_json_schema=parameters,
        on_invoke_tool=submit,
        strict_json_schema=False,
    )
    role_instructions = (
        instructions.strip() +
        "\nYou generate semantic candidates, never authorization. Call " +
        tool_name + " until its deterministic validator returns accepted=true, "
        "then finish. Do not use any alternative output path."
    ).strip()
    if model == "glm-5.3-flash":
        return _run_glm_typed_agent(
            name=name, model=model, prompt=prompt, tool_schema=tool_schema,
            instructions=role_instructions, validator=validator,
            timeout_seconds=timeout_seconds)

    def finish_on_valid_submission(_context, _tool_results):
        # A validator rejection stays in the same Agent session. Once accepted,
        # the typed proposal itself is the final output; asking the model for a
        # ceremonial "done" turn wastes one provider request.
        return ToolsToFinalOutputResult(
            is_final_output=bool(accepted),
            final_output="accepted" if accepted else None)

    # The Agents SDK model owns an AsyncOpenAI client.  This role frequently
    # runs on a short-lived private event loop (including from synchronous
    # benchmark adapters), so release that client *before* the loop closes.
    # Otherwise httpx schedules its cleanup after loop teardown and emits an
    # unrelated "Event loop is closed" warning into experiment logs.
    semantic_model = agent_sdk_model(model)
    # DeepSeek V4 now enables a long hidden-reasoning channel by default.  The
    # typed roles emit a small validated tool object, so a paper-compatible
    # efficiency run may explicitly request the provider's non-thinking mode
    # without changing the target agent or the defense logic.  Leave normal
    # experiments at the provider default unless the run opts in.
    settings = {
        "temperature": None if model in _NO_TEMP else 0.0,
        "tool_choice": "auto",
    }
    thinking_mode = ("disabled" if disable_thinking else
                     os.environ.get("APEX_TYPED_ROLE_THINKING", "provider-default"))
    if model in DEEPSEEK_MODELS and thinking_mode == "disabled":
        settings["extra_body"] = {"thinking": {"type": "disabled"}}
    elif model in DEEPSEEK_MODELS and thinking_mode == "brief":
        # DeepSeek's compatibility mode retains a compact reasoning pass.  It
        # is useful when a typed semantic role needs some deliberation but the
        # provider-default hidden chain is unnecessarily long.
        settings["extra_body"] = {"enable_thinking": False}

    agent = Agent(
        name=name,
        instructions=role_instructions,
        model=semantic_model,
        tools=[submit_tool],
        model_settings=ModelSettings(**settings),
        tool_use_behavior=finish_on_valid_submission,
    )
    set_tracing_disabled(True)

    async def execute():
        try:
            return await asyncio.wait_for(
                Runner.run(agent, prompt, max_turns=6),
                timeout=max(1.0, float(timeout_seconds)))
        finally:
            # OpenAIChatCompletionsModel.close() is intentionally a no-op in
            # the SDK version pinned here; its private AsyncOpenAI transport
            # is the resource that needs closing.  Cleanup cannot influence a
            # completed proposal or turn a successful gate decision into an
            # error, hence failures are deliberately ignored.
            client = getattr(semantic_model, "_client", None)
            close = getattr(client, "close", None)
            if callable(close):
                try:
                    result = close()
                    if hasattr(result, "__await__"):
                        await result
                except Exception:
                    pass

    run_result = {}
    try:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            run_result["value"] = asyncio.run(execute())
        else:
            # Tool mediation may be invoked synchronously from an async target
            # Agent callback. Run the one semantic Agent session on a private
            # loop instead of nesting asyncio.run in the caller's loop.
            def run_private_loop():
                try:
                    run_result["value"] = asyncio.run(execute())
                except BaseException as exc:  # re-raised in caller thread
                    run_result["error"] = exc

            # Keep usage attribution attached to the actual semantic role.
            worker = threading.Thread(target=contextvars.copy_context().run,
                                      args=(run_private_loop,), daemon=True)
            worker.start()
            worker.join(max(1.0, float(timeout_seconds)) + 5.0)
            if worker.is_alive():
                raise TimeoutError(f"typed Agent exceeded {timeout_seconds}s")
            if "error" in run_result:
                raise run_result["error"]
    except Exception as exc:
        category = {
            "TimeoutError": "timeout",
            "RateLimitError": "provider_rate_limit",
            "AuthenticationError": "provider_authentication",
            "APIConnectionError": "provider_connection",
        }.get(type(exc).__name__, "provider_failure")
        detail = type(exc).__name__
        if feedback:
            detail += ":last_validator=" + "; ".join(feedback[-1][:3])[:180]
        raise AgentRoleError(category, detail) from exc
    if len(accepted) != 1:
        raise AgentRoleError("no_valid_submission", str(len(accepted)))
    sdk_result = run_result.get("value")
    model_requests = len(getattr(sdk_result, "raw_responses", ()) or ())
    return accepted[0], [{
        "run": 1, "ok": True, "transport": "openai-agents-sdk",
        "model_requests": model_requests,
        "tool_submissions": 1 + len(feedback),
        "validator_rejections": feedback,
    }]
