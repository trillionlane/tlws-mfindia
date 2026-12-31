"""Real adapter/CLI fault tests, entirely provider-free and synthetic."""

from contextlib import contextmanager
from datetime import datetime
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from urllib.parse import unquote

import pytest

from mfdataindia.enrichment import factsheet_tagging_batch_worker as worker
from mfdataindia.tagging import systemwide_runtime as runtime
from test_tagging_systemwide_runtime import fixture, NOW


class Raw(io.BytesIO):
    def read(self, n=-1, **kwargs):
        return super().read(n)


class Response:
    def __init__(self, status, body):
        self.status_code, self.raw = status, Raw(body)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None


class HTTP:
    def __init__(self, ready_raw, pack_raw, profile, fault=None):
        self.ready_raw, self.pack_raw, self.profile = ready_raw, pack_raw, profile
        self.fault, self.calls, self.objects, self.closed = fault, [], {}, False

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed = True

    def get(self, url, **kw):
        self.calls.append(("GET", url, kw))
        assert kw["allow_redirects"] is False and kw["stream"] is True
        name = unquote(url.rsplit("/o/", 1)[1])
        suffix = name.removeprefix(self.profile["prefix"])
        raw = self.ready_raw if suffix == "binding/runtime.json" else self.pack_raw
        if kw["params"].get("alt") == "media":
            if self.fault == "bad_media":
                raw = b"x" * len(raw)
            return Response(200, raw)
        metadata = {
            "bucket": self.profile["bucket"],
            "name": name,
            "generation": kw["params"]["generation"],
            "size": str(len(raw)),
            "temporaryHold": True,
        }
        if self.fault == "no_hold":
            metadata["temporaryHold"] = False
        if self.fault == "wrong_generation":
            metadata["generation"] = "98765"
        if self.fault == "wrong_size":
            metadata["size"] = "1"
        if self.fault == "metadata_bound":
            return Response(200, b"x" * 16385)
        return Response(200, runtime.canonical(metadata))

    def post(self, url, **kw):
        self.calls.append(("POST", url, kw))
        assert not kw["allow_redirects"] and kw["stream"]
        if url.startswith("https://storage.googleapis.com/upload/"):
            assert kw["params"] == {"uploadType": "multipart", "ifGenerationMatch": "0"}
            meta_raw, tail = kw["data"].split(b"\r\n\r\n", 1)[1].split(b"\r\n--", 1)
            meta = runtime.decode(meta_raw)
            raw = tail.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n--", 1)[0]
            if meta["name"] in self.objects:
                return Response(412, b"{}")
            self.objects[meta["name"]] = raw
            if self.fault == "storage_timeout":
                raise TimeoutError("possibly committed")
            value = dict(
                meta,
                bucket=self.profile["bucket"],
                size=str(len(raw)),
                generation=str(10000 + len(self.objects)),
                crc32c=worker.crc32c(raw),
            )
            if self.fault == "wrong_checksum":
                value["crc32c"] = worker.crc32c(b"x" * len(raw))
            if self.fault == "missing_checksum":
                value.pop("crc32c")
            if self.fault == "storage_bad_ack":
                value["temporaryHold"] = False
            return Response(200, runtime.canonical(value))
        assert url in {runtime.ENDPOINT + ":countTokens", runtime.ENDPOINT + ":generateContent"}
        assert len(kw["data"]) <= 65536
        if self.fault == "provider_timeout":
            raise TimeoutError("unknown provider")
        value = (
            {"totalTokens": 100}
            if url.endswith(":countTokens")
            else {
                "modelVersion": runtime.MODEL,
                "usageMetadata": {
                    "promptTokenCount": 110,
                    "candidatesTokenCount": 20,
                    "thoughtsTokenCount": 2,
                },
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {
                            "parts": [
                                {
                                    "text": json.dumps(
                                        {
                                            "stated_portfolio_construction": {
                                                "status": "held",
                                                "facts": [],
                                            }
                                        }
                                    )
                                }
                            ]
                        },
                    }
                ],
            }
        )
        return Response(200, runtime.canonical(value))


def approval_args(profile):
    pin = profile["approval_selectors"]
    return dict(
        approval_generation=pin["generation"],
        approval_size=pin["size"],
        approval_digest=pin["sha256"],
    )


def environment(profile):
    return {
        "CLOUD_RUN_JOB": profile["job"],
        "CLOUD_RUN_EXECUTION": profile["job"] + "-abc12",
        "CLOUD_RUN_TASK_INDEX": "0",
        "CLOUD_RUN_TASK_ATTEMPT": "0",
        "CLOUD_RUN_TASK_COUNT": "1",
        "DEPLOYMENT_GIT_SHA": profile["runtime_source_commit"],
        "MFDATA_VERTEX_IMAGE": profile["image"],
    }


def setup(monkeypatch, fault=None, wrong_identity=False, mutate=None):
    ready, raw, profile, _, pack_raw = fixture()
    if mutate:
        mutate(ready)
        raw = runtime.canonical(ready)
        profile["ready_sha256"] = runtime.sha(raw)
    from mfdataindia.tagging import run_authority as authority

    record = runtime.canonical(
        dict(
            format="mfdata-independent-ready-approval-v1",
            writer="admin@trillionlane.in",
            ready_sha256=runtime.sha(raw),
            operation_id=profile["operation_id"],
            job=profile["job"],
            window_start=ready["window_start"],
            window_end=ready["window_end"],
        )
    )
    profile.update(
        approval_authority={"source": "fixed-independent-test-adapter"},
        approval_locator={"bucket": "synthetic-authority", "name": "approval"},
        approval_selectors={"sha256": runtime.sha(record), "generation": "42", "size": len(record)},
        authority_policy_receipt_sha256="8" * 64,
        policy_valid_until="2026-12-30T12:30:00Z",
        pack_operator_identity="private-pack-writer",
        approval_storage_source_sha256=runtime.sha(
            Path(worker.approval_storage.__file__).read_bytes()
        ),
        approval_writer="admin@trillionlane.in",
        operator_identity="synthetic-operator",
        authority_source_sha256=runtime.sha(Path(authority.__file__).read_bytes()),
    )

    class Approval:
        def attest(self):
            return profile["approval_authority"]

        def read_immutable(self, locator, max_bytes):
            assert locator == profile["approval_locator"] and max_bytes == 32768
            return record, dict(
                profile["approval_selectors"],
                **profile["approval_locator"],
                temporaryHold=True,
                policy_receipt_sha256="8" * 64,
                policy_valid_until="2026-12-30T12:30:00Z",
            )

    monkeypatch.setattr(authority, "ENROLLED_APPROVAL_AUTHORITY", Approval())
    http = HTTP(raw, pack_raw, profile, fault)
    monkeypatch.setattr(worker, "ENROLLED_PROFILE", profile)
    monkeypatch.setattr(worker, "session", lambda: http)
    events = []

    @contextmanager
    def wall(seconds, context):
        assert seconds == 1500
        events.append("wall")
        yield

    monkeypatch.setattr(worker.dev, "process_wall", wall)

    def access(session):
        assert session is http and events == ["wall"]
        events.append("auth")
        return SimpleNamespace(
            email="wrong" if wrong_identity else profile["identity"],
            token="synthetic-no-real-token",
        )

    monkeypatch.setattr(worker.runner, "attached_access", access)

    class ClockDate(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW

    monkeypatch.setattr(worker, "datetime", ClockDate)
    return profile, raw, http, events


def test_actual_bootstrap_closes_session_and_uses_one_hard_wall(monkeypatch):
    profile, raw, http, events = setup(monkeypatch)
    result = worker.bootstrap(
        "999", len(raw), runtime.sha(raw), environment(profile), **approval_args(profile)
    )
    assert result["state"] == "COMPLETE_PRIVATE_DISPOSITIONS" and result["terminal_retained"]
    assert http.closed and events == ["wall", "auth"]
    gets = [x for x in http.calls if x[0] == "GET"]
    assert len(gets) == 4
    posts = [x for x in http.calls if x[0] == "POST"]
    assert len(posts) == 12  # ten ledger+two provider
    assert all("alt" not in x[2]["params"] for x in [gets[0], gets[2]])
    assert [x[2]["params"]["generation"] for x in gets] == ["999", "999", "123", "123"]
    serialized = json.dumps(result)
    assert "synthetic-no-real-token" not in serialized and "Quality" not in serialized


@pytest.mark.parametrize(
    "fault", ["no_hold", "wrong_generation", "wrong_size", "metadata_bound", "bad_media"]
)
def test_real_read_adapter_failure_has_no_ledger_or_provider(monkeypatch, fault):
    profile, raw, http, _ = setup(monkeypatch, fault)
    result = worker.bootstrap(
        "999", len(raw), runtime.sha(raw), environment(profile), **approval_args(profile)
    )
    assert result["state"] == "INCOMPLETE_INSPECT_ONLY" and not [
        x for x in http.calls if x[0] == "POST"
    ]
    assert http.closed
    if fault != "bad_media":
        assert len(http.calls) == 1


def test_wrong_attached_identity_stops_before_any_storage(monkeypatch):
    profile, raw, http, _ = setup(monkeypatch, wrong_identity=True)
    assert (
        worker.bootstrap(
            "999", len(raw), runtime.sha(raw), environment(profile), **approval_args(profile)
        )["state"]
        == "INCOMPLETE_INSPECT_ONLY"
    )
    assert not http.calls


@pytest.mark.parametrize("fault", ["storage_timeout", "storage_bad_ack", "provider_timeout"])
def test_unknown_effect_is_spent_and_cannot_silently_replay(monkeypatch, fault):
    profile, raw, http, _ = setup(monkeypatch, fault)
    result = worker.bootstrap(
        "999", len(raw), runtime.sha(raw), environment(profile), **approval_args(profile)
    )
    assert result["state"] == "INCOMPLETE" and not result["terminal_retained"]
    before = len([x for x in http.calls if x[0] == "POST" and x[1].startswith(runtime.ENDPOINT)])
    worker.bootstrap(
        "999", len(raw), runtime.sha(raw), environment(profile), **approval_args(profile)
    )
    after = len([x for x in http.calls if x[0] == "POST" and x[1].startswith(runtime.ENDPOINT)])
    assert before == after


def test_actual_create_only_adapter_cap_and_failed_attempt_count(monkeypatch):
    profile, raw, http, _ = setup(monkeypatch)
    cloud = worker.Cloud(
        SimpleNamespace(email=profile["identity"], token="synthetic"), http, profile
    )
    key = "a" * 64
    ledger = worker.Ledger(cloud, [key])
    for name in sorted(runtime.ledger_names([key])):
        ledger.create(name, b"{}")
    assert ledger.attempts == 10
    ledger.allowed.add("extra-test-only")
    before = len(http.calls)
    with pytest.raises(ValueError):
        ledger.create("extra-test-only", b"{}")
    assert len(http.calls) == before and ledger.attempts == 10
    bad = HTTP(raw, b"{}", profile, "storage_timeout")
    ledger = worker.Ledger(
        worker.Cloud(SimpleNamespace(email=profile["identity"], token="synthetic"), bad, profile),
        [key],
    )
    with pytest.raises(TimeoutError):
        ledger.create("operation.json", b"{}")
    with pytest.raises(ValueError):
        ledger.create("operation.json", b"{}")
    assert ledger.attempts == 1 and len(bad.calls) == 1


def test_installed_runtime_byte_drift_stops_before_pack_read(monkeypatch):
    def mutate(r):
        r["runtime_blobs"]["tagging/systemwide_runtime.py"] = "0" * 64
        r["qualification"]["runtime_blobs_sha256"] = runtime.sha(
            runtime.canonical(r["runtime_blobs"])
        )

    profile, raw, http, _ = setup(monkeypatch, mutate=mutate)
    result = worker.bootstrap(
        "999", len(raw), runtime.sha(raw), environment(profile), **approval_args(profile)
    )
    assert result["state"] == "INCOMPLETE_INSPECT_ONLY" and len(http.calls) == 2


@pytest.mark.parametrize(
    "patch",
    [
        {"CLOUD_RUN_TASK_ATTEMPT": "1"},
        {"CLOUD_RUN_TASK_COUNT": "2"},
        {"CLOUD_RUN_JOB": "tlws-mf-tags-pilot-dev-b"},
        {"GOOGLE_APPLICATION_CREDENTIALS": "forbidden"},
        {"DEPLOYMENT_GIT_SHA": "0" * 40},
    ],
)
def test_task_old_job_or_credential_spoof_stops_before_auth(monkeypatch, patch):
    profile, raw, http, events = setup(monkeypatch)
    assert (
        worker.bootstrap(
            "999",
            len(raw),
            runtime.sha(raw),
            dict(environment(profile), **patch),
            **approval_args(profile),
        )["state"]
        == "PREFLIGHT_REJECTED"
    )
    assert not http.calls and not events


def test_executable_cli_is_unarmed_even_with_caller_hash_and_env():
    assert worker.ENROLLED_PROFILE is None
    env = dict(
        os.environ,
        PYTHONPATH=str(Path(worker.__file__).resolve().parents[2]),
        PYTHONDONTWRITEBYTECODE="1",
        T8_READY_APPROVED="true",
    )
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "mfdataindia.enrichment.factsheet_tagging_batch_worker",
            "--binding-generation",
            "999",
            "--binding-size",
            "100",
            "--approved-binding-sha256",
            "a" * 64,
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert (
        completed.returncode == 1 and json.loads(completed.stdout)["state"] == "PREFLIGHT_REJECTED"
    )
    assert not completed.stderr


@pytest.mark.parametrize("fault", ["wrong_checksum", "missing_checksum"])
def test_provider_checksum_required_before_next_call(monkeypatch, fault):
    profile, raw, http, _ = setup(monkeypatch, fault)
    result = worker.bootstrap(
        "999", len(raw), runtime.sha(raw), environment(profile), **approval_args(profile)
    )
    assert result["state"] == "INCOMPLETE"
    assert not result["terminal_retained"]
    assert not [c for c in http.calls if c[1].startswith(runtime.ENDPOINT)]
    assert len(http.objects) == 1


def test_crc32c_independent_standard_vector():
    assert worker.crc32c(b"123456789") == "4waSgw=="
    assert worker.crc32c(b"") == "AAAAAA=="


def test_worker_rejects_missing_independent_authority_before_auth(monkeypatch):
    profile, raw, http, events = setup(monkeypatch)
    monkeypatch.setattr(worker.authority, "ENROLLED_APPROVAL_AUTHORITY", None)
    result = worker.bootstrap(
        "999", len(raw), runtime.sha(raw), environment(profile), **approval_args(profile)
    )
    assert result["state"] == "PREFLIGHT_REJECTED" and events == [] and http.calls == []


def test_worker_rejects_changed_authority_source_before_auth(monkeypatch):
    profile, raw, http, events = setup(monkeypatch)
    profile["authority_source_sha256"] = "0" * 64
    result = worker.bootstrap(
        "999", len(raw), runtime.sha(raw), environment(profile), **approval_args(profile)
    )
    assert result["state"] == "PREFLIGHT_REJECTED" and events == [] and http.calls == []


def test_worker_self_approval_cannot_reach_pack_or_provider(monkeypatch):
    profile, raw, http, events = setup(monkeypatch)
    profile["approval_writer"] = profile["operator_identity"]
    result = worker.bootstrap(
        "999", len(raw), runtime.sha(raw), environment(profile), **approval_args(profile)
    )
    assert result["state"] == "INCOMPLETE_INSPECT_ONLY"
    assert not any(method == "POST" for method, *_ in http.calls)
    assert len(http.calls) == 2  # binding only; no input pack or spend


def test_actual_worker_reads_fixed_admin_origin_with_external_selectors(monkeypatch):
    profile, raw, http, events = setup(monkeypatch)
    approval_raw, _ = worker.authority.ENROLLED_APPROVAL_AUTHORITY.read_immutable(
        profile["approval_locator"], 32768
    )
    principal = profile["identity"]
    store_profile = dict(
        bucket=profile["approval_locator"]["bucket"],
        name=profile["approval_locator"]["name"],
        writer="admin@trillionlane.in",
        readers=[principal, profile["operator_identity"]],
        workflow_identity=profile["operator_identity"],
        pack_identity=profile["pack_operator_identity"],
        worker_identity=principal,
        denied_writers=[principal, profile["operator_identity"], profile["pack_operator_identity"]],
        attestation=profile["approval_authority"],
        effective_policy=dict(
            receipt_sha256="8" * 64,
            valid_until="2026-12-30T12:30:00Z",
            negative_write_principals=[
                principal,
                profile["operator_identity"],
                profile["pack_operator_identity"],
            ],
            negative_write_permissions=[
                "storage.objects.create",
                "storage.objects.update",
                "storage.objects.delete",
            ],
        ),
    )
    monkeypatch.setattr(worker.approval_storage, "ENROLLED_AUTHORITY_PROFILE", store_profile)
    monkeypatch.setattr(worker.authority, "ENROLLED_APPROVAL_AUTHORITY", None)
    original = http.get

    def get(url, **kw):
        if "/b/synthetic-authority/" not in url:
            return original(url, **kw)
        http.calls.append(("GET", url, kw))
        assert kw["params"]["generation"] == "42" and kw["allow_redirects"] is False
        if kw["params"].get("alt") == "media":
            return Response(200, approval_raw)
        return Response(
            200,
            runtime.canonical(
                dict(
                    bucket=store_profile["bucket"],
                    name=store_profile["name"],
                    generation="42",
                    size=str(len(approval_raw)),
                    temporaryHold=True,
                    crc32c=worker.crc32c(approval_raw),
                )
            ),
        )

    monkeypatch.setattr(http, "get", get)
    result = worker.bootstrap(
        "999", len(raw), runtime.sha(raw), environment(profile), **approval_args(profile)
    )
    assert result["state"] == "COMPLETE_PRIVATE_DISPOSITIONS"
    gets = [url for method, url, _ in http.calls if method == "GET"]
    assert "/b/synthetic-authority/" in gets[2] and "/b/synthetic-authority/" in gets[3]
    assert len(gets) == 6  # binding, independently authoritative approval, then pack


def test_missing_external_approval_selectors_stops_before_attached_auth(monkeypatch):
    profile, raw, http, events = setup(monkeypatch)
    result = worker.bootstrap("999", len(raw), runtime.sha(raw), environment(profile))
    assert result["state"] == "PREFLIGHT_REJECTED" and events == [] and http.calls == []
