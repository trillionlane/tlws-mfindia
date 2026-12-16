"""Protected one-shot targeted launch and read-only reconciliation."""

import json
import re
import time
import os
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlsplit
from hashlib import sha256

import inspect_vertex_targeted_dev as inspector


def require(condition):
    if not condition:
        raise ValueError("TARGETED_RUNJOB_PREFLIGHT_REJECTED")


def approved(raw, pin):
    require(type(raw) is bytes and 0 < len(raw) <= 32768)
    require(isinstance(pin, str) and sha256(raw).hexdigest() == pin)
    return json.loads(raw, object_pairs_hook=inspector.unique)


def launch(binding_raw, binding_pin, ready_raw, ready_pin, *, authority, cloud, ledger):
    """Use a protected authority and an atomic Job-wide create-only ledger.

    Adapters must disable retries and redirects. A reservation is permanent,
    including on transport errors. A later execution lookup is read-only.
    """
    binding = approved(binding_raw, binding_pin)
    ready = approved(ready_raw, ready_pin)
    require(ready["format"] == "vertex-targeted-runjob-ready-v1")
    require(ready["binding_sha256"] == binding_pin)
    operation = binding["operation_id"]
    require(re.fullmatch(r"op-amcreader-targeted-20261216b", operation))
    require(binding["job"] == inspector.JOB.rsplit("/", 1)[1])
    require(binding["identity"] == inspector.SA)
    for field in ("job_uid", "job_etag", "image"):
        require(
            isinstance(binding[field], str) and binding[field] and binding[field] == ready[field]
        )
    require(ready["operation_id"] == operation and ready["job"] == inspector.JOB)
    authority.verify_protected_deploy(ready_pin)
    # This read must verify the live template, immutable binding, time window
    # and empty execution roster against the independently approved receipt.
    cloud.verify_ready(inspector.JOB, ready, binding)

    intent = {
        "job": inspector.JOB,
        "operation_id": operation,
        "etag": binding["job_etag"],
        "binding_sha256": binding_pin,
        "ready_sha256": ready_pin,
    }
    # The protected adapter must serialize this fixed Job across all operation IDs.
    # Return True only for a confirmed create, never for a recovered result.
    try:
        if ledger.reserve_once(inspector.JOB, intent) is not True:
            return "RESERVATION_UNCONFIRMED"
    except Exception:
        return "RESERVATION_UNCONFIRMED"
    try:
        result = cloud.run_once(
            inspector.JOB,
            {
                "etag": binding["job_etag"],
                "overrides": {
                    "containerOverrides": [
                        {
                            "args": [
                                "--binding-generation",
                                ready["binding_generation"],
                                "--binding-size",
                                ready["binding_size"],
                                "--approved-binding-sha256",
                                binding_pin,
                            ],
                        }
                    ],
                },
            },
        )
        execution = result["execution"]
        require(
            re.fullmatch(
                re.escape(inspector.JOB)
                + r"/executions/"
                + re.escape(binding["job"])
                + r"-[a-z0-9]{5}",
                execution,
            )
        )
        cloud.verify_execution(execution, result, intent)
        ledger.record_once(intent, execution)
    except Exception:
        return "INVOCATION_UNKNOWN_INSPECT_ONLY"
    return "EXECUTION_OBSERVED"


# These coordinates are fixed for the single calibration and never CLI arguments.
RUN = "https://run.googleapis.com/v2/"
JOB_URL = RUN + inspector.JOB
STORAGE = "https://storage.googleapis.com/storage/v1/b/" + inspector.BUCKET + "/o/"
LIST = STORAGE.removesuffix("/")
UPLOAD = "https://storage.googleapis.com/upload/storage/v1/b/" + inspector.BUCKET + "/o"
RESERVATION = (
    "amc-reader-vertex/targeted-v1/launch-reservations/" + inspector.JOB.rsplit("/", 1)[1] + ".json"
)
RECEIPT = RESERVATION.removesuffix(".json") + ".receipt.json"
WORKFLOW = (
    "trillionlane/tlws-mfindia/.github/workflows/operate-vertex-targeted-dev.yml@refs/heads/main"
)
ACCOUNT = "tlws-mf-data-deploy-dev@trillionlane-dev.iam.gserviceaccount.com"


def canonical(value):
    return inspector.canonical(value)


def execution_image(ready):
    """Only a protected raw OCI index→amd64→config/source pair, never arbitrary digest."""
    import base64

    proof = ready["image_chain"]
    require(set(proof) == {"index", "platform", "config"})
    raw = {k: base64.b64decode(v, validate=True) for k, v in proof.items()}
    require(all(0 < len(v) <= 16384 for v in raw.values()))
    doc = {k: json.loads(v, object_pairs_hook=inspector.unique) for k, v in raw.items()}
    image = ready["image"]
    require(
        image
        == "asia-south1-docker.pkg.dev/"
        + inspector.REPO
        + "@sha256:"
        + sha256(raw["index"]).hexdigest()
    )
    require(doc["index"].get("mediaType") == "application/vnd.oci.image.index.v1+json")
    children = [
        v
        for v in doc["index"]["manifests"]
        if v.get("platform", {}).get("os") == "linux"
        and v.get("platform", {}).get("architecture") == "amd64"
    ]
    require(len(children) == 1)
    child = children[0]
    require(
        child["mediaType"] == "application/vnd.oci.image.manifest.v1+json"
        and child["size"] == len(raw["platform"])
        and child["digest"] == "sha256:" + sha256(raw["platform"]).hexdigest()
    )
    require(doc["platform"].get("mediaType") == "application/vnd.oci.image.manifest.v1+json")
    config = doc["platform"]["config"]
    require(
        config["mediaType"] == "application/vnd.oci.image.config.v1+json"
        and config["size"] == len(raw["config"])
        and config["digest"] == "sha256:" + sha256(raw["config"]).hexdigest()
    )
    require(doc["config"].get("os") == "linux" and doc["config"].get("architecture") == "amd64")
    require(
        re.fullmatch(r"[0-9a-f]{40}", ready["runtime_source_commit"])
        and doc["config"]["config"]["Labels"]["org.opencontainers.image.revision"]
        == ready["runtime_source_commit"]
    )
    return image.split("@", 1)[0] + "@" + child["digest"]


def preauth(env):
    raw = env.get("TARGETED_RUNJOB_READY", "").encode()
    pin = env.get("APPROVED_TARGETED_RUNJOB_READY_SHA256")
    ready = approved(raw, pin)
    require(ready["format"] == "vertex-targeted-runjob-ready-v1")
    require(env.get("GITHUB_REPOSITORY") == "trillionlane/tlws-mfindia")
    require(env.get("GITHUB_REPOSITORY_ID") == "1403671867")
    require(env.get("GITHUB_WORKFLOW_REF") == WORKFLOW)
    require(env.get("GITHUB_EVENT_NAME") == "workflow_dispatch")
    require(env.get("GITHUB_REF") == "refs/heads/main")
    require(env.get("GITHUB_RUN_ATTEMPT") == "1")
    require(re.fullmatch(r"[1-9][0-9]*", env.get("GITHUB_RUN_ID", "")))
    require(re.fullmatch(r"[0-9a-f]{40}", env.get("GITHUB_SHA", "")))
    require(env["GITHUB_SHA"] == ready["source"] == env.get("TARGETED_CURRENT_MAIN"))
    require(env.get("EXPECTED_WIF_ACCOUNT") == ACCOUNT)
    require(env.get("EXPECTED_PROJECT") == inspector.PROJECT)
    require(
        bool(env.get("EXPECTED_WIF_PROVIDER")) and env["EXPECTED_WIF_PROVIDER"] == ready["provider"]
    )
    require(ready["job"] == inspector.JOB and ready["worker_sa"] == inspector.SA)
    require(ready["write_keys"] == [RESERVATION, RECEIPT] and ready["max_writes"] == 2)
    require(re.fullmatch(r"op-amcreader-targeted-20261216b", ready["operation_id"]))
    require(re.fullmatch(inspector.SHA, ready["binding_sha256"]))
    require(
        isinstance(ready["binding_generation"], str)
        and re.fullmatch(r"[1-9][0-9]*", ready["binding_generation"])
    )
    require(
        isinstance(ready["binding_size"], str)
        and re.fullmatch(r"[1-9][0-9]*", ready["binding_size"])
        and int(ready["binding_size"]) <= 32768
    )
    execution_image(ready)
    return ready, pin


class Google:
    def __init__(self, auth, session, ready, run_id):
        from datetime import datetime, timezone

        self.auth, self.session, self.ready, self.run_id = auth, session, ready, run_id
        self.calls = 0
        self.started = time.monotonic()
        self.now = lambda: datetime.now(timezone.utc)
        self.operation = None
        self.observation_count = 0
        self.binding_name = (
            "amc-reader-vertex/targeted-v1/" + ready["operation_id"] + "/binding/runtime.json"
        )

    def observe(self, stage, value=None, *, status=None):
        require(stage in {"HTTP", "RUN_RESPONSE", "OPERATION", "EXECUTION"})
        count = getattr(self, "observation_count", 0)
        require(count < 35)
        self.observation_count = count + 1
        row = {
            "format": "targeted-observation-v1",
            "stage": stage,
            "http_class": str(status // 100) + "xx"
            if type(status) is int and 100 <= status <= 599
            else "UNKNOWN",
            "dict_present": type(value) is dict,
        }
        if type(value) is dict:
            row["key_presence"] = {
                k: k in value
                for k in ("name", "uid", "job", "response", "metadata", "template", "error")
            }
            patterns = {
                "name": re.escape(inspector.JOB.split("/jobs/")[0])
                + r"/(?:operations/[A-Za-z0-9_-]+|jobs/"
                + re.escape(inspector.JOB.rsplit("/", 1)[1])
                + r"/executions/[a-z0-9-]+)",
                "uid": r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
                "job": r"(?:"
                + re.escape(inspector.JOB)
                + "|"
                + re.escape(inspector.JOB.rsplit("/", 1)[1])
                + ")",
            }
            for k, pattern in patterns.items():
                v = value.get(k)
                if isinstance(v, str) and len(v) <= 512 and re.fullmatch(pattern, v):
                    row[k] = v

            # Depth-one allowlist only: never retain arbitrary nested keys/values.
            def kind(item):
                return {
                    dict: "DICT",
                    list: "LIST",
                    str: "STRING",
                    int: "NUMBER",
                    float: "NUMBER",
                    bool: "BOOLEAN",
                    type(None): "NULL",
                }.get(type(item), "OTHER")

            execution_pattern = (
                re.escape(inspector.JOB)
                + "/executions/"
                + re.escape(inspector.JOB.rsplit("/", 1)[1])
                + r"-[a-z0-9]{5}"
            )
            row["nested"] = {}
            for key in ("response", "metadata"):
                nested = value.get(key)
                summary = {
                    "present": key in value,
                    "type": kind(nested) if key in value else "ABSENT",
                    "dict_present": type(nested) is dict,
                }
                if type(nested) is dict:
                    summary["fields"] = {
                        field: {
                            "present": field in nested,
                            "type": kind(nested.get(field)) if field in nested else "ABSENT",
                        }
                        for field in ("name", "uid", "job", "template", "error")
                    }
                    name, uid = nested.get("name"), nested.get("uid")
                    if (
                        type(name) is str
                        and len(name) <= 512
                        and re.fullmatch(execution_pattern, name)
                    ):
                        summary["execution"] = name
                    if type(uid) is str and len(uid) <= 128 and re.fullmatch(patterns["uid"], uid):
                        summary["execution_uid"] = uid
                row["nested"][key] = summary
            task = value.get("template")
            containers = task.get("containers") if type(task) is dict else None
            c = (
                containers[0]
                if type(containers) is list and len(containers) == 1 and type(containers[0]) is dict
                else {}
            )
            image = c.get("image")
            if isinstance(image, str) and re.fullmatch(
                r"asia-south1-docker\.pkg\.dev/trillionlane-dev/tlws-mf-data-dev/mfdataindia@sha256:[0-9a-f]{64}",
                image,
            ):
                row["observed_image"] = image
        for key in ("image", "runtime_source_commit"):
            v = self.ready.get(key)
            if isinstance(v, str) and (
                re.fullmatch(r"[0-9a-f]{40}", v)
                if key == "runtime_source_commit"
                else re.fullmatch(
                    r"asia-south1-docker\.pkg\.dev/trillionlane-dev/tlws-mf-data-dev/mfdataindia@sha256:[0-9a-f]{64}",
                    v,
                )
            ):
                row["expected_" + key] = v
        correlated = getattr(self, "operation", None)
        if isinstance(correlated, str) and re.fullmatch(
            re.escape(inspector.JOB.split("/jobs/")[0]) + r"/operations/[A-Za-z0-9_-]+", correlated
        ):
            row["correlated_operation"] = correlated
        row["operation_id"] = "op-amcreader-targeted-20261216b"
        raw = canonical(row)
        require(len(raw) <= 4096)
        root = Path("targeted-observations")
        root.mkdir(exist_ok=True)
        require(not root.is_symlink() and root.is_dir())
        path = root / (f"OBSERVATION_{count:02}.json")
        with path.open("xb") as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        fd = os.open(root, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def request(
        self, method, url, *, params=None, data=None, content="application/json", absent=False
    ):
        scope = re.escape(inspector.JOB.split("/jobs/")[0])
        read = (
            url in {JOB_URL, JOB_URL + "/executions", LIST}
            or any(
                url == STORAGE + quote(name, safe="")
                for name in (RESERVATION, RECEIPT, self.binding_name)
            )
            or re.fullmatch(re.escape(RUN) + scope + r"/operations/[A-Za-z0-9_-]+", url)
            or re.fullmatch(re.escape(JOB_URL) + r"/executions/[a-z0-9-]+", url)
        )
        require(
            (method == "GET" and read) or (method == "POST" and url in {UPLOAD, JOB_URL + ":run"})
        )
        require(self.calls < 35 and time.monotonic() - self.started < 180)
        self.calls += 1
        with self.session.request(
            method,
            url,
            params=params,
            data=data,
            headers={
                "Authorization": "Bearer " + self.auth.command("auth", "print-access-token"),
                "Content-Type": content,
            },
            allow_redirects=False,
            stream=True,
            timeout=(5, 15),
        ) as response:
            phase = (
                "RUN_RESPONSE"
                if url == JOB_URL + ":run"
                else "OPERATION"
                if re.fullmatch(re.escape(RUN) + scope + r"/operations/[A-Za-z0-9_-]+", url)
                else "EXECUTION"
                if re.fullmatch(re.escape(JOB_URL) + r"/executions/[a-z0-9-]+", url)
                else "HTTP"
            )
            self.observe(phase, status=response.status_code)
            if absent and response.status_code == 404:
                return None
            require(response.status_code in {200, 201})
            body = bytearray()
            for chunk in response.iter_content(16384):
                body.extend(chunk)
                require(len(body) <= 262144 and time.monotonic() - self.started < 180)
            return bytes(body)

    def json(self, method, url, **kwargs):
        raw = self.request(method, url, **kwargs)
        return None if raw is None else json.loads(raw, object_pairs_hook=inspector.unique)

    def object(self, name, generation=None, *, absent=False):
        require(name in {RESERVATION, RECEIPT, self.binding_name})
        url = STORAGE + quote(name, safe="")
        params = {"generation": generation} if generation is not None else {}
        meta = self.json("GET", url, params=params, absent=absent)
        if meta is None:
            return None
        require(meta["name"] == name and meta["bucket"] == inspector.BUCKET)
        observed = meta["generation"]
        require(re.fullmatch(r"[1-9][0-9]*", observed))
        require(generation is None or observed == generation)
        require(meta["temporaryHold"] is True)
        raw = self.request("GET", url, params={"generation": observed, "alt": "media"})
        require(str(len(raw)) == meta["size"])
        return meta, raw

    def create(self, name, value):
        require(name in {RESERVATION, RECEIPT})
        raw = canonical(value)
        metadata = canonical({"name": name, "temporaryHold": True})
        boundary = "vertex-" + sha256(raw).hexdigest()[:32]
        prefix = ("--" + boundary + "\r\nContent-Type: application/json\r\n\r\n").encode()
        body = (
            prefix + metadata + b"\r\n" + prefix + raw + ("\r\n--" + boundary + "--\r\n").encode()
        )
        meta = self.json(
            "POST",
            UPLOAD,
            params={"uploadType": "multipart", "ifGenerationMatch": "0"},
            data=body,
            content="multipart/related; boundary=" + boundary,
        )
        generation = meta["generation"]
        require(re.fullmatch(r"[1-9][0-9]*", generation))
        observed, stored = self.object(name, generation)
        require(stored == raw and observed["temporaryHold"] is True)
        return True

    def reserve_once(self, job, intent):
        require(job == inspector.JOB)
        self.intent = {**intent, "run_id": self.run_id}
        return self.create(RESERVATION, self.intent)

    def record_once(self, intent, execution):
        # The operation correlation is already retained before execution lookup.
        require(
            self.observation == execution and all(self.intent[k] == v for k, v in intent.items())
        )

    def verify_protected_deploy(self, pin):
        require(pin == sha256(canonical(self.ready)).hexdigest())
        self.auth.revalidate()

    def verify_ready(self, job, ready, binding):
        from datetime import datetime

        obj = self.json("GET", JOB_URL)
        require(job == inspector.JOB == obj["name"])
        require(obj["uid"] == binding["job_uid"] and obj["etag"] == binding["job_etag"])
        require(not obj.get("reconciling"))
        require(
            isinstance(obj.get("terminalCondition"), dict)
            and obj["terminalCondition"].get("type") == "Ready"
            and obj["terminalCondition"].get("state") == "CONDITION_SUCCEEDED"
        )
        require(sha256(canonical(obj["template"])).hexdigest() == ready["template_sha256"])
        task = obj["template"]["template"]
        (container,) = task["containers"]
        require(
            set(obj["template"]) == {"taskCount", "parallelism", "template"}
            and set(task)
            == {"serviceAccount", "maxRetries", "timeout", "containers", "executionEnvironment"}
            and task["executionEnvironment"] == "EXECUTION_ENVIRONMENT_GEN2"
            and set(container) == {"image", "command", "args", "env", "resources"}
            and container["command"]
            == ["python", "-m", "mfdataindia.enrichment.factsheet_targeted_worker"]
            and container["resources"] == {"limits": {"cpu": "1", "memory": "1Gi"}}
            and container["env"]
            == [
                {"name": "DEPLOYMENT_GIT_SHA", "value": binding["source_commit"]},
                {"name": "MFDATA_VERTEX_IMAGE", "value": binding["image"]},
            ]
        )
        require(container["image"] == binding["image"] and container["args"] == ["--help"])
        require(task["serviceAccount"] == inspector.SA and task.get("maxRetries") == 0)
        require(obj["template"].get("taskCount") == obj["template"].get("parallelism") == 1)
        require(task["timeout"] == str(binding["timeout_seconds"]) + "s")
        require(ready["runtime_source_commit"] == binding["source_commit"])
        execution_image(ready)
        require("volumes" not in task and "volumeMounts" not in container)
        start = datetime.fromisoformat(binding["start_window_start"])
        end = datetime.fromisoformat(binding["start_window_end"])
        require(start <= self.now() < end and 0 < (end - start).total_seconds() <= 3600)
        prefix = self.binding_name.removesuffix("binding/runtime.json")
        staged = self.json(
            "GET",
            LIST,
            params={
                "prefix": prefix,
                "maxResults": 20,
                "fields": "nextPageToken,items(name,generation,size,temporaryHold)",
            },
        )
        require(not staged.get("nextPageToken"))
        inputs = binding["inputs"]
        require(len(inputs) == len(inspector.INPUT_NAMES))
        require({row["filename"] for row in inputs} == set(inspector.INPUT_NAMES))
        expected = {
            prefix + "inputs/" + row["filename"]: (row["generation"], str(row["bytes"]))
            for row in inputs
        }
        expected[self.binding_name] = (ready["binding_generation"], ready["binding_size"])
        items = staged.get("items", [])
        require(len(items) == len(expected))
        require({row["name"]: (row["generation"], row["size"]) for row in items} == expected)
        require(
            all(
                row.get("temporaryHold") is True
                for row in items
                if row["name"] == self.binding_name
            )
        )
        roster = self.json("GET", JOB_URL + "/executions", params={"pageSize": 100})
        require(not roster.get("nextPageToken") and not roster.get("executions"))

    def run_once(self, job, request):
        require(job == inspector.JOB and self.operation is None)
        self.operation = "SUBMISSION_UNKNOWN"
        reply = self.json("POST", JOB_URL + ":run", data=canonical(request))
        self.observe("RUN_RESPONSE", reply)
        operation = reply["name"]
        require(
            re.fullmatch(
                re.escape(inspector.JOB.split("/jobs/")[0]) + r"/operations/[A-Za-z0-9_-]+",
                operation,
            )
        )
        self.operation = operation
        self.create(RECEIPT, {**self.intent, "operation": operation})
        return self.read_operation(operation)

    def read_operation(self, operation):
        require(
            re.fullmatch(
                re.escape(inspector.JOB.split("/jobs/")[0]) + r"/operations/[A-Za-z0-9_-]+",
                operation,
            )
        )
        confirmed = self.json("GET", RUN + operation)
        self.observe("OPERATION", confirmed)
        require(
            type(confirmed) is dict
            and confirmed.get("name") == operation
            and not confirmed.get("error")
        )
        for field in ("response", "metadata"):
            require(field not in confirmed or type(confirmed[field]) is dict)
        body = confirmed["response"] if "response" in confirmed else confirmed.get("metadata")
        require(type(body) is dict and "name" in body and "uid" in body)
        require(
            type(body["name"]) is str
            and len(body["name"]) <= 512
            and re.fullmatch(
                re.escape(inspector.JOB)
                + "/executions/"
                + re.escape(inspector.JOB.rsplit("/", 1)[1])
                + r"-[a-z0-9]{5}",
                body["name"],
            )
        )
        require(
            type(body["uid"]) is str
            and re.fullmatch(
                r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", body["uid"]
            )
        )
        return {"execution": body["name"], "uid": body["uid"]}

    def verify_execution(self, name, response, intent):
        require(
            re.fullmatch(
                re.escape(inspector.JOB)
                + "/executions/"
                + re.escape(inspector.JOB.rsplit("/", 1)[1])
                + r"-[a-z0-9]{5}",
                name,
            )
        )
        obj = self.json("GET", RUN + name)
        self.observe("EXECUTION", obj)
        require(obj["name"] == name and obj["uid"] == response["uid"] and bool(obj["uid"]))
        require(obj["job"] == inspector.JOB.rsplit("/", 1)[1] or obj["job"] == inspector.JOB)
        (c,) = obj["template"]["containers"]
        require(c["image"] in {self.ready["image"], execution_image(self.ready)})
        require(obj["template"]["serviceAccount"] == inspector.SA)
        require(
            c["args"]
            == [
                "--binding-generation",
                self.ready["binding_generation"],
                "--binding-size",
                self.ready["binding_size"],
                "--approved-binding-sha256",
                intent["binding_sha256"],
            ]
        )
        self.observation = name
        self.observation_uid = obj["uid"]

    def inspect(self, pin):
        saved = self.object(RESERVATION, absent=True)
        if saved is None:
            return "RESERVATION_NOT_OBSERVED_INSPECT_ONLY"
        intent = json.loads(saved[1], object_pairs_hook=inspector.unique)
        require(intent["ready_sha256"] == pin and intent["job"] == inspector.JOB)
        require(intent["operation_id"] == self.ready["operation_id"])
        recorded = self.object(RECEIPT, absent=True)
        if recorded is None:
            return "INVOCATION_UNKNOWN_INSPECT_ONLY"
        receipt = json.loads(recorded[1], object_pairs_hook=inspector.unique)
        require(all(receipt[k] == v for k, v in intent.items()))
        response = self.read_operation(receipt["operation"])
        self.verify_execution(response["execution"], response, intent)
        return "EXECUTION_OBSERVED"


def check_admission(ready, env):
    from release_admission import GitHubAPI, consume

    require(type(ready["main_verify_run"]) is int and ready["main_verify_run"] > 0)
    result = consume(
        GitHubAPI(env["GH_TOKEN"]),
        repository="trillionlane/tlws-mfindia",
        run_id=ready["main_verify_run"],
        run_attempt=1,
        candidate_sha=ready["source"],
    )
    require(
        result["verification_scope"]
        in {"MAIN_RELEASE_CANDIDATE_FULL", "MAIN_RELEASE_CANDIDATE_STANDARD"}
    )
    require(result["packet_sha256"] == ready["main_packet_sha256"])


def targeted_auth(env):
    import os
    from pathlib import Path
    import stat

    from fl03_wif_baseline import Auth

    class TargetedAuth(Auth):
        def binding(self):
            path = self.credential_file
            info = path.lstat()
            require(path.is_absolute() and not path.is_symlink() and stat.S_ISREG(info.st_mode))
            require(path.parent.resolve() == Path(env["GITHUB_WORKSPACE"]).resolve())
            require(
                info.st_uid == os.getuid() and not info.st_mode & 0o027 and info.st_size <= 16384
            )
            raw = path.read_bytes()
            doc = json.loads(raw, object_pairs_hook=inspector.unique)
            provider = env["EXPECTED_WIF_PROVIDER"]
            require(
                re.fullmatch(
                    r"projects/[0-9]+/locations/global/workloadIdentityPools/[A-Za-z0-9_-]+/providers/[A-Za-z0-9_-]+",
                    provider,
                )
            )
            require(
                doc.get("type") == "external_account"
                and doc.get("audience") == "//iam.googleapis.com/" + provider
                and doc.get("token_url") == "https://sts.googleapis.com/v1/token"
                and doc.get("subject_token_type") == "urn:ietf:params:oauth:token-type:jwt"
            )
            require(
                doc.get("service_account_impersonation_url")
                == "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/"
                + ACCOUNT
                + ":generateAccessToken"
            )
            source = doc["credential_source"]
            oidc = env["ACTIONS_ID_TOKEN_REQUEST_URL"]
            base_url, credential_url = urlsplit(oidc), urlsplit(source["url"])
            require(
                base_url.scheme == "https"
                and base_url.netloc
                and base_url[:3] == credential_url[:3]
                and not credential_url.fragment
            )
            require(set(parse_qsl(base_url.query)) <= set(parse_qsl(credential_url.query)))
            require(set(source) == {"url", "headers", "format"})
            require(
                source["headers"]
                == {"Authorization": "Bearer " + env["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]}
            )
            require(source["format"] == {"type": "json", "subject_token_field_name": "value"})
            return (info.st_ino, info.st_dev, info.st_ctime_ns, sha256(raw).digest())

    return TargetedAuth(env)


def main(argv=None):
    import argparse
    import os

    p = argparse.ArgumentParser()
    p.add_argument("action", choices=["validate", "launch", "inspect"])
    args = p.parse_args(argv)
    state = "PREFLIGHT_STOP_NO_RETRY"
    evidence = {}
    try:
        ready, pin = preauth(os.environ)
        require(canonical(ready) == os.environ["TARGETED_RUNJOB_READY"].encode())
        check_admission(ready, os.environ)
        if args.action == "validate":
            return 0
        import requests

        with requests.Session() as session:
            session.trust_env = False
            session.mount("https://", requests.adapters.HTTPAdapter(max_retries=0))
            google = Google(targeted_auth(os.environ), session, ready, os.environ["GITHUB_RUN_ID"])
            if args.action == "inspect":
                state = google.inspect(pin)
            else:
                meta, raw = google.object(google.binding_name, ready["binding_generation"])
                require(
                    meta["crc32c"] == ready["binding_crc32c"]
                    and meta["size"] == ready["binding_size"]
                )
                state = launch(
                    raw,
                    ready["binding_sha256"],
                    canonical(ready),
                    pin,
                    authority=google,
                    cloud=google,
                    ledger=google,
                )
            if state == "EXECUTION_OBSERVED":
                evidence = {
                    "execution": google.observation,
                    "execution_uid": google.observation_uid,
                }
    except Exception:
        if args.action == "inspect":
            state = "INVOCATION_UNKNOWN_INSPECT_ONLY"
    print(json.dumps({"state": state, **evidence}))
    return 0 if state == "EXECUTION_OBSERVED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
