"""Only the family list normalizes view-definition rendering inside its read."""

from contextlib import contextmanager

from fastapi.testclient import TestClient

from mfdataindia.api import app as app_module


def test_family_list_uses_transaction_local_canonical_search_path(monkeypatch):
    calls = []

    class Connection:
        @contextmanager
        def transaction(self):
            calls.append("BEGIN")
            yield
            calls.append("COMMIT")

        def execute(self, sql):
            calls.append(sql)

    class Pool:
        def __init__(self, **kwargs):
            self.conn = Connection()

        def open(self):
            pass

        def wait(self, timeout):
            pass

        def close(self):
            pass

        @contextmanager
        def connection(self):
            yield self.conn

    def family(conn, **kwargs):
        if kwargs["sort"] == "name":
            assert calls[-2:] == [
                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY",
                "SET LOCAL search_path TO pg_catalog, public",
            ]
        else:
            assert calls[-1] == "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
        assert kwargs["plan"] == "regular"
        return {"total": 0, "page": 1, "per_page": 50, "results": []}

    monkeypatch.setattr(app_module, "ConnectionPool", Pool)
    monkeypatch.setattr(app_module.queries, "list_fund_families", family)
    monkeypatch.setattr(app_module.queries, "stats", lambda conn: {"dataset_version": 1})
    app = app_module.create_app("postgresql://unused:unused@127.0.0.1:1/unused")
    with TestClient(app) as client:
        response = client.get("/api/fund-families?plan=regular&live=true&sort=name&per_page=50&page=1")
        assert response.status_code == 200
        assert response.json()["results"] == []
        start = len(calls)
        other_sort = client.get("/api/fund-families?plan=regular&sort=aum")
        assert other_sort.status_code == 200
        assert calls[start:] == [
            "BEGIN", "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY", "COMMIT"
        ]
        start = len(calls)
        stats = client.get("/api/stats")
        assert stats.status_code == 200
        assert calls[start:] == [
            "BEGIN", "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY", "COMMIT"
        ]
