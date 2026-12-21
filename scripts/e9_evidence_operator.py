"""Dormant, fixed one-use DEV E9 evidence Job operator.

No pin may be supplied by a workflow input. Every unpinned value requires a
separate exact source/effect review before this operation can authenticate.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import subprocess
import time


PROJECT = "trillionlane-dev"
REGION = "asia-south1"
PROJECT_NUMBER = "135678656281"
DEPLOY_SA = "tlws-mf-data-deploy-dev@trillionlane-dev.iam.gserviceaccount.com"
INGEST_SA = "tlws-mf-data-ingest-dev@trillionlane-dev.iam.gserviceaccount.com"
INSTANCE = "trillionlane-dev:asia-south1:tlws-mf-data-dev"
IMAGE_PREFIX = "asia-south1-docker.pkg.dev/trillionlane-dev/tlws-mf-data-dev/mfdataindia@sha256:"
JOB_CANDIDATE = "tlws-mf-e9-evidence-v152-dev"
MANIFEST_PATH = "/run/mfdata/e9/MANIFEST.private.json"
MANIFEST_SHA = "8176799bec3c5d63a919223e36ca0e04483a7c32c80f8ae9bcfe2a54d51b4205"
HEX64 = re.compile(r"[0-9a-f]{64}\Z")
HEX40 = re.compile(r"[0-9a-f]{40}\Z")
ROOT = Path(__file__).resolve().parents[1]

# Deliberately NULL until image, exact secret versions, Job availability and
# private reader route have their own reviewed action-time evidence.
PINS = {
    "workflow_id": None,
    "opens_at_utc": None,
    "expires_at_utc": None,
    "image": None,
    "job": None,
    "ingest_secret_version": None,
    "manifest_secret_name": None,
    "manifest_secret_version": None,
    "private_reader_receipt_sha256": None,
    "schema_readback_sha256": None,
    "private_pre_readback_sha256": None,
}
SOURCES = {
    "scripts/stage_e9_evidence_dev.py": "3f88d53a47c34fa03aca44c62a00735a592b1f1e59218b210d4d1780acde992c",
    "src/mfdataindia/enrichment/reviewed_factsheet_stage_dev.py": "54d48abe2d06566155a45b90bb07b5d51dbf729566d75909fb3975d5447136a1",
    "scripts/e9_reviewed_batch.json": "5f3ae54eb82424a4ffe4274d190a5b966e1777c6d1601edd223c837244e3cd3c",
}


def fail(message: str) -> None:
    raise RuntimeError(message)


def checked_json(raw: str):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                fail("duplicate provider JSON key")
            value[key] = item
        return value

    return json.loads(raw, object_pairs_hook=unique)


def validate(pins: dict, env: dict, root: Path = ROOT) -> dict:
    if set(pins) != set(PINS):
        fail("E9 pin set differs")
    if (env.get("GITHUB_REPOSITORY_ID") != "1403671867"
            or env.get("GITHUB_REPOSITORY") != "trillionlane/tlws-mfindia"
            or env.get("GITHUB_REF") != "refs/heads/main"
            or env.get("GITHUB_ACTOR") != "deviojha09"
            or env.get("GITHUB_RUN_ATTEMPT") != "1"):
        fail("E9 closed main workflow context differs")
    head = env.get("GITHUB_SHA")
    if not isinstance(head, str) or not HEX40.fullmatch(head):
        fail("E9 current main head missing")
    if (env.get("GITHUB_WORKFLOW") != "One-use E9 evidence stage DEV"
            or env.get("GITHUB_WORKFLOW_REF") !=
            "trillionlane/tlws-mfindia/.github/workflows/operate-e9-evidence-dev.yml@refs/heads/main"):
        fail("E9 exact workflow identity differs")
    if (type(pins["workflow_id"]) is not int or pins["workflow_id"] <= 0
            or not isinstance(env.get("GITHUB_RUN_ID"), str)
            or not env["GITHUB_RUN_ID"].isdigit()):
        fail("E9 exact workflow or current run ID unpinned")
    window = []
    for key in ("opens_at_utc", "expires_at_utc"):
        raw = pins[key]
        if (not isinstance(raw, str) or not re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", raw)):
            fail("E9 short source-pinned UTC window missing")
        try:
            window.append(datetime.fromisoformat(raw.replace("Z", "+00:00")))
        except ValueError as exc:
            raise RuntimeError("E9 UTC window invalid") from exc
    now = datetime.now(timezone.utc)
    if not (window[0] <= now < window[1]
            and timedelta(0) < window[1] - window[0] <= timedelta(hours=12)):
        fail("E9 source-pinned dispatch window expired or invalid")
    image = pins["image"]
    if (not isinstance(image, str) or not image.startswith(IMAGE_PREFIX)
            or not HEX64.fullmatch(image[len(IMAGE_PREFIX):])):
        fail("E9 immutable image unpinned or outside exact repository")
    if pins["job"] != JOB_CANDIDATE:
        fail("E9 one-use Job identity unpinned")
    for key in ("ingest_secret_version", "manifest_secret_version"):
        if type(pins[key]) is not int or pins[key] <= 0:
            fail("E9 numeric secret version unpinned")
    secret = pins["manifest_secret_name"]
    if not isinstance(secret, str) or not re.fullmatch(r"tlws-mf-e9-manifest-dev", secret):
        fail("E9 private manifest secret unpinned")
    if not isinstance(pins["private_reader_receipt_sha256"], str) or not HEX64.fullmatch(
            pins["private_reader_receipt_sha256"]):
        fail("E9 independent private read route unpinned")
    for key in ("schema_readback_sha256", "private_pre_readback_sha256"):
        if not isinstance(pins[key], str) or not HEX64.fullmatch(pins[key]):
            fail("E9 reviewed schema or pre-readback unpinned")
    for relative, expected in SOURCES.items():
        if hashlib.sha256((root / relative).read_bytes()).hexdigest() != expected:
            fail("E9 exact admitted source bytes differ")
    return dict(pins)


def verify_run_inventory(pins: dict, env: dict, fetch=None) -> None:
    if fetch is None:
        fetch = command
    head = env["GITHUB_SHA"]
    endpoint = ("repos/trillionlane/tlws-mfindia/actions/workflows/"
                "operate-e9-evidence-dev.yml/runs?event=workflow_dispatch"
                f"&branch=main&head_sha={head}&per_page=100")
    value = checked_json(fetch(["gh", "api", endpoint], timeout=30))
    if (type(value) is not dict or type(value.get("total_count")) is not int
            or value["total_count"] != 1 or type(value.get("workflow_runs")) is not list
            or len(value["workflow_runs"]) != 1):
        fail("E9 exact workflow run inventory absent, incomplete or spent")
    run = value["workflow_runs"][0]
    if not isinstance(run, dict):
        fail("E9 workflow run shape differs")
    if not isinstance(run.get("actor"), dict) or not isinstance(run.get("repository"), dict):
        fail("E9 workflow actor or repository shape differs")
    path = run.get("path")
    expected_path = ".github/workflows/operate-e9-evidence-dev.yml@"
    if (type(run.get("id")) is not int or str(run["id"]) != env["GITHUB_RUN_ID"]
            or run.get("workflow_id") != pins["workflow_id"]
            or run.get("name") != "One-use E9 evidence stage DEV"
            or run.get("event") != "workflow_dispatch"
            or run.get("head_sha") != head or run.get("head_branch") != "main"
            or run.get("run_attempt") != 1
            or run.get("status") != "in_progress" or run.get("conclusion") is not None
            or not isinstance(path, str) or not path.startswith(expected_path)
            or path[len(expected_path):] not in ("main", "refs/heads/main")
            or run.get("actor", {}).get("login") != "deviojha09"
            or run.get("repository", {}).get("id") != 1403671867):
        fail("E9 sole current workflow run differs from reviewed dispatch")
    created = run.get("created_at")
    if not isinstance(created, str):
        fail("E9 run creation time missing")
    try:
        created_at = datetime.fromisoformat(created.replace("Z", "+00:00"))
        start = datetime.fromisoformat(pins["opens_at_utc"].replace("Z", "+00:00"))
    except ValueError as exc:
        raise RuntimeError("E9 run creation time invalid") from exc
    if not start <= created_at <= datetime.now(timezone.utc):
        fail("E9 run outside source-pinned window")


def command(argv: list[str], *, timeout: int = 60) -> str:
    process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    output = bytearray()
    deadline = time.monotonic() + timeout
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(process.stdout, selectors.EVENT_READ)
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    fail("bounded provider command timed out; inspect only")
                for key, _ in selector.select(remaining):
                    block = os.read(key.fd, 65536)
                    if not block:
                        selector.unregister(key.fileobj)
                        continue
                    output.extend(block)
                    if len(output) > 1024 * 1024:
                        fail("bounded provider output exceeded cap")
        remaining = deadline - time.monotonic()
        if remaining <= 0 or process.wait(timeout=remaining):
            fail("bounded provider command failed; inspect only")
        return output.decode("utf-8")
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def create_argv(pins: dict) -> list[str]:
    secrets = (f"MFDATAINDIA_DSN=tlws-mf-data-ingest-dsn-dev:{pins['ingest_secret_version']},"
               f"{MANIFEST_PATH}={pins['manifest_secret_name']}:{pins['manifest_secret_version']}")
    return ["gcloud", "run", "jobs", "create", pins["job"], f"--project={PROJECT}",
            f"--region={REGION}", f"--image={pins['image']}",
            f"--service-account={INGEST_SA}", f"--set-cloudsql-instances={INSTANCE}",
            "--set-secrets=" + secrets, "--command=/app/.venv/bin/python",
            "--args=/app/scripts/stage_e9_evidence_dev.py", "--tasks=1",
            "--parallelism=1", "--max-retries=0", "--task-timeout=24m",
            "--cpu=1", "--memory=1Gi", "--quiet"]


def installed_bytes(pins: dict) -> None:
    command(["gcloud", "auth", "configure-docker", "asia-south1-docker.pkg.dev", "--quiet"])
    command(["docker", "pull", pins["image"]], timeout=180)
    program = ("import hashlib,json,pathlib; "
               "p=['/app/scripts/stage_e9_evidence_dev.py',"
               "'/app/.venv/lib/python3.12/site-packages/mfdataindia/enrichment/reviewed_factsheet_stage_dev.py',"
               "'/app/scripts/e9_reviewed_batch.json']; "
               "print(json.dumps([hashlib.sha256(pathlib.Path(x).read_bytes()).hexdigest() for x in p]))")
    raw = command(["docker", "run", "--rm", "--network=none",
                   "--entrypoint=/app/.venv/bin/python", pins["image"], "-c", program], timeout=120)
    if checked_json(raw) != list(SOURCES.values()):
        fail("installed E9 source bytes differ")


def verify_template(observed: dict, pins: dict) -> str:
    job = pins["job"]
    meta = observed.get("metadata", {})
    outer = observed.get("spec", {}).get("template", {})
    spec = outer.get("spec", {})
    task = spec.get("template", {}).get("spec", {})
    containers = task.get("containers", [])
    if len(containers) != 1:
        fail("E9 Job container count differs")
    c = containers[0]
    env = c.get("env", [])
    mounts = c.get("volumeMounts", [])
    volumes = task.get("volumes", [])
    if (meta.get("name") != job or meta.get("generation") not in (1, "1")
            or not isinstance(meta.get("uid"), str) or not meta["uid"]
            or not any(x.get("type") == "Ready" and x.get("status") == "True"
                       for x in observed.get("status", {}).get("conditions", []))
            or spec.get("taskCount") != 1 or spec.get("parallelism") != 1
            or task.get("maxRetries") != 0 or task.get("timeoutSeconds") not in (1440, "1440", "1440s")
            or task.get("serviceAccountName") != INGEST_SA
            or c.get("image") != pins["image"] or c.get("command") != ["/app/.venv/bin/python"]
            or c.get("args") != ["/app/scripts/stage_e9_evidence_dev.py"]
            or outer.get("metadata", {}).get("annotations", {}).get("run.googleapis.com/cloudsql-instances") != INSTANCE
            or env != [{"name": "MFDATAINDIA_DSN", "valueFrom": {"secretKeyRef": {
                "name": "tlws-mf-data-ingest-dsn-dev", "key": str(pins["ingest_secret_version"])}}}]
            or len(mounts) != 1 or mounts[0].get("mountPath") != "/run/mfdata/e9"
            or len(volumes) != 1 or volumes[0].get("name") != mounts[0].get("name")
            or volumes[0].get("secret", {}).get("secretName") != pins["manifest_secret_name"]
            or volumes[0].get("secret", {}).get("items") != [{
                "key": str(pins["manifest_secret_version"]), "path": "MANIFEST.private.json"}]):
        fail("E9 Job template differs; no execution")
    return meta["uid"]


def read_receipt(job: str, execution: str) -> dict:
    fixed_filter = (f'resource.type="cloud_run_job" AND resource.labels.job_name="{job}" '
                    f'AND labels."run.googleapis.com/execution_name"="{execution}"')
    entries = checked_json(command(["gcloud", "logging", "read", fixed_filter,
                                    f"--project={PROJECT}", "--limit=50", "--format=json"]))
    if not isinstance(entries, list):
        fail("E9 bounded receipt unavailable")
    receipts = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        value = entry.get("jsonPayload")
        if not isinstance(value, dict):
            raw = entry.get("textPayload")
            if not isinstance(raw, str) or len(raw) > 2048:
                continue
            try:
                value = checked_json(raw)
            except ValueError:
                continue
        if isinstance(value, dict) and value.get("state") == "E9_DEV_EVIDENCE_STAGE_COMMITTED":
            receipts.append(value)
    if len(receipts) != 1:
        fail("E9 one exact commit receipt unavailable or ambiguous")
    receipt = receipts[0]
    if (receipt.get("input_fields") != 36 or receipt.get("inserted") != 36
            or receipt.get("unchanged") != 0 or receipt.get("family_count") != 18
            or type(receipt.get("dataset_version")) is not int or receipt["dataset_version"] < 152
            or receipt.get("manifest_sha256") != MANIFEST_SHA
            or not isinstance(receipt.get("evidence_sha256"), str)
            or not HEX64.fullmatch(receipt["evidence_sha256"])
            or receipt.get("identity_state") != "CANDIDATE_UNVERIFIED"
            or receipt.get("canonical_fund_facts_writes") != 0):
        fail("E9 commit receipt differs from reviewed candidate stage")
    return receipt


def operate(pins: dict) -> None:
    # Repeat the exact GitHub inventory immediately before any provider mutation.
    verify_run_inventory(pins, os.environ)
    common = [f"--project={PROJECT}", f"--region={REGION}"]
    if command(["gcloud", "auth", "list", "--filter=status:ACTIVE",
                "--format=value(account)"]).strip() != DEPLOY_SA:
        fail("active WIF deploy identity differs")
    installed_bytes(pins)
    listed = checked_json(command(["gcloud", "run", "jobs", "list", *common, "--format=json"]))
    if not isinstance(listed, list) or any(x.get("metadata", {}).get("name") == pins["job"]
                                              for x in listed):
        fail("E9 one-use Job absence unproved")
    # A queued second dispatch or expired source window can arise during image
    # inspection. Recheck both immediately before the first mutation.
    validate(pins, os.environ)
    verify_run_inventory(pins, os.environ)
    # Create is the first mutation. Any uncertain result stops without retry.
    command(create_argv(pins), timeout=120)
    observed = checked_json(command(["gcloud", "run", "jobs", "describe", pins["job"],
                                    *common, "--format=json"]))
    uid = verify_template(observed, pins)
    executions = checked_json(command(["gcloud", "run", "jobs", "executions", "list",
                                       f"--job={pins['job']}", *common, "--format=json"]))
    if executions != []:
        fail("E9 one-use Job has prior execution")
    execution = command(["gcloud", "run", "jobs", "execute", pins["job"], *common,
                         "--wait", "--format=value(metadata.name)", "--quiet"], timeout=1600).strip()
    if not execution.startswith(pins["job"] + "-"):
        fail("E9 submission uncertain; inspect only")
    terminal = checked_json(command(["gcloud", "run", "jobs", "executions", "describe",
                                     execution, *common, "--format=json"]))
    if not any(x.get("type") == "Completed" and x.get("status") == "True"
               for x in terminal.get("status", {}).get("conditions", [])):
        fail("E9 execution not proven complete; inspect only")
    receipt = read_receipt(pins["job"], execution)
    print(json.dumps({"state": "E9_COMMIT_RECEIPT_PRIVATE_READBACK_PENDING",
                      "job": pins["job"], "job_uid": uid, "execution": execution,
                      "dataset_version": receipt["dataset_version"],
                      "evidence_sha256": receipt["evidence_sha256"]}, sort_keys=True))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("validate", "operate"))
    args = parser.parse_args(argv)
    try:
        pins = validate(PINS, os.environ)
        verify_run_inventory(pins, os.environ)
        if args.action == "operate":
            operate(pins)
    except Exception:
        print("E9_ONE_USE_OPERATOR_STOP", flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
