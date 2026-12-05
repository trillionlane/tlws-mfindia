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

import pytest

from mfdataindia.enrichment import factsheet_vertex as v, factsheet_vertex_dev as dev
from mfdataindia.enrichment import factsheet_vertex_run as runner
from test_factsheet_vertex import prepared, Response, Session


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
        "format": "amc-vertex-dev-runtime-v1",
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
        "window_start": (stamp - timedelta(seconds=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        if complete
        else None,
        "window_end": (stamp + timedelta(seconds=1400)).strftime("%Y-%m-%dT%H:%M:%SZ")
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
    assert "ABSOLUTE_UTC_WINDOW" in result["pending_runtime_bindings"]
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
        r.update(window_start="2020-01-01T00:00:00Z", window_end="2020-01-01T00:29:00Z")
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
        r["window_end"] = (
            dev.parse_time(r["window_start"]) + timedelta(seconds=1800)
        ).strftime("%Y-%m-%dT%H:%M:%SZ")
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
    assert json.loads(out)["rpc_submissions"] == 0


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
    assert 120 < seconds <= 1500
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
    assert result["paid_submissions"] == 9 and result["known_response_count"] == 9
    assert result["state"] == "COMPLETED_CANDIDATES_ONLY" and result["facts_accepted"] is False
    assert result["field_reference_scores"] == {"MATCH": 54}
    assert result["publication"] == "NOT_ATTEMPTED"
    assert dev.main(args, environment=env) == 1
    second = json.loads(capsys.readouterr().out)
    assert second["effect"] == "UNKNOWN_PRIOR_OPERATION"
    assert len([u for u, _ in http.posts if u.startswith(v.ENDPOINT)]) == 18


@pytest.mark.parametrize("remaining", [121, 1400])
def test_observed_token_actual_main_timer_precedes_auth_and_no_replay(
    monkeypatch, tmp_path, capsys, remaining
):
    r, p, content, env, reply = inputs(monkeypatch, tmp_path)
    stamp = dev.parse_time(r["window_start"]) + timedelta(seconds=1)
    r["window_end"] = (stamp + timedelta(seconds=remaining)).strftime("%Y-%m-%dT%H:%M:%SZ")
    p.write_bytes(v.canonical(r))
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
        assert walls == [remaining]  # The hard timer already covers authentication.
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


@pytest.mark.parametrize("remaining", [-1, 0, 120])
def test_near_or_expired_runtime_stops_before_metadata_or_intent(
    monkeypatch, tmp_path, remaining
):
    r, _, _, env, _ = inputs(monkeypatch, tmp_path)
    end = dev.parse_time(r["window_end"])

    def forbidden(*args, **kwargs):
        pytest.fail("No auth, timer, archive or model work after window admission fails")

    monkeypatch.setattr(dev.sys, "platform", "linux")
    monkeypatch.setattr(dev, "process_wall", forbidden)
    monkeypatch.setattr(runner, "attached_access", forbidden)
    monkeypatch.setattr(runner.requests, "Session", forbidden)
    with pytest.raises(runner.Stop, match="RUNTIME_WINDOW_INVALID"):
        dev.execute(r, env, {}, clock=lambda: end - timedelta(seconds=remaining))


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
