"""Provider-free pre-WIF controls for the closed NAV gap operator."""
import copy
from datetime import date
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import nav_gap_backfill_operator as op  # noqa: E402


HEAD = "a" * 40


def manifest(window="dec05_17"):
    ready = {"format": "MFDATA_NAV_GAP_ONE_USE_READY_V1", "window": window,
             "source_main": HEAD,
             "image": op.IMAGE_PREFIX + "b" * 64,
             "script_sha256": hashlib.sha256((op.ROOT / "scripts/recover_nav_gap.py").read_bytes()).hexdigest(),
             "parser_sha256": hashlib.sha256((op.ROOT / "src/mfdataindia/ingest/amfi_nav_history.py").read_bytes()).hexdigest(),
             "cloudsql_instance": op.CLOUDSQL_INSTANCE,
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


def checked(ready):
    raw = json.dumps(ready, sort_keys=True, separators=(",", ":"))
    return op.validate_request(raw, hashlib.sha256(raw.encode()).hexdigest(),
                               ready["window"], HEAD)


def test_closed_first_and_output_dependent_second():
    first = checked(manifest())
    second = checked(manifest("dec18"))
    assert first["job"] == "tlws-mf-nav-gap-0517-r2-dev"
    assert first["job"] != "tlws-mf-nav-gap-0517-dev"
    assert second["prior"]["job"] == first["job"]
    assert first["job"] != second["job"]
    assert second["job"] == "tlws-mf-nav-gap-18-r2-dev"
    assert second["job"] != "tlws-mf-nav-gap-18-dev"
    assert op.job_args(first)[0] == "/app/scripts/recover_nav_gap.py"
    assert "--expected-hold-sha256" in op.job_args(second)
    first_args = op.job_args(first)
    second_args = op.job_args(second)
    assert first_args[first_args.index("--to-date") + 1] == "2026-12-17"
    assert second_args[second_args.index("--from-date") + 1] == "2026-12-18"
    assert second_args[second_args.index("--to-date") + 1] == "20261218"
    assert date.fromisoformat("20261218") == date.fromisoformat(second["to_date"])


@pytest.mark.skipif(shutil.which("gcloud") is None, reason="gcloud SDK not installed")
@pytest.mark.parametrize("window", ["dec05_17", "dec18"])
def test_actual_gcloud_help_only_accepts_closed_job_args(window):
    ready = checked(manifest(window))
    argv = ["gcloud", "run", "jobs", "create", ready["job"],
            "--args=" + ",".join(op.job_args(ready)), "--help"]
    result = subprocess.run(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            check=False, timeout=20)
    assert result.returncode == 0


@pytest.mark.skipif(shutil.which("gcloud") is None, reason="gcloud SDK not installed")
def test_actual_gcloud_help_only_rejects_duplicate_full_second_date():
    ready = checked(manifest("dec18"))
    args = op.job_args(ready)
    args[args.index("--to-date") + 1] = ready["to_date"]
    result = subprocess.run(["gcloud", "run", "jobs", "create", ready["job"],
                             "--args=" + ",".join(args), "--help"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            check=False, timeout=20)
    assert result.returncode != 0


def test_spent_first_job_cannot_be_bound_as_second_window_predecessor():
    ready = manifest("dec18")
    ready["prior"]["job"] = "tlws-mf-nav-gap-0517-dev"
    ready["prior"]["execution"] = "tlws-mf-nav-gap-0517-dev-old"
    with pytest.raises(RuntimeError, match="second window lacks"):
        checked(ready)


@pytest.mark.parametrize("change", [
    lambda r: r.update(job="tlws-mf-data-nav-refresh-dev"),
    lambda r: r.update(fund_code=1001),
    lambda r: r.update(secret="private"),
    lambda r: r.update(image="mutable:latest"),
    lambda r: r.update(image=r["image"].replace("/tlws-mf-data-dev/", "/another-repo/")),
    lambda r: r.update(cloudsql_instance="trillionlane-dev:asia-south1:other"),
    lambda r: r.update(source_main="b" * 40),
    lambda r: r.update(script_sha256="c" * 64),
    lambda r: r.update(parser_sha256="d" * 64),
    lambda r: r.update(ingest_secret_version=0),
    lambda r: r.update(expected_roster_sha256="bad"),
])
def test_rejects_resource_source_or_pin_drift(change):
    ready = manifest()
    change(ready)
    with pytest.raises(RuntimeError):
        checked(ready)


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
    raw = json.dumps(ready, sort_keys=True, separators=(",", ":"))
    with pytest.raises(RuntimeError):
        op.validate_request(raw + " ", hashlib.sha256(raw.encode()).hexdigest(),
                            ready["window"], HEAD)


def test_public_input_size_duplicate_and_private_field_rejected():
    ready = manifest()
    raw = json.dumps(ready, sort_keys=True, separators=(",", ":"))
    for changed in (raw + " " * 4097, raw[:-1] + ',"source_main":"' + HEAD + '"}',
                    raw[:-1] + ',"raw_prices":[1]}'):
        with pytest.raises(RuntimeError):
            op.validate_request(changed, hashlib.sha256(changed.encode()).hexdigest(),
                                ready["window"], HEAD)


def test_existing_operator_environment_and_public_inputs_only():
    text = (op.ROOT / ".github/workflows/operate-nav-gap-backfill-dev.yml").read_text()
    assert "environment: mf-data-dev" in text
    assert "environment: mf-data-nav-gap-backfill-dev" not in text
    assert "BACKFILL_READY: ${{ inputs.ready_json }}" in text
    assert "BACKFILL_READY_SHA256: ${{ inputs.ready_sha256 }}" in text
    assert "NAV_GAP_BACKFILL_READY_JSON" not in text
    assert "APPROVED_NAV_GAP_BACKFILL_READY_SHA256" not in text
    assert "gh api repos/trillionlane/tlws-mfindia/branches/main" in text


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
    actual, digest = op.read_receipt("tlws-mf-nav-gap-18-r2-dev",
                                     "tlws-mf-nav-gap-18-r2-dev-abc", 1, 148)
    assert actual == receipt and len(digest) == 64
    monkeypatch.setattr(op, "command", lambda *_args, **_kwargs:
                        json.dumps([{"jsonPayload": receipt}]))
    assert op.read_receipt("tlws-mf-nav-gap-18-r2-dev",
                           "tlws-mf-nav-gap-18-r2-dev-abc", 1, 148)[1] == digest
    receipt["rows"] = 2
    with pytest.raises(RuntimeError, match="receipt differs"):
        op.read_receipt("tlws-mf-nav-gap-18-r2-dev", "tlws-mf-nav-gap-18-r2-dev-abc", 1, 148)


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


def test_installed_image_bytes_are_checked_at_runtime_venv_path_without_network(monkeypatch, capsys):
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
    assert "/app/.venv/lib/python3.12/site-packages/mfdataindia/ingest/amfi_nav_history.py" in calls[-1][-1]
    assert "/app/src/mfdataindia/ingest/amfi_nav_history.py" not in calls[-1][-1]
    dockerfile = (op.ROOT / "Dockerfile").read_text()
    assert "COPY --from=build --chown=mfdataindia:mfdataindia /app/.venv /app/.venv" in dockerfile
    assert "COPY --chown=mfdataindia:mfdataindia scripts ./scripts" in dockerfile
    assert "COPY --chown=mfdataindia:mfdataindia src ./src" not in dockerfile
    assert capsys.readouterr().out.splitlines() == [
        "NAV_GAP_PHASE_DOCKER_AUTH", "NAV_GAP_PHASE_IMAGE_PULL",
        "NAV_GAP_PHASE_INSTALLED_BYTES"]
    ready["parser_sha256"] = "0" * 64
    with pytest.raises(RuntimeError, match="installed recovery source differs"):
        op.image_bytes(ready)


def provider_template(ready, timeout="1440"):
    # Structural shape is redacted from a real gcloud Job describe. No raw
    # private response, token, DSN or actual UID enters the repository.
    fixture = op.ROOT / "tests/fixtures/nav_gap_job_describe_redacted_v1.json"
    observed = json.loads(fixture.read_text())
    observed["metadata"]["name"] = ready["job"]
    task = observed["spec"]["template"]["spec"]["template"]["spec"]
    task["timeoutSeconds"] = timeout
    task["containers"][0]["image"] = ready["image"]
    task["containers"][0]["args"] = op.job_args(ready)
    return observed


@pytest.mark.parametrize("timeout", [1440, "1440", "1440s"])
def test_one_use_success_requires_exact_template_and_postcommit(monkeypatch, capsys, timeout):
    ready = checked(manifest())
    calls = []
    job = ready["job"]
    execution = job + "-abc"
    template = provider_template(ready, timeout)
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
    lines = capsys.readouterr().out.splitlines()
    assert lines[:3] == ["NAV_GAP_PHASE_ACTIVE_ACCOUNT", "NAV_GAP_PHASE_JOB_CREATE",
                         "NAV_GAP_PHASE_JOB_TEMPLATE_READBACK"]
    observed = json.loads(lines[-1])
    assert observed["state"] == "EXECUTION_POSTCOMMIT_VERIFIED"
    assert observed["committed_rows"] == ready["expected_rows"]
    assert sum(c[:4] == ["gcloud", "run", "jobs", "create"] for c in calls) == 1
    assert sum(c[:4] == ["gcloud", "run", "jobs", "execute"] for c in calls) == 1
    assert not any("tlws-mf-nav-gap-0517-dev" in value for c in calls for value in c)
    assert not any("deploy" in c for c in calls)


@pytest.mark.parametrize("old_name_readback", [False, True])
def test_second_window_requires_first_receipt_then_uses_its_own_new_job(monkeypatch, old_name_readback):
    ready = checked(manifest("dec18"))
    prior = ready["prior"]
    current_execution = ready["job"] + "-synthetic"
    calls = []
    template = provider_template(ready)
    if old_name_readback:
        template["metadata"]["name"] = "tlws-mf-nav-gap-18-dev"
    def completed(name):
        return {"metadata": {"name": name}, "status": {
            "conditions": [{"type": "Completed", "status": "True"}]}}
    monkeypatch.setattr(op, "image_bytes", lambda *_: None)

    def receipt(job, execution, *_):
        if (job, execution) == (prior["job"], prior["execution"]):
            return {"postcommit": {"dataset_version": ready["expected_version"]}}, prior["receipt_sha256"]
        assert (job, execution) == (ready["job"], current_execution)
        return {"postcommit": {"dataset_version": ready["expected_version"] + 1,
                               "committed_rows": ready["expected_rows"],
                               "committed_key_value_sha256": "a" * 64}}, "b" * 64

    def fake(args, **_):
        calls.append(args)
        if args[:3] == ["gcloud", "auth", "list"]:
            return op.DEPLOY_SA
        if args[:5] == ["gcloud", "run", "jobs", "executions", "describe"]:
            name = args[5]
            return json.dumps(completed(name))
        if args[:4] == ["gcloud", "run", "jobs", "describe"]:
            return json.dumps(template)
        if args[:5] == ["gcloud", "run", "jobs", "executions", "list"]:
            return "[]"
        if args[:4] == ["gcloud", "run", "jobs", "execute"]:
            return current_execution
        return ""

    monkeypatch.setattr(op, "read_receipt", receipt)
    monkeypatch.setattr(op, "command", fake)
    if old_name_readback:
        with pytest.raises(RuntimeError, match="template differs"):
            op.operate(ready)
    else:
        op.operate(ready)
    assert sum(c[:4] == ["gcloud", "run", "jobs", "create"] for c in calls) == 1
    assert sum(c[:4] == ["gcloud", "run", "jobs", "execute"] for c in calls) == (0 if old_name_readback else 1)
    create = next(c for c in calls if c[:4] == ["gcloud", "run", "jobs", "create"])
    assert create[4] == "tlws-mf-nav-gap-18-r2-dev"
    assert "--args=" + ",".join(op.job_args(ready)) in create
    assert "--from-date,2026-12-18,--to-date,20261218" in ",".join(create)
    assert any(c[:4] == ["gcloud", "run", "jobs", "describe"]
               and c[4] == ready["job"] for c in calls)
    assert any(c[:5] == ["gcloud", "run", "jobs", "executions", "describe"]
               and c[5] == prior["execution"] for c in calls)
    assert not any("tlws-mf-nav-gap-0517-dev" in value for c in calls for value in c)
    assert not any("tlws-mf-nav-gap-18-dev" in value for c in calls for value in c)


@pytest.mark.parametrize("drift", [
    "wrong_timeout", "wrong_annotation", "extra_env", "missing_secret",
    "not_ready", "changed_generation", "empty_uid", "old_name", "wrong_name",
])
def test_provider_shape_drift_stops_before_runjob(monkeypatch, drift):
    ready = checked(manifest())
    observed = copy.deepcopy(provider_template(ready))
    template = observed["spec"]["template"]
    task = template["spec"]["template"]["spec"]
    if drift == "wrong_timeout":
        task["timeoutSeconds"] = "1439"
    elif drift == "wrong_annotation":
        template["metadata"]["annotations"]["run.googleapis.com/secrets"] = "wrong:projects/0/secrets/wrong"
    elif drift == "extra_env":
        task["containers"][0]["env"].append({"name": "OTHER", "value": "unexpected"})
    elif drift == "missing_secret":
        task["containers"][0]["env"] = []
    elif drift == "not_ready":
        observed["status"]["conditions"][0]["status"] = "False"
    elif drift == "changed_generation":
        observed["metadata"]["generation"] = 2
    elif drift == "empty_uid":
        observed["metadata"]["uid"] = ""
    elif drift == "old_name":
        observed["metadata"]["name"] = "tlws-mf-nav-gap-0517-dev"
    elif drift == "wrong_name":
        observed["metadata"]["name"] = "tlws-mf-nav-gap-unrelated-dev"
    calls = []
    monkeypatch.setattr(op, "image_bytes", lambda *_: None)

    def fake(args, **_):
        calls.append(args)
        if args[:3] == ["gcloud", "auth", "list"]:
            return op.DEPLOY_SA
        if args[:4] == ["gcloud", "run", "jobs", "describe"]:
            return json.dumps(observed)
        if args[:4] == ["gcloud", "run", "jobs", "execute"]:
            pytest.fail("RunJob must remain blocked")
        return ""

    monkeypatch.setattr(op, "command", fake)
    with pytest.raises(RuntimeError, match="template differs"):
        op.operate(ready)
    assert sum(c[:4] == ["gcloud", "run", "jobs", "create"] for c in calls) == 1
    assert not any(c[:4] == ["gcloud", "run", "jobs", "execute"] for c in calls)
