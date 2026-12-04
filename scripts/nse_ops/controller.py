"""Explicit NSE operation routing inside the existing trusted execute envelope.

No IAM grants, source acquisition, NAV scan, clone or fallback identity. A failed
submission is inspect-only: a consumed create-only intent is never reset.
"""

from __future__ import annotations

import base64
from copy import deepcopy
from datetime import datetime, timezone
from hashlib import sha256
import http.client
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import time
from typing import Literal
from urllib.parse import quote, urlsplit
from uuid import UUID, uuid5
import zlib

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PROFILE = json.loads((HERE / "profile.json").read_text())
PROJECT = PROFILE["project_id"]
REGION = PROFILE["region"]
PARENT = f"projects/{PROJECT}/locations/{REGION}"
BUCKET = PROFILE["bucket"]
PROVIDER = "//iam.googleapis.com/projects/135678656281/locations/global/workloadIdentityPools/github-pool/providers/tlws-mf-data-github"
SERVICE = PARENT + "/services/tlws-mf-data-dev"
SHA64 = r"^[0-9a-f]{64}$"


def require(value, code):
    if not value:
        raise ValueError(code)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def digest(value):
    return sha256(canonical(value)).hexdigest()


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "NSE_DUPLICATE_MEMBER")
        result[key] = value
    return result


class Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Input(Frozen):
    name: StrictStr
    generation: StrictStr = Field(pattern=r"^[1-9][0-9]*$")
    sha256: StrictStr = Field(pattern=SHA64)
    bytes: StrictInt = Field(gt=0, le=64 * 1024 * 1024)

    @model_validator(mode="after")
    def bounded(self):
        require(
            self.name
            in (
                f"nse-sch44/production-web/payloads/sha256/{self.sha256}.txt",
                f"nse-sch44/reviewed-inputs/sha256/{self.sha256}.json",
            ),
            "NSE_INPUT_OBJECT_OUTSIDE_SCOPE",
        )
        return self


class Manifest(Frozen):
    format: Literal["mfdata-nse-dev-operation-v1"]
    action: Literal["bootstrap", "publish", "private-activation"]
    operation_id: StrictStr = Field(pattern=r"^op-nse[0-9]{6}[a-z0-9]{1,6}$")
    controller_git_sha: StrictStr = Field(pattern=r"^[0-9a-f]{40}$")
    runtime_bundle_sha256: StrictStr = Field(pattern=SHA64)
    expires_at: datetime
    reuse_bootstrap_credentials: StrictBool = False
    inputs: dict[StrictStr, Input] = Field(default_factory=dict)
    candidate_sha256: StrictStr | None = None
    expected_head: dict | None = None
    service_sha256: StrictStr | None = None
    probe: dict | None = None
    probe_template_sha256: StrictStr | None = None

    @field_validator("expires_at", mode="before")
    @classmethod
    def utc_window(cls, value):
        require(
            isinstance(value, str)
            and re.fullmatch(
                r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z", value
            ),
            "NSE_APPROVAL_UTC_FORMAT_REQUIRED",
        )
        return value

    @model_validator(mode="after")
    def bounded(self):
        require(self.expires_at.utcoffset() is not None, "NSE_APPROVAL_TIMEZONE_REQUIRED")
        require(self.runtime_bundle_sha256 == bundle()[1], "NSE_RUNTIME_SOURCE_DIFFERS")
        require(
            not self.reuse_bootstrap_credentials or self.action == "bootstrap",
            "NSE_RECOVERY_ACTION_DIFFERS",
        )
        if self.action == "publish":
            require(
                set(self.inputs) == {"source", "candidate", "routes"},
                "NSE_PUBLICATION_INPUTS_INCOMPLETE",
            )
            require(
                self.inputs["source"].name.startswith("nse-sch44/production-web/payloads/sha256/")
                and all(
                    self.inputs[key].name.startswith("nse-sch44/reviewed-inputs/sha256/")
                    for key in ("candidate", "routes")
                ),
                "NSE_PUBLICATION_INPUT_KIND_DIFFERS",
            )
            require(
                self.candidate_sha256 is not None and re.fullmatch(SHA64, self.candidate_sha256),
                "NSE_CANDIDATE_APPROVAL_MISSING",
            )
            require(
                type(self.expected_head) is dict
                and set(self.expected_head) == {"snapshot_id", "generation"},
                "NSE_EXPECTED_SOURCE_HEAD_MISSING",
            )
            require(
                type(self.expected_head["generation"]) is int
                and self.expected_head["generation"] >= 0,
                "NSE_EXPECTED_SOURCE_HEAD_INVALID",
            )
        else:
            require(
                not self.inputs and self.candidate_sha256 is None and self.expected_head is None,
                "NSE_ACTION_INPUTS_DIFFER",
            )
        if self.action == "private-activation":
            require(
                self.probe_template_sha256 is not None
                and re.fullmatch(SHA64, self.probe_template_sha256),
                "NSE_PROBE_TEMPLATE_BINDING_REQUIRED",
            )
            require(
                self.service_sha256 is not None and re.fullmatch(SHA64, self.service_sha256),
                "NSE_SERVICE_PRESTATE_MISSING",
            )
            require(type(self.probe) is dict, "NSE_PRIVATE_PROBE_MISSING")
            # The existing reviewed HTTP probe validates all exact input members.
            probe_module = probe_source()
            scope = {}
            exec(compile(probe_module, "nse-private-probe", "exec"), scope)
            scope["validate"]({**self.probe, "phase": "pre"})
        else:
            require(
                self.service_sha256 is None
                and self.probe is None
                and self.probe_template_sha256 is None,
                "NSE_SERVICE_ACTION_DIFFERS",
            )
        return self

    @property
    def seal(self):
        return digest(self.model_dump(mode="json"))


def bytecode_absent():
    require(
        not any(p.name == "__pycache__" or p.suffix in {".pyc", ".pyo"} for p in HERE.rglob("*")),
        "NSE_OPERATION_BYTECODE_PRESENT",
    )


def bundle():
    bytecode_absent()
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name in ("database_core.py", "worker.py", "profile.json"):
            raw = (HERE / name).read_bytes()
            info = tarfile.TarInfo(name)
            info.size = len(raw)
            info.mode = 0o400
            archive.addfile(info, io.BytesIO(raw))
    raw = buffer.getvalue()
    packed = base64.b64encode(zlib.compress(raw, 9)).decode()
    require(len(packed.encode()) <= 32768, "NSE_INLINE_CODE_EXCEEDS_RUN_ENV_LIMIT")
    return packed, sha256(raw).hexdigest()


def probe_source():
    return (HERE / "private_probe.py").read_text()


def load(path, approved_hash, git_sha):
    require(path.stat().st_size <= 32768, "NSE_OPERATION_INPUT_OVERSIZE")
    value = json.loads(path.read_text(), object_pairs_hook=unique)
    manifest = Manifest.model_validate(value)
    require(
        manifest.seal == approved_hash and manifest.controller_git_sha == git_sha,
        "NSE_OPERATION_APPROVAL_DIFFERS",
    )
    require(manifest.expires_at > datetime.now(timezone.utc), "NSE_OPERATION_APPROVAL_EXPIRED")
    return manifest


def wif_environment(environ):
    """Use only the external-account file installed by the existing auth action.

    No ADC search, account switch, user refresh or human-minted SA token fallback.
    Called at execution only, after pre-auth manifest validation.
    """
    require(
        environ.get("GITHUB_ACTIONS") == "true"
        and environ.get("GITHUB_REPOSITORY") == "trillionlane/tlws-mfindia"
        and environ.get("GITHUB_REPOSITORY_ID") == "1403671867"
        and environ.get("GITHUB_REF") == "refs/heads/main",
        "NSE_WIF_WORKFLOW_CONTEXT_DIFFERS",
    )
    path = environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    require(
        path and environ.get("CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE") == path,
        "NSE_EXPLICIT_WIF_CREDENTIAL_FILE_REQUIRED",
    )
    info = json.loads(Path(path).read_text(), object_pairs_hook=unique)
    target = (
        "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/"
        + PROFILE["controller"]
        + ":generateAccessToken"
    )
    require(
        info.get("type") == "external_account"
        and info.get("audience") == PROVIDER
        and info.get("subject_token_type") == "urn:ietf:params:oauth:token-type:jwt"
        and info.get("token_url") == "https://sts.googleapis.com/v1/token"
        and info.get("service_account_impersonation_url") == target,
        "NSE_WIF_CREDENTIAL_ORIGIN_DIFFERS",
    )
    source = info.get("credential_source") or {}
    endpoint = urlsplit(source.get("url", ""))
    require(
        endpoint.scheme == "https"
        and endpoint.hostname
        and endpoint.hostname.endswith(".actions.githubusercontent.com")
        and not endpoint.username
        and not endpoint.password
        and "file" not in source
        and "executable" not in source,
        "NSE_WIF_SUBJECT_SOURCE_DIFFERS",
    )
    require(
        not any(
            environ.get(key)
            for key in (
                "CLOUDSDK_AUTH_ACCESS_TOKEN",
                "CLOUDSDK_AUTH_ACCESS_TOKEN_FILE",
                "CLOUDSDK_AUTH_LOGIN_CONFIG_FILE",
                "CLOUDSDK_AUTH_IMPERSONATE_SERVICE_ACCOUNT",
            )
        ),
        "NSE_ALTERNATE_CREDENTIAL_OVERRIDE_FORBIDDEN",
    )
    return {
        **environ,
        "GOOGLE_APPLICATION_CREDENTIALS": path,
        "CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE": path,
        "PYTHONDONTWRITEBYTECODE": "1",
    }


class RemoteUnknown(RuntimeError):
    def __init__(self, code, http_status=None):
        super().__init__(code)
        self.http_status = http_status


class OperationStopped(RuntimeError):
    def __init__(self, report):
        super().__init__("NSE_OPERATION_STOPPED_INSPECT_ONLY")
        self.report = report


class Cloud:
    def __init__(self, environ):
        self.environ = wif_environment(environ)
        rows = self.command(
            "auth", "list", "--filter=status:ACTIVE", "--format=json", json_output=True
        )
        require(
            len(rows) == 1 and rows[0]["account"] == PROFILE["controller"],
            "NSE_WIF_PRINCIPAL_DIFFERS",
        )
        impersonation = self.command("config", "get-value", "auth/impersonate_service_account")
        require(impersonation in ("", "(unset)"), "NSE_IMPERSONATION_OVERRIDE_FORBIDDEN")
        self.token = self.command("auth", "print-access-token")

    def command(self, *args, json_output=False):
        result = subprocess.run(
            ["gcloud", *args, "--quiet"],
            env=self.environ,
            capture_output=True,
            text=True,
            timeout=PROFILE["control_plane_timeout_seconds"],
        )
        require(result.returncode == 0, "NSE_READ_COMMAND_FAILED")
        return (
            json.loads(result.stdout, object_pairs_hook=unique)
            if json_output
            else result.stdout.strip()
        )

    def request(self, host, method, path, value=None, *, media=False):
        allowed = {"run.googleapis.com", "storage.googleapis.com", "iam.googleapis.com"}
        require(host in allowed, "NSE_CONTROL_HOST_DIFFERS")
        raw = canonical(value) if value is not None else None
        connection = http.client.HTTPSConnection(
            host, timeout=PROFILE["control_plane_timeout_seconds"]
        )
        try:
            connection.request(
                method,
                path,
                body=raw,
                headers={
                    "Authorization": "Bearer " + self.token,
                    "Content-Type": "application/json",
                },
            )
            response = connection.getresponse()
            data = response.read(4 * 1024 * 1024 + 1)
            if response.status not in (200, 201) or len(data) > 4 * 1024 * 1024:
                raise RemoteUnknown(
                    "NSE_REMOTE_OUTCOME_UNKNOWN" if method != "GET" else "NSE_REMOTE_READ_FAILED",
                    response.status,
                )
            return json.loads(data, object_pairs_hook=unique)
        except RemoteUnknown:
            raise
        except Exception:
            raise RemoteUnknown(
                "NSE_REMOTE_OUTCOME_UNKNOWN" if method != "GET" else "NSE_REMOTE_READ_FAILED"
            ) from None
        finally:
            try:
                connection.close()
            except Exception:
                pass

    def intent(self, manifest, stage):
        # Durable create-only record precedes each ambiguous control-plane boundary.
        name = "nse-sch44/operations/" + manifest.operation_id + "/" + stage + ".json"
        path = (
            "/upload/storage/v1/b/"
            + BUCKET
            + "/o?uploadType=media&ifGenerationMatch=0&name="
            + quote(name, safe="")
        )
        return self.request(
            "storage.googleapis.com",
            "POST",
            path,
            {
                "operation_id": manifest.operation_id,
                "manifest_sha256": manifest.seal,
                "stage": stage,
            },
        )


def secret_mount_roles(action, reuse_bootstrap_credentials):
    if action == "bootstrap":
        return ("administrator", "reader", "owner", "writer") if reuse_bootstrap_credentials else ("administrator", "reader")
    return ("writer",)


def job_body(manifest):
    action = manifest.action
    require(action in ("bootstrap", "publish"), "NSE_JOB_ACTION_DIFFERS")
    packed, bound = bundle()
    operation = manifest.model_dump(mode="json")
    operation["manifest_sha256"] = manifest.seal
    operation["database_operation_id"] = str(
        uuid5(UUID(PROFILE["publication_operation_namespace"]), "release:" + manifest.operation_id)
    )
    env = [
        {"name": "PYTHONOPTIMIZE", "value": "0"},
        {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
        {"name": "NSE_CODE", "value": packed},
        {"name": "NSE_OPERATION", "value": json.dumps(operation, separators=(",", ":"))},
    ]
    mounts = []
    volumes = [
        {
            "name": "cloudsql",
            "cloudSqlInstance": {"instances": ["trillionlane-dev:asia-south1:tlws-mf-data-dev"]},
        }
    ]
    mounts.append({"name": "cloudsql", "mountPath": "/cloudsql"})
    for role in secret_mount_roles(action, manifest.reuse_bootstrap_credentials):
        directory = str(Path(PROFILE["secret_mounts"][role]).parent)
        volumes.append(
            {
                "name": role,
                "secret": {
                    "secret": PROFILE["secret_ids"][role],
                    "items": [{"version": "1", "path": "dsn", "mode": 292}],
                },
            }
        )
        mounts.append({"name": role, "mountPath": directory})
    # Finite inline source, hash checked before extraction/import. No object upload or Mac path.
    bootstrap_code = (
        "import base64,hashlib,io,os,pathlib,runpy,sys,tarfile,zlib; "
        "sys.dont_write_bytecode=True; decoder=zlib.decompressobj(); "
        "raw=decoder.decompress(base64.b64decode(os.environ['NSE_CODE'],validate=True),524289); "
        "assert len(raw)<=524288 and decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail; "
        f"assert hashlib.sha256(raw).hexdigest()=='{bound}'; "
        "root=pathlib.Path('/tmp/mfdata-nse-code'); root.mkdir(mode=0o700); "
        "archive=tarfile.open(fileobj=io.BytesIO(raw)); members=archive.getmembers(); "
        "assert len(members)==3 and {m.name for m in members}=={'database_core.py','worker.py','profile.json'}; "
        "assert all(m.isfile() and m.size<=524288 for m in members); "
        "[(root/m.name).write_bytes(archive.extractfile(m).read()) for m in members]; "
        "[(root/m.name).chmod(0o400) for m in members]; "
        "sys.path.insert(0,str(root)); runpy.run_path(str(root/'worker.py'),run_name='__main__')"
    )
    return {
        "template": {
            "taskCount": 1,
            "parallelism": 1,
            "template": {
                "serviceAccount": PROFILE["runtime_accounts"][action],
                "maxRetries": 0,
                "timeout": "600s",
                "volumes": volumes,
                "vpcAccess": {
                    "networkInterfaces": [{"network": "tl-dev-vpc", "subnetwork": "tl-dev-mumbai"}],
                    "egress": "ALL_TRAFFIC",
                },
                "containers": [
                    {
                        "image": PROFILE["application"]["image"],
                        "command": ["/app/.venv/bin/python"],
                        "args": ["-B", "-c", bootstrap_code],
                        "env": env,
                        "volumeMounts": mounts,
                        "resources": {"limits": {"cpu": "1", "memory": "1Gi"}},
                    }
                ],
            },
        }
    }


def wait_operation(cloud, operation):
    require(
        type(operation) is dict
        and type(operation.get("name")) is str
        and operation["name"].startswith(PARENT + "/operations/"),
        "NSE_RUN_OPERATION_ID_DIFFERS",
    )
    while not operation.get("done"):
        time.sleep(2)
        operation = cloud.request("run.googleapis.com", "GET", "/v2/" + operation["name"])
    require("error" not in operation, "NSE_RUN_OPERATION_FAILED")
    require(type(operation.get("response")) is dict, "NSE_RUN_OPERATION_RESPONSE_MISSING")
    return operation["response"]


def execute_job(manifest, cloud, directory, known):
    from .target_policy import runtime_prerequisites, verify as verify_target
    from mfdataindia.review.image_provenance import verify_image

    recovery = manifest.reuse_bootstrap_credentials
    before = verify_target(cloud, manifest.action, reuse_bootstrap_credentials=recovery)
    prerequisites = runtime_prerequisites(cloud, manifest.action, reuse_bootstrap_credentials=recovery)
    (directory / "runtime-prerequisites.json").write_text(json.dumps(prerequisites, sort_keys=True))
    image = verify_image(
        cloud,
        PROFILE["application"]["image"],
        PROFILE["application"]["source_commit"],
        include_resolution=True,
    )
    require(
        image["config_digest"] == PROFILE["application"]["config_digest"]
        and image["resolved_image"].endswith("@" + PROFILE["application"]["platform_digest"]),
        "NSE_CERTIFIED_IMAGE_DIFFERS",
    )
    instance = cloud.command(
        "sql",
        "instances",
        "describe",
        "tlws-mf-data-dev",
        "--project=" + PROJECT,
        "--format=json",
        json_output=True,
    )
    require(
        instance.get("connectionName") == "trillionlane-dev:asia-south1:tlws-mf-data-dev"
        and instance.get("databaseVersion") == "POSTGRES_18",
        "NSE_CLOUD_SQL_TARGET_DIFFERS",
    )
    runtime = PROFILE["runtime_accounts"][manifest.action]
    permission = cloud.request(
        "iam.googleapis.com",
        "POST",
        "/v1/projects/-/serviceAccounts/" + runtime + ":testIamPermissions",
        {"permissions": ["iam.serviceAccounts.actAs"]},
    )
    require(
        permission.get("permissions") == ["iam.serviceAccounts.actAs"],
        "NSE_RUNTIME_ACTAS_UNVERIFIED",
    )
    name = "mfdata-nse-" + manifest.action + "-" + manifest.operation_id
    known["stage"] = "CREATE_INTENT"
    cloud.intent(manifest, "create-job")
    known["stage"] = "CREATE_JOB"
    known["job_submission_possible"] = True
    created = cloud.request(
        "run.googleapis.com", "POST", "/v2/" + PARENT + "/jobs?jobId=" + name, job_body(manifest)
    )
    wait_operation(cloud, created)
    job = cloud.request("run.googleapis.com", "GET", "/v2/" + PARENT + "/jobs/" + name)
    expected = job_body(manifest)
    actual = job.get("template", {})
    require(
        actual.get("taskCount") == 1 and actual.get("parallelism") == 1, "NSE_CREATED_JOB_DIFFERS"
    )
    task = actual.get("template", {})
    wanted = expected["template"]["template"]
    # Provider-added names/default metadata are not changes to executable inputs.
    normalized = deepcopy(task)
    for container in normalized.get("containers", []):
        container.pop("name", None)
        require(not container.pop("dependsOn", []), "NSE_CREATED_JOB_DIFFERS")
        container["env"] = sorted(container.get("env", []), key=lambda value: value["name"])
        container["volumeMounts"] = sorted(
            container.get("volumeMounts", []), key=lambda value: value["name"]
        )
    wanted = deepcopy(wanted)
    for container in wanted["containers"]:
        container["env"] = sorted(container["env"], key=lambda value: value["name"])
        container["volumeMounts"] = sorted(
            container["volumeMounts"], key=lambda value: value["name"]
        )
    normalized["volumes"] = sorted(normalized.get("volumes", []), key=lambda value: value["name"])
    wanted["volumes"] = sorted(wanted["volumes"], key=lambda value: value["name"])
    for volume in normalized["volumes"]:
        if "secret" in volume:
            secret = volume["secret"]["secret"]
            for project in (PROJECT, PROFILE["project_number"]):
                prefix = "projects/" + project + "/secrets/"
                if secret.startswith(prefix):
                    volume["secret"]["secret"] = secret[len(prefix) :]
                    break
    interfaces = normalized.get("vpcAccess", {}).get("networkInterfaces", [])
    for interface in interfaces:
        for field, prefix in (
            ("network", "projects/" + PROJECT + "/global/networks/"),
            ("subnetwork", "projects/" + PROJECT + "/regions/" + REGION + "/subnetworks/"),
        ):
            if interface.get(field, "").startswith(prefix):
                interface[field] = interface[field][len(prefix) :]
    for key in ("serviceAccount", "maxRetries", "timeout", "volumes", "vpcAccess", "containers"):
        require(normalized.get(key) == wanted[key], "NSE_CREATED_JOB_DIFFERS")
    known["stage"] = "RUN_INTENT"
    require(isinstance(job.get("etag"), str) and job["etag"], "NSE_JOB_ETAG_UNVERIFIED")
    cloud.intent(manifest, "run-job")
    known["stage"] = "RUN_JOB"
    known["worker_submission_possible"] = True
    started = cloud.request(
        "run.googleapis.com",
        "POST",
        "/v2/" + PARENT + "/jobs/" + name + ":run",
        {"etag": job["etag"]},
    )
    execution = wait_operation(cloud, started)
    known["stage"] = "EXECUTION_READBACK"
    require(
        execution.get("name", "").startswith(PARENT + "/jobs/" + name + "/executions/"),
        "NSE_EXECUTION_ID_DIFFERS",
    )
    result = runtime_receipt(cloud, execution, manifest)
    known.update(
        effect=result.get("effect", result.get("result", {}).get("effect", "UNKNOWN")),
        runtime_result=result,
    )
    require(
        execution.get("succeededCount") == 1
        and not execution.get("failedCount")
        and result.get("state") == "VERIFIED",
        "NSE_EXECUTION_NOT_SUCCESSFUL_INSPECT_ONLY",
    )
    after = verify_target(cloud, manifest.action, after=True, reuse_bootstrap_credentials=recovery)
    require(before == after, "NSE_TARGET_PROJECT_ACCESS_CHANGED")
    (directory / "runtime-result.json").write_text(json.dumps(result, sort_keys=True))
    return result


def runtime_receipt(cloud, execution, manifest):
    name = execution.get("name", "").split("/")[-1]
    require(re.fullmatch(r"[a-z0-9-]+", name), "NSE_EXECUTION_ID_INVALID")
    rows = cloud.command(
        "logging",
        "read",
        'resource.type="cloud_run_job" AND labels."run.googleapis.com/execution_name"="'
        + name
        + '"',
        "--project=" + PROJECT,
        "--format=json",
        "--limit=1000",
        json_output=True,
    )
    matches = []
    for row in rows:
        value = row.get("jsonPayload")
        if value is None:
            try:
                value = json.loads(row.get("textPayload", ""), object_pairs_hook=unique)
            except ValueError:
                continue
        if isinstance(value, dict) and value.get("format") == "mfdata-nse-runtime-result-v1":
            matches.append(value)
    require(len(matches) == 1, "NSE_TERMINAL_RECEIPT_UNAVAILABLE_INSPECT_ONLY")
    value = matches[0]
    require(
        value.get("operation_id") == manifest.operation_id
        and value.get("manifest_sha256") == manifest.seal
        and value.get("state") in {"VERIFIED", "STOPPED_INSPECT_ONLY"},
        "NSE_TERMINAL_RECEIPT_DIFFERS",
    )
    return value


def verify_controller_source(manifest, environ):
    require(
        environ.get("GITHUB_SHA") == manifest.controller_git_sha
        and environ.get("RELEASE_CANDIDATE_SHA") == manifest.controller_git_sha,
        "NSE_ADMITTED_CONTROLLER_SOURCE_DIFFERS",
    )
    commands = [
        ("rev-parse", "HEAD"),
        ("diff", "--quiet"),
        ("diff", "--cached", "--quiet"),
        ("ls-files", "--error-unmatch", "scripts/nse_ops/controller.py"),
    ]
    for index, command in enumerate(commands):
        value = subprocess.run(
            ["git", *command],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=PROFILE["control_plane_timeout_seconds"],
        )
        require(value.returncode == 0, "NSE_CONTROLLER_TRACKED_SOURCE_DIRTY")
        if index == 0:
            require(
                value.stdout.strip() == manifest.controller_git_sha,
                "NSE_CONTROLLER_CHECKOUT_DIFFERS",
            )


def execute(manifest, directory, *, cloud=None):
    require(not directory.exists(), "NSE_EVIDENCE_DIRECTORY_ALREADY_EXISTS")
    directory.mkdir(mode=0o700)
    if cloud is None:
        environment = dict(os.environ)
        verify_controller_source(manifest, environment)
        cloud = Cloud(environment)
    known = {
        "action": manifest.action,
        "controller_git_sha": manifest.controller_git_sha,
        "application_git_sha": PROFILE["application"]["source_commit"],
        "effect": "UNKNOWN",
        "stage": "PRE_DISPATCH",
        "job_submission_possible": False,
        "worker_submission_possible": False,
    }
    try:
        if manifest.action == "private-activation":
            from .private_activation import activate

            return activate(manifest, cloud, directory, known=known)
        return execute_job(manifest, cloud, directory, known)
    except BaseException as error:
        # Retain strongest verified effects even if subsequent diagnostics cannot persist.
        report = {
            "operation_id": manifest.operation_id,
            "manifest_sha256": manifest.seal,
            "state": "STOPPED_INSPECT_ONLY",
            "replay_allowed": False,
            "consumer_acceptance": "NOT_OBSERVED",
            **known,
        }
        safe_codes = {
            "NSE_REQUIRED_SECRET_EXCLUSION_MISSING",
            "NSE_CORE_FLOATING_OR_UNKNOWN_TRAFFIC",
            "NSE_CORE_CANDIDATE_TRAFFIC_COLLISION",
            "NSE_CORE_TRAFFIC_READBACK_DIFFERS",
            "NSE_CORE_STAGING_CONFIGURATION_DIFFERS",
            "NSE_CORE_PROMOTION_CONFIGURATION_DIFFERS",
            "NSE_CORE_POSTPROBE_DRIFT",
            "NSE_PROJECT_SECRET_ACCESS_UNSAFE",
            "NSE_CONDITIONAL_SECRET_ACCESS_UNRESOLVED",
            "NSE_BOOTSTRAP_TARGET_SECRET_ALREADY_EXISTS",
            "NSE_TARGET_SECRET_MISSING",
            "NSE_RECOVERY_SECRET_PROVENANCE_DIFFERS",
            "NSE_RUNTIME_IDENTITY_UNAVAILABLE",
            "NSE_RUNTIME_PROJECT_CAPABILITIES_UNVERIFIED",
            "NSE_RUNTIME_MOUNT_ACCESS_UNVERIFIED",
            "NSE_RUNTIME_ACTAS_UNVERIFIED",
            "NSE_CLOUD_SQL_TARGET_DIFFERS",
            "NSE_CERTIFIED_IMAGE_DIFFERS",
            "NSE_CREATED_JOB_DIFFERS",
            "NSE_EXECUTION_ID_DIFFERS",
            "NSE_EXECUTION_NOT_SUCCESSFUL_INSPECT_ONLY",
            "NSE_TERMINAL_RECEIPT_UNAVAILABLE_INSPECT_ONLY",
            "NSE_REMOTE_OUTCOME_UNKNOWN",
            "NSE_REMOTE_READ_FAILED",
            "NSE_READ_COMMAND_FAILED",
            "NSE_CORE_PRESTATE_DRIFT",
            "NSE_CORE_TRAFFIC_AMBIGUOUS",
            "NSE_CORE_READER_IDENTITY_DIFFERS",
            "NSE_CORE_READER_SECRET_DIFFERS",
            "NSE_CANDIDATE_NOT_READY",
            "NSE_CANDIDATE_IDENTITY_OR_IMAGE_DIFFERS",
            "NSE_CANDIDATE_CONFIGURATION_DIFFERS",
            "NSE_CORE_STAGED_CANDIDATE_DIFFERS",
            "NSE_PRIVATE_PROBE_EXECUTION_FAILED",
            "NSE_PRIVATE_PROBE_RECEIPT_UNVERIFIED",
            "NSE_CORE_PROMOTION_UNVERIFIED",
            "NSE_CORE_RECOVERY_UNCONFIRMED",
            "NSE_CORE_INGRESS_DIFFERS",
            "NSE_CORE_PUBLIC_IAM_FORBIDDEN",
        }
        code = error.args[0] if error.args else None
        report["cause"] = (
            code if isinstance(code, str) and code in safe_codes else "NSE_OPERATION_FAILED"
        )
        status = getattr(error, "http_status", None)
        if type(status) is int and 100 <= status <= 599:
            report["http_status"] = status
        try:
            (directory / "stopped.json").write_text(json.dumps(report))
        except OSError:
            pass
        raise OperationStopped(report) from None
    finally:
        cloud.token = ""


def dispatch(args):
    if args.command == "hash":
        manifest = Manifest.model_validate(
            json.loads(args.manifest.read_text(), object_pairs_hook=unique)
        )
        require(manifest.controller_git_sha == args.git_sha, "NSE_OPERATION_SOURCE_DIFFERS")
        return {"manifest_hash": manifest.seal, "cloud_calls": 0}
    manifest = load(args.manifest, args.approved_hash, args.git_sha)
    if args.command == "validate":
        return {
            "manifest_hash": manifest.seal,
            "cloud_calls": 0,
            "live_prerequisites": "UNVERIFIED",
        }
    require(args.evidence_directory is not None, "NSE_EVIDENCE_DIRECTORY_REQUIRED")
    return execute(manifest, args.evidence_directory)
