"""Task-owned local PostgreSQL proof for additive route-match persistence.

This module never consumes MF_TEST_DSN, application DSNs, hosted fixtures, or a
pre-existing service. It requires explicit MFDATA_ROUTE_MATCH_LOCAL_PG=1 opt-in,
then starts one Unix-socket-only cluster in a unique platform temporary directory,
installs the actual 045/048/049/051 SQL, and removes only that cluster after the
focused cases finish. A cluster whose stop fails is retained with its log.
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
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
import pytest


ROOT = Path(__file__).resolve().parents[1]
LOCAL_PG_OPT_IN = "MFDATA_ROUTE_MATCH_LOCAL_PG"
DATABASE_ENV = {
    "MF_TEST_DSN",
    "MFDATAINDIA_DSN",
    "DATABASE_URL",
    "PGHOST",
    "PGPORT",
    "PGDATABASE",
    "PGUSER",
    "PGPASSWORD",
    "PGPASSFILE",
    "PGSERVICE",
    "PGSERVICEFILE",
    "PGDATA",
    "PGOPTIONS",
    "PGAPPNAME",
    "PGSSLMODE",
    "PGREQUIRESSL",
    "PGCHANNELBINDING",
    "PGTARGETSESSIONATTRS",
}
ROLES = (
    "mfdata_admin",
    "mfdata_verified_reader",
    "mfdata_ingest",
    "mfdata_nse_ingest",
    "mfdata_public_fixture",
)
MIGRATIONS = (
    "045_nse_sch_offline.sql",
    "048_nse_sch44_uat_publication.sql",
    "049_nse_sch44_source_native.sql",
    "051_nse_route_match_persistence.sql",
)
IMMUTABLE_TABLES = (
    "route_match_runs",
    "route_match_issuer_references",
    "route_match_operations",
    "route_match_variants",
    "route_match_assessments",
    "route_match_witnesses",
    "route_match_links",
    "route_match_variant_results",
)
SINGLETON_TABLES = ("route_match_head", "route_match_publication_control")
VIEWS = ("route_match_current_occurrences", "route_match_current_witnesses")
pytestmark = pytest.mark.postgres


def _clean_env():
    clean = os.environ.copy()
    for name in DATABASE_ENV:
        clean.pop(name, None)
    return clean


def _postgres_binaries():
    bindir = None
    pg_config = shutil.which("pg_config")
    if pg_config:
        result = subprocess.run(
            [pg_config, "--bindir"], text=True, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, check=False,
        )
        if result.returncode == 0:
            bindir = Path(result.stdout.strip())
    resolved = {}
    missing = []
    for name in ("initdb", "postgres", "pg_ctl", "psql"):
        path = shutil.which(name)
        if path is None and bindir is not None:
            candidate = bindir / name
            if candidate.is_file() and os.access(candidate, os.X_OK):
                path = str(candidate)
        if path is None:
            missing.append(name)
        else:
            resolved[name] = Path(path).resolve()
    return resolved, missing


def _run(command, *, env, cwd):
    result = subprocess.run(
        [str(value) for value in command],
        cwd=cwd,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stdout)
    return result


def connect(cluster, database, role="mfdata_admin", *, autocommit=True):
    return psycopg.connect(
        host=str(cluster["socket"]),
        port=cluster["port"],
        dbname=database,
        user=role,
        autocommit=autocommit,
        row_factory=dict_row,
    )


@pytest.fixture(scope="session")
def local_cluster():
    if os.environ.get(LOCAL_PG_OPT_IN) != "1":
        pytest.skip(f"set {LOCAL_PG_OPT_IN}=1 for task-owned local PostgreSQL proof")
    binaries, missing = _postgres_binaries()
    if missing:
        pytest.skip("local PostgreSQL runtime unavailable: " + ",".join(missing))
    initdb, postgres = binaries["initdb"], binaries["postgres"]
    pg_ctl, psql = binaries["pg_ctl"], binaries["psql"]
    root = Path(tempfile.mkdtemp(prefix="mfdata-route-match-pg-"))
    data = root / "data"
    socket = root / "socket"
    log = root / "postgres.log"
    socket.mkdir(mode=0o700)
    env = _clean_env()
    port = 54000 + os.getpid() % 10000
    started = False
    pid = None
    try:
        _run(
            (
                initdb,
                "-D",
                data,
                "--auth-local=trust",
                "--auth-host=reject",
                "--encoding=UTF8",
                "--locale=C",
                "--username=mfdata_test_root",
            ),
            env=env,
            cwd=root,
        )
        _run(
            (
                pg_ctl,
                "-D",
                data,
                "-l",
                log,
                "-o",
                f"-k {shlex.quote(str(socket))} -h '' -p {port}",
                "-w",
                "start",
            ),
            env=env,
            cwd=root,
        )
        started = True
        pid = int((data / "postmaster.pid").read_text().splitlines()[0])
        cluster = {"root": root, "data": data, "socket": socket, "port": port, "pid": pid}
        with connect(cluster, "postgres", "mfdata_test_root") as admin:
            state = admin.execute(
                "SELECT current_setting('listen_addresses') AS listen, "
                "current_setting('unix_socket_directories') AS sockets"
            ).fetchone()
            assert state["listen"] == ""
            assert state["sockets"] == str(socket)
            for role in ROLES:
                admin.execute(
                    sql.SQL(
                        "CREATE ROLE {} LOGIN NOINHERIT NOSUPERUSER NOCREATEDB "
                        "NOCREATEROLE NOREPLICATION NOBYPASSRLS"
                    ).format(sql.Identifier(role))
                )
        print(
            json.dumps(
                {
                    "event": "route_match_cluster_started",
                    "root": str(root),
                    "data": str(data),
                    "socket": str(socket),
                    "port": port,
                    "pid": pid,
                    "log": str(log),
                    "listen_addresses": "",
                    "inherited_database_environment": False,
                    "binaries": {
                        "initdb": str(initdb), "postgres": str(postgres),
                        "pg_ctl": str(pg_ctl), "psql": str(psql),
                    },
                },
                sort_keys=True,
            )
        )
        yield cluster
    finally:
        stop_output = "not-started"
        pid_file_present = (data / "postmaster.pid").exists()
        stopped = not started and not pid_file_present
        if started or pid_file_present:
            result = subprocess.run(
                [str(pg_ctl), "-D", str(data), "-m", "fast", "-w", "stop"],
                cwd=root,
                env=env,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            stop_output = result.stdout.strip()
            stopped = result.returncode == 0
        print(
            json.dumps(
                {
                    "event": "route_match_cluster_stopped",
                    "root": str(root),
                    "pid": pid,
                    "stopped": stopped,
                    "pg_ctl": stop_output,
                    "log": str(log),
                },
                sort_keys=True,
            )
        )
        if stopped and root.exists():
            shutil.rmtree(root)
        retained = root.exists()
        print(
            json.dumps(
                {
                    "event": "route_match_cluster_cleanup",
                    "root": str(root),
                    "removed": not retained,
                    "retained_for_manual_recovery": retained,
                    "log": str(log) if retained else None,
                },
                sort_keys=True,
            )
        )
        assert stopped and not retained, f"cluster retained at {root}; inspect {log}"


def _existing_fingerprint(conn):
    rows = conn.execute(
        """SELECT c.relname,c.relkind,pg_get_userbyid(c.relowner) AS owner,
        COALESCE(c.relacl::text,'') AS acl,
        COALESCE((SELECT jsonb_agg(jsonb_build_array(a.attname,a.atttypid::regtype::text,
            a.attnotnull) ORDER BY a.attnum) FROM pg_attribute a
            WHERE a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped),'[]') AS columns,
        COALESCE((SELECT jsonb_agg(pg_get_constraintdef(k.oid) ORDER BY k.conname)
            FROM pg_constraint k WHERE k.conrelid=c.oid AND k.contype<>'t'),'[]') AS constraints
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='mf_nse' AND c.relname NOT LIKE 'route_match_%'
        AND c.relkind IN ('r','v')
        ORDER BY c.relname"""
    ).fetchall()
    head = conn.execute("SELECT * FROM mf_nse.source_head").fetchall()
    document = {"relations": rows, "source_head": head}
    serialized = json.dumps(document, default=str, sort_keys=True)
    return sha256(serialized.encode()).hexdigest()


@pytest.fixture
def database(local_cluster, request):
    suffix = re.sub(r"[^a-z0-9]+", "_", request.node.name.lower()).strip("_")[:30]
    name = f"rm_{suffix}_{uuid4().hex[:8]}"
    with connect(local_cluster, "postgres", "mfdata_test_root") as root:
        root.execute(sql.SQL("CREATE DATABASE {} OWNER mfdata_admin").format(sql.Identifier(name)))
    try:
        with connect(local_cluster, name) as owner:
            owner.execute("CREATE SCHEMA mf AUTHORIZATION mfdata_admin")
            owner.execute("CREATE TABLE mf.amcs(amc_id integer PRIMARY KEY)")
            owner.execute("CREATE TABLE mf.funds(amfi_scheme_code integer PRIMARY KEY)")
            owner.execute(
                "CREATE TABLE mf.nav_history(amfi_scheme_code integer,nav_date date,nav numeric,source text)"
            )
            for filename in MIGRATIONS[:3]:
                owner.execute((ROOT / "sql/optional" / filename).read_text())
            before = _existing_fingerprint(owner)
            owner.execute((ROOT / "sql/optional" / MIGRATIONS[3]).read_text())
            after = _existing_fingerprint(owner)
        yield {"cluster": local_cluster, "name": name, "before": before, "after": after}
    finally:
        with connect(local_cluster, "postgres", "mfdata_test_root") as root:
            root.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))


def db_connect(database, role="mfdata_admin", *, autocommit=True):
    return connect(database["cluster"], database["name"], role, autocommit=autocommit)


def seed_source(database, *, rows=1, marker="source"):
    artifact_id, import_id, snapshot_id = uuid4(), uuid4(), uuid4()
    digest = sha256(marker.encode()).hexdigest()
    cells = [f"{marker}-{index}" for index in range(44)]
    with db_connect(database) as owner:
        owner.execute(
            "INSERT INTO mf_nse.source_artifacts VALUES(%s,%s,%s,%s,clock_timestamp())",
            (artifact_id, digest, marker.encode(), Jsonb({"marker": marker})),
        )
        owner.execute(
            "INSERT INTO mf_nse.import_attempts VALUES(%s,%s,%s,'PUBLISHED',%s,clock_timestamp())",
            (import_id, f"work-{marker}", snapshot_id, Jsonb({"marker": marker})),
        )
        owner.execute(
            """INSERT INTO mf_nse.snapshots VALUES(
            %s,%s,%s,'2026-11-29','sch44',%s,%s,%s,%s,%s,%s,0,clock_timestamp())""",
            (
                snapshot_id,
                artifact_id,
                import_id,
                digest,
                digest,
                Jsonb({}),
                Jsonb({"marker": marker}),
                rows,
                rows,
            ),
        )
        for ordinal in range(1, rows + 1):
            row_cells = list(cells)
            row_cells[0] = str(ordinal)
            row_cells[4] = "IN0000000001"
            owner.execute(
                "INSERT INTO mf_nse.sch_rows VALUES(%s,%s,%s,%s,%s)",
                (snapshot_id, ordinal, Jsonb(row_cells), Jsonb({}), Jsonb({})),
            )
            owner.execute(
                "INSERT INTO mf_nse.variant_mappings VALUES(%s,%s,'HELD','synthetic',%s)",
                (snapshot_id, ordinal, Jsonb([])),
            )
    return snapshot_id


def seed_match(database, snapshot_id, *, rows=1, marker="match"):
    run_id = uuid4()
    digest = sha256(marker.encode()).hexdigest()
    with db_connect(database, "mfdata_nse_ingest") as writer:
        writer.execute(
            """INSERT INTO mf_nse.route_match_runs VALUES(
            %s,%s,%s,%s,%s,%s,'nse-route-match-v1',%s,%s,%s,%s,%s,%s,%s,1,0,%s,clock_timestamp())""",
            (
                run_id,
                snapshot_id,
                digest,
                digest,
                "1" * 64,
                "2" * 64,
                "3" * 64,
                "4" * 64,
                "5" * 64,
                1,
                rows,
                rows,
                rows,
                Jsonb({"marker": marker}),
            ),
        )
        writer.execute(
            "INSERT INTO mf_nse.route_match_issuer_references VALUES(%s,'FIXTURE','APPROVED',1,'synthetic','fixture')",
            (run_id,),
        )
        writer.execute(
            """INSERT INTO mf_nse.route_match_variants VALUES(
            %s,'variant-1',1,1,'family-1','GROWTH',NULL,'IN0000000001',NULL,'IN_SCOPE')""",
            (run_id,),
        )
        for ordinal in range(1, rows + 1):
            writer.execute(
                """INSERT INTO mf_nse.route_match_assessments VALUES(
                %s,%s,%s,'FIXTURE','CONFIRMED','synthetic',%s,'NOT_ESTABLISHED','NOT_EVALUATED')""",
                (run_id, snapshot_id, ordinal, Jsonb({})),
            )
            writer.execute(
                """INSERT INTO mf_nse.route_match_witnesses VALUES(
                %s,%s,'variant-1','GROWTH_OR_DIV_PAYOUT','IN0000000001','PASS')""",
                (run_id, ordinal),
            )
            writer.execute(
                """INSERT INTO mf_nse.route_match_links VALUES(
                %s,%s,'variant-1','GROWTH_OR_DIV_PAYOUT','APPROVED_ISSUER_EXACT_VARIANT_SLOT',
                'NOT_ESTABLISHED','NOT_EVALUATED')""",
                (run_id, ordinal),
            )
        writer.execute(
            "INSERT INTO mf_nse.route_match_variant_results VALUES(%s,'variant-1','LINKED','synthetic',%s,%s)",
            (run_id, rows, rows),
        )
    return run_id


def insert_receipt(
    conn,
    kind,
    expected_source,
    expected_source_generation,
    expected_match,
    expected_match_generation,
    target_source,
    target_source_generation,
    target_match,
    target_match_generation,
    disposition="PUBLISHED",
    operation_id=None,
):
    operation_id = operation_id or uuid4()
    conn.execute(
        """INSERT INTO mf_nse.route_match_operations(
        operation_id,operation_kind,expected_source_snapshot_id,expected_source_generation,
        expected_match_run_id,expected_match_generation,target_source_snapshot_id,
        target_source_generation,target_match_run_id,target_match_generation,disposition,report)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            operation_id,
            kind,
            expected_source,
            expected_source_generation,
            expected_match,
            expected_match_generation,
            target_source,
            target_source_generation,
            target_match,
            target_match_generation,
            disposition,
            Jsonb({"synthetic": True}),
        ),
    )
    return operation_id


def expect_database_error(database, role, action, *, message=None):
    with db_connect(database, role, autocommit=False) as conn:
        with pytest.raises(psycopg.Error) as caught:
            action(conn)
            conn.execute("SET CONSTRAINTS ALL IMMEDIATE")
            conn.commit()
        conn.rollback()
    if message:
        assert message in str(caught.value)
    return caught.value


def prepare_initial_pair_inputs(database, *, rows=1):
    """Create synthetic immutable inputs and the legacy source head only."""
    snapshot = seed_source(database, rows=rows, marker=f"first-{rows}")
    with db_connect(database, "mfdata_nse_ingest") as writer:
        writer.execute(
            "UPDATE mf_nse.source_head SET snapshot_id=%s,generation=1 WHERE singleton", (snapshot,)
        )
    run = seed_match(database, snapshot, rows=rows, marker=f"first-match-{rows}")
    return {"snapshot": snapshot, "run": run, "operation": uuid4()}


def stage_initial_pair(database, *, rows=1, staged=None, inject_pre_enable_failure=False):
    """Atomically write paired head, durable receipt and one-way enablement."""
    staged = staged or prepare_initial_pair_inputs(database, rows=rows)
    with db_connect(database, "mfdata_nse_ingest", autocommit=False) as writer:
        try:
            writer.execute(
                """UPDATE mf_nse.route_match_head SET snapshot_id=%s,match_run_id=%s,
                source_generation=1,match_generation=1 WHERE singleton""",
                (staged["snapshot"], staged["run"]),
            )
            insert_receipt(
                writer, "INITIAL_PAIR", staged["snapshot"], 1, None, 0,
                staged["snapshot"], 1, staged["run"], 1,
                operation_id=staged["operation"],
            )
            if inject_pre_enable_failure:
                raise RuntimeError("SYNTHETIC_PRE_ENABLE_FAILURE")
            writer.execute(
                """UPDATE mf_nse.route_match_publication_control SET mode='PAIRED_REQUIRED',
                enabled_operation_id=%s,enabled_snapshot_id=%s,enabled_source_generation=1,
                enabled_match_run_id=%s,enabled_match_generation=1,enabled_at=clock_timestamp()
                WHERE singleton""",
                (staged["operation"], staged["snapshot"], staged["run"]),
            )
            writer.commit()
        except BaseException:
            writer.rollback()
            raise
    return staged


def integrate_second_pair(database, initial, *, rows=1):
    snapshot = seed_source(database, rows=rows, marker=f"second-{rows}")
    run = seed_match(database, snapshot, rows=rows, marker=f"second-match-{rows}")
    operation = uuid4()
    with db_connect(database, "mfdata_nse_ingest", autocommit=False) as writer:
        writer.execute(
            "UPDATE mf_nse.source_head SET snapshot_id=%s,generation=2 WHERE singleton", (snapshot,)
        )
        writer.execute(
            """UPDATE mf_nse.route_match_head SET snapshot_id=%s,match_run_id=%s,
            source_generation=2,match_generation=2 WHERE singleton""",
            (snapshot, run),
        )
        insert_receipt(
            writer,
            "SOURCE_AND_MATCH",
            initial["snapshot"],
            1,
            initial["run"],
            1,
            snapshot,
            2,
            run,
            2,
            operation_id=operation,
        )
        writer.commit()
    return {"snapshot": snapshot, "run": run, "operation": operation}


def test_case_01_install_and_inventory(database):
    with db_connect(database) as owner:
        inventory = owner.execute(
            """SELECT c.relkind,count(*)::integer AS count FROM pg_class c
            JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='mf_nse' AND c.relname LIKE 'route_match_%'
            AND c.relkind IN ('r','v')
            GROUP BY c.relkind ORDER BY c.relkind"""
        ).fetchall()
        functions = owner.execute(
            """SELECT count(*)::integer AS count FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
            WHERE n.nspname='mf_nse' AND p.proname IN
            ('assert_route_match_paired_heads','enforce_route_match_control_transition')"""
        ).fetchone()["count"]
        triggers = owner.execute(
            """SELECT count(*)::integer AS count FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
            JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='mf_nse'
            AND t.tgname LIKE 'route_match_%' AND NOT t.tgisinternal"""
        ).fetchone()["count"]
        assert {row["relkind"]: row["count"] for row in inventory} == {"r": 10, "v": 2}
        assert functions == 2 and triggers == 4
        assert owner.execute("SELECT * FROM mf_nse.route_match_head").fetchone() == {
            "singleton": True, "snapshot_id": None, "match_run_id": None,
            "source_generation": 0, "match_generation": 0,
        }
        control = owner.execute("SELECT * FROM mf_nse.route_match_publication_control").fetchone()
        assert control["mode"] == "LEGACY_SOURCE_ONLY"
        assert all(control[key] is None for key in control if key not in {"singleton", "mode"})


def test_case_02_additive_parent_preservation(database):
    assert database["before"] == database["after"]
    migration = (ROOT / "sql/optional/051_nse_route_match_persistence.sql").read_text()
    assert not re.search(r"(?im)^\s*(ALTER|DROP|DELETE)\b", migration)
    assert not re.search(r"(?im)^\s*UPDATE\s+(?!mf_nse\.route_match_)", migration)
    assert migration.count("INSERT INTO mf_nse.route_match_") == 2


def test_case_03_empty_views_compile_for_owner_and_ingest(database):
    for role in ("mfdata_admin", "mfdata_nse_ingest"):
        with db_connect(database, role) as conn:
            for view in VIEWS:
                assert conn.execute(sql.SQL("SELECT * FROM mf_nse.{} LIMIT 0").format(
                    sql.Identifier(view))).fetchall() == []


def test_case_04_writer_grant_matrix(database):
    with db_connect(database) as owner:
        assert owner.execute(
            "SELECT has_schema_privilege('mfdata_nse_ingest','mf_nse','USAGE') AS value"
        ).fetchone()["value"]
        assert not owner.execute(
            "SELECT has_schema_privilege('mfdata_nse_ingest','mf_nse','CREATE') AS value"
        ).fetchone()["value"]
        for table in IMMUTABLE_TABLES:
            relation = f"mf_nse.{table}"
            for privilege in ("SELECT", "INSERT"):
                assert owner.execute("SELECT has_table_privilege('mfdata_nse_ingest',%s,%s) AS value",
                                     (relation, privilege)).fetchone()["value"]
            for privilege in ("UPDATE", "DELETE", "TRUNCATE"):
                assert not owner.execute("SELECT has_table_privilege('mfdata_nse_ingest',%s,%s) AS value",
                                         (relation, privilege)).fetchone()["value"]
        for table in SINGLETON_TABLES:
            relation = f"mf_nse.{table}"
            for privilege in ("SELECT", "UPDATE"):
                assert owner.execute("SELECT has_table_privilege('mfdata_nse_ingest',%s,%s) AS value",
                                     (relation, privilege)).fetchone()["value"]
            for privilege in ("INSERT", "DELETE"):
                assert not owner.execute("SELECT has_table_privilege('mfdata_nse_ingest',%s,%s) AS value",
                                         (relation, privilege)).fetchone()["value"]
        for view in VIEWS:
            assert owner.execute("SELECT has_table_privilege('mfdata_nse_ingest',%s,'SELECT') AS value",
                                 (f"mf_nse.{view}",)).fetchone()["value"]
        for function in ("assert_route_match_paired_heads()",
                         "enforce_route_match_control_transition()"):
            assert owner.execute("SELECT has_function_privilege('mfdata_nse_ingest',%s,'EXECUTE') AS value",
                                 (f"mf_nse.{function}",)).fetchone()["value"]


def test_case_05_public_and_verified_reader_denied(database):
    with db_connect(database) as owner:
        for role in ("mfdata_public_fixture", "mfdata_verified_reader"):
            for relation in (*IMMUTABLE_TABLES, *SINGLETON_TABLES, *VIEWS):
                assert not owner.execute("SELECT has_table_privilege(%s,%s,'SELECT') AS value",
                                         (role, f"mf_nse.{relation}")).fetchone()["value"]
            for function in ("assert_route_match_paired_heads()",
                             "enforce_route_match_control_transition()"):
                assert not owner.execute("SELECT has_function_privilege(%s,%s,'EXECUTE') AS value",
                                         (role, f"mf_nse.{function}")).fetchone()["value"]
    for role in ("mfdata_public_fixture", "mfdata_verified_reader"):
        with db_connect(database, role) as denied:
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                denied.execute("SELECT * FROM mf_nse.route_match_head")


def test_case_06_occurrence_witness_link_and_variant_constraints(database):
    snapshot = seed_source(database, rows=2, marker="constraint-source")
    run = seed_match(database, snapshot, rows=2, marker="constraint-match")
    with db_connect(database) as owner:
        assert owner.execute(
            "SELECT count(*) AS count FROM mf_nse.route_match_links WHERE match_run_id=%s", (run,)
        ).fetchone()["count"] == 2
        assert owner.execute(
            "SELECT count(DISTINCT variant_key) AS count FROM mf_nse.route_match_links WHERE match_run_id=%s",
            (run,),
        ).fetchone()["count"] == 1
    with db_connect(database, "mfdata_nse_ingest") as writer:
        writer.execute(
            """INSERT INTO mf_nse.route_match_variants VALUES(
            %s,'variant-2',1,2,'family-2','GROWTH',NULL,'IN0000000002',NULL,'IN_SCOPE')""",
            (run,),
        )
    expect_database_error(
        database,
        "mfdata_admin",
        lambda conn: conn.execute(
            "UPDATE mf_nse.route_match_assessments SET state='INVALID' WHERE match_run_id=%s", (run,)
        ),
    )
    expect_database_error(
        database,
        "mfdata_admin",
        lambda conn: conn.execute(
            "UPDATE mf_nse.route_match_links SET transaction_eligibility='ELIGIBLE' WHERE match_run_id=%s",
            (run,),
        ),
    )
    expect_database_error(
        database,
        "mfdata_nse_ingest",
        lambda conn: conn.execute(
            """INSERT INTO mf_nse.route_match_links VALUES(
            %s,1,'variant-1','GROWTH_OR_DIV_PAYOUT','APPROVED_ISSUER_EXACT_VARIANT_SLOT',
            'NOT_ESTABLISHED','NOT_EVALUATED')""",
            (run,),
        ),
    )
    expect_database_error(
        database,
        "mfdata_admin",
        lambda conn: conn.execute(
            "UPDATE mf_nse.route_match_links SET variant_key='variant-2' "
            "WHERE match_run_id=%s AND row_ordinal=1",
            (run,),
        ),
    )
    expect_database_error(
        database,
        "mfdata_nse_ingest",
        lambda conn: conn.execute(
            """INSERT INTO mf_nse.route_match_assessments VALUES(
            %s,%s,99,'FIXTURE','CONFIRMED','bad',%s,'NOT_ESTABLISHED','NOT_EVALUATED')""",
            (run, uuid4(), Jsonb({})),
        ),
    )


def test_case_07_receipt_full_pair_transitions(database):
    first_source = seed_source(database, marker="receipt-1")
    second_source = seed_source(database, marker="receipt-2")
    first_run = seed_match(database, first_source, marker="receipt-run-1")
    second_run = seed_match(database, second_source, marker="receipt-run-2")
    third_run = seed_match(database, second_source, marker="receipt-run-3")
    with db_connect(database, "mfdata_nse_ingest") as writer:
        initial = insert_receipt(writer, "INITIAL_PAIR", first_source, 1, None, 0,
                                 first_source, 1, first_run, 1)
        integrated = insert_receipt(writer, "SOURCE_AND_MATCH", first_source, 1, first_run, 1,
                                    second_source, 2, second_run, 2)
        published = insert_receipt(writer, "MATCH_ONLY", second_source, 2, second_run, 2,
                                   second_source, 2, third_run, 3)
        unchanged = insert_receipt(writer, "MATCH_ONLY", second_source, 2, third_run, 3,
                                   second_source, 2, third_run, 3, "UNCHANGED")
    with db_connect(database) as owner:
        rows = owner.execute(
            """SELECT operation_id,expected_source_snapshot_id,expected_source_generation,
            expected_match_run_id,expected_match_generation,target_source_snapshot_id,
            target_source_generation,target_match_run_id,target_match_generation
            FROM mf_nse.route_match_operations WHERE operation_id=ANY(%s)""",
            ([initial, integrated, published, unchanged],),
        ).fetchall()
        assert len(rows) == 4 and all(row["target_source_generation"] > 0 for row in rows)
    invalid = (
        ("INITIAL_PAIR", first_source, 1, None, 0, first_source, 1, first_run, 1, "UNCHANGED"),
        ("SOURCE_AND_MATCH", first_source, 1, first_run, 1, second_source, 1, second_run, 2, "PUBLISHED"),
        ("MATCH_ONLY", second_source, 2, second_run, 2, second_source, 2, second_run, 3, "PUBLISHED"),
        ("MATCH_ONLY", second_source, 2, third_run, 3, second_source, 2, third_run, 4, "UNCHANGED"),
    )
    for values in invalid:
        expect_database_error(
            database,
            "mfdata_nse_ingest",
            lambda conn, values=values: insert_receipt(conn, *values),
        )


def test_case_08_pre_opt_in_old_source_caller_succeeds(database):
    snapshot = seed_source(database, marker="legacy")
    with db_connect(database, "mfdata_nse_ingest") as writer:
        writer.execute(
            "UPDATE mf_nse.source_head SET snapshot_id=%s,generation=1 WHERE singleton", (snapshot,)
        )
    with db_connect(database) as owner:
        assert owner.execute("SELECT snapshot_id,generation FROM mf_nse.source_head").fetchone() == {
            "snapshot_id": snapshot, "generation": 1,
        }
        assert owner.execute("SELECT count(*) AS count FROM mf_nse.route_match_operations").fetchone()["count"] == 0
        control = owner.execute("SELECT * FROM mf_nse.route_match_publication_control").fetchone()
        assert control["mode"] == "LEGACY_SOURCE_ONLY" and control["enabled_operation_id"] is None


def test_case_09_valid_first_enable_binds_exact_pair(database):
    staged = prepare_initial_pair_inputs(database)
    with pytest.raises(RuntimeError, match="SYNTHETIC_PRE_ENABLE_FAILURE"):
        stage_initial_pair(database, staged=staged, inject_pre_enable_failure=True)
    with db_connect(database) as owner:
        assert owner.execute("SELECT * FROM mf_nse.route_match_head").fetchone() == {
            "singleton": True, "snapshot_id": None, "match_run_id": None,
            "source_generation": 0, "match_generation": 0,
        }
        assert owner.execute(
            "SELECT count(*) AS count FROM mf_nse.route_match_operations WHERE operation_id=%s",
            (staged["operation"],),
        ).fetchone()["count"] == 0
        control = owner.execute("SELECT * FROM mf_nse.route_match_publication_control").fetchone()
        assert control["mode"] == "LEGACY_SOURCE_ONLY"
        assert control["enabled_operation_id"] is None
    initial = stage_initial_pair(database, staged=staged)
    with db_connect(database) as owner:
        control = owner.execute("SELECT * FROM mf_nse.route_match_publication_control").fetchone()
        receipt = owner.execute(
            "SELECT * FROM mf_nse.route_match_operations WHERE operation_id=%s", (initial["operation"],)
        ).fetchone()
        assert control["mode"] == "PAIRED_REQUIRED"
        assert (control["enabled_snapshot_id"], control["enabled_source_generation"],
                control["enabled_match_run_id"], control["enabled_match_generation"]) == (
                    receipt["target_source_snapshot_id"], receipt["target_source_generation"],
                    receipt["target_match_run_id"], receipt["target_match_generation"],
                )


def test_case_10_invalid_enablement_rejected(database):
    snapshot = seed_source(database, marker="invalid-enable")
    with db_connect(database, "mfdata_nse_ingest") as writer:
        writer.execute("UPDATE mf_nse.source_head SET snapshot_id=%s,generation=1", (snapshot,))
    run = seed_match(database, snapshot, marker="invalid-enable-run")
    operation = uuid4()
    non_enabling = uuid4()
    with db_connect(database, "mfdata_nse_ingest") as writer:
        writer.execute(
            "UPDATE mf_nse.route_match_head SET snapshot_id=%s,match_run_id=%s,source_generation=1,match_generation=1",
            (snapshot, run),
        )
        insert_receipt(writer, "INITIAL_PAIR", snapshot, 1, None, 0, snapshot, 1, run, 1,
                       operation_id=operation)
        insert_receipt(writer, "MATCH_ONLY", snapshot, 1, run, 1, snapshot, 1, run, 1,
                       "UNCHANGED", operation_id=non_enabling)
    attempts = (
        lambda conn: conn.execute(
            "UPDATE mf_nse.route_match_publication_control SET mode='PAIRED_REQUIRED' WHERE singleton"
        ),
        lambda conn: conn.execute(
            """UPDATE mf_nse.route_match_publication_control SET mode='PAIRED_REQUIRED',
            enabled_operation_id=%s,enabled_snapshot_id=%s,enabled_source_generation=9,
            enabled_match_run_id=%s,enabled_match_generation=1,enabled_at=clock_timestamp()""",
            (operation, snapshot, run),
        ),
        lambda conn: conn.execute(
            """UPDATE mf_nse.route_match_publication_control SET mode='PAIRED_REQUIRED',
            enabled_operation_id=%s,enabled_snapshot_id=%s,enabled_source_generation=1,
            enabled_match_run_id=%s,enabled_match_generation=1,enabled_at=clock_timestamp()""",
            (non_enabling, snapshot, run),
        ),
    )
    for attempt in attempts:
        expect_database_error(database, "mfdata_nse_ingest", attempt)
    with db_connect(database) as owner:
        control = owner.execute("SELECT * FROM mf_nse.route_match_publication_control").fetchone()
        assert control["mode"] == "LEGACY_SOURCE_ONLY" and control["enabled_operation_id"] is None


def test_case_11_one_way_control_and_provenance_immutable(database):
    initial = stage_initial_pair(database)
    with db_connect(database) as owner:
        before = owner.execute("SELECT * FROM mf_nse.route_match_publication_control").fetchone()
    attempts = (
        lambda conn: conn.execute(
            "UPDATE mf_nse.route_match_publication_control SET mode='LEGACY_SOURCE_ONLY'"
        ),
        lambda conn: conn.execute(
            "UPDATE mf_nse.route_match_publication_control SET enabled_at=clock_timestamp()"
        ),
        lambda conn: conn.execute(
            "UPDATE mf_nse.route_match_publication_control SET enabled_operation_id=%s",
            (uuid4(),),
        ),
        lambda conn: conn.execute(
            "UPDATE mf_nse.route_match_publication_control SET mode='PAIRED_REQUIRED',enabled_operation_id=%s",
            (initial["operation"],),
        ),
    )
    for attempt in attempts:
        expect_database_error(database, "mfdata_nse_ingest", attempt,
                              message="ROUTE_MATCH_CONTROL_ALREADY_ENABLED")
    with db_connect(database) as owner:
        assert owner.execute("SELECT * FROM mf_nse.route_match_publication_control").fetchone() == before


def test_case_12_post_opt_in_old_caller_reaches_consistency_trigger(database):
    initial = stage_initial_pair(database)
    second = seed_source(database, marker="old-caller-second")
    with db_connect(database) as owner:
        assert owner.execute(
            "SELECT has_table_privilege('mfdata_nse_ingest','mf_nse.source_head','UPDATE') AS value"
        ).fetchone()["value"]
    expect_database_error(
        database,
        "mfdata_nse_ingest",
        lambda conn: conn.execute(
            "UPDATE mf_nse.source_head SET snapshot_id=%s,generation=2 WHERE singleton", (second,)
        ),
        message="ROUTE_MATCH_PAIRED_HEADS_DIFFER",
    )
    with db_connect(database) as owner:
        assert owner.execute("SELECT snapshot_id,generation FROM mf_nse.source_head").fetchone() == {
            "snapshot_id": initial["snapshot"], "generation": 1,
        }


def test_case_13_valid_integrated_schema_transaction(database):
    initial = stage_initial_pair(database)
    second = integrate_second_pair(database, initial)
    with db_connect(database) as owner:
        source = owner.execute("SELECT snapshot_id,generation FROM mf_nse.source_head").fetchone()
        match = owner.execute("SELECT * FROM mf_nse.route_match_head").fetchone()
        receipt = owner.execute(
            "SELECT * FROM mf_nse.route_match_operations WHERE operation_id=%s", (second["operation"],)
        ).fetchone()
        assert source == {"snapshot_id": second["snapshot"], "generation": 2}
        assert (match["snapshot_id"], match["match_run_id"], match["source_generation"],
                match["match_generation"]) == (second["snapshot"], second["run"], 2, 2)
        assert receipt["operation_kind"] == "SOURCE_AND_MATCH"
        assert (receipt["target_source_generation"], receipt["target_match_generation"]) == (2, 2)


def test_case_14_current_projections_complete(database):
    initial = stage_initial_pair(database)
    second = integrate_second_pair(database, initial, rows=2)
    with db_connect(database, "mfdata_nse_ingest") as writer:
        occurrences = writer.execute(
            "SELECT * FROM mf_nse.route_match_current_occurrences ORDER BY row_ordinal"
        ).fetchall()
        witnesses = writer.execute(
            "SELECT * FROM mf_nse.route_match_current_witnesses ORDER BY row_ordinal"
        ).fetchall()
        assert len(occurrences) == len(witnesses) == 2
        assert all(row["match_run_id"] == second["run"] for row in occurrences + witnesses)
        assert all(row["source_generation"] == 2 and row["match_generation"] == 2
                   for row in occurrences + witnesses)
        assert all(row["confirmed_variant_key"] == "variant-1" for row in occurrences)
        assert all(row["confirmed"] for row in witnesses)


def test_case_15_transaction_boundaries_and_negative_cases_leave_exact_baseline(database):
    initial = stage_initial_pair(database)
    second = seed_source(database, marker="negative-baseline")
    with db_connect(database) as owner:
        before = {
            "source": owner.execute("SELECT * FROM mf_nse.source_head").fetchone(),
            "match": owner.execute("SELECT * FROM mf_nse.route_match_head").fetchone(),
            "control": owner.execute("SELECT * FROM mf_nse.route_match_publication_control").fetchone(),
            "receipts": owner.execute("SELECT count(*) AS count FROM mf_nse.route_match_operations").fetchone()["count"],
        }
    expect_database_error(
        database,
        "mfdata_nse_ingest",
        lambda conn: conn.execute(
            "UPDATE mf_nse.source_head SET snapshot_id=%s,generation=2 WHERE singleton", (second,)
        ),
        message="ROUTE_MATCH_PAIRED_HEADS_DIFFER",
    )
    expect_database_error(
        database,
        "mfdata_nse_ingest",
        lambda conn: conn.execute(
            "UPDATE mf_nse.route_match_publication_control SET enabled_operation_id=%s",
            (uuid4(),),
        ),
        message="ROUTE_MATCH_CONTROL_ALREADY_ENABLED",
    )
    rolled_back = uuid4()
    with db_connect(database, "mfdata_nse_ingest", autocommit=False) as writer:
        insert_receipt(
            writer, "MATCH_ONLY", initial["snapshot"], 1, initial["run"], 1,
            initial["snapshot"], 1, initial["run"], 1, "UNCHANGED",
            operation_id=rolled_back,
        )
        writer.rollback()
    committed = uuid4()
    with db_connect(database, "mfdata_nse_ingest") as writer:
        insert_receipt(
            writer, "MATCH_ONLY", initial["snapshot"], 1, initial["run"], 1,
            initial["snapshot"], 1, initial["run"], 1, "UNCHANGED",
            operation_id=committed,
        )
    with db_connect(database) as owner:
        after = {
            "source": owner.execute("SELECT * FROM mf_nse.source_head").fetchone(),
            "match": owner.execute("SELECT * FROM mf_nse.route_match_head").fetchone(),
            "control": owner.execute("SELECT * FROM mf_nse.route_match_publication_control").fetchone(),
            "receipts": owner.execute("SELECT count(*) AS count FROM mf_nse.route_match_operations").fetchone()["count"],
        }
    assert after["source"] == before["source"]
    assert after["match"] == before["match"]
    assert after["control"] == before["control"]
    assert after["receipts"] == before["receipts"] + 1
    assert before["source"]["snapshot_id"] == initial["snapshot"]
    with db_connect(database) as owner:
        assert owner.execute(
            "SELECT count(*) AS count FROM mf_nse.route_match_operations WHERE operation_id=%s",
            (rolled_back,),
        ).fetchone()["count"] == 0
        receipt = owner.execute(
            "SELECT operation_kind,disposition,target_source_generation,target_match_generation "
            "FROM mf_nse.route_match_operations WHERE operation_id=%s",
            (committed,),
        ).fetchone()
        assert receipt == {
            "operation_kind": "MATCH_ONLY",
            "disposition": "UNCHANGED",
            "target_source_generation": 1,
            "target_match_generation": 1,
        }
