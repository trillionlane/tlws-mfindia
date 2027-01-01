"""Packaged identification worker smoke, and the query file matches the inventory's SQL."""
import json
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def test_inventory_sql_constant_matches_the_packaged_query_file():
    from mfdataindia.review import reader_function_identification_inventory as inv
    assert inv.IDENTIFICATION_SQL.encode() == (
        ROOT / "docs/function_identification_seed/fixed-function-identification.sql").read_bytes()


def test_actual_packaged_worker_entrypoint_smoke_has_no_secret_provider_or_SQL():
    env = dict(os.environ, DEPLOYMENT_GIT_SHA="a" * 40)
    completed = subprocess.run(
        ["uv", "run", "python", "scripts/smoke_reader_function_identification_binding.py"],
        cwd=ROOT, env=env, capture_output=True, text=True, check=True)
    value = json.loads(completed.stdout)
    assert value["packaged_reader_function_identification_entrypoint"] == "PASS"
    assert value["provider_requests"] == value["database_queries"] == 0
    assert value["runtime_or_write_authority"] is False
