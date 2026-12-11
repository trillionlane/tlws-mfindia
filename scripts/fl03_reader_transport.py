"""Bounded existing serving-reader transport. No CLI, provisioning or retry.

Historical audit_dev.py is a source-design reference, NOT current execution
approval. Callers need separately reviewed source and live read authority.
"""

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import select
import socket
import stat
import subprocess
from time import monotonic

import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row

import prepare_fl03_release as p

INSTANCE = "trillionlane-dev:asia-south1:tlws-mf-data-dev"
PROJECT, DATABASE, ROLE = "trillionlane-dev", "mfdataindia", "mfdata_verified_reader"
SECRET, VERSION = "tlws-mf-review-read-dsn-dev", "1"
ACCOUNT, CONFIGURATION = "trillionlaneassetmanagement@gmail.com", "codex-dev-observer"
GCLOUD = "/Users/deviojha/google-cloud-sdk/bin/gcloud"
PROXY = "/Users/deviojha/google-cloud-sdk/bin/cloud-sql-proxy"
PROXY_SHA256 = "e02f9b62532e70dbb0045c6a8ee3bb7d725c666ddef5eb7b10ed9bf65701cd9c"
HISTORICAL_AUDIT_SHA256 = "5576469688118f6a5417e7c0a5d89cdc9058b340362c74785b681813c602250e"
MOUNT = "/cloudsql/" + INSTANCE
SOCKET = MOUNT + "/.s.PGSQL.5432"


def serving_binding(snapshot):
    service = snapshot["service"]
    p.require(service["name"] == p.SERVICE and service.get("etag")
              and service["generation"] == service["observedGeneration"]
              and service["terminalCondition"].get("state") == "CONDITION_SUCCEEDED"
              and not service.get("reconciling"), "FL03_READER_SERVICE_DIFFERS")
    p.validate_runtime(service["template"])
    p.validate_predecessor(snapshot)
    traffic = p.allocations(service["traffic"])
    p.require(traffic == p.allocations(service["trafficStatuses"])
              and [(r, n) for r, _, n in traffic if n] == [(p.PREDECESSOR, 100)],
              "FL03_READER_SERVING_REVISION_DIFFERS")
    p.require(service["template"]["revision"].rsplit("/", 1)[-1] == p.PREDECESSOR,
              "FL03_READER_SERVING_REVISION_DIFFERS")
    container = service["template"]["containers"][0]
    ref = next(x for x in container["env"] if x["name"] == "MFDATAINDIA_DSN")
    p.require(ref == {"name": "MFDATAINDIA_DSN", "valueSource": {
        "secretKeyRef": {"secret": SECRET, "version": VERSION}}}, "FL03_READER_SECRET_BINDING_DIFFERS")
    p.require(any(INSTANCE in v.get("cloudSqlInstance", {}).get("instances", [])
                  for v in service["template"].get("volumes", [])), "FL03_READER_TARGET_DIFFERS")
    return {"template_sha256": p.fingerprint(service["template"]),
            "serving_revision": p.PREDECESSOR, "secret_version": VERSION,
            "secret_binding_sha256": p.fingerprint(ref)}


def environment():
    # Use the same named existing operator as the metadata/OCI collector. Do not
    # inherit an alternate token, credential file or impersonation override.
    result = {k: os.environ[k] for k in ("HOME", "PATH", "TMPDIR") if k in os.environ}
    result.update(CLOUDSDK_ACTIVE_CONFIG_NAME=CONFIGURATION, CLOUDSDK_CORE_ACCOUNT=ACCOUNT,
                  CLOUDSDK_CORE_PROJECT=PROJECT, CLOUDSDK_CORE_DISABLE_PROMPTS="1")
    return result


def secret_command(operation, window):
    p.require(operation in {"describe", "access"}, "FL03_READER_COMMAND_DENIED")
    args = [GCLOUD, "--configuration=" + CONFIGURATION, "--account=" + ACCOUNT,
            "--project=" + PROJECT, "secrets", "versions", operation, VERSION,
            "--secret=" + SECRET]
    if operation == "describe":
        args.append("--format=value(state)")
    result = subprocess.run(args, capture_output=True, timeout=window.remaining(30),
                            env=environment())
    p.require(result.returncode == 0 and not result.stderr.strip()
              and 0 < len(result.stdout) <= 8192, "FL03_EXISTING_READER_ACCESS_UNAVAILABLE")
    return result.stdout


def parameters(window):
    p.require(secret_command("describe", window).strip() == b"ENABLED",
              "FL03_READER_SECRET_DISABLED")
    raw = secret_command("access", window)
    try:
        args = conninfo_to_dict(raw.decode().strip())
    finally:
        del raw
    # No libpq service/passfile/options/hostaddr/multiple targets or arbitrary
    # startup settings from the secret. Preserve only the exact existing login.
    p.require(set(args) <= {"host", "port", "dbname", "user", "password", "sslmode"}
              and args.get("host") == MOUNT and args.get("dbname") == DATABASE
              and args.get("user") == ROLE and args.get("password")
              and args.get("port", "5432") == "5432"
              and args.get("sslmode", "disable") == "disable", "FL03_READER_DSN_DIFFERS")
    return args


def mounted():
    try:
        info = os.lstat(SOCKET)
    except FileNotFoundError:
        # An existing but malformed mount is not permission to fall back.
        p.require(not os.path.lexists(MOUNT), "FL03_READER_MOUNT_INVALID")
        return False
    p.require(stat.S_ISSOCK(info.st_mode) and not Path(MOUNT).is_symlink(),
              "FL03_READER_MOUNT_INVALID")
    return True


def proxy_binary():
    path = Path(PROXY)
    info = path.lstat()
    p.require(stat.S_ISREG(info.st_mode) and not info.st_mode & 0o022
              and info.st_mode & stat.S_IXUSR and info.st_uid == os.getuid()
              and info.st_size <= 64 * 1024 * 1024, "FL03_EXISTING_PROXY_BINARY_DIFFERS")
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while block := source.read(1024 * 1024):
            digest.update(block)
    p.require(digest.hexdigest() == PROXY_SHA256, "FL03_EXISTING_PROXY_BINARY_DIFFERS")


def loopback_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def ready(process, window):
    deadline, seen = monotonic() + min(25, window.remaining(25)), b""
    while monotonic() < deadline:
        window.remaining()
        p.require(process.poll() is None, "FL03_LOCAL_READER_PROXY_EXITED")
        if select.select([process.stdout], [], [], min(.2, max(0, deadline - monotonic())))[0]:
            block = os.read(process.stdout.fileno(), 4096)
            p.require(block and len(seen) + len(block) <= 65536, "FL03_LOCAL_READER_PROXY_UNAVAILABLE")
            seen += block
            if b"ready for new connections" in seen.lower():
                return
    raise p.ReleaseError("FL03_LOCAL_READER_PROXY_NOT_READY")


class Lease:
    def __init__(self):
        self.connection = self.process = None
        self.host, self.port, self.mode = MOUNT, "5432", "MOUNTED"
        self.proof = {}

    def cleanup(self):
        errors = []
        if self.connection is not None:
            try:
                self.connection.close()
                p.require(self.connection.closed, "FL03_DB_CLEANUP_UNCERTAIN")
            except Exception:
                errors.append("connection")
        if self.process is not None:
            try:
                if self.process.poll() is None:
                    self.process.terminate()
                    try:
                        self.process.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        self.process.kill()
                        self.process.wait(timeout=3)
                p.require(self.process.poll() is not None, "FL03_PROXY_CLEANUP_UNCERTAIN")
            except Exception:
                errors.append("proxy")
            finally:
                try:
                    if self.process.stdout is not None:
                        self.process.stdout.close()
                except Exception:
                    errors.append("proxy_output")
        p.require(not errors, "FL03_READER_CLEANUP_UNCERTAIN")
        self.proof.update(connection_closed=self.connection is None or self.connection.closed,
                          proxy_stopped=self.process is None or self.process.poll() is not None)


@contextmanager
def acquire(snapshot, window, *, allow_local_proxy=False):
    """One connection/identity. Explicit local selection; no failed-connect fallback."""
    lease, args = Lease(), {}
    try:
        binding = serving_binding(snapshot)
        p.require(not any(k.startswith("PG") and v for k, v in os.environ.items()),
                  "FL03_READER_LIBPQ_ENVIRONMENT_DIFFERS")
        has_mount = mounted()
        p.require(has_mount or allow_local_proxy is True, "FL03_EXISTING_READER_TRANSPORT_REQUIRED")
        args = parameters(window)
        if not has_mount:
            proxy_binary()
            lease.host, lease.port, lease.mode = "127.0.0.1", str(loopback_port()), "LOCAL_AUTH_PROXY"
            lease.process = subprocess.Popen(
                [PROXY, "--gcloud-auth", "--address=127.0.0.1", "--port=" + lease.port,
                 "--max-connections=1", "--structured-logs", INSTANCE],
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=environment())
            ready(lease.process, window)
        args.update(host=lease.host, port=lease.port, sslmode="disable", gssencmode="disable",
                    connect_timeout=max(1, int(window.remaining(8))),
                    application_name="mfdata-fl03-projection-readonly-v1",
                    options="-c default_transaction_read_only=on -c statement_timeout=5000 -c lock_timeout=1000 -c transaction_timeout=15000")
        lease.connection = psycopg.connect(**args, autocommit=True, row_factory=dict_row)
        args.clear()
        info = lease.connection.info
        p.require(info.host == lease.host and str(info.port) == lease.port
                  and info.dbname == DATABASE and info.user == ROLE,
                  "FL03_READER_CONNECTION_DIFFERS")
        p.require(lease.process is None or lease.process.poll() is None, "FL03_LOCAL_READER_PROXY_EXITED")
        window.remaining()
        lease.proof.update(binding, mode=lease.mode, instance=INSTANCE, database=DATABASE,
                           reader=ROLE, history_reference_sha256=HISTORICAL_AUDIT_SHA256,
                           producer_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
                           evidence="FRESH_SERVING_CONFIG_CONNECTION_NOT_POOLED_SESSION",
                           connection_attempts=1, proxy_attempts=int(lease.process is not None),
                           proxy_binary_sha256=PROXY_SHA256 if lease.process is not None else None)
        yield lease
    except Exception as error:
        # Driver/subprocess errors may contain a password/DSN/command. Emit only
        # our fixed code, without chaining the original exception into a trace.
        code = str(error) if type(error) is p.ReleaseError else "FL03_READER_TRANSPORT_UNAVAILABLE"
        raise p.ReleaseError(code) from None
    finally:
        args.clear()
        lease.cleanup()
