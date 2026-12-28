"""Exact-parent and tamper proof for the current official NAV header."""

import hashlib
import json
import subprocess
from pathlib import Path

import pytest

from nav_history_header_preservation import MODIFIED, PLAN_PATH, PLAN_SHA, previous
from family_query_ratification_history import previous as ratification_previous
from pypdf72_source_history import previous as pypdf72_previous


ROOT = Path(__file__).resolve().parents[1]
BASE = "2ef4f77869ea8aa6db000256aed6d478bef0afbe"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def test_three_changed_files_restore_exact_parent_bytes():
    raw = PLAN_PATH.read_bytes()
    assert sha(raw) == PLAN_SHA
    plan = json.loads(raw)
    assert set(plan["files"]) == MODIFIED
    for name, row in plan["files"].items():
        current = ratification_previous(
            ROOT / name, pypdf72_previous(ROOT / name, (ROOT / name).read_bytes())
        )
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
