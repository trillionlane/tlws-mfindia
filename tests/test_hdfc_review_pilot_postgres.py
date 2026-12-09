"""Hosted disposable PostgreSQL18, direct non-elevated owner/generator/reader."""

from copy import deepcopy
import json
from pathlib import Path
import time

import psycopg
from psycopg import sql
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


def predecessor_checks(conn):
    return conn.execute("""SELECT c.oid,t.relname,c.conname,c.convalidated,
        pg_get_constraintdef(c.oid,false) AS definition,
        EXISTS(SELECT 1 FROM pg_depend d WHERE d.classid='pg_constraint'::regclass
            AND d.objid=c.oid AND d.refclassid='pg_proc'::regclass
            AND d.refobjid='mf_review.canonical_json(jsonb)'::regprocedure) AS helper_dependent
        FROM pg_constraint c JOIN pg_class t ON t.oid=c.conrelid
        WHERE c.contype='c' AND c.conrelid IN (
            'mf_hdfc.hdfc_factsheet'::regclass,
            'mf_hdfc.hdfc_factsheet_reconciliation'::regclass)
        ORDER BY c.oid""").fetchall()


@pytest.fixture
def predecessor(ro01_db):
    with PostgresStore(ro01_db, use_copy=False) as db:
        db.apply_migrations(ROOT / "sql/optional", files=("054_hdfc_factsheet_staging.sql",))
    return ro01_db


@pytest.fixture
def installed(predecessor):
    ro01_db = predecessor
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
        # A connection context does not BEGIN until its first statement. The
        # supported installer checks INTRANS before issuing any SQL itself.
        with owner.transaction():
            profiles.reconcile(owner, profiles.BROAD)
    with connect(ro01_db) as owner:
        before = state(owner)
        checks_before = predecessor_checks(owner)
        assert sorted(c["relname"] for c in checks_before if c["helper_dependent"]) == [
            "hdfc_factsheet",
            "hdfc_factsheet_reconciliation",
        ]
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
        # Exactly the two 054 hash seals were removed. All other CHECK objects
        # (OIDs, definitions and validation states) are retained byte-for-byte.
        assert predecessor_checks(owner) == [c for c in checks_before if not c["helper_dependent"]]
        assert {
            r["tgname"]
            for r in owner.execute("""SELECT tgname FROM pg_trigger
            WHERE NOT tgisinternal AND tgrelid IN ('mf_hdfc.hdfc_factsheet'::regclass,
                'mf_hdfc.hdfc_factsheet_reconciliation'::regclass)""")
        } >= {
            "hdfc_factsheet_sealed",
            "hdfc_reconciliation_sealed",
            "hdfc_factsheet_immutable",
            "hdfc_factsheet_reconciliation_immutable",
        }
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
@pytest.mark.parametrize(
    "drift",
    [
        "replaced_with_stronger_guard",
        "extra_validated_helper",
        "extra_unvalidated_seal",
        "expected_seal_unvalidated",
        "two_helpers_on_one_table",
        "missing_seal",
        "helper_name_in_literal_only",
    ],
)
def test_native_migration_rejects_predecessor_drift_without_dropping_constraints(
    predecessor, drift
):
    with connect(predecessor) as owner:
        original = next(
            c
            for c in predecessor_checks(owner)
            if c["helper_dependent"] and c["relname"] == "hdfc_factsheet"
        )
        if drift not in {"extra_validated_helper", "extra_unvalidated_seal"}:
            owner.execute(
                sql.SQL("ALTER TABLE mf_hdfc.hdfc_factsheet DROP CONSTRAINT {}").format(
                    sql.Identifier(original["conname"])
                )
            )
        if drift == "replaced_with_stronger_guard":
            # The old substring/count gate would remove this additional invariant.
            owner.execute("""ALTER TABLE mf_hdfc.hdfc_factsheet ADD CONSTRAINT altered_seal
                CHECK(draft_id=encode(sha256(convert_to(mf_review.canonical_json(draft),'UTF8')),'hex')
                      AND amfi_scheme_code=101762)""")
        elif drift == "extra_validated_helper":
            owner.execute("""ALTER TABLE mf_hdfc.hdfc_factsheet ADD CONSTRAINT extra_helper
                CHECK(mf_review.canonical_json(draft)<>'null')""")
        elif drift == "extra_unvalidated_seal":
            # NOT VALID still checks new inserts; leaving this behind retains
            # the forbidden caller-side helper dependency after installation.
            owner.execute("""ALTER TABLE mf_hdfc.hdfc_factsheet ADD CONSTRAINT extra_seal
                CHECK(draft_id=encode(sha256(convert_to(mf_review.canonical_json(draft),'UTF8')),'hex'))
                NOT VALID""")
        elif drift == "expected_seal_unvalidated":
            owner.execute(
                sql.SQL("ALTER TABLE mf_hdfc.hdfc_factsheet ADD CONSTRAINT {} {} NOT VALID").format(
                    sql.Identifier(original["conname"]), sql.SQL(original["definition"])
                )
            )
        elif drift == "two_helpers_on_one_table":
            owner.execute("""ALTER TABLE mf_hdfc.hdfc_factsheet_reconciliation ADD CONSTRAINT extra_helper
                CHECK(mf_review.canonical_json(report)<>'null')""")
        elif drift == "helper_name_in_literal_only":
            # Textual mentions do not establish an actual function dependency.
            owner.execute("""ALTER TABLE mf_hdfc.hdfc_factsheet ADD CONSTRAINT misleading_literal
                CHECK('mf_review.canonical_json('<>'')""")
        before = state(owner)
        checks_before = predecessor_checks(owner)
        search_path_before = owner.execute("SHOW search_path").fetchone()
        with pytest.raises(
            psycopg.errors.RaiseException, match="predecessor seal constraints differ"
        ):
            owner.execute((ROOT / "sql/optional" / MIGRATION).read_text())
        owner.execute("ROLLBACK")
        assert predecessor_checks(owner) == checks_before
        assert state(owner) == before
        assert owner.execute("SHOW search_path").fetchone() == search_path_before
        assert owner.execute("""SELECT to_regclass('mf_hdfc.source_documents') AS original,
            to_regclass('mf_hdfc.extraction_batches') AS batch,
            to_regprocedure('mf_hdfc.seal_private_review()') AS seal""").fetchone() == {
            "original": None,
            "batch": None,
            "seal": None,
        }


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


@pytest.mark.parametrize("ro01_db", ["core"], indirect=True)
def test_native_operator_entrypoint_private_commit_and_report(
    installed, prepared, tmp_path, capsys, monkeypatch
):
    from mfdataindia.enrichment import hdfc_review_operator as operator
    from test_hdfc_review_operations import retained, operator_args

    bundle = retained(prepared, tmp_path)
    history = tmp_path / "operator-history"
    history.mkdir(mode=0o700)
    environment = {
        "MFDATA_HDFC_STAGE_DSN": "host=/cloudsql/trillionlane-dev:asia-south1:tlws-mf-data-dev dbname=mfdataindia user=mfdata_verified_generator password=synthetic"
    }
    # Only transport is redirected; the real CLI target guard and real direct
    # generator SQL/transaction/reader boundaries still execute.
    monkeypatch.setattr(
        operator, "open_writer", lambda dsn: connect(installed, "mfdata_verified_generator")
    )
    assert operator.main(operator_args(bundle, history), environment=environment) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["effect"] == "COMMITTED_DRAFT_VERIFIED"
    assert receipt["state"] == "PRIVATE_OWNER_REPORT_WRITTEN"
    assert (history / "OWNER_REPORT.private.md").is_file()
    with connect(installed, "mfdata_verified_generator") as conn:
        row = conn.execute(
            "SELECT recorded_by::text AS actor,document FROM mf_hdfc.extraction_batches WHERE batch_id=%s",
            (receipt["batch_id"],),
        ).fetchone()
        assert row["actor"] == "mfdata_verified_generator"
        assert fingerprint(row["document"]) == receipt["batch_id"]
    # Operator re-entry stops before a second connection/submission. The library
    # still has separately tested idempotent append/readback, never blind replay.
    assert operator.main(operator_args(bundle, history), environment=environment) == 1
    capsys.readouterr()
    with connect(installed) as owner:
        assert (
            owner.execute("SELECT count(*) AS n FROM mf_hdfc.extraction_batches").fetchone()["n"]
            == 1
        )
    with connect(installed, "mfdata_verified_reader") as reader:
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            reader.execute("SELECT * FROM mf_hdfc.extraction_batches")
