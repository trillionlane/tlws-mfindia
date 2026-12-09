"""Hosted disposable PostgreSQL18, direct non-elevated owner/generator/reader."""

from copy import deepcopy
import json
from pathlib import Path
import time

import psycopg
import pytest
from psycopg.types.json import Jsonb

from mfdataindia.enrichment import hdfc_review_pilot as pilot, hdfc_review_store as store
from mfdataindia.review import reader_access_profile as profiles
from mfdataindia.review.policy import fingerprint
from mfdataindia.store.postgres import PostgresStore
from test_hdfc_review_pilot import prepared as prepared, claim, execute
from test_ro01_reader_policy_postgres import ro01_db as ro01_db, connect

pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[1]
MIGRATION = "055_hdfc_private_review_pilot.sql"


def state(conn):
    # Full fixture business rows and all mf_review relation/function ACLs.
    return {
        "business": conn.execute("""SELECT jsonb_build_object(
            'funds',(SELECT jsonb_agg(to_jsonb(f) ORDER BY amfi_scheme_code) FROM mf.funds f),
            'facts',(SELECT jsonb_agg(to_jsonb(f) ORDER BY amfi_scheme_code) FROM mf.fund_facts f),
            'nav',(SELECT jsonb_agg(to_jsonb(f) ORDER BY amfi_scheme_code,nav_date) FROM mf.nav_history f)) AS value""").fetchone()[
            "value"
        ],
        "review_acl": conn.execute("""SELECT 'table' AS kind,oid::text,relacl::text AS acl
            FROM pg_class WHERE relnamespace='mf_review'::regnamespace
            UNION ALL SELECT 'function',oid::text,proacl::text FROM pg_proc
            WHERE pronamespace='mf_review'::regnamespace ORDER BY 1,2""").fetchall(),
    }


@pytest.fixture
def installed(ro01_db):
    with PostgresStore(ro01_db, use_copy=False) as db:
        db.apply_migrations(ROOT / "sql/optional", files=("054_hdfc_factsheet_staging.sql",))
    historical = {
        "format": "hdfc-factsheet-draft-v1",
        "identity": {"code": 101762},
        "reporting_date": "2026-09-30",
        "source_sha256": "a" * 64,
    }
    historical_report = {
        "format": "hdfc-factsheet-reconciliation-v1",
        "draft_id": fingerprint(historical),
    }
    with connect(ro01_db, autocommit=False) as owner:
        profiles.reconcile(owner, profiles.BROAD)
    with connect(ro01_db) as owner:
        before = state(owner)
        owner.execute(
            "INSERT INTO mf_hdfc.hdfc_factsheet(draft_id,amfi_scheme_code,reporting_date,source_sha256,draft) VALUES(%s,101762,'2026-09-30',%s,%s)",
            (fingerprint(historical), "a" * 64, Jsonb(historical)),
        )
        owner.execute(
            "INSERT INTO mf_hdfc.hdfc_factsheet_reconciliation(reconciliation_id,draft_id,report) VALUES(%s,%s,%s)",
            (fingerprint(historical_report), fingerprint(historical), Jsonb(historical_report)),
        )
        old_rows = owner.execute(
            "SELECT to_jsonb(t) AS row FROM mf_hdfc.hdfc_factsheet t"
        ).fetchall()
        old_reports = owner.execute(
            "SELECT to_jsonb(t) AS row FROM mf_hdfc.hdfc_factsheet_reconciliation t"
        ).fetchall()
    with PostgresStore(ro01_db, use_copy=False) as db:
        db.apply_migrations(ROOT / "sql/optional", files=(MIGRATION,))
    with connect(ro01_db) as owner:
        assert state(owner) == before
        assert (
            owner.execute("SELECT to_jsonb(t) AS row FROM mf_hdfc.hdfc_factsheet t").fetchall()
            == old_rows
        )
        assert (
            owner.execute(
                "SELECT to_jsonb(t) AS row FROM mf_hdfc.hdfc_factsheet_reconciliation t"
            ).fetchall()
            == old_reports
        )
        # Supported migration-ledger re-entry does not replay the SQL.
    with PostgresStore(ro01_db, use_copy=False) as db:
        db.apply_migrations(ROOT / "sql/optional", files=(MIGRATION,))
    yield ro01_db
    with connect(ro01_db) as owner:
        assert state(owner) == before


@pytest.mark.parametrize("ro01_db", ["core"], indirect=True)
def test_native_direct_generator_append_replay_seals_denials_and_preservation(
    installed, prepared, tmp_path
):
    outcome, _ = execute(prepared, tmp_path)

    def factory():
        return connect(installed, "mfdata_verified_generator")

    first = store.stage(factory, prepared, outcome)
    assert first["effect"] == "COMMITTED_DRAFT_VERIFIED" and first["inserted_batch"]
    again = store.stage(factory, prepared, outcome)
    assert again["batch_id"] == first["batch_id"] and not again["inserted_batch"]
    source, document = store.batch_document(prepared, outcome)
    with factory() as generator:
        actual = generator.execute(
            "SELECT document,recorded_by::text AS actor FROM mf_hdfc.extraction_batches WHERE batch_id=%s",
            (first["batch_id"],),
        ).fetchone()
        assert actual == {"document": document, "actor": "mfdata_verified_generator"}
        assert pilot.owner_report(first["batch_id"], actual["document"])
        with pytest.raises(psycopg.errors.RaiseException, match="seal differs"):
            generator.execute(
                "INSERT INTO mf_hdfc.extraction_batches(batch_id,source_id,document) VALUES(%s,%s,%s)",
                ("0" * 64, first["source_id"], Jsonb(document)),
            )
        for statement in (
            "UPDATE mf_hdfc.extraction_batches SET document=document",
            "DELETE FROM mf_hdfc.extraction_batches",
            "TRUNCATE mf_hdfc.source_documents",
            "CREATE TABLE mf_hdfc.forbidden(i int)",
            "ALTER ROLE mfdata_verified_generator CREATEDB",
            "SELECT mf_review.canonical_json('{}'::jsonb)",
            "SELECT mf_hdfc.seal_private_review()",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                generator.execute(statement)
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            generator.execute(
                "INSERT INTO mf_hdfc.source_documents(source_id,document,recorded_by) VALUES(%s,%s,'mfdata_admin')",
                (fingerprint(source), Jsonb(source)),
            )
    with connect(installed, "mfdata_verified_reader") as reader:
        profiles.verify_selection(reader, profiles.BROAD)
        for statement in (
            "SELECT * FROM mf_hdfc.extraction_batches",
            "INSERT INTO mf.funds(amfi_scheme_code) VALUES(999)",
            "CREATE TABLE public.reader_forbidden(i int)",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                reader.execute(statement)
    with connect(installed, "mfdata_verified_admin") as reviewer:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            reviewer.execute("SELECT * FROM mf_hdfc.source_documents")


@pytest.mark.parametrize("ro01_db", ["core"], indirect=True)
def test_native_maximum_bounded_batch_and_late_readback_rollback(
    installed, prepared, tmp_path, monkeypatch
):
    outcome, _ = execute(prepared, tmp_path)
    from mfdataindia.enrichment.factsheet_vertex import canonical

    claims = [claim(prepared, key=f"fact_{i}", field=f"fact_{i}") for i in range(256)]
    claims += [
        claim(prepared, key=f"tag_{i}", field=f"tag_{i}", kind="tag", origin="ai_inferred")
        for i in range(128)
    ]
    raw = canonical({"claims": claims})
    assert len(raw) < 256 * 1024
    outcome["results"] = [pilot.compare_reply(prepared, raw)]

    def factory():
        return connect(installed, "mfdata_verified_generator")

    started = time.monotonic()
    result = store.stage(factory, prepared, outcome)
    assert result["effect"] == "COMMITTED_DRAFT_VERIFIED"
    print(
        "HDFC_MAX_BATCH_NATIVE",
        json.dumps(
            {
                "claims": len(claims),
                "response_bytes": len(raw),
                "transaction_seconds": result["transaction_elapsed_before_commit_seconds"],
                "complete_seconds": format(time.monotonic() - started, ".6f"),
            }
        ),
    )
    with factory() as conn:
        before = conn.execute(
            "SELECT to_jsonb(t) AS row FROM mf_hdfc.extraction_batches t ORDER BY batch_id"
        ).fetchall()
        source_before = conn.execute(
            "SELECT to_jsonb(t) AS row FROM mf_hdfc.source_documents t ORDER BY source_id"
        ).fetchall()
    append = store._append_and_readback

    def late_failure(conn, source, document):
        append(conn, source, document)
        raise ValueError("SYNTHETIC_SECRET_MARKER")

    monkeypatch.setattr(store, "_append_and_readback", late_failure)
    changed = deepcopy(outcome)
    changed["model_usage"]["prompt_tokens"] += 1
    failed = store.stage(factory, prepared, changed)
    assert failed["effect"] == "ROLLBACK_CONFIRMED"
    assert "SYNTHETIC_SECRET_MARKER" not in json.dumps(failed)
    with factory() as conn:
        assert (
            conn.execute(
                "SELECT to_jsonb(t) AS row FROM mf_hdfc.extraction_batches t ORDER BY batch_id"
            ).fetchall()
            == before
        )
        assert (
            conn.execute(
                "SELECT to_jsonb(t) AS row FROM mf_hdfc.source_documents t ORDER BY source_id"
            ).fetchall()
            == source_before
        )
