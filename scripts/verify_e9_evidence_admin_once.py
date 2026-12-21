"""Separate fixed private reader acceptance for one-time E9 admin stage."""

from __future__ import annotations

import json
import os
import sys

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

from mfdataindia.enrichment.reviewed_factsheet_stage_admin_once import verify_private_postcommit
from stage_e9_evidence_admin_once import (
    BASELINE, BATCH, INTENT, MANIFEST, RECEIPT, _create_once, _private_bytes,
    approved_proxy_host,
)

READBACK = INTENT.with_name("PRIVATE_READER_READBACK.json")


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    try:
        if argv or not INTENT.exists() or not RECEIPT.exists() or READBACK.exists():
            raise ValueError("exact admin commit receipt or one-use reader state differs")
        batch = BATCH.read_bytes()
        manifest = _private_bytes(MANIFEST, "8176799bec3c5d63a919223e36ca0e04483a7c32c80f8ae9bcfe2a54d51b4205")
        baseline = _private_bytes(BASELINE, "00e6795b92bf993eddc37da857f19b99f809202d641cd7c8711a3f6cd73d0547")
        committed = json.loads(RECEIPT.read_bytes())
        dsn = os.environ["MFDATAINDIA_READER_DSN"]
        fields = conninfo_to_dict(dsn)
        if (set(fields) - {"host", "port", "dbname", "user", "password", "sslmode", "application_name"} or
                not approved_proxy_host(fields.get("host")) or
                fields.get("port") not in (None, "5432") or
                fields.get("dbname") != "mfdataindia" or
                fields.get("user") != "mfdata_verified_reader" or
                not fields.get("password")):
            raise ValueError("fixed DEV reader connection required")
        with psycopg.connect(dsn, autocommit=True, row_factory=dict_row,
                             connect_timeout=8) as conn:
            result = verify_private_postcommit(conn, batch, manifest, baseline, committed)
        _create_once(READBACK, result)
        print("E9_PRIVATE_READER_VERIFIED", flush=True)
        return 0
    except Exception:
        print("E9_PRIVATE_READER_INSPECT_ONLY", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
