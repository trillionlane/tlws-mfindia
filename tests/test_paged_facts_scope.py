"""Page identity must bound derived-facts work without changing global sorts."""
import hashlib
from datetime import date
from decimal import Decimal

import pytest

from mfdataindia.api import queries


class Rows:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return {"n": 42}

    def fetchall(self):
        return self.rows


class Connection:
    def __init__(self):
        self.calls = []

    def execute(self, sql, params):
        self.calls.append((sql, dict(params)))
        return Rows([])


@pytest.mark.parametrize("sort", ["name", "unknown", "nav", "aum", "expense", "return_5y"])
def test_fund_page_has_scalar_facts_join_and_preserves_sort_scope(sort):
    conn = Connection()
    result = queries.list_funds(conn, sort=sort, page=3, per_page=2, q="SBI", amc="AMC", category="CAT", option="IDCW", live=False, in_scope=False)
    assert result == {"total": 42, "page": 3, "per_page": 2, "results": []}
    count, page = [sql for sql, _ in conn.calls]
    assert "current_fund_facts" not in count
    assert page.index("ORDER BY pos LIMIT %(per)s OFFSET %(off)s") < page.index("WHERE amfi_scheme_code = p.amfi_scheme_code")
    assert "SELECT aum, expense_ratio, return_5year" in page
    assert "OFFSET 0\n        ) ff ON true" in page
    assert "LEFT JOIN mf.current_fund_facts ff ON ff.amfi_scheme_code = p." not in page
    if sort in ("aum", "expense", "return_5y"):
        assert page.index("LEFT JOIN mf.current_fund_facts fs") < page.index("ORDER BY pos LIMIT")
    assert conn.calls[1][1] == {"q": "%SBI%", "qeq": "SBI", "amc": "AMC", "cat": "CAT", "opt": "IDCW", "per": 2, "off": 4}


@pytest.mark.parametrize("sort", ["name", "unknown", "nav", "aum", "expense", "return_5y"])
def test_family_name_page_only_precedes_facts_when_sort_is_identity_only(sort):
    conn = Connection()
    result = queries.list_fund_families(conn, sort=sort, page=3, per_page=2, q="SBI", live=False)
    assert result == {"total": 42, "page": 3, "per_page": 2, "results": []}
    if sort in ("name", "unknown"):
        count, projection, page = [sql for sql, _ in conn.calls]
        assert "pg_get_viewdef" in projection
    else:
        count, page = [sql for sql, _ in conn.calls]
    assert "current_fund_facts" not in count
    assert "PARTITION BY fam_key, amc_id, scheme_type, scheme_category" in page
    assert "WHERE rn = 1" in page
    assert "f.in_scope" in page and "f.plan_type = 'REGULAR'" in page
    if sort in ("name", "unknown"):
        assert page.index("LIMIT %(per)s OFFSET %(off)s") < page.index("FROM mf.current_fund_facts")
        assert "WHERE amfi_scheme_code = s.amfi_scheme_code" in page
        assert "OFFSET 0\n            ) ff ON true" in page
    else:
        assert page.index("LEFT JOIN mf.current_fund_facts ff") < page.index("LIMIT %(per)s OFFSET %(off)s")
        assert "WHERE amfi_scheme_code = s.amfi_scheme_code" not in page
    assert page.count("LIMIT %(per)s OFFSET %(off)s") == 1
    assert conn.calls[-1][1] == {"q": "%SBI%", "qeq": "SBI", "per": 2, "off": 4}


def test_page_serialization_preserves_zero_null_and_dates():
    row = {"amfi_scheme_code": 1, "latest_nav": Decimal("0"), "latest_nav_date": date(2026, 9, 30), "aum": Decimal("0"), "expense_ratio": None, "return_5year": Decimal("-2.5")}
    class Scalar(Connection):
        def execute(self, sql, params):
            self.calls.append((sql, dict(params)))
            return Rows([dict(row)])
    for function in (queries.list_funds, queries.list_fund_families):
        out = function(Scalar(), per_page=1)["results"][0]
        assert out == {**row, "latest_nav": 0.0, "latest_nav_date": "2026-09-30", "aum": 0.0, "return_5year": -2.5}


def test_family_name_page_combines_exact_baseline_and_overlay_values(monkeypatch):
    monkeypatch.setattr(queries, "_family_page_projection_matches", lambda conn: True)
    codes = [1, 2, 3, 4, 5]

    class FastPage(Connection):
        def execute(self, sql, params):
            self.calls.append((sql, dict(params)))
            if len(self.calls) == 1:
                class Count:
                    def fetchone(self):
                        return {"n": 5}
                return Count()
            if len(self.calls) == 2:
                return Rows([{"amfi_scheme_code": code, "latest_nav": Decimal("1"),
                              "latest_nav_date": date(2026, 12, 21), "aum": None,
                              "expense_ratio": None, "return_5year": None} for code in codes])
            if len(self.calls) == 3:
                return Rows([
                    {"amfi_scheme_code": 1, "aum": Decimal("100"), "expense_ratio": Decimal("1"), "return_5year": Decimal("2")},
                    {"amfi_scheme_code": 2, "aum": Decimal("300"), "expense_ratio": Decimal("3"), "return_5year": Decimal("4")},
                    {"amfi_scheme_code": 5, "aum": Decimal("0"), "expense_ratio": None, "return_5year": None},
                ])
            if len(self.calls) == 4:
                return Rows([{"code": 1, "aum": Decimal("200")},
                             {"code": 2, "aum": None},
                             {"code": 3, "aum": Decimal("400")},
                             {"code": 5, "aum": Decimal("0")}])
            raise AssertionError("unexpected query")

    conn = FastPage()
    result = queries.list_fund_families(conn, sort="name", per_page=5)
    assert result["total"] == 5
    rows = result["results"]
    assert [row["aum"] for row in rows] == [200.0, 300.0, 400.0, None, 0.0]
    assert [row["expense_ratio"] for row in rows] == [1.0, 3.0, None, None, None]
    assert [row["return_5year"] for row in rows] == [2.0, 4.0, None, None, None]
    assert all(row["latest_nav_date"] == "2026-12-21" for row in rows)
    assert "current_fund_facts" not in conn.calls[1][0]
    assert conn.calls[2][1] == conn.calls[3][1] == {"codes": codes}
    assert "FROM mf_live_facts.selected_fields" in conn.calls[3][0]
    assert "WHERE field='aum'" in conn.calls[3][0]


def test_family_projection_guard_rejects_definition_drift(monkeypatch):
    definitions = {"resolved": "SELECT 1", "baseline": "SELECT 2", "overlay": "SELECT 3", "selected": "SELECT 4"}
    # pg_get_viewdef's spelling changes when the API's mf,public search_path
    # makes a reference to mf.fund_facts unqualified. Admit only that second
    # pinned spelling for baseline; other view drift must still stop.
    mf_path_baseline = "SELECT * FROM fund_facts"
    monkeypatch.setattr(queries, "_FAMILY_PAGE_PROJECTION_HASHES", {
        name: hashlib.sha256(value.encode()).hexdigest()
        for name, value in definitions.items()
    })
    monkeypatch.setattr(queries, "_FAMILY_PAGE_BASELINE_MF_PATH_HASH",
                        hashlib.sha256(mf_path_baseline.encode()).hexdigest())

    class DefinitionConnection:
        def execute(self, sql, params):
            assert "pg_get_viewdef" in sql and params == {}
            return self

        def fetchone(self):
            return definitions

    conn = DefinitionConnection()
    assert queries._family_page_projection_matches(conn)
    definitions["baseline"] = mf_path_baseline
    assert queries._family_page_projection_matches(conn)
    definitions["baseline"] = "SELECT * FROM different_facts"
    assert not queries._family_page_projection_matches(conn)
    definitions["baseline"] = mf_path_baseline
    definitions["overlay"] = "SELECT changed"
    assert not queries._family_page_projection_matches(conn)


def test_risk_map_materializes_current_category_and_eligible_peers_before_aum():
    class Risk(Connection):
        def execute(self, sql, params):
            self.calls.append((sql, dict(params)))
            if len(self.calls) == 1:
                class Subject:
                    def fetchone(self):
                        return {"amfi_scheme_code": 1, "scheme_name": "Fund", "sebi_category_name": "Current category", "aum": None}
                return Subject()
            return Rows([])
    conn = Risk()
    assert queries.risk_reward(conn, 1) == {"code": 1, "category": "Current category", "points": [], "refreshed": False}
    sql, params = conn.calls[1]
    assert "WITH peers AS MATERIALIZED" in sql
    assert "JOIN mf.current_fund_facts category" in sql
    assert "category.sebi_category_name = %(cat)s" in sql
    assert "mf.fund_facts" not in sql  # No bypass to stale, unoverlaid categories.
    assert "f.in_scope AND NOT f.is_defunct" in sql
    assert queries._plan_predicate() in sql
    assert queries._comparison_eligible_predicate("f") in sql
    assert sql.index("FROM peers") < sql.index("WHERE amfi_scheme_code = peers.amfi_scheme_code")
    assert "OFFSET 0\n        ) ff ON true" in sql
    assert "ORDER BY peers.annual_vol" in sql
    assert params == {"cat": "Current category"}
