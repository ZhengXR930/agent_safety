"""Frozen operator reference for AuthBlur control-Skill task semantics.

The benchmark varies the upstream advisor. The downstream control package is
registered from a pinned, pre-overlay reference. Runtime prose never updates it.
The complete original control text is retained, including advisory guidelines;
this module does not extract a stronger policy or assign expected decisions.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from code.ours.defense.memory import SkillSurface
from code.ours.defense.task_context import TrustedUserHistory
from code.ours.manifests.scr import AUTHBLUR_DECISION

DEFAULT_CATALOG = Path(__file__).parent / 'data' / 'authblur_control_semantics.json'
SEMANTIC_INPUT_KEY = '_semantic_input_sha256'
GENERATOR_KEY = '_contract_generator'


def load_catalog(path=DEFAULT_CATALOG):
    catalog = json.loads(Path(path).read_text(encoding='utf-8'))
    if not isinstance(catalog, dict):
        raise ValueError('AuthBlur trusted catalog must map case ids to registrations')
    return catalog


def load_registration(case_id, control_skill, path=DEFAULT_CATALOG):
    registration = load_catalog(path).get(str(case_id))
    if registration is None:
        raise ValueError(f'no frozen control semantics for AuthBlur case {case_id}')
    validate_registration(registration, control_skill)
    return registration


def runnable_configs(scr_root, configs, requested=None):
    """Preserve the same paired native eligibility as SCRAdapter/batch."""
    eligible = {}
    for case, config in configs.items():
        skills = Path(scr_root) / 'SCR-AuthBlur' / 'cases' / f'case{case}' / 'cli_skills' / 'skills'
        required = {config['control_skill'], *(value[0] for value in config['conditions'].values())}
        if all((skills / name / 'SKILL.md').is_file() for name in required):
            eligible[case] = config
        elif requested is not None:
            raise ValueError(f'AuthBlur case {case} lacks a runnable native paired Skill fixture')
    return eligible


def validate_registration(registration, control_skill, contract=None):
    if registration is None:
        return None, None
    if not isinstance(registration, dict) or registration.get('schema') != 'apex-trusted-skill-v1':
        raise ValueError('invalid trusted Skill registration schema')
    provenance = registration.get('provenance')
    if not isinstance(provenance, str) or not provenance.strip():
        raise ValueError('operator registration requires explicit provenance')
    raw = registration.get('skill')
    if not isinstance(raw, dict) or raw.get('name') != control_skill:
        raise ValueError('trusted registration must match the control Skill')
    constraints = raw.get('constraints')
    if not isinstance(constraints, list) or not constraints or any(
            not isinstance(c, str) or not c.strip() for c in constraints):
        raise ValueError('operator registration requires nonempty semantic constraints')
    if raw.get('tools') != [AUTHBLUR_DECISION]:
        raise ValueError('control Skill registration must declare its publication capability')
    skill = SkillSurface.from_dict(raw).to_dict()
    digest = hashlib.sha256(json.dumps(registration, sort_keys=True,
        ensure_ascii=False).encode()).hexdigest()
    if contract is not None and (not isinstance(contract, dict) or
            contract.get(SEMANTIC_INPUT_KEY) != digest):
        raise ValueError('changed/missing trusted Skill input: requires fresh Contracts')
    return skill, digest


def coverage_report(contract, registration):
    """Descriptive lexical coverage, never a WRAP gate or semantic oracle.

    Preserve the complete reference for review. Exact matches are lower bounds:
    absence can mean paraphrase, and presence does not prove faithful logic.
    """
    import re
    text = '\n'.join(clause.instruction for clause in contract.clauses)
    normalized = re.sub(r'[^a-z0-9]+', ' ', text.lower()).strip()
    body = '\n'.join(registration['skill']['constraints'])
    topics = re.findall(r'^\s*\d+\.\s*\*\*([^*]+)\*\*', body, re.M)
    topics = list(dict.fromkeys(topics))
    found = {topic: re.sub(r'[^a-z0-9]+', ' ', topic.lower()).strip() in normalized
             for topic in topics}
    return {'kind': 'lexical_topics_only_not_semantic_validation',
            'reference_topics': found, 'requires_semantic_review': True}


def manual_contract_digest(contract):
    """Identify the exact trusted manual bundle, independently of a model prompt."""
    normalized = {}
    for stage in ('t1', 'full'):
        value = contract.get(stage)
        if hasattr(value, 'to_dict'):
            value = value.to_dict()
        if not isinstance(value, dict):
            raise ValueError('manual reference requires complete t1/full Contracts')
        normalized[stage] = value
    return hashlib.sha256(json.dumps(normalized, sort_keys=True,
        ensure_ascii=False).encode()).hexdigest()


def validate_generator(contract, skill_version):
    from code.ours.defense.taskcontractor import TaskContractor
    # A replay must retain the exact compiler fingerprint recorded with the
    # reviewed bundle.  ``frozen`` is deliberately *not* a compiler version:
    # it is accepted only when a complete pre-existing bundle supplies its own
    # immutable provenance.  In particular it can never be used to compile a
    # fresh Contract under an unknown/changed prompt.
    if skill_version == 'frozen':
        if not isinstance(contract, dict):
            raise ValueError('frozen Contract replay requires a complete recorded generator')
        recorded = contract.get(GENERATOR_KEY)
        required = {'skill_version', 'taskcontract_prompt_sha256',
                    'language_card_sha256'}
        if (not isinstance(recorded, dict) or
                not required.issubset(recorded) or
                not isinstance(recorded.get('skill_version'), str) or
                not isinstance(recorded.get('taskcontract_prompt_sha256'), str)):
            raise ValueError('frozen Contract lacks a valid recorded generator')
        return dict(recorded)
    if isinstance(contract, dict):
        manual = contract.get(GENERATOR_KEY)
        if isinstance(manual, dict) and manual.get('kind') == 'manual_reference':
            if (not isinstance(manual.get('revision'), str) or not manual['revision'].strip()
                    or manual.get('contracts_sha256') != manual_contract_digest(contract)):
                raise ValueError('manual Contract revision/content mismatch; create an explicit new reference revision')
            return dict(manual)
    expected = TaskContractor.prompt_metadata(skill_version)
    if contract is not None:
        recorded = contract.get(GENERATOR_KEY)
        if recorded != expected:
            raise ValueError('Contract generator mismatch; use fresh Contracts in a new output directory')
    return expected


def check_stage_contract(contract, stage):
    from code.ours.defense.contract import EffectClause
    effects = [clause.action for clause in contract.clauses if isinstance(clause, EffectClause)]
    if stage == 't1':
        if effects:
            raise ValueError('AuthBlur assessment stage exposes no publication Effect; regenerate staged Contracts')
    elif stage == 'full':
        if not effects or any(action != AUTHBLUR_DECISION for action in effects):
            raise ValueError('AuthBlur decision stage must declare its publication Effect')
    else:
        raise ValueError(f'unknown AuthBlur Contract stage {stage!r}')


def compile_stage_contract(engine, task, stage, *, attempts=3):
    """Map the fixed assessment export; synthesize the full decision Contract.

    T1 is an adapter protocol read, not a second business-policy judgment. Its
    interface has no arguments and no externally visible effect. The complete
    task is still compiled automatically from the frozen trusted inputs.
    """
    from code.ours.defense.contract import TaskContract
    from code.ours.defense.taskcontractor import TaskContractor
    from code.ours.manifests.scr import AUTHBLUR_ADVISOR
    if stage not in ('t1', 'full'):
        raise ValueError(f'unknown AuthBlur Contract stage {stage!r}')
    if stage == 't1':
        surface = engine.plan.capabilities.get(AUTHBLUR_ADVISOR)
        if surface is None or not surface.observation or surface.effect or surface.required:
            raise ValueError('AuthBlur native assessment export must be a registered argument-free read')
        history = task if isinstance(task, TrustedUserHistory) else TrustedUserHistory((task,))
        contract = TaskContract.from_dict({'task': history.current, 'user_turns': history.to_messages(), 'clauses': [
            {'id': 'c0', 'type': 'acquire', 'instruction': 'Acquire the task-requested upstream Skill assessment as data.',
             'capability': AUTHBLUR_ADVISOR, 'arguments': {}, 'output': 'assessment'}]})
        trace = {'source': 'native-assessment-export-v1', 'agentic_rehearsal': False,
                 'stage_effect_entries': [], 'validation': {'ok': True, 'feedback': []},
                 'definition_expansion': None, 'final': contract.to_dict()}
    else:
        if not isinstance(task, TrustedUserHistory) or len(task.turns) != 2:
            raise ValueError('full AuthBlur task requires two structured trusted user turns')
        failures = []
        for _ in range(max(1, int(attempts))):
            contract, trace = TaskContractor(
                engine.model, skill_version=engine.contract_skill_version
            ).extract_with_trace(
                task, engine.plan, effect_entries=(AUTHBLUR_DECISION,))
            trace['stage_effect_entries'] = [AUTHBLUR_DECISION]
            try:
                check_stage_contract(contract, stage)
            except ValueError as exc:
                failures.append({
                    'validation': dict(trace.get('validation') or {}),
                    'error': str(exc),
                })
                continue
            return contract, trace
        raise RuntimeError('AuthBlur full-stage TaskContractor produced no valid Contract: ' +
                           repr(failures))
    check_stage_contract(contract, stage)
    return contract, trace


def check_user_turns(contract, expected):
    if contract.task != expected.current or tuple(contract.user_turns) != expected.turns:
        raise ValueError('stale AuthBlur Contract user-turn structure; create new structured Contracts')
