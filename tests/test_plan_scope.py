"""Plan-scope tests: the served universe is Regular, never Direct.

Safe to run against a populated database: the synthetic scheme group (9002xx
AMFI codes, AMC 900002) is inserted inside a single transaction that is always
rolled back. If any synthetic identifier already exists the fixture fails loudly
instead of touching real rows. Skipped unless ``MF_TEST_DSN`` is set.

``mf.funds.in_scope`` is a STORED generated column that already excludes Direct,
so most tests deliberately pass ``in_scope=False`` (or use the sibling
navigation list, which never applies ``in_scope``). That is what proves the plan
predicate does real work on its own instead of riding along with curation.

The stronger requirement is that the default scope *equals* the curation rule,
not merely that it excludes Direct. An UNLABELLED row is served only when the
plan was inferred from the scheme name on the legacy feed (``plan_source =
'NAME'``) and the scheme is not an ETF; ``COLUMN_BLANK`` / ``COLUMN_UNRECOGNISED``
rows are plan-*unknown*, and testing ``plan_type`` alone admitted 5,705 of them
on the live feed. :func:`test_regular_scope_admits_exactly_what_curation_admits`
evaluates the emitted predicate against the generated column so the two cannot
drift apart.

Also safe on an untouched database: the fixture migrates when ``mf.funds`` does
not exist yet — CI's Postgres service starts empty and this file is collected
*before* ``test_postgres_integration.py``, so it cannot inherit a schema from it
— and the one test that only means something against real data reports a skip
rather than passing vacuously on an empty one.
"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi import HTTPException

from mfdataindia.api import fund_roster, queries

pytestmark = pytest.mark.postgres

_TEST_AMC_ID = 900002
_TEST_CODES = tuple(range(900200, 900211))
_CAT = "Debt Scheme - Liquid Fund"
_GROUP = "PLANSCOPE-G1"
_NAME = "Plan Scope Test Fund"
# A valid 12-char ISIN that no query here matches. Its only job is to make
# isin_primary non-NULL on ONE row so the NULLS FIRST regression is observable.
_ISIN = "PS0TEST0000A"


def _insert_fixture(cur) -> None:
    """Insert one synthetic variant group spanning every plan label."""
    cur.execute(
        """
        INSERT INTO mf.amcs (amc_id, amfi_amc_name, normalised_name)
        OVERRIDING SYSTEM VALUE
        VALUES (%s, 'Plan Scope Test AMC', 'plan scope test amc')
        """,
        (_TEST_AMC_ID,),
    )
    # (code, plan, option, periodicity, plan_source, is_etf, isin)
    # in_scope is GENERATED, and the plan scope must reproduce it exactly:
    #   REGULAR                                   -> served
    #   UNLABELLED + NAME + not ETF (legacy feed) -> served (plan inferred)
    #   UNLABELLED + COLUMN_BLANK                 -> NOT served (plan unknown)
    #   UNLABELLED + COLUMN_UNRECOGNISED          -> NOT served (plan unknown)
    #   UNLABELLED + NAME + ETF                   -> NOT served (excluded by rule)
    #   DIRECT / RETAIL                           -> NOT served
    funds = [
        (900200, "REGULAR", "GROWTH", None, "COLUMN", False, _ISIN),
        (900201, "REGULAR", "IDCW", "QUARTERLY", "COLUMN", False, None),
        (900202, "DIRECT", "GROWTH", None, "COLUMN", False, None),
        (900203, "DIRECT", "IDCW", "QUARTERLY", "COLUMN", False, None),
        (900204, "UNLABELLED", "GROWTH", None, "NAME", False, None),
        (900205, "UNLABELLED", "GROWTH", None, "COLUMN_BLANK", False, None),
        (900206, "RETAIL", "GROWTH", None, "COLUMN", False, None),
        (900207, "REGULAR", "GROWTH", None, "COLUMN", False, None),
        (900208, "UNLABELLED", "GROWTH", None, "NAME", True, None),
        (900209, "UNLABELLED", "GROWTH", None, "COLUMN_UNRECOGNISED", False, None),
        # A REGULAR ETF stays served: the ETF carve-out belongs to the UNLABELLED
        # branch only, so over-correcting the predicate would be its own bug.
        (900210, "REGULAR", "GROWTH", None, "COLUMN", True, None),
    ]
    for index, (code, plan, option, period, plan_source, is_etf, isin) in enumerate(funds):
        # Names sort A..K, so both the code tie-break and the NULLS FIRST probe
        # are predictable from the name alone.
        name = f"{_NAME} {chr(ord('A') + index)}"
        cur.execute(
            """
            INSERT INTO mf.funds
                (amfi_scheme_code, scheme_name, scheme_name_norm, amc_id, scheme_type,
                 scheme_category, plan_type, option_type, periodicity, plan_source,
                 is_etf, isin_growth_or_div_payout)
            VALUES (%s, %s, %s, %s, 'OPEN_ENDED', %s, %s, %s, %s, %s, %s, %s)
            """,
            (code, name, name.upper(), _TEST_AMC_ID, _CAT, plan, option,
             period, plan_source, is_etf, isin),
        )
        cur.execute(
            "INSERT INTO mf.fund_variants (amfi_scheme_code, group_key, base_scheme_name)"
            " VALUES (%s, %s, %s)",
            (code, _GROUP, _NAME),
        )


def _insert_nav(cur, *, ref: date) -> None:
    """Give two in-scope variants a mover-visible window: +10% and +20%.

    Dates are anchored to the database's own latest NAV date so the synthetic
    rows land inside the default 1-month window without moving the reference.
    """
    for code, first, last in ((900200, 100.0, 110.0), (900204, 100.0, 120.0)):
        cur.execute(
            "INSERT INTO mf.nav_history (amfi_scheme_code, nav_date, nav)"
            " VALUES (%s, %s, %s)",
            (code, ref - timedelta(days=8), first),
        )
        cur.execute(
            "INSERT INTO mf.nav_history (amfi_scheme_code, nav_date, nav)"
            " VALUES (%s, %s, %s)",
            (code, ref, last),
        )


def _plans(rows) -> set[str]:
    return {r["plan_type"] for r in rows}


def _ensure_schema(pg_dsn: str, repo_root: str) -> None:
    """Migrate a never-bootstrapped database; leave any other database alone.

    No suite autouse fixture creates the schema: each DSN file brings it up
    itself, and collection order decides who arrives first. This file sorts
    *before* ``test_postgres_integration.py``, so CI's empty service database
    still has no ``mf`` schema when these tests start.

    The probe is deliberately ``mf.funds``: a database that already has it is
    either populated (a local dev snapshot) or already migrated (CI), and
    ``apply_migrations`` must not be replayed into either — it is checksum
    verified and fails closed on a restored schema without a ledger.
    """
    psycopg = pytest.importorskip("psycopg")
    conn = psycopg.connect(pg_dsn, autocommit=True)
    try:
        missing = conn.execute(
            "SELECT to_regclass('mf.funds') IS NULL AS missing"
        ).fetchone()[0]
    finally:
        conn.close()
    if missing:
        from mfdataindia.store.postgres import PostgresStore

        with PostgresStore(pg_dsn) as store:
            store.apply_migrations(Path(repo_root) / "sql")


@pytest.fixture
def scope_db(pg_dsn, repo_root):
    """Rolled-back transaction holding the synthetic plan-scope group."""
    if not pg_dsn:
        pytest.skip("MF_TEST_DSN not set")
    _ensure_schema(pg_dsn, repo_root)
    psycopg = pytest.importorskip("psycopg")
    from psycopg.rows import dict_row

    conn = psycopg.connect(pg_dsn, row_factory=dict_row, autocommit=False)
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT amfi_scheme_code FROM mf.funds "
            "WHERE amfi_scheme_code = ANY(%s::int[])",
            (list(_TEST_CODES),),
        )
        preexisting = [r["amfi_scheme_code"] for r in cur.fetchall()]
        cur.execute("SELECT amc_id FROM mf.amcs WHERE amc_id = %s", (_TEST_AMC_ID,))
        amc_preexisting = [r["amc_id"] for r in cur.fetchall()]
        if preexisting or amc_preexisting:
            conn.rollback()
            pytest.fail(
                "synthetic identifiers already exist "
                f"(funds: {preexisting}, amcs: {amc_preexisting}); "
                "refusing to run against a database containing these codes"
            )
        _insert_fixture(cur)
        yield conn
    finally:
        conn.rollback()
        conn.close()


def test_fund_roster_pages_cover_live_regular_options_and_detect_drift(scope_db):
    scope_db.execute("UPDATE mf.funds SET is_defunct = true WHERE amfi_scheme_code = 900207")
    scope_db.execute("UPDATE mf.funds SET option_type = 'UNKNOWN' WHERE amfi_scheme_code = 900210")
    query = fund_roster.FundRosterQuery(scope="regular", amc="Plan Scope Test AMC", limit=2)

    first = fund_roster.read_page(scope_db, query)
    assert first["total"] == 4
    assert [row["amfi_scheme_code"] for row in first["items"]] == [900200, 900201]
    assert first["next_after_code"] == 900201
    continuation = query.model_copy(update={
        "after_code": first["next_after_code"], "expected_revision": first["catalogue_revision"],
    })

    # A change to a Direct variant must not invalidate a Regular scan.
    scope_db.execute("UPDATE mf.funds SET scheme_name = 'Direct changed' WHERE amfi_scheme_code = 900202")
    second = fund_roster.read_page(scope_db, continuation)
    assert second["total"] == 4
    assert second["catalogue_revision"] == first["catalogue_revision"]
    assert [row["amfi_scheme_code"] for row in second["items"]] == [900204, 900210]
    assert second["items"][0]["plan_type"] == "UNLABELLED"
    assert second["next_after_code"] is None
    assert {row["option_type"] for row in first["items"] + second["items"]} == {
        "GROWTH", "IDCW", "UNKNOWN",
    }

    scope_db.execute("UPDATE mf.funds SET scheme_name = 'Regular changed' WHERE amfi_scheme_code = 900200")
    with pytest.raises(HTTPException) as changed:
        fund_roster.read_page(scope_db, continuation)
    assert changed.value.status_code == 409
    with pytest.raises(HTTPException) as absent:
        fund_roster.read_page(scope_db, query.model_copy(update={"amc": "Missing AMC"}))
    assert absent.value.status_code == 404


@pytest.fixture
def scope_db_with_nav(scope_db):
    """The same transaction plus NAV rows for the movers tests.

    ``movers`` anchors its window on the database's own ``max(nav_date)``, so a
    freshly migrated CI database — which has no NAV history at all — supplies
    today instead and the synthetic rows become the reference themselves. The
    window stays relative either way, so the same assertions hold on an empty
    and on a populated database.
    """
    cur = scope_db.cursor()
    cur.execute("SELECT max(nav_date) AS mx FROM mf.nav_history")
    ref = cur.fetchone()["mx"] or date.today()
    _insert_nav(cur, ref=ref)
    from conftest import certify_comparison_fixture

    certify_comparison_fixture(scope_db)
    return scope_db


# -- list surfaces ------------------------------------------------------------

#: The synthetic group, split by the authoritative rule. Kept as data so every
#: surface is asserted against the same expectation.
_SERVED = {900200, 900201, 900204, 900207, 900210}
_NOT_SERVED = {
    900202: "Direct",
    900203: "Direct",
    900206: "Retail",
    900205: "UNLABELLED + COLUMN_BLANK (the feed has a Plan column and left it empty)",
    900209: "UNLABELLED + COLUMN_UNRECOGNISED (plan cell we cannot classify)",
    900208: "UNLABELLED + NAME but an ETF (excluded by the rule itself)",
}


def test_default_scope_never_lists_direct(scope_db):
    # in_scope=False on purpose: the plan predicate must do this on its own.
    res = queries.list_funds(scope_db, q=_NAME, in_scope=False, per_page=50)
    assert _plans(res["results"]) == {"REGULAR", "UNLABELLED"}
    codes = {r["amfi_scheme_code"] for r in res["results"]}
    assert 900202 not in codes and 900203 not in codes and 900206 not in codes


@pytest.mark.parametrize("in_scope", [True, False])
def test_listing_serves_exactly_the_regular_and_name_inferred_rows(scope_db, in_scope):
    # Review [P1] repro, both ways: a plan-unknown UNLABELLED row (900205) used
    # to appear here because the scope tested plan_type alone. in_scope=False is
    # the case that matters most — it is where this PR deliberately bypasses
    # curation, so only the plan predicate stands between a partner and 5,705
    # rows whose plan nobody knows.
    codes = {r["amfi_scheme_code"] for r in
             queries.list_funds(scope_db, q=_NAME, in_scope=in_scope, per_page=50)["results"]}
    assert codes == _SERVED
    assert not (codes & set(_NOT_SERVED))


def test_all_scope_admits_direct_and_retail(scope_db):
    res = queries.list_funds(scope_db, q=_NAME, in_scope=False, per_page=50,
                             plan="all")
    assert "DIRECT" in _plans(res["results"])
    assert "RETAIL" in _plans(res["results"])


def test_direct_scope_is_explicitly_narrow(scope_db):
    res = queries.list_funds(scope_db, q=_NAME, in_scope=False, per_page=50,
                             plan="direct")
    assert _plans(res["results"]) == {"DIRECT"}


def test_name_inferred_rows_are_served_but_plan_unknown_ones_are_not(scope_db):
    # The UNLABELLED branch is deliberately narrow: NAME is the legacy feed with
    # no Plan column at all, where an unlabelled name means "written without the
    # word Regular". COLUMN_BLANK / COLUMN_UNRECOGNISED mean the plan is unknown
    # and must never be assumed Regular. An UNLABELLED ETF is out by the rule,
    # while a REGULAR ETF stays in — the ETF carve-out belongs to UNLABELLED only.
    codes = {r["amfi_scheme_code"]
             for r in queries.list_funds(scope_db, q=_NAME, per_page=50)["results"]}
    assert 900204 in codes       # name-inferred Regular: served
    assert 900210 in codes       # Regular ETF: served (rule excludes unlabelled ETFs only)
    assert 900205 not in codes   # plan unknown (blank Plan column)
    assert 900209 not in codes   # plan unknown (unrecognised Plan cell)
    assert 900208 not in codes   # unlabelled ETF


def test_family_view_is_regular_represented(scope_db):
    res = queries.list_fund_families(scope_db, q=_NAME, per_page=50)
    # One family (shared group_key, AMC, type and category), represented by the
    # Regular Growth variant and counted from the five served variants
    # (900200, 900201, 900204, 900207, 900210) — never the Direct, Retail or
    # plan-unknown ones.
    assert res["total"] == 1
    row = res["results"][0]
    assert row["amfi_scheme_code"] == 900200
    assert row["plan_type"] == "REGULAR"
    assert row["variant_count"] == len(_SERVED)


def test_family_widening_plan_does_not_bypass_curation(scope_db):
    # plan='all' must not smuggle Direct rows past in_scope.
    default = queries.list_fund_families(scope_db, q=_NAME, per_page=50)
    widened = queries.list_fund_families(scope_db, q=_NAME, per_page=50, plan="all")
    assert widened["total"] == default["total"]
    assert widened["results"][0]["variant_count"] == default["results"][0]["variant_count"]


@pytest.fixture
def paged_scope_db(scope_db_with_nav):
    conn = scope_db_with_nav
    conn.execute("UPDATE mf.fund_variants SET group_key='PLANSCOPE-G2' WHERE amfi_scheme_code IN (900207,900210)")
    for code, aum, expense, returns in ((900200, 1, 2, 4), (900207, 100, .5, 20), (900210, 10000, .01, 100)):
        conn.execute("INSERT INTO mf.fund_facts(amfi_scheme_code,aum,expense_ratio,return_5year,source) VALUES (%s,%s,%s,%s,'MANUAL')", (code, aum, expense, returns))
    ref = conn.execute("SELECT max(nav_date) AS d FROM mf.nav_history").fetchone()["d"]
    for code, value in ((900207, 50), (900210, 1000)):
        conn.execute("INSERT INTO mf.nav_history(amfi_scheme_code,nav_date,nav) VALUES (%s,%s,%s)", (code, ref, value))
    # The API correctly ignores unversioned raw published returns. Supply real
    # synthetic histories and use the existing deterministic publication path,
    # rather than teaching this fixture to bypass current-calculation policy.
    for code, value in ((900200, 100), (900207, 25), (900210, 100)):
        conn.execute("INSERT INTO mf.nav_history(amfi_scheme_code,nav_date,nav) VALUES (%s,%s,%s)", (code, ref-timedelta(days=2000), value))
    from mfdataindia.jobs.nav_calculations import recompute
    recompute(conn, [900200,900207,900210])
    return conn


@pytest.mark.parametrize("sort,first", [("name",900200),("unknown",900200),("nav",900200),("aum",900207),("expense",900207),("return_5y",900207)])
def test_family_paging_keeps_global_sort_and_representative_facts(paged_scope_db, sort, first):
    page = queries.list_fund_families(paged_scope_db, q=_NAME, sort=sort, per_page=1)
    assert page["total"] == 2
    row = page["results"][0]
    assert row["amfi_scheme_code"] == first
    assert row["aum"] == (1.0 if first == 900200 else 100.0)
    assert row["variant_count"] == (3 if first == 900200 else 2)
    next_page = queries.list_fund_families(paged_scope_db, q=_NAME, sort=sort, per_page=1, page=2)
    assert next_page["total"] == 2
    assert next_page["results"][0]["amfi_scheme_code"] == ({900200,900207}-{first}).pop()
    assert queries.list_fund_families(paged_scope_db, q=_NAME, sort=sort, per_page=1, page=3)["results"] == []


def test_fund_paging_keeps_null_facts_and_global_fact_order(paged_scope_db):
    page = queries.list_funds(paged_scope_db, q=_NAME, per_page=2, page=2)
    assert page["total"] == 5
    assert [r["amfi_scheme_code"] for r in page["results"]] == [900204,900207]
    assert page["results"][0]["aum"] is None
    assert page["results"][1]["aum"] == 100.0
    largest = queries.list_funds(paged_scope_db, q=_NAME, sort="aum", per_page=1)
    assert largest["results"][0]["amfi_scheme_code"] == 900210
    assert largest["results"][0]["aum"] == 10000.0


def test_family_identity_filters_still_apply_before_representative_choice(paged_scope_db):
    page = queries.list_fund_families(paged_scope_db, q=_NAME, option="IDCW", per_page=1)
    assert page["total"] == 1
    assert page["results"][0]["amfi_scheme_code"] == 900201
    assert page["results"][0]["variant_count"] == 1
    assert page["results"][0]["aum"] is None


# -- sibling navigation -------------------------------------------------------

def test_siblings_exclude_direct_by_default(scope_db):
    d = queries.fund_detail(scope_db, 900200)
    assert d is not None
    assert _plans(d["siblings"]) == {"REGULAR", "UNLABELLED"}
    codes = {s["amfi_scheme_code"] for s in d["siblings"]}
    assert 900202 not in codes and 900203 not in codes


def test_sibling_navigation_never_offers_a_plan_unknown_variant(scope_db):
    # Review [P1] repro #2: sibling navigation applies neither in_scope nor the
    # old plan_type-only shortcut's blind spot — 900205 (UNLABELLED +
    # COLUMN_BLANK) used to appear here as a "sibling plan" a partner could
    # click, with no idea whether it is Regular or Direct.
    codes = {s["amfi_scheme_code"] for s in queries.fund_detail(scope_db, 900200)["siblings"]}
    assert codes == _SERVED
    for code, why in _NOT_SERVED.items():
        assert code not in codes, f"sibling list offered {code}: {why}"


def test_siblings_include_direct_only_when_asked(scope_db):
    d = queries.fund_detail(scope_db, 900200, plan="all")
    assert 900202 in {s["amfi_scheme_code"] for s in d["siblings"]}


def test_direct_page_offers_regular_twins(scope_db):
    # A Direct code stays resolvable by code, but every hop it offers leads back
    # into the served universe.
    d = queries.fund_detail(scope_db, 900202)
    assert d["plan_type"] == "DIRECT"
    assert _plans(d["siblings"]) == {"REGULAR", "UNLABELLED"}


# -- suggest ------------------------------------------------------------------

def test_suggest_never_returns_direct(scope_db):
    rows = queries.suggest(scope_db, _NAME, limit=25)
    assert rows
    assert _plans(rows) == {"REGULAR", "UNLABELLED"}
    # ...and never a plan-unknown row either: the typeahead is the single entry
    # point a partner uses, so whatever it offers must be transactable.
    assert {r["amfi_scheme_code"] for r in rows} == _SERVED


def test_suggest_cannot_resolve_a_direct_code(scope_db):
    assert queries.suggest(scope_db, "900202") == []


@pytest.mark.parametrize("code", sorted(_NOT_SERVED))
def test_suggest_cannot_resolve_a_code_outside_the_served_scope(scope_db, code):
    # The old plan_type-only scope made 900205 typeable: an exact-code hit that
    # is not a Regular plan and not even known to be one.
    assert queries.suggest(scope_db, str(code)) == []


def test_suggest_does_not_rank_isin_less_schemes_first(scope_db):
    # 900200 carries an ISIN and sorts first by name; 900207 has none and sorts
    # last. ``isin_primary = q`` is NULL for 900207, and FALSE OR NULL is NULL,
    # which Postgres puts FIRST under DESC — so before the coalesce fix the
    # ISIN-less scheme won the top slot.
    rows = queries.suggest(scope_db, _NAME, limit=25)
    codes = [r["amfi_scheme_code"] for r in rows]
    assert codes[0] == 900200
    assert 900207 in codes


def test_suggest_order_is_deterministic(scope_db):
    first = [r["amfi_scheme_code"] for r in queries.suggest(scope_db, _NAME, limit=25)]
    second = [r["amfi_scheme_code"] for r in queries.suggest(scope_db, _NAME, limit=25)]
    assert first == second
    assert first == sorted(first)  # identical names -> ascending code



# -- movers -------------------------------------------------------------------

def test_movers_include_served_variants(scope_db_with_nav):
    codes = {r["amfi_scheme_code"]
             for r in queries.movers(scope_db_with_nav, limit=50)["results"]}
    assert {900200, 900204} <= codes


def test_movers_honour_the_plan_scope_where_in_scope_alone_would_not(scope_db_with_nav):
    # 900204 is UNLABELLED-but-name-inferred, so in_scope admits it. Only the
    # plan predicate can take it out — which is how we know it is wired in.
    narrow = {r["amfi_scheme_code"]
              for r in queries.movers(scope_db_with_nav, limit=50, plan="direct")["results"]}
    assert 900204 not in narrow and 900200 not in narrow


def test_category_movers_honour_the_plan_scope(scope_db_with_nav):
    # category_movers collapses variants onto one row per scheme family, so the
    # +20% 900204 represents the synthetic family. 900204 is UNLABELLED-but-name
    # -inferred: only the plan predicate can remove it, which is the wiring proof.
    default = queries.category_movers(scope_db_with_nav, limit=50)
    narrow = queries.category_movers(scope_db_with_nav, limit=50, plan="direct")
    flat = {item["amfi_scheme_code"] for cat in default["categories"]
            for item in [*cat["gainers"], *cat["losers"]]}
    narrow_flat = {item["amfi_scheme_code"] for cat in narrow["categories"]
                   for item in [*cat["gainers"], *cat["losers"]]}
    assert 900204 in flat
    assert 900204 not in narrow_flat


# -- facet vocabulary ---------------------------------------------------------

def test_facet_counts_use_the_served_scope(scope_db):
    row = next(r for r in queries.amcs(scope_db)
               if r["amfi_amc_name"] == "Plan Scope Test AMC")
    # Five of the eleven synthetic variants are served (Regular x3, one
    # name-inferred, one Regular ETF); the facet must count exactly those, so a
    # partner never sees a promise the list cannot keep.
    assert row["live_funds"] == len(_SERVED)


# -- the scope and the curation column must be the same rule ------------------

def test_regular_scope_admits_exactly_what_curation_admits(scope_db):
    """The plan predicate and the in_scope generated column may never disagree.

    The scope deliberately does NOT read in_scope — it has to hold on surfaces
    that bypass curation, and /api/funds?in_scope=false plus sibling navigation
    are exactly where the reviewer's leak showed up. That makes this the only
    thing keeping the two definitions aligned: it evaluates the predicate queries.py
    emits against the column Postgres computes, over every row visible in this
    transaction (the synthetic group on CI, the whole 14k-row feed locally).
    """
    disagreements = scope_db.execute(
        f"SELECT count(*) AS n FROM mf.funds f "
        f"WHERE {queries._plan_predicate('regular')} IS DISTINCT FROM f.in_scope"
    ).fetchone()["n"]
    assert disagreements == 0, (
        "plan scope no longer mirrors the in_scope generated column: "
        "update _SERVED_PLAN_SQL to match sql/001_core_schema.sql"
    )


# -- populated-database zero-change guard ------------------------------------

def test_served_universe_is_unchanged_by_the_default(pg_dsn, repo_root):
    # in_scope already excludes Direct, so the new predicate must not change a
    # single row of what the Insights consumer sees today. If this ever fails,
    # ingest has started marking Direct or Retail rows as in scope.
    if not pg_dsn:
        pytest.skip("MF_TEST_DSN not set")
    _ensure_schema(pg_dsn, repo_root)
    psycopg = pytest.importorskip("psycopg")
    from psycopg.rows import dict_row

    conn = psycopg.connect(pg_dsn, row_factory=dict_row, autocommit=True)
    try:
        served = queries.list_funds(conn, per_page=1)["total"]
        if served == 0:
            # A freshly migrated CI database has nothing to compare, and this
            # would pass for the wrong reason. Report the skip rather than a win.
            pytest.skip("database serves no funds; this guard needs a populated one")
        assert served == queries.list_funds(conn, per_page=1, plan="all")["total"]
        assert (queries.list_fund_families(conn, per_page=1)["total"]
                == queries.list_fund_families(conn, per_page=1, plan="all")["total"])
        assert all(row["plan_type"] in {"REGULAR", "UNLABELLED"}
                   for row in queries.list_funds(conn, per_page=500)["results"])
    finally:
        conn.close()


# -- rollback ----------------------------------------------------------------

def test_rollback_leaves_no_rows(pg_dsn, repo_root):
    if not pg_dsn:
        pytest.skip("MF_TEST_DSN not set")
    _ensure_schema(pg_dsn, repo_root)
    psycopg = pytest.importorskip("psycopg")
    conn = psycopg.connect(pg_dsn, autocommit=True)
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT count(*) FROM mf.funds WHERE amfi_scheme_code = ANY(%s::int[])",
            (list(_TEST_CODES),),
        )
        assert cur.fetchone()[0] == 0
        cur.execute("SELECT count(*) FROM mf.amcs WHERE amc_id = %s", (_TEST_AMC_ID,))
        assert cur.fetchone()[0] == 0
    finally:
        conn.close()
