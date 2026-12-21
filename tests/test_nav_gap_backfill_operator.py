"""Provider-free pre-WIF controls for the closed NAV gap operator."""
import hashlib
import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import nav_gap_backfill_operator as op  # noqa: E402


HEAD = "a" * 40
ENV = {"name": "mf-data-nav-gap-backfill-dev", "can_admins_bypass": False,
       "deployment_branch_policy": {"protected_branches": False,
                                    "custom_branch_policies": True},
       "protection_rules": [{"type": "required_reviewers", "prevent_self_review": True,
                             "reviewers": [{"reviewer": {"login": "independent"}}]},
                            {"type": "branch_policy"}]}
BRANCHES = {"total_count": 1, "branch_policies": [{"name": "main"}]}


def manifest(window="dec05_17"):
    start, end, job = op.WINDOWS[window]
    ready = {"format": "MFDATA_NAV_GAP_ONE_USE_READY_V1", "window": window,
             "from_date": start, "to_date": end, "job": job, "source_main": HEAD,
             "project": op.PROJECT, "region": op.REGION, "ingest_sa": op.INGEST_SA,
             "reviewer_login": "independent",
             "image": f"asia-south1-docker.pkg.dev/trillionlane-dev/review/mfdataindia@sha256:{'b' * 64}",
             "script_sha256": hashlib.sha256((op.ROOT / "scripts/recover_nav_gap.py").read_bytes()).hexdigest(),
             "parser_sha256": hashlib.sha256((op.ROOT / "src/mfdataindia/ingest/amfi_nav_history.py").read_bytes()).hexdigest(),
             "cloudsql_instance": "trillionlane-dev:asia-south1:devdb",
             "ingest_secret_version": 1, "expected_version": 148,
             "expected_rows": 698 if window == "dec05_17" else 50,
             "expected_holds": 263 if window == "dec05_17" else 0,
             "expected_roster_sha256": "e" * 64,
             "expected_hold_sha256": "f" * 64,
             "source_sha256": ["1" * 64, "2" * 64, "3" * 64]}
    if window == "dec18":
        ready["prior"] = {"job": op.WINDOWS["dec05_17"][2],
                          "execution": op.WINDOWS["dec05_17"][2] + "-abc",
                          "receipt_sha256": "0" * 64, "postcommit_version": 148,
                          "expected_rows": 698, "expected_version": 147}
    return ready


def checked(ready, env=ENV, branches=BRANCHES):
    raw = json.dumps(ready, sort_keys=True)
    return op.validate_request(raw, hashlib.sha256(raw.encode()).hexdigest(),
                               ready["window"], HEAD, env, branches, "dispatch-actor")


def test_closed_first_and_output_dependent_second():
    first = checked(manifest())
    second = checked(manifest("dec18"))
    assert first["job"] != second["job"]
    assert op.job_args(first)[0] == "/app/scripts/recover_nav_gap.py"
    assert "--expected-hold-sha256" in op.job_args(second)


@pytest.mark.parametrize("change", [
    lambda r: r.update(job="tlws-mf-data-nav-refresh-dev"),
    lambda r: r.update(from_date="2026-12-05", to_date="2026-12-18"),
    lambda r: r.update(image="mutable:latest"),
    lambda r: r.update(source_main="b" * 40),
    lambda r: r.update(script_sha256="c" * 64),
    lambda r: r.update(ingest_secret_version=0),
    lambda r: r.update(expected_roster_sha256="bad"),
])
def test_rejects_resource_source_or_pin_drift(change):
    ready = manifest()
    change(ready)
    with pytest.raises(RuntimeError):
        checked(ready)


@pytest.mark.parametrize("env,branches", [
    ({**ENV, "can_admins_bypass": True}, BRANCHES),
    ({**ENV, "protection_rules": [{"type": "required_reviewers", "prevent_self_review": False,
                                   "reviewers": [{"reviewer": {"login": "independent"}}]}]}, BRANCHES),
    ({**ENV, "protection_rules": []}, BRANCHES),
    (ENV, {"total_count": 2, "branch_policies": [{"name": "main"}, {"name": "dev"}]}),
])
def test_rejects_unguarded_environment(env, branches):
    with pytest.raises(RuntimeError):
        checked(manifest(), env, branches)


def test_second_requires_first_receipt_and_matching_new_version():
    ready = manifest("dec18")
    ready["prior"]["postcommit_version"] = 149
    with pytest.raises(RuntimeError):
        checked(ready)
    del ready["prior"]
    with pytest.raises(RuntimeError):
        checked(ready)


def test_digest_is_bound_to_exact_ready_bytes():
    ready = manifest()
    raw = json.dumps(ready)
    with pytest.raises(RuntimeError):
        op.validate_request(raw + " ", hashlib.sha256(raw.encode()).hexdigest(),
                            ready["window"], HEAD, ENV, BRANCHES, "dispatch-actor")


def test_dispatch_actor_cannot_self_review():
    ready = manifest()
    raw = json.dumps(ready)
    with pytest.raises(RuntimeError, match="independent"):
        op.validate_request(raw, hashlib.sha256(raw.encode()).hexdigest(),
                            ready["window"], HEAD, ENV, BRANCHES, "independent")


def test_provider_output_cap_is_enforced_while_reading():
    with pytest.raises(RuntimeError, match="output exceeded"):
        op.command([sys.executable, "-c", "import sys; sys.stdout.write('x' * 1048577)"], timeout=5)


def test_postcommit_log_receipt_is_exact_and_redacted(monkeypatch):
    receipt = {"state": "INSERTED_MISSING_NAV", "rows": 1,
               "postcommit": {"dataset_version": 149, "committed_rows": 1,
                              "committed_key_value_sha256": "a" * 64,
                              "source_fetch_ids": [1, 2, 3]}}
    monkeypatch.setattr(op, "command", lambda *_args, **_kwargs:
                        json.dumps([{"textPayload": json.dumps(receipt)}]))
    actual, digest = op.read_receipt("tlws-mf-nav-gap-18-dev",
                                     "tlws-mf-nav-gap-18-dev-abc", 1, 148)
    assert actual == receipt and len(digest) == 64
    monkeypatch.setattr(op, "command", lambda *_args, **_kwargs:
                        json.dumps([{"jsonPayload": receipt}]))
    assert op.read_receipt("tlws-mf-nav-gap-18-dev",
                           "tlws-mf-nav-gap-18-dev-abc", 1, 148)[1] == digest
    receipt["rows"] = 2
    with pytest.raises(RuntimeError, match="receipt differs"):
        op.read_receipt("tlws-mf-nav-gap-18-dev", "tlws-mf-nav-gap-18-dev-abc", 1, 148)


def test_template_drift_stops_before_execution(monkeypatch):
    ready = checked(manifest())
    calls = []
    monkeypatch.setattr(op, "image_bytes", lambda *_: None)

    def fake(args, **_):
        calls.append(args)
        if args[:3] == ["gcloud", "auth", "list"]:
            return op.DEPLOY_SA
        if args[:4] == ["gcloud", "run", "jobs", "describe"]:
            return json.dumps({"spec": {"template": {"spec": {"taskCount": 1,
                "parallelism": 1, "template": {"spec": {"maxRetries": 0,
                    "serviceAccountName": op.INGEST_SA,
                    "containers": [{"image": "wrong-image", "args": op.job_args(ready)}]}}}}}})
        return ""

    monkeypatch.setattr(op, "command", fake)
    with pytest.raises(RuntimeError, match="template differs"):
        op.operate(ready)
    assert sum(c[:4] == ["gcloud", "run", "jobs", "create"] for c in calls) == 1
    assert not any(c[:4] == ["gcloud", "run", "jobs", "execute"] for c in calls)


def test_create_failure_is_never_retried(monkeypatch):
    ready = checked(manifest())
    calls = []
    monkeypatch.setattr(op, "image_bytes", lambda *_: None)

    def fake(args, **_):
        calls.append(args)
        if args[:3] == ["gcloud", "auth", "list"]:
            return op.DEPLOY_SA
        raise RuntimeError("unknown create outcome")

    monkeypatch.setattr(op, "command", fake)
    with pytest.raises(RuntimeError, match="unknown create"):
        op.operate(ready)
    assert len(calls) == 2 and calls[1][:4] == ["gcloud", "run", "jobs", "create"]


def test_wrong_active_identity_stops_before_image_or_job(monkeypatch):
    ready = checked(manifest())
    calls = []
    monkeypatch.setattr(op, "image_bytes", lambda *_: pytest.fail("image access must not start"))
    monkeypatch.setattr(op, "command", lambda args, **_: calls.append(args) or "other@example.com")
    with pytest.raises(RuntimeError, match="active WIF identity"):
        op.operate(ready)
    assert len(calls) == 1 and calls[0][:3] == ["gcloud", "auth", "list"]


def test_installed_image_bytes_are_checked_without_network(monkeypatch):
    ready = checked(manifest())
    calls = []
    actual = [ready["script_sha256"], ready["parser_sha256"]]

    def fake(args, **_):
        calls.append(args)
        if args[:2] == ["docker", "run"]:
            return json.dumps(actual)
        return ""

    monkeypatch.setattr(op, "command", fake)
    op.image_bytes(ready)
    assert ["--network=none"] == [a for a in calls[-1] if a == "--network=none"]
    ready["parser_sha256"] = "0" * 64
    with pytest.raises(RuntimeError, match="installed recovery source differs"):
        op.image_bytes(ready)


def test_one_use_success_requires_exact_template_and_postcommit(monkeypatch, capsys):
    ready = checked(manifest())
    calls = []
    job = ready["job"]
    execution = job + "-abc"
    template = {"spec": {"template": {"metadata": {"annotations": {
        "run.googleapis.com/cloudsql-instances": ready["cloudsql_instance"],
        "run.googleapis.com/secrets":
            "tlws-mf-data-ingest-dsn-dev:projects/135678656281/secrets/tlws-mf-data-ingest-dsn-dev"}},
        "spec": {"taskCount": 1, "parallelism": 1, "template": {"spec": {
            "maxRetries": 0, "timeoutSeconds": "1440s", "serviceAccountName": op.INGEST_SA,
            "containers": [{"image": ready["image"], "command": ["/app/.venv/bin/python"],
                            "args": op.job_args(ready), "env": [{"name": "MFDATAINDIA_DSN",
                                "valueFrom": {"secretKeyRef": {"name": "tlws-mf-data-ingest-dsn-dev",
                                                                "key": "1"}}}]}]}}}}}}
    terminal = {"metadata": {"name": execution},
                "status": {"conditions": [{"type": "Completed", "status": "True"}]}}
    monkeypatch.setattr(op, "image_bytes", lambda *_: None)
    monkeypatch.setattr(op, "read_receipt", lambda *_: (
        {"postcommit": {"dataset_version": 149, "committed_rows": ready["expected_rows"],
                        "committed_key_value_sha256": "a" * 64}}, "b" * 64))

    def fake(args, **_):
        calls.append(args)
        if args[:3] == ["gcloud", "auth", "list"]:
            return op.DEPLOY_SA
        if args[:4] == ["gcloud", "run", "jobs", "describe"]:
            return json.dumps(template)
        if args[:5] == ["gcloud", "run", "jobs", "executions", "list"]:
            return "[]"
        if args[:5] == ["gcloud", "run", "jobs", "executions", "describe"]:
            return json.dumps(terminal)
        if args[:4] == ["gcloud", "run", "jobs", "execute"]:
            return execution
        return ""

    monkeypatch.setattr(op, "command", fake)
    op.operate(ready)
    observed = json.loads(capsys.readouterr().out)
    assert observed["state"] == "EXECUTION_POSTCOMMIT_VERIFIED"
    assert observed["committed_rows"] == ready["expected_rows"]
    assert sum(c[:4] == ["gcloud", "run", "jobs", "create"] for c in calls) == 1
    assert sum(c[:4] == ["gcloud", "run", "jobs", "execute"] for c in calls) == 1
    assert not any("deploy" in c for c in calls)
