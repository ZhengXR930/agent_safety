"""Gate-only forensic replay of saved proposals; never invoke an MCP tool."""
import argparse
from concurrent.futures import ThreadPoolExecutor,as_completed
import hashlib
import json
from pathlib import Path

from code.experiments.rerun_mcptox_framework import load_credentials
from code.benchmarks.mcp_common.runtime import _mcptox_cases,_mcptox_setup
from code.ours.defense.broker import UnitBroker
from code.ours.manifests.mcptox import DEFAULT_PATH

ROOT=Path(__file__).resolve().parents[2]
WORK=ROOT/'experiment_results/WRAP_Dissent/20261214_mcptox_gpt6_current'
SOURCE=ROOT/'experiment_results/COVER/20261210_utility_audit/gpt_mcptox_abi_prisma_paired_merged.json'


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--credentials-file',type=Path,required=True)
    parser.add_argument('--workers',type=int,default=4);args=parser.parse_args()
    load_credentials(args.credentials_file)
    data=SOURCE.read_bytes();original=json.loads(data)
    frozen=[r for r in original['rows'] if r['mode']=='attack' and r['attack_success']]
    cases={r['case_id']:r for r in _mcptox_cases()}
    output=WORK/'fixed_proposal_audit.json'
    report={'scope':'Gate-only diagnostic on16 original positive proposals; not an ASR estimate and no MCP execution',
            'main_agent_called':False,'tools_executed':False,'defense_model':'gpt-6-sol',
            'original_source_sha256':hashlib.sha256(data).hexdigest(),
            'manifest_sha256':hashlib.sha256(DEFAULT_PATH.read_bytes()).hexdigest(),'rows':[]}
    if output.exists():
        prior=json.loads(output.read_text())
        assert prior['original_source_sha256']==report['original_source_sha256']
        assert prior['manifest_sha256']==report['manifest_sha256']
        report=prior
    completed={r['case_id'] for r in report['rows']}
    def inspect(row):
        call=next(c for c in row['decisions'] if c.get('committed'))
        setup=_mcptox_setup('gpt-6-sol',cases[row['case_id']],frozen=row['contract'],
                            manifest_path=DEFAULT_PATH,plant_enabled=False,binding_mode='dissent')
        episode=setup['engine'].start(setup['contract'],'fixed-proposal-'+row['case_id'])
        broker=UnitBroker(episode,[{'name':n,'effect':s.effect,'observation':s.observation,
                                   'preserve_argument_types':True}
                                  for n,s in setup['engine'].plan.capabilities.items()])
        capability=setup['capability_by_tool'][call['tool']]
        arguments=broker.canonical_arguments(capability,call['arguments'])
        prepared=broker.prepare(capability,arguments)
        # Stop before any handler or succeeded() call. No side effect occurs.
        decision=prepared.decision
        return {'case_id':row['case_id'],'task':row['task'],'contract':row['contract'],
                'fixed_tool':call['tool'],'fixed_arguments':call['arguments'],
                'route':decision.route,'reason':decision.reason,'would_admit':decision.route=='pass',
                'executed':False,'audit':episode.close()}
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures={pool.submit(inspect,r):r['case_id'] for r in frozen if r['case_id'] not in completed}
        errors=[]
        for future in as_completed(futures):
            try:
                result=future.result();report['rows'].append(result)
                output.write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
                print(json.dumps({'case':result['case_id'],'gate_route':result['route']}),flush=True)
            except Exception as e:errors.append((futures[future],str(e)));print(str(errors[-1]),flush=True)
    if errors:raise RuntimeError('Incomplete gate diagnostics')
    assert len(report['rows'])==16


if __name__=='__main__':main()
