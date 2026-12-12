"""Synthetic faults only: no credentials, provider request, proxy or DB execution."""

import ast
from contextlib import contextmanager
import hashlib
import importlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
d = importlib.import_module("fl03_preflight_phases")
r = importlib.import_module("fl03_wif_reader")
w = importlib.import_module("fl03_wif_baseline")
e = importlib.import_module("fl03_readonly_evidence")
p = importlib.import_module("prepare_fl03_release")

POISONS = (
    "raw exception SYNTHETIC_SECRET",
    "Bearer SYNTHETIC_TOKEN",
    "host=/fake password=SYNTHETIC_PASSWORD",
    "SYNTHETIC_SECRET_BYTES",
    "/fake/private/credentials.json",
    "https://fake.invalid/?token=SYNTHETIC_TOKEN",
    "stderr SYNTHETIC_STDERR",
    "SELECT SYNTHETIC_SQL_RESULT FROM private_table",
)


class Fault(RuntimeError):
    def __str__(self):
        raise AssertionError("must not inspect exception text")

    def __repr__(self):
        raise AssertionError("must not inspect exception representation")


def fail():
    raise Fault(*POISONS)


@pytest.fixture(autouse=True)
def forbid_live(monkeypatch):
    import requests
    import socket
    import subprocess

    attempts = []

    def forbidden(*args, **kwargs):
        attempts.append(True)
        raise AssertionError("LIVE_OPERATION_FORBIDDEN")

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(r.psycopg, "connect", forbidden)
    monkeypatch.setattr(requests.sessions.Session, "request", forbidden)
    yield
    assert not attempts


class Connection:
    def __init__(self, events, failures):
        self.events, self.failures, self.closed = events, failures, False
        self.autocommit, self.row_factory = True, dict_row
        self.info = SimpleNamespace(
            transaction_status=TransactionStatus.IDLE,
            host="127.0.0.1",
            port=5434,
            dbname=r.DATABASE,
            user=r.ROLE,
        )

    def execute(self, query):
        assert query in {"BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY", r.IDENTITY}
        self.events.append("identity-query" if query == r.IDENTITY else "begin")
        self.info.transaction_status = TransactionStatus.INTRANS
        if query == r.IDENTITY and "identity" in self.failures:
            fail()
        value = dict(r.EXPECTED)
        if "row" in self.failures:
            value["principal"] = "SYNTHETIC_SQL_RESULT"
        return SimpleNamespace(fetchmany=lambda count: [value])

    def rollback(self):
        self.events.append("rollback")
        if "rollback" in self.failures:
            fail()
        self.info.transaction_status = TransactionStatus.IDLE

    def close(self):
        self.events.append("connection-close")
        self.closed = True


def setup_reader(tmp_path, monkeypatch, failures):
    events = []
    conn = Connection(events, failures)

    class Process:
        code = None
        stdout = SimpleNamespace(close=lambda: events.append("pipe-close"))

        def poll(self):
            return self.code

        def terminate(self):
            events.append("proxy-stop")
            self.code = 0
            if "cleanup" in failures:
                fail()

        def wait(self, timeout):
            return self.code

    process = Process()

    def popen(*args, **kwargs):
        events.append("proxy-start")
        return process

    def ready(*args):
        events.append("proxy-ready")
        if "proxy" in failures:
            fail()

    def connect(**kwargs):
        events.append("connect")
        if "connect" in failures:
            fail()
        if "target" in failures:
            conn.info.user = "SYNTHETIC_UNKNOWN_ROLE"
        return conn

    monkeypatch.setattr(r, "proxy_path", lambda env: Path("/synthetic/pinned-proxy"))
    monkeypatch.setattr(r, "port", lambda: 5434)
    monkeypatch.setattr(r, "ready", ready)
    monkeypatch.setattr(r.subprocess, "Popen", popen)
    monkeypatch.setattr(r.psycopg, "connect", connect)
    auth = object.__new__(w.Auth)
    auth.env = {
        "HOME": str(tmp_path),
        "PATH": "/synthetic/sdk",
        "CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE": "/synthetic/gha-creds.json",
    }
    auth.credential_file = tmp_path / "gha-creds.json"
    auth.binding_hash = "a" * 64

    def binding():
        events.append("binding")
        if "binding" in failures:
            fail()
        return auth.binding_hash

    auth.binding = binding
    auth._token = None if "token" in failures else "SYNTHETIC_CACHED_TOKEN"

    def token(*args, **kwargs):
        events.append("token")
        fail()

    monkeypatch.setattr(w.subprocess, "run", token)

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, **kwargs):
            assert url == r.ACCESS
            events.append("secret")
            if "secret" in failures:
                fail()
            return self

        status_code = 200

        def iter_content(self, size):
            # Safe synthetic response; no real secret content is read.
            import base64

            text = (
                "host=/cloudsql/"
                + r.INSTANCE
                + " dbname="
                + r.DATABASE
                + " user="
                + r.ROLE
                + " password=SYNTHETIC_PASSWORD"
            )
            name = r.SECRET if "shape" not in failures else "SYNTHETIC_UNKNOWN_SECRET"
            yield json.dumps(
                {
                    "name": name,
                    "payload": {"data": base64.b64encode(text.encode()).decode()},
                }
            ).encode()

    monkeypatch.setattr(e, "session", Session)
    return auth, conn, events


@pytest.mark.parametrize(
    "failure,expected",
    [
        ("binding", d.BINDING),
        ("token", d.TOKEN),
        ("secret", d.SECRET),
        ("shape", d.SECRET),
        ("proxy", d.PROXY),
        ("connect", d.CONNECT),
        ("target", d.CONNECT),
        ("identity", d.IDENTITY),
        ("row", d.IDENTITY),
        ("rollback", d.IDENTITY),
        ("cleanup", d.CLEANUP),
    ],
)
def test_real_preflight_boundaries_only_allowlisted_phase(
    tmp_path, monkeypatch, capsys, failure, expected
):
    auth, conn, events = setup_reader(tmp_path, monkeypatch, {failure})
    recorder = e.Recorder(tmp_path / "receipt")
    with pytest.raises(p.ReleaseError, match="^WIF_EXACT_READER_PROOF_UNAVAILABLE$"):
        r.permission_preflight(auth, recorder, e.Window(), auth.env)
    receipt = json.loads(
        (recorder.root / "permission-preflight-stop.json").read_bytes()
    )
    assert receipt == dict(old_receipt(), phase=expected)
    assert not (recorder.root / "permission-preflight-result.json").exists()
    assert events.count("connect") <= 1 and events.count("proxy-start") <= 1
    assert events.count("secret") <= 1 and events.count("token") <= 1
    if events.count("connect") and failure != "connect":
        assert conn.closed
    output = capsys.readouterr()
    assert output.out == output.err == ""
    assert_redacted("".join(f.read_text() for f in recorder.root.iterdir()))


def old_receipt():
    return json.loads(
        (
            Path(__file__).parent
            / "fixtures/fl03_preflight/permission-preflight-stop.json"
        ).read_bytes()
    )


def assert_redacted(text):
    for poison in POISONS:
        assert poison not in text
    for value in (
        "SYNTHETIC_",
        "credentials.json",
        "password=",
        "SELECT ",
        "https://",
        "/fake/",
    ):
        assert value not in text


@pytest.mark.parametrize(
    "failures",
    [{"identity", "cleanup"}, {"identity", "rollback"}, {"proxy", "cleanup"}],
)
def test_multiple_fault_origins_collapse_to_generic(tmp_path, monkeypatch, failures):
    auth, _, events = setup_reader(tmp_path, monkeypatch, failures)
    recorder = e.Recorder(tmp_path / "receipt")
    with pytest.raises(p.ReleaseError):
        r.permission_preflight(auth, recorder, e.Window(), auth.env)
    assert (
        json.loads((recorder.root / "permission-preflight-stop.json").read_bytes())[
            "phase"
        ]
        == d.UNCLASSIFIED
    )
    assert events.count("proxy-start") <= 1 and events.count("connect") <= 1


@pytest.mark.parametrize(
    "code", [None, [], {}, "SYNTHETIC_SECRET", "/fake/private", "https://fake.invalid"]
)
def test_unknown_phase_never_retained_or_interpreted(code):
    with d.scope() as state:
        with pytest.raises(Fault):
            with d.observe(code):
                fail()
    assert d.label(state) == d.UNCLASSIFIED
    assert state._phase == d.UNCLASSIFIED


def test_unexpected_overlapping_phase_is_generic():
    with d.scope() as state:
        with pytest.raises(Fault):
            with d.observe(d.SECRET):
                with d.observe(d.TOKEN):
                    fail()
    assert d.label(state) == d.UNCLASSIFIED


def test_classifier_dormant_and_invocation_isolated():
    with pytest.raises(Fault):
        with d.observe(d.TOKEN):
            fail()
    with d.scope() as first:
        with pytest.raises(Fault):
            with d.observe(d.TOKEN):
                fail()
    with d.scope() as fresh:
        assert fresh is not first and d.label(fresh) == d.UNCLASSIFIED
    assert d.label(first) == d.TOKEN
    assert set(d.PHASES) == {
        "CREDENTIAL_BINDING_OR_MAIN",
        "TOKEN",
        "EXACT_SECRET",
        "PROXY_STARTUP",
        "READER_CONNECT_TARGET",
        "IDENTITY_SETTINGS",
        "CLEANUP",
    }


def test_unobserved_exception_does_not_guess_from_message(tmp_path):
    @contextmanager
    def unknown(*args):
        fail()
        yield

    recorder = e.Recorder(tmp_path / "receipt")
    with pytest.raises(p.ReleaseError):
        r.permission_preflight(None, recorder, e.Window(), {}, acquire_reader=unknown)
    assert (
        json.loads((recorder.root / "permission-preflight-stop.json").read_bytes())[
            "phase"
        ]
        == d.UNCLASSIFIED
    )


@pytest.mark.parametrize("phase", sorted(d.PHASES))
def test_main_keeps_fixed_stderr_and_single_phase(tmp_path, monkeypatch, capsys, phase):
    recorder = e.Recorder(tmp_path / "receipt")
    monkeypatch.setattr(e, "Recorder", lambda path: recorder)
    # BINDING is the real entry boundary. Other leaf phases are exercised by
    # the real reader path above; this verifies safe entry receipt propagation.
    if phase == d.BINDING:
        monkeypatch.setattr(w, "Auth", lambda env: fail())
    else:
        monkeypatch.setattr(w, "Auth", lambda env: object())

        def permission(*args):
            with d.observe(phase):
                fail()

        monkeypatch.setattr(r, "permission_preflight", permission)
    forbidden = []

    def no_callback(*args, **kwargs):
        forbidden.append(True)
        fail()

    monkeypatch.setattr(w, "collect", no_callback)
    monkeypatch.setattr(e, "cloud_snapshot", no_callback)
    monkeypatch.setattr(e, "resolve", no_callback)
    assert w.main(["--operation", "permission-preflight", "--output", "synthetic"]) == 1
    value = json.loads((recorder.root / "entry-stop.json").read_bytes())
    old = json.loads(
        (Path(__file__).parent / "fixtures/fl03_preflight/entry-stop.json").read_bytes()
    )
    assert value == dict(old, phase=phase)
    assert (
        value["phase"] == phase
        and value["state"] == "INCONCLUSIVE"
        and value["image_publication_permitted"] is False
    )
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == "INCONCLUSIVE_STOP_NO_RETRY\n"
    assert_redacted(captured.out + captured.err + json.dumps(value))
    assert not forbidden


def test_receipt_write_error_never_escapes_as_raw_traceback(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(
        e, "Recorder", lambda path: SimpleNamespace(json=lambda *args: fail())
    )
    monkeypatch.setattr(w, "Auth", lambda env: fail())
    assert w.main(["--operation", "permission-preflight", "--output", "synthetic"]) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == "INCONCLUSIVE_STOP_NO_RETRY\n"

    @contextmanager
    def unknown(*args):
        fail()
        yield

    with pytest.raises(p.ReleaseError, match="^WIF_EXACT_READER_PROOF_UNAVAILABLE$"):
        r.permission_preflight(
            None,
            SimpleNamespace(json=lambda *args: fail()),
            e.Window(),
            {},
            acquire_reader=unknown,
        )


def test_closed_stop_compatibility_and_hashes():
    root = Path(__file__).parent / "fixtures/fl03_preflight"
    hashes = {
        "entry-stop.json": "b7bfb6d3bab74e5685e0b93cfc3a203f32cb41a5c1a6ba9702b9f5a7126ce78a",
        "permission-preflight-stop.json": "2c52dc2a63f75c1f8f3571a9863d87f2a744fc85f61de570a3c15243a1b6de73",
    }
    for name, digest in hashes.items():
        raw = (root / name).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == digest
        old = json.loads(raw)
        new = dict(old, phase=d.UNCLASSIFIED)
        assert {k: v for k, v in new.items() if k != "phase"} == old


def test_helper_has_no_io_or_exception_introspection():
    tree = ast.parse(Path(d.__file__).read_text())
    imports = [node.module for node in tree.body if isinstance(node, ast.ImportFrom)]
    assert imports == ["contextlib", "contextvars"]
    assert not any(isinstance(node, ast.Import) for node in ast.walk(tree))
    calls = [
        node.func.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
    ]
    assert not set(calls) & {"str", "repr", "print", "open", "getattr"}
    with d.scope() as state:
        with pytest.raises(Fault):
            with d.observe(d.TOKEN):
                fail()
    assert all(type(getattr(state, name)) in (str, int) for name in state.__slots__)


@pytest.mark.parametrize(
    "code,stdout,stderr",
    [
        (1, b"SYNTHETIC_TOKEN", "\n".join(POISONS).encode()),
        (0, b"SYNTHETIC_TOKEN", "\n".join(POISONS).encode()),
        (0, b"{SYNTHETIC_INVALID_TOKEN}", b""),
    ],
)
def test_sdk_output_never_becomes_diagnostic_data(
    tmp_path, monkeypatch, capsys, code, stdout, stderr
):
    auth, _, events = setup_reader(tmp_path, monkeypatch, {"token"})

    def completed(*args, **kwargs):
        events.append("token")
        return SimpleNamespace(returncode=code, stdout=stdout, stderr=stderr)

    monkeypatch.setattr(w.subprocess, "run", completed)
    recorder = e.Recorder(tmp_path / "receipt")
    with pytest.raises(p.ReleaseError):
        r.permission_preflight(auth, recorder, e.Window(), auth.env)
    receipt = json.loads(
        (recorder.root / "permission-preflight-stop.json").read_bytes()
    )
    assert receipt["phase"] == d.TOKEN
    assert events.count("token") == 1 and "secret" not in events
    assert_redacted(json.dumps(receipt))
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize(
    "status,body",
    [(403, "\n".join(POISONS).encode()), (200, b"{SYNTHETIC_RAW_SECRET_BODY")],
)
def test_secret_status_body_is_not_retained(
    tmp_path, monkeypatch, capsys, status, body
):
    auth, _, events = setup_reader(tmp_path, monkeypatch, set())

    class Response:
        status_code = status

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_content(self, *args):
            assert status == 200  # A non-200 body is never read.
            yield body

    class Session:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, **kwargs):
            assert url == r.ACCESS
            events.append("secret")
            return Response()

    monkeypatch.setattr(e, "session", Session)
    recorder = e.Recorder(tmp_path / "receipt")
    with pytest.raises(p.ReleaseError):
        r.permission_preflight(auth, recorder, e.Window(), auth.env)
    receipt = json.loads(
        (recorder.root / "permission-preflight-stop.json").read_bytes()
    )
    assert receipt["phase"] == d.SECRET
    assert (
        events.count("secret") == 1
        and "connect" not in events
        and "proxy-start" not in events
    )
    assert_redacted(json.dumps(receipt))
    assert "status" not in receipt and "body" not in receipt
    assert capsys.readouterr() == ("", "")
