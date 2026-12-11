"""Focused real-PG PR evidence. Never FULL acceptance or release admission."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

import pytest
from ci_routine_policy import canonical, digest

LIMIT = 128 * 1024 * 1024


def write(path, value):
    raw = canonical(value)
    if len(raw) > LIMIT:
        raise ValueError('coverage evidence exceeds bound')
    with Path(path).open('xb') as stream:
        stream.write(raw)
    return hashlib.sha256(raw).hexdigest()


def read(path):
    path = Path(path)
    if path.is_symlink() or path.stat().st_size > LIMIT:
        raise ValueError('invalid coverage inventory')
    return json.loads(path.read_bytes())


class Selection:
    def __init__(self, expected=None, modules=(), native=()):
        self.expected, self.modules, self.native = expected, frozenset(modules), frozenset(native)
        self.inventory, self.selected, self.omitted, self.reports = None, [], [], {}
        self.nonpassing_reports = []

    @pytest.hookimpl(trylast=True)
    def pytest_collection_modifyitems(self, config, items):
        rows = sorted([{'id':item.nodeid, 'module':item.nodeid.split('::')[0],
                        'native':item.get_closest_marker('postgres') is not None} for item in items],
                      key=lambda row:row['id'])
        if not rows or len({row['id'] for row in rows}) != len(rows):
            raise pytest.UsageError('empty/duplicate complete inventory')
        self.inventory = rows
        if self.expected is None:
            return
        if rows != self.expected:
            raise pytest.UsageError('changed/unstable complete inventory; FULL required')
        if not self.modules <= {row['module'] for row in rows}:
            raise pytest.UsageError('required complete module missing')
        if not self.native or not self.native <= {row['module'] for row in rows if row['native']}:
            raise pytest.UsageError('required real native module missing')
        selected, omitted = [], []
        for item in items:
            (selected if item.nodeid.split('::')[0] in self.modules else omitted).append(item)
        self.selected = sorted(item.nodeid for item in selected)
        self.omitted = sorted(item.nodeid for item in omitted)
        items[:] = selected
        config.hook.pytest_deselected(items=omitted)

    def pytest_runtest_logreport(self, report):
        self.reports.setdefault(report.nodeid, {})[report.when] = report.outcome
        if report.outcome != 'passed':
            self.nonpassing_reports.append({'id':report.nodeid,'when':report.when,'outcome':report.outcome})

    def completed(self):
        # No missing calls, setup/teardown failure, or skipped native/unit coverage.
        return bool(self.selected) and not self.nonpassing_reports and set(self.reports) == set(self.selected) and all(
            stages == {'setup':'passed', 'call':'passed', 'teardown':'passed'}
            for stages in self.reports.values())


def postgres_identity():
    import psycopg
    from psycopg.conninfo import conninfo_to_dict
    dsn = os.environ.get('MF_TEST_DSN', '')
    info = conninfo_to_dict(dsn)
    if any(info.get(k) != value for k, value in {
            'host':'127.0.0.1', 'port':'55521', 'dbname':'mfdataindia_test', 'user':'postgres'}.items()):
        raise ValueError('existing disposable CI PostgreSQL transport required')
    with psycopg.connect(dsn, connect_timeout=5) as conn:
        conn.execute('SET TRANSACTION READ ONLY')
        row = conn.execute("SELECT current_setting('server_version_num')::int, current_database()").fetchone()
    if not 180000 <= row[0] < 190000 or row[1] != 'mfdataindia_test':
        raise ValueError('real disposable PostgreSQL 18 required')
    return {'version_num':row[0], 'database':row[1], 'transport':'existing CI loopback service'}


def child(args):
    root = Path(args.root).resolve()
    os.chdir(root)
    # The script itself is checked-out trusted BASE source; application/tests are
    # imported from the selected root. Separate processes prevent cache mixing.
    sys.path[:0] = [str(root/'src'), str(root/'scripts'), str(root/'tests')]
    if args.operation == 'collect':
        plugin = Selection()
        code = int(pytest.main(['tests/', '--collect-only', '-qq'], plugins=[plugin]))
        if code or plugin.inventory is None:
            return code or 5
        write(args.output, plugin.inventory)
        return 0
    spec = read(args.spec)
    pg = postgres_identity()
    plugin = Selection(read(args.inventory), spec['tests'], spec['native'])
    started = time.monotonic()
    code = int(pytest.main(['tests/', '-q', '--durations=25'], plugins=[plugin]))
    complete = code == 0 and plugin.completed()
    write(args.output, {'exit_code':code, 'complete':complete, 'postgres':pg,
        'seconds':round(time.monotonic()-started, 3), 'selected':plugin.selected,
        'omitted':[{'id':node, 'reason':'outside closed '+spec['id']+' profile'} for node in plugin.omitted],
        'reports':plugin.reports, 'nonpassing_reports':plugin.nonpassing_reports, 'full_inventory_sha256':digest(plugin.inventory)})
    return 0 if complete else (code or 5)


def invoke(argv, *, root, timeout, quiet=False):
    env = dict(os.environ, PYTHONPATH=str(root/'src')+os.pathsep+str(root/'scripts'))
    # Native fixtures use only the workflow's existing disposable PostgreSQL.
    subprocess.run(argv, cwd=root, env=env, timeout=timeout, check=True,
                   stdout=subprocess.DEVNULL if quiet else None)


def run(plan, evidence):
    from ci_risk_policy import ROOT, environment_plan, verify_plan
    evidence = Path(evidence)
    if evidence.exists() or verify_plan(environment_plan()) != plan:
        raise ValueError('stale/changed routine plan or existing receipt')
    if plan['event'] != 'pull_request' or plan['mode'] != 'targeted' or 'routine' not in plan:
        raise ValueError('closed PR-only routine plan required')
    routine = plan['routine']
    receipt = {'format':'mfdata-routine-pr-evidence-v1', 'authority':'NON_RELEASE',
        'full_native_acceptance':False, 'full_postgresql_pytest_suite':'NOT_RUN',
        'independent_exact_head_review':'PENDING_SEPARATE_REVIEW',
        'early_focused_partition':'NOT_RUN_AS_A_COMPLETE_PARTITION',
        'plan':plan, 'plan_sha256':digest(plan),
        'context':{key:os.environ.get(key) for key in ('GITHUB_REPOSITORY', 'GITHUB_WORKFLOW',
            'GITHUB_EVENT_NAME', 'GITHUB_REF', 'GITHUB_RUN_ID', 'GITHUB_RUN_ATTEMPT', 'GITHUB_SHA',
            'GITHUB_REPOSITORY_ID', 'GITHUB_WORKFLOW_REF', 'GITHUB_WORKFLOW_SHA', 'GITHUB_JOB')},
        'observed_at':datetime.now(timezone.utc).isoformat(), 'outcome':'FAILED'}
    started = time.monotonic()
    result = 1
    try:
        with tempfile.TemporaryDirectory(prefix='mfdata-ci-trusted-base-') as name:
            temp = Path(name)
            base = temp/'base'
            # Local Git objects only. Never fetch, install dependencies, or reuse
            # candidate-supplied profile/runner code as base authority.
            subprocess.run(['git','clone','--quiet','--shared','--no-checkout',str(ROOT),str(base)],
                           check=True, timeout=30)
            subprocess.run(['git','-C',str(base),'checkout','--quiet','--detach',plan['base']],
                           check=True, timeout=30)
            trusted = base/'scripts/run_ci_routine.py'
            for path in ('scripts/run_ci_routine.py','scripts/ci_routine_policy.py'):
                expected = subprocess.check_output(['git','show',plan['base']+':'+path],cwd=ROOT)
                if (base/path).read_bytes() != expected:
                    raise ValueError('trusted base runner bytes differ')
            base_inventory, candidate_inventory = temp/'base.json', temp/'candidate.json'
            for root, output in ((base,base_inventory),(ROOT,candidate_inventory)):
                invoke([sys.executable,str(trusted),'collect','--root',str(root),'--output',str(output)],
                       root=root, timeout=120, quiet=True)
            old, current = read(base_inventory), read(candidate_inventory)
            receipt.update(base_inventory=old, inventory=current,
                           base_inventory_sha256=digest(old), inventory_sha256=digest(current))
            if old != current:
                raise ValueError('base/candidate test inventory differs; FULL required')
            spec, outcome = temp/'profile.json', temp/'execution.json'
            write(spec, routine['profile'])
            try:
                invoke([sys.executable,str(trusted),'execute','--root',str(ROOT),
                    '--inventory',str(candidate_inventory),'--spec',str(spec),'--output',str(outcome)],
                    root=ROOT, timeout=900)
            finally:
                if outcome.exists():
                    receipt['execution'] = read(outcome)
            if verify_plan(environment_plan()) != plan:
                raise ValueError('source/head/base/plan drift during execution')
            receipt['outcome'], result = 'PASSED_FOCUSED_ONLY', 0
    except (ValueError, KeyError, OSError, subprocess.SubprocessError):
        # Never retry, silently run FULL, or turn partial/skipped proof green.
        receipt['outcome'] = 'FAILED_FULL_REVIEW_REQUIRED'
    receipt['total_seconds'] = round(time.monotonic()-started, 3)
    fingerprint = write(evidence, receipt)
    print('Routine PR evidence: '+str(evidence)+' sha256='+fingerprint+
          ' full_native_acceptance=false authority=NON_RELEASE')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('operation', choices=['collect','execute'])
    parser.add_argument('--root', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--inventory')
    parser.add_argument('--spec')
    return child(parser.parse_args())


if __name__ == '__main__':
    raise SystemExit(main())
