"""Provider-free real CLI/controller boundaries; never live WIF or DB evidence."""

from copy import deepcopy
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
from types import SimpleNamespace
from unittest import mock
import zlib
import base64

import pytest

ROOT = Path(__file__).resolve().parents[1]
# Direct imports mirror the real CLI's bytecode-free operational boundary.
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "scripts"))
c = importlib.import_module("nse_ops.controller")
policy = importlib.import_module("nse_ops.target_policy")

spec = importlib.util.spec_from_file_location(
    "nse_cli_under_test", ROOT / "scripts/rollout_verified_review_dev.py"
)
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)


def data(**overrides):
    return {
        "format": "mfdata-nse-dev-operation-v1",
        "action": "bootstrap",
        "operation_id": "op-nse261202a",
        "controller_git_sha": "a" * 40,
        "runtime_bundle_sha256": c.bundle()[1],
        "expires_at": "2099-12-02T18:00:00Z",
        **overrides,
    }


def manifest(**overrides):
    return c.Manifest.model_validate(data(**overrides))


def invoke(tmp_path, value, *, sha="a" * 40, seal=None, command="validate"):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(value))
    approval = seal or c.Manifest.model_validate(value).seal
    return cli.main(
        [command, "--manifest", str(path), "--approved-hash", approval, "--git-sha", sha]
    )


def test_actual_entrypoint_validate_and_hash_are_provider_free(tmp_path, capsys):
    with mock.patch.object(c, "Cloud", side_effect=AssertionError("NO_CLOUD")):
        assert invoke(tmp_path, data()) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["cloud_calls"] == 0 and result["live_prerequisites"] == "UNVERIFIED"
        assert invoke(tmp_path, data(), command="hash") == 0
        assert json.loads(capsys.readouterr().out)["manifest_hash"] == manifest().seal


@pytest.mark.parametrize(
    "change",
    [
        {"action": "unknown"},
        {"unexpected": "field"},
        {"runtime_bundle_sha256": "0" * 64},
        {"operation_id": "../other"},
        {
            "inputs": {
                "source": {"name": "arbitrary", "generation": "1", "sha256": "0" * 64, "bytes": 1}
            }
        },
    ],
)
def test_bad_route_or_profile_rejected_before_cloud(tmp_path, change):
    value = data(**change)
    path = tmp_path / "invalid.json"
    path.write_text(json.dumps(value))
    with mock.patch.object(c, "Cloud") as cloud, pytest.raises(ValueError):
        cli.main(
            [
                "validate",
                "--manifest",
                str(path),
                "--approved-hash",
                "0" * 64,
                "--git-sha",
                "a" * 40,
            ]
        )
    cloud.assert_not_called()


@pytest.mark.parametrize("defect", ["sha", "approval", "expired", "duplicate"])
def test_actual_entrypoint_rejects_source_approval_time_and_duplicate_input(tmp_path, defect):
    value = data()
    approval = manifest().seal
    if defect == "expired":
        value["expires_at"] = "2000-01-01T00:00:00Z"
        approval = c.Manifest.model_validate(value).seal
    path = tmp_path / "invalid.json"
    raw = json.dumps(value)
    if defect == "duplicate":
        raw = raw[:-1] + ',"action":"bootstrap"}'
    path.write_text(raw)
    with mock.patch.object(c, "Cloud") as cloud, pytest.raises(ValueError):
        cli.main(
            [
                "validate",
                "--manifest",
                str(path),
                "--approved-hash",
                "0" * 64 if defect == "approval" else approval,
                "--git-sha",
                "b" * 40 if defect == "sha" else "a" * 40,
            ]
        )
    cloud.assert_not_called()


def test_existing_fund_review_route_still_uses_original_loader(tmp_path, capsys):
    path = tmp_path / "legacy.json"
    path.write_text('{"format":"mfdata-review-dev-rollout-v1"}')
    legacy = SimpleNamespace(seal="legacy")
    with (
        mock.patch.object(cli, "load_manifest", return_value=legacy) as load,
        mock.patch.object(c, "dispatch") as nse,
    ):
        assert (
            cli.main(
                [
                    "validate",
                    "--manifest",
                    str(path),
                    "--approved-hash",
                    "old",
                    "--git-sha",
                    "a" * 40,
                ]
            )
            == 0
        )
    load.assert_called_once()
    nse.assert_not_called()
    assert json.loads(capsys.readouterr().out)["manifest_hash"] == "legacy"


def test_inline_runtime_is_small_complete_and_linux_only():
    packed, bound = c.bundle()
    raw = zlib.decompress(base64.b64decode(packed))
    assert c.sha256(raw).hexdigest() == bound and len(packed.encode()) <= 32768
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        assert {m.name for m in archive.getmembers()} == {
            "database_core.py",
            "worker.py",
            "profile.json",
        }
        assert all(m.isfile() for m in archive.getmembers())
    body = c.job_body(manifest())
    task = body["template"]["template"]
    container = task["containers"][0]
    assert task["maxRetries"] == 0 and body["template"]["taskCount"] == 1
    assert task["serviceAccount"] == c.PROFILE["runtime_accounts"]["bootstrap"]
    assert container["image"] == c.PROFILE["application"]["image"]
    assert container["command"] == ["/app/.venv/bin/python"] and container["args"][0] == "-B"
    assert "/Users/" not in json.dumps(body) and "--gcloud-auth" not in json.dumps(body)
    assert "mfdata_review_clone_control" not in json.dumps(body)
    assert [v["secret"]["items"][0]["version"] for v in task["volumes"] if "secret" in v] == [
        "1",
        "1",
    ]


def test_recovery_is_a_sealed_bootstrap_only_mode_with_exact_mounts():
    recovery = manifest(reuse_bootstrap_credentials=True)
    assert recovery.seal != manifest().seal
    task = c.job_body(recovery)["template"]["template"]
    assert task["serviceAccount"] == c.PROFILE["runtime_accounts"]["bootstrap"]
    assert {
        value["secret"]["secret"]: value["secret"]["items"][0]["version"]
        for value in task["volumes"] if "secret" in value
    } == {name: "1" for name in c.PROFILE["secret_ids"].values()}
    with pytest.raises(ValueError, match="NSE_RECOVERY_ACTION_DIFFERS"):
        manifest(action="publish", reuse_bootstrap_credentials=True)
    with pytest.raises(ValueError, match="valid boolean"):
        manifest(reuse_bootstrap_credentials="true")


def wif(tmp_path, **changes):
    value = {
        "type": "external_account",
        "audience": c.PROVIDER,
        "subject_token_type": "urn:ietf:params:oauth:token-type:jwt",
        "token_url": "https://sts.googleapis.com/v1/token",
        "service_account_impersonation_url": "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/"
        + c.PROFILE["controller"]
        + ":generateAccessToken",
        "credential_source": {"url": "https://vstoken.actions.githubusercontent.com/fake-fixture"},
    }
    value.update(changes)
    path = tmp_path / "synthetic-external-account.json"
    path.write_text(json.dumps(value))
    return {
        "GITHUB_ACTIONS": "true",
        "GITHUB_REPOSITORY": "trillionlane/tlws-mfindia",
        "GITHUB_REPOSITORY_ID": "1403671867",
        "GITHUB_REF": "refs/heads/main",
        "GOOGLE_APPLICATION_CREDENTIALS": str(path),
        "CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE": str(path),
    }


def test_only_explicit_expected_federation_metadata_is_accepted_without_refresh(tmp_path):
    with mock.patch.object(c.subprocess, "run") as command:
        result = c.wif_environment(wif(tmp_path))
        assert result["PYTHONDONTWRITEBYTECODE"] == "1"
        command.assert_not_called()


@pytest.mark.parametrize(
    "change",
    [
        {"type": "authorized_user"},
        {"type": "service_account"},
        {"audience": "another-provider"},
        {"token_url": "https://elsewhere.invalid/token"},
        {"service_account_impersonation_url": "human-minted-token"},
        {"credential_source": {"url": "http://metadata.google.internal/token"}},
        {
            "credential_source": {
                "url": "https://vstoken.actions.githubusercontent.com/test",
                "executable": {"command": "evil"},
            }
        },
    ],
)
def test_personal_keys_wrong_provider_and_alternate_token_sources_fail_closed(tmp_path, change):
    with mock.patch.object(c.subprocess, "run") as command, pytest.raises(ValueError):
        c.wif_environment(wif(tmp_path, **change))
    command.assert_not_called()


@pytest.mark.parametrize(
    "key",
    ["GITHUB_ACTIONS", "GOOGLE_APPLICATION_CREDENTIALS", "CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE"],
)
def test_no_personal_adc_fallback_when_wif_binding_missing(tmp_path, key):
    env = wif(tmp_path)
    env.pop(key)
    with pytest.raises(ValueError):
        c.wif_environment(env)


@pytest.mark.parametrize(
    "key",
    [
        "CLOUDSDK_AUTH_ACCESS_TOKEN",
        "CLOUDSDK_AUTH_ACCESS_TOKEN_FILE",
        "CLOUDSDK_AUTH_LOGIN_CONFIG_FILE",
        "CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT",
    ],
)
def test_alternate_credential_overrides_are_rejected(tmp_path, key):
    env = wif(tmp_path)
    env[key] = "synthetic-only"
    with pytest.raises(ValueError, match="NSE_ALTERNATE_CREDENTIAL_OVERRIDE_FORBIDDEN"):
        c.wif_environment(env)


class FakeCloud:
    def __init__(self, *, fail=None):
        self.fail = fail
        self.intents = set()
        self.posts = []
        self.token = "SYNTHETIC_ONLY"

    def intent(self, manifest, stage):
        if stage in self.intents:
            raise c.RemoteUnknown("SPENT_OPERATION")
        self.intents.add(stage)

    def command(self, *args, **kwargs):
        assert args[:3] == ("sql", "instances", "describe")
        return {
            "connectionName": "trillionlane-dev:asia-south1:tlws-mf-data-dev",
            "databaseVersion": "POSTGRES_18",
        }

    def request(self, host, method, path, value=None):
        if "testIamPermissions" in path:
            return {"permissions": ["iam.serviceAccounts.actAs"]}
        if method == "GET":
            return {"template": c.job_body(manifest())["template"], "etag": "fixture-job-etag"}
        self.posts.append((method, path))
        if self.fail == "create" and ":run" not in path:
            raise c.RemoteUnknown("SYNTHETIC_SECRET_MARKER")
        if self.fail == "run" and ":run" in path:
            raise c.RemoteUnknown("SYNTHETIC_SECRET_MARKER")
        return {"name": c.PARENT + "/operations/fixture"}


def operation_fakes():
    return [
        mock.patch.object(policy, "verify", return_value={"same": "policy"}),
        mock.patch.object(policy, "runtime_prerequisites", return_value={"runtime": "fixture"}),
        mock.patch(
            "mfdataindia.review.image_provenance.verify_image",
            return_value={
                "config_digest": c.PROFILE["application"]["config_digest"],
                "resolved_image": "repository@" + c.PROFILE["application"]["platform_digest"],
            },
        ),
        mock.patch.object(
            c,
            "wait_operation",
            return_value={
                "name": c.PARENT + "/jobs/mfdata-nse-bootstrap-op-nse261202a/executions/fake",
                "succeededCount": 1,
            },
        ),
        mock.patch.object(
            c,
            "runtime_receipt",
            return_value={
                "format": "mfdata-nse-runtime-result-v1",
                "state": "VERIFIED",
                "result": {"effect": "COMMITTED_VERIFIED"},
            },
        ),
    ]


@pytest.mark.parametrize("phase,expected_count", [("create", 1), ("run", 2)])
def test_create_run_ambiguity_and_reentry_never_replay(tmp_path, phase, expected_count):
    from contextlib import ExitStack

    cloud = FakeCloud(fail=phase)
    with ExitStack() as stack:
        for patch in operation_fakes():
            stack.enter_context(patch)
        with pytest.raises(c.OperationStopped) as stopped:
            c.execute(manifest(), tmp_path / "first", cloud=cloud)
        assert stopped.value.report["effect"] == "UNKNOWN"
        assert "SYNTHETIC_SECRET_MARKER" not in json.dumps(stopped.value.report)
        assert len(cloud.posts) == expected_count
        with pytest.raises(c.OperationStopped):
            c.execute(manifest(), tmp_path / "second", cloud=cloud)
        assert len(cloud.posts) == expected_count


def test_verified_commit_survives_later_project_readback_failure(tmp_path):
    from contextlib import ExitStack

    cloud = FakeCloud()
    with ExitStack() as stack:
        patches = operation_fakes()
        stack.enter_context(
            mock.patch.object(
                policy,
                "verify",
                side_effect=[{"same": "policy"}, RuntimeError("SYNTHETIC_SECRET_MARKER")],
            )
        )
        for patch in patches[1:]:
            stack.enter_context(patch)
        with pytest.raises(c.OperationStopped) as stopped:
            c.execute(manifest(), tmp_path / "result", cloud=cloud)
    assert stopped.value.report["effect"] == "COMMITTED_VERIFIED"
    assert len(cloud.posts) == 2 and "SYNTHETIC_SECRET_MARKER" not in json.dumps(
        stopped.value.report
    )


def test_missing_runtime_capability_stops_before_durable_intent_and_dispatch(tmp_path):
    cloud = FakeCloud()
    with (
        mock.patch.object(policy, "verify", return_value={}),
        mock.patch.object(
            policy,
            "runtime_prerequisites",
            side_effect=ValueError("NSE_RUNTIME_MOUNT_ACCESS_UNVERIFIED"),
        ),
    ):
        with pytest.raises(c.OperationStopped):
            c.execute(manifest(), tmp_path / "result", cloud=cloud)
    assert cloud.posts == [] and cloud.intents == set()


@pytest.mark.parametrize(
    "variant", ["one-target", "parents-only", "extra-member", "custom-role", "unknown-title"]
)
def test_only_reviewed_two_secret_version_exclusion_is_recognized(variant):
    binding = deepcopy(policy.EXACT)
    if variant == "one-target":
        binding["condition"]["expression"] = binding["condition"]["expression"].split(" && ")[0]
    if variant == "parents-only":
        binding["condition"]["expression"] = " && ".join(
            x for x in binding["condition"]["expression"].split(" && ") if "startsWith" not in x
        )
    if variant == "extra-member":
        binding["members"].append("allUsers")
    if variant == "custom-role":
        binding["role"] = "projects/trillionlane-dev/roles/payload"
    if variant == "unknown-title":
        binding["condition"]["title"] = "other"
    with (
        mock.patch.object(policy, "permissions", return_value={policy.SECRET_ACCESS}),
        pytest.raises(ValueError),
    ):
        policy.access(None, [binding], project_scope=True)


def test_exact_exclusion_retained_and_unknown_local_condition_not_hidden():
    with mock.patch.object(policy, "permissions", return_value={policy.SECRET_ACCESS}):
        value = policy.access(None, [policy.EXACT], project_scope=True)
        assert value["members"] == [] and value["reviewed_target_exclusions"] == [policy.EXACT]
        with pytest.raises(ValueError):
            policy.access(None, [policy.EXACT], project_scope=False)
        extra = {
            "role": "roles/secretmanager.secretAccessor",
            "members": ["serviceAccount:other@invalid"],
        }
        assert (
            policy.access(None, [policy.EXACT, extra], project_scope=True)["members"]
            == extra["members"]
        )


@pytest.mark.parametrize("bindings", [[], [policy.EXACT, policy.EXACT]])
def test_missing_or_duplicate_required_exclusion_prevents_durable_intent_and_submission(
    tmp_path, bindings
):
    class PolicyCloud(FakeCloud):
        def command(self, *args, **kwargs):
            if args[:2] == ("projects", "describe"):
                return {"projectNumber": c.PROFILE["project_number"]}
            if args[:2] == ("projects", "get-iam-policy"):
                return {"bindings": deepcopy(bindings)}
            raise AssertionError("EXCLUSION_MUST_BE_CHECKED_FIRST")

    cloud = PolicyCloud()
    with (
        mock.patch.object(policy, "permissions", return_value={policy.SECRET_ACCESS}),
        mock.patch.object(policy, "runtime_prerequisites") as runtime,
        pytest.raises(c.OperationStopped) as stopped,
    ):
        c.execute(manifest(), tmp_path / "result", cloud=cloud)
    runtime.assert_not_called()
    assert cloud.intents == set() and cloud.posts == []
    assert stopped.value.report["job_submission_possible"] is False
    assert stopped.value.report["worker_submission_possible"] is False
    if not bindings:
        assert stopped.value.report["cause"] == "NSE_REQUIRED_SECRET_EXCLUSION_MISSING"


def test_exact_required_exclusion_once_passes_real_project_policy_gate():
    class PolicyCloud:
        def command(self, *args, **kwargs):
            if args[:2] == ("projects", "describe"):
                return {"projectNumber": c.PROFILE["project_number"]}
            if args[:2] == ("projects", "get-iam-policy"):
                return {"bindings": [deepcopy(policy.EXACT)]}
            if args[:2] == ("secrets", "get-iam-policy"):
                return {"bindings": []}
            if args[:3] == ("secrets", "versions", "list"):
                return [
                    {"name": "projects/135678656281/secrets/fixture/versions/1", "state": "ENABLED"}
                ]
            if args[:2] == ("secrets", "list"):
                return []
            raise AssertionError("UNEXPECTED_COMMAND")

    with mock.patch.object(policy, "permissions", return_value={policy.SECRET_ACCESS}):
        observed = policy.verify(PolicyCloud(), "bootstrap")
    assert observed["project_access"]["reviewed_target_exclusions"] == [policy.EXACT]


@pytest.mark.parametrize("drift", [None, "resource", "version", "reader"])
def test_recovery_requires_b3_secret_provenance_and_exact_migration_access(drift):
    profile = c.PROFILE
    by_name = {profile["secret_ids"][role]: role for role in ("owner", "writer")}
    project = "projects/" + profile["project_number"] + "/secrets/"

    class PolicyCloud:
        def command(self, *args, **kwargs):
            if args[:2] == ("projects", "describe"):
                return {"projectNumber": profile["project_number"]}
            if args[:2] == ("projects", "get-iam-policy"):
                return {"bindings": [deepcopy(policy.EXACT)]}
            if args[:2] == ("secrets", "get-iam-policy"):
                members = ["serviceAccount:" + profile["runtime_accounts"]["bootstrap"]]
                if drift == "reader":
                    members.append("serviceAccount:" + profile["runtime_accounts"]["publish"])
                return {"bindings": [dict(role="roles/secretmanager.secretAccessor", members=members)]}
            if args[:2] == ("secrets", "list"):
                return [
                    {"name": project + name, "createTime": (
                        "wrong-time" if drift == "resource" else
                        profile["bootstrap_recovery"][role]["secret_created_at"]
                    )} for name, role in by_name.items()
                ]
            if args[:3] == ("secrets", "versions", "list"):
                name = args[3]
                created = None if name not in by_name else profile["bootstrap_recovery"][by_name[name]]["version_created_at"]
                return [{"name": project + name + "/versions/1", "state": "ENABLED",
                         "createTime": "wrong-time" if drift == "version" else created}]
            raise AssertionError("UNEXPECTED_COMMAND")

    with mock.patch.object(policy, "permissions", return_value={policy.SECRET_ACCESS}):
        if drift is None:
            before = policy.verify(PolicyCloud(), "bootstrap", reuse_bootstrap_credentials=True)
            after = policy.verify(PolicyCloud(), "bootstrap", after=True, reuse_bootstrap_credentials=True)
            assert before == after
            with pytest.raises(ValueError, match="NSE_BOOTSTRAP_TARGET_SECRET_ALREADY_EXISTS"):
                policy.verify(PolicyCloud(), "bootstrap")
        else:
            code = "NSE_EXACT_SECRET_ACCESS_DIFFERS" if drift == "reader" else "NSE_RECOVERY_SECRET_PROVENANCE_DIFFERS"
            with pytest.raises(ValueError, match=code):
                policy.verify(PolicyCloud(), "bootstrap", reuse_bootstrap_credentials=True)


def test_publisher_database_identity_is_a_canonical_deterministic_uuid():
    from mfdataindia.nse.contract import operation

    first = c.job_body(manifest())
    env = first["template"]["template"]["containers"][0]["env"]
    value = json.loads(next(v["value"] for v in env if v["name"] == "NSE_OPERATION"))
    operation(value["database_operation_id"])
    other = c.job_body(manifest(operation_id="op-nse261202b"))
    env2 = other["template"]["template"]["containers"][0]["env"]
    changed = json.loads(next(v["value"] for v in env2 if v["name"] == "NSE_OPERATION"))
    assert value["database_operation_id"] != changed["database_operation_id"]
    assert c.job_body(manifest()) == first


def test_verified_commit_survives_diagnostic_persistence_failure(tmp_path):
    from contextlib import ExitStack

    cloud = FakeCloud()
    original = Path.write_text

    def write(path, *args, **kwargs):
        if path.name in {"runtime-result.json", "stopped.json"}:
            raise OSError("SYNTHETIC_SECRET_MARKER")
        return original(path, *args, **kwargs)

    with ExitStack() as stack:
        for patch in operation_fakes():
            stack.enter_context(patch)
        stack.enter_context(mock.patch.object(Path, "write_text", write))
        with pytest.raises(c.OperationStopped) as stopped:
            c.execute(manifest(), tmp_path / "result", cloud=cloud)
    assert stopped.value.report["effect"] == "COMMITTED_VERIFIED"
    assert len(cloud.posts) == 2 and "SYNTHETIC_SECRET_MARKER" not in json.dumps(
        stopped.value.report
    )


def test_exact_history_binding_does_not_restore_unknown_router_bytes():
    import dataset_source_history as history

    current = (ROOT / "scripts/rollout_verified_review_dev.py").read_bytes()
    document = json.loads(
        (ROOT / "docs/NSE_OPERATIONS_CURRENT_SOURCE_CHANGES_20261202.json").read_text()
    )
    row = document["modified"]["scripts/rollout_verified_review_dev.py"]
    old = history.source_native_previous(ROOT / "scripts/rollout_verified_review_dev.py", current)
    assert c.sha256(old).hexdigest() == row["previous_sha256"]
    changed = current + b"\n# unreviewed mutation\n"
    assert (
        history.source_native_previous(ROOT / "scripts/rollout_verified_review_dev.py", changed)
        != old
    )


def test_execution_requires_the_admitted_checkout_before_credential_access(tmp_path):
    with (
        mock.patch.dict(c.os.environ, {"GITHUB_SHA": "b" * 40, "RELEASE_CANDIDATE_SHA": "a" * 40}),
        mock.patch.object(c, "Cloud") as cloud,
        pytest.raises(ValueError, match="NSE_ADMITTED_CONTROLLER_SOURCE_DIFFERS"),
    ):
        c.execute(manifest(), tmp_path / "source-check")
    cloud.assert_not_called()


def test_current_tracked_source_guard_does_not_read_credentials():
    m = manifest()
    environ = {"GITHUB_SHA": m.controller_git_sha, "RELEASE_CANDIDATE_SHA": m.controller_git_sha}
    complete = SimpleNamespace(returncode=0, stdout=m.controller_git_sha + "\n")
    with mock.patch.object(c.subprocess, "run", return_value=complete) as calls:
        c.verify_controller_source(m, environ)
    assert len(calls.call_args_list) == 4
    assert all(call.args[0][0] == "git" for call in calls.call_args_list)


def test_real_cli_process_reaches_current_nse_validation_without_credentials(tmp_path):
    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(data()))
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/rollout_verified_review_dev.py"),
            "validate",
            "--manifest",
            str(path),
            "--approved-hash",
            manifest().seal,
            "--git-sha",
            "a" * 40,
        ],
        env={
            "PATH": os.environ["PATH"],
            "PYTHONPATH": str(ROOT / "src"),
        },
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {
        "manifest_hash": manifest().seal,
        "cloud_calls": 0,
        "live_prerequisites": "UNVERIFIED",
    }


def test_current_router_execute_uses_nse_controller_and_retains_commit(tmp_path, capsys):
    from contextlib import ExitStack

    path = tmp_path / "manifest.json"
    path.write_text(json.dumps(data()))
    cloud = FakeCloud()
    with ExitStack() as stack:
        for patch in operation_fakes():
            stack.enter_context(patch)
        guard = stack.enter_context(mock.patch.object(c, "verify_controller_source"))
        stack.enter_context(mock.patch.object(c, "Cloud", return_value=cloud))
        legacy = stack.enter_context(mock.patch.object(cli, "load_manifest"))
        result = cli.main(
            [
                "execute",
                "--manifest",
                str(path),
                "--approved-hash",
                manifest().seal,
                "--git-sha",
                "a" * 40,
                "--evidence-directory",
                str(tmp_path / "evidence"),
            ]
        )
    assert result == 0 and len(cloud.posts) == 2
    assert json.loads(capsys.readouterr().out)["result"]["effect"] == "COMMITTED_VERIFIED"
    guard.assert_called_once()
    legacy.assert_not_called()


def test_existing_workflow_admission_precedes_current_nse_route():
    workflow = ROOT / ".github/workflows/rollout-verified-review-dev.yml"
    # Inspect current routing directly; restore historical bytes only below.
    text = workflow.read_text()
    assert text.index("scripts/release_admission.py consume") < text.index("  rollout:")
    assert "ref: ${{ github.workflow_sha }}" in text
    assert "ref: ${{ needs.admission.outputs.candidate_sha }}" in text
    assert (
        text.index("scripts/rollout_verified_review_dev.py validate")
        < text.index("google-github-actions/auth@v2")
        < text.index("scripts/rollout_verified_review_dev.py execute")
    )
    assert 'test "$RELEASE_CANDIDATE_SHA" = "$GITHUB_SHA"' in text
    assert '--git-sha "$RELEASE_CANDIDATE_SHA"' in text
    risk = importlib.import_module("ci_risk_policy")
    paths = [
        "scripts/rollout_verified_review_dev.py",
        "tests/dataset_source_history.py",
        "docs/NSE_OPERATIONS_CURRENT_SOURCE_CHANGES_20261202.json",
        *[p.relative_to(ROOT).as_posix() for p in (ROOT / "scripts/nse_ops").iterdir()],
    ]
    assert risk.classify(paths) == "full"
    before = subprocess.check_output(
        [
            "git",
            "show",
            "74dc5110a1e017a4154e5b246e48ac1e7cac0706:" + workflow.relative_to(ROOT).as_posix(),
        ],
        cwd=ROOT,
    )
    from vertex_image_hash_history import previous as image_hash_previous

    current = workflow.read_bytes()
    assert hashlib.sha256(current).hexdigest() == (
        "8a383e4239a9b9dfd99d5b0836d7accc4594d229e90aa70cff6ba0ebf572624d"
    )
    assert image_hash_previous(workflow, current) == before
    tampered = current.replace(b"Verify installed targeted worker", b"Verify installed altered worker", 1)
    assert tampered != current
    assert image_hash_previous(workflow, tampered) != before
