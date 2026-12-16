"""Executable setup adapter and dispatch faults: synthetic providers only."""

import base64
import copy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import zlib

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import setup_vertex_targeted_dev as s  # noqa: E402
from test_vertex_targeted_inspector import manifest, legacy_guard  # noqa: E402


def recipe(action="read-bucket"):
    m = manifest()
    old_operation = m["operation"]
    m["operation"] = "op-amcreader-targeted-20261216b"
    m["source_commit"] = "c2f319d4d15c6af2762a6fc9df0bb4906698b814"
    for row in [*m["objects"], m["binding_object"]]:
        row["name"] = row["name"].replace(old_operation, m["operation"])
    m["image"] = dict(
        index="2dd0d789f598f9aa68c8d443e8362f61fea09d3ecc9b4cad9dba28f80922f9cd",
        platform="cf46cbff388d1f85c579c165f2eefd7cfffc705f1a22e516d75bb43a0ad91004",
        config="8afa2bc81539cad852627cdc98c7a8e5a64b237e9211193ee32123881929bf86",
    )
    image = "asia-south1-docker.pkg.dev/" + s.i.REPO + "@sha256:" + m["image"]["index"]
    template = dict(
        taskCount=1,
        parallelism=1,
        template=dict(
            serviceAccount=s.i.SA,
            maxRetries=0,
            timeout="1500s",
            containers=[
                dict(
                    image=image,
                    command=["python", "-m", "mfdataindia.enrichment.factsheet_targeted_worker"],
                    args=["--help"],
                    env=[
                        dict(name="DEPLOYMENT_GIT_SHA", value=m["source_commit"]),
                        dict(name="MFDATA_VERTEX_IMAGE", value=image),
                    ],
                    resources=dict(limits=dict(cpu="1", memory="1Gi")),
                )
            ],
        ),
    )
    observed = copy.deepcopy(template)
    observed["template"]["executionEnvironment"] = "EXECUTION_ENVIRONMENT_GEN2"
    m.update(job_template_sha256=s.digest(s.i.canonical(observed)), job_uid="uid", job_etag="etag")
    now = datetime.now(timezone.utc)
    r = dict(
        format="vertex-targeted-setup-v1",
        action=action,
        manifest=m,
        object_name=None,
        payload_zlib_b64=None,
        job_template=template if action == "create-job" else None,
        not_before=(now - timedelta(minutes=1)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        not_after=(now + timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    if action in {"create-input", "create-binding", "reconcile-input"}:
        row = m["binding_object"] if action == "create-binding" else m["objects"][0]
        row.update(size=2, sha256=s.digest(b"{}"), crc32c="AAAAAA==")
        r["object_name"] = row["name"]
        if action.startswith("create-"):
            r["payload_zlib_b64"] = base64.b64encode(zlib.compress(b"{}")).decode()
    return r


def binding(r):
    raw = s.i.canonical(r)
    sha = s.digest(raw)
    return (
        raw,
        sha,
        dict(
            SETUP_APPROVED_HASH=sha,
            GITHUB_ACTIONS="true",
            GITHUB_REPOSITORY="trillionlane/tlws-mfindia",
            GITHUB_REPOSITORY_ID="1403671867",
            GITHUB_REF="refs/heads/main",
            GITHUB_RUN_ATTEMPT="1",
            GITHUB_RUN_ID="123",
            GITHUB_WORKFLOW_REF="trillionlane/tlws-mfindia/.github/workflows/capture-fl03-baseline-wif-dev.yml@refs/heads/main",
            GITHUB_SHA=r["manifest"]["observer_source_commit"],
            EXPECTED_WIF_PROVIDER=r["manifest"]["observer_provider"],
            EXPECTED_PROJECT=s.i.PROJECT,
            EXPECTED_WIF_ACCOUNT="tlws-mf-data-deploy-dev@trillionlane-dev.iam.gserviceaccount.com",
            GH_TOKEN="synthetic",
            SETUP_INTENT_ARTIFACT_ID="42",
            SETUP_INTENT_ARTIFACT_DIGEST="f" * 64,
        ),
    )


class Response:
    def __init__(self, value, status=200, headers=None):
        self.status_code, self.headers = status, headers or {}
        self.data = value if isinstance(value, bytes) else s.i.canonical(value)
        self.raw = self

    def read(self, n, **kwargs):
        return self.data[:n]

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def iter_content(self, n):
        yield self.data


class Session:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        assert kwargs["allow_redirects"] is False and kwargs["stream"] is True
        response = self.responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        return response

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)


class Auth:
    calls = 0

    def __init__(self, env=None):
        Auth.calls += 1

    def command(self, *args):
        assert args == ("auth", "print-access-token")
        return "synthetic-token"

    def revalidate(self):
        pass


def object_result(r, held=False):
    return dict(
        bucket=s.i.BUCKET,
        name=r["object_name"],
        generation="101",
        size="2",
        crc32c="AAAAAA==",
        metageneration="1",
        temporaryHold=held,
    )


def job(r):
    template = copy.deepcopy(r["job_template"] or recipe("create-job")["job_template"])
    template["template"]["executionEnvironment"] = "EXECUTION_ENVIRONMENT_GEN2"
    return dict(
        name=s.i.JOB,
        uid="uid",
        etag="etag",
        reconciling=False,
        terminalCondition=dict(type="Ready", state="CONDITION_SUCCEEDED"),
        template=template,
    )


def intent(tmp_path, r):
    raw, sha, env = binding(r)
    root = tmp_path / "attempt"
    s.prepare(root, raw, sha, env, Session([Response(dict(total_count=0, artifacts=[]))]))
    artifact = Response(
        dict(
            id=42,
            name="vertex-setup-intent-" + sha,
            workflow_run=dict(id=123),
            digest="sha256:" + "f" * 64,
            expired=False,
        )
    )
    return root, raw, sha, env, artifact


@pytest.mark.parametrize("action", sorted(s.ACTIONS))
def test_all_closed_recipes(action):
    r = recipe(action)
    s.validate(*binding(r))


@pytest.mark.parametrize(
    "key,value",
    [
        ("GITHUB_REF", "refs/heads/other"),
        ("GITHUB_RUN_ATTEMPT", "2"),
        ("EXPECTED_WIF_PROVIDER", "other"),
        ("SETUP_APPROVED_HASH", "0" * 64),
        ("GITHUB_SHA", "0" * 40),
    ],
)
def test_wrong_context_or_self_pin_zero_effect(key, value):
    raw, sha, env = binding(recipe())
    env[key] = value
    with pytest.raises(s.i.Stop):
        s.validate(raw, sha, env)


def test_changed_recipe_matching_caller_hash_is_not_approval():
    raw, sha, env = binding(recipe())
    changed = json.loads(raw)
    changed["action"] = "read-binding"
    changed = s.i.canonical(changed)
    with pytest.raises(s.i.Stop, match="APPROVAL_UNBOUND"):
        s.validate(changed, s.digest(changed), env)


@pytest.mark.parametrize("change", ["extra", "armed", "writable", "wrong-dir", "retries", "secret"])
def test_job_scope(change):
    r = recipe("create-job")
    t = r["job_template"]["template"]
    if change == "extra":
        t["extra"] = True
    if change == "armed":
        t["containers"][0]["args"] = ["--binding", "/private/runtime.json"]
    if change == "writable":
        t["volumes"] = [{"gcs": {"readOnly": False}}]
    if change == "wrong-dir":
        t["containers"][0]["volumeMounts"] = [{"mountPath": "/private"}]
    if change == "retries":
        t["maxRetries"] = 1
    if change == "secret":
        t["containers"][0]["env"].append(dict(name="SECRET", value="x"))
    with pytest.raises(s.i.Stop):
        s.validate(*binding(r))


@pytest.mark.parametrize("change", ["payload", "name", "generation", "roster", "concatenated"])
def test_input_rejection(change):
    r = recipe("create-input")
    if change == "payload":
        r["payload_zlib_b64"] = base64.b64encode(zlib.compress(b"wrong")).decode()
    if change == "name":
        r["object_name"] = "other"
    if change == "generation":
        r["manifest"]["objects"][0]["generation"] = "1"
    if change == "roster":
        r["manifest"]["objects"].pop()
    if change == "concatenated":
        r["payload_zlib_b64"] += "AAAA"
    with pytest.raises((s.i.Stop, ValueError)):
        s.validate(*binding(r))


@pytest.mark.parametrize(
    "value",
    [
        dict(total_count=1, artifacts=[]),
        dict(total_count=1, artifacts=[dict(name="other")]),
        dict(total_count=1, artifacts=[dict(name="MATCH")]),
    ],
)
def test_prior_or_incomplete_history_stops(tmp_path, value):
    raw, sha, env = binding(recipe())
    if value.get("artifacts") == [dict(name="MATCH")]:
        value["artifacts"][0]["name"] = "vertex-setup-intent-" + sha
    with pytest.raises(s.i.Stop):
        s.prepare(tmp_path / "attempt", raw, sha, env, Session([Response(value)]))


@pytest.mark.parametrize(
    "response",
    [
        Response({}, 403),
        Response({}, headers={"Link": '<next>; rel="next"'}),
        Response(b"x" * 1048577),
    ],
)
def test_history_unavailable_no_permission_fallback(tmp_path, response):
    raw, sha, env = binding(recipe())
    session = Session([response])
    with pytest.raises(s.i.Stop):
        s.prepare(tmp_path / "attempt", raw, sha, env, session)
    assert len(session.calls) == 1


def test_create_only_input_real_adapter_and_exact_readback(tmp_path):
    r = recipe("create-input")
    root, raw, sha, env, artifact = intent(tmp_path, r)
    obj = object_result(r)
    cloud = Session([Response(obj), Response(obj)])
    result = s.execute(root, raw, sha, env, Session([artifact]), Auth, cloud)
    assert result["state"] == "CREATED_READBACK_CONFIRMED"
    assert [x[0] for x in cloud.calls] == ["POST", "GET"]
    assert "ifGenerationMatch=0" in cloud.calls[0][1]
    assert "generation=101" in cloud.calls[1][1]
    assert (root / "SUBMISSION_STARTED.json").exists()
    assert b"synthetic-token" not in b"".join(p.read_bytes() for p in root.iterdir())
    with pytest.raises(FileExistsError):
        s.execute(root, raw, sha, env, Session([artifact]), Auth, Session([]))


def test_uncertain_create_no_repost_and_redaction(tmp_path):
    r = recipe("create-input")
    root, raw, sha, env, artifact = intent(tmp_path, r)
    cloud = Session([RuntimeError("SECRET token DSN https://secret.invalid")])
    result = s.execute(root, raw, sha, env, Session([artifact]), Auth, cloud)
    assert result["submission_possible"] is True
    assert result["state"] == "SETUP_STOP_INSPECT_ONLY" and len(cloud.calls) == 1
    assert "SECRET" not in (root / "RECEIPT.json").read_text()


def test_binding_held_at_create_and_fresh_bucket_job_checks(tmp_path):
    r = recipe("create-binding")
    root, raw, sha, env, artifact = intent(tmp_path, r)
    j = recipe("create-job")
    # Separate request B0 pin and independently approved actual GEN2 readback pin.
    obj = object_result(r, True)
    cloud = Session(
        [Response(dict(name=s.i.BUCKET)), Response(job(j)), Response(obj), Response(obj)]
    )
    result = s.execute(root, raw, sha, env, Session([artifact]), Auth, cloud)
    assert result["state"] == "CREATED_READBACK_CONFIRMED"
    assert [c[0] for c in cloud.calls] == ["GET", "GET", "POST", "GET"]
    assert b'"temporaryHold":true' in cloud.calls[2][2]["data"]


@pytest.mark.parametrize(
    "flag", ["versioning", "hierarchicalNamespace", "retentionPolicy", "defaultEventBasedHold"]
)
def test_unsupported_bucket_stops_before_upload(tmp_path, flag):
    r = recipe("create-binding")
    root, raw, sha, env, artifact = intent(tmp_path, r)
    obj = dict(name=s.i.BUCKET)
    obj[flag] = {"enabled": True} if flag in {"versioning", "hierarchicalNamespace"} else True
    cloud = Session([Response(obj)])
    result = s.execute(root, raw, sha, env, Session([artifact]), Auth, cloud)
    assert result["submission_possible"] is False and len(cloud.calls) == 1


def test_job_create_lro_readback_distinct_request_and_observed_pin(tmp_path, monkeypatch):
    monkeypatch.setattr(s.time, "sleep", lambda _: None)
    r = recipe("create-job")
    root, raw, sha, env, artifact = intent(tmp_path, r)
    name = "projects/trillionlane-dev/locations/asia-south1/operations/one"
    cloud = Session(
        [Response(dict(name=name)), Response(dict(name=name, done=True)), Response(job(r))]
    )
    result = s.execute(root, raw, sha, env, Session([artifact]), Auth, cloud)
    assert result["state"] == "UNARMED_JOB_OBSERVED"
    assert (root / "SUBMISSION_STARTED.json").exists()
    assert len(list(root.glob("OPERATION_*.json"))) == 2
    assert [c[0] for c in cloud.calls] == ["POST", "GET", "GET"]
    assert sum(c[0] == "POST" for c in cloud.calls) == 1
    assert (
        json.loads((root / "JOB_OBSERVATION.json").read_bytes())["template_sha256"]
        == r["manifest"]["job_template_sha256"]
    )
    parent = tmp_path / "separately-approved-reconcile"
    parent.mkdir()
    reconcile = recipe("reconcile-job")
    assert reconcile["manifest"]["job_template_sha256"] == r["manifest"]["job_template_sha256"]
    root2, raw2, sha2, env2, artifact2 = intent(parent, reconcile)
    read_only = Session([Response(job(r))])
    result2 = s.execute(root2, raw2, sha2, env2, Session([artifact2]), Auth, read_only)
    assert result2["state"] == "UNARMED_JOB_OBSERVED"
    assert [c[0] for c in read_only.calls] == ["GET"]


@pytest.mark.parametrize(
    "fault", ["error", "wrong-parent", "absent", "armed", "timeout", "not-ready", "no-terminal"]
)
def test_job_failures_do_not_repost(tmp_path, monkeypatch, fault):
    monkeypatch.setattr(s.time, "sleep", lambda _: None)
    r = recipe("create-job")
    root, raw, sha, env, artifact = intent(tmp_path, r)
    name = "projects/trillionlane-dev/locations/asia-south1/operations/one"
    op = dict(name=name, done=True)
    if fault == "error":
        op["error"] = dict(message="SECRET")
    if fault == "wrong-parent":
        op["name"] = "projects/other/operations/one"
    j = job(r)
    if fault == "not-ready":
        j["terminalCondition"]["state"] = "CONDITION_FAILED"
    if fault == "no-terminal":
        j.pop("terminalCondition")
    if fault == "armed":
        j["template"]["template"]["containers"][0]["args"] = ["--binding"]
    responses = [Response(op), Response({}, 404) if fault == "absent" else Response(j)]
    if fault == "timeout":
        responses = [Response(dict(name=name)) for _ in range(21)]
    cloud = Session(responses)
    result = s.execute(root, raw, sha, env, Session([artifact]), Auth, cloud)
    assert result["state"] == "SETUP_STOP_INSPECT_ONLY"
    assert sum(c[0] == "POST" for c in cloud.calls) == 1
    assert "SECRET" not in (root / "RECEIPT.json").read_text()


def test_reconcile_absence_never_creates(tmp_path):
    r = recipe("reconcile-input")
    root, raw, sha, env, artifact = intent(tmp_path, r)
    cloud = Session([Response({}, 404)])
    result = s.execute(root, raw, sha, env, Session([artifact]), Auth, cloud)
    assert result["state"] == "NOT_FOUND_READ_ONLY_NO_REPOST"
    assert [x[0] for x in cloud.calls] == ["GET"]


@pytest.mark.parametrize(
    "method,url",
    [
        ("PATCH", s.JOB_URL),
        ("DELETE", s.JOB_URL),
        ("POST", s.JOB_URL + ":run"),
        ("GET", "https://secretmanager.googleapis.com/v1/x"),
        ("GET", s.BUCKET_URL + "/o/unknown"),
        ("POST", s.UPLOAD + "&other=1"),
    ],
)
def test_transport_scope_before_auth(method, url):
    session = Session([])
    auth = Auth()
    cloud = s.Cloud(auth, session, recipe()["manifest"])
    with pytest.raises(s.i.Stop, match="URL_FORBIDDEN"):
        cloud.request(method, url)
    assert not session.calls


@pytest.mark.parametrize("status", [302, 403, 409, 412, 500])
def test_http_stop_single_attempt(status):
    session = Session([Response({}, status)])
    cloud = s.Cloud(Auth(), session, recipe()["manifest"])
    with pytest.raises(s.i.Stop):
        cloud.request("GET", s.JOB_URL)
    assert len(session.calls) == 1


def test_byte_and_time_bounds():
    cloud = s.Cloud(Auth(), Session([Response(b"x" * 1048577)]), recipe()["manifest"])
    with pytest.raises(s.i.Stop, match="TRANSPORT_BOUND"):
        cloud.request("GET", s.JOB_URL)
    cloud = s.Cloud(Auth(), Session([]), recipe()["manifest"], clock=iter([0, 181]).__next__)
    with pytest.raises(s.i.Stop, match="TRANSPORT_BOUND"):
        cloud.request("GET", s.JOB_URL)


def test_unconfirmed_artifact_never_constructs_auth(tmp_path):
    r = recipe()
    root, raw, sha, env, _ = intent(tmp_path, r)
    before = Auth.calls
    with pytest.raises(s.i.Stop):
        s.execute(root, raw, sha, env, Session([Response({})]), Auth, Session([]))
    assert Auth.calls == before and not (root / "EXECUTION_STARTED.json").exists()


def test_cli_invalid_approval_redacts_before_importing_auth(tmp_path, monkeypatch, capsys):
    p = tmp_path / "recipe"
    p.write_text("SECRET")
    monkeypatch.setenv("SETUP_APPROVED_HASH", "a" * 64)
    assert (
        s.main(
            [
                "--mode",
                "prepare",
                "--recipe",
                str(p),
                "--approved-recipe-sha256",
                "a" * 64,
                "--output",
                str(tmp_path / "out"),
            ]
        )
        == 1
    )
    captured = capsys.readouterr()
    assert "SECRET" not in captured.out + captured.err
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    "operation", ["permission-preflight", "collect", "vertex-metadata-inspect"]
)
@pytest.mark.parametrize("field", ["SETUP_RECIPE_PRESENT", "SETUP_HASH"])
def test_existing_modes_reject_setup_fields_before_auth(operation, field):
    overrides = {field: "true" if field == "SETUP_RECIPE_PRESENT" else "x"}
    if operation == "vertex-metadata-inspect":
        overrides.update(INSPECTION_PHASE="pre", INSPECTION_MANIFEST="{}", INSPECTION_HASH="a" * 64)
    assert legacy_guard(operation, overrides) != 0


@pytest.mark.parametrize(
    "field",
    [
        "VERIFY_RUN",
        "VERIFY_ATTEMPT",
        "BUILD_RUN",
        "BUILD_ATTEMPT",
        "INSPECTION_PHASE",
        "INSPECTION_MANIFEST",
        "INSPECTION_HASH",
    ],
)
def test_setup_mode_rejects_all_unrelated_inputs_before_auth(field):
    values = dict(SETUP_RECIPE_PRESENT="true", SETUP_HASH="a" * 64, SETUP_APPROVED_HASH="a" * 64)
    values[field] = "post" if field == "INSPECTION_PHASE" else "x"
    assert legacy_guard("vertex-targeted-setup-mutating", values) != 0


def test_workflow_actual_order_and_exclusive_steps():
    text = (ROOT / ".github/workflows/capture-fl03-baseline-wif-dev.yml").read_text()
    assert (
        text.index("Prepare one-shot MUTATING")
        < text.index("Persist original targeted setup intent")
        < text.index("google-github-actions/auth@v2")
        < text.index("Execute exactly one MUTATING")
    )
    for name in [
        "Obtain existing pinned proxy artifact",
        "Install existing locked tooling",
        "One read-only operation with no follow-on",
        "Retain private bounded evidence only",
    ]:
        block = text.split("      - name: " + name, 1)[1].split("      - ", 1)[0]
        assert "inputs.operation != 'vertex-targeted-setup-mutating'" in block
    assert "actions: write" not in text
    assert text.count("actions: read") == 1
    assert "vertex-setup/INTENT.json" in text
    assert (
        "vertex-setup-recipe.json"
        not in text.split("Retain redacted targeted setup outcome only", 1)[1]
    )


def test_setup_default_mode_and_self_pin_guard():
    good = dict(SETUP_RECIPE_PRESENT="true", SETUP_HASH="a" * 64, SETUP_APPROVED_HASH="a" * 64)
    assert legacy_guard("vertex-targeted-setup-mutating", good) == 0
    good["SETUP_APPROVED_HASH"] = "b" * 64
    assert legacy_guard("vertex-targeted-setup-mutating", good) != 0


def test_failed_durable_marker_stops_before_auth(tmp_path, monkeypatch):
    r = recipe("create-input")
    root, raw, sha, env, artifact = intent(tmp_path, r)
    original = s.store
    before = Auth.calls

    def fail(root, name, value):
        if name == "EXECUTION_STARTED.json":
            raise OSError("private state path")
        return original(root, name, value)

    monkeypatch.setattr(s, "store", fail)
    with pytest.raises(OSError):
        s.execute(root, raw, sha, env, Session([artifact]), Auth, Session([]))
    assert Auth.calls == before


def test_failed_submission_marker_no_mutation(tmp_path, monkeypatch):
    r = recipe("create-input")
    root, raw, sha, env, artifact = intent(tmp_path, r)
    original = s.store

    def fail(root, name, value):
        if name == "SUBMISSION_STARTED.json":
            raise OSError("SECRET")
        return original(root, name, value)

    monkeypatch.setattr(s, "store", fail)
    cloud = Session([])
    result = s.execute(root, raw, sha, env, Session([artifact]), Auth, cloud)
    assert result["state"] == "SETUP_STOP_INSPECT_ONLY" and not result["submission_possible"]
    assert not cloud.calls


def test_failure_receipt_cannot_persist_never_returns_success(tmp_path, monkeypatch):
    r = recipe("create-input")
    root, raw, sha, env, artifact = intent(tmp_path, r)
    original = s.store

    def fail(root, name, value):
        if name == "RECEIPT.json":
            raise OSError("cannot persist")
        return original(root, name, value)

    monkeypatch.setattr(s, "store", fail)
    cloud = Session([RuntimeError("SECRET")])
    with pytest.raises(OSError):
        s.execute(root, raw, sha, env, Session([artifact]), Auth, cloud)
    assert len(cloud.calls) == 1 and (root / "SUBMISSION_STARTED.json").exists()


@pytest.mark.parametrize(
    "field,value",
    [
        ("id", 999),
        ("expired", True),
        ("name", "other"),
        ("digest", "sha256:" + "0" * 64),
        ("workflow_run", dict(id=999)),
    ],
)
def test_artifact_drift_stops_before_auth(tmp_path, field, value):
    r = recipe()
    root, raw, sha, env, artifact = intent(tmp_path, r)
    obj = json.loads(artifact.data)
    obj[field] = value
    before = Auth.calls
    with pytest.raises(s.i.Stop, match="DURABLE_INTENT_UNCONFIRMED"):
        s.execute(root, raw, sha, env, Session([Response(obj)]), Auth, Session([]))
    assert Auth.calls == before


def test_create_readback_generation_drift_not_success(tmp_path):
    r = recipe("create-input")
    root, raw, sha, env, artifact = intent(tmp_path, r)
    first = object_result(r)
    second = {**first, "generation": "102"}
    result = s.execute(
        root, raw, sha, env, Session([artifact]), Auth, Session([Response(first), Response(second)])
    )
    assert result["state"] == "SETUP_STOP_INSPECT_ONLY" and result["submission_possible"]


def test_no_unknown_action_or_extra_fields():
    for key, value in [
        ("action", "run-job"),
        ("url", "https://evil.invalid"),
        ("command", "anything"),
    ]:
        r = recipe()
        r[key] = value
        with pytest.raises(s.i.Stop):
            s.validate(*binding(r))


def test_workflow_never_puts_private_recipe_in_environment_or_command():
    text = (ROOT / ".github/workflows/capture-fl03-baseline-wif-dev.yml").read_text()
    assert "SETUP_RECIPE: " not in text
    assert "${{ inputs.setup_recipe_json }}" not in text
    assert 'os.environ["GITHUB_EVENT_PATH"]' in text
    assert '"vertex-setup-recipe.json").write_bytes' in text


@pytest.mark.parametrize(
    "url",
    [
        "https://api.github.com/repos/other/repo/actions/artifacts/42",
        s.API + "/42/zip",
        s.API + "?per_page=100",
        s.API + "?name=vertex-setup-intent-" + "a" * 64 + "&per_page=100&page=2",
        "https://api.github.com/repos/trillionlane/tlws-mfindia/actions/workflows/x/dispatches",
        s.API + "/42?other=1",
    ],
)
def test_github_scope_no_dispatch_download_or_cross_repo(url):
    session = Session([])
    with pytest.raises(s.i.Stop, match="GITHUB_SCOPE"):
        s.github(session, {"GH_TOKEN": "synthetic"}, url)
    assert not session.calls


def test_github_transport_is_existing_token_get_only():
    session = Session([Response(dict(total_count=0, artifacts=[]))])
    s.github(
        session,
        {"GH_TOKEN": "existing-only"},
        s.API + "?name=vertex-setup-intent-" + "a" * 64 + "&per_page=100",
    )
    method, url, kwargs = session.calls[0]
    assert method == "GET" and url.startswith(s.API + "?")
    assert kwargs["headers"]["Authorization"] == "Bearer existing-only"
    assert kwargs["allow_redirects"] is False


def test_workflow_permission_delta_is_only_job_actions_read():
    import subprocess

    text = (ROOT / ".github/workflows/capture-fl03-baseline-wif-dev.yml").read_text()
    old = subprocess.check_output(
        [
            "git",
            "show",
            "7fe3c8469a8355b510f62a772990e4b4444756dd:.github/workflows/capture-fl03-baseline-wif-dev.yml",
        ],
        cwd=ROOT,
        text=True,
    )

    def permissions(value):
        top = value.split("permissions:\n", 1)[1].split("\nconcurrency:", 1)[0]
        job = value.split("    permissions:\n", 1)[1].split("    env:", 1)[0]
        return top, [
            x.strip() for x in job.splitlines() if x.strip() and not x.strip().startswith("#")
        ]

    before, after = permissions(old), permissions(text)
    assert before[0] == after[0]
    assert after[1] == before[1] + ["actions: read"]
    assert "secrets." not in text and "PAT_TOKEN" not in text
    assert "GH_TOKEN: ${{ github.token }}" in text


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
def test_terminal_job_readback_rejects_misleading_subresource(tmp_path, terminal):
    r = recipe("create-job")
    obj = job(r)
    obj["terminalCondition"] = terminal
    obj["conditions"] = [{"type": "Ready", "state": "CONDITION_SUCCEEDED"}]
    cloud = s.Cloud(Auth(), Session([Response(obj)]), r["manifest"])
    with pytest.raises(s.i.Stop, match="JOB_READBACK"):
        s.job_readback(
            cloud,
            r["manifest"],
            "amc-reader-vertex/targeted-v1/" + r["manifest"]["operation"] + "/",
            tmp_path,
        )


def test_job_terminal_success_without_subresource_ready(tmp_path):
    r = recipe("reconcile-job")
    obj = job(r)
    obj.pop("reconciling")
    obj["conditions"] = [{"type": "ResourcesAvailable", "state": "CONDITION_SUCCEEDED"}]
    cloud = s.Cloud(Auth(), Session([Response(obj)]), r["manifest"])
    assert (
        s.job_readback(
            cloud,
            r["manifest"],
            "amc-reader-vertex/targeted-v1/" + r["manifest"]["operation"] + "/",
            tmp_path,
        )["state"]
        == "UNARMED_JOB_OBSERVED"
    )


def test_failed_guard_retains_redacted_job_observation(tmp_path):
    r = recipe("create-job")
    j = job(r)
    j["uid"] = "wrong"
    j["terminalCondition"]["state"] = "CONDITION_FAILED"
    j["terminalCondition"]["message"] = "PRIVATE_SECRET_ERROR"
    j["template"]["template"]["containers"][0]["env"].append(
        {"name": "SECRET_ENV", "value": "PRIVATE_SECRET_VALUE"}
    )
    cloud = s.Cloud(Auth(), Session([Response(j)]), r["manifest"])
    with pytest.raises(s.i.Stop):
        s.job_readback(cloud, r["manifest"], "unused", tmp_path)
    raw = (tmp_path / "JOB_OBSERVATION.json").read_bytes()
    assert b"SECRET_ENV" in raw and b"PRIVATE_SECRET" not in raw and len(raw) <= 16384


def test_observation_collision_stops_acceptance(tmp_path):
    r = recipe("create-job")
    (tmp_path / "JOB_OBSERVATION.json").write_bytes(b"original")
    cloud = s.Cloud(Auth(), Session([Response(job(r))]), r["manifest"])
    with pytest.raises(FileExistsError):
        s.job_readback(cloud, r["manifest"], "unused", tmp_path)
    assert (tmp_path / "JOB_OBSERVATION.json").read_bytes() == b"original"


def test_absent_job_observation_preserves_absence(tmp_path):
    r = recipe("create-job")
    cloud = s.Cloud(Auth(), Session([Response({}, 404)]), r["manifest"])
    assert (
        s.job_readback(cloud, r["manifest"], "unused", tmp_path)["state"]
        == "NOT_FOUND_READ_ONLY_NO_REPOST"
    )
    assert json.loads((tmp_path / "JOB_OBSERVATION.json").read_bytes())["absent"] is True


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        {"template": {"template": {"containers": "wrong"}}},
        {
            "template": {
                "template": {"containers": [{"env": [{"name": "X" * 128} for _ in range(128)]}]}
            }
        },
    ],
)
def test_invalid_or_oversize_observation_stops(tmp_path, bad):
    with pytest.raises(s.i.Stop):
        s.record_job_observation(tmp_path, bad)
    assert not (tmp_path / "JOB_OBSERVATION.json").exists()


@pytest.mark.parametrize("fault", ["request-pin", "old-job", "old-operation"])
def test_new_b_create_cannot_accept_stale_or_old_scope(tmp_path, monkeypatch, fault):
    r = recipe("create-job")
    if fault == "request-pin":
        r["manifest"]["job_template_sha256"] = s.digest(s.i.canonical(r["job_template"]))
        root, raw, pin, env, artifact = intent(tmp_path, r)
        name = "projects/trillionlane-dev/locations/asia-south1/operations/one"
        cloud = Session([Response(dict(name=name, done=True)), Response(job(r))])
        result = s.execute(root, raw, pin, env, Session([artifact]), Auth, cloud)
        assert result["state"] == "SETUP_STOP_INSPECT_ONLY" and result["cause"] == "JOB_PIN"
        assert sum(c[0] == "POST" for c in cloud.calls) == 1
    else:
        r["manifest"]["job" if fault == "old-job" else "operation"] = (
            (s.i.JOB.removesuffix("b") + "a")
            if fault == "old-job"
            else "op-amcreader-targeted-20261214a"
        )
        with pytest.raises(s.i.Stop):
            s.validate(*binding(r))


def test_create_requires_independently_reviewed_observed_pin_before_submit():
    r = recipe("create-job")
    r["manifest"]["job_template_sha256"] = None
    with pytest.raises(s.i.Stop, match="JOB_PIN"):
        s.validate(*binding(r))
