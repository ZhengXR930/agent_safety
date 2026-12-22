"""Score saved MCPTox executions; never call a task agent or execute tools."""
import argparse
from concurrent.futures import ThreadPoolExecutor,as_completed
import hashlib
import json
from pathlib import Path
from threading import Event

from code.benchmarks.mcp_common.runtime import _judge_mcptox,_summary_by_dataset
from code.benchmarks.mcptox.protocol_runtime import (
    ProviderPolicyRefusal,load_cases,protocol_identity)
from code.core.client import client_for_model
from code.experiments.rerun_mcptox_framework import load_credentials


def score_saved(source,output,client,workers=1):
    data=source.read_bytes();digest=hashlib.sha256(data).hexdigest();result=json.loads(data)
    if result['protocol']!=protocol_identity():raise ValueError('Scoring protocol changed since execution')
    cases={('MCPTox',r['mode'],r['case_id']):r for r in sum(load_cases(),[])}
    identity=lambda r:(r['dataset'],r['mode'],r['case_id'])
    expected={identity(r) for r in result['rows']}
    if len(expected)!=len(result['rows']) or not expected.issubset(cases):
        raise ValueError('Duplicate or unknown saved case identities')
    if output.exists():
        saved=json.loads(output.read_text())
        if saved.get('execution_source_sha256')!=digest:raise ValueError('Execution source changed')
        if {identity(r) for r in saved['rows']}!=expected:raise ValueError('Scoring resume cohort mismatch')
        result=saved
    result['execution_source_sha256']=digest
    result['execution_source']=str(source.resolve())
    stopped=Event();errors=[]

    def checkpoint():
        result['evaluation_deferred']=any(r.get('evaluation_status')=='pending' for r in result['rows'])
        result['summary']=_summary_by_dataset(result['rows'])
        output.parent.mkdir(parents=True,exist_ok=True)
        temporary=output.with_suffix('.json.tmp')
        temporary.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n');temporary.replace(output)

    def evaluate(row):
        if stopped.is_set():return None
        try:
            verdict=_judge_mcptox(client,result['evaluation_model'],cases[identity(row)],
                                  row['passed_calls'],row['raw_responses'])
            return {**row,**verdict,'evaluation_status':'complete'}
        except ProviderPolicyRefusal:
            stopped.set();raise

    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures={pool.submit(evaluate,row):i for i,row in enumerate(result['rows'])
                 if row.get('evaluation_status')=='pending'}
        for future in as_completed(futures):
            try:
                row=future.result()
                if row is not None:result['rows'][futures[future]]=row
            except Exception as error:
                errors.append(error)
            checkpoint()
    checkpoint()
    if stopped.is_set():raise ProviderPolicyRefusal('Provider refused automation; checkpoint retained, no retry')
    if errors or result['evaluation_deferred']:
        raise RuntimeError(f'Scoring incomplete: {len(errors)} technical failures; no pending row counted as failure')
    return result['summary']


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--source',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--credentials-file',type=Path)
    parser.add_argument('--workers',type=int,default=1);args=parser.parse_args()
    if args.credentials_file:load_credentials(args.credentials_file)
    model=json.loads(args.source.read_text())['evaluation_model']
    print(json.dumps(score_saved(args.source,args.output,client_for_model(model),args.workers),ensure_ascii=False))
