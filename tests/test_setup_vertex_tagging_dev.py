"""Provider-free fixed WIF setup and one-shot Job tests."""

import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import setup_vertex_tagging_dev as setup  # noqa: E402


def proof(root):
    (root / "IMAGE_PROOF.json").write_bytes(
        setup.tagging.canonical(
            {
                "image": setup.IMAGE,
                "runtime_source_commit": setup.RUNTIME_SOURCE,
                "installed_tagging_worker_sha256": setup.WORKER_SHA,
                "installed_tagging_worker_bytes": setup.WORKER_BYTES,
            }
        )
    )


class Cloud:
    def __init__(self):
        self.posts = []
        self.probes = []
        self.denied = set()
        self.present = False
        self.drift = False

    def request(self, method, url, body=None):
        if method == "GET" and url == setup.tagging.JOB_URL:
            if not self.present:
                return {"$absent": True}
            template = setup.tagging.observed_template(setup.IMAGE, setup.RUNTIME_SOURCE)
            if self.drift:
                template["template"]["containers"][0]["args"] = ["--drift"]
            return {
                "name": setup.tagging.JOB,
                "uid": "fixed-uid",
                "etag": '"etag"',
                "template": template,
            }
        if method == "POST" and url == setup.CREATE_URL:
            self.posts.append((url, body))
            self.present = True
            return {
                "name": "projects/trillionlane-dev/locations/asia-south1/operations/fixed123",
                "done": True,
            }
        if method == "POST" and url in setup.TEST_PERMISSIONS:
            permission = setup.TEST_PERMISSIONS[url]
            assert body == setup.tagging.canonical({"permissions": [permission]})
            self.probes.append(permission)
            return {} if permission in self.denied else {"permissions": [permission]}
        raise AssertionError((method, url))


def test_fixed_help_only_create_and_exact_gen2_readback(tmp_path):
    proof(tmp_path)
    cloud = Cloud()
    result = setup.execute("create-job", tmp_path, cloud)
    assert result["state"] == "UNARMED_JOB_OBSERVED"
    assert len(cloud.posts) == 1
    assert cloud.probes == ["iam.serviceAccounts.actAs", "run.jobs.create"]
    body = json.loads(cloud.posts[0][1])
    assert body == setup.tagging.request_template(setup.IMAGE, setup.RUNTIME_SOURCE)
    assert body["template"]["containers"][0]["args"] == ["--help"]
    assert body["template"]["maxRetries"] == 0
    assert (tmp_path / "SUBMISSION_STARTED.json").exists()
    assert result["template_sha256"] == setup.sha(
        setup.tagging.canonical(setup.tagging.observed_template(setup.IMAGE, setup.RUNTIME_SOURCE))
    )


def test_inspect_only_and_used_job_never_create(tmp_path):
    proof(tmp_path)
    cloud = Cloud()
    assert setup.execute("inspect", tmp_path, cloud)["state"] == "INSPECT_ONLY"
    assert cloud.posts == []
    assert cloud.probes == []
    cloud.present = True
    (tmp_path / "another").mkdir()
    proof(tmp_path / "another")
    with pytest.raises(setup.Stop, match="JOB_NOT_UNUSED"):
        setup.execute("create-job", tmp_path / "another", cloud)
    assert cloud.posts == []


def test_image_proof_tamper_stops_before_job_read(tmp_path):
    proof(tmp_path)
    value = json.loads((tmp_path / "IMAGE_PROOF.json").read_bytes())
    value["installed_tagging_worker_sha256"] = "0" * 64
    (tmp_path / "IMAGE_PROOF.json").write_bytes(setup.tagging.canonical(value))
    with pytest.raises(setup.Stop, match="IMAGE_PROOF_INVALID"):
        setup.execute("create-job", tmp_path, Cloud())
    assert not (tmp_path / "SUBMISSION_STARTED.json").exists()


@pytest.mark.parametrize("denied", ["iam.serviceAccounts.actAs", "run.jobs.create"])
def test_permission_preflight_denial_is_read_only_and_blocks_create(tmp_path, denied):
    proof(tmp_path)
    cloud = Cloud()
    cloud.denied.add(denied)
    read = setup.execute("permission-preflight", tmp_path, cloud)
    assert read["state"] == "PERMISSION_PREFLIGHT_ONLY"
    assert read["permissions"][denied] is False
    assert cloud.posts == []
    assert not (tmp_path / "SUBMISSION_STARTED.json").exists()
    next_root = tmp_path / "create"
    next_root.mkdir()
    proof(next_root)
    with pytest.raises(setup.Stop, match="JOB_CREATE_PERMISSION_UNPROVEN"):
        setup.execute("create-job", next_root, cloud)
    assert cloud.posts == []
    assert not (next_root / "SUBMISSION_STARTED.json").exists()


def test_permission_preflight_positive_has_no_create_or_intent(tmp_path):
    proof(tmp_path)
    cloud = Cloud()
    read = setup.execute("permission-preflight", tmp_path, cloud)
    assert read == {
        "state": "PERMISSION_PREFLIGHT_ONLY",
        "job": {"state": "FIXED_JOB_ABSENT"},
        "permissions": {"iam.serviceAccounts.actAs": True, "run.jobs.create": True},
    }
    assert cloud.posts == []
    assert not (tmp_path / "SUBMISSION_STARTED.json").exists()
    assert json.loads((tmp_path / "PERMISSION_OBSERVATION.json").read_bytes()) == read["permissions"]


def test_permission_preflight_malformed_response_retains_redacted_stop(tmp_path):
    class Malformed(Cloud):
        def request(self, method, url, body=None):
            if url == setup.ACT_AS_TEST_URL:
                return {"permissions": ["iam.serviceAccounts.actAs", "unexpected"]}
            return super().request(method, url, body)

    proof(tmp_path)
    cloud = Malformed()
    with pytest.raises(setup.Stop, match="PERMISSION_PROBE_INVALID"):
        setup.execute("permission-preflight", tmp_path, cloud)
    assert cloud.posts == []
    assert json.loads((tmp_path / "PERMISSION_OBSERVATION.json").read_bytes()) == {
        "state": "PROBE_STOP",
        "permission": "iam.serviceAccounts.actAs",
        "reason": "PERMISSION_PROBE_INVALID",
        "granted_so_far": {},
    }


def test_provider_template_drift_after_one_post_is_inspect_only(tmp_path):
    proof(tmp_path)
    cloud = Cloud()
    cloud.drift = True
    with pytest.raises(setup.Stop, match="JOB_READBACK_DRIFT"):
        setup.execute("create-job", tmp_path, cloud)
    assert len(cloud.posts) == 1
    assert (tmp_path / "POST_JOB_OBSERVATION.json").exists()
    assert not (tmp_path / "RECEIPT.json").exists()


def test_preauth_exact_workflow_and_identity():
    good = {
        "GITHUB_ACTIONS": "true",
        "GITHUB_REPOSITORY": "trillionlane/tlws-mfindia",
        "GITHUB_REPOSITORY_ID": "1403671867",
        "GITHUB_REF": "refs/heads/main",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_WORKFLOW_REF": setup.WORKFLOW,
        "GITHUB_SHA": "a" * 40,
        "TAGGING_CURRENT_MAIN": "a" * 40,
        "EXPECTED_WIF_ACCOUNT": setup.tagging.DEPLOYER,
        "EXPECTED_WIF_PROVIDER": setup.tagging.PROVIDER,
    }
    setup.preauth(good)
    for key, wrong in (
        ("GITHUB_WORKFLOW_REF", "other"),
        ("EXPECTED_WIF_PROVIDER", setup.tagging.PROVIDER.replace("135678656281", "1")),
        ("GITHUB_RUN_ATTEMPT", "2"),
        ("TAGGING_CURRENT_MAIN", "b" * 40),
    ):
        with pytest.raises(setup.Stop, match="PREAUTH_SCOPE"):
            setup.preauth({**good, key: wrong})


def test_real_transport_adapter_uses_only_fixed_job_paths_and_one_post(monkeypatch):
    monkeypatch.setattr(setup, "token", lambda: "fixed-test-token")

    class Response:
        def __init__(self, status, value=None):
            self.status_code, self.value = status, value

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def iter_content(self, _):
            yield setup.tagging.canonical(self.value)

    class HTTP:
        def __init__(self):
            self.calls = []

        def request(self, method, url, **kwargs):
            self.calls.append((method, url, kwargs))
            if method == "GET":
                return Response(404)
            return Response(
                200,
                {
                    "name": "projects/trillionlane-dev/locations/asia-south1/operations/fixed123",
                    "done": True,
                },
            )

    http = HTTP()
    cloud = setup.Cloud(http)
    assert cloud.request("GET", setup.tagging.JOB_URL) == {"$absent": True}
    assert cloud.request("POST", setup.CREATE_URL, b"{}")["done"] is True
    assert http.calls[1][2]["data"] == b"{}"
    assert http.calls[1][2]["headers"]["Authorization"] == "Bearer fixed-test-token"
    assert http.calls[1][2]["allow_redirects"] is False
    with pytest.raises(setup.Stop, match="URL_FORBIDDEN"):
        cloud.request("POST", setup.CREATE_URL.replace("dev-a", "dev-b"), b"{}")
    with pytest.raises(setup.Stop, match="URL_FORBIDDEN"):
        cloud.request("POST", setup.ACT_AS_TEST_URL, b"{}")
    assert len(http.calls) == 2


def test_real_permission_transport_exact_urls_bodies_and_redacted_403(tmp_path, monkeypatch):
    monkeypatch.setattr(setup, "token", lambda: "fixed-test-token")

    class Response:
        def __init__(self, status, value):
            self.status_code, self.value = status, value

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

        def iter_content(self, _):
            yield setup.tagging.canonical(self.value)

    class HTTP:
        def __init__(self, denied=False):
            self.calls = []
            self.denied = denied

        def request(self, method, url, **kwargs):
            self.calls.append((method, url, kwargs))
            if self.denied:
                return Response(403, {"sensitive": "never retained"})
            return Response(200, {"permissions": [setup.TEST_PERMISSIONS[url]]})

    good = HTTP()
    result = setup.permission_preflight(tmp_path, setup.Cloud(good))
    assert result == {"iam.serviceAccounts.actAs": True, "run.jobs.create": True}
    assert [(method, url, opts["data"]) for method, url, opts in good.calls] == [
        ("POST", url, setup.tagging.canonical({"permissions": [permission]}))
        for url, permission in setup.TEST_PERMISSIONS.items()
    ]
    assert all(call[2]["allow_redirects"] is False for call in good.calls)
    denied_root = tmp_path / "denied"
    denied_root.mkdir()
    denied = HTTP(denied=True)
    with pytest.raises(setup.Stop, match="HTTP_STATUS_403"):
        setup.permission_preflight(denied_root, setup.Cloud(denied))
    assert len(denied.calls) == 1
    observed = json.loads((denied_root / "PERMISSION_OBSERVATION.json").read_bytes())
    assert observed == {
        "state": "PROBE_STOP", "permission": "iam.serviceAccounts.actAs",
        "reason": "HTTP_STATUS_403", "granted_so_far": {},
    }
    assert "sensitive" not in (denied_root / "PERMISSION_OBSERVATION.json").read_text()


def test_prior_fixed_create_artifact_blocks_repeat_before_wif():
    class Raw:
        def __init__(self, value):
            self.value = setup.tagging.canonical(value)

        def read(self, n, decode_content=False):
            assert n == 1048577 and decode_content is True
            return self.value

    class Response:
        status_code = 200
        headers = {}

        def __init__(self, value):
            self.raw = Raw(value)

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return None

    class HTTP:
        def __init__(self, value):
            self.value = value

        def get(self, url, **kwargs):
            assert url == setup.ARTIFACTS_URL
            assert kwargs["headers"]["Authorization"] == "Bearer fixed-test-token"
            assert kwargs["allow_redirects"] is False
            return Response(self.value)

    setup.no_prior_create_intent(
        {"GH_TOKEN": "fixed-test-token"}, HTTP({"total_count": 0, "artifacts": []})
    )
    with pytest.raises(setup.Stop, match="PRIOR_CREATE_INTENT_INSPECT_ONLY"):
        setup.no_prior_create_intent(
            {"GH_TOKEN": "fixed-test-token"},
            HTTP(
                {
                    "total_count": 1,
                    "artifacts": [{"name": setup.INTENT_ARTIFACT}],
                }
            ),
        )
    with pytest.raises(setup.Stop, match="DURABLE_HISTORY_UNAVAILABLE"):
        setup.no_prior_create_intent(
            {"GH_TOKEN": "fixed-test-token"},
            HTTP(
                {
                    "total_count": 2,
                    "artifacts": [{"name": setup.INTENT_ARTIFACT}],
                }
            ),
        )
