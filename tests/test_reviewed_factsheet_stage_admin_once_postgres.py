"""Synthetic native proof of the exact one-transaction admin E9 boundary."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import psycopg
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
import pytest

from mfdataindia.enrichment import reviewed_factsheet_stage_admin_once as admin
from mfdataindia.enrichment import reviewed_factsheet_stage_dev as dev
from mfdataindia.enrichment.reviewed_factsheet_stage import parse_reviewed_batch

pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[1]
SCHEMA = (ROOT / "sql/optional/057_e9_admin_one_time_schema.sql").read_bytes()


class AsRole:
    autocommit = True

    def __init__(self, conn, role):
        self.conn = conn
        self.info = SimpleNamespace(dbname="mfdataindia", user=role)

    def transaction(self):
        return self.conn.transaction()

    def cursor(self, **kwargs):
        return self.conn.cursor(**kwargs)


def _synthetic_inputs(monkeypatch):
    batch = (ROOT / "tests/fixtures/e9_reviewed_batch.json").read_bytes()
    source = parse_reviewed_batch(batch)
    codes = {family: 100001 + n for n, family in
             enumerate(sorted({r["candidate_tlws_mf_id"] for r in source}), 1)}
    witnesses = [{"batch_sha256": dev.E9_BATCH_SHA256,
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
                  "canonical_fund_facts_write": "HELD"} for r in source]
    manifest = json.dumps({"format": "MFDATA_E9_DURABLE_EVIDENCE_IMPORT_MANIFEST_V1",
                           "source_batch_sha256": dev.E9_BATCH_SHA256,
                           "snapshot_dataset_version": 152, "rows": witnesses},
                          sort_keys=True, separators=(",", ":")).encode()
    monkeypatch.setattr(dev, "DEV_MANIFEST_SHA256", hashlib.sha256(manifest).hexdigest())
    expected = []
    for r in source:
        row = {"canonical_family_id_at_snapshot": str(r["candidate_tlws_mf_id"]),
               "regular_growth_amfi_code_at_snapshot": codes[r["candidate_tlws_mf_id"]],
               "current_dataset_version": 152, "field": r["field"],
               "existing_facts_source": "LEGACY",
               "existing_facts_source_updated_at": None,
               "existing_facts_fetched_at": None}
        if r["field"] == "closing_aum_crore_inr":
            row["existing_target_aum_inr_crore"] = "1.000000"
        else:
            row["existing_target_benchmark"] = "Index"
            row["existing_target_benchmark_name"] = "Index Total Return"
        expected.append(row)
    baseline = json.dumps(expected, sort_keys=True, separators=(",", ":")).encode()
    monkeypatch.setattr(admin, "BASELINE_SHA256", hashlib.sha256(baseline).hexdigest())
    return batch, manifest, baseline, codes


def test_admin_e9_native_one_transaction_rollback_commit_and_reader(pg_dsn, monkeypatch):
    if not pg_dsn:
        pytest.skip("MF_TEST_DSN absent; native proof requires isolated PostgreSQL")
    batch, manifest, baseline, codes = _synthetic_inputs(monkeypatch)
    with psycopg.connect(pg_dsn, autocommit=True) as server:
        roles = ("mfdata_admin", "mfdata_verified_reader", "mfdata_ingest")
        if (server.execute("SELECT 1 FROM pg_roles WHERE rolname=ANY(%s)", (list(roles),)).fetchone() or
                server.execute("SELECT 1 FROM pg_database WHERE datname='mfdataindia'").fetchone()):
            pytest.fail("synthetic E9 DB/role names already present; no mutation attempted")
        created_roles = []
        created_db = False
        try:
            for role in roles:
                server.execute(f"CREATE ROLE {role} LOGIN")
                created_roles.append(role)
            server.execute("CREATE DATABASE mfdataindia OWNER mfdata_admin")
            created_db = True
            dsn = make_conninfo(pg_dsn, dbname="mfdataindia")
            with psycopg.connect(dsn, autocommit=True, row_factory=dict_row) as db:
                db.execute("CREATE SCHEMA mf")
                db.execute("CREATE TABLE mf.dataset_summary (singleton boolean, dataset_version integer)")
                db.execute("INSERT INTO mf.dataset_summary VALUES (true,152)")
                db.execute("CREATE TABLE mf.fund_family (tlws_mf_id text PRIMARY KEY, group_key text UNIQUE)")
                db.execute("CREATE TABLE mf.fund_variants (group_key text, amfi_scheme_code integer)")
                db.execute("CREATE TABLE mf.funds (amfi_scheme_code integer, plan_type text, "
                           "plan_source text, option_type text, in_scope boolean, "
                           "is_active boolean, is_defunct boolean)")
                db.execute("CREATE TABLE mf.fund_facts (amfi_scheme_code integer, aum numeric(20,6), "
                           "benchmark text, benchmark_name text, source text, "
                           "source_updated_at timestamptz, fetched_at timestamptz)")
                for n, (family, code) in enumerate(codes.items()):
                    key = f"synthetic-{n}"
                    db.execute("INSERT INTO mf.fund_family VALUES (%s,%s)", (str(family), key))
                    db.execute("INSERT INTO mf.fund_variants VALUES (%s,%s)", (key, code))
                    db.execute("INSERT INTO mf.funds VALUES (%s,'REGULAR','COLUMN','GROWTH',true,true,false)", (code,))
                    db.execute("INSERT INTO mf.fund_facts VALUES (%s,1.000000,'Index','Index Total Return',"
                               "'LEGACY',NULL,NULL)", (code,))
                db.execute("GRANT USAGE ON SCHEMA mf TO mfdata_admin,mfdata_verified_reader")
                db.execute("GRANT SELECT ON ALL TABLES IN SCHEMA mf TO mfdata_admin,mfdata_verified_reader")
                facts_before = db.execute("SELECT count(*) AS n FROM mf.fund_facts").fetchone()["n"]
                db.execute("UPDATE mf.fund_facts SET benchmark='Drift' WHERE amfi_scheme_code=%s",
                           (next(iter(codes.values())),))
                db.execute("SET ROLE mfdata_admin")
                with pytest.raises(ValueError, match="target values drifted"):
                    admin.stage_admin_once(AsRole(db, "mfdata_admin"), batch, manifest, baseline, SCHEMA)
                assert db.execute("SELECT to_regnamespace('mf_e9') AS n").fetchone()["n"] is None
                db.execute("RESET ROLE")
                db.execute("UPDATE mf.fund_facts SET benchmark='Index'")
                db.execute("ALTER ROLE mfdata_verified_reader CREATEROLE")
                db.execute("SET ROLE mfdata_admin")
                with pytest.raises(psycopg.Error, match="effective role privileges"):
                    admin.stage_admin_once(AsRole(db, "mfdata_admin"), batch, manifest, baseline, SCHEMA)
                assert db.execute("SELECT to_regnamespace('mf_e9') AS n").fetchone()["n"] is None
                db.execute("RESET ROLE")
                db.execute("ALTER ROLE mfdata_verified_reader NOCREATEROLE")
                db.execute("SET ROLE mfdata_admin")
                receipt = admin.stage_admin_once(AsRole(db, "mfdata_admin"), batch, manifest, baseline, SCHEMA)
                assert receipt["inserted"] == 36
                db.execute("RESET ROLE")
                assert db.execute("SELECT count(*) AS n FROM mf.fund_facts").fetchone()["n"] == facts_before
                db.execute("SET ROLE mfdata_verified_reader")
                result = admin.verify_private_postcommit(
                    AsRole(db, "mfdata_verified_reader"), batch, manifest, baseline, receipt)
                assert result["fields"] == 36 and result["unknown_dates"] == 23
                assert db.execute("SELECT has_table_privilege('mf_e9.reviewed_factsheet_evidence','INSERT') AS allowed").fetchone()["allowed"] is False
        finally:
            if created_db:
                server.execute("DROP DATABASE mfdataindia WITH (FORCE)")
            for role in reversed(created_roles):
                server.execute(f"DROP ROLE {role}")
