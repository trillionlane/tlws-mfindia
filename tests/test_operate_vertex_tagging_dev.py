"""Synthetic, provider-free protected WIF launch contract tests."""

import base64
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import operate_vertex_tagging_dev as op  # noqa: E402


SOURCE = "b" * 40
CONFIG = op.canonical({"os": "linux", "architecture": "amd64", "config": {
    "Labels": {"org.opencontainers.image.revision": SOURCE}
}})
PLATFORM = op.canonical({
    "mediaType": "application/vnd.oci.image.manifest.v1+json",
    "config": {"mediaType": "application/vnd.oci.image.config.v1+json",
               "digest": "sha256:" + op.sha(CONFIG), "size": len(CONFIG)},
})
INDEX = op.canonical({
    "mediaType": "application/vnd.oci.image.index.v1+json",
    "manifests": [{"mediaType": "application/vnd.oci.image.manifest.v1+json",
                   "digest": "sha256:" + op.sha(PLATFORM), "size": len(PLATFORM),
                   "platform": {"os": "linux", "architecture": "amd64"}}],
})
CHAIN = {k: base64.b64encode(v).decode() for k, v in
         (("index", INDEX), ("platform", PLATFORM), ("config", CONFIG))}
IMAGE = "asia-south1-docker.pkg.dev/trillionlane-dev/tlws-mf-data-dev/mfdataindia@sha256:" + op.sha(INDEX)
PROVIDER = op.PROVIDER


def test_workflow_exports_current_main_to_same_step_validator(tmp_path):
    workflow = (Path(__file__).resolve().parents[1] / ".github/workflows/operate-vertex-tagging-dev.yml")
    lines = workflow.read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if 'TAGGING_CURRENT_MAIN="$(gh api ' in line)
    shell = "\n".join(line.strip() for line in lines[start:start + 4])
    shell = shell.replace(
        "gh api repos/trillionlane/tlws-mfindia/branches/main --jq .commit.sha",
        f"printf %s {SOURCE}",
    )
    shell += "\n" + shlex.quote(sys.executable) + (
        " -c 'import os; assert os.environ[\"TAGGING_CURRENT_MAIN\"] == "
        "os.environ[\"GITHUB_SHA\"]'"
    )
    github_env = tmp_path / "github-env"
    subprocess.run(
        ["bash", "-c", "set -euo pipefail\n" + shell],
        check=True,
        env={**os.environ, "GITHUB_SHA": SOURCE, "GITHUB_ENV": str(github_env)},
    )
    assert github_env.read_text() == f"TAGGING_CURRENT_MAIN={SOURCE}\n"


def template(source):
    return op.observed_template(IMAGE, source)


def test_create_and_observed_template_are_distinct_exact_shapes():
    request = op.request_template(IMAGE, SOURCE)
    observed = template(SOURCE)
    assert request["template"].get("executionEnvironment") is None
    assert observed["template"]["executionEnvironment"] == "EXECUTION_ENVIRONMENT_GEN2"
    assert request["template"]["containers"][0]["args"] == ["--help"]
    assert not any("volume" in key.lower() or "mount" in key.lower()
                   for key in op.canonical(request).decode().split('"'))
    assert op.sha(op.canonical(request)) != op.sha(op.canonical(observed))


def ready(now=None):
    now = now or datetime.now(timezone.utc)
    source = SOURCE
    return {
        "format": "mfdata-two-fund-tagging-ready-v1", "operation_id": op.OPERATION,
        "job": op.JOB, "job_uid": "uid-fixed", "job_etag": '"etag-fixed"',
        "source_commit": source, "image": IMAGE, "identity": op.WORKER,
        "job_template_sha256": op.sha(op.canonical(template(source))),
        "binding_generation": "123", "binding_size": 1200, "binding_sha256": "c" * 64,
        "private_input_generation": "456", "private_input_size": 13585,
        "private_input_sha256": op.PRIVATE_BUNDLE_SHA256,
        "start_window_start": (now - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "start_window_end": (now + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "spend_decision_sha256": "d" * 64, "prefix_unused": True,
        "wif_provider": PROVIDER,
        "image_chain": CHAIN, "runtime_source_commit": source,
    }


def env(value):
    return {
        "APPROVED_TAGGING_READY_SHA256": op.sha(op.canonical(value)),
        "GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "trillionlane/tlws-mfindia",
        "GITHUB_REPOSITORY_ID": "1403671867", "GITHUB_REF": "refs/heads/main",
        "GITHUB_RUN_ATTEMPT": "1", "GITHUB_WORKFLOW_REF": op.WORKFLOW,
        "GITHUB_SHA": value["source_commit"], "TAGGING_CURRENT_MAIN": value["source_commit"],
        "EXPECTED_WIF_ACCOUNT": op.DEPLOYER, "EXPECTED_PROJECT": op.PROJECT,
        "EXPECTED_WIF_PROVIDER": PROVIDER,
    }


class Cloud:
    def __init__(self, value):
        self.ready = value
        self.posts = []
        self.creates = []
        self.job = {
            "name": op.JOB, "uid": value["job_uid"], "etag": value["job_etag"],
            "template": template(value["runtime_source_commit"]),
        }
        self.executions = {}
        self.reservation = {"$absent": True}
        self.execution_receipt = {"$absent": True}
        self.fail_create = False
        self.run_response = {"name": "projects/trillionlane-dev/locations/asia-south1/operations/abc123"}

    def request(self, method, url, *, params=None, raw=None):
        if method == "GET" and url == op.JOB_URL:
            return self.job
        if method == "GET" and url == op.JOB_URL + "/executions":
            return self.executions
        if method == "POST" and url == op.JOB_URL + ":run":
            self.posts.append((url, json.loads(raw)))
            return self.run_response
        raise AssertionError((method, url, params, raw))

    def object_metadata(self, name, generation):
        if name == op.RESERVATION:
            return self.reservation
        if name == op.EXECUTION_RECEIPT:
            return self.execution_receipt
        prefix = "private_input" if name == op.PRIVATE_INPUT else "binding"
        return {
            "bucket": op.BUCKET, "name": name,
            "generation": self.ready[prefix + "_generation"],
            "size": str(self.ready[prefix + "_size"]), "temporaryHold": True,
        }

    def create_held(self, name, value):
        if self.fail_create:
            raise TimeoutError("uncertain create")
        self.creates.append((name, value))
        return "789"


def test_ready_requires_exact_protected_context_before_wif():
    value = ready()
    raw = op.canonical(value)
    assert op.validate(raw, op.sha(raw), env(value), datetime.now(timezone.utc)) == value
    for changed in ({"GITHUB_REF": "refs/heads/feature"}, {"GITHUB_WORKFLOW_REF": "other"},
                    {"APPROVED_TAGGING_READY_SHA256": "0" * 64}, {"EXPECTED_WIF_PROVIDER": "other"}):
        with pytest.raises(ValueError):
            op.validate(raw, op.sha(raw), {**env(value), **changed}, datetime.now(timezone.utc))
    with pytest.raises(ValueError):
        op.validate(raw, op.sha(raw), env(value), datetime.now(timezone.utc) + timedelta(hours=1))
    wrong_project = {**value, "wif_provider": PROVIDER.replace("135678656281", "123456")}
    wrong_raw = op.canonical(wrong_project)
    with pytest.raises(ValueError, match="TAGGING_READY_INVALID"):
        op.validate(wrong_raw, op.sha(wrong_raw), env(wrong_project), datetime.now(timezone.utc))


def test_image_chain_requires_exact_index_child_config_and_source():
    value = ready()
    assert op.execution_image(value).endswith("@sha256:" + op.sha(PLATFORM))
    for changed in (
        {"image": value["image"].removesuffix(op.sha(INDEX)) + "0" * 64},
        {"runtime_source_commit": "0" * 40},
        {"image_chain": {**CHAIN, "platform": base64.b64encode(b"{}").decode()}},
    ):
        with pytest.raises(ValueError, match="IMAGE_CHAIN_INVALID"):
            op.execution_image({**value, **changed})


def test_current_observer_can_verify_exact_older_runtime_image_without_relabelling():
    value = ready()
    value["source_commit"] = "a" * 40
    value["job_template_sha256"] = op.sha(op.canonical(template(SOURCE)))
    raw = op.canonical(value)
    assert op.validate(raw, op.sha(raw), env(value), datetime.now(timezone.utc)) == value
    op.verify_ready(Cloud(value), value)


def test_one_launch_reserves_before_post_and_never_uses_old_job(tmp_path):
    value = ready()
    cloud = Cloud(value)
    assert op.launch(cloud, value, tmp_path / "outcome")["state"] == "RUNJOB_OPERATION_OBSERVED"
    observation = json.loads((tmp_path / "outcome" / "OBSERVATION.json").read_bytes())
    assert observation["fields"]["name"] == {"present": True, "type": "str"}
    assert "abc123" not in json.dumps(observation)
    assert [name for name, _ in cloud.creates] == [op.RESERVATION, op.EXECUTION_RECEIPT]
    assert cloud.posts[0][0] == op.JOB_URL + ":run"


@pytest.mark.parametrize("drift", ["template", "mount", "request_pin", "execution", "reservation", "receipt"])
def test_prelaunch_drift_stops_before_reservation_or_runjob(drift, tmp_path):
    value = ready()
    cloud = Cloud(value)
    if drift == "template":
        cloud.job["template"]["template"]["containers"][0]["args"] = ["--bad"]
    elif drift == "mount":
        cloud.job["template"]["template"]["volumes"] = [{"name": "stale"}]
        value["job_template_sha256"] = op.sha(op.canonical(cloud.job["template"]))
    elif drift == "request_pin":
        value["job_template_sha256"] = op.sha(op.canonical(op.request_template(IMAGE, SOURCE)))
    elif drift == "execution":
        cloud.executions = {"executions": [{"name": "used"}]}
    elif drift == "reservation":
        cloud.reservation = {"name": op.RESERVATION}
    else:
        cloud.execution_receipt = {"name": op.EXECUTION_RECEIPT}
    with pytest.raises(ValueError):
        op.launch(cloud, value, tmp_path / "outcome")
    assert cloud.creates == [] and cloud.posts == []


def test_uncertain_reservation_never_calls_runjob(tmp_path):
    value = ready()
    cloud = Cloud(value)
    cloud.fail_create = True
    assert op.launch(cloud, value, tmp_path / "outcome")["state"] == "RESERVATION_UNCONFIRMED_NO_RUNJOB"
    assert cloud.posts == []


def test_malformed_runjob_response_is_unknown_and_never_replayed(tmp_path):
    value = ready()
    cloud = Cloud(value)
    cloud.run_response = {"unexpected": True}
    assert op.launch(cloud, value, tmp_path / "outcome")["state"] == "RUNJOB_OUTCOME_UNKNOWN_INSPECT_ONLY"
    observation = json.loads((tmp_path / "outcome" / "OBSERVATION.json").read_bytes())
    assert observation["fields"]["name"] == {"present": False, "type": "absent"}
    assert "unexpected" not in json.dumps(observation)
    assert len(cloud.posts) == 1
    assert [name for name, _ in cloud.creates] == [op.RESERVATION]


def test_uncertain_runjob_transport_retains_redacted_shape_and_never_replays(tmp_path):
    value = ready()
    cloud = Cloud(value)
    cloud.run_response = TimeoutError("private upstream body")
    original = cloud.request

    def request(method, url, *, params=None, raw=None):
        if method == "POST":
            cloud.posts.append((url, json.loads(raw)))
            raise cloud.run_response
        return original(method, url, params=params, raw=raw)

    cloud.request = request
    assert op.launch(cloud, value, tmp_path / "outcome")["state"] == "RUNJOB_OUTCOME_UNKNOWN_INSPECT_ONLY"
    observation = (tmp_path / "outcome" / "OBSERVATION.json").read_bytes()
    assert b"NoneType" in observation
    assert b"private upstream body" not in observation
    assert len(cloud.posts) == 1
