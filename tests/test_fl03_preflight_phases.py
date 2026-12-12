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
        def close(self):
            events.append("secret-close")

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
    diagnosis = {"secret": d.SECRET_TRANSPORT, "shape": d.SECRET_ENVELOPE}.get(
        failure, d.UNCLASSIFIED
    )
    assert receipt == dict(old_receipt(), phase=expected, diagnosis=diagnosis)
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
    assert value == dict(old, phase=phase, diagnosis=d.UNCLASSIFIED)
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
def test_secret_status_body_is_not_retained(tmp_path, monkeypatch, capsys, status, body):
    auth, _, events = setup_reader(tmp_path, monkeypatch, set())

    class Response:
        status_code = status

        def close(self):
            events.append("response-close")

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def iter_content(self, *args):
            assert status == 200  # A non-200 body is never read.
            yield body

    class Session:
        def close(self):
            events.append("session-close")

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
    receipt = json.loads((recorder.root / "permission-preflight-stop.json").read_bytes())
    assert receipt["phase"] == d.SECRET
    assert receipt["diagnosis"] == (d.SECRET_HTTP_403 if status != 200 else d.SECRET_ENVELOPE)
    assert events.count("secret") == 1 and "connect" not in events and "proxy-start" not in events
    assert_redacted(json.dumps(receipt))
    assert "status" not in receipt and "body" not in receipt
    assert capsys.readouterr() == ("", "")



def encoded_secret(text):
    import base64

    return {
        "name": r.SECRET,
        "payload": {"data": base64.b64encode(text).decode()},
    }


def synthetic_dsn():
    return (
        "host=/cloudsql/"
        + r.INSTANCE
        + " dbname="
        + r.DATABASE
        + " user="
        + r.ROLE
        + " password=SYNTHETIC_PASSWORD"
    )


def secret_response(monkeypatch, events, body, *, status=200, fault=None):
    """One fixed GET seam; body and poisoned exceptions never leave memory."""

    class Response:
        status_code = status

        def __getattr__(self, name):
            events.append("forbidden-response-access")
            fail()

        def iter_content(self, size):
            assert size == 4096
            events.append("secret-body")
            assert status == 200
            if fault == "body":
                fail()
            if fault == "body-timeout":
                from requests.exceptions import ReadTimeout

                raise ReadTimeout(*POISONS)
            if fault == "stream-over":
                yield from [b"x" * 4096] * 4
                yield b"x"
                events.append("read-after-bound")
                return
            if fault == "unknown-chunk":
                yield None
                return
            yield body

        def close(self):
            events.append("response-close")
            if fault in {"response-close", "status-and-close"}:
                fail()

    class Session:
        def get(self, url, **kwargs):
            assert url == r.ACCESS
            assert kwargs == {
                "headers": {
                    "Authorization": "Bearer SYNTHETIC_CACHED_TOKEN",
                    "Accept": "application/json",
                    "Accept-Encoding": "identity",
                },
                "allow_redirects": False,
                "stream": True,
                "timeout": (5, 10),
            }
            events.append("secret")
            if fault == "timeout":
                from requests.exceptions import ConnectTimeout

                raise ConnectTimeout(*POISONS)
            if fault in {"get", "get-and-close"}:
                fail()
            return Response()

        def close(self):
            events.append("session-close")
            if fault in {"session-close", "get-and-close"}:
                fail()

    monkeypatch.setattr(e, "session", Session)



@pytest.mark.parametrize(
    "case,expected",
    [
        ("get", d.SECRET_TRANSPORT),
        ("body", d.SECRET_TRANSPORT),
        ("timeout", d.SECRET_TRANSPORT),
        ("body-timeout", d.SECRET_TRANSPORT),
        ("stream-over", d.SECRET_RESPONSE_BOUND),
        ("unknown-status", d.UNCLASSIFIED),
        ("unknown-chunk", d.UNCLASSIFIED),
        ("403", d.SECRET_HTTP_403),
        ("404", d.SECRET_HTTP_404),
        ("500", d.SECRET_HTTP_OTHER),
        ("redirect", d.SECRET_HTTP_OTHER),
        ("oversize", d.SECRET_RESPONSE_BOUND),
        ("elapsed", d.SECRET_RESPONSE_BOUND),
        ("json", d.SECRET_ENVELOPE),
        ("duplicate-json", d.SECRET_ENVELOPE),
        ("response-close", d.UNCLASSIFIED),
        ("session-close", d.UNCLASSIFIED),
        ("status-and-close", d.UNCLASSIFIED),
        ("get-and-close", d.UNCLASSIFIED),
    ],
)
def test_terminal_secret_request_diagnosis_is_bounded_and_redacted(
    tmp_path, monkeypatch, capsys, case, expected
):
    auth, _, events = setup_reader(tmp_path, monkeypatch, set())
    status = int(case) if case in {"403", "404", "500"} else 200
    if case in {"redirect", "status-and-close"}:
        status = 302
    if case == "unknown-status":
        status = "SYNTHETIC_403_UNKNOWN"
    body = json.dumps(encoded_secret(synthetic_dsn().encode())).encode()
    if case == "oversize":
        body = b"x" * 16385
    elif case == "json":
        body = b"{SYNTHETIC_RAW_SECRET_BODY"
    elif case == "duplicate-json":
        body = b'{"payload":{},"payload":{"data":"SYNTHETIC_SECRET"}}'
    secret_response(monkeypatch, events, body, status=status, fault=case)
    if case == "elapsed":
        clock = iter((0, 15))
        monkeypatch.setattr(w, "monotonic", lambda: next(clock))
    recorder = e.Recorder(tmp_path / "receipt")
    value = terminal_receipts(auth, recorder, monkeypatch)
    assert value["diagnosis"] == expected
    assert value["state"] == "INCONCLUSIVE"
    assert value["image_publication_permitted"] is False and value["no_retry"] is True
    assert set(value) == set(old_receipt()) | {"phase", "diagnosis"}
    assert events.count("secret") == 1 and events.count("session-close") == 1
    assert events.count("response-close") == (
        0 if case in {"get", "get-and-close", "timeout"} else 1
    )
    if status != 200:
        assert "secret-body" not in events
    assert "proxy-start" not in events and "connect" not in events
    assert "forbidden-response-access" not in events and "read-after-bound" not in events
    assert_redacted(json.dumps(value))
    assert capsys.readouterr() == ("", "INCONCLUSIVE_STOP_NO_RETRY\n")



@pytest.mark.parametrize(
    "case,expected",
    [
        ("version", d.SECRET_ENVELOPE),
        ("extra-key", d.SECRET_ENVELOPE),
        ("payload", d.SECRET_ENVELOPE),
        ("missing-data", d.SECRET_ENVELOPE),
        ("base64", d.SECRET_ENVELOPE),
        ("empty", d.SECRET_ENVELOPE),
        ("decoded-size", d.SECRET_ENVELOPE),
        ("utf8", d.SECRET_ENVELOPE),
        ("parse", d.READER_DSN),
        ("host", d.READER_DSN),
        ("dbname", d.READER_DSN),
        ("user", d.READER_DSN),
        ("password", d.READER_DSN),
        ("port", d.READER_DSN),
        ("sslmode", d.READER_DSN),
        ("options", d.READER_DSN),
    ],
)
def test_terminal_secret_validation_diagnosis_no_proxy_or_database(
    tmp_path, monkeypatch, capsys, case, expected
):
    auth, _, events = setup_reader(tmp_path, monkeypatch, set())
    text = synthetic_dsn()
    if case == "parse":
        text = "SYNTHETIC_INVALID_DSN"
    elif case in {"host", "dbname", "user", "password"}:
        old = {
            "host": "/cloudsql/" + r.INSTANCE,
            "dbname": r.DATABASE,
            "user": r.ROLE,
            "password": "SYNTHETIC_PASSWORD",
        }[case]
        text = text.replace(case + "=" + old, case + "=SYNTHETIC_WRONG_TARGET")
        if case == "password":
            text = text.replace("password=SYNTHETIC_WRONG_TARGET", "password=''")
    elif case in {"port", "sslmode", "options"}:
        text += " " + case + "=SYNTHETIC_FORBIDDEN"
    doc = encoded_secret(text.encode())
    if case == "version":
        doc["name"] = r.SECRET.removesuffix("1") + "2"
    elif case == "extra-key":
        doc["SYNTHETIC_SECRET"] = "SYNTHETIC_SECRET"
    elif case == "payload":
        doc["payload"] = []
    elif case == "missing-data":
        doc["payload"] = {}
    elif case == "base64":
        doc["payload"]["data"] = "SYNTHETIC_NOT_BASE64!"
    elif case in {"empty", "decoded-size", "utf8"}:
        raw = {"empty": b"", "decoded-size": b"x" * 8193, "utf8": b"\xff"}[case]
        doc = encoded_secret(raw)
    secret_response(monkeypatch, events, json.dumps(doc).encode())
    recorder = e.Recorder(tmp_path / "receipt")
    value = terminal_receipts(auth, recorder, monkeypatch)
    assert value == dict(old_receipt(), phase=d.SECRET, diagnosis=expected)
    assert events.count("secret") == 1
    assert "proxy-start" not in events and "connect" not in events
    assert_redacted(json.dumps(value))
    assert capsys.readouterr() == ("", "INCONCLUSIVE_STOP_NO_RETRY\n")



@pytest.mark.parametrize(
    "code", [None, [], {}, "SYNTHETIC_SECRET", "/fake/private", "https://fake.invalid"]
)
def test_unknown_secret_diagnosis_and_overlap_never_retained(code):
    with d.scope() as state:
        with pytest.raises(Fault):
            with d.observe(d.SECRET, diagnosis=code):
                fail()
    assert d.secret_diagnosis(state) == d.UNCLASSIFIED
    assert state._diagnosis == d.UNCLASSIFIED
    with d.scope() as state:
        with pytest.raises(Fault):
            with d.observe(d.SECRET, diagnosis=d.SECRET_TRANSPORT):
                with d.observe(d.SECRET, diagnosis=d.SECRET_ENVELOPE):
                    fail()
    assert d.label(state) == d.secret_diagnosis(state) == d.UNCLASSIFIED


def test_entry_and_reader_receipts_have_one_same_terminal_diagnosis(
    tmp_path, monkeypatch, capsys
):
    auth, _, events = setup_reader(tmp_path, monkeypatch, set())
    secret_response(monkeypatch, events, b"{SYNTHETIC_SECRET")
    recorder = e.Recorder(tmp_path / "receipt")
    monkeypatch.setattr(e, "Recorder", lambda path: recorder)
    monkeypatch.setattr(w, "Auth", lambda env: auth)
    assert w.main(["--operation", "permission-preflight", "--output", "synthetic"]) == 1
    values = [
        json.loads((recorder.root / name).read_bytes())
        for name in ("entry-stop.json", "permission-preflight-stop.json")
    ]
    for value in values:
        assert value["phase"] == d.SECRET and value["diagnosis"] == d.SECRET_ENVELOPE
        assert (
            value["state"] == "INCONCLUSIVE"
            and value["image_publication_permitted"] is False
        )
        assert_redacted(json.dumps(value))
    assert (
        events.count("secret") == 1
        and "proxy-start" not in events
        and "connect" not in events
    )
    assert capsys.readouterr() == ("", "INCONCLUSIVE_STOP_NO_RETRY\n")


def test_success_path_unchanged_one_get_and_response_session_cleanup(
    tmp_path, monkeypatch
):
    auth, conn, events = setup_reader(tmp_path, monkeypatch, set())
    secret_response(
        monkeypatch,
        events,
        json.dumps(encoded_secret(synthetic_dsn().encode())).encode(),
    )
    recorder = e.Recorder(tmp_path / "receipt")
    result = r.permission_preflight(auth, recorder, e.Window(), auth.env)
    assert result["state"] == "EXACT_INSTANCE_READER_PREFLIGHT_PASSED"
    assert "diagnosis" not in result and "phase" not in result
    assert result["catalogue_NSE_NAV_tag_rows_read"] == 0
    assert result["control_heads"] == "NOT_OBSERVED" and result["retries"] == 0
    assert (
        events.count("secret")
        == events.count("connect")
        == events.count("proxy-start")
        == 1
    )
    assert events.count("response-close") == events.count("session-close") == 1
    assert conn.closed
    assert not (recorder.root / "permission-preflight-stop.json").exists()


def test_second_closed_exact_secret_receipts_unchanged():
    # Safe canonical fixtures reconstructed from the pinned source; these hashes
    # are independently retained in the 48967218881/1 addendum, not fetched anew.
    root = Path(__file__).parent / "fixtures/fl03_preflight/exact_secret_v1"
    hashes = {
        "entry-stop.json": "5f4d6a859f30abfee09a2b91452739436a75f6d9a7b862805b6fed8d1084adbd",
        "permission-preflight-stop.json": "4e7368d3ca2842886feb1fabe4c0a16c241a6ffd5e339c3f54fb52b057a606c0",
    }
    for name, digest in hashes.items():
        raw = (root / name).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == digest
        old = json.loads(raw)
        assert old["phase"] == d.SECRET and "diagnosis" not in old
        new = dict(old, diagnosis=d.UNCLASSIFIED)
        assert {k: v for k, v in new.items() if k != "diagnosis"} == old


def terminal_receipts(auth, recorder, monkeypatch):
    monkeypatch.setattr(e, "Recorder", lambda path: recorder)
    monkeypatch.setattr(w, "Auth", lambda env: auth)
    callbacks = []

    def forbidden(*args, **kwargs):
        callbacks.append(True)
        fail()

    for module, name in [(w, "collect"), (e, "cloud_snapshot"), (e, "resolve")]:
        monkeypatch.setattr(module, name, forbidden)
    assert w.main(["--operation", "permission-preflight", "--output", "synthetic"]) == 1
    entry = json.loads((recorder.root / "entry-stop.json").read_bytes())
    reader = json.loads((recorder.root / "permission-preflight-stop.json").read_bytes())
    assert (entry["phase"], entry["diagnosis"]) == (reader["phase"], reader["diagnosis"])
    assert set(entry) == {"state", "reason", "phase", "diagnosis", "image_publication_permitted"}
    for value in (entry, reader):
        assert value["state"] == "INCONCLUSIVE" and value["image_publication_permitted"] is False
        assert_redacted(json.dumps(value))
    assert not callbacks
    assert sorted(f.name for f in recorder.root.iterdir()) == [
        "entry-stop.json",
        "permission-preflight-stop.json",
    ]
    return reader



@pytest.mark.parametrize("status", [None, True, 403.0, "403", 99, 600])
def test_uncertain_http_status_is_never_an_access_claim(tmp_path, monkeypatch, capsys, status):
    auth, _, events = setup_reader(tmp_path, monkeypatch, set())
    secret_response(monkeypatch, events, b"SYNTHETIC_SECRET_BODY", status=status)
    value = terminal_receipts(auth, e.Recorder(tmp_path / "receipt"), monkeypatch)
    assert value["diagnosis"] == d.UNCLASSIFIED
    assert "secret-body" not in events and events.count("secret") == 1
    assert "forbidden-response-access" not in events and "connect" not in events
    assert capsys.readouterr() == ("", "INCONCLUSIVE_STOP_NO_RETRY\n")



@pytest.mark.parametrize("stage", ["session", "iterator"])
def test_transport_construction_failure_has_one_terminal_label(
    tmp_path, monkeypatch, capsys, stage
):
    auth, _, events = setup_reader(tmp_path, monkeypatch, set())
    if stage == "session":
        monkeypatch.setattr(e, "session", fail)
    else:

        class Response:
            status_code = 200

            def iter_content(self, size):
                fail()

            def close(self):
                events.append("response-close")

        class Session:
            def get(self, *args, **kwargs):
                events.append("secret")
                return Response()

            def close(self):
                events.append("session-close")

        monkeypatch.setattr(e, "session", Session)
    value = terminal_receipts(auth, e.Recorder(tmp_path / "receipt"), monkeypatch)
    assert value["diagnosis"] == d.SECRET_TRANSPORT
    assert events.count("secret") == (0 if stage == "session" else 1)
    assert "connect" not in events and "proxy-start" not in events
    assert capsys.readouterr() == ("", "INCONCLUSIVE_STOP_NO_RETRY\n")



def test_exact_16_kib_response_remains_allowed(tmp_path, monkeypatch):
    auth, _, events = setup_reader(tmp_path, monkeypatch, set())
    body = json.dumps(encoded_secret(synthetic_dsn().encode())).encode().ljust(16384, b" ")
    secret_response(monkeypatch, events, body)
    value = r.permission_preflight(auth, e.Recorder(tmp_path / "receipt"), e.Window(), auth.env)
    assert value["state"] == "EXACT_INSTANCE_READER_PREFLIGHT_PASSED"
    assert events.count("secret") == events.count("connect") == 1



@pytest.mark.parametrize("diagnosis", sorted(d.SECRET_DIAGNOSES))
def test_new_diagnoses_collapse_on_overlap_cleanup_or_unknown(diagnosis):
    for later in (d.CLEANUP, "SYNTHETIC_UNKNOWN_PHASE"):
        with d.scope() as state:
            with pytest.raises(Fault):
                with d.observe(d.SECRET, diagnosis=diagnosis):
                    fail()
            with pytest.raises(Fault):
                with d.observe(later):
                    fail()
        assert d.label(state) == d.secret_diagnosis(state) == d.UNCLASSIFIED
    with d.scope() as state:
        with pytest.raises(Fault):
            with d.observe(d.SECRET, diagnosis=diagnosis):
                with d.observe(d.TOKEN):
                    fail()
    assert d.label(state) == d.secret_diagnosis(state) == d.UNCLASSIFIED



def test_third_closed_transport_status_receipts_are_preserved():
    root = Path(__file__).parent / "fixtures/fl03_preflight/transport_status_v1"
    expected = {
        "entry-stop.json": "1de4411cedd4fee4d5ec87d80fa1e0682f33487dab0b55956bddd9027e1f5c59",
        "permission-preflight-stop.json": "53596035219302ae97fd016d80482143d9cb16f45bf8bfb8d77de4c8231f0ff5",
    }
    for name, digest in expected.items():
        raw = (root / name).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == digest
        old = json.loads(raw)
        assert old["diagnosis"] == "SECRET_TRANSPORT_OR_STATUS"
        assert old["state"] == "INCONCLUSIVE" and old["image_publication_permitted"] is False
    assert "SECRET_TRANSPORT_OR_STATUS" not in d.SECRET_DIAGNOSES
    assert d.SECRET_DIAGNOSES == frozenset(
        {
            "SECRET_TRANSPORT",
            "SECRET_HTTP_403",
            "SECRET_HTTP_404",
            "SECRET_HTTP_OTHER",
            "SECRET_RESPONSE_BOUND",
            "SECRET_ENVELOPE",
            "READER_DSN_SHAPE",
        }
    )
