"""Provider-free source-day and roster guards for insert-only NAV recovery."""
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from contextlib import nullcontext
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import recover_nav_gap as recovery  # noqa: E402
from recover_nav_gap import reviewed_missing  # noqa: E402

DAY = date(2026, 12, 18)
HASH = "a" * 64


def source(*, code=1001, nav="10.0000", plan="REGULAR", plan_source="COLUMN", defunct=False):
    return SimpleNamespace(amfi_scheme_code=str(code), nav_date=DAY,
                           nav=Decimal(nav), plan_type=plan,
                           plan_source=plan_source, is_defunct=defunct)


def batch(*schemes):
    rows = [(int(s.amfi_scheme_code), s.nav_date, s.nav, "AMFI_HISTORY", False) for s in schemes]
    return [(1, SimpleNamespace(content_sha256=HASH), list(schemes), rows)]


def fund(**updates):
    row = {"amfi_scheme_code": 1001, "plan_type": "REGULAR", "plan_source": "COLUMN",
           "in_scope": True, "is_active": True, "is_defunct": False,
           "first_seen_in_source": date(2026, 1, 1),
           "last_seen_in_source": date(2026, 12, 20),
           "group_key": "family", "tlws_mf_id": "stable-family"}
    row.update(updates)
    return row


class Conn:
    def __init__(self, funds=None, committed=None):
        self.funds = [fund()] if funds is None else funds
        self.committed = [] if committed is None else committed
        self.result = []

    def execute(self, query, params):
        self.result = self.funds if "FROM mf.funds f" in query else self.committed
        return self

    def fetchall(self):
        return self.result


def select(conn, *schemes):
    return reviewed_missing(conn, batch(*schemes), start=DAY, end=DAY)


def test_one_missing_and_digest_stable():
    rows, digest, holds, hold_sha, skipped = select(Conn(), source())
    again = select(Conn(), source())
    assert rows == [(1001, DAY, Decimal("10.0000"), "AMFI_HISTORY", False)]
    assert len(digest) == 64 and digest == again[1] and not holds and not skipped
    assert hold_sha == recovery.hashlib.sha256(b"[]").hexdigest()


def test_existing_equal_selects_zero_then_value_drift_aborts():
    equal = [{"amfi_scheme_code": 1001, "nav_date": DAY, "nav": Decimal("10.0000")}]
    assert select(Conn(committed=equal), source())[0] == []
    changed = [{"amfi_scheme_code": 1001, "nav_date": DAY, "nav": Decimal("11.0000")}]
    with pytest.raises(RuntimeError, match="existing NAV differs"):
        select(Conn(committed=changed), source())


@pytest.mark.parametrize("second", [source(), source(nav="11.0000")])
def test_duplicate_identical_and_conflicting_source_abort(second):
    with pytest.raises(RuntimeError, match="duplicate AMFI history"):
        select(Conn(), source(), second)


@pytest.mark.parametrize("change", [
    {"plan": "DIRECT"}, {"plan_source": "COLUMN_BLANK"}, {"defunct": True},
])
def test_source_day_not_explicit_regular_skipped(change):
    rows, _, holds, _, skipped = select(Conn(), source(**change))
    assert rows == [] and not holds and not skipped


@pytest.mark.parametrize("change", [
    {"is_active": False}, {"is_defunct": True}, {"group_key": None},
    {"tlws_mf_id": None}, {"last_seen_in_source": date(2026, 11, 18)},
    {"first_seen_in_source": date(2026, 12, 19)},
])
def test_current_family_or_lifecycle_holds(change):
    rows, _, holds, hold_sha, skipped = select(Conn(funds=[fund(**change)]), source())
    assert rows == [] and holds == {"CURRENT_IDENTITY_OR_LIFECYCLE": 1}
    assert len(hold_sha) == 64 and hold_sha != recovery.hashlib.sha256(b"[]").hexdigest()
    assert not skipped


def test_no_current_in_scope_mapping_is_not_selected():
    rows, _, holds, _, skipped = select(Conn(funds=[fund(in_scope=False)]), source())
    assert rows == [] and not holds and skipped == {"CURRENT_OUT_OF_SCOPE": 1}
    assert select(Conn(funds=[]), source())[4] == {"NO_CURRENT_FUND": 1}


def test_same_hold_count_different_key_or_lifecycle_changes_digest():
    first = select(Conn(funds=[fund(is_active=False)]), source())
    changed = select(Conn(funds=[fund(is_active=False, last_seen_in_source=DAY)]), source())
    assert first[2] == changed[2] == {"CURRENT_IDENTITY_OR_LIFECYCLE": 1}
    assert first[3] != changed[3]
    other_code = select(Conn(funds=[fund(amfi_scheme_code=1002, is_active=False)]),
                        source(code=1002))
    assert first[2] == other_code[2] and first[3] != other_code[3]


def test_existing_nav_value_drift_aborts_even_when_current_fund_out_of_scope():
    changed = [{"amfi_scheme_code": 1001, "nav_date": DAY, "nav": Decimal("11.0000")}]
    with pytest.raises(RuntimeError, match="existing NAV differs"):
        select(Conn(funds=[fund(in_scope=False)], committed=changed), source())


def test_apply_roster_drift_stops_before_upsert(monkeypatch):
    class ApplyConn:
        def execute(self, query):
            if query.startswith("SELECT current_database()"):
                self.row = {"database": "mfdataindia", "principal": "mfdata_ingest"}
            elif query.startswith("SELECT dataset_version"):
                self.row = {"dataset_version": 146}
            return self

        def fetchone(self):
            return self.row

    class Store:
        upserts = 0

        def __init__(self, _):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def transaction(self):
            return nullcontext(ApplyConn())

        def upsert_nav(self, *_args, **_kwargs):
            self.upserts += 1
            raise AssertionError("must not write")

    monkeypatch.setattr(recovery, "PostgresStore", Store)
    monkeypatch.setattr(recovery, "resolve_dsn", lambda *_args, **_kwargs: "scratch-only")
    monkeypatch.setattr(recovery, "AmfiClient", lambda **_kwargs: object())
    monkeypatch.setattr(recovery, "fetch_window", lambda *_args:
                        [*batch(source()), (2, SimpleNamespace(content_sha256=HASH), [], []),
                         (3, SimpleNamespace(content_sha256=HASH), [], [])])
    monkeypatch.setattr(recovery, "acquire_nav_data_operation_lock", lambda *_args: None)
    monkeypatch.setattr(recovery, "reviewed_missing", lambda *_args, **_kwargs:
                        ([(1001, DAY, Decimal("10.0000"), "AMFI_HISTORY", False)],
                         "b" * 64, {}, recovery.hashlib.sha256(b"[]").hexdigest(), {}))
    args = ["--from-date", str(DAY), "--to-date", str(DAY), "--apply",
            "--expected-version", "146", "--expected-rows", "1",
            "--source-sha256", HASH, HASH, HASH,
            "--expected-roster-sha256", "c" * 64]
    with pytest.raises(RuntimeError, match="reviewed NAV roster"):
        recovery.main(args)


@pytest.mark.parametrize("count,hold_sha,insert", [
    (0, recovery.hashlib.sha256(b"[]").hexdigest(), False),
    (1, "c" * 64, True),
    (1, "d" * 64, False),
])
def test_apply_requires_exact_reviewed_held_manifest_before_insert(
        monkeypatch, capsys, count, hold_sha, insert):
    class ApplyConn:
        def execute(self, query):
            self.row = ({"database": "mfdataindia", "principal": "mfdata_ingest"}
                        if query.startswith("SELECT current_database()")
                        else {"dataset_version": 146})
            return self

        def fetchone(self):
            return self.row

    class Store:
        upserts = 0

        def __init__(self, _):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def transaction(self):
            return nullcontext(ApplyConn())

        def upsert_nav(self, rows, **_):
            Store.upserts += 1
            assert list(rows) == [(1001, DAY, Decimal("10.0000"), "AMFI_HISTORY", False)]
            return SimpleNamespace(updated=0, inserted=1, quarantined=0)

        def record_fetch(self, *_):
            pass

        def refresh_dataset_summary(self, *_):
            return {"nav_last": DAY}

    fetch = SimpleNamespace(content_sha256=HASH,
                            as_source_metadata=lambda *_: {"source": "AMFI_HISTORY"})
    monkeypatch.setattr(recovery, "PostgresStore", Store)
    monkeypatch.setattr(recovery, "resolve_dsn", lambda *_args, **_kwargs: "scratch-only")
    monkeypatch.setattr(recovery, "AmfiClient", lambda **_kwargs: object())
    monkeypatch.setattr(recovery, "fetch_window", lambda *_args: [
        (tp, fetch, [], []) for tp in (1, 2, 3)])
    monkeypatch.setattr(recovery, "acquire_nav_data_operation_lock", lambda *_args: None)
    monkeypatch.setattr(recovery, "reviewed_missing", lambda *_args, **_kwargs: (
        [(1001, DAY, Decimal("10.0000"), "AMFI_HISTORY", False)],
        "b" * 64, {"CURRENT_IDENTITY_OR_LIFECYCLE": 1}, "c" * 64, {}))
    class ReadbackConn:
        read_only = False
        isolation_level = None

    monkeypatch.setattr(recovery.psycopg, "connect", lambda *_args, **_kwargs: nullcontext(ReadbackConn()))
    monkeypatch.setattr(recovery, "postcommit_readback", lambda *_args, **_kwargs: {
        "dataset_version": 147, "committed_rows": 1, "committed_key_value_sha256": "d" * 64,
        "source_fetch_ids": [1, 2, 3],
    })
    args = ["--from-date", str(DAY), "--to-date", str(DAY), "--apply",
            "--expected-version", "146", "--expected-rows", "1",
            "--source-sha256", HASH, HASH, HASH,
            "--expected-roster-sha256", "b" * 64,
            "--expected-holds", str(count), "--expected-hold-sha256", hold_sha]
    if insert:
        assert recovery.main(args) == 0
        assert '"rows": 1' in capsys.readouterr().out
    else:
        with pytest.raises(RuntimeError, match="reviewed NAV roster"):
            recovery.main(args)
    assert Store.upserts == int(insert)
