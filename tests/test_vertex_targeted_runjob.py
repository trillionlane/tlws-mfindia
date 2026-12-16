import hashlib
import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import operate_vertex_targeted_dev as operator  # noqa: E402


def freeze(value):
    raw = json.dumps(value).encode()
    return raw, hashlib.sha256(raw).hexdigest()


@pytest.fixture
def case():
    job = operator.inspector.JOB
    fields = {
        "operation_id": "op-amcreader-targeted-20261216b",
        "job_uid": "uid",
        "job_etag": "etag",
        "image": "example@sha256:" + "a" * 64,
        "binding_generation": "123",
        "binding_size": "100",
    }
    raw, pin = freeze(dict(fields, job=job.rsplit("/", 1)[1], identity=operator.inspector.SA))
    args = (
        raw,
        pin,
        *freeze(
            dict(fields, job=job, binding_sha256=pin, format="vertex-targeted-runjob-ready-v1")
        ),
    )
    actions = Mock()
    actions.ledger.reserve_once.return_value = True
    actions.cloud.run_once.return_value = {
        "execution": job + "/executions/" + job.rsplit("/", 1)[1] + "-abcde"
    }
    return args, actions


def invoke(args, actions):
    return operator.launch(
        *args, authority=actions.authority, cloud=actions.cloud, ledger=actions.ledger
    )


def test_one_launch_with_fixed_override_and_order(case):
    args, actions = case
    assert invoke(args, actions) == "EXECUTION_OBSERVED"
    assert [entry[0] for entry in actions.mock_calls] == [
        "authority.verify_protected_deploy",
        "cloud.verify_ready",
        "ledger.reserve_once",
        "cloud.run_once",
        "cloud.verify_execution",
        "ledger.record_once",
    ]
    job, body = actions.cloud.run_once.call_args.args
    assert job == operator.inspector.JOB
    assert body == {
        "etag": "etag",
        "overrides": {
            "containerOverrides": [
                {
                    "args": [
                        "--binding-generation",
                        "123",
                        "--binding-size",
                        "100",
                        "--approved-binding-sha256",
                        args[1],
                    ]
                }
            ]
        },
    }


@pytest.mark.parametrize("stage", ["authority", "ready", "collision", "reservation_unknown"])
def test_failed_preflight_or_reservation_has_zero_launches(case, stage):
    args, actions = case
    if stage == "authority":
        actions.authority.verify_protected_deploy.side_effect = ValueError()
    elif stage == "ready":
        actions.cloud.verify_ready.side_effect = ValueError()
    elif stage == "collision":
        actions.ledger.reserve_once.return_value = False
    else:
        actions.ledger.reserve_once.side_effect = TimeoutError()
    if stage in {"authority", "ready"}:
        with pytest.raises(ValueError):
            invoke(args, actions)
        actions.ledger.reserve_once.assert_not_called()
    else:
        assert invoke(args, actions) == "RESERVATION_UNCONFIRMED"
    actions.cloud.run_once.assert_not_called()


@pytest.mark.parametrize("stage", ["invoke", "execution", "readback", "receipt"])
def test_spent_outcome_never_reissues(case, stage):
    args, actions = case
    if stage == "invoke":
        actions.cloud.run_once.side_effect = TimeoutError()
    elif stage == "execution":
        actions.cloud.run_once.return_value = {"execution": "wrong"}
    elif stage == "readback":
        actions.cloud.verify_execution.side_effect = ValueError()
    else:
        actions.ledger.record_once.side_effect = TimeoutError()
    assert invoke(args, actions) == "INVOCATION_UNKNOWN_INSPECT_ONLY"
    actions.ledger.reserve_once.return_value = False
    assert invoke(args, actions) == "RESERVATION_UNCONFIRMED"
    actions.cloud.run_once.assert_called_once()


def test_binding_drift_precedes_every_effect(case):
    args, actions = case
    with pytest.raises(ValueError):
        invoke((args[0] + b" ", *args[1:]), actions)
    assert not actions.mock_calls


@pytest.mark.parametrize(
    "failure",
    [
        None,
        "reservation_denied",
        "reservation_unknown",
        "binding_hold",
        "wrong_etag",
        "paged_roster",
        "invoke_unknown",
        "operation_unknown",
        "wrong_execution",
        "terminal_missing",
        "terminal_failed",
        "terminal_malformed",
        "terminal_wrong_type",
    ],
)
def test_cli_dispatch_and_inspect_use_concrete_adapters(monkeypatch, capsys, failure, tmp_path):
    monkeypatch.chdir(tmp_path)
    import types
    from datetime import datetime, timedelta, timezone

    start = datetime.now(timezone.utc) - timedelta(minutes=1)
    end = start + timedelta(minutes=5)
    from urllib.parse import unquote

    job = operator.inspector.JOB
    execution = job + "/executions/" + job.rsplit("/", 1)[1] + "-abcde"
    operation = job.split("/jobs/")[0] + "/operations/operation-1"
    operation_id = "op-amcreader-targeted-20261216b"
    binding_key = f"amc-reader-vertex/targeted-v1/{operation_id}/binding/runtime.json"
    proof, image, child = image_chain()
    inputs = [
        {"filename": name, "generation": "2", "bytes": 20}
        for name in operator.inspector.INPUT_NAMES
    ]
    binding = operator.canonical(
        {
            "job": job.rsplit("/", 1)[1],
            "job_uid": "uid",
            "job_etag": "etag",
            "identity": operator.inspector.SA,
            "image": image,
            "source_commit": "b" * 40,
            "operation_id": operation_id,
            "timeout_seconds": 1500,
            "inputs": inputs,
            "start_window_start": start.isoformat(),
            "start_window_end": end.isoformat(),
        }
    )
    digest = hashlib.sha256(binding).hexdigest()
    task = {
        "serviceAccount": operator.inspector.SA,
        "timeout": "1500s",
        "maxRetries": 0,
        "executionEnvironment": "EXECUTION_ENVIRONMENT_GEN2",
        "containers": [
            {
                "image": image,
                "args": ["--help"],
                "command": ["python", "-m", "mfdataindia.enrichment.factsheet_targeted_worker"],
                "env": [
                    {"name": "DEPLOYMENT_GIT_SHA", "value": "b" * 40},
                    {"name": "MFDATA_VERTEX_IMAGE", "value": image},
                ],
                "resources": {"limits": {"cpu": "1", "memory": "1Gi"}},
            }
        ],
    }
    template = {"taskCount": 1, "parallelism": 1, "template": task}
    ready = operator.canonical(
        {
            "format": "vertex-targeted-runjob-ready-v1",
            "source": "a" * 40,
            "runtime_source_commit": "b" * 40,
            "image_chain": proof,
            "provider": "p",
            "job": job,
            "worker_sa": operator.inspector.SA,
            "job_uid": "uid",
            "job_etag": "etag",
            "image": image,
            "source_commit": "b" * 40,
            "operation_id": operation_id,
            "write_keys": [operator.RESERVATION, operator.RECEIPT],
            "max_writes": 2,
            "binding_sha256": digest,
            "binding_generation": "1",
            "binding_crc32c": "crc",
            "binding_size": str(len(binding)),
            "template_sha256": hashlib.sha256(operator.canonical(template)).hexdigest(),
        }
    )
    for name, value in {
        "TARGETED_RUNJOB_READY": ready.decode(),
        "APPROVED_TARGETED_RUNJOB_READY_SHA256": hashlib.sha256(ready).hexdigest(),
        "GITHUB_REPOSITORY": "trillionlane/tlws-mfindia",
        "GITHUB_REPOSITORY_ID": "1403671867",
        "GITHUB_WORKFLOW_REF": operator.WORKFLOW,
        "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_RUN_ID": "9",
        "GITHUB_SHA": "a" * 40,
        "TARGETED_CURRENT_MAIN": "a" * 40,
        "EXPECTED_WIF_ACCOUNT": operator.ACCOUNT,
        "EXPECTED_WIF_PROVIDER": "p",
        "EXPECTED_PROJECT": operator.inspector.PROJECT,
    }.items():
        monkeypatch.setenv(name, value)

    class Response:
        def __init__(self, value, status=200):
            self.raw = value if isinstance(value, bytes) else operator.canonical(value)
            self.status_code = status

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def iter_content(self, size):
            yield self.raw

    objects = {binding_key: binding}
    calls = []
    active_failure = failure

    def object_meta(key):
        return {
            "name": key,
            "bucket": operator.inspector.BUCKET,
            "temporaryHold": True,
            "generation": "1",
            "size": str(len(objects[key])),
            "crc32c": "crc",
        }

    def request(method, url, *, params, data, **kwargs):
        assert kwargs["allow_redirects"] is False
        calls.append((method, url, params))
        if url == operator.UPLOAD:
            if active_failure == "reservation_denied":
                return Response({}, 403)
            assert params["ifGenerationMatch"] == "0"
            bits = data.split(b"\r\n\r\n")
            key = json.loads(bits[1].split(b"\r\n")[0])["name"]
            if key in objects:
                return Response({}, 412)
            objects[key] = bits[2].split(b"\r\n")[0]
            if key == operator.RESERVATION and active_failure == "reservation_unknown":
                raise TimeoutError
            return Response(object_meta(key))
        if url.startswith(operator.STORAGE):
            key = unquote(url.removeprefix(operator.STORAGE))
            if key not in objects:
                return Response({}, 404)
            meta = object_meta(key)
            if key == binding_key and active_failure == "binding_hold":
                meta["temporaryHold"] = False
            return Response(objects[key] if params.get("alt") == "media" else meta)
        if url == operator.LIST:
            return Response(
                {
                    "items": [
                        object_meta(binding_key),
                        *[
                            {
                                "name": params["prefix"] + "inputs/" + row["filename"],
                                "generation": row["generation"],
                                "size": str(row["bytes"]),
                            }
                            for row in inputs
                        ],
                    ]
                }
            )
        if url == operator.JOB_URL:
            return Response(
                {
                    "name": job,
                    "uid": "uid",
                    "etag": "drift" if active_failure == "wrong_etag" else "etag",
                    "template": template,
                    "conditions": [{"type": "Ready", "state": "CONDITION_SUCCEEDED"}]
                    if active_failure and active_failure.startswith("terminal_")
                    else [],
                    "terminalCondition": (
                        None
                        if active_failure == "terminal_missing"
                        else []
                        if active_failure == "terminal_malformed"
                        else {
                            "type": "Other" if active_failure == "terminal_wrong_type" else "Ready",
                            "state": "CONDITION_FAILED"
                            if active_failure == "terminal_failed"
                            else "CONDITION_SUCCEEDED",
                        }
                    ),
                }
            )
        if url == operator.JOB_URL + "/executions":
            return Response({"nextPageToken": "more"} if active_failure == "paged_roster" else {})
        if url == operator.JOB_URL + ":run":
            assert operator.RESERVATION in objects
            assert (
                "GET",
                operator.STORAGE + operator.quote(operator.RESERVATION, safe=""),
                {"generation": "1", "alt": "media"},
            ) in calls
            assert json.loads(data)["etag"] == "etag"
            if active_failure == "invoke_unknown":
                raise TimeoutError
            return Response({"name": operation})
        if url == operator.RUN + operation:
            if active_failure == "operation_unknown":
                raise TimeoutError
            return Response(
                {
                    "name": operation,
                    "metadata": {"name": execution, "uid": "00000000-0000-0000-0000-000000000001"},
                }
            )
        if url == operator.RUN + execution:
            return Response(
                {
                    "name": execution,
                    "uid": "wrong"
                    if active_failure == "wrong_execution"
                    else "00000000-0000-0000-0000-000000000001",
                    "job": job,
                    "template": {
                        "serviceAccount": operator.inspector.SA,
                        "containers": [
                            {
                                "image": child,
                                "args": [
                                    "--binding-generation",
                                    "1",
                                    "--binding-size",
                                    str(len(binding)),
                                    "--approved-binding-sha256",
                                    digest,
                                ],
                            }
                        ],
                    },
                }
            )
        pytest.fail(f"unexpected {method} {url}")

    session = Mock()
    session.__enter__ = lambda self: self
    session.__exit__ = lambda *args: None
    session.request.side_effect = request
    auth = Mock()
    auth.command.return_value = "fake-token"
    factory = Mock(return_value=auth)
    monkeypatch.setattr(operator, "targeted_auth", factory)
    monkeypatch.setattr(operator, "check_admission", Mock())
    monkeypatch.setitem(
        sys.modules,
        "requests",
        types.SimpleNamespace(
            Session=lambda: session,
            adapters=types.SimpleNamespace(HTTPAdapter=Mock()),
        ),
    )
    assert operator.main(["launch"]) == (0 if failure is None else 1)
    output = capsys.readouterr().out
    invoked = failure in {None, "invoke_unknown", "operation_unknown", "wrong_execution"}
    assert [entry[1] for entry in calls].count(operator.JOB_URL + ":run") == int(invoked)
    if invoked:
        assert (
            "EXECUTION_OBSERVED" if failure is None else "INVOCATION_UNKNOWN_INSPECT_ONLY"
        ) in output
    if failure and failure.startswith("terminal_"):
        assert operator.RESERVATION not in objects
    if operator.RESERVATION in objects:
        active_failure = None
        before = len(calls)
        (tmp_path / "targeted-observations").rename(tmp_path / "first-observations")
        assert operator.main(["launch"]) == 1
        assert "RESERVATION_UNCONFIRMED" in capsys.readouterr().out
        assert not any(url == operator.JOB_URL + ":run" for _, url, _ in calls[before:])
    active_failure = None
    calls.clear()
    recoverable = failure in {None, "operation_unknown", "wrong_execution"}
    if (tmp_path / "targeted-observations").exists():
        (tmp_path / "targeted-observations").rename(tmp_path / "second-observations")
    assert operator.main(["inspect"]) == (0 if recoverable else 1)
    assert calls and all(method == "GET" for method, _, _ in calls)
    calls.clear()
    factory.reset_mock()
    monkeypatch.setenv("APPROVED_TARGETED_RUNJOB_READY_SHA256", "0" * 64)
    assert operator.main(["launch"]) == 1
    assert not calls and not factory.called


def image_chain():
    import base64

    config = operator.canonical(
        {
            "os": "linux",
            "architecture": "amd64",
            "config": {"Labels": {"org.opencontainers.image.revision": "b" * 40}},
        }
    )
    manifest = operator.canonical(
        {
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "config": {
                "mediaType": "application/vnd.oci.image.config.v1+json",
                "size": len(config),
                "digest": "sha256:" + hashlib.sha256(config).hexdigest(),
            },
        }
    )
    index = operator.canonical(
        {
            "mediaType": "application/vnd.oci.image.index.v1+json",
            "manifests": [
                {
                    "mediaType": "application/vnd.oci.image.manifest.v1+json",
                    "size": len(manifest),
                    "digest": "sha256:" + hashlib.sha256(manifest).hexdigest(),
                    "platform": {"os": "linux", "architecture": "amd64"},
                }
            ],
        }
    )
    proof = {
        k: base64.b64encode(v).decode()
        for k, v in {"index": index, "platform": manifest, "config": config}.items()
    }
    image = "asia-south1-docker.pkg.dev/" + operator.inspector.REPO
    return (
        proof,
        image + "@sha256:" + hashlib.sha256(index).hexdigest(),
        image + "@sha256:" + hashlib.sha256(manifest).hexdigest(),
    )


@pytest.mark.parametrize("drift", [None, "platform", "config", "source", "index", "tag"])
def test_only_protected_raw_chain_child(drift):
    import base64

    proof, image, child = image_chain()
    ready = {"image": image, "image_chain": proof, "runtime_source_commit": "b" * 40}
    if drift in {"platform", "config", "index"}:
        proof[drift] = base64.b64encode(b"{}").decode()
    if drift == "source":
        ready["runtime_source_commit"] = "c" * 40
    if drift == "tag":
        ready["image"] = image.split("@")[0] + ":latest"
    if drift is None:
        assert operator.execution_image(ready) == child
    else:
        with pytest.raises((ValueError, KeyError)):
            operator.execution_image(ready)


def test_observation_before_malformed_response_and_no_replay(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    ready = {
        "image": "unsafe-token",
        "runtime_source_commit": "b" * 40,
        "operation_id": "op-amcreader-targeted-20261216b",
    }
    cloud = operator.Google(None, None, ready, "1")
    cloud.json = lambda *a, **k: {"error": "TOKEN DSN secret", "env": "password"}
    cloud.create = Mock()
    with pytest.raises(KeyError):
        cloud.run_once(operator.inspector.JOB, {})
    rows = list((tmp_path / "targeted-observations").glob("*.json"))
    assert len(rows) == 1
    raw = rows[0].read_text()
    assert (
        "RUN_RESPONSE" in raw
        and "TOKEN" not in raw
        and "password" not in raw
        and "unsafe-token" not in raw
    )
    cloud.create.assert_not_called()
    with pytest.raises(ValueError):
        cloud.run_once(operator.inspector.JOB, {})


def test_observation_create_only_and_workflow_allowlist(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cloud = operator.Google(None, None, {"operation_id": "op-amcreader-targeted-20261216b"}, "1")
    cloud.observe("OPERATION", [])
    cloud.observation_count = 0
    with pytest.raises(FileExistsError):
        cloud.observe("EXECUTION", {})
    text = (
        Path(__file__).parents[1] / ".github/workflows/operate-vertex-targeted-dev.yml"
    ).read_text()
    assert "if: always()" in text and "path: targeted-observations/OBSERVATION_??.json" in text
    assert "retention-days: 2" in text and "actions: write" not in text


@pytest.mark.parametrize("old", ["job", "operation"])
def test_old_a_cannot_reserve_through_b_route(case, old):
    args, actions = case
    b = json.loads(args[0])
    r = json.loads(args[2])
    if old == "job":
        b["job"] = "tlws-mf-amc-reader-targeted-dev-a"
        r["job"] = operator.inspector.JOB.removesuffix("b") + "a"
    else:
        b["operation_id"] = r["operation_id"] = "op-amcreader-targeted-20261214a"
    raw, pin = freeze(b)
    r["binding_sha256"] = pin
    with pytest.raises(ValueError):
        invoke((raw, pin, *freeze(r)), actions)
    actions.ledger.reserve_once.assert_not_called()
    actions.cloud.run_once.assert_not_called()


@pytest.mark.parametrize("observed", ["index", "child", "unrelated"])
def test_execution_adapter_accepts_only_exact_proved_pair_before_receipt(
    tmp_path, monkeypatch, observed
):
    monkeypatch.chdir(tmp_path)
    proof, index, child = image_chain()
    ready = {
        "operation_id": "op-amcreader-targeted-20261216b",
        "image": index,
        "image_chain": proof,
        "runtime_source_commit": "b" * 40,
        "binding_generation": "123",
        "binding_size": "100",
    }
    cloud = operator.Google(None, None, ready, "1")
    execution = (
        operator.inspector.JOB
        + "/executions/"
        + operator.inspector.JOB.rsplit("/", 1)[1]
        + "-abcde"
    )
    uid = "00000000-0000-0000-0000-000000000001"
    image = (
        index
        if observed == "index"
        else child
        if observed == "child"
        else index.split("@")[0] + "@sha256:" + "f" * 64
    )
    cloud.json = lambda *a, **k: {
        "name": execution,
        "uid": uid,
        "job": operator.inspector.JOB,
        "template": {
            "serviceAccount": operator.inspector.SA,
            "containers": [
                {
                    "image": image,
                    "args": [
                        "--binding-generation",
                        "123",
                        "--binding-size",
                        "100",
                        "--approved-binding-sha256",
                        "a" * 64,
                    ],
                }
            ],
        },
    }
    if observed == "unrelated":
        with pytest.raises(ValueError):
            cloud.verify_execution(execution, {"uid": uid}, {"binding_sha256": "a" * 64})
        assert not hasattr(cloud, "observation")
    else:
        cloud.verify_execution(execution, {"uid": uid}, {"binding_sha256": "a" * 64})
        assert cloud.observation == execution and cloud.observation_uid == uid
    rows = list((tmp_path / "targeted-observations").glob("*.json"))
    assert len(rows) == 1 and json.loads(rows[0].read_bytes())["observed_image"] == image


def test_invalid_operation_json_keeps_phase_before_parse_failure(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    class Response:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def iter_content(self, size):
            yield b"not-json-secret-body"

    session = Mock()
    session.request.return_value = Response()
    auth = Mock()
    auth.command.return_value = "fake-token"
    cloud = operator.Google(auth, session, {"operation_id": "op-amcreader-targeted-20261216b"}, "1")
    with pytest.raises(ValueError):
        cloud.run_once(operator.inspector.JOB, {})
    assert session.request.call_count == 1
    record = json.loads(next((tmp_path / "targeted-observations").glob("*.json")).read_bytes())
    assert (
        record["stage"] == "RUN_RESPONSE"
        and record["http_class"] == "2xx"
        and not record["dict_present"]
    )
    assert (
        "secret-body" not in operator.canonical(record).decode()
        and "fake-token" not in operator.canonical(record).decode()
    )
    with pytest.raises(ValueError):
        cloud.run_once(operator.inspector.JOB, {})
    assert session.request.call_count == 1


@pytest.mark.parametrize(
    "field,shape",
    [
        ("missing", "missing"),
        *[
            (field, shape)
            for field in ("response", "metadata")
            for shape in (
                "missing",
                "null",
                "list",
                "string",
                "number",
                "empty",
                "bad-fields",
                "missing-name",
                "missing-uid",
                "valid",
            )
        ],
        ("both", "malformed"),
        ("both", "malformed-response-valid-metadata"),
        ("both", "valid-response-malformed-metadata"),
    ],
)
def test_real_lro_nested_receipt_precedes_dereference_no_replay(
    tmp_path, monkeypatch, field, shape
):
    monkeypatch.chdir(tmp_path)
    job = operator.inspector.JOB
    operation = job.split("/jobs/")[0] + "/operations/nested-test"
    execution = job + "/executions/" + job.rsplit("/", 1)[1] + "-abcde"
    uid = "00000000-0000-0000-0000-000000000001"
    values = {
        "null": None,
        "list": ["TOKEN-private-body"],
        "string": "DSN-password-private",
        "number": 7,
        "empty": {},
        "bad-fields": {"name": ["private"], "uid": {"TOKEN": "secret"}, "unbounded": "x" * 10000},
        "missing-name": {"uid": uid},
        "missing-uid": {"name": execution},
        "valid": {"name": execution, "uid": uid, "unbounded": "SECRET_ENV_TOKEN"},
    }
    reply = {"name": operation}
    if field == "both":
        if shape == "malformed-response-valid-metadata":
            reply.update(response=None, metadata=values["valid"])
        elif shape == "valid-response-malformed-metadata":
            reply.update(response=values["valid"], metadata=[])
        else:
            reply.update(response=["secret"], metadata={"name": None, "uid": ["secret"]})
    elif shape != "missing":
        reply[field] = values[shape]

    class Response:
        status_code = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def iter_content(self, size):
            yield operator.canonical(reply)

    session = Mock()
    session.request.return_value = Response()
    auth = Mock()
    auth.command.return_value = "fake-token"
    cloud = operator.Google(auth, session, {"operation_id": "op-amcreader-targeted-20261216b"}, "1")
    cloud.intent = {"job": job}
    cloud.create = Mock(return_value=True)
    if shape == "valid":
        assert cloud.run_once(job, {}) == {"execution": execution, "uid": uid}
    else:
        with pytest.raises(ValueError):
            cloud.run_once(job, {})
    assert session.request.call_count == 2
    cloud.create.assert_called_once()
    rows = [
        json.loads(path.read_bytes())
        for path in sorted((tmp_path / "targeted-observations").glob("*.json"))
    ]
    observed = [row for row in rows if row["stage"] == "OPERATION" and row["dict_present"]][-1]
    assert observed["nested"]["response"]["present"] == ("response" in reply)
    assert observed["nested"]["metadata"]["present"] == ("metadata" in reply)
    if shape == "valid":
        assert observed["nested"][field]["execution"] == execution
        assert observed["nested"][field]["execution_uid"] == uid
    if shape == "bad-fields":
        assert observed["nested"][field]["fields"]["name"]["type"] == "LIST"
        assert observed["nested"][field]["fields"]["uid"]["type"] == "DICT"
        assert (
            "execution" not in observed["nested"][field]
            and "execution_uid" not in observed["nested"][field]
        )
    content = operator.canonical(rows).decode()
    for secret in (
        "TOKEN-private-body",
        "DSN-password-private",
        "SECRET_ENV_TOKEN",
        "unbounded",
        "fake-token",
    ):
        assert secret not in content
    assert all(len(operator.canonical(row)) <= 4096 for row in rows)
    with pytest.raises(ValueError):
        cloud.run_once(job, {})
    assert session.request.call_count == 2 and cloud.create.call_count == 1


def test_nested_diagnostic_omits_wrong_target_uid_and_depth_two_values(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    cloud = operator.Google(None, None, {"operation_id": "op-amcreader-targeted-20261216b"}, "1")
    cloud.observe(
        "OPERATION",
        {
            "response": {
                "name": "projects/other/jobs/secret",
                "uid": "TOKEN_SECRET",
                "template": {"env": {"password": "never-retain"}},
                "error": {"message": "never-retain"},
            }
        },
    )
    raw = next((tmp_path / "targeted-observations").glob("*.json")).read_bytes()
    row = json.loads(raw)["nested"]["response"]
    assert "execution" not in row and "execution_uid" not in row
    assert row["fields"]["template"] == {"present": True, "type": "DICT"}
    assert row["fields"]["error"] == {"present": True, "type": "DICT"}
    assert (
        b"never-retain" not in raw and b"TOKEN_SECRET" not in raw and b"projects/other" not in raw
    )
