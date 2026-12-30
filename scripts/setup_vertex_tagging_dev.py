"""One fixed, model-free DEV tagging Job inspection or create-only setup."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import requests

from scripts import operate_vertex_tagging_dev as tagging

RUNTIME_SOURCE = "6233235c45ef1ffdbf10767317632a29ff6724b9"
IMAGE = (
    "asia-south1-docker.pkg.dev/trillionlane-dev/tlws-mf-data-dev/"
    "mfdataindia@sha256:8397ed47fd4b5bca419ed107be329a4bb050d68134649d313c0b066125c5a4ff"
)
WORKER_SHA = "6887e764d85c17c05509fa3711ab3e386ef719874a396d4623158279e3a366f0"
WORKER_BYTES = 13570
PILOT_SHA = "6268e5e9b4c74226081bb1c351d79310d23cac93df5afe819ca4f155ff78a25a"
PILOT_BYTES = 14645
CREATE_URL = (
    "https://run.googleapis.com/v2/projects/trillionlane-dev/locations/asia-south1/jobs"
    "?jobId=tlws-mf-tags-pilot-dev-b"
)
ACT_AS_TEST_URL = (
    "https://iam.googleapis.com/v1/projects/-/serviceAccounts/"
    + tagging.WORKER + ":testIamPermissions"
)
VALIDATE_URL = CREATE_URL + "&validateOnly=true"
ACT_AS_PERMISSION = "iam.serviceAccounts.actAs"
WORKFLOW = (
    "trillionlane/tlws-mfindia/.github/workflows/setup-vertex-tagging-dev.yml@refs/heads/main"
)
INTENT_ARTIFACT = "tagging-job-create-intent-op-mfdata-tags-20261230b"
ARTIFACTS_URL = (
    "https://api.github.com/repos/trillionlane/tlws-mfindia/actions/artifacts"
    "?name=" + INTENT_ARTIFACT + "&per_page=100"
)
OPERATION = re.compile(r"projects/trillionlane-dev/locations/asia-south1/operations/[A-Za-z0-9_-]+")


class Stop(Exception):
    pass


def require(ok, reason):
    if not ok:
        raise Stop(reason)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def create_body():
    return tagging.canonical({"template": tagging.request_template(IMAGE, RUNTIME_SOURCE)})


def store(root, name, value):
    raw = tagging.canonical(value)
    require(len(raw) <= 8192, "OUTPUT_BOUND")
    with (root / name).open("xb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    return sha(raw)


def preauth(env):
    require(
        env.get("GITHUB_ACTIONS") == "true"
        and env.get("GITHUB_REPOSITORY") == "trillionlane/tlws-mfindia"
        and env.get("GITHUB_REPOSITORY_ID") == "1403671867"
        and env.get("GITHUB_REF") == "refs/heads/main"
        and env.get("GITHUB_RUN_ATTEMPT") == "1"
        and env.get("GITHUB_WORKFLOW_REF") == WORKFLOW
        and re.fullmatch(r"[0-9a-f]{40}", env.get("GITHUB_SHA", ""))
        and env.get("TAGGING_CURRENT_MAIN") == env.get("GITHUB_SHA")
        and env.get("EXPECTED_WIF_ACCOUNT") == tagging.DEPLOYER
        and env.get("EXPECTED_WIF_PROVIDER") == tagging.PROVIDER,
        "PREAUTH_SCOPE",
    )


def image_proof(root):
    path = root / "IMAGE_PROOF.json"
    raw = path.read_bytes()
    require(0 < len(raw) <= 512, "IMAGE_PROOF_BOUND")
    proof = json.loads(raw, object_pairs_hook=tagging.unique)
    require(
        type(proof) is dict
        and proof
        == {
            "image": IMAGE,
            "runtime_source_commit": RUNTIME_SOURCE,
            "installed_tagging_worker_sha256": WORKER_SHA,
            "installed_tagging_worker_bytes": WORKER_BYTES,
            "installed_tagging_pilot_sha256": PILOT_SHA,
            "installed_tagging_pilot_bytes": PILOT_BYTES,
        },
        "IMAGE_PROOF_INVALID",
    )
    return sha(raw)


def no_prior_create_intent(env, http=None):
    require(
        datetime.now(timezone.utc) < datetime(2027, 1, 1, tzinfo=timezone.utc),
        "PILOT_WINDOW_CLOSED",
    )
    github_token = env.get("GH_TOKEN", "")
    require(type(github_token) is str and bool(github_token), "DURABLE_HISTORY_UNAVAILABLE")
    client = http or requests.Session()
    with client.get(
        ARTIFACTS_URL,
        headers={
            "Authorization": "Bearer " + github_token,
            "Accept": "application/vnd.github+json",
        },
        timeout=(5, 20),
        allow_redirects=False,
        stream=True,
    ) as response:
        require(
            response.status_code == 200 and 'rel="next"' not in response.headers.get("Link", ""),
            "DURABLE_HISTORY_UNAVAILABLE",
        )
        raw = response.raw.read(1048577, decode_content=True)
        require(len(raw) <= 1048576, "DURABLE_HISTORY_UNAVAILABLE")
        value = json.loads(raw, object_pairs_hook=tagging.unique)
    require(
        type(value) is dict
        and type(value.get("total_count")) is int
        and type(value.get("artifacts")) is list
        and value["total_count"] == len(value["artifacts"]) <= 100
        and all(
            type(row) is dict and row.get("name") == INTENT_ARTIFACT for row in value["artifacts"]
        ),
        "DURABLE_HISTORY_UNAVAILABLE",
    )
    require(value["total_count"] == 0, "PRIOR_CREATE_INTENT_INSPECT_ONLY")


def token():
    run = subprocess.run(
        ["gcloud", "auth", "print-access-token", "--quiet"],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    require(
        run.returncode == 0 and re.fullmatch(r"[A-Za-z0-9._-]{100,4096}\n?", run.stdout),
        "WIF_TOKEN_UNKNOWN",
    )
    return run.stdout.strip()


class Cloud:
    def __init__(self, http=None, clock=time.monotonic):
        self.http = http or requests.Session()
        self.clock = clock
        self.started = clock()
        self.calls = 0
        self.total = 0

    def request(self, method, url, body=None):
        require(
            (
                method == "GET"
                and (
                    url == tagging.JOB_URL
                    or re.fullmatch(r"https://run.googleapis.com/v2/" + OPERATION.pattern, url)
                )
            )
            or (method == "POST" and url == CREATE_URL)
            or (
                method == "POST" and url == VALIDATE_URL and body == create_body()
            )
            or (
                method == "POST" and url == ACT_AS_TEST_URL
                and body == tagging.canonical({"permissions": [ACT_AS_PERMISSION]})
            ),
            "URL_FORBIDDEN",
        )
        require(self.calls < 24 and self.clock() - self.started < 180, "TRANSPORT_BOUND")
        self.calls += 1
        with self.http.request(
            method,
            url,
            data=body,
            headers={"Authorization": "Bearer " + token(), "Content-Type": "application/json"},
            timeout=(5, 20),
            allow_redirects=False,
            stream=True,
        ) as response:
            if method == "GET" and response.status_code == 404:
                return {"$absent": True}
            require(response.status_code in {200, 201}, "HTTP_STATUS_" + str(response.status_code))
            raw = bytearray()
            for block in response.iter_content(16384):
                raw.extend(block)
                self.total += len(block)
                require(len(raw) <= 1048576 and self.total <= 4194304, "TRANSPORT_BOUND")
            return json.loads(bytes(raw), object_pairs_hook=tagging.unique)


def permission_preflight(root, cloud):
    """Validate the exact nonpersisting create request before any local submission."""
    results = {
        ACT_AS_PERMISSION: False,
        "exact_create_validate_only": False,
        "job_absent_after_validate_only": False,
    }
    def stop(reason, stage):
        store(root, "PERMISSION_OBSERVATION.json", {
            "state": "PROBE_STOP", "stage": stage,
            "reason": reason, "confirmed": results,
        })
        raise Stop(reason)

    try:
        value = cloud.request(
            "POST", ACT_AS_TEST_URL,
            tagging.canonical({"permissions": [ACT_AS_PERMISSION]}),
        )
    except Stop as exc:
        stop(str(exc), "ACT_AS")
    if not (
        type(value) is dict
        and set(value) in (set(), {"permissions"})
        and value.get("permissions", []) in ([], [ACT_AS_PERMISSION])
    ):
        stop("PERMISSION_PROBE_INVALID", "ACT_AS")
    results[ACT_AS_PERMISSION] = value.get("permissions", []) == [ACT_AS_PERMISSION]
    if not results[ACT_AS_PERMISSION]:
        store(root, "PERMISSION_OBSERVATION.json", results)
        return results
    try:
        validated = cloud.request("POST", VALIDATE_URL, create_body())
    except Stop as exc:
        stop(str(exc), "EXACT_CREATE_VALIDATE_ONLY")
    metadata = validated.get("metadata") if type(validated) is dict else None
    if not (
        type(validated) is dict
        and set(validated) == {"name", "metadata"}
        and type(validated.get("name")) is str
        and OPERATION.fullmatch(validated["name"])
        and type(metadata) is dict
        and metadata.get("@type") == "type.googleapis.com/google.cloud.run.v2.Job"
        and metadata.get("name") == tagging.JOB
        and metadata.get("template") == tagging.observed_template(IMAGE, RUNTIME_SOURCE)
    ):
        stop("VALIDATION_INCONCLUSIVE", "EXACT_CREATE_VALIDATE_ONLY")
    try:
        operation = cloud.request("GET", "https://run.googleapis.com/v2/" + validated["name"])
    except Stop as exc:
        stop(str(exc), "POST_VALIDATE_OPERATION_GET")
    store(root, "VALIDATE_ONLY_OPERATION_OBSERVATION.json", {
        "state": "VALIDATE_ONLY_OPERATION_ABSENT" if operation == {"$absent": True} else "OPERATION_PRESENT_INSPECT_ONLY"
    })
    if operation != {"$absent": True}:
        stop("VALIDATION_OPERATION_PERSISTENCE_UNKNOWN", "POST_VALIDATE_OPERATION_GET")
    results["exact_create_validate_only"] = True
    try:
        after = cloud.request("GET", tagging.JOB_URL)
    except Stop as exc:
        stop(str(exc), "POST_VALIDATE_JOB_GET")
    store(root, "VALIDATE_ONLY_POST_JOB_OBSERVATION.json", job_observation(after))
    if after != {"$absent": True}:
        stop("VALIDATION_PERSISTENCE_UNKNOWN", "POST_VALIDATE_JOB_GET")
    results["job_absent_after_validate_only"] = True
    store(root, "PERMISSION_OBSERVATION.json", results)
    return results


def job_observation(value):
    require(type(value) is dict, "JOB_RESPONSE_INVALID")
    if value == {"$absent": True}:
        return {"state": "FIXED_JOB_ABSENT"}
    template = value.get("template")
    return {
        "state": "FIXED_JOB_PRESENT",
        "name_matches": value.get("name") == tagging.JOB,
        "uid_present": type(value.get("uid")) is str and bool(value["uid"]),
        "etag_present": type(value.get("etag")) is str and bool(value["etag"]),
        "template_sha256": sha(tagging.canonical(template)) if type(template) is dict else None,
    }


def execute(action, root, cloud):
    image_proof(root)
    observed = cloud.request("GET", tagging.JOB_URL)
    store(root, "PRE_JOB_OBSERVATION.json", job_observation(observed))
    if action == "inspect":
        return {"state": "INSPECT_ONLY", "job": job_observation(observed)}
    if action == "permission-preflight":
        require(observed == {"$absent": True}, "JOB_NOT_UNUSED")
        return {
            "state": "PERMISSION_PREFLIGHT_ONLY",
            "job": job_observation(observed),
            "permissions": permission_preflight(root, cloud),
        }
    require(observed == {"$absent": True}, "JOB_NOT_UNUSED")
    permissions = permission_preflight(root, cloud)
    require(all(permissions.values()), "JOB_CREATE_PERMISSION_UNPROVEN")
    body = create_body()
    store(
        root,
        "SUBMISSION_STARTED.json",
        {
            "state": "CREATE_SUBMISSION_STARTED_NO_RETRY",
            "job": tagging.JOB,
            "request_sha256": sha(body),
        },
    )
    operation = cloud.request("POST", CREATE_URL, body)
    name = operation.get("name", "") if type(operation) is dict else ""
    require(OPERATION.fullmatch(name), "OPERATION_UNKNOWN")
    store(root, "CREATE_RESPONSE.json", {"operation": name})
    for _ in range(20):
        require(operation.get("name") == name, "OPERATION_UNKNOWN")
        if operation.get("done") is True:
            require("error" not in operation, "OPERATION_FAILED")
            value = cloud.request("GET", tagging.JOB_URL)
            store(root, "POST_JOB_OBSERVATION.json", job_observation(value))
            template = value.get("template") if type(value) is dict else None
            require(
                value.get("name") == tagging.JOB
                and type(value.get("uid")) is str
                and bool(value["uid"])
                and type(value.get("etag")) is str
                and bool(value["etag"])
                and template == tagging.observed_template(IMAGE, RUNTIME_SOURCE),
                "JOB_READBACK_DRIFT",
            )
            return {
                "state": "UNARMED_JOB_OBSERVED",
                "job": tagging.JOB,
                "uid": value["uid"],
                "etag": value["etag"],
                "template_sha256": sha(tagging.canonical(template)),
            }
        time.sleep(1)
        operation = cloud.request("GET", "https://run.googleapis.com/v2/" + name)
    raise Stop("OPERATION_TIMEOUT")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--action", choices=("inspect", "permission-preflight", "create-job"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        preauth(os.environ)
        require(args.output.is_dir() and not args.output.is_symlink(), "OUTPUT_SCOPE")
        result = execute(args.action, args.output, Cloud())
        store(args.output, "RECEIPT.json", result)
        print(result["state"])
        return 0
    except Exception:
        print("TAGGING_SETUP_STOP_INSPECT_ONLY", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
