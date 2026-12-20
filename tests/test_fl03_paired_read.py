"""Provider-free fixed reader and private-boundary regressions."""

import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("fl03_paired_read", ROOT / "scripts/fl03_paired_read.py")
assert spec and spec.loader
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class Cursor:
    def __init__(self, rows):
        self.rows = rows

    def fetchmany(self, _limit):
        return self.rows


class Connection:
    def __init__(self, *, drift=False, over_cap=False, missing_token=False, duplicate=False,
                 missing_e9=False, partial_e9=False, missing_hold=False, missing_nav_code=False):
        self.queries = []
        self.rollbacks = 0
        self.drift = drift
        self.over_cap = over_cap
        self.missing_token = missing_token
        self.duplicate = duplicate
        self.missing_e9 = missing_e9
        self.partial_e9 = partial_e9
        self.missing_hold = missing_hold
        self.missing_nav_code = missing_nav_code

    def execute(self, query):
        self.queries.append(query)
        if query.startswith("BEGIN"):
            return Cursor([])
        if query == m.SNAPSHOT:
            return Cursor([{"reader_snapshot": "7:7:" if not (self.drift and len(self.queries) > 2) else "8:8:"}])
        if self.over_cap and len(self.queries) == 3:
            return Cursor([{"source_row": 1}] * 5001)
        if self.missing_token and len(self.queries) == 6:
            return Cursor([{"value": 4}])
        if len(self.queries) == 3:
            rows = [{"source_row": source_row, "amfi_scheme_code": 100000 + source_row}
                    for source_row in m.E9_SOURCE_ROWS]
            if self.duplicate:
                rows.append(dict(rows[0]))
            return Cursor([] if self.missing_e9 else rows[:-1] if self.partial_e9 else rows)
        if len(self.queries) == 4:
            return Cursor([] if self.missing_hold else [{
                "reader_snapshot": "7:7:", "source_hash": m.HOLD_SOURCE_SHA256,
            }])
        if len(self.queries) == 5:
            codes = sorted(m.NAV_CODES)
            if self.missing_nav_code:
                codes = codes[:-1]
            return Cursor([{"reader_snapshot": "7:7:", "requested_amfi_code": code}
                           for code in codes])
        return Cursor([{"reader_snapshot": "7:7:", "value": len(self.queries)}])

    def rollback(self):
        self.rollbacks += 1


def test_fixed_sql_bytes_and_readonly_projection():
    statements = m.statements()
    assert len(statements) == 8
    assert [name for name, _, _ in statements] == [
        "e9.sql", "nav_identity.sql", "nav_identity.sql", "nav_resolver.sql",
        "nav_resolver.sql", "nav_coverage.sql", "nav_coverage.sql", "nav_coverage.sql",
    ]
    conn = Connection()
    payload = json.loads(m._project(conn))
    assert payload["reader_snapshot"] == "7:7:"
    assert len(payload["queries"]) == 8
    assert conn.queries[0] == "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY"
    assert conn.queries[-1] == m.SNAPSHOT
    assert conn.queries[2:-1] == [query for _, query, _ in statements]
    assert conn.rollbacks == 1


def test_snapshot_drift_and_cap_stop_with_rollback():
    for opts, reason in (
        ({"drift": True}, "SNAPSHOT_DRIFT"),
        ({"over_cap": True}, "ROW_CAP"),
        ({"missing_token": True}, "SNAPSHOT_FIELD"),
        ({"duplicate": True}, "DUPLICATE_KEY"),
        ({"missing_e9": True}, "E9_SOURCE_COVERAGE"),
        ({"partial_e9": True}, "E9_SOURCE_COVERAGE"),
        ({"missing_hold": True}, "NAV_HOLD_COVERAGE"),
        ({"missing_nav_code": True}, "NAV_CODE_COVERAGE"),
    ):
        conn = Connection(**opts)
        with pytest.raises(m.Stop, match=reason):
            m._project(conn)
        assert conn.rollbacks == 1


def test_source_tamper_stops_before_database(monkeypatch, tmp_path):
    for name, _, _ in m.FILES:
        (tmp_path / name).write_bytes((m.SQL_DIR / name).read_bytes())
    with (tmp_path / "e9.sql").open("ab") as out:
        out.write(b"\n")
    monkeypatch.setattr(m, "SQL_DIR", tmp_path)
    conn = Connection()
    with pytest.raises(m.Stop, match="FIXED_SQL_HASH"):
        m._project(conn)
    assert conn.queries == [] and conn.rollbacks == 0


def test_private_carrier_is_hard_disabled():
    conn = Connection()
    with pytest.raises(m.Stop, match="PRIVATE_CARRIER_UNARMED"):
        m.run(conn)
    assert conn.queries == []


def test_private_payload_byte_cap(monkeypatch):
    monkeypatch.setattr(m, "MAX_PRIVATE_BYTES", 100)
    conn = Connection()
    with pytest.raises(m.Stop, match="PRIVATE_BYTES_CAP"):
        m._project(conn)
    assert conn.rollbacks == 1
