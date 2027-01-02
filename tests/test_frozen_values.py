"""The frozen-values schema is pinned, additive, owner-written and read-only to everyone else.

No database: the two SQL files against their pins and the reviewed shape they
must have, ``install``'s five paths against a recording connection, and
``verify_acl`` against canned catalogs with each boundary broken one at a time.
The claims that need a planner and a grant table are native.
"""

import contextlib
from pathlib import Path

import pytest

from mfdataindia.enrichment import current_facts_store as live
from mfdataindia.enrichment import frozen_values_store as frozen
from mfdataindia.store import locks

ROOT = Path(__file__).resolve().parents[1]
OPTIONAL = ROOT / "sql" / "optional"


class Cursor:
    def __init__(self, answer):
        self.answer = answer

    def fetchone(self):
        return self.answer

    def fetchall(self):
        return self.answer


class Connection:
    """Answers ``execute`` from a queue, one entry per call, in order."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def transaction(self):
        return contextlib.nullcontext()

    def execute(self, query, params=None):
        self.calls.append(query)
        return Cursor(self.answers.pop(0))


def test_the_migration_is_pinned_and_has_the_reviewed_shape():
    ddl = frozen.source(ROOT, frozen.MIGRATION, frozen.SCHEMA_SHA256)
    assert ddl.count("\nBEGIN;\n") == 1 and ddl.rstrip().endswith("COMMIT;")
    for required in (
        "CREATE SCHEMA mf_frozen_facts",
        "REVOKE ALL ON SCHEMA mf_frozen_facts FROM PUBLIC",
        "CREATE TABLE mf_frozen_facts.current_values_frozen",
        "CREATE TABLE mf_frozen_facts.current_values_staging",
        "REFERENCES mf_live_facts.configuration(generation)",
        "CHECK(source_hash ~ '^[0-9a-f]{64}$')",
        "BEFORE INSERT OR UPDATE OR DELETE OR TRUNCATE",
        "EXECUTE FUNCTION mf_frozen_facts.reject_unless_swap()",
        "RETURNS integer LANGUAGE plpgsql SECURITY DEFINER",
        "set_config('mf_frozen_facts.swap','on',true)",
        "REVOKE ALL ON ALL FUNCTIONS IN SCHEMA mf_frozen_facts FROM PUBLIC",
        "GRANT SELECT ON mf_frozen_facts.current_values_frozen TO",
        "mfdata_verified_generator",
        "mfdata_verified_reader",
        "mfdata_verified_admin",
    ):
        assert required in ddl, required
    # The serving copy is written by the swap alone, and the swap executable by
    # the owner alone: no grant names the staging table or a function.
    assert "GRANT" in ddl and "current_values_staging" not in ddl.split("GRANT", 1)[1]
    assert "EXECUTE ON" not in ddl and "GRANT ALL" not in ddl
    with pytest.raises(ValueError, match="reviewed pin"):
        frozen.source(ROOT, frozen.MIGRATION, "0" * 64)


def test_the_projection_is_the_reviewed_amc_book_block_re_bound_and_nothing_else():
    projection = frozen.projection(ROOT)
    reviewed = (OPTIONAL / "amc_book_core_projection_v1.sql.inc").read_text(encoding="utf-8")
    block = reviewed[reviewed.index(frozen.PROJECTION_MARKER):]
    # The shape DEV serves, with the overlay relation re-bound: literally that.
    assert projection == block.replace(
        "mf_live_facts.current_values", "mf_frozen_facts.current_values_frozen"
    )
    assert projection.count("mf_frozen_facts.current_values_frozen") == 2
    assert "mf_live_facts.current_values" not in projection
    assert "CREATE OR REPLACE VIEW mf_live_facts.resolved" in projection
    with pytest.raises(ValueError, match="reviewed pin"):
        frozen.source(ROOT, frozen.PROJECTION, "0" * 64)


def test_installed_reads_the_catalog():
    assert frozen.installed(Connection({"namespace": "mf_frozen_facts"})) is True
    assert frozen.installed(Connection({"namespace": None})) is False


@pytest.fixture
def guarded(monkeypatch):
    """Record the verifications ``install`` delegates to, instead of running them."""
    seen = []
    monkeypatch.setattr(locks, "acquire_nav_data_operation_lock", lambda conn: seen.append("lock"))
    monkeypatch.setattr(live, "verify_acl", lambda conn: seen.append("live"))
    monkeypatch.setattr(frozen, "verify_acl", lambda conn: seen.append("frozen"))
    return seen


OWNER = {"principal": "postgres", "direct": True}
CONSISTENT = {"transaction_isolation": "repeatable read"}


def test_install_requires_a_direct_owner_and_a_repeatable_read_snapshot(guarded):
    for answers, message in (
        ([{"principal": "mfdata_verified_admin", "direct": True}], "direct migration owner required"),
        ([{"principal": "postgres", "direct": False}], "direct migration owner required"),
        ([OWNER, {"transaction_isolation": "read committed"}], "consistent frozen-values installation required"),
    ):
        conn = Connection(*answers)
        with pytest.raises(ValueError, match=message):
            frozen.install(conn, ROOT)
        assert conn.calls  # the check ran before anything was written
        assert not any("CREATE" in call for call in conn.calls)


def test_install_is_idempotent_and_requires_the_live_facts_installation(guarded):
    conn = Connection(OWNER, CONSISTENT, {"namespace": "mf_frozen_facts"})
    assert frozen.install(conn, ROOT) == {"status": "ALREADY_INSTALLED", "source_rows_changed": 0}
    assert guarded == ["lock", "frozen"] and not any("CREATE" in call for call in conn.calls)

    conn = Connection(OWNER, CONSISTENT, {"namespace": None}, {"namespace": None})
    with pytest.raises(ValueError, match="live-facts installation is required"):
        frozen.install(conn, ROOT)
    # The lock was taken, nothing of the frozen schema was verified or created.
    assert guarded == ["lock", "frozen", "lock"] and not any("CREATE" in call for call in conn.calls)


def test_install_runs_the_pinned_ddl_inside_the_callers_transaction_and_verifies(guarded):
    conn = Connection(OWNER, CONSISTENT, {"namespace": None}, {"namespace": "mf_live_facts"}, None)
    assert frozen.install(conn, ROOT) == {"status": "INSTALLED", "source_rows_changed": 0}
    assert guarded == ["lock", "live", "frozen"]
    (ddl,) = [call for call in conn.calls if "CREATE SCHEMA mf_frozen_facts" in call]
    # The file's own BEGIN/COMMIT are stripped: the caller owns the transaction.
    assert ddl == frozen.source(ROOT, frozen.MIGRATION, frozen.SCHEMA_SHA256).replace(
        "\nBEGIN;\n", "\n", 1).rstrip()[: -len("COMMIT;")]


def catalog():
    owner = "postgres"
    return {
        "owner": {"owner": owner},
        "relations": [
            {"relname": "current_values_frozen", "relkind": "r", "owner": owner},
            {"relname": "current_values_staging", "relkind": "r", "owner": owner},
        ],
        "functions": [
            {"proname": "reject_unless_swap", "owner": owner, "definer": False},
            {"proname": "swap_frozen_values", "owner": owner, "definer": True},
        ],
        "triggers": [{"tgname": "frozen_values_immutable", "tgenabled": "O"}],
        "oid": {"oid": 10},
        "grants": [
            {"kind": "schema", "name": "mf_frozen_facts", "grantee": 11, "principal": "mfdata_verified_reader",
             "privilege_type": "USAGE"},
            {"kind": "table", "name": "current_values_frozen", "grantee": 11, "principal": "mfdata_verified_reader",
             "privilege_type": "SELECT"},
        ],
    }


def verify(c):
    conn = Connection(c["owner"], c["relations"], c["functions"], c["triggers"], c["oid"], c["grants"])
    return frozen.verify_acl(conn)


def test_verify_acl_accepts_exactly_the_modelled_schema_and_its_read_only_grants():
    verify(catalog())


@pytest.mark.parametrize(
    "break_it, message",
    [
        (lambda c: c["owner"].update(owner="mfdata_verified_admin"), "inventory/ownership"),
        (lambda c: c["relations"].pop(), "inventory/ownership"),
        (lambda c: c["relations"][1].update(relkind="v"), "inventory/ownership"),
        (lambda c: c["relations"][0].update(owner="someone_else"), "inventory/ownership"),
        (lambda c: c["functions"].pop(0), "inventory/ownership"),
        (lambda c: c["functions"][1].update(definer=False), "inventory/ownership"),
        (lambda c: c["functions"][0].update(definer=True), "inventory/ownership"),
        (lambda c: c["functions"][0].update(owner="someone_else"), "inventory/ownership"),
        (lambda c: c["triggers"].clear(), "inventory/ownership"),
        (lambda c: c["triggers"][0].update(tgenabled="D"), "inventory/ownership"),
        (lambda c: c["triggers"].append({"tgname": "another", "tgenabled": "O"}), "inventory/ownership"),
        # Grants: only USAGE on the schema and SELECT on the serving copy, to the verified roles.
        (lambda c: c["grants"].append({"kind": "table", "name": "current_values_frozen", "grantee": 12,
                                       "principal": "mfdata_ingest", "privilege_type": "INSERT"}),
         "read-only role boundary"),
        (lambda c: c["grants"].append({"kind": "table", "name": "current_values_staging", "grantee": 11,
                                       "principal": "mfdata_verified_reader", "privilege_type": "SELECT"}),
         "read-only role boundary"),
        (lambda c: c["grants"].append({"kind": "function", "name": "swap_frozen_values", "grantee": 11,
                                       "principal": "mfdata_verified_reader", "privilege_type": "EXECUTE"}),
         "read-only role boundary"),
        (lambda c: c["grants"].append({"kind": "schema", "name": "mf_frozen_facts", "grantee": 0,
                                       "principal": "unknown (OID=0)", "privilege_type": "USAGE"}),
         "read-only role boundary"),
        (lambda c: c["grants"][1].update(privilege_type="INSERT"), "read-only role boundary"),
    ],
)
def test_verify_acl_refuses_every_other_inventory_or_grant(break_it, message):
    c = catalog()
    break_it(c)
    with pytest.raises(ValueError, match=message):
        verify(c)


def test_capture_is_one_swaps_worth_or_nothing():
    assert frozen.capture(Connection({"namespace": None})) is None
    c = catalog()
    # capture probes the catalog first, then verifies, then reads the copy.
    prefix = [{"namespace": "mf_frozen_facts"}, *[c[k] for k in ("owner", "relations", "functions", "triggers", "oid", "grants")]]
    empty = Connection(*prefix,
                       {"rows": 0, "generations": 0, "fences": 0, "generation": None, "source_hash": None,
                        "refreshed_at": None}, {"rows": 0})
    assert frozen.capture(empty) == {"rows": 0, "generation": None, "source_hash": None,
                                     "refreshed_at": None, "staged_rows": 0}
    served = {"rows": 3, "generations": 1, "fences": 1, "generation": 2, "source_hash": "a" * 64,
              "refreshed_at": "2026-01-02 10:00:00+00"}
    assert frozen.capture(Connection(*prefix, served, {"rows": 1})) == {
        "rows": 3, "generation": 2, "source_hash": "a" * 64, "refreshed_at": "2026-01-02 10:00:00+00",
        "staged_rows": 1}
    with pytest.raises(ValueError, match="more than one generation or fence"):
        frozen.capture(Connection(*prefix, {**served, "fences": 2}, {"rows": 0}))
