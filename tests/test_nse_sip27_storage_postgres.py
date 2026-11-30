"""Descriptor-bound PostgreSQL 18 proof for additive SIP27 persistence.

The suite never consumes an application/shared DSN and never creates a runtime.
It runs only when MFDATA_SIP27_PG_DESCRIPTOR names the task-owned cached PG18
container on authenticated 127.0.0.1 transport. The runtime owner remains
responsible for starting and removing that disposable container.
"""

from hashlib import sha256
import json
import os
from pathlib import Path
from uuid import UUID, uuid4

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
import pytest

from mfdataindia.nse import contract as c
from mfdataindia.nse import sip27_storage, sip27_store, source_roles, source_storage, store


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "tests/fixtures/nse_sip27/source.psv").read_bytes()
DESCRIPTOR_ENV = "MFDATA_SIP27_PG_DESCRIPTOR"
TASK_ID = "mfdata-sip27-persistence-20261130"
ROLES = (
    "mfdata_admin",
    "mfdata_verified_reader",
    "mfdata_ingest",
    source_roles.OWNER,
    source_roles.WRITER,
    "mfdata_public_fixture",
)
pytestmark = pytest.mark.postgres


def _descriptor():
    path = os.environ.get(DESCRIPTOR_ENV)
    if not path:
        pytest.skip(f"set {DESCRIPTOR_ENV} to the task-owned PG18 descriptor")
    document = json.loads(Path(path).read_text())
    assert set(document) == {
        "format",
        "task_id",
        "container_id",
        "image",
        "image_id",
        "host",
        "port",
        "database",
        "user",
        "password",
        "postgres_major",
        "external",
    }
    assert document["format"] == "mfdata-task-pg18-descriptor-v1"
    assert document["task_id"] == TASK_ID
    assert document["container_id"] and document["image_id"]
    assert document["image"] == "postgres:18.6-alpine"
    assert document["host"] == "127.0.0.1"
    assert type(document["port"]) is int and 1024 <= document["port"] <= 65535
    assert document["database"] == "postgres"
    assert document["user"] == "postgres"
    assert type(document["password"]) is str and len(document["password"]) >= 24
    assert document["postgres_major"] == 18
    assert document["external"] is False
    return document


def _connect(descriptor, database, role, password, *, autocommit=True):
    return psycopg.connect(
        host=descriptor["host"],
        port=descriptor["port"],
        dbname=database,
        user=role,
        password=password,
        connect_timeout=5,
        sslmode="disable",
        autocommit=autocommit,
        row_factory=dict_row,
    )


@pytest.fixture(scope="module")
def database():
    descriptor = _descriptor()
    role_password = descriptor["password"] + "-role"
    with _connect(
        descriptor,
        descriptor["database"],
        descriptor["user"],
        descriptor["password"],
    ) as root:
        version = root.execute(
            "SELECT current_setting('server_version_num')::integer / 10000 AS major"
        ).fetchone()
        assert version["major"] == 18
        for role in ROLES:
            root.execute(
                sql.SQL(
                    "CREATE ROLE {} LOGIN PASSWORD {} NOINHERIT NOSUPERUSER "
                    "NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
                ).format(sql.Identifier(role), sql.Literal(role_password))
            )
        root.execute(
            sql.SQL("CREATE DATABASE mfdataindia OWNER {}").format(
                sql.Identifier("mfdata_admin")
            )
        )
    try:
        with _connect(
            descriptor,
            "mfdataindia",
            descriptor["user"],
            descriptor["password"],
        ) as root:
            root.execute("CREATE SCHEMA mf AUTHORIZATION mfdata_admin")
            root.execute(
                """CREATE TABLE mf.amcs(amc_id integer PRIMARY KEY);
                CREATE TABLE mf.funds(amfi_scheme_code integer PRIMARY KEY);
                CREATE TABLE mf.nav_history(
                  amfi_scheme_code integer,nav_date date,nav numeric,source text);
                CREATE SCHEMA mf_nse AUTHORIZATION mfdata_nse_owner"""
            )
        with _connect(
            descriptor,
            "mfdataindia",
            source_roles.OWNER,
            role_password,
            autocommit=False,
        ) as owner:
            owner.execute("BEGIN")
            source_storage.install(owner)
            owner.commit()
            owner.execute("BEGIN")
            sip27_storage.install(owner)
            owner.commit()
        yield {
            "descriptor": descriptor,
            "role_password": role_password,
        }
    finally:
        with _connect(
            descriptor,
            descriptor["database"],
            descriptor["user"],
            descriptor["password"],
        ) as root:
            root.execute("DROP DATABASE IF EXISTS mfdataindia WITH (FORCE)")
            for role in reversed(ROLES):
                root.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))


def db_connect(database, role=source_roles.WRITER, *, autocommit=True):
    return _connect(
        database["descriptor"],
        "mfdataindia",
        role,
        database["role_password"],
        autocommit=autocommit,
    )


def plan(raw=SOURCE, *, source_date="2026-11-29", minute=13, marker="first"):
    return sip27_store.prepare(
        raw,
        source_date=source_date,
        retrieved_at=f"2026-11-29T{minute:02d}:13:27.123456Z",
        provenance={
            "environment": "SYNTHETIC_TEST",
            "filename": f"{marker}.psv",
            "capture": marker,
        },
    )


def publish(database, publication, operation_id=None, expected=(None, 0)):
    operation_id = operation_id or str(uuid4())
    with db_connect(database, autocommit=False) as writer:
        result = sip27_store.publish(
            writer,
            publication,
            operation_id,
            expected_head=expected,
        )
    return operation_id, result


def counts(conn):
    return {
        name: conn.execute(
            sql.SQL("SELECT count(*)::integer AS count FROM mf_nse.{}").format(
                sql.Identifier(name)
            )
        ).fetchone()["count"]
        for name in (
            "sip_artifacts",
            "sip_snapshots",
            "sip_occurrences",
            "sip_operations",
        )
    }


def test_01_install_definition_acl_and_parent_preservation(database):
    with db_connect(database, source_roles.OWNER, autocommit=False) as owner:
        sip27_storage.verify(owner, owner=True)
        configuration = owner.execute(
            """SELECT version,definition_hash,catalogue_hash
            FROM mf_nse.sip_configuration"""
        ).fetchone()
        assert configuration["version"] == sip27_storage.PROFILE
        assert configuration["definition_hash"] == sip27_storage.MIGRATION_SHA256
        assert c.HASH.fullmatch(configuration["catalogue_hash"])
        assert (
            sip27_storage.catalogue_digest(owner)
            == configuration["catalogue_hash"]
        )
        owner.rollback()
    with db_connect(database) as writer:
        assert writer.execute("SELECT * FROM mf_nse.sip_head").fetchone() == {
            "singleton": True,
            "snapshot_id": None,
            "generation": 0,
        }
        for relation in sip27_storage.IMMUTABLE_TABLES:
            assert writer.execute(
                "SELECT has_table_privilege(current_user,%s,'SELECT,INSERT') AS allowed",
                (f"mf_nse.{relation}",),
            ).fetchone()["allowed"]
            assert not writer.execute(
                "SELECT has_table_privilege(current_user,%s,'UPDATE,DELETE,TRUNCATE') AS allowed",
                (f"mf_nse.{relation}",),
            ).fetchone()["allowed"]
    for role in ("mfdata_verified_reader", "mfdata_ingest", "mfdata_public_fixture"):
        with db_connect(database, role) as denied:
            for relation in sip27_storage.RELATIONS:
                assert not denied.execute(
                    """SELECT has_table_privilege(current_user,c.oid,'SELECT') AS allowed
                    FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                    WHERE n.nspname='mf_nse' AND c.relname=%s""",
                    (relation,),
                ).fetchone()["allowed"]
                assert not denied.execute(
                    """SELECT has_any_column_privilege(
                      current_user,c.oid,'SELECT') AS allowed
                    FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                    WHERE n.nspname='mf_nse' AND c.relname=%s""",
                    (relation,),
                ).fetchone()["allowed"]


def test_02_publish_reads_back_every_literal_before_independent_head(database):
    operation, result = publish(database, plan())
    assert result["effect"] == "COMMITTED_VERIFIED"
    assert result["state"] == "PUBLISHED"
    assert result["head_advanced"] is True
    assert result["source_rows"] == 3
    with db_connect(database) as writer:
        head = writer.execute(
            "SELECT snapshot_id,generation FROM mf_nse.sip_head"
        ).fetchone()
        assert (str(head["snapshot_id"]), head["generation"]) == (
            result["candidate_snapshot_id"],
            1,
        )
        artifact = writer.execute(
            """SELECT content_hash,original_bytes,retrieved_at_literal
            FROM mf_nse.sip_artifacts WHERE artifact_id=%s""",
            (result["observation_artifact_id"],),
        ).fetchone()
        assert artifact["content_hash"] == sha256(SOURCE).hexdigest()
        assert bytes(artifact["original_bytes"]) == SOURCE
        assert artifact["retrieved_at_literal"] == "2026-11-29T13:13:27.123456Z"
        rows = writer.execute(
            """SELECT row_ordinal,source_line,original_cells
            FROM mf_nse.sip_occurrences ORDER BY row_ordinal"""
        ).fetchall()
        assert len(rows) == 3
        assert rows[0]["original_cells"] == rows[1]["original_cells"]
        assert [(row["row_ordinal"], row["source_line"]) for row in rows] == [
            (1, 2),
            (2, 3),
            (3, 4),
        ]
        assert all(len(row["original_cells"]) == 27 for row in rows)
    with db_connect(database, autocommit=False) as writer:
        inspection = sip27_store.inspect(writer, operation)
    assert inspection["effect"] == "COMMITTED_VERIFIED"
    assert inspection["receipt"]["report"] == result["receipt"]["report"]


def test_03_same_input_new_provenance_is_noop_with_immutable_receipt(database):
    with db_connect(database) as writer:
        head = writer.execute(
            "SELECT snapshot_id,generation FROM mf_nse.sip_head"
        ).fetchone()
        expected = (str(head["snapshot_id"]), head["generation"])
    _, result = publish(
        database,
        plan(minute=14, marker="same-input-observation"),
        expected=expected,
    )
    assert result["state"] == "UNCHANGED"
    assert result["head_advanced"] is False
    assert result["candidate_snapshot_id"] == expected[0]
    with db_connect(database) as writer:
        assert counts(writer) == {
            "sip_artifacts": 2,
            "sip_snapshots": 1,
            "sip_occurrences": 3,
            "sip_operations": 2,
        }
        assert writer.execute(
            "SELECT snapshot_id,generation FROM mf_nse.sip_head"
        ).fetchone() == {
            "snapshot_id": UUID(expected[0]),
            "generation": expected[1],
        }


def test_04_unsupported_layout_preserves_raw_and_explicit_hold_without_snapshot(database):
    unsupported = SOURCE.replace(b"SCHEME_NAME", b"SCHEME_TITLE", 1)
    with db_connect(database) as writer:
        head = writer.execute(
            "SELECT snapshot_id,generation FROM mf_nse.sip_head"
        ).fetchone()
        expected = (str(head["snapshot_id"]), head["generation"])
    _, result = publish(
        database,
        plan(unsupported, minute=15, marker="unsupported"),
        expected=expected,
    )
    assert result["state"] == "HELD"
    assert result["reason"] == "SIP27_UNSUPPORTED_HEADER"
    assert result["candidate_snapshot_id"] is None
    assert result["target_snapshot_id"] == expected[0]
    with db_connect(database) as writer:
        artifact = writer.execute(
            "SELECT original_bytes FROM mf_nse.sip_artifacts WHERE artifact_id=%s",
            (result["observation_artifact_id"],),
        ).fetchone()
        assert bytes(artifact["original_bytes"]) == unsupported
        assert writer.execute(
            "SELECT snapshot_id,generation FROM mf_nse.sip_head"
        ).fetchone()["generation"] == expected[1]


def test_05_older_source_is_preserved_but_cannot_backdate_head(database):
    corrected = SOURCE.replace(b"Synthetic AMC", b"Synthetic AMC correction", 1)
    with db_connect(database) as writer:
        head = writer.execute(
            "SELECT snapshot_id,generation FROM mf_nse.sip_head"
        ).fetchone()
        expected = (str(head["snapshot_id"]), head["generation"])
    _, result = publish(
        database,
        plan(
            corrected,
            source_date="2026-11-28",
            minute=16,
            marker="older",
        ),
        expected=expected,
    )
    assert result["state"] == "HELD"
    assert result["reason"] == "SIP27_SOURCE_DATE_OLDER_THAN_HEAD"
    assert result["candidate_snapshot_id"]
    assert result["target_snapshot_id"] == expected[0]


def test_06_stale_cas_and_operation_reuse_roll_back_without_replay(database):
    changed = SOURCE.replace(b"Synthetic AMC", b"Synthetic AMC revision", 1)
    stale_operation = str(uuid4())
    before = None
    with db_connect(database) as writer:
        before = counts(writer)
    with db_connect(database, autocommit=False) as writer:
        with pytest.raises(store.OutcomeError) as caught:
            sip27_store.publish(
                writer,
                plan(changed, minute=17, marker="stale"),
                stale_operation,
                expected_head=(None, 0),
            )
    assert caught.value.report["state"] == "PUBLICATION_ROLLED_BACK"
    assert caught.value.report["effect"] == "ROLLBACK_CONFIRMED"
    assert caught.value.report["reason"] == "SIP27_HEAD_CHANGED"
    with db_connect(database) as writer:
        assert counts(writer) == before
    with db_connect(database, autocommit=False) as writer:
        unknown = sip27_store.inspect(writer, stale_operation)
    assert unknown["state"] == "UNKNOWN"

    with db_connect(database) as writer:
        original = writer.execute(
            "SELECT operation_id FROM mf_nse.sip_operations ORDER BY created_at LIMIT 1"
        ).fetchone()["operation_id"]
        head = writer.execute(
            "SELECT snapshot_id,generation FROM mf_nse.sip_head"
        ).fetchone()
    with db_connect(database, autocommit=False) as writer:
        with pytest.raises(store.OutcomeError) as spent:
            sip27_store.publish(
                writer,
                plan(minute=18, marker="spent"),
                str(original),
                expected_head=(str(head["snapshot_id"]), head["generation"]),
            )
    assert spent.value.report["reason"] == "SIP27_OPERATION_SPENT"
    with db_connect(database, autocommit=False) as writer:
        inspection = sip27_store.inspect(writer, str(original))
    assert inspection["state"] == "PUBLISHED"


def test_07_definition_and_acl_drift_fail_closed_then_rollback(database):
    with db_connect(database, source_roles.OWNER, autocommit=False) as owner:
        owner.execute(
            "UPDATE mf_nse.sip_configuration SET definition_hash=%s",
            ("f" * 64,),
        )
        with pytest.raises(c.ImportError, match="SIP27_INSTALLATION_DIFFERS"):
            sip27_storage.verify(owner, owner=True)
        owner.rollback()
    with db_connect(database, source_roles.OWNER, autocommit=False) as owner:
        sip27_storage.verify(owner, owner=True)
        owner.execute(
            "GRANT SELECT(original_bytes) ON mf_nse.sip_artifacts TO mfdata_verified_reader"
        )
        with pytest.raises(
            c.ImportError,
            match="SIP27_INSTALLATION_DIFFERS|SIP27_COLUMN_ACL_DIFFERS",
        ):
            sip27_storage.verify(owner, owner=True)
        owner.rollback()
    with db_connect(database, source_roles.OWNER, autocommit=False) as owner:
        sip27_storage.verify(owner, owner=True)
        owner.rollback()
