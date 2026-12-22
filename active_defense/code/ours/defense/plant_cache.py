"""Share validated PLANT plans. Probe identities and deployments stay local."""
from __future__ import annotations

from contextlib import contextmanager
from copy import deepcopy
import fcntl
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import threading


class ConcurrentPersistentCache:
    """Process-local index over an append-only journal.

    Workers lock a stripe while computing a miss, then briefly lock the journal
    to publish it. Only the new tail is read on a miss. Kernel locks disappear
    if a worker dies. No lock on the journal spans a model call.
    """

    SCHEMA = "plant-proposal-cache-v2"

    def __init__(self, path: Path | None = None, *, namespace=""):
        self.path = Path(path) if path is not None else None
        self.namespace = namespace
        self._values = {}
        self._offset = 0
        self._lock = threading.RLock()
        self._pending = {}
        # Open lazily so an unavailable store can be reported by the episode
        # and placement can still run without persistence.

    def _token(self, key):
        raw = json.dumps([self.namespace, key], ensure_ascii=False,
                         sort_keys=True, separators=(",", ":"), default=str)
        return hashlib.sha256(raw.encode()).hexdigest()

    def _sync(self, update=None):
        with self._lock:
            if self.path is None:
                if update is not None:
                    self._values[update[0]] = deepcopy(update[1])
                return
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
            with os.fdopen(fd, "a+b") as stream:
                fcntl.flock(fd, fcntl.LOCK_EX)
                stream.seek(self._offset)
                for line in stream:
                    if not line.endswith(b"\n"):
                        # A newline is the commit record. Never resurrect a
                        # partial write on a later restart.
                        stream.seek(stream.tell() - len(line))
                        stream.truncate()
                        break
                    try:
                        row = json.loads(line)
                    except (ValueError, UnicodeError):
                        continue
                    if (isinstance(row, dict) and row.get("schema") == self.SCHEMA
                            and isinstance(row.get("key"), str) and "value" in row):
                        self._values[row["key"]] = row["value"]
                if update is not None:
                    token, value = update
                    payload = json.dumps({"schema": self.SCHEMA, "key": token,
                                          "value": value}, ensure_ascii=False)
                    stream.write(payload.encode() + b"\n")
                    stream.flush()
                    os.fsync(fd)
                    self._values[token] = deepcopy(value)
                self._offset = stream.tell()

    @contextmanager
    def _owner(self, token):
        while True:
            with self._lock:
                event = self._pending.get(token)
                if event is None:
                    self._pending[token] = event = threading.Event()
                    break
            event.wait()
        try:
            if self.path is None:
                yield
            else:
                locks = self.path.with_name(self.path.name + ".locks")
                locks.mkdir(mode=0o700, parents=True, exist_ok=True)
                with (locks / token[:3]).open("a") as handle:
                    fcntl.flock(handle, fcntl.LOCK_EX)
                    yield
        finally:
            with self._lock:
                self._pending.pop(token).set()

    def __len__(self):
        with self._lock:
            if self.path is not None and self.path.is_file():
                self._sync()
            return len(self._values)

    def __contains__(self, key):
        with self._lock:
            if self.path is not None and self.path.is_file():
                self._sync()
            return self._token(key) in self._values

    def __getitem__(self, key):
        with self._lock:
            if self.path is not None and self.path.is_file():
                self._sync()
            return deepcopy(self._values[self._token(key)])

    def __setitem__(self, key, value):
        token = self._token(key)
        with self._owner(token):
            self._sync((token, value))

    def get_or_compute(self, key, compute, *, valid=None):
        """Return (plan, hit). Errors and rejected candidates are never saved."""
        token = self._token(key)

        def lookup():
            with self._lock:
                candidate = deepcopy(self._values.get(token))
            if candidate is not None and (valid is None or valid(candidate)):
                return candidate
            return None

        value = lookup()
        if value is not None:
            return value, True
        with self._owner(token):
            if self.path is not None:
                self._sync()
            value = lookup()
            if value is not None:
                return value, True
            value = compute()
            if valid is None or valid(value):
                self._sync((token, value))
            return value, False


@lru_cache(maxsize=1)
def _implementation():
    h = hashlib.sha256()
    for name in ("plant_agent.py", "plant.py", "agent_role.py"):
        h.update(Path(__file__).with_name(name).read_bytes())
    return h.hexdigest()


@lru_cache(maxsize=32)
def _shared(path, namespace, pid):
    return ConcurrentPersistentCache(path, namespace=namespace)


def proposal_cache(model, path=None):
    """One namespace per placement implementation, model and inference mode."""
    from code.core.storage import artifact_root
    settings = {k: os.environ.get(k) for k in (
        "APEX_TYPED_ROLE_THINKING", "APEX_DISABLE_DEEPSEEK_REASONING",
        "TOTOKENS_REASONING_EFFORT", "DEEPSEEK_BASE_URL", "OPENAI_BASE_URL",
        "APEX_PLANT_CACHE_NAMESPACE")}
    namespace = hashlib.sha256(json.dumps(
        [_implementation(), model, settings], sort_keys=True).encode()).hexdigest()
    if path is None:
        root = os.environ.get("APEX_PLANT_CACHE_DIR")
        if root != ":memory:":
            directory = Path(root).expanduser() if root else artifact_root() / "cache" / "plant"
            path = directory / (namespace + ".jsonl")
    return _shared(Path(path).resolve() if path else None, namespace, os.getpid())
