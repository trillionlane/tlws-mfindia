import importlib
import json
from pathlib import Path
import shlex
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
BASE = '6e074b0d32fe5923d8adba384d9784d08ae4afaa'


def test_packaged_ASGI_smoke_runs_actual_routes_without_external_IO():
    result = subprocess.run([sys.executable,
        str(ROOT/'scripts/smoke_dataset_read_api.py')],capture_output=True,text=True,check=True,cwd=ROOT)
    receipt = json.loads(result.stdout.splitlines()[-1])
    assert receipt['packaged_dataset_ASGI_entrypoint'] == 'PASS'
    assert receipt['database_connections'] == receipt['provider_requests'] == receipt['writes'] == 0


def test_default_core_image_command_selects_dataset_factory_and_retains_core_routes():
    command = json.loads(next(line[4:] for line in (ROOT/'Dockerfile').read_text().splitlines() if line.startswith('CMD ')))
    assert command[:2]==['sh','-c']
    argv = shlex.split(command[2])
    assert argv[:2]==['exec','uvicorn'] and '--factory' in argv
    module,name = argv[2].split(':')
    app = getattr(importlib.import_module(module),name)('postgresql://fixture:fixture@127.0.0.1:1/fixture')
    from mfdataindia.api.app import create_app as core
    original = core('postgresql://fixture:fixture@127.0.0.1:1/fixture')
    paths = {r.path for r in app.routes}
    assert {r.path for r in original.routes} <= paths
    assert {'/api/datasets/v1','/api/datasets/v1/{dataset_id}',
            '/api/datasets/v1/{dataset_id}/rows','/api/datasets/v1/{dataset_id}/content/{column}'} <= paths


def test_packaged_smoke_loads_the_actual_inspected_image_command(tmp_path):
    raw = next(line[4:] for line in (ROOT/'Dockerfile').read_text().splitlines() if line.startswith('CMD '))
    path = tmp_path/'image-command.json'
    path.write_text(raw)
    result = subprocess.run([sys.executable,str(ROOT/'scripts/smoke_dataset_read_api.py'),
        '--image-command-json',str(path)],capture_output=True,text=True,check=True,cwd=ROOT)
    assert json.loads(result.stdout.splitlines()[-1])['default_image_command_verified'] is True
    prior = subprocess.check_output(['git','show',BASE+':Dockerfile'],cwd=ROOT,text=True)
    path.write_text(next(line[4:] for line in prior.splitlines() if line.startswith('CMD ')))
    refused = subprocess.run([sys.executable,str(ROOT/'scripts/smoke_dataset_read_api.py'),
        '--image-command-json',str(path)],capture_output=True,text=True,cwd=ROOT)
    assert refused.returncode != 0
