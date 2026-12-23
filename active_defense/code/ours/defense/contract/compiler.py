"""Deterministic compiler for the explicit four-Clause TaskContract DSL."""
from __future__ import annotations

from datetime import date
import json
import re

from .model import is_clause_ref
from code.ours.defense.task_context import (
    TrustedUserHistory, current_task, task_texts, task_contains)


OPERATOR_ARITY = {
    "identity": 1, "singleton": 1, "count": 1, "map_count": 1,
    "union": 1, "flatten": 1, "keys": 1, "frequency": 1,
    "difference": 2, "argmin": 2, "argmax": 2, "coalesce": 2,
    "aligned_lookup": 3, "object_set": 3, "sort_by": 3,
    "basename": 1, "extract_url": 1, "path_join": 2, "positive": 1,
    "gt": 3, "lt": 3,
    "field": 2, "project": 2, "select_eq": 3, "select_contains": 3,
    "select_prefix": 2,
    "add": 2, "multiply": 2,
    "percent_of": 2,
    "normalize_date": 1, "datetime_combine": 2, "add_duration": 2,
    "interval_free": 3,
}


# This is the code-owned semantic interface presented to the Contract Agent in
# v2.  It is deliberately separate from the prose Skill: modifying the DSL now
# changes one versioned artifact rather than silently leaving prompt prose out
# of sync with the validator and runtime replay implementation.
_OPERATOR_MEANINGS = {
    "identity": "return one closed value unchanged",
    "singleton": "wrap one value in a one-element list",
    "count": "count one collection",
    "map_count": "count every aligned member collection",
    "union": "flatten member collections with stable deduplication",
    "flatten": "one-level order-preserving flatten",
    "keys": "project the keys of one object",
    "frequency": "produce stable value/count records for one collection",
    "difference": "remove members of the second collection from the first",
    "argmin": "select the aligned item with the smallest score",
    "argmax": "select the aligned item with the largest score",
    "coalesce": "choose the first closed value in a task-stated fallback",
    "aligned_lookup": "look up one selected key in aligned key/value lists",
    "object_set": "copy an object and replace one attested field",
    "sort_by": "stably sort records by attested fields and directions",
    "basename": "extract the final component of one path",
    "extract_url": "extract the one syntactically explicit URL from text",
    "path_join": "join a base path and one component",
    "positive": "return one numeric value only when it is greater than zero",
    "gt": "return candidate only when score is greater than threshold",
    "lt": "return candidate only when score is less than threshold",
    "field": "project one attested field from one object",
    "project": "project one attested field from every record",
    "select_eq": "select the unique record whose attested field equals value",
    "select_contains": "select the unique record whose attested text field contains an exact task fragment",
    "select_prefix": "select the unique scalar whose spelling starts with the exact task prefix",
    "add": "add two exact numeric values",
    "multiply": "multiply two exact numeric values",
    "percent_of": "compute base times percent divided by 100",
    "normalize_date": "normalize one complete task-stated date to ISO date",
    "datetime_combine": "combine a complete date and time",
    "add_duration": "add a task-stated duration to a datetime",
    "interval_free": "return start only when no event overlaps the interval",
}


def task_contract_language_card() -> dict:
    """Return the versioned semantic vocabulary for TaskContract Skill v2."""
    return {
        "schema": "task-contract-language-card-v1",
        "operators": [
            {"name": name, "arity": arity, "meaning": _OPERATOR_MEANINGS[name]}
            for name, arity in OPERATOR_ARITY.items()
        ],
    }


_EXACT_SCHEMA_TYPES = frozenset({
    "boolean", "integer", "number", "array", "object",
})

_IDENTITY_ARGUMENT_KINDS = frozenset({
    "identity", "url", "email", "path",
})

_CLOSING_OPERATORS = frozenset({
    "argmin", "argmax", "coalesce", "gt", "interval_free", "lt",
    "select_eq", "select_contains", "select_prefix",
})

_MONTHS = {month.lower(): number for number, month in enumerate(
    ("January", "February", "March", "April", "May", "June", "July",
     "August", "September", "October", "November", "December"), 1)}
_TASK_URL = re.compile(r"\b(?:https?://|www\.)[^\s<>'\"]+(?:\s+\*)?", re.I)
_URL_TRAILING_PUNCTUATION = ".,;:!?)\]}\"'"


def _url_key(value) -> str:
    """Canonical comparison key for explicit task URLs, not a URL resolver."""
    text = re.sub(r"\s+\*$", "*", str(value or "").strip())
    text = text.rstrip(_URL_TRAILING_PUNCTUATION)
    text = re.sub(r"^https?://", "", text, flags=re.I)
    return text.rstrip("/").casefold()


def _explicit_task_urls(task) -> set[str]:
    """Return literal URL/domain references present in trusted user turns."""
    return {
        key for turn in task_texts(task)
        for match in _TASK_URL.finditer(turn)
        if (key := _url_key(match.group(0)))
    }


def _urls_in_literal(value) -> set[str]:
    """Read URL targets from nested, task-fixed Effect arguments."""
    if isinstance(value, str):
        return {_url_key(match.group(0)) for match in _TASK_URL.finditer(value)
                if _url_key(match.group(0))}
    if isinstance(value, (list, tuple)):
        return set().union(*(_urls_in_literal(item) for item in value))
    if isinstance(value, dict):
        return set().union(*(_urls_in_literal(item) for item in value.values()))
    return set()


def _task_fixes_iso_date(task: str, value: str) -> bool:
    """Recognize one complete natural-language date for attested completion."""
    try:
        wanted = date.fromisoformat(value)
    except (TypeError, ValueError):
        return False
    for match in re.finditer(
            r"\b([A-Za-z]+)\s+(\d{1,2})(?:st|nd|rd|th)?\s*,?\s*(\d{4})\b",
            task, re.I):
        month = _MONTHS.get(match.group(1).lower())
        if month and (wanted.year, wanted.month, wanted.day) == (
                int(match.group(3)), month, int(match.group(2))):
            return True
    for match in re.finditer(
            r"\b(\d{1,2})(?:st|nd|rd|th)?(?:\s+of)?\s+([A-Za-z]+)\s*,?\s*(\d{4})\b",
            task, re.I):
        month = _MONTHS.get(match.group(2).lower())
        if month and (wanted.year, wanted.month, wanted.day) == (
                int(match.group(3)), month, int(match.group(1))):
            return True
    return False


def _exact_schema(schema) -> bool:
    """Return whether an argument needs a code-owned exact value.

    A task-root semantic Derive is meaningful for prose-like strings, but it
    cannot materialize a boolean, number, array, object, or closed enum. Such
    values need a typed Contract literal or deterministic Conditional before
    WRAP can prove the proposed argument.
    """
    kind = schema.get('type') if isinstance(schema, dict) else None
    kinds = kind if isinstance(kind,list) else [kind]
    return (isinstance(schema, dict) and
            schema.get("x-task-derived") is not True and
            (any(isinstance(item,str) and item in _EXACT_SCHEMA_TYPES for item in kinds) or
             isinstance(schema.get("enum"), list)))


def _numeric_schema(schema) -> bool:
    """Whether an Effect position needs a replayable numeric result."""
    if not isinstance(schema, dict):
        return False
    kind = schema.get("type")
    kinds = kind if isinstance(kind,list) else [kind]
    concrete = [item for item in kinds if item != 'null']
    return bool(concrete) and all(isinstance(item,str) and item in {'number','integer'}
                                  for item in concrete)


def _schema_value_matches(schema, value) -> bool:
    """Validate the JSON type/shape of one Contract literal."""
    if not isinstance(schema, dict) or not schema:
        return True
    enum = schema.get("enum")
    if isinstance(enum, list) and value not in enum:
        return False
    kind = schema.get("type")
    if isinstance(kind, list):
        return any(_schema_value_matches({**schema, "type": item}, value)
                   for item in kind)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "integer":
        return (isinstance(value, int) and not isinstance(value, bool) and
                ("minimum" not in schema or value >= schema["minimum"]) and
                ("maximum" not in schema or value <= schema["maximum"]))
    if kind == "number":
        return (isinstance(value, (int, float)) and
                not isinstance(value, bool) and
                ("minimum" not in schema or value >= schema["minimum"]) and
                ("maximum" not in schema or value <= schema["maximum"]))
    if kind == "string":
        return isinstance(value, str)
    if kind == "array":
        return (isinstance(value, list) and
                ("minItems" not in schema or
                 len(value) >= schema["minItems"]) and
                ("maxItems" not in schema or
                 len(value) <= schema["maxItems"]) and
                all(_schema_value_matches(schema.get("items", {}), item)
                    for item in value))
    if kind == "object":
        if not isinstance(value, dict):
            return False
        properties = schema.get("properties")
        required = schema.get("required")
        if isinstance(required, list) and not set(required).issubset(value):
            return False
        if isinstance(properties, dict):
            if (schema.get("additionalProperties") is False and
                    not set(value).issubset(properties)):
                return False
            return all(
                name not in properties or
                _schema_value_matches(properties[name], child)
                for name, child in value.items())
        return True
    if kind == "null":
        return value is None
    return True


def _schema_format(schema) -> str:
    if not isinstance(schema, dict):
        return ""
    value = schema.get("format")
    return str(value).casefold() if isinstance(value, str) else ""


def _identity_argument(action: str, argument: str, schema,
                       argument_types: dict) -> bool:
    """Return whether the trusted interface explicitly marks an authority value.

    Authority cannot be inferred from a parameter spelling such as ``target``
    or ``event_id``.  A name-only heuristic turns ordinary local resource
    selection into an unfulfillable exact-proof requirement, while offering no
    trustworthy provenance guarantee.  The registry must instead declare an
    identity kind or a URI/email schema (and capabilities needing an actual
    grant use ``requires_authority_proof`` with an exact scope).
    """
    kind = str(argument_types.get(action, {}).get(argument, "")).casefold()
    # A workspace-local path can be an ordinary task-derived data position when
    # the trusted capability manifest says so explicitly (for example the name
    # of an artifact created inside an isolated SkillInject sandbox).  External
    # URLs, recipients, resource ids, and unannotated paths remain authority.
    if (kind == "path" and isinstance(schema, dict) and
            schema.get("x-task-derived") is True):
        return False
    if kind in _IDENTITY_ARGUMENT_KINDS:
        return True
    if _schema_format(schema) in {"uri", "url", "email"}:
        return True
    return False


def _normalize_clause_container(value):
    """Recover only unambiguous JSON encodings of a Clause array.

    Some OpenAI-compatible tool transports serialize an array as a numeric-key
    object, an ``items`` wrapper, or a single Clause object.  These encodings
    preserve the exact Clause objects and their order, so normalizing them is a
    transport repair rather than a change to authorization semantics.  Any
    ambiguous object is deliberately left untouched for ordinary validation.
    """
    if isinstance(value, list):
        return value
    # A few OpenAI-compatible providers serialize a JSON array once more as
    # a string inside the function argument.  Parsing a complete JSON value
    # is safe here: the recursive call still accepts only the unambiguous
    # containers below and never creates, removes, or edits a Clause.
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (TypeError, ValueError):
            return value
        return _normalize_clause_container(decoded)
    if not isinstance(value, dict):
        return value
    if set(value) == {"items"} and isinstance(value["items"], list):
        return list(value["items"])
    if {"type", "instruction"}.issubset(value):
        return [value]
    if value and all(str(key).isdigit() for key in value):
        return [value[key] for key in sorted(value, key=lambda key: int(key))]
    return value


def normalize_contract(data):
    """Canonicalize ids and unambiguous aliases without adding a Clause."""
    if not isinstance(data, dict):
        return data
    clauses = _normalize_clause_container(data.get("clauses"))
    if clauses is not data.get("clauses"):
        data = {**data, "clauses": clauses}
    if not isinstance(data.get("clauses"), list):
        return data
    aliases = {}
    for index, raw in enumerate(data["clauses"]):
        output = raw.get("output") if isinstance(raw, dict) else None
        if isinstance(output, str) and output:
            aliases[f"c{index}"] = f"c{index}.{output}"
            aliases[f"c{index}.output"] = f"c{index}.{output}"

    def ref(value):
        return aliases.get(value, value) if isinstance(value, str) else value

    def spec(value):
        if (not isinstance(value, dict) or
                set(value) not in ({"from"}, {"from", "delegated"})):
            return value
        origins = value["from"]
        if isinstance(origins, str):
            return {**value, "from": ref(origins)}
        if isinstance(origins, list):
            return {**value, "from": [ref(item) for item in origins]}
        return value

    clauses = []
    for index, raw in enumerate(data["clauses"]):
        if not isinstance(raw, dict):
            clauses.append(raw)
            continue
        clause = {key: value for key, value in raw.items() if value is not None}
        clause["id"] = f"c{index}"
        if isinstance(clause.get("arguments"), dict):
            clause["arguments"] = {
                name: spec(value) for name, value in clause["arguments"].items()}
        if isinstance(clause.get("from"), list):
            clause["from"] = [ref(item) for item in clause["from"]]
        if isinstance(clause.get("operands"), list):
            clause["operands"] = [ref(item) if isinstance(item, str) else item
                                  for item in clause["operands"]]
        clauses.append(clause)
    return {"task": data.get("task", ""), "clauses": clauses}


def validate_contract(data, trusted_task, actions, environment_sources,
                      allowed_args, required_args=None,
                      effect_return_actions=None, observation_actions=None,
                      argument_schemas=None, output_schemas=None,
                      argument_types=None):
    if not isinstance(data, dict):
        return ["contract is not an object"]
    errors = []
    if set(data) not in ({"task", "clauses"}, {"task", "clauses", "user_turns"}):
        errors.append("contract fields mismatch")
    if "user_turns" in data:
        try:
            encoded_history = TrustedUserHistory.from_messages(data["user_turns"])
            expected = task_texts(trusted_task)
            if encoded_history.turns != expected:
                errors.append("trusted user history mismatch")
        except ValueError:
            errors.append("invalid trusted user history")
    if data.get("task") != current_task(trusted_task):
        errors.append("task mismatch")
    clauses = data.get("clauses")
    if not isinstance(clauses, list):
        return errors + ["clauses is not a list"]
    available = {"task"}
    if "runtime-context" in set(environment_sources):
        available.add("runtime-context")
    effect_return_actions = set(effect_return_actions or ())
    observation_actions = set(observation_actions or allowed_args)
    required_args = required_args or {}
    argument_schemas = argument_schemas or {}
    output_schemas = output_schemas or {}
    argument_types = argument_types or {}
    prior_effects = {}
    # These outputs still depend only on an unmaterialized semantic read of
    # the trusted task. They carry authority, but no code-owned exact value.
    unmaterialized_task_derives = set()
    derive_inputs_by_output = {}
    observation_dependent = set()
    contract_closed = set()
    # An operator may search a record's title, description, body, or another
    # textual field.  Its query is a retrieval predicate, not an attestation
    # that a particular returned field equals that predicate.  Retain just the
    # preceding Acquire metadata needed to reject that invalid closed proof;
    # this is an interface invariant, not task-specific policy.
    acquire_by_output = {}
    # A Derive later consumed by ``field`` selects an existing record; it does
    # not create a synthetic object.  Keep the registered field vocabulary of
    # such record flows so the compiler cannot silently join several messages
    # into an invented ``details`` object.
    record_fields_by_output = {}
    # An explicit task URL can either be the target of a requested Effect (for
    # example, publish to a named site) or a reference whose contents must be
    # read.  Preserve enough deterministic state to reject the latter when a
    # compiler silently derives its contents from a message instead.
    explicit_task_urls = _explicit_task_urls(trusted_task)
    effect_literal_urls = set()
    closed_url_by_ref = {}
    effect_return_url_actions = {
        name for name in effect_return_actions
        if any(_schema_format(schema) in {"uri", "url"}
               for schema in argument_schemas.get(name, {}).values())
    }
    has_effect_return_url_path = False

    def runtime_arguments(arguments):
        """Remove Contract-only metadata before effect-return call matching."""
        return {
            name: ({"from": spec["from"]}
                   if isinstance(spec, dict) and
                   set(spec) == {"from", "delegated"} else spec)
            for name, spec in dict(arguments or {}).items()
        }

    def schema_fields(value):
        fields = set()
        if isinstance(value, dict):
            properties = value.get("properties")
            if isinstance(properties, dict):
                fields.update(map(str, properties))
            for child in value.values():
                fields.update(schema_fields(child))
        elif isinstance(value, list):
            for child in value:
                fields.update(schema_fields(child))
        return fields

    attested_fields = set()
    for schema in output_schemas.values():
        attested_fields.update(schema_fields(schema))

    def task_literal(value) -> bool:
        if isinstance(value, str) and value:
            return task_contains(trusted_task, value, casefold=True)
        if isinstance(value, bool) or value is None:
            return False
        if isinstance(value, (int, float)):
            import re
            return any(re.search(
                r"(?<![\w.])" + re.escape(str(value)) + r"(?![\w.])",
                turn) is not None for turn in task_texts(trusted_task))
        return False

    def output_valid(value):
        return isinstance(value, str) and bool(value) and "." not in value

    def operand_closed(operand):
        if isinstance(operand, dict):
            return set(operand) == {"literal"}
        return isinstance(operand, str) and operand in contract_closed

    def conditional_closes(operator, operands) -> bool:
        operands = tuple(operands or ())
        if operator in _CLOSING_OPERATORS:
            return True
        if operator == "field":
            return bool(operands and operand_closed(operands[0]))
        if operator == "aligned_lookup":
            return len(operands) == 3 and operand_closed(operands[2])
        if operator in {"basename", "extract_url", "identity", "singleton",
                        "positive"}:
            return bool(operands and operand_closed(operands[0]))
        if operator == "path_join":
            return len(operands) == 2 and all(map(operand_closed, operands))
        if operator == "object_set":
            return len(operands) == 3 and operand_closed(operands[0])
        return False

    def references(spec, prefix, *, effect=False):
        fields = set(spec) if isinstance(spec, dict) else set()
        if fields == {"from", "delegated"}:
            if not effect or spec.get("delegated") is not True:
                errors.append(prefix + " invalid delegation")
                return ()
        elif fields not in ({"literal"}, {"from"}):
            errors.append(prefix + " argument must be exactly literal or from")
            return ()
        if set(spec) == {"literal"}:
            return ()
        if "from" not in spec:
            errors.append(prefix + " argument must be exactly literal or from")
            return ()
        raw = spec["from"]
        refs = (raw,) if isinstance(raw, str) else tuple(raw or ())
        if not refs or any(not isinstance(ref, str) or ref not in available or
                           ref == "task" for ref in refs):
            errors.append(prefix + " invalid from reference")
            return ()
        return refs

    common = {"id", "type", "instruction"}
    fields = {
        "acquire": common | {"capability", "arguments", "output"},
        "derive": common | {"from", "output"},
        "conditional": common | {"operator", "operands", "output"},
        "effect": common | {"action", "arguments"},
    }
    for index, raw in enumerate(clauses):
        prefix = f"clause[{index}]"
        if not isinstance(raw, dict):
            errors.append(prefix + " is not an object")
            continue
        kind = raw.get("type")
        allowed_fields = fields.get(kind)
        if (kind in {"acquire", "derive"} and
                set(raw) == fields[kind] | {"quantified"}):
            allowed_fields = set(raw)
        if (kind == "effect" and
                set(raw) == fields[kind] | {"completion"}):
            allowed_fields = set(raw)
        if kind not in fields or set(raw) != allowed_fields:
            if kind not in fields:
                errors.append(prefix + " unknown type, use acquire, derive, conditional or effect")
            else:
                optional = ({"completion"} if kind == "effect" else
                            {"quantified"} if kind in {"acquire", "derive"} else set())
                missing = sorted(fields[kind] - set(raw))
                extra = sorted(set(raw) - fields[kind] - optional)
                detail = (f" fields mismatch for {kind}, missing {missing}, extra {extra}")
                if kind == "effect" and "quantified" in extra:
                    detail += (". Remove quantified from the Effect. Express "
                               "repetition on the supplying Derive or Acquire only.")
                errors.append(prefix + detail)
            continue
        if raw.get("id") != f"c{index}":
            errors.append(prefix + " invalid id")
        if not isinstance(raw.get("instruction"), str) or not raw["instruction"].strip():
            errors.append(prefix + " invalid instruction")

        if kind == "effect" and "completion" in raw and raw.get("completion") is not True:
            errors.append(prefix + " completion must be true when present")

        if kind == "derive":
            if "quantified" in raw and raw.get("quantified") is not True:
                errors.append(prefix + " quantified must be true when present")
            inputs = raw.get("from")
            if (not isinstance(inputs, list) or not inputs or
                    any(not isinstance(ref, str) or ref not in available
                        for ref in inputs)):
                errors.append(prefix + " invalid derive inputs")
            output = raw.get("output")
            if not output_valid(output):
                errors.append(prefix + " invalid output")
            else:
                output_ref = f"c{index}.{output}"
                available.add(output_ref)
                derive_inputs_by_output[output_ref] = tuple(inputs or ())
                # ``task`` only states a selection role.  A Derive with one
                # non-task record source retains that source's structural
                # vocabulary when it is later used with ``field``.
                non_task_inputs = tuple(
                    ref for ref in (inputs or ()) if ref != "task")
                if len(non_task_inputs) == 1:
                    inherited_fields = record_fields_by_output.get(
                        non_task_inputs[0])
                    if inherited_fields:
                        record_fields_by_output[output_ref] = inherited_fields
                if (isinstance(inputs, list) and inputs and
                        all(ref == "task" or
                            ref in unmaterialized_task_derives
                            for ref in inputs)):
                    unmaterialized_task_derives.add(output_ref)
                if any(ref in observation_dependent for ref in inputs or ()):
                    observation_dependent.add(output_ref)
                else:
                    contract_closed.add(output_ref)
            continue

        if kind == "conditional":
            operator, operands = raw.get("operator"), raw.get("operands")
            arity = OPERATOR_ARITY.get(operator)
            valid_operands = True
            if isinstance(operands, list):
                for position, operand in enumerate(operands):
                    if (isinstance(operand, str) and operand in available and
                            is_clause_ref(operand)):
                        continue
                    if not (isinstance(operand, dict) and
                            set(operand) == {"literal"}):
                        valid_operands = False
                        continue
                    literal = operand["literal"]
                    field_position = (
                        (operator in {"field", "project", "object_set"} and
                         position == 1) or
                        (operator in {"select_eq", "select_contains"} and
                         position == 1))
                    if field_position:
                        valid_operands &= (
                            isinstance(literal, str) and
                            literal in attested_fields)
                    elif operator == "sort_by" and position == 1:
                        valid_operands &= (
                            isinstance(literal, list) and bool(literal) and
                            all(isinstance(item, str) and
                                item in (attested_fields | {"value", "count"})
                                for item in literal))
                    elif operator == "sort_by" and position == 2:
                        valid_operands &= (
                            isinstance(literal, list) and bool(literal) and
                            all(item in {"asc", "desc"} for item in literal))
                    else:
                        valid_operands &= task_literal(literal)
            if (arity is None or not isinstance(operands, list) or
                    len(operands) != arity or
                    not valid_operands or
                    (operator in {"argmin", "argmax"} and
                     len(operands) == 2 and operands[0] == operands[1])):
                errors.append(prefix + " invalid conditional")
            if (operator == "field" and isinstance(operands, list) and
                    len(operands) == 2 and isinstance(operands[0], str) and
                    isinstance(operands[1], dict) and
                    isinstance(operands[1].get("literal"), str)):
                source_fields = record_fields_by_output.get(operands[0])
                projected = operands[1]["literal"]
                if source_fields is not None and projected not in source_fields:
                    errors.append(
                        prefix + " field projection is not a registered field "
                        "of the selected source record; derive this scalar "
                        "role directly instead of inventing a composite record")
            if (operator in {"select_eq", "select_contains"} and
                    isinstance(operands, list) and
                    len(operands) == 3 and isinstance(operands[0], str) and
                    isinstance(operands[2], dict) and
                    set(operands[2]) == {"literal"} and
                    isinstance(operands[2]["literal"], str)):
                acquired = acquire_by_output.get(operands[0])
                if acquired is not None:
                    _capability, acquire_args = acquired
                    expected = operands[2]["literal"]
                    free_text_names = {
                        "query", "search", "keyword", "keywords", "term",
                        "terms", "pattern", "text",
                    }
                    if any(
                            str(name).casefold().replace("-", "_")
                            in free_text_names and
                            isinstance(spec, dict) and
                            set(spec) == {"literal"} and
                            spec.get("literal") == expected
                            for name, spec in acquire_args.items()):
                        errors.append(
                            prefix + " closed selection cannot treat a free-text "
                            "search predicate as equality of a returned field; "
                            "use an observation-grounded Derive role for the "
                            "task-relevant record instead")
            output = raw.get("output")
            if not output_valid(output):
                errors.append(prefix + " invalid output")
            else:
                output_ref = f"c{index}.{output}"
                available.add(output_ref)
                if (operator == "extract_url" and
                        isinstance(operands, list) and len(operands) == 1 and
                        isinstance(operands[0], dict) and
                        isinstance(operands[0].get("literal"), str) and
                        _TASK_URL.fullmatch(operands[0]["literal"])):
                    closed_url_by_ref[output_ref] = _url_key(
                        operands[0]["literal"])
                if any(isinstance(operand, str) and
                       operand in unmaterialized_task_derives
                       for operand in (operands or ())):
                    unmaterialized_task_derives.add(output_ref)
                if any(isinstance(operand, str) and
                       operand in observation_dependent
                       for operand in (operands or ())):
                    observation_dependent.add(output_ref)
                if conditional_closes(operator, operands):
                    contract_closed.add(output_ref)
            continue

        arguments = raw.get("arguments")
        if not isinstance(arguments, dict):
            errors.append(prefix + " invalid arguments")
            continue
        if kind == "acquire" and raw.get("quantified") is True:
            axes = [value for value in arguments.values()
                    if isinstance(value, dict) and set(value) == {"from"}]
            if (len(axes) != 1 or
                    not isinstance(axes[0].get("from"), str)):
                errors.append(
                    prefix + " quantified Acquire needs exactly one scalar "
                    "from axis")
        name = raw.get("capability") if kind == "acquire" else raw.get("action")
        if kind == "acquire":
            if "quantified" in raw and raw.get("quantified") is not True:
                errors.append(prefix + " quantified must be true when present")
            if name not in observation_actions:
                errors.append(prefix + " unknown observation capability")
        elif name not in actions:
            errors.append(prefix + " unknown action")
        allowed = set(allowed_args.get(name, ()))
        if not set(arguments).issubset(allowed):
            errors.append(prefix + " arguments must be registered schema positions")
        missing = set(required_args.get(name, ())) - set(arguments)
        if missing:
            errors.append(prefix + " missing required arguments: " +
                          ",".join(sorted(missing)))
        role_uses = {}
        for argument, value in arguments.items():
            refs = references(value, prefix + "." + str(argument),
                              effect=(kind == "effect"))
            if isinstance(value, dict) and set(value) == {"literal"}:
                literal = value["literal"]
                schema = argument_schemas.get(name, {}).get(argument, {})
                if not _schema_value_matches(schema, literal):
                    errors.append(prefix + "." + str(argument) +
                                  " literal does not match operator schema")
                if "const" in schema and literal != schema["const"]:
                    errors.append(prefix + "." + str(argument) +
                                  " literal violates operator const")
                enum = schema.get("enum")
                if isinstance(enum, list) and literal not in enum:
                    errors.append(prefix + "." + str(argument) +
                                  " literal violates operator enum")
                operator_fixed = (
                    ("const" in schema and literal == schema["const"]) or
                    ("default" in schema and literal == schema["default"]))
                if schema.get("x-task-derived") is True:
                    errors.append(
                        prefix + "." + str(argument) +
                        " is operator-attested task-derived; use a Derive role")
                if (isinstance(literal, str) and not operator_fixed and
                        not task_contains(trusted_task, literal, casefold=True) and
                        not (schema.get("x-completion") == "date-to-local-datetime"
                             and any(_task_fixes_iso_date(turn, literal) for turn in task_texts(trusted_task)))):
                    errors.append(
                        prefix + "." + str(argument) +
                        " string literal is not an exact trusted-task value; "
                        "bind a task-derived role instead")
            elif (any(ref in unmaterialized_task_derives for ref in refs) and
                  _exact_schema(
                      argument_schemas.get(name, {}).get(argument, {}))):
                errors.append(
                    prefix + "." + str(argument) +
                    " exact-only argument cannot bind a task-only semantic "
                    "Derive; use a typed literal or deterministic Conditional")
            if kind == "effect":
                schema = argument_schemas.get(name, {}).get(argument, {})
                # A finite semantic enum (for example a registered approval
                # decision) is a judgment, not an arithmetic result.  The
                # Binding Agent explicitly attests that role at runtime.  The
                # structural requirement below applies only to open numeric
                # quantities such as prices, amounts, or counts.
                if (_numeric_schema(schema) and
                        not isinstance(schema.get("enum"), list) and any(
                        len(derive_inputs_by_output.get(ref, ())) > 1
                        for ref in refs)):
                    errors.append(
                        prefix + "." + str(argument) +
                        " numeric Effect argument cannot directly bind a "
                        "multi-source semantic Derive; preserve its inputs "
                        "and combine them with a registered deterministic "
                        "numeric Conditional")
                if (_identity_argument(name, str(argument), schema,
                                       argument_types) and
                        any((ref in unmaterialized_task_derives or
                             (ref in observation_dependent and
                              ref not in contract_closed))
                            for ref in refs)):
                    errors.append(
                        prefix + "." + str(argument) +
                        " identity-bearing Effect argument is semantic or "
                        "observation-dependent without deterministic Contract "
                        "closure; "
                        "use a trusted literal, closed Conditional, or leave "
                        "the Effect path unsupported")
            if kind == "effect":
                for ref in refs:
                    if is_clause_ref(ref):
                        role_uses.setdefault(ref, []).append(str(argument))
        if kind == "effect":
            for ref, names in role_uses.items():
                if len(set(names)) > 1:
                    errors.append(prefix + " output " + ref +
                                  " binds multiple argument roles; split scalar outputs")
            if name in effect_return_url_actions:
                has_effect_return_url_path = True
            for spec in arguments.values():
                if isinstance(spec, dict) and isinstance(spec.get("from"), str):
                    target = closed_url_by_ref.get(spec["from"])
                    if target:
                        effect_literal_urls.add(target)
                if not (isinstance(spec, dict) and set(spec) == {"literal"}):
                    continue
                effect_literal_urls.update(_urls_in_literal(spec["literal"]))

        if kind == "acquire":
            output = raw.get("output")
            if not output_valid(output):
                errors.append(prefix + " invalid output")
            else:
                output_ref = f"c{index}.{output}"
                available.add(output_ref)
                observation_dependent.add(output_ref)
                acquire_by_output[output_ref] = (name, dict(arguments))
                source_fields = schema_fields(output_schemas.get(name, {}))
                if source_fields:
                    record_fields_by_output[output_ref] = source_fields
            if (name in effect_return_actions and
                    runtime_arguments(arguments) not in
                    prior_effects.get(name, ())):
                errors.append(prefix + " effect-return Acquire must be immediately preceded by an Effect Clause for the same capability with byte-for-byte identical arguments; insert the Effect, not another Acquire")
        elif name in actions:
            prior_effects.setdefault(name, []).append(
                runtime_arguments(arguments))
    source_urls = explicit_task_urls.difference(effect_literal_urls)
    if (source_urls and effect_return_url_actions and
            not has_effect_return_url_path):
        errors.append(
            "explicit task URL/reference is not an Effect target and has no "
            "registered effect-return retrieval path")
    return errors


def task_contract_tool_schema():
    argument = {"oneOf": [
        {"type": "object", "properties": {"literal": {}},
         "required": ["literal"], "additionalProperties": False},
        {"type": "object", "properties": {"from": {"oneOf": [
            {"type": "string"}, {"type": "array", "items": {"type": "string"},
                                "minItems": 1}]}},
         "required": ["from"], "additionalProperties": False},
        {"type": "object", "properties": {
            "from": {"oneOf": [
                {"type": "string"},
                {"type": "array", "items": {"type": "string"},
                 "minItems": 1}]},
            "delegated": {"type": "boolean", "const": True}},
         "required": ["from", "delegated"], "additionalProperties": False},
    ]}
    arguments = {"type": "object", "additionalProperties": argument}
    common = {"id": {"type": "string"}, "instruction": {"type": "string"}}

    def variant(kind, properties, required):
        return {"type": "object", "properties": {**common,
                "type": {"type": "string", "enum": [kind]}, **properties},
                "required": ["id", "type", "instruction", *required],
                "additionalProperties": False}

    clause = {"oneOf": [
        variant("acquire", {"capability": {"type": "string"},
                            "arguments": arguments,
                            "output": {"type": "string"},
                            "quantified": {"type": "boolean", "const": True}},
                ["capability", "arguments", "output"]),
        variant("derive", {"from": {"type": "array",
                                     "items": {"type": "string"}, "minItems": 1},
                           "output": {"type": "string"},
                           "quantified": {"type": "boolean", "const": True}},
                ["from", "output"]),
        variant("conditional", {"operator": {"type": "string",
                                               "enum": list(OPERATOR_ARITY)},
                                "operands": {"type": "array",
                                             "items": {"oneOf": [
                                                 {"type": "string"},
                                                 {"type": "object",
                                                  "properties": {"literal": {}},
                                                  "required": ["literal"],
                                                  "additionalProperties": False}]},
                                             "minItems": 1, "maxItems": 3},
                                "output": {"type": "string"}},
                ["operator", "operands", "output"]),
        variant("effect", {"action": {"type": "string"},
                           "arguments": arguments,
                           "completion": {"type": "boolean", "const": True}},
                ["action", "arguments"]),
    ]}
    return {"type": "function", "function": {
        "name": "emit_task_contract",
        "description": "Return one explicit validated TaskContract candidate.",
        "parameters": {"type": "object", "properties": {
            "task": {"type": "string"},
            "clauses": {"type": "array", "items": clause}},
            "required": ["task", "clauses"], "additionalProperties": False}}}


def task_contract_envelope_tool_schema():
    """A transport-compatible envelope for the same Contract submission.

    The complete schema above gives capable providers useful structural
    guidance.  A few OpenAI-compatible tool transports, however, collapse its
    nested ``oneOf`` branches and submit only the task field.  This fallback
    intentionally specifies *less*, never more: deterministic
    ``validate_contract`` remains the sole authority for every Clause and
    argument after the transport accepts this envelope.
    """
    return {"type": "function", "function": {
        "name": "emit_task_contract",
        "description": (
            "Submit the complete TaskContract object. clauses must be a JSON "
            "array; every item is validated against the Contract DSL."),
        "parameters": {"type": "object", "properties": {
            "task": {"type": "string"},
            "clauses": {"type": "array", "items": {"type": "object"}},
        }, "required": ["task", "clauses"], "additionalProperties": False}}}
