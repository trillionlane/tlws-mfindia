"""Real factory/exporter boundaries with no provider, secret or DB connection."""
from contextlib import asynccontextmanager, nullcontext
from importlib.util import module_from_spec, spec_from_file_location
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from mfdataindia.nse import read_app, paired_reads as reads
from mfdataindia.tagging.values_app import create_app as before

ROOT = Path(__file__).resolve().parents[1]


def exporter():
    spec = spec_from_file_location('paired_export_test', ROOT / 'scripts/export_nse_paired_openapi.py')
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_actual_factories_keep_default_and_existing_contracts_exact():
    old = before('offline').openapi()
    disabled = read_app.create_app('offline').openapi()
    enabled = read_app.create_enabled_app('offline').openapi()
    assert disabled == old
    assert all(enabled['paths'][key] == value for key, value in old['paths'].items())
    assert {p for p in enabled['paths'] if p.startswith(reads.PREFIX)} == {
        '/api/nse/v2/funds/{code}', '/api/nse/v2/families/{tlws_mf_id}'}
    assert exporter().contract(enabled) == json.loads(
        (ROOT / 'contracts/mfdataindia-nse-paired-v2.json').read_text())
    assert all(set(operations) == {'get'} for path, operations in enabled['paths'].items()
               if path.startswith(reads.PREFIX))
    with pytest.raises(ValueError, match='CONFIGURATION'):
        read_app.create_app('offline', enable_paired_reads='true')


def test_exporter_actual_main_and_check_never_open_pool(monkeypatch, tmp_path):
    from psycopg_pool import ConnectionPool
    def fail(*args, **kwargs):
        pytest.fail('contract export opened a database connection')
    monkeypatch.setattr(ConnectionPool, 'open', fail)
    monkeypatch.setattr(ConnectionPool, 'connection', fail)
    module = exporter()
    output = tmp_path / 'contract.json'
    assert module.main(['--output', str(output)]) == 0
    first = output.read_bytes()
    assert module.main(['--output', str(output), '--check']) == 0
    assert module.main(['--output', str(output)]) == 0
    assert output.read_bytes() == first
    output.write_text('{}')
    with pytest.raises(SystemExit) as caught:
        module.main(['--output', str(output), '--check'])
    assert caught.value.code == 1


def test_every_openapi_ref_is_local_and_resolved():
    document = exporter().contract(read_app.create_enabled_app('offline').openapi())
    def visit(value):
        if isinstance(value, dict):
            if '$ref' in value:
                ref = value['$ref']
                assert ref.startswith('#/components/schemas/')
                assert ref.rsplit('/', 1)[1] in document['components']['schemas']
            for child in value.values():
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
    visit(document)


def test_enabled_lifespan_verifies_direct_reader_and_closes_base_on_failure(monkeypatch):
    events = []
    class Connection:
        def execute(self, query):
            events.append(query)
        def transaction(self):
            return nullcontext()
    @asynccontextmanager
    async def base_lifespan(app):
        events.append('base-open')
        app.state.db_pool = SimpleNamespace(connection=lambda: nullcontext(Connection()))
        try:
            yield
        finally:
            events.append('base-close')
    monkeypatch.setattr(read_app, 'create_values_app', lambda dsn: FastAPI(lifespan=base_lifespan))
    monkeypatch.setattr(reads, 'verify_access', lambda conn: events.append('verify-reader'))
    with TestClient(read_app.create_enabled_app('offline')):
        assert events[-1] == 'verify-reader'
    assert events[-1] == 'base-close'
    assert events.count('verify-reader') == 1
    assert events[1] == 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'
    assert "statement_timeout='10s'" in events[2] and "lock_timeout='5s'" in events[2]
    events.clear()
    def fail(conn):
        raise ValueError('password=synthetic-secret-marker')
    monkeypatch.setattr(reads, 'verify_access', fail)
    with pytest.raises(Exception) as caught:
        with TestClient(read_app.create_enabled_app('offline')):
            pytest.fail('unsafe startup reached serving state')
    assert 'synthetic-secret-marker' not in str(caught.value)
    assert events[-1] == 'base-close'
