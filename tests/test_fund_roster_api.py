"""The supplemental GET is registered on the serving private composition."""

from contextlib import nullcontext
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

from fastapi import HTTPException
from fastapi.testclient import TestClient
import pytest

from mfdataindia.api import fund_roster
from mfdataindia.nse.read_app import create_enabled_app
from test_plan_scope import scope_db as scope_db


def test_fund_roster_contract_export_matches_serving_factory():
    root = Path(__file__).resolve().parents[1]
    subprocess.run([sys.executable, "scripts/export_fund_roster_openapi.py", "--check"],
                   cwd=root, check=True)


def test_fund_roster_requires_regular_scope_and_revision_before_reading(monkeypatch):
    app = create_enabled_app("offline")
    client = TestClient(app)
    for query in ("", "?scope=direct", "?scope=regular&plan=all", "?scope=regular&limit=101",
                  "?scope=regular&after_code=900200", "?scope=regular&expected_revision=bad"):
        assert client.get(fund_roster.PATH + query).status_code == 422
    assert client.post(fund_roster.PATH).status_code == 405

    events = []
    conn = SimpleNamespace(transaction=lambda: nullcontext(), execute=events.append)
    app.state.db_pool = SimpleNamespace(connection=lambda: nullcontext(conn))

    def page(connection, query):
        assert connection is conn
        assert events[0] == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
        assert query.scope == "regular" and query.amc == "SBI Mutual Fund"
        return {"scope": "regular", "amc": query.amc, "catalogue_revision": "a" * 64,
                "total": 0, "items": [], "next_after_code": None}

    monkeypatch.setattr(fund_roster, "read_page", page)
    response = client.get(fund_roster.PATH, params={"scope": "regular", "amc": "SBI Mutual Fund"})
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["total"] == 0


@pytest.mark.postgres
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
