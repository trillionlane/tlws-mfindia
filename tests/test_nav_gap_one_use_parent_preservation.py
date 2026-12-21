"""Finite exact-parent inverse for the one-use NAV gap operator source delta."""

import base64
import gzip
import hashlib
import json
from pathlib import Path
import stat
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
PLAN_PATH = ROOT / "docs/NAV_GAP_ONE_USE_PARENT_PRESERVATION_20261221.json"
PLAN_SHA = "4acc54e30329716269e8c93ff7422ef2bd56a563c2e1d58ee5014869cac2db18"
BASE = "62b48fc0e505e176499270e245687e23fee148ef"
MODIFIED = frozenset({
    "scripts/recover_nav_gap.py",
    "tests/test_recover_nav_gap_guard.py",
    "tests/test_nav_gap_backfill_parent_preservation.py",
    "tests/test_nav_gap_held_roster_preservation.py",
})


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def restore(name, data):
    if name not in MODIFIED:
        return data
    raw = PLAN_PATH.read_bytes()
    assert sha(raw) == PLAN_SHA
    plan = json.loads(raw)
    assert plan["base"] == BASE
    assert plan["historical_only"] is True and plan["runtime_authority"] is False
    assert set(plan["files"]) == MODIFIED
    row = plan["files"][name]
    path = ROOT / name
    assert not path.is_symlink() and stat.S_ISREG(path.lstat().st_mode)
    assert bool(path.stat().st_mode & 0o111) == (row["mode"] == "100755")
    assert sha(path.read_bytes()) == row["new_sha256"]
    if sha(data) == row["old_sha256"]:
        return data
    assert len(data) == row["new_bytes"] and sha(data) == row["new_sha256"]
    old = gzip.decompress(base64.b64decode(row["old_gzip_base64"]))
    assert len(old) == row["old_bytes"] and sha(old) == row["old_sha256"]
    return old


def test_changed_paths_restore_exact_parent():
    for name in MODIFIED:
        old = subprocess.check_output(["git", "show", BASE + ":" + name], cwd=ROOT)
        assert restore(name, (ROOT / name).read_bytes()) == old
        assert restore(name, old) == old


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
        restore(name, changed)
