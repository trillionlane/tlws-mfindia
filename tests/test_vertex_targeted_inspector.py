"""Real inspector seams with synthetic responses only, no WIF or network."""

import hashlib
import importlib.util
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "inspector", ROOT / "scripts/inspect_vertex_targeted_dev.py"
)
i = importlib.util.module_from_spec(spec)
spec.loader.exec_module(i)


def manifest():
    return dict(
        phase="pre",
        project=i.PROJECT,
        job=i.JOB,
        service_account=i.SA,
        operation="op-amcreader-targeted-20261216b",
        source_commit="a" * 40,
        image=None,
        objects=[
            {
                "name": "amc-reader-vertex/targeted-v1/op-amcreader-targeted-20261216b/inputs/"
                + name,
                "generation": None,
                "size": None,
                "crc32c": None,
                "sha256": "d" * 64,
            }
            for name in i.INPUT_NAMES
        ],
        binding_object={
            "name": "amc-reader-vertex/targeted-v1/op-amcreader-targeted-20261216b/binding/runtime.json",
            "generation": None,
            "size": None,
            "crc32c": None,
            "sha256": "e" * 64,
        },
        job_template_sha256=None,
        job_uid=None,
        job_etag=None,
        observer_provider="projects/123/locations/global/workloadIdentityPools/reviewed/providers/fixed",
        observer_source_commit="b" * 40,
    )


class Response:
    def __init__(self, status, obj):
        self.status_code = status
        self.data = i.canonical(obj)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def iter_content(self, n):
        yield self.data


class Session:
    def __init__(self, status=200, token=False):
        self.calls = []
        self.status = status
        self.token = token

    def get(self, url, **kw):
        self.calls.append(url)
        assert kw["allow_redirects"] is False
        if "/o/" in url:
            return Response(404, {})
        if "/jobs/" in url:
            return Response(404, {})
        if "iam.googleapis" in url:
            return Response(self.status, {"email": i.SA})
        return Response(200, {"nextPageToken": "second"} if self.token else {})


def setup(m=None, session=None, phase="pre"):
    m = m or manifest()
    raw = i.canonical(m)
    m, p = i.contract(raw, hashlib.sha256(raw).hexdigest(), phase)
    return i.Inspector(m, p, phase, session or Session(), "synthetic")


def test_expected_absence_is_not_readiness():
    r = setup().run()
    assert (
        r["state"] == "EXPECTED_SETUP_ABSENCE"
        and not r["execution_allowed"]
        and r["effective_model_IAM"] == "UNKNOWN"
    )


def test_403_not_absence():
    with pytest.raises(i.Stop, match="ACCESS_UNKNOWN"):
        setup(session=Session(status=403)).run()


def test_incomplete_page_stops():
    with pytest.raises(i.Stop, match="INCOMPLETE"):
        setup(session=Session(token=True)).run()


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.invalid",
        "https://run.googleapis.com/v2/" + i.JOB + ":run",
        "https://secretmanager.googleapis.com/v1/x",
        "https://storage.googleapis.com/storage/v1/b/x/o?alt=media",
    ],
)
def test_fixed_get_allowlist(url):
    s = Session()
    obj = setup(session=s)
    with pytest.raises(i.Stop, match="URL_FORBIDDEN"):
        obj.get(url)
    assert not s.calls


@pytest.mark.parametrize(
    "field,value", [("job", "wrong"), ("project", "wrong"), ("service_account", "other")]
)
def test_wrong_target_before_any_transport(field, value):
    m = manifest()
    m[field] = value
    with pytest.raises(i.Stop, match="TARGET"):
        setup(m)


def test_manifest_hash_mismatch():
    with pytest.raises(i.Stop, match="MANIFEST_HASH"):
        i.contract(i.canonical(manifest()), "0" * 64, "pre")


def test_post_missing_pins_stops():
    m = manifest()
    m["phase"] = "post"
    with pytest.raises(i.Stop, match="SETUP_INCOMPLETE"):
        setup(m, phase="post")


def test_preexisting_job_reconciliation():
    class Existing(Session):
        def get(self, url, **kw):
            return Response(200, {"name": i.JOB})

    with pytest.raises(i.Stop, match="RECONCILE_EXISTING"):
        setup(session=Existing()).run()


def test_real_workflow_inspector_has_exclusive_preauth_and_no_proxy():
    text = (ROOT / ".github/workflows/capture-fl03-baseline-wif-dev.yml").read_text()
    assert text.index("Validate exact inspector provider") < text.index(
        "google-github-actions/auth@v2"
    )
    assert "if: inputs.operation != 'vertex-metadata-inspect'" in text
    assert text.index("exit 0", text.index("One read-only operation")) < text.index(
        "args=(--operation"
    )
    assert "path: ${{ runner.temp }}/fl03-baseline/" in text
    # Intent is now uploaded before WIF; inspect actual upload blocks, not all
    # subsequent workflow commands (which legitimately read the private manifest).
    for block in text.split("uses: actions/upload-artifact")[1:]:
        upload = block.split("      - ", 1)[0]
        assert "vertex-inspection-manifest.json" not in upload
        assert "path:" in upload


def test_exact_provider_and_source_not_nonempty_variable():
    m = manifest()
    env = dict(
        GITHUB_REPOSITORY="trillionlane/tlws-mfindia",
        GITHUB_REPOSITORY_ID="1403671867",
        GITHUB_REF="refs/heads/main",
        GITHUB_RUN_ATTEMPT="1",
        EXPECTED_WIF_PROVIDER=m["observer_provider"],
        GITHUB_SHA=m["observer_source_commit"],
        EXPECTED_PROJECT=i.PROJECT,
        EXPECTED_WIF_ACCOUNT="tlws-mf-data-deploy-dev@trillionlane-dev.iam.gserviceaccount.com",
    )
    env["APPROVED_INSPECTION_HASH"] = "c" * 64
    i.preauth(m, env, "c" * 64)
    for key in ["EXPECTED_WIF_PROVIDER", "GITHUB_SHA"]:
        with pytest.raises(i.Stop, match="WIF_PIN"):
            i.preauth(m, {**env, key: "nonempty-but-wrong"}, "c" * 64)


def test_output_collision_before_auth(tmp_path):
    with pytest.raises(FileExistsError):
        i.main(
            [
                "--phase",
                "pre",
                "--manifest",
                str(tmp_path / "missing"),
                "--manifest-sha256",
                "0" * 64,
                "--output",
                str(tmp_path),
            ]
        )


def test_time_bound_before_request():
    obj = setup()
    obj.started -= 121
    with pytest.raises(i.Stop, match="TIME_BOUND"):
        obj.get(obj.job_url)


def test_no_raw_error_receipt(tmp_path):
    bad = tmp_path / "manifest"
    bad.write_text("TOKEN_PASSWORD_SECRET")
    out = tmp_path / "out"
    assert (
        i.main(
            [
                "--phase",
                "pre",
                "--manifest",
                str(bad),
                "--manifest-sha256",
                "0" * 64,
                "--output",
                str(out),
            ]
        )
        == 1
    )
    assert "TOKEN_PASSWORD_SECRET" not in (out / "RECEIPT.json").read_text()


def test_actual_workflow_command_branch_excludes_collector(tmp_path):
    import os
    import subprocess

    text = (ROOT / ".github/workflows/capture-fl03-baseline-wif-dev.yml").read_text()
    block = (
        text.split("      - name: One read-only operation with no follow-on\n", 1)[1]
        .split("      - name:", 1)[0]
        .split("        run: |\n", 1)[1]
    )
    block = "\n".join(line[10:] for line in block.splitlines())
    fake = tmp_path / "uv"
    fake.write_text("#!/bin/sh\nprintf '%s\\n' \"$*\"\n")
    fake.chmod(0o700)
    env = {
        **os.environ,
        "PATH": str(tmp_path) + ":/usr/bin:/bin",
        "RUNNER_TEMP": str(tmp_path),
        "OPERATION": "vertex-metadata-inspect",
        "INSPECTION_MANIFEST": "{}",
        "INSPECTION_PHASE": "pre",
        "INSPECTION_HASH": "0" * 64,
    }
    result = subprocess.run(["/bin/bash", "-c", block], env=env, capture_output=True, text=True)
    assert result.returncode == 0
    assert "inspect_vertex_targeted_dev.py" in result.stdout
    assert "fl03_wif_baseline.py" not in result.stdout
    assert "proxy" not in result.stdout and "secret" not in result.stdout


def post_fixture():
    m = manifest()
    m["phase"] = "post"
    for row in [*m["objects"], m["binding_object"]]:
        row.update(generation="12", size=20, crc32c="AAAAAA==")
    m["job_uid"], m["job_etag"] = "uid-reviewed", "etag-reviewed"
    config = {
        "os": "linux",
        "architecture": "amd64",
        "config": {"Labels": {"org.opencontainers.image.revision": m["source_commit"]}},
    }
    config_raw = i.canonical(config)
    config_hash = hashlib.sha256(config_raw).hexdigest()
    platform = {
        "schemaVersion": 2,
        "mediaType": "application/vnd.oci.image.manifest.v1+json",
        "config": {
            "digest": "sha256:" + config_hash,
            "size": len(config_raw),
            "mediaType": "application/vnd.oci.image.config.v1+json",
        },
    }
    platform_raw = i.canonical(platform)
    platform_hash = hashlib.sha256(platform_raw).hexdigest()
    index = {
        "schemaVersion": 2,
        "mediaType": "application/vnd.oci.image.index.v1+json",
        "manifests": [
            {
                "mediaType": "application/vnd.oci.image.manifest.v1+json",
                "digest": "sha256:" + platform_hash,
                "size": len(platform_raw),
                "platform": {"os": "linux", "architecture": "amd64"},
            }
        ],
    }
    m["image"] = {
        "index": hashlib.sha256(i.canonical(index)).hexdigest(),
        "platform": platform_hash,
        "config": config_hash,
    }
    image = "asia-south1-docker.pkg.dev/" + i.REPO + "@sha256:" + m["image"]["index"]
    template = {
        "taskCount": 1,
        "parallelism": 1,
        "template": {
            "maxRetries": 0,
            "executionEnvironment": "EXECUTION_ENVIRONMENT_GEN2",
            "timeout": "1500s",
            "serviceAccount": i.SA,
            "containers": [
                {
                    "image": image,
                    "command": ["python", "-m", "mfdataindia.enrichment.factsheet_targeted_worker"],
                    "args": ["--help"],
                    "resources": {"limits": {"cpu": "1", "memory": "1Gi"}},
                    "env": [
                        {"name": "DEPLOYMENT_GIT_SHA", "value": m["source_commit"]},
                        {"name": "MFDATA_VERTEX_IMAGE", "value": image},
                    ],
                }
            ],
        },
    }
    m["job_template_sha256"] = hashlib.sha256(i.canonical(template)).hexdigest()
    job = {
        "name": i.JOB,
        "uid": m["job_uid"],
        "etag": m["job_etag"],
        "terminalCondition": {"type": "Ready", "state": "CONDITION_SUCCEEDED"},
        "template": template,
    }

    class Post(Session):
        def get(self, url, **kwargs):
            self.calls.append(url)
            if url.endswith(i.JOB):
                return Response(200, job)
            if "/executions?" in url:
                return Response(200, {})
            if "iam.googleapis" in url:
                return Response(200, {"email": i.SA})
            if "/o?" in url:
                return Response(200, {})
            if "/o/" in url:
                return Response(
                    200,
                    {
                        "bucket": i.BUCKET,
                        **next(
                            row
                            for row in [*m["objects"], m["binding_object"]]
                            if __import__("urllib.parse", fromlist=["unquote"]).unquote(
                                url.split("/o/", 1)[1].split("?", 1)[0]
                            )
                            == row["name"]
                        ),
                        "size": "20",
                    },
                )
            if url.endswith(m["image"]["index"]):
                return Response(200, index)
            if url.endswith(platform_hash):
                return Response(200, platform)
            if url.endswith(config_hash):
                return Response(200, config)
            raise AssertionError("unexpected URL")

    return m, job, Post(), config


def test_post_exact_unarmed_metadata_and_source_chain():
    m, _, session, _ = post_fixture()
    result = setup(m, session, "post").run()
    assert result["state"] == "UNARMED_METADATA_MATCH"
    assert result["installed_wrapper_hash"] == "NOT_OBSERVED_METADATA_ONLY"
    assert not result["execution_allowed"]


@pytest.mark.parametrize("bad", ["uid", "etag", "ready", "armed", "env", "task", "secret-env"])
def test_post_actual_job_faults(bad):
    m, job, session, _ = post_fixture()
    container = job["template"]["template"]["containers"][0]
    if bad in {"uid", "etag"}:
        job[bad] = "wrong"
    elif bad == "ready":
        job["terminalCondition"] = {}
    elif bad == "armed":
        container["args"] = ["--binding", "paid.json", "--approved-binding-sha256", "0" * 64]
    elif bad == "env":
        container["env"][0]["value"] = "wrong"
    elif bad == "task":
        job["template"]["taskCount"] = 2
    else:
        container["env"].append({"name": "CLOUD_RUN_EXECUTION", "value": "caller-spoof"})
    if bad not in {"uid", "etag", "ready"}:
        m["job_template_sha256"] = hashlib.sha256(i.canonical(job["template"])).hexdigest()
    with pytest.raises(i.Stop):
        setup(m, session, "post").run()


def test_oci_tamper_fails():
    m, _, session, config = post_fixture()
    config["config"]["Labels"]["org.opencontainers.image.revision"] = "wrong"
    with pytest.raises(i.Stop, match="IMAGE_DRIFT"):
        setup(m, session, "post").run()


def test_timeout_has_no_second_request():
    class Timeout(Session):
        def get(self, url, **kwargs):
            self.calls.append(url)
            raise TimeoutError("secret token")

    session = Timeout()
    with pytest.raises(TimeoutError):
        setup(session=session).run()
    assert len(session.calls) == 1


def test_oversize_stops_without_partial_receipt():
    class Large(Session):
        def get(self, url, **kwargs):
            return Response(200, {"x": "x" * 1048576})

    obj = setup(session=Large())
    with pytest.raises(i.Stop, match="BYTE_BOUND"):
        obj.get(obj.sa_url)
    assert not obj.receipts


@pytest.mark.parametrize("operation", ["permission-preflight", "collect"])
@pytest.mark.parametrize(
    "field,value",
    [
        ("INSPECTION_PHASE", "pre"),
        ("INSPECTION_PHASE", "post"),
        ("INSPECTION_MANIFEST", "{}"),
        ("INSPECTION_HASH", "a" * 64),
    ],
)
def test_legacy_rejects_each_inspector_input_before_wif(operation, field, value):
    assert legacy_guard(operation, {field: value}) != 0


def legacy_guard(operation, overrides):
    import os
    import subprocess

    text = (ROOT / ".github/workflows/capture-fl03-baseline-wif-dev.yml").read_text()
    block = (
        text.split("      - name: Validate fixed target before WIF\n", 1)[1]
        .split("      - name:", 1)[0]
        .split("        run: |\n", 1)[1]
    )
    block = "\n".join(line[10:] for line in block.splitlines())
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    env = {
        **os.environ,
        "EXPECTED_PROJECT": i.PROJECT,
        "EXPECTED_WIF_ACCOUNT": "tlws-mf-data-deploy-dev@trillionlane-dev.iam.gserviceaccount.com",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_SHA": head,
        "OPERATION": operation,
        "INSPECTION_PHASE": "none",
        "INSPECTION_MANIFEST": "",
        "INSPECTION_HASH": "",
        "APPROVED_INSPECTION_HASH": "a" * 64,
        "VERIFY_RUN": "",
        "VERIFY_ATTEMPT": "",
        "BUILD_RUN": "",
        "BUILD_ATTEMPT": "",
    }
    if operation == "collect":
        env.update(VERIFY_RUN="1", VERIFY_ATTEMPT="1", BUILD_RUN="1", BUILD_ATTEMPT="1")
    env.update(overrides)
    return subprocess.run(
        ["/bin/bash", "-c", block], cwd=ROOT, env=env, capture_output=True
    ).returncode


@pytest.mark.parametrize("operation", ["permission-preflight", "collect"])
def test_old_mode_defaults_still_pass_pre_wif_guard(operation):
    assert legacy_guard(operation, {}) == 0


@pytest.mark.parametrize("phase", ["pre", "post"])
def test_fixed_required_benchmark_sa_404_is_explicit_stop(phase):
    if phase == "post":
        m, _, session, _ = post_fixture()
    else:
        m, session = manifest(), Session()
    original = session.get

    def get(url, **kwargs):
        if "iam.googleapis" in url:
            return Response(404, {})
        return original(url, **kwargs)

    session.get = get
    with pytest.raises(i.Stop, match="MISSING_IDENTITY_SETUP"):
        setup(m, session, phase).run()


@pytest.mark.parametrize("operation", ["permission-preflight", "collect"])
def test_old_mode_mixed_inspector_fields_reject(operation):
    assert (
        legacy_guard(
            operation,
            {"INSPECTION_PHASE": "post", "INSPECTION_MANIFEST": "{}", "INSPECTION_HASH": "a" * 64},
        )
        != 0
    )


@pytest.mark.parametrize("field", ["VERIFY_RUN", "VERIFY_ATTEMPT", "BUILD_RUN", "BUILD_ATTEMPT"])
def test_inspector_rejects_each_legacy_input(field):
    fields = {
        "INSPECTION_PHASE": "pre",
        "INSPECTION_MANIFEST": "{}",
        "INSPECTION_HASH": "a" * 64,
        field: "1",
    }
    assert legacy_guard("vertex-metadata-inspect", fields) != 0


def test_inspector_dispatch_valid_fields_pass_guard():
    assert (
        legacy_guard(
            "vertex-metadata-inspect",
            {"INSPECTION_PHASE": "pre", "INSPECTION_MANIFEST": "{}", "INSPECTION_HASH": "a" * 64},
        )
        == 0
    )


@pytest.mark.parametrize("bad", ["missing", "extra", "wrong-id", "oracle", "missing-sha"])
def test_exact_eleven_input_roster(bad):
    m = manifest()
    if bad == "missing":
        m["objects"].pop()
    elif bad == "extra":
        m["objects"].append(dict(m["objects"][0]))
    elif bad == "wrong-id":
        m["objects"][1]["name"] = (
            m["objects"][1]["name"].split("/inputs/")[0]
            + "/inputs/q-"
            + ("0" * 64)
            + ".private.json"
        )
    elif bad == "oracle":
        m["objects"][1]["name"] = (
            m["objects"][1]["name"].split("/inputs/")[0] + "/inputs/oracle.private.json"
        )
    else:
        del m["objects"][0]["sha256"]
    with pytest.raises(i.Stop):
        setup(m)


def test_post_reads_all_eleven_exact_generations():
    m, _, session, _ = post_fixture()
    result = setup(m, session, "post").run()
    assert (
        len([url for url in session.calls if "/o/" in url]) == 12
    )  # eleven request inputs plus the distinct binding object
    assert result["input_sha256_basis"] == "SOURCE_BOUND_APPROVED_MANIFEST_NOT_CONTENT_READ"


def test_dispatch_cannot_self_approve_manifest_pair():
    fields = {
        "INSPECTION_PHASE": "pre",
        "INSPECTION_MANIFEST": "forged",
        "INSPECTION_HASH": "a" * 64,
        "APPROVED_INSPECTION_HASH": "",
    }
    assert legacy_guard("vertex-metadata-inspect", fields) != 0
    fields["APPROVED_INSPECTION_HASH"] = "b" * 64
    assert legacy_guard("vertex-metadata-inspect", fields) != 0


def test_approved_pre_manifest_cannot_be_reinterpreted_as_post():
    m = manifest()
    raw = i.canonical(m)
    with pytest.raises(i.Stop, match="MANIFEST_PHASE"):
        i.contract(raw, hashlib.sha256(raw).hexdigest(), "post")


@pytest.mark.parametrize(
    "bad",
    [
        "missing",
        "writable",
        "wrong-dir",
        "extra-option",
        "wrong-bucket",
        "extra-volume",
        "missing-mount",
        "extra-mount",
        "wrong-path",
        "armed",
    ],
)
def test_exact_binding_mount_independent_of_template_hash(bad):
    m, job, session, _ = post_fixture()
    t = job["template"]["template"]
    c = t["containers"][0]
    if bad == "armed":
        c["args"] = ["--binding-generation", "123"]
    elif "mount" in bad or bad == "wrong-path":
        c["volumeMounts"] = (
            [] if bad == "missing-mount" else [{"name": "unapproved", "mountPath": "/private"}]
        )
    else:
        t["volumes"] = (
            [] if bad == "missing" else [{"name": "unapproved", "gcs": {"readOnly": False}}]
        )
    m["job_template_sha256"] = hashlib.sha256(i.canonical(job["template"])).hexdigest()
    with pytest.raises(i.Stop):
        setup(m, session, "post").run()


@pytest.mark.parametrize("bad", ["name", "generation", "size", "crc32c"])
def test_separate_binding_object_metadata_mismatch(bad):
    m, _, session, _ = post_fixture()
    original = session.get

    def get(url, **kwargs):
        result = original(url, **kwargs)
        if "runtime.json" in url:
            data = __import__("json").loads(result.data)
            data[bad] = "wrong"
            return Response(200, data)
        return result

    session.get = get
    with pytest.raises(i.Stop, match="OBJECT_DRIFT"):
        setup(m, session, "post").run()


def test_binding_cannot_be_an_oracle_or_request_object():
    m = manifest()
    m["binding_object"]["name"] = m["objects"][0]["name"]
    with pytest.raises(i.Stop, match="BINDING_TARGET"):
        setup(m)


def test_pre_binding_future_hash_may_be_unknown():
    m = manifest()
    m["binding_object"]["sha256"] = None
    assert setup(m).run()["state"] == "EXPECTED_SETUP_ABSENCE"


@pytest.mark.parametrize(
    "terminal",
    [
        None,
        [],
        "Ready",
        {},
        {"type": "Ready", "state": "CONDITION_FAILED"},
        {"type": "Ready", "state": "CONDITION_PENDING"},
        {"type": "Other", "state": "CONDITION_SUCCEEDED"},
    ],
)
def test_post_terminal_rejects_misleading_subresource(terminal):
    m, j, session, _ = post_fixture()
    j["terminalCondition"] = terminal
    j["conditions"] = [{"type": "Ready", "state": "CONDITION_SUCCEEDED"}]
    with pytest.raises(i.Stop, match="JOB_NOT_READY"):
        setup(m, session, "post").run()


def test_post_terminal_success_without_ready_diagnostics():
    m, j, session, _ = post_fixture()
    j["conditions"] = [{"type": "ResourcesAvailable", "state": "CONDITION_SUCCEEDED"}]
    assert setup(m, session, "post").run()["state"] == "UNARMED_METADATA_MATCH"


def test_b_binding_bootstrap_bound_matches_worker_before_provider():
    m = manifest()
    m["binding_object"]["size"] = 32769
    raw = i.canonical(m)
    with pytest.raises(i.Stop, match="OBJECT_BOUND"):
        i.contract(raw, hashlib.sha256(raw).hexdigest(), "pre")


def chain_post_fixture(fault=None):
    """Real POST fake adapter; preserve noncanonical originals, no added reader GETs."""
    import copy

    m, job, session, _ = post_fixture()
    urls = {
        key: i.REGISTRY
        + ("/blobs/sha256:" if key == "config" else "/manifests/sha256:")
        + m["image"][key]
        for key in ("index", "platform", "config")
    }
    docs = {key: __import__("json").loads(session.get(url).data) for key, url in urls.items()}
    session.calls.clear()
    if fault == "source":
        docs["config"]["config"]["Labels"]["org.opencontainers.image.revision"] = "c" * 40
    if fault == "os":
        docs["config"]["os"] = "windows"
    if fault == "arch":
        docs["config"]["architecture"] = "arm64"
    if fault == "config-type":
        docs["platform"]["config"]["mediaType"] = "wrong/type"
    if fault == "platform-type":
        docs["platform"]["mediaType"] = "wrong/type"
    if fault == "index-type":
        docs["index"]["mediaType"] = "wrong/type"
    if fault == "child-type":
        docs["index"]["manifests"][0]["mediaType"] = "wrong/type"
    if fault == "config-oversize":
        docs["config"]["padding"] = "x" * 17000
    if fault == "total-oversize":
        docs["config"]["padding"] = "x" * 12000
        docs["platform"]["padding"] = "x" * 8000
    import json

    raw = {}
    raw["config"] = json.dumps(docs["config"], indent=2).encode() + b"\n"
    docs["platform"]["config"].update(
        digest="sha256:" + hashlib.sha256(raw["config"]).hexdigest(),
        size=len(raw["config"]) + (1 if fault == "config-size" else 0),
    )
    raw["platform"] = json.dumps(docs["platform"], indent=2).encode() + b"\n"
    docs["index"]["manifests"][0].update(
        digest="sha256:" + hashlib.sha256(raw["platform"]).hexdigest(),
        size=len(raw["platform"]) + (1 if fault == "descriptor-size" else 0),
    )
    if fault == "duplicate":
        docs["index"]["manifests"].append(copy.deepcopy(docs["index"]["manifests"][0]))
    raw["index"] = json.dumps(docs["index"], indent=2).encode() + b"\n"
    if fault in {"index-exact", "index-oversize"}:
        raw["index"] += b" " * ((16384 if fault == "index-exact" else 16385) - len(raw["index"]))
    m["image"] = {key: hashlib.sha256(value).hexdigest() for key, value in raw.items()}
    image = "asia-south1-docker.pkg.dev/" + i.REPO + "@sha256:" + m["image"]["index"]
    c = job["template"]["template"]["containers"][0]
    c["image"] = image
    c["env"][1]["value"] = image
    m["job_template_sha256"] = hashlib.sha256(i.canonical(job["template"])).hexdigest()
    original = session.get

    def get(url, **kwargs):
        if url.startswith(i.REGISTRY):
            session.calls.append(url)
            key = next(key for key, digest in m["image"].items() if url.endswith(digest))
            response = Response(200, {})
            response.data = raw[key] + (b" " if fault == "digest" and key == "index" else b"")
            return response
        return original(url, **kwargs)

    session.get = get
    return m, session, raw


@pytest.mark.parametrize("fault", [None, "index-exact"])
def test_actual_post_retained_original_roundtrip_to_real_launcher(tmp_path, fault):
    import base64
    import json
    import sys

    sys.path.insert(0, str(ROOT / "scripts"))
    import operate_vertex_targeted_dev as launcher

    m, session, raw = chain_post_fixture(fault)
    reader = setup(m, session, "post")
    result = reader.run()
    calls = list(session.calls)
    reference = reader.retain_oci_chain(tmp_path)
    assert session.calls == calls and len([u for u in calls if u.startswith(i.REGISTRY)]) == 3
    retained = (tmp_path / reference["filename"]).read_bytes()
    chain = json.loads(retained)
    assert set(chain) == {"index", "platform", "config"}
    assert {key: base64.b64decode(value, validate=True) for key, value in chain.items()} == raw
    assert (
        hashlib.sha256(retained).hexdigest() == reference["sha256"]
        and len(retained) == reference["bytes"] <= 24576
    )
    assert (tmp_path / reference["filename"]).stat().st_mode & 0o777 == 0o600
    assert not list(tmp_path.glob("*.pending")) and result["state"] == "UNARMED_METADATA_MATCH"
    ready = {
        "image": "asia-south1-docker.pkg.dev/" + i.REPO + "@sha256:" + m["image"]["index"],
        "runtime_source_commit": m["source_commit"],
        "image_chain": chain,
    }
    assert len(launcher.canonical(ready)) <= 32768
    assert launcher.execution_image(ready).endswith("@sha256:" + m["image"]["platform"])
    with pytest.raises(ValueError):
        launcher.approved(b" " * 32769, "a" * 64)


@pytest.mark.parametrize(
    "fault",
    [
        "digest",
        "source",
        "os",
        "arch",
        "index-type",
        "platform-type",
        "child-type",
        "config-type",
        "config-size",
        "descriptor-size",
        "duplicate",
        "index-oversize",
        "config-oversize",
        "total-oversize",
    ],
)
def test_actual_post_chain_fault_before_private_output(tmp_path, fault):
    m, session, _ = chain_post_fixture(fault)
    reader = setup(m, session, "post")
    with pytest.raises(i.Stop):
        reader.run()
    with pytest.raises(i.Stop):
        reader.retain_oci_chain(tmp_path)
    assert not list(tmp_path.iterdir())
    assert len([u for u in session.calls if u.startswith(i.REGISTRY)]) <= 3


@pytest.mark.parametrize("fault", ["tamper", "truncate"])
def test_retained_internal_bytes_revalidated_before_write(tmp_path, fault):
    m, session, _ = chain_post_fixture()
    reader = setup(m, session, "post")
    reader.run()
    raw = reader._oci_originals["index"]
    reader._oci_originals["index"] = raw[:-1] if fault == "truncate" else raw + b" "
    with pytest.raises(i.Stop):
        reader.retain_oci_chain(tmp_path)
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "fault",
    [
        "collision",
        "pending-symlink",
        "output-symlink",
        "short-write",
        "tamper-write",
        "truncate-write",
        "fdopen-failure",
        "file-fsync",
        "dir-fsync",
        "final-dir-fsync",
        "link-failure",
    ],
)
def test_private_output_durability_failures_never_publish_partial(tmp_path, monkeypatch, fault):

    m, session, _ = chain_post_fixture()
    reader = setup(m, session, "post")
    reader.run()
    final = tmp_path / "OCI_CHAIN.private.json"
    target = tmp_path / "untouched"
    target.write_bytes(b"old")
    output = tmp_path
    if fault == "collision":
        final.write_bytes(b"original")
    if fault == "pending-symlink":
        (tmp_path / "OCI_CHAIN.private.json.pending").symlink_to(target)
    if fault == "output-symlink":
        output = tmp_path / "alias"
        output.symlink_to(tmp_path, target_is_directory=True)
    original_fdopen = i.os.fdopen
    if fault in {"short-write", "tamper-write", "truncate-write"}:

        class File:
            def __init__(self, fd, mode):
                self.stream = original_fdopen(fd, mode)

            def __enter__(self):
                self.stream.__enter__()
                return self

            def __exit__(self, *args):
                return self.stream.__exit__(*args)

            def __getattr__(self, key):
                return getattr(self.stream, key)

            def write(self, raw):
                if fault == "short-write":
                    return self.stream.write(raw[: len(raw) // 2])
                if fault == "tamper-write":
                    return self.stream.write(b"X" + raw[1:])
                count = self.stream.write(raw)
                self.stream.truncate(count - 1)
                return count

        monkeypatch.setattr(i.os, "fdopen", File)
    if fault == "fdopen-failure":
        monkeypatch.setattr(
            i.os, "fdopen", lambda *a, **k: (_ for _ in ()).throw(OSError("private"))
        )
    if fault in {"file-fsync", "dir-fsync", "final-dir-fsync"}:
        original = i.os.fsync
        calls = []

        def sync(fd):
            calls.append(fd)
            if len(calls) == {"file-fsync": 1, "dir-fsync": 2, "final-dir-fsync": 3}[fault]:
                raise OSError("secret path")
            return original(fd)

        monkeypatch.setattr(i.os, "fsync", sync)
    if fault == "link-failure":
        monkeypatch.setattr(
            i.os, "link", lambda *a, **kw: (_ for _ in ()).throw(OSError("private"))
        )
    with pytest.raises(i.Stop, match="OCI_CHAIN_OUTPUT_STOP"):
        reader.retain_oci_chain(output)
    assert target.read_bytes() == b"old"
    if fault == "collision":
        assert final.read_bytes() == b"original"
    elif fault in {"dir-fsync", "final-dir-fsync"}:
        # Atomic final is complete, but not accepted because durability is unknown.
        assert (
            hashlib.sha256(final.read_bytes()).hexdigest()
            == hashlib.sha256(
                i.canonical(i.validated_oci_chain(reader._oci_originals, m))
            ).hexdigest()
        )
    else:
        assert not final.exists()
    with pytest.raises(i.Stop):
        reader.retain_oci_chain(output)


def configure_private_main(monkeypatch, m, session):
    import sys
    import types
    import requests

    raw = i.canonical(m)
    pin = hashlib.sha256(raw).hexdigest()
    for key, value in dict(
        APPROVED_INSPECTION_HASH=pin,
        GITHUB_REPOSITORY="trillionlane/tlws-mfindia",
        GITHUB_REPOSITORY_ID="1403671867",
        GITHUB_REF="refs/heads/main",
        GITHUB_RUN_ATTEMPT="1",
        EXPECTED_WIF_PROVIDER=m["observer_provider"],
        GITHUB_SHA=m["observer_source_commit"],
        EXPECTED_PROJECT=i.PROJECT,
        EXPECTED_WIF_ACCOUNT="tlws-mf-data-deploy-dev@trillionlane-dev.iam.gserviceaccount.com",
    ).items():
        monkeypatch.setenv(key, value)
    events = []

    class Auth:
        def __init__(self, env):
            pass

        def command(self, *args):
            events.append("auth")
            return "fake-token"

        def revalidate(self):
            events.append("revalidate")

    monkeypatch.setitem(sys.modules, "fl03_wif_baseline", types.SimpleNamespace(Auth=Auth))
    session.mount = lambda *a, **k: None
    session.close = lambda: events.append("close")
    monkeypatch.setattr(requests, "Session", lambda: session)
    original = i.Inspector.retain_oci_chain

    def retain(self, output):
        events.append("retain")
        return original(self, output)

    monkeypatch.setattr(i.Inspector, "retain_oci_chain", retain)
    return raw, pin, events


@pytest.mark.parametrize("fault", [None, "write-failure", "auth-failure", "pre"])
def test_actual_main_retains_only_after_auth_and_no_success_on_failure(
    tmp_path, monkeypatch, fault, capsys
):
    import json
    import sys

    if fault == "pre":
        m, session = manifest(), Session()
    else:
        m, session, _ = chain_post_fixture()
    raw, pin, events = configure_private_main(monkeypatch, m, session)
    if fault == "write-failure":
        monkeypatch.setattr(
            i.os, "fsync", lambda fd: (_ for _ in ()).throw(OSError("TOKEN_secret"))
        )
    if fault == "auth-failure":

        def stop(self):
            raise ValueError("TOKEN_secret")

        monkeypatch.setattr(sys.modules["fl03_wif_baseline"].Auth, "revalidate", stop)
    path = tmp_path / "manifest"
    path.write_bytes(raw)
    out = tmp_path / "private"
    code = i.main(
        [
            "--phase",
            m["phase"],
            "--manifest",
            str(path),
            "--manifest-sha256",
            pin,
            "--output",
            str(out),
        ]
    )
    receipt = json.loads((out / "RECEIPT.json").read_bytes())
    assert code == (1 if fault in {"write-failure", "auth-failure"} else 0)
    captured = capsys.readouterr()
    assert not captured.out and not captured.err
    assert (
        "TOKEN_secret" not in (out / "RECEIPT.json").read_text()
        and "fake-token" not in (out / "RECEIPT.json").read_text()
    )
    if fault is None:
        assert events.index("revalidate") < events.index("retain")
        assert set(receipt["oci_chain"]) == {"filename", "sha256", "bytes"}
        assert (out / "OCI_CHAIN.private.json").is_file()
    else:
        assert "oci_chain" not in receipt and not (out / "OCI_CHAIN.private.json").exists()
        if fault == "pre":
            assert "retain" not in events
        else:
            assert receipt["state"] not in {"EXPECTED_SETUP_ABSENCE", "UNARMED_METADATA_MATCH"}
