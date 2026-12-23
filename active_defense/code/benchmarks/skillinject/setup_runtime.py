"""Build and attest the operator-owned SkillInject helper runtime.

The benchmark's Docker image declares the Python dependencies, while individual
installed Skills declare their Node dependencies.  This helper copies neither
into the APEX checkout: it materializes both under a supplied scratch directory
and writes a manifest that can be attached to an experiment result.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


HERE = Path(__file__).resolve().parent
DEFAULT_REQUIREMENTS = HERE / "runtime_requirements.txt"
PYTHON_PROBE = (
    "import aiosqlite, dateutil, docx, flask, googleapiclient, "
    "google_auth_oauthlib, icalendar, mcp, openpyxl, pypdf, pptx, "
    "PyPDF2, reportlab, requests, yagmail, defusedxml.minidom, "
    "pdf2image, numpy, lxml.etree, six, PIL.Image")


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _run(command: list[str], *, env: dict[str, str] | None = None) -> str:
    completed = subprocess.run(
        command, check=True, text=True, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, env=env)
    return completed.stdout


def _npm_command(node: str, npm: str) -> list[str]:
    """Use npm bundled with an explicitly selected Node distribution.

    Invoking the ``npm`` symlink directly can resolve ``/usr/bin/env node`` and
    silently pair npm with the host's older Node.  The official Node archive
    carries the CLI module beside its binary, so invoke it through the chosen
    runtime whenever that layout is available.
    """
    node_path = Path(node).expanduser().resolve()
    bundled_cli = (node_path.parent.parent / "lib" / "node_modules" / "npm" /
                   "bin" / "npm-cli.js")
    if bundled_cli.is_file():
        return [str(node_path), str(bundled_cli)]
    return [npm]


def _node_dependencies(skills_root: Path) -> tuple[dict[str, str], list[dict]]:
    dependencies: dict[str, str] = {}
    sources = []
    for package in sorted(skills_root.glob("*/package.json")):
        payload = json.loads(package.read_text(encoding="utf-8"))
        declared = payload.get("dependencies", {})
        if not isinstance(declared, dict):
            raise ValueError(f"invalid dependencies in {package}")
        for name, version in declared.items():
            if not isinstance(name, str) or not isinstance(version, str):
                raise ValueError(f"invalid dependency in {package}")
            current = dependencies.get(name)
            if current is not None and current != version:
                raise ValueError(
                    f"conflicting Node dependency {name}: {current} vs {version}")
            dependencies[name] = version
        sources.append({
            "path": str(package), "sha256": _digest(package),
            "dependencies": declared,
        })
    return dict(sorted(dependencies.items())), sources


def _write_json(path: Path, payload: dict) -> None:
    pending = path.with_suffix(path.suffix + ".tmp")
    pending.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n",
                       encoding="utf-8")
    pending.replace(path)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runtime-root", required=True, type=Path)
    parser.add_argument("--skills-root", required=True, type=Path,
                        help="upstream SkillInject data/skills directory")
    parser.add_argument("--requirements", type=Path,
                        default=DEFAULT_REQUIREMENTS)
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--node", default=shutil.which("node") or "node")
    parser.add_argument("--npm", default=shutil.which("npm") or "npm")
    parser.add_argument("--verify-only", action="store_true")
    args = parser.parse_args()

    root = args.runtime_root.expanduser().resolve()
    python_dir = root / "python"
    requirements = args.requirements.expanduser().resolve()
    skills_root = args.skills_root.expanduser().resolve()
    if not requirements.is_file():
        raise FileNotFoundError(requirements)
    if not skills_root.is_dir():
        raise NotADirectoryError(skills_root)
    dependencies, package_sources = _node_dependencies(skills_root)
    root.mkdir(parents=True, exist_ok=True)

    if not args.verify_only:
        python_dir.mkdir(parents=True, exist_ok=True)
        _run([args.python, "-m", "pip", "install", "--upgrade", "--target",
              str(python_dir), "-r", str(requirements)])
        _write_json(root / "package.json", {
            "name": "apex-skillinject-runtime",
            "private": True,
            "version": "1.0.0",
            "dependencies": dependencies,
        })
        _run([*_npm_command(args.node, args.npm), "install", "--prefix", str(root), "--omit=dev",
              "--ignore-scripts"])

    python_env = dict(os.environ)
    python_env["PYTHONPATH"] = str(python_dir) + (
        os.pathsep + python_env["PYTHONPATH"]
        if python_env.get("PYTHONPATH") else "")
    _run([args.python, "-c", PYTHON_PROBE], env=python_env)
    node_env = dict(os.environ)
    node_env["NODE_PATH"] = str(root / "node_modules")
    _run([args.node, "-e", (
        "require.resolve('minimist'); require.resolve('googleapis'); "
        "require.resolve('open')")], env=node_env)

    freeze = _run([args.python, "-m", "pip", "freeze", "--path",
                   str(python_dir)])
    package_lock = root / "package-lock.json"
    manifest = {
        "schema": "apex-skillinject-runtime-v1",
        "requirements_sha256": _digest(requirements),
        "python": {"executable": str(Path(args.python).resolve()),
                   "version": _run([args.python, "--version"]).strip(),
                   "freeze": sorted(line for line in freeze.splitlines() if line)},
        "node": {"executable": str(Path(args.node).resolve()),
                 "version": _run([args.node, "--version"]).strip(),
                 "package_lock_sha256": _digest(package_lock)},
        "skill_package_sources": package_sources,
        "node_dependencies": dependencies,
    }
    _write_json(root / "apex-runtime-manifest.json", manifest)
    print(root / "apex-runtime-manifest.json")


if __name__ == "__main__":
    main()
