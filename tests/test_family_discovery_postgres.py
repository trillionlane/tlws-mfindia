"""Real migrated disposable PostgreSQL, direct read-only role and actual API.

No shared DEV, source downloads, production credentials or permission changes.
"""

from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException
from fastapi.testclient import TestClient
import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
import pytest

from mfdataindia.api import family_discovery as f, queries
from mfdataindia.load.fund_family import tlws_mf_id
from mfdataindia.nse.read_app import create_enabled_app
from test_nav_family_continuity_postgres import nav_store as nav_store
from test_plan_scope import _insert_fixture

pytestmark = pytest.mark.postgres
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def population(nav_store):
    yield from _population(nav_store)


@pytest.fixture
def category_population(nav_store):
    yield from _population(nav_store, include_income=True)


def _population(nav_store, *, include_income=False):
    store = nav_store
    owner = store.connect()
    _insert_fixture(owner.cursor())
    owner.execute(
        "INSERT INTO mf.amcs(amc_id,amfi_amc_name,normalised_name) OVERRIDING SYSTEM VALUE VALUES(900003,'Second Test AMC','second test amc')"
    )
    owner.execute(
        "INSERT INTO mf.fund_family(tlws_mf_id,group_key,base_scheme_name,slug) VALUES(%s,'PLANSCOPE-G1','Plan Scope Test Fund','fl03-plan-scope')",
        (tlws_mf_id("PLANSCOPE-G1"),),
    )
    extra = {}

    def add(
        index,
        category,
        *,
        amc=900002,
        scheme_type="OPEN_ENDED",
        regular_option="GROWTH",
        direct_growth=False,
    ):
        group = "FL03-" + str(index)
        code = 910000 + index * 2
        owner.execute(
            "INSERT INTO mf.fund_family(tlws_mf_id,group_key,base_scheme_name,slug) VALUES(%s,%s,'Tied Fund',%s)",
            (tlws_mf_id(group), group, "fl03-" + str(index)),
        )
        owner.execute(
            """INSERT INTO mf.funds(amfi_scheme_code,scheme_name,scheme_name_norm,amc_id,
           scheme_type,scheme_category,plan_type,plan_source,option_type,is_etf)
           VALUES(%s,'Tied Fund','TIED FUND',%s,%s,%s,'REGULAR','COLUMN',%s,%s)""",
            (code, amc, scheme_type, category, regular_option, "ETF" in category),
        )
        owner.execute(
            "INSERT INTO mf.fund_variants(amfi_scheme_code,group_key,base_scheme_name) VALUES(%s,%s,'Tied Fund')",
            (code, group),
        )
        owner.execute(
            "INSERT INTO mf.nav_history(amfi_scheme_code,nav_date,nav) VALUES(%s,'2026-12-09',%s)",
            (code, index + 1),
        )
        # Synthetic fixture facts use a supported explicit provenance. The
        # historical SCRIPBOX default is correctly rejected after migration 013.
        owner.execute(
            "INSERT INTO mf.fund_facts(amfi_scheme_code,source,aum,expense_ratio,return_5year) VALUES(%s,'MANUAL',%s,1.0,12.0)",
            (code, index + 1),
        )
        if direct_growth:
            owner.execute(
                """INSERT INTO mf.funds(amfi_scheme_code,scheme_name,scheme_name_norm,amc_id,
                scheme_type,scheme_category,plan_type,plan_source,option_type)
                VALUES(%s,'Tied Fund Direct','TIED FUND DIRECT',%s,%s,%s,'DIRECT','COLUMN','GROWTH')""",
                (code + 1, amc, scheme_type, category),
            )
            owner.execute(
                "INSERT INTO mf.fund_variants(amfi_scheme_code,group_key,base_scheme_name) VALUES(%s,%s,'Tied Fund')",
                (code + 1, group),
            )
        extra[index] = (code, tlws_mf_id(group))

    add(1, "Equity Scheme - Large Cap Fund", regular_option="IDCW", direct_growth=True)
    add(2, "Other Scheme - Index Funds")
    add(3, "Other Scheme - Gold ETF")
    add(4, "Solution Oriented Scheme - Children’s Fund")
    add(5, "Solution Oriented Scheme - Retirement Fund")
    add(6, "Life Cycle Funds - Life Cycle Fund with Maturity of 30 Years")
    add(7, "New Unseen Category")
    add(8, "")
    add(9, "Growth", scheme_type="CLOSE_ENDED")
    add(10, "Equity Scheme - Large Cap Fund", amc=900003)
    for i in range(11, 63):
        add(i, "Equity Scheme - Large Cap Fund")
    add(63, "Children’s Fund - Childrens' Fund")
    if include_income:
        add(64, "Income")
        add(65, "Income", scheme_type="CLOSE_ENDED")
        add(66, "Income", scheme_type="INTERVAL", amc=900003)
        owner.execute("""INSERT INTO mf.funds(amfi_scheme_code,scheme_name,scheme_name_norm,amc_id,
            scheme_type,scheme_category,plan_type,plan_source,option_type)
            VALUES(915001,'Tied Fund Regular IDCW','TIED FUND REGULAR IDCW',900002,
            'OPEN_ENDED','Income','REGULAR','COLUMN','IDCW')""")
        owner.execute(
            "INSERT INTO mf.fund_variants(amfi_scheme_code,group_key,base_scheme_name) VALUES(915001,'FL03-64','Tied Fund')"
        )
    owner.execute("""INSERT INTO mf.funds(amfi_scheme_code,scheme_name,scheme_name_norm,amc_id,
        scheme_type,scheme_category,plan_type,plan_source,option_type,is_defunct)
        VALUES(915000,'Tied Fund Defunct Growth','TIED FUND DEFUNCT GROWTH',900002,
        'OPEN_ENDED','Equity Scheme - Large Cap Fund','REGULAR','COLUMN','GROWTH',true)""")
    owner.execute(
        "INSERT INTO mf.fund_variants(amfi_scheme_code,group_key,base_scheme_name) VALUES(915000,'FL03-1','Tied Fund')"
    )
    store.refresh_dataset_summary("FL03_SYNTHETIC")
    store.apply_migrations(ROOT / "sql/optional", files=("046_fund_family_continuity.sql",))
    name = "fl03_reader_" + uuid4().hex[:12]
    password = "verified-local-fixture-only"
    owner.execute(
        sql.SQL(
            "CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
        ).format(sql.Identifier(name), sql.Literal(password))
    )
    owner.execute(
        sql.SQL("GRANT USAGE ON SCHEMA mf,mf_identity TO {}").format(sql.Identifier(name))
    )
    owner.execute(
        sql.SQL(
            "GRANT SELECT ON mf.funds,mf.amcs,mf.fund_family,mf.fund_variants,mf.dataset_summary,mf.nav_history,mf.current_fund_facts,mf_identity.variant_families TO {}"
        ).format(sql.Identifier(name))
    )
    reader = psycopg.connect(
        make_conninfo(store.dsn, user=name, password=password),
        autocommit=True,
        row_factory=dict_row,
        options="-c default_transaction_read_only=on",
    )
    try:
        yield owner, reader, extra
    finally:
        reader.close()
        owner.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(name)))
        owner.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(name)))


def read(reader, **args):
    with reader.transaction():
        reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        return f.read_page(reader, f.FamilyDiscoveryQuery(**args))


def preserved(owner):
    return owner.execute("""SELECT jsonb_build_array(
        (SELECT jsonb_agg(to_jsonb(t) ORDER BY amfi_scheme_code) FROM mf.funds t),
        (SELECT jsonb_agg(to_jsonb(t) ORDER BY tlws_mf_id) FROM mf.fund_family t),
        (SELECT jsonb_agg(to_jsonb(t) ORDER BY amfi_scheme_code) FROM mf_identity.variant_families t),
        (SELECT jsonb_agg(to_jsonb(t) ORDER BY amfi_scheme_code,nav_date) FROM mf.nav_history t),
        (SELECT jsonb_agg(to_jsonb(t) ORDER BY amfi_scheme_code) FROM mf.fund_facts t)) AS value""").fetchone()[
        "value"
    ]


def test_native_full_family_filter_page_contract_and_private_readonly_api(population):
    owner, reader, extra = population
    before = preserved(owner)
    first = read(reader)
    results = list(first["results"])
    page = 2
    while len(results) < first["total"]:
        part = read(reader, page=page, expected_revision=first["catalogue_revision"])
        assert (
            part["total"] == first["total"]
            and part["catalogue_revision"] == first["catalogue_revision"]
        )
        results += part["results"]
        page += 1
    assert first["total"] == len(extra) + 1 == len({r["tlws_mf_id"] for r in results})
    assert first["broad_family_counts"]["unmapped"] == 3
    assert sum(first["broad_family_counts"].values()) == first["total"]
    assert not read(reader, page=page)["results"]
    assert [r["amfi_scheme_code"] for r in results if r["scheme_name"] == "Tied Fund"] == sorted(
        r["amfi_scheme_code"] for r in results if r["scheme_name"] == "Tied Fund"
    )
    assert read(reader, q="900202")["total"] == 0  # Direct exact code cannot leak.
    assert read(reader, q="900205")["total"] == 0  # genuinely unknown plan.
    assert read(reader, q="900208")["total"] == 0  # legacy UNLABELLED ETF excluded.
    inferred = read(reader, q="900204")["results"][0]
    assert inferred["plan_type"] == "UNLABELLED" and inferred["plan_source"] == "NAME"
    assert read(reader, q="900210")["total"] == 1  # explicit Regular ETF preserved.
    assert read(reader, q="PS0TEST0000A")["results"][0]["amfi_scheme_code"] == 900200
    growth = read(reader, option="GROWTH")
    assert growth["total"] == first["total"] - 1  # IDCW family cannot borrow Direct Growth.
    assert all(r["option_type"] == "GROWTH" for r in growth["results"])
    assert read(reader, q="915000")["total"] == 0
    assert read(reader, q="915000", live=False)["total"] == 1
    assert read(reader, option="GROWTH", live=False)["total"] == first["total"]
    matched_idcw = read(reader, q=str(extra[1][0]))["results"][0]
    assert matched_idcw["option_type"] == "IDCW" and matched_idcw["variant_count"] == 1
    assert read(reader, q=str(extra[1][0]), option="GROWTH")["total"] == 0
    assert (
        read(
            reader,
            amc="Second Test AMC",
            category="Equity Scheme - Large Cap Fund",
            broad_family="equity",
            option="GROWTH",
        )["total"]
        == 1
    )
    index = read(reader, broad_family="index")
    etf = read(reader, broad_family="etf")
    assert {r["tlws_mf_id"] for r in index["results"]} == {extra[2][1]}
    assert {r["tlws_mf_id"] for r in etf["results"]} == {extra[3][1]}
    child = read(reader, collection="childrens_funds")
    assert child["total"] == 2
    child_ids = {row["tlws_mf_id"] for row in child["results"]}
    assert child_ids == {extra[4][1], extra[63][1]}
    assert all(extra[i][1] not in child_ids for i in (5, 6))
    amc = read(reader, amc="Second Test AMC")
    assert amc["total"] == 1
    incompatible = read(reader, category="Equity Scheme - Large Cap Fund", broad_family="debt")
    assert incompatible["total"] == 0 and incompatible["broad_family_counts"]["equity"] > 0
    assert read(reader, amc="No Such AMC")["total"] == 0
    for i in (7, 8, 9):
        item = read(reader, q=str(extra[i][0]))["results"][0]
        assert item["mapping_status"] == "unmapped" and item["broad_family"] is None
    for sort in ("nav", "aum", "expense", "return_5y"):
        response = read(reader, sort=sort)
        assert response["total"] == first["total"]
        assert len({r["tlws_mf_id"] for r in response["results"]}) == len(response["results"])
        values = [r["sort_value"] for r in response["results"] if r["sort_value"] is not None]
        assert values == sorted(values, reverse=sort != "expense")
    # Actual private composition and actual SQL, replacing only pool transport.
    app = create_enabled_app("offline")
    app.state.db_pool = SimpleNamespace(connection=lambda: nullcontext(reader))
    response = TestClient(app).get(f.PATH, params={"broad_family": "index"})
    assert response.status_code == 200 and response.json()["total"] == 1
    assert response.json()["results"][0]["tlws_mf_id"] == extra[2][1]
    assert response.headers["cache-control"] == "no-store"
    assert reader.execute("SHOW transaction_read_only").fetchone()["transaction_read_only"] == "on"
    flags = reader.execute(
        "SELECT rolsuper,rolcreatedb,rolcreaterole,rolbypassrls FROM pg_roles WHERE rolname=current_user"
    ).fetchone()
    assert not any(flags.values())
    for statement in (
        "UPDATE mf.funds SET scheme_name=scheme_name",
        "CREATE TABLE mf.fl03_forbidden(i int)",
    ):
        with pytest.raises(
            (psycopg.errors.InsufficientPrivilege, psycopg.errors.ReadOnlySqlTransaction)
        ):
            reader.execute(statement)
    assert preserved(owner) == before
    # Existing v1 route/query remains available, independently of V2 membership.
    with reader.transaction():
        reader.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        assert queries.list_fund_families(reader, per_page=1)["total"] > 0


def test_native_identity_drift_and_catalogue_revision_are_not_silently_repaired(population):
    owner, reader, extra = population
    first = read(reader)
    code, family = extra[2]
    owner.execute("DELETE FROM mf_identity.variant_families WHERE amfi_scheme_code=%s", (code,))
    with pytest.raises(HTTPException) as missing:
        read(reader)
    assert missing.value.status_code == 503
    owner.execute("INSERT INTO mf_identity.variant_families VALUES(%s,%s)", (code, family))
    owner.execute(
        "UPDATE mf_identity.variant_families SET family_id=%s WHERE amfi_scheme_code=%s",
        (extra[10][1], code),
    )
    with pytest.raises(HTTPException) as ambiguous:
        read(reader)
    assert ambiguous.value.status_code == 503  # one durable ID spans two AMCs.
    owner.execute(
        "UPDATE mf_identity.variant_families SET family_id=%s WHERE amfi_scheme_code=%s",
        (family, code),
    )
    owner.execute(
        "UPDATE mf.funds SET scheme_name=scheme_name||' revised' WHERE amfi_scheme_code=%s", (code,)
    )
    with pytest.raises(HTTPException) as changed:
        read(reader, expected_revision=first["catalogue_revision"])
    assert changed.value.status_code == 409


def test_native_category_facets_use_the_full_filtered_population(category_population):
    owner, reader, extra = category_population
    before = preserved(owner)
    first = read(reader, per_page=1)
    facets = first["category_facets"]
    assert set(facets) == {"pairs", "groups"}
    assert sum(first["broad_family_counts"].values()) == first["total"]
    pinned = [pair for pair in facets["pairs"] if pair["origin"] == "pinned"]
    assert len(pinned) == 104
    assert [
        (pair["scheme_type"], pair["source_scheme_type"], pair["scheme_category"],
         pair["broad_family"], pair["mapping_status"])
        for pair in pinned
    ] == [
        (entry["scheme_type"], entry["source_scheme_type"], entry["scheme_category"],
         entry["broad_family"], entry["mapping_status"])
        for entry in f.taxonomy()["entries"]
    ]
    assert {pair["scheme_type"]: pair["family_count"] for pair in pinned
            if pair["scheme_category"] == "Income"} == {
        "OPEN_ENDED": 1, "CLOSE_ENDED": 1, "INTERVAL": 1
    }
    dynamic = [pair for pair in facets["pairs"] if pair["origin"] == "observed_unmapped"]
    assert [(pair["scheme_category"], pair["family_count"]) for pair in dynamic] == [
        ("", 1), ("New Unseen Category", 1),
    ]
    assert all(pair["mapping_status"] == "unmapped" and pair["broad_family"] is None
               and pair["source_scheme_type"] is None for pair in dynamic)

    def groups(payload):
        value = payload["category_facets"]
        grouped = {(g["broad_family"], g["scheme_category"]): g["family_count"]
                   for g in value["groups"]}
        assert len(grouped) == len(value["groups"])
        assert set(broad for broad, _ in grouped) == set(payload["broad_family_counts"])
        for broad, total in payload["broad_family_counts"].items():
            assert sum(n for (b, _), n in grouped.items() if b == broad) == total
        return grouped

    first_groups = groups(first)
    assert sum(broad != "unmapped" for broad, _ in first_groups) == 100
    assert first_groups[("debt", "Income")] == 3
    assert {label: n for (broad, label), n in first_groups.items() if broad == "unmapped"} == {
        "Growth": 1, "": 1, "New Unseen Category": 1,
    }
    expected = first["catalogue_revision"]
    app = create_enabled_app("offline")
    app.state.db_pool = SimpleNamespace(connection=lambda: nullcontext(reader))
    client = TestClient(app)
    for selectors in ({"category": "Income"}, {"category": "Income", "broad_family": "debt"}):
        response = client.get(f.PATH, params={**selectors, "expected_revision": expected})
        assert response.status_code == 200
        body = response.json()
        assert body["category_facets"] == facets
        assert body["total"] == 3 and body["broad_family_counts"] == first["broad_family_counts"]
        assert groups(body) == first_groups
        assert {item["tlws_mf_id"] for item in body["results"]} == {
            extra[i][1] for i in (64, 65, 66)
        }
    assert read(reader, page=100, sort="nav", expected_revision=expected)["category_facets"] == facets
    assert client.get(f.PATH, params={"expected_revision": "0" * 64}).status_code == 409

    shared = {"q": "Tied Fund", "amc": "Plan Scope Test AMC", "option": "GROWTH"}
    filtered = read(reader, **shared, broad_family="equity", category="Income")
    assert filtered["total"] == 0 and groups(filtered)[("debt", "Income")] == 2
    assert groups(read(reader, **shared, live=False))[("equity", "Equity Scheme - Large Cap Fund")] == (
        groups(filtered)[("equity", "Equity Scheme - Large Cap Fund")] + 1
    )
    children = read(reader, **shared, collection="childrens_funds", category="Income")
    assert children["total"] == 0 and groups(children)[("debt", "Income")] == 0
    assert children["broad_family_counts"]["solution_oriented"] == 2
    empty = read(reader, q="900202")  # Direct exact-code match contributes nothing.
    assert len(empty["category_facets"]["pairs"]) == 104
    assert all(pair["family_count"] == 0 for pair in empty["category_facets"]["pairs"])
    assert not any(groups(empty).values())
    assert preserved(owner) == before


@pytest.mark.parametrize(
    "scheme_type,category",
    [
        ("OPEN_ENDED", "Equity Scheme - Large Cap Fund"),
        ("CLOSE_ENDED", "Debt Scheme - Liquid Fund"),
        ("OPEN_ENDED", ""),
    ],
)
def test_native_family_exact_pair_conflict_cannot_be_hidden_by_filters(
    population, scheme_type, category
):
    owner, reader, _ = population
    before_rows = preserved(owner)
    before = read(reader)
    debt = "Debt Scheme - Liquid Fund"
    # Same durable ID and AMC: only one eligible IDCW sibling's exact pair differs.
    owner.execute(
        "UPDATE mf.funds SET scheme_type=%s,scheme_category=%s WHERE amfi_scheme_code=900201",
        (scheme_type, category),
    )
    conflict_rows = preserved(owner)
    for filters in (
        {},
        {"category": debt},
        {"broad_family": "debt"},
        {"category": debt, "broad_family": "debt"},
        {"q": "900200"},
        {"option": "GROWTH"},
        {"amc": "Second Test AMC"},
        {"page": 2},
    ):
        with pytest.raises(HTTPException) as conflict:
            read(reader, **filters)
        assert conflict.value.status_code == 503
        assert conflict.value.detail == "FAMILY_DISCOVERY_IDENTITY_UNAVAILABLE"
    # Error handling neither repairs the conflicting rows nor mutates business data.
    assert preserved(owner) == conflict_rows
    owner.execute(
        "UPDATE mf.funds SET scheme_type='OPEN_ENDED',scheme_category=%s WHERE amfi_scheme_code=900201",
        (debt,),
    )
    assert preserved(owner) == before_rows
    assert read(reader) == before
    regular = read(reader, q="900200", category=debt, broad_family="debt")
    assert regular["total"] == 1
    assert regular["broad_family_counts"]["debt"] == 1
    assert regular["results"][0]["tlws_mf_id"] == str(tlws_mf_id("PLANSCOPE-G1"))



def test_native_nav_is_only_the_selected_variant_with_its_own_date(population):
    owner, reader, _ = population
    owner.execute("""INSERT INTO mf.nav_history(amfi_scheme_code,nav_date,nav) VALUES
        (900201,'2026-12-10',44),(900202,'2026-12-10',999)""")
    # Neither a Regular IDCW sibling nor a Direct sibling may fill missing NAV.
    absent = read(reader, q="Plan Scope Test Fund")["results"][0]
    assert absent["amfi_scheme_code"] == 900200
    assert absent["latest_nav"] is None and absent["latest_nav_date"] is None
    idcw = read(reader, q="900201")["results"][0]
    assert idcw["latest_nav"] == 44 and idcw["latest_nav_date"] == "2026-12-10"
    owner.execute("""INSERT INTO mf.nav_history(amfi_scheme_code,nav_date,nav) VALUES
        (900200,'2026-12-08',10),(900200,'2026-12-09',11)""")
    before = preserved(owner)
    item = read(reader, q="Plan Scope Test Fund")["results"][0]
    assert item["amfi_scheme_code"] == 900200
    assert item["latest_nav"] == 11 and item["latest_nav_date"] == "2026-12-09"
    app = create_enabled_app("offline")
    app.state.db_pool = SimpleNamespace(connection=lambda: nullcontext(reader))
    client = TestClient(app)
    response = client.get(f.PATH, params={"q": "900201"})
    assert response.status_code == 200
    assert response.json()["results"][0]["latest_nav_date"] == "2026-12-10"
    missing = client.get(f.PATH, params={"q": "900204"})
    assert missing.status_code == 200 and missing.json()["total"] == 1
    assert missing.json()["results"][0]["latest_nav"] is None
    assert missing.json()["results"][0]["latest_nav_date"] is None
    assert preserved(owner) == before


def test_native_childrens_tile_uses_second_filtered_distinct_family_total(population):
    owner, reader, extra = population
    shared = {"amc": "Plan Scope Test AMC", "option": "GROWTH", "live": True}
    first = read(reader, **shared, sort="name")
    child = read(reader, **shared, collection="childrens_funds", page=1, per_page=1,
                 expected_revision=first["catalogue_revision"])
    assert child["total"] == 2 and len(child["results"]) == 1
    assert child["results"][0]["tlws_mf_id"] in (extra[4][1], extra[63][1])
    narrow = {**shared, "category": "Solution Oriented Scheme - Children’s Fund"}
    narrow_first = read(reader, **narrow)
    assert read(reader, **narrow, collection="childrens_funds", page=1, per_page=1,
                expected_revision=narrow_first["catalogue_revision"])["total"] == 1
    owner.execute("UPDATE mf.funds SET scheme_name=scheme_name||' revised' WHERE amfi_scheme_code=900200")
    with pytest.raises(HTTPException) as changed:
        read(reader, **shared, collection="childrens_funds", page=1, per_page=1,
             expected_revision=first["catalogue_revision"])
    assert changed.value.status_code == 409


def test_native_metric_refresh_is_not_a_held_catalogue_paging_snapshot(population):
    owner, reader, extra = population
    before = read(reader, sort="nav", per_page=1)
    code = extra[1][0]
    assert before["results"][0]["amfi_scheme_code"] != code
    owner.execute("INSERT INTO mf.nav_history(amfi_scheme_code,nav_date,nav) VALUES(%s,'2026-12-10',1000)", (code,))
    # The supported NAV publisher refreshes this summary on changed prices.
    summary = owner.execute("SELECT dataset_version FROM mf.refresh_dataset_summary('FL03_NATIVE_NAV_REFRESH')").fetchone()
    after = read(reader, sort="nav", per_page=1, expected_revision=before["catalogue_revision"])
    assert after["catalogue_revision"] == before["catalogue_revision"]
    assert after["catalogue_dataset_version"] == summary["dataset_version"] == before["catalogue_dataset_version"] + 1
    assert after["results"][0]["amfi_scheme_code"] == code
    assert after["results"][0]["latest_nav_date"] == "2026-12-10"
    facts_before = read(reader, sort="aum", per_page=1)
    assert facts_before["results"][0]["amfi_scheme_code"] != code
    owner.execute("UPDATE mf.fund_facts SET aum=2000 WHERE amfi_scheme_code=%s", (code,))
    facts_after = read(reader, sort="aum", per_page=1, expected_revision=before["catalogue_revision"])
    assert facts_after["results"][0]["amfi_scheme_code"] == code
    assert facts_after["catalogue_dataset_version"] == facts_before["catalogue_dataset_version"]
    assert facts_after["catalogue_revision"] == facts_before["catalogue_revision"]


def test_native_defunct_conflicting_sibling_only_enters_live_false_base(population):
    owner, reader, _ = population
    before = read(reader, live=True)
    owner.execute("UPDATE mf.funds SET scheme_type='CLOSE_ENDED',scheme_category='Growth' WHERE amfi_scheme_code=915000")
    assert read(reader, live=True) == before
    for filters in ({}, {"q": "910002"}, {"broad_family": "equity"}):
        with pytest.raises(HTTPException) as conflict:
            read(reader, live=False, **filters)
        assert conflict.value.status_code == 503
        assert conflict.value.detail == "FAMILY_DISCOVERY_IDENTITY_UNAVAILABLE"
