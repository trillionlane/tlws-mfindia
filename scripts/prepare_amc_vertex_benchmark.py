#!/usr/bin/env python3
"""Offline-only Vertex run-plan preparation. No execute mode or credential lookup."""

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path

from mfdataindia.enrichment import factsheet_vertex as vertex


def bounded(path):
    with Path(path).open("rb") as stream:
        return stream.read(16 * 1024 * 1024 + 1)


def create(path, value):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(vertex.canonical(value))
        stream.write(b"\n")


def _prepare(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--operation-id", required=True)
    parser.add_argument("--runtime-identity", required=True)
    args = parser.parse_args(argv)
    manifest_raw = bounded(args.manifest)
    if len(manifest_raw) > 16 * 1024 * 1024:
        raise ValueError("MANIFEST_BYTE_BOUND")
    manifest = vertex.decode(manifest_raw)
    if (
        not isinstance(manifest, dict)
        or manifest.get("format") != "amc-reader-benchmark-v1"
        or not 1 <= len(manifest.get("cases", [])) <= vertex.MAX_CASES
    ):
        raise ValueError("BOUNDED_REVIEWED_MANIFEST_REQUIRED")
    cases = []
    for case in manifest["cases"]:
        cases.append(
            vertex.prepare_case(
                case,
                bounded(case["pdf"]),
                identity_content=bounded(case["identity_original"])
                if case.get("identity_original")
                else None,
                catalogue_content=bounded(case["catalogue_original"])
                if case.get("catalogue_original")
                else None,
            )
        )
    plan = vertex.prepare_plan(args.operation_id, cases, runtime_identity=args.runtime_identity)
    args.output_dir.mkdir(mode=0o700, parents=False, exist_ok=False)
    for case in cases:
        create(args.output_dir / (case["id"] + ".private.json"), case)
    create(args.output_dir / "CALL_PLAN.private.json", plan)
    receipt = {
        "format": "amc-vertex-zero-call-preparation-v1",
        "prepared_at_utc": datetime.now(timezone.utc).isoformat(),
        "state": "PREPARED_FOR_INDEPENDENT_REVIEW_NOT_PAID_AUTHORITY",
        "manifest_sha256": hashlib.sha256(manifest_raw).hexdigest(),
        "plan_sha256": plan["plan_sha256"],
        "cases": len(cases),
        "cost": plan["cost"],
        "vertex_calls": 0,
        "count_calls": 0,
        "metadata_calls": 0,
        "remote_writes": 0,
        "spent_operation_identity": False,
        "paid_execution_authorized": False,
        "publication": "NOT_ATTEMPTED",
        "unverified_runtime_gates": plan["unverified_runtime_gates"],
    }
    create(args.output_dir / "PREPARATION_RECEIPT.json", receipt)
    print(
        json.dumps(
            {
                k: receipt[k]
                for k in ("state", "plan_sha256", "cases", "cost", "vertex_calls", "publication")
            }
        )
    )
    return 0


def main(argv=None):
    try:
        return _prepare(argv)
    except Exception:
        # Never emit validation input values, private paths or arbitrary exceptions.
        print(
            json.dumps(
                {
                    "state": "LOCAL_PREPARATION_FAILED_NO_DISPATCH",
                    "reason": "INVALID_LOCAL_INPUT_OR_OUTPUT_UNAVAILABLE",
                    "vertex_calls": 0,
                    "spent_operation_identity": False,
                }
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
