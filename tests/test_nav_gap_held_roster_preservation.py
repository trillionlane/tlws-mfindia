"""Finite exact-parent inverse for the NAV held-roster apply guard."""

import base64
import gzip
import hashlib
import json
import stat
import subprocess
from pathlib import Path

import pytest
from test_nav_gap_one_use_parent_preservation import restore as one_use_restore


ROOT = Path(__file__).resolve().parents[1]
PLAN_PATH = ROOT / "docs/NAV_GAP_HELD_ROSTER_PARENT_PRESERVATION_20261221.json"
PLAN_SHA = "8d6ae4ca9d90ea587f91be7722ec19754fd352d8b048f8aced012086fed637ea"
BASE = "4014b02a311a865aca9b1d7a16c87937d5a31c5d"
MODIFIED = frozenset({
    "scripts/recover_nav_gap.py",
    "tests/test_recover_nav_gap_guard.py",
    "tests/test_recover_nav_gap_guard_postgres.py",
    "tests/test_nav_gap_backfill_parent_preservation.py",
})


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def restore(name, data):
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
    assert sha(one_use_restore(name, path.read_bytes())) == row["new_sha256"]
    if sha(data) == row["old_sha256"]:
        return data
    data = one_use_restore(name, data)
    assert len(data) == row["new_bytes"] and sha(data) == row["new_sha256"]
    old = gzip.decompress(base64.b64decode(row["old_gzip_base64"]))
    assert len(old) == row["old_bytes"] and sha(old) == row["old_sha256"]
    return old


def test_four_changed_files_restore_exact_parent_bytes():
    plan = json.loads(PLAN_PATH.read_bytes())
    assert set(plan["files"]) == MODIFIED
    for name in MODIFIED:
        old = subprocess.check_output(["git", "show", BASE + ":" + name], cwd=ROOT)
        current = (ROOT / name).read_bytes()
        assert restore(name, current) == old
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
