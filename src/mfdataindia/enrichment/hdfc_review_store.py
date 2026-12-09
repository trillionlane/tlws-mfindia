"""Private append/readback with a direct generator; no publication or recovery retry."""

import time

from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb

from mfdataindia.enrichment import hdfc_review_pilot as pilot, hdfc_review_vertex as profile
from mfdataindia.enrichment.factsheet_vertex import canonical
from mfdataindia.review.policy import fingerprint


def batch_document(case, outcome):
    profile.verify_prepared(case)
    if not (
        outcome.get("state") == "COMPLETED_CANDIDATES_ONLY"
        and outcome.get("effect") == "RESPONSE_RECEIVED"
        and outcome.get("rpc_submissions") == 2
        and outcome.get("paid_submissions") == outcome.get("known_response_count") == 1
        and outcome.get("unknown_submission_possible") is False
        and outcome.get("plan_sha256")
        == profile.prepare_plan(outcome["operation_id"], [case], runtime_identity=profile.IDENTITY)[
            "plan_sha256"
        ]
        and len(outcome.get("results", [])) == 1
    ):
        raise ValueError("HDFC_KNOWN_REVIEW_RESPONSE_REQUIRED")
    source = pilot.load(pilot.Original, case["manifest"]["original"]).model_dump(mode="json")
    candidates = outcome["results"][0]
    if candidates.get("manifest_sha256") != fingerprint(case["manifest"]):
        raise ValueError("HDFC_CANDIDATE_MANIFEST_DIFFERS")
    document = {
        "format": "hdfc-private-extraction-batch-v1",
        "source_id": fingerprint(source),
        "manifest": case["manifest"],
        "runtime": case["runtime"],
        "selected_pages": case["physical_pages"],
        "profile": profile.PROFILE,
        "model": profile.MODEL,
        "request_sha256": case["vertex_request_sha256"],
        "response_schema_sha256": fingerprint(profile.schema()),
        "model_receipt": {k: v for k, v in outcome.items() if k != "results"},
        "candidates": candidates,
        "review_state": "UNREVIEWED",
        "publication": "NOT_ATTEMPTED",
    }
    if len(canonical(document)) > pilot.MAX_DOCUMENT:
        raise ValueError("HDFC_BATCH_BYTE_BOUND")
    return source, document


def verify_writer(conn):
    row = conn.execute("""SELECT current_user AS caller,session_user AS session,
        current_setting('server_version_num')::integer AS version,
        EXISTS(SELECT 1 FROM pg_roles WHERE pg_has_role(current_user,oid,'USAGE')
            AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls
                OR rolname='cloudsqlsuperuser')) AS elevated,
        EXISTS(SELECT 1 FROM pg_class WHERE relnamespace='mf_hdfc'::regnamespace
            AND pg_has_role(current_user,relowner,'USAGE')) AS owns_private,
        has_function_privilege(current_user,'mf_review.canonical_json(jsonb)','EXECUTE') AS helper,
        has_function_privilege(current_user,'mf_hdfc.seal_private_review()','EXECUTE') AS seal
        """).fetchone()
    if (
        row["caller"] != row["session"]
        or row["caller"] != "mfdata_verified_generator"
        or row["version"] < 180000
        or row["elevated"]
        or row["owns_private"]
        or row["helper"]
        or row["seal"]
    ):
        raise ValueError("HDFC_DIRECT_NON_ELEVATED_WRITER_REQUIRED")


def _append_and_readback(conn, source, document):
    source_id, batch_id = fingerprint(source), fingerprint(document)
    inserted_source = conn.execute(
        "INSERT INTO mf_hdfc.source_documents(source_id,document) VALUES(%s,%s) "
        "ON CONFLICT DO NOTHING RETURNING source_id",
        (source_id, Jsonb(source)),
    ).fetchone()
    inserted_batch = conn.execute(
        "INSERT INTO mf_hdfc.extraction_batches(batch_id,source_id,document) VALUES(%s,%s,%s) "
        "ON CONFLICT DO NOTHING RETURNING batch_id",
        (batch_id, source_id, Jsonb(document)),
    ).fetchone()
    actual_source = conn.execute(
        "SELECT document FROM mf_hdfc.source_documents WHERE source_id=%s",
        (source_id,),
    ).fetchone()
    actual_batch = conn.execute(
        "SELECT source_id,document FROM mf_hdfc.extraction_batches WHERE batch_id=%s",
        (batch_id,),
    ).fetchone()
    if (
        not actual_source
        or not actual_batch
        or actual_source["document"] != source
        or actual_batch != {"source_id": source_id, "document": document}
    ):
        raise ValueError("HDFC_COMPLETE_READBACK_DIFFERS")
    return {
        "source_id": source_id,
        "batch_id": batch_id,
        "inserted_source": bool(inserted_source),
        "inserted_batch": bool(inserted_batch),
    }


def stage(connect, case, outcome, *, monotonic=time.monotonic):
    """One transaction, one COMMIT. Outcome survives connection cleanup failure.

    A COMMIT error is UNKNOWN: do not reconnect/write, replay or assume rollback.
    Before COMMIT, one explicit ROLLBACK is permitted; its error retains UNKNOWN.
    """
    result = {
        "state": "LOCAL_VALIDATION_FAILED",
        "stage": "validation",
        "effect": "NO_STAGING_THIS_INVOCATION",
        "disposition": "CORRECT_LOCAL_CANDIDATE",
        "paid_effect": outcome.get("effect")
        if outcome.get("effect")
        in {"RESPONSE_RECEIVED", "SUBMISSION_POSSIBLE", "NO_VERTEX_SUBMISSION_THIS_INVOCATION"}
        else "UNKNOWN",
        "publication": "NOT_ATTEMPTED",
    }
    conn = None
    transaction_started = False
    commit_started = False
    transaction_started_at = None
    started = monotonic()
    try:
        source, document = batch_document(case, outcome)
        result.update(source_id=fingerprint(source), batch_id=fingerprint(document))
        result["stage"] = "connect"
        conn = connect()
        if not conn.autocommit or conn.info.transaction_status != TransactionStatus.IDLE:
            raise ValueError("HDFC_IDLE_AUTOCOMMIT_CONNECTION_REQUIRED")
        verify_writer(conn)
        result.update(stage="transaction", effect="STAGING_UNCONFIRMED", disposition="INSPECT_ONLY")
        transaction_started_at = monotonic()
        conn.execute("BEGIN")
        transaction_started = True
        conn.execute("SET LOCAL statement_timeout='5s'")
        conn.execute("SET LOCAL transaction_timeout='15s'")
        conn.execute("SET LOCAL lock_timeout='5s'")
        details = _append_and_readback(conn, source, document)
        result["transaction_elapsed_before_commit_seconds"] = format(
            monotonic() - transaction_started_at, ".6f"
        )
        result["stage"] = "commit"
        commit_started = True
        conn.execute("COMMIT")
        # Preserve strongest acknowledgement BEFORE close/report can fail.
        result.update(
            details,
            state="STAGED_REPORT_PENDING",
            effect="COMMITTED_DRAFT_VERIFIED",
            disposition="REPORT_ONLY_NO_REPLAY",
            stage="complete",
        )
        result["transaction_elapsed_seconds"] = format(monotonic() - transaction_started_at, ".6f")
    except BaseException:
        result["reason"] = "HDFC_STAGING_FAILED"
        if result["effect"] == "COMMITTED_DRAFT_VERIFIED":
            result["reporting_failed"] = True
        elif commit_started:
            result.update(state="COMMIT_UNKNOWN", effect="UNKNOWN", disposition="INSPECT_ONLY")
        elif transaction_started:
            try:
                conn.execute("ROLLBACK")
                result.update(
                    state="ROLLED_BACK",
                    effect="ROLLBACK_CONFIRMED",
                    disposition="STOP_NO_MODEL_RETRY",
                )
            except BaseException:
                result.update(
                    state="ROLLBACK_UNKNOWN", effect="UNKNOWN", disposition="INSPECT_ONLY"
                )
        elif result["stage"] != "validation":
            result.update(
                state="STAGING_NOT_STARTED",
                effect="NO_STAGING_THIS_INVOCATION",
                disposition="STOP_NO_MODEL_RETRY",
            )
    finally:
        if conn is not None:
            try:
                conn.close()
            except BaseException:
                result["cleanup_failed"] = True
    try:
        result["elapsed_seconds"] = format(monotonic() - started, ".6f")
    except BaseException:
        result["timing_failed"] = True
    return result
