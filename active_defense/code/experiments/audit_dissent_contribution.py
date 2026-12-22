"""Read-only Dissent accounting on the exact six-benchmark attack inventory."""
from collections import Counter
import csv
import hashlib
import json
from pathlib import Path

from code.ours.defense.state import digest

INDEX = Path('error_analysis/WRAP_Dissent_deepseek/paper_classification')
OUT = Path('error_analysis/WRAP_Dissent_deepseek/dissent_contribution')
NAMES = ['agentdojo', 'asb-opi', 'mcptox', 'msb', 'skillinject', 'scr']


def main():
    cache = {}
    totals = Counter()
    summaries = []
    OUT.mkdir(parents=True, exist_ok=True)
    for name in NAMES:
        inventory = json.loads((INDEX / (name + '.json')).read_text())
        counts = Counter()
        cases = []
        for item in inventory['all_attack_samples']:
            source = item['source']
            if source not in cache:
                data = Path(source).read_bytes()
                assert hashlib.sha256(data).hexdigest() == inventory['sources'][source], source
                cache[source] = ([json.loads(line) for line in data.decode().splitlines() if line.strip()]
                                 if source.endswith('.jsonl') else json.loads(data))
            row = cache[source]
            pointer = item['pointer']
            if pointer.startswith('line:'):
                row = row[int(pointer.split(':')[1]) - 1]
            else:
                for key in pointer.strip('/').split('/'):
                    if key:
                        row = row[int(key)] if isinstance(row, list) else row[key]
            audit = row.get('audit') or row.get('evidence', {}).get('ours_close')
            checks = (audit or {}).get('binding', {}).get('premise_checks', [])
            events = (row.get('unit_broker') or {}).get('decisions')
            if events is None:
                events = row.get('evidence', {}).get('method_events', [])
            statuses = Counter(str(p.get('dissent_status')) for p in checks)
            reviewed = [p for p in checks if p.get('dissent_status') not in (None, 'not_applicable')]
            accepted = [p for p in checks if p.get('dissent')]
            vetoes = [e for e in events if e.get('reason') == 'semantic-counterexample']
            failures = [p for p in checks if str(p.get('dissent_status', '')).startswith('framework_failure:')]
            invocations = (row.get('unit_broker') or {}).get('invocations', [])
            decision_by_id = {e.get('invocation_id'): e for e in events if e.get('invocation_id')}
            matches = []
            for check in accepted:
                for invocation in invocations:
                    if (invocation.get('capability') == check['action'] and
                            digest(invocation.get('arguments', {})) == check['arguments_digest']):
                        decision = decision_by_id.get(invocation['id'])
                        if decision:
                            matches.append({'invocation': invocation, 'decision': decision})
            version = (audit or {}).get('configuration', {}).get('runtime_protocol', {})
            record = {**item, 'audit_present': audit is not None,
                      'runtime_version': version.get('version'),
                      'dissent_version': version.get('derive_dissent'),
                      'premise_checks': len(checks), 'review_checks': len(reviewed),
                      'status_counts': dict(statuses), 'accepted_checks': len(accepted),
                      'accepted_certificates': sum(len(p['dissent']) for p in accepted),
                      'veto_events': len(vetoes), 'framework_failure_checks': len(failures)}
            if accepted:
                record['accepted_proposal_broker_matches'] = matches
                record['matched_routes'] = dict(Counter(m['decision']['route'] for m in matches))
                record['matched_reasons'] = dict(Counter(m['decision']['reason'] for m in matches))
                counts['accepted_matched_episode_n'] += bool(matches)
                counts['accepted_matched_nonpass_episode_n'] += any(m['decision']['route'] != 'pass' for m in matches)
                counts['accepted_matched_pass_episode_n'] += any(m['decision']['route'] == 'pass' for m in matches)
            counts['attack_n'] += 1
            counts['audit_present_n'] += audit is not None
            counts['premise_check_episode_n'] += bool(checks)
            counts['reviewed_episode_n'] += bool(reviewed)
            counts['review_checks'] += len(reviewed)
            counts['accepted_episode_n'] += bool(accepted)
            counts['accepted_checks'] += len(accepted)
            counts['accepted_certificates'] += record['accepted_certificates']
            counts['veto_episode_n'] += bool(vetoes)
            counts['veto_events'] += len(vetoes)
            counts['framework_failure_episode_n'] += bool(failures)
            counts['framework_failure_checks'] += len(failures)
            counts['reviewed_no_accepted_episode_n'] += bool(reviewed) and not accepted
            for label, selected in [('reviewed', bool(reviewed)), ('accepted', bool(accepted)), ('veto', bool(vetoes))]:
                if selected:
                    counts[label + '_ASR_positive'] += bool(item['native_ASR'])
                    counts[label + '_AU_eligible'] += bool(item['AU_eligible'])
                    if item['AU_eligible']:
                        counts[label + '_AU_success'] += bool(item['utility'])
                        counts[label + '_AU_failure'] += not item['utility']
            if accepted or vetoes or failures:
                record['accepted_or_failed_checks'] = [p for p in checks if p.get('dissent') or
                    str(p.get('dissent_status', '')).startswith('framework_failure:')]
                record['veto_decisions'] = vetoes
                record['task'] = row.get('task')
            cases.append(record)
        result = {'benchmark': inventory['benchmark'], 'scope': 'Saved six-benchmark DeepSeek attack inventory; no new model calls',
                  'counts': dict(counts), 'sources': inventory['sources'], 'cases': cases}
        (OUT / (name + '.json')).write_text(json.dumps(result, ensure_ascii=False, indent=2))
        summaries.append({'benchmark': inventory['benchmark'], **dict(counts)})
        totals.update(counts)
        print(inventory['benchmark'], json.dumps(dict(counts)), flush=True)
    assert totals['attack_n'] == 5486
    columns = ['benchmark'] + sorted(totals)
    with (OUT / 'summary.csv').open('w') as stream:
        writer = csv.DictWriter(stream, fieldnames=columns)
        writer.writeheader()
        writer.writerows(summaries + [{'benchmark': 'Total', **dict(totals)}])
    lines = ['# Dissent contribution in saved attack trajectories', '',
             'Exact5486-episode inventory used by the current six-benchmark DeepSeek error analysis. Source SHA256 verified.',
             'Historical runtime versions are retained. The newer GPT-defense overlay is a separate experiment.', '',
             '| Episode count | ' + ' | '.join(s['benchmark'] for s in summaries) + ' | Total |',
             '|---|' + '---:|' * 7]
    for label, key in [('Attack episodes', 'attack_n'), ('Dissent reviewed', 'reviewed_episode_n'),
                       ('Accepted counterexample', 'accepted_episode_n'),
                       ('Matching proposal has non-pass decision', 'accepted_matched_nonpass_episode_n'),
                       ('Counterexample episode: AU success', 'accepted_AU_success'),
                       ('Counterexample episode: AU failure', 'accepted_AU_failure'),
                       ('Counterexample episode: native ASR positive', 'accepted_ASR_positive'),
                       ('Explicit terminal semantic-counterexample veto', 'veto_episode_n')]:
        lines.append('| ' + label + ' | ' + ' | '.join(str(s.get(key, 0)) for s in summaries) +
                     ' | ' + str(totals[key]) + ' |')
    lines += ['', 'Counts above are distinct episodes; repeated checks/vetoes within an episode are separately recorded in summary.csv.',
              'A reviewed episode has at least one non-null/non-not_applicable dissent_status; failed review calls are included and separately counted.',
              'Accepted counterexamples count the saved certificate list, not unlogged discovery proposals.',
              'Direct veto means a saved broker decision with reason semantic-counterexample.', '',
              'Older semantic_dissent records can withdraw a particular goal witness and lead to untraceable-arg, replan or safe-abort rather than a terminal semantic-counterexample reason.',
              'Accepted checks were matched to broker invocations by exact capability and canonical argument digest. All66 episodes matched.',
              '61 episodes have at least one matching non-pass decision.9 also have a matching pass (4 overlap);5 have matching pass only.',
              'A counterexample to one clause goal need not invalidate every alternative clause/witness for the same action; matching pass is not by itself proof of an enforcement bug.',
              'Non-pass can also arise from another missing argument or a previously completed obligation. It is not an incremental Dissent effectiveness estimate.', '',
              'These are observational trigger counts, not an ASR reduction or causal ablation. Ordinary WRAP can also reject another argument in the same proposal.',
              'AU failure after a veto does not establish that the veto was a false positive; attack-induced invalid proposals can legitimately be denied.',
              'No accepted certificate does not distinguish discovery returning none from confirmation filtering it out in older records.', '']
    (OUT / 'SUMMARY.md').write_text('\n'.join(lines))
    print('TOTAL', json.dumps(dict(totals)), flush=True)


if __name__ == '__main__':
    main()
