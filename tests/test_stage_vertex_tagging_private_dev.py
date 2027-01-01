"""Provider-free fixed private staging and no-retry boundary tests."""

import base64
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys

import pytest
import requests
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import stage_vertex_tagging_private_dev as stage  # noqa: E402


def test_private_secret_only_referenced_in_dedicated_environment_stage():
    workflow = yaml.safe_load(
        (Path(__file__).resolve().parents[1] / ".github/workflows/setup-vertex-tagging-dev.yml").read_text()
    )
    jobs = workflow["jobs"]
    assert jobs["setup"]["environment"] == "mf-data-dev"
    assert jobs["setup"]["if"] == (
        "inputs.action != 'stage-private-input' && inputs.action != 'recover-private-input'"
    )
    assert jobs["private_stage"]["environment"] == "mf-data-tagging-private-dev"
    assert jobs["private_stage"]["if"] == (
        "inputs.action == 'stage-private-input' || inputs.action == 'recover-private-input'"
    )
    assert jobs["admission"].get("environment") is None
    assert jobs["private_stage"]["needs"] == "admission"
    options = workflow[True]["workflow_dispatch"]["inputs"]["action"]["options"]
    assert "private-input-access-diagnose" in options
    assert "recover-private-input" in options
    steps = jobs["private_stage"]["steps"]
    intent_step = next(step for step in steps if step.get("id") == "stage_intent")
    assert stage.RECOVERY_INTENT in intent_step["with"]["name"]
    secret_reference = "${{ secrets.MFDATA_TAGGING_PILOT_BUNDLE_B64 }}"
    bound_steps = [step for step in steps if secret_reference in str(step)]
    assert len(bound_steps) == 2
    assert {step["name"] for step in bound_steps} == {
        "Prepare fixed private input intent before WIF",
        "Upload exact held private input once through WIF",
    }
    assert all("if" not in step for step in bound_steps)
    assert secret_reference not in str(jobs["admission"])
    assert secret_reference not in str(jobs["setup"])
    preflight = next(
        step for step in jobs["setup"]["steps"]
        if step.get("name") == "Probe only exact private input metadata through WIF"
    )
    assert preflight["if"] == "inputs.action == 'private-input-preflight'"
    assert secret_reference not in str(preflight)
    diagnose = next(
        step for step in jobs["setup"]["steps"]
        if step.get("name") == "Diagnose exact private input create access without bundle"
    )
    assert diagnose["if"] == "inputs.action == 'private-input-access-diagnose'"
    assert secret_reference not in str(diagnose)


def environment(raw):
    return {
        "GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "trillionlane/tlws-mfindia",
        "GITHUB_REPOSITORY_ID": "1403671867", "GITHUB_REF": "refs/heads/main",
        "GITHUB_RUN_ATTEMPT": "1", "GITHUB_WORKFLOW_REF": stage.setup.WORKFLOW,
        "GITHUB_SHA": "a" * 40, "TAGGING_CURRENT_MAIN": "a" * 40,
        "EXPECTED_WIF_ACCOUNT": stage.tagging.DEPLOYER,
        "EXPECTED_WIF_PROVIDER": stage.tagging.PROVIDER,
        "GH_TOKEN": "fake-github-token", "STAGE_INTENT_ARTIFACT_ID": "123456",
        stage.SECRET: base64.b64encode(raw).decode(),
    }


class Raw:
    def __init__(self, value):
        self.value = value

    def read(self, limit, decode_content=False):
        assert limit in (16386, 1048577)
        assert decode_content is True
        return self.value


class Response:
    def __init__(self, status, value, headers=None):
        self.status_code = status
        self.headers = headers or {}
        self.raw = Raw(value if type(value) is bytes else stage.tagging.canonical(value))

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None


class Github:
    def __init__(self, count=0):
        self.count = count

    def get(self, url, **kwargs):
        assert url == stage.ARTIFACTS_URL
        assert kwargs["allow_redirects"] is False
        return Response(200, {"total_count": self.count, "artifacts": [
            {"name": stage.INTENT} for _ in range(self.count)
        ]})


class RecoveryGithub:
    def __init__(self, *, recovery_count=0, failed_status="completed", old_id=None):
        self.recovery_count = recovery_count
        self.failed_status = failed_status
        self.old_id = stage.FAILED_STAGE_INTENT_ID if old_id is None else old_id
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(url)
        assert kwargs["allow_redirects"] is False
        if url == stage.RECOVERY_ARTIFACTS_URL:
            return Response(200, {"total_count": self.recovery_count, "artifacts": [
                {"name": stage.RECOVERY_INTENT} for _ in range(self.recovery_count)
            ]})
        if url == stage.FAILED_STAGE_RUN_URL:
            return Response(200, {
                "id": stage.FAILED_STAGE_RUN, "run_attempt": 1,
                "status": self.failed_status, "conclusion": "failure",
                "head_sha": stage.FAILED_STAGE_SOURCE,
            })
        assert url == stage.ARTIFACTS_URL
        return Response(200, {"total_count": 1, "artifacts": [
            {"name": stage.INTENT, "id": self.old_id}
        ]})


class GCS:
    def __init__(self, raw, *, pre_status=404, post_status=200):
        self.raw = raw
        self.pre_status = pre_status
        self.post_status = post_status
        self.calls = []
        self.trust_env = False

    def mount(self, *_):
        pass

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        assert kwargs["allow_redirects"] is False
        assert kwargs["headers"]["Authorization"] == "Bearer fixed-token"
        if len(self.calls) == 1:
            assert (method, url, kwargs["params"]) == ("GET", stage.OBJECT_URL, None)
            return Response(self.pre_status, {})
        if len(self.calls) == 2:
            assert (method, url, kwargs["params"]) == (
                "POST", stage.UPLOAD_URL, {"uploadType": "multipart", "ifGenerationMatch": "0"}
            )
            assert self.raw in kwargs["data"]
            assert b'"temporaryHold":true' in kwargs["data"]
            return Response(self.post_status, self.metadata())
        if len(self.calls) == 3:
            assert kwargs["params"] == {"generation": "123"}
            return Response(200, self.metadata())
        assert len(self.calls) == 4 and kwargs["params"] == {"generation": "123", "alt": "media"}
        return Response(200, self.raw)

    def metadata(self):
        return {"bucket": stage.BUCKET, "name": stage.NAME, "generation": "123",
                "size": str(stage.SIZE), "temporaryHold": True}


@pytest.fixture
def synthetic(monkeypatch):
    class HistoricalClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 30, tzinfo=timezone.utc).astimezone(tz)

    # Fake private data/transport tests replay the original window, never renew it.
    monkeypatch.setattr(stage, "datetime", HistoricalClock)
    raw = b"fixed synthetic private input"
    monkeypatch.setattr(stage, "SIZE", len(raw))
    monkeypatch.setattr(stage, "DIGEST", hashlib.sha256(raw).hexdigest())
    monkeypatch.setattr(stage, "ENCODED_SIZE", len(base64.b64encode(raw)))
    return raw


def test_prepare_and_exact_held_generation_readback_no_raw_artifact(tmp_path, synthetic):
    env = environment(synthetic)
    assert stage.prepare(tmp_path, env, Github())["state"] == "STAGE_INTENT_PREPARED"
    assert json.loads((tmp_path / "STAGE_INTENT.json").read_bytes())["sha256"] == stage.DIGEST
    gcs = GCS(synthetic)
    result = stage.execute(tmp_path, env, gcs, "fixed-token")
    assert result["state"] == "PRIVATE_INPUT_HELD_READBACK_CONFIRMED"
    assert result["generation"] == "123"
    assert [call[0] for call in gcs.calls] == ["GET", "POST", "GET", "GET"]
    assert all(synthetic not in path.read_bytes() for path in tmp_path.glob("*.json"))


def test_existing_intent_or_secret_tamper_stops_before_wif(tmp_path, synthetic):
    env = environment(synthetic)
    with pytest.raises(ValueError, match="PRIOR_STAGE_INTENT_INSPECT_ONLY"):
        stage.prepare(tmp_path, env, Github(1))
    assert not list(tmp_path.iterdir())
    env[stage.SECRET] = base64.b64encode(b"tampered").decode()
    with pytest.raises(ValueError, match="PRIVATE_SECRET_BOUND"):
        stage.prepare(tmp_path, env, Github())
    assert not list(tmp_path.iterdir())


def test_preupload_denial_has_no_post_or_submission(tmp_path, synthetic):
    env = environment(synthetic)
    stage.prepare(tmp_path, env, Github())
    gcs = GCS(synthetic, pre_status=403)
    with pytest.raises(ValueError, match="GCS_HTTP_403"):
        stage.execute(tmp_path, env, gcs, "fixed-token")
    assert len(gcs.calls) == 1
    assert not (tmp_path / "STAGE_SUBMISSION_STARTED.json").exists()


def test_read_only_probe_needs_no_secret_and_consumes_no_intent(tmp_path, synthetic):
    env = environment(synthetic)
    del env[stage.SECRET]
    gcs = GCS(synthetic)
    assert stage.preflight(tmp_path, env, gcs, "fixed-token") == {
        "state": "ABSENT_GET_ALLOWED", "name": stage.NAME,
    }
    assert [call[0] for call in gcs.calls] == ["GET"]
    assert not (tmp_path / "STAGE_INTENT.json").exists()


def test_read_only_probe_403_records_fixed_reason_without_stage(tmp_path, synthetic):
    env = environment(synthetic)
    del env[stage.SECRET]
    gcs = GCS(synthetic, pre_status=403)
    with pytest.raises(ValueError, match="GCS_HTTP_403"):
        stage.preflight(tmp_path, env, gcs, "fixed-token")
    assert json.loads((tmp_path / "PRIVATE_INPUT_PROBE.json").read_bytes()) == {
        "state": "GET_INCONCLUSIVE", "reason": "GCS_HTTP_403", "name": stage.NAME,
    }
    assert [call[0] for call in gcs.calls] == ["GET"]
    assert not (tmp_path / "STAGE_INTENT.json").exists()


def test_read_only_probe_does_not_retain_malformed_response(tmp_path, synthetic):
    class Malformed(GCS):
        def request(self, method, url, **kwargs):
            self.calls.append((method, url, kwargs))
            return Response(200, b"private error text")

    env = environment(synthetic)
    del env[stage.SECRET]
    with pytest.raises(ValueError):
        stage.preflight(tmp_path, env, Malformed(synthetic), "fixed-token")
    observed = (tmp_path / "PRIVATE_INPUT_PROBE.json").read_bytes()
    assert b"private error text" not in observed
    assert json.loads(observed)["reason"] == "GCS_RESPONSE_INCONCLUSIVE"


def test_exact_access_diagnose_uses_same_principal_and_no_bundle(tmp_path, synthetic):
    env = environment(synthetic)
    del env[stage.SECRET]
    calls = []

    def fake_run(argv):
        calls.append(argv)
        return 0, stage.tagging.canonical({
            "overallAccessState": "CANNOT_ACCESS", "accessTuple": {
                "principal": stage.tagging.DEPLOYER,
                "fullResourceName": stage.FULL_OBJECT_RESOURCE,
                "permission": "storage.objects.create",
            },
        })

    result = stage.access_diagnose(tmp_path, env, fake_run)
    assert result["access"] == "CANNOT_ACCESS"
    argv = calls[0]
    assert argv[:4] == ["gcloud", "policy-troubleshoot", "iam", stage.FULL_OBJECT_RESOURCE]
    assert "--principal-email=" + stage.tagging.DEPLOYER in argv
    assert "--resource-name=" + stage.CONDITION_OBJECT_NAME in argv
    assert "--permission=storage.objects.create" in argv
    assert synthetic not in (tmp_path / "PRIVATE_INPUT_ACCESS.json").read_bytes()


def test_access_diagnose_failure_is_fixed_inconclusive_no_raw(tmp_path, synthetic):
    env = environment(synthetic)
    del env[stage.SECRET]

    def fake_run(argv):
        return 1, b"private policy details"

    with pytest.raises(ValueError, match="ACCESS_DIAGNOSE_INCONCLUSIVE"):
        stage.access_diagnose(tmp_path, env, fake_run)
    observed = (tmp_path / "PRIVATE_INPUT_ACCESS.json").read_bytes()
    assert json.loads(observed)["state"] == "ACCESS_DIAGNOSE_INCONCLUSIVE"
    assert b"private policy details" not in observed and b"secret" not in observed


def test_policy_query_caps_stdout_and_discards_stderr():
    good = [
        sys.executable, "-c",
        "import sys; sys.stderr.buffer.write(b'private stderr'); "
        "sys.stdout.buffer.write(b'{}')",
    ]
    assert stage.bounded_policy_query(good, cap=32, timeout=3) == (0, b"{}")
    overflow = [
        sys.executable, "-c",
        "import sys,time; sys.stdout.buffer.write(b'x'*131072); "
        "sys.stdout.buffer.flush(); time.sleep(10)",
    ]
    with pytest.raises(ValueError, match="ACCESS_DIAGNOSE_INCONCLUSIVE"):
        stage.bounded_policy_query(overflow, cap=1024, timeout=3)


def test_policy_query_timeout_kills_child():
    sleeper = [sys.executable, "-c", "import time; time.sleep(10)"]
    with pytest.raises(ValueError, match="ACCESS_DIAGNOSE_INCONCLUSIVE"):
        stage.bounded_policy_query(sleeper, cap=1024, timeout=0.1)


def test_policy_query_default_one_mib_cap():
    overflow = [
        sys.executable, "-c",
        "import sys,time; sys.stdout.buffer.write(b'x'*2097152); "
        "sys.stdout.buffer.flush(); time.sleep(10)",
    ]
    with pytest.raises(ValueError, match="ACCESS_DIAGNOSE_INCONCLUSIVE"):
        stage.bounded_policy_query(overflow, timeout=3)


def test_access_diagnose_only_can_access_returns_success(monkeypatch, tmp_path):
    monkeypatch.setattr(stage, "access_diagnose", lambda *_: {
        "state": "ACCESS_DIAGNOSED_POLICY_MODEL_ONLY", "access": "CANNOT_ACCESS",
    })
    assert stage.main(["--mode", "access-diagnose", "--output", str(tmp_path)]) == 1
    monkeypatch.setattr(stage, "access_diagnose", lambda *_: {
        "state": "ACCESS_DIAGNOSED_POLICY_MODEL_ONLY", "access": "CAN_ACCESS",
    })
    assert stage.main(["--mode", "access-diagnose", "--output", str(tmp_path)]) == 0


def test_postupload_uncertainty_is_spent_and_no_retry(tmp_path, synthetic):
    env = environment(synthetic)
    stage.prepare(tmp_path, env, Github())
    gcs = GCS(synthetic, post_status=503)
    with pytest.raises(ValueError, match="GCS_HTTP_503"):
        stage.execute(tmp_path, env, gcs, "fixed-token")
    assert len(gcs.calls) == 2
    assert (tmp_path / "STAGE_SUBMISSION_STARTED.json").exists()
    assert not (tmp_path / "STAGE_RECEIPT.json").exists()
    assert json.loads((tmp_path / "STAGE_STOP.json").read_bytes()) == {
        "state": "STAGE_STOP_INSPECT_ONLY", "phase": "CREATE_POST",
        "failure_class": "HTTP_STATUS", "http_status": 503,
        "name": stage.NAME, "recovery_of_run": None,
    }


def test_fresh_operation_recovery_is_disabled_before_history_or_upload(tmp_path, synthetic):
    env = environment(synthetic)
    github = RecoveryGithub()
    with pytest.raises(ValueError, match="FRESH_OPERATION_NO_RECOVERY"):
        stage.prepare(tmp_path, env, github, recovery=True)
    with pytest.raises(ValueError, match="FRESH_OPERATION_NO_RECOVERY"):
        stage.execute(tmp_path, env, GCS(synthetic), "fixed-token", recovery=True)
    assert github.calls == []
    assert not list(tmp_path.iterdir())


@pytest.mark.skipif(not stage.RECOVERY_ENABLED, reason="fresh operation has no spent staging lineage")
@pytest.mark.parametrize("github", [
    RecoveryGithub(recovery_count=1), RecoveryGithub(failed_status="in_progress"),
    RecoveryGithub(old_id=1),
])
def test_recovery_rejects_duplicate_or_unproven_predecessor(tmp_path, synthetic, github):
    with pytest.raises(ValueError):
        stage.prepare(tmp_path, environment(synthetic), github, recovery=True)
    assert not list(tmp_path.iterdir())


@pytest.mark.skipif(not stage.RECOVERY_ENABLED, reason="fresh operation has no spent staging lineage")
def test_recovery_http_failure_only_records_allowlisted_phase_status(tmp_path, synthetic):
    env = environment(synthetic)
    stage.prepare(tmp_path, env, RecoveryGithub(), recovery=True)
    with pytest.raises(ValueError, match="GCS_HTTP_403"):
        stage.execute(tmp_path, env, GCS(synthetic, post_status=403), "fixed-token", recovery=True)
    stop = json.loads((tmp_path / "STAGE_STOP.json").read_bytes())
    assert stop == {
        "state": "STAGE_STOP_INSPECT_ONLY", "phase": "CREATE_POST",
        "failure_class": "HTTP_STATUS", "http_status": 403,
        "name": stage.NAME, "recovery_of_run": stage.FAILED_STAGE_RUN,
    }
    assert synthetic not in (tmp_path / "STAGE_STOP.json").read_bytes()
    assert not (tmp_path / "STAGE_RECEIPT.json").exists()


@pytest.mark.skipif(not stage.RECOVERY_ENABLED, reason="fresh operation has no spent staging lineage")
def test_recovery_transport_uncertainty_has_no_raw_diagnostic_or_retry(tmp_path, synthetic):
    class TimeoutGCS(GCS):
        def request(self, method, url, **kwargs):
            if len(self.calls) == 1:
                self.calls.append((method, url, kwargs))
                raise requests.exceptions.Timeout("private input and token text")
            return super().request(method, url, **kwargs)

    env = environment(synthetic)
    stage.prepare(tmp_path, env, RecoveryGithub(), recovery=True)
    gcs = TimeoutGCS(synthetic)
    with pytest.raises(requests.exceptions.Timeout):
        stage.execute(tmp_path, env, gcs, "fixed-token", recovery=True)
    assert [call[0] for call in gcs.calls] == ["GET", "POST"]
    observed = (tmp_path / "STAGE_STOP.json").read_bytes()
    assert json.loads(observed)["failure_class"] == "TRANSPORT_TIMEOUT"
    assert b"private input" not in observed and b"token" not in observed
    assert (tmp_path / "STAGE_SUBMISSION_STARTED.json").exists()
    assert not (tmp_path / "STAGE_RECEIPT.json").exists()


def test_missing_durable_intent_id_and_mismatched_intent_prevent_upload(tmp_path, synthetic):
    env = environment(synthetic)
    stage.prepare(tmp_path, env, Github())
    env["STAGE_INTENT_ARTIFACT_ID"] = ""
    with pytest.raises(ValueError, match="STAGE_INTENT_NOT_DURABLE"):
        stage.execute(tmp_path, env, GCS(synthetic), "fixed-token")
    env["STAGE_INTENT_ARTIFACT_ID"] = "123456"
    (tmp_path / "STAGE_INTENT.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="STAGE_INTENT_MISMATCH"):
        stage.execute(tmp_path, env, GCS(synthetic), "fixed-token")


def test_request_transport_rejects_other_gcs_paths(synthetic):
    with pytest.raises(ValueError, match="STAGE_URL_FORBIDDEN"):
        stage.request(GCS(synthetic), "fixed-token", "POST", stage.UPLOAD_URL + "/other",
                      params={"uploadType": "multipart", "ifGenerationMatch": "0"})


@pytest.mark.parametrize("at", ["2027-01-01T00:00:00+00:00", "2027-01-01T00:00:01+00:00"])
def test_expired_private_stage_stops_before_history_or_intent(tmp_path, monkeypatch, at):
    class ExpiredClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.fromisoformat(at).astimezone(tz)

    class NoHTTP:
        def get(self, *args, **kwargs):
            raise AssertionError("expired pilot must stop before history or upload")

    monkeypatch.setattr(stage, "datetime", ExpiredClock)
    with pytest.raises(ValueError, match="^PILOT_WINDOW_CLOSED$"):
        stage.check_no_prior({"GH_TOKEN": "fixed-test-token"}, NoHTTP())
    assert not list(tmp_path.iterdir())
