"""Closed public base supply for the ephemeral GitHub-hosted Verify job only."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
DAEMON = Path("/etc/docker/daemon.json")
PLATFORM = sys.platform
MIRROR = "https://mirror.gcr.io"
IMAGES = (
    (
        "python",
        "docker.io/library/python:3.12-slim-trixie@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016",
    ),
    (
        "postgres",
        "docker.io/library/postgres:18.6-alpine@sha256:9ba53c7d41ea093baf5c1ba635ba5434c4f979880527d49bb7d9237d3193085b",
    ),
)
INSPECT = '{"Id":{{json .Id}},"RepoDigests":{{json .RepoDigests}},"Os":{{json .Os}},"Architecture":{{json .Architecture}},"RootFS":{{json .RootFS}}}'


class Stop(ValueError):
    pass


def need(ok, reason):
    if not ok:
        raise Stop(reason)


def unique(pairs):
    result = {}
    for key, value in pairs:
        need(key not in result, "CONFIG_INVALID")
        result[key] = value
    return result


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def command(argv, *, timeout, env):
    try:
        value = subprocess.run(
            argv,
            cwd=ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
        need(value.returncode == 0, "COMMAND_FAILED")
        need(len(value.stdout) <= 262144, "OUTPUT_BOUND")
        return value.stdout
    except (OSError, subprocess.SubprocessError):
        raise Stop("COMMAND_FAILED") from None


def context(env, run):
    need(
        PLATFORM.startswith("linux")
        and env.get("GITHUB_ACTIONS") == "true"
        and env.get("RUNNER_ENVIRONMENT") == "github-hosted"
        and env.get("RUNNER_OS") == "Linux"
        and env.get("GITHUB_JOB") == "verify"
        and env.get("GITHUB_REPOSITORY") == "trillionlane/tlws-mfindia"
        and env.get("GITHUB_REPOSITORY_ID") == "1403671867",
        "HOSTED_VERIFY_ONLY",
    )
    need(
        env.get("GITHUB_EVENT_NAME") in {"pull_request", "push", "workflow_dispatch"}
        and env.get("GITHUB_REF", "").startswith("refs/")
        and env.get("GITHUB_WORKFLOW_REF")
        == "trillionlane/tlws-mfindia/.github/workflows/verify.yml@" + env["GITHUB_REF"]
        and re.fullmatch(r"[0-9a-f]{40}", env.get("GITHUB_SHA", ""))
        and env.get("CI_PLAN_RESULT") == "success"
        and env.get("CI_MODE") in {"standard", "full"}
        and re.fullmatch(r"[0-9a-f]{64}", env.get("CI_BINDING", "")),
        "CI_CONTEXT",
    )
    need(
        env.get("DOCKER_HOST", "unix:///var/run/docker.sock") == "unix:///var/run/docker.sock"
        and not any(
            env.get(k)
            for k in (
                "DOCKER_CONTEXT",
                "BUILDX_BUILDER",
                "BUILDKIT_HOST",
                "DOCKER_AUTH_CONFIG",
                "GOOGLE_APPLICATION_CREDENTIALS",
                "CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE",
                "ACTIONS_ID_TOKEN_REQUEST_TOKEN",
            )
        ),
        "CLIENT_CONTEXT",
    )
    need(
        run(["git", "rev-parse", "HEAD"], timeout=10, env=env).decode().strip()
        == env["GITHUB_SHA"],
        "CHECKOUT_DRIFT",
    )
    temporary = Path(env["RUNNER_TEMP"])
    need(
        temporary.is_absolute()
        and not temporary.is_symlink()
        and temporary.is_dir()
        and temporary.stat().st_uid == os.getuid(),
        "TEMP_INVALID",
    )
    gh_env = Path(env["GITHUB_ENV"])
    need(
        gh_env.is_absolute()
        and gh_env.resolve().is_relative_to(temporary.resolve())
        and not gh_env.is_symlink()
        and gh_env.is_file()
        and gh_env.stat().st_uid == os.getuid(),
        "TEMP_INVALID",
    )
    return temporary, gh_env


def merged_config(value):
    need(type(value) is dict, "CONFIG_INVALID")
    need(value.get("registry-mirrors", []) in ([], [MIRROR], [MIRROR + "/"]), "MIRROR_REJECTED")
    need(value.get("insecure-registries", []) == [], "INSECURE_REJECTED")
    return {**value, "registry-mirrors": [MIRROR]}


def private_write(path, raw):
    need(len(raw) <= 65536, "CONFIG_BOUND")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        need(stream.write(raw) == len(raw), "CONFIG_WRITE_FAILED")
        stream.flush()
        os.fsync(stream.fileno())


def image_metadata(raw, name, reference):
    need(len(raw) <= 65536, "IMAGE_METADATA_BOUND")
    value = json.loads(raw, object_pairs_hook=unique)
    digest = reference.rsplit("@", 1)[1]
    need(
        type(value) is dict and value.get("Os") == "linux" and value.get("Architecture") == "amd64",
        "IMAGE_PLATFORM",
    )
    repos = value.get("RepoDigests")
    need(
        type(repos) is list
        and 0 < len(repos) <= 16
        and any(
            r in {"docker.io/library/" + name + "@" + digest, name + "@" + digest} for r in repos
        ),
        "IMAGE_DIGEST",
    )
    need(re.fullmatch(r"sha256:[0-9a-f]{64}", value.get("Id", "")), "IMAGE_CONFIG")
    root = value.get("RootFS", {})
    need(
        type(root) is dict
        and root.get("Type") == "layers"
        and type(root.get("Layers")) is list
        and 0 < len(root["Layers"]) <= 128
        and all(type(v) is str and re.fullmatch(r"sha256:[0-9a-f]{64}", v) for v in root["Layers"]),
        "IMAGE_CONTENT",
    )
    return {
        "canonical_reference": reference,
        "manifest_digest": digest,
        "config_id": value["Id"],
        "os": "linux",
        "architecture": "amd64",
        "rootfs_diff_ids": root["Layers"],
    }


def provision(env, *, run=command):
    temporary, gh_env = context(env, run)
    need(not DAEMON.is_symlink(), "CONFIG_INVALID")
    need(not DAEMON.exists() or DAEMON.stat().st_size <= 65536, "CONFIG_BOUND")
    old = DAEMON.read_bytes() if DAEMON.exists() else b"{}"
    need(len(old) <= 65536, "CONFIG_BOUND")
    if DAEMON.exists():
        info = DAEMON.lstat()
        need(stat.S_ISREG(info.st_mode) and not info.st_mode & 0o022, "CONFIG_INVALID")
        mode, uid, gid = f"{stat.S_IMODE(info.st_mode):04o}", str(info.st_uid), str(info.st_gid)
    else:
        mode, uid, gid = "0644", "0", "0"
    before = json.loads(old, object_pairs_hook=unique)
    after = merged_config(before)
    root = temporary / "ci-build-supply"
    root.mkdir(mode=0o700, exist_ok=False)
    client = root / "client"
    client.mkdir(mode=0o700)
    private_write(client / "config.json", canonical({"auths": {}}))
    staged = root / "daemon.json"
    raw = canonical(after)
    private_write(staged, raw)
    clean = {**env, "DOCKER_CONFIG": str(client), "DOCKER_HOST": "unix:///var/run/docker.sock"}
    run(
        ["sudo", "-n", "install", "-o", uid, "-g", gid, "-m", mode, str(staged), str(DAEMON)],
        timeout=15,
        env=clean,
    )
    need(not DAEMON.is_symlink() and DAEMON.read_bytes() == raw, "CONFIG_READBACK")
    run(["sudo", "-n", "systemctl", "restart", "docker"], timeout=60, env=clean)
    observed = json.loads(
        run(["docker", "info", "--format", "{{json .RegistryConfig}}"], timeout=15, env=clean),
        object_pairs_hook=unique,
    )
    need(observed.get("Mirrors") in ([MIRROR], [MIRROR + "/"]), "MIRROR_READBACK")
    indices, insecure = observed.get("IndexConfigs"), observed.get("InsecureRegistryCIDRs")
    need(
        type(indices) is dict
        and "docker.io" in indices
        and all(type(row) is dict and row.get("Secure") is True for row in indices.values())
        and type(insecure) is list
        and set(insecure) <= {"127.0.0.0/8", "::1/128"},
        "INSECURE_READBACK",
    )
    # inspect has no --format; inspect without args selects the current builder.
    builder = run(["docker", "buildx", "inspect"], timeout=15, env=clean)
    need(len(builder) <= 65536, "DRIVER_REJECTED")
    sections = re.split(r"^Nodes:[ \t]*$", builder.decode(), flags=re.MULTILINE)
    need(len(sections) == 2, "DRIVER_REJECTED")
    names = re.findall(r"^Name:[ \t]+([^\r\n]+)$", sections[0], re.MULTILINE)
    drivers = re.findall(r"^Driver:[ \t]+([^\r\n]+)$", sections[0], re.MULTILINE)
    need(
        [value.strip() for value in names] == ["default"]
        and [value.strip() for value in drivers] == ["docker"],
        "DRIVER_REJECTED",
    )
    images = []
    for name, reference in IMAGES:
        run(["docker", "pull", "--platform=linux/amd64", reference], timeout=180, env=clean)
        metadata = run(
            ["docker", "image", "inspect", "--format", INSPECT, reference], timeout=15, env=clean
        )
        images.append(image_metadata(metadata, name, reference))
    fd = os.open(gh_env, os.O_WRONLY | os.O_APPEND | os.O_NOFOLLOW)
    with os.fdopen(fd, "a") as stream:
        stream.write("DOCKER_CONFIG=" + str(client) + "\n")
        stream.flush()
        os.fsync(stream.fileno())
    receipt = {
        "state": "PUBLIC_BASE_SUPPLY_VERIFIED",
        "source": env["GITHUB_SHA"],
        "mirror": MIRROR,
        "origin": "MIRROR_OR_ORIGINAL_PUBLIC_DOCKERHUB_NOT_DISTINGUISHED",
        "cache_hit": "NOT_CLAIMED",
        "parent_raw_manifests": "NOT_EXPORTED",
        "daemon_config_sha256": hashlib.sha256(raw).hexdigest(),
        "images": images,
        "application_retry": False,
    }
    private_write(root / "RECEIPT.json", canonical(receipt))
    return receipt


class ClosedParser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, '{"state":"PUBLIC_BASE_SUPPLY_STOP","reason":"CLI_REJECTED","retry":false}\n')


def main(argv=None):
    parser = ClosedParser(description=__doc__)
    parser.parse_args(argv)
    try:
        result = provision(dict(os.environ))
    except Exception as error:
        result = {
            "state": "PUBLIC_BASE_SUPPLY_STOP",
            "reason": str(error) if type(error) is Stop else "UNCLASSIFIED_STOP",
            "retry": False,
        }
    print(json.dumps(result, sort_keys=True))
    return 0 if result["state"] == "PUBLIC_BASE_SUPPLY_VERIFIED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
