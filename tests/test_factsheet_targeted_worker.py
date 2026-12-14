import json
import subprocess
import sys
from contextlib import nullcontext
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from mfdataindia.enrichment import factsheet_targeted_worker as w

NOW = datetime(2098, 1, 1, 0, 5, tzinfo=timezone.utc)


@pytest.fixture
def prepared():
    image = w.dev.IMAGE_REPOSITORY + "@sha256:" + "1" * 64
    job = "tlws-mf-amc-reader-targeted-dev-a"
    b = dict(
        plan_sha256="2" * 64,
        operation_id="op-amcreader-targeted-20980101a",
        source_commit="3" * 40,
        wrapper_sha256=w._sha(w.Path(w.__file__).read_bytes()),
        image=image,
        job=job,
        job_uid="uid",
        job_etag="etag",
        start_window_start="2098-01-01T00:00:00Z",
        start_window_end="2098-01-01T00:15:00Z",
        spend_decision_sha256="4" * 64,
        preflight_sha256="5" * 64,
        project="trillionlane-dev",
        region="asia-south1",
        model=w.target.MODEL,
        identity=w.runner.IDENTITY,
        task_count=1,
        parallelism=1,
        retries=0,
        timeout_seconds=1500,
        prefix_unused=True,
    )
    ids = ["q-" + f"{i:064x}" for i in range(10)]
    b["inputs"] = [
        dict(filename=name, generation="10", bytes=10, sha256="6" * 64)
        for name in [w.PLAN, *(i + ".private.json" for i in ids)]
    ]
    env = dict(
        CLOUD_RUN_JOB=job,
        CLOUD_RUN_EXECUTION=job + "-abcde",
        CLOUD_RUN_TASK_INDEX="0",
        CLOUD_RUN_TASK_ATTEMPT="0",
        CLOUD_RUN_TASK_COUNT="1",
        DEPLOYMENT_GIT_SHA=b["source_commit"],
        MFDATA_VERTEX_IMAGE=image,
    )
    return b, env, ids


def freeze(binding):
    raw = w.dev.v.canonical(binding)
    return raw, w._sha(raw)


@pytest.mark.parametrize(
    "key,value",
    [
        ("prefix_unused", False),
        ("identity", "wrong"),
        ("image", "latest"),
        ("job", "other"),
        ("execution", "wrong"),
        ("start_window_end", "2098-01-01T00:05:00Z"),
        ("retries", 1),
        ("plan_sha256", "wrong"),
        ("wrapper_sha256", "0" * 64),
    ],
)
def test_bad_binding(prepared, key, value):
    b, env, _ = prepared
    raw, pin = freeze({**b, key: value})
    with pytest.raises(ValueError):
        w.validate_binding(raw, pin, env, NOW)


def test_wrong_generation_and_missing_approval(prepared, monkeypatch):
    b, env, _ = prepared
    monkeypatch.setattr(w.runner, "attached_access", lambda: pytest.fail("unexpected auth"))
    raw, _ = freeze(b)
    assert w.execute(raw, env)["state"] == "WORKER_PREFLIGHT_REJECTED"
    b["inputs"][0]["generation"] = "0"
    raw, pin = freeze(b)
    with pytest.raises(ValueError):
        w.validate_binding(raw, pin, env, NOW)


@pytest.mark.parametrize(
    "stage", ["success", "storage", "plan", "ambiguous", "duplicate", "malformed"]
)
def test_worker_offline(prepared, monkeypatch, stage):
    b, env, ids = prepared
    raw, pin = freeze(b)
    calls = []
    plan = {"plan_sha256": b["plan_sha256"], "cases": [{"id": i} for i in ids]}
    monkeypatch.setattr(w.dev, "now", lambda: NOW)
    monkeypatch.setattr(w, "sys", SimpleNamespace(platform="linux", version_info=(3, 12)))
    monkeypatch.setattr(
        w, "version", {"pypdf": "6.21.4", "pydantic": "2.13.5", "requests": "2.34.2"}.get
    )
    monkeypatch.setattr(w.dev, "process_wall", lambda seconds, context: nullcontext())
    monkeypatch.setattr(
        w.runner, "attached_access", lambda: SimpleNamespace(email=w.runner.IDENTITY)
    )

    def inputs(_):
        if stage == "storage":
            raise ValueError("uncertain")
        return {
            w.PLAN: w.dev.v.canonical(plan) if stage != "malformed" else b"[",
            **{i + ".private.json": w.dev.v.canonical({"id": i}) for i in ids},
        }

    def close():
        calls.append("close")
        raise ValueError("cleanup trouble")

    fake = SimpleNamespace(inputs=inputs, session=SimpleNamespace(close=close))
    monkeypatch.setattr(w.dev, "Storage", lambda *a, **k: fake)
    monkeypatch.setattr(w.runner, "VertexHTTP", lambda *a, **k: fake)
    monkeypatch.setattr(w.runner, "GCSLedger", lambda *a, **k: object())
    monkeypatch.setattr(w.target, "prepare_plan", lambda *a, **k: {} if stage == "plan" else plan)

    def runtime(*args, **kwargs):
        calls.append("execute")
        assert kwargs["approved_plan_sha256"] == b["plan_sha256"]
        assert kwargs["execution"] == env["CLOUD_RUN_EXECUTION"]
        return {
            "state": {
                "duplicate": "RESERVATION_UNCONFIRMED",
                "ambiguous": "SUBMISSION_UNKNOWN_STOP",
            }.get(stage, "COMPLETED_CANDIDATES_ONLY"),
            "comparison_persisted": stage == "success",
        }

    monkeypatch.setattr(w.target, "execute", runtime)
    assert w.execute(raw, env, approved_binding_sha256=pin)["state"] == (
        "COMPARISON_RETAINED" if stage == "success" else "WORKER_STOP_INSPECT_ONLY"
    )
    assert calls.count("execute") == int(stage in {"success", "ambiguous", "duplicate"})
    assert calls.count("close") >= 1


def test_module_cli_unarmed_and_wrong_pin(tmp_path):
    p = tmp_path / "private.binding.json"
    p.write_bytes(b"{}")
    cmd = [sys.executable, "-m", w.__name__, "--binding", str(p)]
    missing = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    assert missing.returncode == 2
    assert "--approved-binding-sha256" in missing.stderr
    wrong = subprocess.run(
        [*cmd, "--approved-binding-sha256", "0" * 64],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert wrong.returncode == 1
    assert json.loads(wrong.stdout) == {"state": "WORKER_PREFLIGHT_REJECTED"}
    assert not wrong.stderr


def test_cli_passes_external_pin_and_cleans_output(prepared, tmp_path, monkeypatch, capsys):
    b, _, _ = prepared
    raw, pin = freeze(b)
    p = tmp_path / "private.binding.json"
    p.write_bytes(raw)

    def fake_execute(body, environment, *, approved_binding_sha256):
        assert body == raw and approved_binding_sha256 == pin
        return {"state": "COMPARISON_RETAINED"}

    monkeypatch.setattr(w, "execute", fake_execute)
    assert w.main(["--binding", str(p), "--approved-binding-sha256", pin]) == 0
    assert json.loads(capsys.readouterr().out) == {"state": "COMPARISON_RETAINED"}


def test_other_job_cannot_be_authorized_by_consistent_environment(prepared):
    b, env, _ = prepared
    b["job"] = env["CLOUD_RUN_JOB"] = "tlws-mf-targeted-other"
    env["CLOUD_RUN_EXECUTION"] = b["job"] + "-abcde"
    raw, pin = freeze(b)
    with pytest.raises(ValueError):
        w.validate_binding(raw, pin, env, NOW)


@pytest.mark.parametrize("execution", [None, "other-abcde", w.JOB + "-ABC12", w.JOB + "-abcd/"])
def test_worker_rejects_missing_or_malformed_injected_execution(prepared, execution):
    b, env, _ = prepared
    if execution is None:
        env.pop("CLOUD_RUN_EXECUTION")
    else:
        env["CLOUD_RUN_EXECUTION"] = execution
    raw, pin = freeze(b)
    with pytest.raises(ValueError):
        w.validate_binding(raw, pin, env, NOW)
