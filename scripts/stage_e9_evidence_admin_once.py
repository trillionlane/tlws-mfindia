"""Dormant local admin-only E9 candidate stage; one intent and one commit."""

from __future__ import annotations

import json
import os
import hashlib
import stat
import re
import sys
from pathlib import Path

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

from mfdataindia.enrichment.reviewed_factsheet_stage_admin_once import (
    SCHEMA_SHA256,
    _expected,
    stage_admin_once,
)
from mfdataindia.enrichment.reviewed_factsheet_stage_dev import checked_dev_manifest

ROOT = Path("/Users/deviojha/projects/codex")
BATCH = Path(__file__).with_name("e9_reviewed_batch.json")
MANIFEST = ROOT / "artifacts/mfdata-e9-durable-stage-proposal-20261221-v1/MANIFEST.private.json"
BASELINE = ROOT / "artifacts/mfdata-e9-current-target-read-20261221-v1/IMPORT_DIFF.private.json"
SCHEMA = Path(__file__).resolve().parents[1] / "sql/optional/057_e9_admin_one_time_schema.sql"
INTENT = ROOT / "artifacts/mfdata-e9-admin-stage-live-20261221-v1/INTENT.json"
RECEIPT = INTENT.with_name("RECEIPT.json")
INSTANCE = "trillionlane-dev:asia-south1:tlws-mf-data-dev"
_PROXY_HOST = re.compile(r"/private/tmp/e9-admin-[a-z0-9_]{8}/" + re.escape(INSTANCE))


def approved_proxy_host(host: str | None) -> bool:
    if not isinstance(host, str) or _PROXY_HOST.fullmatch(host) is None:
        return False
    target = Path(host)
    try:
        root = target.parent.lstat()
        instance = target.lstat()
        socket = (target / ".s.PGSQL.5432").lstat()
    except OSError:
        return False
    return (stat.S_ISDIR(root.st_mode) and stat.S_IMODE(root.st_mode) == 0o700 and
            root.st_uid == os.geteuid() and stat.S_ISDIR(instance.st_mode) and
            instance.st_uid == os.geteuid() and stat.S_ISSOCK(socket.st_mode) and
            socket.st_uid == os.geteuid())


def _private_bytes(path: Path, sha: str) -> bytes:
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1:
        raise ValueError("E9 private input file state differs")
    value = path.read_bytes()
    if hashlib.sha256(value).hexdigest() != sha:
        raise ValueError("E9 private input digest differs")
    return value


def _create_once(path: Path, payload: dict) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    parent = path.parent.lstat()
    if not stat.S_ISDIR(parent.st_mode) or stat.S_IMODE(parent.st_mode) != 0o700:
        raise ValueError("E9 private intent directory differs")
    data = (json.dumps(payload, sort_keys=True, separators=(",", ":")) + "\n").encode()
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        dfd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dfd)
        finally:
            os.close(dfd)
    except Exception:
        # A partial intent is still spent; never remove or retry it.
        raise


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    try:
        if argv or INTENT.exists() or RECEIPT.exists():
            raise ValueError("exact one-use admin operation already spent or invalid")
        batch = BATCH.read_bytes()
        manifest = _private_bytes(MANIFEST, "8176799bec3c5d63a919223e36ca0e04483a7c32c80f8ae9bcfe2a54d51b4205")
        baseline = _private_bytes(BASELINE, "00e6795b92bf993eddc37da857f19b99f809202d641cd7c8711a3f6cd73d0547")
        schema = SCHEMA.read_bytes()
        if hashlib.sha256(schema).hexdigest() != SCHEMA_SHA256:
            raise ValueError("E9 reviewed schema bytes differ")
        _, codes = checked_dev_manifest(batch, manifest)
        _expected(baseline, codes)
        dsn = os.environ["MFDATAINDIA_DSN"]
        fields = conninfo_to_dict(dsn)
        if (set(fields) - {"host", "port", "dbname", "user", "password", "sslmode", "application_name"} or
                not approved_proxy_host(fields.get("host")) or
                fields.get("port") not in (None, "5432") or
                fields.get("dbname") != "mfdataindia" or
                fields.get("user") != "mfdata_admin" or
                not fields.get("password")):
            raise ValueError("fixed DEV admin connection required")
        _create_once(INTENT, {"state": "ADMIN_E9_COMMIT_UNCERTAIN_UNTIL_PRIVATE_READBACK",
                              "source_batch_sha256": "5f3ae54eb82424a4ffe4274d190a5b966e1777c6d1601edd223c837244e3cd3c",
                              "manifest_sha256": "8176799bec3c5d63a919223e36ca0e04483a7c32c80f8ae9bcfe2a54d51b4205",
                              "target_baseline_sha256": "00e6795b92bf993eddc37da857f19b99f809202d641cd7c8711a3f6cd73d0547"})
        with psycopg.connect(dsn, autocommit=True, row_factory=dict_row,
                             connect_timeout=8) as conn:
            result = stage_admin_once(conn, batch, manifest, baseline, schema)
        _create_once(RECEIPT, result)
        print("E9_ADMIN_COMMIT_NEEDS_PRIVATE_READER_VERIFICATION", flush=True)
        return 0
    except Exception:
        # No DSN, SQL, manifest, provider error or private row reaches stdout.
        print("E9_ADMIN_STAGE_INSPECT_ONLY", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
