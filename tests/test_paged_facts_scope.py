"""Page identity must bound derived-facts work without changing global sorts."""
import hashlib
import re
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


class RiskMap(Connection):
    """A recording connection for the risk map.

    Answers the subject read, then whatever ``subject`` and ``peers`` return.
    """

    def subject(self):
        return {"amfi_scheme_code": 7, "sebi_category_name": "Current category", "aum": Decimal("7.25")}

    def peers(self):
        return []

    def execute(self, sql, params):
        self.calls.append((sql, dict(params)))
        if len(self.calls) == 1:
            value = self.subject()

            class Subject:
                def fetchone(self):
                    return value
            return Subject()
        rows = self.peers()

        class Peers:
            def fetchall(self):
                return rows
        return Peers()


def test_risk_map_reads_the_subject_from_the_view_and_the_peers_aum_from_the_baseline():
    conn = RiskMap()
    assert queries.risk_reward(conn, 7) == {"code": 7, "category": "Current category", "points": [], "refreshed": False}
    (subject, subject_params), (sql, params) = conn.calls
    # The subject's own record is exactly the view's, category and AUM alike, in
    # one single-row read: paid once, whatever the view costs on this database.
    assert queries._SUBJECT in subject
    assert "LEFT JOIN mf.current_fund_facts ff" in subject and "ff.aum" in subject
    assert subject_params == {"code": 7}
    assert "WITH peers AS MATERIALIZED" in sql
    assert "JOIN mf.current_fund_facts category" in sql
    assert "category.sebi_category_name = %(cat)s" in sql
    assert "f.in_scope AND NOT f.is_defunct" in sql
    assert queries._plan_predicate() in sql
    assert queries._comparison_eligible_predicate("f") in sql
    # The peers' AUM is the baseline's, set-based from the table.
    assert "SELECT peers.*, b.aum" in sql and queries._PEERS_AUM in sql
    assert "JOIN LATERAL" not in sql and "OFFSET 0" not in sql
    assert "ORDER BY peers.annual_vol" in sql
    assert params == {"cat": "Current category"}
    # No live-facts graph is read anywhere, so no database needs the graph.
    assert "mf_live_facts" not in subject + sql


def materialized_ctes(statement):
    """(name, start, end) of each ``name AS MATERIALIZED (...)`` body, in order."""
    found = []
    for match in re.finditer(r"(\w+) AS MATERIALIZED\s*\(", statement):
        depth, index = 1, match.end()
        while depth:
            depth += {"(": 1, ")": -1}.get(statement[index], 0)
            index += 1
        found.append((match.group(1), match.end(), index - 1))
    return found


def test_risk_map_keeps_every_view_reference_out_of_the_peer_join():
    conn = RiskMap()
    queries.risk_reward(conn, 7)
    sql = conn.calls[1][0]
    # The one view the peers statement reads selects the set, inside the
    # materialised CTE; after it, the peers are joined to the plain table only.
    ctes = materialized_ctes(sql)
    assert [name for name, _, _ in ctes] == ["peers"]
    assert sql[ctes[0][1]:ctes[0][2]].count("mf.current_fund_facts") == 1
    final = sql[ctes[-1][2]:]
    assert "mf_live_facts" not in sql and "current_fund_facts" not in final
    assert final.count("mf.") == 1
    assert "LEFT JOIN mf.fund_facts b ON b.amfi_scheme_code = peers.amfi_scheme_code" in final
    assert "JOIN LATERAL" not in sql and "OFFSET 0" not in sql


def test_risk_map_gives_the_subject_the_views_aum_and_its_peers_the_baseline():
    class WithPeers(RiskMap):
        def subject(self):
            # The view: the overlaid AUM, 400.25, where the baseline says 300.
            return {"amfi_scheme_code": 1, "sebi_category_name": "Current category", "aum": Decimal("400.25")}

        def peers(self):
            return [
                {"amfi_scheme_code": 1, "scheme_name": "Self", "annual_vol": Decimal("12.5"),
                 "cagr": Decimal("18.2"), "max_drawdown": Decimal("-9.1"), "aum": Decimal("300")},
                {"amfi_scheme_code": 2, "scheme_name": "Peer", "annual_vol": Decimal("20"),
                 "cagr": Decimal("25"), "max_drawdown": Decimal("-30"), "aum": Decimal("1500.500000")},
                {"amfi_scheme_code": 3, "scheme_name": "No facts", "annual_vol": Decimal("22"),
                 "cagr": Decimal("21"), "max_drawdown": Decimal("-31"), "aum": None},
            ]

    points = queries.risk_reward(WithPeers(), 1)["points"]
    # The subject's own bubble is the view's exact number; its peers carry the
    # baseline, which is the bounded deviation the PR states.
    assert [(p["amfi_scheme_code"], p["aum"], p["self"]) for p in points] == [
        (1, 400.25, True), (2, 1500.5, False), (3, None, False)]


def test_risk_map_without_a_category_names_the_requested_code_and_reads_nothing_else():
    class NoCategory(RiskMap):
        def subject(self):
            return {"amfi_scheme_code": 7, "sebi_category_name": None, "aum": None}

    conn = NoCategory()
    assert queries.risk_reward(conn, 7) == {"code": 7, "category": None, "points": []}
    # The subject read alone: no peer statement is issued.
    assert len(conn.calls) == 1
