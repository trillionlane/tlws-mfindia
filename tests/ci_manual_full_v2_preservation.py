"""One exact local inverse from the standard-v2 FULL correction to main."""

import base64
import gzip
import hashlib
import json
import stat
from pathlib import Path
from family_query_ratification_history import previous as ratification_previous
from nav_history_header_preservation import previous as header_previous
from pypdf72_source_history import previous as pypdf72_previous


ROOT = Path(__file__).resolve().parents[1]
INVOKER_PLAN_PATH = ROOT / "docs/DEV_INVOKER_INGEST_PARENT_PRESERVATION_20261220.json"
INVOKER_PLAN_SHA = "fc653f2e8256dfe1e747625b48a89215a10d75cff63fdf9880609e9abd092520"
PLAN_PATH = ROOT / "docs/CI_MANUAL_FULL_V2_PARENT_PRESERVATION_20261220.json"
PLAN_SHA = "d508bc3d1b197b8b38e40781f35f76fb6a7f4f13af51f6eb73b5dbe064bef0d3"
MODIFIED = frozenset({
    "tests/reader_source_packets.py",
    "tests/test_ci_source_attempt_provenance.py",
    "tests/ci_standard_preservation.py",
    "tests/test_manual_full_source_preservation.py",
})


def previous(name, data):
    if name is not None:
        data = pypdf72_previous(ROOT / name, data)
        data = ratification_previous(ROOT / name, data)
    data = header_previous(name, data)
    # Restore the exact five-caller successor before historical inverses.
    if name in {"scripts/private_read_invokers_dev.sh", "tests/test_private_read_invokers.py"}:
        raw = INVOKER_PLAN_PATH.read_bytes()
        assert hashlib.sha256(raw).hexdigest() == INVOKER_PLAN_SHA
        plan = json.loads(raw)
        assert plan["base"] == "2f7c7174ef494a279fcc0c5336ad3afcb4fec261"
        assert plan["historical_only"] is True and plan["runtime_authority"] is False
        assert set(plan["files"]) == {
            "scripts/private_read_invokers_dev.sh", "tests/test_private_read_invokers.py"
        }
        row = plan["files"][name]
        path = ROOT / name
        assert not path.is_symlink() and stat.S_ISREG(path.lstat().st_mode)
        assert bool(path.stat().st_mode & 0o111) == (row["mode"] == "100755")
        current = ratification_previous(path, path.read_bytes())
        assert len(current) == row["new_bytes"]
        assert hashlib.sha256(current).hexdigest() == row["new_sha256"]
        actual = hashlib.sha256(data).hexdigest()
        if actual == row["new_sha256"]:
            assert len(data) == row["new_bytes"]
            old = gzip.decompress(base64.b64decode(row["old_gzip_base64"]))
            assert len(old) == row["old_bytes"]
            assert hashlib.sha256(old).hexdigest() == row["old_sha256"]
            data = old
        else:
            assert actual in {row["old_sha256"], *row["historical_sha256"]}
    if name not in MODIFIED:
        return data
    raw = PLAN_PATH.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == PLAN_SHA
    plan = json.loads(raw)
    assert plan["base"] == "5047bec91d582e611feb51e58e99362d2a662b55"
    assert plan["historical_only"] is True and plan["runtime_authority"] is False
    assert set(plan["files"]) == MODIFIED
    row = plan["files"][name]
    path = ROOT / name
    assert not path.is_symlink() and stat.S_ISREG(path.lstat().st_mode)
    assert bool(path.stat().st_mode & 0o111) == (row["mode"] == "100755")
    assert hashlib.sha256(pypdf72_previous(path, path.read_bytes())).hexdigest() == row["new_sha256"]
    if hashlib.sha256(data).hexdigest() in {
        row["old_sha256"], row.get("earlier_sha256"),
    }:
        return data
    assert len(data) == row["new_bytes"]
    assert hashlib.sha256(data).hexdigest() == row["new_sha256"]
    old = gzip.decompress(base64.b64decode(row["old_gzip_base64"]))
    assert len(old) == row["old_bytes"]
    assert hashlib.sha256(old).hexdigest() == row["old_sha256"]
    return old
