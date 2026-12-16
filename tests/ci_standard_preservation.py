"""Finite exact-byte predecessor inverse for owner-approved STANDARD policy."""

import base64
import gzip
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLAN_SHA = "6fff1e34d6163f3af3a704e8de2bd7048764371129e2769e571853b262d0d6b3"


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
