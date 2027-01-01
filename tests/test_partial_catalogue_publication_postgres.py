"""A hold that names a code freezes that code's rows; everything else publishes. Native."""
from dataclasses import replace
from datetime import date

from psycopg import sql
import pytest

from mfdataindia.api import queries
from mfdataindia.audit import nav_integrity
from mfdataindia.jobs import nav_continuity as nav
from test_nav_family_continuity import DAY, scheme, sundaram_idcw
from test_nav_family_continuity_postgres import (
    day_prices, fetch, family_links, integrity_manifest, publish_catalogue, start,
)
from test_nav_family_continuity_postgres import nav_store as nav_store  # noqa: F401

pytestmark = pytest.mark.postgres
YESTERDAY = date(2026, 11, 4)
HELD = (("2", "IDENTIFIERS_CHANGED"),)
FLAG = ("INSERT INTO mf.quality_flags (amfi_scheme_code, flag_type, message, source) "
        "VALUES (%s, 'OTHER', %s, 'AMFI')")


def scene():
    """A stable fund, one about to be held, and one about to be renamed."""
    return (scheme(1, "Stable Fund", "INFTEST00001"), scheme(2, "Frozen Fund", "INFTEST00002"),
            scheme(4, "Old Name Fund", "INFTEST00004"))


def committed():
    stable, frozen, renamed = scene()
    return [replace(row, nav_date=YESTERDAY) for row in
            (stable, frozen, renamed, *sundaram_idcw(with_reinvestment=False))]


def source():
    stable, frozen, renamed = scene()
    return [stable, replace(frozen, isin_div_payout_or_growth="INFTEST00099"),
            replace(renamed, scheme_name="New Name Fund"),
            *sundaram_idcw(with_reinvestment=True), scheme(5, "Brand New Fund", "INFTEST00005")]


def frozen_rows(conn, code=2):
    """Every committed row the frozen code owns; its presence column read alongside."""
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


def open_flags(conn, code):
    return [row["message"] for row in conn.execute(
        "SELECT message FROM mf.quality_flags WHERE amfi_scheme_code = %s "
        "AND source = 'AMFI' AND resolved_at IS NULL ORDER BY flag_id", (code,))]


def test_native_a_code_hold_freezes_only_that_code_and_the_rest_publishes(nav_store):
    store = nav_store
    start(store, committed())
    conn = store.connect()
    with store.transaction() as owner:
        owner.execute(FLAG, (2, "kept: the frozen code's own flag"))
        owner.execute(FLAG, (1, "replaced: any other code's flag"))
    before = frozen_rows(conn)
    links = {row["amfi_scheme_code"]: row for row in family_links(conn)}
    feed = source()
    # Prices of in-scope codes whose identity continues flow; the held code's are withheld.
    assert nav.publish_prices(store, feed, fetch(), as_of=DAY)["load"]["inserted"] == 3

    result = publish_catalogue(store, feed)
    assert result["state"] == "CATALOGUE_PUBLISHED_WITH_HOLDS"
    assert result["holds"] == HELD and result["frozen_codes"] == [2]
    assert result["hold_count"] == 1 and [r["old_key"] for r in result["renames"]] == [
        "OLD NAME FUND"]

    # The frozen code: every row byte-identical, its own flag kept, its presence recorded.
    after = frozen_rows(conn)
    assert identical_except_presence(before, after)
    assert (before["last_seen"], after["last_seen"]) == (YESTERDAY, DAY)
    assert open_flags(conn, 2) == ["kept: the frozen code's own flag"]
    assert "replaced: any other code's flag" not in open_flags(conn, 1)

    # Everything else published: the rename, the documented pair and the new scheme.
    assert conn.execute("SELECT scheme_name FROM mf.funds WHERE amfi_scheme_code = 4"
                        ).fetchone()["scheme_name"] == "New Name Fund"
    assert conn.execute("SELECT isin_div_reinvest FROM mf.funds WHERE amfi_scheme_code = 154125"
                        ).fetchone()["isin_div_reinvest"] == "INF903JA1ME0"
    current = {row["amfi_scheme_code"]: row for row in family_links(conn)}
    assert current[4]["family_id"] == links[4]["family_id"]
    assert current[4]["base_scheme_name"] == "New Name Fund" and current[5]["family_id"]
    assert current[2] == links[2]
    assert [row["amfi_scheme_code"] for row in day_prices(conn)] == [1, 4, 5, 154125]

    # The ledger says what was published and which codes it froze; the same feed
    # again writes nothing.
    snapshot = store.latest_full_snapshot()
    assert (snapshot["records_in"], snapshot["records_ok"]) == (6, 5)
    notes = conn.execute("SELECT notes FROM mf.source_metadata WHERE fetch_id = %s",
                         (snapshot["source_fetch_id"],)).fetchone()["notes"]
    assert notes["catalogue_holds"] == [["2", "IDENTIFIERS_CHANGED"]]
    assert notes["frozen_codes"] == [2] and notes["dispositions_applied"] == []
    assert publish_catalogue(store, feed)["state"] == "CATALOGUE_PUBLISHED_WITH_HOLDS"
    for relation in ("mf.source_snapshot_runs", "mf_identity.catalogue_holds",
                     "mf_identity.family_renames"):
        assert conn.execute(f"SELECT count(*) AS n FROM {relation}").fetchone()["n"] == 1
    assert integrity_manifest(store)["orphan_families"] == 0


def test_native_a_frozen_row_that_changes_rolls_the_whole_publication_back(nav_store,
                                                                           monkeypatch):
    store = nav_store
    start(store, committed())
    conn = store.connect()
    before, links = frozen_rows(conn), family_links(conn)
    load = nav.load_parsed_amfi

    def tampering(store_, schemes, **options):
        result = load(store_, schemes, **options)
        store_.connect().execute(
            "UPDATE mf.funds SET scheme_name = 'Tampered' WHERE amfi_scheme_code = 2")
        return result

    monkeypatch.setattr(nav, "load_parsed_amfi", tampering)
    with pytest.raises(RuntimeError, match="frozen scheme's committed rows changed"):
        publish_catalogue(store, source())
    # Not one write survived: not the rename, the new scheme, the pair, the
    # presence mark, the ledger, the holds row, or the tamper itself.
    assert frozen_rows(conn) == before and family_links(conn) == links
    assert conn.execute("SELECT scheme_name FROM mf.funds WHERE amfi_scheme_code = 4"
                        ).fetchone()["scheme_name"] == "Old Name Fund"
    assert conn.execute("SELECT 1 AS present FROM mf.funds WHERE amfi_scheme_code = 5"
                        ).fetchone() is None
    assert conn.execute("SELECT isin_div_reinvest FROM mf.funds WHERE amfi_scheme_code = 154125"
                        ).fetchone()["isin_div_reinvest"] is None
    for relation in ("mf.source_snapshot_runs", "mf_identity.catalogue_holds",
                     "mf_identity.family_renames"):
        assert conn.execute(f"SELECT count(*) AS n FROM {relation}").fetchone()["n"] == 0
    monkeypatch.undo()
    assert publish_catalogue(store, source())["state"] == "CATALOGUE_PUBLISHED_WITH_HOLDS"


@pytest.mark.parametrize("conflict, family_hold", [
    ("renamed_held_code", ("FROZEN FUND", "RENAME_SPLIT_MERGE_OR_IDENTITY_CONFLICT")),
    ("second_issuer", ("STABLE FUND", "MULTIPLE_ISSUERS")),
])
def test_native_a_family_hold_still_blocks_the_whole_catalogue(nav_store, conflict, family_hold):
    store = nav_store
    start(store, committed())
    conn = store.connect()
    before, links = frozen_rows(conn), family_links(conn)
    feed = source()
    if conflict == "renamed_held_code":
        # The held code is renamed as well: its family cannot move while its identity is in question.
        feed = [replace(s, scheme_name="Renamed Frozen Fund") if s.amfi_scheme_code == "2" else s
                for s in feed]
    else:
        feed.append(scheme(6, "Stable Fund", "INFTEST00006", amc="Other Mutual Fund"))
    assert publish_catalogue(store, feed) == {
        "state": "CATALOGUE_HELD", "holds": HELD + (family_hold,)}
    # Not one write follows the decision: no presence mark, rename, new scheme or documented pair.
    assert frozen_rows(conn) == before and family_links(conn) == links
    assert conn.execute("SELECT last_seen_in_source AS seen FROM mf.funds "
                        "WHERE amfi_scheme_code = 1").fetchone()["seen"] == YESTERDAY
    assert conn.execute("SELECT scheme_name FROM mf.funds WHERE amfi_scheme_code = 4"
                        ).fetchone()["scheme_name"] == "Old Name Fund"
    for code in (5, 6):
        assert conn.execute("SELECT 1 AS present FROM mf.funds WHERE amfi_scheme_code = %s",
                            (code,)).fetchone() is None
    assert conn.execute("SELECT isin_div_reinvest FROM mf.funds WHERE amfi_scheme_code = 154125"
                        ).fetchone()["isin_div_reinvest"] is None
    for relation in ("mf.source_snapshot_runs", "mf_identity.family_renames"):
        assert conn.execute(f"SELECT count(*) AS n FROM {relation}").fetchone()["n"] == 0
    # The hold itself is still durably recorded for the operator.
    assert conn.execute("SELECT count(*) AS n FROM mf_identity.catalogue_holds"
                        ).fetchone()["n"] == 1


def test_native_a_frozen_regular_code_stays_in_the_served_universe(nav_store):
    store = nav_store
    start(store, committed())
    conn = store.connect()
    assert publish_catalogue(store, source())["state"] == "CATALOGUE_PUBLISHED_WITH_HOLDS"
    fund = conn.execute("SELECT is_defunct, last_seen_in_source FROM mf.funds "
                        "WHERE amfi_scheme_code = 2").fetchone()
    # Presence is what the lifecycle reads; freezing it would have made a listed
    # scheme look absent.
    assert queries._lifecycle(conn, 2, is_defunct=fund["is_defunct"],
                              last_seen_in_source=fund["last_seen_in_source"]) == {
        "state": "active", "evidence": "amfi_current_feed",
        "last_seen_in_source": DAY.isoformat()}
    assert queries._lifecycle(conn, 2, is_defunct=False, last_seen_in_source=YESTERDAY)[
        "evidence"] == "not_seen_in_latest_feed"
    # Comparison eligibility needs a current, signal-free assessment; the genuine
    # auditor writes it over the rows the publication left.
    with store.transaction() as owner:
        nav_integrity.assess(owner)
    assessment = conn.execute("SELECT signals FROM mf.nav_quality_assessments "
                              "WHERE amfi_scheme_code = 2").fetchone()
    assert assessment["signals"] == []
    eligible = conn.execute(sql.SQL("SELECT {} AS eligible FROM mf.funds f "
                                    "WHERE f.amfi_scheme_code = %s").format(
        sql.SQL(queries._comparison_eligible_predicate("f"))), (2,)).fetchone()["eligible"]
    assert eligible is True


def test_native_a_lost_label_freezes_only_that_etf(nav_store):
    store = nav_store
    stable = scheme(1, "Stable Fund", "INFTEST00001")
    # 153811 as committed: a Direct plan whose option AMFI never named. The feed
    # then loses the plan label altogether, so the identity changes and the ETF,
    # now unlabelled, has no variant key.
    etf = replace(scheme(153811, "Zerodha CASE Nifty 8-13 Yr G-Sec ETF", "INF0R8F01133",
                         amc="Zerodha CASE Mutual Fund", plan="DIRECT"),
                  option="UNKNOWN", is_etf=True)
    start(store, [replace(row, nav_date=YESTERDAY) for row in (stable, etf)])
    conn = store.connect()
    before, links = frozen_rows(conn, 153811), family_links(conn)
    result = publish_catalogue(store, [stable, replace(etf, plan_type="UNLABELLED",
                                                        in_scope=False)])
    assert result["state"] == "CATALOGUE_PUBLISHED_WITH_HOLDS"
    assert result["holds"] == (("153811", "IDENTIFIERS_CHANGED"),
                               ("153811", "MEMBERSHIP_UNRESOLVED"))
    assert result["frozen_codes"] == [153811] and result["hold_count"] == 2
    after = frozen_rows(conn, 153811)
    assert identical_except_presence(before, after)
    assert (before["last_seen"], after["last_seen"]) == (YESTERDAY, DAY)
    assert family_links(conn) == links
    assert conn.execute("SELECT last_seen_in_source AS seen FROM mf.funds "
                        "WHERE amfi_scheme_code = 1").fetchone()["seen"] == DAY
    assert store.latest_full_snapshot()["records_ok"] == 1
    assert integrity_manifest(store)["orphan_families"] == 0
