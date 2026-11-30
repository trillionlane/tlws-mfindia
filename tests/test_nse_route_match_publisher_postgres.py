"""Real publisher/role acceptance on an explicit task-owned PostgreSQL 18 cluster.

No existing DSN, hosted fixture, GITHUB_ACTIONS mutation or pre-existing service
is used. PostgreSQL 18 is required because source_roles intentionally checks the
MAINTAIN privilege grammar. An unavailable runtime is a pending SKIP, not proof.
"""

from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import tempfile
from uuid import uuid4, uuid5

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
import pytest

from mfdataindia.nse import contract as c
from mfdataindia.nse import route_match, route_match_persistence as persistence
from mfdataindia.nse import sch44, source_native, source_roles, source_storage, store
from mfdataindia.nse.schema import HEADERS44


ROOT = Path(__file__).resolve().parents[1]
OPT_IN = "MFDATA_ROUTE_MATCH_PUBLISHER_PG"
RUNTIME_MANIFEST_ENV = "MFDATA_ROUTE_MATCH_PUBLISHER_RUNTIME_MANIFEST"
RUNTIME_MANIFEST_SHA256_ENV = "MFDATA_ROUTE_MATCH_PUBLISHER_RUNTIME_MANIFEST_SHA256"
RUNTIME_IMAGE_ID = "sha256:bc06ed2188a33388c6952bc58b9ce06dac389bbded2d70101c7c138218900f2f"
DATABASE_ENV = {
    "MF_TEST_DSN", "MFDATAINDIA_DSN", "DATABASE_URL", "PGHOST", "PGPORT",
    "PGDATABASE", "PGUSER", "PGPASSWORD", "PGPASSFILE", "PGSERVICE",
    "PGSERVICEFILE", "PGDATA", "PGOPTIONS", "PGAPPNAME", "PGSSLMODE",
    "PGREQUIRESSL", "PGCHANNELBINDING", "PGTARGETSESSIONATTRS",
}
ROLES = (
    "mfdata_admin", "mfdata_verified_reader", "mfdata_ingest",
    source_roles.OWNER, source_roles.WRITER,
)
pytestmark = pytest.mark.postgres


def _runtime():
    bindir = None
    pg_config = shutil.which("pg_config")
    if pg_config:
        result = subprocess.run(
            [pg_config, "--bindir"], text=True, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, check=False,
        )
        if result.returncode == 0:
            bindir = Path(result.stdout.strip())
    binaries = {}
    for name in ("initdb", "postgres", "pg_ctl", "psql"):
        value = shutil.which(name)
        if value is None and bindir is not None and (bindir / name).is_file():
            value = str(bindir / name)
        if value is None:
            return None, f"missing {name}"
        binaries[name] = Path(value).resolve()
    version = subprocess.run(
        [str(binaries["postgres"]), "--version"], text=True,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False,
    )
    match = re.search(r"PostgreSQL\) ([0-9]+)(?:\.([0-9]+))?", version.stdout)
    if version.returncode or not match:
        return None, "unreadable postgres version"
    major = int(match.group(1))
    if major < 18:
        return None, f"PostgreSQL 18 required for MAINTAIN; found {version.stdout.strip()}"
    return {**binaries, "version": version.stdout.strip()}, None


def _clean_env():
    value = os.environ.copy()
    for name in DATABASE_ENV:
        value.pop(name, None)
    return value


def connect(cluster, role, *, database="mfdataindia", autocommit=True):
    options = {
        "host": cluster.get("host", str(cluster.get("socket"))),
        "port": cluster["port"],
        "dbname": database,
        "user": role,
        "autocommit": autocommit,
        "row_factory": dict_row,
    }
    if cluster.get("external_runtime"):
        options.update(
            password="",
            passfile=cluster["passfile"],
            sslmode="disable",
            gssencmode="disable",
            connect_timeout=5,
        )
    return psycopg.connect(**options)


def _external_runtime(path, expected_sha256):
    manifest = Path(path)
    assert re.fullmatch(r"[0-9a-f]{64}", expected_sha256 or "")
    manifest_bytes = manifest.read_bytes()
    observed_manifest_sha256 = sha256(manifest_bytes).hexdigest()
    assert observed_manifest_sha256 == expected_sha256, (
        "runtime manifest SHA-256 differs from the separately supplied expected digest"
    )
    state = json.loads(manifest_bytes)
    required = {
        "binary_version", "container_id", "empty_passfile", "external_default_route",
        "host", "image_id", "network_id", "port", "publication_acceptance",
        "repository_changes", "server", "status", "task",
    }
    assert required <= set(state)
    assert state["status"] == "READY_FOR_PUBLISHER_ADAPTER"
    assert state["publication_acceptance"] == "NOT_RUN"
    assert state["repository_changes"] is False
    assert state["external_default_route"] is False
    assert state["host"] == "127.0.0.1"
    assert type(state["port"]) is int and 1024 <= state["port"] <= 65535
    assert state["image_id"] == RUNTIME_IMAGE_ID
    assert state["binary_version"] == "postgres (PostgreSQL) 18.6"
    assert state["server"]["version"] == "18.6"
    assert state["server"]["version_num"] == "180006"
    assert state["server"]["listen"] != "*"
    passfile = Path(state["empty_passfile"])
    assert passfile.is_file() and passfile.stat().st_size == 0
    assert passfile.stat().st_mode & 0o777 == 0o600
    cluster = {
        "external_runtime": True,
        "manifest": str(manifest),
        "host": state["host"],
        "port": state["port"],
        "passfile": str(passfile),
        "runtime": {"version": state["binary_version"]},
        "system_identifier": state["server"]["system_identifier"],
        "image_id": state["image_id"],
        "container_id": state["container_id"],
        "network_id": state["network_id"],
    }
    with connect(cluster, "mfdata_test_root", database="postgres") as admin:
        observed = admin.execute(
            """SELECT current_setting('server_version_num') AS version_num,
            current_setting('listen_addresses') AS listen,
            (SELECT system_identifier::text FROM pg_control_system()) AS system_identifier"""
        ).fetchone()
        assert observed == {
            "version_num": "180006",
            "listen": state["server"]["listen"],
            "system_identifier": state["server"]["system_identifier"],
        }
        existing = admin.execute(
            "SELECT rolname FROM pg_roles WHERE rolname=ANY(%s) ORDER BY rolname",
            (list(ROLES),),
        ).fetchall()
        assert existing == [], "task runtime was already consumed or is not isolated"
        for role in ROLES:
            admin.execute(sql.SQL(
                "CREATE ROLE {} LOGIN NOINHERIT NOSUPERUSER NOCREATEDB "
                "NOCREATEROLE NOREPLICATION NOBYPASSRLS"
            ).format(sql.Identifier(role)))
    print(json.dumps({
        "event": "route_match_publisher_external_runtime_attested",
        "manifest": str(manifest), "image_id": state["image_id"],
        "runtime_manifest_sha256": observed_manifest_sha256,
        "publisher_test_source_sha256": sha256(Path(__file__).read_bytes()).hexdigest(),
        "container_id": state["container_id"], "network_id": state["network_id"],
        "host": state["host"], "port": state["port"],
        "runtime": state["binary_version"], "system_identifier": state["server"]["system_identifier"],
        "transport": "task-owned-loopback-tcp", "inherited_database_environment": False,
    }, sort_keys=True))
    return cluster


def test_external_runtime_manifest_mismatch_reads_once_before_connect(
    monkeypatch, tmp_path,
):
    manifest = tmp_path / "runtime-state.json"
    manifest.write_bytes(b'{"untrusted":"runtime"}')
    reads = []
    connections = []
    original_read = Path.read_bytes

    def observed_read(path):
        reads.append(path)
        return original_read(path)

    def forbidden_connect(*args, **kwargs):
        connections.append((args, kwargs))
        raise RuntimeError("connection attempted before manifest authentication")

    monkeypatch.setattr(Path, "read_bytes", observed_read)
    monkeypatch.setattr("test_nse_route_match_publisher_postgres.connect", forbidden_connect)
    with pytest.raises(AssertionError, match="runtime manifest SHA-256 differs"):
        _external_runtime(manifest, "0" * 64)
    assert reads == [manifest]
    assert connections == []


@pytest.fixture(scope="session")
def publisher_cluster():
    if os.environ.get(OPT_IN) != "1":
        pytest.skip(f"set {OPT_IN}=1 for task-owned PostgreSQL 18 publisher acceptance")
    runtime_manifest = os.environ.get(RUNTIME_MANIFEST_ENV)
    runtime_manifest_sha256 = os.environ.get(RUNTIME_MANIFEST_SHA256_ENV)
    assert bool(runtime_manifest) == bool(runtime_manifest_sha256), (
        "runtime manifest path and expected SHA-256 must be supplied together"
    )
    if runtime_manifest:
        yield _external_runtime(runtime_manifest, runtime_manifest_sha256)
        return
    runtime, reason = _runtime()
    if runtime is None:
        pytest.skip(reason)
    root = Path(tempfile.mkdtemp(prefix="mfdata-route-match-publisher-pg-"))
    data, socket, log = root / "data", root / "socket", root / "postgres.log"
    socket.mkdir(mode=0o700)
    env = _clean_env()
    port = 54000 + os.getpid() % 10000
    started = False
    pid = None
    try:
        subprocess.run(
            [str(runtime["initdb"]), "-D", str(data), "--auth-local=trust",
             "--auth-host=reject", "--encoding=UTF8", "--locale=C",
             "--username=mfdata_test_root"],
            cwd=root, env=env, text=True, check=True, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        subprocess.run(
            [str(runtime["pg_ctl"]), "-D", str(data), "-l", str(log), "-o",
             f"-k {shlex.quote(str(socket))} -h '' -p {port}", "-w", "start"],
            cwd=root, env=env, text=True, check=True, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
        )
        started = True
        pid = int((data / "postmaster.pid").read_text().splitlines()[0])
        cluster = {"root": root, "data": data, "socket": socket, "log": log,
                   "port": port, "pid": pid, "runtime": runtime}
        with connect(cluster, "mfdata_test_root", database="postgres") as admin:
            settings = admin.execute(
                "SELECT current_setting('listen_addresses') AS listen,"
                "current_setting('server_version_num')::integer AS version"
            ).fetchone()
            assert settings["listen"] == "" and settings["version"] >= 180000
            for role in ROLES:
                admin.execute(sql.SQL(
                    "CREATE ROLE {} LOGIN NOINHERIT NOSUPERUSER NOCREATEDB "
                    "NOCREATEROLE NOREPLICATION NOBYPASSRLS"
                ).format(sql.Identifier(role)))
        print(json.dumps({
            "event": "route_match_publisher_cluster_started", "root": str(root),
            "socket": str(socket), "log": str(log), "pid": pid, "port": port,
            "listen_addresses": "", "database": "mfdataindia",
            "runtime": runtime["version"], "inherited_database_environment": False,
        }, sort_keys=True))
        yield cluster
    finally:
        pid_file = (data / "postmaster.pid").exists()
        stopped = not started and not pid_file
        output = "not-started"
        if started or pid_file:
            result = subprocess.run(
                [str(runtime["pg_ctl"]), "-D", str(data), "-m", "fast", "-w", "stop"],
                cwd=root, env=env, text=True, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            output, stopped = result.stdout.strip(), result.returncode == 0
        if stopped and root.exists():
            shutil.rmtree(root)
        retained = root.exists()
        print(json.dumps({
            "event": "route_match_publisher_cluster_cleanup", "root": str(root),
            "pid": pid, "stopped": stopped, "pg_ctl": output,
            "removed": not retained, "retained_for_manual_recovery": retained,
            "log": str(log) if retained else None,
        }, sort_keys=True))
        assert stopped and not retained, f"cluster retained at {root}; inspect {log}"


@pytest.fixture
def publisher_database(publisher_cluster):
    cluster = publisher_cluster
    with connect(cluster, "mfdata_test_root", database="postgres") as root:
        root.execute("CREATE DATABASE mfdataindia")
    try:
        with connect(cluster, "mfdata_test_root") as root:
            root.execute("CREATE SCHEMA mf AUTHORIZATION mfdata_admin")
            root.execute(sql.SQL("CREATE SCHEMA mf_nse AUTHORIZATION {}").format(
                sql.Identifier(source_roles.OWNER)))
            root.execute("""CREATE TABLE mf.amcs(
                amc_id integer PRIMARY KEY,amfi_amc_name text NOT NULL)""")
            root.execute("""CREATE TABLE mf.funds(
                amfi_scheme_code integer PRIMARY KEY,amc_id integer NOT NULL REFERENCES mf.amcs,
                plan_type text NOT NULL,option_type text NOT NULL,in_scope boolean NOT NULL,
                isin_growth_or_div_payout text,isin_div_reinvest text)""")
            root.execute("""CREATE TABLE mf.nav_history(
                amfi_scheme_code integer,nav_date date,nav numeric,source text)""")
            root.execute("""CREATE TABLE mf.dataset_summary(
                singleton boolean PRIMARY KEY CHECK(singleton),dataset_version text NOT NULL)""")
            root.execute("INSERT INTO mf.amcs VALUES(1,'Fixture Mutual Fund')")
            root.execute("""INSERT INTO mf.funds VALUES(
                1,1,'REGULAR','GROWTH',true,'INZZ00000019',NULL)""")
            root.execute("INSERT INTO mf.dataset_summary VALUES(true,'fixture-v1')")
            root.execute(sql.SQL("GRANT USAGE ON SCHEMA mf TO {}").format(
                sql.Identifier(source_roles.WRITER)))
            root.execute(sql.SQL(
                "GRANT SELECT ON mf.amcs,mf.funds,mf.nav_history,mf.dataset_summary TO {}"
            ).format(sql.Identifier(source_roles.WRITER)))
        with connect(cluster, source_roles.OWNER, autocommit=False) as owner:
            owner.execute("BEGIN")
            source_storage.install(owner)
            persistence.install(owner)
            owner.commit()
        yield cluster
    finally:
        with connect(cluster, "mfdata_test_root", database="postgres") as root:
            root.execute("DROP DATABASE IF EXISTS mfdataindia WITH (FORCE)")


def source_plan(database):
    lines = (ROOT / "tests/fixtures/nse01/sch44_synthetic.psv").read_bytes().splitlines()
    raw = b"\n".join(lines[:2]) + b"\n"
    cells = sch44.parse(raw)[0][0]
    with connect(database, source_roles.WRITER) as writer:
        funds = writer.execute(store.FUNDS).fetchall()
        version = writer.execute(
            "SELECT dataset_version FROM mf.dataset_summary WHERE singleton"
        ).fetchone()["dataset_version"]
    source_hash = sha256(raw).hexdigest()
    identity_hashes = {
        "source": source_hash,
        "catalogue": "1" * 64,
        "earlier_source": "2" * 64,
        "amfi_first": "3" * 64,
        "amfi_second": "4" * 64,
    }
    plan = {
        "metadata": {
            "sha256": source_hash,
            "generation_date": "2026-11-29",
            "mapping_input_hash": c.digest(funds),
            "catalogue_version": version,
            "catalogue_sha256": identity_hashes["catalogue"],
            "identity_evidence": identity_hashes,
            "identity_rule": source_native.identity.PROFILE,
            "counts": {"MF_UNMATCHED": 1},
        },
        "rows": [{
            "source_line": 2, "cells": cells, "disposition": "MF_UNMATCHED",
            "reason": "synthetic", "link": None, "field_holds": {},
        }],
    }
    return raw, plan


def route_publication(plan, *, expected_source, source_generation,
                      expected_match, match_generation, policy_sha256="6" * 64):
    snapshot_id = str(uuid5(store.NAMESPACE, source_native.snapshot_key(plan)))
    fields = dict(zip(HEADERS44, plan["rows"][0]["cells"]))
    snapshot = {
        "snapshot_id": snapshot_id,
        "source_sha256": plan["metadata"]["sha256"],
        "headers": list(HEADERS44),
        "occurrences": [{"row_ordinal": 1, "source_line": 2, "fields": fields}],
    }
    variant = {
        "variant_key": "",
        "amc_id": 1,
        "amfi_scheme_code": 1,
        "durable_family_id": "fixture-family",
        "option_type": "GROWTH",
        "periodicity": None,
        "isin_growth_or_div_payout": fields["ISIN"],
        "isin_div_reinvest": None,
        "match_scope": "IN_SCOPE",
    }
    variant["variant_key"] = route_match.canonical_variant_key(variant)
    canonical = {"source_sha256": "5" * 64, "variants": [variant]}
    issuers = {
        "snapshot_id": snapshot_id,
        "source_sha256": snapshot["source_sha256"],
        "policy_sha256": policy_sha256,
        "issuers": [{
            "provider_amc_code": fields["AMC CODE"], "state": "APPROVED",
            "amc_id": 1, "reason": "synthetic", "evidence_ref": "fixture",
        }],
    }
    result = route_match.assess(snapshot, canonical, issuers)
    payload = {"result": result, "canonical": canonical, "issuer_references": issuers}
    return persistence.prepare(
        result, canonical, issuers, c.digest(payload),
        expected_source_snapshot_id=expected_source,
        expected_source_generation=source_generation,
        expected_match_run_id=expected_match,
        expected_match_generation=match_generation,
    )


def publish_source(database):
    raw, plan = source_plan(database)
    operation = str(uuid4())
    with connect(database, source_roles.WRITER) as writer:
        result = source_native.publish(
            writer, raw, plan, c.digest(plan), operation,
            expected_head=None,
        )
    return raw, plan, operation, result


def publish_initial(database):
    raw, plan, _, source = publish_source(database)
    route = route_publication(
        plan, expected_source=source["snapshot_id"], source_generation=1,
        expected_match=None, match_generation=0,
    )
    operation = str(uuid4())
    with connect(database, source_roles.WRITER) as writer:
        result = persistence.publish_route_match(writer, route, operation)
    return raw, plan, route, operation, source, result


def source_state(database):
    with connect(database, source_roles.WRITER) as writer:
        return writer.execute(
            """SELECT
            (SELECT count(*) FROM mf_nse.source_artifacts)::integer AS artifacts,
            (SELECT count(*) FROM mf_nse.import_attempts)::integer AS attempts,
            (SELECT count(*) FROM mf_nse.observations)::integer AS observations,
            (SELECT count(*) FROM mf_nse.sch_rows)::integer AS rows,
            (SELECT snapshot_id::text FROM mf_nse.source_head WHERE singleton) AS snapshot_id,
            (SELECT generation FROM mf_nse.source_head WHERE singleton) AS generation"""
        ).fetchone()


def test_real_initial_pair_conservation_and_receipt_inspection(publisher_database):
    _, _, route, operation, source, result = publish_initial(publisher_database)
    assert result["effect"] == "COMMITTED_VERIFIED" and result["state"] == "PUBLISHED"
    assert source_state(publisher_database) == {
        "artifacts": 1, "attempts": 1, "observations": 1, "rows": 1,
        "snapshot_id": source["snapshot_id"], "generation": 1,
    }
    with connect(publisher_database, source_roles.WRITER) as writer:
        receipt = persistence.inspect(writer, operation)
        counts = writer.execute(
            """SELECT
            (SELECT count(*) FROM mf_nse.route_match_assessments)::integer AS assessments,
            (SELECT count(*) FROM mf_nse.route_match_witnesses)::integer AS witnesses,
            (SELECT count(*) FROM mf_nse.route_match_links)::integer AS links,
            (SELECT count(*) FROM mf_nse.route_match_variant_results
              WHERE state='UNLINKED')::integer AS unlinked"""
        ).fetchone()
    assert receipt["effect"] == "COMMITTED_VERIFIED"
    assert receipt["receipt"]["operation_kind"] == "INITIAL_PAIR"
    assert receipt["receipt"]["target_source_generation"] == 1
    assert receipt["receipt"]["target_match_run_id"] == route["match_run_id"]
    assert counts == {"assessments": 1, "witnesses": 1, "links": 1, "unlinked": 0}


def test_real_unchanged_rematch_and_legacy_early_guard(publisher_database):
    raw, plan, first_route, _, first_source, _ = publish_initial(publisher_database)
    route = route_publication(
        plan,
        expected_source=first_source["snapshot_id"],
        source_generation=1,
        expected_match=first_route["match_run_id"],
        match_generation=1,
    )
    with connect(publisher_database, source_roles.WRITER) as writer:
        unchanged = persistence.publish_route_match(writer, route, str(uuid4()))
    assert unchanged["effect"] == "COMMITTED_VERIFIED"
    assert unchanged["state"] == "UNCHANGED"
    with connect(publisher_database, source_roles.WRITER) as writer:
        with pytest.raises(store.OutcomeError) as caught:
            source_native.publish(
                writer, raw, plan, c.digest(plan), str(uuid4()),
                expected_head=first_source["snapshot_id"],
            )
    assert caught.value.report["reason"] == "PAIRED_MATCH_REQUIRED"
    assert caught.value.report["effect"] == "ROLLBACK_CONFIRMED"


def test_real_changed_policy_match_only_preserves_all_source_state(publisher_database):
    _, plan, first_route, _, source, _ = publish_initial(publisher_database)
    before = source_state(publisher_database)
    changed = route_publication(
        plan,
        expected_source=source["snapshot_id"],
        source_generation=1,
        expected_match=first_route["match_run_id"],
        match_generation=1,
        policy_sha256="7" * 64,
    )
    operation = str(uuid4())
    with connect(publisher_database, source_roles.WRITER) as writer:
        result = persistence.publish_route_match(writer, changed, operation)
        head = writer.execute(
            """SELECT snapshot_id::text,match_run_id::text,source_generation,
            match_generation FROM mf_nse.route_match_head WHERE singleton"""
        ).fetchone()
        receipt = persistence.inspect(writer, operation)
        verified = persistence.verify(writer)
    assert result["effect"] == "COMMITTED_VERIFIED" and result["state"] == "PUBLISHED"
    assert head == {
        "snapshot_id": source["snapshot_id"],
        "match_run_id": changed["match_run_id"],
        "source_generation": 1,
        "match_generation": 2,
    }
    assert receipt["receipt"]["operation_kind"] == "MATCH_ONLY"
    assert receipt["receipt"]["target_match_generation"] == 2
    assert verified["catalogue_sha256"] == persistence.CATALOGUE_SHA256
    assert source_state(publisher_database) == before


class MutatingCursor:
    def __init__(self, cursor, mutate):
        self.cursor = cursor
        self.mutate = mutate

    def __enter__(self):
        self.cursor.__enter__()
        return self

    def __exit__(self, *args):
        return self.cursor.__exit__(*args)

    def executemany(self, statement, rows):
        self.cursor.executemany(statement, self.mutate(statement, list(rows)))


class MutatingConnection:
    def __init__(self, connection, mutate):
        self.connection = connection
        self.mutate = mutate

    def __getattr__(self, name):
        return getattr(self.connection, name)

    def cursor(self):
        return MutatingCursor(self.connection.cursor(), self.mutate)


def corruptor(kind):
    def mutate(statement, rows):
        changed = [list(row) for row in rows]
        normalized = " ".join(statement.split())
        if kind == "assessment" and "route_match_assessments" in normalized:
            changed[0][5] = "COUNT_PRESERVING_WRONG_REASON"
            changed[0][6] = Jsonb({"wrong": True})
        elif kind == "witness" and "route_match_witnesses" in normalized:
            changed[0][4] = "INZZ99999999"
            changed[0][5] = "CROSS_ISSUER"
        elif kind == "link" and "route_match_witnesses" in normalized:
            changed[0][3] = "DIV_REINVEST"
        elif kind == "link" and "route_match_links" in normalized:
            changed[0][3] = "DIV_REINVEST"
        elif kind == "variant_result" and "route_match_variant_results" in normalized:
            changed[0][3] = "COUNT_PRESERVING_WRONG_REASON"
            changed[0][5] += 1
        return [tuple(row) for row in changed]
    return mutate


@pytest.mark.parametrize("kind", ["assessment", "witness", "link", "variant_result"])
def test_count_preserving_corruption_rolls_back_before_heads_or_receipt(
    publisher_database, monkeypatch, kind,
):
    _, plan, _, source = publish_source(publisher_database)
    before_source = source_state(publisher_database)
    route = route_publication(
        plan, expected_source=source["snapshot_id"], source_generation=1,
        expected_match=None, match_generation=0,
    )
    operation = str(uuid4())
    original = persistence._stage_route_match

    def stage(connection, *args, **kwargs):
        return original(MutatingConnection(connection, corruptor(kind)), *args, **kwargs)

    monkeypatch.setattr(persistence, "_stage_route_match", stage)
    with connect(publisher_database, source_roles.WRITER) as writer:
        with pytest.raises(store.OutcomeError) as caught:
            persistence.publish_route_match(writer, route, operation)
    assert caught.value.report["reason"] == "ROUTE_MATCH_FULL_READBACK_DIFFERS"
    assert caught.value.report["effect"] == "ROLLBACK_CONFIRMED"
    assert source_state(publisher_database) == before_source
    with connect(publisher_database, source_roles.WRITER) as writer:
        assert writer.execute(
            "SELECT * FROM mf_nse.route_match_operations WHERE operation_id=%s", (operation,)
        ).fetchone() is None
        assert writer.execute(
            "SELECT * FROM mf_nse.route_match_head WHERE singleton"
        ).fetchone()["match_run_id"] is None
        assert writer.execute(
            "SELECT mode FROM mf_nse.route_match_publication_control WHERE singleton"
        ).fetchone()["mode"] == "LEGACY_SOURCE_ONLY"


def test_unchanged_rematch_rechecks_complete_existing_run(publisher_database):
    _, plan, first_route, _, source, _ = publish_initial(publisher_database)
    with connect(publisher_database, source_roles.OWNER) as owner:
        owner.execute(
            """UPDATE mf_nse.route_match_assessments
            SET reason='COUNT_PRESERVING_EXISTING_CORRUPTION'"""
        )
    unchanged = route_publication(
        plan,
        expected_source=source["snapshot_id"],
        source_generation=1,
        expected_match=first_route["match_run_id"],
        match_generation=1,
    )
    operation = str(uuid4())
    with connect(publisher_database, source_roles.WRITER) as writer:
        with pytest.raises(store.OutcomeError) as caught:
            persistence.publish_route_match(writer, unchanged, operation)
    assert caught.value.report["reason"] == "ROUTE_MATCH_FULL_READBACK_DIFFERS"
    assert caught.value.report["effect"] == "ROLLBACK_CONFIRMED"
    with connect(publisher_database, source_roles.WRITER) as writer:
        assert writer.execute(
            "SELECT 1 FROM mf_nse.route_match_operations WHERE operation_id=%s", (operation,)
        ).fetchone() is None
        assert writer.execute(
            "SELECT match_generation FROM mf_nse.route_match_head WHERE singleton"
        ).fetchone()["match_generation"] == 1


def test_exact_catalogue_fingerprint_and_post_publish_state_are_accepted(
    publisher_database,
):
    with connect(publisher_database, source_roles.OWNER, autocommit=False) as owner:
        verified = persistence.verify(owner, owner=True)
        assert verified["catalogue_sha256"] == persistence.CATALOGUE_SHA256
        owner.rollback()
    publish_initial(publisher_database)
    with connect(publisher_database, source_roles.WRITER) as writer:
        assert persistence.verify(writer)["catalogue_profile"] == persistence.CATALOGUE_PROFILE


def test_catalogue_or_denial_drift_is_rejected(publisher_database):
    with connect(publisher_database, source_roles.OWNER, autocommit=False) as owner:
        owner.execute(
            "ALTER VIEW mf_nse.route_match_current_occurrences SET (security_barrier=false)"
        )
        with pytest.raises(c.ImportError, match="ROUTE_MATCH_CATALOGUE_DIFFERS"):
            persistence.verify(owner, owner=True)
        owner.rollback()
        owner.execute(
            """GRANT SELECT(match_run_id) ON mf_nse.route_match_runs
            TO mfdata_verified_reader"""
        )
        with pytest.raises(c.ImportError, match="ROUTE_MATCH_CATALOGUE_DIFFERS"):
            persistence.verify(owner, owner=True)
        owner.rollback()
        owner.execute("GRANT SELECT ON mf_nse.route_match_head TO mfdata_verified_reader")
        with pytest.raises(c.ImportError, match="ROUTE_MATCH_CATALOGUE_DIFFERS"):
            persistence.verify(owner, owner=True)
        owner.rollback()
