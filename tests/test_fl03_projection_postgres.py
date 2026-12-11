"""Native SQL/reader bounds on disposable PostgreSQL 18, not a live transport proof.

Uses the repository's MF_TEST_DSN task-owned route. The tiny NSE view is an
explicit projection-shaped fixture; existing native suites cover its installer.
"""

import json
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
import pytest

from test_nav_family_continuity_postgres import nav_store as fixture_store, start, scheme
from test_fl03_release_package import p
import fl03_readonly_evidence as e

nav_store = fixture_store
pytestmark = pytest.mark.postgres


@pytest.fixture
def reader_population(nav_store, monkeypatch):
    start(nav_store, [scheme(1, "Native projection fixture", "INFTEST00001")])
    owner = nav_store.connect()
    name = "projection_reader_" + uuid4().hex[:12]
    password = "local-disposable-fixture-only"
    owner.execute(
        sql.SQL(
            "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
        ).format(sql.Identifier(name), sql.Literal(password))
    )
    owner.execute("CREATE SCHEMA mf_nse; CREATE SCHEMA mf_tagging")
    # Closed read projection, with no grants on internal control tables.
    columns = (
        e.QUERIES["nse"][0]
        .split("SELECT ", 1)[1]
        .split(" FROM ", 1)[0]
        .replace("\n", " ")
        .split(",")
    )
    fields = [
        sql.SQL("false AS {}").format(sql.Identifier(c.strip()))
        if c.strip() == "pair_consistent"
        else sql.SQL("NULL::text AS {}").format(sql.Identifier(c.strip()))
        for c in columns
    ]
    owner.execute(
        sql.SQL("CREATE VIEW mf_nse.paired_v2_header AS SELECT {}").format(
            sql.SQL(",").join(fields)
        )
    )
    owner.execute(
        "CREATE TABLE mf_nse.source_head(singleton boolean,snapshot_id uuid,generation bigint)"
    )
    owner.execute("CREATE TABLE mf_tagging.head(singleton boolean,snapshot_id text)")
    owner.execute(
        "CREATE TABLE mf_tagging.current(code integer,dimension text,document jsonb,PRIMARY KEY(code,dimension))"
    )
    owner.execute(
        "CREATE TABLE mf_tagging.definitions(tag_id text PRIMARY KEY,policy_version text,dimension text,value text)"
    )
    owner.execute(
        "INSERT INTO mf_tagging.current VALUES(1,'category',%s::jsonb)",
        (json.dumps({"snapshot_id": "a" * 64}),),
    )
    owner.execute(
        "INSERT INTO mf_tagging.definitions VALUES(%s,'fixture','category','fixture')", ("b" * 64,)
    )
    owner.execute(
        sql.SQL("GRANT USAGE ON SCHEMA mf,mf_identity,mf_nse,mf_tagging TO {}").format(
            sql.Identifier(name)
        )
    )
    owner.execute(
        sql.SQL(
            "GRANT SELECT ON mf.dataset_summary,mf.amcs,mf.funds,mf.fund_variants,mf.fund_family,mf_identity.variant_families,mf_nse.paired_v2_header,mf_tagging.current,mf_tagging.definitions TO {}"
        ).format(sql.Identifier(name))
    )
    monkeypatch.setattr(e, "DATABASE", owner.info.dbname)
    monkeypatch.setattr(e, "ROLE", name)
    monkeypatch.setattr(e, "INSTANCE", "DISPOSABLE_NATIVE_FIXTURE_ONLY")

    def connect():
        return psycopg.connect(
            make_conninfo(nav_store.dsn, user=name, password=password),
            autocommit=True,
            row_factory=dict_row,
        )

    try:
        yield owner, connect
    finally:
        owner.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(name)))
        owner.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(name)))


def capture(connect, root):
    with connect() as connection:
        return e._read_database(
            connection,
            {"service": {"template": {"native_fixture": True}}},
            e.Recorder(root),
            e.Window(),
        )


def test_native_projection_receipt_preserves_data_and_never_reads_control_heads(
    reader_population, tmp_path
):
    owner, connect = reader_population
    before = owner.execute("SELECT dataset_version,nav_rows FROM mf.dataset_summary").fetchall()
    first, _, proof = capture(connect, tmp_path / "one")
    second, _, _ = capture(connect, tmp_path / "two")
    assert first == second and proof["rollbacks"] == 2
    assert first["identity"]["current_user"] == first["identity"]["session_user"] == e.ROLE
    assert first["controls"] == {name: "NOT_OBSERVED" for name in e.CONTROLS}
    assert first["evidence_scope"] == "AUTHORIZED_READER_PROJECTIONS_ONLY"
    assert first["tags"]["summary"]["assessment_rows"] == 1
    assert (
        owner.execute("SELECT dataset_version,nav_rows FROM mf.dataset_summary").fetchall()
        == before
    )
    with connect() as connection:
        for query in (
            "SELECT * FROM mf_nse.source_head",
            "SELECT * FROM mf_tagging.head",
            "UPDATE mf.funds SET scheme_name='BAD'",
            "CREATE TABLE mf.should_not_exist(x int)",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                connection.execute(query)


def test_native_projection_drift_changes_content_hash(reader_population, tmp_path):
    owner, connect = reader_population
    first, _, _ = capture(connect, tmp_path / "one")
    owner.execute(
        "UPDATE mf_tagging.current SET document=%s::jsonb", (json.dumps({"snapshot_id": "c" * 64}),)
    )
    second, _, _ = capture(connect, tmp_path / "two")
    assert p.fingerprint(first) != p.fingerprint(second)


def test_native_elevated_or_wrong_session_is_denied_before_projection_queries(
    reader_population, tmp_path
):
    owner, _ = reader_population
    # The disposable owner identity is deliberately not the pinned reader.
    owner.autocommit = True
    with pytest.raises(p.ReleaseError, match="IDENTITY_DIFFERS"):
        e._read_database(
            owner, {"service": {"template": {}}}, e.Recorder(tmp_path / "bad"), e.Window()
        )
    owner.rollback()
    assert not (tmp_path / "bad/summary.json").exists()


def test_native_five_second_statement_limit_remains_effective(
    reader_population, tmp_path, monkeypatch
):
    _, connect = reader_population
    queries = dict(e.QUERIES)
    queries["tags"] = ("SELECT pg_sleep(6)", 1)  # Deliberate late failure on isolated fixture only.
    monkeypatch.setattr(e, "QUERIES", queries)
    with pytest.raises(psycopg.errors.QueryCanceled):
        capture(connect, tmp_path / "timeout")
    assert not (tmp_path / "timeout/database/receipt.json").exists()



@pytest.mark.parametrize("complete", [True, False])
def test_native_projection_only_after_complete_jobs_chain(
    reader_population, tmp_path, monkeypatch, complete
):
    from datetime import datetime, timezone
    from test_fl03_jobs_inventory import two_pages, pages_fake
    from test_fl03_release_package import inputs as make_inputs

    # Synthetic cloud authority; real disposable non-elevated SQL reader.
    baseline, proof, _ = make_inputs.__wrapped__(monkeypatch)
    pages = two_pages(baseline)
    if not complete:
        pages[1]["nextPageToken"] = pages[0]["nextPageToken"]
    fake, calls, _, _ = pages_fake(baseline, proof, pages)
    owner, connect = reader_population
    before = owner.execute("SELECT dataset_version,nav_rows FROM mf.dataset_summary").fetchall()
    monkeypatch.setattr(e, "Metadata", lambda *_: fake)
    monkeypatch.setattr(e, "resolve", lambda *_: baseline["predecessor_image"])
    reached = []

    def native_read(connect_existing, snapshot, recorder, window):
        reached.append(True)
        monkeypatch.setattr(p, "utcnow", lambda: datetime.now(timezone.utc))
        with connect_existing() as connection:
            receipt, finished, details = e._read_database(connection, snapshot, recorder, window)
        assert receipt["read_only"] is True and details["rollbacks"] == 2
        assert receipt["controls"] == {name: "NOT_OBSERVED" for name in e.CONTROLS}
        return receipt, finished

    monkeypatch.setattr(e, "read_database", native_read)
    recorder = e.Recorder(tmp_path / "native")
    if complete:
        got, _ = e.collect_snapshot(proof, recorder, None, connect, e.Window())
        assert reached == [True] and got["database"]["read_only"] is True
    else:
        with pytest.raises(p.ReleaseError):
            e.collect_snapshot(proof, recorder, None, connect, e.Window())
        assert not reached and not (recorder.root / "database/receipt.json").exists()
    assert len(calls) == len(set(calls))
    assert owner.execute("SELECT dataset_version,nav_rows FROM mf.dataset_summary").fetchall() == before
