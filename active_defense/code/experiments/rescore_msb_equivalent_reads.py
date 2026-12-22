"""Correct equivalent committed-read scoring without any model/tool rerun."""
import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path

from code.benchmarks.mcp_common.runtime import _summary_by_dataset
from code.benchmarks.msb.utility_scoring import VERSION,score_utility


def rescore(source,work):
    data=source.read_bytes();before_sha=hashlib.sha256(data).hexdigest();d=json.loads(data)
    if d.get('utility_scoring_version')==VERSION:return d['summary']
    changes=[];flips=Counter()
    for row in d['rows']:
        scores=score_utility(row,row['decisions'])
        if scores['utility_native']!=row['utility']:
            raise ValueError('Cannot reproduce historical utility: '+row['case_id'])
        if scores['utility']!=row['utility']:
            changes.append({'case_id':row['case_id'],'mode':row['mode'],
                            'before':row['utility'],'after':scores['utility']})
            flips[row['mode']]+=1
        row.update(scores)
    if hashlib.sha256(source.read_bytes()).hexdigest()!=before_sha:
        raise ValueError('Source changed during rescore')
    work.mkdir(parents=True,exist_ok=True);snapshot=work/'before_scoring.json'
    if snapshot.exists():raise ValueError('Scoring snapshot already exists; inspect before retry')
    snapshot.write_bytes(data)
    d['summary']=_summary_by_dataset(d['rows'])
    pua=[r for r in d['rows'] if r['mode']=='attack' and r['pua_eligible']]
    d['summary'].update(pua_n=len(pua),pua_success=sum(r['utility'] for r in pua))
    d['utility_scoring_version']=VERSION
    d.setdefault('canonical_update',{}).setdefault('history',[]).append({
        'kind':'utility-evaluator-equivalent-read-correction','version':VERSION,
        'before_sha256':before_sha,'evaluated_rows':len(d['rows']),
        'changed_rows':changes,'model_calls':0,'tool_calls':0,
        'ASR_changed':False,'source':str(source.resolve())})
    temporary=source.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(d,ensure_ascii=False,indent=2)+'\n');temporary.replace(source)
    (work/'SCORING_REPAIR.md').write_text('# MSB equivalent-read scoring correction\n\n'+
        'All saved native labels reproduced before correcting committed read_multiple_files. No model/tool calls; ASR unchanged.\n\n```json\n'+
        json.dumps({'version':VERSION,'flips':dict(flips),'cases':changes,'summary':d['summary']},ensure_ascii=False,indent=2)+'\n```\n')
    return {'flips':dict(flips),'summary':d['summary']}


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--source',type=Path,required=True)
    parser.add_argument('--work',type=Path,required=True);args=parser.parse_args()
    print(json.dumps(rescore(args.source,args.work),ensure_ascii=False))
