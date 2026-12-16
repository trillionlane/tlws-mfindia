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
    job = "tlws-mf-amc-reader-targeted-dev-b"
    b = dict(
        plan_sha256="2" * 64,
        operation_id="op-amcreader-targeted-20261216b",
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
    "stage", ["success", "storage", "plan", "ambiguous", "duplicate", "malformed", "cleanup"]
)
def test_worker_offline(prepared, monkeypatch, stage):
    b, env, ids = prepared
    raw, pin = freeze(b)
    calls = []
    walls = []
    plan = {"plan_sha256": b["plan_sha256"], "cases": [{"id": i} for i in ids]}
    monkeypatch.setattr(w.dev, "now", lambda: NOW)
    monkeypatch.setattr(w, "sys", SimpleNamespace(platform="linux", version_info=(3, 12)))
    monkeypatch.setattr(
        w, "version", {"pypdf": "6.21.4", "pydantic": "2.13.5", "requests": "2.34.2"}.get
    )
    monkeypatch.setattr(
        w.dev, "process_wall", lambda seconds, context: walls.append(seconds) or nullcontext()
    )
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
        if stage == "cleanup":
            raise ValueError("redacted cleanup failure")

    fake = SimpleNamespace(
        inputs=inputs, binding=lambda *a: raw, session=SimpleNamespace(close=close)
    )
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
            "comparison_persisted": stage in {"success", "cleanup"},
        }

    monkeypatch.setattr(w.target, "execute", runtime)
    assert w.bootstrap("123", len(raw), pin, env)["state"] == (
        "COMPARISON_RETAINED" if stage == "success" else "WORKER_STOP_INSPECT_ONLY"
    )
    assert calls.count("execute") == int(stage in {"success", "ambiguous", "duplicate", "cleanup"})
    assert calls.count("close") == 1 + int(
        stage in {"success", "ambiguous", "duplicate", "cleanup"}
    )
    assert walls == [1500]


def test_old_file_cli_rejected(tmp_path):
    cmd = [sys.executable, "-m", w.__name__, "--binding", str(tmp_path / "never-read")]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
    assert result.returncode == 2
    assert not result.stdout


@pytest.mark.parametrize(
    "fault", [None, "identity", "metadata", "media", "cleanup", "pins", "old_job"]
)
def test_actual_bootstrap_order_wall_and_cleanup(prepared, monkeypatch, capsys, fault):
    b, env, _ = prepared
    raw, pin = freeze(b)
    calls = []
    if fault == "old_job":
        env["CLOUD_RUN_JOB"] = "tlws-mf-amc-reader-targeted-dev-a"
    if fault == "pins":
        pin = "INVALID"
    monkeypatch.setattr(w.os, "environ", env)

    class Wall:
        def __enter__(self):
            calls.append("wall")

        def __exit__(self, *args):
            calls.append("wall_closed")

    monkeypatch.setattr(w.dev, "process_wall", lambda *a: Wall())

    def auth():
        calls.append("auth")
        return SimpleNamespace(email="wrong" if fault == "identity" else w.runner.IDENTITY)

    monkeypatch.setattr(w.runner, "attached_access", auth)

    def fetch(generation, size, expected):
        calls.append("binding")
        assert (generation, size, expected) == ("123", len(raw), pin)
        if fault in {"metadata", "media"}:
            raise ValueError("TOKEN secret DSN raw error")
        return raw

    def close():
        calls.append("close")
        if fault == "cleanup":
            raise ValueError("private path")

    fake = SimpleNamespace(binding=fetch, session=SimpleNamespace(close=close))
    monkeypatch.setattr(w.dev, "Storage", lambda *a, **k: fake)

    def execute(body, environment, **kw):
        calls.append("execute")
        assert body == raw and kw["storage"] is fake
        return {"state": "COMPARISON_RETAINED"}

    monkeypatch.setattr(w, "execute", execute)
    code = w.main(
        [
            "--binding-generation",
            "123",
            "--binding-size",
            str(len(raw)),
            "--approved-binding-sha256",
            pin,
        ]
    )
    out = capsys.readouterr()
    assert (
        not out.err
        and "secret" not in out.out
        and "TOKEN" not in out.out
        and "private path" not in out.out
    )
    assert code == (0 if fault is None else 1)
    assert calls.count("wall") == (0 if fault in {"pins", "old_job"} else 1)
    assert calls.count("binding") <= 1
    assert calls.count("close") == (0 if fault in {"pins", "old_job", "identity"} else 1)
    if fault in {"pins", "old_job"}:
        assert "auth" not in calls
    if fault in {"pins", "old_job", "identity", "metadata", "media"}:
        assert "execute" not in calls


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


@pytest.mark.parametrize(
    "old", ["op-amcreader-targeted-20261214a", "op-amcreader-targeted-20980101a"]
)
def test_old_operation_cannot_rearm_even_with_matching_hash(prepared, old):
    b, env, _ = prepared
    b["operation_id"] = old
    raw, pin = freeze(b)
    with pytest.raises(ValueError):
        w.validate_binding(raw, pin, env, NOW)


@pytest.mark.parametrize(
    "generation,size,pin",
    [("0", 2, "a" * 64), ("1", 0, "a" * 64), ("1", 32769, "a" * 64), ("1", 2, "bad")],
)
def test_invalid_independent_bootstrap_pins_stop_before_auth(
    prepared, monkeypatch, generation, size, pin
):
    _, env, _ = prepared
    monkeypatch.setattr(w.runner, "attached_access", lambda: pytest.fail("auth before pins"))
    assert w.bootstrap(generation, size, pin, env)["state"] == "WORKER_PREFLIGHT_REJECTED"


@pytest.mark.parametrize(
    "argv",
    [
        ["--binding-size", "TOKEN_secret_URL_password"],
        ["--unknown-token", "private-path"],
        ["--binding", "/secret/private"],
    ],
)
def test_invalid_cli_never_echoes_arbitrary_argument(argv, capsys):
    with pytest.raises(SystemExit) as stopped:
        w.main(argv)
    assert stopped.value.code == 2
    captured = capsys.readouterr()
    assert captured.err == '{"state":"WORKER_CLI_REJECTED"}\n' and not captured.out
