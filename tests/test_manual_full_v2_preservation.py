"""Exact-parent and tamper proof for the standard-v2 FULL source correction."""

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from ci_manual_full_v2_preservation import MODIFIED, PLAN_PATH, PLAN_SHA, previous


ROOT = Path(__file__).resolve().parents[1]
BASE = "5047bec91d582e611feb51e58e99362d2a662b55"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def test_all_four_changed_files_restore_exact_parent_bytes():
    raw = PLAN_PATH.read_bytes()
    assert sha(raw) == PLAN_SHA
    plan = json.loads(raw)
    assert set(plan["files"]) == MODIFIED
    for name, row in plan["files"].items():
        current = (ROOT / name).read_bytes()
        old = subprocess.check_output(["git", "show", BASE + ":" + name], cwd=ROOT)
        assert sha(current) == row["new_sha256"] and sha(old) == row["old_sha256"]
        assert previous(name, current) == old
        assert previous(name, old) == old


@pytest.mark.parametrize("name", sorted(MODIFIED))
@pytest.mark.parametrize("mutation", ["append", "drop", "flip", "duplicate"])
def test_unreviewed_bytes_cannot_restore(name, mutation):
    current = (ROOT / name).read_bytes()
    changed = {
        "append": current + b"\n# unreviewed\n",
        "drop": current[1:],
        "flip": bytes([current[0] ^ 1]) + current[1:],
        "duplicate": current + current,
    }[mutation]
    with pytest.raises(AssertionError):
        previous(name, changed)
