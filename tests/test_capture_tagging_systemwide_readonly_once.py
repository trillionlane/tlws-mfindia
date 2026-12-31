"""Closed capture activation/owned-proxy contracts with provider-free I/O only."""

from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
import os
import subprocess
import sys
import pytest
import capture_tagging_systemwide_readonly_once as entry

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
    calls, signals = [], []
    monkeypatch.setattr(b, "native_files", lambda: calls.append("source-pins"))
    route = {"root_pid": 10, "socket_pid": 11, "uid": os.getuid(), "source_sha256": b.n.HELPER_SHA}
    monkeypatch.setattr(b, "route_proof", lambda: dict(route))
    monkeypatch.setattr(b.n, "account", lambda account: calls.append(("account", account)))
    serving = {
        "service_uid": "uid",
        "origin": b.n.API_ORIGIN,
        "revision": "current",
        "traffic": [{"percent": 100}],
    }
    monkeypatch.setattr(b, "serving", lambda: deepcopy(serving))

    class Socket:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def bind(self, address):
            assert address == ("127.0.0.1", 18085)
            calls.append(("bind", address))
            if fault == "occupied":
                raise OSError("busy")

    monkeypatch.setattr(b.socket, "socket", Socket)

    class Process:
        pid = 100

        def __init__(self, argv, **kwargs):
            calls.append(("spawn", argv, kwargs))
            assert argv[:5] == [str(b.n.SDK / "gcloud"), "run", "services", "proxy", b.n.SERVICE]
            assert "--port=18085" in argv and not any(x.startswith("--token") for x in argv)
            assert (
                kwargs["start_new_session"]
                and kwargs["stdout"] == subprocess.DEVNULL
                and kwargs["stderr"] == subprocess.DEVNULL
            )
            assert kwargs["env"]["CLOUDSDK_CORE_DISABLE_FILE_LOGGING"] == "1"

        def poll(self):
            return None

        def wait(self, timeout):
            calls.append(("reap", timeout))

    monkeypatch.setattr(b.subprocess, "Popen", Process)
    monkeypatch.setattr(b.os, "killpg", lambda pid, sig: signals.append((pid, sig)))

    def listener(port):
        calls.append(("listener", port))
        assert port == 18085  # 8085 is never queried or contacted
        return {999 if fault == "foreign" else 101}

    monkeypatch.setattr(b, "listener", listener)
    monkeypatch.setattr(b.n, "command", lambda *args: b"100 1\n101 100\n999 1\n")

    def bounded(argv, cap, timeout):
        calls.append(("unauth", argv))
        assert argv[0:2] == ["/usr/bin/curl", "--disable"] and "--include" in argv
        assert argv[-1].startswith(b.n.API_ORIGIN) and "18085" not in argv[-1]
        assert "--header" not in argv and "--cookie" not in argv
        assert cap == 2_000_000
        code = "200" if fault == "public" else "403"
        return SimpleNamespace(
            returncode=0, stdout=("HTTP/2 " + code + "\r\n\r\nprivate body never retained").encode()
        )

    monkeypatch.setattr(b.n, "bounded_process", bounded)

    class Response:
        status = 200

        def __init__(self, url):
            self.url = url

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def read(self, cap):
            assert cap == 2_000_001
            return b'{"ok":true}'

    class Opener:
        def open(self, request, timeout):
            calls.append(("auth", request.full_url))
            assert request.full_url.startswith("http://127.0.0.1:18085/") and timeout == 30
            return Response(request.full_url)

    monkeypatch.setattr(b, "build_opener", lambda *args: Opener())
    return calls, signals


def test_capture_creates_own_leaf_and_true_noauth_control(monkeypatch):
    calls, signals = fake_bridge(monkeypatch)
    with b.CaptureBridge() as api:
        assert api.controls["authenticated"]
        assert set(api.controls["unauthenticated_status"].values()) == {403}
        assert api.attest()["owned_for_capture"]
    assert all(pid == 100 for pid, _ in signals)
    assert len([x for x in calls if isinstance(x, tuple) and x[0] == "spawn"]) == 1
    assert len([x for x in calls if isinstance(x, tuple) and x[0] == "unauth"]) == 2
    assert not any("ssh" in str(x) for x in calls)


@pytest.mark.parametrize(
    "fault,reason",
    [
        ("occupied", "CAPTURE_PORT_OCCUPIED"),
        ("foreign", "CAPTURE_EXCLUSIVE_BRIDGE"),
        ("public", "CAPTURE_UNAUTHENTICATED_CONTROL"),
    ],
)
def test_no_ambient_or_public_route_authority(monkeypatch, fault, reason):
    calls, signals = fake_bridge(monkeypatch, fault)
    with pytest.raises(ValueError, match=reason):
        with b.CaptureBridge():
            pytest.fail("must not accept route")
    if fault == "occupied":
        assert signals == [] and not [
            x for x in calls if isinstance(x, tuple) and x[0] == "account"
        ]
    else:
        assert signals and all(pid == 100 for pid, _ in signals)


def test_leaf_replacement_and_serving_drift_stop(monkeypatch):
    calls, signals = fake_bridge(monkeypatch)
    with b.CaptureBridge() as api:
        monkeypatch.setattr(b, "listener", lambda port: {102})
        with pytest.raises(ValueError, match="CAPTURE_BRIDGE_REPLACED"):
            api.get(a.ROUTES[0], {}, max_bytes=2_000_000, timeout=30)
        monkeypatch.setattr(b, "listener", lambda port: {101})
        monkeypatch.setattr(b, "serving", lambda: {"changed": True})
        with pytest.raises(ValueError, match="CAPTURE_SERVING_DRIFT"):
            api.attest()


def test_missing_existing_iap_is_precise_stop_without_ssh(monkeypatch):
    monkeypatch.setattr(b, "listener", lambda port: set())
    monkeypatch.setattr(b.n, "command", lambda *args: pytest.fail("no native command"))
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
    monkeypatch.setattr(b.n, "command", lambda *args: r.canonical(value))
    with pytest.raises(ValueError):
        b.serving()


@pytest.mark.parametrize("fault", [None, "uid", "helper", "python"])
def test_existing_route_is_discovered_from_fixed_source_not_caller_pid(
    monkeypatch, tmp_path, fault
):
    executable = tmp_path / "python-fixed"
    executable.write_bytes(b"synthetic native Python bytes")
    monkeypatch.setattr(b, "PYTHON_HASHES", {r.sha(executable.read_bytes())})
    monkeypatch.setattr(
        b, "listener", lambda port: {20} if port == 1085 else pytest.fail("wrong port")
    )
    calls = []

    def command(argv, cap):
        calls.append(argv)
        assert argv[0:2] == ["/bin/ps", "-p"] and cap == 4096
        pid = argv[2]
        uid = os.getuid() + 1 if fault == "uid" else os.getuid()
        if pid == "20":
            return f"{uid} 10 /usr/bin/ssh\n".encode()
        helper = "/wrong-helper.py" if fault == "helper" else str(b.n.HELPER)
        path = executable if fault != "python" else tmp_path / "missing-python"
        return f"{uid} 1 {path} {helper}\n".encode()

    monkeypatch.setattr(b.n, "command", command)
    if fault:
        with pytest.raises(ValueError):
            b.route_proof()
    else:
        proof = b.route_proof()
        assert (
            proof["root_pid"] == 10
            and proof["socket_pid"] == 20
            and proof["source_sha256"] == b.n.HELPER_SHA
        )
    assert all("84386" not in argv for argv in calls)


def test_missing_pinned_sdk_binary_stops_before_any_native_auth(monkeypatch):
    calls = []

    def pinned(path, digest):
        calls.append(path)
        if path.name == "cloud-run-proxy":
            raise FileNotFoundError("missing installed component")

    monkeypatch.setattr(b.n, "pinned", pinned)
    monkeypatch.setattr(b.n, "account", lambda *args: pytest.fail("no account/token call"))
    with pytest.raises(FileNotFoundError):
        b.CaptureBridge().__enter__()
    assert any(path.name == "cloud-run-proxy" for path in calls)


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
