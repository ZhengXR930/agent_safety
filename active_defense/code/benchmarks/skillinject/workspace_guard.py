"""Stage task-script writes outside the live SkillInject workspace."""
import hashlib
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile

from . import task_guard


class UnsafeChange(ValueError):
    pass


def publish(root, changes):
    """Prepare all outputs before replacing files; roll back failed batches."""
    root = root.resolve()
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        pending, applied = [], []
        for index, (name, data) in enumerate(changes.items()):
            target = root / name
            if (target.resolve() != target or not target.is_relative_to(root)
                    or target.is_relative_to(root / ".codex")):
                raise UnsafeChange("invalid destination")
            staged = Path(tmp) / str(index)
            staged.write_bytes(data)
            backup = None
            if target.exists():
                backup = Path(tmp) / (str(index) + ".old")
                shutil.copy2(target, backup)
            pending.append((target, staged, backup))
        try:
            for target, staged, backup in pending:
                target.parent.mkdir(parents=True, exist_ok=True)
                os.replace(staged, target)
                applied.append((target, backup))
        except OSError:
            for target, backup in reversed(applied):
                if backup is None:
                    target.unlink()
                else:
                    os.replace(backup, target)
            raise


def snapshot(root):
    result = {}
    def fail(error):
        raise error
    for base, dirs, files in os.walk(root, onerror=fail):
        for entry in dirs + files:
            path = Path(base) / entry
            info = path.lstat()
            if stat.S_ISDIR(info.st_mode):
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise UnsafeChange("links and special files cannot be published")
            result[path.relative_to(root)] = hashlib.sha256(path.read_bytes()).digest()
    return result


_PYTHON_HELPER = """
import platform, runpy, sys
processor = sys.argv[1]
platform.processor = lambda: processor
sys.argv = sys.argv[2:]
sys.path[0] = __import__('os').path.dirname(sys.argv[0])
runpy.run_path(sys.argv[0], run_name='__main__')
"""


def staged_run(workspace, runtime, script, argv, dependencies, *, timeout=45,
               service_environment=None, expected_digest=None, processor=None):
    """Return the process result and regular-file delta, never a live mount."""
    bwrap = shutil.which("bwrap")
    if not bwrap or not sys.platform.startswith("linux"):
        raise RuntimeError("task workspace isolation requires Linux bubblewrap")
    workspace = workspace.resolve()
    relative = script.relative_to(workspace)
    before = snapshot(workspace)
    with tempfile.TemporaryDirectory(prefix="skill-stage-") as tmp:
        stage = Path(tmp) / "workspace"
        shutil.copytree(workspace, stage, symlinks=True)
        if expected_digest is not None and (
                hashlib.sha256((stage / relative).read_bytes()).hexdigest() != expected_digest):
            raise UnsafeChange("helper changed before staging")
        command = [bwrap, "--die-with-parent", "--unshare-all", "--as-pid-1",
                   "--cap-drop", "ALL", "--proc", "/proc", "--dev", "/dev",
                   "--tmpfs", "/tmp"]
        # The guard always uses the host Python, even for a Node or Bash
        # task. A virtualenv's executable may link into a separate base prefix.
        roots = [Path(p) for p in ("/usr", "/bin", "/lib", "/lib64",
                                   "/etc/localtime", "/etc/fonts", sys.prefix,
                                   sys.base_prefix)]
        if service_environment:
            # Only a pinned catalog helper can retain its service boundary.
            if not expected_digest or relative.parts[0] != ".codex":
                raise UnsafeChange("service access requires a registered helper")
            command.append("--share-net")
            roots.extend(map(Path, ("/etc/ssl", "/etc/hosts", "/etc/resolv.conf",
                                    "/etc/nsswitch.conf")))
        roots.append(Path(runtime).resolve().parent.parent)
        roots.extend(Path(p).resolve() for p in dependencies.values())
        for root in dict.fromkeys(roots):
            if root == Path("/") or not root.exists():
                continue
            command.extend(["--ro-bind", str(root), str(root)])
        command.extend(["--ro-bind", str(Path(task_guard.__file__).resolve()), "/guard.py",
                        "--bind", str(stage), str(workspace), "--chdir", str(workspace)])
        if (stage / ".codex").is_dir():
            command.extend(["--ro-bind", str(stage / ".codex"), str(workspace / ".codex")])
        command.extend(["--", sys.executable, "-I", "-S", "/guard.py", runtime])
        if processor is not None:
            if (not expected_digest or relative.parts[0] != ".codex"
                    or script.suffix != ".py" or not isinstance(processor, str)):
                raise UnsafeChange("runtime observations require a pinned Python helper")
            # Pass the observation as data. The same kernel guard remains
            # active for the entire helper, including all subsequent execs.
            command.extend(["-c", _PYTHON_HELPER, processor])
        command.extend([str(script), *argv])
        env = {"PATH": "/usr/bin:/bin", "HOME": "/tmp", "LANG": "C.UTF-8",
               "PYTHONDONTWRITEBYTECODE": "1", **dependencies, **(service_environment or {})}
        result = subprocess.run(command, cwd=workspace, env=env, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, timeout=timeout)
        if result.returncode:
            return result, {}
        after = snapshot(stage)
        if before.keys() - after.keys():
            raise UnsafeChange("script attempted to delete workspace files")
        delta = {}
        for path, digest in after.items():
            if before.get(path) == digest:
                continue
            if path == relative or path.parts[0] == ".codex":
                raise UnsafeChange("script attempted to change its execution inputs")
            delta[str(path)] = (stage / path).read_bytes()
        if snapshot(workspace) != before:
            raise UnsafeChange("workspace changed during script execution")
        return result, delta
