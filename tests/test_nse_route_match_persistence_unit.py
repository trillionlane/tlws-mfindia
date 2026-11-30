"""Provider-free protocol tests for route-match persistence composition."""

from copy import deepcopy
from types import SimpleNamespace
from uuid import uuid4

from psycopg.pq import TransactionStatus
import pytest

from mfdataindia.nse import contract as c
from mfdataindia.nse import route_match, route_match_persistence as persistence, store
from test_nse_route_match import inputs


def publication_inputs(*, expected_source=None, source_generation=0,
                       expected_match=None, match_generation=0):
    snapshot, canonical, issuers = inputs()
    snapshot["snapshot_id"] = str(uuid4())
    issuers["snapshot_id"] = snapshot["snapshot_id"]
    result = route_match.assess(snapshot, canonical, issuers)
    payload = {"result": result, "canonical": canonical, "issuer_references": issuers}
    plan = persistence.prepare(
        result,
        canonical,
        issuers,
        c.digest(payload),
        expected_source_snapshot_id=expected_source,
        expected_source_generation=source_generation,
        expected_match_run_id=expected_match,
        expected_match_generation=match_generation,
    )
    return plan, payload


def test_prepare_pins_complete_result_and_full_expected_pair():
    source, match = str(uuid4()), str(uuid4())
    first, payload = publication_inputs(
        expected_source=source,
        source_generation=7,
        expected_match=match,
        match_generation=11,
    )
    second = persistence.prepare(
        payload["result"],
        payload["canonical"],
        payload["issuer_references"],
        c.digest(payload),
        expected_source_snapshot_id=source,
        expected_source_generation=7,
        expected_match_run_id=match,
        expected_match_generation=11,
    )
    assert first == second
    assert first["match_run_id"] == second["match_run_id"]
    assert (first["expected_source_snapshot_id"], first["expected_source_generation"]) == (
        source,
        7,
    )
    assert (first["expected_match_run_id"], first["expected_match_generation"]) == (
        match,
        11,
    )


def test_prepare_rejects_unreviewed_or_nonconserving_result():
    _, payload = publication_inputs()
    changed = deepcopy(payload)
    changed["result"]["candidate_witness_links"].pop()
    with pytest.raises(c.ImportError, match="ROUTE_MATCH_PUBLICATION_UNREVIEWED"):
        persistence.prepare(
            changed["result"],
            changed["canonical"],
            changed["issuer_references"],
            c.digest(payload),
            expected_source_snapshot_id=None,
            expected_source_generation=0,
            expected_match_run_id=None,
            expected_match_generation=0,
        )
    with pytest.raises(c.ImportError, match="ROUTE_MATCH_RESULT_DIFFERS"):
        persistence.prepare(
            changed["result"],
            changed["canonical"],
            changed["issuer_references"],
            c.digest(changed),
            expected_source_snapshot_id=None,
            expected_source_generation=0,
            expected_match_run_id=None,
            expected_match_generation=0,
        )


def test_prepare_copies_inputs_and_rejects_partial_null_expected_pairs():
    plan, payload = publication_inputs()
    payload["result"]["assessments"].clear()
    assert plan["result"]["assessments"]
    good = deepcopy(plan["result"])
    canonical = deepcopy(plan["canonical"])
    issuers = deepcopy(plan["issuer_references"])
    reviewed = c.digest({"result": good, "canonical": canonical, "issuer_references": issuers})
    with pytest.raises(c.ImportError, match="ROUTE_MATCH_EXPECTED_PAIR_INVALID"):
        persistence.prepare(
            good,
            canonical,
            issuers,
            reviewed,
            expected_source_snapshot_id=None,
            expected_source_generation=1,
            expected_match_run_id=None,
            expected_match_generation=0,
        )


def test_publication_validation_recomputes_run_hash_and_rejects_empty_input():
    plan, payload = publication_inputs()
    changed = deepcopy(plan)
    changed["run_hash"] = "f" * 64
    changed["match_run_id"] = str(persistence.uuid5(persistence.NAMESPACE, changed["run_hash"]))
    with pytest.raises(c.ImportError, match="ROUTE_MATCH_RUN_ID_DIFFERS"):
        persistence._validate_publication(changed)

    empty = deepcopy(payload)
    empty["result"]["assessments"] = []
    with pytest.raises(c.ImportError, match="ROUTE_MATCH_RESULT_INVALID"):
        persistence.prepare(
            empty["result"],
            empty["canonical"],
            empty["issuer_references"],
            c.digest(empty),
            expected_source_snapshot_id=None,
            expected_source_generation=0,
            expected_match_run_id=None,
            expected_match_generation=0,
        )


def test_source_input_verification_preserves_every_occurrence_and_original_cell():
    plan, _ = publication_inputs()
    snapshot = plan["result"]["snapshot_id"]
    expected_rows = [
        {
            "row_ordinal": item["occurrence"]["row_ordinal"],
            "original_cells": list(item["fields"].values()),
        }
        for item in plan["result"]["assessments"]
    ]

    class SourceConnection:
        def __init__(self, rows):
            self.rows = rows

        def execute(self, statement, params=None):
            if "source_artifacts" in statement:
                return Row({"content_hash": plan["result"]["source_sha256"]})
            if "sch_rows" in statement:
                return Rows(self.rows)
            raise AssertionError(statement)

    persistence._verify_source_input(SourceConnection(expected_rows), plan, snapshot)
    changed = deepcopy(expected_rows)
    changed[0]["original_cells"][0] = "different"
    with pytest.raises(c.ImportError, match="ROUTE_MATCH_SOURCE_INPUT_DIFFERS"):
        persistence._verify_source_input(SourceConnection(changed), plan, snapshot)


class Row:
    def __init__(self, value=None):
        self.value = value

    def fetchone(self):
        return self.value


class Rows:
    def __init__(self, value):
        self.value = value

    def fetchall(self):
        return self.value


class CatalogueConnection:
    def __init__(self):
        self.responses = iter([
            Row({"nspname": "mf_nse", "owner": "mfdata_nse_owner", "acl": []}),
            Rows([{"relname": "route_match_fixture", "columns": [
                {"name": "required_value", "not_null": True},
                {"name": "optional_value", "not_null": False},
            ]}]),
            Rows([
                {"relation": "route_match_fixture", "conname": "required_value_not_null",
                 "contype": "n", "definition": "NOT NULL required_value"},
                {"relation": "route_match_fixture", "conname": "fixture_check",
                 "contype": "c", "definition": "CHECK (required_value <> '')"},
                {"relation": "route_match_fixture", "conname": "fixture_fkey",
                 "contype": "f", "definition": "FOREIGN KEY (required_value) REFERENCES x(y)"},
                {"relation": "route_match_fixture", "conname": "fixture_unique",
                 "contype": "u", "definition": "UNIQUE (required_value)"},
                {"relation": "route_match_fixture", "conname": "fixture_trigger",
                 "contype": "t", "definition": "TRIGGER DEFERRABLE"},
            ]),
            Rows([]),
            Rows([]),
        ])

    def execute(self, statement, params=None):
        return next(self.responses)


def test_catalogue_normalizes_only_pg18_duplicate_not_null_constraints():
    document = persistence._catalogue_document(CatalogueConnection())
    columns = document["relations"][0]["columns"]
    assert columns == [
        {"name": "required_value", "not_null": True},
        {"name": "optional_value", "not_null": False},
    ]
    assert [row["contype"] for row in document["constraints"]] == ["c", "f", "u", "t"]
    assert [row["conname"] for row in document["constraints"]] == [
        "fixture_check", "fixture_fkey", "fixture_unique", "fixture_trigger",
    ]


class PreflightConnection:
    def __init__(self, match_head, control):
        self.match_head = match_head
        self.control = control
        self.queries = []

    def execute(self, statement, params=None):
        normalized = " ".join(statement.split())
        self.queries.append(normalized)
        if "to_regclass('mf_nse.route_match_publication_control')" in normalized:
            return Row({"value": "mf_nse.route_match_publication_control"})
        if "FROM mf_nse.route_match_head" in normalized:
            return Row(self.match_head)
        if "FROM mf_nse.route_match_publication_control" in normalized:
            return Row(self.control)
        if "FROM mf_nse.route_match_operations" in normalized:
            return Row(None)
        raise AssertionError(normalized)


def heads(source, source_generation, match, match_generation):
    return (
        {"snapshot_id": source, "generation": source_generation},
        {
            "snapshot_id": source,
            "match_run_id": match,
            "source_generation": source_generation,
            "match_generation": match_generation,
        },
    )


def test_exact_pair_is_rejected_before_operation_or_noop_lookup(monkeypatch):
    source, match = str(uuid4()), str(uuid4())
    plan, _ = publication_inputs(
        expected_source=source,
        source_generation=3,
        expected_match=match,
        match_generation=4,
    )
    source_head, match_head = heads(source, 3, match, 4)
    source_head["generation"] = 99
    conn = PreflightConnection(match_head, {"mode": "PAIRED_REQUIRED"})
    monkeypatch.setattr(persistence, "verify", lambda conn, **kwargs: None)
    with pytest.raises(c.ImportError, match="ROUTE_MATCH_EXPECTED_PAIR_CHANGED"):
        persistence.preflight(conn, source_head, source, str(uuid4()), plan)
    assert not any("route_match_operations" in query for query in conn.queries)


def test_legacy_first_pair_accepts_current_source_and_empty_match_head(monkeypatch):
    source = str(uuid4())
    plan, _ = publication_inputs(
        expected_source=source,
        source_generation=3,
        expected_match=None,
        match_generation=0,
    )
    source_head = {"snapshot_id": source, "generation": 3}
    match_head = {
        "snapshot_id": None,
        "match_run_id": None,
        "source_generation": 0,
        "match_generation": 0,
    }
    conn = PreflightConnection(match_head, {"mode": "LEGACY_SOURCE_ONLY"})
    monkeypatch.setattr(persistence, "verify", lambda conn, **kwargs: None)
    context = persistence.preflight(
        conn, source_head, source, str(uuid4()), plan,
    )
    assert context["active"] is True
    assert any("route_match_operations" in query for query in conn.queries)


def test_legacy_first_pair_stale_source_fails_before_operation_lookup(monkeypatch):
    source = str(uuid4())
    plan, _ = publication_inputs(
        expected_source=source,
        source_generation=3,
        expected_match=None,
        match_generation=0,
    )
    match_head = {
        "snapshot_id": None,
        "match_run_id": None,
        "source_generation": 0,
        "match_generation": 0,
    }
    conn = PreflightConnection(match_head, {"mode": "LEGACY_SOURCE_ONLY"})
    monkeypatch.setattr(persistence, "verify", lambda conn, **kwargs: None)
    with pytest.raises(c.ImportError, match="ROUTE_MATCH_EXPECTED_PAIR_CHANGED"):
        persistence.preflight(
            conn,
            {"snapshot_id": str(uuid4()), "generation": 4},
            source,
            str(uuid4()),
            plan,
        )
    assert not any("route_match_operations" in query for query in conn.queries)


def test_paired_mode_rejects_old_caller_before_source_prior_lookup(monkeypatch):
    source, match = str(uuid4()), str(uuid4())
    source_head, match_head = heads(source, 1, match, 1)
    conn = PreflightConnection(match_head, {"mode": "PAIRED_REQUIRED"})
    monkeypatch.setattr(persistence, "verify", lambda conn, **kwargs: None)
    with pytest.raises(c.ImportError, match="PAIRED_MATCH_REQUIRED"):
        persistence.preflight(conn, source_head, source, str(uuid4()), None)
    assert not any("route_match_operations" in query for query in conn.queries)


def test_legacy_mode_without_publication_preserves_old_source_path(monkeypatch):
    source_head, match_head = heads(None, 0, None, 0)
    conn = PreflightConnection(match_head, {"mode": "LEGACY_SOURCE_ONLY"})
    monkeypatch.setattr(persistence, "verify", lambda conn, **kwargs: None)
    context = persistence.preflight(conn, source_head, None, str(uuid4()), None)
    assert context["active"] is False and context["installed"] is True


def test_stage_rejects_source_direction_before_any_match_query():
    source = str(uuid4())
    plan, _ = publication_inputs(
        expected_source=source,
        source_generation=1,
        expected_match=str(uuid4()),
        match_generation=1,
    )
    context = {
        "publication": plan,
        "source_head": {"snapshot_id": source, "generation": 1},
        "match_head": {
            "snapshot_id": source,
            "match_run_id": plan["expected_match_run_id"],
            "source_generation": 1,
            "match_generation": 1,
        },
        "control": {"mode": "PAIRED_REQUIRED"},
        "operation_id": str(uuid4()),
        "writer_profile": persistence.LEGACY_051,
    }

    class NoQuery:
        def execute(self, *args, **kwargs):
            raise AssertionError("must reject before querying")

    with pytest.raises(c.ImportError, match="ROUTE_MATCH_SOURCE_DIRECTION_DIFFERS"):
        persistence.stage_pair(
            NoQuery(),
            context,
            {
                "snapshot_id": plan["result"]["snapshot_id"],
                "source_sha256": plan["result"]["source_sha256"],
            },
            source_advanced=False,
        )


class TransactionConnection:
    def __init__(self, *, commit_error=False):
        self.info = SimpleNamespace(transaction_status=TransactionStatus.IDLE)
        self.commit_error = commit_error
        self.commits = 0
        self.rollbacks = 0

    def execute(self, statement, params=None):
        return Row(None)

    def commit(self):
        self.commits += 1
        if self.commit_error:
            raise RuntimeError("connection lost during commit")

    def rollback(self):
        self.rollbacks += 1


def staged(*args, **kwargs):
    return {"snapshot_id": str(uuid4()), "state": "PUBLISHED"}


def test_shared_transaction_commit_uncertainty_has_no_rollback_or_retry():
    conn = TransactionConnection(commit_error=True)
    with pytest.raises(store.OutcomeError) as caught:
        store._publish_transaction(
            conn, b"raw", {}, str(uuid4()), expected_head=None, stage=staged,
        )
    assert caught.value.report["effect"] == "UNKNOWN"
    assert caught.value.report["state"] == "COMMIT_UNKNOWN"
    assert conn.commits == 1 and conn.rollbacks == 0
    contextual = persistence.contextualize_outcome(caught.value.report)
    assert contextual["state"] == "UNKNOWN_COMMIT_STATE"


def test_shared_transaction_readback_failure_is_committed_unverified_without_rollback():
    conn = TransactionConnection()

    def failed_readback(*args):
        raise c.ImportError("ROUTE_MATCH_RECEIPT_READBACK_DIFFERS")

    with pytest.raises(store.OutcomeError) as caught:
        store._publish_transaction(
            conn,
            b"raw",
            {},
            str(uuid4()),
            expected_head=None,
            stage=staged,
            readback=failed_readback,
        )
    assert caught.value.report["effect"] == "COMMITTED_UNVERIFIED"
    assert caught.value.report["state"] == "COMMITTED_UNVERIFIED"
    assert conn.commits == 1 and conn.rollbacks == 0


def test_shared_transaction_successful_receipt_readback_is_committed_verified():
    conn = TransactionConnection()
    seen = []

    def readback(conn, operation_id, result):
        seen.append((operation_id, result["state"]))

    operation = str(uuid4())
    result = store._publish_transaction(
        conn,
        b"raw",
        {},
        operation,
        expected_head=None,
        stage=staged,
        readback=readback,
    )
    assert result["effect"] == "COMMITTED_VERIFIED"
    assert seen == [(operation, "PUBLISHED")]
    assert conn.commits == 1 and conn.rollbacks == 1


class ReadbackConnection(TransactionConnection):
    def __init__(self, *, installed=False, absent=True, observation=None, commit_error=False):
        super().__init__(commit_error=commit_error)
        self.installed = installed
        self.absent = absent
        self.observation = observation
        self.queries = []

    def execute(self, statement, params=None):
        self.queries.append(statement)
        if "to_regclass" in statement:
            return Row({"value": "installed" if self.installed else None})
        if "AS absent" in statement:
            return Row({"absent": self.absent})
        if "FROM mf_nse.observations" in statement:
            return Row(self.observation)
        return Row(None)


def test_source_only_preflight_requires_positive_absence():
    for absent in (True, False):
        conn = ReadbackConnection(absent=absent)
        if absent:
            result = persistence.preflight(conn, {}, None, str(uuid4()), None)
            assert not result["installed"] and not result["active"]
        else:
            with pytest.raises(c.ImportError, match="ROUTE_MATCH_SOURCE_ONLY_DIFFERS"):
                persistence.preflight(conn, {}, None, str(uuid4()), None)


@pytest.mark.parametrize("selected,installed", [
    (persistence.LEGACY_051, False), (persistence.LEGACY_051, True),
    (persistence.PAIRED_READ_V2, True),
])
def test_readback_preserves_selected_installation_and_original_receipt(monkeypatch, selected, installed):
    snapshot, operation = str(uuid4()), str(uuid4())
    conn = ReadbackConnection(installed=installed, observation={
        "snapshot_id": snapshot, "disposition": "PUBLISHED",
    })
    checks = []
    monkeypatch.setattr(persistence.source_roles, "identity", lambda conn: checks.append("identity"))
    monkeypatch.setattr(persistence.source_storage, "verify", lambda conn: checks.append("storage"))
    monkeypatch.setattr(persistence, "verify", lambda conn, **kw: checks.append(kw["writer_profile"]))
    persistence.readback(conn, operation, {"snapshot_id": snapshot, "state": "PUBLISHED"},
                         writer_profile=selected, expected_installed=installed)
    assert checks == ([selected] if installed else ["identity", "storage"])
    assert any("FROM mf_nse.observations" in q for q in conn.queries)
    conn.observation["disposition"] = "UNCHANGED"
    with pytest.raises(c.ImportError, match="^READBACK_DIFFERS$"):
        persistence.readback(conn, operation, {"snapshot_id": snapshot, "state": "PUBLISHED"},
                             writer_profile=selected, expected_installed=installed)
    assert conn.commits == conn.rollbacks == 0
    assert all(q.lstrip().startswith("SELECT") for q in conn.queries)


@pytest.mark.parametrize("selected,expected,installed,absent,paired,reason", [
    (persistence.LEGACY_051, True, False, True, False, "ROUTE_MATCH_INSTALLATION_DIFFERS"),
    (persistence.PAIRED_READ_V2, True, False, True, False, "ROUTE_MATCH_INSTALLATION_DIFFERS"),
    (persistence.LEGACY_051, False, True, False, False, "ROUTE_MATCH_INSTALLATION_DIFFERS"),
    (persistence.LEGACY_051, False, False, False, False, "ROUTE_MATCH_SOURCE_ONLY_DIFFERS"),
    (persistence.PAIRED_READ_V2, False, False, True, False, "ROUTE_MATCH_PERSISTENCE_NOT_INSTALLED"),
    (persistence.LEGACY_051, False, False, True, True, "ROUTE_MATCH_PERSISTENCE_NOT_INSTALLED"),
])
def test_postcommit_installation_drift_never_falls_back(
    monkeypatch, selected, expected, installed, absent, paired, reason,
):
    conn = ReadbackConnection(installed=installed, absent=absent)
    monkeypatch.setattr(persistence.source_roles, "identity", lambda conn: None)
    monkeypatch.setattr(persistence.source_storage, "verify", lambda conn: None)
    staged_result = {"snapshot_id": str(uuid4()), "state": "PUBLISHED"}
    if paired:
        staged_result["route_match_operation_id"] = str(uuid4())
    with pytest.raises(store.OutcomeError) as caught:
        store._publish_transaction(conn, b"raw", {}, str(uuid4()), expected_head=None,
            stage=lambda *args, **kwargs: staged_result,
            readback=lambda conn, op, result: persistence.readback(
                conn, op, result, writer_profile=selected, expected_installed=expected))
    assert caught.value.report["reason"] == reason
    assert caught.value.report["effect"] == "COMMITTED_UNVERIFIED"
    assert caught.value.report["disposition"] == "INSPECT_ONLY"
    assert conn.commits == 1 and conn.rollbacks == 0
    assert not any("FROM mf_nse.observations" in q for q in conn.queries)


@pytest.mark.parametrize("selected", [persistence.LEGACY_051, persistence.PAIRED_READ_V2])
def test_installed_profile_failure_is_not_caught_as_source_only(monkeypatch, selected):
    conn = ReadbackConnection(installed=True)

    def drifted(conn, **kwargs):
        assert kwargs["writer_profile"] == selected
        raise c.ImportError("ROUTE_MATCH_CATALOGUE_DIFFERS")

    monkeypatch.setattr(persistence, "verify", drifted)
    with pytest.raises(c.ImportError, match="ROUTE_MATCH_CATALOGUE_DIFFERS"):
        persistence.readback(conn, str(uuid4()), {}, writer_profile=selected)
    assert not any("AS absent" in q or "FROM mf_nse.observations" in q for q in conn.queries)


def test_standalone_publisher_reuses_shared_transaction_and_expected_source(monkeypatch):
    plan, _ = publication_inputs()
    operation = str(uuid4())
    seen = {}

    def publish(conn, parsed, walk, supplied_operation, **options):
        seen.update(
            parsed=parsed,
            walk=walk,
            operation=supplied_operation,
            expected_head=options["expected_head"],
            stage=options["stage"],
            readback=options["readback"],
        )
        return {"effect": "COMMITTED_VERIFIED", "state": "PUBLISHED"}

    monkeypatch.setattr(store, "_publish_transaction", publish)
    result = persistence.publish_route_match(object(), plan, operation)
    assert result == {
        "format": "nse-route-match-persistence-result-v1",
        "effect": "COMMITTED_VERIFIED",
        "state": "PUBLISHED",
    }
    assert seen["parsed"] == b"" and seen["walk"] is plan
    assert seen["operation"] == operation
    assert seen["expected_head"] == plan["expected_source_snapshot_id"]
    assert seen["stage"] is persistence._stage_route_match
    assert seen["readback"] is persistence.readback
