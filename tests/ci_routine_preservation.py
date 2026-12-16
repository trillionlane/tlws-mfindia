"""Exact-byte forward authority; no generic normalization or runtime effect."""
import base64
import gzip
import hashlib
import json
from pathlib import Path
import stat

from ci_standard_preservation import previous as standard_previous

ROOT = Path(__file__).resolve().parents[1]
RAW = (ROOT/'docs/CI_ROUTINE_PR_PRESERVATION_20261211.json').read_bytes()
assert hashlib.sha256(RAW).hexdigest() == "a8520ef58d69814f82f99fa2b59e2d629bdd77cc541cbcd586e312505323f547"
PLAN = json.loads(RAW)


def previous(name, data):
    data = standard_previous(name, data)
    row = PLAN['recipes'].get(name)
    if row is None:
        return data
    path = ROOT/name
    assert not path.is_symlink() and stat.S_ISREG(path.lstat().st_mode)
    assert not path.stat().st_mode & 0o111
    current = hashlib.sha256(data).hexdigest()
    if current in {stage['sha256'] for stage in row.get('already_restored_stages', [])}:
        return data  # Finite original historical stage, not an arbitrary edit.
    assert current in (row['old_sha256'],row['new_sha256']), name
    if current == row['old_sha256']:
        return data
    old = gzip.decompress(base64.b64decode(row['old_gzip_base64']))
    assert hashlib.sha256(old).hexdigest() == row['old_sha256'], name
    return old
