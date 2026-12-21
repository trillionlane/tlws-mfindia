"""Native scratch proof for the fixed DEV E9 identity and insert guards."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
import pytest

from mfdataindia.enrichment import reviewed_factsheet_stage_dev as dev
from mfdataindia.enrichment.reviewed_factsheet_stage import parse_reviewed_batch

pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[1]
BATCH = ROOT / "tests/fixtures/e9_reviewed_batch.json"
MIGRATION = ROOT / "sql/optional/056_reviewed_factsheet_evidence.sql"


class DevConnection:
    """Use a scratch transport while retaining the fixed DEV identity guard."""

    info = SimpleNamespace(dbname="mfdataindia", user="mfdata_ingest")
    autocommit = True

    def __init__(self, scratch):
        self.scratch = scratch

    def transaction(self):
        return self.scratch.transaction()

    def cursor(self, **kwargs):
        return self.scratch.cursor(**kwargs)


def _manifest(monkeypatch):
    batch = BATCH.read_bytes()
    rows = parse_reviewed_batch(batch)
    codes = {family: 100001 + n for n, family in
             enumerate(sorted({r["candidate_tlws_mf_id"] for r in rows}), 1)}
    witnesses = []
    for r in rows:
        witnesses.append({
            "batch_sha256": dev.E9_BATCH_SHA256,
            "family_id_current_v152": str(r["candidate_tlws_mf_id"]),
            "representative_regular_growth_code_at_v152": codes[r["candidate_tlws_mf_id"]],
            "field": r["field"], "value": r["source_literal"],
            "unit": "INR crore as published" if r["field"] == "closing_aum_crore_inr" else "source literal",
            "metric_as_of": r["metric_as_of"].isoformat() if r["metric_as_of"] else None,
            "date_state": r["date_state"], "issuer": r["issuer"],
            "source_scheme_label": r["source_scheme_label"],
            "publisher_edition": r["publisher_edition"],
            "source_pdf_sha256": r["source_pdf_sha256"],
            "source_pdf_page": r["source_pdf_page"],
            "target": "mf_e9.reviewed_factsheet_evidence",
            "identity_state_on_durable_stage": "CANDIDATE_UNVERIFIED",
            "canonical_fund_facts_write": "HELD",
        })
    raw = (json.dumps({"format": "MFDATA_E9_DURABLE_EVIDENCE_IMPORT_MANIFEST_V1",
                       "source_batch_sha256": dev.E9_BATCH_SHA256,
                       "snapshot_dataset_version": 152, "rows": witnesses},
                      sort_keys=True, separators=(",", ":")) + "\n").encode()
    monkeypatch.setattr(dev, "DEV_MANIFEST_SHA256", hashlib.sha256(raw).hexdigest())
    return batch, raw, codes


def test_dev_identity_and_insert_are_native_atomic_in_scratch(pg_dsn, monkeypatch):
    if not pg_dsn:
        pytest.skip("MF_TEST_DSN absent; native DEV E9 proof requires scratch PostgreSQL")
    batch, manifest, codes = _manifest(monkeypatch)
    name = "e9_dev_guard_" + uuid4().hex[:12]
    ident = sql.Identifier(name)
    with psycopg.connect(pg_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(ident))
        try:
            with psycopg.connect(make_conninfo(pg_dsn, dbname=name),
                                 autocommit=True, row_factory=dict_row) as scratch:
                scratch.execute("CREATE SCHEMA mf")
                scratch.execute("CREATE TABLE mf.dataset_summary (singleton boolean, dataset_version integer)")
                scratch.execute("INSERT INTO mf.dataset_summary VALUES (true,152)")
                scratch.execute("CREATE TABLE mf.fund_family (tlws_mf_id text PRIMARY KEY, "
                                "group_key text UNIQUE)")
                scratch.execute("CREATE TABLE mf.fund_variants (group_key text, amfi_scheme_code integer)")
                scratch.execute("CREATE TABLE mf.funds (amfi_scheme_code integer, plan_type text, "
                                "plan_source text, option_type text, in_scope boolean, "
                                "is_active boolean, is_defunct boolean)")
                scratch.execute("CREATE TABLE mf.fund_facts (amfi_scheme_code integer, witness text)")
                scratch.execute("INSERT INTO mf.fund_facts VALUES (999999,'untouched')")
                for n, (family, code) in enumerate(codes.items()):
                    key = f"synthetic-{n}"
                    scratch.execute("INSERT INTO mf.fund_family VALUES (%s,%s)", (str(family), key))
                    scratch.execute("INSERT INTO mf.fund_variants VALUES (%s,%s)", (key, code))
                    scratch.execute("INSERT INTO mf.funds VALUES (%s,'REGULAR','COLUMN','GROWTH',true,true,false)",
                                    (code,))
                scratch.execute(MIGRATION.read_text())
                first_family = str(next(iter(codes)))
                with pytest.raises(psycopg.errors.UndefinedFunction):
                    scratch.execute("SELECT 1 FROM mf.fund_family WHERE tlws_mf_id=ANY(%s::uuid[])",
                                    ([first_family],))
                before_facts = scratch.execute("SELECT * FROM mf.fund_facts").fetchall()
                conn = DevConnection(scratch)
                first = dev.stage_dev_reviewed_evidence(conn, batch, manifest)
                assert (first["input_fields"], first["inserted"], first["unchanged"],
                        first["family_count"], first["dataset_version"]) == (36, 36, 0, 18, 152)
                second = dev.stage_dev_reviewed_evidence(conn, batch, manifest)
                assert (second["inserted"], second["unchanged"], second["evidence_sha256"]) == (
                    0, 36, first["evidence_sha256"])
                assert scratch.execute("SELECT count(*) AS n FROM mf_e9.reviewed_factsheet_evidence").fetchone()["n"] == 36
                assert scratch.execute("SELECT * FROM mf.fund_facts").fetchall() == before_facts

                scratch.execute("UPDATE mf.dataset_summary SET dataset_version=153")
                assert dev.stage_dev_reviewed_evidence(conn, batch, manifest)["dataset_version"] == 153
                code = next(iter(codes.values()))
                scratch.execute("UPDATE mf.funds SET plan_source='NAME' WHERE amfi_scheme_code=%s", (code,))
                with pytest.raises(ValueError, match="current family"):
                    dev.stage_dev_reviewed_evidence(conn, batch, manifest)
                scratch.execute("UPDATE mf.funds SET plan_source='COLUMN' WHERE amfi_scheme_code=%s", (code,))
                scratch.execute("DELETE FROM mf_e9.reviewed_factsheet_evidence "
                                "WHERE candidate_tlws_mf_id=%s AND field='closing_aum_crore_inr'",
                                (first_family,))
                scratch.execute("UPDATE mf_e9.reviewed_factsheet_evidence SET source_literal='TAMPERED' "
                                "WHERE candidate_tlws_mf_id=%s AND field='primary_benchmark'",
                                (first_family,))
                with pytest.raises(ValueError, match="different content"):
                    dev.stage_dev_reviewed_evidence(conn, batch, manifest)
                assert scratch.execute("SELECT count(*) AS n FROM mf_e9.reviewed_factsheet_evidence").fetchone()["n"] == 35
                assert scratch.execute("SELECT * FROM mf.fund_facts").fetchall() == before_facts
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(ident))
