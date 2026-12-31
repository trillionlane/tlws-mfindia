"""Synthetic complete snapshot, drift, private output and independent trust tests."""

from contextlib import contextmanager
from copy import deepcopy
from datetime import date, datetime
import pytest
from mfdataindia.tagging import run_authority as a, policy
from mfdataindia.tagging import systemwide_runtime as r
from test_tagging_systemwide_runtime import fixture, NOW


def rows():
    return [
        dict(
            code=c,
            amc_id=1,
            amc="Synthetic AMC",
            scheme_name="Synthetic Fund",
            scheme_type="Open Ended Schemes",
            scheme_category="Equity Scheme - Large Cap Fund",
            category_source="AMFI",
            plan_type=plan,
            plan_source="AMFI",
            option_type="Growth",
            is_etf=False,
            in_scope=True,
            last_seen="2026-12-30",
            group_key="synthetic-group",
            family_id="11111111-1111-4111-8111-111111111111",
            durable_family_id="11111111-1111-4111-8111-111111111111",
        )
        for c, plan in [(101, "REGULAR"), (102, "DIRECT")]
    ]


class DB:
    def __init__(self):
        self.calls, self.rollbacks, self.connections, self.drift = [], 0, 0, False

    def attest(self):
        return {"source": "pinned-db-source", "identity": "mfdata_verified_reader"}

    @contextmanager
    def connection(self):
        self.connections += 1
        yield self

    def execute(self, sql):
        assert sql == "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY"
        self.calls.append(sql)

    def rollback(self):
        self.rollbacks += 1

    def read(self, sql, bound):
        self.calls.append(sql)
        assert bound <= policy.MAX_FUNDS + 1
        if sql == a.IDENTITY_SQL:
            return [
                {
                    "current_user": "mfdata_verified_reader",
                    "read_only": "on",
                    "isolation": "repeatable read",
                }
            ]
        if sql == a.REVISION_SQL:
            return [
                {
                    "dataset_version": 176 if self.drift and self.connections == 2 else 175,
                    "nav_last": "2026-12-30",
                    "source_content_hash": "a" * 64,
                }
            ]
        keys = {"code", "group_key", "family_id", "durable_family_id"}
        return [
            {
                k: v
                for k, v in row.items()
                if (k in keys if sql == a.source_evidence.FAMILY_SQL else k not in keys - {"code"})
            }
            for row in rows()
        ]


class API:
    def __init__(self):
        prepared = policy.prepare(rows())
        self.snapshot = prepared["snapshot_id"]
        self.funds = [
            {
                "code": c,
                "state": "found",
                "assessments": [x for x in prepared["assessments"] if x["code"] == c],
            }
            for c in (101, 102)
        ]
        self.calls, self.fault = [], None

    def attest(self):
        return {"source": "pinned-authenticated-api", "identity": "fixed-reader"}

    def get(self, path, params, **bounds):
        self.calls.append((path, params))
        assert bounds == {"max_bytes": 2_000_000, "timeout": 30}
        if path == a.ROUTES[0]:
            result = {"dataset_version": 175, "source_content_hash": "a" * 64}
            if self.fault == "revision" and len(self.calls) > 3:
                result["dataset_version"] = 176
        elif path == a.ROUTES[1]:
            result = {
                "snapshot_id": self.snapshot,
                "published_funds": 2,
                "policy_version": policy.VERSION,
            }
            if self.fault == "snapshot" and len(self.calls) > 3:
                result["snapshot_id"] = "b" * 64
        else:
            result = {
                "snapshot_id": self.snapshot,
                "limit": 50,
                "funds": deepcopy(self.funds),
                "next_cursor": None,
            }
            if self.fault == "missing":
                result["funds"].pop()
            if self.fault == "duplicate":
                result["funds"][1] = result["funds"][0]
            if self.fault == "dimension":
                result["funds"][0]["assessments"].pop()
            if self.fault == "family":
                result["funds"][0]["assessments"][0]["family_id"] = (
                    "22222222-2222-4222-8222-222222222222"
                )
            if self.fault == "cursor":
                result["next_cursor"] = "unexpected"
        return r.canonical(result)


def enroll(monkeypatch, db, api):
    monkeypatch.setattr(
        a, "ENROLLED_CAPTURE_PROFILE", {"db_transport": db.attest(), "api_transport": api.attest()}
    )


def test_capture_complete_all_plans_private_snapshot(monkeypatch, tmp_path):
    db, api = DB(), API()
    enroll(monkeypatch, db, api)
    receipt = a.capture(db, api, tmp_path)
    assert receipt["canonical_codes"] == 2 and receipt["dataset_version"] == 175
    assert db.rollbacks == db.connections == 2
    assert all(p.stat().st_mode & 0o777 == 0o600 for p in tmp_path.iterdir())
    assert r.sha((tmp_path / "TAGS.private.json").read_bytes()) == receipt["tag_capture_sha256"]


@pytest.mark.parametrize(
    "fault", ["revision", "snapshot", "missing", "duplicate", "dimension", "family", "cursor"]
)
def test_capture_drift_and_incomplete_never_receipted(monkeypatch, tmp_path, fault):
    db, api = DB(), API()
    enroll(monkeypatch, db, api)
    api.fault = fault
    with pytest.raises((ValueError, KeyError)):
        a.capture(db, api, tmp_path)
    assert not (tmp_path / "AUTHORITY.private.json").exists()
    assert db.rollbacks >= 1


def test_db_drift_and_unproved_transport(monkeypatch, tmp_path):
    db, api = DB(), API()
    enroll(monkeypatch, db, api)
    db.drift = True
    with pytest.raises(ValueError, match="DB_DRIFT"):
        a.capture(db, api, tmp_path)
    monkeypatch.setattr(api, "attest", lambda: {"source": "localhost"})
    with pytest.raises(ValueError, match="TRANSPORT_AUTHORITY"):
        a.capture(db, api, tmp_path)


def approval(monkeypatch):
    ready, raw, profile, *_ = fixture()
    record = dict(
        format="mfdata-independent-ready-approval-v1",
        writer="admin@trillionlane.in",
        ready_sha256=r.sha(raw),
        operation_id=ready["operation_id"],
        job=ready["job"],
        window_start=ready["window_start"],
        window_end=ready["window_end"],
    )
    encoded = r.canonical(record)
    profile.update(
        approval_authority={"source": "fixed-authority"},
        approval_locator={"bucket": "synthetic-authority", "name": "fixed"},
        approval_selectors={"generation": "42", "size": len(encoded), "sha256": r.sha(encoded)},
        authority_policy_receipt_sha256="8" * 64,
        policy_valid_until="2026-12-30T12:30:00Z",
        pack_operator_identity="private-pack-writer",
        approval_writer="admin@trillionlane.in",
        operator_identity="operator",
    )

    class Authority:
        def attest(self):
            return {"source": "fixed-authority"}

        def read_immutable(self, locator, max_bytes):
            assert locator == profile["approval_locator"] and max_bytes == 32768
            return encoded, dict(
                profile["approval_selectors"],
                **profile["approval_locator"],
                temporaryHold=True,
                policy_receipt_sha256="8" * 64,
                policy_valid_until="2026-12-30T12:30:00Z",
            )

    adapter = Authority()
    monkeypatch.setattr(a, "ENROLLED_APPROVAL_AUTHORITY", adapter)
    return ready, raw, profile, adapter


def test_independent_approval(monkeypatch):
    ready, raw, profile, _ = approval(monkeypatch)
    assert a.approve(raw, profile, NOW, profile["approval_selectors"]) == ready


@pytest.mark.parametrize(
    "fault", ["missing", "writer", "digest", "generation", "expired", "authority"]
)
def test_approval_fails_closed(monkeypatch, fault):
    ready, raw, profile, adapter = approval(monkeypatch)
    if fault == "missing":
        monkeypatch.setattr(a, "ENROLLED_APPROVAL_AUTHORITY", None)
    elif fault == "writer":
        profile["operator_identity"] = profile["approval_writer"]
    elif fault == "digest":
        raw = raw[:-1] + b" "
    elif fault == "generation":
        adapter.read_immutable = lambda *args, **kwargs: (b"{}", {"generation": "43"})
    elif fault == "authority":
        adapter.attest = lambda: {"source": "operator-self-assertion"}
    else:
        from datetime import timedelta

        with pytest.raises(ValueError):
            a.approve(raw, profile, NOW + timedelta(days=1), profile["approval_selectors"])
        return
    with pytest.raises(ValueError):
        a.approve(raw, profile, NOW, profile["approval_selectors"])


def test_collision_and_fsync_failure_preserve_no_success(tmp_path, monkeypatch):
    a.store(tmp_path, "fixed.json", b"{}")
    with pytest.raises(FileExistsError):
        a.store(tmp_path, "fixed.json", b"changed")
    monkeypatch.setattr(a.os, "fsync", lambda fd: (_ for _ in ()).throw(OSError("synthetic")))
    with pytest.raises(OSError):
        a.store(tmp_path, "partial.json", b"{}")
    assert (tmp_path / "partial.json").exists()


def test_denied_source_column_rolls_back_and_does_not_retry(monkeypatch, tmp_path):
    db, api = DB(), API()
    enroll(monkeypatch, db, api)
    original = db.read

    def denied(sql, bound):
        if sql == a.REVISION_SQL:
            raise PermissionError("synthetic42501")
        return original(sql, bound)

    monkeypatch.setattr(db, "read", denied)
    with pytest.raises(PermissionError):
        a.capture(db, api, tmp_path)
    assert db.connections == db.rollbacks == 1 and not api.calls
    assert not list(tmp_path.iterdir())


def test_capture_deadline_stops_without_authority_receipt(monkeypatch, tmp_path):
    db, api = DB(), API()
    enroll(monkeypatch, db, api)
    ticks = iter([0, 1801])
    monkeypatch.setattr(a.time, "monotonic", lambda: next(ticks))
    with pytest.raises(ValueError, match="CAPTURE_DEADLINE"):
        a.capture(db, api, tmp_path)
    assert db.rollbacks == 1 and not api.calls


@pytest.mark.parametrize(
    "nav_last,expected",
    [
        (date(2026, 12, 30), "2026-12-30"),
        (None, None),
    ],
)
def test_capture_native_postgres_date_and_null_are_canonical(
    monkeypatch, tmp_path, nav_last, expected
):
    db, api = DB(), API()
    enroll(monkeypatch, db, api)
    original = db.read

    def native_read(sql, bound):
        result = original(sql, bound)
        if sql == a.REVISION_SQL:
            result[0]["nav_last"] = nav_last
        return result

    monkeypatch.setattr(db, "read", native_read)
    receipt = a.capture(db, api, tmp_path)
    raw = (tmp_path / "CENSUS.private.json").read_bytes()
    assert r.decode(raw)["state"]["nav_last"] == expected
    assert receipt["full_census_sha256"] == r.sha(raw)
    assert (tmp_path / "AUTHORITY.private.json").exists()
    assert db.connections == db.rollbacks == 2


@pytest.mark.parametrize("nav_last", [True, 20261230, "2026-02-30", datetime(2026, 12, 30)])
def test_non_date_nav_values_stop_without_authority_receipt(monkeypatch, tmp_path, nav_last):
    db, api = DB(), API()
    enroll(monkeypatch, db, api)
    original = db.read

    def invalid_read(sql, bound):
        result = original(sql, bound)
        if sql == a.REVISION_SQL:
            result[0]["nav_last"] = nav_last
        return result

    monkeypatch.setattr(db, "read", invalid_read)
    with pytest.raises(ValueError, match="DB_NAV_DATE"):
        a.capture(db, api, tmp_path)
    assert db.rollbacks == 1 and not api.calls
    assert not (tmp_path / "AUTHORITY.private.json").exists()


def test_distinct_published_snapshot_preserves_original_records(monkeypatch, tmp_path):
    db, api = DB(), API()
    local = api.snapshot
    api.snapshot = "b" * 64
    for fund in api.funds:
        for record in fund["assessments"]:
            record["snapshot_id"] = api.snapshot
    originals = deepcopy(api.funds)
    enroll(monkeypatch, db, api)
    receipt = a.capture(db, api, tmp_path)
    assert receipt["snapshot_id"] == api.snapshot != receipt["local_policy_snapshot_id"] == local
    captured = r.decode((tmp_path / "TAGS.private.json").read_bytes())
    assert captured["funds"] == originals


@pytest.mark.parametrize(
    "field,value",
    [
        ("evidence_hash", "b" * 64),
        ("as_of", "2026-12-29"),
        ("family_id", "22222222-2222-4222-8222-222222222222"),
    ],
)
def test_distinct_snapshot_does_not_waive_other_semantic_drift(monkeypatch, tmp_path, field, value):
    db, api = DB(), API()
    api.snapshot = "b" * 64
    for fund in api.funds:
        for record in fund["assessments"]:
            record["snapshot_id"] = api.snapshot
    api.funds[0]["assessments"][0][field] = value
    enroll(monkeypatch, db, api)
    with pytest.raises(ValueError):
        a.capture(db, api, tmp_path)
    assert not (tmp_path / "AUTHORITY.private.json").exists()
