"""Provider-free fixed worker identity, binding, and HTTP effect tests."""

from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from mfdataindia.enrichment import factsheet_tagging_pilot as pilot
from mfdataindia.enrichment import factsheet_tagging_worker as worker


class Response:
    def __init__(self, status, raw):
        self.status_code = status
        self.raw = Raw(raw)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class Raw(BytesIO):
    def read(self, size=-1, *, decode_content=False):
        return super().read(size)


class HTTP:
    def __init__(self, get=None, post=None):
        self.get_responses = list(get or [])
        self.post_responses = list(post or [])
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return self.get_responses.pop(0)

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return self.post_responses.pop(0)


ACCESS = SimpleNamespace(email=worker.IDENTITY, token="fake")
IMAGE = "asia-south1-docker.pkg.dev/trillionlane-dev/tlws-mf-data-dev/mfdataindia@sha256:" + "a" * 64
ENV = {
    "CLOUD_RUN_JOB": pilot.JOB,
    "CLOUD_RUN_TASK_INDEX": "0",
    "CLOUD_RUN_TASK_ATTEMPT": "0",
    "CLOUD_RUN_TASK_COUNT": "1",
    "CLOUD_RUN_EXECUTION": pilot.JOB + "-abc12",
    "DEPLOYMENT_GIT_SHA": "b" * 40,
    "MFDATA_VERTEX_IMAGE": IMAGE,
}


def binding():
    return {
        "format": "mfdata-two-fund-tagging-runtime-v1",
        "operation_id": pilot.OPERATION,
        "job": pilot.JOB,
        "job_uid": "fixed-uid",
        "job_etag": '"fixed-etag"',
        "source_commit": ENV["DEPLOYMENT_GIT_SHA"],
        "image": IMAGE,
        "wrapper_sha256": pilot.sha(Path(worker.__file__).read_bytes()),
        "pilot_sha256": pilot.sha(Path(pilot.__file__).read_bytes()),
        "identity": worker.IDENTITY,
        "project": "trillionlane-dev",
        "region": "asia-south1",
        "model": pilot.MODEL,
        "spend_decision_sha256": "c" * 64,
        "start_window_start": "2026-12-18T16:00:00Z",
        "start_window_end": "2026-12-18T17:00:00Z",
        "request_hashes": [["1" * 64, "2" * 64], ["3" * 64, "4" * 64]],
        "private_input": {"generation": "456", "size": 13585, "sha256": pilot.PRIVATE_BUNDLE_SHA256},
        "task_count": 1,
        "parallelism": 1,
        "retries": 0,
        "timeout_seconds": 1500,
        "prefix_unused": True,
    }


def test_preauth_and_binding_are_closed_before_effects():
    worker.preauth("123", 100, "d" * 64, ENV)
    raw = pilot.canonical(binding())
    now = datetime(2026, 12, 18, 16, 1, tzinfo=timezone.utc)
    assert worker.validate_binding(raw, pilot.sha(raw), ENV, now)["prefix_unused"] is True
    for changed in ({"CLOUD_RUN_TASK_ATTEMPT": "1"}, {"CLOUD_RUN_JOB": "old-a"}, {"SECRET": "x"}):
        with pytest.raises(ValueError):
            worker.preauth("123", 100, "d" * 64, {**ENV, **changed})
    for changed in ({"operation_id": "old-a"}, {"prefix_unused": False}, {"model": "other"}, {"request_hashes": []}, {"pilot_sha256": "0" * 64}):
        bad = pilot.canonical({**binding(), **changed})
        with pytest.raises(ValueError):
            worker.validate_binding(bad, pilot.sha(bad), ENV, now)
    with pytest.raises(ValueError):
        worker.validate_binding(raw, pilot.sha(raw), ENV, datetime(2026, 12, 18, 17, tzinfo=timezone.utc))


def test_exact_generation_held_binding_metadata_then_media_once():
    raw = pilot.canonical(binding())
    meta = pilot.canonical({
        "bucket": worker.BUCKET, "name": worker.BINDING_NAME, "generation": "123",
        "size": str(len(raw)), "temporaryHold": True,
    })
    http = HTTP(get=[Response(200, meta), Response(200, raw)])
    assert worker.read_binding(ACCESS, http, "123", len(raw), pilot.sha(raw)) == raw
    assert [c[2]["params"] for c in http.calls] == [
        {"generation": "123"}, {"alt": "media", "generation": "123"}
    ]
    assert all(c[1] == worker.object_url(worker.BINDING_NAME) for c in http.calls)
    wrong = pilot.canonical({**pilot.decode_unique(meta), "temporaryHold": False})
    http = HTTP(get=[Response(200, wrong)])
    with pytest.raises(ValueError, match="METADATA_INVALID"):
        worker.read_binding(ACCESS, http, "123", len(raw), pilot.sha(raw))
    assert len(http.calls) == 1


def test_vertex_and_ledger_have_exact_effects_no_retry():
    http = HTTP(post=[Response(200, b'{"totalTokens":100}')])
    raw = worker.Vertex(ACCESS, http).call("countTokens", b"{}")
    assert raw == b'{"totalTokens":100}'
    assert http.calls[0][1] == pilot.ENDPOINT + ":countTokens"
    assert http.calls[0][2]["data"] == b"{}"
    assert http.calls[0][2]["allow_redirects"] is False
    target = worker.PREFIX + "ledger/operation.json"
    receipt = pilot.canonical({"bucket": worker.BUCKET, "name": target, "size": "2", "generation": "123", "temporaryHold": True})
    http = HTTP(post=[Response(201, receipt)])
    worker.Ledger(ACCESS, http).create("operation.json", b"{}")
    assert http.calls[0][2]["params"] == {"uploadType": "multipart", "ifGenerationMatch": "0"}
    assert b'"temporaryHold":true' in http.calls[0][2]["data"]
    assert b'"name":"' + target.encode() + b'"' in http.calls[0][2]["data"]
    unheld = pilot.canonical({"bucket": worker.BUCKET, "name": target, "size": "2", "generation": "123", "temporaryHold": False})
    with pytest.raises(ValueError, match="LEDGER_UNCONFIRMED"):
        worker.Ledger(ACCESS, HTTP(post=[Response(201, unheld)])).create("operation.json", b"{}")
    duplicate = HTTP(post=[Response(412, b"")])
    with pytest.raises(ValueError, match="LEDGER_UNCONFIRMED"):
        worker.Ledger(ACCESS, duplicate).create("operation.json", b"{}")
    assert len(duplicate.calls) == 1
    with pytest.raises(ValueError, match="LEDGER_BOUND"):
        worker.Ledger(ACCESS, HTTP()).create("arbitrary.json", b"{}")


def test_invalid_cli_pins_stop_before_attached_auth(monkeypatch):
    def forbidden():
        raise AssertionError("attached auth must not run")

    monkeypatch.setattr(worker.runner, "attached_access", forbidden)
    assert worker.bootstrap("0", 1, "0" * 64, ENV) == {"state": "TAGGING_PREFLIGHT_REJECTED"}
    assert worker.bootstrap("1", 1, "0" * 64, {**ENV, "CLOUD_RUN_JOB": "old-b"}) == {
        "state": "TAGGING_PREFLIGHT_REJECTED"
    }
