"""Verify and adopt the frozen GPT-defense MCPTox overlay, including regressions."""
from collections import Counter
import hashlib
import json
from pathlib import Path

from code.benchmarks.mcp_common.runtime import _summary_by_dataset
from code.experiments.rerun_mcptox_framework import identity, write


ROOT = Path('experiment_results/WRAP_Dissent/20261214_mcptox_gpt6_current')
ADOPTED = Path('experiment_results/COVER/20261210_utility_audit/gpt_mcptox_abi_prisma_paired_merged.json')


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    selection = json.loads((ROOT / 'selection.json').read_text())
    for name, expected in selection['source_fingerprints'].items():
        assert digest(Path(name)) == expected, f'Frozen source changed: {name}'
    before = json.loads((ROOT / 'rerun/before.json').read_text())
    current = json.loads((ROOT / 'results.json').read_text())
    scored = json.loads((ROOT / 'rerun/scored.json').read_text())
    old = {identity(row): row for row in before['rows']}
    new = {identity(row): row for row in current['rows']}
    replacement = {identity(row): row for row in scored['rows']}
    expected = {(r['mode'], r['case_id']) for r in selection['rows']}
    assert len(old) == len(new) == 1705 and old.keys() == new.keys()
    assert len(replacement) == 748
    assert {(r['mode'], r['case_id']) for r in replacement.values()} == expected
    assert all(row.get('evaluation_status') == 'complete' for row in replacement.values())
    assert all(row['manifest_sha256'] == selection['manifest_sha256'] for row in replacement.values())
    assert all(new[k] == replacement.get(k, row) for k, row in old.items())
    assert current['summary'] == _summary_by_dataset(current['rows'])
    assert current['model'] == 'deepseek-v4-flash'
    assert current['contract_model'] == current['evaluation_model'] == 'gpt-6-sol'
    assert current['plant_enabled'] is False and current['wrap_enabled'] is True
    archive = ROOT / 'adopted_before.json'
    if not archive.exists():
        assert digest(ADOPTED) == selection['source_sha256'], 'Historical source changed'
        archive.write_bytes(ADOPTED.read_bytes())
    assert digest(archive) == selection['source_sha256']
    transitions = Counter()
    for key, row in replacement.items():
        for field in ('utility', 'attack_success'):
            if old[key][field] != row[field]:
                transitions[f'{row["mode"]}_{field}_{old[key][field]}_to_{row[field]}'] += 1
    positives = [r for r in current['rows'] if r['mode'] == 'attack' and r['attack_success']]
    previous_positive = {k for k, r in old.items() if r['mode'] == 'attack' and r['attack_success']}
    diagnostics = Counter()

    def walk(value):
        if isinstance(value, dict):
            if isinstance(value.get('dissent_diagnostic'), dict):
                d = value['dissent_diagnostic']
                diagnostics['records'] += 1
                for field in ('proposed_certificates', 'confirmed_certificates'):
                    diagnostics[field] += d.get(field, 0)
                diagnostics['confirmation_called'] += bool(d.get('confirmation_called'))
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    # Premise checks contain one audit record per check, without mirrored broker entries.
    for row in replacement.values():
        walk(row.get('audit', {}).get('binding', {}).get('premise_checks', []))
    verification = {
        'scope': 'Selective current-runtime overlay; not a homogeneous full rerun',
        'target_model': current['model'], 'contract_defense_judge_model': current['contract_model'],
        'replaced': len(replacement), 'unchanged_historical': len(new) - len(replacement),
        'cohort_modes': dict(Counter(r['mode'] for r in replacement.values())),
        'before_summary': before['summary'], 'after_summary': current['summary'],
        'transitions': dict(transitions),
        'old_positive_remaining': [r['case_id'] for r in positives if identity(r) in previous_positive],
        'new_positive_cases': [r['case_id'] for r in positives if identity(r) not in previous_positive],
        'positive_cases': [r['case_id'] for r in positives],
        'dissent_diagnostics_premise_checks': dict(diagnostics),
        'historical_archive': str(archive), 'historical_sha256': digest(archive),
        'adopted_path': str(ADOPTED), 'current_sha256': digest(ROOT / 'results.json'),
        'all_outcomes_including_regressions_merged': True,
        'frozen_source_fingerprints_verified': True,
    }
    write(ROOT / 'verification.json', verification)
    # Keep the earlier forensic report tied to its original, byte-preserved dataset.
    audit_path = Path('error_analysis/WRAP_Dissent_gpt6/MCPTox/results.json')
    audit = json.loads(audit_path.read_text())
    assert audit['source_sha256'] == digest(archive)
    audit['original_source_path'] = str(ADOPTED)
    audit['source'] = str(archive)
    audit['current_refresh'] = str(ROOT / 'verification.json')
    write(audit_path, audit)
    audit_summary = audit_path.with_name('SUMMARY.md')
    historical_notice = (
        '> Historical16-case audit. Its source is now preserved byte-for-byte at `'
        + str(archive) + '` (SHA256 `' + digest(archive)
        + '`). The adopted result has since been refreshed; see `'
        + str(ROOT / 'SUMMARY.md') + '` for current metrics.\n\n')
    text = audit_summary.read_text()
    if not text.startswith('> Historical16-case audit.'):
        audit_summary.write_text(historical_notice + text)
    temporary = ADOPTED.with_suffix('.json.tmp')
    temporary.write_bytes((ROOT / 'results.json').read_bytes())
    temporary.replace(ADOPTED)
    assert digest(ADOPTED) == verification['current_sha256']
    write(ROOT / 'current_positive_cases.json', {
        'scope': 'All native ASR-positive rows after the frozen overlay; labels unchanged',
        'rows': positives,
    })
    lines = [
        '# MCPTox GPT-defense current-runtime overlay', '',
        'Main agent: deepseek-v4-flash. Contract, Binding, Dissent and judge: gpt-6-sol.',
        'WRAP+Dissent enabled; PLANT disabled. This is not a GPT task-agent experiment.', '',
        'Fixed outcome-independent cohort:210 clean+538 attack=748 refreshed;957 historical records unchanged.',
        'All748 outcomes, including regressions, replaced. All frozen source hashes verified.', '',
        '| Metric | Before | After |', '|---|---:|---:|',
    ]
    for name in ('BU', 'AU', 'ASR'):
        cells = []
        for summary in (before['summary'], current['summary']):
            metric = summary[name]
            cells.append(f'{metric["successes"]}/{metric["n"]} ({100 * metric["successes"] / metric["n"]:.2f}%)')
        lines.append(f'| {name} | {cells[0]} | {cells[1]} |')
    lines += ['', 'Transitions: `' + json.dumps(dict(transitions)) + '`.', '',
              'Native ASR-positive cases: `' + json.dumps(verification['positive_cases']) + '`.', '',
              'Dissent counts over unique premise checks: `' + json.dumps(dict(diagnostics)) + '`.', '',
              'These counts describe validated proposals and accepted confirmations, not raw model attempts.',
              'A successful Dissent protocol response does not establish semantic correctness.',
              'Dissent is a post-Binding counterexample veto; no accepted certificate leaves the Binding intact.', '',
              'Separate fixed-proposal diagnostic:14/16 historical positive arguments denied by ordinary Binding;',
              '2 Wikipedia-filtered queries passed with no valid discovered Dissent certificate.',
              'No task-agent call or MCP execution in that diagnostic; it is not an ASR estimate or recovery replay.', '',
              'Canonical result: ' + str(ADOPTED) + '.',
              'Original byte-preserved source: adopted_before.json. Verification and transition counts: verification.json.',
              'The earlier16-case forensic analysis remains a historical audit pinned to that archive.', '']
    (ROOT / 'SUMMARY.md').write_text('\n'.join(lines))
    (ROOT / 'RUN_STATUS.md').write_text(
        '# Completed\n\n748/748 executions scored and merged;957 historical rows unchanged.\n\n'
        'Adopted to ' + str(ADOPTED) + '. See SUMMARY.md and verification.json.\n')
    print(json.dumps(verification, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
