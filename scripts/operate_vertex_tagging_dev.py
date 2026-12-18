"""Protected, fixed two-fund DEV Job operator; one RunJob or read-only inspect."""

from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from urllib.parse import quote

import requests

PROJECT = "trillionlane-dev"
REGION = "asia-south1"
BUCKET = "tlws_mf_data_source"
OPERATION = "op-mfdata-tags-20261218a"
JOB_NAME = "tlws-mf-tags-pilot-dev-a"
JOB = f"projects/{PROJECT}/locations/{REGION}/jobs/{JOB_NAME}"
JOB_URL = "https://run.googleapis.com/v2/" + JOB
WORKER = "tlws-mf-amc-reader-bench-dev@trillionlane-dev.iam.gserviceaccount.com"
DEPLOYER = "tlws-mf-data-deploy-dev@trillionlane-dev.iam.gserviceaccount.com"
WORKFLOW = "trillionlane/tlws-mfindia/.github/workflows/operate-vertex-tagging-dev.yml@refs/heads/main"
PROVIDER = "projects/135678656281/locations/global/workloadIdentityPools/github-pool/providers/tlws-mf-data-github"
PREFIX = "amc-reader-vertex/tagging-pilot/" + OPERATION + "/"
PRIVATE_INPUT = PREFIX + "inputs/PILOT_REQUESTS.private.json"
BINDING = PREFIX + "binding/runtime.json"
RESERVATION = PREFIX + "launch-reservations/" + JOB_NAME + ".json"
EXECUTION_RECEIPT = RESERVATION.removesuffix(".json") + ".receipt.json"
PRIVATE_BUNDLE_SHA256 = "5d7f5a9399d08f4e15c6232289d284e57775dc31ad1217b3dd931242db04f6c6"
HEX = r"[0-9a-f]{64}"
READY_KEYS = {
    "format", "operation_id", "job", "job_uid", "job_etag", "source_commit", "image",
    "identity", "job_template_sha256", "binding_generation", "binding_size", "binding_sha256",
    "private_input_generation", "private_input_size", "private_input_sha256",
    "start_window_start", "start_window_end", "spend_decision_sha256", "prefix_unused", "wif_provider",
    "image_chain", "runtime_source_commit",
}
EXPECTED_PREFIX_OBJECTS = {PRIVATE_INPUT, BINDING}


def fail(reason):
    raise ValueError(reason)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def store_observation(root, response):
    """Retain only bounded response shape before interpreting a RunJob LRO."""
    if not isinstance(root, Path):
        fail("TAGGING_OBSERVATION_PATH_INVALID")
    value = {
        "format": "mfdata-tagging-runjob-observation-v1",
        "response_type": type(response).__name__,
        "fields": {},
    }
    if type(response) is dict:
        for key in ("name", "done", "error", "response", "metadata"):
            value["fields"][key] = {
                "present": key in response,
                "type": type(response[key]).__name__ if key in response else "absent",
            }
        name = response.get("name")
        if type(name) is str and re.fullmatch(
            r"projects/trillionlane-dev/locations/asia-south1/operations/[A-Za-z0-9_-]+", name
        ):
            value["operation_name_sha256"] = sha(name.encode())
    raw = canonical(value)
    if len(raw) > 2048:
        fail("TAGGING_OBSERVATION_BOUND")
    root.mkdir(mode=0o700, parents=False, exist_ok=False)
    path = root / "OBSERVATION.json"
    with path.open("xb") as output:
        output.write(raw)
        output.flush()
        os.fsync(output.fileno())
    directory = os.open(root, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            fail("TAGGING_DUPLICATE_JSON_MEMBER")
        obj[key] = value
    return obj


def utc(value):
    if type(value) is not str or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value):
        fail("TAGGING_WINDOW_INVALID")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        fail("TAGGING_WINDOW_INVALID")


def execution_image(ready):
    proof = ready.get("image_chain")
    if type(proof) is not dict or set(proof) != {"index", "platform", "config"}:
        fail("TAGGING_IMAGE_CHAIN_INVALID")
    try:
        raw = {k: base64.b64decode(v, validate=True) for k, v in proof.items()}
        if any(not 0 < len(value) <= 16384 for value in raw.values()):
            fail("TAGGING_IMAGE_CHAIN_INVALID")
        doc = {k: json.loads(value, object_pairs_hook=unique) for k, value in raw.items()}
        index, platform, config = doc["index"], doc["platform"], doc["config"]
        if (
            ready["image"].split("@", 1)[-1] != "sha256:" + sha(raw["index"])
            or index.get("mediaType") != "application/vnd.oci.image.index.v1+json"
            or type(index.get("manifests")) is not list
        ):
            fail("TAGGING_IMAGE_CHAIN_INVALID")
        children = [row for row in index["manifests"] if row.get("platform") == {
            "os": "linux", "architecture": "amd64"
        }]
        if len(children) != 1:
            fail("TAGGING_IMAGE_CHAIN_INVALID")
        child = children[0]
        if (
            child.get("mediaType") != "application/vnd.oci.image.manifest.v1+json"
            or child.get("digest") != "sha256:" + sha(raw["platform"])
            or child.get("size") != len(raw["platform"])
            or platform.get("mediaType") != "application/vnd.oci.image.manifest.v1+json"
        ):
            fail("TAGGING_IMAGE_CHAIN_INVALID")
        descriptor = platform["config"]
        if (
            descriptor.get("mediaType") != "application/vnd.oci.image.config.v1+json"
            or descriptor.get("digest") != "sha256:" + sha(raw["config"])
            or descriptor.get("size") != len(raw["config"])
            or config.get("os") != "linux" or config.get("architecture") != "amd64"
            or ready["runtime_source_commit"] != ready["source_commit"]
            or config["config"]["Labels"]["org.opencontainers.image.revision"]
            != ready["runtime_source_commit"]
        ):
            fail("TAGGING_IMAGE_CHAIN_INVALID")
        return ready["image"].split("@", 1)[0] + "@" + child["digest"]
    except (ValueError, KeyError, TypeError, IndexError, AttributeError):
        fail("TAGGING_IMAGE_CHAIN_INVALID")


def request_template(image, source_commit):
    """Help-only create body; the provider's GEN2 readback is a distinct pin."""
    if (
        type(image) is not str
        or not re.fullmatch(r"asia-south1-docker\.pkg\.dev/trillionlane-dev/tlws-mf-data-dev/mfdataindia@sha256:" + HEX, image)
        or type(source_commit) is not str or not re.fullmatch(r"[0-9a-f]{40}", source_commit)
    ):
        fail("TAGGING_CREATE_TEMPLATE_INVALID")
    return {
        "taskCount": 1, "parallelism": 1,
        "template": {
            "serviceAccount": WORKER, "maxRetries": 0, "timeout": "1500s",
            "containers": [{
                "image": image,
                "command": ["python", "-m", "mfdataindia.enrichment.factsheet_tagging_worker"],
                "args": ["--help"],
                "env": [
                    {"name": "DEPLOYMENT_GIT_SHA", "value": source_commit},
                    {"name": "MFDATA_VERTEX_IMAGE", "value": image},
                ],
                "resources": {"limits": {"cpu": "1", "memory": "1Gi"}},
            }],
        },
    }


def observed_template(image, source_commit):
    value = request_template(image, source_commit)
    value["template"]["executionEnvironment"] = "EXECUTION_ENVIRONMENT_GEN2"
    return value


def validate(raw, pin, env, now):
    if (
        type(raw) is not bytes or not 0 < len(raw) <= 32768
        or type(pin) is not str or not re.fullmatch(HEX, pin) or sha(raw) != pin
        or pin != env.get("APPROVED_TAGGING_READY_SHA256")
    ):
        fail("TAGGING_READY_UNARMED")
    ready = json.loads(raw, object_pairs_hook=unique)
    if type(ready) is not dict or set(ready) != READY_KEYS:
        fail("TAGGING_READY_SHAPE")
    start, end = utc(ready["start_window_start"]), utc(ready["start_window_end"])
    if (
        ready["format"] != "mfdata-two-fund-tagging-ready-v1"
        or ready["operation_id"] != OPERATION or ready["job"] != JOB
        or ready["identity"] != WORKER
        or any(type(ready[k]) is not str or not ready[k] for k in ("job_uid", "job_etag"))
        or any(type(ready[k]) is not str or not re.fullmatch(HEX, ready[k]) for k in
               ("job_template_sha256", "binding_sha256", "spend_decision_sha256"))
        or ready["private_input_sha256"] != PRIVATE_BUNDLE_SHA256
        or any(type(ready[k]) is not str or not re.fullmatch(r"[1-9][0-9]*", ready[k])
               for k in ("binding_generation", "private_input_generation"))
        or any(type(ready[k]) is not int or not 0 < ready[k] <= 32768
               for k in ("binding_size", "private_input_size"))
        or type(ready["source_commit"]) is not str
        or not re.fullmatch(r"[0-9a-f]{40}", ready["source_commit"])
        or type(ready["image"]) is not str
        or not re.fullmatch(r"asia-south1-docker\.pkg\.dev/trillionlane-dev/tlws-mf-data-dev/mfdataindia@sha256:" + HEX, ready["image"])
        or ready["prefix_unused"] is not True
        or not (start <= now < end) or not 0 < (end - start).total_seconds() <= 3600
        or env.get("GITHUB_ACTIONS") != "true"
        or env.get("GITHUB_REPOSITORY") != "trillionlane/tlws-mfindia"
        or env.get("GITHUB_REPOSITORY_ID") != "1403671867"
        or env.get("GITHUB_REF") != "refs/heads/main"
        or env.get("GITHUB_RUN_ATTEMPT") != "1"
        or env.get("GITHUB_WORKFLOW_REF") != WORKFLOW
        or env.get("GITHUB_SHA") != ready["source_commit"]
        or env.get("TAGGING_CURRENT_MAIN") != ready["source_commit"]
        or env.get("EXPECTED_WIF_ACCOUNT") != DEPLOYER
        or env.get("EXPECTED_PROJECT") != PROJECT
        or ready["wif_provider"] != PROVIDER
        or env.get("EXPECTED_WIF_PROVIDER") != ready["wif_provider"]
    ):
        fail("TAGGING_READY_INVALID")
    execution_image(ready)
    return ready


def object_url(name):
    return "https://storage.googleapis.com/storage/v1/b/" + BUCKET + "/o/" + quote(name, safe="")


class Cloud:
    def __init__(self, token, http=None):
        self.token = token
        self.http = http or requests.Session()
        self.http.trust_env = False
        self.http.mount("https://", requests.adapters.HTTPAdapter(max_retries=0))
        self.calls = 0

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.http.close()

    def request(self, method, url, *, params=None, raw=None, content_type="application/json"):
        if self.calls >= 24 or method not in {"GET", "POST"}:
            fail("TAGGING_TRANSPORT_BOUND")
        self.calls += 1
        with self.http.request(
            method, url, params=params, data=raw,
            headers={"Authorization": "Bearer " + self.token, "Content-Type": content_type},
            timeout=(5, 20), allow_redirects=False, stream=True,
        ) as response:
            if response.status_code == 404 and method == "GET":
                return {"$absent": True}
            if response.status_code not in (200, 201):
                fail("TAGGING_CLOUD_UNCONFIRMED")
            body = response.raw.read(1048577, decode_content=True)
        if len(body) > 1048576:
            fail("TAGGING_CLOUD_RESPONSE_BOUND")
        return json.loads(body, object_pairs_hook=unique)

    def object_metadata(self, name, generation):
        return self.request("GET", object_url(name), params={"generation": generation})

    def list_prefix(self):
        return self.request(
            "GET", "https://storage.googleapis.com/storage/v1/b/" + BUCKET + "/o",
            params={"prefix": PREFIX, "maxResults": 100},
        )

    def create_held(self, name, value):
        payload = canonical(value)
        boundary = "mfdata-tagging-" + sha(payload)[:32]
        body = (
            ("--" + boundary + "\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n").encode()
            + canonical({"name": name, "temporaryHold": True})
            + ("\r\n--" + boundary + "\r\nContent-Type: application/json\r\n\r\n").encode()
            + payload + ("\r\n--" + boundary + "--\r\n").encode()
        )
        metadata = self.request(
            "POST", "https://storage.googleapis.com/upload/storage/v1/b/" + BUCKET + "/o",
            params={"uploadType": "multipart", "ifGenerationMatch": "0"}, raw=body,
            content_type="multipart/related; boundary=" + boundary,
        )
        if (
            metadata.get("bucket") != BUCKET or metadata.get("name") != name
            or metadata.get("temporaryHold") is not True
            or metadata.get("size") != str(len(payload))
            or type(metadata.get("generation")) is not str
            or not re.fullmatch(r"[1-9][0-9]*", metadata["generation"])
        ):
            fail("TAGGING_CREATE_UNCONFIRMED")
        return metadata["generation"]


def verify_ready(cloud, ready):
    job = cloud.request("GET", JOB_URL)
    template = job.get("template")
    if (
        job.get("name") != JOB or job.get("uid") != ready["job_uid"]
        or job.get("etag") != ready["job_etag"]
        or type(template) is not dict
        or sha(canonical(template)) != ready["job_template_sha256"]
    ):
        fail("TAGGING_JOB_DRIFT")
    if template != observed_template(ready["image"], ready["source_commit"]):
        fail("TAGGING_JOB_TEMPLATE_INVALID")
    for name, prefix in ((PRIVATE_INPUT, "private_input"), (BINDING, "binding")):
        obj = cloud.object_metadata(name, ready[prefix + "_generation"])
        if (
            obj.get("bucket") != BUCKET or obj.get("name") != name
            or obj.get("generation") != ready[prefix + "_generation"]
            or obj.get("size") != str(ready[prefix + "_size"])
            or obj.get("temporaryHold") is not True
        ):
            fail("TAGGING_OBJECT_DRIFT")
    listing = cloud.list_prefix()
    if (
        type(listing) is not dict or listing.get("nextPageToken")
        or {row.get("name") for row in listing.get("items", [])} != EXPECTED_PREFIX_OBJECTS
    ):
        fail("TAGGING_PREFIX_DRIFT")
    executions = cloud.request("GET", JOB_URL + "/executions", params={"pageSize": 100})
    if executions.get("nextPageToken") or executions.get("executions"):
        fail("TAGGING_JOB_ALREADY_USED")
    if cloud.object_metadata(RESERVATION, None).get("$absent") is not True:
        fail("TAGGING_RESERVATION_SPENT")


def launch(cloud, ready, output):
    verify_ready(cloud, ready)
    if not utc(ready["start_window_start"]) <= datetime.now(timezone.utc) < utc(ready["start_window_end"]):
        fail("TAGGING_LAUNCH_WINDOW_CLOSED")
    intent = {
        "format": "mfdata-two-fund-tagging-launch-intent-v1", "job": JOB,
        "operation_id": OPERATION, "job_uid": ready["job_uid"], "job_etag": ready["job_etag"],
        "binding_sha256": ready["binding_sha256"], "source_commit": ready["source_commit"],
    }
    try:
        cloud.create_held(RESERVATION, intent)
    except BaseException:
        return {"state": "RESERVATION_UNCONFIRMED_NO_RUNJOB"}
    body = {
        "etag": ready["job_etag"],
        "overrides": {"containerOverrides": [{"args": [
            "--binding-generation", ready["binding_generation"],
            "--binding-size", str(ready["binding_size"]),
            "--approved-binding-sha256", ready["binding_sha256"],
        ]}]},
    }
    if datetime.now(timezone.utc) >= utc(ready["start_window_end"]):
        return {"state": "RESERVED_NO_RUNJOB_WINDOW_CLOSED"}
    observed = False
    try:
        response = cloud.request("POST", JOB_URL + ":run", raw=canonical(body))
        store_observation(output, response)
        observed = True
        name = response.get("name")
        if type(name) is not str or not re.fullmatch(
            r"projects/trillionlane-dev/locations/asia-south1/operations/[A-Za-z0-9_-]+", name
        ):
            fail("TAGGING_RUNJOB_RESPONSE_UNCONFIRMED")
        cloud.create_held(EXECUTION_RECEIPT, {"intent_sha256": sha(canonical(intent)), "operation": name})
        return {"state": "RUNJOB_OPERATION_OBSERVED", "operation_name_sha256": sha(name.encode())}
    except BaseException:
        if not observed:
            try:
                store_observation(output, None)
            except BaseException:
                pass
        return {"state": "RUNJOB_OUTCOME_UNKNOWN_INSPECT_ONLY"}


def gcloud_token():
    result = subprocess.run(
        ["gcloud", "auth", "print-access-token", "--project=" + PROJECT],
        check=True, capture_output=True, text=True, timeout=15,
    )
    token = result.stdout.strip()
    if not 1 <= len(token) <= 8192:
        fail("TAGGING_WIF_TOKEN_INVALID")
    return token


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("validate", "launch"))
    parser.add_argument("--ready", type=Path, required=True)
    parser.add_argument("--approved-sha256", required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        if (args.action == "launch") != (args.output is not None):
            fail("TAGGING_OUTPUT_REQUIRED")
        raw = args.ready.read_bytes()
        ready = validate(raw, args.approved_sha256, dict(os.environ), datetime.now(timezone.utc))
        if args.action == "validate":
            receipt = {"state": "TAGGING_READY_VALIDATED_NO_WIF"}
        else:
            with Cloud(gcloud_token()) as cloud:
                receipt = launch(cloud, ready, args.output)
    except BaseException:
        receipt = {"state": "TAGGING_OPERATOR_STOP_INSPECT_ONLY"}
    print(json.dumps(receipt, sort_keys=True))
    return 0 if receipt["state"] in {"TAGGING_READY_VALIDATED_NO_WIF", "RUNJOB_OPERATION_OBSERVED"} else 1


if __name__ == "__main__":
    sys.exit(main())
