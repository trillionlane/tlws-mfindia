"""Exact owner-allocated October original through existing official-facts helpers.

No registry/scheduler activation or generic query exception. An AMFI census is
provenance when observed, not a requirement that December still lists October.
Capture, upload and paid review remain separately reviewed operational gates.
"""

import argparse
from datetime import datetime, timezone
import hashlib
from importlib.metadata import version
import json
from pathlib import Path
import re

from mfdataindia.enrichment import (
    acquisition,
    hdfc_directory_candidate,
    monthly_pdf,
    source_capture,
    refresh_archive,
)
from mfdataindia.enrichment import factsheet_vertex as v, factsheet_vertex_run as runner
from mfdataindia.enrichment.hdfc_review_operator import read, private_history
from mfdataindia.review.policy import fingerprint

CANONICAL = hdfc_directory_candidate.HDFC_OCTOBER_CANONICAL
TARGET = hdfc_directory_candidate.HDFC_OCTOBER_OWNER_TARGET
MAX_BYTES = 8 * 1024 * 1024
KEYS = {
    "format",
    "operation_id",
    "source_url",
    "canonical_listing_url",
    "authority_sha256",
    "history_root",
    "prior_effects",
    "prior_reconciliation_sha256",
    "delivery",
    "edition_page",
    "start_window_start",
    "start_window_end",
}


def policy():
    return {
        "format": "hdfc-october-owner-allocation-v1",
        "source_url": TARGET,
        "canonical_listing_url": CANONICAL,
        "authority": "OWNER_ALLOCATED_HISTORICAL_EXACT_VERSION",
        "version_id_basis": "OWNER_SUPPLIED_NOT_PREVIOUS_FAILED_NO_QUERY_TARGET",
        "directory_role": "DATED_DISCOVERY_PROVENANCE_NOT_CURRENT_LINK_EQUALITY",
        "maximum_bytes": MAX_BYTES,
        "https_seconds": 20,
        "redirects": 0,
        "retries": 0,
        "reporting_date": "2026-10-31",
        "pypdf": "6.21.4",
        "archive_bucket": runner.ARCHIVE_BUCKET,
        "archive_prefix": "official-monthly-facts/hdfc-flexi-cap/",
        "archive": "CREATE_ONLY_EXACT_GENERATION_FULL_READBACK_STOP_ON_UNCERTAINTY",
        "database_connections": 0,
        "publication": "NOT_ATTEMPTED",
    }


def validate(plan, root):
    runner.require(
        isinstance(plan, dict)
        and set(plan) == KEYS
        and plan["format"] == "hdfc-october-source-plan-v1"
        and isinstance(plan["operation_id"], str)
        and re.fullmatch(r"op-hdfc-source-[0-9]{8}[a-z]", plan["operation_id"])
        and plan["source_url"] == TARGET
        and plan["canonical_listing_url"] == CANONICAL
        and plan["authority_sha256"] == fingerprint(policy())
        and str(root.resolve()) == plan["history_root"]
        and plan["delivery"] in {"normal_browser", "official_https"}
        and plan["prior_effects"] == "RECONCILED_NO_ACTIVE_OR_UNCERTAIN_DELIVERY"
        and isinstance(plan["prior_reconciliation_sha256"], str)
        and re.fullmatch(r"[0-9a-f]{64}", plan["prior_reconciliation_sha256"])
        and type(plan["edition_page"]) is int
        and 1 <= plan["edition_page"] <= 400
        and version("pypdf") == "6.21.4",
        "HDFC_SOURCE_ALLOCATION_INVALID",
    )
    start = datetime.fromisoformat(plan["start_window_start"])
    end = datetime.fromisoformat(plan["start_window_end"])
    runner.require(
        start.tzinfo is not None
        and end.tzinfo is not None
        and 0 < (end - start).total_seconds() <= 3600,
        "HDFC_SOURCE_WINDOW_INVALID",
    )


def validate_original(content, plan):
    runner.require(
        content.startswith(b"%PDF-") and 0 < len(content) <= MAX_BYTES, "HDFC_SOURCE_PDF_BOUND"
    )
    decoded = monthly_pdf.extract(content, start=plan["edition_page"], end=plan["edition_page"])
    runner.require(
        re.search(
            r"(?<![0-9])31\s+(?:October|Oct)\s+2026(?![0-9])", decoded["pages"][0]["text"], re.I
        )
        is not None,
        "HDFC_SOURCE_EDITION_UNVERIFIED",
    )
    return decoded


def _exact(value, hosts):
    runner.require(
        value == TARGET and hosts == {"files.hdfcfund.com"}, "HDFC_SOURCE_TARGET_DIFFERS"
    )
    # Validate canonical host/path with the unchanged generic guard. The ONLY
    # query admitted here is the complete, literal owner-allocated version URL.
    acquisition.public_url(CANONICAL, hosts)
    return value


def capture(root, plan, *, downloaded=None):
    validate(plan, root)
    ledger = private_history(root)
    runner.require(
        (downloaded is not None) == (plan["delivery"] == "normal_browser"),
        "HDFC_SOURCE_DELIVERY_DIFFERS",
    )
    stamp = datetime.now(timezone.utc)
    runner.require(
        datetime.fromisoformat(plan["start_window_start"])
        <= stamp
        < datetime.fromisoformat(plan["start_window_end"]),
        "HDFC_SOURCE_WINDOW_EXPIRED",
    )
    # One durable intent precedes network submission or accepting an existing
    # normal-browser download. Never open another browser or fall back on 403.
    ledger.create(
        "source-intent.json",
        {
            "plan_sha256": fingerprint(plan),
            "operation_id": plan["operation_id"],
            "state": "SOURCE_DELIVERY_UNCONFIRMED",
        },
    )
    if downloaded is None:
        fetched = acquisition._fetch(
            TARGET,
            {"files.hdfcfund.com"},
            timeout=20,
            maximum=MAX_BYTES,
            validate=_exact,
            media_types=("application/pdf",),
            allow_redirects=False,
        )
        content = fetched["content"]
        provenance = "EXACT_OFFICIAL_HTTPS_RESPONSE"
    else:
        content = read(downloaded, MAX_BYTES)
        provenance = "OPERATOR_REPORTED_NORMAL_BROWSER_DOWNLOAD"
    decoded = validate_original(content, plan)
    receipt = source_capture.archive(
        root,
        content,
        {
            "format": "hdfc-october-original-capture-v1",
            "operation_id": plan["operation_id"],
            "plan_sha256": fingerprint(plan),
            "authority_sha256": fingerprint(policy()),
            "source_url": TARGET,
            "canonical_listing_url": CANONICAL,
            "version_id_basis": policy()["version_id_basis"],
            "delivery_provenance": provenance,
            "retrieved_or_recorded_at": datetime.now(timezone.utc).isoformat(),
            "timestamp_basis": "RETRIEVED"
            if downloaded is None
            else "LOCAL_RECORDING_NOT_BROWSER_RETRIEVAL",
            "reporting_date": "2026-10-31",
            "physical_page_count": decoded["document_pages"],
            "edition_page": plan["edition_page"],
            "edition_text_sha256": decoded["pages"][0]["text_hash"],
            "publication": "NOT_ATTEMPTED",
            "coverage_complete": False,
        },
    )
    ledger.create("source-completed.json", receipt)
    return {
        "state": "ORIGINAL_RETAINED_LOCALLY_ARCHIVE_PENDING",
        "sha256": receipt["content_hash"],
        "bytes": receipt["bytes"],
        "capture_receipt_sha256": receipt["receipt_hash"],
        "publication": "NOT_ATTEMPTED",
    }


def archive(root, plan):
    validate(plan, root)
    runner.require(
        datetime.fromisoformat(plan["start_window_start"])
        <= datetime.now(timezone.utc)
        < datetime.fromisoformat(plan["start_window_end"]),
        "HDFC_SOURCE_WINDOW_EXPIRED",
    )
    ledger = private_history(root)
    receipt = v.decode(read(root / "source-completed.json", 16384))
    runner.require(
        receipt["plan_sha256"] == fingerprint(plan) and receipt["source_url"] == TARGET,
        "HDFC_SOURCE_HISTORY_DIFFERS",
    )
    digest = receipt["content_hash"]
    runner.require(
        isinstance(digest, str) and re.fullmatch(r"[0-9a-f]{64}", digest),
        "HDFC_SOURCE_HISTORY_DIFFERS",
    )
    content = read(root / (digest + ".source"), MAX_BYTES)
    runner.require(
        hashlib.sha256(content).hexdigest() == digest and len(content) == receipt["bytes"],
        "HDFC_SOURCE_HISTORY_DIFFERS",
    )
    decoded = validate_original(content, plan)
    runner.require(
        decoded["document_pages"] == receipt["physical_page_count"]
        and decoded["pages"][0]["text_hash"] == receipt["edition_text_sha256"],
        "HDFC_SOURCE_HISTORY_DIFFERS",
    )
    # Existing attached identity and archive helper; no user credentials or
    # impersonation. No secret value enters receipts or diagnostics.
    access = runner.attached_access()
    session = runner.requests.Session()
    session.trust_env = False
    session.mount("https://", runner.requests.adapters.HTTPAdapter(max_retries=0))
    # The helper's token request is supplied from that verified attached access.
    # All archive requests still use its unchanged fixed bucket/prefix/generation
    # checks and ifGenerationMatch=0. One POST, never an upload retry.
    get = session.get

    def verified_get(url, **kwargs):
        if (
            url
            == "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token"
        ):

            class Token:
                status_code = 200

                def json(self):
                    return {"access_token": access.token}

            return Token()
        return get(url, **kwargs)

    session.get = verified_get
    ledger.create(
        "archive-intent.json",
        {"receipt_sha256": receipt["receipt_hash"], "state": "ARCHIVE_UNCONFIRMED"},
    )
    result = refresh_archive.retain_registered(session, content)
    # Known result stays in memory across subsequent persistence/cleanup failure.
    outcome = {
        "state": "ORIGINAL_ARCHIVED_VERIFIED",
        "archive": result,
        "publication": "NOT_ATTEMPTED",
    }
    try:
        ledger.create("archive-completed.json", outcome)
        session.close()
    except BaseException:
        outcome["diagnostic_persistence_or_cleanup_failed"] = True
    return outcome


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("validate", "capture", "archive"))
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--approved-plan-sha256", required=True)
    parser.add_argument("--history", type=Path, required=True)
    parser.add_argument("--downloaded", type=Path)
    args = parser.parse_args(argv)
    result = {
        "state": "LOCAL_VALIDATION_FAILED",
        "effect": "NO_ACTION_THIS_INVOCATION",
        "publication": "NOT_ATTEMPTED",
    }
    try:
        raw = read(args.plan, 16384)
        runner.require(
            hashlib.sha256(raw).hexdigest() == args.approved_plan_sha256,
            "HDFC_SOURCE_APPROVAL_MISMATCH",
        )
        plan = v.decode(raw)
        validate(plan, args.history)
        result["operation_id"] = plan["operation_id"]
        if args.mode == "validate":
            result.update(state="SOURCE_PLAN_VALID_REMOTE_UNVERIFIED", remote_writes=0)
        else:
            result.update(
                state="SOURCE_OR_ARCHIVE_UNCONFIRMED",
                effect="UNKNOWN",
                disposition="INSPECT_ONLY_NO_REPLAY",
            )
            result = (
                capture(args.history, plan, downloaded=args.downloaded)
                if args.mode == "capture"
                else archive(args.history, plan)
            )
            result["operation_id"] = plan["operation_id"]
        code = 0
    except BaseException:
        result["reason"] = "HDFC_SOURCE_FAILED_VALUE_REDACTED"
        code = 1
    try:
        print(json.dumps(result, separators=(",", ":")))
    except BaseException:
        return 1
    return code


if __name__ == "__main__":
    raise SystemExit(main())
