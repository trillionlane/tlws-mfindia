"""Linux container entrypoint; uses its own runtime identity and mounted secrets."""

from __future__ import annotations
import base64
import http.client
import hashlib
import importlib
import importlib.util
import json
import os
from pathlib import Path
import secrets
import sys
from hashlib import sha256
from urllib.parse import quote, parse_qs, urlsplit
from uuid import UUID, uuid5
import database_core as core

HERE = Path(__file__).resolve().parent
METADATA_HOST = "metadata.google.internal"
METADATA_PREFIX = "/computeMetadata/v1/"
DIAGNOSTIC_OPERATION_ID = "op-nse261203d1"


class RemoteEffectUnknown(RuntimeError):
    pass


class BoundaryError(RuntimeError):
    pass


def require(condition: bool, code: str) -> None:
    if not condition:
        raise BoundaryError(code)


def digest_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def digest_file(path: Path) -> str:
    return digest_bytes(path.read_bytes())


class SingleRequestJsonTransport:
    """One outgoing request, no redirect, refresh, retry or replay."""

    def __init__(self, *, host: str, token: str, timeout_seconds: int, connection_factory=None):
        require(host == "secretmanager.googleapis.com", "MUTATION_HOST_DIFFERS")
        require(bool(token) and not any(ch.isspace() for ch in token), "ACCESS_TOKEN_INVALID")
        require(type(timeout_seconds) is int and timeout_seconds > 0, "TIMEOUT_INVALID")
        self.host = host
        self.token = token
        self.timeout_seconds = timeout_seconds
        self.connection_factory = connection_factory or http.client.HTTPSConnection

    def post_once(self, path: str, value: dict) -> dict:
        require(path.startswith("/v1/projects/"), "MUTATION_PATH_INVALID")
        body = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
        connection = self.connection_factory(self.host, timeout=self.timeout_seconds)
        try:
            connection.request(
                "POST",
                path,
                body=body,
                headers={
                    "Authorization": "Bearer " + self.token,
                    "Content-Type": "application/json",
                    "Content-Length": str(len(body)),
                },
            )
            response = connection.getresponse()
            payload = response.read(1048577)
        except Exception as error:
            raise RemoteEffectUnknown("MUTATION_OUTCOME_UNKNOWN") from error
        finally:
            try:
                connection.close()
            except Exception:
                pass
        if response.status not in {200, 201} or len(payload) > 1048576:
            raise RemoteEffectUnknown("MUTATION_OUTCOME_UNKNOWN")
        try:
            result = json.loads(payload)
        except (UnicodeDecodeError, ValueError) as error:
            raise RemoteEffectUnknown("MUTATION_OUTCOME_UNKNOWN") from error
        require(type(result) is dict, "MUTATION_RESPONSE_INVALID")
        return result

    def clear_token(self) -> None:
        self.token = ""

    def create_secret(self, *, project_number: str, secret_id: str, location: str) -> dict:
        return self.post_once(
            f"/v1/projects/{project_number}/secrets?secretId={secret_id}",
            {"replication": {"userManaged": {"replicas": [{"location": location}]}}},
        )

    def add_version(self, *, project_number: str, secret_id: str, payload: bytes) -> dict:
        return self.post_once(
            f"/v1/projects/{project_number}/secrets/{secret_id}:addVersion",
            {"payload": {"data": base64.b64encode(payload).decode("ascii")}},
        )


def metadata_get_once(path: str, *, connection_factory=None) -> bytes:
    require(path.startswith(METADATA_PREFIX), "METADATA_PATH_INVALID")
    factory = connection_factory or http.client.HTTPConnection
    connection = factory(METADATA_HOST, timeout=5)
    try:
        connection.request("GET", path, headers={"Metadata-Flavor": "Google"})
        response = connection.getresponse()
        payload = response.read(65537)
    finally:
        connection.close()
    require(response.status == 200 and len(payload) <= 65536, "METADATA_READ_FAILED")
    return payload


def metadata_access_token_once(*, connection_factory=None) -> str:
    payload = metadata_get_once(
        METADATA_PREFIX + "instance/service-accounts/default/token",
        connection_factory=connection_factory,
    )
    try:
        value = json.loads(payload)
    except (UnicodeDecodeError, ValueError) as error:
        raise BoundaryError("METADATA_TOKEN_INVALID") from error
    token = value.get("access_token") if isinstance(value, dict) else None
    require(
        isinstance(token, str) and token and not any(ch.isspace() for ch in token),
        "METADATA_TOKEN_INVALID",
    )
    require(value.get("token_type") == "Bearer", "METADATA_TOKEN_INVALID")
    return token


def installed_source_path(relative: str) -> Path:
    package = importlib.import_module("mfdataindia")
    package_file = getattr(package, "__file__", None)
    require(isinstance(package_file, str) and package_file, "INSTALLED_PACKAGE_PATH_MISSING")
    package_root = Path(package_file).resolve().parent
    prefix = "src/mfdataindia/"
    if relative.startswith(prefix):
        return package_root / relative[len(prefix) :]
    return Path("/app") / relative


def validate_source(contract: dict) -> dict:
    observed = {}
    for relative, expected in contract["source"]["files"].items():
        path = installed_source_path(relative)
        require(path.is_file(), "SOURCE_FILE_MISSING")
        actual = digest_file(path)
        require(actual == expected, "SOURCE_FILE_HASH_DIFFERS")
        observed[relative] = actual
    return observed


def prepare_paired_read_profile(contract: dict, source_root: Path):
    """Load exact installed bytes with their reviewed application-layout origin."""
    name = "mfdataindia.nse.paired_read_profile"
    require(name not in sys.modules, "PAIRED_READ_PROFILE_PREIMPORTED")
    relative = "src/mfdataindia/nse/paired_read_profile.py"
    actual = installed_source_path(relative)
    expected = contract["source"]["files"].get(relative)
    require(
        isinstance(expected, str) and digest_file(actual) == expected,
        "PAIRED_READ_PROFILE_HASH_DIFFERS",
    )
    parent = importlib.import_module("mfdataindia.nse")
    logical = source_root / relative
    raw = actual.read_bytes()
    require(digest_bytes(raw) == expected, "PAIRED_READ_PROFILE_HASH_DIFFERS")
    spec = importlib.util.spec_from_loader(name, loader=None, origin=str(logical))
    require(spec is not None, "PAIRED_READ_PROFILE_IMPORT_FAILED")
    module = importlib.util.module_from_spec(spec)
    module.__file__ = str(logical)
    module.__package__ = "mfdataindia.nse"
    sys.modules[name] = module
    try:
        code = compile(raw, str(logical), "exec", dont_inherit=True)
        exec(code, module.__dict__)
        expected_reference = (
            source_root.resolve() / "contracts" / "mfdataindia-nse-paired-installed-v2.json"
        )
        require(module.__file__ == str(logical), "PAIRED_READ_PROFILE_ORIGIN_DIFFERS")
        require(module.REFERENCE == expected_reference, "PAIRED_READ_PROFILE_REFERENCE_DIFFERS")
        require(
            digest_file(module.REFERENCE) == contract["source"]["paired_reference_sha256"],
            "PAIRED_READ_REFERENCE_HASH_DIFFERS",
        )
    except Exception:
        sys.modules.pop(name, None)
        raise
    setattr(parent, "paired_read_profile", module)
    return module


def identity(profile, action):
    expected = profile["runtime_accounts"][action]
    email = (
        metadata_get_once(METADATA_PREFIX + "instance/service-accounts/default/email")
        .decode()
        .strip()
    )
    project = metadata_get_once(METADATA_PREFIX + "project/project-id").decode().strip()
    number = metadata_get_once(METADATA_PREFIX + "project/numeric-project-id").decode().strip()
    require(
        (email, project, number) == (expected, profile["project_id"], profile["project_number"]),
        "RUNTIME_IDENTITY_DIFFERS",
    )


def mounted_dsn(profile, role):
    path = Path(profile["secret_mounts"][role])
    raw = path.read_bytes()
    require(0 < len(raw) <= 16384, "MOUNTED_DSN_SIZE_INVALID")
    value = raw.decode("utf-8").strip()
    parsed = urlsplit(value)
    user = profile["database_roles"][role]
    if role == "reader" and not parsed.scheme:
        # The verified-review provisioner stores this pinned secret as libpq keywords.
        from psycopg import ProgrammingError
        from psycopg.conninfo import conninfo_to_dict

        try:
            fields = conninfo_to_dict(value)
        except ProgrammingError:
            raise BoundaryError("READER_DSN_INVALID") from None
        require(
            set(fields) == {"user", "password", "dbname", "host"}
            and fields["user"] == user
            and bool(fields["password"])
            and fields["dbname"] == profile["database"]
            and fields["host"] == profile["cloud_sql"]["socket_directory"],
            "READER_DSN_OUTSIDE_SOCKET_PROFILE",
        )
        return core.new_dsns(user, fields["password"], profile)[1]
    query = parse_qs(parsed.query, keep_blank_values=True)
    require(
        set(query) <= {"host", "sslmode"} and all(len(values) == 1 for values in query.values()),
        "MOUNTED_DSN_OPTIONS_OUTSIDE_SOCKET_PROFILE",
    )
    return core.validate_socket_dsn(raw, user, profile)


def create_bootstrap_credentials(profile, state):
    passwords = [secrets.token_urlsafe(36), secrets.token_urlsafe(36)]
    require(passwords[0] != passwords[1], "GENERATED_PASSWORD_COLLISION")
    owner_payload, owner = core.new_dsns("mfdata_nse_owner", passwords[0], profile)
    writer_payload, writer = core.new_dsns("mfdata_nse_ingest", passwords[1], profile)
    transport = SingleRequestJsonTransport(
        host="secretmanager.googleapis.com",
        token=metadata_access_token_once(),
        timeout_seconds=profile["control_plane_timeout_seconds"],
    )
    try:
        state.enter("SECRET_CREATE")
        for name, payload in [
            ("mfdata-nse-owner-dsn-dev", owner_payload),
            ("mfdata-nse-ingest-dsn-dev", writer_payload),
        ]:
            resource = "projects/" + profile["project_number"] + "/secrets/" + name
            operation = state.begin_operation("SECRET_RESOURCE_CREATE", resource)
            state.mark_operation_dispatched(operation)
            value = transport.create_secret(
                project_number=profile["project_number"], secret_id=name, location=profile["region"]
            )
            require(value.get("name") == resource, "SECRET_RESOURCE_CREATE_RESPONSE_DIFFERS")
            state.acknowledge_operation(operation, "SECRET_RESOURCE_CREATE_RETURNED")
            operation = state.begin_operation("SECRET_VERSION_ADD", resource + "/versions/1")
            state.mark_operation_dispatched(operation)
            value = transport.add_version(
                project_number=profile["project_number"], secret_id=name, payload=payload
            )
            require(
                value.get("name") == resource + "/versions/1" and value.get("state") == "ENABLED",
                "SECRET_VERSION_ADD_RESPONSE_DIFFERS",
            )
            state.acknowledge_operation(operation, "SECRET_VERSION_ADD_RETURNED")
    finally:
        transport.clear_token()
        owner_payload = writer_payload = b""
    return owner, writer, passwords


def bootstrap(profile, state, *, reuse_bootstrap_credentials=False):
    state.enter("ADMINISTRATOR_DSN_VALIDATION")
    admin = mounted_dsn(profile, "administrator")
    state.enter("READER_DSN_VALIDATION")
    reader = mounted_dsn(profile, "reader")
    admission = core.database_admission(state, profile, Path("/app"), admin)
    if reuse_bootstrap_credentials:
        from psycopg.conninfo import conninfo_to_dict

        state.enter("RECOVERY_DSN_VALIDATION")
        owner = mounted_dsn(profile, "owner")
        writer = mounted_dsn(profile, "writer")
        passwords = [conninfo_to_dict(dsn)["password"] for dsn in (owner, writer)]
        require(passwords[0] != passwords[1], "RECOVERY_PASSWORD_COLLISION")
    else:
        owner, writer, passwords = create_bootstrap_credentials(profile, state)
    try:
        core.database_sequence(
            state, profile, Path("/app"), admission, admin, reader, owner, writer, *passwords
        )
    finally:
        passwords.clear()
    result = {
        "state": "BOOTSTRAP_AND_INSTALL_VERIFIED",
        "effect": "COMMITTED_VERIFIED",
        "publication": "NOT_ATTEMPTED",
        "postconditions": state.result.get("postconditions"),
    }
    if reuse_bootstrap_credentials:
        result["credential_mode"] = "REUSED_B3_VERSION_1"
    return result


def download(profile, ref):
    """One exact-generation read, no redirects; source bytes never enter logs."""
    token = metadata_access_token_once()
    connection = http.client.HTTPSConnection(
        "storage.googleapis.com", timeout=profile["control_plane_timeout_seconds"]
    )
    path = (
        "/storage/v1/b/"
        + profile["bucket"]
        + "/o/"
        + quote(ref["name"], safe="")
        + "?alt=media&generation="
        + ref["generation"]
    )
    try:
        connection.request("GET", path, headers={"Authorization": "Bearer " + token})
        response = connection.getresponse()
        raw = response.read(ref["bytes"] + 1)
        require(
            response.status == 200 and response.getheader("x-goog-generation") == ref["generation"],
            "INPUT_GENERATION_UNVERIFIED",
        )
        require(
            len(raw) == ref["bytes"] and sha256(raw).hexdigest() == ref["sha256"],
            "INPUT_BYTES_DIFFER",
        )
        return raw
    finally:
        token = ""
        connection.close()


def diagnostic_heads(connect):
    """Independently attest the publisher identity and empty initial pair."""
    with connect() as connection:
        connection.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        try:
            observed = connection.execute(
                """SELECT current_database() AS database, current_user AS principal,
                   session_user AS session, current_setting('transaction_read_only') AS read_only,
                   (SELECT dataset_version FROM mf.dataset_summary WHERE singleton) AS dataset_version,
                   (SELECT generation FROM mf_nse.source_head WHERE singleton) AS source_generation,
                   (SELECT snapshot_id IS NULL FROM mf_nse.source_head WHERE singleton) AS source_empty,
                   (SELECT source_generation FROM mf_nse.route_match_head WHERE singleton) AS match_source_generation,
                   (SELECT match_generation FROM mf_nse.route_match_head WHERE singleton) AS match_generation,
                   (SELECT match_run_id IS NULL AND snapshot_id IS NULL
                    FROM mf_nse.route_match_head WHERE singleton) AS match_empty,
                   (SELECT count(*) FROM mf_nse.route_match_operations) AS receipts"""
            ).fetchone()
            require(
                observed["database"] == "mfdataindia"
                and observed["principal"] == observed["session"] == "mfdata_nse_ingest"
                and observed["read_only"] == "on",
                "NSE_DIAGNOSTIC_READER_IDENTITY_DIFFERS",
            )
            require(
                observed["source_empty"] is True and observed["match_empty"] is True
                and all(observed[key] == 0 for key in (
                    "source_generation", "match_source_generation", "match_generation", "receipts",
                )),
                "NSE_DIAGNOSTIC_INITIAL_HEAD_DIFFERS",
            )
            return {key: observed[key] for key in (
                "dataset_version", "source_generation", "match_generation", "receipts",
            )}
        finally:
            connection.rollback()


def rollback_diagnostic(connect, invoke, candidate):
    """Exercise the certified publication transaction while preventing either commit path."""
    import psycopg
    from psycopg.pq import TransactionStatus
    from mfdataindia.nse import contract, store

    class CommitBlocked(RuntimeError):
        pass

    class RollbackConnection(psycopg.Connection):
        commit_blocked = False
        statement = None
        failed_statement = None
        sequence = 0

        def commit(self):
            self.commit_blocked = True
            raise CommitBlocked("NSE_DIAGNOSTIC_COMMIT_BLOCKED")

    class GuardedCursor(psycopg.Cursor):
        def inspect_sql(self, query):
            require(type(query) is str and bool(query.strip()), "NSE_DIAGNOSTIC_SQL_NOT_PINNED")
            statement = query.strip().rstrip(";")
            verb = statement.split(maxsplit=1)[0].upper()
            require(
                verb in {"BEGIN", "SET", "SELECT", "LOCK", "INSERT", "UPDATE", "WITH"}
                and (";" not in statement or query == store.LIMITS)
                and (
                    query == "BEGIN ISOLATION LEVEL REPEATABLE READ"
                    if self.connection.info.transaction_status == TransactionStatus.IDLE
                    else verb != "BEGIN"
                ),
                "NSE_DIAGNOSTIC_SQL_NOT_PINNED",
            )
            self.connection.sequence += 1
            self.connection.statement = {
                "ordinal": self.connection.sequence,
                "verb": verb,
                "sql_sha256": sha256(query.encode()).hexdigest(),
            }

        def execute(self, query, params=None, **options):
            self.inspect_sql(query)
            try:
                return super().execute(query, params, **options)
            except psycopg.Error:
                self.connection.failed_statement = self.connection.statement
                raise

        def executemany(self, query, params_seq, **options):
            self.inspect_sql(query)
            try:
                return super().executemany(query, params_seq, **options)
            except psycopg.Error:
                self.connection.failed_statement = self.connection.statement
                raise

    before = diagnostic_heads(connect)
    require(str(before["dataset_version"]) == candidate["metadata"]["catalogue_version"],
            "NSE_DIAGNOSTIC_CATALOGUE_VERSION_DIFFERS")
    connection = connect(RollbackConnection, cursor_factory=GuardedCursor)
    try:
        try:
            invoke(connection)
        except (store.OutcomeError, contract.ImportError, BoundaryError) as error:
            details = publication_failure_details(error)
            blocked = isinstance(error.__context__, CommitBlocked) and connection.commit_blocked
            if blocked:
                details = {"publication_stage": "commit_guard"}
            if isinstance(error.__context__, BoundaryError) or isinstance(error, BoundaryError):
                details["diagnostic_guard"] = "NSE_DIAGNOSTIC_SQL_NOT_PINNED"
        else:
            raise BoundaryError("NSE_DIAGNOSTIC_COMMIT_GUARD_NOT_REACHED")
        last_statement = connection.failed_statement or connection.statement
    finally:
        rollback_returned = False
        try:
            if not connection.closed:
                connection.rollback()
                rollback_returned = True
        except psycopg.Error:
            # A server timeout can end the session before rollback can return.
            # The disposable connection is closed regardless and read back separately.
            pass
        finally:
            connection.close()
    after = diagnostic_heads(connect)
    require(before == after, "NSE_DIAGNOSTIC_READBACK_DIFFERS")
    return {
        "state": "PUBLICATION_DIAGNOSTIC_FINISHED",
        "effect": "ROLLBACK_VERIFIED",
        "commit_blocked": blocked,
        "rollback_returned": rollback_returned,
        "failure": details,
        "last_statement": last_statement,
        "postcondition": after,
    }


def bounded_publication_connection(profile, *, fix_coverage=False):
    """Use the bounded DEV watchdog and the designated coverage-query correction."""
    import psycopg
    from mfdataindia.nse import store

    original = "SET LOCAL statement_timeout='5s'; SET LOCAL lock_timeout='5s'; SET LOCAL transaction_timeout='15s'"
    require(store.LIMITS == original, "NSE_PUBLICATION_LIMITS_SOURCE_DIFFERS")
    watchdog = profile["database_timeouts_seconds"]["transaction_watchdog"]
    require(type(watchdog) is int and watchdog == 60, "NSE_PUBLICATION_WATCHDOG_DIFFERS")
    bounded = original.replace("transaction_timeout='15s'", f"transaction_timeout='{watchdog}s'")
    coverage_query = " ".join("""SELECT count(*)::integer AS count FROM mf_nse.sch_rows s
        LEFT JOIN mf_nse.route_match_assessments a
          ON (a.snapshot_id,a.row_ordinal)=(s.snapshot_id,s.row_ordinal)
          AND a.match_run_id=%s
        WHERE s.snapshot_id=%s AND a.row_ordinal IS NULL""".split())
    coverage_set_difference = """SELECT count(*)::integer AS count FROM (
            SELECT row_ordinal FROM mf_nse.sch_rows WHERE snapshot_id=%s
            EXCEPT
            SELECT row_ordinal FROM mf_nse.route_match_assessments
             WHERE match_run_id=%s AND snapshot_id=%s
        ) AS missing_assessments"""

    class PublicationConnection(psycopg.Connection):
        publication_limits_applied = False

        def execute(self, query, params=None, **options):
            if query == original and not self.publication_limits_applied:
                query = bounded
                self.publication_limits_applied = True
            if fix_coverage and isinstance(query, str) and " ".join(query.split()) == coverage_query:
                run_id, snapshot_id = params
                query = coverage_set_difference
                params = (snapshot_id, run_id, snapshot_id)
            return super().execute(query, params, **options)

    return PublicationConnection


def publish(profile, state, operation):
    import psycopg
    from psycopg.rows import dict_row
    from mfdataindia.nse import source_native, route_match_persistence

    raw = download(profile, operation["inputs"]["source"])
    candidate = json.loads(download(profile, operation["inputs"]["candidate"]))
    routes = json.loads(download(profile, operation["inputs"]["routes"]))
    dsn = mounted_dsn(profile, "writer")
    state.enter("SOURCE_AND_MATCH_PUBLICATION")
    expected_head = operation["expected_head"]
    require(
        expected_head == {
            "snapshot_id": routes["expected_source_snapshot_id"],
            "generation": routes["expected_source_generation"],
        },
        "NSE_PUBLICATION_ROUTE_HEAD_DIFFERS",
    )
    # The reviewed product seam owns BEGIN, limits, full readback and sole COMMIT.
    # Its SOURCE_REFERENCE path denies canonical writes and does not scan NAV history.
    def connect(connection_type=psycopg.Connection, **options):
        opener = psycopg.connect if connection_type is psycopg.Connection else connection_type.connect
        return opener(dsn, autocommit=True, row_factory=dict_row,
                      connect_timeout=profile["database_timeouts_seconds"]["connect"], **options)

    def invoke(connection):
        return source_native.publish(
            connection, raw, candidate, operation["candidate_sha256"],
            operation["database_operation_id"], expected_head=expected_head["snapshot_id"],
            route_publication=routes, writer_profile=route_match_persistence.PAIRED_READ_V2,
        )

    if operation.get("operation_id") == DIAGNOSTIC_OPERATION_ID:
        require(operation["expected_head"] == {"snapshot_id": None, "generation": 0},
                "NSE_DIAGNOSTIC_INITIAL_HEAD_DIFFERS")
        return rollback_diagnostic(connect, invoke, candidate)

    operation_id = operation.get("operation_id")
    connection_type = (
        bounded_publication_connection(profile, fix_coverage=operation_id == "op-nse261204p5")
        if operation_id in {"op-nse261204p4", "op-nse261204p5"}
        else psycopg.Connection
    )
    with connect(connection_type) as connection:
        try:
            result = invoke(connection)
            state.result["strongest_effect"] = result["effect"]
        except BaseException as error:
            report = getattr(error, "report", None)
            if isinstance(report, dict) and "effect" in report:
                state.result["strongest_effect"] = report["effect"]
            raise
    return result


def publication_failure_details(error):
    """Report only fixed database diagnostics from the reviewed publication seam."""
    from psycopg import Error
    from mfdataindia.nse.contract import ImportError as GuardError
    from mfdataindia.nse.store import OutcomeError

    if isinstance(error, OutcomeError):
        report = error.report
    elif isinstance(error, GuardError):
        report = {"stage": "input_validation", "reason": error.args[0] if error.args else None}
    elif isinstance(error, BoundaryError) and error.args:
        return {"diagnostic_guard": error.args[0]} if error.args[0] in {
            "NSE_DIAGNOSTIC_INITIAL_HEAD_DIFFERS", "NSE_DIAGNOSTIC_CATALOGUE_VERSION_DIFFERS",
            "NSE_DIAGNOSTIC_READER_IDENTITY_DIFFERS", "NSE_DIAGNOSTIC_READBACK_DIFFERS",
            "NSE_DIAGNOSTIC_COMMIT_GUARD_NOT_REACHED", "NSE_DIAGNOSTIC_SQL_NOT_PINNED",
            "NSE_PUBLICATION_ROUTE_HEAD_DIFFERS",
        } else {}
    else:
        return {}
    stage = report.get("stage")
    if stage not in ("input_validation", "transaction", "commit", "readback"):
        return {}
    reason = report.get("reason")
    safe_guards = {
        "DATABASE_OPERATION_FAILED", "HEAD_CHANGED", "MAPPING_INPUT_DIFFERS",
        "NSE_SOURCE_IDENTITY_UNSAFE", "NSE_SOURCE_NAMESPACE_PREPROVISION_REQUIRED",
        "OPERATION_SPENT", "PAIRED_READ_DEPENDENCY_UNSAFE",
        "PAIRED_READ_INSTALLATION_DIFFERS", "PAIRED_READ_LEGACY_CATALOGUE_DIFFERS",
        "PAIRED_READ_PRIVATE_ACCESS_DIFFERS", "ROUTE_MATCH_CONSERVATION_DIFFERS",
        "ROUTE_MATCH_EXPECTED_PAIR_CHANGED", "ROUTE_MATCH_FULL_READBACK_DIFFERS",
        "ROUTE_MATCH_INSTALLATION_DIFFERS", "ROUTE_MATCH_PRIVILEGES_DIFFER",
        "ROUTE_MATCH_PUBLICATION_DIFFERS", "ROUTE_MATCH_RECEIPT_READBACK_DIFFERS",
        "ROUTE_MATCH_SINGLETON_STATE_DIFFERS", "ROUTE_MATCH_SOURCE_DIFFERS",
        "ROUTE_MATCH_SOURCE_INPUT_DIFFERS", "SOURCE_FULL_READBACK_DIFFERS",
        "SOURCE_INSTALLATION_DIFFERS", "SOURCE_ORIGINAL_DIFFERS",
        "SOURCE_CANDIDATE_UNREVIEWED", "SOURCE_IDENTITY_EVIDENCE_DIFFERS",
        "SOURCE_IDENTITY_RULE_DIFFERS", "SOURCE_BYTES_DIFFER",
    }
    details = {"publication_stage": stage}
    if type(reason) is str and reason in safe_guards:
        details["publication_guard"] = reason
    cause = error.__context__
    if isinstance(cause, Error):
        state = cause.sqlstate
        if type(state) is str and len(state) == 5 and state.isascii() and state.isalnum():
            details["publication_sqlstate"] = state
    return details


def run(operation):
    profile = json.loads((HERE / "profile.json").read_text())
    require(operation["action"] in ("bootstrap", "publish"), "RUNTIME_ACTION_INVALID")
    recovery = operation.get("reuse_bootstrap_credentials", False)
    require(type(recovery) is bool and (not recovery or operation["action"] == "bootstrap"),
            "RUNTIME_RECOVERY_ACTION_DIFFERS")
    require(
        operation.get("database_operation_id")
        == str(
            uuid5(
                UUID(profile["publication_operation_namespace"]),
                "release:" + operation["operation_id"],
            )
        ),
        "DATABASE_OPERATION_ID_DIFFERS",
    )
    identity(profile, operation["action"])
    validate_source(profile)
    prepare_paired_read_profile(profile, Path("/app"))
    require(Path(profile["cloud_sql"]["socket_directory"]).is_dir(), "CLOUD_SQL_SOCKET_DIRECTORY")
    result_dir = Path("/tmp/mfdata-nse-results")
    result_dir.mkdir(mode=0o700, exist_ok=False)
    state = core.State(result_dir / "result.json", operation["manifest_sha256"])
    state.result["operation_id"] = operation["operation_id"]
    try:
        result = (
            bootstrap(profile, state, reuse_bootstrap_credentials=recovery)
            if operation["action"] == "bootstrap"
            else publish(profile, state, operation)
        )
        state.result["strongest_effect"] = result.get("effect", "UNKNOWN")
        state.result["terminal"] = result
        core.atomic_json(state.result_path, state.result)
        return {
            "format": "mfdata-nse-runtime-result-v1",
            "operation_id": operation["operation_id"],
            "manifest_sha256": operation["manifest_sha256"],
            "state": "VERIFIED",
            "result": result,
        }
    except BaseException as error:
        # Never replace known commits or publication ambiguity with a no-write assertion.
        report = getattr(error, "report", None)
        outcome = {
            "format": "mfdata-nse-runtime-result-v1",
            "operation_id": operation["operation_id"],
            "manifest_sha256": operation["manifest_sha256"],
            "state": "STOPPED_INSPECT_ONLY",
            "effect": report.get("effect", "UNKNOWN")
            if isinstance(report, dict)
            else state.result.get(
                "strongest_effect", "COMMITTED_UNVERIFIED" if state.committed_phases else "UNKNOWN"
            ),
            "committed_phases": state.committed_phases,
            "phase": state.phase,
            "transaction_effect": state.transaction_effect,
            "error_type": type(error).__name__,
        }
        if state.phase == "SOURCE_AND_MATCH_PUBLICATION":
            outcome.update(publication_failure_details(error))
        if state.validator in {"RO01_PRESTATE_NO_PLAN", "RO01_POSTSTATE_NO_PLAN"}:
            reason = error.args[0] if error.args else None
            safe_reasons = {
                "INCOMPLETE_READER_ACCESS_PROFILE",
                "UNREVIEWED_READER_FUNCTION",
                "UNSAFE_READER_PROFILE",
            }
            if type(reason) is str and reason == state.validator:
                reason = "READER_PROFILE_READ_GRANTS_MISSING"
            elif type(reason) is not str or reason not in safe_reasons:
                reason = "READER_POLICY_CHECK_FAILED"
            outcome.update(reader_policy_check=state.validator, reader_policy_reason=reason)
        if state.phase == "ADMIN_CREATE" and type(error) is RuntimeError and error.args:
            reason = error.args[0]
            if type(reason) is str and reason in {
                "ADMIN_RACE_RECHECK", "BOOTSTRAP_ROLE_UNCHANGED", "AUTOMATIC_CREATOR_EDGES",
                "FINAL_MEMBERSHIP_MATRIX", "NEW_ROLE_FLAGS", "ADMIN_NAMESPACE_BOUNDARY",
                "ADMIN_DEFAULT_ACL_UNCHANGED", "SOURCE_ACTOR_PROJECTION_INCOMPLETE",
                "SOURCE_ACTOR_CAPABILITY_UNSAFE", "OWNER_PRECOMMIT_CAPABILITY_UNSAFE",
                "WRITER_PRECOMMIT_CAPABILITY_UNSAFE", "TRANSACTION_LOCAL_TIMEOUT_SET_FAILED",
                "TRANSACTION_LOCAL_TIMEOUT_DIFFERS", "TRANSACTION_LOCAL_TIMEOUT_FORMAT_INVALID",
            }:
                outcome["admin_check"] = reason
        return outcome


def main():
    try:
        outcome = run(json.loads(os.environ["NSE_OPERATION"]))
    except BaseException as error:
        outcome = {
            "format": "mfdata-nse-runtime-result-v1",
            "state": "STOPPED_INSPECT_ONLY",
            "effect": "UNKNOWN",
            "error_type": type(error).__name__,
        }
    print(json.dumps(outcome, separators=(",", ":")))
    return 0 if outcome["state"] == "VERIFIED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
