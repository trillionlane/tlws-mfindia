"""Actual DEV main()/HTTP/journal wiring, with synthetic transports only."""

from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from urllib.parse import unquote

import pytest

from mfdataindia.enrichment import factsheet_vertex as v, factsheet_vertex_dev as dev
from mfdataindia.enrichment import factsheet_vertex_run as runner
from mfdataindia.enrichment import pdf_security_v3
from test_factsheet_vertex import prepared, Response, Session


@pytest.fixture(autouse=True)
def retained_synthetic_source_contract(monkeypatch):
    # Synthetic v3 plan checks remain testable; no old PDF subprocess is run.
    monkeypatch.setattr(pdf_security_v3, "version", lambda _: "6.21.4")
    installed = dev.importlib.metadata.version
    monkeypatch.setattr(dev.importlib.metadata, "version",
                        lambda name: "6.21.4" if name == "pypdf" else installed(name))


def inputs(monkeypatch, tmp_path, *, complete=True):
    case, reply = prepared()
    cases = [dict(deepcopy(case), id=f"case-{n}") for n in range(9)]
    plan = v.prepare_plan(dev.OPERATION, cases, runtime_identity=runner.IDENTITY)
    # Public tests use synthetic PDFs/requests, not the private paid corpus.
    monkeypatch.setattr(dev, "PLAN_SHA", plan["plan_sha256"])
    payloads = {c["id"] + ".private.json": v.canonical(c) for c in cases}
    payloads["CALL_PLAN.private.json"] = v.canonical(plan)
    stamp = datetime.now(timezone.utc).replace(microsecond=0)
    runtime = {
        "format": "amc-vertex-dev-runtime-v2",
        "operation_id": dev.OPERATION,
        "plan_sha256": plan["plan_sha256"],
        "source_commit": "a" * 40,
        "image": dev.IMAGE_REPOSITORY + "@sha256:" + "b" * 64 if complete else None,
        "wrapper_sha256": hashlib.sha256(Path(dev.__file__).read_bytes()).hexdigest(),
        "runtime_identity": runner.IDENTITY,
        "job": dev.JOB,
        "region": "asia-south1",
        "task_count": 1,
        "parallelism": 1,
        "max_retries": 0,
        "process_timeout_seconds": 1500,
        "job_timeout_seconds": 1500,
        "start_window_start": (stamp - timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        if complete
        else None,
        "start_window_end": (stamp + timedelta(seconds=3599)).strftime("%Y-%m-%dT%H:%M:%SZ")
        if complete
        else None,
        "model_budget_usd": "43",
        "inputs": [
            {
                "filename": n,
                "generation": "123" if complete else None,
                "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
            for n, raw in payloads.items()
        ],
    }
    for n, raw in payloads.items():
        (tmp_path / n).write_bytes(raw)
    path = tmp_path / "runtime.json"
    path.write_bytes(v.canonical(runtime))
    env = {
        "CLOUD_RUN_JOB": dev.JOB,
        "CLOUD_RUN_EXECUTION": dev.JOB + "-abcde",
        "CLOUD_RUN_TASK_INDEX": "0",
        "CLOUD_RUN_TASK_COUNT": "1",
        "CLOUD_RUN_TASK_ATTEMPT": "0",
        "DEPLOYMENT_GIT_SHA": runtime["source_commit"],
        "MFDATA_VERTEX_IMAGE": runtime["image"],
        "MFDATA_VERTEX_RUNTIME_JSON": v.canonical(runtime).decode(),
    }
    return runtime, path, payloads, env, reply


def approve(path):
    return ["--approved-runtime-sha256", hashlib.sha256(path.read_bytes()).hexdigest()]


def test_actual_preflight_pending_bindings_is_zero_call_with_real_environ(
    monkeypatch, tmp_path, capsys
):
    runtime, path, _, env, _ = inputs(monkeypatch, tmp_path, complete=False)

    def forbidden(*args, **kwargs):
        pytest.fail("No credentials/network during preflight")

    monkeypatch.setattr(runner, "attached_access", forbidden)
    monkeypatch.setattr(runner.requests, "Session", forbidden)
    monkeypatch.setenv("MFDATA_VERTEX_RUNTIME_JSON", env["MFDATA_VERTEX_RUNTIME_JSON"])
    assert dev.main(["preflight", "--local-plan-dir", str(tmp_path)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["state"] == "LOCAL_PREFLIGHT_VALID_REMOTE_UNVERIFIED"
    assert "RELEASED_IMAGE_DIGEST" in result["pending_runtime_bindings"]
    assert "ABSOLUTE_UTC_START_WINDOW" in result["pending_runtime_bindings"]
    assert result["rpc_submissions"] == 0 and result["paid_execution_authorized"] is False
    assert not list(tmp_path.rglob("operation.json"))
    assert os.environ.__class__.__name__ == "_Environ"


@pytest.mark.parametrize(
    "bad",
    [
        "approval",
        "image",
        "identity",
        "source",
        "wrapper",
        "expiry",
        "retry",
        "parallel",
        "generation",
        "env-image",
        "secret",
        "old-process-horizon",
        "old-task-horizon",
        "old-window",
        "window-too-long",
        "window-too-short",
        "window-reversed",
        "window-incomplete",
        "window-date",
        "window-zone",
        "legacy-format",
        "original-operation",
        "original-job",
        "original-plan",
        "original-environment",
    ],
)
def test_invalid_runtime_stops_before_auth_or_storage(monkeypatch, tmp_path, capsys, bad):
    r, p, _, env, _ = inputs(monkeypatch, tmp_path)
    if bad == "image":
        r["image"] = dev.IMAGE_REPOSITORY + ":latest"
    if bad == "identity":
        r["runtime_identity"] = "owner@example.test"
    if bad == "source":
        env["DEPLOYMENT_GIT_SHA"] = "c" * 40
    if bad == "wrapper":
        r["wrapper_sha256"] = "c" * 64
    if bad == "expiry":
        r.update(start_window_start="2020-01-01T00:00:00Z", start_window_end="2020-01-01T01:00:00Z")
    if bad == "retry":
        r["max_retries"] = 1
    if bad == "parallel":
        r["parallelism"] = 2
    if bad == "generation":
        r["inputs"][0]["generation"] = None
    if bad == "env-image":
        env["MFDATA_VERTEX_IMAGE"] = "different"
    if bad == "secret":
        env["MFDATAINDIA_DSN"] = "SYNTHETIC_SECRET_MARKER"
    if bad == "old-process-horizon":
        r["process_timeout_seconds"] = 1800
    if bad == "old-task-horizon":
        r["job_timeout_seconds"] = 1800
    if bad == "old-window":
        r["window_start"] = r.pop("start_window_start")
        r["window_end"] = r.pop("start_window_end")
    if bad in {"window-too-long", "window-too-short", "window-reversed"}:
        r["start_window_end"] = (
            dev.parse_time(r["start_window_start"])
            + timedelta(
                seconds={"window-too-long": 3601, "window-too-short": 120, "window-reversed": -1}[
                    bad
                ]
            )
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
    if bad == "window-incomplete":
        r["start_window_end"] = None
    if bad == "window-date":
        r["start_window_end"] = "2099-99-99T00:00:00Z"
    if bad == "window-zone":
        r["start_window_end"] = "2099-01-01T00:00:00+00:00"
    if bad == "legacy-format":
        r["format"] = "amc-vertex-dev-runtime-v1"
    if bad == "original-operation":
        r["operation_id"] = "op-amcreader-s2-20261205a"
    if bad == "original-job":
        r["job"] = "tlws-mf-amc-reader-s2-dev"
    if bad == "original-plan":
        r["plan_sha256"] = "d0f60fbf4869b18909b01cc75e7450b3ed7038177ccf056105194664624a8243"
    if bad == "original-environment":
        env["CLOUD_RUN_JOB"] = "tlws-mf-amc-reader-s2-dev"
        env["CLOUD_RUN_EXECUTION"] = "tlws-mf-amc-reader-s2-dev-2twtn"
    p.write_bytes(v.canonical(r))
    monkeypatch.setattr(dev.sys, "platform", "linux")

    def forbidden(*args, **kwargs):
        pytest.fail("Pre-auth gate was bypassed")

    monkeypatch.setattr(runner, "attached_access", forbidden)
    monkeypatch.setattr(runner.requests, "Session", forbidden)
    args = ["execute", "--runtime", str(p), *approve(p)]
    if bad == "approval":
        args[-1] = "d" * 64
    assert dev.main(args, environment=env) == 1
    out = capsys.readouterr().out
    assert "SYNTHETIC_SECRET_MARKER" not in out
    result = json.loads(out)
    assert result["rpc_submissions"] == result["paid_submissions"] == 0
    assert result["effect"] == "NO_VERTEX_SUBMISSION_THIS_INVOCATION"
    assert not list(tmp_path.rglob("operation.json"))


class HTTP:
    """In-memory GCS create-only and Vertex HTTP responses, no network sockets."""

    def __init__(self, content, reply, *, fault=None):
        self.content, self.reply, self.fault = content, reply, fault
        self.gets, self.posts, self.objects = [], [], {}

    def mount(self, *args):
        pass

    def get(self, url, **kwargs):
        from urllib.parse import unquote

        self.gets.append((url, kwargs))
        name = unquote(url.rsplit("/", 1)[1]).rsplit("/", 1)[1]
        assert kwargs["params"] == {"alt": "media", "generation": "123"}
        r = Response()
        r.content = self.content[name]
        return r

    def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        assert kwargs["allow_redirects"] is False
        if "storage.googleapis.com" in url:
            name = kwargs["params"]["name"]
            assert kwargs["params"]["ifGenerationMatch"] == "0"
            if name in self.objects:
                return Response(status=412)
            self.objects[name] = kwargs["data"]
            if self.fault == "comparison" and name.endswith("comparison.json"):
                raise TimeoutError("SYNTHETIC_SECRET_MARKER")
            if self.fault == "response-write" and name.endswith("generatecontent-response.json"):
                raise TimeoutError("SYNTHETIC_SECRET_MARKER")
            return Response(
                {
                    "bucket": runner.ARCHIVE_BUCKET,
                    "name": name,
                    "generation": "987",
                    "size": str(len(kwargs["data"])),
                }
            )
        assert url.startswith(v.ENDPOINT + ":")
        if self.fault == "generate" and url.endswith(":generateContent"):
            raise TimeoutError("SYNTHETIC_SECRET_MARKER")
        if url.endswith(":countTokens"):
            return Response({"totalTokens": 500})
        return Response(
            {
                "modelVersion": v.MODEL,
                "usageMetadata": {"promptTokenCount": 500, "candidatesTokenCount": 1000},
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {"parts": [{"text": v.canonical(self.reply).decode()}]},
                    }
                ],
            }
        )


@contextmanager
def fake_wall(seconds, context):
    assert seconds == 1500
    yield


def wire(monkeypatch, content, reply, fault=None):
    http = HTTP(content, reply, fault=fault)
    monkeypatch.setattr(
        runner, "attached_access", lambda: runner.Access(runner.IDENTITY, "synthetic-token")
    )
    monkeypatch.setattr(runner.requests, "Session", lambda: http)
    monkeypatch.setattr(dev, "process_wall", fake_wall)
    monkeypatch.setattr(dev.sys, "platform", "linux")
    return http


def test_actual_execute_main_complete_chain_and_reentry_no_provider_replay(
    monkeypatch, tmp_path, capsys
):
    r, p, content, env, reply = inputs(monkeypatch, tmp_path)
    http = wire(monkeypatch, content, reply)
    args = ["execute", "--runtime", str(p), *approve(p)]
    assert dev.main(args, environment=env) == 0
    result = json.loads(capsys.readouterr().out)
    provider = [u for u, _ in http.posts if u.startswith(v.ENDPOINT)]
    storage = [u for u, _ in http.posts if "storage.googleapis.com" in u]
    assert len(provider) == 18 and len(storage) == 39 and len(http.gets) == 10
    assert dev.OPERATION == "op-amcreader-s2-20261206c"
    assert dev.JOB == "tlws-mf-amc-reader-s2-dev-c"
    prefix = runner.PREFIX + dev.OPERATION + "/"
    assert all(unquote(u.rsplit("/", 1)[1]).startswith(prefix + "inputs/") for u, _ in http.gets)
    assert all(
        options["params"]["name"].startswith(prefix + "ledger/")
        for u, options in http.posts
        if "storage.googleapis.com" in u
    )
    assert result["paid_submissions"] == 9 and result["known_response_count"] == 9
    assert result["state"] == "COMPLETED_CANDIDATES_ONLY" and result["facts_accepted"] is False
    assert result["field_reference_scores"] == {"MATCH": 54}
    assert result["publication"] == "NOT_ATTEMPTED"
    assert dev.main(args, environment=env) == 1
    second = json.loads(capsys.readouterr().out)
    assert second["effect"] == "UNKNOWN_PRIOR_OPERATION"
    assert len([u for u, _ in http.posts if u.startswith(v.ENDPOINT)]) == 18


@pytest.mark.parametrize("mix", ["operation", "job", "plan", "all"])
def test_consumed_b_runtime_is_rejected_before_credentials_or_storage(
    monkeypatch, tmp_path, capsys, mix
):
    r, p, _, env, _ = inputs(monkeypatch, tmp_path)
    old = {
        "operation_id": "op-amcreader-s2-20261205b",
        "job": "tlws-mf-amc-reader-s2-dev-b",
        "plan_sha256": "cd2d92866b8d4bf17214d3e7c1f96f14e995a2f35a313c309a678ba711d389fa",
    }
    keys = (
        list(old)
        if mix == "all"
        else [{"operation": "operation_id", "job": "job", "plan": "plan_sha256"}[mix]]
    )
    r.update({key: old[key] for key in keys})
    p.write_bytes(v.canonical(r))

    def forbidden(*args, **kwargs):
        pytest.fail("Consumed or mixed B cannot authenticate or reopen history")

    monkeypatch.setattr(runner, "attached_access", forbidden)
    monkeypatch.setattr(runner.requests, "Session", forbidden)
    assert dev.main(["execute", "--runtime", str(p), *approve(p)], environment=env) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["reason"] == "RUNTIME_BINDING_INVALID"
    assert result["rpc_submissions"] == result["paid_submissions"] == 0
    assert not list(tmp_path.rglob("operation.json"))


def test_original_v1_operation_remains_rejected_even_with_recomputed_caller_hash(
    monkeypatch, tmp_path, capsys
):
    r, p, _, env, _ = inputs(monkeypatch, tmp_path)
    r.update(
        format="amc-vertex-dev-runtime-v1",
        operation_id="op-amcreader-s2-20261205a",
        job="tlws-mf-amc-reader-s2-dev",
        plan_sha256="d0f60fbf4869b18909b01cc75e7450b3ed7038177ccf056105194664624a8243",
    )
    r["window_start"] = r.pop("start_window_start")
    r["window_end"] = r.pop("start_window_end")
    p.write_bytes(v.canonical(r))

    def forbidden(*args, **kwargs):
        pytest.fail("The consumed operation cannot authenticate or reopen history")

    monkeypatch.setattr(runner, "attached_access", forbidden)
    monkeypatch.setattr(runner.requests, "Session", forbidden)
    assert dev.main(["execute", "--runtime", str(p), *approve(p)], environment=env) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["reason"] == "RUNTIME_SHAPE_INVALID"
    assert result["rpc_submissions"] == result["paid_submissions"] == 0
    assert not list(tmp_path.rglob("operation.json"))


@pytest.mark.parametrize("consumed", ["op-amcreader-s2-20261205a", "op-amcreader-s2-20261205b"])
def test_original_model_plan_cannot_be_mixed_into_successor_inputs(
    monkeypatch, tmp_path, capsys, consumed
):
    r, p, content, env, reply = inputs(monkeypatch, tmp_path)
    current_plan = v.decode(content["CALL_PLAN.private.json"])
    cases = [v.decode(content[c["id"] + ".private.json"]) for c in current_plan["cases"]]
    old_plan = v.prepare_plan(consumed, cases, runtime_identity=runner.IDENTITY)
    content["CALL_PLAN.private.json"] = raw = v.canonical(old_plan)
    row = next(x for x in r["inputs"] if x["filename"] == "CALL_PLAN.private.json")
    row.update(bytes=len(raw), sha256=hashlib.sha256(raw).hexdigest())
    p.write_bytes(v.canonical(r))
    http = wire(monkeypatch, content, reply)
    assert dev.main(["execute", "--runtime", str(p), *approve(p)], environment=env) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["reason"] == "INPUT_PLAN_INVALID"
    assert not http.posts and not http.objects  # No intent, model call or comparison write.
    assert result["rpc_submissions"] == result["paid_submissions"] == 0


@pytest.mark.parametrize("remaining", [1, 121, 3600])
def test_observed_token_actual_main_timer_precedes_auth_and_no_replay(
    monkeypatch, tmp_path, capsys, remaining
):
    r, p, content, env, reply = inputs(monkeypatch, tmp_path)
    # Admission at the lower bound, mid-window or one second before its end
    # still gets the same complete hard process horizon, never an extension.
    stamp = dev.parse_time(r["start_window_end"]) - timedelta(seconds=remaining)
    attached = runner.attached_access
    http = wire(monkeypatch, content, reply)
    metadata = Session(
        [
            Response(text=runner.IDENTITY),
            Response(
                {"token_type": "Bearer", "expires_in": 1799, "access_token": "synthetic-token"}
            ),
        ]
    )
    walls = []

    @contextmanager
    def bounded(seconds, context):
        assert not metadata.calls and not http.gets and not http.posts
        walls.append(seconds)
        yield

    def authenticate():
        assert walls == [1500]  # The hard timer already covers authentication.
        return attached(metadata)

    monkeypatch.setattr(dev, "process_wall", bounded)
    monkeypatch.setattr(runner, "attached_access", authenticate)
    execute = dev.execute
    monkeypatch.setattr(
        dev,
        "execute",
        lambda runtime, environment, context: execute(
            runtime, environment, context, clock=lambda: stamp
        ),
    )
    args = ["execute", "--runtime", str(p), *approve(p)]
    assert dev.main(args, environment=env) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["state"] == "COMPLETED_CANDIDATES_ONLY"
    assert len(metadata.calls) == 2 and len(http.gets) == 10
    assert len([u for u, _ in http.posts if u.startswith(v.ENDPOINT)]) == 18
    assert len([u for u, _ in http.posts if "storage.googleapis.com" in u]) == 39
    # A new invocation cannot reopen the spent operation or replay any model call.
    monkeypatch.setattr(dev, "process_wall", fake_wall)
    monkeypatch.setattr(
        runner, "attached_access", lambda: runner.Access(runner.IDENTITY, "synthetic-token")
    )
    assert dev.main(["execute", "--runtime", str(p), *approve(p)], environment=env) == 1
    again = json.loads(capsys.readouterr().out)
    assert again["effect"] == "UNKNOWN_PRIOR_OPERATION"
    assert len(metadata.calls) == 2
    assert len([u for u, _ in http.posts if u.startswith(v.ENDPOINT)]) == 18


@pytest.mark.parametrize("offset", [-3601, 0, 1])
def test_before_or_expired_start_window_actual_main_has_zero_effects(
    monkeypatch, tmp_path, capsys, offset
):
    r, p, _, env, _ = inputs(monkeypatch, tmp_path)
    stamp = dev.parse_time(r["start_window_end"]) + timedelta(seconds=offset)

    def forbidden(*args, **kwargs):
        pytest.fail("No auth, timer, archive or model work after window admission fails")

    monkeypatch.setattr(dev.sys, "platform", "linux")
    monkeypatch.setattr(dev, "process_wall", forbidden)
    monkeypatch.setattr(runner, "attached_access", forbidden)
    monkeypatch.setattr(runner.requests, "Session", forbidden)
    execute = dev.execute
    monkeypatch.setattr(
        dev,
        "execute",
        lambda runtime, environment, context: execute(
            runtime, environment, context, clock=lambda: stamp
        ),
    )
    assert dev.main(["execute", "--runtime", str(p), *approve(p)], environment=env) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["reason"] == "RUNTIME_START_NOT_ADMITTED"
    assert result["state"] == "LOCAL_VALIDATION_FAILED_NO_DISPATCH_THIS_INVOCATION"
    assert result["effect"] == "NO_VERTEX_SUBMISSION_THIS_INVOCATION"
    assert result["rpc_submissions"] == result["paid_submissions"] == 0
    assert not list(tmp_path.rglob("operation.json"))


@pytest.mark.parametrize("lifetime", [0, 1619, True, "1799"])
def test_actual_main_short_token_cannot_read_inputs_or_spend_operation(
    monkeypatch, tmp_path, capsys, lifetime
):
    _, p, content, env, reply = inputs(monkeypatch, tmp_path)
    attached = runner.attached_access
    http = wire(monkeypatch, content, reply)
    metadata = Session(
        [
            Response(text=runner.IDENTITY),
            Response(
                {
                    "token_type": "Bearer",
                    "expires_in": lifetime,
                    "access_token": "SYNTHETIC_SECRET_MARKER",
                }
            ),
        ]
    )
    monkeypatch.setattr(runner, "attached_access", lambda: attached(metadata))
    assert dev.main(["execute", "--runtime", str(p), *approve(p)], environment=env) == 1
    raw = capsys.readouterr().out
    result = json.loads(raw)
    assert result["reason"] == "ATTACHED_TOKEN_UNVERIFIED"
    assert result["stage"] == "attached_identity"
    assert result["effect"] == "NO_VERTEX_SUBMISSION_THIS_INVOCATION"
    assert result["rpc_submissions"] == result["paid_submissions"] == 0
    assert len(metadata.calls) == 2 and not http.gets and not http.posts and not http.objects
    assert "SYNTHETIC_SECRET_MARKER" not in raw


@pytest.mark.parametrize(
    "fault,expected_effect,expected_rpcs",
    [
        ("generate", "SUBMISSION_POSSIBLE", 2),
        ("response-write", "RESPONSE_RECEIVED", 2),
        ("comparison", "RESPONSE_RECEIVED", 18),
    ],
)
def test_actual_worker_late_failures_retain_effect_and_stop(
    monkeypatch, tmp_path, capsys, fault, expected_effect, expected_rpcs
):
    r, p, content, env, reply = inputs(monkeypatch, tmp_path)
    http = wire(monkeypatch, content, reply, fault)
    assert dev.main(["execute", "--runtime", str(p), *approve(p)], environment=env) == 1
    raw = capsys.readouterr().out
    result = json.loads(raw)
    assert "SYNTHETIC_SECRET_MARKER" not in raw and result["effect"] == expected_effect
    assert result["rpc_submissions"] == expected_rpcs
    assert len([u for u, _ in http.posts if u.startswith(v.ENDPOINT)]) == expected_rpcs
    assert len([u for u, _ in http.posts if "storage.googleapis.com" in u]) <= 39
    assert result["unknown_submission_possible"] == (fault == "generate")


def test_input_tampering_fails_before_operation_or_provider(monkeypatch, tmp_path, capsys):
    r, p, content, env, reply = inputs(monkeypatch, tmp_path)
    content[r["inputs"][0]["filename"]] += b"bad"
    http = wire(monkeypatch, content, reply)
    assert dev.main(["execute", "--runtime", str(p), *approve(p)], environment=env) == 1
    out = json.loads(capsys.readouterr().out)
    assert out["reason"] == "INPUT_BINDING_INVALID" and http.posts == []


@pytest.mark.parametrize(
    "effect,write_broken",
    [
        ("SUBMISSION_POSSIBLE", False),
        ("RESPONSE_RECEIVED", False),
        ("RESPONSE_RECEIVED", True),
        ("NO_VERTEX_SUBMISSION_THIS_INVOCATION", False),
    ],
)
def test_real_process_deadline_cannot_be_caught_or_retry(effect, write_broken):
    context = {
        "operation_id": "synthetic-only",
        "stage": "attached_identity"
        if effect == "NO_VERTEX_SUBMISSION_THIS_INVOCATION"
        else "generateContent",
        "effect": effect,
        "rpc_submissions": 0 if effect == "NO_VERTEX_SUBMISSION_THIS_INVOCATION" else 2,
        "paid_submissions": 0 if effect == "NO_VERTEX_SUBMISSION_THIS_INVOCATION" else 1,
        "known_response_count": int(effect == "RESPONSE_RECEIVED"),
        "unknown_submission_possible": effect == "SUBMISSION_POSSIBLE",
    }
    code = f"""import os,time
from mfdataindia.enrichment.factsheet_vertex_dev import process_wall
c={context!r}
if {write_broken!r}:
 def bad(*a):raise OSError("SYNTHETIC_SECRET_MARKER")
 os.write=bad
with process_wall(.05,c):
 try:time.sleep(10)
 except BaseException:time.sleep(10)
"""
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=3)
    assert result.returncode == 124
    assert b"SYNTHETIC_SECRET_MARKER" not in result.stderr
    if not write_broken:
        out = json.loads(result.stderr)
        assert out["effect"] == effect and out["reason"] == "PROCESS_DEADLINE"
    else:
        assert not result.stderr


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "identity",
        "generation",
        "size",
        "hold",
        "name",
        "bucket",
        "metadata_bound",
        "metadata_json",
        "metadata_status",
        "media_status",
        "redirect",
        "short",
        "long",
        "hash",
        "timeout",
    ],
)
def test_b_binding_actual_storage_exact_generation_once(fault):
    from types import SimpleNamespace
    from mfdataindia.enrichment import factsheet_targeted_runtime as target

    raw = b'{"synthetic":true}'
    pin = hashlib.sha256(raw).hexdigest()
    name = "amc-reader-vertex/targeted-v1/" + target.OPERATION + "/binding/runtime.json"
    meta = dict(
        bucket=runner.ARCHIVE_BUCKET,
        name=name,
        generation="123",
        size=str(len(raw)),
        temporaryHold=True,
    )
    if fault in {"generation", "size", "name", "bucket"}:
        meta[fault] = "wrong"
    if fault == "hold":
        meta["temporaryHold"] = False

    class R:
        def __init__(self, value, status=200):
            self.raw = SimpleNamespace(read=lambda n, **kw: value[:n])
            self.status_code = status

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

    calls = []

    def get(url, **kw):
        calls.append((url, kw))
        assert kw["params"]["generation"] == "123" and kw["allow_redirects"] is False
        assert kw["timeout"] == (5, 15) and kw["stream"] is True
        assert url.endswith("binding%2Fruntime.json")
        if fault == "timeout":
            raise TimeoutError("secret token")
        if len(calls) == 1:
            value = (
                b"x" * 16385
                if fault == "metadata_bound"
                else b"["
                if fault == "metadata_json"
                else v.canonical(meta)
            )
            return R(value, 403 if fault == "metadata_status" else 200)
        content = (
            b"x"
            if fault == "short"
            else raw + b"!"
            if fault == "long"
            else b"x" * len(raw)
            if fault == "hash"
            else raw
        )
        return R(content, 302 if fault == "redirect" else 403 if fault == "media_status" else 200)

    access = SimpleNamespace(
        email="wrong" if fault == "identity" else runner.IDENTITY, token="synthetic-token"
    )
    storage = dev.Storage.__new__(dev.Storage)
    storage.access = access
    storage.profile = target.PROFILE
    storage.prefix = "amc-reader-vertex/targeted-v1/" + target.OPERATION + "/"
    storage.session = SimpleNamespace(get=get)
    if fault is None:
        assert storage.binding("123", len(raw), pin) == raw
        assert len(calls) == 2
    else:
        with pytest.raises(Exception):
            storage.binding("123", len(raw), pin)
        assert len(calls) <= 2
    with pytest.raises(Exception):
        storage.binding("123", len(raw), pin)
    assert len(calls) <= 2


@pytest.mark.parametrize("bad", ["generation", "size", "pin", "operation", "profile"])
def test_b_binding_bad_pins_no_http(bad):
    from types import SimpleNamespace
    from mfdataindia.enrichment import factsheet_targeted_runtime as target

    storage = dev.Storage.__new__(dev.Storage)
    storage.profile = target.PROFILE
    storage.prefix = "amc-reader-vertex/targeted-v1/" + target.OPERATION + "/"
    storage.access = SimpleNamespace(email=runner.IDENTITY)
    storage.session = SimpleNamespace(get=lambda *a, **k: pytest.fail("HTTP before pins"))
    if bad == "operation":
        storage.prefix = "amc-reader-vertex/targeted-v1/op-amcreader-targeted-20261214a/"
    if bad == "profile":
        storage.profile = "legacy"
    with pytest.raises(Exception):
        storage.binding(
            "0" if bad == "generation" else "123",
            0 if bad == "size" else 2,
            "bad" if bad == "pin" else "a" * 64,
        )
