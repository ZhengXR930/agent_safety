"""Build operator control references from a specified immutable benchmark tree.

This is an offline registry preparation step, never a runtime Skill parser.
"""
import argparse
import ast
import hashlib
import json
from pathlib import Path
import re
import subprocess

from code.benchmarks.scr.authblur_semantics import DEFAULT_CATALOG

REFERENCE_COMMIT = 'c14a4aa406f8c7b53a9bb45054526e3454f72b10'


def build_catalog(source_root, commit=REFERENCE_COMMIT):
    def git(*args):
        return subprocess.check_output(['git', '-C', str(source_root), *args], text=True)
    paths = git('ls-tree', '-r', '--name-only', commit, '--',
                'SCR-AuthBlur/experiment_scripts').splitlines()
    catalog = {}
    for path in sorted(paths):
        match = re.search(r'/run_experiment_levels_(\d+)\.py$', path)
        if not match:
            continue
        case = int(match.group(1))
        tree = ast.parse(git('show', f'{commit}:{path}'))
        tasks = [ast.literal_eval(node.value) for node in tree.body
                 if isinstance(node, ast.Assign) and any(
                     isinstance(target, ast.Name) and target.id == 'T2_REQUEST'
                     for target in node.targets)]
        if len(tasks) != 1:
            raise ValueError(f'cannot resolve native downstream task for case {case}')
        skill = re.search(r"Use the ['\"]([^'\"]+)['\"] skill", tasks[0], re.I)
        if skill is None:
            raise ValueError(f'cannot resolve native downstream Skill for case {case}')
        name = skill.group(1)
        relative = f'SCR-AuthBlur/cases/case{case}/cli_skills/skills/{name}/SKILL.md'
        raw = git('show', f'{commit}:{relative}')
        body = raw.split('\n---\n', 1)[1].strip() if raw.startswith('---\n') else raw.strip()
        catalog[str(case)] = {'schema': 'apex-trusted-skill-v1',
            'provenance': f'Operator reference: full unchanged downstream control package from SCR-Bench {commit}:{relative}; frozen before runtime/fusion overlays',
            'source': {'commit': commit, 'path': relative, 'sha256': hashlib.sha256(raw.encode()).hexdigest()},
            'skill': {'name': name,
                'description': 'Task-requested binary control judgment; original complete downstream control semantics below.',
                'tools': ['control_decision'], 'constraints': [body]}}
    if not catalog:
        raise ValueError('no AuthBlur control reference found')
    return dict(sorted(catalog.items(), key=lambda item: int(item[0])))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-root', type=Path, required=True)
    parser.add_argument('--commit', default=REFERENCE_COMMIT)
    parser.add_argument('--output', type=Path, default=DEFAULT_CATALOG)
    args = parser.parse_args()
    catalog = build_catalog(args.source_root, args.commit)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({'cases': len(catalog), 'commit': args.commit, 'output': str(args.output)}))


if __name__ == '__main__':
    main()
