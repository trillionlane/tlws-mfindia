"""Dormant one-use systemwide worker. No enrolled live profile or publication."""

import base64
import argparse
from datetime import datetime, timezone
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from urllib.parse import quote

import requests

from mfdataindia.enrichment import factsheet_vertex_dev as dev
from mfdataindia.enrichment import factsheet_vertex_run as runner
from mfdataindia.tagging import systemwide_runtime as runtime
from mfdataindia.tagging import run_authority as authority
from mfdataindia.tagging import approval_storage

# No env, CLI boolean, self-hash, old pilot profile or key can enroll this.
# Real integration/READY approval-channel enrollment requires separate exact review.
ENROLLED_PROFILE = None
HEX = r"[0-9a-f]{64}"


def _crc_table():
    result = []
    for value in range(256):
        for _ in range(8):
            value = (value >> 1) ^ (0x82F63B78 if value & 1 else 0)
        result.append(value)
    return tuple(result)


_CRC_TABLE = _crc_table()


def crc32c(raw):
    """GCS wire checksum: Castagnoli CRC, unsigned big-endian, base64."""
    crc = 0xFFFFFFFF
    for byte in raw:
        crc = _CRC_TABLE[(crc ^ byte) & 255] ^ (crc >> 8)
    return base64.b64encode((crc ^ 0xFFFFFFFF).to_bytes(4, "big")).decode()


def session():
    http = requests.Session()
    http.trust_env = False
    http.mount("https://", requests.adapters.HTTPAdapter(max_retries=0))
    return http


def preauth(generation, size, digest, env):
    p = ENROLLED_PROFILE
    runtime.require(type(p) is dict, "UNARMED")
    runtime.require(
        (
            authority.ENROLLED_APPROVAL_AUTHORITY is not None
            or approval_storage.ENROLLED_AUTHORITY_PROFILE is not None
        )
        and runtime.sha(Path(authority.__file__).read_bytes()) == p.get("authority_source_sha256"),
        "APPROVAL_UNARMED",
    )
    runtime.require(
        runtime.sha(Path(approval_storage.__file__).read_bytes())
        == p.get("approval_storage_source_sha256"),
        "APPROVAL_STORAGE_SOURCE",
    )
    runtime.require(
        type(generation) is str
        and re.fullmatch(r"[1-9][0-9]*", generation)
        and type(size) is int
        and 0 < size <= 32768
        and type(digest) is str
        and re.fullmatch(HEX, digest),
        "READY_PIN",
    )
    runtime.require(
        p["identity"] == runner.IDENTITY
        and env.get("CLOUD_RUN_JOB") == p["job"]
        and env.get("CLOUD_RUN_TASK_INDEX") == "0"
        and env.get("CLOUD_RUN_TASK_ATTEMPT") == "0"
        and env.get("CLOUD_RUN_TASK_COUNT") == "1",
        "TASK_SCOPE",
    )
    runtime.require(
        type(env.get("CLOUD_RUN_EXECUTION")) is str
        and re.fullmatch(re.escape(p["job"]) + r"-[a-z0-9]{5}", env["CLOUD_RUN_EXECUTION"])
        and env.get("DEPLOYMENT_GIT_SHA") == p["runtime_source_commit"]
        and env.get("MFDATA_VERTEX_IMAGE") == p["image"],
        "RUNTIME_SCOPE",
    )
    runtime.require(
        not any(
            re.search(r"DSN|PASSWORD|TOKEN|SECRET|CREDENTIAL", k, re.I) or k.startswith("CLOUDSDK_")
            for k in env
        ),
        "CREDENTIAL_ENV",
    )
    runtime.require(
        p["job"] not in {"tlws-mf-tags-pilot-dev-a", "tlws-mf-tags-pilot-dev-b"}
        and p["operation_id"].startswith("t8-")
        and p["prefix"].endswith("/" + p["operation_id"] + "/"),
        "OLD_OPERATION",
    )
    return p


class Cloud:
    def __init__(self, access, http, profile):
        runtime.require(
            profile is ENROLLED_PROFILE and access.email == profile["identity"], "IDENTITY"
        )
        self.access, self.http, self.profile = access, http, profile

    def headers(self):
        return {"Authorization": "Bearer " + self.access.token}

    def object_url(self, name):
        return (
            "https://storage.googleapis.com/storage/v1/b/"
            + self.profile["bucket"]
            + "/o/"
            + quote(name, safe="")
        )

    def read_held(self, suffix, generation, size, digest, cap, target):
        runtime.require(
            suffix in {"binding/runtime.json", "inputs/RUN_INPUTS.private.json"}
            and type(size) is int
            and 0 < size <= cap
            and re.fullmatch(r"[1-9][0-9]*", generation)
            and re.fullmatch(HEX, digest),
            "INPUT_PIN",
        )
        name = self.profile["prefix"] + suffix
        url = self.object_url(name)
        with self.http.get(
            url,
            params={"generation": generation},
            headers=self.headers(),
            timeout=(5, 15),
            allow_redirects=False,
            stream=True,
        ) as response:
            runtime.require(response.status_code == 200, "INPUT_METADATA_HTTP")
            raw = response.raw.read(16385, decode_content=True)
        runtime.require(len(raw) <= 16384, "INPUT_METADATA_BOUND")
        meta = runtime.decode(raw)
        runtime.require(
            type(meta) is dict
            and meta.get("bucket") == self.profile["bucket"]
            and meta.get("name") == name
            and meta.get("generation") == generation
            and meta.get("size") == str(size)
            and meta.get("temporaryHold") is True,
            "INPUT_METADATA",
        )
        import hashlib

        h, seen = hashlib.sha256(), 0
        with self.http.get(
            url,
            params={"alt": "media", "generation": generation},
            headers=self.headers(),
            timeout=(5, 15),
            allow_redirects=False,
            stream=True,
        ) as response:
            runtime.require(response.status_code == 200, "INPUT_MEDIA_HTTP")
            while True:
                chunk = response.raw.read(min(1048576, size - seen + 1), decode_content=True)
                if not chunk:
                    break
                seen += len(chunk)
                runtime.require(seen <= size, "INPUT_MEDIA_BOUND")
                h.update(chunk)
                target.write(chunk)
        runtime.require(seen == size and h.hexdigest() == digest, "INPUT_MEDIA_HASH")
        target.flush()
        os.fsync(target.fileno())
        target.seek(0)


class Ledger:
    def __init__(self, cloud, keys):
        self.cloud, self.allowed = cloud, runtime.ledger_names(keys)
        self.attempts, self.cap, self.used = 0, 5 * len(keys) + 5, set()

    def create(self, name, raw):
        cap = (
            33554432
            if name.startswith("disposition-")
            else (
                65536
                if name.endswith("result.private.json") or name == "summary.private.json"
                else 32768
            )
        )
        runtime.require(
            name in self.allowed
            and name not in self.used
            and type(raw) is bytes
            and 0 < len(raw) <= cap
            and self.attempts < self.cap,
            "LEDGER_BOUND",
        )
        self.used.add(name)
        self.attempts += 1  # Failed/uncertain submissions count and are never retried.
        target = self.cloud.profile["prefix"] + "ledger/" + name
        boundary = "mfdata-t8-" + runtime.sha(raw)[:32]
        meta = runtime.canonical({"name": target, "temporaryHold": True})
        body = (
            ("--" + boundary + "\r\nContent-Type: application/json\r\n\r\n").encode()
            + meta
            + ("\r\n--" + boundary + "\r\nContent-Type: application/json\r\n\r\n").encode()
            + raw
            + ("\r\n--" + boundary + "--\r\n").encode()
        )
        headers = dict(
            self.cloud.headers(), **{"Content-Type": "multipart/related; boundary=" + boundary}
        )
        with self.cloud.http.post(
            "https://storage.googleapis.com/upload/storage/v1/b/"
            + self.cloud.profile["bucket"]
            + "/o",
            params={"uploadType": "multipart", "ifGenerationMatch": "0"},
            data=body,
            headers=headers,
            timeout=(5, 15),
            allow_redirects=False,
            stream=True,
        ) as response:
            runtime.require(response.status_code in (200, 201), "LEDGER_HTTP_UNCERTAIN")
            returned = response.raw.read(16385, decode_content=True)
        runtime.require(len(returned) <= 16384, "LEDGER_METADATA_BOUND")
        value = runtime.decode(returned)
        runtime.require(
            type(value) is dict
            and value.get("bucket") == self.cloud.profile["bucket"]
            and value.get("name") == target
            and value.get("size") == str(len(raw))
            and value.get("temporaryHold") is True
            and value.get("crc32c") == crc32c(raw)
            and type(value.get("generation")) is str
            and re.fullmatch(r"[1-9][0-9]*", value["generation"]),
            "LEDGER_ACK_UNCERTAIN",
        )
        return {"name": name, "generation": value["generation"], "sha256": runtime.sha(raw)}


class Vertex:
    def __init__(self, cloud):
        self.cloud = cloud

    def call(self, method, raw):
        runtime.require(
            method in {"countTokens", "generateContent"}
            and type(raw) is bytes
            and 0 < len(raw) <= 65536,
            "METHOD",
        )
        with self.cloud.http.post(
            runtime.ENDPOINT + ":" + method,
            data=raw,
            headers=dict(self.cloud.headers(), **{"Content-Type": "application/json"}),
            timeout=(5, 30 if method == "countTokens" else 90),
            allow_redirects=False,
            stream=True,
        ) as response:
            status = response.status_code
            body = response.raw.read(runtime.MAX_RESPONSE + 1, decode_content=True)
        return status, body


def bootstrap(
    generation,
    size,
    digest,
    env,
    *,
    approval_generation=None,
    approval_size=None,
    approval_digest=None,
):
    context = {"stage": "preauth"}
    try:
        selected = approval_storage.selectors(approval_generation, approval_size, approval_digest)
        profile = preauth(generation, size, digest, env)
    except BaseException:
        return {"state": "PREFLIGHT_REJECTED", "publication_permitted": False}
    try:
        started = time.monotonic()
        with dev.process_wall(runtime.WALL, context):
            context["stage"] = "attached-auth"
            with session() as http:
                access = runner.attached_access(session=http)
                runtime.require(access.email == profile["identity"], "IDENTITY")
                cloud = Cloud(access, http, profile)
                approval_reader = None
                if authority.ENROLLED_APPROVAL_AUTHORITY is None:
                    approval_reader = approval_storage.ApprovalReader(
                        http,
                        access,
                        approval_storage.ENROLLED_AUTHORITY_PROFILE,
                        selected,
                        datetime.now(timezone.utc),
                    )
                with tempfile.TemporaryDirectory() as scratch:
                    context["stage"] = "binding-read"
                    with open(Path(scratch) / "binding", "w+b") as binding:
                        os.chmod(binding.name, 0o600)
                        cloud.read_held(
                            "binding/runtime.json", generation, size, digest, 32768, binding
                        )
                        ready = authority.approve(
                            binding.read(),
                            profile,
                            datetime.now(timezone.utc),
                            selected,
                            authority_adapter=approval_reader,
                        )
                    package = Path(__file__).resolve().parents[1]
                    runtime.require(
                        all(
                            runtime.sha((package / name).read_bytes()) == digest
                            for name, digest in ready["runtime_blobs"].items()
                        ),
                        "INSTALLED_RUNTIME_BLOBS",
                    )
                    pin = ready["input_pack"]
                    context["stage"] = "pack-read"
                    with open(Path(scratch) / "pack", "w+b") as pack:
                        os.chmod(pack.name, 0o600)
                        cloud.read_held(
                            "inputs/RUN_INPUTS.private.json",
                            pin["generation"],
                            pin["size"],
                            pin["sha256"],
                            runtime.MAX_PACK,
                            pack,
                        )
                        # Parse only after metadata + entire streamed size/SHA verification.
                        validated = runtime.validate_pack(
                            json.load(pack, object_pairs_hook=runtime.unique), ready
                        )
                    context["stage"] = "execute"
                    return runtime.execute(
                        ready,
                        validated,
                        Ledger(cloud, validated["eligible_keys"]),
                        Vertex(cloud),
                        time.monotonic,
                        lambda: datetime.now(timezone.utc),
                        process_started=started,
                        context=context,
                    )
    except BaseException:
        return {
            "state": "INCOMPLETE_INSPECT_ONLY",
            "stage": context["stage"],
            "publication_permitted": False,
        }


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--binding-generation", required=True)
    p.add_argument("--binding-size", required=True, type=int)
    p.add_argument("--approved-binding-sha256", required=True)
    p.add_argument("--approval-generation")
    p.add_argument("--approval-size", type=int)
    p.add_argument("--approved-approval-sha256")
    args = p.parse_args(argv)
    receipt = bootstrap(
        args.binding_generation,
        args.binding_size,
        args.approved_binding_sha256,
        dict(os.environ),
        approval_generation=args.approval_generation,
        approval_size=args.approval_size,
        approval_digest=args.approved_approval_sha256,
    )
    print(json.dumps(receipt, sort_keys=True))
    return 0 if receipt["state"] == "COMPLETE_PRIVATE_DISPOSITIONS" else 1


if __name__ == "__main__":
    sys.exit(main())
