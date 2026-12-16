"""Closed, one-attempt targeted setup. No RunJob, delete, update or model API."""

import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import time
from urllib.parse import quote
import zlib

import inspect_vertex_targeted_dev as i

ACTIONS = {
    "read-bucket",
    "read-binding",
    "reconcile-input",
    "reconcile-job",
    "create-input",
    "create-job",
    "create-binding",
}
WRITES = {"create-input", "create-job", "create-binding"}
# Closed observed provider shape: original request plus exactly the GEN2 task field.
REQUEST_TEMPLATE_SHA256 = "b0fa8de546ee7d7f32fe999911d11a587a6fffd831f0228449fedc9d5581fc7e"
OBSERVED_GEN2_TEMPLATE_SHA256 = "967685db9bf1945682b4f2b386b9da851e373d3a1f7b122dfe7be482d36912e8"
API = "https://api.github.com/repos/trillionlane/tlws-mfindia/actions/artifacts"
JOB_URL = "https://run.googleapis.com/v2/" + i.JOB
BUCKET_URL = "https://storage.googleapis.com/storage/v1/b/" + i.BUCKET
UPLOAD = (
    "https://storage.googleapis.com/upload/storage/v1/b/"
    + i.BUCKET
    + "/o?uploadType=multipart&ifGenerationMatch=0"
)


def need(ok, reason):
    if not ok:
        raise i.Stop(reason)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def store(root, name, value):
    raw = i.canonical(value)
    with (root / name).open("xb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    fd = os.open(root, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return digest(raw)


def validate(raw, approved, env):
    need(type(raw) is bytes and len(raw) <= 49152, "RECIPE_BOUND")
    need(
        re.fullmatch(i.SHA, approved or "")
        and digest(raw) == approved == env.get("SETUP_APPROVED_HASH"),
        "APPROVAL_UNBOUND",
    )
    r = json.loads(raw, object_pairs_hook=i.unique)
    need(
        set(r)
        == {
            "format",
            "action",
            "manifest",
            "object_name",
            "payload_zlib_b64",
            "job_template",
            "not_before",
            "not_after",
        },
        "RECIPE_SHAPE",
    )
    need(r["format"] == "vertex-targeted-setup-v1" and r["action"] in ACTIONS, "ACTION_FORBIDDEN")
    m, prefix = i.contract(
        i.canonical(r["manifest"]), digest(i.canonical(r["manifest"])), r["manifest"]["phase"]
    )
    need(
        env.get("GITHUB_ACTIONS") == "true"
        and env.get("GITHUB_REPOSITORY") == "trillionlane/tlws-mfindia"
        and env.get("GITHUB_REPOSITORY_ID") == "1403671867"
        and env.get("GITHUB_REF") == "refs/heads/main"
        and env.get("GITHUB_RUN_ATTEMPT") == "1",
        "CONTEXT",
    )
    need(
        env.get("GITHUB_WORKFLOW_REF")
        == "trillionlane/tlws-mfindia/.github/workflows/capture-fl03-baseline-wif-dev.yml@refs/heads/main"
        and re.fullmatch(r"[1-9][0-9]*", env.get("GITHUB_RUN_ID", "")),
        "CONTEXT",
    )
    need(
        env.get("GITHUB_SHA") == m["observer_source_commit"]
        and env.get("EXPECTED_WIF_PROVIDER") == m["observer_provider"]
        and env.get("EXPECTED_PROJECT") == i.PROJECT
        and env.get("EXPECTED_WIF_ACCOUNT")
        == "tlws-mf-data-deploy-dev@trillionlane-dev.iam.gserviceaccount.com",
        "CONTEXT",
    )
    start, end = (
        datetime.strptime(r[k], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        for k in ("not_before", "not_after")
    )
    need(
        0 < (end - start).total_seconds() <= 3600 and start <= datetime.now(timezone.utc) < end,
        "WINDOW",
    )
    need((r["job_template"] is not None) == (r["action"] == "create-job"), "ACTION_SHAPE")
    object_action = r["action"] in {"create-input", "reconcile-input", "create-binding"}
    need(
        (r["object_name"] is not None) == object_action
        and (r["payload_zlib_b64"] is not None)
        == (r["action"] in {"create-input", "create-binding"}),
        "ACTION_SHAPE",
    )
    if r["action"] in {"create-input", "reconcile-input"}:
        need(r["object_name"] in {x["name"] for x in m["objects"]}, "OBJECT_SCOPE")
    if r["action"] == "create-binding":
        need(r["object_name"] == m["binding_object"]["name"], "OBJECT_SCOPE")
        need(
            m["job_uid"] and m["job_etag"] and m["image"] and m["job_template_sha256"],
            "JOB_RECEIPT_UNBOUND",
        )
    if r["action"] == "create-job":
        validate_template(r["job_template"], m, prefix)
    if r["action"] in {"create-input", "create-binding"}:
        payload(r, m)
    return r, m, prefix


def payload(r, m):
    row = next(x for x in [*m["objects"], m["binding_object"]] if x["name"] == r["object_name"])
    need(type(r["payload_zlib_b64"]) is str, "PAYLOAD")
    compressed = base64.b64decode(r["payload_zlib_b64"], validate=True)
    z = zlib.decompressobj()
    raw = z.decompress(compressed, 33554433)
    need(
        len(raw) <= 33554432 and z.eof and not z.unused_data and not z.unconsumed_tail,
        "PAYLOAD_BOUND",
    )
    need(row["generation"] is None, "CREATE_GENERATION_MUST_BE_UNASSIGNED")
    need(len(raw) == row["size"] and digest(raw) == row["sha256"], "PAYLOAD_HASH")
    return raw, row


def validate_template(template, m, prefix, *, readback=False):
    need(
        isinstance(template, dict) and set(template) == {"taskCount", "parallelism", "template"},
        "JOB_SCOPE",
    )
    t = template["template"]
    fields = {"serviceAccount", "maxRetries", "timeout", "containers", "volumes"}
    gen2 = readback and "executionEnvironment" in t
    need(set(t) == fields | ({"executionEnvironment"} if gen2 else set()), "JOB_SCOPE")
    actual_pin = digest(i.canonical(template))
    if gen2:
        need(
            t["executionEnvironment"] == "EXECUTION_ENVIRONMENT_GEN2"
            and actual_pin == OBSERVED_GEN2_TEMPLATE_SHA256,
            "JOB_SCOPE",
        )
    need(
        template["taskCount"] == template["parallelism"] == 1
        and type(template["taskCount"]) is int
        and type(template["parallelism"]) is int
        and t["maxRetries"] == 0
        and type(t["maxRetries"]) is int
        and t["timeout"] == "1500s"
        and t["serviceAccount"] == i.SA,
        "JOB_SCOPE",
    )
    need(
        t["volumes"]
        == [
            {
                "name": "targeted-runtime-binding",
                "gcs": {
                    "bucket": i.BUCKET,
                    "readOnly": True,
                    "mountOptions": ["only-dir=" + prefix + "binding"],
                },
            }
        ],
        "JOB_SCOPE",
    )
    need(len(t["containers"]) == 1, "JOB_SCOPE")
    c = t["containers"][0]
    need(set(c) == {"image", "command", "args", "env", "volumeMounts", "resources"}, "JOB_SCOPE")
    need(
        m["image"] is not None
        and c["image"] == "asia-south1-docker.pkg.dev/" + i.REPO + "@sha256:" + m["image"]["index"],
        "IMAGE_SCOPE",
    )
    need(
        c["command"] == ["python", "-m", "mfdataindia.enrichment.factsheet_targeted_worker"]
        and c["args"] == ["--help"],
        "JOB_ARMED",
    )
    need(
        c["env"]
        == [
            {"name": "DEPLOYMENT_GIT_SHA", "value": m["source_commit"]},
            {"name": "MFDATA_VERTEX_IMAGE", "value": c["image"]},
        ],
        "JOB_SCOPE",
    )
    need(
        c["volumeMounts"] == [{"name": "targeted-runtime-binding", "mountPath": "/private"}]
        and c["resources"] == {"limits": {"cpu": "1", "memory": "1Gi"}},
        "JOB_SCOPE",
    )
    need(
        actual_pin == m["job_template_sha256"]
        or (gen2 and m["job_template_sha256"] == REQUEST_TEMPLATE_SHA256
            and actual_pin == OBSERVED_GEN2_TEMPLATE_SHA256),
        "JOB_PIN",
    )


def github(session, env, url):
    need(
        re.fullmatch(
            re.escape(API)
            + r"(?:\?name=vertex-setup-intent-[0-9a-f]{64}&per_page=100|/[1-9][0-9]*)",
            url,
        ),
        "GITHUB_SCOPE",
    )
    with session.get(
        url,
        headers={
            "Authorization": "Bearer " + env.get("GH_TOKEN", ""),
            "Accept": "application/vnd.github+json",
        },
        timeout=(5, 20),
        allow_redirects=False,
        stream=True,
    ) as response:
        need(response.status_code == 200, "DURABLE_HISTORY_UNAVAILABLE")
        data = response.raw.read(1048577, decode_content=True)
        need(len(data) <= 1048576, "DURABLE_HISTORY_INCOMPLETE")
        need('rel="next"' not in response.headers.get("Link", ""), "DURABLE_HISTORY_INCOMPLETE")
        return json.loads(data, object_pairs_hook=i.unique)


def prepare(root, raw, approved, env, session):
    r, m, _ = validate(raw, approved, env)
    root.mkdir(mode=0o700, parents=False, exist_ok=False)
    name = "vertex-setup-intent-" + approved
    listing = github(session, env, API + "?name=" + name + "&per_page=100")
    need(
        type(listing.get("total_count")) is int
        and listing["total_count"] == len(listing.get("artifacts", [])) <= 100,
        "DURABLE_HISTORY_INCOMPLETE",
    )
    need(all(x.get("name") == name for x in listing["artifacts"]), "DURABLE_HISTORY_INCOMPLETE")
    need(not listing["artifacts"], "PRIOR_ATTEMPT_INSPECT_ONLY")
    intent = {
        "format": "vertex-setup-intent-v1",
        "recipe_sha256": approved,
        "action": r["action"],
        "run_id": env["GITHUB_RUN_ID"],
        "source": env["GITHUB_SHA"],
        "artifact_name": name,
    }
    store(root, "INTENT.json", intent)
    return intent


class Cloud:
    def __init__(self, auth, session, m, clock=time.monotonic):
        self.auth, self.session, self.clock = auth, session, clock
        self.started = clock()
        self.total = 0
        self.mutated = False
        self.calls = 0
        self.gets = {
            JOB_URL,
            BUCKET_URL
            + "?fields=name,versioning,hierarchicalNamespace,retentionPolicy,defaultEventBasedHold",
        }
        for row in [*m["objects"], m["binding_object"]]:
            self.gets.add(metadata_url(row))
        self.posts = {
            UPLOAD,
            "https://run.googleapis.com/v2/projects/trillionlane-dev/locations/asia-south1/jobs?jobId=tlws-mf-amc-reader-targeted-dev-a",
        }

    def exact_generation(self, row, generation):
        need(re.fullmatch(r"[1-9][0-9]*", generation), "OBJECT_DRIFT")
        url = metadata_url({**row, "generation": generation})
        self.gets.add(url)
        return url

    def request(self, method, url, body=None, content_type="application/json"):
        # Every caller below constructs fixed paths; no public URL argument exists.
        need(
            (method == "POST" and url in self.posts)
            or (
                method == "GET"
                and (
                    url in self.gets
                    or re.fullmatch(
                        r"https://run.googleapis.com/v2/projects/trillionlane-dev/locations/asia-south1/operations/[A-Za-z0-9_-]+",
                        url,
                    )
                )
            ),
            "URL_FORBIDDEN",
        )
        need(self.calls < 24 and self.clock() - self.started < 180, "TRANSPORT_BOUND")
        self.calls += 1
        token = self.auth.command("auth", "print-access-token")
        with self.session.request(
            method,
            url,
            data=body,
            headers={"Authorization": "Bearer " + token, "Content-Type": content_type},
            timeout=(5, 20),
            allow_redirects=False,
            stream=True,
        ) as response:
            if method == "GET" and response.status_code == 404:
                return {"$absent": True}
            need(response.status_code != 403, "ACCESS_UNKNOWN")
            need(response.status_code in {200, 201}, "HTTP_STOP")
            b = bytearray()
            for block in response.iter_content(16384):
                b.extend(block)
                self.total += len(block)
                need(
                    len(b) <= 1048576
                    and self.total <= 4194304
                    and self.clock() - self.started < 180,
                    "TRANSPORT_BOUND",
                )
            return json.loads(bytes(b), object_pairs_hook=i.unique)


def metadata_url(row):
    url = BUCKET_URL + "/o/" + quote(row["name"], safe="")
    return url + ("?generation=" + row["generation"] if row["generation"] else "")


def object_receipt(obj, row, held=False):
    need(
        obj.get("bucket") == i.BUCKET
        and obj.get("name") == row["name"]
        and re.fullmatch(r"[1-9][0-9]*", obj.get("generation", "")),
        "OBJECT_DRIFT",
    )
    need(
        re.fullmatch(r"[1-9][0-9]*", obj.get("size", ""))
        and re.fullmatch(r"[A-Za-z0-9+/]{6}==", obj.get("crc32c", "")),
        "OBJECT_DRIFT",
    )
    for key in ("generation", "size", "crc32c"):
        if row[key] is not None:
            need(obj.get(key) == (str(row[key]) if key == "size" else row[key]), "OBJECT_DRIFT")
    if held:
        need(
            obj.get("temporaryHold") is True
            and re.fullmatch(r"[1-9][0-9]*", obj.get("metageneration", "")),
            "PROTECTION_UNCONFIRMED",
        )
    return {
        k: obj.get(k)
        for k in (
            "bucket",
            "name",
            "generation",
            "metageneration",
            "size",
            "crc32c",
            "temporaryHold",
        )
    }


def perform(r, m, prefix, cloud, root):
    action = r["action"]
    if action == "read-bucket":
        obj = cloud.request(
            "GET",
            BUCKET_URL
            + "?fields=name,versioning,hierarchicalNamespace,retentionPolicy,defaultEventBasedHold",
        )
        need(
            obj.get("name") == i.BUCKET
            and obj.get("versioning", {}).get("enabled", False) is False
            and obj.get("hierarchicalNamespace", {}).get("enabled", False) is False
            and not obj.get("retentionPolicy")
            and not obj.get("defaultEventBasedHold", False),
            "BUCKET_MODE_UNSUPPORTED",
        )
        return {
            "state": "BUCKET_MODE_COMPATIBLE",
            "versioning": False,
            "hierarchicalNamespace": False,
        }
    if action in {"read-binding", "reconcile-input"}:
        row = (
            m["binding_object"]
            if action == "read-binding"
            else next(x for x in m["objects"] if x["name"] == r["object_name"])
        )
        obj = cloud.request("GET", metadata_url(row))
        if obj.get("$absent"):
            return {"state": "NOT_FOUND_READ_ONLY_NO_REPOST"}
        value = object_receipt(obj, row, action == "read-binding")
        if row["generation"] is None:
            exact = {**row, "generation": value["generation"]}
            need(
                object_receipt(
                    cloud.request("GET", cloud.exact_generation(row, exact["generation"])),
                    exact,
                    action == "read-binding",
                )
                == value,
                "OBJECT_DRIFT",
            )
        return {
            "state": "OBSERVED_METADATA_ONLY",
            "object": value,
            "sha256_basis": "APPROVED_SOURCE_MANIFEST_NOT_CONTENT_READ",
        }
    if action == "reconcile-job":
        return job_readback(cloud, m, prefix, root)
    if action in {"create-input", "create-binding"}:
        data, row = payload(r, m)
        metadata = {"name": row["name"]}
        if action == "create-binding":
            perform({**r, "action": "read-bucket"}, m, prefix, cloud, root)
            observed = job_readback(cloud, m, prefix, root)
            need(
                observed.get("uid") == m["job_uid"] and observed.get("etag") == m["job_etag"],
                "JOB_READBACK",
            )
            metadata["temporaryHold"] = True
        if row["crc32c"] is not None:
            metadata["crc32c"] = row["crc32c"]
        boundary = "vertex-" + digest(data)[:32]
        body = (
            ("--" + boundary + "\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n").encode()
            + i.canonical(metadata)
            + ("\r\n--" + boundary + "\r\nContent-Type: application/json\r\n\r\n").encode()
            + data
            + ("\r\n--" + boundary + "--\r\n").encode()
        )
        store(
            root,
            "SUBMISSION_STARTED.json",
            {
                "action": action,
                "request_sha256": digest(body),
                "recipe_action": "CREATE_ONLY_NO_RETRY",
            },
        )
        cloud.mutated = True
        obj = cloud.request("POST", UPLOAD, body, "multipart/related; boundary=" + boundary)
        receipt = object_receipt(obj, row, action == "create-binding")
        store(root, "CREATE_RESPONSE.json", receipt)
        exact = {**row, "generation": receipt["generation"]}
        read = object_receipt(
            cloud.request("GET", cloud.exact_generation(row, exact["generation"])),
            exact,
            action == "create-binding",
        )
        need(read == receipt, "OBJECT_DRIFT")
        return {
            "state": "CREATED_READBACK_CONFIRMED",
            "object": read,
            "sha256": row["sha256"],
            "sha256_basis": "UPLOADED_APPROVED_BYTES_NOT_METADATA_HASH",
        }
    need(action == "create-job", "ACTION_FORBIDDEN")
    validate_template(r["job_template"], m, prefix)
    body = i.canonical({"template": r["job_template"]})
    store(
        root,
        "SUBMISSION_STARTED.json",
        {"action": action, "request_sha256": digest(body), "recipe_action": "CREATE_ONLY_NO_RETRY"},
    )
    cloud.mutated = True
    obj = cloud.request(
        "POST",
        "https://run.googleapis.com/v2/projects/trillionlane-dev/locations/asia-south1/jobs?jobId=tlws-mf-amc-reader-targeted-dev-a",
        body,
    )
    name = obj.get("name", "")
    need(
        re.fullmatch(
            r"projects/trillionlane-dev/locations/asia-south1/operations/[A-Za-z0-9_-]+", name
        ),
        "OPERATION_UNKNOWN",
    )
    store(root, "CREATE_RESPONSE.json", {"operation": name})
    for attempt in range(20):
        store(
            root,
            f"OPERATION_{attempt:02}.json",
            {"operation": name, "done": obj.get("done") is True, "error_present": "error" in obj},
        )
        need(obj.get("name") == name, "OPERATION_UNKNOWN")
        if obj.get("done") is True:
            need("error" not in obj, "OPERATION_FAILED")
            result = job_readback(cloud, m, prefix, root)
            need(result["state"] == "UNARMED_JOB_OBSERVED", "JOB_READBACK")
            return result
        time.sleep(1)
        obj = cloud.request("GET", "https://run.googleapis.com/v2/" + name)
    raise i.Stop("OPERATION_TIMEOUT")


def record_job_observation(root, obj):
    need(type(obj) is dict, "JOB_DIAGNOSTIC_INVALID")
    absent = obj.get("$absent") is True
    observation = {"format": "targeted-job-observation-v1", "absent": absent}
    if not absent:
        fields = (
            "name",
            "uid",
            "etag",
            "generation",
            "observedGeneration",
            "reconciling",
            "executionCount",
        )
        observation["fields"] = {}
        for key in fields:
            if key not in obj:
                observation["fields"][key] = {"present": False}
                continue
            value = obj[key]
            need(
                type(value) in (str, int, bool) and (type(value) is not str or len(value) <= 256),
                "JOB_DIAGNOSTIC_INVALID",
            )
            if key == "name" and value != i.JOB:
                value = "UNEXPECTED_JOB_NAME"
            observation["fields"][key] = {
                "present": True,
                "type": type(value).__name__,
                "value": value,
            }
        terminal = obj.get("terminalCondition")
        observation["terminal"] = {
            "present": "terminalCondition" in obj,
            "type": type(terminal).__name__,
        }
        if type(terminal) is dict:
            for key in ("type", "state"):
                value = terminal.get(key)
                need(
                    value is None or (type(value) is str and len(value) <= 128),
                    "JOB_DIAGNOSTIC_INVALID",
                )
                observation["terminal"][key] = (
                    value
                    if value
                    in {
                        None,
                        "Ready",
                        "CONDITION_SUCCEEDED",
                        "CONDITION_FAILED",
                        "CONDITION_PENDING",
                        "CONDITION_RECONCILING",
                        "CONDITION_STATE_UNSPECIFIED",
                    }
                    else "UNRECOGNIZED"
                )
        template = obj.get("template")
        observation["template_sha256"] = (
            digest(i.canonical(template)) if type(template) is dict else None
        )
        # Fixed schema paths only: never copy arbitrary provider keys or values.
        paths = (
            "template",
            "template.template",
            "template.taskCount",
            "template.parallelism",
            "template.template.serviceAccount",
            "template.template.maxRetries",
            "template.template.timeout",
            "template.template.containers",
            "template.template.volumes",
        )
        shape = {}
        for path in paths:
            value = obj
            present = True
            for key in path.split("."):
                if type(value) is not dict or key not in value:
                    present = False
                    break
                value = value[key]
            shape[path] = {"present": present, "type": type(value).__name__ if present else None}
        observation["shape"] = shape
        task = template.get("template") if type(template) is dict else None
        containers = task.get("containers", []) if type(task) is dict else []
        need(type(containers) is list and len(containers) <= 8, "JOB_DIAGNOSTIC_INVALID")
        names = []
        container_shapes = []
        for container in containers:
            need(type(container) is dict, "JOB_DIAGNOSTIC_INVALID")
            container_shapes.append(
                {
                    key: {
                        "present": key in container,
                        "type": type(container[key]).__name__ if key in container else None,
                    }
                    for key in ("image", "command", "args", "env", "volumeMounts", "resources")
                }
            )
            env = container.get("env", [])
            need(type(env) is list and len(env) <= 128, "JOB_DIAGNOSTIC_INVALID")
            group = []
            for entry in env:
                need(
                    type(entry) is dict
                    and type(entry.get("name")) is str
                    and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,127}", entry["name"]),
                    "JOB_DIAGNOSTIC_INVALID",
                )
                group.append(entry["name"])
            names.append(group)
        observation["environment_names"] = names
        observation["container_shapes"] = container_shapes
    need(len(i.canonical(observation)) <= 16384, "JOB_DIAGNOSTIC_BOUND")
    store(root, "JOB_OBSERVATION.json", observation)


def job_readback(cloud, m, prefix, root):
    obj = cloud.request("GET", JOB_URL)
    record_job_observation(root, obj)
    if obj.get("$absent"):
        return {"state": "NOT_FOUND_READ_ONLY_NO_REPOST"}
    need(
        obj.get("name") == i.JOB
        and obj.get("uid")
        and obj.get("etag")
        and not obj.get("reconciling"),
        "JOB_READBACK",
    )
    need(
        isinstance(obj.get("terminalCondition"), dict)
        and obj["terminalCondition"].get("type") == "Ready"
        and obj["terminalCondition"].get("state") == "CONDITION_SUCCEEDED",
        "JOB_READBACK",
    )
    validate_template(obj.get("template"), m, prefix, readback=True)
    return {
        "state": "UNARMED_JOB_OBSERVED",
        "job": i.JOB,
        "uid": obj["uid"],
        "etag": obj["etag"],
        "template_sha256": digest(i.canonical(obj["template"])),
    }


def execute(root, raw, approved, env, github_session, auth_factory, cloud_session):
    r, m, prefix = validate(raw, approved, env)
    intent = json.loads((root / "INTENT.json").read_bytes(), object_pairs_hook=i.unique)
    need(
        intent
        == {
            "format": "vertex-setup-intent-v1",
            "recipe_sha256": approved,
            "action": r["action"],
            "run_id": env["GITHUB_RUN_ID"],
            "source": env["GITHUB_SHA"],
            "artifact_name": "vertex-setup-intent-" + approved,
        },
        "INTENT_DRIFT",
    )
    aid = env.get("SETUP_INTENT_ARTIFACT_ID", "")
    adigest = env.get("SETUP_INTENT_ARTIFACT_DIGEST", "")
    need(
        re.fullmatch(r"[1-9][0-9]*", aid) and re.fullmatch(i.SHA, adigest),
        "DURABLE_INTENT_UNCONFIRMED",
    )
    art = github(github_session, env, API + "/" + aid)
    need(
        str(art.get("id")) == aid
        and str(art.get("workflow_run", {}).get("id")) == env["GITHUB_RUN_ID"]
        and art.get("name") == intent["artifact_name"]
        and art.get("digest") == "sha256:" + adigest
        and art.get("expired") is False,
        "DURABLE_INTENT_UNCONFIRMED",
    )
    store(
        root,
        "EXECUTION_STARTED.json",
        {"recipe_sha256": approved, "artifact_id": aid, "artifact_digest": adigest},
    )
    auth = auth_factory(env)
    cloud = Cloud(auth, cloud_session, m)
    result = {"state": "STOP", "submission_possible": False, "execution_allowed": False}
    try:
        result = perform(r, m, prefix, cloud, root)
        auth.revalidate()
        result["execution_allowed"] = False
    except BaseException as error:
        cause = (
            str(error)
            if isinstance(error, i.Stop)
            and str(error)
            in {
                "ACCESS_UNKNOWN",
                "HTTP_STOP",
                "TRANSPORT_BOUND",
                "OBJECT_DRIFT",
                "PROTECTION_UNCONFIRMED",
                "BUCKET_MODE_UNSUPPORTED",
                "JOB_READBACK",
                "JOB_SCOPE",
                "JOB_ARMED",
                "JOB_PIN",
                "IMAGE_SCOPE",
                "URL_FORBIDDEN",
                "OPERATION_FAILED",
                "OPERATION_TIMEOUT",
                "OPERATION_UNKNOWN",
            }
            else "UNCLASSIFIED_STOP"
        )
        result = {
            "cause": cause,
            "state": "SETUP_STOP_INSPECT_ONLY",
            "submission_possible": cloud.mutated,
            "execution_allowed": False,
            "next_action": "separately approved read-only reconcile action; never repeat original recipe",
        }
    store(root, "RECEIPT.json", result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["prepare", "execute"], required=True)
    parser.add_argument("--recipe", type=Path, required=True)
    parser.add_argument("--approved-recipe-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    a = parser.parse_args(argv)
    # Reject independent approval/input drift before constructing credentials.
    try:
        with a.recipe.open("rb") as source:
            raw = source.read(49153)
        validate(raw, a.approved_recipe_sha256, os.environ)
    except BaseException:
        print('{"state":"SETUP_STOP_NO_RETRY","execution_allowed":false}')
        return 1
    import requests

    session = requests.Session()
    session.trust_env = False
    session.mount("https://", requests.adapters.HTTPAdapter(max_retries=0))
    try:
        if a.mode == "prepare":
            prepare(a.output, raw, a.approved_recipe_sha256, os.environ, session)
            return 0
        from fl03_wif_baseline import Auth

        result = execute(
            a.output, raw, a.approved_recipe_sha256, os.environ, session, Auth, session
        )
        return 0 if result["state"] not in {"SETUP_STOP_INSPECT_ONLY", "STOP"} else 1
    except BaseException as error:
        cause = (
            str(error)
            if isinstance(error, i.Stop)
            and str(error)
            in {
                "DURABLE_HISTORY_UNAVAILABLE",
                "DURABLE_HISTORY_INCOMPLETE",
                "PRIOR_ATTEMPT_INSPECT_ONLY",
                "DURABLE_INTENT_UNCONFIRMED",
                "INTENT_DRIFT",
            }
            else "UNCLASSIFIED_STOP"
        )
        print(
            json.dumps(
                {
                    "state": "SETUP_STOP_NO_RETRY",
                    "execution_allowed": False,
                    "cause": cause,
                    "submission_possible": "UNKNOWN" if a.mode == "execute" else False,
                },
                sort_keys=True,
            )
        )
        return 1
    finally:
        session.close()


if __name__ == "__main__":
    raise SystemExit(main())
