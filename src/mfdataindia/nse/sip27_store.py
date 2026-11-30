"""Atomic, literal SIP27 master persistence with an independent SIP head.

No API, scheduler, source capture, SCH join, matching, rule interpretation, or
eligibility claim lives here. Every write is performed by the fixed
non-elevated NSE writer under one caller-supplied transaction boundary.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
import json
from uuid import UUID, uuid5

from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb

from . import contract as c, sip27, sip27_schema, sip27_storage, source_roles, store


PROFILE = "nse-sip27-master-publication-v1"
ARTIFACT_NAMESPACE = UUID("8577ff67-a5bf-42a6-a542-8955ca2c45ac")
SNAPSHOT_NAMESPACE = UUID("6d48c313-a701-4e06-b06c-64a36b4d2c16")


@dataclass(frozen=True)
class Publication:
    source: sip27.SourceAssessment
    source_date: str
    retrieved_at: str
    retrieved_at_utc: datetime
    provenance: dict
    artifact_hash: str
    artifact_id: str
    snapshot_hash: str | None
    snapshot_id: str | None


def _json_object(value):
    c.require(type(value) is dict, "SIP27_PROVENANCE_INVALID")
    try:
        return json.loads(c.canonical(value))
    except (TypeError, ValueError, UnicodeError):
        raise c.ImportError("SIP27_PROVENANCE_INVALID") from None


def _source_date(value):
    try:
        c.require(
            type(value) is str and date.fromisoformat(value).isoformat() == value,
            "SIP27_SOURCE_DATE_INVALID",
        )
    except ValueError:
        raise c.ImportError("SIP27_SOURCE_DATE_INVALID") from None
    return value


def _retrieved_at(value):
    c.require(type(value) is str and value != "", "SIP27_RETRIEVED_AT_INVALID")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        c.require(
            parsed.tzinfo is not None and parsed.utcoffset() is not None,
            "SIP27_RETRIEVED_AT_INVALID",
        )
    except (ValueError, OverflowError):
        raise c.ImportError("SIP27_RETRIEVED_AT_INVALID") from None
    return parsed.astimezone(timezone.utc)


def prepare(raw, *, source_date, retrieved_at, provenance):
    """Classify bytes and deterministically bind literal provenance and IDs."""
    source_date = _source_date(source_date)
    retrieved_at_utc = _retrieved_at(retrieved_at)
    provenance = _json_object(provenance)
    source = sip27.assess(raw)
    artifact_hash = c.digest(
        {
            "format": "nse-sip27-artifact-v1",
            "content_sha256": source.sha256,
            "retrieved_at": retrieved_at,
            "retrieved_at_utc": retrieved_at_utc.isoformat(),
            "provenance": provenance,
            "assessed_encoding": source.encoding,
            "assessed_line_ending": source.line_ending,
        }
    )
    artifact_id = str(uuid5(ARTIFACT_NAMESPACE, artifact_hash))
    snapshot_hash = None
    snapshot_id = None
    if source.outcome == sip27.ACCEPTED:
        snapshot_hash = c.digest(
            {
                "format": "nse-sip27-snapshot-v1",
                "content_sha256": source.sha256,
                "source_date": source_date,
                "parser_profile": sip27_schema.PROFILE,
                "header": list(source.header),
                "source_rows": len(source.occurrences),
            }
        )
        snapshot_id = str(uuid5(SNAPSHOT_NAMESPACE, snapshot_hash))
    return Publication(
        source=source,
        source_date=source_date,
        retrieved_at=retrieved_at,
        retrieved_at_utc=retrieved_at_utc,
        provenance=provenance,
        artifact_hash=artifact_hash,
        artifact_id=artifact_id,
        snapshot_hash=snapshot_hash,
        snapshot_id=snapshot_id,
    )


def _validate(publication):
    c.require(type(publication) is Publication, "SIP27_PUBLICATION_INVALID")
    expected = prepare(
        publication.source.raw,
        source_date=publication.source_date,
        retrieved_at=publication.retrieved_at,
        provenance=publication.provenance,
    )
    c.require(publication == expected, "SIP27_PUBLICATION_DIFFERS")
    return publication


def _head_pair(row):
    return (
        str(row["snapshot_id"]) if row["snapshot_id"] else None,
        row["generation"],
    )


def _expected_pair(value):
    c.require(
        type(value) is tuple
        and len(value) == 2
        and (value[0] is None or type(value[0]) is str)
        and type(value[1]) is int
        and value[1] >= 0
        and ((value[0] is None) == (value[1] == 0)),
        "SIP27_EXPECTED_HEAD_INVALID",
    )
    if value[0] is not None:
        try:
            c.require(str(UUID(value[0])) == value[0], "SIP27_EXPECTED_HEAD_INVALID")
        except (ValueError, AttributeError):
            raise c.ImportError("SIP27_EXPECTED_HEAD_INVALID") from None
    return value


def _insert_and_verify_artifact(conn, publication):
    source = publication.source
    conn.execute(
        """INSERT INTO mf_nse.sip_artifacts(
        artifact_id,artifact_hash,content_hash,original_bytes,byte_length,
        assessed_encoding,assessed_line_ending,retrieved_at,retrieved_at_literal,
        provenance)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
        ON CONFLICT(artifact_hash) DO NOTHING""",
        (
            publication.artifact_id,
            publication.artifact_hash,
            source.sha256,
            source.raw,
            source.byte_length,
            source.encoding,
            source.line_ending,
            publication.retrieved_at_utc,
            publication.retrieved_at,
            Jsonb(publication.provenance),
        ),
    )
    row = conn.execute(
        """SELECT artifact_id,artifact_hash,content_hash,original_bytes,byte_length,
        assessed_encoding,assessed_line_ending,retrieved_at,retrieved_at_literal,
        provenance FROM mf_nse.sip_artifacts WHERE artifact_hash=%s""",
        (publication.artifact_hash,),
    ).fetchone()
    c.require(
        row is not None
        and str(row["artifact_id"]) == publication.artifact_id
        and row["content_hash"] == source.sha256
        and bytes(row["original_bytes"]) == source.raw
        and row["byte_length"] == source.byte_length
        and row["assessed_encoding"] == source.encoding
        and row["assessed_line_ending"] == source.line_ending
        and row["retrieved_at"].astimezone(timezone.utc) == publication.retrieved_at_utc
        and row["retrieved_at_literal"] == publication.retrieved_at
        and row["provenance"] == publication.provenance,
        "SIP27_ARTIFACT_READBACK_DIFFERS",
    )


def _insert_snapshot(conn, publication):
    source = publication.source
    prior = conn.execute(
        "SELECT snapshot_id FROM mf_nse.sip_snapshots WHERE snapshot_hash=%s",
        (publication.snapshot_hash,),
    ).fetchone()
    if prior is None:
        conn.execute(
            """INSERT INTO mf_nse.sip_snapshots(
            snapshot_id,source_artifact_id,snapshot_hash,source_date,parser_profile,
            header,source_rows) VALUES(%s,%s,%s,%s,%s,%s,%s)""",
            (
                publication.snapshot_id,
                publication.artifact_id,
                publication.snapshot_hash,
                publication.source_date,
                sip27_schema.PROFILE,
                list(source.header),
                len(source.occurrences),
            ),
        )
        with conn.cursor() as cursor:
            cursor.executemany(
                """INSERT INTO mf_nse.sip_occurrences(
                snapshot_id,row_ordinal,source_line,original_cells)
                VALUES(%s,%s,%s,%s)""",
                [
                    (
                        publication.snapshot_id,
                        occurrence.row_ordinal,
                        occurrence.source_line,
                        list(occurrence.cells),
                    )
                    for occurrence in source.occurrences
                ],
            )
        return False
    c.require(
        str(prior["snapshot_id"]) == publication.snapshot_id,
        "SIP27_SNAPSHOT_ID_DIFFERS",
    )
    return True


def _verify_snapshot(conn, publication):
    source = publication.source
    snapshot = conn.execute(
        """SELECT s.snapshot_id,s.snapshot_hash,s.source_date,s.parser_profile,
        s.header,s.source_rows,a.content_hash,a.original_bytes
        FROM mf_nse.sip_snapshots s
        JOIN mf_nse.sip_artifacts a ON a.artifact_id=s.source_artifact_id
        WHERE s.snapshot_id=%s""",
        (publication.snapshot_id,),
    ).fetchone()
    c.require(
        snapshot is not None
        and str(snapshot["snapshot_id"]) == publication.snapshot_id
        and snapshot["snapshot_hash"] == publication.snapshot_hash
        and snapshot["source_date"].isoformat() == publication.source_date
        and snapshot["parser_profile"] == sip27_schema.PROFILE
        and tuple(snapshot["header"]) == source.header
        and snapshot["source_rows"] == len(source.occurrences)
        and snapshot["content_hash"] == source.sha256
        and bytes(snapshot["original_bytes"]) == source.raw,
        "SIP27_SNAPSHOT_READBACK_DIFFERS",
    )
    rows = conn.execute(
        """SELECT row_ordinal,source_line,original_cells
        FROM mf_nse.sip_occurrences WHERE snapshot_id=%s ORDER BY row_ordinal""",
        (publication.snapshot_id,),
    ).fetchall()
    observed = tuple(
        (row["row_ordinal"], row["source_line"], tuple(row["original_cells"]))
        for row in rows
    )
    expected = tuple(
        (row.row_ordinal, row.source_line, row.cells) for row in source.occurrences
    )
    c.require(observed == expected, "SIP27_OCCURRENCE_READBACK_DIFFERS")


def _report(
    publication,
    operation_id,
    expected,
    target,
    disposition,
    reason,
):
    source = publication.source
    return {
        "format": PROFILE,
        "operation_id": operation_id,
        "observation_artifact_id": publication.artifact_id,
        "candidate_snapshot_id": publication.snapshot_id,
        "source_sha256": source.sha256,
        "source_date": publication.source_date,
        "retrieved_at": publication.retrieved_at,
        "assessment_outcome": source.outcome,
        "assessment_reason": source.reason,
        "source_rows": len(source.occurrences),
        "literal_cells": sum(len(row.cells) for row in source.occurrences),
        "expected_snapshot_id": expected[0],
        "expected_generation": expected[1],
        "target_snapshot_id": target[0],
        "target_generation": target[1],
        "state": disposition,
        "reason": reason,
        "matching": "NOT_ATTEMPTED",
        "eligibility": "NOT_ESTABLISHED",
        "consumer_acceptance": "NOT_OBSERVED",
    }


def _receipt(row):
    return {
        "operation_id": str(row["operation_id"]),
        "observation_artifact_id": str(row["observation_artifact_id"]),
        "candidate_snapshot_id": (
            str(row["candidate_snapshot_id"]) if row["candidate_snapshot_id"] else None
        ),
        "source_date": row["source_date"].isoformat(),
        "retrieved_at": row["retrieved_at"].astimezone(timezone.utc).isoformat(),
        "assessment_outcome": row["assessment_outcome"],
        "expected_snapshot_id": (
            str(row["expected_snapshot_id"]) if row["expected_snapshot_id"] else None
        ),
        "expected_generation": row["expected_generation"],
        "target_snapshot_id": (
            str(row["target_snapshot_id"]) if row["target_snapshot_id"] else None
        ),
        "target_generation": row["target_generation"],
        "disposition": row["disposition"],
        "reason": row["reason"],
        "report": row["report"],
    }


def _stage(conn, publication, _unused, operation_id, expected_head):
    source_roles.identity(conn)
    sip27_storage.verify(conn)
    c.require(
        not conn.execute(
            "SELECT 1 FROM mf_nse.sip_operations WHERE operation_id=%s",
            (operation_id,),
        ).fetchone(),
        "SIP27_OPERATION_SPENT",
    )
    head = conn.execute(
        "SELECT snapshot_id,generation FROM mf_nse.sip_head WHERE singleton FOR UPDATE"
    ).fetchone()
    c.require(head is not None, "SIP27_HEAD_MISSING")
    actual = _head_pair(head)
    c.require(actual == expected_head, "SIP27_HEAD_CHANGED")

    _insert_and_verify_artifact(conn, publication)
    disposition = "HELD"
    reason = publication.source.reason
    target = actual
    snapshot_preexisting = False
    if publication.source.outcome == sip27.ACCEPTED:
        snapshot_preexisting = _insert_snapshot(conn, publication)
        # Complete raw/header/27-cell occurrence readback precedes head/receipt.
        _verify_snapshot(conn, publication)
        if publication.snapshot_id == actual[0]:
            disposition = "UNCHANGED"
            reason = None
        elif snapshot_preexisting:
            reason = "SIP27_RETIRED_SNAPSHOT"
        else:
            active = (
                conn.execute(
                    "SELECT source_date FROM mf_nse.sip_snapshots WHERE snapshot_id=%s",
                    (actual[0],),
                ).fetchone()
                if actual[0]
                else None
            )
            if active and date.fromisoformat(publication.source_date) < active["source_date"]:
                reason = "SIP27_SOURCE_DATE_OLDER_THAN_HEAD"
            else:
                disposition = "PUBLISHED"
                reason = None
                target = (publication.snapshot_id, actual[1] + 1)
                changed = conn.execute(
                    """UPDATE mf_nse.sip_head SET snapshot_id=%s,generation=%s
                    WHERE singleton
                      AND snapshot_id IS NOT DISTINCT FROM %s
                      AND generation=%s""",
                    (
                        target[0],
                        target[1],
                        expected_head[0],
                        expected_head[1],
                    ),
                )
                c.require(changed.rowcount == 1, "SIP27_HEAD_CHANGED")

    report = _report(
        publication,
        operation_id,
        expected_head,
        target,
        disposition,
        reason,
    )
    conn.execute(
        """INSERT INTO mf_nse.sip_operations(
        operation_id,observation_artifact_id,candidate_snapshot_id,source_date,
        retrieved_at,assessment_outcome,expected_snapshot_id,expected_generation,
        target_snapshot_id,target_generation,disposition,reason,report)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            operation_id,
            publication.artifact_id,
            publication.snapshot_id,
            publication.source_date,
            publication.retrieved_at_utc,
            publication.source.outcome,
            expected_head[0],
            expected_head[1],
            target[0],
            target[1],
            disposition,
            reason,
            Jsonb(report),
        ),
    )
    row = conn.execute(
        """SELECT operation_id,observation_artifact_id,candidate_snapshot_id,
        source_date,retrieved_at,assessment_outcome,expected_snapshot_id,
        expected_generation,target_snapshot_id,target_generation,disposition,
        reason,report FROM mf_nse.sip_operations WHERE operation_id=%s""",
        (operation_id,),
    ).fetchone()
    receipt = _receipt(row)
    c.require(receipt["report"] == report, "SIP27_RECEIPT_READBACK_DIFFERS")
    return {
        **report,
        "receipt": receipt,
        "business_rows_created": (
            len(publication.source.occurrences)
            if disposition == "PUBLISHED" and not snapshot_preexisting
            else 0
        ),
        "head_advanced": disposition == "PUBLISHED",
    }


def _readback(conn, operation_id, staged):
    sip27_storage.verify(conn)
    row = conn.execute(
        """SELECT operation_id,observation_artifact_id,candidate_snapshot_id,
        source_date,retrieved_at,assessment_outcome,expected_snapshot_id,
        expected_generation,target_snapshot_id,target_generation,disposition,
        reason,report FROM mf_nse.sip_operations WHERE operation_id=%s""",
        (operation_id,),
    ).fetchone()
    c.require(
        row is not None and _receipt(row) == staged["receipt"],
        "SIP27_RECEIPT_READBACK_DIFFERS",
    )


def publish(conn, publication, operation_id, *, expected_head):
    """Perform exactly one caller-authorized transaction; never retry."""
    c.operation(operation_id)
    publication = _validate(publication)
    expected_head = _expected_pair(expected_head)
    try:
        return store._publish_transaction(
            conn,
            publication,
            None,
            operation_id,
            expected_head=expected_head,
            stage=_stage,
            readback=_readback,
        )
    except store.OutcomeError as error:
        error.report["format"] = PROFILE
        error.report["family"] = "SIP"
        raise


def inspect(conn, operation_id):
    """Read one immutable operation only; absence remains UNKNOWN."""
    c.operation(operation_id)
    c.require(
        conn.info.transaction_status == TransactionStatus.IDLE,
        "IMPORT_IDLE_CONNECTION_REQUIRED",
    )
    conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
    conn.execute(store.LIMITS)
    try:
        source_roles.identity(conn)
        sip27_storage.verify(conn)
        row = conn.execute(
            """SELECT operation_id,observation_artifact_id,candidate_snapshot_id,
            source_date,retrieved_at,assessment_outcome,expected_snapshot_id,
            expected_generation,target_snapshot_id,target_generation,disposition,
            reason,report FROM mf_nse.sip_operations WHERE operation_id=%s""",
            (operation_id,),
        ).fetchone()
        return {
            "format": PROFILE,
            "operation_id": operation_id,
            "state": row["disposition"] if row else "UNKNOWN",
            "effect": "COMMITTED_VERIFIED" if row else "UNKNOWN",
            "disposition": "INSPECT_ONLY",
            "receipt": _receipt(row) if row else None,
            "consumer_acceptance": "NOT_OBSERVED",
        }
    finally:
        conn.rollback()
