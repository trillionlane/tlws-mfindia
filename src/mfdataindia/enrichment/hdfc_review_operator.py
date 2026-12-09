"""Operator-only private staging/report adapter for a retained HDFC response.

No provider, archive transport, capture or business publication. Stage requires
an independently reviewed, exact-generation evidence bundle and direct writer.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re

from mfdataindia.enrichment import factsheet_vertex as v, factsheet_vertex_run as runner
from mfdataindia.enrichment import hdfc_review_vertex as profile, hdfc_review_store as store
from mfdataindia.review.policy import fingerprint

FILES = {
    "PLAN.private.json": "inputs/PLAN.private.json",
    "PREPARED_CASE.private.json": "inputs/PREPARED_CASE.private.json",
    "count.private.json": "ledger/hdfc-first-batch-counttokens-response.json",
    "generation.private.json": "ledger/hdfc-first-batch-generatecontent-response.json",
    "completed.private.json": "ledger/completed.json",
}
MAX = {
    name: 8 * 1024 * 1024 if name == "PREPARED_CASE.private.json" else 1024 * 1024 for name in FILES
}
MAX["count.private.json"] = MAX["generation.private.json"] = profile.MAX_RESPONSE
require = runner.require


def read(path, limit):
    require(not path.is_symlink(), "HDFC_LOCAL_INPUT_INVALID")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    require(0 < len(raw) <= limit, "HDFC_LOCAL_INPUT_BOUND")
    return raw


def private_history(root):
    st = root.stat()
    require(
        root.is_dir()
        and not root.is_symlink()
        and st.st_uid == os.getuid()
        and st.st_mode & 0o077 == 0,
        "HDFC_PRIVATE_HISTORY_REQUIRED",
    )
    return runner.FileLedger(root)


def load_bundle(path, approved):
    raw = read(path, 16384)
    require(hashlib.sha256(raw).hexdigest() == approved, "HDFC_BUNDLE_APPROVAL_MISMATCH")
    manifest = v.decode(raw)
    require(
        set(manifest) == {"format", "operation_id", "adapter_sha256", "inputs"}
        and manifest["format"] == "hdfc-retained-stage-inputs-v1"
        and isinstance(manifest["operation_id"], str)
        and re.fullmatch(r"op-hdfc-pro-review-[0-9]{8}[a-z]", manifest["operation_id"])
        and manifest["adapter_sha256"] == hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        and isinstance(manifest["inputs"], list)
        and len(manifest["inputs"]) == len(FILES),
        "HDFC_BUNDLE_INVALID",
    )
    docs = {}
    prefix = "hdfc-review-pro/v1/" + manifest["operation_id"] + "/"
    for row in manifest["inputs"]:
        require(
            isinstance(row, dict)
            and set(row) == {"filename", "object", "generation", "bytes", "sha256"}
            and row["filename"] in FILES
            and row["filename"] not in docs
            and row["object"] == prefix + FILES[row["filename"]]
            and isinstance(row["generation"], str)
            and re.fullmatch(r"[1-9][0-9]*", row["generation"])
            and type(row["bytes"]) is int
            and 0 < row["bytes"] <= MAX[row["filename"]],
            "HDFC_BUNDLE_INVALID",
        )
        data = read(path.parent / row["filename"], MAX[row["filename"]])
        require(
            len(data) == row["bytes"] and hashlib.sha256(data).hexdigest() == row["sha256"],
            "HDFC_RETAINED_INPUT_DIFFERS",
        )
        docs[row["filename"]] = v.decode(data)
    case, plan = docs["PREPARED_CASE.private.json"], docs["PLAN.private.json"]
    require(
        profile.prepare_plan(manifest["operation_id"], [case], runtime_identity=profile.IDENTITY)
        == plan,
        "HDFC_RETAINED_PLAN_DIFFERS",
    )
    outcome = docs["completed.private.json"]
    require(
        outcome.get("operation_id") == manifest["operation_id"]
        and outcome.get("plan_sha256") == plan["plan_sha256"]
        and "results" not in outcome,
        "HDFC_RETAINED_COMPLETION_DIFFERS",
    )
    count, response = docs["count.private.json"], docs["generation.private.json"]
    require(
        type(count.get("totalTokens")) is int
        and 0 < count["totalTokens"] <= profile.MAX_COUNT_ESTIMATE
        and response.get("modelVersion") == profile.MODEL,
        "HDFC_RETAINED_RESPONSE_INVALID",
    )
    usage = response.get("usageMetadata", {})
    prompt, output, thinking = (
        usage.get("promptTokenCount"),
        usage.get("candidatesTokenCount"),
        usage.get("thoughtsTokenCount", 0),
    )
    require(
        all(type(n) is int and n >= 0 for n in (prompt, output, thinking))
        and prompt <= profile.MAX_CONTEXT
        and output + thinking <= profile.MAX_OUTPUT,
        "HDFC_RETAINED_USAGE_INVALID",
    )
    candidates = response.get("candidates", [])
    require(
        len(candidates) == 1 and candidates[0].get("finishReason") == "STOP",
        "HDFC_RETAINED_RESPONSE_INVALID",
    )
    parts = candidates[0].get("content", {}).get("parts", [])
    require(
        len(parts) == 1
        and set(parts[0]) <= {"text", "thoughtSignature"}
        and isinstance(parts[0].get("text"), str),
        "HDFC_RETAINED_RESPONSE_INVALID",
    )
    require(
        outcome.get("model_usage")
        == {"prompt_tokens": prompt, "output_tokens": output, "thinking_tokens": thinking},
        "HDFC_RETAINED_USAGE_INVALID",
    )
    outcome = {**outcome, "results": [profile.compare_reply(case, parts[0]["text"].encode())]}
    store.batch_document(case, outcome)  # all strongest-effect gates BEFORE DB or reservation.
    return manifest, case, outcome


def create_report(root, document, receipt):
    require(
        receipt.get("effect") == "COMMITTED_DRAFT_VERIFIED"
        and receipt.get("batch_id") == fingerprint(document),
        "HDFC_COMMITTED_RECEIPT_REQUIRED",
    )
    raw = profile.pilot.owner_report(receipt["batch_id"], document).encode()
    fd = os.open(root / "OWNER_REPORT.private.md", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())


def stage_bundle(manifest, case, outcome, root, *, connect):
    _, document = store.batch_document(case, outcome)
    ledger = private_history(root)
    # One create-only local submission intent; missing/corrupt history is never
    # permission to create an alternate root or replay an uncertain COMMIT.
    ledger.create(
        "stage-intent.json",
        {
            "operation_id": manifest["operation_id"],
            "batch_id": fingerprint(document),
            "state": "STAGING_UNCONFIRMED",
        },
    )
    receipt = store.stage(connect, case, outcome)
    try:
        ledger.create("staging-receipt.json", receipt)
        if receipt["effect"] == "COMMITTED_DRAFT_VERIFIED":
            ledger.create("batch.private.json", document)
            create_report(root, document, receipt)
            receipt = {**receipt, "state": "PRIVATE_OWNER_REPORT_WRITTEN"}
    except BaseException:
        # Preserve the library's known commit/rollback/UNKNOWN through disk/full,
        # cleanup and report faults; no second model or SQL submission here.
        receipt = {**receipt, "reporting_failed": True}
    return receipt


def validate_target(dsn):
    from psycopg.conninfo import conninfo_to_dict
    from mfdataindia.review.rollout import CONNECTION

    target = conninfo_to_dict(dsn)
    require(
        target.get("host") == "/cloudsql/" + CONNECTION
        and target.get("dbname") == "mfdataindia"
        and target.get("user") == "mfdata_verified_generator"
        and bool(target.get("password"))
        and not target.get("hostaddr")
        and not target.get("service")
        and not target.get("options"),
        "HDFC_STAGE_TARGET_DIFFERS",
    )


def open_writer(dsn):
    import psycopg
    from psycopg.rows import dict_row

    return psycopg.connect(dsn, autocommit=True, row_factory=dict_row, connect_timeout=10)


def main(argv=None, *, environment=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("validate", "stage", "report"))
    parser.add_argument("--bundle", type=Path)
    parser.add_argument("--approved-bundle-sha256")
    parser.add_argument("--history", type=Path, required=True)
    args = parser.parse_args(argv)
    environment = dict(os.environ if environment is None else environment)
    result = {
        "state": "LOCAL_VALIDATION_FAILED",
        "stage": "validation",
        "effect": "NO_STAGING_THIS_INVOCATION",
        "disposition": "STOP",
        "publication": "NOT_ATTEMPTED",
    }
    try:
        if args.mode == "report":
            private_history(args.history)
            result.update(stage="retained_report", effect="UNKNOWN", disposition="INSPECT_ONLY")
            receipt = v.decode(read(args.history / "staging-receipt.json", 16384))
            require(
                receipt.get("effect") == "COMMITTED_DRAFT_VERIFIED",
                "HDFC_COMMITTED_RECEIPT_REQUIRED",
            )
            result = {
                "state": "STAGED_REPORT_PENDING",
                "stage": "retained_report",
                "effect": "COMMITTED_DRAFT_VERIFIED",
                "disposition": "REPORT_ONLY_NO_REPLAY",
                "publication": "NOT_ATTEMPTED",
            }
            document = v.decode(
                read(args.history / "batch.private.json", profile.pilot.MAX_DOCUMENT)
            )
            create_report(args.history, document, receipt)
            result = {
                **result,
                "state": "PRIVATE_OWNER_REPORT_WRITTEN",
                "batch_id": fingerprint(document),
            }
        else:
            require(args.bundle is not None, "HDFC_BUNDLE_INVALID")
            manifest, case, outcome = load_bundle(args.bundle, args.approved_bundle_sha256)
            result["operation_id"] = manifest["operation_id"]
            if args.mode == "validate":
                result.update(
                    state="RETAINED_INPUT_VALID_REMOTE_UNVERIFIED", database_connections=0
                )
            else:
                require(
                    bool(environment.get("MFDATA_HDFC_STAGE_DSN")),
                    "HDFC_WRITER_CONFIGURATION_REQUIRED",
                )
                validate_target(environment["MFDATA_HDFC_STAGE_DSN"])
                result.update(stage="staging", effect="UNKNOWN", disposition="INSPECT_ONLY")
                result = stage_bundle(
                    manifest,
                    case,
                    outcome,
                    args.history,
                    connect=lambda: open_writer(environment["MFDATA_HDFC_STAGE_DSN"]),
                )
                result["operation_id"] = manifest["operation_id"]
    except BaseException:
        result = {
            **result,
            "reason": "HDFC_OPERATOR_FAILED_VALUE_REDACTED",
            "reporting_failed": True,
        }
    success = result["state"] in {
        "RETAINED_INPUT_VALID_REMOTE_UNVERIFIED",
        "PRIVATE_OWNER_REPORT_WRITTEN",
    }
    try:
        print(json.dumps(result, separators=(",", ":")))
    except BaseException:
        return 1
    return 0 if success else 1


if __name__ == "__main__":
    raise SystemExit(main())
