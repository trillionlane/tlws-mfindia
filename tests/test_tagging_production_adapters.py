"""Actual finite argv/SQL/HTTP adapters, with all external I/O replaced by fakes."""

from types import SimpleNamespace
from pathlib import Path
import pytest
import tagging_systemwide_production_adapters as p
from mfdataindia.tagging import run_authority as a
from mfdataindia.tagging import systemwide_runtime as r


def test_native_active_account_has_no_override_and_no_impersonation(monkeypatch):
    calls = []
    monkeypatch.setattr(p.os, "environ", {})

    def command(argv, cap):
        calls.append(argv)
        return b"person@trillionlane.in\n" if "list" in argv else b"(unset)\n"

    monkeypatch.setattr(p, "command", command)
    p.account("person@trillionlane.in")
    assert all(not any(x.startswith("--account") for x in argv) for argv in calls)
    monkeypatch.setattr(p, "command", lambda argv, cap: b"impersonated\n")
    with pytest.raises(ValueError, match="NATIVE_AUTH_CONFIGURATION"):
        p.account("person@trillionlane.in")


def test_native_wrong_active_account_not_saved_admin_credential(monkeypatch):
    monkeypatch.setattr(p.os, "environ", {})
    monkeypatch.setattr(
        p,
        "command",
        lambda argv, cap: b"(unset)" if "get-value" in argv else b"other@trillionlane.in",
    )
    with pytest.raises(ValueError, match="NATIVE_ACCOUNT"):
        p.account(p.ADMIN)


def test_closed_sql_adapter_only_exact_read_queries():
    events = []

    class Conn:
        def execute(self, sql):
            events.append(sql)
            return self

        def fetchmany(self, bound):
            assert bound == 3
            return []

        def rollback(self):
            events.append("ROLLBACK")

    conn = p.ReaderConnection(Conn())
    conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
    conn.read(a.REVISION_SQL, 2)
    conn.rollback()
    with pytest.raises(ValueError, match="CLOSED_SQL"):
        conn.read("DELETE FROM mf.funds", 2)
    with pytest.raises(ValueError, match="READ_ONLY_BEGIN"):
        conn.execute("BEGIN READ WRITE")
    assert len(events) == 3


def test_read_overflow_and_uuid_projection_only():
    import uuid

    family = uuid.UUID("11111111-1111-4111-8111-111111111111")

    class Conn:
        def execute(self, sql):
            return self

        def fetchmany(self, bound):
            return [{"family_id": family, "durable_family_id": family, "code": 1}]

    assert p.ReaderConnection(Conn()).read(a.source_evidence.FAMILY_SQL, 2)[0]["family_id"] == str(
        family
    )
    with pytest.raises(ValueError, match="CLOSED_SQL"):
        p.ReaderConnection(Conn()).read(a.REVISION_SQL, True)


def test_local_sql_unenrolled_does_not_read_secret(monkeypatch):
    monkeypatch.setattr(p, "CAPTURE_PROFILE", None)
    monkeypatch.setattr(p, "command", lambda *args: pytest.fail("no command"))
    with pytest.raises(ValueError, match="CAPTURE_UNARMED"):
        p.LocalDB({})


def api_profile(monkeypatch):
    profile = {
        "serving_proof": {
            "uid": "service-uid",
            "origin": p.API_ORIGIN,
            "traffic": [{"revisionName": "fixed", "percent": 100}],
            "ready_revision": "fixed",
        },
        "cloud_run_proxy_sha256": "a" * 64,
        "existing_bridge_pid": 100,
        "bridge_command_sha256": r.sha(b"fixed existing launcher"),
        "api_transport": {"source": "owned-existing-IAP"},
    }
    monkeypatch.setattr(p, "CAPTURE_PROFILE", profile)
    return profile


def test_owned_iap_requires_pid_listener_lineage_not_ambient_port(monkeypatch):
    profile = api_profile(monkeypatch)
    monkeypatch.setattr(p, "account", lambda email: None)
    monkeypatch.setattr(p, "pinned", lambda *args: None)

    def command(argv, cap=4194304):
        if "uid=" in argv:
            return str(p.os.getuid()).encode()
        if "command=" in argv:
            return b"fixed existing launcher\n"
        if "-axo" in argv:
            return b"100 1\n101 100\n102 101\n999 1\n"
        return r.canonical(
            {
                "metadata": {"uid": "service-uid"},
                "status": {
                    "url": p.API_ORIGIN,
                    "traffic": profile["serving_proof"]["traffic"],
                    "latestReadyRevisionName": "fixed",
                },
            }
        )

    monkeypatch.setattr(p, "command", command)
    monkeypatch.setattr(
        p, "bounded_process", lambda *args, **kw: SimpleNamespace(returncode=0, stdout=b"p999\n")
    )
    with pytest.raises(ValueError, match="AMBIENT_PORT_NOT_AUTHORITY"):
        p.OwnedIAPAPI(profile).__enter__()
    monkeypatch.setattr(
        p, "bounded_process", lambda *args, **kw: SimpleNamespace(returncode=0, stdout=b"p102\n")
    )
    with p.OwnedIAPAPI(profile) as api:
        assert api.attest() == profile["api_transport"]
        with pytest.raises(ValueError, match="PRIVATE_API_SCOPE"):
            api.get("/arbitrary", {}, max_bytes=2_000_000, timeout=30)
    assert api.pid is None


def test_unknown_serving_profile_stops_before_any_auth(monkeypatch):
    monkeypatch.setattr(p, "CAPTURE_PROFILE", None)
    monkeypatch.setattr(p, "command", lambda *args: pytest.fail("no auth"))
    with pytest.raises(ValueError, match="API_PROFILE_UNARMED"):
        p.OwnedIAPAPI({})


def test_native_private_writer_no_admin_or_service_identity_fallback(monkeypatch):
    for email in (None, p.ADMIN, "deployer@trillionlane-dev.iam.gserviceaccount.com"):
        profile = {"email": email}
        monkeypatch.setattr(p, "PRIVATE_WRITER_PROFILE", profile)
        with pytest.raises(ValueError, match="PRIVATE_WRITER_UNARMED"):
            p.NativePrivateWriter(profile)


def test_actual_native_storage_fixed_url_and_exact_multipart(monkeypatch):
    raw = b'{"private":"synthetic-pack"}'
    profile = {
        "email": "manager@synthetic.invalid",
        "bucket": "synthetic",
        "name": "t8/inputs/RUN_INPUTS.private.json",
        "size": len(raw),
        "sha256": r.sha(raw),
        "transport": {"source": "fixed-native-private"},
    }
    monkeypatch.setattr(p, "PRIVATE_WRITER_PROFILE", profile)
    calls = []
    monkeypatch.setattr(p, "account", lambda email: calls.append(("ACCOUNT", email)))
    monkeypatch.setattr(p, "command", lambda *args: b"synthetic-token")

    class HTTP:
        trust_env = True

        def mount(self, *args):
            pass

        def request(self, method, url, **kw):
            calls.append((method, url, kw))
            return "fake-response"

        def close(self):
            calls.append(("CLOSE",))

    monkeypatch.setattr(p.requests, "Session", HTTP)
    boundary = b"t8_closed_pack_boundary"
    body = (
        b"--"
        + boundary
        + b"\r\nContent-Type: application/json\r\n\r\n"
        + r.canonical({"name": profile["name"], "temporaryHold": True})
        + b"\r\n--"
        + boundary
        + b"\r\nContent-Type: application/octet-stream\r\n\r\n"
        + raw
        + b"\r\n--"
        + boundary
        + b"--\r\n"
    )
    with p.NativePrivateWriter(profile) as access:
        assert access.http.trust_env is False
        url = "https://storage.googleapis.com/upload/storage/v1/b/synthetic/o"
        assert (
            access.post(
                url,
                params={"uploadType": "multipart", "ifGenerationMatch": "0"},
                data=body,
                content_type="multipart/related; boundary=t8_closed_pack_boundary",
                timeout=(5, 90),
                allow_redirects=False,
            )
            == "fake-response"
        )
        with pytest.raises(ValueError):
            access.post(
                url,
                params={"uploadType": "multipart", "ifGenerationMatch": "0"},
                data=body.replace(b"RUN_INPUTS", b"OTHER_FILE"),
                content_type="multipart/related; boundary=t8_closed_pack_boundary",
                timeout=(5, 90),
                allow_redirects=False,
            )
        with pytest.raises(ValueError, match="PRIVATE_GET_SCOPE"):
            access.get(
                "https://storage.googleapis.com/arbitrary",
                params={"generation": "1"},
                timeout=(5, 30),
                allow_redirects=False,
            )
    assert len([x for x in calls if x[0] == "POST"]) == 1 and access.token is None


def test_native_sql_real_argv_bounded_snapshot_and_cleanup(monkeypatch):
    monkeypatch.setattr(p, "READER_TEMP_ROOT", Path("/tmp"))
    from test_tagging_run_authority import DB

    monkeypatch.setattr(p.os, "environ", {})
    profile = {
        "db_transport": {"identity": "mfdata_verified_reader", "source": "exact-native-private"}
    }
    monkeypatch.setattr(p, "CAPTURE_PROFILE", profile)
    calls, events = [], []

    def run(argv, cap, timeout):
        calls.append(argv)
        assert timeout == 30 and 0 < cap <= 4194304
        if "get-value" in argv:
            raw = b"(unset)"
        elif "list" in argv:
            assert not any(x.startswith("--account") for x in argv)
            raw = (p.ADMIN + "\n").encode()
        else:
            assert argv == [
                str(p.SDK / "gcloud"),
                "secrets",
                "versions",
                "access",
                "1",
                "--secret=tlws-mf-review-read-dsn-dev",
                "--account=" + p.ADMIN,
                "--project=trillionlane-dev",
            ]
            raw = (
                "host=/cloudsql/"
                + p.INSTANCE
                + " dbname=mfdataindia user=mfdata_verified_reader password=synthetic"
            ).encode()
        return SimpleNamespace(returncode=0, stdout=raw)

    monkeypatch.setattr(p, "bounded_process", run)
    monkeypatch.setattr(p, "pinned", lambda path, sha: events.append(("PIN", str(path), sha)))

    class Process:
        def __init__(self, argv, **kwargs):
            assert (
                argv[:3] == [str(p.SDK / "cloud-sql-proxy"), "--gcloud-auth", "--unix-socket"]
                and argv[-1] == p.INSTANCE
            )
            socket = Path(argv[3]) / p.INSTANCE
            socket.mkdir()
            (socket / ".s.PGSQL.5432").touch()
            events.append("proxy")

        def terminate(self):
            events.append("terminate")

        def wait(self, timeout):
            events.append("wait")

        def poll(self):
            return None

    monkeypatch.setattr(p.subprocess, "Popen", Process)

    class Conn:
        def __init__(self, dsn):
            self.info = SimpleNamespace(user=dsn["user"], dbname=dsn["dbname"], host=dsn["host"])

        def __enter__(self):
            return self

        def __exit__(self, *args):
            events.append("closed")

        def execute(self, sql):
            self.sql = sql
            if sql.startswith("BEGIN"):
                events.append(sql)
                return self
            self.rows = DB().read(sql, 50001)
            return self

        def fetchmany(self, bound):
            return self.rows[:bound]

        def rollback(self):
            events.append("rollback")

    def connect(**dsn):
        assert dsn.pop("autocommit") is True and dsn.pop("row_factory") is p.dict_row
        assert (
            "default_transaction_read_only=on" in dsn["options"] and dsn["connect_timeout"] == "8"
        )
        return Conn(dsn)

    monkeypatch.setattr(p.psycopg, "connect", connect)
    captured = a.db_capture(p.LocalDB(profile))
    assert len(captured["rows"]) == 2 and captured["state"]["dataset_version"] == 175
    assert events[-3:] == ["closed", "terminate", "wait"] and "rollback" in events
    assert len([argv for argv in calls if "secrets" in argv]) == 1


def test_native_api_bounded_fixed_route_and_redirect_rejection(monkeypatch):
    profile = api_profile(monkeypatch)
    api = p.OwnedIAPAPI(profile)
    monkeypatch.setattr(api, "_owned", lambda: True)

    class Response:
        status = 200
        url = "http://127.0.0.1:8085/api/stats"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self, cap):
            assert cap == 2_000_001
            return b'{"synthetic":true}'

    response = Response()

    class Opener:
        def open(self, request, timeout):
            assert request.full_url == response.url and timeout == 30
            return response

    api.opener = Opener()
    assert api.get(a.ROUTES[0], {}, max_bytes=2_000_000, timeout=30) == b'{"synthetic":true}'

    class Redirect:
        def open(self, request, timeout):
            response.url = "https://outside.invalid/"
            return response

    api.opener = Redirect()
    with pytest.raises(ValueError, match="PRIVATE_API_RESPONSE"):
        api.get(a.ROUTES[0], {}, max_bytes=2_000_000, timeout=30)


def test_private_native_transport_cannot_delete_or_update(monkeypatch):
    profile = {"email": "manager@synthetic.invalid"}
    monkeypatch.setattr(p, "PRIVATE_WRITER_PROFILE", profile)
    access = p.NativePrivateWriter(profile)
    for method in ("DELETE", "PATCH", "PUT"):
        with pytest.raises(ValueError, match="PRIVATE_METHOD"):
            access._call(method, "https://storage.googleapis.com/ignored", {})


@pytest.mark.parametrize("path", ["command", "listener"])
def test_streaming_caps_stop_and_reap_real_overflow_child(monkeypatch, path):
    import os
    import sys
    import time

    real_popen = p.subprocess.Popen
    children, probes = [], []
    script = "import os,time;os.write(1,b'x'*65536);time.sleep(60)"

    def popen(argv, **kwargs):
        assert kwargs == dict(
            stdout=p.subprocess.PIPE, stderr=p.subprocess.DEVNULL, bufsize=0, start_new_session=True
        )
        if argv == ["/bin/ps", "-axo", "pgid=,stat="]:
            probe = real_popen(argv, **kwargs)
            probes.append(probe)
            return probe
        if path == "listener":
            assert argv == ["/usr/sbin/lsof", "-nP", "-iTCP:8085", "-sTCP:LISTEN", "-Fp"]
            argv = [sys.executable, "-c", script]
        child = real_popen(argv, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(p.subprocess, "Popen", popen)
    started = time.monotonic()
    if path == "command":
        with pytest.raises(ValueError, match="NATIVE_PROCESS_BOUND"):
            p.command([sys.executable, "-c", script], cap=1024)
    else:
        profile = api_profile(monkeypatch)
        api = p.OwnedIAPAPI(profile)
        api.pid = 100
        monkeypatch.setattr(p, "command", lambda *args: b"100 1\n101 100\n")
        with pytest.raises(ValueError, match="NATIVE_PROCESS_BOUND"):
            api._owned()
    assert time.monotonic() - started < 5  # child would otherwise sleep60s
    assert len(children) == 1 and children[0].poll() is not None
    assert children[0].stdout.closed
    assert len(probes) <= 2
    assert all(probe.returncode == 0 and probe.stdout.closed for probe in probes)
    with pytest.raises(ChildProcessError):
        os.waitpid(children[0].pid, os.WNOHANG)


def test_streaming_timeout_terminates_and_reaps_child(monkeypatch):
    import os
    import sys

    real_popen, children = p.subprocess.Popen, []

    def popen(argv, **kwargs):
        child = real_popen(argv, **kwargs)
        children.append(child)
        return child

    monkeypatch.setattr(p.subprocess, "Popen", popen)
    with pytest.raises(ValueError, match="NATIVE_PROCESS_TIMEOUT"):
        p.bounded_process([sys.executable, "-c", "import time;time.sleep(60)"], 1024, 0.05)
    assert children[0].poll() is not None and children[0].stdout.closed
    with pytest.raises(ChildProcessError):
        os.waitpid(children[0].pid, os.WNOHANG)


def test_streaming_exact_cap_and_nonzero_exit_semantics():
    import sys

    assert (
        p.command([sys.executable, "-c", "import os;os.write(1,b'x'*1024)"], cap=1024)
        == b"x" * 1024
    )
    with pytest.raises(ValueError, match="NATIVE_COMMAND_STOP"):
        p.command([sys.executable, "-c", "raise SystemExit(1)"], cap=1024)
