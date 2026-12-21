"""One local admin transaction for reviewed E9 candidate evidence only."""

from __future__ import annotations

import hashlib
import json
from uuid import UUID

from psycopg.rows import dict_row

from mfdataindia.enrichment.reviewed_factsheet_stage import _INSERT, _SELECT
from mfdataindia.enrichment.reviewed_factsheet_stage_dev import (
    DEV_DATABASE,
    checked_dev_manifest,
)

BASELINE_SHA256 = "00e6795b92bf993eddc37da857f19b99f809202d641cd7c8711a3f6cd73d0547"
SCHEMA_SHA256 = "721e52b938f51728b39b504101102ee369db9f3246e8d0d94557d0d68b085966"

_CURRENT_SQL = """
SELECT f.amfi_scheme_code, f.plan_type, f.plan_source, f.option_type,
       f.in_scope, f.is_active, f.is_defunct,
       fam.tlws_mf_id AS canonical_family_id,
       ff.aum::text AS existing_aum_inr_crore,
       ff.benchmark, ff.benchmark_name,
       ff.source AS facts_source, ff.source_updated_at, ff.fetched_at
  FROM mf.funds f
  LEFT JOIN mf.fund_variants v USING (amfi_scheme_code)
  LEFT JOIN mf.fund_family fam ON fam.group_key = v.group_key
  LEFT JOIN mf.fund_facts ff USING (amfi_scheme_code)
 WHERE f.amfi_scheme_code = ANY(%s)
 ORDER BY f.amfi_scheme_code
 LIMIT 19
"""

_ACL_SQL = """
SELECT (SELECT nspowner::regrole::text FROM pg_namespace WHERE nspname='mf_e9') AS schema_owner,
       (SELECT relowner::regrole::text FROM pg_class
         WHERE oid='mf_e9.reviewed_factsheet_evidence'::regclass) AS table_owner,
       (SELECT oid::text FROM pg_roles WHERE rolname='mfdata_verified_reader') AS reader_oid,
       (SELECT rolsuper FROM pg_roles WHERE rolname='mfdata_verified_reader') AS reader_super,
       (SELECT rolcreaterole FROM pg_roles WHERE rolname='mfdata_verified_reader') AS reader_createrole,
       ARRAY(SELECT a.grantee::text || ':' || a.privilege_type || ':' || a.is_grantable::text
               FROM pg_namespace n,
                    LATERAL aclexplode(coalesce(n.nspacl, acldefault('n',n.nspowner))) a
              WHERE n.nspname='mf_e9' AND a.grantee<>n.nspowner
              ORDER BY 1) AS schema_nonowner_acl,
       ARRAY(SELECT a.grantee::text || ':' || a.privilege_type || ':' || a.is_grantable::text
               FROM pg_class c,
                    LATERAL aclexplode(coalesce(c.relacl, acldefault('r',c.relowner))) a
              WHERE c.oid='mf_e9.reviewed_factsheet_evidence'::regclass AND a.grantee<>c.relowner
              ORDER BY 1) AS table_nonowner_acl,
       has_schema_privilege('mfdata_verified_reader','mf_e9','USAGE') AS reader_usage,
       has_schema_privilege('mfdata_verified_reader','mf_e9','CREATE') AS reader_create,
       has_table_privilege('mfdata_verified_reader','mf_e9.reviewed_factsheet_evidence','SELECT') AS reader_select,
       has_table_privilege('mfdata_verified_reader','mf_e9.reviewed_factsheet_evidence','INSERT') AS reader_insert,
       has_table_privilege('mfdata_verified_reader','mf_e9.reviewed_factsheet_evidence','UPDATE') AS reader_update,
       has_table_privilege('mfdata_verified_reader','mf_e9.reviewed_factsheet_evidence','DELETE') AS reader_delete,
       has_table_privilege('mfdata_verified_reader','mf_e9.reviewed_factsheet_evidence','TRUNCATE') AS reader_truncate,
       EXISTS (SELECT 1 FROM pg_roles r WHERE r.rolname <> 'mfdata_verified_reader'
                 AND pg_has_role('mfdata_verified_reader',r.oid,'MEMBER')) AS reader_other_membership
"""


def _str(value: object) -> str | None:
    return None if value is None else str(value)


def _expected(raw: bytes, codes: dict[UUID, int]) -> dict[tuple[int, str], dict]:
    if hashlib.sha256(raw).hexdigest() != BASELINE_SHA256:
        raise ValueError("E9 target baseline hash differs")
    rows = json.loads(raw)
    if not isinstance(rows, list) or len(rows) != 36:
        raise ValueError("E9 target baseline shape differs")
    expected = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("E9 target baseline row differs")
        family = UUID(row["canonical_family_id_at_snapshot"])
        code = row["regular_growth_amfi_code_at_snapshot"]
        field = row["field"]
        if (type(code) is not int or codes.get(family) != code or
                row["current_dataset_version"] != 152 or
                field not in ("closing_aum_crore_inr", "primary_benchmark")):
            raise ValueError("E9 target baseline identity differs")
        key = (code, field)
        if key in expected:
            raise ValueError("E9 target baseline duplicate")
        expected[key] = row
    if set(expected) != {(c, f) for c in codes.values() for f in (
            "closing_aum_crore_inr", "primary_benchmark")}:
        raise ValueError("E9 target baseline roster differs")
    return expected


def _check_current(rows: list[dict], codes: dict[UUID, int], expected: dict) -> None:
    if len(rows) != 18:
        raise ValueError("E9 current target count differs")
    seen = set()
    for row in rows:
        family_text = row["canonical_family_id"]
        family = UUID(family_text)
        code = row["amfi_scheme_code"]
        if (type(family_text) is not str or str(family) != family_text or
                type(code) is not int or codes.get(family) != code or code in seen or
                row["plan_type"] != "REGULAR" or row["plan_source"] != "COLUMN" or
                row["option_type"] != "GROWTH" or row["in_scope"] is not True or
                row["is_active"] is not True or row["is_defunct"] is not False):
            raise ValueError("E9 current identity differs")
        seen.add(code)
        aum = expected[code, "closing_aum_crore_inr"]
        bench = expected[code, "primary_benchmark"]
        if (_str(row["existing_aum_inr_crore"]) != aum["existing_target_aum_inr_crore"] or
                _str(row["benchmark"]) != bench["existing_target_benchmark"] or
                _str(row["benchmark_name"]) != bench["existing_target_benchmark_name"] or
                _str(row["facts_source"]) != aum["existing_facts_source"] or
                _str(row["facts_source"]) != bench["existing_facts_source"] or
                _str(row["source_updated_at"]) != aum["existing_facts_source_updated_at"] or
                _str(row["source_updated_at"]) != bench["existing_facts_source_updated_at"] or
                _str(row["fetched_at"]) != aum["existing_facts_fetched_at"] or
                _str(row["fetched_at"]) != bench["existing_facts_fetched_at"]):
            raise ValueError("E9 canonical target values drifted")
    if seen != set(codes.values()):
        raise ValueError("E9 current roster differs")


def stage_admin_once(conn, batch_raw: bytes, manifest_raw: bytes,
                     baseline_raw: bytes, schema_sql: bytes) -> dict:
    """Caller must durably record a distinct intent before invoking this function."""
    rows, codes = checked_dev_manifest(batch_raw, manifest_raw)
    expected = _expected(baseline_raw, codes)
    if len(rows) != 36 or sum(r["metric_as_of"] is None for r in rows) != 23:
        raise ValueError("E9 reviewed field/date roster differs")
    if (SCHEMA_SHA256 is None or hashlib.sha256(schema_sql).hexdigest() != SCHEMA_SHA256 or
            getattr(conn.info, "dbname", None) != DEV_DATABASE or
            getattr(conn.info, "user", None) != "mfdata_admin" or
            getattr(conn, "autocommit", None) is not True):
        raise ValueError("E9 exact admin transaction or schema review required")
    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cur.execute("SET LOCAL statement_timeout = '15000ms'")
            cur.execute("SET LOCAL lock_timeout = '1000ms'")
            version_row = cur.execute(
                "SELECT dataset_version FROM mf.dataset_summary WHERE singleton"
            ).fetchone()
            version = version_row.get("dataset_version") if version_row else None
            if type(version) is not int or version < 152:
                raise ValueError("E9 current dataset version differs")
            current = cur.execute(_CURRENT_SQL, (sorted(codes.values()),)).fetchall()
            _check_current(current, codes, expected)
            cur.execute(schema_sql.decode("utf-8"))
            inserted = 0
            observed = []
            for row in rows:
                if cur.execute(_INSERT, row).fetchone() is not None:
                    inserted += 1
                value = cur.execute(_SELECT, (
                    row["batch_sha256"], row["candidate_tlws_mf_id"], row["field"]
                )).fetchone()
                if value != row:
                    raise ValueError("E9 evidence key content differs")
                observed.append(value)
            if inserted != 36:
                raise ValueError("E9 one-time first insert must be exactly 36")
    return {"state": "E9_ADMIN_COMMIT_UNVERIFIED_UNTIL_PRIVATE_READBACK",
            "inserted": 36, "dataset_version": version,
            "evidence_sha256": hashlib.sha256(json.dumps(
                observed, sort_keys=True, default=str, separators=(",", ":")
            ).encode()).hexdigest()}


def verify_private_postcommit(conn, batch_raw: bytes, manifest_raw: bytes,
                              baseline_raw: bytes, committed: dict) -> dict:
    """Use a separate verified-reader RR read-only snapshot after the admin commit."""
    rows, codes = checked_dev_manifest(batch_raw, manifest_raw)
    expected = _expected(baseline_raw, codes)
    if (getattr(conn.info, "dbname", None) != DEV_DATABASE or
            getattr(conn.info, "user", None) != "mfdata_verified_reader" or
            getattr(conn, "autocommit", None) is not True or
            committed.get("inserted") != 36 or
            type(committed.get("dataset_version")) is not int):
        raise ValueError("E9 independent reader or commit receipt differs")
    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            cur.execute("SET LOCAL statement_timeout = '15000ms'")
            version_row = cur.execute(
                "SELECT dataset_version FROM mf.dataset_summary WHERE singleton"
            ).fetchone()
            version = version_row.get("dataset_version") if version_row else None
            if version != committed["dataset_version"]:
                raise ValueError("E9 canonical version changed after commit")
            current = cur.execute(_CURRENT_SQL, (sorted(codes.values()),)).fetchall()
            _check_current(current, codes, expected)
            acl = cur.execute(_ACL_SQL).fetchone()
            reader_oid = acl.get("reader_oid") if acl else None
            if (not reader_oid or acl["schema_owner"] != "mfdata_admin" or
                    acl["table_owner"] != "mfdata_admin" or
                    acl["schema_nonowner_acl"] != [reader_oid + ":USAGE:false"] or
                    acl["table_nonowner_acl"] != [reader_oid + ":SELECT:false"] or
                    acl["reader_usage"] is not True or acl["reader_select"] is not True or
                    any(acl[k] is not False for k in (
                        "reader_create", "reader_insert", "reader_update", "reader_delete",
                        "reader_truncate", "reader_other_membership", "reader_super",
                        "reader_createrole"))):
                raise ValueError("E9 postcommit reader-only ACL differs")
            count = cur.execute(
                "SELECT count(*) AS n FROM mf_e9.reviewed_factsheet_evidence"
            ).fetchone()
            if count is None or count["n"] != 36:
                raise ValueError("E9 exact table count differs")
            observed = []
            for row in rows:
                value = cur.execute(_SELECT, (
                    row["batch_sha256"], row["candidate_tlws_mf_id"], row["field"]
                )).fetchone()
                if value != row:
                    raise ValueError("E9 private content differs")
                observed.append(value)
            digest = hashlib.sha256(json.dumps(
                observed, sort_keys=True, default=str, separators=(",", ":")
            ).encode()).hexdigest()
            if digest != committed.get("evidence_sha256"):
                raise ValueError("E9 committed evidence digest differs")
            if sum(r["metric_as_of"] is None for r in observed) != 23:
                raise ValueError("E9 unknown-date count differs")
    return {"state": "E9_PRIVATE_READBACK_MATCHED_CONTENT_AND_TARGET",
            "fields": 36, "unknown_dates": 23,
            "dataset_version": version, "evidence_sha256": digest}
