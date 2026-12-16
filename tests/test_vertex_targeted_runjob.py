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
        "operation_id": "op-amcreader-targeted-20261215a",
        "job_uid": "uid",
        "job_etag": "etag",
        "image": "example@sha256:" + "a" * 64,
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
                        "--binding",
                        "/private/runtime.json",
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
def test_cli_dispatch_and_inspect_use_concrete_adapters(monkeypatch, capsys, failure):
    import types
    from datetime import datetime, timedelta, timezone

    start = datetime.now(timezone.utc) - timedelta(minutes=1)
    end = start + timedelta(minutes=5)
    from urllib.parse import unquote

    job = operator.inspector.JOB
    execution = job + "/executions/" + job.rsplit("/", 1)[1] + "-abcde"
    operation = job.split("/jobs/")[0] + "/operations/operation-1"
    operation_id = "op-amcreader-targeted-20261215a"
    binding_key = f"amc-reader-vertex/targeted-v1/{operation_id}/binding/runtime.json"
    image = "image@sha256:" + "a" * 64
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
        "containers": [
            {
                "image": image,
                "args": ["--help"],
                "volumeMounts": [{"name": "targeted-runtime-binding", "mountPath": "/private"}],
            }
        ],
        "volumes": [
            {
                "name": "targeted-runtime-binding",
                "gcs": {
                    "bucket": operator.inspector.BUCKET,
                    "readOnly": True,
                    "mountOptions": ["only-dir=" + binding_key.rsplit("/", 1)[0]],
                },
            }
        ],
    }
    template = {"taskCount": 1, "parallelism": 1, "template": task}
    ready = operator.canonical(
        {
            "format": "vertex-targeted-runjob-ready-v1",
            "source": "a" * 40,
            "provider": "p",
            "job": job,
            "worker_sa": operator.inspector.SA,
            "job_uid": "uid",
            "job_etag": "etag",
            "image": image,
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
            return Response({"name": operation, "metadata": {"name": execution, "uid": "e-uid"}})
        if url == operator.RUN + execution:
            return Response(
                {
                    "name": execution,
                    "uid": "wrong" if active_failure == "wrong_execution" else "e-uid",
                    "job": job,
                    "template": {
                        "serviceAccount": operator.inspector.SA,
                        "containers": [
                            {
                                "image": image,
                                "args": [
                                    "--binding",
                                    "/private/runtime.json",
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
        assert operator.main(["launch"]) == 1
        assert "RESERVATION_UNCONFIRMED" in capsys.readouterr().out
        assert not any(url == operator.JOB_URL + ":run" for _, url, _ in calls[before:])
    active_failure = None
    calls.clear()
    recoverable = failure in {None, "operation_unknown", "wrong_execution"}
    assert operator.main(["inspect"]) == (0 if recoverable else 1)
    assert calls and all(method == "GET" for method, _, _ in calls)
    calls.clear()
    factory.reset_mock()
    monkeypatch.setenv("APPROVED_TARGETED_RUNJOB_READY_SHA256", "0" * 64)
    assert operator.main(["launch"]) == 1
    assert not calls and not factory.called
