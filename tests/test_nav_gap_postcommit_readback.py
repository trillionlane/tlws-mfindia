"""Provider-free checks for the one-use NAV backfill's postcommit witness."""
from datetime import date
from decimal import Decimal
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from recover_nav_gap import postcommit_readback  # noqa: E402


DAY = date(2026, 12, 18)
ROWS = [(1001, DAY, Decimal("10.0000"), "AMFI_HISTORY", False)]
HASHES = ["a" * 64, "b" * 64, "c" * 64]


class FakeConn:
    def __init__(self, *, nav="10.0000", source="AMFI_HISTORY", version=149,
                 missing_key=False, missing_fetch=False):
        self.nav = nav
        self.source = source
        self.version = version
        self.missing_key = missing_key
        self.missing_fetch = missing_fetch

    def execute(self, query, params=()):
        if "FROM mf.nav_history" in query:
            rows = [] if self.missing_key else [{"amfi_scheme_code": 1001, "nav_date": DAY,
                                                 "nav": Decimal(self.nav), "source": self.source}]
        elif "FROM mf.source_metadata" in query:
            rows = [{"fetch_id": n, "source": "AMFI_HISTORY", "entity_kind": "NAV_HISTORY",
                     "entity_key": f"gap:tp{n}:2026-12-18:2026-12-18",
                     "content_hash": HASHES[n - 1]} for n in (1, 2, 3)]
            if self.missing_fetch:
                rows.pop()
        elif "FROM mf.dataset_summary" in query:
            rows = [{"dataset_version": self.version}]
        else:
            raise AssertionError(query)
        return type("Rows", (), {"fetchall": lambda self: rows,
                                  "fetchone": lambda self: rows[0] if rows else None})()


def read(conn):
    return postcommit_readback(conn, ROWS, [1, 2, 3], HASHES,
                               start=DAY, end=DAY, prior_version=148)


def test_postcommit_exact_witness():
    got = read(FakeConn())
    assert got["committed_rows"] == 1
    assert got["dataset_version"] == 149
    assert len(got["committed_key_value_sha256"]) == 64
    assert got["source_fetch_ids"] == [1, 2, 3]


@pytest.mark.parametrize("kwargs,reason", [
    ({"nav": "11.0000"}, "value or provenance"),
    ({"source": "AMFI"}, "value or provenance"),
    ({"missing_key": True}, "incomplete"),
    ({"missing_fetch": True}, "source records incomplete"),
    ({"version": 148}, "version differs"),
    ({"version": 150}, "version differs"),
])
def test_postcommit_fails_closed(kwargs, reason):
    with pytest.raises(RuntimeError, match=reason):
        read(FakeConn(**kwargs))
