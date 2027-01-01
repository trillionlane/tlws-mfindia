"""A stale calculation is found without reading the NAV table, then probed on its key."""
from contextlib import contextmanager
import importlib
from pathlib import Path

from mfdataindia.audit import nav_integrity
from mfdataindia.datasets import enrollment
from mfdataindia.jobs import nav_calculations as calc
from mfdataindia.jobs import nav_continuity as nav
from mfdataindia.store import locks

ROOT = Path(__file__).resolve().parents[1]
#: The only statement ever aimed at mf.nav_history: one code, one key, stop at the first row.
PROBE = "SELECT 1 FROM mf.nav_history WHERE amfi_scheme_code=%s LIMIT 1"
LOCK = "<acquire_nav_data_operation_lock>"
TIMEOUT = "SET LOCAL statement_timeout = '120s'"


class Rows(list):
    def fetchone(self):
        return self[0] if self else None


class Connection:
    """Answers the two candidate queries and the NAV probe; records every statement."""

    def __init__(self, stale=(), assessments=(), observed=()):
        self.stale, self.assessments, self.observed = list(stale), list(assessments), set(observed)
        self.statements = []

    @property
    def sqls(self):
        return [sql for sql, _ in self.statements]

    @property
    def probes(self):
        return [params[0] for sql, params in self.statements if sql == PROBE]

    def execute(self, query, params=None):
        sql = " ".join(query.split())
        self.statements.append((sql, params))
        if "LEFT JOIN mf.nav_calculations" in sql:
            return Rows([{"amfi_scheme_code": code} for code in self.stale])
        if "LEFT JOIN mf.nav_quality_assessments" in sql:
            return Rows([{"amfi_scheme_code": code} for code in self.assessments])
        if sql == PROBE:
            return Rows([{"?column?": 1}] if params[0] in self.observed else [])
        return Rows([])


def recording_recompute(monkeypatch, seen):
    monkeypatch.setattr(calc, "recompute", lambda conn, codes: seen.append(codes))


def test_with_nothing_stale_the_nav_table_is_not_read_at_all():
    conn = Connection()
    assert calc.recompute_stale(conn) == []
    # One statement, over the two small tables, and not one mention of the NAV table.
    assert len(conn.sqls) == 1 and "mf.nav_calculations" in conn.sqls[0]
    assert not any("nav_history" in sql for sql in conn.sqls)


def test_each_stale_code_is_probed_once_and_only_those_with_nav_are_recomputed(monkeypatch):
    seen = []
    recording_recompute(monkeypatch, seen)
    conn = Connection(stale=[3, 1, 2], observed={3, 2})
    assert calc.recompute_stale(conn) == [3, 2]
    # Exactly one probe per candidate, in candidate order, each on a single key.
    assert conn.probes == [3, 1, 2]
    assert all(sql == PROBE for sql in conn.sqls if "nav_history" in sql)
    # Code 1 is stale but has no NAV row: it is left out, since recompute needs observations.
    assert seen == [[3, 2]]


def test_a_stale_code_without_nav_never_reaches_recompute(monkeypatch):
    seen = []
    recording_recompute(monkeypatch, seen)
    assert calc.recompute_stale(Connection(stale=[5])) == []
    assert seen == []


def test_any_observed_stops_at_the_first_code_with_nav():
    conn = Connection(observed={6})
    assert calc.any_observed(conn, [4, 5, 6, 7]) is True
    assert conn.probes == [4, 5, 6]
    assert calc.any_observed(Connection(), [8]) is False


def test_the_publication_step_recomputes_through_the_shared_helper(monkeypatch):
    seen = []
    monkeypatch.setattr(nav, "recompute_stale", lambda conn: seen.append(conn))
    nav._recompute_invalidated_calculations("publication connection")
    assert seen == ["publication connection"]


class Store:
    """What the migration runner asks of the store: migrations, then transactions."""

    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def apply_migrations(self, root):
        return []

    @contextmanager
    def transaction(self):
        yield self.conn


def runner(monkeypatch, conn):
    """Run the migration runner against the fake store; return what it did, in order.

    The lock is recorded into the same timeline as the statements, so their order
    can be asserted.
    """
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    migrate = importlib.import_module("migrate")
    done = []
    monkeypatch.setattr(migrate, "resolve_dsn", lambda purpose: "fixture")
    monkeypatch.setattr(migrate, "describe_dsn", lambda dsn: "fixture")
    monkeypatch.setattr(migrate, "PostgresStore", lambda dsn, **options: Store(conn))
    monkeypatch.setattr(locks, "acquire_nav_data_operation_lock",
                        lambda conn: conn.statements.append((LOCK, None)))
    monkeypatch.setattr(calc, "recompute", lambda conn, codes: done.append(("recompute", codes)))
    monkeypatch.setattr(nav_integrity, "assess",
                        lambda conn, **options: done.append(("assess", options)))
    monkeypatch.setattr(enrollment, "after_migrations", lambda conn: {})
    monkeypatch.setattr(enrollment, "emit_report", lambda report: "fixture")
    assert migrate.main() == 0
    return done


def questions(conn):
    """What the runner asked that was neither the lock, the timeout nor a probe."""
    return [sql for sql in conn.sqls if sql not in (LOCK, TIMEOUT, PROBE)]


def test_the_migration_runner_locks_and_times_out_before_any_statement(monkeypatch):
    conn = Connection()
    assert runner(monkeypatch, conn) == []
    # The lock, then the local timeout, then exactly one small candidate query per
    # check. With nothing stale, the NAV table is never read.
    assert conn.sqls[:2] == [LOCK, TIMEOUT]
    assert len(questions(conn)) == 2
    assert "mf.nav_calculations" in questions(conn)[0]
    assert "mf.nav_quality_assessments" in questions(conn)[1]
    assert not any("nav_history" in sql for sql in conn.sqls)
    assert conn.probes == []


def test_the_migration_runner_assesses_only_when_a_stale_assessment_has_nav(monkeypatch):
    conn = Connection(stale=[9, 4], assessments=[5, 7, 2], observed={4, 5})
    done = runner(monkeypatch, conn)
    # Recompute probes each stale calculation once and takes the one with NAV; the
    # quality check stops at its first stale assessment that has NAV.
    assert conn.probes == [9, 4, 5]
    assert done == [("recompute", [4]), ("assess", {"verify_current": True})]

    conn = Connection(assessments=[5, 7])
    assert runner(monkeypatch, conn) == []
    assert conn.probes == [5, 7]
    # The same shape as the quiet case: the lock, the timeout and the two candidate
    # questions, and beyond them only the probes.
    assert conn.sqls[:2] == [LOCK, TIMEOUT] and len(questions(conn)) == 2
