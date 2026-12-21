"""Finite whole-byte inverse for the local NAV gap backfill source candidate."""

import base64
import gzip
import hashlib
import json
import stat
import subprocess
from pathlib import Path

import pytest
from test_nav_gap_held_roster_preservation import restore as held_restore
from test_nav_gap_one_use_parent_preservation import restore as one_use_restore


ROOT = Path(__file__).resolve().parents[1]
PLAN_PATH = ROOT / "docs/NAV_GAP_BACKFILL_PARENT_PRESERVATION_20261220.json"
PLAN_SHA = "6e7f34d5423d41d54d6ff32caa42825532658f45b288e11e8ba99194422db453"
BASE = "54cd31d6ff461821536656ac7538ab55b1f6a870"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def restore_parent(name, raw):
    plan_raw = PLAN_PATH.read_bytes()
    assert sha(plan_raw) == PLAN_SHA
    plan = json.loads(plan_raw)
    assert plan["base"] == BASE
    assert plan["historical_only"] is True and plan["runtime_authority"] is False
    row = plan["modified"][name]
    path = ROOT / name
    assert not path.is_symlink() and stat.S_ISREG(path.lstat().st_mode)
    assert bool(path.stat().st_mode & 0o111) == (row["mode"] == "100755")
    assert sha(held_restore(name, one_use_restore(name, path.read_bytes()))) == row["new_sha256"]
    if sha(raw) == row["old_sha256"]:
        return raw
    raw = held_restore(name, one_use_restore(name, raw))
    assert sha(raw) == row["new_sha256"] and len(raw) == row["new_bytes"]
    old = gzip.decompress(base64.b64decode(row["old_gzip_base64"]))
    assert len(old) == row["old_bytes"] and sha(old) == row["old_sha256"]
    return old


def test_exact_parent_inverse_and_added_file_boundary():
    plan = json.loads(PLAN_PATH.read_bytes())
    assert set(plan["modified"]) == {"scripts/recover_nav_gap.py"}
    assert set(plan["added"]) == {
        "tests/test_recover_nav_gap_guard.py",
        "tests/test_recover_nav_gap_guard_postgres.py",
    }
    assert plan["head_before_inverse"] == "524e79c3582e64d94b28f6c5eb13606c4bcdcfda"
    for name, row in plan["modified"].items():
        current = (ROOT / name).read_bytes()
        parent = subprocess.check_output(["git", "show", BASE + ":" + name], cwd=ROOT)
        assert sha(parent) == row["old_sha256"]
        assert restore_parent(name, current) == parent
        assert restore_parent(name, parent) == parent
    for name, row in plan["added"].items():
        path = ROOT / name
        assert not path.is_symlink() and stat.S_ISREG(path.lstat().st_mode)
        assert not path.stat().st_mode & 0o111
        raw = held_restore(name, one_use_restore(name, path.read_bytes()))
        assert len(raw) == row["bytes"] and sha(raw) == row["sha256"]
        assert subprocess.run(
            ["git", "cat-file", "-e", BASE + ":" + name], cwd=ROOT,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ).returncode != 0


@pytest.mark.parametrize("mutation", ["append", "drop", "flip", "duplicate"])
def test_unreviewed_script_bytes_do_not_restore(mutation):
    name = "scripts/recover_nav_gap.py"
    current = (ROOT / name).read_bytes()
    changed = {
        "append": current + b"\n# unreviewed\n",
        "drop": current[1:],
        "flip": bytes([current[0] ^ 1]) + current[1:],
        "duplicate": current + current,
    }[mutation]
    with pytest.raises(AssertionError):
        restore_parent(name, changed)
