"""One exact-instance WIF reader lease. No CLI, fallback, grants or data SQL."""

from contextlib import contextmanager
import base64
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
from psycopg.pq import TransactionStatus

import prepare_fl03_release as p
import fl03_preflight_phases as phases

INSTANCE = "trillionlane-dev:asia-south1:tlws-mf-data-dev"
SECRET = "projects/trillionlane-dev/secrets/tlws-mf-review-read-dsn-dev/versions/1"
CANONICAL_SECRET = (
    "projects/135678656281/secrets/tlws-mf-review-read-dsn-dev/versions/1"
)
ACCESS = "https://secretmanager.googleapis.com/v1/" + SECRET + ":access"
ROLE, DATABASE = "mfdata_verified_reader", "mfdataindia"
PROXY_SHA = "07d61ae3876cf51377317d87996927a97beee5d1210fd33ef6dbcd6a2d8b1185"
IDENTITY = """SELECT current_database() AS database, current_user::text AS principal,
session_user::text AS session, current_setting('transaction_read_only') AS read_only,
current_setting('transaction_isolation') AS isolation,
current_setting('statement_timeout') AS statement_timeout,
current_setting('lock_timeout') AS lock_timeout,
current_setting('transaction_timeout') AS transaction_timeout"""
EXPECTED = dict(
    database=DATABASE,
    principal=ROLE,
    session=ROLE,
    read_only="on",
    isolation="repeatable read",
    statement_timeout="5s",
    lock_timeout="1s",
    transaction_timeout="15s",
)


def parameters(doc):
    with phases.observe(phases.SECRET, diagnosis=phases.SECRET_ENVELOPE):
        p.require(
            type(doc) is dict
            and doc.get("name") in {SECRET, CANONICAL_SECRET}
            and set(doc) <= {"name", "payload"}
            and type(doc.get("payload")) is dict
            and set(doc["payload"]) <= {"data", "dataCrc32c"},
            "WIF_READER_SECRET_TARGET",
        )
        raw = base64.b64decode(doc["payload"]["data"], validate=True)
        p.require(0 < len(raw) <= 8192, "WIF_READER_SECRET_BOUND")
        try:
            text = raw.decode().strip()
        finally:
            del raw
    with phases.observe(phases.SECRET, diagnosis=phases.READER_DSN):
        try:
            value = conninfo_to_dict(text)
        finally:
            del text
        p.require(
            set(value) <= {"host", "port", "dbname", "user", "password", "sslmode"}
            and value.get("host") == "/cloudsql/" + INSTANCE
            and value.get("dbname") == DATABASE
            and value.get("user") == ROLE
            and value.get("password")
            and value.get("port", "5432") == "5432"
            and value.get("sslmode", "disable") == "disable",
            "WIF_READER_DSN_TARGET",
        )
        return value


def proxy_path(env):
    path = Path(env["RUNNER_TEMP"]) / "fl03-cloud-sql-proxy"
    info = path.lstat()
    p.require(
        path.parent.resolve() == Path(env["RUNNER_TEMP"]).resolve()
        and not path.is_symlink()
        and stat.S_ISREG(info.st_mode)
        and info.st_uid == os.getuid()
        and info.st_mode & stat.S_IXUSR
        and not info.st_mode & 0o022
        and info.st_size <= 64 * 1024 * 1024
        and hashlib.sha256(path.read_bytes()).hexdigest() == PROXY_SHA,
        "WIF_PROXY_PIN",
    )
    return path


def port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def ready(process, window):
    # Never open a readiness DB/socket connection. SDK/proxy output is transient.
    deadline, seen = monotonic() + window.remaining(20), b""
    while monotonic() < deadline:
        window.remaining()
        p.require(process.poll() is None, "WIF_PROXY_EXITED")
        if select.select([process.stdout], [], [], min(0.2, deadline - monotonic()))[0]:
            data = os.read(process.stdout.fileno(), 4096)
            p.require(
                data and len(seen) + len(data) <= 65536, "WIF_PROXY_STARTUP_BOUND"
            )
            seen += data
            if b"ready for new connections" in seen.lower():
                return
    raise p.ReleaseError("WIF_PROXY_NOT_READY")


class Lease:
    def __init__(self):
        self.connection = self.process = None
        self.proof = dict(
            connection_attempts=0, proxy_attempts=0, mode="RUNNER_WIF_PROXY"
        )

    def cleanup(self):
        errors = []
        if self.connection is not None:
            try:
                self.connection.close()
                if not self.connection.closed:
                    errors.append("connection")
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
                if self.process.poll() is None:
                    errors.append("proxy")
            except Exception:
                errors.append("proxy")
            finally:
                if self.process.stdout is not None:
                    self.process.stdout.close()
        self.proof.update(
            connection_closed=self.connection is None or self.connection.closed,
            proxy_stopped=self.process is None or self.process.poll() is not None,
        )
        p.require(not errors, "WIF_READER_CLEANUP_UNCERTAIN")


@contextmanager
def acquire(auth, window, env):
    lease, args = Lease(), {}
    try:
        auth.revalidate()
        with phases.observe(phases.BINDING):
            p.require(
                not any(k.startswith("PG") and v for k, v in env.items()),
                "WIF_LIBPQ_OVERRIDE",
            )
        with phases.observe(phases.PROXY):
            path = proxy_path(env)
        args = parameters(auth.secret())
        auth.revalidate()
        with phases.observe(phases.PROXY):
            listen = port()
            child = {
                "PATH": "/usr/bin:/bin",
                "HOME": env["HOME"],
                "GOOGLE_APPLICATION_CREDENTIALS": str(auth.credential_file),
            }
            lease.proof.update(
                instance=INSTANCE,
                database=DATABASE,
                reader=ROLE,
                proxy_binary_sha256=PROXY_SHA,
                credential_binding_sha256=auth.binding_hash,
            )
            lease.proof["proxy_attempts"] = 1
            lease.process = subprocess.Popen(
                [
                    str(path),
                    "--credentials-file=" + str(auth.credential_file),
                    "--address=127.0.0.1",
                    "--port=" + str(listen),
                    "--max-connections=1",
                    "--structured-logs",
                    INSTANCE,
                ],
                env=child,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            ready(lease.process, window)
        with phases.observe(phases.CONNECT):
            args.update(
                host="127.0.0.1",
                port=str(listen),
                sslmode="disable",
                gssencmode="disable",
                connect_timeout=max(1, int(window.remaining(8))),
                application_name="mfdata-fl03-projection-readonly-v1",
                options="-c default_transaction_read_only=on -c statement_timeout=5000 -c lock_timeout=1000 -c transaction_timeout=15000",
            )
            lease.proof["connection_attempts"] = 1
            lease.connection = psycopg.connect(
                **args, autocommit=True, row_factory=dict_row
            )
            args.clear()
            info = lease.connection.info
            p.require(
                info.host == "127.0.0.1"
                and str(info.port) == str(listen)
                and info.dbname == DATABASE
                and info.user == ROLE,
                "WIF_READER_CONNECTION_TARGET",
            )
        with phases.observe(phases.PROXY):
            p.require(lease.process.poll() is None, "WIF_PROXY_EXITED")
        auth.revalidate()
        yield lease
    except Exception:
        raise p.ReleaseError("WIF_READER_INCONCLUSIVE") from None
    finally:
        args.clear()
        with phases.observe(phases.CLEANUP):
            lease.cleanup()


def identity_only(conn, window):
    """Closed SQL inventory: BEGIN, identity/settings SELECT, ROLLBACK only."""
    with phases.observe(phases.IDENTITY):
        p.require(
            conn.autocommit
            and conn.row_factory is dict_row
            and conn.info.transaction_status == TransactionStatus.IDLE,
            "WIF_PREFLIGHT_SESSION",
        )
    try:
        with phases.observe(phases.IDENTITY):
            window.remaining()
            conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
            rows = conn.execute(IDENTITY).fetchmany(2)
            p.require(
                len(rows) == 1 and rows[0] == EXPECTED,
                "WIF_PREFLIGHT_IDENTITY_SETTINGS",
            )
            window.remaining()
            return dict(EXPECTED)
    finally:
        with phases.observe(phases.IDENTITY):
            conn.rollback()
            p.require(
                conn.info.transaction_status == TransactionStatus.IDLE,
                "WIF_PREFLIGHT_ROLLBACK",
            )


def permission_preflight(auth, recorder, window, env, *, acquire_reader=acquire):
    with phases.scope() as diagnostic:
        # No collector, metadata, OCI, scheduler or publication callback is accepted.
        try:
            with acquire_reader(auth, window, env) as lease:
                proof = identity_only(lease.connection, window)
            with phases.observe(phases.CLEANUP):
                p.require(
                    lease.proof["connection_closed"]
                    and lease.proof["proxy_stopped"]
                    and lease.proof.get("connection_attempts") == 1
                    and lease.proof.get("proxy_attempts") == 1,
                    "WIF_READER_CLEANUP_UNCERTAIN",
                )
            receipt = {
                "state": "EXACT_INSTANCE_READER_PREFLIGHT_PASSED",
                "identity_settings": proof,
                "transport": lease.proof,
                "queries_sha256": hashlib.sha256(IDENTITY.encode()).hexdigest(),
                "catalogue_NSE_NAV_tag_rows_read": 0,
                "control_heads": "NOT_OBSERVED",
                "retries": 0,
            }
            recorder.json("permission-preflight-result.json", receipt)
            return receipt
        except Exception:
            try:
                recorder.json(
                    "permission-preflight-stop.json",
                    {
                        "state": "INCONCLUSIVE",
                        "reason": "WIF_EXACT_READER_PROOF_UNAVAILABLE",
                        "phase": phases.label(diagnostic),
                        "diagnosis": phases.secret_diagnosis(diagnostic),
                        "no_retry": True,
                        "image_publication_permitted": False,
                    },
                )
            except Exception:
                phases.unexpected(diagnostic)
            raise p.ReleaseError("WIF_EXACT_READER_PROOF_UNAVAILABLE") from None
