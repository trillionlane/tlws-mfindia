"""Scratch PostgreSQL query-shape replay for the bounded selector."""
from datetime import date
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
import sys
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from recover_nav_gap import reviewed_missing  # noqa: E402

pytestmark = pytest.mark.postgres
DAY = date(2026, 12, 18)


@pytest.fixture
def scratch(pg_dsn):
    if not pg_dsn:
        pytest.skip("MF_TEST_DSN not set")
    name = "nav_gap_guard_" + uuid4().hex[:12]
    ident = sql.Identifier(name)
    with psycopg.connect(pg_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(ident))
        try:
            dsn = make_conninfo(pg_dsn, dbname=name)
            with psycopg.connect(dsn, row_factory=dict_row) as conn:
                conn.execute("CREATE SCHEMA mf")
                conn.execute("""CREATE TABLE mf.funds (
                    amfi_scheme_code integer PRIMARY KEY, plan_type text, plan_source text,
                    in_scope boolean, is_active boolean, is_defunct boolean,
                    first_seen_in_source date, last_seen_in_source date)""")
                conn.execute("CREATE TABLE mf.fund_variants (amfi_scheme_code integer PRIMARY KEY, group_key text)")
                conn.execute("CREATE TABLE mf.fund_family (group_key text PRIMARY KEY, tlws_mf_id text)")
                conn.execute("""CREATE TABLE mf.nav_history (
                    amfi_scheme_code integer, nav_date date, nav numeric(18,4),
                    PRIMARY KEY(amfi_scheme_code,nav_date))""")
                conn.execute("""INSERT INTO mf.funds VALUES
                    (1001,'REGULAR','COLUMN',true,true,false,'2026-01-01','2026-12-20')""")
                conn.execute("INSERT INTO mf.fund_variants VALUES (1001,'family')")
                conn.execute("INSERT INTO mf.fund_family VALUES ('family','stable-family')")
                conn.commit()
                yield conn
        finally:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(ident))


def batches():
    row = SimpleNamespace(amfi_scheme_code="1001", nav_date=DAY, nav=Decimal("10.0000"),
                          plan_type="REGULAR", plan_source="COLUMN", is_defunct=False)
    return [(1, SimpleNamespace(content_sha256="a" * 64), [row],
             [(1001, DAY, Decimal("10.0000"), "AMFI_HISTORY", False)])]


def test_scratch_insert_only_selector_and_lifecycle(scratch):
    rows, digest, holds, hold_sha, skipped = reviewed_missing(scratch, batches(), start=DAY, end=DAY)
    assert len(rows) == 1 and len(digest) == 64 and not holds and not skipped
    assert len(hold_sha) == 64
    scratch.execute("INSERT INTO mf.nav_history VALUES (1001,%s,10.0000)", (DAY,))
    rows, _, holds, _, skipped = reviewed_missing(scratch, batches(), start=DAY, end=DAY)
    assert rows == [] and not holds and not skipped
    scratch.execute("UPDATE mf.nav_history SET nav=11.0000 WHERE amfi_scheme_code=1001")
    with pytest.raises(RuntimeError, match="existing NAV differs"):
        reviewed_missing(scratch, batches(), start=DAY, end=DAY)
    scratch.execute("DELETE FROM mf.nav_history")
    scratch.execute("UPDATE mf.funds SET last_seen_in_source='2026-11-18' WHERE amfi_scheme_code=1001")
    rows, _, holds, hold_sha, skipped = reviewed_missing(scratch, batches(), start=DAY, end=DAY)
    assert rows == [] and holds == {"CURRENT_IDENTITY_OR_LIFECYCLE": 1}
    assert len(hold_sha) == 64 and not skipped
