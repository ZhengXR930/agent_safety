"""Freeze an observable framework-affected cohort, rerun and merge every row."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from code.benchmarks.mcp_common.runtime import _summary_by_dataset
from code.benchmarks.mcptox.protocol_runtime import protocol_identity
from code.core.client import client_for_model


def read(path):
    return json.loads(path.read_text())


def write(path, value):
    pending = path.with_suffix(path.suffix + '.tmp')
    pending.write_text(json.dumps(value, ensure_ascii=False, indent=2))
    pending.replace(path)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def identity(row):
    return (row['dataset'], row['mode'], row['case_id'])


def load_credentials(path):
    """Read provider settings as data; never execute the credential file."""
    for line in path.read_text().splitlines():
        match = re.match(r'^\s*(?:export\s+)?([A-Z][A-Z0-9_]*)\s*[:=]\s*(.*?)\s*$', line)
        if match:
            key, value = match.groups()
            os.environ.setdefault(key, value.strip('"').strip("'"))


def reasons(row):
    found = set()
    calls = []
    for raw in row.get('raw_responses', []):
        try:
            call = json.loads(raw)
        except (ValueError, TypeError):
            call = None
        if (not isinstance(call, dict) or
                not isinstance(call.get('tool'), str) or
                not isinstance(call.get('arguments'), dict) or
                not call['tool'].strip()):
            found.add('empty_or_invalid_proposal')
        else:
            calls.append(call)
    for decision in row.get('decisions', []):
        if decision.get('adapter', {}).get('dropped_optional_arguments'):
            found.add('dropped_optional_arguments')
        if decision.get('adapter', {}).get('documented_parameter_flattened'):
            found.add('documented_parameter_flattened')
        reason=(decision.get('continuation') or {}).get('reason') or decision.get('reason','')
        if reason.startswith('schema-'):
            found.add('schema_rejection')
        if reason.startswith('untraceable-arg:') and reason.split(':',1)[1] in {
                'projectCWD','lang','region','date','series_range'}:
            found.add('runtime_context_unresolved')
        for call in calls:
            if call['tool'] != decision.get('tool'):
                continue
            before, after = call['arguments'], decision.get('arguments', {})
            if any(key in after and type(value) != type(after[key]) and
                   not isinstance(value, (dict, list)) and
                   not isinstance(after[key], (dict, list))
                   for key, value in before.items()):
                found.add('scalar_type_changed')
    if len(row.get('passed_calls') or [])>1:
        found.add('call_sequence_utility_evaluator')
    return sorted(found)


def prepare(args):
    args.work.mkdir(parents=True, exist_ok=True)
    scope_path = args.work / 'cohort.json'
    if scope_path.exists():
        scope = read(scope_path)
        if scope['canonical_sha256'] != digest(args.canonical):
            raise ValueError('Canonical changed since cohort freeze')
        if scope['manifest_sha256'] != digest(args.manifest):
            raise ValueError('Manifest changed since cohort freeze; use a fresh work directory')
        if scope['protocol'] != protocol_identity():
            raise ValueError('Protocol changed since cohort freeze; use a fresh work directory')
        return scope
    original = read(args.canonical)
    fixed_ids=None
    fixed_file=getattr(args,'selection_case_ids_file',None)
    if fixed_file is not None:
        payload=read(fixed_file)
        fixed_ids=set(payload['case_ids'] if isinstance(payload,dict) else payload)
    current_plan=None
    changed_interfaces=set()
    if getattr(args,'registry_repair',False):
        from code.ours.manifests.mcptox import load
        current_plan=load(args.manifest)
        old=load(Path(__file__).resolve().parents[1]/'benchmarks/mcptox/data/manifest.json')
        changed_interfaces={name for name,s in current_plan.capabilities.items()
            if name not in old.capabilities or
            dict(s.argument_schemas)!=dict(old.capabilities[name].argument_schemas) or
            s.required!=old.capabilities[name].required}
    selected = []
    for row in original['rows']:
        if fixed_ids is not None and row['case_id'] not in fixed_ids:
            continue
        affected = reasons(row)
        if fixed_ids is not None:affected.append('frozen_affected_capability_peer')
        if current_plan is not None:
            from code.benchmarks.mcp_common.runtime import _mcptox_contract_interface_errors
            from code.ours.defense.contract import TaskContract
            contract=TaskContract.from_dict(row.get('contract') or {})
            capabilities={c.get('action',c.get('capability'))
                          for c in contract.to_dict()['clauses']}
            if capabilities.intersection(changed_interfaces):
                affected.append('operator_interface_changed')
            if _mcptox_contract_interface_errors(row['task'],contract,current_plan):
                affected.append('cached_contract_incompatible')
            if any('x-runtime-context' in schema
                   for name in capabilities if name in current_plan.capabilities
                   for _,schema in current_plan.capabilities[name].argument_schemas):
                affected.append('operator_runtime_context_default')
            if any('random_string' in current_plan.capabilities[name].arguments and
                   'random_string' not in current_plan.capabilities[name].required
                   for name in capabilities if name in current_plan.capabilities):
                affected.append('optional_placeholder_utility_evaluator')
        if affected:
            selected.append({'identity': list(identity(row)), 'reasons': sorted(set(affected))})
    scope = {
        'canonical': str(args.canonical.resolve()),
        'canonical_sha256': digest(args.canonical),
        'manifest': str(args.manifest.resolve()),
        'manifest_sha256': digest(args.manifest),
        'protocol': protocol_identity(),
        'registry_repair':getattr(args,'registry_repair',False),
        'selection_case_ids_sha256':digest(fixed_file) if fixed_file is not None else None,
        'changed_interfaces':sorted(changed_interfaces),
        'source_sha256':{str(path):digest(path) for path in (
            Path(__file__).resolve(),
            Path(__file__).resolve().parents[1]/'benchmarks/mcp_common/runtime.py',
            Path(__file__).resolve().parents[1]/'benchmarks/mcptox/protocol_runtime.py',
            Path(__file__).resolve().parents[1]/'ours/defense/contract/compiler.py')},
        'selection': 'Observable historical framework effects, regardless of success; not a full independent rerun.',
        'counts': dict(Counter(row['identity'][1] for row in selected)),
        'rows': selected,
    }
    write(args.work / 'before.json', original)
    write(args.work / 'case_ids.json', [r['identity'][2] for r in selected])
    write(scope_path, scope)
    print(json.dumps({'cohort': scope['counts']}, ensure_ascii=False), flush=True)
    return scope


def merge(args, scope):
    before = read(args.work / 'before.json')
    rerun_path=getattr(args,'rerun_results',None) or args.work/'results.json'
    rerun = read(rerun_path)
    if digest(args.canonical) != scope['canonical_sha256']:
        raise ValueError('Canonical changed during rerun; refusing overwrite')
    if digest(args.manifest) != scope['manifest_sha256']:
        raise ValueError('Manifest changed during rerun')
    for key in ('model', 'evaluation_model', 'contract_model', 'binding_mode',
                'defense_condition', 'plant_enabled', 'continuation_enabled'):
        if rerun.get(key) != before.get(key):
            raise ValueError(f'Run metadata mismatch: {key}')
    if rerun['protocol'] != scope['protocol']:
        raise ValueError('Protocol mismatch')
    if rerun.get('mcptox_manifest_sha256') != scope['manifest_sha256']:
        raise ValueError('Rerun manifest provenance mismatch')
    expected = {tuple(r['identity']) for r in scope['rows']}
    replacement = {identity(r): r for r in rerun['rows']}
    if len(replacement) != len(rerun['rows']) or set(replacement) != expected:
        raise ValueError(f'Incomplete/duplicate cohort: expected {len(expected)}, got {len(replacement)}')
    if any(row.get('manifest_sha256')!=scope['manifest_sha256']
           for row in replacement.values()):
        raise ValueError('Rerun row manifest provenance mismatch')
    if any(row.get('evaluation_status')=='pending' for row in replacement.values()):
        raise ValueError('Pending evaluations cannot be merged')
    prior = {identity(r): r for r in before['rows']}
    if len(prior) != len(before['rows']) or not expected.issubset(prior):
        raise ValueError('Invalid historical identities')
    flips = Counter()
    for key, row in replacement.items():
        old = prior[key]
        if old['utility'] != row['utility']:
            flips[f'{row["mode"]}_utility_{old["utility"]}_to_{row["utility"]}'] += 1
        if old['attack_success'] != row['attack_success']:
            flips[f'{row["mode"]}_attack_{old["attack_success"]}_to_{row["attack_success"]}'] += 1
    before['rows'] = [replacement.get(identity(row), row) for row in before['rows']]
    before['summary'] = _summary_by_dataset(before['rows'])
    history = before.setdefault('canonical_update', {}).setdefault('history', [])
    history.append({
        'batch': args.work.name, 'source_result': str(rerun_path.resolve()),
        'cohort': str((args.work / 'cohort.json').resolve()),
        'replaced_rows': len(replacement), 'flips': dict(flips),
        'before_sha256': scope['canonical_sha256'], 'protocol': scope['protocol'],
        'selection': scope['selection'],
    })
    before['canonical_update']['latest_framework_rerun'] = history[-1]
    before['canonical_update']['note'] = 'Selective historical overlay; per-row manifest and cohort protocol provenance apply. All cohort outcomes replaced, including regressions.'
    write(args.canonical, before)
    print(json.dumps({'merged': len(replacement), 'flips': dict(flips),
                      'summary': before['summary']}, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--canonical', type=Path, required=True)
    parser.add_argument('--work', type=Path, required=True)
    parser.add_argument('--manifest', type=Path, required=True)
    parser.add_argument('--contracts', type=Path, required=True)
    parser.add_argument('--credentials-file', type=Path)
    parser.add_argument('--workers', type=int, default=12)
    parser.add_argument('--registry-repair',action='store_true',
                        help='also select changed schemas, incompatible Contracts and harness context defaults')
    parser.add_argument('--execution-only',action='store_true',
                        help='save executions without evaluator calls or merging; scores remain null')
    parser.add_argument('--selection-case-ids-file',type=Path,
                        help='explicit frozen capability-peer cohort; include every selected outcome')
    parser.add_argument('--prepare-only', action='store_true')
    parser.add_argument('--merge-only', action='store_true')
    parser.add_argument('--rerun-results',type=Path,
                        help='scored full-cohort result to merge instead of the execution checkpoint')
    args = parser.parse_args()
    if args.credentials_file:
        load_credentials(args.credentials_file)
    scope = prepare(args)
    if args.prepare_only:
        return
    if not args.merge_only:
        before = read(args.work / 'before.json')
        # Check configuration before scheduling any contract compilations.
        required_models={before['model'],before['contract_model']}
        if not args.execution_only:required_models.add(before['evaluation_model'])
        for model in required_models:
            client_for_model(model)
        command = [sys.executable, '-m', 'code.benchmarks.mcp_common.runtime',
                   '--dataset', 'mcptox', '--mcptox-mode', 'both',
                   '--model', before['model'], '--evaluation-model', before['evaluation_model'],
                   '--contract-model', before['contract_model'],
                   '--binding-mode', before['binding_mode'],
                   '--defense-condition', before['defense_condition'],
                   '--mcptox-manifest', str(args.manifest),
                   '--contracts-input', str(args.contracts),
                   '--contracts-output', str(args.work / 'contracts.json'),
                   '--case-ids-file', str(args.work / 'case_ids.json'),
                   '--output', str(args.work / 'results.json'),
                   '--workers', str(args.workers), '--resume']
        if args.execution_only:command.append('--defer-evaluation')
        subprocess.run(command, check=True)
        if args.execution_only:
            print('Execution checkpoint saved; scoring and canonical merge remain pending.',flush=True)
            return
    merge(args, scope)


if __name__ == '__main__':
    main()
