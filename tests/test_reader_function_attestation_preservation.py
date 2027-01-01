"""Packaged attestation worker smoke, and the frozen policy and migration it binds."""
import hashlib
import json
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def test_actual_packaged_worker_strict_approval_without_secret_SQL_or_provider():
    completed = subprocess.run(
        [str(ROOT / ".venv/bin/python") if (ROOT / ".venv/bin/python").exists() else "python",
         "scripts/smoke_reader_function_attestation_binding.py"], cwd=ROOT,
        env=dict(os.environ, DEPLOYMENT_GIT_SHA="a" * 40),
        capture_output=True, text=True, check=True)
    result = json.loads(completed.stdout)
    assert result["packaged_reader_function_attestation_entrypoint"] == "PASS"
    assert result["database_queries"] == result["provider_requests"] == 0
    assert result["runtime_or_write_authority"] is False


def test_frozen_policy_default_rejection_and_migration_reference_remain_unmodified():
    from mfdataindia.review import broad_reader_policy as policy
    from mfdataindia.review import reader_function_attestation_reference as reference
    assert "PRIVILEGED_DOMAIN_FUNCTION_NOT_ALLOWED" in policy.catalogue.__code__.co_consts
    assert hashlib.sha256(
        (ROOT / "sql/optional/036_official_fact_verification.sql").read_bytes()
    ).hexdigest() == reference.MIGRATION_SHA256
