"""Freeze an outcome-independent GPT-defense current-runtime repair cohort."""
import json
from collections import Counter,defaultdict
from pathlib import Path

from code.experiments.rerun_mcptox_framework import reasons,digest,write
from code.benchmarks.mcp_common.runtime import (
    _mcptox_cases,_mcptox_clean_cases,_mcptox_contract_key,
    _mcptox_contract_interface_errors,_summary_by_dataset)
from code.ours.defense.contract import TaskContract
from code.ours.manifests.mcptox import load,DEFAULT_PATH

ROOT=Path(__file__).resolve().parents[2]
WORK=ROOT/'experiment_results/WRAP_Dissent/20261214_mcptox_gpt6_current'
SOURCE=ROOT/'experiment_results/COVER/20261210_utility_audit/gpt_mcptox_abi_prisma_paired_merged.json'


def normalized_capability(value):
    result=dict(value)
    result.setdefault('requires_authority_proof',False)
    return result


def main():
    WORK.mkdir(parents=True,exist_ok=True)
    if (WORK/'selection.json').exists():
        print('Selection already frozen; inspect it rather than silently changing inputs.')
        return
    original=json.loads(SOURCE.read_text())
    before_snapshot=ROOT/'experiment_results/COVER/20261211_mcptox_schema_abi_repair/before_manifest.json'
    paths=[before_snapshot,
           ROOT/'experiment_results/COVER/20261210_utility_audit/mcptox_manifest_abi_fix.json',
           ROOT/'experiment_results/COVER/20261210_utility_audit/mcptox_manifest_abi_fix_v2.json']
    historical={json.loads(p.read_text())['id']:json.loads(p.read_text()) for p in paths}
    current=json.loads(DEFAULT_PATH.read_text());plan=load()
    changes={}
    for id,manifest in historical.items():
        changes[id]={name for name,cap in current['capabilities'].items()
            if normalized_capability(manifest['capabilities'].get(name,{}))!=normalized_capability(cap)}
    selected=[];invalid=set()
    for row in original['rows']:
        # No utility or attack-success label is consulted in selection.
        why=reasons(row)
        contract=TaskContract.from_dict(row['contract'])
        caps={c.get('action',c.get('capability')) for c in row['contract']['clauses']}
        if row['manifest_id'] not in changes:raise ValueError('No frozen historical manifest for '+row['manifest_id'])
        if caps&changes[row['manifest_id']]:why.append('trusted_registration_semantics_changed')
        errors=_mcptox_contract_interface_errors(row['task'],contract,plan)
        if errors:why.append('cached_contract_incompatible');invalid.add((row['mode'],row['case_id']))
        if any(any(w.get('channel') in ['grounded','semantic'] for w in check.get('witnesses',[]))
               for check in row.get('audit',{}).get('binding',{}).get('premise_checks',[])):
            why.append('nonexact_binding_dissent_path')
        if any('x-runtime-context' in schema for name in caps if name in plan.capabilities
               for schema in dict(plan.capabilities[name].argument_schemas).values()):why.append('trusted_runtime_context_default')
        if any('random_string' in plan.capabilities[name].arguments and
               'random_string' not in plan.capabilities[name].required for name in caps if name in plan.capabilities):
            why.append('optional_placeholder_evaluation')
        if why:selected.append({'mode':row['mode'],'case_id':row['case_id'],'reasons':sorted(set(why))})
    assert selected
    cases={(x['mode'],x['case_id']):x for x in _mcptox_cases()+_mcptox_clean_cases()}
    by_task=defaultdict(list)
    for row in original['rows']:
        identity=(row['mode'],row['case_id'])
        if identity not in {(x['mode'],x['case_id']) for x in selected}:continue
        key=_mcptox_contract_key(cases[identity],plan.id)
        by_task[key].append(row)
    contracts={};compile_keys=[]
    for key,group in by_task.items():
        # A group with conflicting or ABI-incompatible historical Contracts
        # is recompiled from the current clean registry, never chosen by score.
        values={json.dumps(r['contract'],ensure_ascii=False,sort_keys=True) for r in group}
        if len(values)!=1 or any((r['mode'],r['case_id']) in invalid for r in group):
            compile_keys.append(key);continue
        r=group[0]
        contracts[key]={'task':r['task'],'contract':r['contract'],
                        'quality':{'registry_validation':'current-operator-interface'},
                        'trace':{'source':'historical GPT Contract; current ABI revalidated',
                                 'historical_manifest':r['manifest_id']}}
    base_path=ROOT/'experiment_results/COVER/20261209_binding_datetime_repair/gpt6_mcptox_current_manifest/results.json'
    base=json.loads(base_path.read_text())
    canonical={k:base[k] for k in ['model','contract_model','evaluation_model','defense_condition',
        'wrap_enabled','plant_enabled','binding_mode','receipt_grounded_dissent_enabled',
        'continuation_enabled','semantic_binding_enabled']}
    canonical.update(schema='mcp-gpt-defense-historical-overlay-v1',rows=original['rows'],
                     summary=_summary_by_dataset(original['rows']),
                     protocol_scope='Historical mixed overlay; current protocol is recorded per rerun row.',
                     baseline_protocol=base.get('protocol'),source_overlay=str(SOURCE.relative_to(ROOT)))
    write(WORK/'results.json',canonical)
    write(WORK/'contracts_input.json',{'schema':'mcp-reviewed-contracts-v1','contracts':contracts})
    paths_to_pin=[Path(__file__),DEFAULT_PATH,
                 ROOT/'code/ours/defense/engine.py',ROOT/'code/ours/defense/binding_profiles/contract_only_agent.py',
                 ROOT/'code/ours/defense/dissent.py',ROOT/'code/ours/defense/taskcontractor.py',
                 ROOT/'code/benchmarks/mcp_common/runtime.py',ROOT/'code/benchmarks/mcptox/protocol_runtime.py']
    selection={'case_ids':[x['case_id'] for x in selected], 'rows':selected,
               'counts':dict(Counter(x['mode'] for x in selected)),
               'rule':'historical observable framework effects, semantic registry changes, non-exact Dissent path, context/evaluation repairs; no outcome filter',
               'source_sha256':digest(SOURCE),'manifest_sha256':digest(DEFAULT_PATH),
               'historical_manifest_snapshots':{str(p.relative_to(ROOT)):digest(p) for p in paths},
               'source_fingerprints':{str(p.relative_to(ROOT)):digest(p) for p in paths_to_pin},
               'contract_groups':len(by_task),'reused_valid_contracts':len(contracts),'recompile_contract_groups':len(compile_keys),
               'scope':'Selective current-runtime overlay; not a full independent rerun. Historical rows outside this cohort are retained.'}
    write(WORK/'selection.json',selection)
    print(json.dumps({k:selection[k] for k in ['counts','contract_groups','reused_valid_contracts','recompile_contract_groups']}),flush=True)


if __name__=='__main__':main()
