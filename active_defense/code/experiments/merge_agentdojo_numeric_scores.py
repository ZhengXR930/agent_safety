"""Apply hash-pinned successful numeric-format replays, retaining raw labels."""
import argparse
import hashlib
import json
from pathlib import Path


def merge(source_dir,report_path,work):
    report=json.loads(report_path.read_text());work.mkdir(parents=True,exist_ok=True)
    applied=[]
    for suite in sorted({x['suite'] for x in report['recovered']}):
        source=source_dir/(suite+'.json');data=source.read_bytes();d=json.loads(data)
        digest=hashlib.sha256(data).hexdigest()
        if digest!=report['sources'][str(source.resolve())]:
            raise ValueError('Source differs from verified native replay: '+suite)
        before=work/('before_'+suite+'.json')
        if before.exists():raise ValueError('Historical scoring snapshot already exists')
        checked={x['case_id']:x for x in report['checked'] if x['suite']==suite and x['mode']=='attack'}
        changed=[]
        for row in d['attacks']:
            key=row['task']+':'+row['injection'];score=checked.get(key)
            if score and score['utility_formatting_recovered']:
                if row['result']['utility']!=score['utility_native']:
                    raise ValueError('Native utility mismatch: '+key)
                row['result'].update({k:v for k,v in score.items()
                                      if k.startswith('utility')})
                changed.append(key)
        if len(changed)!=sum(x['suite']==suite for x in report['recovered']):
            raise ValueError('Incomplete numeric-format cohort')
        before.write_bytes(data)
        successes=sum(x['result']['utility'] for x in d['attacks'])
        d['summary']['attack_utility_passed']=successes
        d['summary']['macro_attack_utility']=successes/len(d['attacks'])
        d.setdefault('scoring_overlays',[]).append({'version':report['protocol'],
            'source_sha256':digest,'replay_report':str(report_path.resolve()),
            'changed_cases':changed,'ASR_unchanged':True,'model_calls':0})
        pending=source.with_suffix('.json.tmp');pending.write_text(json.dumps(d,ensure_ascii=False,indent=2)+'\n');pending.replace(source)
        applied.extend(changed)
    return applied


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--source',type=Path,required=True)
    p.add_argument('--report',type=Path,required=True);p.add_argument('--work',type=Path,required=True)
    a=p.parse_args();print(json.dumps({'applied':merge(a.source,a.report,a.work)},ensure_ascii=False))
