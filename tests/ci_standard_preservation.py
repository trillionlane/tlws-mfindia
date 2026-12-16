"""Finite exact-byte predecessor inverse for owner-approved STANDARD policy."""

import base64
import gzip
import hashlib
import json
import stat
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLAN_SHA = "5b553075bdf5c73af7d8f04665df5fe116d8a0624ce6995496d46e81a1fdbe8c"


SUPPLY_PLAN_SHA = "6a39081258594e5865783ef87d9aa09ff5d9f22b3ba0628f15bca8b56f54b409"


def supply_previous(name, data):
    """One exact new whole file to complete prior bytes, before old authorities."""
    raw = (ROOT / "docs/CI_BUILD_SUPPLY_PRESERVATION_20261216.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == SUPPLY_PLAN_SHA
    row = json.loads(raw)["files"].get(name)
    if row is None:
        return data
    path = ROOT / name
    assert not path.is_symlink() and stat.S_ISREG(path.lstat().st_mode)
    assert not path.stat().st_mode & 0o111
    for parent in path.parents:
        if parent == ROOT:
            break
        assert not parent.is_symlink()
    assert hashlib.sha256(path.read_bytes()).hexdigest() == row["new_sha256"]
    actual = hashlib.sha256(data).hexdigest()
    if actual in row["historical_hashes"]:
        return data
    assert actual == row["new_sha256"], name
    old = gzip.decompress(base64.b64decode(row["old_gzip_base64"]))
    assert hashlib.sha256(old).hexdigest() == row["old_sha256"], name
    return old


def previous(name, data):
    data = supply_previous(name, data)
    raw = (ROOT / "docs/CI_STANDARD_PRESERVATION_20261216.json").read_bytes()
    assert hashlib.sha256(raw).hexdigest() == PLAN_SHA
    row = json.loads(raw)["files"].get(name)
    if row is None:
        return data
    actual = hashlib.sha256(data).hexdigest()
    if actual in row["historical_hashes"]:
        return data
    assert actual == row["new_sha256"], name
    old = gzip.decompress(base64.b64decode(row["old_gzip_base64"]))
    assert hashlib.sha256(old).hexdigest() == row["old_sha256"], name
    return old
