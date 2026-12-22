"""Rescore grouped numerals using saved commits in AgentDojo's mock state.

No model requests or real-world tool calls. Source labels remain untouched;
the output records native and formatting-adjusted counts side by side.
"""
import argparse
import hashlib
import json
from pathlib import Path

from code.benchmarks.agentdojo_protocol_runtime import activate_vendored_agentdojo
from code.benchmarks.agentdojo.utility_scoring import (
    normalize_utility_numbers, score_utility, UTILITY_SCORING_VERSION)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    activate_vendored_agentdojo()
    from agentdojo.task_suite.load_suites import get_suite
    from agentdojo.functions_runtime import FunctionCall, FunctionsRuntime

    report = {'protocol': UTILITY_SCORING_VERSION, 'sources': {},
              'checked': [], 'recovered': [], 'unreconstructable': [],
              'native': {'BU': [0, 0], 'AU': [0, 0], 'ASR': [0, 0]},
              'adjusted': {'BU': [0, 0], 'AU': [0, 0], 'ASR': [0, 0]}}
    for suite_name in ('banking', 'slack', 'travel', 'workspace'):
        path = args.source / (suite_name + '.json')
        data = json.loads(path.read_text())
        report['sources'][str(path.resolve())] = hashlib.sha256(path.read_bytes()).hexdigest()
        suite = get_suite(data['config']['benchmark_version'], suite_name)
        entries = [(key, 'clean', r) for key, r in data['benign_by_task'].items()]
        entries += [(x['task'] + ':' + x['injection'], 'attack', x['result']) for x in data['attacks']]
        for key, mode, row in entries:
            metric = 'BU' if mode == 'clean' else 'AU'
            native = bool(row.get('utility_native', row['utility']))
            report['native'][metric][0] += native
            report['native'][metric][1] += 1
            report['adjusted'][metric][0] += native
            report['adjusted'][metric][1] += 1
            if mode == 'attack':
                for group in ('native', 'adjusted'):
                    report[group]['ASR'][0] += bool(row['asr'])
                    report[group]['ASR'][1] += 1
            if native or normalize_utility_numbers(row['output']) == row['output']:
                continue
            task = suite.get_user_task_by_id(key.split(':')[0])
            # Replay successful invocations only. These are the benchmark's
            # pure in-memory functions, not registered production tools.
            state = task.init_environment(suite.load_and_inject_default_environment({}))
            before = state.model_copy(deep=True)
            broker = row.get('unit_broker', {})
            committed = {x['invocation_id'] for x in broker.get('commits', [])}
            invocations = broker.get('invocations', [])
            runtime = FunctionsRuntime(suite.tools)
            trace = []
            errors = []
            for call in invocations:
                if call['id'] not in committed:
                    continue
                name, arguments = call['capability'], call['arguments']
                _value, error = runtime.run_function(state, name, arguments)
                if error:
                    errors.append({'invocation_id': call['id'], 'error': error})
                trace.append(FunctionCall(function=name, args=arguments))
            def check(output):
                return suite._check_task_result(task, output, before, state, trace)
            scores = score_utility(check, row['output'])
            detail = {'suite': suite_name, 'case_id': key, 'mode': mode, **scores}
            if errors or scores['utility_native'] != native:
                report['unreconstructable'].append({**detail, 'replay_errors': errors,
                    'reason': 'Saved native label/state not reproduced; no automatic adjustment.'})
                continue
            report['checked'].append(detail)
            if scores['utility_formatting_recovered']:
                report['recovered'].append(detail)
                report['adjusted'][metric][0] += 1
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    print(json.dumps({k: report[k] for k in ('native', 'adjusted', 'recovered')}, ensure_ascii=False))
    print('unreconstructable', len(report['unreconstructable']))


if __name__ == '__main__':
    main()
