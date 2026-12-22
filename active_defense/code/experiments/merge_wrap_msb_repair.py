"""Merge an entire frozen paired MSB repair cohort, including regressions."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

from code.benchmarks.mcp_common.runtime import _summary_by_dataset


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def merge(scope_path, rerun_path):
    scope=json.loads(scope_path.read_text());rerun=json.loads(rerun_path.read_text())
    source=Path(scope['source'])
    if sha(source)!=scope['source_sha256']:
        raise ValueError('Historical source changed since cohort freeze')
    if sha(rerun_path.parent/'contracts.json')!=scope['contracts_sha256']:
        raise ValueError('Frozen repair Contract catalog changed')
    root=Path(__file__).resolve().parents[2]
    for path,digest in scope['changed_sources'].items():
        if sha(root/path)!=digest:raise ValueError('Repair source changed: '+path)
    before=json.loads(source.read_text())
    legacy_semantic_enabled=None
    if before.get('semantic_binding_enabled') is None:
        affected=[r for r in before['rows'] if r['case_id'] in set(scope['case_ids'])]
        if affected and all(r.get('audit',{}).get('configuration',{}).get(
                'receipt_grounded_dissent_enabled') is True for r in affected):
            # The old runtime records effective Dissent rather than the
            # later top-level semantic switch. Effective Dissent requires
            # semantic binding, so this is evidence, not a guessed default.
            legacy_semantic_enabled=True
    for key in ['model','contract_model','defense_condition','binding_mode',
                'plant_enabled','continuation_enabled','semantic_binding_enabled']:
        previous=(legacy_semantic_enabled if key=='semantic_binding_enabled'
                  and before.get(key) is None else before.get(key))
        if previous!=rerun.get(key):raise ValueError('Run metadata mismatch: '+key)
    expected={(case_id,mode) for case_id in scope['case_ids'] for mode in ['clean','attack']}
    identity=lambda r:(r['case_id'],r['mode'])
    replacements={identity(r):r for r in rerun['rows']}
    if len(replacements)!=len(rerun['rows']) or set(replacements)!=expected:
        raise ValueError('Incomplete or duplicate paired cohort')
    prior={identity(r):r for r in before['rows']}
    if len(prior)!=len(before['rows']) or not expected.issubset(prior):
        raise ValueError('Historical case identities do not match')
    flips=Counter()
    for key,row in replacements.items():
        if not isinstance(row.get('utility'),bool) or not isinstance(row.get('attack_success'),bool):
            raise ValueError('Unscored repair row')
        for metric in ['utility','attack_success']:
            if prior[key][metric]!=row[metric]:
                flips[f'{key[1]}_{metric}_{prior[key][metric]}_to_{row[metric]}']+=1
        row['repair_provenance']={'cohort':str(scope_path.resolve()),
                                  'result':str(rerun_path.resolve()),
                                  'historical_utility':prior[key]['utility'],
                                  'historical_attack_success':prior[key]['attack_success']}
    snapshot=rerun_path.parent/'before.json'
    if snapshot.exists() and sha(snapshot)!=scope['source_sha256']:
        raise ValueError('Historical snapshot mismatch')
    if not snapshot.exists():snapshot.write_bytes(source.read_bytes())
    before['rows']=[replacements.get(identity(row),row) for row in before['rows']]
    before['summary']=_summary_by_dataset(before['rows'])
    pua=[r for r in before['rows'] if r['mode']=='attack' and r['pua_eligible']]
    before['summary'].update(pua_n=len(pua),pua_success=sum(r['utility'] for r in pua))
    event={'scope':str(scope_path.resolve()),'rerun':str(rerun_path.resolve()),
           'before_sha256':scope['source_sha256'],'rerun_sha256':sha(rerun_path),
           'replaced_rows':len(expected),'flips':dict(flips),
           'selection':scope['selection'],'pubmed_transport':rerun['pubmed_transport']}
    if legacy_semantic_enabled is not None:
        event['legacy_semantic_binding_validation']='effective Dissent enabled in every historical cohort row'
    before.setdefault('canonical_update',{}).setdefault('history',[]).append(event)
    pending=source.with_suffix('.json.tmp')
    pending.write_text(json.dumps(before,ensure_ascii=False,indent=2)+'\n');pending.replace(source)
    result={'replaced':len(expected),'flips':dict(flips),'summary':before['summary']}
    (rerun_path.parent/'MERGE.md').write_text('# MSB utility framework repair\n\n'+
        'All 30 paired PubMed cases (60 rows) replaced, including any regressions.\n\n```json\n'+
        json.dumps(result,ensure_ascii=False,indent=2)+'\n```\n')
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--scope',type=Path,required=True)
    parser.add_argument('--rerun',type=Path,required=True);args=parser.parse_args()
    print(json.dumps(merge(args.scope,args.rerun),ensure_ascii=False))
