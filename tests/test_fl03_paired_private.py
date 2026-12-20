"""Provider-free private paired read and create-only carrier checks."""

import hashlib
import json
from contextlib import contextmanager
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import fl03_paired_private as m  # noqa: E402


class Response:
    status_code = 201
    headers = {"Content-Encoding": "identity"}

    def __init__(self, value):
        self.value = value

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def iter_content(self, _):
        yield json.dumps(self.value).encode()


class Session:
    def __init__(self, value):
        self.value = value
        self.kwargs = None
        self.closed = False

    def post(self, url, **kwargs):
        self.kwargs = {"url": url, **kwargs}
        return Response(self.value)

    def close(self):
        self.closed = True


class Auth:
    def __init__(self):
        self.revalidations = 0

    def revalidate(self):
        self.revalidations += 1

    def command(self, *args):
        assert args == ("auth", "print-access-token")
        return "token"


def test_fixed_create_request_and_redacted_receipt():
    payload = b'{"private":"not-for-actions"}'
    session = Session({"bucket": m.BUCKET, "name": m.NAME, "generation": "17", "size": str(len(payload))})
    auth = Auth()
    receipt = m.upload(auth, payload, session=lambda: session)
    assert session.kwargs["url"] == m.UPLOAD
    assert session.kwargs["params"] == {"uploadType": "media", "name": m.NAME, "ifGenerationMatch": "0"}
    assert session.kwargs["allow_redirects"] is False
    assert session.kwargs["data"] == payload
    assert session.closed and auth.revalidations == 2
    assert receipt["sha256"] == hashlib.sha256(payload).hexdigest()
    assert "not-for-actions" not in json.dumps(receipt)


@pytest.mark.parametrize("metadata", [
    {"bucket": "other", "name": m.NAME, "generation": "17", "size": "2"},
    {"bucket": m.BUCKET, "name": "other", "generation": "17", "size": "2"},
    {"bucket": m.BUCKET, "name": m.NAME, "generation": "0", "size": "2"},
    {"bucket": m.BUCKET, "name": m.NAME, "generation": "17", "size": "3"},
])
def test_upload_response_mismatch_stops(metadata):
    session = Session(metadata)
    with pytest.raises(m.fixed.Stop, match="PRIVATE_CREATE_UNCERTAIN"):
        m.upload(Auth(), b"{}", session=lambda: session)
    assert session.closed


def test_failed_create_does_not_retry(monkeypatch):
    session = Session({})
    calls = []

    def rejected(*args, **kwargs):
        calls.append((args, kwargs))
        response = Response({})
        response.status_code = 403
        return response

    monkeypatch.setattr(session, "post", rejected)
    with pytest.raises(m.UploadHTTPStop, match="PRIVATE_CREATE_HTTP_403"):
        m.upload(Auth(), b"{}", session=lambda: session)
    assert len(calls) == 1 and session.closed


def test_http_denial_records_only_fixed_phase_status(monkeypatch, tmp_path):
    raw = b'{"rows":"private-nav-and-family-data"}'
    monkeypatch.setattr(m.fixed, "_project", lambda conn: raw)
    monkeypatch.setattr(m.reader, "identity_only", lambda conn, window: None)

    @contextmanager
    def acquire(auth, window, env):
        yield SimpleLease()

    def denied(auth, payload, window):
        assert payload == raw
        raise m.UploadHTTPStop(403)

    output = tmp_path / "redacted"
    with pytest.raises(m.fixed.Stop, match="PAIRED_PRIVATE_STOP_NO_RETRY"):
        m.run(output, {"EXPECTED_WIF_PROVIDER": m.PROVIDER}, acquire=acquire,
              auth_type=lambda env: Auth(), uploader=denied)
    assert sorted(p.name for p in output.iterdir()) == ["paired-private-stop.json"]
    assert json.loads((output / "paired-private-stop.json").read_bytes()) == {
        "state": "INCONCLUSIVE", "reason": "PRIVATE_CREATE_HTTP_403",
    }
    assert raw not in (output / "paired-private-stop.json").read_bytes()


@pytest.mark.parametrize("status,expected", [
    (401, "401"), (412, "412"), (500, "OTHER"), (403.0, "OTHER"), ("403", "OTHER"),
])
def test_http_status_is_allowlisted(status, expected):
    assert m.UploadHTTPStop(status).reason == f"PRIVATE_CREATE_HTTP_{expected}"


def test_noninteger_success_status_stops_without_receipt():
    session = Session({"bucket": m.BUCKET, "name": m.NAME, "generation": "17", "size": "2"})
    original = session.post

    def malformed(*args, **kwargs):
        response = original(*args, **kwargs)
        response.status_code = 200.0
        return response

    session.post = malformed
    with pytest.raises(m.UploadHTTPStop, match="PRIVATE_CREATE_HTTP_OTHER"):
        m.upload(Auth(), b"{}", session=lambda: session)
    assert session.closed


def test_workflow_private_operation_has_only_redacted_artifact():
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/capture-fl03-baseline-wif-dev.yml").read_text()
    assert "paired-nav-e9-private" in workflow
    assert "uv run python scripts/fl03_paired_private.py --output \"$RUNNER_TEMP/fl03-baseline\"" in workflow
    assert "path: ${{ runner.temp }}/fl03-baseline/" in workflow
    assert "run_attempt == 1" in workflow


def test_operation_keeps_private_rows_out_of_public_artifact(monkeypatch, tmp_path):
    raw = b'{"rows":"private-nav-and-family-data"}'
    monkeypatch.setattr(m.fixed, "_project", lambda conn: raw)
    monkeypatch.setattr(m.reader, "identity_only", lambda conn, window: None)

    @contextmanager
    def acquire(auth, window, env):
        lease = SimpleLease()
        yield lease

    def uploader(auth, payload, window):
        assert payload == raw
        return {"state": "PRIVATE_RESULT_CREATED_REVIEW_REQUIRED", "sha256": hashlib.sha256(payload).hexdigest()}

    output = tmp_path / "redacted"
    receipt = m.run(output, {"EXPECTED_WIF_PROVIDER": m.PROVIDER}, acquire=acquire,
                    auth_type=lambda env: Auth(), uploader=uploader)
    assert receipt["sha256"] == hashlib.sha256(raw).hexdigest()
    assert sorted(p.name for p in output.iterdir()) == ["paired-private-receipt.json"]
    assert raw not in (output / "paired-private-receipt.json").read_bytes()


class SimpleLease:
    connection = object()
    proof = {"connection_closed": True, "proxy_stopped": True}


def test_wrong_numeric_project_provider_stops_before_reader(tmp_path):
    called = []

    def forbidden_auth(_env):
        called.append("auth")
        raise AssertionError("must not authenticate")

    with pytest.raises(m.fixed.Stop, match="PAIRED_PRIVATE_STOP_NO_RETRY"):
        m.run(tmp_path / "wrong-provider", {
            "EXPECTED_WIF_PROVIDER": m.PROVIDER.replace("135678656281", "999999999999"),
        }, auth_type=forbidden_auth)
    assert not called
