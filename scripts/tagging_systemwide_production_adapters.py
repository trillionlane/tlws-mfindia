"""Closed native adapters. No production capture/writer profile or live action enrolled."""

from contextlib import contextmanager
import errno
import ctypes
import hashlib
import os
import re
import select
import signal
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
import psycopg
from psycopg.conninfo import conninfo_to_dict
from psycopg.rows import dict_row
import requests
from mfdataindia.tagging import current_status as status
from mfdataindia.tagging import run_authority as a
from mfdataindia.tagging import systemwide_runtime as r

CAPTURE_PROFILE = None
PRIVATE_WRITER_PROFILE = None
READER_TEMP_ROOT = Path("/private/tmp")
SDK = Path("/Users/deviojha/google-cloud-sdk/bin")
ADMIN = "admin@trillionlane.in"
INSTANCE = "trillionlane-dev:asia-south1:tlws-mf-data-dev"
HELPER = Path("/Users/deviojha/projects/codex/local-tools/mfdata-local-api.py")
HELPER_SHA = "34aa7a949c3771951075aee1d1e4598db37f0d42e5195a7a096080fb46b99ef2"
PROXY_SHA = "e02f9b62532e70dbb0045c6a8ee3bb7d725c666ddef5eb7b10ed9bf65701cd9c"
API_ORIGIN = "https://tlws-mf-data-dev-kazxufb4wa-el.a.run.app"
SERVICE = "tlws-mf-data-dev"


def _native_observer_ready():
    r.require(signal.getsignal(signal.SIGCHLD) == signal.SIG_DFL, "NATIVE_CHILD_REAPER_CONFIG")
    if hasattr(os, "waitid"):
        r.require(hasattr(os, "WNOWAIT"), "NATIVE_CHILD_OBSERVER_UNSUPPORTED")
        return
    # Verified against the installed Darwin SDK: siginfo_t104B, si_signo at0;
    # first four ints at0/4/8/12 are read from a zeroed256B buffer.
    r.require(
        sys.platform == "darwin"
        and os.uname().release == "25.5.0"
        and ctypes.sizeof(ctypes.c_int) == 4
        and ctypes.sizeof(ctypes.c_void_p) == 8
        and (os.P_PID, os.WNOHANG, os.WEXITED, os.WNOWAIT, signal.SIGCHLD) == (1, 1, 4, 32, 20),
        "NATIVE_CHILD_ABI_UNSUPPORTED",
    )
    r.require(hasattr(ctypes.CDLL(None), "waitid"), "NATIVE_CHILD_OBSERVER_UNSUPPORTED")


def _native_unreaped_exit(process):
    r.require(process.returncode is None, "NATIVE_CHILD_ALREADY_REAPED")
    _native_observer_ready()
    try:
        if hasattr(os, "waitid"):
            observed = os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            if observed is None:
                return False
            r.require(
                observed.si_pid == process.pid
                and observed.si_signo == signal.SIGCHLD
                and observed.si_code in {1, 2, 3},
                "NATIVE_CHILD_EVENT_BINDING",
            )
            return True
        info = ctypes.create_string_buffer(256)
        waitid = ctypes.CDLL(None, use_errno=True).waitid
        waitid.argtypes = [ctypes.c_int, ctypes.c_uint, ctypes.c_void_p, ctypes.c_int]
        waitid.restype = ctypes.c_int
        status = waitid(
            os.P_PID, process.pid, ctypes.byref(info), os.WEXITED | os.WNOHANG | os.WNOWAIT
        )
        if status != 0:
            r.require(ctypes.get_errno() != errno.ECHILD, "NATIVE_CHILD_OWNERSHIP_LOST")
            raise ValueError("NATIVE_CHILD_OBSERVATION")
        signo, event_errno, code, pid = (
            ctypes.c_int.from_buffer(info, offset).value for offset in (0, 4, 8, 12)
        )
        if signo == 0:
            r.require((event_errno, code, pid) == (0, 0, 0), "NATIVE_CHILD_EVENT_BINDING")
            return False
        r.require(
            signo == signal.SIGCHLD
            and event_errno == 0
            and pid == process.pid
            and code in {1, 2, 3},
            "NATIVE_CHILD_EVENT_BINDING",
        )
        return True
    except ChildProcessError:
        raise ValueError("NATIVE_CHILD_OWNERSHIP_LOST") from None


def _native_group_live(pgid):
    # Fixed read-only metadata probe, independent of any capture route. It has
    # no descendants; its own cleanup signals only its retained direct PID.
    process = subprocess.Popen(
        ["/bin/ps", "-axo", "pgid=,stat="],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        bufsize=0,
        start_new_session=True,
    )
    raw, deadline = bytearray(), time.monotonic() + 5
    try:
        while True:
            remaining = deadline - time.monotonic()
            r.require(remaining > 0, "NATIVE_GROUP_SNAPSHOT_TIMEOUT")
            readable, _, _ = select.select([process.stdout], [], [], remaining)
            r.require(readable, "NATIVE_GROUP_SNAPSHOT_TIMEOUT")
            chunk = os.read(process.stdout.fileno(), min(65536, 1048577 - len(raw)))
            raw.extend(chunk)
            r.require(len(raw) <= 1048576, "NATIVE_GROUP_SNAPSHOT_BOUND")
            if not chunk:
                break
        r.require(
            process.wait(timeout=max(0.01, deadline - time.monotonic())) == 0,
            "NATIVE_GROUP_SNAPSHOT_STOP",
        )
    finally:
        try:
            if process.returncode is None:
                if not _native_unreaped_exit(process):
                    os.kill(process.pid, signal.SIGKILL)
                process.wait(timeout=2)
        finally:
            process.stdout.close()
    r.require(type(pgid) is int and 0 < pgid <= 2147483647, "NATIVE_GROUP_SNAPSHOT_PGID")
    r.require(
        isinstance(raw, (bytes, bytearray)) and raw and raw.endswith(b"\n"),
        "NATIVE_GROUP_SNAPSHOT_INCOMPLETE",
    )
    r.require(
        not any(
            separator in raw
            for separator in (
                b"\r",
                b"\v",
                b"\f",
                b"\x1c",
                b"\x1d",
                b"\x1e",
                b"\x85",
                b"\xe2\x80\xa8",
                b"\xe2\x80\xa9",
            )
        ),
        "NATIVE_GROUP_SNAPSHOT_SEPARATOR",
    )
    live = False
    for line in raw[:-1].split(b"\n"):
        fields = line.split()
        # Only a complete ASCII decimal PGID can prove a row unrelated.
        r.require(fields and re.fullmatch(rb"[0-9]{1,10}", fields[0]), "NATIVE_GROUP_SNAPSHOT_PGID")
        row_pgid = int(fields[0])
        r.require(row_pgid <= 2147483647, "NATIVE_GROUP_SNAPSHOT_PGID")
        if row_pgid != pgid:
            continue
        r.require(
            len(fields) == 2 and re.fullmatch(rb"[A-Za-z+<>0-9-]+", fields[1]),
            "NATIVE_GROUP_SNAPSHOT_TARGET",
        )
        if not fields[1].startswith(b"Z"):
            live = True
    return live


def _native_failure_cleanup(process):
    if process.returncode is not None:
        return  # A reaped child cannot anchor a numeric PGID; never signal it.
    blocked = signal.pthread_sigmask(
        signal.SIG_BLOCK, {signal.SIGALRM, signal.SIGTERM, signal.SIGINT}
    )
    try:
        _native_unreaped_exit(process)  # ECHILD/unknown ownership stops before signalling.
        for signum in (signal.SIGTERM, signal.SIGKILL):
            _native_unreaped_exit(process)
            try:
                os.killpg(process.pid, signum)
            except ProcessLookupError:
                pass
            except PermissionError:
                r.require(not _native_group_live(process.pid), "NATIVE_GROUP_SIGNAL_DENIED")
            if signum == signal.SIGTERM:
                deadline = time.monotonic() + 0.2
                while not _native_unreaped_exit(process) and time.monotonic() < deadline:
                    time.sleep(0.01)
        process.wait(timeout=2)  # Single final reap; no signal follows.
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, blocked)


def bounded_process(argv, cap, timeout):
    """Drain at most cap+1 bytes; never communicate()/buffer an unbounded child."""
    r.require(
        type(cap) is int
        and 0 < cap <= 4194304
        and type(timeout) in (int, float)
        and 0 < timeout <= 30,
        "NATIVE_PROCESS_LIMIT",
    )
    _native_observer_ready()
    process = subprocess.Popen(
        argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0, start_new_session=True
    )
    deadline = time.monotonic() + timeout
    chunks, size, failed = [], 0, True
    try:
        while True:
            remaining = deadline - time.monotonic()
            r.require(remaining > 0, "NATIVE_PROCESS_TIMEOUT")
            readable, _, _ = select.select([process.stdout], [], [], remaining)
            r.require(bool(readable), "NATIVE_PROCESS_TIMEOUT")
            chunk = os.read(process.stdout.fileno(), min(65536, cap - size + 1))
            if not chunk:
                break
            size += len(chunk)
            r.require(size <= cap, "NATIVE_PROCESS_BOUND")
            chunks.append(chunk)
        remaining = deadline - time.monotonic()
        r.require(remaining > 0, "NATIVE_PROCESS_TIMEOUT")
        try:
            status = process.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            raise ValueError("NATIVE_PROCESS_TIMEOUT") from None
        failed = False
        return subprocess.CompletedProcess(argv, status, b"".join(chunks))
    finally:
        try:
            if failed:
                _native_failure_cleanup(process)
        finally:
            process.stdout.close()


def command(argv, cap=4194304):
    # argv is formed solely by fixed call sites below; never a user/dispatch command.
    value = bounded_process(argv, cap, 30)
    r.require(value.returncode == 0, "NATIVE_COMMAND_STOP")
    return value.stdout


def account(email):
    r.require(
        not any(
            k.startswith("CLOUDSDK_AUTH_")
            or k in {"GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_GHA_CREDS_PATH"}
            for k in os.environ
        ),
        "NATIVE_AUTH_OVERRIDE",
    )
    for setting in (
        "auth/impersonate_service_account",
        "auth/credential_file_override",
        "auth/access_token_file",
    ):
        value = (
            command([str(SDK / "gcloud"), "config", "get-value", setting], 1024).decode().strip()
        )
        r.require(value in {"", "(unset)"}, "NATIVE_AUTH_CONFIGURATION")
    # No --account override on ACTIVE discovery.
    raw = command(
        [str(SDK / "gcloud"), "auth", "list", "--filter=status:ACTIVE", "--format=value(account)"],
        1024,
    )
    r.require(raw.decode().strip() == email, "NATIVE_ACCOUNT")


def pinned(path, digest):
    info = path.lstat()
    r.require(
        not path.is_symlink()
        and stat.S_ISREG(info.st_mode)
        and not info.st_mode & 0o022
        and hashlib.sha256(path.read_bytes()).hexdigest() == digest,
        "NATIVE_SOURCE_PIN",
    )


DB_SUBSTAGES = frozenset(
    {
        "constructed",
        "attest",
        "directory",
        "reader-config",
        "proxy-start",
        "proxy-socket",
        "connect",
        "db-verification",
        "begin",
        "identity-query",
        "revision-query",
        "catalogue-query",
        "family-query",
        "snapshot-validation",
        "status-query",
        "tag-continuity-query",
    }
)


DB_READ_PHASES = frozenset({"execute", "fetch", "bound", "convert", "complete"})
DB_SQLSTATE_CATEGORIES = {
    "42501": "insufficient-privilege",
    "42703": "undefined-column",
    "42P01": "undefined-table",
    "57014": "query-cancelled",
    "55P03": "lock-unavailable",
    "25P02": "transaction-aborted",
    "25P04": "transaction-timeout",
    "08000": "connection-error",
    "08001": "connection-error",
    "08003": "connection-error",
    "08004": "connection-error",
    "08006": "connection-error",
    "08007": "connection-error",
    "08P01": "connection-error",
}
DB_SQL_CATEGORIES = frozenset(DB_SQLSTATE_CATEGORIES.values())


class ReaderConnection:
    def __init__(self, conn, owner=None):
        self.conn, self.owner = conn, owner

    def execute(self, sql):
        r.require(sql == "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY", "READ_ONLY_BEGIN")
        if self.owner is not None:
            self.owner.substage = "begin"
        self.conn.execute(sql)

    def read(self, sql, bound):
        r.require(
            sql
            in {
                a.IDENTITY_SQL,
                a.REVISION_SQL,
                a.source_evidence.CATALOGUE_SQL,
                a.source_evidence.FAMILY_SQL,
                status.STATUS_SQL,
            }
            and type(bound) is int
            and 0 < bound <= a.policy.MAX_FUNDS + 1,
            "CLOSED_SQL",
        )
        if self.owner is not None:
            self.owner.substage = {
                a.IDENTITY_SQL: "identity-query",
                a.REVISION_SQL: "revision-query",
                a.source_evidence.CATALOGUE_SQL: "catalogue-query",
                a.source_evidence.FAMILY_SQL: "family-query",
                status.STATUS_SQL: "status-query",
            }[sql]
        if self.owner is not None:
            self.owner.read_phase, self.owner.sql_category = "execute", "unknown"
        try:
            cursor = self.conn.execute(sql)
            if self.owner is not None:
                self.owner.read_phase = "fetch"
            rows = cursor.fetchmany(bound + 1)
            if self.owner is not None:
                self.owner.read_phase = "bound"
            r.require(len(rows) <= bound, "SQL_ROW_BOUND")
            if self.owner is not None:
                self.owner.read_phase = "convert"
            # psycopg UUIDs are normalized only in the two declared identity columns.
            result = [
                {
                    k: str(v) if k in {"family_id", "durable_family_id"} and v is not None else v
                    for k, v in dict(row).items()
                }
                for row in rows
            ]
            if self.owner is not None:
                self.owner.read_phase = "complete"
            return result
        except Exception as error:
            if self.owner is not None and isinstance(error, psycopg.Error):
                try:
                    state = error.sqlstate
                    category = (
                        DB_SQLSTATE_CATEGORIES.get(state, "unknown")
                        if type(state) is str
                        else "unknown"
                    )
                except Exception:
                    category = "unknown"
                self.owner.sql_category = category
            raise

    @contextmanager
    def tag_projection(self):
        """One fixed bounded server cursor; rows are never filtered out by size."""
        if self.owner is not None:
            self.owner.substage = "tag-continuity-query"
            self.owner.read_phase, self.owner.sql_category = "execute", "unknown"
        primary = None
        try:
            with self.conn.cursor(
                name="mfdata_t8_status_tags", row_factory=dict_row, withhold=False
            ) as cursor:
                try:
                    cursor.execute(status.TAG_SQL)

                    def rows():
                        count = total = 0
                        while True:
                            if self.owner is not None:
                                self.owner.read_phase = "fetch"
                            batch = cursor.fetchmany(status.TAG_FETCH)
                            r.require(
                                type(batch) is list and len(batch) <= status.TAG_FETCH,
                                "STATUS_TAG_BATCH",
                            )
                            if not batch:
                                break
                            batch_size = 0
                            for value in batch:
                                if self.owner is not None:
                                    self.owner.read_phase = "bound"
                                count += 1
                                r.require(count <= status.TAG_ROWS, "STATUS_TAG_BOUND")
                                row = dict(value)
                                r.require(
                                    set(row) == {"code", "dimension", "document_bytes", "document"}
                                    and type(row["document_bytes"]) is int
                                    and 0 < row["document_bytes"] <= status.TAG_DOCUMENT_CAP
                                    and type(row["dimension"]) is str
                                    and len(row["dimension"].encode()) <= 64
                                    and type(row["document"]) is dict,
                                    "STATUS_TAG_ROW",
                                )
                                if self.owner is not None:
                                    self.owner.read_phase = "convert"
                                clean = {k: row[k] for k in ("code", "dimension", "document")}
                                raw_size = len(r.canonical(clean)) + 1
                                batch_size, total = batch_size + raw_size, total + raw_size
                                r.require(
                                    raw_size <= status.TAG_ROW_CAP
                                    and batch_size <= status.TAG_BATCH_CAP
                                    and total <= status.TAG_CAP,
                                    "STATUS_TAG_BOUND",
                                )
                                yield clean
                        if self.owner is not None:
                            self.owner.read_phase = "complete"

                    yield rows()
                except BaseException as error:
                    primary = error
                    raise
            if primary is not None:
                raise primary
        except Exception as error:
            cleanup_error = error
            if primary is not None:
                error = primary
            if self.owner is not None and isinstance(error, psycopg.Error):
                try:
                    code = error.sqlstate
                    category = (
                        DB_SQLSTATE_CATEGORIES.get(code, "unknown")
                        if type(code) is str
                        else "unknown"
                    )
                except Exception:
                    category = "unknown"
                self.owner.sql_category = category
            if error is not cleanup_error:
                raise error from None
            raise

    def rollback(self):
        primary = sys.exc_info()[1]
        if self.owner is not None and primary is None:
            self.owner.substage = "snapshot-validation"
        try:
            self.conn.rollback()
        except Exception:
            if primary is None:
                raise


class LocalDB:
    def __init__(self, profile):
        r.require(profile is CAPTURE_PROFILE and type(profile) is dict, "CAPTURE_UNARMED")
        self.profile = profile
        self.substage = "constructed"
        self.read_phase = self.sql_category = "unknown"

    def attest(self):
        self.substage = "attest"
        account(ADMIN)
        pinned(SDK / "cloud-sql-proxy", PROXY_SHA)
        return self.profile["db_transport"]

    @contextmanager
    def connection(self):
        self.attest()
        self.substage = "directory"
        with tempfile.TemporaryDirectory(
            prefix="t8-private-reader-", dir=READER_TEMP_ROOT
        ) as directory:
            info = Path(directory).lstat()
            socket = Path(directory) / INSTANCE / ".s.PGSQL.5432"
            r.require(
                Path(directory).parent == READER_TEMP_ROOT
                and stat.S_ISDIR(info.st_mode)
                and not Path(directory).is_symlink()
                and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == 0o700
                and len(os.fsencode(socket)) <= 103,
                "PRIVATE_READER_DIRECTORY",
            )
            self.substage = "reader-config"
            raw = command(
                [
                    str(SDK / "gcloud"),
                    "secrets",
                    "versions",
                    "access",
                    "1",
                    "--secret=tlws-mf-review-read-dsn-dev",
                    "--account=" + ADMIN,
                    "--project=trillionlane-dev",
                ],
                8192,
            )
            dsn = conninfo_to_dict(raw.decode())
            del raw
            r.require(
                set(dsn) <= {"host", "port", "dbname", "user", "password", "sslmode"}
                and dsn.get("host") == "/cloudsql/" + INSTANCE
                and dsn.get("dbname") == "mfdataindia"
                and dsn.get("user") == "mfdata_verified_reader"
                and dsn.get("password")
                and dsn.get("port", "5432") == "5432"
                and dsn.get("sslmode", "disable") == "disable",
                "PRIVATE_READER_DSN",
            )
            self.substage = "proxy-start"
            process = subprocess.Popen(
                [
                    str(SDK / "cloud-sql-proxy"),
                    "--gcloud-auth",
                    "--unix-socket",
                    directory,
                    INSTANCE,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            try:
                self.substage = "proxy-socket"
                deadline = time.monotonic() + 20
                while not socket.exists():
                    r.require(
                        process.poll() is None and time.monotonic() < deadline, "PRIVATE_PROXY_STOP"
                    )
                    time.sleep(0.1)
                dsn.update(
                    host=str(socket.parent),
                    connect_timeout="8",
                    options="-c default_transaction_read_only=on -c statement_timeout=30000 -c lock_timeout=1000 -c transaction_timeout=120000",
                )
                self.substage = "connect"
                with psycopg.connect(**dsn, autocommit=True, row_factory=dict_row) as conn:
                    dsn.clear()
                    self.substage = "db-verification"
                    r.require(
                        conn.info.user == "mfdata_verified_reader"
                        and conn.info.dbname == "mfdataindia"
                        and conn.info.host == str(socket.parent),
                        "PRIVATE_READER_TARGET",
                    )
                    yield ReaderConnection(conn, self)
            finally:
                dsn.clear()
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class OwnedIAPAPI:
    """Own the retained native bridge; an ambient loopback listener never suffices."""

    def __init__(self, profile):
        r.require(
            profile is CAPTURE_PROFILE
            and type(profile) is dict
            and type(profile.get("serving_proof")) is dict
            and profile["serving_proof"],
            "API_PROFILE_UNARMED",
        )
        self.profile, self.pid = profile, None
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def __enter__(self):
        # Reuse an independently verified ALREADY RUNNING private bridge. Never
        # start gcloud compute ssh here: it can provision SSH metadata/keys.
        account(ADMIN)
        pinned(HELPER, HELPER_SHA)
        pinned(SDK / "cloud-run-proxy", self.profile["cloud_run_proxy_sha256"])
        pid = self.profile.get("existing_bridge_pid")
        r.require(type(pid) is int and pid > 0, "EXISTING_BRIDGE_REQUIRED")
        self.pid = pid
        owner = command(["/bin/ps", "-p", str(pid), "-o", "uid="], 1024).decode().strip()
        argv = command(["/bin/ps", "-p", str(pid), "-o", "command="], 4096).strip()
        r.require(
            owner == str(os.getuid()) and r.sha(argv) == self.profile["bridge_command_sha256"],
            "BRIDGE_SOURCE_IDENTITY",
        )
        self._serving()
        r.require(self._owned(), "AMBIENT_PORT_NOT_AUTHORITY")
        return self

    def __exit__(self, *_):
        # The existing route's owner retains lifecycle; do not kill unrelated services.
        self.pid = None

    def _owned(self):
        if self.pid is None:
            return False
        # No child argv/token is read. Only PID/PPID and listener owner are inspected.
        edges = command(["/bin/ps", "-axo", "pid=,ppid="], 1048576).decode().splitlines()
        descendants = {self.pid}
        pairs = [tuple(map(int, line.split())) for line in edges if len(line.split()) == 2]
        for _ in range(16):
            expanded = descendants | {pid for pid, parent in pairs if parent in descendants}
            if expanded == descendants:
                break
            descendants = expanded
        result = bounded_process(
            ["/usr/sbin/lsof", "-nP", "-iTCP:8085", "-sTCP:LISTEN", "-Fp"],
            16384,
            5,
        )
        r.require(result.returncode in (0, 1), "LISTENER_INCONCLUSIVE")
        owners = {
            int(line[1:])
            for line in result.stdout.decode().splitlines()
            if line.startswith("p") and line[1:].isdigit()
        }
        return result.returncode == 0 and bool(owners) and owners <= descendants

    def _serving(self):
        raw = command(
            [
                str(SDK / "gcloud"),
                "run",
                "services",
                "describe",
                SERVICE,
                "--region=asia-south1",
                "--project=trillionlane-dev",
                "--account=" + ADMIN,
                "--format=json",
            ]
        )
        value = r.decode(raw)
        proof = {
            "uid": value["metadata"]["uid"],
            "origin": value["status"]["url"],
            "traffic": value["status"]["traffic"],
            "ready_revision": value["status"]["latestReadyRevisionName"],
        }
        r.require(
            proof == self.profile["serving_proof"] and proof["origin"] == API_ORIGIN,
            "API_SERVING_DRIFT",
        )

    def attest(self):
        r.require(self._owned(), "AMBIENT_PORT_NOT_AUTHORITY")
        pinned(HELPER, HELPER_SHA)
        self._serving()
        return self.profile["api_transport"]

    def get(self, path, params, *, max_bytes, timeout):
        r.require(
            self._owned() and path in a.ROUTES and max_bytes == 2_000_000 and timeout == 30,
            "PRIVATE_API_SCOPE",
        )
        r.require(
            (path != a.ROUTES[2] and params == {})
            or (
                params.get("limit") == 50
                and set(params) <= {"limit", "cursor"}
                and (
                    "cursor" not in params
                    or type(params["cursor"]) is str
                    and 0 < len(params["cursor"]) <= 4096
                )
            ),
            "PRIVATE_API_QUERY",
        )
        url = "http://127.0.0.1:8085" + path + ("?" + urlencode(params) if params else "")
        with self.opener.open(
            Request(url, headers={"Accept": "application/json"}, method="GET"), timeout=timeout
        ) as response:
            r.require(response.status == 200 and response.url == url, "PRIVATE_API_RESPONSE")
            raw = response.read(max_bytes + 1)
        r.require(len(raw) <= max_bytes, "PRIVATE_API_BOUND")
        return raw


@contextmanager
def capture_adapters():
    p = CAPTURE_PROFILE
    r.require(type(p) is dict, "CAPTURE_UNARMED")
    with OwnedIAPAPI(p) as api:
        yield LocalDB(p), api


class NativePrivateWriter:
    """Only a separately nominated native private principal, never admin fallback."""

    def __init__(self, profile):
        r.require(
            profile is PRIVATE_WRITER_PROFILE
            and type(profile) is dict
            and type(profile.get("email")) is str
            and re.fullmatch(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+", profile["email"])
            and profile["email"] != ADMIN
            and not profile["email"].endswith("gserviceaccount.com"),
            "PRIVATE_WRITER_UNARMED",
        )
        self.profile, self.identity, self.http = profile, profile["email"], None
        self.token = None

    def __enter__(self):
        account(self.identity)
        raw = command(
            [
                str(SDK / "gcloud"),
                "auth",
                "print-access-token",
                "--account=" + self.identity,
                "--project=trillionlane-dev",
                "--quiet",
            ],
            16384,
        )
        self.token = raw.decode().strip()
        r.require(re.fullmatch(r"[A-Za-z0-9._~+/=-]{1,16384}", self.token), "PRIVATE_TOKEN_SHAPE")
        self.http = requests.Session()
        self.http.trust_env = False
        self.http.mount("https://", requests.adapters.HTTPAdapter(max_retries=0))
        return self

    def __exit__(self, *_):
        self.token = None
        if self.http is not None:
            self.http.close()

    def attest(self):
        return self.profile["transport"]

    def _call(self, method, url, params, **kwargs):
        r.require(method in {"GET", "POST"}, "PRIVATE_METHOD")
        p = self.profile
        object_url = (
            "https://storage.googleapis.com/storage/v1/b/"
            + p["bucket"]
            + "/o/"
            + quote(p["name"], safe="")
        )
        upload_url = "https://storage.googleapis.com/upload/storage/v1/b/" + p["bucket"] + "/o"
        if method == "POST":
            r.require(
                url == upload_url
                and params == {"uploadType": "multipart", "ifGenerationMatch": "0"},
                "PRIVATE_UPLOAD_SCOPE",
            )
            boundary = b"t8_closed_pack_boundary"
            body = kwargs.get("data")
            r.require(
                type(body) is bytes
                and kwargs.get("content_type")
                == "multipart/related; boundary=t8_closed_pack_boundary",
                "PRIVATE_MULTIPART",
            )
            prefix = (
                b"--"
                + boundary
                + b"\r\nContent-Type: application/json\r\n\r\n"
                + r.canonical({"name": p["name"], "temporaryHold": True})
                + b"\r\n--"
                + boundary
                + b"\r\nContent-Type: application/octet-stream\r\n\r\n"
            )
            suffix = b"\r\n--" + boundary + b"--\r\n"
            r.require(body.startswith(prefix) and body.endswith(suffix), "PRIVATE_OBJECT_NAME")
            raw = body[len(prefix) : -len(suffix)]
            r.require(
                len(raw) == p["size"] and r.sha(raw) == p["sha256"] and boundary not in raw,
                "PRIVATE_PACK_PIN",
            )
        else:
            r.require(
                url == object_url
                and set(params) in ({"generation"}, {"generation", "alt"})
                and type(params["generation"]) is str
                and params["generation"].isascii()
                and params["generation"].isdigit()
                and int(params["generation"]) > 0
                and params.get("alt", "media") == "media",
                "PRIVATE_GET_SCOPE",
            )
        r.require(kwargs.get("allow_redirects") is False, "PRIVATE_REDIRECT")
        content_type = kwargs.pop("content_type", None)
        headers = {"Authorization": "Bearer " + self.token}
        if content_type:
            headers["Content-Type"] = content_type
        return self.http.request(method, url, params=params, headers=headers, stream=True, **kwargs)

    def post(self, url, **kwargs):
        return self._call("POST", url, **kwargs)

    def get(self, url, **kwargs):
        return self._call("GET", url, **kwargs)


def private_writer():
    return NativePrivateWriter(PRIVATE_WRITER_PROFILE)
