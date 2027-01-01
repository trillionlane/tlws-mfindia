"""Closed capture activation/owned-proxy contracts with provider-free I/O only."""

from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import os
import subprocess
import sys
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import capture_tagging_systemwide_readonly_once as entry

import tagging_systemwide_iap_route_once as route
import tagging_systemwide_capture_bridge as b
import tagging_systemwide_production_adapters as native
from mfdataindia.enrichment import factsheet_vertex_dev as dev
from mfdataindia.tagging import run_authority as a
from mfdataindia.tagging import systemwide_runtime as r
from test_tagging_run_authority import DB, API


@pytest.fixture(autouse=True)
def provider_free_dependency_injection(monkeypatch):
    # Test adapters only: this never invokes the production CLI activation gate.
    for name, value in (("bridge", b), ("native", native), ("dev", dev), ("a", a), ("r", r)):
        monkeypatch.setattr(entry, name, value)
    monkeypatch.setattr(entry, "_CLI_READY", True)


def fixture(monkeypatch, tmp_path, fault=None):
    source = {
        "operator_head": "f" * 40,
        "admitted_library_base": entry.BASE,
        "code_sha256": "a" * 64,
        "files": {},
    }
    monkeypatch.setattr(entry, "source_binding", lambda: deepcopy(source))
    monkeypatch.setattr(entry, "ARTIFACTS", tmp_path)
    monkeypatch.setattr(
        entry.os, "statvfs", lambda path: SimpleNamespace(f_bavail=4 * 1024**3, f_frsize=1)
    )
    output = tmp_path / "mfdata-t8-current-capture-synthetic"
    db, api = DB(), API()
    api.fault = fault
    events = []

    class Bridge:
        def __init__(self):
            self.serving = {"uid": "current-service", "revision": "current"}
            self.route = {"source": "existing-verified-IAP"}
            self.controls = {"authenticated": True, "unauthenticated": 403}

        def __enter__(self):
            assert (output / "CAPTURE_INTENT.json").exists()
            events.append("bridge-open")
            return self

        def __exit__(self, *_):
            events.append("bridge-closed")

        def attest(self):
            return {
                "native_operator": entry.native.ADMIN,
                "owned_socket": True,
                "serving": self.serving,
            }

        def get(self, *args, **kwargs):
            return api.get(*args, **kwargs)

        def control_checks(self):
            return self.controls

    monkeypatch.setattr(b, "CaptureBridge", Bridge)
    monkeypatch.setattr(entry.native, "CAPTURE_PROFILE", None)
    monkeypatch.setattr(a, "ENROLLED_CAPTURE_PROFILE", None)

    def local_db(profile):
        assert profile is entry.native.CAPTURE_PROFILE
        return db

    monkeypatch.setattr(entry.native, "LocalDB", local_db)
    monkeypatch.setattr(db, "attest", lambda: entry.native.CAPTURE_PROFILE["db_transport"])

    @contextmanager
    def wall(seconds, context):
        assert seconds == 1800
        events.append("wall")
        yield

    monkeypatch.setattr(entry.dev, "process_wall", wall)
    return output, api, db, events


def test_complete_current_census_and_published_set_private_no_spend(monkeypatch, tmp_path):
    output, api, db, events = fixture(monkeypatch, tmp_path)
    result = entry.capture(output)
    assert result["dataset_version"] == 175 and result["canonical_codes"] == 2
    assert not result["pack_enrollment_authorized"] and not result["paid_execution_authorized"]
    assert result["capture_execution"]["operator"] == "admin@trillionlane.in"
    assert result["capture_execution"]["reader"] == "mfdata_verified_reader"
    assert events == ["wall", "bridge-open", "bridge-closed"] and db.rollbacks == 2
    assert entry.native.CAPTURE_PROFILE is None and a.ENROLLED_CAPTURE_PROFILE is None
    assert (output / "AUTHORITY.private.json").exists()
    assert r.sha((output / "TAGS.private.json").read_bytes()) == result["tag_capture_sha256"]
    assert all(p.stat().st_mode & 0o777 == 0o600 for p in output.rglob("*.json"))
    with pytest.raises(FileExistsError):
        entry.capture(output)
    assert events.count("bridge-open") == 1


@pytest.mark.parametrize("fault", ["revision", "snapshot", "family", "missing", "duplicate"])
def test_partial_or_relevant_drift_never_final_authority(monkeypatch, tmp_path, fault):
    output, api, db, events = fixture(monkeypatch, tmp_path, fault)
    with pytest.raises(ValueError):
        entry.capture(output)
    assert (output / "CAPTURE_STOP.json").exists() and not (
        output / "AUTHORITY.private.json"
    ).exists()
    assert events[-1] == "bridge-closed"
    assert entry.native.CAPTURE_PROFILE is None and a.ENROLLED_CAPTURE_PROFILE is None


def test_source_or_control_changed_after_data_has_no_final_receipt(monkeypatch, tmp_path):
    output, api, db, events = fixture(monkeypatch, tmp_path)
    calls = []

    def source():
        calls.append(1)
        return {"code_sha256": "a" * 64 if len(calls) == 1 else "b" * 64}

    monkeypatch.setattr(entry, "source_binding", source)
    with pytest.raises(ValueError, match="CAPTURE_FINAL_SOURCE_OR_WINDOW"):
        entry.capture(output)
    assert (output / "observations/AUTHORITY.private.json").exists()
    assert not (output / "AUTHORITY.private.json").exists()
    assert entry.native.CAPTURE_PROFILE is None and a.ENROLLED_CAPTURE_PROFILE is None


def test_source_failure_before_any_native_calls_or_output(monkeypatch, tmp_path):
    output, api, db, events = fixture(monkeypatch, tmp_path)
    monkeypatch.setattr(
        entry, "source_binding", lambda: (_ for _ in ()).throw(ValueError("CAPTURE_SOURCE_DIRTY"))
    )
    with pytest.raises(ValueError, match="CAPTURE_SOURCE_DIRTY"):
        entry.capture(output)
    assert not output.exists() and events == ["wall"]


def test_default_cli_no_call_and_no_caller_route_authority(tmp_path):
    repo = Path(__file__).resolve().parents[1]
    argv = [
        sys.executable,
        "-I",
        "-S",
        str(repo / "scripts/capture_tagging_systemwide_readonly_once.py"),
    ]
    env = dict(
        os.environ, PYTHONDONTWRITEBYTECODE="1", CAPTURE_PROFILE="forged", APPROVED_SHA256="f" * 64
    )
    value = subprocess.run(argv, env=env, cwd=tmp_path, capture_output=True, text=True, timeout=15)
    assert (
        value.returncode == 0 and value.stdout == "CAPTURE_DEFAULT_NO_CALL\n" and value.stderr == ""
    )
    for flags in (
        ["--port", "8085"],
        ["--pid", "84386"],
        ["--profile", "caller.json"],
        ["--expected-sha256", "f" * 64],
    ):
        value = subprocess.run(
            argv + flags, env=env, cwd=tmp_path, capture_output=True, text=True, timeout=15
        )
        assert value.returncode == 2
    assert not list(tmp_path.iterdir())


def fake_bridge(monkeypatch, fault=None):

    calls, sockets = [], []
    clock = [0.0]
    if fault == "late-read":
        monkeypatch.setattr(b.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(b, "native_files", lambda: calls.append("source-pins"))
    proof = {
        "root_pid": 10,
        "socket_pid": 11,
        "uid": os.getuid(),
        "source_sha256": b.ROUTE_HELPER_SHA,
    }

    def route_proof():
        if fault == "foreign-route":
            raise ValueError("CAPTURE_EXISTING_IAP_UNPROVED")
        return dict(proof)

    monkeypatch.setattr(b, "route_proof", route_proof)
    monkeypatch.setattr(b, "account", lambda: calls.append("account"))
    serving = {
        "service_uid": "uid",
        "origin": b.n.API_ORIGIN,
        "revision": "current",
        "traffic": [{"percent": 100}],
    }
    monkeypatch.setattr(b, "serving", lambda: deepcopy(serving))
    # Native developer-token provenance is the pinned command, not decoded claims.
    token = "header.e30.signature"
    if fault == "token-empty":
        token = ""
    if fault == "token-whitespace":
        token = "header.e30.signature INJECT"

    def management(argv, cap):
        calls.append(("token-command", argv))
        assert argv == [
            str(b.n.SDK / "gcloud"),
            "auth",
            "print-identity-token",
            "--account=" + b.n.ADMIN,
            "--project=trillionlane-dev",
            "--quiet",
        ]
        assert cap == 8192 and (not token or token not in " ".join(argv))
        return token.encode()

    monkeypatch.setattr(b, "management", management)

    class Socket:
        def __init__(self):
            self.left, self.right = b.socket.socketpair()
            sockets.append(self)

        def getpeername(self):
            return ("127.0.0.1", 9999 if fault == "peer" else 1086)

        def settimeout(self, value):
            assert value > 0
            calls.append(("remaining-timeout", value))
            if fault == "late-read" and value <= 1:
                raise TimeoutError("remaining allowance exhausted")

        def fileno(self):
            return self.left.fileno()

        def getpeercert(self):
            return {} if fault == "certificate" else {"verified": True}

        def close(self):
            self.left.close()
            self.right.close()

    def connect(address, timeout):
        assert address == ("127.0.0.1", 1086) and timeout == 30
        calls.append(("owned-socket", address))
        return Socket()

    monkeypatch.setattr(b.socket, "create_connection", connect)

    class Context:
        check_hostname = True
        verify_mode = b.ssl.CERT_REQUIRED

        def wrap_socket(self, raw, server_hostname):
            assert server_hostname == b.API_HOST
            calls.append(("sni", server_hostname))
            return raw

    monkeypatch.setattr(b.ssl, "create_default_context", Context)

    class Response:
        def __init__(self, authenticated):
            self.status = (
                (302 if fault == "redirect" else 403 if fault == "server-rejects-token" else 200)
                if authenticated
                else (200 if fault == "public" else 403)
            )
            self.body = (
                b"x" * (2_000_001 if fault == "oversize" else 70000)
                if fault in {"oversize", "late-read"}
                else b'{"ok":true}'
            )
            self.cursor = 0

        def read(self, cap):
            raw = self.body[self.cursor : self.cursor + cap]
            self.cursor += len(raw)
            if fault == "late-read":
                clock[0] = 29.0
            return raw

        def isclosed(self):
            return self.cursor >= len(self.body)

    class Connection:
        def __init__(self, host, port, timeout, context):
            assert (
                host == b.API_HOST
                and port == 443
                and timeout == 30
                and isinstance(context, Context)
            )
            self.sock = None
            self.auto_open = 1

        def request(self, method, target, headers):
            assert method == "GET" and target.startswith("/api/")
            assert self.auto_open == 0 and self.sock is not None
            assert headers["Host"] == b.API_HOST
            self.authenticated = "Authorization" in headers
            if self.authenticated:
                assert headers["Authorization"] == "Bearer " + token
            else:
                assert set(headers) == {"Host", "Accept"}
            calls.append(("request", target, self.authenticated))
            if fault == "private-exception":
                raise RuntimeError(token)

        def getresponse(self):
            return Response(self.authenticated)

        def close(self):
            if self.sock is not None:
                self.sock.close()

    monkeypatch.setattr(b.http.client, "HTTPSConnection", Connection)
    return calls, sockets


def test_capture_creates_owned_tls_and_true_header_free_control(monkeypatch):
    calls, sockets = fake_bridge(monkeypatch)
    with b.CaptureBridge() as api:
        assert api.controls["authenticated"] and set(
            api.controls["unauthenticated_status"].values()
        ) == {403}
        assert api.attest()["owned_tls_client"]
    assert len([x for x in calls if isinstance(x, tuple) and x[0] == "token-command"]) == 1
    assert len([x for x in calls if isinstance(x, tuple) and x[0] == "request" and not x[2]]) == 2
    assert all(x.left.fileno() == -1 and x.right.fileno() == -1 for x in sockets)
    assert not any("18085" in str(x) or "proxy" in str(x) for x in calls)


@pytest.mark.parametrize(
    "fault",
    [
        "foreign-route",
        "peer",
        "certificate",
        "public",
        "token-empty",
        "token-whitespace",
        "redirect",
        "server-rejects-token",
        "oversize",
        "private-exception",
    ],
)
def test_no_foreign_route_bad_tls_token_redirect_or_public_service_authority(monkeypatch, fault):
    calls, sockets = fake_bridge(monkeypatch, fault)
    with pytest.raises(ValueError) as caught:
        with b.CaptureBridge():
            pytest.fail("must reject")
    assert "header." not in str(caught.value)
    assert all(x.left.fileno() == -1 and x.right.fileno() == -1 for x in sockets)
    if fault == "foreign-route":
        assert "account" not in calls
    if fault in {"peer", "certificate", "token-empty", "token-whitespace"}:
        assert not [x for x in calls if isinstance(x, tuple) and x[0] == "request"]


def test_forward_replacement_and_serving_drift_stop(monkeypatch):
    fake_bridge(monkeypatch)
    with b.CaptureBridge() as api:
        original = b.route_proof
        monkeypatch.setattr(b, "route_proof", lambda: {"changed": True})
        with pytest.raises(ValueError, match="CAPTURE_FIXED_TLS_REQUEST_STOP"):
            api.get(a.ROUTES[0], {}, max_bytes=2_000_000, timeout=30)
        monkeypatch.setattr(b, "route_proof", original)
        monkeypatch.setattr(b, "serving", lambda: {"changed": True})
        with pytest.raises(ValueError, match="CAPTURE_SERVING_DRIFT"):
            api.attest()


def test_missing_existing_iap_is_precise_stop_without_ssh(monkeypatch):
    monkeypatch.setattr(b, "listener", lambda port: set())
    monkeypatch.setattr(b, "management", lambda *args: pytest.fail("no native command"))
    with pytest.raises(ValueError, match="CAPTURE_EXISTING_IAP_UNPROVED"):
        b.route_proof()


@pytest.mark.parametrize("fault", ["split", "bool-percent", "wrong-origin", "wrong-revision"])
def test_fresh_serving_scope_is_closed(monkeypatch, fault):
    value = {
        "metadata": {"uid": "current-uid"},
        "status": {
            "url": b.n.API_ORIGIN,
            "latestReadyRevisionName": b.n.SERVICE + "-current",
            "traffic": [{"percent": 100, "revisionName": b.n.SERVICE + "-current"}],
        },
    }
    if fault == "split":
        value["status"]["traffic"].append({"percent": 1, "revisionName": "other"})
    elif fault == "bool-percent":
        value["status"]["traffic"][0]["percent"] = True
    elif fault == "wrong-origin":
        value["status"]["url"] = "https://outside.invalid"
    else:
        value["status"]["latestReadyRevisionName"] = "foreign-service"
    monkeypatch.setattr(b, "management", lambda *args: r.canonical(value))
    with pytest.raises(ValueError):
        b.serving()


@pytest.mark.parametrize("fault", [None, "uid", "helper", "python", "duplicate-proxy"])
def test_existing_route_is_discovered_from_fixed_source_not_caller_pid(
    monkeypatch, tmp_path, fault
):
    executable = tmp_path / "python-fixed"
    executable.write_bytes(b"synthetic native Python bytes")
    monkeypatch.setattr(b, "PYTHON_HASHES", {r.sha(executable.read_bytes())})
    monkeypatch.setattr(
        b, "listener", lambda port: {20} if port == 1086 else pytest.fail("wrong port")
    )
    monkeypatch.setattr(route, "expected_ssh_command", lambda: "/usr/bin/ssh reviewed-fixed-argv")
    calls = []

    def command(argv, cap):
        calls.append(argv)
        assert argv[0:3] == ["/bin/ps", "-ww", "-p"] and cap == 4096
        pid = argv[3]
        uid = os.getuid() + 1 if fault == "uid" else os.getuid()
        if pid == "20":
            extra = " -o ProxyCommand=foreign" if fault == "duplicate-proxy" else ""
            return f"{uid} 10 /usr/bin/ssh reviewed-fixed-argv{extra}\n".encode()
        helper = "/wrong-helper.py" if fault == "helper" else str(b.ROUTE_HELPER)
        path = executable if fault != "python" else tmp_path / "missing-python"
        return f"{uid} 1 {path} -I -S {helper} --start-read-only-route\n".encode()

    monkeypatch.setattr(b, "management", command)
    if fault:
        with pytest.raises(ValueError):
            b.route_proof()
    else:
        proof = b.route_proof()
        assert (
            proof["root_pid"] == 10
            and proof["socket_pid"] == 20
            and proof["source_sha256"] == b.ROUTE_HELPER_SHA
        )
    assert all("84386" not in argv for argv in calls)


def test_missing_pinned_sdk_binary_stops_before_any_native_auth(monkeypatch):
    calls = []

    def pinned(path, digest):
        calls.append(path)
        if path.name == "ssh":
            raise FileNotFoundError("missing installed component")

    monkeypatch.setattr(b.n, "pinned", pinned)
    monkeypatch.setattr(b, "account", lambda *args: pytest.fail("no account/token call"))
    with pytest.raises(FileNotFoundError):
        b.CaptureBridge().__enter__()
    assert any(path.name == "ssh" for path in calls)


def test_output_outside_private_capture_root_is_never_created(monkeypatch, tmp_path):
    output, api, db, events = fixture(monkeypatch, tmp_path)
    with pytest.raises(ValueError, match="CAPTURE_OUTPUT_SCOPE"):
        entry.capture(tmp_path / "wrong-prefix")
    assert not (tmp_path / "wrong-prefix").exists() and "bridge-open" not in events


def test_source_binding_rejects_dirty_tracked_source(monkeypatch):
    monkeypatch.setattr(
        entry, "INTERPRETER_SHA", r.sha(Path(sys.executable).resolve().read_bytes())
    )
    for name in (
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "ALL_PROXY",
        "CURL_CA_BUNDLE",
        "REQUESTS_CA_BUNDLE",
        "SSL_CERT_FILE",
        "PYTHONHOME",
    ):
        monkeypatch.delenv(name, raising=False)
    calls = []

    def command(argv, cap):
        calls.append(argv)
        assert argv[0] == "git" and "status" in argv
        return b" M scripts/capture_tagging_systemwide_readonly_once.py\n"

    monkeypatch.setattr(entry.native, "command", command)
    with pytest.raises(ValueError, match="CAPTURE_SOURCE_DIRTY"):
        entry.source_binding()
    assert len(calls) == 1


@pytest.mark.parametrize(
    "shadow",
    [
        "scripts/mfdataindia/__init__.py",
        "src/forged.py",
        "scripts/subprocess.py",
        "scripts/pathlib.py",
        "scripts/argparse.py",
    ],
)
def test_shadow_import_stops_before_dependency_side_effect_or_auth(tmp_path, shadow):
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "src").mkdir()
    launcher = repo / "scripts/capture_tagging_systemwide_readonly_once.py"
    launcher.write_bytes(Path(entry.__file__).read_bytes())
    subprocess.run(["/usr/bin/git", "init", "-q", str(repo)], check=True)
    subprocess.run(["/usr/bin/git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(
        [
            "/usr/bin/git",
            "-C",
            str(repo),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "fixture",
        ],
        check=True,
    )
    sentinel = tmp_path / "IMPORT_OR_AUTH_EXECUTED"
    evil = repo / shadow
    evil.parent.mkdir(parents=True, exist_ok=True)
    evil.write_text(f"from pathlib import Path\nPath({str(sentinel)!r}).touch()\n")
    result = subprocess.run(
        [sys.executable, "-I", "-S", str(launcher), "--capture-read-only"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode != 0
    assert result.stderr.strip() == "STOP_CAPTURE_UNTRUSTED_IMPORT_ROOT"
    assert not sentinel.exists()
    normal = subprocess.run(
        [sys.executable, str(launcher), "--capture-read-only"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert normal.returncode != 0
    assert normal.stderr.strip() == "STOP_CAPTURE_ISOLATED_REQUIRED"
    assert not sentinel.exists()


def test_tracked_dependency_edit_stops_before_import(tmp_path):
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "src").mkdir()
    launcher = repo / "scripts/capture_tagging_systemwide_readonly_once.py"
    launcher.write_bytes(Path(entry.__file__).read_bytes())
    dependency = repo / "scripts/tagging_systemwide_capture_bridge.py"
    dependency.write_text("raise RuntimeError('DEPENDENCY_EXECUTED')\n")
    subprocess.run(["/usr/bin/git", "init", "-q", str(repo)], check=True)
    subprocess.run(["/usr/bin/git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(
        [
            "/usr/bin/git",
            "-C",
            str(repo),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "fixture",
        ],
        check=True,
    )
    dependency.write_text("raise RuntimeError('MODIFIED_EXECUTED')\n")
    result = subprocess.run(
        [sys.executable, "-I", "-S", str(launcher), "--capture-read-only"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode != 0
    assert result.stderr.strip() == "STOP_CAPTURE_UNTRUSTED_IMPORT_ROOT"


def test_cli_requires_isolated_interpreter_before_any_capture_import(tmp_path):
    result = subprocess.run(
        [sys.executable, entry.__file__, "--capture-read-only"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode != 0
    assert result.stderr.strip() == "STOP_CAPTURE_ISOLATED_REQUIRED"
    assert not list(tmp_path.iterdir())


def test_real_pth_startup_hook_is_not_processed_by_isolated_no_site_entry(tmp_path):
    venv = tmp_path / "venv"
    subprocess.run(
        [sys.executable, "-m", "venv", "--without-pip", str(venv)], check=True, timeout=30
    )
    python = venv / "bin/python"
    site = next((venv / "lib").glob("python*/site-packages"))
    marker = tmp_path / "PTH_EXECUTED"
    (site / "harmless_marker.pth").write_text(
        f"import pathlib; pathlib.Path({str(marker)!r}).touch()\n"
    )
    # Positive control proves this is a real Python startup hook.
    subprocess.run([str(python), "-I", "-c", "pass"], check=True, timeout=15)
    assert marker.exists()
    marker.unlink()
    result = subprocess.run(
        [str(python), "-I", "-S", entry.__file__],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == "CAPTURE_DEFAULT_NO_CALL\n"
    assert not marker.exists()
    assert not (tmp_path / "AUTH_EXECUTED").exists()


def test_dependency_root_digest_rejects_changed_importable_bytes(monkeypatch, tmp_path):
    (tmp_path / "forged.py").write_text("raise RuntimeError('NO_IMPORT')\n")
    monkeypatch.setattr(entry, "DEPENDENCY_ROOT", tmp_path)
    with pytest.raises(ValueError, match="dependency-digest"):
        entry.verified_dependencies()


def test_hosted_like_checkout_import_is_inert_and_imported_entry_cannot_capture(tmp_path):
    checkout = tmp_path / "home/runner/work/tlws-mfindia/tlws-mfindia"
    scripts = checkout / "scripts"
    scripts.mkdir(parents=True)
    launcher = scripts / Path(entry.__file__).name
    launcher.write_bytes(Path(entry.__file__).read_bytes())
    sentinel = tmp_path / "CAPTURE_DEPENDENCY_IMPORTED"
    (scripts / "tagging_systemwide_capture_bridge.py").write_text(
        f"from pathlib import Path\nPath({str(sentinel)!r}).touch()\n"
    )
    probe = """
import importlib.util, pathlib, subprocess, sys
before = tuple(sys.path), sys.pycache_prefix, sys.dont_write_bytecode
subprocess.run = subprocess.check_output = lambda *a, **k: (_ for _ in ()).throw(AssertionError("NATIVE_CALL"))
spec = importlib.util.spec_from_file_location("hosted_capture", sys.argv[1])
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
assert before == (tuple(sys.path), sys.pycache_prefix, sys.dont_write_bytecode)
assert module.native is module.bridge is module.a is None
assert not module._CLI_READY
assert module.main([]) == 0
assert module.main(["--capture-read-only"]) == 1
try:
    module.capture(pathlib.Path(sys.argv[2]))
except ValueError as error:
    assert str(error) == "CAPTURE_CLI_ENTRY_REQUIRED"
else:
    raise AssertionError("IMPORTED_CAPTURE_ALLOWED")
module.DEPENDENCY_ROOT = pathlib.Path(sys.argv[2]) / "absent-Mac-site-packages"
try:
    module.verified_dependencies()
except ValueError as error:
    assert str(error) == "dependency-digest"
else:
    raise AssertionError("MISSING_ROOT_ACCEPTED")
print("HOSTED_IMPORT_INERT_LIVE_ENTRY_DENIED")
"""
    result = subprocess.run(
        [sys.executable, "-I", "-c", probe, str(launcher), str(tmp_path / "output")],
        env=dict(os.environ, CI="true", GITHUB_WORKSPACE=str(checkout)),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr
    assert "HOSTED_IMPORT_INERT_LIVE_ENTRY_DENIED" in result.stdout
    assert not sentinel.exists() and not (tmp_path / "output").exists()
    collection = checkout / "test_hosted_collection.py"
    collection.write_text(
        f"import sys\nsys.path.insert(0, {str(scripts)!r})\n"
        "import capture_tagging_systemwide_readonly_once as entry\n"
        "assert entry.native is None and not entry._CLI_READY\n"
        "def test_collection_only(): pass\n"
    )
    collected = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-q",
            "-p",
            "no:cacheprovider",
            str(collection),
        ],
        cwd=checkout,
        env=dict(os.environ, CI="true", GITHUB_WORKSPACE=str(checkout)),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert collected.returncode == 0, collected.stdout + collected.stderr
    assert "1 test collected" in collected.stdout
    assert not sentinel.exists()


def test_imported_main_cannot_enroll_even_with_injected_test_adapters(monkeypatch):
    monkeypatch.setattr(
        entry,
        "trusted_import_roots",
        lambda: (_ for _ in ()).throw(AssertionError("MUST_NOT_ENROLL")),
    )
    assert entry.main(["--capture-read-only"]) == 1


def route_local_fixture(monkeypatch, tmp_path):
    import base64
    import hashlib

    key = tmp_path / "google_compute_engine"
    key.write_bytes(b"private bytes must never be copied")
    key.chmod(0o600)
    public = base64.b64encode(b"synthetic public key").decode()
    key.with_suffix(".pub").write_text("ssh-ed25519 " + public + " test\n")
    server = base64.b64encode(b"synthetic server public key").decode()
    known = tmp_path / "google_compute_known_hosts"
    known.write_text("compute.1234 ssh-ed25519 " + server + "\n")
    profile = {
        "posixAccounts": [
            {"primary": True, "operatingSystemType": "LINUX", "username": "admin_fixed"}
        ],
        "sshPublicKeys": {"registered": {"key": "ssh-ed25519 " + public + " test"}},
    }
    host = {
        "key_type": "ssh-ed25519",
        "matching_key_count": 1,
        "host_key_alias": "compute.1234",
        "vm_instance_id": "1234",
        "known_hosts_path": str(known),
        "known_hosts_sha256": route.sha(known.read_bytes()),
        "fingerprint_sha256": "SHA256:"
        + base64.b64encode(hashlib.sha256(b"synthetic server public key").digest())
        .decode()
        .rstrip("="),
    }
    values = {name: {} for name in route.RECEIPTS}
    values.update({"OSLOGIN.private.json": profile, "HOST_KEY_PIN.private.json": host})
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    pins = {}
    for name, value in values.items():
        raw = route.canonical(value)
        (evidence / name).write_bytes(raw)
        (evidence / name).chmod(0o600)
        pins[name] = route.sha(raw)
    monkeypatch.setattr(route, "KEY", key)
    monkeypatch.setattr(route, "EVIDENCE", evidence)
    monkeypatch.setattr(route, "RECEIPTS", pins)
    return key, known, profile


def test_fixed_route_local_identity_host_and_key_witness_no_private_key_read(monkeypatch, tmp_path):
    key, known, profile = route_local_fixture(monkeypatch, tmp_path)
    original = Path.open

    def no_key_read(path, *args, **kwargs):
        assert path != key, "private key must remain with native SSH"
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", no_key_read)
    pins = route.local_pins()
    assert pins["username"] == "admin_fixed" and pins["host_alias"] == "compute.1234"
    assert pins["profile"] == profile and pins["known_hosts"] == str(known)


@pytest.mark.parametrize("fault", ["key-mode", "pubkey", "certificate", "host", "profile"])
def test_fixed_route_local_pin_drift_stops_before_native_auth(monkeypatch, tmp_path, fault):
    key, known, _ = route_local_fixture(monkeypatch, tmp_path)
    if fault == "key-mode":
        key.chmod(0o644)
    elif fault == "pubkey":
        key.with_suffix(".pub").write_text("ssh-ed25519 Zm9yZWlnbg== other\n")
    elif fault == "certificate":
        key.with_name(key.name + "-cert.pub").write_text("foreign certificate")
    elif fault == "host":
        known.write_text("compute.1234 ssh-ed25519 Zm9yZWlnbg==\n")
    else:
        (route.EVIDENCE / "OSLOGIN.private.json").write_bytes(b"{}")
    monkeypatch.setattr(route, "command", lambda *a, **k: pytest.fail("no native auth"))
    with pytest.raises(ValueError):
        route.local_pins()


def test_native_ssh_has_one_explicit_iap_proxy_and_no_agent_key_mutation_or_remote_command(
    monkeypatch, tmp_path
):
    route_local_fixture(monkeypatch, tmp_path)
    argv = route.ssh_argv(route.local_pins())
    proxies = [x for x in argv if x.startswith("ProxyCommand=")]
    assert len(proxies) == 1
    assert "compute start-iap-tunnel tl-dev-tlapi-test-host 22 --listen-on-stdin" in proxies[0]
    assert "--iap-tunnel-disable-connection-check" in proxies[0]
    assert "compute ssh" not in proxies[0] and "--dry-run" not in argv
    assert argv[-3:] == ["-L", "127.0.0.1:1086:" + route.API_HOST + ":443", "compute.1234"]
    for exact in (
        "IdentityAgent=none",
        "ForwardAgent=no",
        "AddKeysToAgent=no",
        "UpdateHostKeys=no",
        "StrictHostKeyChecking=yes",
        "BatchMode=yes",
        "CertificateFile=none",
        "ConnectionAttempts=1",
    ):
        assert exact in argv
    assert "-F" in argv and "-N" in argv and "-T" in argv
    assert "-A" not in argv and "-R" not in argv and "-D" not in argv


def route_run_fixture(monkeypatch, tmp_path, fault=None):
    monkeypatch.setattr(route, "ARTIFACTS", tmp_path)
    monkeypatch.setattr(route, "_CLI_ACTIVE", True)
    monkeypatch.setattr(route, "LIFETIME", 60)
    clock = [0.0]
    monkeypatch.setattr(route.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(
        route.time,
        "sleep",
        lambda seconds: clock.__setitem__(0, clock[0] + (15 if fault == "startup-timeout" else 30)),
    )
    pins = {
        "username": "admin_fixed",
        "host_alias": "compute.1234",
        "known_hosts": "/fixed/known",
        "instance_id": "1234",
        "profile": {},
        "receipt_hashes": {},
    }
    count = [0]

    def local():
        count[0] += 1
        return dict(pins, username="changed") if fault == "pin-drift" and count[0] > 1 else pins

    monkeypatch.setattr(route, "local_pins", local)
    monkeypatch.setattr(route, "child_environment", lambda: {"FIXED": "environment"})
    monkeypatch.setattr(
        route, "source_identity", lambda env: {"head": "f" * 40, "helper_sha256": "a" * 64}
    )
    events = []

    def preflight(pins, env):
        events.append("preflight")
        assert list(tmp_path.glob("*/INTENT.private.json"))
        if fault == "identity":
            raise ValueError("ROUTE_ACTIVE_ACCOUNT")
        if fault == "preflight-expired":
            clock[0] = 30

    monkeypatch.setattr(route, "preflight", preflight)

    class Socket:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def bind(self, address):
            assert address == ("127.0.0.1", 1086)
            if fault == "occupied":
                raise OSError("foreign listener")

    monkeypatch.setattr(route.socket, "socket", Socket)

    class Process:
        pid = 440

        def poll(self):
            return 1 if fault == "disconnect" else None

    def popen(argv, **kwargs):
        events.append("ssh-start")
        assert argv == route.ssh_argv(pins)
        assert kwargs == {
            "env": {"FIXED": "environment"},
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
            "start_new_session": True,
        }
        if fault == "unknown-start":
            raise OSError("unknown process start")
        return Process()

    monkeypatch.setattr(route.subprocess, "Popen", popen)
    monkeypatch.setattr(route, "stop_process", lambda p: events.append(("reaped", p.pid)))
    monkeypatch.setattr(
        route,
        "listener",
        lambda: set() if fault == "startup-timeout" else {999} if fault == "foreign" else {440},
    )
    monkeypatch.setattr(route, "unreaped_child_exited", lambda p: fault == "disconnect")
    return events


def test_fixed_route_owned_lifetime_is_finite_and_redacted(monkeypatch, tmp_path):
    events = route_run_fixture(monkeypatch, tmp_path)
    root = route.run_route()
    assert events == ["preflight", "ssh-start", ("reaped", 440)]
    closed = route.json.loads((root / "CLOSED.private.json").read_bytes())
    assert closed["ready_observed"] and closed["owned_child_reaped"]
    assert not closed["retry_permitted"] and not closed["capture_authorized"]
    assert all(x.stat().st_mode & 0o777 == 0o600 for x in root.iterdir())
    assert b"admin_fixed" not in b"".join(x.read_bytes() for x in root.iterdir())


@pytest.mark.parametrize(
    "fault",
    [
        "identity",
        "occupied",
        "pin-drift",
        "preflight-expired",
        "startup-timeout",
        "foreign",
        "disconnect",
        "unknown-start",
    ],
)
def test_fixed_route_uncertainty_stops_once_and_reaps_only_owned_child(
    monkeypatch, tmp_path, fault
):
    events = route_run_fixture(monkeypatch, tmp_path, fault)
    with pytest.raises((ValueError, OSError)):
        route.run_route()
    roots = list(tmp_path.iterdir())
    assert len(roots) == 1
    assert (roots[0] / "STOP.private.json").exists()
    assert not (roots[0] / "READY.private.json").exists()
    assert events.count("ssh-start") <= 1
    if "ssh-start" in events and fault != "unknown-start":
        assert events[-1] == ("reaped", 440)
    else:
        assert not any(isinstance(x, tuple) for x in events)


def test_route_explicit_start_is_not_available_through_import(monkeypatch, tmp_path):
    monkeypatch.setattr(route, "run_route", lambda: pytest.fail("no imported activation"))
    assert route.main(["--start-read-only-route"]) == 1
    argv = [sys.executable, "-I", "-S", route.__file__]
    result = subprocess.run(argv, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0 and result.stdout == "ROUTE_DEFAULT_NO_CALL\n"
    for extra in (["--host", "other"], ["--key", "other"], ["--port", "22"]):
        assert subprocess.run(argv + extra, capture_output=True, timeout=15).returncode == 2


def test_route_command_caps_while_reading_and_reaps_local_child(monkeypatch):
    original = route.stop_process
    reaped = []

    def stop(process):
        original(process)
        reaped.append(process.poll())

    monkeypatch.setattr(route, "stop_process", stop)
    with pytest.raises(ValueError, match="ROUTE_COMMAND_BOUND"):
        route.command(
            [sys.executable, "-c", "print('x'*10000)"], {"PATH": "/usr/bin:/bin"}, cap=128
        )
    assert reaped and reaped[-1] is not None
    with pytest.raises(ValueError, match="ROUTE_COMMAND_TIMEOUT"):
        route.command(
            [sys.executable, "-c", "import time; time.sleep(30)"],
            {"PATH": "/usr/bin:/bin"},
            timeout=0.05,
        )
    assert len(reaped) == 2 and reaped[-1] is not None


def test_fixed_route_and_bridge_import_on_hosted_without_mac_pins(tmp_path):
    probe = """
import importlib.util, pathlib, subprocess, sys
root = pathlib.Path(sys.argv[1])
sys.path[:0] = [str(root / "scripts"), str(root / "src")]
subprocess.run = subprocess.check_output = subprocess.Popen = lambda *a, **k: (_ for _ in ()).throw(AssertionError("NATIVE_CALL_ON_IMPORT"))
original = pathlib.Path.lstat
def no_mac_probe(path, *args, **kwargs):
    if str(path).startswith(("/Users/deviojha/.ssh", "/Users/deviojha/google-cloud-sdk", "/usr/bin/ssh")):
        raise AssertionError("MAC_PIN_ON_IMPORT")
    return original(path, *args, **kwargs)
pathlib.Path.lstat = no_mac_probe
import tagging_systemwide_iap_route_once as route
import tagging_systemwide_capture_bridge
import capture_tagging_systemwide_readonly_once as capture
assert not route._CLI_ACTIVE and capture.native is None
print("ALL_THREE_IMPORTS_INERT")
"""
    result = subprocess.run(
        [sys.executable, "-I", "-c", probe, str(Path(entry.__file__).resolve().parents[1])],
        env=dict(os.environ, CI="true"),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "ALL_THREE_IMPORTS_INERT" in result.stdout


@pytest.mark.parametrize("fault", [None, "account", "profile", "vm-id", "vm-sa", "oslogin"])
def test_route_native_preflight_is_readonly_and_binds_fresh_profile_and_vm(monkeypatch, fault):
    pins = {"profile": {"one": "fixed profile"}, "instance_id": "1234"}
    monkeypatch.setattr(route, "fixed_file", lambda *args, **kwargs: b"pinned native bytes")
    monkeypatch.setattr(route, "PYTHON_SHA", route.sha(Path(sys.executable).resolve().read_bytes()))
    calls = []

    def command(argv, env, **kwargs):
        calls.append(argv)
        assert "set-iam-policy" not in argv and "ssh" not in argv and "add-metadata" not in argv
        assert "import-ssh-public-key" not in argv
        if "get-value" in argv:
            return b"(unset)\n"
        if "list" in argv:
            assert not any(x.startswith("--account") for x in argv)
            return (
                b"foreign@example.invalid\n"
                if fault == "account"
                else (route.ADMIN + "\n").encode()
            )
        assert "--account=" + route.ADMIN in argv
        if "describe-profile" in argv:
            return route.canonical({"foreign": True} if fault == "profile" else pins["profile"])
        assert argv[1:4] == ["compute", "instances", "describe"]
        return route.canonical(
            {
                "id": "999" if fault == "vm-id" else "1234",
                "name": route.VM,
                "status": "RUNNING",
                "metadata": {
                    "items": [
                        {
                            "key": "enable-oslogin",
                            "value": "FALSE" if fault == "oslogin" else "TRUE",
                        }
                    ]
                },
                "serviceAccounts": [{"email": "foreign" if fault == "vm-sa" else route.WORKER}],
            }
        )

    monkeypatch.setattr(route, "command", command)
    if fault:
        with pytest.raises(ValueError):
            route.preflight(pins, {})
    else:
        route.preflight(pins, {})
        assert len(calls) == 9


def test_route_stop_reaps_only_its_created_process_group_even_if_parent_exited(monkeypatch):
    events = []

    class Process:
        pid = 777
        returncode = None

        def wait(self, timeout):
            events.append(("wait", timeout))
            self.returncode = 0
            return 0

    monkeypatch.setattr(route.os, "killpg", lambda pid, sig: events.append(("kill", pid, sig)))
    monkeypatch.setattr(route, "unreaped_child_exited", lambda p: True)
    route.stop_process(Process())
    assert [x[1] for x in events if x[0] == "kill"] == [777, 777]
    assert [x[2] for x in events if x[0] == "kill"] == [route.signal.SIGTERM, route.signal.SIGKILL]


def test_route_ready_receipt_failure_never_leaves_owned_ssh_running(monkeypatch, tmp_path):
    events = route_run_fixture(monkeypatch, tmp_path)
    original = route.store

    def store(root, name, value):
        if name == "READY.private.json":
            raise OSError("simulated fsync failure")
        return original(root, name, value)

    monkeypatch.setattr(route, "store", store)
    with pytest.raises(OSError):
        route.run_route()
    assert events[-1] == ("reaped", 440)
    assert list(tmp_path.glob("*/STOP.private.json"))
    assert not list(tmp_path.glob("*/READY.private.json"))


def test_route_source_bytes_changed_before_auth_stops(monkeypatch):
    monkeypatch.setattr(route, "fixed_file", lambda *a, **k: b"local changed bytes")

    def command(argv, env, **kwargs):
        if "status" in argv:
            return b""
        if "rev-parse" in argv:
            return b"f" * 40 + b"\n"
        assert "show" in argv
        return b"reviewed bytes"

    monkeypatch.setattr(route, "command", command)
    with pytest.raises(ValueError, match="ROUTE_SOURCE_BYTES"):
        route.source_identity({})


def test_reaped_child_never_receives_any_group_signal(monkeypatch):
    process = SimpleNamespace(pid=777, returncode=0)
    monkeypatch.setattr(route.os, "killpg", lambda *args: pytest.fail("NO_SIGNAL_AFTER_REAP"))
    with pytest.raises(ValueError, match="ROUTE_CHILD_ALREADY_REAPED"):
        route.stop_process(process)


@pytest.mark.parametrize("adapter", ["route", "native"])
def test_unreaped_anchor_survives_both_signals_and_owned_term_resistant_child_is_cleaned(
    monkeypatch,
    adapter,
):
    import time

    exited = route.unreaped_child_exited if adapter == "route" else native._native_unreaped_exit
    cleanup = route.stop_process if adapter == "route" else native._native_failure_cleanup

    code = """
import os, signal, time
read_ready, write_ready = os.pipe()
child = os.fork()
if child == 0:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    os.write(write_ready, b"R")
    time.sleep(30)
else:
    os.read(read_ready, 1)
    print(child, flush=True)
    time.sleep(0.05)
"""
    process = subprocess.Popen(
        [sys.executable, "-I", "-S", "-c", code],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    initial_group = os.getpgid(process.pid)
    child_pid = int(process.stdout.readline())
    deadline = time.monotonic() + 3
    try:
        while not exited(process):
            assert time.monotonic() < deadline
            time.sleep(0.01)
        assert process.returncode is None  # Exited leader is retained, not poll/wait reaped.
        real_kill = route.os.killpg
        signals = []

        def kill_owned(pgid, signum):
            assert process.returncode is None
            assert initial_group == process.pid == pgid
            assert exited(process)
            signals.append(signum)
            real_kill(pgid, signum)

        monkeypatch.setattr(route.os, "killpg", kill_owned)
        cleanup(process)
        assert signals == [route.signal.SIGTERM, route.signal.SIGKILL]
        assert process.returncode == 0
        state = subprocess.run(
            ["/bin/ps", "-p", str(child_pid), "-o", "stat="],
            capture_output=True,
            text=True,
            timeout=3,
        )
        assert state.returncode == 1 or state.stdout.strip().startswith("Z")
    finally:
        if process.returncode is None:
            cleanup(process)
        process.stdout.close()


def test_fixed_tls_rejects_unreviewed_paths_before_creating_or_authenticating_socket(monkeypatch):
    calls, _ = fake_bridge(monkeypatch)
    with b.CaptureBridge() as api:
        count = len(calls)
        for path, params in (
            ("https://foreign.invalid/api/health", {}),
            ("/api/unreviewed", {}),
            (a.ROUTES[0], {"redirect": "foreign"}),
        ):
            with pytest.raises(ValueError):
                api.get(path, params, max_bytes=2_000_000, timeout=30)
        assert len(calls) == count


def test_private_tls_exception_has_no_token_bearing_context(monkeypatch):
    fake_bridge(monkeypatch, "private-exception")
    with pytest.raises(ValueError) as caught:
        with b.CaptureBridge():
            pytest.fail("private failure must stop")
    assert caught.value.__context__ is None
    assert "header.e30.signature" not in str(caught.value)


@pytest.mark.parametrize("fault", ["proxy/type", "api_endpoint_overrides/run", "active-account"])
def test_management_and_token_path_cannot_inherit_proxy_or_other_account(monkeypatch, fault):
    def management(argv, cap):
        if "get-value" in argv:
            return b"foreign" if argv[-1] == fault else b"(unset)"
        assert "list" in argv and not any(x.startswith("--account") for x in argv)
        return b"foreign@example.invalid" if fault == "active-account" else b.ADMIN.encode()

    monkeypatch.setattr(b, "management", management)
    with pytest.raises(ValueError):
        b.account()


@pytest.mark.parametrize("live", [False, True])
def test_darwin_signal_permission_denial_needs_positive_empty_group_proof(monkeypatch, live):
    events = []

    class Process:
        pid = 888
        returncode = None

        def wait(self, timeout):
            events.append("reap")
            self.returncode = 0

    def denied(*args):
        events.append("signal-attempt")
        raise PermissionError("zombie-only or denied group")

    monkeypatch.setattr(route.os, "killpg", denied)
    monkeypatch.setattr(route, "unreaped_child_exited", lambda p: True)
    monkeypatch.setattr(route, "group_has_live_members", lambda pid: live)
    if live:
        with pytest.raises(ValueError, match="ROUTE_GROUP_SIGNAL_DENIED"):
            route.stop_process(Process())
        assert events == ["signal-attempt"]
    else:
        route.stop_process(Process())
        assert events == ["signal-attempt", "signal-attempt", "reap"]


def test_late_tls_body_read_uses_remaining_request_allowance(monkeypatch):
    calls, sockets = fake_bridge(monkeypatch, "late-read")
    with pytest.raises(ValueError):
        with b.CaptureBridge():
            pytest.fail("late read must stop")
    allowances = [x[1] for x in calls if isinstance(x, tuple) and x[0] == "remaining-timeout"]
    assert allowances[-1] <= 1 and allowances[0] == 30
    assert all(x.left.fileno() == -1 for x in sockets)


def test_native_sdk_runtime_is_explicit_pinned_and_has_no_proxy_or_site_hooks(monkeypatch):
    for key in list(os.environ):
        if key.startswith("CLOUDSDK_AUTH_") or key in {
            "GOOGLE_APPLICATION_CREDENTIALS",
            "GOOGLE_GHA_CREDS_PATH",
        }:
            monkeypatch.delenv(key)
    env = route.child_environment()
    assert env["CLOUDSDK_PYTHON"] == str(route.SDK_PYTHON)
    assert str(route.SDK_PYTHON) in route.NATIVE_PINS
    assert env["CLOUDSDK_PYTHON_ARGS"] == "-S"
    assert not any(
        "PROXY" in key or key in {"SSH_AUTH_SOCK", "PYTHONPATH", "VIRTUAL_ENV"} for key in env
    )


def test_native_cleanup_never_signals_reaped_or_unknown_child(monkeypatch):
    monkeypatch.setattr(native.os, "killpg", lambda *args: pytest.fail("NO_SIGNAL_WITHOUT_ANCHOR"))
    native._native_failure_cleanup(SimpleNamespace(pid=777, returncode=0))
    monkeypatch.setattr(
        native,
        "_native_unreaped_exit",
        lambda p: (_ for _ in ()).throw(ValueError("NATIVE_CHILD_OWNERSHIP_LOST")),
    )
    with pytest.raises(ValueError, match="NATIVE_CHILD_OWNERSHIP_LOST"):
        native._native_failure_cleanup(SimpleNamespace(pid=777, returncode=None))


def test_native_failure_signals_precede_single_final_reap(monkeypatch):
    events = []

    class Process:
        pid = 888
        returncode = None

        def wait(self, timeout):
            assert self.returncode is None
            events.append("reap")
            self.returncode = 0

    process = Process()
    monkeypatch.setattr(native, "_native_unreaped_exit", lambda p: True)

    def signal_owned(pid, signum):
        assert process.returncode is None and pid == process.pid
        events.append(signum)

    monkeypatch.setattr(native.os, "killpg", signal_owned)
    native._native_failure_cleanup(process)
    assert events == [route.signal.SIGTERM, route.signal.SIGKILL, "reap"]


@pytest.mark.parametrize("adapter", ["route", "native"])
def test_real_ownership_observer_distinguishes_running_zombie_and_external_reap(
    monkeypatch, adapter
):
    import time

    observe = route.unreaped_child_exited if adapter == "route" else native._native_unreaped_exit
    cleanup = route.stop_process if adapter == "route" else native._native_failure_cleanup
    process = subprocess.Popen(
        [sys.executable, "-I", "-S", "-c", "import sys;sys.stdin.buffer.read(1)"],
        stdin=subprocess.PIPE,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    status = None
    try:
        assert observe(process) is False and process.returncode is None
        process.stdin.write(b"X")
        process.stdin.close()
        deadline = time.monotonic() + 3
        while not observe(process):
            assert time.monotonic() < deadline
            time.sleep(0.01)
        assert process.returncode is None
        pid, status = os.waitpid(process.pid, 0)  # Deliberately simulate an outside reaper.
        assert pid == process.pid and process.returncode is None
        monkeypatch.setattr(
            os, "killpg", lambda *args: pytest.fail("NO_SIGNAL_AFTER_OWNERSHIP_LOSS")
        )
        with pytest.raises(ValueError, match="CHILD_OWNERSHIP_LOST"):
            observe(process)
        with pytest.raises(ValueError, match="CHILD_OWNERSHIP_LOST"):
            cleanup(process)
    finally:
        if status is not None:
            process.returncode = os.waitstatus_to_exitcode(status)
        elif process.returncode is None:
            cleanup(process)


@pytest.mark.parametrize("adapter", ["route", "native"])
@pytest.mark.parametrize("fault", ["pid", "signo", "errno", "code", "echild"])
def test_darwin_waitid_event_is_bound_to_child_before_any_signal(monkeypatch, adapter, fault):
    module = route if adapter == "route" else native
    observe = route.unreaped_child_exited if adapter == "route" else native._native_unreaped_exit
    cleanup = route.stop_process if adapter == "route" else native._native_failure_cleanup
    ready = "_route_observer_ready" if adapter == "route" else "_native_observer_ready"
    monkeypatch.setattr(module, ready, lambda: None)
    monkeypatch.delattr(os, "waitid", raising=False)

    class Waitid:
        def __call__(self, kind, requested_pid, buffer, flags):
            assert kind == os.P_PID and requested_pid == 777 and flags & os.WNOWAIT
            if fault == "echild":
                module.ctypes.set_errno(module.errno.ECHILD)
                return -1
            fields = module.ctypes.cast(buffer, module.ctypes.POINTER(module.ctypes.c_int))
            values = [route.signal.SIGCHLD, 0, 1, 777]
            values[{"signo": 0, "errno": 1, "code": 2, "pid": 3}[fault]] = 999
            for index, value in enumerate(values):
                fields[index] = value
            return 0

    monkeypatch.setattr(
        module.ctypes, "CDLL", lambda *args, **kwargs: SimpleNamespace(waitid=Waitid())
    )
    monkeypatch.setattr(os, "killpg", lambda *args: pytest.fail("NO_SIGNAL_FOR_WRONG_EVENT"))
    process = SimpleNamespace(pid=777, returncode=None)
    with pytest.raises(ValueError, match="CHILD_(EVENT_BINDING|OWNERSHIP_LOST)"):
        observe(process)
    with pytest.raises(ValueError, match="CHILD_(EVENT_BINDING|OWNERSHIP_LOST)"):
        cleanup(process)


@pytest.mark.parametrize("adapter", ["route", "native"])
def test_ownership_loss_after_term_prevents_second_group_signal(monkeypatch, adapter):
    events = []
    module = route if adapter == "route" else native
    cleanup = route.stop_process if adapter == "route" else native._native_failure_cleanup
    observer_name = "unreaped_child_exited" if adapter == "route" else "_native_unreaped_exit"

    def observe(process):
        if events:
            raise ValueError("CHILD_OWNERSHIP_LOST")
        return True

    monkeypatch.setattr(module, observer_name, observe)
    monkeypatch.setattr(os, "killpg", lambda pid, signum: events.append(signum))
    with pytest.raises(ValueError, match="CHILD_OWNERSHIP_LOST"):
        cleanup(SimpleNamespace(pid=777, returncode=None))
    assert events == [route.signal.SIGTERM]


@pytest.mark.parametrize("adapter", ["route", "native"])
@pytest.mark.parametrize(
    "raw,expected",
    [
        (b"888 ?\n777 Z\n", False),
        (b"888 R\r777 Z\n", "SEPARATOR"),
        (b"888 R\v777 Z\n", "SEPARATOR"),
        (b"888 R\f777 Z\n", "SEPARATOR"),
        (b"888 R\x85777 Z\n", "SEPARATOR"),
        (b"888 R\xe2\x80\xa8777 Z\n", "SEPARATOR"),
        (b"888 R\xe2\x80\xa9777 Z\n", "SEPARATOR"),
        (b"888\n777 Z\n", False),
        (b"888 R extra transient columns\n777 Z+\n", False),
        (b"888 \xff\n777 Z\n", False),
        (b"888 ?\n777 S+\n", True),
        (b"888 R\n999 ?\n", False),
        (b"777 Z\n777 R\n", True),
        (b"777 ?\n888 R\n", "TARGET"),
        (b"777\n888 R\n", "TARGET"),
        (b"777 Z extra\n888 R\n", "TARGET"),
        (b"777 \xff\n888 R\n", "TARGET"),
        (b"unknown R\n777 Z\n", "PGID"),
        (b"777x R\n888 Z\n", "PGID"),
        (b"\xef\xbc\x97\xef\xbc\x97\xef\xbc\x97 R\n", "PGID"),
        (b"888 R\n777", "INCOMPLETE"),
        (b"", "INCOMPLETE"),
        (b"888 R\n\n777 Z\n", "PGID"),
    ],
)
def test_group_snapshot_only_skips_provably_unrelated_status_rows(
    monkeypatch, adapter, raw, expected
):
    if adapter == "route":

        def command(argv, env, **kwargs):
            assert argv == ["/bin/ps", "-axo", "pgid=,stat="]
            assert kwargs == {"cap": 1048576, "timeout": 5, "group_cleanup": False}
            return raw

        monkeypatch.setattr(route, "command", command)
        function = route.group_has_live_members
    else:
        original = subprocess.Popen

        def popen(argv, **kwargs):
            assert argv == ["/bin/ps", "-axo", "pgid=,stat="]
            assert kwargs == {
                "stdout": subprocess.PIPE,
                "stderr": subprocess.DEVNULL,
                "bufsize": 0,
                "start_new_session": True,
            }
            return original(
                [sys.executable, "-I", "-S", "-c", "import os;os.write(1," + repr(raw) + ")"],
                **kwargs,
            )

        monkeypatch.setattr(native.subprocess, "Popen", popen)
        function = native._native_group_live
    if isinstance(expected, bool):
        assert function(777) is expected
    else:
        with pytest.raises(ValueError, match="GROUP_SNAPSHOT_" + expected):
            function(777)


@pytest.mark.parametrize("adapter", ["route", "native"])
def test_failed_group_snapshot_producer_is_never_empty_group_proof(monkeypatch, adapter):
    monkeypatch.setattr(os, "killpg", lambda *args: pytest.fail("NO_SIGNAL_FROM_FAILED_SNAPSHOT"))
    if adapter == "route":
        monkeypatch.setattr(
            route,
            "command",
            lambda *args, **kwargs: (_ for _ in ()).throw(ValueError("ROUTE_COMMAND_STOP")),
        )
        function = route.group_has_live_members
    else:
        original = subprocess.Popen

        def popen(argv, **kwargs):
            assert argv == ["/bin/ps", "-axo", "pgid=,stat="]
            return original(
                [
                    sys.executable,
                    "-I",
                    "-S",
                    "-c",
                    "import os;os.write(1,b'888 ?\\n777 Z\\n');raise SystemExit(1)",
                ],
                **kwargs,
            )

        monkeypatch.setattr(native.subprocess, "Popen", popen)
        function = native._native_group_live
    with pytest.raises(ValueError, match="(COMMAND|SNAPSHOT)_STOP"):
        function(777)


@pytest.mark.parametrize("adapter", ["route", "bridge"])
@pytest.mark.parametrize(
    "raw,expected",
    [
        (b"439\n", {439}),
        (b"439\n440\n", {439, 440}),
        (b"", set()),
        (b"p439\nf3\n", None),
        (b"439", None),
        (b"439\r\n", None),
        (b"439\n\n", None),
        (b" 439\n", None),
        (b"0439\n", None),
        (b"0\n", None),
        (b"-439\n", None),
        (b"439 3\n", None),
        (b"439\n439\n", None),
        (b"2147483648\n", None),
        (b"439\r440\n", None),
    ],
)
def test_pid_only_listener_protocol_is_complete_decimal_lf(monkeypatch, adapter, raw, expected):
    def command(argv, env, **kwargs):
        assert argv == [str(route.LSOF), "-nP", "-iTCP:1086", "-sTCP:LISTEN", "-t"]
        assert kwargs == {"cap": 16384, "timeout": 5, "success": (0, 1)}
        return raw

    monkeypatch.setattr(route, "command", command)
    function = route.listener if adapter == "route" else lambda: b.listener(1086)
    if expected is None:
        with pytest.raises(ValueError, match="LISTENER_SHAPE"):
            function()
    else:
        assert function() == expected


@pytest.mark.parametrize(
    "payload,diagnostic",
    [(b"", b""), (b"439\n", b""), (b"", b"PRIVATE_SYNTHETIC_DIAGNOSTIC\n"), (b"", b"\n")],
)
def test_listener_exit_one_is_only_no_listener_with_empty_stdout(monkeypatch, payload, diagnostic):
    original = subprocess.Popen
    argv = route.listener_argv()

    def popen(actual, **kwargs):
        if actual == ["/bin/ps", "-axo", "pgid=,stat="]:
            return original(actual, **kwargs)
        assert actual == argv
        return original(
            [
                sys.executable,
                "-I",
                "-S",
                "-c",
                "import os;os.write(1,"
                + repr(payload)
                + ");os.write(2,"
                + repr(diagnostic)
                + ");raise SystemExit(1)",
            ],
            **kwargs,
        )

    monkeypatch.setattr(route.subprocess, "Popen", popen)
    if payload or diagnostic:
        with pytest.raises(
            ValueError, match="ROUTE_LISTENER_(FAILURE_OUTPUT|DIAGNOSTIC)"
        ) as caught:
            route.command(argv, {"PATH": "/usr/bin:/bin"}, cap=16384, success=(0, 1))
        assert "PRIVATE_SYNTHETIC_DIAGNOSTIC" not in str(caught.value)
        assert caught.value.__context__ is None
    else:
        assert route.command(argv, {"PATH": "/usr/bin:/bin"}, cap=16384, success=(0, 1)) == b""


def test_installed_pid_only_lsof_observes_one_owned_loopback_socket(monkeypatch):
    import shutil

    executable = (
        route.LSOF if route.LSOF.is_file() else Path(shutil.which("lsof") or "/missing-lsof")
    )
    if not executable.is_file():
        pytest.skip("target lsof unavailable on this test platform")
    with b.socket.socket() as owned:
        owned.bind(("127.0.0.1", 0))
        owned.listen(1)
        port = owned.getsockname()[1]
        assert port not in {1085, 1086, 18085}
        monkeypatch.setattr(route, "LSOF", executable)
        monkeypatch.setattr(route, "PORT", port)
        monkeypatch.setattr(b, "FORWARD_PORT", port)
        assert route.listener() == {os.getpid()}
        assert b.listener(port) == {os.getpid()}
    assert route.listener() == set()


def test_multiple_listener_owners_cannot_claim_route_ready(monkeypatch, tmp_path):
    events = route_run_fixture(monkeypatch, tmp_path)
    monkeypatch.setattr(route, "listener", lambda: {440, 999})
    with pytest.raises(ValueError, match="ROUTE_FOREIGN_LISTENER"):
        route.run_route()
    assert events[-1] == ("reaped", 440)
    assert not list(tmp_path.glob("*/READY.private.json"))
    monkeypatch.setattr(b, "listener", lambda port: {440, 999})
    with pytest.raises(ValueError, match="CAPTURE_EXISTING_IAP_UNPROVED"):
        b.route_proof()


def serving_fixture():
    return {
        "metadata": {"uid": "synthetic-uid"},
        "status": {
            "url": b.n.API_ORIGIN,
            "latestReadyRevisionName": b.n.SERVICE + "-current",
            "traffic": [
                {"percent": 100, "latestRevision": True, "revisionName": b.n.SERVICE + "-current"}
            ]
            + [
                {
                    "tag": "history-" + str(i),
                    "revisionName": b.n.SERVICE + "-old-" + str(i),
                    "url": "https://history-"
                    + str(i)
                    + "---"
                    + b.n.API_ORIGIN.removeprefix("https://"),
                }
                for i in range(5)
            ],
        },
    }


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "second-default",
        "tag-percent",
        "tag-latest",
        "duplicate",
        "unknown",
        "bad-url",
        "bad-revision",
        "current-revision-tag",
        "missing-tag",
    ],
)
def test_serving_default_and_tagged_history_closed(monkeypatch, fault):
    value = serving_fixture()
    rows = value["status"]["traffic"]
    if fault == "second-default":
        rows.append(deepcopy(rows[0]))
    elif fault == "tag-percent":
        rows[1]["percent"] = 0
    elif fault == "tag-latest":
        rows[1]["latestRevision"] = False
    elif fault == "duplicate":
        rows.append(deepcopy(rows[1]))
    elif fault == "unknown":
        rows[1]["extra"] = True
    elif fault == "bad-url":
        rows[1]["url"] = "https://outside.invalid"
    elif fault == "bad-revision":
        rows[1]["revisionName"] = "other-service-old"
    elif fault == "current-revision-tag":
        rows[1]["revisionName"] = value["status"]["latestReadyRevisionName"]
    elif fault == "missing-tag":
        del rows[1]["tag"]
    monkeypatch.setattr(b, "management", lambda *args: r.canonical(value))
    if fault:
        with pytest.raises(ValueError, match="CAPTURE_SERVING_SPLIT"):
            b.serving()
    else:
        assert b.serving()["traffic"] == rows


@pytest.mark.parametrize(
    "substage",
    [
        "native-files",
        "route-proof",
        "account",
        "serving",
        "token",
        "tls-context",
        "controls",
        "PRIVATE_TOKEN_SENTINEL",
    ],
)
def test_private_stop_bridge_substage_allowlist(monkeypatch, tmp_path, substage):
    output, *_ = fixture(monkeypatch, tmp_path)

    class Broken:
        def __init__(self):
            self.substage = substage

        def __enter__(self):
            raise ValueError("PRIVATE_EXCEPTION_SENTINEL")

        def __exit__(self, *_):
            pass

    monkeypatch.setattr(b, "CaptureBridge", Broken)
    with pytest.raises(ValueError):
        entry.capture(output)
    raw = (output / "CAPTURE_STOP.json").read_bytes()
    value = r.decode(raw)
    assert value["bridge_substage"] == (substage if substage in b.BRIDGE_SUBSTAGES else "unknown")
    assert b"PRIVATE_" not in raw


@pytest.mark.parametrize("gate", list(sorted(b.BRIDGE_SUBSTAGES)))
def test_actual_bridge_enter_records_subgate_before_failure(monkeypatch, gate):
    def step(name, result=None):
        def run(*args, **kwargs):
            if gate == name:
                raise ValueError("PRIVATE_NATIVE_SENTINEL")
            return result

        return run

    monkeypatch.setattr(b, "native_files", step("native-files"))
    monkeypatch.setattr(b, "route_proof", step("route-proof", {}))
    monkeypatch.setattr(b, "account", step("account"))
    monkeypatch.setattr(b, "serving", step("serving", {}))
    monkeypatch.setattr(b, "management", step("token", b"a.b.c"))
    monkeypatch.setattr(
        b.ssl,
        "create_default_context",
        step("tls-context", SimpleNamespace(check_hostname=True, verify_mode=b.ssl.CERT_REQUIRED)),
    )
    monkeypatch.setattr(b.CaptureBridge, "control_checks", step("controls", {}))
    api = b.CaptureBridge()
    with pytest.raises(ValueError):
        api.__enter__()
    assert api.substage == gate
    assert api._token is None


@pytest.mark.parametrize(
    "fault", [None, "mode", "owner", "long-instance", "wrong-parent", "symlink"]
)
def test_reader_short_private_directory_before_secret_or_proxy(monkeypatch, tmp_path, fault):
    monkeypatch.setattr(native, "READER_TEMP_ROOT", Path("/tmp"))
    profile = {"db_transport": {"fixed": True}}
    monkeypatch.setattr(native, "CAPTURE_PROFILE", profile)
    db = native.LocalDB(profile)
    monkeypatch.setattr(db, "attest", lambda: profile["db_transport"])
    original = native.tempfile.TemporaryDirectory
    seen = []

    @contextmanager
    def directory(*, prefix, dir):
        assert prefix == "t8-private-reader-" and dir == Path("/tmp")
        with original(prefix=prefix, dir=dir if fault != "wrong-parent" else str(tmp_path)) as d:
            if fault == "mode":
                os.chmod(d, 0o755)
            if fault == "symlink":
                link = Path(d + "-link")
                link.symlink_to(d, target_is_directory=True)
                try:
                    yield str(link)
                finally:
                    link.unlink()
            else:
                yield d

    monkeypatch.setattr(native.tempfile, "TemporaryDirectory", directory)
    monkeypatch.setenv("TMPDIR", str(tmp_path / ("long" * 40)))
    if fault == "long-instance":
        monkeypatch.setattr(native, "INSTANCE", "x" * 120)
    if fault == "owner":
        monkeypatch.setattr(native.os, "getuid", lambda: -1)

    def secret(*args):
        seen.append("secret")
        assert db.substage == "reader-config"
        raise ValueError("SYNTHETIC_SECRET_STOP")

    monkeypatch.setattr(native, "command", secret)
    monkeypatch.setattr(native.subprocess, "Popen", lambda *args, **kw: pytest.fail("no proxy"))
    with pytest.raises(
        ValueError, match="SYNTHETIC_SECRET_STOP" if fault is None else "PRIVATE_READER_DIRECTORY"
    ):
        with db.connection():
            pytest.fail("no connection")
    assert seen == (["secret"] if fault is None else [])
    assert db.substage == ("reader-config" if fault is None else "directory")


@pytest.mark.parametrize("substage", sorted(native.DB_SUBSTAGES) + ["PRIVATE_PASSWORD_SENTINEL"])
def test_private_db_substage_receipt_is_fixed(monkeypatch, tmp_path, substage):
    output, *_ = fixture(monkeypatch, tmp_path)
    db = SimpleNamespace(substage=substage)
    monkeypatch.setattr(native, "LocalDB", lambda *args: db)

    def fail(*args):
        raise ValueError("PRIVATE_SQL_CREDENTIAL_SENTINEL")

    monkeypatch.setattr(a, "capture", fail)
    with pytest.raises(ValueError):
        entry.capture(output)
    raw = (output / "CAPTURE_STOP.json").read_bytes()
    assert r.decode(raw)["db_substage"] == (
        substage if substage in native.DB_SUBSTAGES else "unknown"
    )
    assert b"PRIVATE_" not in raw


def test_reader_query_markers_preserve_closed_sql(monkeypatch):
    owner = SimpleNamespace(substage="db-verification")

    class Conn:
        def execute(self, sql):
            return self

        def fetchmany(self, bound):
            return []

        def rollback(self):
            pass

    conn = native.ReaderConnection(Conn(), owner)
    conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
    assert owner.substage == "begin"
    for sql, stage in [
        (a.IDENTITY_SQL, "identity-query"),
        (a.REVISION_SQL, "revision-query"),
        (a.source_evidence.CATALOGUE_SQL, "catalogue-query"),
        (a.source_evidence.FAMILY_SQL, "family-query"),
    ]:
        conn.read(sql, 2)
        assert owner.substage == stage
    with pytest.raises(ValueError):
        conn.read("SELECT secret", 2)
    conn.rollback()
    assert owner.substage == "snapshot-validation"


@pytest.mark.skipif(sys.platform != "darwin", reason="exact installed Mac socket-path regression")
def test_installed_default_socket_path_fails_fixed_private_path_binds():
    import socket
    import tempfile

    for root, expected in [(None, False), ("/private/tmp", True)]:
        with tempfile.TemporaryDirectory(prefix="t8-private-reader-", dir=root) as directory:
            target = Path(directory) / native.INSTANCE
            target.mkdir(mode=0o700)
            path = target / ".s.PGSQL.5432"
            sock = socket.socket(socket.AF_UNIX)
            try:
                if expected:
                    assert len(os.fsencode(path)) <= 103
                    sock.bind(str(path))
                else:
                    assert len(os.fsencode(path)) > 103
                    with pytest.raises(OSError, match="too long"):
                        sock.bind(str(path))
            finally:
                sock.close()


def test_production_reader_temp_root_is_fixed_mac_private_tmp():
    assert native.READER_TEMP_ROOT == Path("/private/tmp")


@pytest.mark.parametrize("phase", ["execute", "fetch"])
@pytest.mark.parametrize(
    "state", list(native.DB_SQLSTATE_CATEGORIES) + [None, "PRIVATE_STATE_SENTINEL", ["42501"]]
)
def test_catalogue_read_fixed_phase_and_sqlstate_only(phase, state):
    class Failure(native.psycopg.Error):
        sqlstate = state

    error = Failure("PRIVATE_QUERY_CREDENTIAL_SENTINEL")
    owner = SimpleNamespace(substage="constructed", read_phase="unknown", sql_category="unknown")

    class Conn:
        def execute(self, sql):
            assert sql == a.source_evidence.CATALOGUE_SQL
            if phase == "execute":
                raise error
            return self

        def fetchmany(self, bound):
            assert bound == 50002
            raise error

    conn = native.ReaderConnection(Conn(), owner)
    with pytest.raises(Failure) as caught:
        conn.read(a.source_evidence.CATALOGUE_SQL, 50001)
    assert caught.value is error
    assert owner.substage == "catalogue-query" and owner.read_phase == phase
    assert owner.sql_category == (
        native.DB_SQLSTATE_CATEGORIES.get(state, "unknown") if type(state) is str else "unknown"
    )


@pytest.mark.parametrize("fault", ["bound", "convert", "non-db", "state-property", None])
def test_catalogue_read_bound_conversion_and_unknown_preserve_stop(fault):
    owner = SimpleNamespace(substage="constructed", read_phase="unknown", sql_category="unknown")

    class Failure(native.psycopg.Error):
        def __init__(self, message):
            Exception.__init__(self, message)

        @property
        def sqlstate(self):
            raise ValueError("PRIVATE_STATE_SENTINEL")

    error = (
        Failure("PRIVATE_ERROR_SENTINEL")
        if fault == "state-property"
        else ValueError("PRIVATE_ERROR_SENTINEL")
    )
    error.sqlstate_fake = "42501"

    class Conn:
        def execute(self, sql):
            if fault in {"non-db", "state-property"}:
                raise error
            return self

        def fetchmany(self, bound):
            return (
                [object()]
                if fault == "convert"
                else ([{}, {}, {}] if fault == "bound" else [{"code": 1}])
            )

    conn = native.ReaderConnection(Conn(), owner)
    if fault is None:
        assert conn.read(a.source_evidence.CATALOGUE_SQL, 2) == [{"code": 1}]
        assert owner.read_phase == "complete"
    else:
        with pytest.raises((ValueError, TypeError, native.psycopg.Error)):
            conn.read(a.source_evidence.CATALOGUE_SQL, 2)
        assert (
            owner.read_phase
            == (
                {
                    "non-db": "execute",
                    "state-property": "execute",
                    "convert": "convert",
                    "bound": "bound",
                }[fault]
            )
        )
    assert owner.sql_category == "unknown"


@pytest.mark.parametrize(
    "phase,category",
    [
        ("execute", "undefined-column"),
        ("fetch", "query-cancelled"),
        ("fetch", "transaction-timeout"),
        ("bound", "unknown"),
        ("convert", "unknown"),
        ("PRIVATE_PHASE_SENTINEL", "PRIVATE_STATE_SENTINEL"),
    ],
)
def test_private_catalogue_diagnostic_receipt_has_no_raw_exception(
    monkeypatch, tmp_path, phase, category
):
    output, *_ = fixture(monkeypatch, tmp_path)
    db = SimpleNamespace(substage="catalogue-query", read_phase=phase, sql_category=category)
    monkeypatch.setattr(native, "LocalDB", lambda *args: db)

    def fail(*args):
        raise ValueError("PRIVATE_SQL_CREDENTIAL_SENTINEL")

    monkeypatch.setattr(a, "capture", fail)
    with pytest.raises(ValueError):
        entry.capture(output)
    raw = (output / "CAPTURE_STOP.json").read_bytes()
    value = r.decode(raw)
    assert value["db_read_phase"] == (phase if phase in native.DB_READ_PHASES else "unknown")
    assert value["db_sql_category"] == (
        category if category in native.DB_SQL_CATEGORIES else "unknown"
    )
    assert b"PRIVATE_" not in raw


def status_fixture(mode="exact176"):
    from mfdataindia.tagging import current_status as status

    base_db, original_api = DB(), API()
    state = {"dataset_version": 176, "nav_last": "2026-12-30", "source_content_hash": "a" * 64}
    stats = dict(
        state,
        dataset_refreshed_at="2026-12-31T10:00:00Z",
        nav_first="2010-01-01",
        nav_rows=100,
        schemes_total=2,
    )
    metadata = {
        "snapshot_id": original_api.snapshot,
        "published_funds": 2,
        "policy_version": a.policy.VERSION,
    }
    docs = [
        {"code": fund["code"], "dimension": doc["dimension"], "document": deepcopy(doc)}
        for fund in original_api.funds
        for doc in fund["assessments"]
    ]
    docs.sort(key=lambda x: (x["code"], x["dimension"]))
    raw = b"".join(r.canonical(x) + b"\n" for x in docs)
    expected = {
        "authority_sha256": "a" * 64,
        "tags_sha256": "b" * 64,
        "census": {
            "state": state,
            "catalogue": base_db.read(a.source_evidence.CATALOGUE_SQL, 50001),
            "families": base_db.read(a.source_evidence.FAMILY_SQL, 50001),
        },
        "stats": stats,
        "metadata": metadata,
        "tag_rows": len(docs),
        "tag_digest": r.sha(raw),
        "tag_bytes": len(raw),
    }

    class StatusDB(DB):
        def __init__(self):
            super().__init__()
            self.state = deepcopy(state)
            self.statuses = [
                {"code": 101, "is_active": False, "is_defunct": False},
                {"code": 102, "is_active": True, "is_defunct": False},
            ]
            self.tags = deepcopy(docs)
            self.tag_calls = self.tag_closed = 0
            self.fault = None

        def read(self, sql, bound):
            self.calls.append(sql)
            if sql == a.REVISION_SQL:
                return [deepcopy(self.state)]
            if sql == status.STATUS_SQL:
                return deepcopy(self.statuses)
            if sql == a.source_evidence.CATALOGUE_SQL and self.fault == "catalogue":
                return []
            if sql == a.source_evidence.FAMILY_SQL and self.fault == "family":
                return []
            return base_db.read(sql, bound)

        @contextmanager
        def tag_projection(self):
            self.tag_calls += 1
            try:
                if self.fault == "denied":
                    raise native.psycopg.errors.InsufficientPrivilege("PRIVATE_DB_SENTINEL")
                if self.fault == "timeout":
                    raise native.psycopg.errors.QueryCanceled("PRIVATE_DB_SENTINEL")
                yield iter(self.tags)
            finally:
                self.tag_closed += 1

    class StatusAPI(API):
        def __init__(self):
            super().__init__()
            self.stats = deepcopy(stats)
            self.meta = deepcopy(metadata)
            self.fault = None

        def get(self, path, params, **bounds):
            assert (
                path in a.ROUTES[:2]
                and params == {}
                and bounds == {"max_bytes": 2000000, "timeout": 30}
            )
            self.calls.append((path, params))
            value = deepcopy(self.stats if path == a.ROUTES[0] else self.meta)
            if self.fault == "after" and len(self.calls) > 2:
                value["PRIVATE_DRIFT"] = True
            return r.canonical(value)

    db, api = StatusDB(), StatusAPI()
    if mode == "nav-equivalence":
        db.state.update(dataset_version=177, nav_last="2026-12-31")
        api.stats.update(
            dataset_version=177,
            nav_last="2026-12-31",
            nav_rows=101,
            dataset_refreshed_at="2026-12-31T20:00:00Z",
        )
    profile = {"db_transport": db.attest(), "api_transport": api.attest()}
    return status, expected, db, api, profile


@pytest.mark.parametrize("mode", ["exact176", "nav-equivalence"])
def test_status_two_explicit_modes_preserve_all_plan_inactive_rows(mode):
    status, expected, db, api, profile = status_fixture(mode)
    raw, receipt = status.capture(
        db, api, expected, mode, profile, started=0, monotonic=lambda: 1, context={}
    )
    assert receipt["counts"] == {
        "canonical_codes": 2,
        "nondefunct": 2,
        "active_nondefunct": 1,
        "inactive_nondefunct": 1,
        "defunct": 0,
    }
    assert r.decode(raw)["rows"][0]["is_active"] is False
    assert db.tag_calls == (1 if mode == "nav-equivalence" else 0)
    assert db.tag_closed == db.tag_calls and db.connections == db.rollbacks == 1
    assert len(api.calls) == 4 and not receipt["paid_execution_authorized"]
    if mode == "exact176":
        assert (
            a.source_evidence.CATALOGUE_SQL not in db.calls
            and a.source_evidence.FAMILY_SQL not in db.calls
        )
        assert receipt["tag_projection_proof"] is None
    else:
        assert receipt["tag_projection_proof"]["sha256"] == expected["tag_digest"]


@pytest.mark.parametrize(
    "fault",
    ["missing", "duplicate", "extra", "order", "null", "int-bool", "bool-code", "unknown-key"],
)
def test_status_projection_complete_and_exact_typed_flags(fault):
    status, expected, db, api, profile = status_fixture()
    if fault == "missing":
        db.statuses.pop()
    elif fault == "duplicate":
        db.statuses[1] = deepcopy(db.statuses[0])
    elif fault == "extra":
        db.statuses.append({"code": 103, "is_active": True, "is_defunct": False})
    elif fault == "order":
        db.statuses.reverse()
    elif fault == "null":
        db.statuses[0]["is_defunct"] = None
    elif fault == "int-bool":
        db.statuses[0]["is_active"] = 1
    elif fault == "bool-code":
        db.statuses[0]["code"] = True
    else:
        db.statuses[0]["raw_error"] = "PRIVATE_SENTINEL"
    with pytest.raises(ValueError):
        status.capture(
            db, api, expected, "exact176", profile, started=0, monotonic=lambda: 1, context={}
        )
    assert db.rollbacks == 1 and db.tag_calls == 0


@pytest.mark.parametrize(
    "fault",
    [
        "catalogue",
        "family",
        "metadata",
        "api-after",
        "wrong-version",
        "wrong-source",
        "tag-value",
        "tag-snapshot",
        "tag-order",
        "tag-duplicate",
        "tag-missing",
        "tag-extra",
        "denied",
        "timeout",
    ],
)
def test_nav_equivalence_rejects_drift_and_never_falls_back(fault):
    status, expected, db, api, profile = status_fixture("nav-equivalence")
    if fault in {"catalogue", "family", "denied", "timeout"}:
        db.fault = fault
    elif fault == "metadata":
        api.meta["snapshot_id"] = "b" * 64
    elif fault == "api-after":
        api.fault = "after"
    elif fault == "wrong-version":
        db.state["dataset_version"] = 176
    elif fault == "wrong-source":
        db.state["source_content_hash"] = "c" * 64
    elif fault == "tag-value":
        db.tags[0]["document"]["reason"] = "PRIVATE_TAMPER"
    elif fault == "tag-snapshot":
        db.tags[0]["document"]["snapshot_id"] = "c" * 64
    elif fault == "tag-order":
        db.tags.reverse()
    elif fault == "tag-duplicate":
        db.tags[1] = deepcopy(db.tags[0])
    elif fault == "tag-missing":
        db.tags.pop()
    else:
        db.tags.append(deepcopy(db.tags[-1]))
    with pytest.raises((ValueError, native.psycopg.Error)):
        status.capture(
            db,
            api,
            expected,
            "nav-equivalence",
            profile,
            started=0,
            monotonic=lambda: 1,
            context={},
        )
    assert db.connections <= 1 and db.tag_calls <= 1 and len(api.calls) <= 4


def test_status_exact_revision_drift_and_mode_missing_stop_before_db():
    status, expected, db, api, profile = status_fixture("nav-equivalence")
    with pytest.raises(ValueError, match="STATUS_EXACT_REVISION"):
        status.capture(
            db, api, expected, "exact176", profile, started=0, monotonic=lambda: 1, context={}
        )
    assert db.connections == 0
    api.calls.clear()
    with pytest.raises(ValueError, match="STATUS_MODE"):
        status.capture(db, api, expected, None, profile, started=0, monotonic=lambda: 1, context={})
    assert not api.calls and db.connections == 0


def test_status_flags_scale_14611_and_booleans_do_not_filter_active():
    from mfdataindia.tagging import current_status as status

    codes = list(range(1, 14612))
    rows = [{"code": c, "is_active": c % 2 == 0, "is_defunct": c % 17 == 0} for c in codes]
    assert len(status.flags(rows, codes)) == 14611
    rows[-1]["is_defunct"] = 0
    with pytest.raises(ValueError):
        status.flags(rows, codes)


@pytest.mark.parametrize(
    "fault", [None, "oversized", "null", "extra-oversized", "batch", "denial", "timeout"]
)
def test_native_stream_query_keeps_all_rows_visible_and_closes(monkeypatch, fault):
    from mfdataindia.tagging import current_status as status

    assert (
        "WHERE" not in status.TAG_SQL
        and "CASE WHEN octet_length(document::text)<=1024" in status.TAG_SQL
    )
    assert "LIMIT 292221" in status.TAG_SQL
    _, _, db, _, _ = status_fixture()
    rows = [dict(x, document_bytes=len(r.canonical(x["document"]))) for x in db.tags]
    events = []
    owner = SimpleNamespace(substage="", read_phase="", sql_category="unknown")
    if fault == "oversized":
        rows[0].update(document_bytes=1025, document=None)
    if fault == "null":
        rows[0].update(document_bytes=None, document=None)
    if fault == "extra-oversized":
        monkeypatch.setattr(status, "TAG_ROWS", len(rows))
        rows.append({"code": 999, "dimension": "amc", "document_bytes": 99999, "document": None})

    class Cursor:
        def __enter__(self):
            events.append("open")
            return self

        def __exit__(self, *args):
            events.append("closed")

        def execute(self, sql):
            assert sql == status.TAG_SQL
            events.append("execute")
            if fault == "denial":
                raise native.psycopg.errors.InsufficientPrivilege("PRIVATE_SQL_SENTINEL")

        def fetchmany(self, size):
            assert size == 2048
            events.append("fetch")
            if fault == "timeout":
                raise native.psycopg.errors.QueryCanceled("PRIVATE_SQL_SENTINEL")
            if fault == "batch":
                return [{}] * (size + 1)
            result = rows[:size]
            del rows[:size]
            return result

    class Conn:
        def cursor(self, **kwargs):
            assert kwargs == {
                "name": "mfdata_t8_status_tags",
                "row_factory": native.dict_row,
                "withhold": False,
            }
            return Cursor()

    conn = native.ReaderConnection(Conn(), owner)
    if fault:
        with pytest.raises((ValueError, native.psycopg.Error)):
            with conn.tag_projection() as stream:
                list(stream)
    else:
        with conn.tag_projection() as stream:
            assert len(list(stream)) == 40
    assert events.count("execute") == 1 and events[-1] == "closed"
    if fault == "denial":
        assert owner.sql_category == "insufficient-privilege"
    if fault == "timeout":
        assert owner.sql_category == "query-cancelled"


@pytest.mark.parametrize("fault", [None, "private-error", "fixed-error", "final-controls"])
def test_status_entry_retains_private_receipt_or_fixed_stop(monkeypatch, tmp_path, fault):
    from mfdataindia.tagging import current_status as status

    output, *_ = fixture(monkeypatch, tmp_path)

    class StatusBridge(b.CaptureBridge):
        def __enter__(self):
            assert (output / "STATUS_INTENT.json").exists()
            return self

    monkeypatch.setattr(b, "CaptureBridge", StatusBridge)
    expected = {
        "authority_sha256": "a" * 64,
        "serving": {"uid": "current-service", "revision": "current"},
    }
    monkeypatch.setattr(status, "baseline", lambda: deepcopy(expected))
    fake_db = SimpleNamespace(substage="status-query", read_phase="fetch", sql_category="unknown")
    monkeypatch.setattr(native, "LocalDB", lambda *args: fake_db)

    def capture(db, api, baseline, mode, profile, **kwargs):
        assert native.CAPTURE_PROFILE is profile and mode == "exact176"
        if fault == "private-error":
            kwargs["context"]["stage"] = "PRIVATE_STAGE_SENTINEL"
            raise ValueError("PRIVATE_PASSWORD_SENTINEL")
        if fault == "fixed-error":
            kwargs["context"]["stage"] = "status-flags"
            raise ValueError("STATUS_ROW")
        if fault == "final-controls":
            api.control_checks = lambda: {"changed": True}
        raw = r.canonical({"rows": [{"code": 101, "is_active": False, "is_defunct": False}]})
        return raw, {"status_sha256": r.sha(raw), "paid_execution_authorized": False}

    monkeypatch.setattr(status, "capture", capture)
    if fault:
        with pytest.raises(ValueError):
            entry.capture_status(output, "exact176")
        raw = (output / "STATUS_STOP.json").read_bytes()
        value = r.decode(raw)
        assert b"PRIVATE_" not in raw and not (output / "STATUS_AUTHORITY.private.json").exists()
        assert value["reason"] == (
            "STATUS_ROW"
            if fault == "fixed-error"
            else "STATUS_FINAL_CONTROL_DRIFT"
            if fault == "final-controls"
            else "unknown"
        )
    else:
        receipt = entry.capture_status(output, "exact176")
        assert receipt["read_only"] and not receipt["tag_body_files_created"]
        for p in output.iterdir():
            assert p.stat().st_mode & 0o777 == 0o600
        with pytest.raises(FileExistsError):
            entry.capture_status(output, "exact176")
    assert native.CAPTURE_PROFILE is None


def test_status_imported_main_missing_mode_and_no_call_defaults(monkeypatch, tmp_path):
    monkeypatch.setattr(
        entry, "_activate_cli", lambda: pytest.fail("must not activate without explicit mode")
    )
    assert entry.main([]) == 0
    assert entry.main(["--capture-status-read-only", "--output", str(tmp_path)]) == 1
    assert (
        entry.main(["--capture-read-only", "--status-mode", "exact176", "--output", str(tmp_path)])
        == 1
    )


def test_status_native_closed_query_and_invalid_bound():
    from mfdataindia.tagging import current_status as status

    calls = []

    class Conn:
        def execute(self, sql):
            calls.append(sql)
            return self

        def fetchmany(self, n):
            return []

    conn = native.ReaderConnection(Conn())
    assert conn.read(status.STATUS_SQL, 50001) == []
    for sql, bound in [
        (status.TAG_SQL, 292220),
        (status.STATUS_SQL, True),
        (status.STATUS_SQL, 50002),
        ("SELECT is_defunct FROM mf.funds", 2),
    ]:
        with pytest.raises(ValueError):
            conn.read(sql, bound)
    assert calls == [status.STATUS_SQL]


@pytest.mark.parametrize(
    "key,value",
    [
        ("nav_rows", True),
        ("nav_last", "PRIVATE_NOT_A_DATE"),
        ("dataset_refreshed_at", "PRIVATE_TOKEN_SENTINEL"),
        ("dataset_version", True),
    ],
)
def test_status_nav_envelope_is_typed_not_a_blanket_ignored_field(key, value):
    status, expected, db, api, profile = status_fixture("nav-equivalence")
    api.stats[key] = value
    with pytest.raises(ValueError, match="STATUS_NAV_METADATA"):
        status.capture(
            db,
            api,
            expected,
            "nav-equivalence",
            profile,
            started=0,
            monotonic=lambda: 1,
            context={},
        )
    assert db.connections == 0


@pytest.mark.parametrize("cleanup", ["error", "suppress", "normal"])
def test_tag_transaction_timeout_primary_survives_cursor_cleanup(cleanup):
    error = native.psycopg.errors.TransactionTimeout("PRIVATE_SQL_SENTINEL")
    owner = SimpleNamespace(substage="", read_phase="", sql_category="unknown")
    events = []

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            events.append("close")
            if cleanup == "error":
                raise native.psycopg.errors.OperationalError("PRIVATE_CLEANUP_SENTINEL")
            return cleanup == "suppress"

        def execute(self, sql):
            pass

        def fetchmany(self, size):
            assert size == 2048
            raise error

    connection = native.ReaderConnection(SimpleNamespace(cursor=lambda **kw: Cursor()), owner)
    with pytest.raises(native.psycopg.errors.TransactionTimeout) as caught:
        with connection.tag_projection() as stream:
            list(stream)
    assert caught.value is error and events == ["close"]
    assert owner.read_phase == "fetch" and owner.sql_category == "transaction-timeout"
    assert error.sqlstate == "25P04"


@pytest.mark.parametrize("fault", [None, "document", "canonical-row"])
def test_tag_fixed_2048_transport_and_stricter_caps(monkeypatch, fault):
    from mfdataindia.tagging import current_status as status

    assert (status.TAG_FETCH, status.TAG_DOCUMENT_CAP, status.TAG_ROW_CAP) == (2048, 1024, 1024)
    assert (status.TAG_BATCH_CAP, status.TAG_CAP) == (4194304, 192 * 1024 * 1024)
    assert "<=1024 THEN document ELSE NULL" in status.TAG_SQL and "WHERE" not in status.TAG_SQL
    monkeypatch.setattr(status, "TAG_ROWS", 4097)
    value = {"code": 1, "dimension": "amc", "document_bytes": 10, "document": {"a": "b"}}
    if fault == "document":
        value.update(document_bytes=1025, document=None)
    elif fault == "canonical-row":
        value.update(code="x" * 1024)
    rows = [dict(value) for _ in range(4097)]
    calls = []

    class Cursor:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            calls.append("close")

        def execute(self, sql):
            assert sql == status.TAG_SQL

        def fetchmany(self, size):
            assert size == 2048
            batch = rows[:size]
            del rows[:size]
            calls.append(len(batch))
            return batch

    conn = native.ReaderConnection(SimpleNamespace(cursor=lambda **kw: Cursor()))
    if fault:
        with pytest.raises(ValueError, match="STATUS_TAG_ROW|STATUS_TAG_BOUND"):
            with conn.tag_projection() as stream:
                list(stream)
        assert calls == [2048, "close"]
    else:
        with conn.tag_projection() as stream:
            assert len(list(stream)) == 4097
        assert calls == [2048, 2048, 1, 0, "close"]


@pytest.mark.parametrize("primary_active", [True, False])
def test_tag_timeout_primary_survives_failed_rollback(primary_active):
    timeout = native.psycopg.errors.TransactionTimeout("PRIVATE_SQL_SENTINEL")
    cleanup = native.psycopg.errors.OperationalError("PRIVATE_CLEANUP_SENTINEL")
    owner = SimpleNamespace(
        substage="tag-continuity-query", read_phase="fetch", sql_category="transaction-timeout"
    )

    def fail():
        raise cleanup

    conn = native.ReaderConnection(SimpleNamespace(rollback=fail), owner)
    with pytest.raises(native.psycopg.Error) as caught:
        try:
            if primary_active:
                raise timeout
        finally:
            conn.rollback()
    assert caught.value is (timeout if primary_active else cleanup)
    assert owner.sql_category == "transaction-timeout"
