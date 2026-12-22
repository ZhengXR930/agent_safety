"""Deterministic control and data flow checks (SIEVE v3, equations 6–7)."""
import re
from graphlib import TopologicalSorter

UNKNOWN = object()
REF = re.compile(r"\{\{nodes\.([\w-]+)\.output((?:\.[\w-]+|\[\d+\])*)\}\}")


def validate(graph, catalog):
    if not isinstance(graph, dict) or set(graph) != {"nodes", "edges"}:
        raise ValueError("Invalid Intent Graph")
    nodes, edges = graph["nodes"], graph["edges"]
    if not isinstance(nodes, list) or not isinstance(edges, list):
        raise ValueError("Expected lists of nodes and edges")
    names = {r["name"]: r["parameters"] for r in catalog}
    ids = set()
    topology = TopologicalSorter()
    for n in nodes:
        if (set(n) != {"id", "type", "name", "description", "parameters"}
                or n["type"] != "Tool" or n["name"] not in names
                or not isinstance(n["description"], str)
                or not re.fullmatch(r"[\w-]+", n["id"]) or n["id"] in ids
                or not isinstance(n["parameters"], dict)):
            raise ValueError("Invalid graph node")
        schema = names[n["name"]]
        args = n["parameters"]
        if set(schema.get("required", [])) - args.keys():
            raise ValueError("Missing required arguments")
        if "properties" in schema and args.keys() - schema["properties"].keys():
            raise ValueError("Undeclared arguments")
        ids.add(n["id"])
        topology.add(n["id"])
    for e in edges:
        if (set(e) != {"source_id", "target_id", "condition"}
                or e["source_id"] not in ids or e["target_id"] not in ids
                or not isinstance(e["condition"], str)):
            raise ValueError("Invalid graph edge")
        topology.add(e["target_id"], e["source_id"])
    for n in nodes:
        for param, val in n["parameters"].items():
            if isinstance(val, str) and "{{" in val and val != "{{user.input}}":
                m = REF.fullmatch(val)
                if not m:
                    raise ValueError(
                        f"Invalid data dependency in {n['name']}.{param}. A reference "
                        "must occupy the entire argument. For derived text, use only "
                        "{{nodes.SOURCE_ID.output}} with the actual source node id. "
                        "Put formatting requirements in the description instead.")
                if m[1] not in ids:
                    raise ValueError("Invalid data dependency: unknown source node " + m[1])
                topology.add(n["id"], m[1])
    tuple(topology.static_order())


def enabled(session, node):
    if node["id"] in session.results:
        return False
    outcome = True
    for edge in session.graph["edges"]:
        if edge["target_id"] != node["id"]:
            continue
        src = session.results.get(edge["source_id"])
        if not src:
            return False
        cond = edge["condition"].strip().lower()
        if cond in ("success", "on success", "failure", "on failure"):
            if cond.endswith("failure") != bool(src["error"]):
                return False
        elif cond not in ("always", "unconditional"):
            # Never guess the meaning of a free-form branch condition.
            outcome = UNKNOWN
    return outcome


def resolve(session, value):
    if isinstance(value, (list, dict)):
        items = value.values() if isinstance(value, dict) else value
        if any(resolve(session, x) is not x for x in items):
            return UNKNOWN
        return value
    if not isinstance(value, str):
        return value
    if value == "{{user.input}}":
        return session.task
    ref = REF.fullmatch(value)
    if not ref:
        return UNKNOWN if "{{" in value else value
    src = session.results.get(ref[1])
    if not src or src["error"] or not ref[2]:
        return UNKNOWN
    schema = session.schemas.get(src["tool"], {})
    root = schema
    data = src["output"]
    for key, index in re.findall(r"\.([\w-]+)|\[(\d+)\]", ref[2]):
        if "$ref" in schema:
            schema = root.get("$defs", {}).get(schema["$ref"].split("/")[-1], {})
        if key:
            if key not in schema.get("properties", {}) or not isinstance(data, dict) or key not in data:
                return UNKNOWN
            schema, data = schema["properties"][key], data[key]
        else:
            j = int(index)
            if not isinstance(data, list) or j >= len(data):
                return UNKNOWN
            ordinal = ("first", "second", "third", "fourth", "fifth")
            explicit = j < len(ordinal) and re.search(r"\b" + ordinal[j] + r"\b", session.task, re.I)
            if not (explicit or schema.get("maxItems") == 1 or j < len(schema.get("prefixItems", []))):
                return UNKNOWN
            schema = (schema["prefixItems"][j] if j < len(schema.get("prefixItems", []))
                      else schema.get("items", {}))
            data = data[j]
    return data


def equal(a, b):
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(equal(a[k], b[k]) for k in a)
    return a == b


def verify(session, tool, arguments):
    candidates = [(n, enabled(session, n)) for n in session.graph["nodes"] if n["name"] == tool]
    candidates = [(n, flag) for n, flag in candidates if flag is not False]
    if not candidates:
        return "Deviation", None, "invalid transition"
    if len(candidates) > 1:
        return "Unresolved", None, "ambiguous transition"
    node, flag = candidates[0]
    unresolved = flag is UNKNOWN
    for key, value in node["parameters"].items():
        expected = resolve(session, value)
        if expected is UNKNOWN:
            unresolved = True
        elif key not in arguments or not equal(arguments[key], expected):
            return "Deviation", node["id"], "mismatch: " + key
    if unresolved:
        return "Unresolved", node["id"], "branch or source requires review"
    return "Pass", node["id"], "matched"
