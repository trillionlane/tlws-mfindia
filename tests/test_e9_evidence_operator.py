"""Provider-free controls for the dormant fixed E9 one-use operation."""

from __future__ import annotations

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
    return {
        "main_head": "a" * 40,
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
            "GITHUB_RUN_ATTEMPT": "1",
            "GITHUB_SHA": "a" * 40}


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
    ("GITHUB_SHA", "f" * 40), ("GITHUB_RUN_ATTEMPT", "2"),
    ("GITHUB_ACTOR", "unreviewed"),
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
])
def test_unreviewed_pin_stops_before_wif(key, value):
    candidate = pins()
    candidate[key] = value
    with pytest.raises(RuntimeError):
        operator.validate(candidate, context())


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
    monkeypatch.setattr(operator, "installed_bytes", lambda _p: None)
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
    monkeypatch.setattr(operator, "installed_bytes", lambda _p: None)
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
    assert "projects/135678656281/locations/global/workloadIdentityPools/github-pool/providers/tlws-mf-data-github" in source
    assert operator.MANIFEST_SHA not in source
