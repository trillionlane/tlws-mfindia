#!/usr/bin/env python3
"""Offline HDFC Pro preparation/report only. No execute, capture or database mode."""

import argparse
import json
import os
from pathlib import Path

from mfdataindia.enrichment import factsheet_vertex as vertex
from mfdataindia.enrichment import hdfc_review_pilot as pilot, hdfc_review_vertex as profile
from mfdataindia.review.policy import fingerprint


def bounded(path, limit):
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if not 0 < len(raw) <= limit:
        raise ValueError("HDFC_LOCAL_INPUT_BOUND")
    return raw


def create(path, value):
    raw = value.encode() if isinstance(value, str) else vertex.canonical(value)
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def _main(argv, environment):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    prepare = commands.add_parser("prepare")
    for arg in ("manifest", "pdf", "catalogue", "reference", "runtime"):
        prepare.add_argument("--" + arg, type=Path, required=True)
    prepare.add_argument("--operation-id", required=True)
    prepare.add_argument("--output-dir", type=Path, required=True)
    report = commands.add_parser("report")
    report.add_argument("--batch", type=Path, required=True)
    report.add_argument("--staging-receipt", type=Path, required=True)
    report.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.action == "prepare":
        # Validate all missing pins BEFORE PDF decoding, outputs or any reservation.
        manifest = pilot.load(pilot.Manifest, bounded(args.manifest, pilot.MAX_DOCUMENT))
        runtime = pilot.load(profile.Runtime, bounded(args.runtime, 16384))
        case = profile.prepare_case(
            manifest.model_dump(mode="json"),
            bounded(args.pdf, 16 * 1024 * 1024),
            bounded(args.catalogue, 2 * 1024 * 1024),
            bounded(args.reference, pilot.MAX_DOCUMENT),
            runtime.model_dump(mode="json"),
        )
        plan = profile.prepare_plan(args.operation_id, [case], runtime_identity=profile.IDENTITY)
        args.output_dir.mkdir(mode=0o700, exist_ok=False)
        create(args.output_dir / "PREPARED_CASE.private.json", case)
        create(args.output_dir / "PLAN.private.json", plan)
        result = {
            "state": "PREPARED_FOR_REVIEW_NOT_DISPATCH_AUTHORITY",
            "plan_sha256": plan["plan_sha256"],
            "provider_calls": 0,
            "database_connections": 0,
            "spent_operation_identity": False,
            "publication": "NOT_ATTEMPTED",
            "unverified_runtime_checks": [
                "original archive generation readback",
                "source/image/runtime binding",
                "fresh model availability and pricing",
                "reviewed dispatch window and permissions",
            ],
        }
        create(args.output_dir / "PREPARATION_RECEIPT.json", result)
    else:
        document = vertex.decode(bounded(args.batch, pilot.MAX_DOCUMENT))
        receipt = vertex.decode(bounded(args.staging_receipt, 16384))
        if (
            receipt.get("effect") != "COMMITTED_DRAFT_VERIFIED"
            or receipt.get("batch_id") != fingerprint(document)
            or document.get("format") != "hdfc-private-extraction-batch-v1"
            or document.get("publication") != "NOT_ATTEMPTED"
        ):
            raise ValueError("HDFC_VERIFIED_STAGING_RECEIPT_REQUIRED")
        create(args.output, pilot.owner_report(receipt["batch_id"], document))
        result = {
            "state": "PRIVATE_OWNER_REPORT_WRITTEN",
            "batch_id": receipt["batch_id"],
            "publication": "NOT_ATTEMPTED",
        }
    print(json.dumps(result))
    return 0


def main(argv=None, *, environ=None):
    environment = dict(os.environ if environ is None else environ)
    try:
        return _main(argv, environment)
    except Exception:
        print(
            json.dumps(
                {
                    "state": "LOCAL_PREPARATION_OR_REPORT_FAILED",
                    "reason": "HDFC_INVALID_INPUT_OR_OUTPUT_UNAVAILABLE",
                    "provider_calls": 0,
                    "database_connections": 0,
                    "spent_operation_identity": False,
                    "publication": "NOT_ATTEMPTED",
                    "prior_model_or_staging_effect": "NOT_INFERRED_FROM_LOCAL_REPORT_FAILURE",
                }
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
