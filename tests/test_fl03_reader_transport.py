"""Provider-free reader transport seams: never execute gcloud/proxy or connect DEV."""

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import pytest

from test_fl03_release_package import inputs as fixture_inputs, p
from test_fl03_readonly_evidence import Connection
import fl03_readonly_evidence as e
import fl03_reader_transport as t

inputs = fixture_inputs
MARKER = "PRIVATE_SYNTHETIC_DSN_PASSWORD"


class Pipe:
    def __init__(self):
        self.closed = False

    def close(self):
        self.closed = True


class Process:
    def __init__(self):
        self.stdout = Pipe()
        self.exit_code = None
        self.terminates = self.kills = self.waits = 0
        self.stuck = False

    def poll(self):
        return self.exit_code

    def terminate(self):
        self.terminates += 1

    def kill(self):
        self.kills += 1

    def wait(self, timeout):
        self.waits += 1
        if self.stuck or (self.waits == 1 and getattr(self, "needs_kill", False)):
            raise subprocess.TimeoutExpired("synthetic-proxy", timeout)
        self.exit_code = -9 if self.kills else -15
        return self.exit_code


@pytest.fixture
def setup(inputs, monkeypatch):
    snapshot = deepcopy(inputs[0])
    for template in (snapshot["service"]["template"], snapshot["predecessor_revision"]):
        template["volumes"] = [{"cloudSqlInstance": {"instances": [t.INSTANCE]}}]
        ref = next(x for x in template["containers"][0]["env"] if x["name"] == "MFDATAINDIA_DSN")
        ref["valueSource"]["secretKeyRef"] = {"secret": t.SECRET, "version": t.VERSION}
    state = SimpleNamespace(snapshot=snapshot, commands=[], processes=[], connections=[],
                            mounted=False, connection_fault=None, connect_error=False,
                            run_error=False, ready_error=False, ready_calls=0,
                            disabled=False, raw=None, binary_calls=0)

    def run(argv, **kwargs):
        state.commands.append((argv, kwargs))
        if state.run_error:
            raise RuntimeError(MARKER)
        if "describe" in argv:
            return SimpleNamespace(returncode=0, stdout=b"DISABLED" if state.disabled else b"ENABLED\n", stderr=b"")
        assert "access" in argv
        raw = state.raw or ("host=" + t.MOUNT + " dbname=" + t.DATABASE + " user=" + t.ROLE
                            + " password=" + MARKER)
        return SimpleNamespace(returncode=0, stdout=raw.encode(), stderr=b"")

    def spawn(argv, **kwargs):
        process = Process()
        state.processes.append((argv, kwargs, process))
        return process

    def ready(process, window):
        state.ready_calls += 1
        if state.ready_error:
            raise RuntimeError(MARKER)

    def binary():
        state.binary_calls += 1

    def connect(**kwargs):
        state.connections.append(kwargs)
        if state.connect_error:
            raise RuntimeError(MARKER)
        state.connection = Connection(state.connection_fault)
        state.connection.info.host = kwargs["host"]
        state.connection.info.port = int(kwargs["port"])
        return state.connection

    monkeypatch.setattr(t.subprocess, "run", run)
    monkeypatch.setattr(t.subprocess, "Popen", spawn)
    monkeypatch.setattr(t.psycopg, "connect", connect)
    monkeypatch.setattr(t, "mounted", lambda: state.mounted)
    monkeypatch.setattr(t, "proxy_binary", binary)
    monkeypatch.setattr(t, "loopback_port", lambda: 41234)
    monkeypatch.setattr(t, "ready", ready)
    return state


def assert_private(root, capsys):
    captured = capsys.readouterr()
    assert MARKER not in captured.out and MARKER not in captured.err
    assert all(MARKER not in pth.read_text() for pth in root.rglob("*") if pth.is_file())


def test_local_transport_has_exact_target_one_connection_readonly_and_cleanup(setup, tmp_path, capsys):
    s = setup
    content, _ = e.read_managed_database(s.snapshot, e.Recorder(tmp_path / "local"),
                                        e.Window(), allow_local_proxy=True)
    assert len(s.commands) == 2 and len(s.processes) == len(s.connections) == 1
    assert [command[6] for command, _ in s.commands] == ["describe", "access"]
    for command, kwargs in s.commands:
        assert command[:4] == [t.GCLOUD, "--configuration=" + t.CONFIGURATION,
                               "--account=" + t.ACCOUNT, "--project=" + t.PROJECT]
        assert command[4:7] == ["secrets", "versions", command[6]]
        assert command[7:9] == ["1", "--secret=" + t.SECRET]
        assert kwargs["timeout"] <= 30
    argv, _, process = s.processes[0]
    assert argv == [t.PROXY, "--gcloud-auth", "--address=127.0.0.1", "--port=41234",
                    "--max-connections=1", "--structured-logs", t.INSTANCE]
    args = s.connections[0]
    assert args["host"] == "127.0.0.1" and args["port"] == "41234"
    assert args["user"] == t.ROLE and args["dbname"] == t.DATABASE
    assert args["options"] == "-c default_transaction_read_only=on -c statement_timeout=5000 -c lock_timeout=1000 -c transaction_timeout=15000"
    assert args["row_factory"] is e.dict_row and args["autocommit"] is True
    assert args["connect_timeout"] <= 8
    assert s.connection.closed and process.terminates == 1 and process.poll() is not None
    assert process.stdout.closed and s.connection.calls.count("ROLLBACK") == 2
    assert not any("COMMIT" in q for q in s.connection.calls)
    receipt = json.loads((tmp_path / "local/database/receipt.json").read_bytes())
    transport = receipt["provenance"]["transport"]
    assert transport["proxy_stopped"] and transport["connection_closed"]
    assert transport["mode"] == "LOCAL_AUTH_PROXY" and transport["secret_version"] == "1"
    assert transport["connection_attempts"] == transport["proxy_attempts"] == 1
    assert transport["evidence"] == "FRESH_SERVING_CONFIG_CONNECTION_NOT_POOLED_SESSION"
    assert content["controls"] == {name: "NOT_OBSERVED" for name in e.CONTROLS}
    assert content["evidence_scope"] == "AUTHORIZED_READER_PROJECTIONS_ONLY"
    assert_private(tmp_path, capsys)


def test_mounted_mode_preserved_and_local_opt_in_not_a_fallback(setup, tmp_path):
    setup.mounted = True
    content, _ = e.read_managed_database(setup.snapshot, e.Recorder(tmp_path / "mount"), e.Window())
    assert not setup.processes and setup.binary_calls == 0
    assert setup.connections[0]["host"] == t.MOUNT
    assert content["identity"]["current_user"] == t.ROLE
    receipt = json.loads((tmp_path / "mount/database/receipt.json").read_bytes())
    assert receipt["provenance"]["transport"]["mode"] == "MOUNTED"


@pytest.mark.parametrize("opt_in", [False, None, 1, "true"])
def test_absent_mount_requires_explicit_true_before_credentials(setup, opt_in):
    with pytest.raises(p.ReleaseError, match="TRANSPORT_REQUIRED"):
        with t.acquire(setup.snapshot, e.Window(), allow_local_proxy=opt_in):
            pytest.fail()
    assert not setup.commands and not setup.processes and not setup.connections


@pytest.mark.parametrize("fault", ["secret", "version", "instance", "service", "traffic", "predecessor"])
def test_binding_drift_stops_before_secret_or_transport(setup, fault):
    s = setup.snapshot
    if fault in {"secret", "version"}:
        for template in (s["service"]["template"], s["predecessor_revision"]):
            ref = next(x for x in template["containers"][0]["env"] if x["name"] == "MFDATAINDIA_DSN")
            ref["valueSource"]["secretKeyRef"][fault] = "other"
    elif fault == "instance":
        for template in (s["service"]["template"], s["predecessor_revision"]):
            template["volumes"] = []
    elif fault == "service":
        s["service"]["name"] = "projects/other/locations/other/services/other"
    elif fault == "traffic":
        s["service"]["traffic"][0]["percent"] = 50
    else:
        s["predecessor_revision"]["containers"][0]["image"] = "other"
    with pytest.raises(p.ReleaseError):
        with t.acquire(s, e.Window(), allow_local_proxy=True):
            pytest.fail()
    assert not setup.commands and not setup.processes and not setup.connections


@pytest.mark.parametrize("field,value", [
    ("host", "127.0.0.1"), ("host", t.MOUNT + ",other"), ("user", "mfdata_app"),
    ("dbname", "other"), ("port", "5433"), ("options", "'-c role=other'"),
    ("service", "other"), ("passfile", "/tmp/private"), ("hostaddr", "127.0.0.1"),
    ("sslmode", "prefer"),
])
def test_dsn_cannot_change_target_identity_or_libpq_behavior(setup, field, value, tmp_path, capsys):
    args = dict(host=t.MOUNT, dbname=t.DATABASE, user=t.ROLE, password=MARKER)
    args[field] = value
    setup.raw = " ".join(k + "=" + v for k, v in args.items())
    with pytest.raises(p.ReleaseError):
        with t.acquire(setup.snapshot, e.Window(), allow_local_proxy=True):
            pytest.fail()
    assert not setup.processes and not setup.connections
    assert_private(tmp_path, capsys)


def test_disabled_version_never_accesses_credentials(setup):
    setup.disabled = True
    with pytest.raises(p.ReleaseError, match="SECRET_DISABLED"):
        with t.acquire(setup.snapshot, e.Window(), allow_local_proxy=True):
            pytest.fail()
    assert len(setup.commands) == 1 and not setup.processes and not setup.connections


@pytest.mark.parametrize("fault", ["run_error", "ready_error", "connect_error", "late", "role", "cleanup"])
def test_failures_sanitize_credentials_close_owned_resources_and_never_retry(setup, tmp_path, capsys, fault):
    if fault in {"run_error", "ready_error", "connect_error"}:
        setattr(setup, fault, True)
    else:
        setup.connection_fault = fault
    recorder = e.Recorder(tmp_path / "failed")
    with pytest.raises(p.ReleaseError) as error:
        e.read_managed_database(setup.snapshot, recorder, e.Window(), allow_local_proxy=True)
    assert MARKER not in str(error.value)
    assert len(setup.connections) <= 1 and len(setup.processes) <= 1
    assert not (recorder.root / "database/receipt.json").exists()
    if setup.processes:
        process = setup.processes[0][2]
        assert process.poll() is not None and process.stdout.closed
    e.failure(recorder, "initial", error.value)
    assert_private(tmp_path, capsys)


def test_mounted_connect_failure_never_starts_local_proxy(setup):
    setup.mounted, setup.connect_error = True, True
    with pytest.raises(p.ReleaseError):
        with t.acquire(setup.snapshot, e.Window(), allow_local_proxy=True):
            pytest.fail()
    assert len(setup.connections) == 1 and not setup.processes


def test_proxy_is_killed_if_terminate_times_out(setup, monkeypatch):
    def ready(process, window):
        process.needs_kill = True
    monkeypatch.setattr(t, "ready", ready)
    with t.acquire(setup.snapshot, e.Window(), allow_local_proxy=True):
        pass
    process = setup.processes[0][2]
    assert process.terminates == process.kills == 1 and process.waits == 2
    assert process.poll() == -9


def test_uncertain_cleanup_withholds_receipt(setup, tmp_path, monkeypatch):
    def ready(process, window):
        process.stuck = True
    monkeypatch.setattr(t, "ready", ready)
    with pytest.raises(p.ReleaseError, match="CLEANUP_UNCERTAIN"):
        e.read_managed_database(setup.snapshot, e.Recorder(tmp_path / "stuck"),
                               e.Window(), allow_local_proxy=True)
    assert setup.connection.closed
    assert not (tmp_path / "stuck/database/receipt.json").exists()


def test_environment_cannot_inherit_alternate_identity(monkeypatch):
    for name in ["CLOUDSDK_AUTH_ACCESS_TOKEN", "GOOGLE_APPLICATION_CREDENTIALS",
                 "CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT", "CLOUDSDK_CONFIG", "PGSERVICE", "PGPASSFILE"]:
        monkeypatch.setenv(name, MARKER)
    got = t.environment()
    assert MARKER not in repr(got)
    assert got["CLOUDSDK_ACTIVE_CONFIG_NAME"] == t.CONFIGURATION
    assert got["CLOUDSDK_CORE_ACCOUNT"] == t.ACCOUNT


def test_original_mount_only_reader_guard_still_rejects_unmanaged_loopback(inputs, tmp_path):
    conn = Connection()
    conn.info.host = "127.0.0.1"
    with pytest.raises(p.ReleaseError, match="TRANSPORT_REQUIRED"):
        e.read_database(conn, inputs[0], e.Recorder(tmp_path / "unmanaged"), e.Window())
    assert conn.closed and not conn.calls


def test_managed_reader_uses_unchanged_query_inventory():
    assert e.QUERY_HASH == "6b2e9fff5ae9cc01a66a67ae33c8fc21a80446d3fd7bbb39e663aa5f338cdbbf"
    assert not any(name in sql for sql, _ in e.QUERIES.values() for name in e.CONTROLS)


def test_socket_readiness_is_bounded_and_never_persists_logs(monkeypatch):
    process = Process()
    process.stdout.fileno = lambda: 42
    monkeypatch.setattr(t.select, "select", lambda *_: ([process.stdout], [], []))
    monkeypatch.setattr(t.os, "read", lambda *_: b'{"message":"ready for new connections"}')
    t.ready(process, e.Window())
    monkeypatch.setattr(t.os, "read", lambda *_: b"x" * 4096)
    with pytest.raises(p.ReleaseError, match="UNAVAILABLE"):
        t.ready(process, e.Window())
    process.exit_code = 1
    with pytest.raises(p.ReleaseError, match="EXITED"):
        t.ready(process, e.Window())


def test_proxy_binary_requires_exact_original_owned_executable(monkeypatch, tmp_path):
    binary = tmp_path / "existing-proxy"
    binary.write_bytes(b"synthetic existing proxy; never executed")
    binary.chmod(0o700)
    monkeypatch.setattr(t, "PROXY", str(binary))
    monkeypatch.setattr(t, "PROXY_SHA256", hashlib.sha256(binary.read_bytes()).hexdigest())
    t.proxy_binary()
    binary.write_bytes(b"changed")
    with pytest.raises(p.ReleaseError, match="BINARY_DIFFERS"):
        t.proxy_binary()
    binary.unlink()
    binary.symlink_to(Path(__file__))
    with pytest.raises(p.ReleaseError, match="BINARY_DIFFERS"):
        t.proxy_binary()


def test_ambiguous_callback_and_local_mode_stops_without_connect(inputs, monkeypatch, tmp_path):
    b, proof, image = inputs
    monkeypatch.setattr(e, "cloud_snapshot", lambda *_: deepcopy(b))
    monkeypatch.setattr(e, "resolve", lambda *_: b["predecessor_image"])
    with pytest.raises(p.ReleaseError, match="MODE_AMBIGUOUS"):
        e.collect_snapshot(proof, e.Recorder(tmp_path / "ambiguous"), None,
                           lambda: pytest.fail("must not connect"), e.Window(), allow_local_proxy=True)


@pytest.mark.parametrize("name", ["PGHOSTADDR", "PGSERVICE", "PGOPTIONS", "PGPASSFILE"])
def test_libpq_environment_cannot_redirect_connection(setup, monkeypatch, name):
    monkeypatch.setenv(name, MARKER)
    with pytest.raises(p.ReleaseError, match="LIBPQ_ENVIRONMENT_DIFFERS"):
        with t.acquire(setup.snapshot, e.Window(), allow_local_proxy=True):
            pytest.fail()
    assert not setup.commands and not setup.processes and not setup.connections


@pytest.mark.parametrize("field,value", [("host", "other"), ("port", 5433),
                                        ("dbname", "other"), ("user", "mfdata_app")])
def test_actual_connection_parameters_are_checked_before_sql(setup, monkeypatch, field, value):
    connect = t.psycopg.connect

    def wrong(**kwargs):
        connection = connect(**kwargs)
        setattr(connection.info, field, value)
        return connection

    monkeypatch.setattr(t.psycopg, "connect", wrong)
    with pytest.raises(p.ReleaseError, match="CONNECTION_DIFFERS"):
        with t.acquire(setup.snapshot, e.Window(), allow_local_proxy=True):
            pytest.fail()
    assert setup.connection.closed and not setup.connection.calls
    assert setup.processes[0][2].poll() is not None


def test_proxy_start_failure_does_not_connect_or_retry(setup, monkeypatch):
    attempts = []

    def unavailable(*args, **kwargs):
        attempts.append(args)
        raise OSError(MARKER)

    monkeypatch.setattr(t.subprocess, "Popen", unavailable)
    with pytest.raises(p.ReleaseError, match="TRANSPORT_UNAVAILABLE"):
        with t.acquire(setup.snapshot, e.Window(), allow_local_proxy=True):
            pytest.fail()
    assert len(attempts) == 1 and not setup.connections


def test_expired_collection_window_cleans_up_and_withholds_success(setup, tmp_path, monkeypatch):
    window = e.Window()
    original = e._read_database

    def late(*args):
        result = original(*args)
        monkeypatch.setattr(e, "monotonic", lambda: window.started + 151)
        return result

    monkeypatch.setattr(e, "_read_database", late)
    with pytest.raises(p.ReleaseError, match="DEADLINE"):
        e.read_managed_database(setup.snapshot, e.Recorder(tmp_path / "expired"),
                               window, allow_local_proxy=True)
    assert setup.connection.closed and setup.processes[0][2].poll() is not None
    assert not (tmp_path / "expired/database/receipt.json").exists()


def test_initial_and_submission_collectors_forward_explicit_reader_mode(inputs, monkeypatch, tmp_path):
    from test_fl03_readonly_evidence import metadata_fake, Auth

    b, proof, image = inputs
    metadata, _, _ = metadata_fake(b, proof)
    monkeypatch.setattr(p.release, "GitHubAPI", lambda token: proof._api)
    monkeypatch.setattr(e, "OperatorAuth", Auth)
    monkeypatch.setattr(e, "Metadata", lambda *_: metadata)
    observations = iter(deepcopy(image["observations"]))

    def resolve(ref, source, recorder, prefix, *_):
        if prefix == "oci/predecessor":
            return b["predecessor_image"]
        if prefix == "oci/candidate/final":
            return image["observations"][0]
        return next(observations)

    calls = []

    def managed(snapshot, recorder, window, *, allow_local_proxy):
        calls.append(allow_local_proxy)
        return deepcopy(b["database"]), p.utcnow()

    monkeypatch.setattr(e, "resolve", resolve)
    monkeypatch.setattr(e, "read_managed_database", managed)
    bundle = e.collect_initial(tmp_path / "initial", 123, 2, 777, 1, allow_local_proxy=True)
    request = e.before_submission(bundle, tmp_path / "before", allow_local_proxy=True,
                                  reviewed_plan_sha256=p.fingerprint(bundle.plan))
    assert calls == [True, True] and "traffic" not in request["body"]
    assert request["body"]["etag"] == b["service"]["etag"]


@pytest.mark.parametrize("result", [
    SimpleNamespace(returncode=1, stdout=MARKER.encode(), stderr=MARKER.encode()),
    SimpleNamespace(returncode=0, stdout=b"ENABLED", stderr=MARKER.encode()),
    SimpleNamespace(returncode=0, stdout=b"", stderr=b""),
    SimpleNamespace(returncode=0, stdout=b"x" * 8193, stderr=b""),
])
def test_secret_command_failure_stops_without_exposing_output(monkeypatch, result):
    monkeypatch.setattr(t.subprocess, "run", lambda *a, **k: result)
    with pytest.raises(p.ReleaseError, match="ACCESS_UNAVAILABLE") as error:
        t.secret_command("describe", e.Window())
    assert MARKER not in str(error.value)


def test_secret_command_has_no_generic_cloud_surface():
    with pytest.raises(p.ReleaseError, match="COMMAND_DENIED"):
        t.secret_command("deploy", e.Window())


def test_ready_deadline_stops_without_network_or_real_wait(monkeypatch):
    tick = [0]

    def clock():
        tick[0] += 13
        return tick[0]

    monkeypatch.setattr(t, "monotonic", clock)
    monkeypatch.setattr(t.select, "select", lambda *_: ([], [], []))
    with pytest.raises(p.ReleaseError, match="NOT_READY"):
        t.ready(Process(), e.Window())


def test_absent_or_malformed_mount_is_not_a_failed_connection_fallback(monkeypatch, tmp_path):
    folder = tmp_path / "instance"
    monkeypatch.setattr(t, "MOUNT", str(folder))
    monkeypatch.setattr(t, "SOCKET", str(folder / ".s.PGSQL.5432"))
    assert t.mounted() is False
    folder.mkdir()
    with pytest.raises(p.ReleaseError, match="MOUNT_INVALID"):
        t.mounted()
    (folder / ".s.PGSQL.5432").write_bytes(b"not a socket")
    with pytest.raises(p.ReleaseError, match="MOUNT_INVALID"):
        t.mounted()
