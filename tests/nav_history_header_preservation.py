"""Finite whole-byte inverse for the exact official history-header correction."""

import base64
import gzip
import hashlib
import json
import stat
from pathlib import Path
from family_query_ratification_history import previous as ratification_previous
from pypdf72_source_history import previous as pypdf72_previous


ROOT = Path(__file__).resolve().parents[1]
PLAN_PATH = ROOT / "docs/NAV_HISTORY_HEADER_PARENT_PRESERVATION_20261220.json"
PLAN_SHA = "be530fd2699dd425b5c2a99adccd86a141656ac19a7511ad6944d93fa859306f"
MODIFIED = frozenset({
    "src/mfdataindia/ingest/amfi_nav_history.py",
    "tests/test_amfi_nav_history.py",
    "tests/ci_manual_full_v2_preservation.py",
})


def previous(name, data):
    if name not in MODIFIED:
        return data
    raw = PLAN_PATH.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == PLAN_SHA
    plan = json.loads(raw)
    assert plan["base"] == "2ef4f77869ea8aa6db000256aed6d478bef0afbe"
    assert plan["historical_only"] is True and plan["runtime_authority"] is False
    assert set(plan["files"]) == MODIFIED
    row = plan["files"][name]
    path = ROOT / name
    assert not path.is_symlink() and stat.S_ISREG(path.lstat().st_mode)
    assert bool(path.stat().st_mode & 0o111) == (row["mode"] == "100755")
    assert hashlib.sha256(
        ratification_previous(path, pypdf72_previous(path, path.read_bytes()))
    ).hexdigest() == row["new_sha256"]
    if hashlib.sha256(data).hexdigest() == row["old_sha256"]:
        return data
    assert len(data) == row["new_bytes"]
    assert hashlib.sha256(data).hexdigest() == row["new_sha256"]
    old = gzip.decompress(base64.b64decode(row["old_gzip_base64"]))
    assert len(old) == row["old_bytes"]
    assert hashlib.sha256(old).hexdigest() == row["old_sha256"]
    return old
