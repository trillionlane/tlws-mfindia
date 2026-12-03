"""Container identity/transport and publication boundary faults, no live database."""

import importlib.util
import json
from pathlib import Path
import sys
from unittest import mock
from uuid import UUID, uuid5

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
OPS = ROOT / "scripts/nse_ops"
sys.path.insert(0, str(OPS))
spec = importlib.util.spec_from_file_location("nse_runtime_under_test", OPS / "worker.py")
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)
PROFILE = json.loads((OPS / "profile.json").read_text())


def operation():
    return {
        "operation_id": "op-nse261202a",
        "manifest_sha256": "a" * 64,
        "action": "bootstrap",
        "database_operation_id": str(
            uuid5(UUID(PROFILE["publication_operation_namespace"]), "release:op-nse261202a")
        ),
    }


def test_runtime_identity_requires_its_own_expected_workload_and_target_project():
    with mock.patch.object(
        worker,
        "metadata_get_once",
        side_effect=[
            PROFILE["runtime_accounts"]["bootstrap"].encode(),
            b"trillionlane-dev",
            b"135678656281",
        ],
    ):
        worker.identity(PROFILE, "bootstrap")
    for returned in [
        [b"personal@example.invalid", b"trillionlane-dev", b"135678656281"],
        [PROFILE["runtime_accounts"]["bootstrap"].encode(), b"wrong-project", b"135678656281"],
    ]:
        with (
            mock.patch.object(worker, "metadata_get_once", side_effect=returned),
            pytest.raises(worker.BoundaryError),
        ):
            worker.identity(PROFILE, "bootstrap")


@pytest.mark.parametrize(
    "extra", ["&hostaddr=198.51.100.1", "&options=-c%20role%3Dmfdata_admin", "&host=other"]
)
def test_mounted_secret_cannot_redirect_socket_or_set_session_options(extra):
    raw = (
        "postgresql://mfdata_admin:fixture-only@/mfdataindia?host=/cloudsql/"
        + "trillionlane-dev:asia-south1:tlws-mf-data-dev"
        + extra
    ).encode()
    with (
        mock.patch.object(Path, "read_bytes", return_value=raw),
        pytest.raises(worker.BoundaryError),
    ):
        worker.mounted_dsn(PROFILE, "administrator")


def test_mounted_reader_accepts_provisioned_keyword_dsn():
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    fields = {
        "dbname": PROFILE["database"],
        "user": PROFILE["database_roles"]["reader"],
        "password": "synthetic a+b'#@/",
        "host": PROFILE["cloud_sql"]["socket_directory"],
    }
    raw = make_conninfo(**fields).encode()
    with mock.patch.object(Path, "read_bytes", return_value=raw):
        dsn = worker.mounted_dsn(PROFILE, "reader")
    assert conninfo_to_dict(dsn) == {**fields, "sslmode": "disable"}


@pytest.mark.parametrize(
    "overrides",
    [
        {"user": "mfdata_admin"},
        {"dbname": "other"},
        {"host": "/cloudsql/other"},
        {"hostaddr": "192.0.2.1"},
        {"port": "5432"},
        {"options": "-c role=mfdata_admin"},
        {"password": ""},
    ],
)
def test_keyword_reader_must_bind_exact_socket_and_principal(overrides):
    from psycopg.conninfo import make_conninfo

    fields = {
        "dbname": PROFILE["database"],
        "user": PROFILE["database_roles"]["reader"],
        "password": "fixture-only",
        "host": PROFILE["cloud_sql"]["socket_directory"],
    }
    raw = make_conninfo(**(fields | overrides)).encode()
    with (
        mock.patch.object(Path, "read_bytes", return_value=raw),
        pytest.raises(worker.BoundaryError, match="READER_DSN_OUTSIDE_SOCKET_PROFILE"),
    ):
        worker.mounted_dsn(PROFILE, "reader")


def run_with_bootstrap(temp, callback):
    real_path = Path

    def paths(value):
        if str(value) == "/tmp/mfdata-nse-results":
            return temp / "result"
        if str(value) == PROFILE["cloud_sql"]["socket_directory"]:
            return mock.Mock(is_dir=lambda: True)
        return real_path(value)

    with (
        mock.patch.object(worker, "Path", paths),
        mock.patch.object(worker, "identity"),
        mock.patch.object(worker, "validate_source"),
        mock.patch.object(worker, "prepare_paired_read_profile"),
        mock.patch.object(worker, "bootstrap", lambda profile, state, **_: callback(profile, state)),
    ):
        return worker.run(operation())


def reader_catalogue_with_helper():
    from mfdataindia.review import reader_access_profile as profiles
    from test_broad_reader_function_scope import _case

    catalogue, _ = _case()
    reader = next(role for role in catalogue["roles"] if role["rolname"] == "mfdata_verified_reader")
    admin = next(role for role in catalogue["roles"] if role["rolname"] == "mfdata_verified_admin")
    admin.update(reader | admin)
    return catalogue, profiles.prepare(catalogue)["after"]


@pytest.mark.parametrize("check", ["RO01_PRESTATE_NO_PLAN", "RO01_POSTSTATE_NO_PLAN"])
def test_existing_reader_policy_preserves_the_reviewed_helper(tmp_path, check):
    from mfdataindia.review import reader_access_profile as profiles

    _, enrolled = reader_catalogue_with_helper()
    state = worker.core.State(tmp_path / "result.json", "a" * 64)
    with mock.patch.object(profiles, "_catalogue", return_value=enrolled):
        observed = worker.core.verify_existing_reader_policy(state, None, check)
    assert observed is enrolled
    assert state.result["last_checkpoint"]["label"] == check
    assert state.result["last_checkpoint"]["status"] == "PASS"
    assert state.validator is None


@pytest.mark.parametrize(
    "problem,reason",
    [
        ("missing grant", "READER_PROFILE_READ_GRANTS_MISSING"),
        ("helper drift", "UNREVIEWED_READER_FUNCTION"),
        ("unknown exception", "READER_POLICY_CHECK_FAILED"),
    ],
)
def test_reader_policy_stop_records_only_a_safe_reason(tmp_path, problem, reason):
    from mfdataindia.review import reader_access_profile as profiles

    before, enrolled = reader_catalogue_with_helper()
    helper = next(row for row in enrolled["functions"] if row["proname"] == "dependencies")
    helper["private_body_sha256"] = "0" * 64

    def bootstrap(_profile, state):
        state.enter("DATABASE_READ_ONLY_ADMISSION")
        worker.core.verify_existing_reader_policy(state, None, "RO01_PRESTATE_NO_PLAN")

    with mock.patch.object(
        profiles,
        "_catalogue",
        return_value=before if problem == "missing grant" else enrolled,
        side_effect=RuntimeError("SYNTHETIC_SECRET_MARKER") if problem == "unknown exception" else None,
    ):
        result = run_with_bootstrap(tmp_path, bootstrap)
    assert result["state"] == "STOPPED_INSPECT_ONLY" and result["committed_phases"] == []
    assert result["reader_policy_check"] == "RO01_PRESTATE_NO_PLAN"
    assert result["reader_policy_reason"] == reason
    assert "SYNTHETIC_SECRET_MARKER" not in json.dumps(result)


def test_known_committed_effect_survives_worker_result_persistence_failure(tmp_path):
    def bootstrap(_profile, state):
        state.committed_phases.extend(["ADMIN_COMMIT_RETURNED", "OWNER_COMMIT_RETURNED"])
        return {"effect": "COMMITTED_VERIFIED", "state": "BOOTSTRAP_AND_INSTALL_VERIFIED"}

    with mock.patch.object(
        worker.core, "atomic_json", side_effect=OSError("SYNTHETIC_SECRET_MARKER")
    ):
        result = run_with_bootstrap(tmp_path, bootstrap)
    assert result["effect"] == "COMMITTED_VERIFIED" and result["state"] == "STOPPED_INSPECT_ONLY"
    assert "SYNTHETIC_SECRET_MARKER" not in json.dumps(result)


def test_partial_committed_install_is_not_reported_as_no_grant(tmp_path):
    def bootstrap(_profile, state):
        state.committed_phases.append("ADMIN_COMMIT_RETURNED")
        raise OSError("SYNTHETIC_SECRET_MARKER")

    result = run_with_bootstrap(tmp_path, bootstrap)
    assert result["effect"] == "COMMITTED_UNVERIFIED" and result["committed_phases"] == [
        "ADMIN_COMMIT_RETURNED"
    ]
    assert "SYNTHETIC_SECRET_MARKER" not in json.dumps(result)


def test_recovery_reuses_only_mounted_credentials_without_secret_mutation(tmp_path):
    state = worker.core.State(tmp_path / "result.json", "a" * 64)
    fixture_passwords = {"owner": "fixture-owner-only", "writer": "fixture-ingest-only"}
    dsns = {
        role: worker.core.new_dsns(PROFILE["database_roles"][role], password, PROFILE)[1]
        for role, password in fixture_passwords.items()
    }
    dsns.update(administrator="synthetic-admin-dsn", reader="synthetic-reader-dsn")
    with (
        mock.patch.object(worker, "mounted_dsn", side_effect=lambda _profile, role: dsns[role]),
        mock.patch.object(worker.core, "database_admission", return_value={"admitted": True}),
        mock.patch.object(worker.core, "database_sequence") as install,
        mock.patch.object(worker, "create_bootstrap_credentials") as create,
    ):
        result = worker.bootstrap(PROFILE, state, reuse_bootstrap_credentials=True)
    create.assert_not_called()
    assert install.call_args.args[-4:] == (
        dsns["owner"], dsns["writer"], fixture_passwords["owner"], fixture_passwords["writer"],
    )
    assert result["credential_mode"] == "REUSED_B3_VERSION_1"
    assert not any(password in json.dumps(result) for password in fixture_passwords.values())
    assert state.result["operations"] == []


def test_publisher_receives_canonical_uuid_and_selected_writer_profile_before_cleanup(tmp_path):
    from mfdataindia.nse import source_native, route_match_persistence

    value = {
        **operation(),
        "action": "publish",
        "candidate_sha256": "b" * 64,
        "expected_head": {"snapshot_id": None, "generation": 0},
        "inputs": {
            "source": {"kind": "source"},
            "candidate": {"kind": "candidate"},
            "routes": {"kind": "routes"},
        },
    }

    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            raise OSError("SYNTHETIC_SECRET_MARKER")

    def download(_profile, ref):
        return {
            "source": b"synthetic-source",
            "candidate": b"{}",
            "routes": b'{"expected_source_snapshot_id":null,"expected_source_generation":0}',
        }[ref["kind"]]

    state = worker.core.State(tmp_path / "result.json", "a" * 64)
    with (
        mock.patch.object(worker, "download", download),
        mock.patch.object(worker, "mounted_dsn", return_value="synthetic-nonsecret-test-input"),
        mock.patch("psycopg.connect", return_value=Connection()),
        mock.patch.object(
            source_native, "publish", return_value={"effect": "COMMITTED_VERIFIED"}
        ) as publish,
    ):
        with pytest.raises(OSError):
            worker.publish(PROFILE, state, value)
    assert publish.call_args.args[4] == value["database_operation_id"]
    assert publish.call_args.kwargs["writer_profile"] == route_match_persistence.PAIRED_READ_V2
    assert publish.call_args.kwargs["expected_head"] is None
    assert state.result["strongest_effect"] == "COMMITTED_VERIFIED"


@pytest.mark.parametrize(("snapshot_id", "generation"), [
    ("5e855860-f8fc-43ec-996a-30cab174268c", 0), (None, 1),
])
def test_publish_rejects_route_head_mismatch_before_database(tmp_path, snapshot_id, generation):
    value = {
        **operation(),
        "action": "publish",
        "expected_head": {"snapshot_id": None, "generation": 0},
        "inputs": {name: {"kind": name} for name in ("source", "candidate", "routes")},
    }
    inputs = {
        "source": b"synthetic-source",
        "candidate": b"{}",
        "routes": json.dumps({"expected_source_snapshot_id": snapshot_id,
                              "expected_source_generation": generation}).encode(),
    }
    state = worker.core.State(tmp_path / "result.json", "a" * 64)
    with (
        mock.patch.object(worker, "download", side_effect=lambda _, ref: inputs[ref["kind"]]),
        mock.patch.object(worker, "mounted_dsn", return_value="synthetic-nonsecret-test-input"),
        mock.patch("psycopg.connect") as connect,
        pytest.raises(worker.BoundaryError, match="NSE_PUBLICATION_ROUTE_HEAD_DIFFERS"),
    ):
        worker.publish(PROFILE, state, value)
    connect.assert_not_called()


def test_actual_worker_main_never_prints_untrusted_exception_text(capsys):
    with (
        mock.patch.dict(worker.os.environ, {"NSE_OPERATION": "{}"}),
        mock.patch.object(worker, "run", side_effect=RuntimeError("SYNTHETIC_SECRET_MARKER")),
    ):
        assert worker.main() == 1
    output = capsys.readouterr().out
    assert "SYNTHETIC_SECRET_MARKER" not in output
    assert json.loads(output)["effect"] == "UNKNOWN"
