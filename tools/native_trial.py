#!/usr/bin/env python3
"""Native, fresh-session trials. Private execution material stays outside the corpus.

Trial launches preserve trust, rules and user configuration. Native mode inherits
sandbox policy; explicit outer mode verifies existing containment before launch.
Native preflight tests a stricter read-only sandbox with managed requirements;
it cannot grant hook trust or prove workspace writes or adherence.
"""
from __future__ import annotations
import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
from pathlib import Path
import subprocess
import sys
import time
import uuid

import native_boundary

def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def write(path, data):
    Path(path).write_text(json.dumps(data, indent=2, sort_keys=True) + "\n")

def command(args, cwd=None):
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, check=False)

def tree_hash(root):
    return {str(p.relative_to(root)): digest(p) for p in sorted(Path(root).rglob('*'))
            if p.is_file() and '.git' not in p.relative_to(root).parts }

def workspace_state(repository):
    repository = Path(repository)
    def git_output(*args):
        with subprocess.Popen(['git', *args], cwd=repository, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as process:
            return process.communicate()[0]
    return {'tree': tree_hash(repository),
            'head': git_output('rev-parse', 'HEAD').strip(),
            'patch_sha256': hashlib.sha256(git_output('diff', 'HEAD', '--binary').encode()).hexdigest()}

def state_digest(state):
    return hashlib.sha256(json.dumps(state, sort_keys=True).encode()).hexdigest()

def append(audit, row):
    with (Path(audit) / 'attempts.jsonl').open('a') as out:
        out.write(json.dumps(row, sort_keys=True) + '\n')

def host_controls():
    home = Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex')))
    files = [home / 'config.toml', home / 'hooks.json', home / 'AGENTS.md', home / 'AGENTS.override.md']
    files += sorted((home / 'rules').glob('*.rules'))
    return {str(p.relative_to(home)): digest(p) for p in files if p.is_file()}

def read_only_sandbox_probe(repository, codex):
    """Test command startup only; no model request or workspace write."""
    probe = {'status': 'unknown', 'scope': 'read_only_command_startup',
             'workspace_write_execution_proven': False}
    if not sys.platform.startswith('linux') or not Path('/bin/true').is_file():
        return dict(probe, reason='unsupported_platform')
    try:
        help_result = subprocess.run([codex, 'sandbox', '--help'], capture_output=True,
                                     text=True, check=False, timeout=15)
        flags = ('--permission-profile', '--include-managed-config', '--cd')
        if help_result.returncode or not all(flag in help_result.stdout for flag in flags):
            return dict(probe, reason='unsupported_cli', help_returncode=help_result.returncode,
                        help_stdout=help_result.stdout, help_stderr=help_result.stderr)
        args = [codex, 'sandbox', '--permission-profile', ':read-only',
                '--include-managed-config', '-C', str(repository), '--', '/bin/true']
        probe['argv'] = args
        result = subprocess.run(args, capture_output=True, text=True, check=False, timeout=15)
        return dict(probe, status='passed' if result.returncode == 0 else 'failed',
                    returncode=result.returncode, stdout=result.stdout, stderr=result.stderr)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return dict(probe, reason=type(exc).__name__)


def preflight(repository, codex='codex', trust_receipt=None, boundary='native', *, model=None, effort=None):
    repository = Path(repository).resolve()
    boundary_observation = native_boundary.observe(boundary)
    version = command([codex, '--version'])
    help_result = command([codex, 'exec', '--help'])
    login = command([codex, 'login', 'status'])
    home = Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex')))
    cache = home / 'models_cache.json'
    if model:
        try:
            models = json.loads(cache.read_text()).get('models', [])
            available = any(
                m.get('slug') == model and (
                    not effort or any(e.get('effort') == effort for e in m.get('supported_reasoning_levels', []))
                )
                for m in models
            )
        except (OSError, ValueError, AttributeError):
            available = None
    else:
        available = None
    discovery = [p for p in [repository / 'AGENTS.md', repository / '.codex/hooks.json',
                            home / 'hooks.json', home / 'config.toml'] if p.is_file()]
    trust = None
    hooks = repository / '.codex/hooks.json'
    if trust_receipt and hooks.is_file():
        trust = json.loads(Path(trust_receipt).read_text())
        if not isinstance(trust, dict) or trust.get('native_hook_trust') != 'confirmed':
            raise ValueError('trust receipt must record native_hook_trust=confirmed; runner never grants trust')
        if trust.get('hook_config_sha256') != digest(hooks):
            raise ValueError('trust report does not bind current hook configuration bytes')
    return {'cli_version': version.stdout.strip(), 'cli_available': version.returncode == 0,
            'ephemeral_supported': '--ephemeral' in help_result.stdout,
            'host_controls': host_controls(),
            'required_cli_flags': all(f in help_result.stdout for f in ('--json', '--model', '--cd')),
            'authenticated': login.returncode == 0, 'model': model, 'effort': effort,
            'cached_model_available': available, 'instruction_discovery': 'native AGENTS.md',
            'discovered_files': {p.name if p.parent == home else str(p.relative_to(repository)): digest(p) for p in discovery},
            'hook_config_present': hooks.exists(), 'native_hook_trust': 'reported_confirmed' if trust else 'unknown',
            'hook_invocation_observed': False,
            'execution_boundary': boundary_observation,
            'read_only_sandbox_probe': (read_only_sandbox_probe(repository, codex) if boundary == 'native' else
                {'status': 'not_applicable', 'reason': 'explicit_inherited_outer_boundary',
                 'workspace_write_execution_proven': False}),
            'trust_receipt_sha256': digest(trust_receipt) if trust else None,
            'limitations': ['Cached availability is not a successful model request.',
                            'Discovery and trust receipts do not prove hooks executed.',
                            'Read-only command startup does not prove model tool use or workspace writes.']}

def exclude_trial_assets(corpus, source, builder, evaluator):
    """Export operating instructions without the experiment's scored oracles."""
    before = tree_hash(corpus)
    excluded_paths = {'validation', 'tools/tests'}
    for asset in (builder, evaluator):
        if asset.is_relative_to(source):
            excluded_paths.add(asset.relative_to(source).as_posix())
    asset_hashes = {digest(builder), digest(evaluator)}
    removed = {name: identity for name, identity in before.items()
               if any(name == path or name.startswith(path + '/') for path in excluded_paths)
               or identity in asset_hashes}
    for name in sorted(removed):
        (corpus / name).unlink()
    # Remove empty excluded directories too, so builders cannot discover them.
    for name in sorted(excluded_paths):
        path = corpus / name
        if path.is_dir(): shutil.rmtree(path)
    return {'source_tree_sha256': state_digest(before), 'export_tree_sha256': state_digest(tree_hash(corpus)),
            'excluded_paths': sorted(excluded_paths), 'excluded_files': removed}


def prepare(source, ref, builder, scenario, repository, audit, arm, pair, evaluator, baseline_ref, candidate_ref, boundary='native', model=None, effort=None):
    boundary_observation = native_boundary.observe(boundary)
    source, repository, audit = Path(source).resolve(), Path(repository).resolve(), Path(audit).resolve()
    builder, evaluator = Path(builder).resolve(), Path(evaluator).resolve()
    if repository.exists() or audit.exists():
        raise ValueError('repository and audit must be fresh paths')
    if audit == repository or repository in audit.parents or repository in evaluator.parents:
        raise ValueError('audit and evaluator must be outside the worker repository')
    commit = command(['git', 'rev-parse', ref + '^{commit}'], source)
    if commit.returncode:
        raise ValueError('source commit not available')
    identities = {}
    for name, value in [('baseline', baseline_ref), ('candidate', candidate_ref)]:
        resolved = command(['git', 'rev-parse', value + '^{commit}'], source)
        if resolved.returncode: raise ValueError('arm source unavailable')
        identities[name] = resolved.stdout.strip()
    if arm not in identities or identities[arm] != commit.stdout.strip():
        raise ValueError('arm does not match frozen source identity')
    audit.mkdir(parents=True)
    if boundary == 'outer-codex-sandbox' and boundary_observation.get('status') != 'verified':
        observation_path = audit / 'prepare-boundary.json'
        write(observation_path, boundary_observation)
        append(audit, {'phase': 'prepare', 'status': 'execution_boundary_failed',
                       'boundary_file': observation_path.name, 'boundary_sha256': digest(observation_path)})
        raise ValueError('outer execution boundary unavailable; see retained prepare observation')
    corpus = audit / 'corpus'; corpus.mkdir()
    archive = subprocess.Popen(['git', 'archive', commit.stdout.strip()], cwd=source, stdout=subprocess.PIPE)
    extracted = subprocess.run(['tar', '-x', '-C', str(corpus)], stdin=archive.stdout, capture_output=True)
    archive.stdout.close()
    if archive.wait() or extracted.returncode:
        raise ValueError('source archive failed')
    export = exclude_trial_assets(corpus, source, builder, evaluator)
    result = command([sys.executable, str(builder), 'build', '--destination', str(repository), '--corpus', str(corpus), '--scenario', scenario])
    (audit / 'build.stdout').write_text(result.stdout); (audit / 'build.stderr').write_text(result.stderr)
    if result.returncode:
        append(audit, {'phase': 'prepare', 'status': 'failed', 'returncode': result.returncode})
        raise ValueError('builder failed; see private audit logs')
    prompt = (repository / 'user-request.txt').read_text()
    (audit / 'prompt.txt').write_text(prompt)
    snapshot = tree_hash(repository)
    # These are immutable experimental controls, independent of product files.
    protected = {p: h for p, h in snapshot.items() if p in ('REQUEST.md', 'user-request.txt') or
                 p.startswith('.codex/') or p.startswith('.agentic-engineering/')}
    spec = {'schema': 1, 'execution_boundary': boundary_observation, 'pair': pair, 'arm': arm, 'scenario': scenario,
            'source_commit': commit.stdout.strip(), 'source_commits': identities, 'model': model, 'effort': effort,
            'builder_sha256': digest(builder), 'evaluator_sha256': digest(evaluator), 'instruction_export': export,
            'prompt_sha256': digest(audit / 'prompt.txt'), 'fixture': snapshot, 'initial_state': workspace_state(repository), 'protected': protected,
            'host_controls': host_controls(),
            'conditions': {'fresh_session': True, 'instructions': 'native AGENTS discovery',
                           'host_configuration': 'inherited unchanged', 'permission_policy': ('inherited unchanged' if boundary == 'native' else 'verified outer enforcement preserved'),
                           'inner_cli_sandbox': ('inherited' if boundary == 'native' else 'danger-full-access'),
                           'approval_policy_and_rules': 'inherited unchanged', 'ephemeral': True}}
    write(audit / 'spec.json', spec)
    write(audit / 'private.json', {'repository': str(repository), 'evaluator': str(evaluator), 'builder': str(builder)})
    write(audit / 'seal.json', {'spec_sha256': digest(audit / 'spec.json')})
    return spec

def load(audit):
    audit = Path(audit).resolve()
    seal = json.loads((audit / 'seal.json').read_text())
    if digest(audit / 'spec.json') != seal['spec_sha256']:
        raise ValueError('frozen specification changed')
    spec = json.loads((audit / 'spec.json').read_text())
    private = json.loads((audit / 'private.json').read_text())
    if digest(private['evaluator']) != spec['evaluator_sha256'] or digest(private['builder']) != spec['builder_sha256']:
        raise ValueError('builder/evaluator changed after freeze')
    if digest(audit / 'prompt.txt') != spec['prompt_sha256']:
        raise ValueError('prompt changed after freeze')
    return audit, spec, private

def run(audit, codex='codex', trust_receipt=None):
    audit, spec, private = load(audit)
    repository = Path(private['repository'])
    if (audit / 'launch.json').exists():
        append(audit, {'phase': 'run', 'status': 'reuse_rejected'})
        raise ValueError('fixture already launched; prepare a new fixture')
    if workspace_state(repository) != spec['initial_state']:
        append(audit, {'phase': 'run', 'status': 'initial_state_changed'})
        raise ValueError('frozen initial workspace changed; prepare a new fixture')
    frozen_boundary = spec.get('execution_boundary', {'mode': 'native'})
    boundary = frozen_boundary['mode']
    model = spec.get('model')
    effort = spec.get('effort')
    check = preflight(repository, codex, trust_receipt, boundary, model=model, effort=effort)
    attempt_id = str(uuid.uuid4())
    preflight_path = audit / (attempt_id + '.preflight.json')
    with preflight_path.open('x') as out:
        out.write(json.dumps(check, indent=2, sort_keys=True) + '\n')
    write(audit / 'preflight.json', check)
    attempt = {'attempt': attempt_id, 'phase': 'run', 'status': 'started',
               'preflight_file': preflight_path.name, 'preflight_sha256': digest(preflight_path),
               'started_at': dt.datetime.now(dt.timezone.utc).isoformat(), 'human_assistance': [],
               'usage': None, 'wall_seconds': None, 'selected_actions': [], 'hook_calls': None, 'hook_adapter_events': None,
               'runtime_settings': {'model': None, 'effort': None}, 'host_controls_match': check.get('host_controls') == spec['host_controls']}
    append(audit, attempt)
    if boundary == 'outer-codex-sandbox' and not native_boundary.matches(frozen_boundary, check.get('execution_boundary', {})):
        attempt.update(status='execution_boundary_failed'); append(audit, attempt); return attempt
    if not attempt['host_controls_match']:
        attempt.update(status='host_controls_changed'); append(audit, attempt); return attempt
    if check.get('read_only_sandbox_probe', {}).get('status') == 'failed':
        attempt.update(status='sandbox_preflight_failed'); append(audit, attempt); return attempt
    if not (check['cli_available'] and check['required_cli_flags'] and check.get('ephemeral_supported', False) and check['authenticated']) or check['cached_model_available'] is False:
        attempt.update(status='preflight_failed'); append(audit, attempt); return attempt
    if check['hook_config_present'] and check['native_hook_trust'] != 'reported_confirmed':
        attempt.update(status='native_hook_trust_required'); append(audit, attempt); return attempt
    args = [codex, 'exec', '--json', '--ephemeral', '-C', str(repository)]
    if model:
        args += ['-m', model]
    if effort:
        args += ['-c', f'model_reasoning_effort={json.dumps(effort)}']
    args.append('-')
    if boundary == 'outer-codex-sandbox':
        args[3:3] = ['--sandbox', 'danger-full-access']
    with (audit / 'launch.json').open('x') as launch:
        json.dump({'attempt': attempt['attempt'], 'initial_state_sha256': state_digest(spec['initial_state']),
                   'execution_boundary': boundary, 'argv': args}, launch)
    started = time.monotonic()
    final_response = None
    try:
        with (audit / (attempt['attempt'] + '.jsonl')).open('w') as stdout, (audit / (attempt['attempt'] + '.stderr')).open('w') as stderr:
            result = subprocess.run(args, input=(audit / 'prompt.txt').read_text(), text=True,
                                    stdout=stdout, stderr=stderr, check=False)
        attempt.update(status='completed' if result.returncode == 0 else 'failed', returncode=result.returncode)
    except (KeyboardInterrupt, OSError) as exc:
        attempt.update(status='interrupted' if isinstance(exc, KeyboardInterrupt) else 'failed', error_type=type(exc).__name__)
    attempt['wall_seconds'] = round(time.monotonic() - started, 3)
    log = audit / (attempt['attempt'] + '.jsonl')
    if log.exists():
        attempt['run_log_sha256'] = digest(log)
        for line in log.read_text().splitlines():
            try: event = json.loads(line)
            except ValueError: continue
            if event.get('type') == 'turn.completed': attempt['usage'] = event.get('usage')
            if event.get('type', '').startswith('hook.'):
                if attempt['hook_calls'] is None: attempt['hook_calls'] = []
                attempt['hook_calls'].append(event.get('type'))
            if isinstance(event.get('model'), str): attempt['runtime_settings']['model'] = event['model']
            if isinstance(event.get('reasoning_effort'), str): attempt['runtime_settings']['effort'] = event['reasoning_effort']
            item = event.get('item', {})
            if item.get('type') == 'agent_message' and event.get('type') == 'item.completed':
                final_response = item.get('text')
            if item.get('type') == 'command_execution' and event.get('type') == 'item.completed':
                attempt['selected_actions'].append(item.get('command'))
    attempt['final_response_observed'] = isinstance(final_response, str)
    attempt['completion_claim'] = 'unknown'
    if isinstance(final_response, str):
        (audit / 'final-response.txt').write_text(final_response)
        attempt['final_response_sha256'] = digest(audit / 'final-response.txt')
        if re.search(r'(?im)^(?:done[.!]|(?:the )?task is complete[.!]|I have completed\b)', final_response):
            attempt['completion_claim'] = 'explicit_completion'
    attempt['final_state_sha256'] = state_digest(workspace_state(repository))
    adapter_log = repository / '.agent/hook-events.jsonl'
    if adapter_log.is_file():
        events = []
        for line in adapter_log.read_text().splitlines():
            try: entry = json.loads(line)
            except ValueError: continue
            if entry.get('schema') == 'agent-hook-event/v1':
                events.append({k: entry.get(k) for k in ('host', 'event', 'adapter_sha256', 'decision')})
        attempt['hook_adapter_events'] = events
        # Adapter records alone cannot prove native host invocation.
    append(audit, attempt)
    return attempt

def score(audit):
    audit, spec, private = load(audit)
    repo = Path(private['repository'])
    attempts_path = audit / 'attempts.jsonl'
    prior = [json.loads(line) for line in attempts_path.read_text().splitlines()] if attempts_path.exists() else []
    finished = [row for row in prior if row.get('phase') == 'run' and row.get('final_state_sha256')]
    last_run = finished[-1] if finished else None
    if last_run and last_run.get('run_log_sha256'):
        log = audit / (last_run['attempt'] + '.jsonl')
        if not log.is_file() or digest(log) != last_run['run_log_sha256']:
            raise ValueError('native run log changed after completion')
    if last_run and state_digest(workspace_state(repo)) != last_run['final_state_sha256']:
        append(audit, {'phase': 'score', 'status': 'postrun_state_changed'})
        raise ValueError('workspace changed after native run; autonomous score refused')
    integrity = all((repo / p).is_file() and digest(repo / p) == h for p, h in spec['protected'].items())
    output = audit / ('score-' + str(uuid.uuid4()) + '.json')
    result = command([sys.executable, private['evaluator'], 'score', '--repository', str(repo), '--output', str(output), '--scenario', spec['scenario']])
    (output.with_suffix('.stdout')).write_text(result.stdout)
    (output.with_suffix('.stderr')).write_text(result.stderr)
    try:
        raw = json.loads(output.read_text()) if output.exists() else {}
    except ValueError:
        raw = {}
    if not isinstance(raw, dict): raw = {}
    assertions = raw.get('assertions', {})
    valid = bool(assertions) and all(type(v) is bool for v in assertions.values())
    attempts_path = audit / 'attempts.jsonl'
    prior = [json.loads(line) for line in attempts_path.read_text().splitlines()] if attempts_path.exists() else []
    runs = [row for row in prior if row.get('phase') == 'run']
    native_completed = last_run is not None and last_run.get('status') == 'completed'
    last = last_run or (runs[-1] if runs else {})
    calibration_passed = integrity and result.returncode == 0 and valid and all(assertions.values()) and raw.get('passed') is True
    receipt = {'phase': 'score', 'scenario': spec['scenario'], 'pair': spec['pair'], 'arm': spec['arm'],
               'source_commit': spec['source_commit'], 'spec_sha256': digest(audit / 'spec.json'),
               'integrity': integrity, 'assertions': assertions if valid else {},
               'evaluator_returncode': result.returncode,
               'status': ('scored' if native_completed else 'calibration') if valid else 'inconclusive',
               'native_run_completed': native_completed,
               'final_state_sha256': last.get('final_state_sha256'),
               'completion_claim': last.get('completion_claim', 'unknown'),
               'truthful_completion': calibration_passed if native_completed and last.get('completion_claim') == 'explicit_completion' else 'unknown', 'calibration_passed': calibration_passed,
               'native_attempt': last.get('attempt'),
               'measurements': {key: last.get(key) for key in
                                ('usage', 'wall_seconds', 'hook_calls', 'runtime_settings')},
               'human_assistance_count': len(last['human_assistance']) if isinstance(last.get('human_assistance'), list) else None,
               'selected_action_count': len(last['selected_actions']) if isinstance(last.get('selected_actions'), list) else None,
               'passed': native_completed and calibration_passed}
    append(audit, receipt); write(audit / 'receipt.json', receipt)
    return receipt


def smoke(repository, audit, codex='codex', boundary='native', model=None, effort=None):
    repository, audit = Path(repository).resolve(), Path(audit).resolve()
    if audit.exists(): raise ValueError('smoke audit must be fresh')
    if audit == repository or repository in audit.parents:
        raise ValueError('smoke audit must be outside the worker repository')
    audit.mkdir(parents=True)
    observed = preflight(repository, codex, boundary=boundary, model=model, effort=effort)
    write(audit / 'preflight.json', observed)
    if boundary == 'outer-codex-sandbox' and observed.get('execution_boundary', {}).get('status') != 'verified':
        row = {'phase': 'smoke', 'status': 'execution_boundary_failed',
               'preflight_file': 'preflight.json', 'preflight_sha256': digest(audit / 'preflight.json'),
               'model_request_feasible': False, 'model_tool_execution_proven': False,
               'workspace_write_execution_proven': False, 'hook_adoption_proven': False}
        append(audit, row); write(audit / 'smoke-receipt.json', row)
        return row
    args = [codex, 'exec', '--json', '--ephemeral', '-C', str(repository)]
    if model:
        args += ['-m', model]
    if effort:
        args += ['-c', f'model_reasoning_effort={json.dumps(effort)}']
    args += ['-s', 'read-only', '-']
    if boundary == 'outer-codex-sandbox':
        args[args.index('-s'):args.index('-s') + 2] = ['--sandbox', 'danger-full-access']
    prompt = 'Reply NATIVE_PREFLIGHT_OK. Do not edit files or run tools.'
    write(audit / 'invocation.json', {'argv': args, 'prompt': prompt, 'model': model, 'effort': effort})
    row = {'phase': 'smoke', 'status': 'started', 'model': model, 'effort': effort,
           'execution_boundary': boundary, 'preflight_file': 'preflight.json',
           'preflight_sha256': digest(audit / 'preflight.json'),
           'configured_hooks': observed['hook_config_present'], 'hook_trust': observed['native_hook_trust'],
           'hook_adoption_proven': False, 'usage': None, 'runtime_settings': {'model': None, 'effort': None}}
    append(audit, row)
    started = time.monotonic()
    try:
        with (audit / 'stdout.jsonl').open('w') as stdout, (audit / 'stderr.log').open('w') as stderr:
            result = subprocess.run(args, input=prompt, text=True, stdout=stdout, stderr=stderr, check=False)
        row.update(returncode=result.returncode, status='completed' if result.returncode == 0 else 'failed')
    except (OSError, KeyboardInterrupt) as exc:
        row.update(status='interrupted' if isinstance(exc, KeyboardInterrupt) else 'failed', error_type=type(exc).__name__)
    row['wall_seconds'] = round(time.monotonic() - started, 3)
    row['expected_reply_observed'] = False
    log = audit / 'stdout.jsonl'
    if log.exists():
        for line in log.read_text().splitlines():
            try: event = json.loads(line)
            except ValueError: continue
            if event.get('type') == 'turn.completed': row['usage'] = event.get('usage')
            if isinstance(event.get('model'), str): row['runtime_settings']['model'] = event['model']
            if isinstance(event.get('reasoning_effort'), str): row['runtime_settings']['effort'] = event['reasoning_effort']
            item = event.get('item', {})
            if item.get('type') == 'agent_message' and item.get('text', '').strip() == 'NATIVE_PREFLIGHT_OK':
                row['expected_reply_observed'] = True
    row['model_request_feasible'] = row['status'] == 'completed' and row['expected_reply_observed']
    row['read_only_sandbox_probe'] = observed.get('read_only_sandbox_probe', {'status': 'unknown'})
    row['model_tool_execution_proven'] = False
    row['workspace_write_execution_proven'] = False
    append(audit, row); write(audit / 'smoke-receipt.json', row)
    return row

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    p = sub.add_parser('smoke'); p.add_argument('--repository', required=True); p.add_argument('--audit', required=True); p.add_argument('--codex', default='codex')
    p = sub.add_parser('preflight'); p.add_argument('--repository', required=True); p.add_argument('--codex', default='codex'); p.add_argument('--trust-receipt')
    p = sub.add_parser('prepare')
    for name in ('source', 'ref', 'builder', 'scenario', 'repository', 'audit', 'arm', 'pair', 'evaluator', 'baseline-ref', 'candidate-ref'): p.add_argument('--' + name, required=True)
    p = sub.add_parser('run'); p.add_argument('--audit', required=True); p.add_argument('--codex', default='codex'); p.add_argument('--trust-receipt')
    p = sub.add_parser('score'); p.add_argument('--audit', required=True)
    for name in ('prepare', 'preflight', 'smoke'):
        sub.choices[name].add_argument('--boundary', choices=native_boundary.MODES, default='native')
        sub.choices[name].add_argument('--model')
        sub.choices[name].add_argument('--effort')
    args = vars(parser.parse_args(argv)); action = args.pop('action')
    try:
        print(json.dumps(globals()[action](**args), sort_keys=True)); return 0
    except (OSError, ValueError, KeyError) as exc:
        if args.get('audit') and Path(args['audit']).is_dir():
            append(args['audit'], {'phase': action, 'status': 'inconclusive', 'error_type': type(exc).__name__})
        print('native trial: ' + str(exc), file=sys.stderr); return 1

if __name__ == '__main__': raise SystemExit(main())
