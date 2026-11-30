"""Provider-free unit proof for SIP27 preparation and transaction outcomes."""

from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from psycopg.pq import TransactionStatus

from mfdataindia.nse import contract as c
from mfdataindia.nse import sip27, sip27_store, store


SOURCE = (Path(__file__).parent / "fixtures/nse_sip27/source.psv").read_bytes()
PROVENANCE = {
    "environment": "SYNTHETIC_TEST",
    "filename": "source.psv",
    "capture": "OFFLINE_FIXTURE",
}
RETRIEVED = "2026-11-29T13:13:27.123456Z"
PG_TEST_SOURCE = (
    Path(__file__).parent / "test_nse_sip27_storage_postgres.py"
).read_text()


def prepared(raw=SOURCE, **changes):
    values = {
        "source_date": "2026-11-29",
        "retrieved_at": RETRIEVED,
        "provenance": PROVENANCE,
    }
    values.update(changes)
    return sip27_store.prepare(raw, **values)


def test_prepare_is_deterministic_and_keeps_date_retrieval_and_literals_distinct():
    first = prepared()
    second = prepared()
    assert first == second
    assert first.source.outcome == sip27.ACCEPTED
    assert first.source_date == "2026-11-29"
    assert first.retrieved_at == RETRIEVED
    assert first.retrieved_at_utc.isoformat() == "2026-11-29T13:13:27.123456+00:00"
    assert first.source.occurrences[0].cells == first.source.occurrences[1].cells
    assert first.source.occurrences[0].row_ordinal == 1
    assert first.source.occurrences[1].row_ordinal == 2
    assert first.snapshot_id and first.snapshot_hash


def test_role_password_ddl_uses_escaped_sql_literal_not_bound_parameter():
    assert '"CREATE ROLE {} LOGIN PASSWORD {} NOINHERIT NOSUPERUSER "' in PG_TEST_SOURCE
    assert "sql.Literal(role_password)" in PG_TEST_SOURCE
    assert "LOGIN PASSWORD %s" not in PG_TEST_SOURCE


def test_denied_role_acl_probe_uses_catalogue_oid_without_schema_resolution():
    assert "has_table_privilege(current_user,c.oid,'SELECT')" in PG_TEST_SOURCE
    assert "current_user,c.oid,'SELECT') AS allowed" in PG_TEST_SOURCE
    assert "has_table_privilege(current_user,%s,'SELECT')" not in PG_TEST_SOURCE


def test_prepare_copies_provenance_and_binds_retrieval_without_changing_snapshot():
    provenance = deepcopy(PROVENANCE)
    first = prepared(provenance=provenance)
    provenance["filename"] = "changed-after-prepare.psv"
    assert first.provenance == PROVENANCE

    later = prepared(retrieved_at="2026-11-29T14:13:27.123456Z")
    assert later.artifact_id != first.artifact_id
    assert later.snapshot_id == first.snapshot_id


def test_unsupported_layout_has_artifact_identity_but_no_snapshot_identity():
    held = prepared(SOURCE.replace(b"SCHEME_NAME", b"SCHEME_TITLE", 1))
    assert held.source.outcome == sip27.HELD
    assert held.source.reason == "SIP27_UNSUPPORTED_HEADER"
    assert held.artifact_id
    assert held.snapshot_id is None and held.snapshot_hash is None


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"source_date": "29-11-2026"}, "SIP27_SOURCE_DATE_INVALID"),
        ({"retrieved_at": "2026-11-29T13:13:27"}, "SIP27_RETRIEVED_AT_INVALID"),
        ({"provenance": []}, "SIP27_PROVENANCE_INVALID"),
        ({"provenance": {"invalid": float("nan")}}, "SIP27_PROVENANCE_INVALID"),
    ],
)
def test_prepare_rejects_ambiguous_metadata(changes, reason):
    with pytest.raises(c.ImportError, match=reason):
        prepared(**changes)


def test_validation_recomputes_every_bound_input():
    plan = prepared()
    changed = sip27_store.Publication(
        **{**plan.__dict__, "artifact_hash": "f" * 64}
    )
    with pytest.raises(c.ImportError, match="SIP27_PUBLICATION_DIFFERS"):
        sip27_store._validate(changed)


@pytest.mark.parametrize(
    "value",
    [
        (None, 1),
        (str(uuid4()), 0),
        ("not-a-uuid", 1),
        [None, 0],
    ],
)
def test_expected_head_requires_exact_uuid_generation_pair(value):
    with pytest.raises(c.ImportError, match="SIP27_EXPECTED_HEAD_INVALID"):
        sip27_store._expected_pair(value)


def test_publish_delegates_once_and_preserves_commit_unknown(monkeypatch):
    plan = prepared()
    operation_id = str(uuid4())
    calls = []

    def fail_once(*args, **kwargs):
        calls.append((args, kwargs))
        raise store.OutcomeError(
            {
                "format": "nse01-import-result-v1",
                "operation_id": operation_id,
                "state": "COMMIT_UNKNOWN",
                "effect": "UNKNOWN",
                "disposition": "INSPECT_ONLY",
                "reason": "DATABASE_OPERATION_FAILED",
            }
        )

    monkeypatch.setattr(store, "_publish_transaction", fail_once)
    with pytest.raises(store.OutcomeError) as caught:
        sip27_store.publish(object(), plan, operation_id, expected_head=(None, 0))
    assert len(calls) == 1
    assert caught.value.report["format"] == sip27_store.PROFILE
    assert caught.value.report["family"] == "SIP"
    assert caught.value.report["state"] == "COMMIT_UNKNOWN"
    assert caught.value.report["disposition"] == "INSPECT_ONLY"


class TransactionConnection:
    def __init__(self, *, commit_error=False):
        self.info = SimpleNamespace(transaction_status=TransactionStatus.IDLE)
        self.commit_error = commit_error
        self.commits = 0
        self.rollbacks = 0

    def execute(self, _statement, _params=None):
        return None

    def commit(self):
        self.commits += 1
        if self.commit_error:
            raise RuntimeError("ambiguous transport")

    def rollback(self):
        self.rollbacks += 1


def staged(*_args, **_kwargs):
    return {"state": "PUBLISHED", "receipt": {"operation_id": "synthetic"}}


def test_transaction_helper_keeps_ambiguous_commit_inspect_only():
    conn = TransactionConnection(commit_error=True)
    with pytest.raises(store.OutcomeError) as caught:
        store._publish_transaction(
            conn,
            object(),
            None,
            str(uuid4()),
            expected_head=(None, 0),
            stage=staged,
            readback=lambda *_: None,
        )
    assert conn.commits == 1 and conn.rollbacks == 0
    assert caught.value.report["state"] == "COMMIT_UNKNOWN"
    assert caught.value.report["effect"] == "UNKNOWN"
    assert caught.value.report["disposition"] == "INSPECT_ONLY"


def test_transaction_helper_keeps_known_commit_when_readback_fails():
    conn = TransactionConnection()

    def failed_readback(*_args):
        raise c.ImportError("SIP27_RECEIPT_READBACK_DIFFERS")

    with pytest.raises(store.OutcomeError) as caught:
        store._publish_transaction(
            conn,
            object(),
            None,
            str(uuid4()),
            expected_head=(None, 0),
            stage=staged,
            readback=failed_readback,
        )
    assert conn.commits == 1 and conn.rollbacks == 0
    assert caught.value.report["state"] == "COMMITTED_UNVERIFIED"
    assert caught.value.report["effect"] == "COMMITTED_UNVERIFIED"
    assert caught.value.report["disposition"] == "INSPECT_ONLY"


def test_transaction_helper_reports_confirmed_precommit_rollback():
    conn = TransactionConnection()

    def failed_stage(*_args, **_kwargs):
        raise c.ImportError("SIP27_HEAD_CHANGED")

    with pytest.raises(store.OutcomeError) as caught:
        store._publish_transaction(
            conn,
            object(),
            None,
            str(uuid4()),
            expected_head=(None, 0),
            stage=failed_stage,
            readback=lambda *_: None,
        )
    assert conn.commits == 0 and conn.rollbacks == 1
    assert caught.value.report["state"] == "PUBLICATION_ROLLED_BACK"
    assert caught.value.report["effect"] == "ROLLBACK_CONFIRMED"
