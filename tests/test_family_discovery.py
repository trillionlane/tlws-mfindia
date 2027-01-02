"""Closed V2 request boundary and immutable exact taxonomy; zero database calls."""

from contextlib import nullcontext
import hashlib
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

from mfdataindia.api import family_discovery as f
from mfdataindia.nse.read_app import create_enabled_app

ROOT = Path(__file__).resolve().parents[1]


def empty():
    m = f.taxonomy()
    return {
        "plan": "regular",
        "total": 0,
        "page": 1,
        "per_page": 50,
        "sort": "name",
        "results": [],
        "broad_family_counts": {**{k: 0 for k in m["labels"]}, "unmapped": 0},
        "broad_family_labels": m["labels"],
        "category_facets": f._category_counts(m, [])[1],
        "mapping_version": m["mapping_version"],
        "mapping_sha256": f.MAPPING_SHA256,
        "catalogue_revision": "a" * 64,
        "catalogue_dataset_version": 129,
        "snapshot_semantics": "CATALOGUE_CHANGE_DETECTOR_NOT_HELD_CROSS_PAGE_SNAPSHOT",
    }


def test_supplemental_contract_export_is_pinned():
    subprocess.run(
        [sys.executable, "scripts/export_family_discovery_openapi.py", "--check"],
        cwd=ROOT,
        check=True,
    )
    response = f.FamilyDiscoveryPage.model_json_schema()
    assert "category_facets" in response["required"]
    facets = response["$defs"]["FamilyDiscoveryCategoryFacets"]
    assert set(facets["required"]) == set(facets["properties"]) == {"groups", "pairs"}
    assert "before both broad_family and category" in response["properties"][
        "broad_family_counts"
    ]["description"]
    group = response["$defs"]["FamilyDiscoveryCategoryGroup"]["properties"]
    assert any(value.get("const") == "unmapped" for value in group["broad_family"]["anyOf"])
    pair = response["$defs"]["FamilyDiscoveryCategoryPair"]
    assert pair["properties"]["origin"]["enum"] == ["pinned", "observed_unmapped"]
    assert {"scheme_type", "scheme_category", "source_scheme_type", "family_count"} <= set(
        pair["required"]
    )


@pytest.mark.parametrize(
    "query",
    [
        "?plan=all",
        "?plan=direct",
        "?per_page=51",
        "?per_page=0",
        "?page=0",
        "?sort=random",
        "?broad_family=keyword",
        "?tags=green",
        "?collection=retirement",
        "?expected_revision=bad",
        "?q=",
        "?option=direct",
        "?page=1&page=2",
    ],
)
def test_rejects_before_any_pool_read(query, monkeypatch):
    app = create_enabled_app("offline")
    app.state.db_pool = SimpleNamespace(
        connection=lambda: pytest.fail("must reject before database")
    )
    client = TestClient(app)
    assert client.get(f.PATH + query).status_code == 422
    assert client.post(f.PATH).status_code == 405


def test_private_composition_reuses_readonly_runner_and_preserves_old_routes(monkeypatch):
    app = create_enabled_app("offline")
    events = []
    conn = SimpleNamespace(transaction=lambda: nullcontext(), execute=events.append)
    app.state.db_pool = SimpleNamespace(connection=lambda: nullcontext(conn))

    def page(connection, query):
        assert connection is conn and query.plan == "regular" and query.per_page == 50
        assert events[0] == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
        return empty()

    monkeypatch.setattr(f, "read_page", page)
    response = TestClient(app).get(f.PATH)
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert "/api/fund-families" in app.openapi()["paths"]
    assert "/api/internal/v1/fund-roster" in app.openapi()["paths"]
    old = app.openapi()["paths"]["/api/fund-families"]["get"]["parameters"]
    assert next(p for p in old if p["name"] == "per_page")["schema"]["maximum"] == 500


def test_exact_inventory_retains_distinct_index_etf_childrens_and_unmapped(tmp_path):
    mapping = f.taxonomy()
    entries = mapping["entries"]
    assert (
        len(entries) == 104
        and len({(e["scheme_type"], e["scheme_category"]) for e in entries}) == 104
    )
    assert sum(e["mapping_status"] == "unmapped" for e in entries) == 2
    assert {e["scheme_category"] for e in entries if e["mapping_status"] == "unmapped"} == {
        "Growth"
    }
    assert {e["broad_family"] for e in entries if e["mapping_status"] == "mapped"} == set(
        mapping["labels"]
    )
    children = [e for e in entries if "childrens_funds" in e["collections"]]
    assert {e["scheme_category"] for e in children} == {
        "Children’s Fund - Childrens' Fund",
        "Solution Oriented Scheme - Children’s Fund",
    }
    assert all("Retirement" not in e["scheme_category"] for e in children)
    assert all(
        mapping["source_to_stored_scheme_type"][e["source_scheme_type"]] == e["scheme_type"]
        for e in entries
    )
    raw = (ROOT / f.MAPPING_FILE).read_bytes()
    assert hashlib.sha256(raw).hexdigest() == f.MAPPING_SHA256
    path = tmp_path / "changed.json"
    path.write_bytes(raw + b" ")
    with pytest.raises(ValueError, match="MAPPING_DIFFERS"):
        f.taxonomy(path)


@pytest.mark.parametrize("bad", ["identity", "category_pair", "bound", "revision"])
def test_query_failure_is_closed_without_guessing_a_family(bad):
    class Conn:
        def execute(self, sql, parameters):
            assert "mf_identity.variant_families" in sql
            assert "f.plan_type = 'REGULAR'" in sql and "f.in_scope" in sql
            assert "GROUP BY scheme_type,scheme_category" in sql
            assert "count(DISTINCT tlws_mf_id)" in sql
            result = {
                "base_count": 1,
                "missing_links": int(bad == "identity"),
                "ambiguous_families": 0,
                "conflicting_category_families": int(bad == "category_pair"),
                "revision": "a" * 64,
            }
            if bad == "bound":
                result["base_count"] = f.MAX_VARIANTS + 1
            return SimpleNamespace(fetchone=lambda: result)

    with pytest.raises(HTTPException) as error:
        f.read_page(
            Conn(),
            f.FamilyDiscoveryQuery(expected_revision="b" * 64 if bad == "revision" else None),
        )
    assert error.value.status_code == (409 if bad == "revision" else 503)



def test_item_contract_requires_nullable_representative_nav_and_own_date():
    schema = f.FamilyDiscoveryItem.model_json_schema()
    for key, kind in (("latest_nav", "number"), ("latest_nav_date", "string")):
        assert key in schema["required"]
        assert {entry["type"] for entry in schema["properties"][key]["anyOf"]} == {
            kind, "null"
        }
    date_schema = schema["properties"]["latest_nav_date"]["anyOf"]
    assert next(item for item in date_schema if item["type"] == "string")["format"] == "date"
