"""Fixed DEV two-fund tagging worker. No publication or arbitrary input selection."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
import re
import sys
import time
from pathlib import Path
from urllib.parse import quote

import requests

from mfdataindia.enrichment import factsheet_tagging_pilot as pilot
from mfdataindia.enrichment import factsheet_vertex_run as runner

BUCKET = runner.ARCHIVE_BUCKET
IDENTITY = runner.IDENTITY
PREFIX = "amc-reader-vertex/tagging-pilot/" + pilot.OPERATION + "/"
BINDING_NAME = PREFIX + "binding/runtime.json"
PRIVATE_INPUT_NAME = PREFIX + "inputs/PILOT_REQUESTS.private.json"
HEX = r"[0-9a-f]{64}"
MAX_BINDING = 32768
LEDGER_NAMES = {"operation.json", "completed.json"} | {
    f"case-{i}-{method}{suffix}.json"
    for i in (1, 2)
    for method in ("counttokens", "generatecontent")
    for suffix in ("-intent", "-response")
} | {f"case-{i}-generatecontent-candidate.json" for i in (1, 2)}
BINDING_KEYS = {
    "format", "operation_id", "job", "job_uid", "job_etag", "source_commit",
    "image", "wrapper_sha256", "pilot_sha256", "identity", "project", "region", "model",
    "spend_decision_sha256", "start_window_start", "start_window_end", "request_hashes",
    "task_count", "parallelism", "retries", "timeout_seconds", "prefix_unused", "private_input",
}


def fail(reason):
    raise ValueError(reason)


def session():
    value = requests.Session()
    value.trust_env = False
    value.mount("https://", requests.adapters.HTTPAdapter(max_retries=0))
    return value


def object_url(name):
    return "https://storage.googleapis.com/storage/v1/b/" + BUCKET + "/o/" + quote(name, safe="")


def preauth(generation, size, digest, environment):
    if (
        type(generation) is not str or not re.fullmatch(r"[1-9][0-9]*", generation)
        or type(size) is not int or not 0 < size <= MAX_BINDING
        or type(digest) is not str or not re.fullmatch(HEX, digest)
        or environment.get("CLOUD_RUN_JOB") != pilot.JOB
        or environment.get("CLOUD_RUN_TASK_INDEX") != "0"
        or environment.get("CLOUD_RUN_TASK_ATTEMPT") != "0"
        or environment.get("CLOUD_RUN_TASK_COUNT") != "1"
        or type(environment.get("CLOUD_RUN_EXECUTION")) is not str
        or not re.fullmatch(re.escape(pilot.JOB) + r"-[a-z0-9]{5}", environment["CLOUD_RUN_EXECUTION"])
        or type(environment.get("DEPLOYMENT_GIT_SHA")) is not str
        or not re.fullmatch(r"[0-9a-f]{40}", environment["DEPLOYMENT_GIT_SHA"])
        or type(environment.get("MFDATA_VERTEX_IMAGE")) is not str
        or not re.fullmatch(r"asia-south1-docker\.pkg\.dev/trillionlane-dev/tlws-mf-data-dev/mfdataindia@sha256:" + HEX, environment["MFDATA_VERTEX_IMAGE"])
        or any(re.search(r"DSN|PASSWORD|TOKEN|SECRET|CREDENTIAL", k, re.I) or k.startswith("CLOUDSDK_") for k in environment)
    ):
        fail("TAGGING_PREFLIGHT_REJECTED")


def read_held(access, http, name, generation, size, digest):
    if (
        access.email != IDENTITY or name not in {BINDING_NAME, PRIVATE_INPUT_NAME}
        or type(generation) is not str
        or not re.fullmatch(r"[1-9][0-9]*", generation)
        or type(size) is not int or not 0 < size <= 32768
        or type(digest) is not str or not re.fullmatch(HEX, digest)
    ):
        fail("TAGGING_BINDING_PIN_INVALID")
    headers = {"Authorization": "Bearer " + access.token}
    url = object_url(name)
    with http.get(url, params={"generation": generation}, headers=headers,
                  timeout=(5, 15), allow_redirects=False, stream=True) as response:
        if response.status_code != 200:
            fail("TAGGING_BINDING_METADATA_UNCONFIRMED")
        raw_meta = response.raw.read(16385, decode_content=True)
    if len(raw_meta) > 16384:
        fail("TAGGING_BINDING_METADATA_BOUND")
    meta = pilot.decode_unique(raw_meta)
    if (
        type(meta) is not dict or meta.get("bucket") != BUCKET
        or meta.get("name") != name or meta.get("generation") != generation
        or meta.get("size") != str(size) or meta.get("temporaryHold") is not True
    ):
        fail("TAGGING_BINDING_METADATA_INVALID")
    with http.get(url, params={"alt": "media", "generation": generation}, headers=headers,
                  timeout=(5, 15), allow_redirects=False, stream=True) as response:
        if response.status_code != 200:
            fail("TAGGING_BINDING_MEDIA_UNCONFIRMED")
        raw = response.raw.read(size + 1, decode_content=True)
    if len(raw) != size or pilot.sha(raw) != digest:
        fail("TAGGING_BINDING_BYTES_INVALID")
    return raw


def read_binding(access, http, generation, size, digest):
    if size > MAX_BINDING:
        fail("TAGGING_BINDING_PIN_INVALID")
    return read_held(access, http, BINDING_NAME, generation, size, digest)


def parse_utc(value):
    if type(value) is not str or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value):
        fail("TAGGING_WINDOW_INVALID")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        fail("TAGGING_WINDOW_INVALID")


def validate_binding(raw, digest, environment, now):
    if type(raw) is not bytes or pilot.sha(raw) != digest or len(raw) > MAX_BINDING:
        fail("TAGGING_BINDING_BYTES_INVALID")
    value = pilot.decode_unique(raw)
    if type(value) is not dict or set(value) != BINDING_KEYS:
        fail("TAGGING_BINDING_SHAPE_INVALID")
    start, end = parse_utc(value["start_window_start"]), parse_utc(value["start_window_end"])
    if (
        value["format"] != "mfdata-two-fund-tagging-runtime-v1"
        or value["operation_id"] != pilot.OPERATION or value["job"] != pilot.JOB
        or value["identity"] != IDENTITY or value["project"] != "trillionlane-dev"
        or value["region"] != "asia-south1" or value["model"] != pilot.MODEL
        or type(value["request_hashes"]) is not list
        or len(value["request_hashes"]) != 2
        or any(type(pair) is not list or len(pair) != 2
               or any(type(h) is not str or not re.fullmatch(HEX, h) for h in pair)
               for pair in value["request_hashes"])
        or type(value["private_input"]) is not dict
        or set(value["private_input"]) != {"generation", "size", "sha256"}
        or type(value["private_input"]["generation"]) is not str
        or not re.fullmatch(r"[1-9][0-9]*", value["private_input"]["generation"])
        or type(value["private_input"]["size"]) is not int
        or not 0 < value["private_input"]["size"] <= 32768
        or value["private_input"]["sha256"] != pilot.PRIVATE_BUNDLE_SHA256
        or type(value["spend_decision_sha256"]) is not str
        or not re.fullmatch(HEX, value["spend_decision_sha256"])
        or value["wrapper_sha256"] != pilot.sha(Path(__file__).read_bytes())
        or value["pilot_sha256"] != pilot.sha(Path(pilot.__file__).read_bytes())
        or type(value["source_commit"]) is not str
        or not re.fullmatch(r"[0-9a-f]{40}", value["source_commit"])
        or value["image"] != environment.get("MFDATA_VERTEX_IMAGE")
        or type(value["image"]) is not str
        or not re.fullmatch(r"asia-south1-docker\.pkg\.dev/trillionlane-dev/tlws-mf-data-dev/mfdataindia@sha256:" + HEX, value["image"])
        or value["prefix_unused"] is not True
        or any(type(value[k]) is not str or not value[k] for k in ("job_uid", "job_etag"))
        or any(type(value[k]) is not int or value[k] != expected for k, expected in
               {"task_count": 1, "parallelism": 1, "retries": 0, "timeout_seconds": 1500}.items())
        or not (start <= now < end) or not 0 < (end - start).total_seconds() <= 3600
        or environment.get("CLOUD_RUN_JOB") != pilot.JOB
        or environment.get("CLOUD_RUN_TASK_INDEX") != "0"
        or environment.get("CLOUD_RUN_TASK_ATTEMPT") != "0"
        or environment.get("CLOUD_RUN_TASK_COUNT") != "1"
        or environment.get("DEPLOYMENT_GIT_SHA") != value["source_commit"]
        or type(environment.get("CLOUD_RUN_EXECUTION")) is not str
        or not re.fullmatch(re.escape(pilot.JOB) + r"-[a-z0-9]{5}", environment["CLOUD_RUN_EXECUTION"])
        or any(re.search(r"DSN|PASSWORD|TOKEN|SECRET|CREDENTIAL", k, re.I) or k.startswith("CLOUDSDK_") for k in environment)
    ):
        fail("TAGGING_BINDING_INVALID")
    return value


class Vertex:
    def __init__(self, access, http):
        if access.email != IDENTITY:
            fail("TAGGING_IDENTITY_INVALID")
        self.access, self.http = access, http

    def call(self, method, raw):
        if method not in ("countTokens", "generateContent") or type(raw) is not bytes:
            fail("TAGGING_METHOD_INVALID")
        with self.http.post(
            pilot.ENDPOINT + ":" + method, data=raw,
            headers={"Authorization": "Bearer " + self.access.token, "Content-Type": "application/json"},
            timeout=(5, 30 if method == "countTokens" else 90), allow_redirects=False, stream=True,
        ) as response:
            if response.status_code != 200:
                fail("TAGGING_PROVIDER_STOP")
            result = response.raw.read(pilot.MAX_PROVIDER_RESPONSE + 1, decode_content=True)
        if len(result) > pilot.MAX_PROVIDER_RESPONSE:
            fail("TAGGING_RESPONSE_BOUND")
        return result


class Ledger:
    def __init__(self, access, http):
        if access.email != IDENTITY:
            fail("TAGGING_IDENTITY_INVALID")
        self.access, self.http, self.attempts = access, http, 0

    def create(self, name, raw):
        if (
            name not in LEDGER_NAMES or type(raw) is not bytes
            or not 0 < len(raw) <= pilot.MAX_PROVIDER_RESPONSE or self.attempts >= 12
        ):
            fail("TAGGING_LEDGER_BOUND")
        self.attempts += 1
        target = PREFIX + "ledger/" + name
        boundary = "mfdata-tagging-" + pilot.sha(raw)[:32]
        metadata = pilot.canonical({"name": target, "temporaryHold": True})
        body = (
            ("--" + boundary + "\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n").encode()
            + metadata
            + ("\r\n--" + boundary + "\r\nContent-Type: application/json\r\n\r\n").encode()
            + raw
            + ("\r\n--" + boundary + "--\r\n").encode()
        )
        with self.http.post(
            "https://storage.googleapis.com/upload/storage/v1/b/" + BUCKET + "/o",
            params={"uploadType": "multipart", "ifGenerationMatch": "0"},
            data=body,
            headers={"Authorization": "Bearer " + self.access.token,
                     "Content-Type": "multipart/related; boundary=" + boundary},
            timeout=(5, 15), allow_redirects=False, stream=True,
        ) as response:
            if response.status_code not in (200, 201):
                fail("TAGGING_LEDGER_UNCONFIRMED")
            returned = response.raw.read(16385, decode_content=True)
        if len(returned) > 16384:
            fail("TAGGING_LEDGER_UNCONFIRMED")
        meta = pilot.decode_unique(returned)
        if (
            type(meta) is not dict or meta.get("bucket") != BUCKET
            or meta.get("name") != target or meta.get("size") != str(len(raw))
            or meta.get("temporaryHold") is not True
            or type(meta.get("generation")) is not str
            or not re.fullmatch(r"[1-9][0-9]*", meta["generation"])
        ):
            fail("TAGGING_LEDGER_UNCONFIRMED")


def bootstrap(generation, size, digest, environment, *, clock=time.monotonic):
    """One process wall covers attached auth, exact-generation binding, and paid calls."""
    try:
        preauth(generation, size, digest, environment)
    except (ValueError, KeyError, TypeError):
        return {"state": "TAGGING_PREFLIGHT_REJECTED"}
    from mfdataindia.enrichment import factsheet_vertex_dev as dev

    context = {"stage": "bootstrap"}
    try:
        with dev.process_wall(1500, context):
            access = runner.attached_access()
            if access.email != IDENTITY:
                fail("TAGGING_IDENTITY_INVALID")
            with session() as http:
                raw = read_binding(access, http, generation, size, digest)
                binding = validate_binding(raw, digest, environment, datetime.now(timezone.utc))
                private = binding["private_input"]
                bundle_raw = read_held(access, http, PRIVATE_INPUT_NAME,
                                       private["generation"], private["size"], private["sha256"])
                cases = pilot.private_cases(bundle_raw)
                if binding["request_hashes"] != [
                    [case["count_sha256"], case["generate_sha256"]] for case in cases
                ]:
                    fail("TAGGING_REQUEST_BINDING_INVALID")
                result = pilot.execute_once(Vertex(access, http), Ledger(access, http), clock, cases)
        return result
    except BaseException:
        return {"state": "TAGGING_STOP_INSPECT_ONLY"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binding-generation", required=True)
    parser.add_argument("--binding-size", required=True, type=int)
    parser.add_argument("--approved-binding-sha256", required=True)
    args = parser.parse_args(argv)
    receipt = bootstrap(
        args.binding_generation, args.binding_size, args.approved_binding_sha256, dict(os.environ)
    )
    print(json.dumps(receipt, sort_keys=True))
    return 0 if receipt["state"] == "PRIVATE_CANDIDATES_RETAINED" else 1


if __name__ == "__main__":
    sys.exit(main())
