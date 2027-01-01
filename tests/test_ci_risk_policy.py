"""Provider-free routing, failure propagation, gate and workflow guards."""

from copy import deepcopy
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import ci_risk_policy as policy  # noqa: E402
import run_ci_targeted as targeted  # noqa: E402


@pytest.mark.parametrize('paths,expected', [
    (['README.md'], 'docs'), (['docs/guide.md'], 'docs'),
    (['docs/deep/a.md', 'README.md'], 'docs'),
    (['src/mfdataindia/web/index.js'], 'targeted'),
    (['docs/guide.md', 'src/mfdataindia/web/style.css'], 'targeted'),
    (['src/mfdataindia/web/new.js'], 'full'), (['AGENTS.md'], 'full'),
    (['docs/authority.json'], 'full'), (['docs/source.yaml'], 'full'),
    (['docs/RESEARCH.md'], 'full'), (['docs/DEPLOYMENT.md'], 'full'),
    (['docs/evidence/new.md'], 'full'), (['docs/runbooks/new.md'], 'full'),
    (['README.md', 'docs/NAV_CORRECTION_RUNBOOK.md'], 'full'),
    (['src/mfdataindia/api/app.py'], 'full'), (['sql/001.sql'], 'full'),
    (['pyproject.toml'], 'full'), (['uv.lock'], 'full'),
    (['scripts/ci_risk_policy.py'], 'full'), (['.github/workflows/verify.yml'], 'full'),
    (['src/mfdataindia/review/broad_reader_policy.py'], 'full'),
    (['src/mfdataindia/ingest/amfi_navall.py'], 'full'),
    (['tests/test_postgres_integration.py'], 'full'),
    (['README.md', 'unknown.py'], 'full'), ([], 'full'),
])
def test_risk_routes_only_exact_reviewed_paths(paths, expected):
    assert policy.classify(paths) == expected


@pytest.mark.parametrize('path', ['/docs/a.md', '../README.md', 'docs/../a.md',
                                  './README.md', 'docs//a.md', 'docs/a\x00.md', 'docs\\a.md'])
def test_ambiguous_paths_rejected(path):
    with pytest.raises(ValueError):
        policy.classify([path])


@pytest.mark.parametrize('path', ['README.md', *sorted(policy.WEB)])
def test_nonregular_or_executable_never_downgraded(path):
    assert policy.classify([path], regular=False) == 'full'


def test_rename_deletion_and_status_malformed_cannot_disappear():
    assert policy.changed_paths(b'D\0sql/old.sql\0A\0docs/new.md\0') == ['docs/new.md', 'sql/old.sql']
    assert policy.classify(policy.changed_paths(b'D\0sql/old.sql\0A\0docs/new.md\0')) == 'full'
    for raw in (b'R100\0old\0new\0', b'M\0README.md', b'M\0README.md\0M\0README.md\0', b'M\0\xff\0'):
        with pytest.raises((ValueError, UnicodeError)):
            policy.changed_paths(raw)


def git_at(root, *args):
    return subprocess.check_output(['git', *args], cwd=root, stderr=subprocess.DEVNULL).decode().strip()


@pytest.fixture
def git_repo(tmp_path):
    git_at(tmp_path, 'init', '-b', 'main')
    git_at(tmp_path, 'config', 'user.email', 'fixture@example.invalid')
    git_at(tmp_path, 'config', 'user.name', 'CI fixture')
    (tmp_path / 'README.md').write_text('base\n')
    git_at(tmp_path, 'add', '.')
    git_at(tmp_path, 'commit', '-m', 'base')
    return tmp_path


def pr_event(base, head):
    return {'pull_request': {'base': {'sha': base, 'ref': 'main'}, 'head': {'sha': head}}}


@pytest.mark.parametrize('change,expected', [('docs', 'docs'), ('rename-risk', 'full'),
                                            ('symlink', 'full'), ('executable', 'full'), ('delete', 'full')])
def test_actual_git_objects_bind_plan_and_classify_both_rename_paths(git_repo, change, expected):
    root = git_repo
    base = git_at(root, 'rev-parse', 'HEAD')
    if change == 'rename-risk':
        (root / 'README.md').rename(root / 'script.py')
    elif change == 'symlink':
        (root / 'README.md').unlink()
        (root / 'README.md').symlink_to('somewhere')
    elif change == 'executable':
        (root / 'README.md').chmod(0o755)
    elif change == 'delete':
        (root / 'README.md').unlink()
        (root / 'keep.txt').write_text('unchanged unrelated seed')
        # Keep new unknown path out of diff by including it in the base commit.
        git_at(root, 'add', 'keep.txt')
        git_at(root, 'commit', '-m', 'unrelated base')
        base = git_at(root, 'rev-parse', 'HEAD')
    else:
        (root / 'README.md').write_text('updated prose\n')
    git_at(root, 'add', '-A')
    git_at(root, 'commit', '-m', 'candidate')
    head = git_at(root, 'rev-parse', 'HEAD')
    value = policy.plan('pull_request', pr_event(base, head), head, root=root)
    assert value['mode'] == expected and value['head'] == value['checkout'] == head
    if change == 'rename-risk':
        assert value['paths'] == ['README.md', 'script.py']
    for event in ('push', 'workflow_dispatch'):
        assert policy.plan(event, {'ref': 'refs/heads/main', 'after': head}, head, root=root)['mode'] == 'full'
    with pytest.raises(ValueError):
        policy.plan('pull_request', pr_event(base, head), '0' * 40, root=root)
    with pytest.raises(subprocess.CalledProcessError):
        policy.plan('pull_request', pr_event('f' * 40, head), head, root=root)


@pytest.mark.parametrize('event', ['pull_request_target', 'schedule', 'workflow_run', 'push'])
def test_unknown_event_or_wrong_branch_is_not_a_fast_fallback(git_repo, event):
    head = git_at(git_repo, 'rev-parse', 'HEAD')
    with pytest.raises(ValueError):
        policy.plan(event, {'ref': 'refs/heads/other', 'after': head}, head, root=git_repo)


@pytest.mark.parametrize('defect', ['missing', 'badsha', 'upper_sha', 'branch', 'push_sha', 'oversize'])
def test_malformed_event_never_defaults_to_docs(git_repo, tmp_path, defect):
    head = git_at(git_repo, 'rev-parse', 'HEAD')
    event = pr_event(head, head)
    name = 'pull_request'
    if defect == 'missing':
        event = {}
    elif defect == 'badsha':
        event['pull_request']['head']['sha'] = '--malicious'
    elif defect == 'upper_sha':
        event['pull_request']['head']['sha'] = 'A' * 40
    elif defect == 'branch':
        event['pull_request']['base']['ref'] = 'other'
    elif defect == 'push_sha':
        name, event = 'push', {'ref': 'refs/heads/main', 'after': 'f' * 40}
    event_file = tmp_path / 'event.json'
    event_file.write_text(json.dumps(event) if defect != 'oversize' else ' ' * (4 * 1024 * 1024 + 1))
    with pytest.raises((ValueError, KeyError)):
        policy.environment_plan({'GITHUB_EVENT_PATH': str(event_file), 'GITHUB_SHA': head,
                                 'GITHUB_EVENT_NAME': name}, root=git_repo)


def test_prose_checks_no_dependencies_database_or_build_and_fails_on_scan_errors(git_repo, monkeypatch):
    head = git_at(git_repo, 'rev-parse', 'HEAD')
    value = {'mode': 'docs', 'paths': ['README.md'], 'base': head, 'head': head}
    policy.docs_checks(value, root=git_repo)
    (git_repo / 'README.md').write_bytes(b'invalid\x00prose')
    with pytest.raises(ValueError, match='NUL'):
        policy.docs_checks(value, root=git_repo)
    (git_repo / 'README.md').write_text('valid\n')
    calls = []
    def run(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=2)
    monkeypatch.setattr(policy.subprocess, 'run', run)
    with pytest.raises(ValueError, match='credential scan'):
        policy.docs_checks(value, root=git_repo)
    assert calls[0][:3] == ['git', 'diff', '--check'] and calls[1][:2] == ['git', 'grep']


@pytest.mark.parametrize('defect', ['result', 'mode', 'binding', 'missing'])
def test_failed_cancelled_missing_or_stale_planner_fails_closed(defect):
    value = {'mode': 'full', 'head': 'a' * 40}
    env = {'CI_PLAN_RESULT': 'success', 'CI_MODE': 'full', 'CI_BINDING': policy.digest(value)}
    assert policy.verify_plan(value, env) == value
    if defect == 'result':
        env['CI_PLAN_RESULT'] = 'cancelled'
    elif defect == 'mode':
        env['CI_MODE'] = 'docs'
    elif defect == 'binding':
        env['CI_BINDING'] = '0' * 64
    else:
        env = {}
    with pytest.raises(ValueError):
        policy.verify_plan(value, env)


MANIFEST = json.loads(policy.INVENTORY.read_text())


def outcomes(job, mode):
    required = policy.required_ids(job, mode, MANIFEST)
    required['policy'] = True
    if job == 'tests':
        required['coverage'] = True
    required['reduced'] = mode != 'full' if job == 'tests' else mode == 'docs'
    return {key: {'outcome': 'success' if needed else 'skipped',
                  'conclusion': 'success' if needed else 'skipped'} for key, needed in required.items()}


@pytest.mark.parametrize('job', ['tests', 'verify'])
@pytest.mark.parametrize('mode', ['full', 'targeted', 'docs'])
def test_required_gate_accepts_only_exact_mode_step_outcomes(job, mode):
    good = outcomes(job, mode)
    policy.gate(job, mode, good, MANIFEST)
    for key in good:
        for wrong in ('failure', 'cancelled', 'unknown', 'success' if good[key]['outcome'] == 'skipped' else 'skipped'):
            changed = deepcopy(good)
            changed[key]['outcome'] = wrong
            with pytest.raises(ValueError):
                policy.gate(job, mode, changed, MANIFEST)
        changed = deepcopy(good)
        changed[key]['conclusion'] = 'success' if good[key]['conclusion'] == 'skipped' else 'skipped'
        with pytest.raises(ValueError):
            policy.gate(job, mode, changed, MANIFEST)
        changed = deepcopy(good)
        del changed[key]
        with pytest.raises(ValueError):
            policy.gate(job, mode, changed, MANIFEST)
    with pytest.raises(ValueError):
        policy.gate(job, mode, {**good, 'unknown': good['policy']}, MANIFEST)


def load_workflow():
    return yaml.load((ROOT / '.github/workflows/verify.yml').read_text(), Loader=yaml.BaseLoader)


def render_authored_gate_projection(job, context):
    """Evaluate only the two exact JSON expression shapes used by our workflow."""
    template = load_workflow()['jobs'][job]['steps'][-1]['env']['CI_STEPS']
    if template == '${{ toJSON(steps) }}':
        return json.loads(json.dumps(context))
    for key in [*[row['id'] for row in MANIFEST[job]], 'policy', 'reduced', *(['coverage'] if job == 'tests' else [])]:
        expression = '${{ toJSON(steps.' + key + ') }}'
        assert template.count(expression) == 1
        template = template.replace(expression, json.dumps(context.get(key)))
    assert '${{' not in template
    return json.loads(template)


@pytest.mark.parametrize('job', ['tests', 'verify'])
@pytest.mark.parametrize('mode', ['full', 'targeted', 'docs'])
def test_real_service_context_projects_every_authored_step_and_keeps_gate_strict(job, mode):
    authored = outcomes(job, mode)
    authored['original_0']['outputs'] = {'escaped': '"quoted"\nnot JSON injection'}
    # The retained failed native run has this runner-generated service entry.
    # Its opaque ID is deliberately NOT a validator allowlist or predicate.
    context = {'223532dba0f241a2b61aa9707550efbb': {
        'outputs': {}, 'outcome': 'success', 'conclusion': 'success'}, **deepcopy(authored)}
    projected = render_authored_gate_projection(job, context)
    policy.gate(job, mode, projected, MANIFEST)
    assert projected == authored
    for key in authored:
        missing = deepcopy(context)
        del missing[key]
        with pytest.raises((ValueError, AttributeError)):
            policy.gate(job, mode, render_authored_gate_projection(job, missing), MANIFEST)
        for field in ('outcome', 'conclusion'):
            for bad in ('failure', 'cancelled', 'unknown'):
                wrong = deepcopy(context)
                wrong[key][field] = bad
                with pytest.raises(ValueError):
                    policy.gate(job, mode, render_authored_gate_projection(job, wrong), MANIFEST)
    # gate() itself still rejects every unaccounted projected authored entry.
    with pytest.raises(ValueError):
        policy.gate(job, mode, {**projected, 'unreviewed_authored_step': authored['policy']}, MANIFEST)


def synthetic_full_jobs():
    result = [{'name': 'Plan CI coverage', 'status': 'completed', 'conclusion': 'success',
               'steps': [{'name': name, 'status': 'completed', 'conclusion': 'success'}
                         for name in ['Classify exact change', 'CI plan: full']]}]
    for job, label in [('tests', 'PostgreSQL tests, contracts, and audit'), ('verify', 'Test, audit, and build')]:
        result.append({'name': label, 'status': 'completed', 'conclusion': 'success',
            'steps': [{'name': name, 'status': 'completed',
                       'conclusion': 'skipped' if name == 'Run reduced PR checks' else 'success'}
                      for name in [*[r['label'] for r in MANIFEST[job]], 'Validate CI plan',
                                   'Run reduced PR checks', 'CI policy admitted: full']]})
    return result


@pytest.mark.parametrize('label', [
    'Initialize containers', 'Stop containers', 'Post Run actions/setup-python@v5'])
@pytest.mark.parametrize('conclusion', ['success', 'failure', 'cancelled', 'skipped'])
def test_full_admission_checks_every_runner_service_lifecycle_step(label, conclusion):
    jobs = synthetic_full_jobs()
    jobs[1]['steps'].append({'name': label, 'status': 'completed', 'conclusion': conclusion})
    if conclusion == 'success':
        assert policy.require_full_policy_jobs(jobs)['policy'] == 'full'
    else:
        with pytest.raises(ValueError):
            policy.require_full_policy_jobs(jobs)


@pytest.mark.parametrize('defect', ['none', 'planner_fail', 'docs', 'duplicate', 'missing',
                                   'partial_pg', 'unexpected_skip', 'reduced_ran', 'false_marker'])
def test_full_admission_never_substitutes_targeted_or_partial_proof(defect):
    jobs = synthetic_full_jobs()
    if defect == 'planner_fail':
        jobs[0]['conclusion'] = 'failure'
    elif defect == 'docs':
        jobs[0]['steps'][-1]['name'] = 'CI plan: docs'
    elif defect == 'duplicate':
        jobs[-1] = deepcopy(jobs[1])
    elif defect == 'missing':
        jobs[1]['steps'].pop(6)
    elif defect == 'partial_pg':
        jobs[1]['steps'][6]['conclusion'] = 'cancelled'
    elif defect == 'unexpected_skip':
        jobs[2]['steps'][3]['conclusion'] = 'skipped'
    elif defect == 'reduced_ran':
        jobs[1]['steps'][-2]['conclusion'] = 'success'
    elif defect == 'false_marker':
        jobs[1]['steps'][-1]['name'] = 'CI policy admitted: targeted'
    if defect == 'none':
        assert policy.require_full_policy_jobs(jobs)['policy'] == 'full'
        spec = spec_from_file_location('new_full_admission', ROOT / 'scripts/prepush_fs13.py')
        pre = module_from_spec(spec)
        spec.loader.exec_module(pre)
        pre_jobs = deepcopy(jobs) + [{
            'name': 'Release admission', 'status': 'completed', 'conclusion': 'success',
            'steps': [{'name': name, 'status': 'completed', 'conclusion': 'success'}
                      for name in ('Build exact release-admission decision',
                                   'Retain the current-attempt admission result')],
        }]
        doc = {'databaseId': 123, 'headSha': 'a' * 40, 'name': 'Verify',
               'status': 'completed', 'conclusion': 'success', 'jobs': pre_jobs}
        assert pre.require_whole_verify(doc, run_id=123, head_sha='a' * 40)['policy'] == 'full'
    else:
        with pytest.raises(ValueError):
            policy.require_full_policy_jobs(jobs)


class Item:
    def __init__(self, nodeid, pg=False):
        self.nodeid, self.pg = nodeid, pg

    def get_closest_marker(self, name):
        assert name == 'postgres'
        return object() if self.pg else None


def test_targeted_keeps_all_units_and_entire_mapped_native_module_in_original_order():
    cases = [Item('tests/unit.py::one'), Item('tests/test_postgres_integration.py::one', True),
             Item('tests/other_pg.py::other', True), Item('tests/unit.py::two'),
             Item('tests/test_postgres_integration.py::two', True)]
    items, deselected = list(cases), []
    plugin = targeted.Targeted()
    plugin.pytest_collection_modifyitems(SimpleNamespace(hook=SimpleNamespace(
        pytest_deselected=lambda items: deselected.extend(items))), items)
    assert items == [cases[i] for i in [0, 1, 3, 4]] and deselected == [cases[2]]
    assert plugin.inventory['all'] == [c.nodeid for c in cases]
    assert plugin.inventory['selected_native'] == [cases[1].nodeid, cases[4].nodeid]
    for broken in ([], [cases[0]], [cases[1], cases[1]]):
        with pytest.raises(pytest.UsageError):
            targeted.Targeted().pytest_collection_modifyitems(None, broken)


@pytest.mark.parametrize('code', [0, 1, 2, 5])
def test_targeted_runner_exit_codes_and_non_targeted_denial(monkeypatch, tmp_path, code):
    receipt = tmp_path / 'targeted.json'
    monkeypatch.setattr(sys, 'argv', ['run_ci_targeted.py', '--evidence', str(receipt)])
    monkeypatch.setattr(targeted, 'environment_plan', lambda: {'mode': 'targeted'})
    monkeypatch.setattr(targeted, 'verify_plan', lambda v: v)
    def run(args, plugins):
        assert args == ['tests/', '-q', '--durations=50', '--durations-min=0.1']
        plugins[0].inventory = {'all': ['unit', 'native']}
        return code
    monkeypatch.setattr(targeted.pytest, 'main', run)
    assert targeted.main() == code
    assert receipt.exists() == (code == 0)
    if receipt.exists():
        assert json.loads(receipt.read_text())['full_native_acceptance'] is False
        receipt.unlink()
    monkeypatch.setattr(targeted, 'environment_plan', lambda: {'mode': 'full'})
    with pytest.raises(ValueError):
        targeted.main()


def test_targeted_stale_receipt_and_missing_collection_fail_without_success(monkeypatch, tmp_path):
    receipt = tmp_path / 'targeted.json'
    receipt.write_text('previous immutable evidence')
    monkeypatch.setattr(sys, 'argv', ['run_ci_targeted.py', '--evidence', str(receipt)])
    monkeypatch.setattr(targeted, 'environment_plan', lambda: pytest.fail('no plan read with stale receipt'))
    with pytest.raises(SystemExit) as error:
        targeted.main()
    assert error.value.code == 2 and receipt.read_text() == 'previous immutable evidence'
    receipt.unlink()
    monkeypatch.setattr(targeted, 'environment_plan', lambda: {'mode': 'targeted'})
    monkeypatch.setattr(targeted, 'verify_plan', lambda value: value)
    monkeypatch.setattr(targeted.pytest, 'main', lambda *a, **kw: 0)
    assert targeted.main() == 5 and not receipt.exists()


@pytest.mark.parametrize('head', ['d05ee537d38a0c3afbd93719c7dce119f8be28f8', 'b' * 40])
def test_current_and_future_heads_never_admit_legacy_two_job_metadata(head):
    spec = spec_from_file_location('strict_current_admission', ROOT / 'scripts/prepush_fs13.py')
    pre = module_from_spec(spec)
    spec.loader.exec_module(pre)
    doc = {'databaseId': 123, 'headSha': head, 'name': 'Verify', 'status': 'completed',
           'conclusion': 'success', 'jobs': [
               {'name': name, 'status': 'completed', 'conclusion': 'success',
                'steps': [{'name': 'synthetic', 'status': 'completed', 'conclusion': 'success'}]}
               for name in sorted(pre.JOBS)]}
    with pytest.raises(ValueError):
        pre.require_whole_verify(doc, run_id=123, head_sha=head)


@pytest.mark.parametrize('jobs', [None, {}, 'invalid', [None, None, None],
                                  [{'name': 'Plan CI coverage'}]])
def test_malformed_job_inventory_is_never_admitted(jobs):
    with pytest.raises(ValueError):
        policy.require_full_policy_jobs(jobs)
