"""Closed public build supply with fake command/daemon IO only."""

import copy
import importlib.util
import json
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "ci_supply", ROOT / "scripts/verify_ci_build_supply.py"
)
supply = importlib.util.module_from_spec(spec)
spec.loader.exec_module(supply)


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setattr(supply, "PLATFORM", "linux")
    temporary = tmp_path / "runner"
    temporary.mkdir(mode=0o700)
    gh_env = temporary / "env"
    gh_env.write_bytes(b"")
    daemon = tmp_path / "daemon.json"
    old = {"log-driver": "json-file", "features": {"containerd-snapshotter": True}}
    daemon.write_text(json.dumps(old))
    daemon.chmod(0o640)
    monkeypatch.setattr(supply, "DAEMON", daemon)
    home = tmp_path / "home"
    (home / ".docker").mkdir(parents=True)
    credential = home / ".docker/config.json"
    credential.write_text('{"auths":{"ignored":"NOT_REAL_SECRET"}}')
    env = dict(
        GITHUB_ACTIONS="true",
        RUNNER_ENVIRONMENT="github-hosted",
        RUNNER_OS="Linux",
        GITHUB_JOB="verify",
        GITHUB_REPOSITORY="trillionlane/tlws-mfindia",
        GITHUB_REPOSITORY_ID="1403671867",
        GITHUB_EVENT_NAME="pull_request",
        GITHUB_REF="refs/pull/233/merge",
        GITHUB_WORKFLOW_REF="trillionlane/tlws-mfindia/.github/workflows/verify.yml@refs/pull/233/merge",
        GITHUB_SHA="a" * 40,
        CI_PLAN_RESULT="success",
        CI_MODE="standard",
        CI_BINDING="b" * 64,
        RUNNER_TEMP=str(temporary),
        GITHUB_ENV=str(gh_env),
        HOME=str(home),
    )
    calls = []
    faults = {}

    def run(argv, *, timeout, env):
        calls.append((argv, timeout, copy.deepcopy(env)))
        if argv[:2] == ["git", "rev-parse"]:
            return ("c" * 40 if faults.get("checkout") else env["GITHUB_SHA"]).encode() + b"\n"
        client = temporary / "ci-build-supply/client"
        assert env["DOCKER_CONFIG"] == str(client) and json.loads(
            (client / "config.json").read_bytes()
        ) == {"auths": {}}
        assert env["DOCKER_HOST"] == "unix:///var/run/docker.sock"
        if argv[:3] == ["sudo", "-n", "install"]:
            if faults.get("install"):
                raise TimeoutError("secret")
            if not faults.get("readback"):
                daemon.write_bytes(Path(argv[-2]).read_bytes())
            return b""
        if argv[:3] == ["sudo", "-n", "systemctl"]:
            if faults.get("restart"):
                raise TimeoutError("secret")
            return b""
        if argv[:2] == ["docker", "info"]:
            info = {
                "Mirrors": [supply.MIRROR + "/"],
                "IndexConfigs": {"docker.io": {"Secure": True}},
                "InsecureRegistryCIDRs": ["127.0.0.0/8"],
            }
            if faults.get("mirror"):
                info["Mirrors"] = ["https://other.invalid"]
            if faults.get("insecure"):
                info["IndexConfigs"]["private.invalid"] = {"Secure": False}
            if faults.get("insecure-missing"):
                info.pop("IndexConfigs")
            return supply.canonical(info)
        if argv[:3] == ["docker", "buildx", "inspect"]:
            assert argv == ["docker", "buildx", "inspect"]
            if faults.get("builder-output"):
                return faults["builder-output"]
            return (
                b"Name: default\nDriver: docker-container\nNodes:\nName: node\n"
                if faults.get("driver")
                else b"Name: default\nDriver: docker\nNodes:\nName: default\nEndpoint: default\n"
            )
        if argv[:2] == ["docker", "pull"]:
            assert (
                argv[2] == "--platform=linux/amd64"
                and argv[-1] in dict(supply.IMAGES).values()
                and timeout == 180
            )
            if faults.get("pull") in {"all", argv[-1].split("/library/")[1].split(":")[0]}:
                raise TimeoutError("429 TOKEN_PRIVATE")
            return b"public progress only\n"
        if argv[:3] == ["docker", "image", "inspect"]:
            reference = argv[-1]
            name = reference.split("/library/")[1].split(":")[0]
            row = {
                "Id": "sha256:" + "c" * 64,
                "RepoDigests": ["docker.io/library/" + name + "@" + reference.rsplit("@", 1)[1]],
                "Os": "linux",
                "Architecture": "amd64",
                "RootFS": {"Type": "layers", "Layers": ["sha256:" + "d" * 64]},
            }
            if faults.get("digest"):
                row["RepoDigests"] = ["other.invalid/" + name + "@sha256:" + "e" * 64]
            if faults.get("arch"):
                row["Architecture"] = "arm64"
            if faults.get("os"):
                row["Os"] = "windows"
            if faults.get("config"):
                row["Id"] = "latest"
            if faults.get("layers"):
                row["RootFS"]["Layers"] = ["unbound"]
            return supply.canonical(row)
        pytest.fail("unexpected command " + repr(argv))

    return env, run, calls, faults, daemon, old, gh_env, credential


def test_actual_closed_adapter_preserves_config_and_two_pulls(rig):
    env, run, calls, faults, daemon, old, gh_env, credential = rig
    before = credential.read_bytes()
    result = supply.provision(env, run=run)
    assert result["state"] == "PUBLIC_BASE_SUPPLY_VERIFIED" and result["cache_hit"] == "NOT_CLAIMED"
    assert result["parent_raw_manifests"] == "NOT_EXPORTED"
    after = json.loads(daemon.read_bytes())
    assert after == {**old, "registry-mirrors": [supply.MIRROR]}
    assert [c[0][-1] for c in calls if c[0][:2] == ["docker", "pull"]] == [
        ref for _, ref in supply.IMAGES
    ]
    assert credential.read_bytes() == before
    assert (
        gh_env.read_text()
        == "DOCKER_CONFIG=" + str(Path(env["RUNNER_TEMP"]) / "ci-build-supply/client") + "\n"
    )
    assert len(result["images"]) == 2 and all(
        r["architecture"] == "amd64" for r in result["images"]
    )
    assert (
        Path(env["RUNNER_TEMP"]) / "ci-build-supply/client/config.json"
    ).stat().st_mode & 0o777 == 0o600
    commands = " ".join(" ".join(c[0]) for c in calls)
    for forbidden in (
        " login",
        "gcloud",
        "curl",
        "buildx create",
        "--driver",
        "--registry-mirror=",
        "mirror.invalid",
    ):
        assert forbidden not in commands
    assert "NOT_REAL_SECRET" not in supply.canonical(result).decode()


@pytest.mark.parametrize(
    "key,value",
    [
        ("GITHUB_ACTIONS", "false"),
        ("RUNNER_ENVIRONMENT", "self-hosted"),
        ("GITHUB_JOB", "rollout"),
        ("GITHUB_REPOSITORY", "other/repo"),
        ("GITHUB_REPOSITORY_ID", "1"),
        ("GITHUB_WORKFLOW_REF", "other"),
        ("CI_PLAN_RESULT", "failure"),
        ("CI_BINDING", "bad"),
        ("DOCKER_HOST", "tcp://foreign"),
        ("DOCKER_CONTEXT", "other"),
        ("BUILDKIT_HOST", "foreign"),
        ("BUILDX_BUILDER", "foreign"),
        ("DOCKER_AUTH_CONFIG", "TOKEN"),
        ("GOOGLE_APPLICATION_CREDENTIALS", "private"),
        ("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "private"),
    ],
)
def test_local_foreign_credential_context_stops_before_privileged_actions(rig, key, value):
    env, run, calls, _, daemon, old, _, _ = rig
    env[key] = value
    with pytest.raises(supply.Stop):
        supply.provision(env, run=run)
    assert not calls and json.loads(daemon.read_bytes()) == old


def test_local_platform_stops_without_any_command(rig, monkeypatch):
    env, run, calls, *_ = rig
    monkeypatch.setattr(supply, "PLATFORM", "darwin")
    with pytest.raises(supply.Stop):
        supply.provision(env, run=run)
    assert not calls


@pytest.mark.parametrize(
    "config",
    [
        {"registry-mirrors": ["https://other.invalid"]},
        {"registry-mirrors": [supply.MIRROR, supply.MIRROR]},
        {"insecure-registries": ["registry.invalid"]},
        {"registry-mirrors": "https://mirror.gcr.io"},
        {"registry-mirrors": ["http://mirror.gcr.io"]},
    ],
)
def test_unexpected_mirror_insecure_config_rejected_without_install(rig, config):
    env, run, calls, _, daemon, *_ = rig
    daemon.write_text(json.dumps(config))
    with pytest.raises(supply.Stop):
        supply.provision(env, run=run)
    assert all(c[0][0] == "git" for c in calls)


@pytest.mark.parametrize(
    "fault",
    [
        "checkout",
        "install",
        "readback",
        "restart",
        "mirror",
        "insecure",
        "insecure-missing",
        "driver",
        "digest",
        "arch",
        "os",
        "config",
        "layers",
    ],
)
def test_actual_command_faults_fail_closed_once(rig, fault):
    env, run, calls, faults, _, _, gh_env, _ = rig
    faults[fault] = True
    with pytest.raises(Exception):
        supply.provision(env, run=run)
    pulls = [c for c in calls if c[0][:2] == ["docker", "pull"]]
    assert len(pulls) <= 1 and len({c[0][-1] for c in pulls}) == len(pulls)
    assert not gh_env.read_bytes()
    assert not (Path(env["RUNNER_TEMP"]) / "ci-build-supply/RECEIPT.json").exists()


@pytest.mark.parametrize("image", ["python", "postgres"])
def test_cache_and_original_public_source_failure_never_retries(rig, image):
    env, run, calls, faults, _, _, gh_env, _ = rig
    faults["pull"] = image
    with pytest.raises(TimeoutError):
        supply.provision(env, run=run)
    refs = [c[0][-1] for c in calls if c[0][:2] == ["docker", "pull"]]
    assert len(refs) == (1 if image == "python" else 2) and len(refs) == len(set(refs))
    assert not gh_env.read_bytes()


def test_real_command_wrapper_timeout_and_failed_status_are_redacted(monkeypatch):
    def stop(*args, **kwargs):
        raise supply.subprocess.TimeoutExpired("command", 1, output=b"TOKEN_PRIVATE")

    monkeypatch.setattr(supply.subprocess, "run", stop)
    with pytest.raises(supply.Stop, match="COMMAND_FAILED"):
        supply.command(["fixed"], timeout=1, env={})


def test_main_unknown_exception_redacted(monkeypatch, capsys):
    monkeypatch.setattr(
        supply, "provision", lambda env: (_ for _ in ()).throw(RuntimeError("TOKEN_PRIVATE path"))
    )
    assert supply.main([]) == 1
    captured = capsys.readouterr()
    assert not captured.err and "TOKEN_PRIVATE" not in captured.out
    assert json.loads(captured.out)["reason"] == "UNCLASSIFIED_STOP"


def test_exact_workflow_step_and_every_other_step_unchanged():
    from pypdf72_source_history import previous as pypdf72_previous
    old = supply.subprocess.check_output(
        ["git", "show", "aca9b8420b83c8b64722edfcd85120150a8245ca:.github/workflows/verify.yml"],
        cwd=ROOT,
    )
    before = yaml.safe_load(old)
    path = ROOT / ".github/workflows/verify.yml"
    after = yaml.safe_load(pypdf72_previous(path, path.read_bytes()))
    bsteps = before["jobs"]["verify"]["steps"]
    asteps = after["jobs"]["verify"]["steps"]
    assert len(bsteps) == len(asteps)
    for b, a in zip(bsteps, asteps):
        if b.get("id") == "original_3":
            assert a["id"] == b["id"] and a["name"] == b["name"] and a["if"] == b["if"]
            assert a["run"].splitlines()[-1] == b["run"]
            assert "python scripts/verify_ci_build_supply.py" in a["run"]
            assert 'export DOCKER_CONFIG="$RUNNER_TEMP/ci-build-supply/client"' in a["run"]
        else:
            assert a == b
    a = copy.deepcopy(after)
    a["jobs"]["verify"]["steps"] = bsteps
    assert a == before  # Includes STANDARD/manual SQL, permissions, timeouts, admission.


@pytest.mark.parametrize("name", ["Dockerfile", "Dockerfile.restore", "Dockerfile.review-tools"])
def test_canonical_from_only_changes_revert_all_other_bytes(name):
    old = supply.subprocess.check_output(
        ["git", "show", "aca9b8420b83c8b64722edfcd85120150a8245ca:" + name], cwd=ROOT
    )
    new = (ROOT / name).read_bytes()
    for image, ref in supply.IMAGES:
        short = ref.split("/library/")[1].split("@")[0]
        new = new.replace(("FROM " + ref).encode(), ("FROM " + short).encode())
    assert new == old and b"FROM mirror.gcr.io" not in (ROOT / name).read_bytes()


@pytest.mark.parametrize(
    "name",
    [".github/workflows/verify.yml", "Dockerfile", "Dockerfile.restore", "Dockerfile.review-tools"],
)
@pytest.mark.parametrize("fault", [None, "append", "drop", "duplicate", "mode", "symlink"])
def test_strict_wholehash_inverse_preserves_historical_authority(
    tmp_path, monkeypatch, name, fault
):
    import ci_standard_preservation as preservation
    from pypdf72_source_history import previous as pypdf72_previous

    root = tmp_path / "copy"
    (root / "docs").mkdir(parents=True)
    (root / "docs/CI_BUILD_SUPPLY_PRESERVATION_20261216.json").write_bytes(
        (ROOT / "docs/CI_BUILD_SUPPLY_PRESERVATION_20261216.json").read_bytes()
    )
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    data = pypdf72_previous(ROOT / name, (ROOT / name).read_bytes())
    path.write_bytes(data)
    monkeypatch.setattr(preservation, "ROOT", root)
    if fault == "mode":
        path.chmod(0o755)
    if fault == "symlink":
        original = path.with_name(path.name + ".original")
        path.rename(original)
        path.symlink_to(original)
    mutated = (
        data + b"\n#unknown"
        if fault == "append"
        else data[:-1]
        if fault == "drop"
        else data + data
        if fault == "duplicate"
        else data
    )
    if fault is None:
        assert preservation.supply_previous(name, data) == supply.subprocess.check_output(
            ["git", "show", "aca9b8420b83c8b64722edfcd85120150a8245ca:" + name], cwd=ROOT
        )
    else:
        with pytest.raises(AssertionError):
            preservation.supply_previous(name, mutated)


@pytest.mark.parametrize(
    "output",
    [
        b"",
        b"Name: default\nDriver: docker\n",
        b"Name: other\nDriver: docker\nNodes:\n",
        b"Name: default\nName: other\nDriver: docker\nNodes:\n",
        b"Name: default\nDriver: docker\nDriver: docker\nNodes:\n",
        b"Name: default\nDriver: docker\nNodes:\nNodes:\n",
    ],
)
def test_supported_current_builder_inspect_strict_header(rig, output):
    env, run, calls, faults, *_ = rig
    faults["builder-output"] = output or b"malformed"
    with pytest.raises(supply.Stop, match="DRIVER_REJECTED"):
        supply.provision(env, run=run)
    assert not any(c[0][:2] == ["docker", "pull"] for c in calls)


@pytest.mark.parametrize(
    "raw", [b'{"registry-mirrors":[],"registry-mirrors":[]}', b"not-json", b"x" * 65537]
)
def test_invalid_or_duplicate_daemon_json_before_install(rig, raw):
    env, run, calls, _, daemon, *_ = rig
    daemon.write_bytes(raw)
    with pytest.raises(Exception):
        supply.provision(env, run=run)
    assert all(c[0][0] == "git" for c in calls)


def test_home_docker_credentials_and_inherited_config_never_read(rig, monkeypatch):
    env, run, calls, _, _, _, _, credential = rig
    env["DOCKER_CONFIG"] = str(credential.parent)
    original = Path.read_bytes

    def read(path):
        assert path != credential
        return original(path)

    monkeypatch.setattr(Path, "read_bytes", read)
    assert supply.provision(env, run=run)["state"] == "PUBLIC_BASE_SUPPLY_VERIFIED"


def test_unsupported_cli_rejected_without_echoing_input(capsys):
    with pytest.raises(SystemExit) as stopped:
        supply.main(["--unknown", "TOKEN_PRIVATE"])
    assert stopped.value.code == 2
    captured = capsys.readouterr()
    assert "TOKEN_PRIVATE" not in captured.err and "CLI_REJECTED" in captured.err
