"""The supplemental GET is registered on the serving private composition."""

from contextlib import nullcontext
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

from fastapi.testclient import TestClient

from mfdataindia.api import fund_roster
from mfdataindia.nse.read_app import create_enabled_app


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
