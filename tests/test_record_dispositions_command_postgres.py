"""The operator command's own insert path against real psycopg: a cursor, never the connection.

Native. ``refresh_daily_v2.record_dispositions`` end to end, with only the live feed and the
owner identity bound to the fixture database. Every write below is the command's; there is no
hand-written INSERT. The unit tests could not catch the bug this guards, because their fake
connection offered an ``executemany`` that psycopg's does not.
"""
from dataclasses import replace
from datetime import date
import importlib
import json
from pathlib import Path

import psycopg
import pytest
from psycopg.rows import dict_row

from mfdataindia.load import family_continuity as family
from test_nav_family_continuity import scheme
from test_nav_family_continuity_postgres import fetch, nav_store as nav_store  # noqa: F401
from test_nav_family_continuity_postgres import shriram, start

pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[1]
YESTERDAY = date(2026, 11, 4)
TEXT = {"reason": "AMFI filled the empty payout slot", "evidence": "AMFI NAVAll.txt 29 Dec 2026",
        "approved_by": "owner"}
#: 154728's exact transition: committed with a bare REINVESTMENT label and no payout ISIN.
RELEASE_154728 = {"amfi_scheme_code": 154728, "old_option": "UNKNOWN",
                  "old_isins": [None, "INF680P01703"], "new_option": "IDCW",
                  "new_isins": ["INF680P01687", "INF680P01703"], **TEXT}


def rows(conn):
    return conn.execute(
        "SELECT amfi_scheme_code, old_option, old_isin_payout, old_isin_reinvest, new_option, "
        "new_isin_payout, new_isin_reinvest, reason, evidence, approved_by, source_hash "
        "FROM mf_identity.catalogue_dispositions ORDER BY amfi_scheme_code").fetchall()


@pytest.fixture
def command(monkeypatch, nav_store):
    """refresh_daily_v2, with OWNER bound to the fixture database's real identity.

    The fixture database is owned by the test role, not mfdata_admin. Binding OWNER to what
    the connection actually reports keeps require_owner's own query in the path.
    """
    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    module = importlib.import_module("refresh_daily_v2")
    # A bare connection yields tuple rows; name the columns, as require_owner's own query does.
    with psycopg.connect(nav_store.dsn, row_factory=dict_row) as owner:
        identity = owner.execute(
            "SELECT current_database() AS database, current_user AS principal").fetchone()
    monkeypatch.setattr(module, "OWNER", dict(identity))
    return module


def serve(module, monkeypatch, feed):
    """The command's live feed, as the fixture's schemes."""
    monkeypatch.setattr(module, "live_feed", lambda: (fetch(), family.normalize_issuers(feed)))


def test_native_record_dispositions_command_inserts_through_a_cursor_and_refuses_a_repeat(
        nav_store, command, monkeypatch):
    store = nav_store
    stable = scheme(1, "Stable Fund", "INFTEST00001")
    start(store, [replace(row, nav_date=YESTERDAY) for row in (stable, shriram(True))])
    feed = [stable, shriram(False)]
    serve(command, monkeypatch, feed)
    conn = store.connect()
    # Before: one current, releasable hold, and no disposition for it.
    holds, _ = command.hold_view(conn, family.normalize_issuers(feed))
    assert [(h["code"], h["releasable"], h["disposition_exists"]) for h in holds] == [
        (154728, True, False)]

    result = command.record_dispositions(store.dsn, json.dumps([RELEASE_154728]), inline=True)

    assert result == {"recorded": [{"amfi_scheme_code": 154728, "old_option": "UNKNOWN",
                                    "new_option": "IDCW", "old_isins": [None, "INF680P01703"],
                                    "new_isins": ["INF680P01687", "INF680P01703"]}],
                      "source_hash": "a" * 64}
    # The row carries every recorded field, and the feed hash the command saw.
    assert rows(conn) == [{
        "amfi_scheme_code": 154728, "old_option": "UNKNOWN", "old_isin_payout": None,
        "old_isin_reinvest": "INF680P01703", "new_option": "IDCW",
        "new_isin_payout": "INF680P01687", "new_isin_reinvest": "INF680P01703",
        "reason": TEXT["reason"], "evidence": TEXT["evidence"], "approved_by": "owner",
        "source_hash": "a" * 64}]
    assert family.read_dispositions(conn) == {
        154728: {("UNKNOWN", "IDCW", (None, "INF680P01703"), ("INF680P01687", "INF680P01703"))}}

    # The same document again is refused, and nothing is added.
    with pytest.raises(command.Rejected,
                       match="code 154728: this transition already has a disposition"):
        command.record_dispositions(store.dsn, json.dumps([RELEASE_154728]), inline=True)
    assert len(rows(conn)) == 1


def test_native_record_dispositions_command_writes_nothing_when_one_row_cannot_be_released(
        nav_store, command, monkeypatch):
    store = nav_store
    stable = scheme(1, "Stable Fund", "INFTEST00001")
    # 3 is committed REGULAR with an unknown option; the feed makes it DIRECT, a plan change.
    flipped = replace(scheme(3, "Plan Flip Fund", None), option="UNKNOWN",
                      isin_div_reinvestment="INFTEST00003")
    start(store, [replace(row, nav_date=YESTERDAY) for row in (stable, shriram(True), flipped)])
    feed = [stable, shriram(False),
            replace(scheme(3, "Plan Flip Fund", "INFTEST00013", plan="DIRECT"), option="IDCW",
                    isin_div_reinvestment="INFTEST00003")]
    serve(command, monkeypatch, feed)
    conn = store.connect()
    holds, _ = command.hold_view(conn, family.normalize_issuers(feed))
    assert sorted((h["code"], h["releasable"]) for h in holds) == [(3, False), (154728, True)]

    unreleasable = {"amfi_scheme_code": 3, "old_option": "UNKNOWN",
                    "old_isins": [None, "INFTEST00003"], "new_option": "IDCW",
                    "new_isins": ["INFTEST00013", "INFTEST00003"], **TEXT}
    # The releasable row comes first. The command validates the whole document before it
    # writes any of it, so neither row is written.
    with pytest.raises(command.Rejected, match="code 3: issuer or plan changed as well"):
        command.record_dispositions(store.dsn, json.dumps([RELEASE_154728, unreleasable]),
                                    inline=True)
    assert rows(conn) == []
