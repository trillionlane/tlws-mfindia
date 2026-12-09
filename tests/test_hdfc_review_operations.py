"""Real main boundaries, fake HTTP and real temporary create-only histories."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote

from psycopg.pq import TransactionStatus
import pytest

from mfdataindia.enrichment import factsheet_vertex as v, factsheet_vertex_run as runner
from mfdataindia.enrichment import hdfc_review_dev as dev, hdfc_review_operator as operator
from mfdataindia.enrichment import hdfc_review_store as store, hdfc_review_vertex as profile
from mfdataindia.review.policy import fingerprint
from test_factsheet_vertex import Response
from test_hdfc_review_pilot import fixture_inputs, Transport

OP = "op-hdfc-pro-review-20990101a"


@pytest.fixture(scope="module")
def case():
    manifest, pdf, catalogue, reference, runtime = fixture_inputs()
    from mfdataindia.enrichment.hdfc_directory_candidate import HDFC_OCTOBER_OWNER_TARGET

    manifest["original"]["source_url"] = HDFC_OCTOBER_OWNER_TARGET
    manifest["original"]["archive_uri"] = (
        "gs://"
        + runner.ARCHIVE_BUCKET
        + "/official-monthly-facts/hdfc-flexi-cap/"
        + manifest["original"]["sha256"]
        + ".pdf"
    )
    return profile.prepare_case(manifest, pdf, catalogue, reference, runtime)


def binding(case, root):
    plan = profile.prepare_plan(OP, [case], runtime_identity=profile.IDENTITY)
    content = {
        "PLAN.private.json": v.canonical(plan),
        "PREPARED_CASE.private.json": v.canonical(case),
    }
    runtime = {
        "format": "hdfc-pro-worker-v1",
        "operation_id": OP,
        "runtime": case["runtime"],
        "plan_sha256": plan["plan_sha256"],
        "wrapper_sha256": hashlib.sha256(Path(dev.__file__).read_bytes()).hexdigest(),
        "job_template_sha256": "0" * 64,
        "inputs": [
            {
                "filename": name,
                "generation": "123",
                "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
            for name, raw in content.items()
        ],
    }
    job = {
        "name": "projects/trillionlane-dev/locations/asia-south1/jobs/" + dev.JOB,
        "template": {
            "taskCount": 1,
            "parallelism": 1,
            "template": {
                "maxRetries": 0,
                "timeout": "1500s",
                "serviceAccount": profile.IDENTITY,
                "containers": [
                    {
                        "image": case["runtime"]["image"],
                        "command": ["python"],
                        "resources": {"limits": {"cpu": "1", "memory": "1Gi"}},
                        "args": [],
                        "env": [],
                    }
                ],
            },
        },
    }

    def job_runtime():
        raw = v.canonical(runtime)
        container = job["template"]["template"]["containers"][0]
        container["args"] = [
            "-m",
            "mfdataindia.enrichment.hdfc_review_dev",
            "execute",
            "--approved-runtime-sha256",
            hashlib.sha256(raw).hexdigest(),
        ]
        container["env"] = [
            {"name": key, "value": val}
            for key, val in {
                "DEPLOYMENT_GIT_SHA": runtime["runtime"]["source_commit"],
                "MFDATA_HDFC_IMAGE": runtime["runtime"]["image"],
                "MFDATA_HDFC_RUNTIME_JSON": raw.decode(),
            }.items()
        ]
        return raw

    raw = job_runtime()
    runtime["job_template_sha256"] = fingerprint(dev.job_template(job, runtime, raw))
    raw = job_runtime()
    assert fingerprint(dev.job_template(job, runtime, raw)) == runtime["job_template_sha256"]
    for name, data in content.items():
        (root / name).write_bytes(data)
    path = root / "runtime.json"
    path.write_bytes(raw)
    environment = {
        "CLOUD_RUN_JOB": dev.JOB,
        "CLOUD_RUN_EXECUTION": dev.JOB + "-abcde",
        "CLOUD_RUN_TASK_INDEX": "0",
        "CLOUD_RUN_TASK_COUNT": "1",
        "CLOUD_RUN_TASK_ATTEMPT": "0",
        **{e["name"]: e["value"] for e in job["template"]["template"]["containers"][0]["env"]},
    }
    return runtime, path, job, content, environment


class HTTP:
    def __init__(self, job, content, case, fault=None):
        self.job, self.content, self.fault = job, content, fault
        self.transport, self.objects, self.posts, self.gets = Transport(case), {}, [], []

    def mount(self, *args):
        pass

    def get(self, url, **kwargs):
        self.gets.append((url, kwargs))
        assert kwargs["allow_redirects"] is False
        if "run.googleapis.com" in url:
            return Response(self.job)
        if kwargs.get("params", {}).get("generation") == "1":
            response = Response()
            response.content = fixture_inputs()[1]
            return response
        assert kwargs["params"] == {"alt": "media", "generation": "123"}
        name = unquote(url.rsplit("/", 1)[1]).rsplit("/", 1)[1]
        return Response(text=self.content[name].decode())

    def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        assert kwargs["allow_redirects"] is False
        if "storage.googleapis.com" in url:
            name = kwargs["params"]["name"]
            assert kwargs["params"]["ifGenerationMatch"] == "0"
            assert name.startswith(dev.ROOT + OP + "/ledger/")
            if name in self.objects:
                return Response(status=412)
            self.objects[name] = kwargs["data"]
            if self.fault == "persist-response" and name.endswith("generatecontent-response.json"):
                raise TimeoutError("SYNTHETIC_SECRET_MARKER")
            return Response(
                {
                    "bucket": runner.ARCHIVE_BUCKET,
                    "name": name,
                    "size": str(len(kwargs["data"])),
                    "generation": "987",
                }
            )
        assert url.startswith(profile.ENDPOINT + ":")
        method = url.rsplit(":", 1)[1]
        if self.fault == "generate" and method == "generateContent":
            self.transport.calls.append(method)
            raise TimeoutError("SYNTHETIC_SECRET_MARKER")
        return Response(self.transport.call(method, json.loads(kwargs["data"])))


@contextmanager
def wall(seconds, context):
    assert seconds == 1500
    yield


def wire(monkeypatch, http):
    monkeypatch.setattr(dev.shared, "process_wall", wall)
    monkeypatch.setattr(dev.sys, "platform", "linux")
    monkeypatch.setattr(runner.requests, "Session", lambda: http)
    monkeypatch.setattr(
        runner, "attached_access", lambda: runner.Access(profile.IDENTITY, "synthetic-token")
    )


def args(path):
    return [
        "execute",
        "--runtime",
        str(path),
        "--approved-runtime-sha256",
        hashlib.sha256(path.read_bytes()).hexdigest(),
    ]


def test_real_preflight_environ_is_zero_call(case, tmp_path, monkeypatch, capsys):
    _, path, _, _, environment = binding(case, tmp_path)
    monkeypatch.setattr(runner, "attached_access", lambda: pytest.fail("must not authenticate"))
    monkeypatch.setattr(runner.requests, "Session", lambda: pytest.fail("must not construct HTTP"))
    monkeypatch.setenv("MFDATA_HDFC_RUNTIME_JSON", environment["MFDATA_HDFC_RUNTIME_JSON"])
    assert dev.main(["preflight", "--local-plan-dir", str(tmp_path)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["state"] == "LOCAL_PREFLIGHT_VALID_REMOTE_UNVERIFIED"
    assert result["paid_execution_authorized"] is False and result["remote_writes"] == 0
    assert os.environ.__class__.__name__ == "_Environ"
    assert not list(tmp_path.rglob("operation.json"))


@pytest.mark.parametrize("fault", [None, "generate", "persist-response"])
def test_worker_one_batch_reentry_and_strongest_effect(case, tmp_path, monkeypatch, capsys, fault):
    _, path, job, content, env = binding(case, tmp_path)
    http = HTTP(job, content, case, fault)
    wire(monkeypatch, http)
    assert dev.main(args(path), environment=env) == int(fault is not None)
    first = json.loads(capsys.readouterr().out)
    assert first["paid_submissions"] == 1 and first["rpc_submissions"] == 2
    assert first["effect"] == (
        "SUBMISSION_POSSIBLE" if fault == "generate" else "RESPONSE_RECEIVED"
    )
    assert first["unknown_submission_possible"] == (fault == "generate")
    assert len(http.objects) <= 7
    assert not any(name.endswith("comparison.json") for name in http.objects)
    assert http.transport.calls == ["countTokens", "generateContent"]
    assert dev.main(args(path), environment=env) == 1
    second = json.loads(capsys.readouterr().out)
    assert second["effect"] == "UNKNOWN_PRIOR_OPERATION"
    assert http.transport.calls == ["countTokens", "generateContent"]
    assert "SYNTHETIC_SECRET_MARKER" not in json.dumps([first, second])


@pytest.mark.parametrize(
    "fault",
    [
        "job",
        "image",
        "identity",
        "timeout",
        "retry",
        "parallel",
        "secret",
        "config",
        "command",
        "input",
        "source",
        "approval",
        "operation",
        "window",
    ],
)
def test_drift_fails_before_model_or_reservation(case, tmp_path, monkeypatch, capsys, fault):
    runtime, path, job, content, env = binding(case, tmp_path)
    task = job["template"]["template"]
    if fault == "job":
        env["CLOUD_RUN_JOB"] = "tlws-mf-amc-reader-s2-dev-c"
    if fault == "image":
        task["containers"][0]["image"] = "wrong"
    if fault == "identity":
        task["serviceAccount"] = "wrong"
    if fault == "timeout":
        task["timeout"] = "1600s"
    if fault == "retry":
        task["maxRetries"] = 1
    if fault == "parallel":
        job["template"]["parallelism"] = 2
    if fault == "secret":
        env["MFDATAINDIA_DSN"] = "SYNTHETIC_SECRET_MARKER"
    if fault == "config":
        task["containers"][0]["resources"]["limits"]["memory"] = "2Gi"
    if fault == "command":
        task["containers"][0]["args"][-1] = "a" * 64
    if fault == "input":
        content["PREPARED_CASE.private.json"] += b" "
    if fault == "source":
        env["DEPLOYMENT_GIT_SHA"] = "a" * 40
    if fault == "operation":
        runtime["operation_id"] = "op-amcreader-s2-20261206c"
    if fault == "window":
        runtime["runtime"] = {
            **runtime["runtime"],
            "start_window_start": "2020-01-01T00:00:00Z",
            "start_window_end": "2020-01-01T01:00:00Z",
        }
    path.write_bytes(v.canonical(runtime))
    http = HTTP(job, content, case)
    wire(monkeypatch, http)
    command = args(path)
    if fault == "approval":
        command[-1] = "a" * 64
    assert dev.main(command, environment=env) == 1
    result = json.loads(capsys.readouterr().out)
    assert not http.posts and not http.transport.calls
    assert result["paid_submissions"] == 0 and "SYNTHETIC_SECRET_MARKER" not in json.dumps(result)


def retained(case, root):
    plan = profile.prepare_plan(OP, [case], runtime_identity=profile.IDENTITY)
    ledger_root = root / "model-ledger"
    result = runner.execute_reviewed(
        plan,
        [case],
        approved_plan_sha256=plan["plan_sha256"],
        transport=Transport(case),
        ledger=runner.FileLedger(ledger_root),
        profile=profile.PROFILE,
    )
    assert result["state"] == "COMPLETED_CANDIDATES_ONLY"
    docs = {
        "PLAN.private.json": v.canonical(plan),
        "PREPARED_CASE.private.json": v.canonical(case),
        **{
            name: (ledger_root / object_name.rsplit("/", 1)[1]).read_bytes()
            for name, object_name in operator.FILES.items()
            if object_name.startswith("ledger/")
        },
    }
    manifest = {
        "format": "hdfc-retained-stage-inputs-v1",
        "operation_id": OP,
        "adapter_sha256": hashlib.sha256(Path(operator.__file__).read_bytes()).hexdigest(),
        "inputs": [
            {
                "filename": name,
                "object": dev.ROOT + OP + "/" + operator.FILES[name],
                "generation": "123",
                "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
            for name, raw in docs.items()
        ],
    }
    for name, raw in docs.items():
        (root / name).write_bytes(raw)
    path = root / "bundle.json"
    path.write_bytes(v.canonical(manifest))
    return path


def operator_args(path, history, mode="stage"):
    return [
        mode,
        "--bundle",
        str(path),
        "--approved-bundle-sha256",
        hashlib.sha256(path.read_bytes()).hexdigest(),
        "--history",
        str(history),
    ]


def test_retained_bundle_validation_and_no_provider_or_db(case, tmp_path, monkeypatch, capsys):
    path = retained(case, tmp_path)
    monkeypatch.setattr(
        runner.requests, "Session", lambda: pytest.fail("no provider/archive transport")
    )
    import psycopg

    monkeypatch.setattr(psycopg, "connect", lambda *a, **k: pytest.fail("no DB"))
    assert operator.main(operator_args(path, tmp_path, "validate")) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["database_connections"] == 0
    assert not (tmp_path / "stage-intent.json").exists()


@pytest.mark.parametrize(
    "fault",
    [
        "input",
        "generation",
        "usage",
        "commit",
        "readback",
        "rollback",
        "cleanup",
        "receipt",
        "report",
        None,
    ],
)
def test_operator_actual_main_atomic_effects_no_replay(case, tmp_path, monkeypatch, capsys, fault):
    import psycopg

    path = retained(case, tmp_path)
    history = tmp_path / "stage-history"
    history.mkdir(mode=0o700)
    if fault == "input":
        (tmp_path / "generation.private.json").write_bytes(b"SYNTHETIC_SECRET_MARKER")
    if fault in {"generation", "usage"}:
        manifest = json.loads(path.read_bytes())
        if fault == "generation":
            manifest["inputs"][0]["generation"] = "0"
        else:
            p = tmp_path / "completed.private.json"
            obj = json.loads(p.read_bytes())
            obj["model_usage"]["prompt_tokens"] += 1
            data = v.canonical(obj)
            p.write_bytes(data)
            row = next(r for r in manifest["inputs"] if r["filename"] == p.name)
            row.update(bytes=len(data), sha256=hashlib.sha256(data).hexdigest())
        path.write_bytes(v.canonical(manifest))
    calls = []

    class Connection:
        autocommit = True
        info = SimpleNamespace(transaction_status=TransactionStatus.IDLE)

        def execute(self, sql):
            calls.append(sql)
            if (sql == "COMMIT" and fault == "commit") or (
                sql == "ROLLBACK" and fault == "rollback"
            ):
                raise OSError("SYNTHETIC_SECRET_MARKER")

        def close(self):
            calls.append("CLOSE")
            if fault == "cleanup":
                raise OSError("SYNTHETIC_SECRET_MARKER")

    def connect(*a, **k):
        calls.append("CONNECT")
        return Connection()

    def append(conn, source, document):
        if fault in {"readback", "rollback"}:
            raise ValueError("SYNTHETIC_SECRET_MARKER")
        return {
            "source_id": fingerprint(source),
            "batch_id": fingerprint(document),
            "inserted_source": True,
            "inserted_batch": True,
        }

    monkeypatch.setattr(psycopg, "connect", connect)
    monkeypatch.setattr(store, "verify_writer", lambda conn: calls.append("VERIFY_WRITER"))
    monkeypatch.setattr(store, "_append_and_readback", append)
    monkeypatch.setattr(
        runner.requests, "Session", lambda: pytest.fail("no model call in operator")
    )
    original = runner.FileLedger.create

    def create(self, name, value):
        if fault == "receipt" and name == "staging-receipt.json":
            raise OSError("SYNTHETIC_SECRET_MARKER")
        return original(self, name, value)

    monkeypatch.setattr(runner.FileLedger, "create", create)
    if fault == "report":
        monkeypatch.setattr(
            operator,
            "create_report",
            lambda *a: (_ for _ in ()).throw(OSError("SYNTHETIC_SECRET_MARKER")),
        )
    code = operator.main(
        operator_args(path, history),
        environment={
            "MFDATA_HDFC_STAGE_DSN": "host=/cloudsql/trillionlane-dev:asia-south1:tlws-mf-data-dev dbname=mfdataindia user=mfdata_verified_generator password=synthetic"
        },
    )
    result = json.loads(capsys.readouterr().out)
    if fault in {"input", "generation", "usage"}:
        assert not calls and not (history / "stage-intent.json").exists() and code == 1
    else:
        expected = {
            "commit": "UNKNOWN",
            "readback": "ROLLBACK_CONFIRMED",
            "rollback": "UNKNOWN",
        }.get(fault, "COMMITTED_DRAFT_VERIFIED")
        assert result["effect"] == expected
        assert calls.count("COMMIT") <= 1 and calls.count("ROLLBACK") <= 1
        if fault == "commit":
            assert "ROLLBACK" not in calls
        assert code == int(fault not in {None, "cleanup"})
        before = list(calls)
        assert (
            operator.main(
                operator_args(path, history),
                environment={
                    "MFDATA_HDFC_STAGE_DSN": "host=/cloudsql/trillionlane-dev:asia-south1:tlws-mf-data-dev dbname=mfdataindia user=mfdata_verified_generator password=synthetic"
                },
            )
            == 1
        )
        capsys.readouterr()
        assert calls == before
    assert "SYNTHETIC_SECRET_MARKER" not in json.dumps(result)


@pytest.mark.parametrize("fault", ["identity", "short-token"])
def test_actual_metadata_admission_precedes_inputs_and_reservation(
    case, tmp_path, monkeypatch, capsys, fault
):
    _, path, job, content, environment = binding(case, tmp_path)
    http = HTTP(job, content, case)
    get = http.get
    order = []

    def metadata(url, **kwargs):
        order.append(url)
        if url.endswith("/email"):
            return Response(
                text="wrong@example.invalid" if fault == "identity" else profile.IDENTITY
            )
        if url.endswith("/token"):
            return Response(
                {
                    "token_type": "Bearer",
                    "expires_in": 1500,
                    "access_token": "SYNTHETIC_SECRET_MARKER",
                }
            )
        return get(url, **kwargs)

    http.get = metadata
    monkeypatch.setattr(runner.requests, "Session", lambda: http)
    monkeypatch.setattr(dev.sys, "platform", "linux")

    @contextmanager
    def ordered_wall(seconds, context):
        order.append("HARD_TIMER_ARMED")
        yield

    monkeypatch.setattr(dev.shared, "process_wall", ordered_wall)
    assert dev.main(args(path), environment=environment) == 1
    result = json.loads(capsys.readouterr().out)
    assert order[0] == "HARD_TIMER_ARMED" and not http.posts and not http.gets
    assert len(order) == (2 if fault == "identity" else 3)
    assert result["effect"] == "NO_VERTEX_SUBMISSION_THIS_INVOCATION"
    assert "SYNTHETIC_SECRET_MARKER" not in json.dumps(result)


def test_report_missing_batch_retains_known_commit_and_zero_connections(
    tmp_path, monkeypatch, capsys
):
    tmp_path.chmod(0o700)
    (tmp_path / "staging-receipt.json").write_bytes(
        v.canonical({"effect": "COMMITTED_DRAFT_VERIFIED"})
    )
    import psycopg

    monkeypatch.setattr(psycopg, "connect", lambda *a, **k: pytest.fail("report cannot connect"))
    monkeypatch.setattr(
        runner.requests, "Session", lambda: pytest.fail("report cannot call providers")
    )
    assert operator.main(["report", "--history", str(tmp_path)]) == 1
    result = json.loads(capsys.readouterr().out)
    assert (
        result["effect"] == "COMMITTED_DRAFT_VERIFIED"
        and result["state"] == "STAGED_REPORT_PENDING"
    )
