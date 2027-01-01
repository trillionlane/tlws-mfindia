"""The packaged broad-capture v2 smoke binds its programs with no secret or provider IO."""
import json
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def test_both_image_synthetic_entrypoint_smoke_without_secret():
    result = subprocess.run(
        ["uv", "run", "python", "scripts/smoke_broad_reader_capture_v2_binding.py"],
        cwd=ROOT,
        env=dict(os.environ, DEPLOYMENT_GIT_SHA="a" * 40),
        capture_output=True,
        text=True,
        check=True,
    )
    receipt = json.loads(result.stdout)
    assert receipt == dict(
        packaged_broad_capture_v2_entrypoint="PASS",
        strict_approval_parse_before_missing_DSN=True,
        provider_requests=0,
        database_queries=0,
        runtime_or_write_authority=False,
    )
