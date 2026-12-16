"""Finite exact-byte predecessor inverse for owner-approved STANDARD policy."""

import base64
import gzip
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLAN_SHA = "5b553075bdf5c73af7d8f04665df5fe116d8a0624ce6995496d46e81a1fdbe8c"


def previous(name, data):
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
