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
