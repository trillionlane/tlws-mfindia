"""Provider-free controls for the dormant fixed E9 one-use operation."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import importlib.util
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("e9_evidence_operator", ROOT / "scripts/e9_evidence_operator.py")
assert SPEC is not None and SPEC.loader is not None
operator = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(operator)


def pins():
    now = datetime.now(timezone.utc)
    opened = (now - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    expires = (now + timedelta(minutes=55)).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {
        "workflow_id": 987654,
        "opens_at_utc": opened,
        "expires_at_utc": expires,
        "image": operator.IMAGE_PREFIX + "b" * 64,
        "job": operator.JOB_CANDIDATE,
        "ingest_secret_version": 3,
        "manifest_secret_name": "tlws-mf-e9-manifest-dev",
        "manifest_secret_version": 1,
        "private_reader_receipt_sha256": "c" * 64,
        "schema_readback_sha256": "d" * 64,
        "private_pre_readback_sha256": "e" * 64,
    }


def context():
    return {"GITHUB_REPOSITORY_ID": "1403671867",
            "GITHUB_REPOSITORY": "trillionlane/tlws-mfindia",
            "GITHUB_REF": "refs/heads/main", "GITHUB_ACTOR": "deviojha09",
            "GITHUB_RUN_ATTEMPT": "1", "GITHUB_RUN_ID": "123456",
            "GITHUB_WORKFLOW": "One-use E9 evidence stage DEV",
            "GITHUB_WORKFLOW_REF": "trillionlane/tlws-mfindia/.github/workflows/operate-e9-evidence-dev.yml@refs/heads/main",
            "GITHUB_SHA": "a" * 40}


def inventory(p, env):
    return {"total_count": 1, "workflow_runs": [{
        "id": int(env["GITHUB_RUN_ID"]), "workflow_id": p["workflow_id"],
        "name": "One-use E9 evidence stage DEV", "event": "workflow_dispatch",
        "head_sha": env["GITHUB_SHA"], "head_branch": "main", "run_attempt": 1,
        "status": "in_progress", "conclusion": None,
        "path": ".github/workflows/operate-e9-evidence-dev.yml",
        "actor": {"login": "deviojha09"}, "repository": {"id": 1403671867},
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }]}


def job(p):
    return {"metadata": {"name": p["job"], "generation": 1, "uid": "fixed-uid"},
            "status": {"conditions": [{"type": "Ready", "status": "True"}]},
            "spec": {"template": {"metadata": {"annotations": {
                "run.googleapis.com/cloudsql-instances": operator.INSTANCE}},
                "spec": {"taskCount": 1, "parallelism": 1,
                         "template": {"spec": {
                             "maxRetries": 0, "timeoutSeconds": "1440",
                             "serviceAccountName": operator.INGEST_SA,
                             "containers": [{"image": p["image"],
                                             "command": ["/app/.venv/bin/python"],
                                             "args": ["/app/scripts/stage_e9_evidence_dev.py"],
                                             "env": [{"name": "MFDATAINDIA_DSN", "valueFrom": {
                                                 "secretKeyRef": {"name": "tlws-mf-data-ingest-dsn-dev",
                                                                  "key": "3"}}}],
                                             "volumeMounts": [{"name": "secret-manifest",
                                                               "mountPath": "/run/mfdata/e9"}]}],
                             "volumes": [{"name": "secret-manifest", "secret": {
                                 "secretName": "tlws-mf-e9-manifest-dev",
                                 "items": [{"key": "1", "path": "MANIFEST.private.json"}]}}]}}}}}}


def test_default_operation_is_inert_before_provider_call(monkeypatch, capsys):
    monkeypatch.setattr(operator, "command", lambda *_a, **_kw: pytest.fail("provider called"))
    monkeypatch.setattr(operator.os, "environ", context())
    assert operator.main(["validate"]) == 1
    assert operator.main(["operate"]) == 1
    assert capsys.readouterr().out == "E9_ONE_USE_OPERATOR_STOP\n" * 2
    assert all(value is None for value in operator.PINS.values())


@pytest.mark.parametrize("field,value", [
    ("GITHUB_REF", "refs/heads/feature"), ("GITHUB_REPOSITORY_ID", "other"),
    ("GITHUB_SHA", "f" * 39), ("GITHUB_RUN_ATTEMPT", "2"),
    ("GITHUB_ACTOR", "unreviewed"),
    ("GITHUB_RUN_ID", "not-an-id"),
])
def test_wrong_workflow_context_stops_before_wif(field, value):
    env = context()
    env[field] = value
    with pytest.raises(RuntimeError):
        operator.validate(pins(), env)


@pytest.mark.parametrize("key,value", [
    ("image", "other@sha256:" + "b" * 64), ("job", "other"),
    ("ingest_secret_version", "latest"), ("manifest_secret_version", 0),
    ("manifest_secret_name", "other"), ("private_reader_receipt_sha256", None),
    ("schema_readback_sha256", None), ("private_pre_readback_sha256", None),
    ("workflow_id", None), ("expires_at_utc", None),
])
def test_unreviewed_pin_stops_before_wif(key, value):
    candidate = pins()
    candidate[key] = value
    with pytest.raises(RuntimeError):
        operator.validate(candidate, context())


def test_sole_current_dispatch_is_bound_before_wif():
    p, env = pins(), context()
    assert operator.validate(p, env) == p
    calls = []

    def fetch(argv, **_kw):
        calls.append(argv)
        return json.dumps(inventory(p, env))

    operator.verify_run_inventory(p, env, fetch)
    assert len(calls) == 1
    assert "event=workflow_dispatch&branch=main&head_sha=" + env["GITHUB_SHA"] in calls[0][2]
    assert "operate-e9-evidence-dev.yml/runs?" in calls[0][2]


@pytest.mark.parametrize("drift", ["second_run", "old_cancelled", "missing", "unknown",
                                    "paginated", "wrong_workflow", "wrong_status",
                                    "wrong_suffix"])
def test_second_dispatch_or_unknown_inventory_never_admits(drift):
    p, env = pins(), context()
    value = inventory(p, env)
    if drift == "second_run":
        value["workflow_runs"][0]["id"] += 1
    elif drift == "old_cancelled":
        prior = dict(value["workflow_runs"][0], id=42, status="completed", conclusion="cancelled")
        value["workflow_runs"].append(prior)
        value["total_count"] = 2
    elif drift == "missing":
        value = {"total_count": 0, "workflow_runs": []}
    elif drift == "unknown":
        value = {"message": "unavailable"}
    elif drift == "paginated":
        value["total_count"] = 101
    elif drift == "wrong_workflow":
        value["workflow_runs"][0]["workflow_id"] += 1
    elif drift == "wrong_status":
        value["workflow_runs"][0]["status"] = "pending"
    elif drift == "wrong_suffix":
        value["workflow_runs"][0]["path"] += "@main"
    with pytest.raises(RuntimeError):
        operator.verify_run_inventory(p, env, lambda *_a, **_kw: json.dumps(value))


def test_source_pinned_expiry_stops_even_with_unique_current_run():
    p = pins()
    p["opens_at_utc"] = (datetime.now(timezone.utc) - timedelta(hours=2)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    p["expires_at_utc"] = (datetime.now(timezone.utc) - timedelta(hours=1)).strftime(
        "%Y-%m-%dT%H:%M:%SZ")
    with pytest.raises(RuntimeError, match="expired"):
        operator.validate(p, context())


def test_distinct_second_dispatch_after_uncertain_create_stops_before_job_check(monkeypatch):
    p, env = pins(), context()
    monkeypatch.setattr(operator.os, "environ", env)
    observed = inventory(p, env)
    observed["workflow_runs"][0]["id"] = 999999  # a distinct run, same main, attempt 1
    calls = []

    def fake(argv, **_kw):
        calls.append(argv)
        if argv[:2] == ["gh", "api"]:
            return json.dumps(observed)
        pytest.fail("second dispatch reached Cloud despite absent fixed Job")

    monkeypatch.setattr(operator, "command", fake)
    with pytest.raises(RuntimeError, match="sole current workflow run"):
        operator.operate(p)
    assert len(calls) == 1 and calls[0][:2] == ["gh", "api"]


def test_second_dispatch_appearing_during_image_check_stops_before_create(monkeypatch):
    p = pins()
    monkeypatch.setattr(operator.os, "environ", context())
    monkeypatch.setattr(operator, "installed_bytes", lambda _p: None)
    checks, calls = [], []

    def inventory_check(*_a, **_kw):
        checks.append(True)
        if len(checks) == 2:
            raise RuntimeError("second workflow run appeared")

    def fake(argv, **_kw):
        calls.append(argv)
        if argv[:3] == ["gcloud", "auth", "list"]:
            return operator.DEPLOY_SA
        if argv[:4] == ["gcloud", "run", "jobs", "list"]:
            return "[]"
        pytest.fail("create or run reached after second dispatch")

    monkeypatch.setattr(operator, "verify_run_inventory", inventory_check)
    monkeypatch.setattr(operator, "command", fake)
    with pytest.raises(RuntimeError, match="second workflow"):
        operator.operate(p)
    assert len(checks) == 2 and len(calls) == 2


def test_exact_source_and_create_argv_are_closed(monkeypatch, tmp_path):
    p = pins()
    assert operator.validate(p, context()) == p
    argv = operator.create_argv(p)
    assert argv[:5] == ["gcloud", "run", "jobs", "create", operator.JOB_CANDIDATE]
    assert "--tasks=1" in argv and "--max-retries=0" in argv
    assert ("--set-secrets=MFDATAINDIA_DSN=tlws-mf-data-ingest-dsn-dev:3,"
            "/run/mfdata/e9/MANIFEST.private.json=tlws-mf-e9-manifest-dev:1") in argv
    assert all("password" not in arg.lower() for arg in argv)
    for relative in operator.SOURCES:
        path = tmp_path / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((operator.ROOT / relative).read_bytes())
    target = tmp_path / "scripts/e9_reviewed_batch.json"
    target.write_bytes(target.read_bytes() + b" ")
    with pytest.raises(RuntimeError, match="source bytes"):
        operator.validate(p, context(), tmp_path)


def test_installed_image_bytes_and_network_isolation(monkeypatch):
    p = pins()
    calls = []

    def fake(argv, **_kw):
        calls.append(argv)
        if argv[:2] == ["docker", "run"]:
            return json.dumps(list(operator.SOURCES.values()))
        return ""

    monkeypatch.setattr(operator, "command", fake)
    operator.installed_bytes(p)
    assert calls[2][:4] == ["docker", "run", "--rm", "--network=none"]
    assert p["image"] in calls[2]
    monkeypatch.setattr(operator, "command", lambda argv, **_kw:
                        json.dumps(["f" * 64] * 3) if argv[:2] == ["docker", "run"] else "")
    with pytest.raises(RuntimeError, match="installed E9 source"):
        operator.installed_bytes(p)


@pytest.mark.parametrize("mutation", [
    lambda x: x["metadata"].update(name="old-job"),
    lambda x: x["spec"]["template"]["spec"]["template"]["spec"]["containers"][0]["env"][0]["valueFrom"]["secretKeyRef"].update(key="latest"),
    lambda x: x["spec"]["template"]["spec"]["template"]["spec"]["containers"][0]["volumeMounts"][0].update(mountPath="/other"),
    lambda x: x["spec"]["template"]["spec"]["template"]["spec"]["volumes"][0]["secret"]["items"][0].update(key="latest"),
    lambda x: x["spec"]["template"]["spec"]["template"]["spec"].update(maxRetries=1),
])
def test_template_drift_cannot_launch(mutation):
    value = job(pins())
    mutation(value)
    with pytest.raises(RuntimeError, match="template differs"):
        operator.verify_template(value, pins())


def test_exact_template_and_one_synthetic_execution(monkeypatch, capsys):
    p = pins()
    assert operator.verify_template(job(p), p) == "fixed-uid"
    monkeypatch.setattr(operator.os, "environ", context())
    monkeypatch.setattr(operator, "installed_bytes", lambda _p: None)
    monkeypatch.setattr(operator, "verify_run_inventory", lambda *_a, **_kw: None)
    calls = []

    def fake(argv, **_kw):
        calls.append(argv)
        if argv[:3] == ["gcloud", "auth", "list"]:
            return operator.DEPLOY_SA
        if argv[:4] == ["gcloud", "run", "jobs", "list"]:
            return "[]"
        if argv[:4] == ["gcloud", "run", "jobs", "create"]:
            return ""
        if argv[:4] == ["gcloud", "run", "jobs", "describe"]:
            return json.dumps(job(p))
        if argv[:5] == ["gcloud", "run", "jobs", "executions", "list"]:
            return "[]"
        if argv[:5] == ["gcloud", "run", "jobs", "executions", "describe"]:
            return json.dumps({"status": {"conditions": [{"type": "Completed", "status": "True"}]}})
        if argv[:4] == ["gcloud", "run", "jobs", "execute"]:
            return p["job"] + "-synthetic\n"
        if argv[:3] == ["gcloud", "logging", "read"]:
            return json.dumps([{"textPayload": json.dumps({
                "state": "E9_DEV_EVIDENCE_STAGE_COMMITTED", "input_fields": 36,
                "inserted": 36, "unchanged": 0, "family_count": 18,
                "dataset_version": 153, "manifest_sha256": operator.MANIFEST_SHA,
                "evidence_sha256": "f" * 64, "identity_state": "CANDIDATE_UNVERIFIED",
                "canonical_fund_facts_writes": 0})}])
        pytest.fail("unexpected provider call")

    monkeypatch.setattr(operator, "command", fake)
    operator.operate(p)
    assert sum("create" in argv for argv in calls) == 1
    assert sum("execute" in argv for argv in calls) == 1
    assert "PRIVATE_READBACK_PENDING" in capsys.readouterr().out


def test_ambiguous_or_drifted_commit_receipt_stops(monkeypatch):
    payload = {"state": "E9_DEV_EVIDENCE_STAGE_COMMITTED", "input_fields": 36,
               "inserted": 36, "unchanged": 0, "family_count": 18,
               "dataset_version": 153, "manifest_sha256": operator.MANIFEST_SHA,
               "evidence_sha256": "f" * 64, "identity_state": "CANDIDATE_UNVERIFIED",
               "canonical_fund_facts_writes": 0}
    monkeypatch.setattr(operator, "command", lambda *_a, **_kw: json.dumps([
        {"textPayload": json.dumps(payload)}, {"textPayload": json.dumps(payload)}]))
    with pytest.raises(RuntimeError, match="ambiguous"):
        operator.read_receipt(operator.JOB_CANDIDATE, operator.JOB_CANDIDATE + "-synthetic")
    payload["canonical_fund_facts_writes"] = 1
    monkeypatch.setattr(operator, "command", lambda *_a, **_kw: json.dumps([
        {"textPayload": json.dumps(payload)}]))
    with pytest.raises(RuntimeError, match="receipt differs"):
        operator.read_receipt(operator.JOB_CANDIDATE, operator.JOB_CANDIDATE + "-synthetic")


def test_prior_job_and_uncertain_create_never_submit(monkeypatch):
    p = pins()
    monkeypatch.setattr(operator.os, "environ", context())
    monkeypatch.setattr(operator, "installed_bytes", lambda _p: None)
    monkeypatch.setattr(operator, "verify_run_inventory", lambda *_a, **_kw: None)
    calls = []

    def existing(argv, **_kw):
        calls.append(argv)
        if argv[:3] == ["gcloud", "auth", "list"]:
            return operator.DEPLOY_SA
        return json.dumps([{"metadata": {"name": p["job"]}}])

    monkeypatch.setattr(operator, "command", existing)
    with pytest.raises(RuntimeError, match="absence unproved"):
        operator.operate(p)
    assert not any("create" in argv or "execute" in argv for argv in calls)

    def uncertain(argv, **_kw):
        calls.append(argv)
        if argv[:3] == ["gcloud", "auth", "list"]:
            return operator.DEPLOY_SA
        if "list" in argv:
            return "[]"
        raise RuntimeError("create outcome uncertain")

    calls.clear()
    monkeypatch.setattr(operator, "command", uncertain)
    with pytest.raises(RuntimeError, match="uncertain"):
        operator.operate(p)
    assert sum("create" in argv for argv in calls) == 1
    assert not any("execute" in argv for argv in calls)


def test_workflow_has_no_public_payload_or_automatic_trigger():
    source = (ROOT / ".github/workflows/operate-e9-evidence-dev.yml").read_text()
    assert "workflow_dispatch:" in source and "schedule:" not in source
    assert "inputs:" not in source and "persist-credentials: false" in source
    assert source.index("e9_evidence_operator.py validate") < source.index("google-github-actions/auth@v2")
    assert "github.actor == 'deviojha09'" in source
    assert "actions: read" in source
    assert "projects/135678656281/locations/global/workloadIdentityPools/github-pool/providers/tlws-mf-data-github" in source
    assert operator.MANIFEST_SHA not in source
