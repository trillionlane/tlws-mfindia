"""Closed, one-use DEV NAV gap Job operator; no arbitrary job or date inputs."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import subprocess
import sys
import time


PROJECT = "trillionlane-dev"
REGION = "asia-south1"
INGEST_SA = "tlws-mf-data-ingest-dev@trillionlane-dev.iam.gserviceaccount.com"
DEPLOY_SA = "tlws-mf-data-deploy-dev@trillionlane-dev.iam.gserviceaccount.com"
IMAGE_PREFIX = "asia-south1-docker.pkg.dev/trillionlane-dev/tlws-mf-data-dev/mfdataindia@sha256:"
CLOUDSQL_INSTANCE = "trillionlane-dev:asia-south1:tlws-mf-data-dev"
WINDOWS = {
    "dec05_17": ("2026-12-05", "2026-12-17", "tlws-mf-nav-gap-0517-r2-dev"),
    "dec18": ("2026-12-18", "2026-12-18", "tlws-mf-nav-gap-18-r2-dev"),
}
HEX64 = re.compile(r"[0-9a-f]{64}\Z")
HEX40 = re.compile(r"[0-9a-f]{40}\Z")
ROOT = Path(__file__).resolve().parents[1]


def fail(message: str) -> None:
    raise RuntimeError(message)


def checked_json(raw: str):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            if key in value:
                fail("duplicate operator JSON key")
            value[key] = item
        return value

    data = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(data, dict):
        fail("operator JSON must be an object")
    return data


def validate_request(ready_raw: str, approved_sha: str, window: str, head: str) -> dict:
    if len(ready_raw.encode("utf-8")) > 4096 or not ready_raw.isascii():
        fail("public ready input exceeds bounded ASCII metadata contract")
    if not HEX64.fullmatch(approved_sha) or hashlib.sha256(ready_raw.encode()).hexdigest() != approved_sha:
        fail("reviewed readiness digest differs")
    if window not in WINDOWS or not HEX40.fullmatch(head):
        fail("closed window or head differs")
    ready = checked_json(ready_raw)
    keys = {"format", "window", "source_main", "image", "script_sha256",
            "parser_sha256", "cloudsql_instance", "ingest_secret_version",
            "expected_version", "expected_rows", "expected_holds",
            "expected_roster_sha256", "expected_hold_sha256", "source_sha256"}
    if set(ready) != (keys | {"prior"} if window == "dec18" else keys):
        fail("public ready input has unknown, missing or private fields")
    if json.dumps(ready, sort_keys=True, separators=(",", ":"), ensure_ascii=True) != ready_raw:
        fail("public ready input must use exact canonical JSON bytes")
    start, end, job = WINDOWS[window]
    if (ready.get("format") != "MFDATA_NAV_GAP_ONE_USE_READY_V1"
            or ready.get("window") != window or ready.get("source_main") != head):
        fail("reviewed source, resource or window differs")
    image = ready.get("image", "")
    if (not isinstance(image, str) or not image.startswith(IMAGE_PREFIX)
            or not HEX64.fullmatch(image[len(IMAGE_PREFIX):])):
        fail("image is not an immutable reviewed MFData digest")
    if (not HEX64.fullmatch(ready.get("script_sha256", ""))
            or not HEX64.fullmatch(ready.get("parser_sha256", ""))):
        fail("installed source hash missing")
    for key, path in (("script_sha256", ROOT / "scripts/recover_nav_gap.py"),
                      ("parser_sha256", ROOT / "src/mfdataindia/ingest/amfi_nav_history.py")):
        if hashlib.sha256(path.read_bytes()).hexdigest() != ready[key]:
            fail("reviewed source bytes differ from checked-out main")
    instance = ready.get("cloudsql_instance", "")
    if instance != CLOUDSQL_INSTANCE:
        fail("exact Cloud SQL instance missing")
    secret_version = ready.get("ingest_secret_version")
    if not isinstance(secret_version, int) or secret_version <= 0:
        fail("exact ingest secret version missing")
    for key in ("expected_version", "expected_rows", "expected_holds"):
        value = ready.get(key)
        if not isinstance(value, int) or value < 0 or (key != "expected_holds" and value == 0):
            fail("reviewed count or version missing")
    if (not HEX64.fullmatch(ready.get("expected_roster_sha256", ""))
            or not HEX64.fullmatch(ready.get("expected_hold_sha256", ""))
            or not isinstance(ready.get("source_sha256"), list)
            or len(ready["source_sha256"]) != 3
            or any(not isinstance(h, str) or not HEX64.fullmatch(h) for h in ready["source_sha256"])):
        fail("reviewed source or roster hash missing")
    if window == "dec18":
        prior = ready.get("prior")
        if (not isinstance(prior, dict) or set(prior) != {
                "job", "execution", "receipt_sha256", "postcommit_version",
                "expected_rows", "expected_version"}
                or prior.get("job") != WINDOWS["dec05_17"][2]
                or not isinstance(prior.get("execution"), str)
                or not prior["execution"].startswith(prior["job"] + "-")
                or not HEX64.fullmatch(prior.get("receipt_sha256", ""))
                or not isinstance(prior.get("expected_rows"), int)
                or prior["expected_rows"] <= 0
                or not isinstance(prior.get("expected_version"), int)
                or prior["expected_version"] <= 0
                or prior.get("postcommit_version") != ready["expected_version"]):
            fail("second window lacks reviewed first-window receipt and version")
    ready.update({"from_date": start, "to_date": end, "job": job,
                  "project": PROJECT, "region": REGION, "ingest_sa": INGEST_SA})
    return ready


def command(args: list[str], *, timeout: int = 60) -> str:
    proc = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    output = bytearray()
    deadline = time.monotonic() + timeout
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(proc.stdout, selectors.EVENT_READ)
            while selector.get_map():
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    fail("provider command timed out; inspect before continuation")
                for key, _ in selector.select(remaining):
                    block = os.read(key.fd, 65536)
                    if not block:
                        selector.unregister(key.fileobj)
                        continue
                    output.extend(block)
                    if len(output) > 1024 * 1024:
                        fail("provider output exceeded bounded cap")
        remaining = deadline - time.monotonic()
        if remaining <= 0 or proc.wait(timeout=remaining):
            fail("bounded provider command failed; inspect before continuation")
        return output.decode("utf-8")
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()


def image_bytes(ready: dict) -> None:
    host = f"{REGION}-docker.pkg.dev"
    print("NAV_GAP_PHASE_DOCKER_AUTH", flush=True)
    command(["gcloud", "auth", "configure-docker", host, "--quiet"])
    print("NAV_GAP_PHASE_IMAGE_PULL", flush=True)
    command(["docker", "pull", ready["image"]], timeout=180)
    print("NAV_GAP_PHASE_INSTALLED_BYTES", flush=True)
    program = ("import hashlib,json,pathlib; "
               "p=['/app/scripts/recover_nav_gap.py','/app/.venv/lib/python3.12/site-packages/mfdataindia/ingest/amfi_nav_history.py']; "
               "print(json.dumps([hashlib.sha256(pathlib.Path(x).read_bytes()).hexdigest() for x in p]))")
    raw = command(["docker", "run", "--rm", "--network=none",
                   "--entrypoint=/app/.venv/bin/python", ready["image"], "-c", program], timeout=120)
    if json.loads(raw) != [ready["script_sha256"], ready["parser_sha256"]]:
        fail("installed recovery source differs from reviewed main")


def job_args(ready: dict) -> list[str]:
    # gcloud's --args rejects duplicate argument values. The one-day window
    # has the same start/end; compact ISO retains date.fromisoformat semantics.
    to_date = ready["to_date"].replace("-", "") if ready["window"] == "dec18" else ready["to_date"]
    return ["/app/scripts/recover_nav_gap.py", "--from-date", ready["from_date"],
            "--to-date", to_date, "--apply", "--expected-version",
            str(ready["expected_version"]), "--expected-rows", str(ready["expected_rows"]),
            "--source-sha256", *ready["source_sha256"], "--expected-roster-sha256",
            ready["expected_roster_sha256"], "--expected-holds", str(ready["expected_holds"]),
            "--expected-hold-sha256", ready["expected_hold_sha256"]]


def read_receipt(job: str, execution: str, expected_rows: int, prior_version: int) -> tuple[dict, str]:
    filter_text = (f'resource.type="cloud_run_job" AND resource.labels.job_name="{job}" '
                   f'AND labels."run.googleapis.com/execution_name"="{execution}"')
    entries = json.loads(command(["gcloud", "logging", "read", filter_text,
                                  f"--project={PROJECT}", "--limit=50", "--format=json"]))
    if not isinstance(entries, list):
        fail("bounded execution receipt unavailable")
    receipts = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        parsed = entry.get("jsonPayload")
        if not isinstance(parsed, dict):
            text = entry.get("textPayload")
            if not isinstance(text, str) or len(text) > 4096:
                continue
            try:
                parsed = json.loads(text)
            except ValueError:
                continue
        if isinstance(parsed, dict) and parsed.get("state") == "INSERTED_MISSING_NAV":
            receipts.append(parsed)
    if len(receipts) != 1:
        fail("one exact postcommit receipt unavailable or ambiguous")
    receipt = receipts[0]
    post = receipt.get("postcommit")
    if (receipt.get("rows") != expected_rows or not isinstance(post, dict)
            or post.get("committed_rows") != expected_rows
            or not isinstance(post.get("dataset_version"), int)
            or post["dataset_version"] != prior_version + 1
            or not HEX64.fullmatch(post.get("committed_key_value_sha256", ""))
            or not isinstance(post.get("source_fetch_ids"), list)
            or len(post["source_fetch_ids"]) != 3):
        fail("postcommit receipt differs from reviewed window")
    canonical = json.dumps(receipt, sort_keys=True, separators=(",", ":"))
    return receipt, hashlib.sha256(canonical.encode()).hexdigest()


def operate(ready: dict) -> None:
    print("NAV_GAP_PHASE_ACTIVE_ACCOUNT", flush=True)
    account = command(["gcloud", "auth", "list", "--filter=status:ACTIVE",
                       "--format=value(account)"]).strip()
    if account != DEPLOY_SA:
        fail("active WIF identity differs from fixed deployer")
    image_bytes(ready)
    job = ready["job"]
    common = [f"--project={PROJECT}", f"--region={REGION}"]
    if ready["window"] == "dec18":
        prior = ready["prior"]
        previous = checked_json(command(["gcloud", "run", "jobs", "executions", "describe",
                                         prior["execution"], *common, "--format=json"]))
        if (previous.get("metadata", {}).get("name") != prior["execution"]
                or not any(c.get("type") == "Completed" and c.get("status") == "True"
                           for c in previous.get("status", {}).get("conditions", []))):
            fail("first window execution is not proven complete")
        previous_receipt, previous_sha = read_receipt(
            prior["job"], prior["execution"], prior["expected_rows"],
            prior["expected_version"])
        if (previous_sha != prior["receipt_sha256"] or
                previous_receipt["postcommit"]["dataset_version"] != ready["expected_version"]):
            fail("first window postcommit witness differs")
    args = job_args(ready)
    create = ["gcloud", "run", "jobs", "create", job, *common,
              f"--image={ready['image']}", f"--service-account={INGEST_SA}",
              f"--set-cloudsql-instances={ready['cloudsql_instance']}",
              f"--set-secrets=MFDATAINDIA_DSN=tlws-mf-data-ingest-dsn-dev:{ready['ingest_secret_version']}",
              "--command=/app/.venv/bin/python", "--args=" + ",".join(args),
              "--tasks=1", "--parallelism=1", "--max-retries=0", "--task-timeout=24m",
              "--cpu=1", "--memory=1Gi", "--quiet"]
    # Create is deliberately non-updating. Any error or uncertain response stops;
    # no second attempt and no fallback to `jobs deploy`.
    print("NAV_GAP_PHASE_JOB_CREATE", flush=True)
    command(create, timeout=120)
    print("NAV_GAP_PHASE_JOB_TEMPLATE_READBACK", flush=True)
    observed = checked_json(command(["gcloud", "run", "jobs", "describe", job,
                                     *common, "--format=json"]))
    execution_template = observed.get("spec", {}).get("template", {})
    spec = execution_template.get("spec", {})
    task = spec.get("template", {}).get("spec", {})
    containers = task.get("containers", [])
    env_entries = containers[0].get("env", []) if len(containers) == 1 else []
    annotations = execution_template.get("metadata", {}).get("annotations", {})
    ready_conditions = observed.get("status", {}).get("conditions", [])
    if (observed.get("metadata", {}).get("name") != job
            or observed.get("metadata", {}).get("generation") not in (1, "1")
            or not isinstance(observed.get("metadata", {}).get("uid"), str)
            or not observed["metadata"]["uid"]
            or not any(c.get("type") == "Ready" and c.get("status") == "True"
                       for c in ready_conditions)
            or spec.get("taskCount") != 1 or spec.get("parallelism") != 1
            or task.get("maxRetries") != 0
            or task.get("timeoutSeconds") not in (1440, "1440", "1440s")
            or task.get("serviceAccountName") != INGEST_SA
            or len(containers) != 1 or containers[0].get("image") != ready["image"]
            or containers[0].get("command") != ["/app/.venv/bin/python"]
            or containers[0].get("args") != args
            or annotations.get("run.googleapis.com/cloudsql-instances") != ready["cloudsql_instance"]
            or annotations.get("run.googleapis.com/secrets") not in (
                None, "tlws-mf-data-ingest-dsn-dev:projects/135678656281/secrets/tlws-mf-data-ingest-dsn-dev")
            or not isinstance(env_entries, list) or len(env_entries) != 1
            or env_entries[0].get("name") != "MFDATAINDIA_DSN"
            or env_entries[0].get("valueFrom", {}).get("secretKeyRef") != {
                "name": "tlws-mf-data-ingest-dsn-dev", "key": str(ready["ingest_secret_version"])}):
        fail("created Job template differs; no execution")
    runs = json.loads(command(["gcloud", "run", "jobs", "executions", "list",
                               f"--job={job}", *common, "--format=json"]))
    if runs != []:
        fail("one-use Job already has an execution")
    # Submission is the irreversible boundary. On any failure, reconcile only.
    execution = command(["gcloud", "run", "jobs", "execute", job,
                         *common, "--wait", "--format=value(metadata.name)", "--quiet"],
                        timeout=1800).strip()
    if not isinstance(execution, str) or not execution.startswith(job + "-"):
        fail("submitted execution name uncertain; no retry")
    terminal = checked_json(command(["gcloud", "run", "jobs", "executions", "describe",
                                     execution, *common, "--format=json"]))
    if not any(c.get("type") == "Completed" and c.get("status") == "True"
               for c in terminal.get("status", {}).get("conditions", [])):
        fail("execution terminal state is not successful; no retry")
    receipt, receipt_sha = read_receipt(job, execution, ready["expected_rows"],
                                        ready["expected_version"])
    print(json.dumps({"state": "EXECUTION_POSTCOMMIT_VERIFIED", "job": job,
                      "execution": execution, "receipt_sha256": receipt_sha,
                      "dataset_version": receipt["postcommit"]["dataset_version"],
                      "committed_rows": receipt["postcommit"]["committed_rows"],
                      "committed_key_value_sha256": receipt["postcommit"]["committed_key_value_sha256"]},
                     sort_keys=True))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("validate", "operate"))
    parser.add_argument("--output", type=Path)
    parser.add_argument("--request", type=Path)
    args = parser.parse_args(argv)
    if args.action == "validate":
        if not args.output:
            parser.error("validated local request output required")
        ready = validate_request(os.environ.get("BACKFILL_READY", ""),
                                 os.environ.get("BACKFILL_READY_SHA256", ""),
                                 os.environ.get("BACKFILL_WINDOW", ""),
                                 os.environ.get("GITHUB_SHA", ""))
        args.output.write_text(json.dumps(ready, sort_keys=True))
        args.output.chmod(0o600)
    else:
        if not args.request:
            parser.error("validated private request required")
        operate(checked_json(args.request.read_text()))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception:
        print("NAV_GAP_OPERATOR_STOP_INSPECT_ONLY", file=sys.stderr)
        raise SystemExit(1)
