"""Synthetic provider only. Never invoke credentials, HTTP or Cloud Run."""

from copy import deepcopy
import importlib
import json
from pathlib import Path
import sys

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
sys.path.insert(0, str(SCRIPTS))
p = importlib.import_module("private_tag_readback")
w = importlib.import_module("verify_tags_private_dev")

OLD = (
    "asia-south1-docker.pkg.dev/trillionlane-dev/tlws-mf-data-dev/mfdataindia@sha256:"
    + "1" * 64
)
LIVE = OLD[:-64] + "2" * 64
SNAPSHOT = "a" * 64
EXECUTION = p.JOB + "/executions/test-one"


@pytest.fixture(autouse=True)
def no_live(monkeypatch):
    import subprocess
    import socket

    def forbidden(*args, **kwargs):
        raise AssertionError("LIVE_OPERATION_FORBIDDEN")

    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)


def job(image=OLD):
    return {
        "name": p.JOB,
        "uid": "job-uid",
        "etag": "etag1",
        "generation": "1",
        "observedGeneration": "1",
        "reconciling": False,
        "terminalCondition": {"state": "CONDITION_SUCCEEDED"},
        "executionCount": 0,
        "labels": {"preserve": "yes"},
        "template": {
            "parallelism": 1,
            "taskCount": 1,
            "template": {
                "serviceAccount": p.RUNTIME,
                "maxRetries": 0,
                "timeout": "120s",
                "executionEnvironment": "EXECUTION_ENVIRONMENT_GEN2",
                "vpcAccess": {
                    "egress": "ALL_TRAFFIC",
                    "networkInterfaces": [
                        {"network": "existing", "subnetwork": "existing"}
                    ],
                },
                "containers": [
                    {
                        "name": "smoke",
                        "command": ["/app/.venv/bin/python"],
                        "args": p.BASE_ARGS,
                        "image": image,
                        "resources": {"limits": {"cpu": "1", "memory": "512Mi"}},
                        "env": [
                            {
                                "name": "MFDATAINDIA_PRIVATE_BASE_URL",
                                "value": "https://mf-existing.a.run.app",
                            },
                            {
                                "name": "MFDATAINDIA_PRIVATE_AUDIENCE",
                                "value": "https://mf-existing.a.run.app",
                            },
                        ],
                    }
                ],
            },
        },
    }


def execution(task):
    result = {
        "name": EXECUTION,
        "uid": "execution-uid",
        "job": p.JOB,
        "completionTime": "2026-12-12T12:00:00Z",
        "conditions": [{"type": "Completed", "state": "CONDITION_SUCCEEDED"}],
        "taskCount": 1,
        "succeededCount": 1,
        "template": deepcopy(task),
    }
    result["template"]["containers"][0]["args"] = p.BASE_ARGS + [
        "--require-tags",
        "--expected-tag-snapshot",
        SNAPSHOT,
    ]
    return result


class Fake:
    def __init__(self, image=OLD):
        self.job = job(image)
        self.calls, self.main_calls, self.logs = [], 0, 0
        self.hook = None
        self.finished = None
        self.polls = []

    def check_main(self):
        self.main_calls += 1
        if self.hook:
            self.hook(self, "main")

    def verify_serving_image(self, image):
        assert image == LIVE
        return {"image": LIVE, "resolved_image": LIVE, "git_sha": "b" * 40}

    def verify_logs(self, name):
        assert name == EXECUTION
        if self.hook:
            self.hook(self, "logs")
        self.logs += 1

    def request(self, method, url, body=None):
        self.calls.append((method, url, body))
        if self.hook:
            self.hook(self, method)
        if method == "PATCH":
            desired = json.loads(body)
            assert desired["etag"] == self.job["etag"]
            self.job = desired
            self.job.update(etag="etag2", generation="2", observedGeneration="2")
            return {
                "name": p.PARENT + "/operations/patch-one",
                "done": True,
                "response": dict(
                    self.job, **{"@type": "type.googleapis.com/google.cloud.run.v2.Job"}
                ),
            }
        if method == "POST":
            request = json.loads(body)
            assert request["etag"] == self.job["etag"]
            assert request["overrides"]["containerOverrides"][0][
                "args"
            ] == p.BASE_ARGS + ["--require-tags", "--expected-tag-snapshot", SNAPSHOT]
            self.finished = execution(self.job["template"]["template"])
            self.job["executionCount"] += 1
            self.job["latestCreatedExecution"] = {"name": EXECUTION}
            return {
                "name": p.PARENT + "/operations/run-one",
                "done": True,
                "response": dict(
                    self.finished,
                    **{"@type": "type.googleapis.com/google.cloud.run.v2.Execution"},
                ),
            }
        if url == p.RUN + p.JOB:
            return deepcopy(self.job)
        if url == p.RUN + p.SERVICE:
            return {
                "name": p.SERVICE,
                "etag": "service-etag",
                "reconciling": False,
                "terminalCondition": {"state": "CONDITION_SUCCEEDED"},
                "ingress": "INGRESS_TRAFFIC_INTERNAL_ONLY",
                "uri": "https://mf-existing.a.run.app",
                "trafficStatuses": [
                    {"revision": "tlws-mf-data-dev-existing", "percent": 100}
                ],
            }
        if "/revisions/" in url:
            return {
                "name": p.SERVICE + "/revisions/tlws-mf-data-dev-existing",
                "uid": "revision-uid",
                "reconciling": False,
                "terminalCondition": {"state": "CONDITION_SUCCEEDED"},
                "containers": [{"image": LIVE}],
            }
        if url.startswith("https://iam.googleapis.com/"):
            return {
                "email": p.RUNTIME,
                "projectId": "trillionlane-dev",
                "disabled": False,
                "uniqueId": "sa-uid",
            }
        if ":getIamPolicy" in url:
            return {
                "version": 3,
                "etag": "iam-etag",
                "bindings": [
                    {
                        "role": "roles/run.invoker",
                        "members": ["serviceAccount:" + p.RUNTIME],
                    }
                ],
            }
        if url == p.RUN + p.JOB + "/executions?pageSize=100":
            return {"executions": [deepcopy(self.finished)] if self.finished else []}
        if url == p.RUN + EXECUTION:
            return deepcopy(self.polls.pop(0) if self.polls else self.finished)
        if "/tasks?" in url:
            return {
                "tasks": [
                    {
                        "name": EXECUTION + "/tasks/task-one",
                        "uid": "task-uid",
                        "execution": EXECUTION,
                        "job": p.JOB,
                        "index": 0,
                        "retried": 0,
                        "maxRetries": 0,
                        "timeout": "120s",
                        "containers": deepcopy(self.finished["template"]["containers"]),
                        "completionTime": "2026-12-12T12:00:00Z",
                        "lastAttemptResult": {"exitCode": 0},
                    }
                ]
            }
        raise AssertionError("UNRECOGNIZED_PROVIDER_REQUEST")


def controller(tmp_path, fake=None, **kwargs):
    fake = fake or Fake()
    return p.Controller(
        fake, p.Receipt(tmp_path / "receipt"), SNAPSHOT, sleep=lambda _: None, **kwargs
    ), fake


@pytest.mark.parametrize("image,patches", [(OLD, 1), (LIVE, 0)])
def test_full_path_only_image_or_no_diff(tmp_path, image, patches):
    c, f = controller(tmp_path, Fake(image))
    before = deepcopy(f.job)
    result = c.run()
    assert result["state"] == "READBACK_PASSED" and result["endpoints"] == 7
    assert result["serving_source_sha"] == "b" * 40
    assert sum(x[0] == "PATCH" for x in f.calls) == patches
    assert sum(x[0] == "POST" for x in f.calls) == 1 and f.logs == 1
    assert f.job["template"]["template"]["containers"][0]["args"] == p.BASE_ARGS
    if patches:
        sent = json.loads(next(x[2] for x in f.calls if x[0] == "PATCH"))
        sent["template"]["template"]["containers"][0]["image"] = OLD
        assert sent == before
    assert result["tag_or_NAV_publication"] is False


@pytest.mark.parametrize(
    "bad",
    [None, "", "A" * 64, "a" * 63, "a" * 65, "../" + "a" * 64, "a" * 64 + "\n", 1],
)
def test_snapshot_validation(tmp_path, bad):
    with pytest.raises(p.Stop, match="SNAPSHOT_INVALID"):
        p.Controller(Fake(), p.Receipt(tmp_path / "new"), bad)


@pytest.mark.parametrize("bad", [None, "", "a\nb", "secret?token=value", {}, "x" * 257])
def test_bad_etag_no_mutation(tmp_path, bad):
    c, f = controller(tmp_path)
    f.job["etag"] = bad
    with pytest.raises(p.Stop):
        c.run()
    assert not any(x[0] != "GET" for x in f.calls)


@pytest.mark.parametrize(
    "change",
    [
        "target",
        "sa",
        "args",
        "retry",
        "timeout",
        "unknown",
        "nested",
        "env",
        "generation",
    ],
)
def test_fail_closed_job_guards(tmp_path, change):
    c, f = controller(tmp_path)
    task = f.job["template"]["template"]
    if change == "target":
        f.job["name"] += "-other"
    if change == "sa":
        task["serviceAccount"] = p.DEPLOYER
    if change == "args":
        task["containers"][0]["args"] = ["/app/scripts/publish_fund_tags.py"]
    if change == "retry":
        task["maxRetries"] = 1
    if change == "timeout":
        task["timeout"] = "300s"
    if change == "unknown":
        f.job["unknownProviderField"] = True
    if change == "nested":
        task["containers"][0]["unknownProviderField"] = True
    if change == "env":
        task["containers"][0]["env"].append(
            {"name": "MFDATAINDIA_DSN", "value": "SYNTHETIC_SECRET"}
        )
    if change == "generation":
        f.job["observedGeneration"] = "0"
    with pytest.raises(p.Stop):
        c.run()
    assert not any(x[0] != "GET" for x in f.calls)


@pytest.mark.parametrize("method", ["PATCH", "POST"])
def test_uncertain_mutation_never_retried(tmp_path, method):
    c, f = controller(tmp_path, Fake(LIVE if method == "POST" else OLD))

    def hook(fake, stage):
        if stage == method:
            raise TimeoutError("SYNTHETIC_SECRET /fake/path account@example.invalid")

    f.hook = hook
    with pytest.raises(p.Stop):
        c.run()
    assert sum(x[0] == method for x in f.calls) == 1
    if method == "PATCH":
        assert not any(x[0] == "POST" for x in f.calls)
    assert "SYNTHETIC_SECRET" not in "".join(
        x.read_text() for x in c.receipt.path.iterdir()
    )
    assert json.loads((c.receipt.path / "STOP.json").read_text())[
        "no_automatic_rollback"
    ]


def test_presubmit_drift_stops(tmp_path):
    c, f = controller(tmp_path)

    def hook(fake, stage):
        if stage == "main" and fake.main_calls == 2:
            fake.job["labels"]["preserve"] = "DRIFT"

    f.hook = hook
    with pytest.raises(p.Stop):
        c.run()
    assert not any(x[0] != "GET" for x in f.calls)


def test_running_execution_inventory_stops(tmp_path):
    c, f = controller(tmp_path)
    f.finished = execution(f.job["template"]["template"])
    f.finished.pop("completionTime")
    with pytest.raises(p.Stop):
        c.run()
    assert not any(x[0] != "GET" for x in f.calls)


@pytest.mark.parametrize("outcome", ["success", "failure", "timeout", "identity"])
def test_terminal_polling(tmp_path, outcome):
    c, f = controller(tmp_path)
    initial = execution(f.job["template"]["template"])
    running = deepcopy(initial)
    running.pop("completionTime")
    running["conditions"][0]["state"] = "CONDITION_PENDING"
    final = deepcopy(initial)
    if outcome == "failure":
        final["conditions"][0]["state"] = "CONDITION_FAILED"
    if outcome == "identity":
        final["uid"] = "other-uid"
    f.polls = [running] * (61 if outcome == "timeout" else 1) + [final]
    if outcome == "success":
        assert c.terminal(initial)["uid"] == initial["uid"]
    else:
        with pytest.raises(p.Stop):
            c.terminal(initial)
    assert not any(x[0] != "GET" for x in f.calls)


def env():
    return dict(
        GITHUB_ACTIONS="true",
        GITHUB_EVENT_NAME="workflow_dispatch",
        GITHUB_REPOSITORY=w.REPO,
        GITHUB_REPOSITORY_ID=w.REPO_ID,
        GITHUB_REF="refs/heads/main",
        GITHUB_WORKFLOW_REF=w.WORKFLOW,
        GITHUB_RUN_ATTEMPT="1",
        GITHUB_SHA="c" * 40,
        EXPECTED_WIF_ACCOUNT=p.DEPLOYER,
        EXPECTED_PROJECT="trillionlane-dev",
        BOUND_PROJECT="trillionlane-dev",
        EXPECTED_TAG_SNAPSHOT=SNAPSHOT,
        EXPECTED_WIF_PROVIDER="projects/123/locations/global/workloadIdentityPools/existing/providers/github",
        ACTIONS_ID_TOKEN_REQUEST_URL="https://pipeline.example.invalid/id?value=1",
        ACTIONS_ID_TOKEN_REQUEST_TOKEN="SYNTHETIC_SECRET",
    )


@pytest.mark.parametrize(
    "key,value",
    [
        ("GITHUB_REF", "refs/heads/other"),
        ("GITHUB_EVENT_NAME", "pull_request"),
        ("GITHUB_REPOSITORY_ID", "other"),
        ("GITHUB_REPOSITORY", "other/repo"),
        ("GITHUB_RUN_ATTEMPT", "2"),
        ("GITHUB_WORKFLOW_REF", "other"),
        ("EXPECTED_WIF_ACCOUNT", p.RUNTIME),
        ("EXPECTED_PROJECT", "prod"),
        ("EXPECTED_WIF_PROVIDER", "bad"),
        ("GITHUB_SHA", "bad"),
    ],
)
def test_workflow_identity_fail_closed(key, value):
    e = env()
    e[key] = value
    with pytest.raises(p.Stop):
        w.workflow_contract(e)


def test_wif_credential_file_binding():
    e = env()
    doc = {
        "type": "external_account",
        "audience": "//iam.googleapis.com/" + e["EXPECTED_WIF_PROVIDER"],
        "token_url": "https://sts.googleapis.com/v1/token",
        "subject_token_type": "urn:ietf:params:oauth:token-type:jwt",
        "service_account_impersonation_url": "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/"
        + p.DEPLOYER
        + ":generateAccessToken",
        "credential_source": {
            "url": e["ACTIONS_ID_TOKEN_REQUEST_URL"] + "&audience=existing",
            "headers": {
                "Authorization": "Bearer " + e["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]
            },
            "format": {"type": "json", "subject_token_field_name": "value"},
        },
    }
    w.credential_contract(e, doc)
    for key in ("type", "audience", "token_url", "service_account_impersonation_url"):
        altered = deepcopy(doc)
        altered[key] = "bad"
        with pytest.raises(p.Stop):
            w.credential_contract(e, altered)
    altered = deepcopy(doc)
    altered["credential_source"] = {"executable": {"command": "forbidden"}}
    with pytest.raises(p.Stop):
        w.credential_contract(e, altered)


def test_transport_rejects_other_job_or_method(tmp_path):
    provider = w.Provider("SYNTHETIC", "SYNTHETIC", env(), p.Receipt(tmp_path / "new"))
    for method, url in [
        ("PATCH", p.RUN + p.SERVICE),
        ("POST", p.RUN + p.JOB + "-other:run"),
        ("DELETE", p.RUN + p.JOB),
        ("GET", "https://evil.invalid"),
        ("GET", p.RUN + p.JOB + "-other"),
    ]:
        with pytest.raises(p.Stop, match="TRANSPORT_SCOPE"):
            provider.request(method, url)
    provider.close()


def test_workflow_and_preservation_contract():
    repo = Path(__file__).resolve().parents[1]
    workflow = (repo / ".github/workflows/verify-tags-private-dev.yml").read_text()
    assert "workflow_dispatch:" in workflow and "schedule:" not in workflow
    assert (
        "group: tlws-mf-data-dev-mutations" in workflow
        and "cancel-in-progress: false" in workflow
    )
    assert "publish_fund_tags.py" not in workflow and "deploy-dev.yml" not in workflow
    assert "refresh-tags-dev.yml" not in workflow
    assert "environment: mf-data-dev" in workflow


def oci_fixture(index=False):
    import hashlib

    config = p.canonical(
        {
            "os": "linux",
            "architecture": "amd64",
            "config": {"Labels": {"org.opencontainers.image.revision": "b" * 40}},
        }
    )
    config_digest = "sha256:" + hashlib.sha256(config).hexdigest()
    manifest = p.canonical(
        {
            "schemaVersion": 2,
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "config": {
                "mediaType": "application/vnd.oci.image.config.v1+json",
                "digest": config_digest,
                "size": len(config),
            },
            "layers": [],
        }
    )
    digest = "sha256:" + hashlib.sha256(manifest).hexdigest()
    docs = {
        w.REGISTRY + "/manifests/" + digest: (
            manifest,
            "application/vnd.oci.image.manifest.v1+json",
        ),
        w.REGISTRY + "/blobs/" + config_digest: (config, "application/octet-stream"),
    }
    if index:
        body = p.canonical(
            {
                "schemaVersion": 2,
                "mediaType": "application/vnd.oci.image.index.v1+json",
                "manifests": [
                    {
                        "mediaType": "application/vnd.oci.image.manifest.v1+json",
                        "digest": digest,
                        "size": len(manifest),
                        "platform": {"os": "linux", "architecture": "amd64"},
                    }
                ],
            }
        )
        digest = "sha256:" + hashlib.sha256(body).hexdigest()
        docs[w.REGISTRY + "/manifests/" + digest] = (
            body,
            "application/vnd.oci.image.index.v1+json",
        )
    return OLD.rsplit("@", 1)[0] + "@" + digest, docs


@pytest.mark.parametrize("index", [False, True])
def test_actual_oci_authority_uses_serving_source_not_main(
    tmp_path, index, monkeypatch
):
    image, docs = oci_fixture(index)
    provider = w.Provider("SYNTHETIC", "SYNTHETIC", env(), p.Receipt(tmp_path / "new"))
    observed = []

    def http(method, url, body=None, **kwargs):
        assert method == "GET" and kwargs == {"registry": True}
        observed.append(url)
        return docs[url]

    monkeypatch.setattr(provider, "http", http)
    proof = provider.verify_serving_image(image)
    assert proof["git_sha"] == "b" * 40 and proof["git_sha"] != env()["GITHUB_SHA"]
    assert proof["image"] == image and len(observed) == (3 if index else 2)
    assert len(proof["documents_sha256"]) == len(observed)
    provider.close()


@pytest.mark.parametrize("change", ["digest", "size", "media", "platform", "source"])
def test_oci_tampering_rejected(tmp_path, monkeypatch, change):
    import hashlib

    image, docs = oci_fixture()
    root = w.REGISTRY + "/manifests/" + image.rsplit("@", 1)[1]
    manifest = json.loads(docs[root][0])
    config_url = next(u for u in docs if "/blobs/" in u)
    if change == "digest":
        docs[root] = (docs[root][0] + b" ", docs[root][1])
    else:
        if change == "size":
            manifest["config"]["size"] += 1
        if change == "media":
            manifest["mediaType"] = "unrecognized/media"
        if change in {"platform", "source"}:
            config = json.loads(docs[config_url][0])
            if change == "platform":
                config["architecture"] = "arm64"
            else:
                config["config"]["Labels"]["org.opencontainers.image.revision"] = "bad"
            raw = p.canonical(config)
            digest = "sha256:" + hashlib.sha256(raw).hexdigest()
            manifest["config"].update(digest=digest, size=len(raw))
            docs[w.REGISTRY + "/blobs/" + digest] = (raw, "application/octet-stream")
        raw = p.canonical(manifest)
        digest = "sha256:" + hashlib.sha256(raw).hexdigest()
        docs[w.REGISTRY + "/manifests/" + digest] = (raw, manifest["mediaType"])
        image = OLD.rsplit("@", 1)[0] + "@" + digest
    provider = w.Provider("SYNTHETIC", "SYNTHETIC", env(), p.Receipt(tmp_path / "new"))
    monkeypatch.setattr(
        provider, "http", lambda method, url, *args, **kwargs: docs[url]
    )
    with pytest.raises(p.Stop):
        provider.verify_serving_image(image)
    provider.close()


def test_operation_running_then_done_and_timeout(tmp_path):
    c, f = controller(tmp_path)
    name = p.PARENT + "/operations/one"
    value = {"name": name, "done": False}
    original = f.request

    def request(method, url, body=None):
        if url == p.RUN + name:
            return {
                "name": name,
                "done": True,
                "response": {
                    "@type": "type.googleapis.com/google.cloud.run.v2.Job",
                    "name": p.JOB,
                },
            }
        return original(method, url, body)

    f.request = request
    assert c.operation(value, "Job")[0]["name"] == p.JOB
    f.request = lambda *args: value
    with pytest.raises(p.Stop, match="OPERATION_TIMEOUT"):
        c.operation(value, "Job")


def test_post_patch_non_image_change_stops_before_run(tmp_path):
    c, f = controller(tmp_path)
    original = f.request

    def request(method, url, body=None):
        result = original(method, url, body)
        if method == "PATCH":
            f.job["labels"]["preserve"] = "changed"
        return result

    f.request = request
    with pytest.raises(p.Stop):
        c.run()
    assert sum(x[0] == "PATCH" for x in f.calls) == 1
    assert not any(x[0] == "POST" for x in f.calls)


def test_log_missing_proof_cannot_pass(tmp_path):
    c, f = controller(tmp_path)
    f.verify_logs = lambda _: (_ for _ in ()).throw(p.Stop("SMOKE_MARKER_MISSING"))
    with pytest.raises(p.Stop):
        c.run()
    assert not (c.receipt.path / "RESULT.json").exists()
    assert sum(x[0] == "POST" for x in f.calls) == 1


def test_receipts_do_not_contain_environment_values(tmp_path):
    c, _ = controller(tmp_path)
    c.run()
    text = "".join(file.read_text() for file in c.receipt.path.iterdir())
    assert "mf-existing.a.run.app" not in text
    assert "networkInterfaces" not in text
    assert "SYNTHETIC_SECRET" not in text


def test_execution_inventory_duplicate_page_rejected(tmp_path):
    c, f = controller(tmp_path)
    row = execution(f.job["template"]["template"])
    f.request = lambda *args: {"executions": [row, row]}
    with pytest.raises(p.Stop, match="INVENTORY_IDENTITY"):
        c.inventory()
