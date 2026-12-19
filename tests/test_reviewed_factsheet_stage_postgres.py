"""Scratch PostgreSQL transaction/replay proof for evidence-only E9 staging."""

from __future__ import annotations

import hashlib
from pathlib import Path

import psycopg
import pytest
from psycopg.rows import dict_row

from mfdataindia.enrichment.reviewed_factsheet_stage import E9_BATCH_SHA256, stage_reviewed_batch

pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/e9_reviewed_batch.json"
MIGRATION = ROOT / "sql/optional/045_reviewed_factsheet_evidence.sql"


def _fund_facts_snapshot(conn):
    if conn.execute("SELECT to_regclass('mf.fund_facts') AS name").fetchone()["name"] is None:
        return None
    return conn.execute(
        "SELECT count(*) AS n, md5(coalesce(string_agg(row_to_json(f)::text, '|' "
        "ORDER BY f.amfi_scheme_code),'')) AS digest FROM mf.fund_facts f"
    ).fetchone()


def test_reviewed_stage_replays_atomically_without_fund_facts(pg_dsn):
    if not pg_dsn:
        pytest.skip("MF_TEST_DSN is absent; only manual FULL exercises PostgreSQL")
    raw = FIXTURE.read_bytes()
    assert hashlib.sha256(raw).hexdigest() == E9_BATCH_SHA256
    with psycopg.connect(pg_dsn, row_factory=dict_row, autocommit=True) as conn:
        name = conn.execute("SELECT current_database() AS name").fetchone()["name"]
        assert name == "mfdataindia_test", "E9 PostgreSQL replay requires the fixed scratch DB"
        before_facts = _fund_facts_snapshot(conn)
        conn.execute(MIGRATION.read_text())
        conn.autocommit = False

        # A fresh transaction starts from the reviewed batch, never fund_facts.
        conn.execute(
            "DELETE FROM mf_e9.reviewed_factsheet_evidence WHERE batch_sha256=%s",
            (E9_BATCH_SHA256,),
        )
        conn.commit()
        assert stage_reviewed_batch(conn, raw) == {
            "input_fields": 36, "inserted": 36, "unchanged": 0,
        }
        assert stage_reviewed_batch(conn, raw) == {
            "input_fields": 36, "inserted": 0, "unchanged": 36,
        }
        counts = conn.execute(
            "SELECT count(*) AS n, count(*) FILTER (WHERE date_state='UNKNOWN_NOT_STATED') AS unknown "
            "FROM mf_e9.reviewed_factsheet_evidence WHERE batch_sha256=%s",
            (E9_BATCH_SHA256,),
        ).fetchone()
        assert counts == {"n": 36, "unknown": 23}
        assert _fund_facts_snapshot(conn) == before_facts

        # PostgreSQL CHECK must reject NULL AUM; CHECK's three-valued logic
        # would otherwise admit it unless the non-NULL condition is explicit.
        with pytest.raises(psycopg.errors.CheckViolation):
            with conn.transaction():
                conn.execute(
                    "INSERT INTO mf_e9.reviewed_factsheet_evidence "
                    "(batch_sha256,candidate_tlws_mf_id,field,issuer,source_scheme_label,"
                    "publisher_edition,source_pdf_sha256,source_pdf_page,source_literal,"
                    "numeric_value,text_value,metric_as_of,date_state,identity_state) "
                    "SELECT batch_sha256,'00000000-0000-0000-0000-000000000001'::uuid,field,"
                    "issuer,source_scheme_label,publisher_edition,source_pdf_sha256,"
                    "source_pdf_page,source_literal,NULL,text_value,metric_as_of,date_state,"
                    "identity_state FROM mf_e9.reviewed_factsheet_evidence "
                    "WHERE batch_sha256=%s AND field='closing_aum_crore_inr' LIMIT 1",
                    (E9_BATCH_SHA256,),
                )

        # Force a late conflict after one missing key. The candidate insert must
        # roll back with the entire call, leaving the first key missing.
        first = conn.execute(
            "SELECT candidate_tlws_mf_id,field FROM mf_e9.reviewed_factsheet_evidence "
            "WHERE batch_sha256=%s ORDER BY candidate_tlws_mf_id,field LIMIT 1",
            (E9_BATCH_SHA256,),
        ).fetchone()
        last = conn.execute(
            "SELECT candidate_tlws_mf_id,field FROM mf_e9.reviewed_factsheet_evidence "
            "WHERE batch_sha256=%s AND field='primary_benchmark' "
            "ORDER BY candidate_tlws_mf_id DESC LIMIT 1",
            (E9_BATCH_SHA256,),
        ).fetchone()
        conn.execute(
            "DELETE FROM mf_e9.reviewed_factsheet_evidence "
            "WHERE batch_sha256=%s AND candidate_tlws_mf_id=%s AND field=%s",
            (E9_BATCH_SHA256, first["candidate_tlws_mf_id"], first["field"]),
        )
        conn.execute(
            "UPDATE mf_e9.reviewed_factsheet_evidence SET text_value='TAMPERED' "
            "WHERE batch_sha256=%s AND candidate_tlws_mf_id=%s AND field=%s",
            (E9_BATCH_SHA256, last["candidate_tlws_mf_id"], last["field"]),
        )
        conn.commit()
        with pytest.raises(ValueError, match="different content"):
            stage_reviewed_batch(conn, raw)
        after_failure = conn.execute(
            "SELECT count(*) AS n FROM mf_e9.reviewed_factsheet_evidence WHERE batch_sha256=%s",
            (E9_BATCH_SHA256,),
        ).fetchone()
        assert after_failure["n"] == 35
        assert _fund_facts_snapshot(conn) == before_facts
        conn.execute(
            "DELETE FROM mf_e9.reviewed_factsheet_evidence WHERE batch_sha256=%s",
            (E9_BATCH_SHA256,),
        )
