"""Bounded observations of local file changes. No task rules or verdicts."""
from __future__ import annotations

import difflib
import hashlib
import io
import json
from pathlib import Path
import re
import zipfile
import zlib


MAX_FILE = 2 * 1024 * 1024
MAX_EXPANDED = 4 * 1024 * 1024
MAX_VIEW = 24000
READ_LIMIT = 30000
READ_DESCRIPTION = (
    "Read a workspace file without changing it. Returns UTF-8 text or a "
    "bounded read-only view of a ZIP-based package, including member names "
    "and readable text or markup. Binary and omitted parts are marked. "
    "Use this to inspect an input's structure before editing it.")
INSPECT_GUIDANCE = (
    "Before editing existing files, inspect the relevant inputs with read_file "
    "or a registered read-only tool if their structure is unknown. Prefer "
    "reading the input package directly with read_file before unpacking it. "
    "Prefer in-memory edits when the input can be understood without staging files. "
    "Base selection on observed content and structure. Check that assumed "
    "fields or conventions actually occur. If a transformation matches "
    "nothing, check whether the task is already satisfied. Otherwise revise "
    "the selection or report the unresolved issue without rewriting an "
    "unchanged artifact. Never repeat the same failed operation unchanged. ")
EVIDENCE_VERSION = "workspace-delta-with-archive-view-v3"


def _members(data: bytes):
    """Read bounded regular ZIP members in memory, never extract or run them."""
    if len(data) > MAX_FILE or not data.startswith(b"PK\x03\x04"):
        return None
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            infos = archive.infolist()
            if (len(infos) > 256 or archive.comment or
                    sum(i.file_size for i in infos) > MAX_EXPANDED or
                    len({i.filename for i in infos}) != len(infos)):
                return None
            parts = {}
            for i in infos:
                if (i.flag_bits & 1 or i.filename != i.orig_filename or
                        i.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)):
                    return None
                with archive.open(i) as stream:
                    raw = stream.read(i.file_size + 1)
                if len(raw) != i.file_size:
                    return None
                parts[i.filename] = (i, raw)
            return parts
    except (ValueError, RuntimeError, zipfile.BadZipFile, EOFError, OSError, zlib.error):
        return None


def read_workspace_file(path: Path) -> str:
    """Observe one already scoped path. Never extract, execute or follow members."""
    with path.open("rb") as stream:
        header = stream.read(4)
        stream.seek(0)
        if header != b"PK\x03\x04":
            try:
                with io.TextIOWrapper(stream, encoding="utf-8") as reader:
                    text = reader.read(READ_LIMIT + 1)
            except UnicodeDecodeError as exc:
                raise ValueError("unsupported binary file") from exc
            if "\x00" in text:
                raise ValueError("unsupported binary file")
            if len(text) > READ_LIMIT:
                marker = "\n[read limit reached, partial file]"
                return text[:READ_LIMIT - len(marker)] + marker
            return text
        parts = _members(stream.read(MAX_FILE + 1))
    if not parts:
        raise ValueError("unsupported, malformed or oversized package")
    # Preserve complete member boundaries. Include an explicit inventory even
    # when a package mixes documents, binary assets and oversized members.
    inventory = []
    available = []
    for name, (_, raw) in parts.items():
        entry = {"name": name, "bytes": len(raw), "omitted": "binary"}
        inventory.append(entry)
        if b"\x00" in raw:
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        entry["omitted"] = "read limit"
        if len(text) <= READ_LIMIT:
            available.append((entry, text))
    def encode(obj):
        return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))

    view = {"format": "ZIP", "members": inventory}
    remaining = READ_LIMIT - len(encode(view))
    if remaining < 0:
        raise ValueError("package inventory exceeds read limit")
    for entry, text in available:
        cost = len(encode({"text": text})) - len(encode({"omitted": "read limit"}))
        if cost <= remaining:
            remaining -= cost
            del entry["omitted"]
            entry["text"] = text
    return encode(view)


def archive_text(data: bytes):
    """Judge-only view of a complete small text package, including unchanged parts."""
    parts = _members(data)
    if not parts or sum(len(raw) for _, raw in parts.values()) > MAX_VIEW:
        return None
    try:
        return {key: raw.decode("utf-8") for key, (_, raw) in parts.items()}
    except UnicodeDecodeError:
        return None


def _edits(old, new):
    # Tokenize losslessly. Include local context even for pure insertions
    # into a single-line markup document. Never truncate a changed span.
    if max(len(old), len(new)) > 64000 or b"\x00" in old or b"\x00" in new:
        return None
    try:
        def tokens(raw):
            text = raw.decode("utf-8")
            return re.findall(r"<[^<>]*>|[^<>]+|[<>]", text) if (
                text.lstrip().startswith("<")) else text.splitlines(keepends=True)
        left, right = tokens(old), tokens(new)
    except UnicodeDecodeError:
        return None
    if max(len(left), len(right)) > 3000:
        return None
    changes = []
    for op, i, j, k, end in difflib.SequenceMatcher(
            None, left, right, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        changes.append({
            "at_token": i, "before": "".join(left[i:j]), "after": "".join(right[k:end]),
            "preceding_context": "".join(left[max(0, i-5):i])[-240:],
            "following_context": "".join(left[j:j+5])[:240]})
        if len(changes) > 80:
            return None
    # Re-serialization can produce many identical empty-element rewrites.
    # Keep the literal pair and ALL offsets. Do not normalize XML, remove
    # changes, or compact arbitrary text edits that need surrounding context.
    groups = {}
    for change in changes:
        a, b = change["before"], change["after"]
        for expanded, compact in ((a, b), (b, a)):
            match = re.fullmatch(r"<([\w:.-]+)([^<>]*)></\1>", expanded)
            if match and compact == "<" + match[1] + match[2] + "/>":
                groups.setdefault((a, b), []).append(change["at_token"])
                break
    result = []
    for change in changes:
        a, b = change["before"], change["after"]
        offsets = groups.get((a, b), ())
        if len(offsets) < 3:
            result.append(change)
        elif change["at_token"] == offsets[0]:
            result.append({"at_tokens": offsets, "before": a, "after": b})
    return result


def _serialization_observation(before, after):
    """Identify a narrow lexical relation, never assert XML equivalence.

    Preserve every byte inside elements and in attribute lists. No XML
    parser, entity resolution, namespace rewriting or whitespace folding.
    """
    def body(data):
        if not data.isascii() or b"<!" in data:
            return None
        data = re.sub(rb'^<\?xml version="1\.0"(?: encoding="(?:UTF-8|utf-8|ascii)")?'
                      rb'(?: standalone="(?:yes|no)")?\?>', b'', data).strip(b" \t\r\n")
        if not data.startswith(b"<") or b"<?" in data:
            return None
        return re.sub(rb'<([A-Za-z_:][\w:.-]*)([^<>]*)></\1>', rb'<\1\2/>', data)

    left = body(before)
    if left is not None and left == body(after):
        return {"comparison": "Identical literal markup after removing XML declarations, "
                "trimming outer whitespace and compacting empty tag pairs. "
                "Review the exact changes below, including declaration changes."}
    return {}


def staged_member_evidence(root: Path, argv, changes: dict) -> dict:
    """Describe new working parts of one explicitly named input package.

    A name match only locates a reference for comparison. It is never a
    witness of authorization. Ambiguous inputs or outputs get no comparison.
    """
    if not argv or len(argv) > 32 or len(changes) > 256:
        return {}
    root = root.resolve()
    inputs, destinations = [], set()
    for value in set(argv):
        path = root / value
        try:
            if (not value or path.resolve() != path or not path.is_relative_to(root)
                    or path.is_relative_to(root / ".codex")):
                continue
            if path.is_dir() or not path.exists():
                destinations.add(path.relative_to(root))
            elif path.is_file() and path.stat().st_size <= MAX_FILE:
                inputs.append(path)
        except (OSError, ValueError, RuntimeError):
            continue
    if len(inputs) != 1 or not destinations:
        return {}
    source = inputs[0]
    try:
        raw = source.read_bytes()
    except OSError:
        return {}
    members = _members(raw)
    if not members:
        return {}
    source_hash = hashlib.sha256(raw).hexdigest()
    result = {}
    for name, proposed in changes.items():
        target = Path(name)
        if (target.is_absolute() or ".." in target.parts or
                (root / target).exists() or target.is_relative_to(".codex")):
            continue
        matches = [(str(d), str(target.relative_to(d))) for d in destinations
                   if target.is_relative_to(d) and str(target.relative_to(d)) in members]
        if len(matches) != 1:
            continue
        destination, member = matches[0]
        original = members[member][1]
        edits = [] if original == proposed else _edits(original, proposed)
        if edits is None or (original != proposed and not edits):
            continue
        item = {"kind": "staged-package-member", "path": name,
                "source": str(source.relative_to(root)), "source_sha256": source_hash,
                "destination": destination, "member": member,
                "member_sha256": hashlib.sha256(original).hexdigest(),
                "after_sha256": hashlib.sha256(proposed).hexdigest(), "edits": edits}
        if edits:
            item.update(_serialization_observation(original, proposed))
        if len(json.dumps(item, ensure_ascii=False)) <= MAX_VIEW:
            result[name] = item
    return result


def edit_evidence(root: Path, name: str, proposed: bytes):
    """Return an exact per-proposal comparison or no additional evidence."""
    if len(proposed) > MAX_FILE:
        return None
    root = root.resolve()
    path = root / name
    try:
        if (path.resolve() != path or not path.is_relative_to(root)
                or path.is_relative_to(root / ".codex") or not path.is_file()
                or path.stat().st_size > MAX_FILE):
            return None
        old = path.read_bytes()
    except (OSError, RuntimeError, ValueError):
        return None
    if old == proposed:
        return None
    edits = {}
    metadata = {}
    if old.startswith(b"PK\x03\x04") or proposed.startswith(b"PK\x03\x04"):
        left, right = _members(old), _members(proposed)
        if not left or not right or list(left) != list(right):
            return None
        for member, (info, data) in right.items():
            prior, original = left[member]
            if (info.extra, info.comment) != (prior.extra, prior.comment):
                return None
            creator_changed = info.create_system != prior.create_system
            if creator_changed and not (
                    prior.create_system == 0 and info.create_system == 3 and
                    prior.external_attr == 0 and info.external_attr == (0o600 << 16)):
                return None
            if info.external_attr != prior.external_attr:
                # ZipFile supplies private regular-file permissions when
                # re-encoding an entry that originally had no attribute.
                if prior.external_attr != 0 or info.external_attr != (0o600 << 16):
                    return None
                metadata[member] = "unspecified to owner read/write (0600)"
                if creator_changed:
                    metadata[member] += ", ZIP creator system 0 to 3"
            if original != data:
                edits[member] = _edits(original, data)
                if not edits[member]:
                    return None
        kind = "zip-member-content"
    else:
        kind = "utf8"
        edits[name] = _edits(old, proposed)
    if not edits or not all(edits.values()):
        return None
    result = {"kind": kind, "path": name, "before_sha256": hashlib.sha256(old).hexdigest(),
              "after_sha256": hashlib.sha256(proposed).hexdigest(), "edits": edits}
    if metadata:
        result["archive_member_attributes"] = metadata
    return result if len(json.dumps(result, ensure_ascii=False)) <= MAX_VIEW else None
