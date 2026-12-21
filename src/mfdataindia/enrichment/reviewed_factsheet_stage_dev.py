"""One fixed DEV E9 evidence-stage transaction; never writes canonical facts.

This is a separate entry from the existing scratch-only stager. The private
manifest is pinned to one independently reviewed v152 identity observation.
It remains candidate evidence even when the current identity check succeeds.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date
from uuid import UUID

from psycopg.rows import dict_row

from mfdataindia.enrichment.reviewed_factsheet_stage import (
    E9_BATCH_SHA256,
    _INSERT,
    _SELECT,
    parse_reviewed_batch,
)

DEV_MANIFEST_SHA256 = "8176799bec3c5d63a919223e36ca0e04483a7c32c80f8ae9bcfe2a54d51b4205"
DEV_DATASET_VERSION = 152
DEV_DATABASE = "mfdataindia"
DEV_WRITER = "mfdata_ingest"

_IDENTITY_SQL = """
    SELECT fam.tlws_mf_id AS family_id, f.amfi_scheme_code, f.plan_type,
           f.plan_source, f.option_type, f.in_scope, f.is_active, f.is_defunct
      FROM mf.fund_family fam
      JOIN mf.fund_variants v ON v.group_key = fam.group_key
      JOIN mf.funds f ON f.amfi_scheme_code = v.amfi_scheme_code
     WHERE fam.tlws_mf_id = ANY(%s::text[])
       AND f.plan_type = 'REGULAR' AND f.option_type = 'GROWTH'
       AND f.in_scope AND f.is_active AND NOT f.is_defunct
     ORDER BY fam.tlws_mf_id, f.amfi_scheme_code
"""


def _canonical(obj: object) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str).encode()


def checked_dev_manifest(batch_raw: bytes, manifest_raw: bytes) -> tuple[list[dict], dict[UUID, int]]:
    """Check every private witness field against the one reviewed source batch."""
    source_rows = parse_reviewed_batch(batch_raw)
    if (len(manifest_raw) > 65536 or
            hashlib.sha256(manifest_raw).hexdigest() != DEV_MANIFEST_SHA256):
        raise ValueError("DEV E9 manifest differs from reviewed bytes")
    manifest = json.loads(manifest_raw)
    if (type(manifest) is not dict or
            manifest.get("format") != "MFDATA_E9_DURABLE_EVIDENCE_IMPORT_MANIFEST_V1" or
            manifest.get("source_batch_sha256") != E9_BATCH_SHA256 or
            manifest.get("snapshot_dataset_version") != DEV_DATASET_VERSION or
            type(manifest.get("rows")) is not list or len(manifest["rows"]) != 36):
        raise ValueError("DEV E9 manifest shape differs")
    by_key = {}
    family_codes: dict[UUID, int] = {}
    for witness in manifest["rows"]:
        if type(witness) is not dict:
            raise ValueError("DEV E9 witness row differs")
        try:
            family = UUID(witness["family_id_current_v152"])
            code = witness["representative_regular_growth_code_at_v152"]
            field = witness["field"]
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("DEV E9 witness identity differs") from exc
        if (type(code) is not int or code <= 0 or
                witness.get("target") != "mf_e9.reviewed_factsheet_evidence" or
                witness.get("identity_state_on_durable_stage") != "CANDIDATE_UNVERIFIED" or
                witness.get("canonical_fund_facts_write") != "HELD"):
            raise ValueError("DEV E9 witness scope differs")
        key = family, field
        if key in by_key or (family in family_codes and family_codes[family] != code):
            raise ValueError("DEV E9 witness duplicate or split identity")
        by_key[key] = witness
        family_codes[family] = code
    if len(family_codes) != 18 or len(set(family_codes.values())) != 18:
        raise ValueError("DEV E9 witness family roster differs")
    for row in source_rows:
        key = row["candidate_tlws_mf_id"], row["field"]
        witness = by_key.get(key)
        if witness is None:
            raise ValueError("DEV E9 source family lacks witness")
        metric_date = row["metric_as_of"]
        if (witness.get("batch_sha256") != E9_BATCH_SHA256 or
                witness.get("value") != row["source_literal"] or
                witness.get("unit") != ("INR crore as published" if row["field"] == "closing_aum_crore_inr" else "source literal") or
                witness.get("metric_as_of") != (metric_date.isoformat() if isinstance(metric_date, date) else None) or
                witness.get("date_state") != row["date_state"] or
                witness.get("issuer") != row["issuer"] or
                witness.get("source_scheme_label") != row["source_scheme_label"] or
                witness.get("publisher_edition") != row["publisher_edition"] or
                witness.get("source_pdf_sha256") != row["source_pdf_sha256"] or
                witness.get("source_pdf_page") != row["source_pdf_page"]):
            raise ValueError("DEV E9 source provenance or date differs")
    return source_rows, family_codes


def stage_dev_reviewed_evidence(conn, batch_raw: bytes, manifest_raw: bytes) -> dict:
    """Insert/compare 36 evidence rows after a same-transaction identity read.

    The caller owns a separately reviewed private transport and postcommit
    readback. No service credentials, migration or canonical writes occur here.
    """
    rows, family_codes = checked_dev_manifest(batch_raw, manifest_raw)
    info = getattr(conn, "info", None)
    if (getattr(info, "dbname", None) != DEV_DATABASE or
            getattr(info, "user", None) != DEV_WRITER or
            getattr(conn, "autocommit", None) is not True):
        raise ValueError("DEV E9 exact database/writer/transaction required")
    inserted = 0
    observed_rows = []
    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cur.execute("SET LOCAL statement_timeout = '15000ms'")
            cur.execute("SET LOCAL lock_timeout = '1000ms'")
            version = cur.execute(
                "SELECT dataset_version FROM mf.dataset_summary WHERE singleton"
            ).fetchone()
            observed_version = version.get("dataset_version") if version is not None else None
            if type(observed_version) is not int or observed_version < DEV_DATASET_VERSION:
                raise ValueError("DEV E9 dataset version precedes reviewed witness")
            identities = cur.execute(
                _IDENTITY_SQL, ([str(family) for family in family_codes],)
            ).fetchall()
            try:
                observed = {
                    (UUID(r["family_id"]), r["amfi_scheme_code"])
                    for r in identities
                    if (type(r["family_id"]) is str and
                        str(UUID(r["family_id"])) == r["family_id"])
                }
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError("DEV E9 current family identity differs") from exc
            if (len(identities) != 18 or
                    len(observed) != 18 or observed != set(family_codes.items()) or
                    any(r["plan_type"] != "REGULAR" or r["plan_source"] != "COLUMN" or
                        r["option_type"] != "GROWTH" or r["in_scope"] is not True or
                        r["is_active"] is not True or r["is_defunct"] is not False
                        for r in identities)):
                raise ValueError("DEV E9 current family or representative differs")
            for row in rows:
                if cur.execute(_INSERT, row).fetchone() is not None:
                    inserted += 1
                existing = cur.execute(
                    _SELECT, (row["batch_sha256"], row["candidate_tlws_mf_id"], row["field"])
                ).fetchone()
                if existing != row:
                    raise ValueError("DEV E9 same evidence key has different content")
                observed_rows.append(existing)
    return {
        "input_fields": 36,
        "inserted": inserted,
        "unchanged": 36 - inserted,
        "dataset_version": observed_version,
        "family_count": 18,
        "manifest_sha256": DEV_MANIFEST_SHA256,
        "evidence_sha256": hashlib.sha256(_canonical(observed_rows)).hexdigest(),
        "identity_state": "CANDIDATE_UNVERIFIED",
        "canonical_fund_facts_writes": 0,
    }
