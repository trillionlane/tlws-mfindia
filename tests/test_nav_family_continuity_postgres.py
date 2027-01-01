from dataclasses import replace
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
import sys
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest

from mfdataindia.ingest.amfi_client import FetchResult
from mfdataindia.ingest.amfi_navall import ParseReport
from mfdataindia.jobs import nav_continuity as nav
from mfdataindia.load.amfi_to_store import load_parsed_amfi
from mfdataindia.load.family_continuity import normalize_issuers, read_dispositions
from mfdataindia.load.fund_family import build_fund_family
from mfdataindia.store.postgres import PostgresStore
from test_nav_family_continuity import DAY, scheme, sundaram_idcw, zerodha

pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from refresh_daily import integrity_manifest, validate_dataset_summary  # noqa: E402


@pytest.fixture
def nav_store(pg_dsn):
    if not pg_dsn:
        pytest.skip("MF_TEST_DSN not set")
    name = "nav_continuity_test_" + uuid4().hex[:12]
    database = sql.Identifier(name)
    with psycopg.connect(pg_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(database))
        try:
            dsn = make_conninfo(pg_dsn, dbname=name)
            with PostgresStore(dsn, use_copy=False) as store:
                store.apply_migrations(ROOT / "sql")
                yield store
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(database))


def start(store, old_source):
    load_parsed_amfi(store, old_source, source_date=date(2026, 11, 4))
    build_fund_family(store)
    store.refresh_dataset_summary("native_test_baseline")
    store.apply_migrations(
        ROOT / "sql/optional",
        files=("046_fund_family_continuity.sql", "047_tag_input_publications.sql",
               "058_catalogue_dispositions.sql"),
    )


def fetch():
    return FetchResult("https://portal.amfiindia.com/spages/NAVAll.txt", 200, "", "a" * 64, 1,
                       datetime(2026, 11, 11, 15, tzinfo=timezone.utc), 0, "FIXTURE")


def publish_catalogue(store, schemes, *, source_hash="a" * 64):
    report = ParseReport(data_rows=len(schemes), distinct_amcs=1, distinct_categories=1)
    return nav.publish_catalogue(
        store, schemes, report, replace(fetch(), content_sha256=source_hash),
        as_of=DAY, feed_date=DAY, scope="FULL",
        integrity_manifest=integrity_manifest,
        validate_completeness=lambda *a, **kw: {"fixture": "composition only"},
        validate_summary=validate_dataset_summary,
    )


def family_links(conn):
    return conn.execute("""
        SELECT v.amfi_scheme_code, f.tlws_mf_id, f.slug, f.base_scheme_name, b.family_id,
               v.base_scheme_name AS variant_name
        FROM mf.fund_variants v JOIN mf.fund_family f USING(group_key)
        JOIN mf_identity.variant_families b USING(amfi_scheme_code)
        ORDER BY v.amfi_scheme_code
    """).fetchall()


def test_native_current_four_identity_transition_classes_preserve_catalogue(nav_store):
    """Publish documented changes without losing family links or committed NAV."""
    stable = scheme(1, "Stable Fund", "INFTEST00001")
    sundaram = replace(
        scheme(144836, "Sundaram Services Fund", "INF903JA1FB0",
               amc="Sundaram Mutual Fund", plan="DIRECT"), option="IDCW",
    )
    uti_first = scheme(
        154855, "UTI Nifty India New Age Consumption Index Fund", None,
        amc="UTI Mutual Fund", plan="DIRECT",
    )
    uti_monthly = replace(
        scheme(134026, "UTI Banking & PSU Debt Fund", "INF789FC1HE1",
               amc="UTI Mutual Fund", plan="DIRECT"), option="IDCW",
        isin_div_reinvestment="INF789FC1HF8",
    )
    absl = replace(
        scheme(151533, "Aditya Birla Sun Life CRISIL Liquid Overnight ETF",
               "INF209KB18T9", amc="Aditya Birla Sun Life Mutual Fund",
               plan="UNLABELLED"), is_etf=True, option="UNKNOWN",
    )
    old = [stable, sundaram, uti_first, uti_monthly, absl]
    store = nav_store
    start(store, [replace(row, nav_date=date(2026, 11, 4)) for row in old])
    conn = store.connect()
    before = {row["amfi_scheme_code"]: row for row in family_links(conn)}
    incoming = normalize_issuers([
        stable,
        replace(sundaram, isin_div_reinvestment="INF903JA1FC8"),
        replace(uti_first, isin_div_payout_or_growth="INF789F1AI09"),
        replace(uti_monthly, isin_div_payout_or_growth="INF789FC1HC5",
                isin_div_reinvestment="INF789FC1HD3"),
        replace(absl, scheme_name="Aditya Birla Sun Life CRISIL Liquid Overnight ETF-IDCW",
                option="IDCW"),
    ])
    assert nav.publish_prices(store, incoming, fetch(), as_of=DAY)["load"]["inserted"] == 1
    committed_nav = conn.execute(
        "SELECT * FROM mf.nav_history ORDER BY amfi_scheme_code, nav_date"
    ).fetchall()
    result = publish_catalogue(store, incoming)
    assert result["state"] == "CATALOGUE_PUBLISHED"
    assert result["renames"] == []
    after = {row["amfi_scheme_code"]: row for row in family_links(conn)}
    # The unlabelled ETF is intentionally excluded from family variants.
    assert after.keys() == before.keys() == {1, 144836, 154855, 134026}
    for code in before:
        assert after[code]["family_id"] == before[code]["family_id"]
        assert after[code]["tlws_mf_id"] == before[code]["tlws_mf_id"]
        assert after[code]["slug"] == before[code]["slug"]
    assert conn.execute(
        "SELECT * FROM mf.nav_history ORDER BY amfi_scheme_code, nav_date"
    ).fetchall() == committed_nav
    assert conn.execute("""
        SELECT amfi_scheme_code, option_type,
               isin_growth_or_div_payout, isin_div_reinvest
        FROM mf.funds WHERE amfi_scheme_code IN (144836, 154855, 134026, 151533)
        ORDER BY amfi_scheme_code
    """).fetchall() == [
        {"amfi_scheme_code": 134026, "option_type": "IDCW",
         "isin_growth_or_div_payout": "INF789FC1HC5",
         "isin_div_reinvest": "INF789FC1HD3"},
        {"amfi_scheme_code": 144836, "option_type": "IDCW",
         "isin_growth_or_div_payout": "INF903JA1FB0",
         "isin_div_reinvest": "INF903JA1FC8"},
        {"amfi_scheme_code": 151533, "option_type": "IDCW",
         "isin_growth_or_div_payout": "INF209KB18T9",
         "isin_div_reinvest": None},
        {"amfi_scheme_code": 154855, "option_type": "GROWTH",
         "isin_growth_or_div_payout": "INF789F1AI09",
         "isin_div_reinvest": None},
    ]
    assert nav.freshness(store)["catalogue_snapshot_date"] == DAY
    version = nav.freshness(store)["dataset_version"]
    assert publish_catalogue(store, incoming)["state"] == "CATALOGUE_UNCHANGED"
    assert nav.freshness(store)["dataset_version"] == version
    assert conn.execute("SELECT count(*) AS n FROM mf.source_snapshot_runs").fetchone()["n"] == 1

    # A change no documented transition names freezes its code alone. The rest
    # republishes as it was, and the held code's committed rows do not move.
    unauthorized = [replace(row, isin_div_reinvestment="INF903JA1ZZ9")
                    if row.amfi_scheme_code == "144836" else row for row in incoming]
    four = ("SELECT amfi_scheme_code, to_jsonb(f) AS row FROM mf.funds f "
            "WHERE amfi_scheme_code = ANY(%s) ORDER BY 1")
    codes = [144836, 154855, 134026, 151533]
    committed_rows = conn.execute(four, (codes,)).fetchall()
    identity_before = frozen_rows(conn, 144836)
    hold = publish_catalogue(store, unauthorized, source_hash="b" * 64)
    assert hold["state"] == "CATALOGUE_PUBLISHED_WITH_HOLDS"
    assert hold["holds"] == (("144836", "IDENTIFIERS_CHANGED"),)
    assert hold["frozen_codes"] == [144836]
    assert frozen_rows(conn, 144836) == identity_before
    assert conn.execute(four, (codes,)).fetchall() == committed_rows
    assert {row["amfi_scheme_code"]: row for row in family_links(conn)} == after
    assert nav.freshness(store)["dataset_version"] > version
    assert conn.execute(
        "SELECT * FROM mf.nav_history ORDER BY amfi_scheme_code, nav_date"
    ).fetchall() == committed_nav
    assert conn.execute("SELECT count(*) AS n FROM mf.source_snapshot_runs").fetchone()["n"] == 2


def test_native_all_25_rekeys_preserve_ids_slugs_tags_and_replay(nav_store):
    store = nav_store
    stable = scheme(1, "Stable Fund", "INFTEST00001")
    old = [replace(s, nav_date=date(2026, 11, 4))
           for s in [stable, *zerodha(True), *sundaram_idcw(with_reinvestment=False)]]
    start(store, old)
    conn = store.connect()
    before = family_links(conn)
    prior_nav = conn.execute("SELECT * FROM mf.nav_history WHERE nav_date < %s "
                             "ORDER BY amfi_scheme_code, nav_date", (DAY,)).fetchall()
    conn.execute("""
        INSERT INTO mf.fund_family_association_tags (tlws_mf_id,value,tag_type,source)
        VALUES (%s,'existing-link','scheme_alias','trillion-insights')
    """, (before[1]["tlws_mf_id"],))
    tags = conn.execute("SELECT * FROM mf.fund_family_association_tags").fetchall()
    source = normalize_issuers([stable, *zerodha(False), *sundaram_idcw(with_reinvestment=True)])
    assert nav.publish_prices(store, source, fetch(), as_of=DAY)["load"]["inserted"] == 2
    report = publish_catalogue(store, source)
    assert report["state"] == "CATALOGUE_PUBLISHED" and len(report["renames"]) == 25
    after = family_links(conn)
    assert len(after) == 28
    for original, current in zip(before, after):
        assert current["amfi_scheme_code"] == original["amfi_scheme_code"]
        assert current["tlws_mf_id"] == current["family_id"] == original["tlws_mf_id"]
        assert current["slug"] == original["slug"]
        if current["amfi_scheme_code"] not in {1, 154124, 154125}:
            assert current["base_scheme_name"].startswith("Zerodha CASE ")
            assert current["variant_name"] == current["base_scheme_name"]
    assert conn.execute("""
        SELECT amfi_scheme_code, isin_growth_or_div_payout, isin_div_reinvest
        FROM mf.funds WHERE amfi_scheme_code IN (154124, 154125) ORDER BY amfi_scheme_code
    """).fetchall() == [
        {"amfi_scheme_code": 154124, "isin_growth_or_div_payout": "INF903JA1MA8",
         "isin_div_reinvest": "INF903JA1MB6"},
        {"amfi_scheme_code": 154125, "isin_growth_or_div_payout": "INF903JA1MD2",
         "isin_div_reinvest": "INF903JA1ME0"},
    ]
    assert conn.execute("SELECT * FROM mf.fund_family_association_tags").fetchall() == tags
    assert conn.execute("SELECT * FROM mf.nav_history WHERE nav_date < %s "
                        "ORDER BY amfi_scheme_code, nav_date", (DAY,)).fetchall() == prior_nav
    assert integrity_manifest(store)["orphan_families"] == 0
    assert nav.freshness(store)["nav_last"] == nav.freshness(store)["catalogue_snapshot_date"] == DAY
    version = nav.freshness(store)["dataset_version"]
    assert nav.publish_prices(store, source, fetch(), as_of=DAY)["load"]["inserted"] == 0
    assert publish_catalogue(store, source)["state"] == "CATALOGUE_UNCHANGED"
    assert nav.freshness(store)["dataset_version"] == version
    assert conn.execute("SELECT count(*) AS n FROM mf_identity.family_renames").fetchone()["n"] == 25
    assert conn.execute("SELECT count(*) AS n FROM mf.source_snapshot_runs").fetchone()["n"] == 1
    assert conn.execute(
        "SELECT count(*) AS n FROM mf_identity.tag_input_publications"
    ).fetchone()["n"] == 1


def test_native_identity_hold_preserves_catalogue_and_publishes_unrelated_prices(nav_store):
    store = nav_store
    stable = scheme(1, "Stable Fund", "INFTEST00001")
    risky = scheme(2, "Risky Fund", "INFTEST00002")
    start(store, [replace(s, nav_date=date(2026, 11, 4)) for s in (stable, risky)])
    conn = store.connect()
    before = family_links(conn)
    source = [stable, replace(risky, scheme_name="Ambiguous Fund", isin_div_payout_or_growth="INFTEST00099")]
    assert nav.publish_prices(store, source, fetch(), as_of=DAY)["load"]["inserted"] == 1
    assert publish_catalogue(store, source)["state"] == "CATALOGUE_HELD"
    assert family_links(conn) == before
    assert nav.freshness(store)["nav_last"] == DAY
    assert nav.freshness(store)["catalogue_snapshot_date"] is None
    assert conn.execute("SELECT amfi_scheme_code FROM mf.nav_history WHERE nav_date=%s",
                        (DAY,)).fetchall() == [{"amfi_scheme_code": 1}]
    assert publish_catalogue(store, source)["state"] == "CATALOGUE_HELD"
    assert conn.execute("SELECT count(*) AS n FROM mf_identity.catalogue_holds").fetchone()["n"] == 1
    assert conn.execute(
        "SELECT count(*) AS n FROM mf_identity.tag_input_publications"
    ).fetchone()["n"] == 0


def test_native_backfill_selects_only_missing_keys(nav_store):
    store = nav_store
    start(store, [scheme(1, "Stable Fund", "INFTEST00001")])
    older = date(2026, 11, 5)
    prices = [(1, DAY, Decimal("100.55"), "AMFI_HISTORY", False),
              (1, older, Decimal("9.25"), "AMFI_HISTORY", False)]
    with store.transaction() as conn:
        rows = nav.missing_history_prices(conn, prices, from_date=older, to_date=DAY)
        assert rows == prices[1:]
        result = store.upsert_nav(iter(rows), ensure_partitions=False)
        assert result.inserted == 1 and result.updated == 0
        assert nav.missing_history_prices(conn, prices, from_date=older, to_date=DAY) == []
    assert store.connect().execute("SELECT nav FROM mf.nav_history WHERE nav_date=%s",
                                   (DAY,)).fetchone()["nav"] == Decimal("10.5000")


def test_native_rename_recomputes_invalidated_nav_derivations(nav_store):
    store = nav_store
    prior = scheme(1, "Old Regular Fund", "INFTEST00001")
    start(store, [replace(prior, nav_date=date(2026, 11, 4))])
    conn = store.connect()
    old_id = family_links(conn)[0]["family_id"]
    source = [replace(prior, scheme_name="Renamed Regular Fund")]
    assert nav.publish_prices(store, source, fetch(), as_of=DAY)["load"]["inserted"] == 1
    before = conn.execute("SELECT revision FROM mf.nav_source_revisions WHERE amfi_scheme_code=1").fetchone()
    assert publish_catalogue(store, source)["state"] == "CATALOGUE_PUBLISHED"
    revision = conn.execute("""
        SELECT r.revision, c.source_revision, c.as_of FROM mf.nav_source_revisions r
        JOIN mf.nav_calculations c USING(amfi_scheme_code)
        WHERE r.amfi_scheme_code=1
    """).fetchone()
    assert revision["revision"] > before["revision"]
    assert revision["revision"] == revision["source_revision"] and revision["as_of"] == DAY
    assert family_links(conn)[0]["family_id"] == old_id


DISPOSITION_INSERT = """
    INSERT INTO mf_identity.catalogue_dispositions
        (amfi_scheme_code, old_option, old_isin_payout, old_isin_reinvest,
         new_option, new_isin_payout, new_isin_reinvest,
         reason, evidence, approved_by, source_hash)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""


def shriram(before):
    """154728: committed with a bare REINVESTMENT label (UNKNOWN) and no payout ISIN."""
    return replace(
        scheme(154728, "Shriram Gold ETF Passive FOF-Regular Plan-IDCW",
               None if before else "INF680P01687", amc="Shriram Mutual Fund"),
        option="UNKNOWN" if before else "IDCW", isin_div_reinvestment="INF680P01703",
    )


def day_prices(conn):
    return conn.execute(
        "SELECT amfi_scheme_code FROM mf.nav_history WHERE nav_date = %s ORDER BY 1",
        (DAY,),
    ).fetchall()


def frozen_rows(conn, code):
    """Every committed row a code owns, for a code that has a variant row; presence alongside."""
    funds = conn.execute(
        "SELECT to_jsonb(f) - 'last_seen_in_source' AS payload, last_seen_in_source "
        "FROM mf.funds f WHERE amfi_scheme_code = %s", (code,)).fetchone()
    return {
        "funds": funds["payload"], "last_seen": funds["last_seen_in_source"],
        "variants": conn.execute(
            "SELECT to_jsonb(v) AS payload FROM mf.fund_variants v WHERE amfi_scheme_code = %s",
            (code,)).fetchone()["payload"],
        "binding": conn.execute(
            "SELECT to_jsonb(b) AS payload FROM mf_identity.variant_families b "
            "WHERE amfi_scheme_code = %s", (code,)).fetchone()["payload"],
    }


def identical_except_presence(before, after):
    return {key: after[key] for key in ("funds", "variants", "binding")} == {
        key: before[key] for key in ("funds", "variants", "binding")}


def test_native_recorded_disposition_releases_only_its_exact_hold_and_prices(nav_store):
    """A disposition is data: absent, a near miss or the wrong label still holds."""
    store = nav_store
    conn = store.connect()
    stable = scheme(1, "Stable Fund", "INFTEST00001")
    # Without the optional schema the reader is inert, not an error.
    assert read_dispositions(conn) == {}
    start(store, [replace(row, nav_date=date(2026, 11, 4)) for row in (stable, shriram(True))])
    assert read_dispositions(conn) == {}
    before = {row["amfi_scheme_code"]: row for row in family_links(conn)}
    source = [stable, shriram(False)]
    held = (("154728", "IDENTIFIERS_CHANGED"),)

    # While held, the code is frozen and unpriced: the catalogue publishes around
    # it, and the in-scope Regular code's prices stay withheld.
    assert nav.publish_prices(store, source, fetch(), as_of=DAY)["load"]["inserted"] == 1
    first = publish_catalogue(store, source, source_hash="a" * 64)
    assert first["state"] == "CATALOGUE_PUBLISHED_WITH_HOLDS" and first["holds"] == held
    assert first["frozen_codes"] == [154728]
    # The first publication records that the feed still lists the code; that is all.
    frozen = frozen_rows(conn, 154728)
    assert frozen["last_seen"] == DAY
    again = publish_catalogue(store, source, source_hash="b" * 64)
    assert again["holds"] == held and frozen_rows(conn, 154728) == frozen
    assert day_prices(conn) == [{"amfi_scheme_code": 1}]

    # The ISIN transition recorded against the wrong option label releases nothing.
    wrong_label = (154728, "IDCW", None, "INF680P01703", "IDCW", "INF680P01687", "INF680P01703")
    with store.transaction() as owner:
        owner.execute(DISPOSITION_INSERT, (*wrong_label, "fixture", "fixture", "fixture", "c" * 64))
    assert nav.publish_prices(store, source, fetch(), as_of=DAY)["load"]["inserted"] == 0
    still_held = publish_catalogue(store, source, source_hash="d" * 64)
    assert still_held["state"] == "CATALOGUE_PUBLISHED_WITH_HOLDS" and still_held["holds"] == held
    assert frozen_rows(conn, 154728) == frozen
    assert {row["amfi_scheme_code"]: row for row in family_links(conn)} == before
    assert day_prices(conn) == [{"amfi_scheme_code": 1}]

    exact = (154728, "UNKNOWN", None, "INF680P01703", "IDCW", "INF680P01687", "INF680P01703")
    with store.transaction() as owner:
        owner.execute(DISPOSITION_INSERT, (
            *exact, "AMFI filled the empty payout slot", "AMFI NAVAll.txt 29 Dec 2026",
            "owner", "e" * 64))
    isins = ((None, "INF680P01703"), ("INF680P01687", "INF680P01703"))
    assert read_dispositions(conn) == {
        154728: {("IDCW", "IDCW", *isins), ("UNKNOWN", "IDCW", *isins)}}
    # The exact record lets the Regular code's verified prices flow first ...
    assert nav.publish_prices(store, source, fetch(), as_of=DAY)["load"]["inserted"] == 1
    assert [row["amfi_scheme_code"] for row in day_prices(conn)] == [1, 154728]
    # ... and then the catalogue, keeping the stable family identity.
    published = publish_catalogue(store, source, source_hash="f" * 64)
    assert published["state"] == "CATALOGUE_PUBLISHED" and published["renames"] == []
    after = {row["amfi_scheme_code"]: row for row in family_links(conn)}
    assert after.keys() == before.keys() == {1, 154728}
    for code in before:
        assert after[code]["tlws_mf_id"] == before[code]["tlws_mf_id"]
        assert after[code]["family_id"] == before[code]["family_id"]
        assert after[code]["slug"] == before[code]["slug"]
    assert conn.execute("""
        SELECT option_type, isin_growth_or_div_payout, isin_div_reinvest
        FROM mf.funds WHERE amfi_scheme_code = 154728
    """).fetchone() == {"option_type": "IDCW", "isin_growth_or_div_payout": "INF680P01687",
                        "isin_div_reinvest": "INF680P01703"}
    notes = conn.execute("""
        SELECT notes FROM mf.source_metadata WHERE entity_kind = 'LATEST_NAV'
        ORDER BY fetch_id DESC LIMIT 1
    """).fetchone()["notes"]
    assert notes["dispositions_applied"] == [154728] and notes["family_renames"] == 0
    assert publish_catalogue(store, source, source_hash="f" * 64)["state"] == "CATALOGUE_UNCHANGED"

    # The release never widens: a further change to the same code freezes it again.
    replaced = [stable, replace(shriram(False), isin_div_payout_or_growth="INF680P01699")]
    held_again = publish_catalogue(store, replaced, source_hash="9" * 64)
    assert held_again["state"] == "CATALOGUE_PUBLISHED_WITH_HOLDS" and held_again["holds"] == held
    assert nav.publish_prices(store, replaced, fetch(), as_of=DAY)["load"]["inserted"] == 0

    # NULL is a key value: the same transition cannot be recorded twice, and a
    # transition that changes nothing cannot be recorded at all.
    with pytest.raises(psycopg.errors.UniqueViolation), store.transaction() as owner:
        owner.execute(DISPOSITION_INSERT, (*exact, "again", "fixture", "fixture", "8" * 64))
    with pytest.raises(psycopg.errors.CheckViolation), store.transaction() as owner:
        owner.execute(DISPOSITION_INSERT, (
            154728, "IDCW", None, "INF680P01687", "IDCW", None, "INF680P01687",
            "no-op", "fixture", "fixture", "8" * 64))
    assert len(read_dispositions(conn)[154728]) == 2
