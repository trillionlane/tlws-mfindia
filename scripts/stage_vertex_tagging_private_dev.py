"""One fixed private two-fund input upload via the reviewed DEV WIF identity."""

from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import quote

import requests

from scripts import operate_vertex_tagging_dev as tagging
from scripts import setup_vertex_tagging_dev as setup

BUCKET = tagging.BUCKET
NAME = tagging.PRIVATE_INPUT
SIZE = 13585
ENCODED_SIZE = 18116
DIGEST = tagging.PRIVATE_BUNDLE_SHA256
SECRET = "MFDATA_TAGGING_PILOT_BUNDLE_B64"
INTENT = "tagging-private-stage-intent-op-mfdata-tags-20261218a"
ARTIFACTS_URL = (
    "https://api.github.com/repos/trillionlane/tlws-mfindia/actions/artifacts"
    "?name=" + INTENT + "&per_page=100"
)
OBJECT_URL = "https://storage.googleapis.com/storage/v1/b/" + BUCKET + "/o/" + quote(NAME, safe="")
UPLOAD_URL = "https://storage.googleapis.com/upload/storage/v1/b/" + BUCKET + "/o"


def fail(reason):
    raise ValueError(reason)


def raw_bundle(env):
    encoded = env.get(SECRET)
    if type(encoded) is not str or len(encoded) != ENCODED_SIZE or not re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", encoded):
        fail("PRIVATE_SECRET_BOUND")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except ValueError:
        fail("PRIVATE_SECRET_BOUND")
    if len(raw) != SIZE or hashlib.sha256(raw).hexdigest() != DIGEST:
        fail("PRIVATE_BUNDLE_MISMATCH")
    return raw


def intent_value(env):
    return {
        "state": "PRIVATE_INPUT_STAGE_INTENT_NO_RETRY",
        "source": env["GITHUB_SHA"], "bucket": BUCKET, "name": NAME,
        "size": SIZE, "sha256": DIGEST,
    }


def check_no_prior(env, http=None):
    if datetime.now(timezone.utc) >= datetime(2027, 1, 1, tzinfo=timezone.utc):
        fail("PILOT_WINDOW_CLOSED")
    token = env.get("GH_TOKEN")
    if type(token) is not str or not token:
        fail("STAGE_HISTORY_UNAVAILABLE")
    client = http or requests.Session()
    with client.get(
        ARTIFACTS_URL,
        headers={"Authorization": "Bearer " + token, "Accept": "application/vnd.github+json"},
        timeout=(5, 20), allow_redirects=False, stream=True,
    ) as response:
        if response.status_code != 200 or 'rel="next"' in response.headers.get("Link", ""):
            fail("STAGE_HISTORY_UNAVAILABLE")
        raw = response.raw.read(1048577, decode_content=True)
    if len(raw) > 1048576:
        fail("STAGE_HISTORY_UNAVAILABLE")
    value = json.loads(raw, object_pairs_hook=tagging.unique)
    if (
        type(value) is not dict or type(value.get("total_count")) is not int
        or type(value.get("artifacts")) is not list
        or value["total_count"] != len(value["artifacts"]) or value["total_count"] > 100
        or any(type(row) is not dict or row.get("name") != INTENT for row in value["artifacts"])
    ):
        fail("STAGE_HISTORY_UNAVAILABLE")
    if value["total_count"]:
        fail("PRIOR_STAGE_INTENT_INSPECT_ONLY")


def prepare(root, env, http=None):
    setup.preauth(env)
    raw_bundle(env)
    check_no_prior(env, http)
    setup.store(root, "STAGE_INTENT.json", intent_value(env))
    return {"state": "STAGE_INTENT_PREPARED"}


def body(raw):
    boundary = "mfdata-tagging-private-" + DIGEST[:24]
    payload = (
        ("--" + boundary + "\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n").encode()
        + tagging.canonical({"name": NAME, "temporaryHold": True})
        + ("\r\n--" + boundary + "\r\nContent-Type: application/json\r\n\r\n").encode()
        + raw + ("\r\n--" + boundary + "--\r\n").encode()
    )
    return boundary, payload


def request(http, access_token, method, url, *, params=None, payload=None, content_type="application/json"):
    if not (
        method == "GET" and url == OBJECT_URL and (
            params is None or
            type(params) is dict and
            type(params.get("generation")) is str and
            re.fullmatch(r"[1-9][0-9]*", params["generation"]) and
            (set(params) == {"generation"} or params == {"generation": params["generation"], "alt": "media"})
        ) or
        method == "POST" and url == UPLOAD_URL and params == {"uploadType": "multipart", "ifGenerationMatch": "0"}
    ):
        fail("STAGE_URL_FORBIDDEN")
    with http.request(
        method, url, params=params, data=payload,
        headers={"Authorization": "Bearer " + access_token, "Content-Type": content_type},
        timeout=(5, 20), allow_redirects=False, stream=True,
    ) as response:
        if method == "GET" and response.status_code == 404:
            return {"$absent": True}
        if response.status_code not in (200, 201):
            fail("GCS_HTTP_" + str(response.status_code))
        raw = response.raw.read(16386, decode_content=True)
    if len(raw) > 16385:
        fail("GCS_RESPONSE_BOUND")
    if params and params.get("alt") == "media":
        return raw
    return json.loads(raw, object_pairs_hook=tagging.unique)


def preflight(root, env, http=None, access_token=None):
    setup.preauth(env)
    client = http or requests.Session()
    client.trust_env = False
    client.mount("https://", requests.adapters.HTTPAdapter(max_retries=0))
    token = access_token or setup.token()
    try:
        try:
            observed = request(client, token, "GET", OBJECT_URL)
        except ValueError as exc:
            reason = str(exc)
            if not re.fullmatch(r"GCS_HTTP_[0-9]{3}", reason):
                reason = "GCS_RESPONSE_INCONCLUSIVE"
            setup.store(root, "PRIVATE_INPUT_PROBE.json", {
                "state": "GET_INCONCLUSIVE", "reason": reason, "name": NAME,
            })
            raise
        state = "ABSENT_GET_ALLOWED" if observed == {"$absent": True} else "OBJECT_PRESENT_INSPECT_ONLY"
        receipt = {"state": state, "name": NAME}
        setup.store(root, "PRIVATE_INPUT_PROBE.json", receipt)
        return receipt
    finally:
        if http is None:
            client.close()


def execute(root, env, http=None, access_token=None):
    setup.preauth(env)
    raw = raw_bundle(env)
    expected = tagging.canonical(intent_value(env))
    if (root / "STAGE_INTENT.json").read_bytes() != expected:
        fail("STAGE_INTENT_MISMATCH")
    artifact_id = env.get("STAGE_INTENT_ARTIFACT_ID", "")
    if not re.fullmatch(r"[1-9][0-9]*", artifact_id):
        fail("STAGE_INTENT_NOT_DURABLE")
    client = http or requests.Session()
    client.trust_env = False
    client.mount("https://", requests.adapters.HTTPAdapter(max_retries=0))
    token = access_token or setup.token()
    try:
        if request(client, token, "GET", OBJECT_URL) != {"$absent": True}:
            fail("PRIVATE_INPUT_ALREADY_PRESENT")
        setup.store(root, "STAGE_SUBMISSION_STARTED.json", {
            "state": "PRIVATE_CREATE_ONLY_UPLOAD_STARTED_NO_RETRY", "name": NAME,
            "size": SIZE, "sha256": DIGEST, "artifact_id": artifact_id,
        })
        boundary, payload = body(raw)
        created = request(
            client, token, "POST", UPLOAD_URL,
            params={"uploadType": "multipart", "ifGenerationMatch": "0"},
            payload=payload, content_type="multipart/related; boundary=" + boundary,
        )
        generation = created.get("generation") if type(created) is dict else None
        if (
            type(created) is not dict or created.get("bucket") != BUCKET or created.get("name") != NAME
            or created.get("size") != str(SIZE) or created.get("temporaryHold") is not True
            or type(generation) is not str or not re.fullmatch(r"[1-9][0-9]*", generation)
        ):
            fail("PRIVATE_CREATE_UNCONFIRMED")
        metadata = request(client, token, "GET", OBJECT_URL, params={"generation": generation})
        if (
            metadata.get("bucket") != BUCKET or metadata.get("name") != NAME
            or metadata.get("generation") != generation or metadata.get("size") != str(SIZE)
            or metadata.get("temporaryHold") is not True
        ):
            fail("PRIVATE_METADATA_DRIFT")
        media = request(client, token, "GET", OBJECT_URL, params={"generation": generation, "alt": "media"})
        if type(media) is not bytes or hashlib.sha256(media).hexdigest() != DIGEST:
            fail("PRIVATE_MEDIA_DRIFT")
        receipt = {
            "state": "PRIVATE_INPUT_HELD_READBACK_CONFIRMED", "bucket": BUCKET,
            "name": NAME, "generation": generation, "size": SIZE,
            "sha256": DIGEST, "temporaryHold": True,
        }
        setup.store(root, "STAGE_RECEIPT.json", receipt)
        return receipt
    finally:
        if http is None:
            client.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("preflight", "prepare", "execute"), required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if not args.output.is_dir() or args.output.is_symlink():
            fail("STAGE_OUTPUT_INVALID")
        result = (
            preflight(args.output, os.environ) if args.mode == "preflight"
            else prepare(args.output, os.environ) if args.mode == "prepare"
            else execute(args.output, os.environ)
        )
        print(result["state"])
        return 0 if result["state"] in {"ABSENT_GET_ALLOWED", "STAGE_INTENT_PREPARED", "PRIVATE_INPUT_HELD_READBACK_CONFIRMED"} else 1
    except BaseException:
        print("PRIVATE_STAGE_STOP_INSPECT_ONLY", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
