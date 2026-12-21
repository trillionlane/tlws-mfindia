"""Dormant fixed DEV E9 evidence-stage entry; no migration or facts promotion.

A later reviewed protected Job must mount the exact private manifest at the
fixed path and attach the existing ingest DSN secret. This script accepts no
caller-selected roster, target, SQL, database or file path.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

from mfdataindia.enrichment.reviewed_factsheet_stage_dev import (
    checked_dev_manifest,
    stage_dev_reviewed_evidence,
)

BATCH_PATH = Path(__file__).with_name("e9_reviewed_batch.json")
MANIFEST_PATH = Path("/run/mfdata/e9/MANIFEST.private.json")
INSTANCE = "trillionlane-dev:asia-south1:tlws-mf-data-dev"


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        argv = sys.argv[1:]
    try:
        if argv:
            raise ValueError("no arguments supported")
        batch = BATCH_PATH.read_bytes()
        manifest = MANIFEST_PATH.read_bytes()
        checked_dev_manifest(batch, manifest)  # Fail before credential access.
        dsn = os.environ["MFDATAINDIA_DSN"]
        fields = conninfo_to_dict(dsn)
        if (set(fields) - {"host", "port", "dbname", "user", "password", "sslmode", "application_name"} or
                fields.get("host") != "/cloudsql/" + INSTANCE or
                fields.get("port") not in (None, "5432") or
                fields.get("dbname") != "mfdataindia" or
                fields.get("user") != "mfdata_ingest" or
                not fields.get("password")):
            raise ValueError("fixed DEV ingest connection required")
        with psycopg.connect(dsn, autocommit=True, row_factory=dict_row,
                            connect_timeout=8) as conn:
            receipt = stage_dev_reviewed_evidence(conn, batch, manifest)
        print(json.dumps({"state": "E9_DEV_EVIDENCE_STAGE_COMMITTED", **receipt},
                         sort_keys=True, separators=(",", ":")))
        return 0
    except Exception:
        # Provider/SQL/DSN/manifest details never enter public Job logs.
        print("E9_DEV_EVIDENCE_STAGE_STOP", flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
