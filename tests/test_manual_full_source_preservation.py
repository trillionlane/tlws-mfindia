"""Finite whole-byte inverse for the manual FULL test-source correction."""
import base64
import gzip
import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from ci_standard_preservation import MANUAL_FULL_PLAN_SHA, manual_full_previous
from ci_manual_full_v2_preservation import previous as manual_v2_previous

ROOT = Path(__file__).resolve().parents[1]
PLAN_PATH = ROOT / "docs/CI_MANUAL_FULL_SOURCE_PRESERVATION_20261220.json"


def test_exact_three_files_restore_whole_parent_bytes():
    raw = PLAN_PATH.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == MANUAL_FULL_PLAN_SHA
    plan = json.loads(raw)
    assert set(plan["files"]) == {
        "tests/reader_source_packets.py", "tests/test_reader_execution_postgres.py",
        "tests/test_ci_source_attempt_provenance.py",
    }
    for name, row in plan["files"].items():
        current = (ROOT / name).read_bytes()
        prior_current = manual_v2_previous(name, current)
        old = gzip.decompress(base64.b64decode(row["old_gzip_base64"]))
        assert hashlib.sha256(prior_current).hexdigest() == row["new_sha256"]
        assert manual_full_previous(name, current) == old
        assert manual_full_previous(name, old) == old
        assert hashlib.sha256(old).hexdigest() == row["old_sha256"]


def test_changed_inverse_helper_itself_has_exact_parent_bytes():
    name = "tests/ci_standard_preservation.py"
    current = (ROOT / name).read_bytes()
    prior_current = manual_v2_previous(name, current)
    assert hashlib.sha256(prior_current).hexdigest() == (
        "28a93c3da4f024b944155cf7ab365601660d4da649c0a886711cd37009b16677")
    old = subprocess.check_output([
        "git", "show", "54cd31d6ff461821536656ac7538ab55b1f6a870:" + name,
    ], cwd=ROOT)
    assert hashlib.sha256(old).hexdigest() == (
        "fce87836174ace09e1791a4a04e821adcc19c27c7d3f3e69bff05f038e49150e"
    )
    assert old != prior_current
    assert restore_helper(prior_current, old) == old
    with pytest.raises(AssertionError):
        restore_helper(current + b"# unreviewed\n", old)


def restore_helper(current, old):
    assert hashlib.sha256(current).hexdigest() == (
        "28a93c3da4f024b944155cf7ab365601660d4da649c0a886711cd37009b16677"
    )
    assert hashlib.sha256(old).hexdigest() == (
        "fce87836174ace09e1791a4a04e821adcc19c27c7d3f3e69bff05f038e49150e"
    )
    return old


@pytest.mark.parametrize("mutation", ["append", "drop", "flip", "duplicate"])
@pytest.mark.parametrize("name", [
    "tests/reader_source_packets.py", "tests/test_reader_execution_postgres.py",
    "tests/test_ci_source_attempt_provenance.py",
])
def test_any_unreviewed_byte_fails(name, mutation):
    current = (ROOT / name).read_bytes()
    changed = {
        "append": current + b"\n# unreviewed\n",
        "drop": current[1:],
        "flip": bytes([current[0] ^ 1]) + current[1:],
        "duplicate": current + current,
    }[mutation]
    with pytest.raises(AssertionError):
        manual_full_previous(name, changed)
