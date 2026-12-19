"""Provider-free fixed private staging and no-retry boundary tests."""

import base64
import hashlib
import json
from pathlib import Path
import sys

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import stage_vertex_tagging_private_dev as stage  # noqa: E402


def test_private_secret_only_referenced_in_dedicated_environment_stage():
    workflow = yaml.safe_load(
        (Path(__file__).resolve().parents[1] / ".github/workflows/setup-vertex-tagging-dev.yml").read_text()
    )
    jobs = workflow["jobs"]
    assert jobs["setup"]["environment"] == "mf-data-dev"
    assert jobs["setup"]["if"] == "inputs.action != 'stage-private-input'"
    assert jobs["private_stage"]["environment"] == "mf-data-tagging-private-dev"
    assert jobs["private_stage"]["if"] == "inputs.action == 'stage-private-input'"
    assert jobs["admission"].get("environment") is None
    assert jobs["private_stage"]["needs"] == "admission"
    steps = jobs["private_stage"]["steps"]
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


def test_postupload_uncertainty_is_spent_and_no_retry(tmp_path, synthetic):
    env = environment(synthetic)
    stage.prepare(tmp_path, env, Github())
    gcs = GCS(synthetic, post_status=503)
    with pytest.raises(ValueError, match="GCS_HTTP_503"):
        stage.execute(tmp_path, env, gcs, "fixed-token")
    assert len(gcs.calls) == 2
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
