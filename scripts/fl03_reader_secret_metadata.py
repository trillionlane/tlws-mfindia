"""Fixed, first-attempt DEV metadata diagnosis. Run only from its protected workflow."""

import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import select
import shutil
import signal
import ssl
import stat
import subprocess
import sys
from time import monotonic, sleep
from urllib.parse import parse_qsl, urlsplit


REPO = "trillionlane/tlws-mfindia"
REPO_ID = 1403671867
WORKFLOW_FILE = "diagnose-fl03-reader-secret-wif-dev.yml"
WORKFLOW_PATH = f".github/workflows/{WORKFLOW_FILE}"
WORKFLOW = f"{REPO}/{WORKFLOW_PATH}@refs/heads/main"
GITHUB_RUNS = f"/repos/{REPO}/actions"
HISTORY_PATH = f"{GITHUB_RUNS}/workflows/{WORKFLOW_FILE}/runs?event=workflow_dispatch&per_page=2"
PROJECT = "trillionlane-dev"
PROJECT_NUMBER = "135678656281"
DEPLOYER = "tlws-mf-data-deploy-dev@trillionlane-dev.iam.gserviceaccount.com"
PROVIDER = f"projects/{PROJECT_NUMBER}/locations/global/workloadIdentityPools/github-pool/providers/tlws-mf-data-github"
SECRET = "tlws-mf-review-read-dsn-dev"
SDK = "580.0.0"
PYTHON = (3, 12, 13)
TRANSPORT = "stdlib-https-single-request-v1"
CHILD_SECONDS, SOURCE_SECONDS, AUTH_SECONDS = 12, 12, 30
SOCKET_SECONDS, REAP_SECONDS = 5, 3
POLICY_BYTES, VERSION_BYTES, TOKEN_BYTES, RESULT_BYTES = 1048576, 65536, 16384, 8192
CA_FILE = "/etc/ssl/certs/ca-certificates.crt"
RESOURCE = f"/v1/projects/{PROJECT}/secrets/{SECRET}"
METADATA = (
    (
        "SECRET_IAM_POLICY",
        "GET",
        "secretmanager.googleapis.com",
        RESOURCE + ":getIamPolicy?options.requestedPolicyVersion=3",
        None,
        POLICY_BYTES,
    ),
    (
        "PROJECT_IAM_POLICY",
        "POST",
        "cloudresourcemanager.googleapis.com",
        f"/v1/projects/{PROJECT}:getIamPolicy",
        b'{"options":{"requestedPolicyVersion":3}}',
        POLICY_BYTES,
    ),
    (
        "VERSION_METADATA",
        "GET",
        "secretmanager.googleapis.com",
        RESOURCE + "/versions/1",
        None,
        VERSION_BYTES,
    ),
)
CREDENTIAL_KEYS = (
    "GOOGLE_GHA_CREDS_PATH",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE",
)
FORBIDDEN_OVERRIDES = {
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
    "ssl_cert_file",
    "ssl_cert_dir",
    "sslkeylogfile",
    "requests_ca_bundle",
    "curl_ca_bundle",
    "google_api_use_mtls_endpoint",
    "google_api_use_client_certificate",
    "gce_metadata_host",
    "gce_metadata_ip",
    "cloudsdk_config",
    "cloudsdk_active_config_name",
    "cloudsdk_python",
    "cloudsdk_python_args",
    "cloudsdk_python_sitepackages",
    "cloudsdk_core_account",
    "cloudsdk_core_universe_domain",
    "cloudsdk_proxy_address",
    "cloudsdk_proxy_port",
    "cloudsdk_proxy_type",
    "cloudsdk_proxy_username",
    "cloudsdk_proxy_password",
    "cloudsdk_core_custom_ca_certs_file",
    "cloudsdk_core_log_http",
}


class Stop(Exception):
    """Only call with fixed codes. Exception bodies from dependencies stay private."""


def require(ok, code):
    if not ok:
        raise Stop(code)


def fingerprint(data):
    return hashlib.sha256(data).hexdigest()


def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def decode(data, code):
    def unique(pairs):
        require(len(pairs) == len(dict(pairs)), code)
        return dict(pairs)

    def invalid(_value):
        raise Stop(code)

    try:
        value = json.loads(data.decode("utf-8"), object_pairs_hook=unique, parse_constant=invalid)
    except (ValueError, RecursionError):
        raise Stop(code) from None
    require(type(value) is dict, code)
    return value


def object_shape(value, required, optional=()):
    return type(value) is dict and set(required) <= value.keys() <= set(required) | set(optional)


def bounded_text(value, size, *, empty=False):
    return type(value) is str and (empty or bool(value)) and len(value) <= size


def capture_pipes(fds, cap, deadline):
    buffers = {fd: bytearray() for fd in fds}
    pending = set(fds)
    total = 0
    while pending:
        remaining = deadline - monotonic()
        require(remaining > 0, "WATCHDOG_TIMEOUT")
        ready, _, _ = select.select(sorted(pending), [], [], remaining)
        require(ready, "WATCHDOG_TIMEOUT")
        for fd in ready:
            data = os.read(fd, min(4096, cap - total + 1))
            if not data:
                pending.remove(fd)
                continue
            total += len(data)
            require(total <= cap, "OUTPUT_LIMIT")
            buffers[fd].extend(data)
    return tuple(bytes(buffers[fd]) for fd in fds)


def run_command(argv, environ, cap, seconds, *, cwd):
    deadline = monotonic() + seconds
    process = subprocess.Popen(
        argv,
        cwd=cwd,
        env=environ,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
        umask=0o077,
    )
    try:
        try:
            stdout, stderr = capture_pipes(
                (process.stdout.fileno(), process.stderr.fileno()),
                cap,
                deadline,
            )
            status = process.wait(timeout=max(0, deadline - monotonic()))
        except (Stop, subprocess.TimeoutExpired, OSError) as exc:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                process.wait(timeout=REAP_SECONDS)
            except subprocess.TimeoutExpired:
                raise Stop("CLEANUP_UNCERTAIN") from None
            if isinstance(exc, Stop):
                raise
            raise Stop(
                "WATCHDOG_TIMEOUT"
                if isinstance(exc, subprocess.TimeoutExpired)
                else "COMMAND_IO_UNAVAILABLE"
            ) from None
    finally:
        process.stdout.close()
        process.stderr.close()
    require(status == 0 and not stderr, "COMMAND_UNAVAILABLE")
    return stdout


def wait_child(pid, deadline):
    while monotonic() < deadline:
        child, status = os.waitpid(pid, os.WNOHANG)
        if child:
            return status
        sleep(0.01)
    raise Stop("WATCHDOG_TIMEOUT")


def watchdog(operation, seconds):
    """A single dedicated child bounds DNS, TLS, response parsing and I/O."""
    deadline = monotonic() + seconds
    reader, writer = os.pipe()
    try:
        pid = os.fork()
    except OSError:
        os.close(reader)
        os.close(writer)
        raise
    if not pid:
        try:
            os.close(reader)
            try:
                result = {"observed": operation()}
            except Stop as exc:
                result = {"stop": str(exc)}
            except Exception:
                result = {"stop": "TRANSPORT_UNAVAILABLE"}
            data = encoded(result)
            if len(data) <= RESULT_BYTES:
                with os.fdopen(writer, "wb") as channel:
                    channel.write(data)
                os._exit(0)
        finally:
            os._exit(1)
    os.close(writer)
    try:
        (data,) = capture_pipes((reader,), RESULT_BYTES, deadline)
        status = wait_child(pid, deadline)
    except (Stop, OSError):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            wait_child(pid, monotonic() + REAP_SECONDS)
        except (Stop, OSError):
            raise Stop("CLEANUP_UNCERTAIN") from None
        raise
    finally:
        os.close(reader)
    require(status == 0, "WORKER_UNAVAILABLE")
    result = decode(data, "WORKER_UNAVAILABLE")
    if "stop" in result:
        raise Stop(result["stop"])
    return result["observed"]


class FinalResponse(http.client.HTTPResponse):
    def _read_status(self):
        protocol, status, reason = super()._read_status()
        require(not 100 <= status < 200, "HTTP_UNEXPECTED")
        return protocol, status, reason


def wire(method, host, path, body, cap, token, *, github=False):
    """Read one final HTTPS response. http.client does not follow redirects."""
    context = ssl.create_default_context(cafile=CA_FILE)
    connection = http.client.HTTPSConnection(host, timeout=SOCKET_SECONDS, context=context)
    connection.response_class = FinalResponse
    headers = {
        "Authorization": "Bearer " + token,
        "Accept": "application/vnd.github+json" if github else "application/json",
        "Accept-Encoding": "identity",
        "User-Agent": "mfdata-fl03-reader-metadata/1",
        "Connection": "close",
    }
    if github:
        headers.update({"X-GitHub-Api-Version": "2022-11-28", "Cache-Control": "no-cache"})
    if body is not None:
        headers["Content-Type"] = "application/json"
    try:
        connection.request(method, path, body=body, headers=headers)
        with connection.getresponse() as response:
            if response.status != 200:
                raise Stop(
                    {
                        401: "HTTP_UNAUTHENTICATED",
                        403: "HTTP_DENIED",
                        404: "HTTP_NOT_FOUND",
                        429: "HTTP_THROTTLED",
                    }.get(response.status, "HTTP_UNEXPECTED")
                )
            require(
                sum(len(k) + len(v) for k, v in response.getheaders()) <= 16384,
                "RESPONSE_HEADER_LIMIT",
            )
            if github and path == HISTORY_PATH:
                require(response.headers.get_all("Link") is None, "DISPATCH_HISTORY_PARTIAL")
            content_type = response.headers.get_all("Content-Type") or []
            encoding = response.headers.get_all("Content-Encoding") or []
            lengths = response.headers.get_all("Content-Length") or []
            transfers = response.headers.get_all("Transfer-Encoding") or []
            require(
                len(content_type) == 1
                and content_type[0].split(";", 1)[0].strip().lower() == "application/json"
                and encoding in ([], ["identity"]),
                "RESPONSE_FORMAT",
            )
            length = None
            if lengths:
                require(
                    len(lengths) == 1 and not transfers and re.fullmatch(r"[0-9]{1,9}", lengths[0]),
                    "RESPONSE_FRAMING",
                )
                length = int(lengths[0])
                require(length <= cap, "RESPONSE_LIMIT")
            else:
                require(transfers == ["chunked"], "RESPONSE_FRAMING")
            try:
                data = response.read(cap + 1)
            except (BrokenPipeError, ConnectionResetError, ssl.SSLEOFError):
                raise Stop("RESPONSE_INCOMPLETE") from None
            require(len(data) <= cap, "RESPONSE_LIMIT")
            require(length is None or len(data) == length, "RESPONSE_INCOMPLETE")
            return data
    except http.client.IncompleteRead:
        raise Stop("RESPONSE_INCOMPLETE") from None
    except TimeoutError:
        raise Stop("SOCKET_TIMEOUT") from None
    except (http.client.HTTPException, OSError):
        raise Stop("TRANSPORT_UNAVAILABLE") from None
    finally:
        connection.close()


def policy_observation(raw):
    code = "POLICY_SCHEMA_UNRESOLVED"
    value = decode(raw, code)
    require(object_shape(value, ("version",), ("bindings", "etag", "auditConfigs")), code)
    version = value["version"]
    require(type(version) is int and version in (1, 3), code)
    bindings = value.get("bindings", [])
    require(type(bindings) is list and len(bindings) <= 1500, code)
    audits = value.get("auditConfigs", [])
    require(type(audits) is list and len(audits) <= 100, code)
    for audit in audits:
        require(
            object_shape(audit, ("service", "auditLogConfigs"))
            and bounded_text(audit["service"], 256),
            code,
        )
        configs = audit["auditLogConfigs"]
        require(type(configs) is list and 0 < len(configs) <= 3, code)
        for entry in configs:
            require(
                object_shape(entry, ("logType",), ("exemptedMembers",))
                and entry["logType"] in ("ADMIN_READ", "DATA_READ", "DATA_WRITE"),
                code,
            )
            members = entry.get("exemptedMembers", [])
            require(
                type(members) is list
                and len(members) <= 1500
                and all(bounded_text(member, 1024) for member in members),
                code,
            )
    if "etag" in value:
        require(bounded_text(value["etag"], 512), code)
    observations = {
        "policy_sha256": fingerprint(raw),
        "policy_version": version,
        "direct_unconditional_accessor": False,
        "direct_custom_role_observed": False,
        "direct_condition_sha256": [],
    }
    if "etag" in value:
        observations["etag_sha256"] = fingerprint(value["etag"].encode())
    member_count = 0
    for binding in bindings:
        require(object_shape(binding, ("role", "members"), ("condition",)), code)
        role, members = binding["role"], binding["members"]
        require(
            bounded_text(role, 512)
            and re.fullmatch(
                r"(?:roles/|(?:projects|organizations)/[A-Za-z0-9_-]+/roles/)[A-Za-z0-9_.-]+",
                role,
            ),
            code,
        )
        require(
            type(members) is list
            and 0 < len(members) <= 1500
            and all(bounded_text(member, 1024) for member in members)
            and len(set(members)) == len(members),
            code,
        )
        member_count += len(members)
        require(member_count <= 1500, code)
        if "condition" in binding:
            condition = binding["condition"]
            require(
                version == 3
                and object_shape(condition, ("expression",), ("title", "description", "location"))
                and bounded_text(condition["expression"], 8192)
                and all(bounded_text(item, 8192, empty=True) for item in condition.values()),
                code,
            )
        if "serviceAccount:" + DEPLOYER not in members:
            continue
        if "condition" in binding:
            observations["direct_condition_sha256"].append(
                fingerprint(encoded(binding["condition"]))
            )
        elif role == "roles/secretmanager.secretAccessor":
            observations["direct_unconditional_accessor"] = True
        if not role.startswith("roles/"):
            observations["direct_custom_role_observed"] = True
    observations["direct_condition_sha256"] = sorted(set(observations["direct_condition_sha256"]))
    require(len(observations["direct_condition_sha256"]) <= 64, code)
    return observations


def encryption(value, code):
    require(
        object_shape(value, ("kmsKeyVersionName",))
        and bounded_text(value["kmsKeyVersionName"], 1024),
        code,
    )


def version_observation(raw):
    code = "VERSION_SCHEMA_UNRESOLVED"
    value = decode(raw, code)
    require(
        object_shape(
            value,
            ("name", "state"),
            (
                "createTime",
                "destroyTime",
                "scheduledDestroyTime",
                "etag",
                "replicationStatus",
                "customerManagedEncryption",
                "clientSpecifiedPayloadChecksum",
            ),
        ),
        code,
    )
    require(
        type(value["name"]) is str
        and value["name"]
        in {
            f"projects/{project}/secrets/{SECRET}/versions/1"
            for project in (PROJECT, PROJECT_NUMBER)
        },
        code,
    )
    require(value["state"] in ("ENABLED", "DISABLED", "DESTROYED"), code)
    for key in ("createTime", "destroyTime", "scheduledDestroyTime"):
        if key in value:
            require(
                bounded_text(value[key], 50)
                and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,9})?Z", value[key]),
                code,
            )
    if "clientSpecifiedPayloadChecksum" in value:
        require(type(value["clientSpecifiedPayloadChecksum"]) is bool, code)
    if "customerManagedEncryption" in value:
        encryption(value["customerManagedEncryption"], code)
    if "replicationStatus" in value:
        replication = value["replicationStatus"]
        require(
            type(replication) is dict
            and len(replication) == 1
            and replication.keys() <= {"automatic", "userManaged"},
            code,
        )
        if "automatic" in replication:
            entries = [replication["automatic"]]
            required = ()
        else:
            require(object_shape(replication["userManaged"], ("replicas",)), code)
            entries = replication["userManaged"]["replicas"]
            required = ("location",)
        require(type(entries) is list and 0 < len(entries) <= 32, code)
        for entry in entries:
            require(object_shape(entry, required, ("customerManagedEncryption",)), code)
            if "location" in entry:
                require(bounded_text(entry["location"], 128), code)
            if "customerManagedEncryption" in entry:
                encryption(entry["customerManagedEncryption"], code)
    result = {"version": 1, "state": value["state"]}
    if "etag" in value:
        require(bounded_text(value["etag"], 512), code)
        result["etag_sha256"] = fingerprint(value["etag"].encode())
    return result


def metadata_observation(vector, token):
    operation, method, host, path, body, cap = vector
    data = wire(method, host, path, body, cap, token)
    observation = (
        version_observation(data) if operation == "VERSION_METADATA" else policy_observation(data)
    )
    return {"response_bytes": len(data), **observation}


def directory(value, code, *, private=False):
    root = Path(value)
    require(root.is_absolute() and root.resolve() == root, code)
    result = root.lstat()
    require(
        stat.S_ISDIR(result.st_mode)
        and result.st_uid == os.getuid()
        and (not private or stat.S_IMODE(result.st_mode) == 0o700),
        code,
    )
    return root


def context(env):
    sha, run = env.get("GITHUB_SHA", ""), env.get("GITHUB_RUN_ID", "")
    require(
        env.get("GITHUB_ACTIONS") == "true"
        and env.get("RUNNER_ENVIRONMENT") == "github-hosted"
        and env.get("RUNNER_OS") == "Linux"
        and env.get("RUNNER_ARCH") == "X64"
        and env.get("GITHUB_REPOSITORY") == REPO
        and env.get("GITHUB_REPOSITORY_ID") == str(REPO_ID)
        and env.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
        and env.get("GITHUB_REF") == "refs/heads/main"
        and env.get("GITHUB_RUN_ATTEMPT") == "1"
        and env.get("GITHUB_WORKFLOW_REF") == WORKFLOW
        and env.get("GITHUB_WORKFLOW_SHA") == sha
        and re.fullmatch(r"[a-f0-9]{40}", sha)
        and re.fullmatch(r"[1-9][0-9]{0,19}", run),
        "WORKFLOW_BINDING",
    )
    require(
        env.get("EXPECTED_PROJECT") == PROJECT
        and env.get("EXPECTED_WIF_ACCOUNT") == DEPLOYER
        and env.get("EXPECTED_WIF_PROVIDER") == PROVIDER,
        "TARGET_BINDING",
    )
    workspace = directory(env.get("GITHUB_WORKSPACE", ""), "WORKSPACE_BINDING")
    root = directory(env.get("RUNNER_TEMP", ""), "RUNNER_TEMP_BINDING")
    require(
        Path.cwd().resolve() == workspace and not root.is_relative_to(workspace),
        "WORKSPACE_BINDING",
    )
    return workspace, root / f"fl03-reader-secret-metadata-{run}-1"


def reject_overrides(env):
    keys = {key.lower() for key in env}
    require(not keys & FORBIDDEN_OVERRIDES, "ENV_OVERRIDE")
    for key in keys:
        require(
            not key.startswith(("cloudsdk_api_endpoint_overrides_", "cloudsdk_auth_"))
            or key == "cloudsdk_auth_credential_file_override",
            "ENV_OVERRIDE",
        )
    for key in (
        "CLOUDSDK_CORE_PROJECT",
        "CLOUDSDK_PROJECT",
        "GCLOUD_PROJECT",
        "GCP_PROJECT",
        "GOOGLE_CLOUD_PROJECT",
    ):
        require(key not in env or env[key] == PROJECT, "ENV_OVERRIDE")


def github_main(token, expected):
    raw = wire(
        "GET",
        "api.github.com",
        f"/repos/{REPO}/git/ref/heads/main",
        None,
        VERSION_BYTES,
        token,
        github=True,
    )
    body = decode(raw, "GITHUB_MAIN_UNRESOLVED")
    ref = body.get("object")
    require(
        body.get("ref") == "refs/heads/main"
        and type(ref) is dict
        and ref.get("type") == "commit"
        and ref.get("sha") == expected,
        "GITHUB_MAIN_DRIFT",
    )
    return True


def github_dispatch_history(token, env):
    raw = wire("GET", "api.github.com", HISTORY_PATH, None, VERSION_BYTES, token, github=True)
    code = "DISPATCH_HISTORY_UNRESOLVED"
    body = decode(raw, code)
    count, runs = body.get("total_count"), body.get("workflow_runs")
    require(type(count) is int and type(runs) is list, code)
    require(count == 1 and len(runs) == 1, "DISPATCH_HISTORY_NOT_SINGLE")
    run = runs[0]
    require(type(run) is dict, code)
    workflow_id = run.get("workflow_id")
    run_id = int(env["GITHUB_RUN_ID"])
    code = "DISPATCH_HISTORY_BINDING"
    require(
        type(workflow_id) is int
        and 0 < workflow_id < 10**20
        and type(run.get("id")) is int
        and run["id"] == run_id
        and run.get("url") == f"https://api.github.com{GITHUB_RUNS}/runs/{run_id}"
        and run.get("workflow_url") == f"https://api.github.com{GITHUB_RUNS}/workflows/{workflow_id}"
        and run.get("path") in (WORKFLOW_PATH, WORKFLOW_PATH + "@main", WORKFLOW_PATH + "@refs/heads/main")
        and run.get("head_branch") == "main"
        and run.get("head_sha") == env["GITHUB_SHA"]
        and run.get("event") == "workflow_dispatch"
        and type(run.get("run_attempt")) is int
        and run["run_attempt"] == 1
        and run.get("status") == "in_progress"
        and "conclusion" in run
        and run["conclusion"] is None,
        code,
    )
    for key in ("repository", "head_repository"):
        repo = run.get(key)
        require(
            type(repo) is dict
            and type(repo.get("id")) is int
            and repo["id"] == REPO_ID
            and repo.get("full_name") == REPO,
            code,
        )
    # A later run cannot pass if GitHub's history view omits an earlier run.
    require(
        type(run.get("run_number")) is int
        and run["run_number"] == 1
        and env.get("GITHUB_RUN_NUMBER") == "1",
        "DISPATCH_NOT_FIRST_RUN",
    )
    return workflow_id


def check_source(env, workspace):
    environ = {
        "PATH": "/usr/bin:/bin",
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
    }
    for args, expected in (
        (("rev-parse", "HEAD"), (env["GITHUB_SHA"] + "\n").encode()),
        (("status", "--porcelain=v1", "--untracked-files=no"), b""),
    ):
        value = run_command(("/usr/bin/git", *args), environ, 4096, SOURCE_SECONDS, cwd=workspace)
        require(value == expected, "CHECKOUT_DRIFT")
    token = env.get("GH_TOKEN", "")
    require(re.fullmatch(r"[A-Za-z0-9_.-]{1,2048}", token), "GITHUB_TOKEN_BINDING")
    require(
        watchdog(lambda: github_main(token, env["GITHUB_SHA"]), SOURCE_SECONDS), "GITHUB_MAIN_DRIFT"
    )
    workflow_id = watchdog(lambda: github_dispatch_history(token, env), SOURCE_SECONDS)
    return encoded({"sha": env["GITHUB_SHA"], "run_id": env["GITHUB_RUN_ID"], "workflow_id": workflow_id})


def binding(env, workspace):
    code = "WIF_CREDENTIAL_BINDING"
    paths = [env.get(key, "") for key in CREDENTIAL_KEYS]
    require(all(paths) and len(set(paths)) == 1, code)
    path = Path(paths[0])
    require(
        path.is_absolute()
        and path.parent == workspace
        and re.fullmatch(r"gha-creds-[a-f0-9]{16}\.json", path.name),
        code,
    )
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)

    def unchanged(info):
        return (
            info.st_dev,
            info.st_ino,
            info.st_size,
            info.st_mode,
            info.st_uid,
            info.st_gid,
            info.st_nlink,
            info.st_mtime_ns,
            info.st_ctime_ns,
        )

    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(stream.fileno())
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.getuid()
            and info.st_nlink == 1
            and not info.st_mode & 0o027
            and 0 < info.st_size <= TOKEN_BYTES,
            code,
        )
        raw = stream.read(TOKEN_BYTES + 1)
        after = os.fstat(stream.fileno())
        require(len(raw) == info.st_size and unchanged(after) == unchanged(info), code)
    doc = decode(raw, code)
    require(
        object_shape(
            doc,
            (
                "type",
                "audience",
                "token_url",
                "subject_token_type",
                "service_account_impersonation_url",
                "credential_source",
            ),
        ),
        code,
    )
    require(
        doc["type"] == "external_account"
        and doc["audience"] == "//iam.googleapis.com/" + PROVIDER
        and doc["token_url"] == "https://sts.googleapis.com/v1/token"
        and doc["subject_token_type"] == "urn:ietf:params:oauth:token-type:jwt"
        and doc["service_account_impersonation_url"]
        == f"https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/{DEPLOYER}:generateAccessToken",
        code,
    )
    source = doc["credential_source"]
    require(
        object_shape(source, ("url", "headers", "format"))
        and type(source["url"]) is str
        and len(source["url"]) <= 4096
        and env.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
        and source["headers"]
        == {"Authorization": "Bearer " + env["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]}
        and source["format"] == {"type": "json", "subject_token_field_name": "value"},
        code,
    )
    expected, actual = (
        urlsplit(env.get("ACTIONS_ID_TOKEN_REQUEST_URL", "")),
        urlsplit(source["url"]),
    )
    require(
        expected.scheme == "https"
        and expected.hostname
        and expected.hostname.endswith(".actions.githubusercontent.com")
        and expected.port in (None, 443)
        and not expected.username
        and not expected.password
        and not expected.fragment
        and not actual.fragment
        and len(expected.path) > 1
        and (actual.scheme, actual.netloc, actual.path)
        == (expected.scheme, expected.netloc, expected.path),
        code,
    )
    original_query = parse_qsl(expected.query, keep_blank_values=True, max_num_fields=16)
    actual_query = parse_qsl(actual.query, keep_blank_values=True, max_num_fields=16)
    require(
        not any(k == "audience" for k, _ in original_query)
        and actual_query
        == original_query + [("audience", "https://iam.googleapis.com/" + PROVIDER)],
        code,
    )
    return path, (*unchanged(info), fingerprint(raw))


def sdk_executable(env):
    code = "SDK_BINDING"
    cache = directory(env.get("RUNNER_TOOL_CACHE", ""), code)
    exe = shutil.which("gcloud", path=env.get("PATH", ""))
    require(exe and Path(exe).is_absolute(), code)
    path = Path(exe).resolve(strict=True)
    require(
        path.name == "gcloud"
        and path.is_relative_to(cache / "gcloud" / SDK)
        and path.is_file()
        and os.access(path, os.X_OK),
        code,
    )
    return path


def sdk_env(config, *, credential=None):
    environ = {
        "PATH": "/usr/bin:/bin",
        "CLOUDSDK_CONFIG": str(config),
        "CLOUDSDK_PYTHON": sys.executable,
        "XDG_CACHE_HOME": str(config),
        "CLOUDSDK_CORE_PROJECT": PROJECT,
        "CLOUDSDK_CORE_DISABLE_PROMPTS": "true",
        "CLOUDSDK_CORE_DISABLE_FILE_LOGGING": "true",
        "CLOUDSDK_CORE_DISABLE_USAGE_REPORTING": "true",
        "CLOUDSDK_CORE_LOG_HTTP": "false",
        "CLOUDSDK_COMPONENT_MANAGER_DISABLE_UPDATE_CHECK": "true",
        "CLOUDSDK_CORE_SHOULD_PROMPT_TO_ENABLE_API": "false",
    }
    if credential is not None:
        environ["CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE"] = str(credential)
    return environ


def check_sdk(exe, config, workspace):
    raw = run_command(
        (str(exe), "version", "--format=json"),
        sdk_env(config),
        TOKEN_BYTES,
        SOURCE_SECONDS,
        cwd=workspace,
    )
    require(
        decode(raw, "SDK_VERSION_UNRESOLVED").get("Google Cloud SDK") == SDK, "SDK_VERSION_DIFFERS"
    )


def read_token(exe, config, workspace, credential):
    raw = run_command(
        (str(exe), "auth", "print-access-token", "--quiet"),
        sdk_env(config, credential=credential),
        TOKEN_BYTES,
        AUTH_SECONDS,
        cwd=workspace,
    )
    require(re.fullmatch(rb"[A-Za-z0-9._~+/=-]{1,16383}\n?", raw), "TOKEN_OUTPUT_INVALID")
    return raw.rstrip(b"\n").decode("ascii")


def exclusive_write(path, data):
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())


def cleanup_sdk(root):
    try:
        directory(str(root), "CLEANUP_UNCERTAIN", private=True)
    except FileNotFoundError:
        return "SDK_DIRECTORY_ABSENT"
    config = root / "sdk"
    try:
        directory(str(config), "CLEANUP_UNCERTAIN", private=True)
    except FileNotFoundError:
        return "SDK_DIRECTORY_ABSENT"
    require(shutil.rmtree.avoids_symlink_attacks, "CLEANUP_UNCERTAIN")
    shutil.rmtree(config)
    try:
        config.lstat()
    except FileNotFoundError:
        return "SDK_DIRECTORY_REMOVED"
    raise Stop("CLEANUP_UNCERTAIN")


def create_attempt(env, workspace, root):
    reject_overrides(env)
    require(not any(env.get(key) for key in CREDENTIAL_KEYS), "PREAUTH_CREDENTIAL_PRESENT")
    require(sys.version_info[:3] == PYTHON, "PYTHON_VERSION_DIFFERS")
    root.mkdir(mode=0o700)
    exclusive_write(root / "preauth", check_source(env, workspace))


def diagnose(env, workspace, root):
    # Reserve before token acquisition. Collision preserves previous state.
    directory(str(root), "ATTEMPT_DIRECTORY_UNAVAILABLE", private=True)
    require(not os.path.lexists(root / "receipt.json"), "RECEIPT_COLLISION")
    exclusive_write(root / "started", b"attempt-1\n")
    config = root / "sdk"
    result = {
        "schema_version": 1,
        "operation": "FL03_READER_SECRET_METADATA",
        "run_id": env["GITHUB_RUN_ID"],
        "run_attempt": 1,
        "source_sha": env["GITHUB_SHA"],
        "repository": REPO,
        "project": PROJECT,
        "principal": DEPLOYER,
        "provider": PROVIDER,
        "secret": SECRET,
        "version": 1,
        "sdk_version": SDK,
        "transport": TRANSPORT,
        "status": "UNRESOLVED",
        "observation_complete": False,
        "role_and_ancestor_effects": "NOT_ESTABLISHED",
        "action_credential_cleanup": "STANDARD_ACTION_POST_AND_EPHEMERAL_RUNNER",
        "iam_repair_authorized": False,
        "reader_proved": False,
        "publication_permitted": False,
        "retry_allowed": False,
        "operations": [],
    }
    token = None
    try:
        reject_overrides(env)
        require(env.get("PREAUTH_OUTCOME") == "success", "PREAUTH_UNAVAILABLE")
        require(env.get("WIF_OUTCOME") == "success", "WIF_ACTION_UNAVAILABLE")
        fd = os.open(root / "preauth", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as marker:
            require(
                stat.S_ISREG(os.fstat(marker.fileno()).st_mode),
                "PREAUTH_BINDING",
            )
            preauth = marker.read(257)
        require(preauth == check_source(env, workspace), "PREAUTH_BINDING")
        initial = binding(env, workspace)
        exe = sdk_executable(env)
        config.mkdir(mode=0o700)
        check_sdk(exe, config, workspace)
        require(binding(env, workspace) == initial, "WIF_CREDENTIAL_DRIFT")
        token = read_token(exe, config, workspace, initial[0])
        result["sdk_cleanup"] = cleanup_sdk(root)
        for vector in METADATA:
            require(binding(env, workspace) == initial, "WIF_CREDENTIAL_DRIFT")
            record = {
                "operation": vector[0],
                "max_wire_attempts": 1,
                "deadline_seconds": CHILD_SECONDS,
                "response_max_bytes": vector[-1],
            }
            result["operations"].append(record)
            try:
                observation = watchdog(lambda: metadata_observation(vector, token), CHILD_SECONDS)
            except Stop as exc:
                record["status"] = str(exc)
                raise
            except Exception:
                record["status"] = "TRANSPORT_UNAVAILABLE"
                raise Stop("TRANSPORT_UNAVAILABLE") from None
            if observation.get("direct_condition_sha256") or observation.get(
                "direct_custom_role_observed"
            ):
                record.update(status="DIRECT_EFFECT_UNRESOLVED", observation=observation)
                raise Stop("DIRECT_EFFECT_UNRESOLVED")
            record.update(status="METADATA_OBSERVED", observation=observation)
        result.update(observation_complete=True, terminal_reason="EFFECTIVE_ACCESS_UNRESOLVED")
    except Stop as exc:
        result["terminal_reason"] = str(exc)
    except Exception:
        result["terminal_reason"] = "LAUNCHER_UNAVAILABLE"
    finally:
        token = None
        try:
            cleanup = cleanup_sdk(root)
            result.setdefault("sdk_cleanup", cleanup)
        except (OSError, Stop):
            result.update(
                observation_complete=False,
                terminal_reason="CLEANUP_UNCERTAIN",
                sdk_cleanup="CLEANUP_UNCERTAIN",
            )
    exclusive_write(root / "receipt.json", encoded(result) + b"\n")
    return result["observation_complete"]


def main():
    os.umask(0o077)
    env = os.environ
    try:
        workspace, root = context(env)
        if sys.argv[1:] == ["--check-source"]:
            create_attempt(env, workspace, root)
            return 0
        if sys.argv[1:] == ["--cleanup"]:
            cleanup_sdk(root)
            return 0
        require(not sys.argv[1:], "UNEXPECTED_ARGUMENT")
        return 0 if diagnose(env, workspace, root) else 1
    except Stop as exc:
        print(str(exc), file=sys.stderr)
    except Exception:
        print("LAUNCHER_UNAVAILABLE", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
