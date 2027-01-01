"""The packaged paired smoke scripts bind their programs with no provider or secret IO."""
import json
import os
from pathlib import Path
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("script,key", [
    ("smoke_broad_reader_capture_v3_binding.py", "packaged_broad_capture_v3_entrypoint"),
    ("smoke_broad_reader_paired_binding.py", "packaged_broad_reader_capture_owner_binding"),
])
def test_actual_packaged_paired_smokes_have_no_secret_or_provider_io(script, key):
    completed = subprocess.run(["uv", "run", "python", "scripts/" + script], cwd=ROOT,
        env=dict(os.environ, DEPLOYMENT_GIT_SHA="a" * 40), capture_output=True, text=True, check=True)
    value = json.loads(completed.stdout)
    assert value[key] == "PASS"
    assert value["provider_requests"] == value["database_queries"] == 0
    assert value["runtime_or_write_authority"] is False
