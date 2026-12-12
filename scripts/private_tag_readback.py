"""One conditional private-smoke alignment and one tag API readback, never publication.

No live work on import. The only CLI is the separately protected WIF workflow.
Provider-free tests exercise the controller without credentials or network.
"""

from __future__ import annotations

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
import re
import time
from urllib.parse import quote

PARENT = "projects/trillionlane-dev/locations/asia-south1"
JOB = PARENT + "/jobs/tlws-mf-data-private-smoke-dev"
SERVICE = PARENT + "/services/tlws-mf-data-dev"
RUN = "https://run.googleapis.com/v2/"
RUNTIME = "tlws-mf-data-runtime-dev@trillionlane-dev.iam.gserviceaccount.com"
DEPLOYER = "tlws-mf-data-deploy-dev@trillionlane-dev.iam.gserviceaccount.com"
BASE_ARGS = ["/app/scripts/smoke_private_api.py"]
IMAGE = r"asia-south1-docker\.pkg\.dev/trillionlane-dev/tlws-mf-data-dev/mfdataindia@sha256:[0-9a-f]{64}"
IMAGE_PATH = "/template/template/containers/0/image"
JOB_FIELDS = set(
    "name uid generation labels annotations createTime updateTime creator lastModifier client clientVersion launchStage binaryAuthorization template observedGeneration terminalCondition conditions executionCount latestCreatedExecution reconciling satisfiesPzs etag".split()
)
OUTPUTS = set(
    "etag generation observedGeneration updateTime lastModifier terminalCondition conditions reconciling satisfiesPzs".split()
)
RUN_OUTPUTS = OUTPUTS | {"executionCount", "latestCreatedExecution"}


class Stop(ValueError):
    pass


def need(condition, reason):
    if not condition:
        raise Stop(reason)


def canonical(value):
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode()


def sha(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def unique(pairs):
    value = {}
    for key, item in pairs:
        need(key not in value, "DUPLICATE_JSON")
        value[key] = item
    return value


def fields(value, allowed):
    need(
        type(value) is dict and not set(value) - set(allowed.split()), "UNKNOWN_FIELDS"
    )


def etag(resource):
    value = resource.get("etag")
    need(
        type(value) is str and re.fullmatch(r'[A-Za-z0-9_+/=:."-]{1,256}', value),
        "ETAG_INVALID",
    )
    return value


def ready(resource):
    need(
        resource.get("reconciling") is False
        and resource.get("terminalCondition", {}).get("state") == "CONDITION_SUCCEEDED",
        "RESOURCE_NOT_READY",
    )


def integer(value, expected):
    return type(value) is int and value == expected


def job_task(job):
    need(type(job) is dict and set(job) <= JOB_FIELDS, "UNKNOWN_JOB_FIELDS")
    need(
        job.get("name") == JOB and type(job.get("uid")) is str and bool(job["uid"]),
        "JOB_IDENTITY",
    )
    etag(job)
    ready(job)
    need(
        type(job.get("generation")) is str
        and job["generation"].isdigit()
        and job["generation"] == job.get("observedGeneration"),
        "JOB_GENERATION",
    )
    need(
        type(job.get("executionCount")) is int and job["executionCount"] >= 0,
        "JOB_COUNTER",
    )
    execution = job["template"]
    fields(execution, "labels annotations parallelism taskCount template")
    need(
        integer(execution.get("taskCount"), 1)
        and integer(execution.get("parallelism", 1), 1),
        "JOB_TASKS",
    )
    task = execution["template"]
    fields(
        task,
        "containers volumes maxRetries timeout serviceAccount executionEnvironment encryptionKey vpcAccess nodeSelector gpuZonalRedundancyDisabled",
    )
    need(
        task.get("serviceAccount") == RUNTIME
        and integer(task.get("maxRetries"), 0)
        and task.get("timeout") == "120s",
        "JOB_RUNTIME_LIMITS",
    )
    containers = task.get("containers")
    need(type(containers) is list and len(containers) == 1, "JOB_CONTAINER")
    container = containers[0]
    fields(container, "name image command args env resources volumeMounts workingDir")
    need(
        container.get("command") == ["/app/.venv/bin/python"]
        and container.get("args") == BASE_ARGS,
        "JOB_COMMAND",
    )
    need(re.fullmatch(IMAGE, container.get("image", "")), "JOB_IMAGE")
    env = container.get("env", [])
    need(
        type(env) is list
        and len(env) <= 64
        and len({x["name"] for x in env}) == len(env),
        "JOB_ENV",
    )
    # The existing private smoke needs only its fixed internal origin/audience.
    # No writer/DB/SDK/secret-bearing environment is admitted by this workflow.
    need(
        {x["name"] for x in env}
        == {"MFDATAINDIA_PRIVATE_BASE_URL", "MFDATAINDIA_PRIVATE_AUDIENCE"},
        "JOB_ENV_SCOPE",
    )
    for item in env:
        fields(item, "name value")
        need(type(item.get("value")) is str, "JOB_ENV_VALUE")
    if "resources" in container:
        fields(container["resources"], "limits cpuIdle startupCpuBoost")
        fields(container["resources"].get("limits", {}), "cpu memory")
    for mount in container.get("volumeMounts", []):
        fields(mount, "name mountPath")
    for volume in task.get("volumes", []):
        fields(volume, "name cloudSqlInstance emptyDir nfs gcs")
        # Secret volumes have no role in this read-only smoke.
        for key, allowed in {
            "cloudSqlInstance": "instances",
            "emptyDir": "medium sizeLimit",
            "nfs": "server path readOnly",
            "gcs": "bucket readOnly mountOptions",
        }.items():
            if key in volume:
                fields(volume[key], allowed)
    if "vpcAccess" in task:
        fields(task["vpcAccess"], "connector egress networkInterfaces")
        for interface in task["vpcAccess"].get("networkInterfaces", []):
            fields(interface, "network subnetwork tags")
    if "nodeSelector" in task:
        fields(task["nodeSelector"], "accelerator")
    if "binaryAuthorization" in job:
        fields(job["binaryAuthorization"], "useDefault breakglassJustification")
        need(
            not job["binaryAuthorization"].get("breakglassJustification"),
            "JOB_BREAKGLASS",
        )
    return task, container


class Receipt:
    """Only safe caller-selected projections or whole-object hashes are persisted."""

    def __init__(self, path):
        self.path = Path(path)
        self.path.mkdir(mode=0o700)
        self.serial = 0

    def save(self, label, value):
        need(re.fullmatch("[A-Z_]+", label), "RECEIPT_LABEL")
        raw = canonical(value)
        need(len(raw) <= 16384, "RECEIPT_BOUND")
        with (self.path / (label + ".json")).open("xb") as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        fd = os.open(self.path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def observed(self, role, value):
        self.serial += 1
        self.save(
            "OBSERVATION_"
            + str(self.serial).translate(str.maketrans("0123456789", "ABCDEFGHIJ")),
            {"role": role, "sha256": sha(value), "bytes": len(canonical(value))},
        )


class Controller:
    def __init__(
        self, provider, receipt, snapshot, *, clock=time.monotonic, sleep=time.sleep
    ):
        need(
            type(snapshot) is str and re.fullmatch("[0-9a-f]{64}", snapshot),
            "SNAPSHOT_INVALID",
        )
        self.provider, self.receipt, self.snapshot = provider, receipt, snapshot
        self.clock, self.sleep, self.started = clock, sleep, clock()
        self.args = [*BASE_ARGS, "--require-tags", "--expected-tag-snapshot", snapshot]
        self.patch_attempted = self.run_attempted = False

    def window(self):
        need(self.clock() - self.started < 900, "TOTAL_DEADLINE")

    def read(self, url):
        self.window()
        value = self.provider.request("GET", url)
        need(type(value) is dict, "RESPONSE_OBJECT")
        self.receipt.observed("GET", value)
        return value

    def snapshot_state(self):
        self.provider.check_main()
        job = self.read(RUN + JOB)
        task, container = job_task(job)
        service = self.read(RUN + SERVICE)
        need(
            service.get("name") == SERVICE
            and service.get("ingress") == "INGRESS_TRAFFIC_INTERNAL_ONLY",
            "SERVICE_IDENTITY_INGRESS",
        )
        etag(service)
        ready(service)
        traffic = service.get("trafficStatuses", [])
        need(
            type(traffic) is list
            and len(traffic) == 1
            and integer(traffic[0].get("percent"), 100),
            "SERVICE_TRAFFIC",
        )
        revision_id = traffic[0].get("revision", "").rsplit("/", 1)[-1]
        need(
            re.fullmatch("tlws-mf-data-dev-[a-z0-9-]{1,100}", revision_id),
            "REVISION_IDENTITY",
        )
        revision = self.read(RUN + SERVICE + "/revisions/" + revision_id)
        need(
            revision.get("name") == SERVICE + "/revisions/" + revision_id
            and revision.get("uid"),
            "REVISION_IDENTITY",
        )
        ready(revision)
        need(len(revision.get("containers", [])) == 1, "REVISION_CONTAINER")
        image = revision["containers"][0]["image"]
        need(re.fullmatch(IMAGE, image), "SERVING_IMAGE")
        # Resolve source from immutable serving config, never from current main.
        provenance = self.provider.verify_serving_image(image)
        need(
            provenance["image"] == image
            and re.fullmatch(IMAGE, provenance["resolved_image"])
            and re.fullmatch("[0-9a-f]{40}", provenance["git_sha"]),
            "SERVING_PROVENANCE",
        )
        sa = self.read(
            "https://iam.googleapis.com/v1/projects/-/serviceAccounts/"
            + quote(RUNTIME, safe="")
        )
        need(
            sa.get("email") == RUNTIME
            and sa.get("projectId") == "trillionlane-dev"
            and sa.get("disabled") is False
            and sa.get("uniqueId"),
            "RUNTIME_IDENTITY",
        )
        policy = self.read(
            RUN + SERVICE + ":getIamPolicy?options.requestedPolicyVersion=3"
        )
        need(policy.get("version") == 3, "IAM_VERSION")
        etag(policy)
        need(
            not any(
                set(b.get("members", [])) & {"allUsers", "allAuthenticatedUsers"}
                for b in policy.get("bindings", [])
            ),
            "PUBLIC_IAM",
        )
        need(
            any(
                b.get("role") == "roles/run.invoker"
                and "condition" not in b
                and "serviceAccount:" + RUNTIME in b.get("members", [])
                for b in policy.get("bindings", [])
            ),
            "INVOKER_UNPROVEN",
        )
        uri = service.get("uri", "")
        need(re.fullmatch(r"https://[a-z0-9.-]+\.run\.app", uri), "PRIVATE_ORIGIN")
        need(all(e["value"] == uri for e in container["env"]), "PRIVATE_ORIGIN_BINDING")
        return dict(
            job=job,
            service=service,
            revision=revision,
            sa=sa,
            policy=policy,
            provenance=provenance,
        )

    def inventory(self):
        rows, tokens, names, size, token = [], set(), set(), 0, ""
        for _ in range(5):
            doc = self.read(
                RUN
                + JOB
                + "/executions?pageSize=100"
                + ("&pageToken=" + quote(token, safe="") if token else "")
            )
            fields(doc, "executions nextPageToken")
            size += len(canonical(doc))
            need(size <= 16 * 1024 * 1024, "INVENTORY_BOUND")
            batch = doc.get("executions", [])
            need(type(batch) is list and len(batch) <= 100, "INVENTORY_PAGE")
            for row in batch:
                name = row.get("name", "")
                need(
                    re.fullmatch(re.escape(JOB) + r"/executions/[a-z0-9-]+", name)
                    and name not in names
                    and row.get("job") == JOB
                    and row.get("uid"),
                    "INVENTORY_IDENTITY",
                )
                need(
                    row.get("completionTime")
                    and integer(row.get("runningCount", 0), 0),
                    "EXECUTION_IN_PROGRESS",
                )
                names.add(name)
                rows.append(row)
            token = doc.get("nextPageToken", "")
            need(
                type(token) is str and len(token) <= 2048 and token not in tokens,
                "INVENTORY_TOKEN",
            )
            if not token:
                return rows
            tokens.add(token)
        raise Stop("INVENTORY_INCOMPLETE")

    def mutate(self, method, url, body, label):
        self.window()
        need(
            (method, url)
            in {
                ("PATCH", RUN + JOB + "?allowMissing=false"),
                ("POST", RUN + JOB + ":run"),
            },
            "MUTATION_SCOPE",
        )
        flag = "patch_attempted" if method == "PATCH" else "run_attempted"
        need(not getattr(self, flag), "NO_RETRY")
        self.provider.check_main()
        self.receipt.save(
            label + "_INTENT",
            {
                "method": method,
                "target": JOB,
                "body_sha256": sha(body),
                "etag_sha256": sha(etag(body)),
                "attempts": 1,
                "retries": 0,
            },
        )
        setattr(self, flag, True)
        return self.provider.request(method, url, canonical(body))

    def operation(self, value, kind):
        name = value.get("name", "")
        need(
            re.fullmatch(
                re.escape(PARENT) + r"/operations/[A-Za-z0-9_.-]{1,128}", name
            ),
            "OPERATION_IDENTITY",
        )
        for index in range(61):
            self.window()
            need(value.get("name") == name and "error" not in value, "OPERATION_FAILED")
            if value.get("done") is True:
                result = value.get("response", {})
                need(
                    result.get("@type")
                    == "type.googleapis.com/google.cloud.run.v2." + kind,
                    "OPERATION_TYPE",
                )
                self.receipt.observed("OPERATION_TERMINAL", value)
                return result, name
            need(index < 60, "OPERATION_TIMEOUT")
            self.sleep(5)
            value = self.read(RUN + name)
        raise Stop("OPERATION_TIMEOUT")

    def terminal(self, initial):
        name, uid = initial.get("name", ""), initial.get("uid")
        need(
            re.fullmatch(re.escape(JOB) + r"/executions/[a-z0-9-]+", name)
            and uid
            and initial.get("job") == JOB,
            "EXECUTION_IDENTITY",
        )
        for index in range(61):
            row = self.read(RUN + name)
            need(
                row.get("name") == name
                and row.get("uid") == uid
                and row.get("job") == JOB,
                "EXECUTION_DRIFT",
            )
            completed = [
                c for c in row.get("conditions", []) if c.get("type") == "Completed"
            ]
            need(len(completed) == 1, "EXECUTION_STATE_UNKNOWN")
            state = completed[0].get("state")
            need(
                state
                in {"CONDITION_PENDING", "CONDITION_RECONCILING", "CONDITION_SUCCEEDED"}
                and integer(row.get("failedCount", 0), 0)
                and integer(row.get("cancelledCount", 0), 0),
                "EXECUTION_FAILED",
            )
            if state == "CONDITION_SUCCEEDED":
                need(row.get("completionTime"), "EXECUTION_INCOMPLETE")
                return row
            need(not row.get("completionTime") and index < 60, "EXECUTION_TIMEOUT")
            self.sleep(5)
        raise Stop("EXECUTION_TIMEOUT")

    def run(self):
        try:
            return self.checked_run()
        except Exception:
            # Never persist arbitrary exception/provider text, stdout, env or bodies.
            self.receipt.save(
                "STOP",
                {
                    "state": "STOP_NO_RETRY_RECONCILE_READONLY",
                    "patch_attempted": self.patch_attempted,
                    "run_attempted": self.run_attempted,
                    "no_automatic_rollback": True,
                },
            )
            raise Stop("STOP_NO_RETRY_RECONCILE_READONLY") from None

    def checked_run(self):
        before = self.snapshot_state()
        history = self.inventory()
        current = self.snapshot_state()
        need(current == before and self.inventory() == history, "PREFLIGHT_DRIFT")
        desired = deepcopy(before["job"])
        desired["template"]["template"]["containers"][0]["image"] = before[
            "provenance"
        ]["resolved_image"]
        changed = desired != before["job"]
        if changed:
            patched, patch_op = self.operation(
                self.mutate(
                    "PATCH", RUN + JOB + "?allowMissing=false", desired, "PATCH"
                ),
                "Job",
            )
            need(
                patched.get("name") == JOB and patched.get("uid") == desired["uid"],
                "PATCH_IDENTITY",
            )
            after = self.snapshot_state()
            need(
                {k: v for k, v in desired.items() if k not in OUTPUTS}
                == {k: v for k, v in after["job"].items() if k not in OUTPUTS},
                "POST_PATCH_DIFF",
            )
            need(
                etag(after["job"]) != etag(before["job"])
                and int(after["job"]["generation"])
                == int(before["job"]["generation"]) + 1,
                "POST_PATCH_GENERATION",
            )
        else:
            after, patch_op = current, None
            self.receipt.save(
                "ALIGNMENT",
                {
                    "state": "UNCHANGED_IMAGE_ALIGNMENT",
                    "image": before["provenance"]["resolved_image"],
                },
            )
        need(all(after[k] == before[k] for k in before if k != "job"), "NON_JOB_DRIFT")
        need(
            self.snapshot_state() == after and self.inventory() == history,
            "BEFORE_RUN_DRIFT",
        )
        container = after["job"]["template"]["template"]["containers"][0]
        override = {"args": self.args}
        if container.get("name"):
            override["name"] = container["name"]
        request = {
            "etag": etag(after["job"]),
            "overrides": {
                "containerOverrides": [override],
                "taskCount": 1,
                "timeout": "120s",
            },
        }
        initial, run_op = self.operation(
            self.mutate("POST", RUN + JOB + ":run", request, "RUN"), "Execution"
        )
        execution = self.terminal(initial)
        expected = deepcopy(after["job"]["template"]["template"])
        expected["containers"][0]["args"] = self.args
        need(
            execution.get("template") == expected
            and integer(execution.get("taskCount"), 1)
            and integer(execution.get("succeededCount"), 1)
            and all(
                integer(execution.get(k, 0), 0)
                for k in (
                    "failedCount",
                    "cancelledCount",
                    "retriedCount",
                    "runningCount",
                )
            ),
            "EXECUTION_PROOF",
        )
        tasks = self.read(RUN + execution["name"] + "/tasks?pageSize=2")
        fields(tasks, "tasks nextPageToken")
        need(
            not tasks.get("nextPageToken") and len(tasks.get("tasks", [])) == 1,
            "TASK_INVENTORY",
        )
        task = tasks["tasks"][0]
        need(
            task.get("execution") == execution["name"]
            and task.get("job") == JOB
            and re.fullmatch(
                re.escape(execution["name"]) + r"/tasks/[a-z0-9-]+",
                task.get("name", ""),
            )
            and task.get("uid")
            and integer(task.get("index"), 0)
            and integer(task.get("retried"), 0)
            and integer(task.get("maxRetries"), 0)
            and task.get("timeout") == "120s"
            and task.get("containers") == expected["containers"]
            and task.get("completionTime")
            and integer(task.get("lastAttemptResult", {}).get("exitCode"), 0),
            "TASK_PROOF",
        )
        self.provider.verify_logs(execution["name"])
        final = self.snapshot_state()
        need(
            all(final[k] == after[k] for k in after if k != "job"),
            "FINAL_SERVICE_IAM_DRIFT",
        )
        need(
            {k: v for k, v in final["job"].items() if k not in RUN_OUTPUTS}
            == {k: v for k, v in after["job"].items() if k not in RUN_OUTPUTS}
            and final["job"]["generation"] == after["job"]["generation"],
            "FINAL_JOB_DIFF",
        )
        need(
            final["job"]["executionCount"] == after["job"]["executionCount"] + 1
            and final["job"].get("latestCreatedExecution", {}).get("name")
            == execution["name"],
            "FINAL_COUNTER",
        )
        need(
            {x["name"] for x in self.inventory()}
            == {x["name"] for x in history} | {execution["name"]},
            "FINAL_EXECUTIONS",
        )
        receipt = {
            "state": "READBACK_PASSED",
            "snapshot_id": self.snapshot,
            "image": after["provenance"]["resolved_image"],
            "serving_source_sha": after["provenance"]["git_sha"],
            "execution": execution["name"],
            "execution_uid": execution["uid"],
            "patch_operation": patch_op,
            "run_operation": run_op,
            "job_sha256": sha(final["job"]),
            "service_sha256": sha(final["service"]),
            "iam_sha256": sha(final["policy"]),
            "endpoints": 7,
            "taskCount": 1,
            "maxRetries": 0,
            "timeout": "120s",
            "retries": 0,
            "tag_or_NAV_publication": False,
        }
        self.receipt.save("RESULT", receipt)
        return receipt
