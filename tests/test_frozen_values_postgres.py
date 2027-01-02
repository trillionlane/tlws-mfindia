"""The frozen copy serves exactly what the live graph serves. Native.

``mf_live_facts.current_values`` costs minutes per evaluation on DEV, so the
serving facade will read a frozen copy: one evaluation, landed in staging and
swapped in whole by ``mf_frozen_facts.swap_frozen_values`` under the activation
fence, with ``mf_live_facts.resolved`` re-bound to it and sealed as a new
configuration generation. This installs the live graph with real official facts
and activates it, installs the frozen schema on top, and proves the central
claim: the facade over the frozen copy is the facade over the live graph, row
for row and through the core API. And the boundaries: the installation adds no
source row; the owner alone writes, and only through the swap; the verified roles
read the serving copy and can neither write nor execute the swap; the fence
walks into the frozen table; the facade still recovers.

The hook that performs a freeze is a separate slice. Here one evaluation is
staged by hand, exactly as the hook will land it, and the generation is sealed
with the repository's own ``seal_configuration``.
"""
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
import pytest

from mfdataindia.api import queries
from mfdataindia.enrichment import activation_fence
from mfdataindia.enrichment import current_facts_store as live
from mfdataindia.enrichment import frozen_values_store as frozen
from mfdataindia.enrichment import monthly_projection
from mfdataindia.review.policy import fingerprint
from test_current_official_facts import prepared, switch
from test_verified_review_api import runtime_dsn
from test_verified_review_store import ROLES, connection, source_state
from test_verified_review_store import verified_db as verified_db  # noqa: F401

pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[1]
CODES = [1, 2]
WRITES = (
    ("INSERT INTO mf_frozen_facts.current_values_frozen VALUES(1,'{}',1,%s,now())", ("a" * 64,)),
    ("UPDATE mf_frozen_facts.current_values_frozen SET values='{}'", None),
    ("DELETE FROM mf_frozen_facts.current_values_frozen", None),
    ("TRUNCATE mf_frozen_facts.current_values_frozen", None),
)


@pytest.fixture
def active(verified_db, monkeypatch):
    """The live graph installed with real official facts, then activated."""
    _, original = prepared(verified_db, monkeypatch)
    assert switch(verified_db, True)["projection_active"]
    return original


def install(dsn):
    with connection(dsn) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        return frozen.install(conn, ROOT)


def facade(conn):
    return conn.execute("SELECT * FROM mf.current_fund_facts ORDER BY amfi_scheme_code").fetchall()


def served_api(conn):
    """What the core API serves for the fixture's funds, facts and batch alike."""
    return [(queries.fund_detail(conn, code)["facts"], queries.funds_batch(conn, [str(code)])) for code in CODES]


def test_native_install_is_additive_idempotent_and_leaves_the_live_graph_active(active, verified_db):
    assert install(verified_db) == {"status": "INSTALLED", "source_rows_changed": 0}
    assert install(verified_db) == {"status": "ALREADY_INSTALLED", "source_rows_changed": 0}
    with connection(verified_db) as conn:
        assert source_state(conn) == active
        assert frozen.installed(conn) is True
        assert frozen.capture(conn) == {"rows": 0, "generation": None, "source_hash": None,
                                        "refreshed_at": None, "staged_rows": 0}
        assert live.capture(conn)["projection_active"] is True
        live.verify_acl(conn)


def test_native_only_the_owner_writes_and_only_through_the_swap(active, verified_db):
    assert install(verified_db)["status"] == "INSTALLED"
    # A verified role reads the serving copy. It cannot write it, read the
    # staging table, or execute the swap.
    with psycopg.connect(runtime_dsn(verified_db, ROLES[1]), row_factory=dict_row) as reader:
        assert reader.execute("SELECT count(*) AS n FROM mf_frozen_facts.current_values_frozen").fetchone()["n"] == 0
        for statement, params in (*WRITES,
                                  ("SELECT count(*) AS n FROM mf_frozen_facts.current_values_staging", None),
                                  ("SELECT mf_frozen_facts.swap_frozen_values(1,%s) AS moved", ("a" * 64,))):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                reader.execute(statement, params)
    with connection(verified_db) as conn:
        # Default privileges may have handed a broad role write access on
        # creation; the migration revoked it.
        for privilege in ("INSERT", "UPDATE", "DELETE", "TRUNCATE"):
            assert not conn.execute(
                "SELECT has_table_privilege('mfdata_ingest','mf_frozen_facts.current_values_frozen',%s) AS allowed",
                (privilege,),
            ).fetchone()["allowed"]
        assert not conn.execute(
            "SELECT has_function_privilege('mfdata_ingest',"
            "'mf_frozen_facts.swap_frozen_values(integer,text)','EXECUTE') AS allowed"
        ).fetchone()["allowed"]
        # Not even the owner writes around the swap.
        for statement, params in WRITES:
            with pytest.raises(psycopg.errors.RaiseException, match="only through swap_frozen_values"):
                with conn.transaction():
                    conn.execute(statement, params)
        # The staging table is the owner's landing zone, writable without it.
        with conn.transaction():
            conn.execute("INSERT INTO mf_frozen_facts.current_values_staging VALUES(1,'{}'::jsonb)")
            conn.execute("DELETE FROM mf_frozen_facts.current_values_staging")
        assert frozen.capture(conn)["staged_rows"] == 0


def test_native_swap_refuses_an_empty_staging_a_foreign_generation_and_a_malformed_fence(active, verified_db):
    assert install(verified_db)["status"] == "INSTALLED"
    with connection(verified_db) as conn:
        for staged, generation, source_hash, message in (
            (False, 1, "a" * 64, "nothing is staged"),
            (True, 99, "a" * 64, "installed configuration generation"),
            (True, 1, "not-a-fingerprint", "fence fingerprint required"),
        ):
            if staged:
                with conn.transaction():
                    conn.execute("INSERT INTO mf_frozen_facts.current_values_staging VALUES(1,'{}'::jsonb)")
            with pytest.raises(psycopg.errors.RaiseException, match=message):
                with conn.transaction():
                    conn.execute("SELECT mf_frozen_facts.swap_frozen_values(%s,%s)", (generation, source_hash))
        assert frozen.capture(conn)["rows"] == 0


def test_native_facade_over_the_frozen_copy_is_the_facade_over_the_live_graph(active, verified_db):
    assert install(verified_db)["status"] == "INSTALLED"
    with connection(verified_db) as conn:
        live_rows, live_api = facade(conn), served_api(conn)
        assert live_rows
        values = conn.execute("SELECT code,values FROM mf_live_facts.current_values ORDER BY code").fetchall()
        assert values
        live_resolved = live.view_definition(conn, "mf_live_facts.resolved")
        prior = dict(live.configuration(conn))
        fence = activation_fence.capture(conn)
        # One evaluation lands in staging, exactly as the hook will land it.
        with conn.transaction():
            for row in values:
                conn.execute("INSERT INTO mf_frozen_facts.current_values_staging VALUES(%s,%s)",
                             (row["code"], Jsonb(row["values"])))
        copy = frozen.capture(conn)
        assert (copy["rows"], copy["staged_rows"]) == (0, len(values))
        # The swap moves it whole, under the live generation and input fence.
        with conn.transaction():
            moved = conn.execute("SELECT mf_frozen_facts.swap_frozen_values(%s,%s) AS moved",
                                 (prior["generation"], fingerprint(fence))).fetchone()["moved"]
        assert moved == len(values)
        copy = frozen.capture(conn)
        assert (copy["rows"], copy["generation"], copy["source_hash"], copy["staged_rows"]) == (
            len(values), prior["generation"], fingerprint(fence), 0)
        # Re-bind the serving view and seal the next generation, as the fenced
        # activation does, in one transaction.
        with conn.transaction():
            conn.execute(frozen.projection(ROOT))
            definitions = {name: live.view_definition(conn, "mf_live_facts." + name) for name in sorted(live.VIEWS)}
            monthly_projection.seal_configuration(conn, prior["generation"] + 1, prior["baseline_definition"],
                                                  prior["policy_hash"], definitions)
            conn.execute("CREATE OR REPLACE VIEW mf.current_fund_facts AS "
                         + live.view_definition(conn, "mf_live_facts.resolved"))
        # The re-bound view is the live one with the overlay relation changed, as
        # the catalog states it.
        assert live.view_definition(conn, "mf_live_facts.resolved") == live_resolved.replace(
            "mf_live_facts.current_values", "mf_frozen_facts.current_values_frozen")
        assert live.configuration(conn)["generation"] == prior["generation"] + 1
        assert live.projection_state(conn) is True
        live.verify_acl(conn)
        frozen.verify_acl(conn)
        assert live.capture(conn)["view_hashes"]["resolved"] == fingerprint(definitions["resolved"])
        # The central claim: every row, every column, and the core API on top.
        assert facade(conn) == live_rows
        assert served_api(conn) == live_api
        # The fence now walks into the frozen table, and still locks and verifies.
        after = activation_fence.capture(conn)
        assert any(r["schema"] == "mf_frozen_facts" and r["name"] == "current_values_frozen" and r["kind"] == "r"
                   for r in after["relations"])
        with conn.transaction():
            activation_fence.lock_and_verify(conn, after)
    # The facade still recovers to the baseline, and re-activates over the copy.
    assert switch(verified_db, False)["projection_active"] is False
    assert switch(verified_db, True)["projection_active"] is True
