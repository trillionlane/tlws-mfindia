from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import parse_qs, quote, unquote_to_bytes, urlencode, urlparse, urlunparse

BOOTSTRAP_OID = 10
MAX_RESULT_BYTES = 4 * 1024 * 1024


def require(condition: bool, code: str) -> None:
    if not condition:
        raise RuntimeError(code)


def digest(value) -> str:
    raw = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()
    return sha256(raw).hexdigest()


def atomic_json(path: Path, value: dict) -> str:
    raw = json.dumps(value, sort_keys=True, indent=2, default=str) + "\n"
    require(len(raw.encode()) <= MAX_RESULT_BYTES, "RESULT_SIZE_LIMIT_EXCEEDED")
    temporary = path.with_name(path.name + f".{os.getpid()}.tmp")
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temporary, path)
    return sha256(raw.encode()).hexdigest()


@dataclass
class State:
    result_path: Path
    bundle_manifest_sha256: str
    sequence: int = 0
    phase: str = "INITIALIZE"
    validator: str | None = None
    query_id: str | None = None
    principal: str | None = None
    transaction_effect: str = "NOT_STARTED"
    query_sequence: int = 0
    operation_sequence: int = 0
    committed_phases: list[str] = field(default_factory=list)
    result: dict = field(default_factory=dict)

    def __post_init__(self):
        self.result = {
            "format": "mfdata-nse-boot03-portable-result-v1",
            "bundle_manifest_sha256": self.bundle_manifest_sha256,
            "checkpoints": [],
            "committed_phases": self.committed_phases,
            "credentials_recorded": False,
            "raw_values_recorded": False,
            "set_role_executed": False,
            "automatic_retry": False,
            "iam_mutation": False,
            "operations": [],
            "unresolved_operations": [],
        }

    def checkpoint(self, label: str, status: str, details: dict | None = None):
        previous_sequence = self.sequence
        previous_last = self.result.get("last_checkpoint")
        self.sequence += 1
        record = {
            "sequence": self.sequence,
            "label": label,
            "status": status,
            "phase": self.phase,
            "validator": self.validator,
            "query_id": self.query_id,
            "principal": self.principal,
            "transaction_effect": self.transaction_effect,
        }
        if details is not None:
            record["details"] = details
        self.result["checkpoints"].append(record)
        self.result["last_checkpoint"] = record
        try:
            atomic_json(self.result_path, self.result)
        except Exception:
            self.result["checkpoints"].pop()
            if previous_last is None:
                self.result.pop("last_checkpoint", None)
            else:
                self.result["last_checkpoint"] = previous_last
            self.sequence = previous_sequence
            raise

    def enter(self, phase: str):
        self.phase = phase
        self.validator = None
        self.query_id = None
        self.principal = None
        self.transaction_effect = (
            "UNRESOLVED_REMOTE_EFFECT" if self.result["unresolved_operations"] else "NOT_STARTED"
        )
        self.checkpoint("STAGE_" + phase, "ENTER")

    def mark_query(self, principal: str):
        self.query_sequence += 1
        self.query_id = f"q{self.query_sequence:04d}"
        self.principal = principal
        self.transaction_effect = "ACTIVE_OR_PENDING"

    def validate(self, name: str, condition: bool, details: dict | None = None):
        self.validator = name
        self.checkpoint(name, "PASS" if condition else "FAIL", details)
        if not condition:
            raise RuntimeError(name)
        self.validator = None

    def begin_operation(self, action: str, target: str) -> str:
        previous_sequence = self.operation_sequence
        self.operation_sequence += 1
        operation_id = f"op-{self.operation_sequence:04d}"
        record = {
            "operation_id": operation_id,
            "action": action,
            "target": target,
            "phase": self.phase,
            "principal": self.principal,
            "status": "INTENT_PERSISTED",
            "effect": "NOT_DISPATCHED",
            "secret_value_recorded": False,
        }
        self.result["operations"].append(record)
        try:
            atomic_json(self.result_path, self.result)
        except Exception:
            self.result["operations"].pop()
            self.operation_sequence = previous_sequence
            raise
        return operation_id

    def _update_operation(self, operation_id: str, *, status: str, effect: str) -> None:
        record = next(
            item for item in self.result["operations"] if item["operation_id"] == operation_id
        )
        previous = dict(record)
        previous_unresolved = list(self.result["unresolved_operations"])
        previous_effect = self.transaction_effect
        record.update(status=status, effect=effect)
        if status == "OUTCOME_UNKNOWN":
            if operation_id not in self.result["unresolved_operations"]:
                self.result["unresolved_operations"].append(operation_id)
        elif status == "ACKNOWLEDGED":
            self.result["unresolved_operations"] = [
                value for value in self.result["unresolved_operations"] if value != operation_id
            ]
        self.transaction_effect = effect
        try:
            atomic_json(self.result_path, self.result)
        except Exception:
            record.clear()
            record.update(previous)
            self.result["unresolved_operations"] = previous_unresolved
            self.transaction_effect = previous_effect
            raise

    def mark_operation_dispatched(self, operation_id: str) -> None:
        self._update_operation(
            operation_id,
            status="OUTCOME_UNKNOWN",
            effect="REMOTE_EFFECT_UNKNOWN_AFTER_DISPATCH_BOUNDARY",
        )

    def acknowledge_operation(self, operation_id: str, effect: str) -> None:
        self._update_operation(operation_id, status="ACKNOWLEDGED", effect=effect)

    def latest_phase_commit(self, principal: str) -> dict | None:
        matches = [
            item
            for item in self.result["operations"]
            if item["action"] == "DATABASE_COMMIT"
            and item["phase"] == self.phase
            and item["principal"] == principal
        ]
        return matches[-1] if matches else None


def validate_socket_dsn(raw: bytes, expected_user: str, contract: dict) -> str:
    try:
        value = raw.decode("utf-8").strip()
    except UnicodeDecodeError as error:
        raise RuntimeError("DSN_ENCODING_INVALID") from error
    parsed = urlparse(value)
    query = parse_qs(parsed.query, keep_blank_values=True)
    try:
        require(
            not any(
                re.search(r"%(?![0-9A-Fa-f]{2})", component or "")
                for component in (parsed.username, parsed.password, parsed.path)
            ),
            "DSN_PERCENT_ENCODING_INVALID",
        )
        username = unquote_to_bytes(parsed.username or "").decode("utf-8")
        password = unquote_to_bytes(parsed.password or "").decode("utf-8")
        database = unquote_to_bytes(parsed.path.lstrip("/")).decode("utf-8")
    except (UnicodeDecodeError, ValueError) as error:
        raise RuntimeError("DSN_PERCENT_ENCODING_INVALID") from error
    expected_socket = contract["cloud_sql"]["socket_directory"]
    require(parsed.scheme in {"postgres", "postgresql"}, "DSN_SCHEME_INVALID")
    require(username == expected_user and database == contract["database"], "DSN_IDENTITY_DIFFERS")
    require((query.get("host") or [None])[0] == expected_socket, "DSN_INSTANCE_TRANSPORT_DIFFERS")
    require(parsed.hostname in {None, ""} and parsed.port is None, "DSN_NETWORK_HOST_FORBIDDEN")
    require(parsed.password is not None and password != "", "DSN_PASSWORD_MISSING")
    query["host"] = [expected_socket]
    query["sslmode"] = ["disable"]
    netloc = f"{quote(username, safe='')}:{quote(password, safe='')}@"
    flattened = [(key, item) for key, values in query.items() for item in values]
    return urlunparse(("postgresql", netloc, "/" + database, "", urlencode(flattened), ""))


def new_dsns(role: str, password: str, contract: dict) -> tuple[bytes, str]:
    database = contract["database"]
    socket_query = urlencode(
        {"host": contract["cloud_sql"]["socket_directory"], "sslmode": "disable"}
    )
    value = (
        f"postgresql://{quote(role, safe='')}:{quote(password, safe='')}@/{database}?{socket_query}"
    )
    return value.encode("utf-8"), value


def tracked_execute(state: State, principal: str, connection, query, params=()):
    return connection.execute(query, params)


def rows(state: State, principal: str, connection, query, params=()):
    return [
        dict(row) for row in tracked_execute(state, principal, connection, query, params).fetchall()
    ]


def one(state: State, principal: str, connection, query, params=()):
    row = tracked_execute(state, principal, connection, query, params).fetchone()
    return dict(row) if row is not None else None


MEMBERSHIP_SQL = """
SELECT g.rolname AS granted_role,m.oid AS membership_oid,r.rolname AS member,
       m.admin_option,m.inherit_option,m.set_option,grantor.rolname AS grantor,
       grantor.oid AS grantor_oid
FROM pg_auth_members m JOIN pg_roles g ON g.oid=m.roleid
JOIN pg_roles r ON r.oid=m.member JOIN pg_roles grantor ON grantor.oid=m.grantor
WHERE g.rolname IN ('mfdata_nse_owner','mfdata_nse_ingest')
   OR r.rolname IN ('mfdata_nse_owner','mfdata_nse_ingest')
ORDER BY g.rolname,r.rolname,grantor.oid,m.oid
"""


DEFAULT_ACL_SQL = """
SELECT owner.rolname AS owner,n.nspname AS namespace,d.defaclobjtype,
       grantor.rolname AS grantor,grantee.rolname AS grantee,
       acl.privilege_type,acl.is_grantable
FROM pg_default_acl d JOIN pg_roles owner ON owner.oid=d.defaclrole
LEFT JOIN pg_namespace n ON n.oid=d.defaclnamespace
CROSS JOIN LATERAL aclexplode(d.defaclacl) acl
JOIN pg_roles grantor ON grantor.oid=acl.grantor
LEFT JOIN pg_roles grantee ON grantee.oid=acl.grantee
WHERE owner.rolname IN ('mfdata_admin','mfdata_nse_owner','mfdata_nse_ingest')
ORDER BY owner.rolname,n.nspname,d.defaclobjtype,grantor.rolname,grantee.rolname,acl.privilege_type
"""


def reader_capability_projection(state: State, principal: str, connection) -> dict:
    value = {
        "role": one(
            state,
            principal,
            connection,
            """
            SELECT r.oid,r.rolsuper,r.rolinherit,r.rolcreaterole,r.rolcreatedb,
                   r.rolcanlogin,r.rolreplication,r.rolbypassrls
            FROM pg_roles r WHERE r.rolname='mfdata_verified_reader'
        """,
        ),
        "memberships": rows(
            state,
            principal,
            connection,
            """
            SELECT g.rolname AS granted_role,m.admin_option,m.inherit_option,m.set_option
            FROM pg_auth_members m JOIN pg_roles r ON r.oid=m.member
            JOIN pg_roles g ON g.oid=m.roleid
            WHERE r.rolname='mfdata_verified_reader' ORDER BY g.rolname
        """,
        ),
        "schemas": rows(
            state,
            principal,
            connection,
            """
            SELECT n.nspname,n.oid,
                   has_schema_privilege(to_regrole('mfdata_verified_reader'),n.oid,'USAGE') AS usage,
                   has_schema_privilege(to_regrole('mfdata_verified_reader'),n.oid,'CREATE') AS create
            FROM pg_namespace n WHERE n.nspname='mf' ORDER BY n.nspname
        """,
        ),
        "relations": rows(
            state,
            principal,
            connection,
            """
            SELECT c.oid,c.relname,c.relkind,
                   has_table_privilege(to_regrole('mfdata_verified_reader'),c.oid,'SELECT') AS select,
                   has_table_privilege(to_regrole('mfdata_verified_reader'),c.oid,'INSERT') AS insert,
                   has_table_privilege(to_regrole('mfdata_verified_reader'),c.oid,'UPDATE') AS update,
                   has_table_privilege(to_regrole('mfdata_verified_reader'),c.oid,'DELETE') AS delete,
                   has_table_privilege(to_regrole('mfdata_verified_reader'),c.oid,'SELECT WITH GRANT OPTION') AS select_grant
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='mf' AND c.relkind IN ('r','p','v','m') ORDER BY c.oid
        """,
        ),
        "defaults": rows(
            state,
            principal,
            connection,
            """
            SELECT d.defaclobjtype,n.nspname AS namespace,acl.privilege_type,acl.is_grantable
            FROM pg_default_acl d LEFT JOIN pg_namespace n ON n.oid=d.defaclnamespace
            CROSS JOIN LATERAL aclexplode(d.defaclacl) acl
            WHERE acl.grantee=to_regrole('mfdata_verified_reader') ORDER BY d.oid,acl.privilege_type
        """,
        ),
    }
    return {"sha256": digest(value), "value": value}


def _sorted_rows(value: list[dict]) -> list[dict]:
    return sorted(
        value, key=lambda row: json.dumps(row, sort_keys=True, separators=(",", ":"), default=str)
    )


def _expect_acl_addition(before: dict, after: dict, atom: list) -> None:
    expected = dict(before)
    expected["acl"] = sorted([*before["acl"], atom])
    require(after == expected, "BOOT03_CATALOGUE_ACL_DELTA_DIFFERS")


def account_expected_catalogue_delta(
    before: dict, after: dict, *, admin_oid: int, bootstrap_oid: int
) -> dict:
    require(set(before) == set(after), "BOOT03_CATALOGUE_GROUPS_DIFFER")
    before_roles = {row["oid"]: row for row in before["roles"]}
    after_roles = {row["oid"]: row for row in after["roles"]}
    require(
        all(after_roles.get(oid) == row for oid, row in before_roles.items()),
        "BOOT03_EXISTING_ROLE_CHANGED",
    )
    added_roles = [row for oid, row in after_roles.items() if oid not in before_roles]
    require(
        {row["rolname"] for row in added_roles} == {"mfdata_nse_owner", "mfdata_nse_ingest"},
        "BOOT03_ROLE_DELTA_DIFFERS",
    )
    expected_flags = {
        "rolsuper": False,
        "rolinherit": False,
        "rolcreaterole": False,
        "rolcreatedb": False,
        "rolcanlogin": True,
        "rolreplication": False,
        "rolbypassrls": False,
        "rolconfig": {"is_null": True, "sha256": None, "utf8_bytes": 0},
    }
    require(
        all(
            all(row.get(key) == value for key, value in expected_flags.items())
            for row in added_roles
        ),
        "BOOT03_NEW_ROLE_FLAGS_DIFFER",
    )
    role_oids = {row["rolname"]: row["oid"] for row in added_roles}

    expected_edges = [
        {
            "roleid": role_oids["mfdata_nse_owner"],
            "member": admin_oid,
            "grantor": bootstrap_oid,
            "admin_option": True,
            "inherit_option": False,
            "set_option": False,
        },
        {
            "roleid": role_oids["mfdata_nse_ingest"],
            "member": admin_oid,
            "grantor": bootstrap_oid,
            "admin_option": True,
            "inherit_option": False,
            "set_option": False,
        },
        {
            "roleid": role_oids["mfdata_nse_owner"],
            "member": admin_oid,
            "grantor": admin_oid,
            "admin_option": False,
            "inherit_option": False,
            "set_option": True,
        },
    ]
    require(
        _sorted_rows(after["memberships"])
        == _sorted_rows([*before["memberships"], *expected_edges]),
        "BOOT03_MEMBERSHIP_DELTA_DIFFERS",
    )

    before_namespaces = {row["nspname"]: row for row in before["namespaces"]}
    after_namespaces = {row["nspname"]: row for row in after["namespaces"]}
    require(set(before_namespaces) == set(after_namespaces), "BOOT03_NAMESPACE_SET_CHANGED")
    for name, before_row in before_namespaces.items():
        if name == "mf":
            _expect_acl_addition(
                before_row,
                after_namespaces[name],
                [admin_oid, role_oids["mfdata_nse_ingest"], "USAGE", False],
            )
        else:
            require(after_namespaces[name] == before_row, "BOOT03_UNEXPECTED_NAMESPACE_CHANGE")

    def key(row):
        return row["nspname"], row["relname"]

    before_relations = {key(row): row for row in before["relations"]}
    after_relations = {key(row): row for row in after["relations"]}
    require(set(before_relations) == set(after_relations), "BOOT03_RELATION_SET_CHANGED")
    expected_select = {("mf", name) for name in ("funds", "amcs", "nav_history", "dataset_summary")}
    require(expected_select <= set(before_relations), "BOOT03_CANONICAL_RELATIONS_MISSING")
    for relation_key, before_row in before_relations.items():
        if relation_key in expected_select:
            _expect_acl_addition(
                before_row,
                after_relations[relation_key],
                [admin_oid, role_oids["mfdata_nse_ingest"], "SELECT", False],
            )
        else:
            require(
                after_relations[relation_key] == before_row, "BOOT03_UNEXPECTED_RELATION_CHANGE"
            )

    for group in set(before) - {"roles", "memberships", "namespaces", "relations"}:
        require(after[group] == before[group], "BOOT03_UNEXPECTED_CATALOGUE_GROUP_CHANGE")
    return {
        "added_roles": sorted(role_oids),
        "added_role_oids_sha256": digest(role_oids),
        "added_membership_edges": 3,
        "changed_namespace_acls": ["mf"],
        "changed_relation_acls": ["mf.amcs", "mf.dataset_summary", "mf.funds", "mf.nav_history"],
        "before_sha256": digest(before),
        "after_sha256": digest(after),
    }


def validate_poststate_catalogue(
    before: dict,
    after: dict,
    reader_before: dict,
    reader_after: dict,
    *,
    admin_oid: int,
    bootstrap_oid: int,
) -> dict:
    require(reader_before == reader_after, "READER_CAPABILITY_CHANGED")
    return account_expected_catalogue_delta(
        before, after, admin_oid=admin_oid, bootstrap_oid=bootstrap_oid
    )


def source_actor_capability_projection(state: State, principal: str, connection) -> list[dict]:
    return rows(
        state,
        principal,
        connection,
        """
        SELECT r.rolname,r.rolcanlogin,r.rolsuper,r.rolinherit,r.rolcreatedb,r.rolcreaterole,
               r.rolreplication,r.rolbypassrls,
               EXISTS(SELECT 1 FROM pg_auth_members m WHERE m.member=r.oid) AS membership,
               has_database_privilege(r.oid,current_database(),'CREATE') AS database_create,
               EXISTS(SELECT 1 FROM pg_namespace n WHERE (n.nspname ~ '^mf(_|$)' OR n.nspname='public')
                 AND n.nspname<>'mf_nse' AND has_schema_privilege(r.oid,n.oid,'CREATE')) AS canonical_create,
               EXISTS(SELECT 1 FROM pg_class t JOIN pg_namespace n ON n.oid=t.relnamespace
                 WHERE (n.nspname ~ '^mf(_|$)' OR n.nspname='public') AND n.nspname<>'mf_nse'
                 AND t.relkind IN ('r','p','v','m')
                 AND (t.relowner=r.oid
                   OR has_table_privilege(r.oid,t.oid,'INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN')
                   OR has_any_column_privilege(r.oid,t.oid,'INSERT,UPDATE,REFERENCES'))) AS canonical_write,
               EXISTS(SELECT 1 FROM pg_namespace n WHERE (n.nspname ~ '^mf(_|$)' OR n.nspname='public')
                 AND n.nspname<>'mf_nse'
                 AND (has_schema_privilege(r.oid,n.oid,'USAGE WITH GRANT OPTION')
                   OR has_schema_privilege(r.oid,n.oid,'CREATE WITH GRANT OPTION'))) OR
               EXISTS(SELECT 1 FROM pg_class t JOIN pg_namespace n ON n.oid=t.relnamespace
                 WHERE (n.nspname ~ '^mf(_|$)' OR n.nspname='public') AND n.nspname<>'mf_nse'
                 AND t.relkind IN ('r','p','v','m')
                 AND has_table_privilege(r.oid,t.oid,'SELECT WITH GRANT OPTION')) AS canonical_grant_option,
               COALESCE((SELECT has_schema_privilege(r.oid,n.oid,'USAGE') FROM pg_namespace n WHERE n.nspname='mf_nse'),false) AS source_usage,
               COALESCE((SELECT has_schema_privilege(r.oid,n.oid,'CREATE') FROM pg_namespace n WHERE n.nspname='mf_nse'),false) AS source_create,
               COALESCE((SELECT has_schema_privilege(r.oid,n.oid,'USAGE WITH GRANT OPTION') FROM pg_namespace n WHERE n.nspname='mf_nse'),false) AS source_usage_grant,
               COALESCE((SELECT has_schema_privilege(r.oid,n.oid,'CREATE WITH GRANT OPTION') FROM pg_namespace n WHERE n.nspname='mf_nse'),false) AS source_create_grant,
               (SELECT count(*)::integer FROM pg_class t JOIN pg_namespace n ON n.oid=t.relnamespace
                 WHERE n.nspname='mf' AND t.relname=ANY(ARRAY['funds','amcs','nav_history','dataset_summary'])
                 AND has_table_privilege(r.oid,t.oid,'SELECT')) AS canonical_select_count,
               (SELECT count(*)::integer FROM pg_class t JOIN pg_namespace n ON n.oid=t.relnamespace
                 WHERE n.nspname='mf' AND t.relname=ANY(ARRAY['funds','amcs','nav_history','dataset_summary'])
                 AND has_table_privilege(r.oid,t.oid,'SELECT WITH GRANT OPTION')) AS canonical_select_grant_count
        FROM pg_roles r WHERE r.rolname IN ('mfdata_nse_owner','mfdata_nse_ingest') ORDER BY r.rolname
    """,
    )


def validate_source_actor_capabilities(value: list[dict]) -> None:
    indexed = {row["rolname"]: row for row in value}
    require(
        set(indexed) == {"mfdata_nse_owner", "mfdata_nse_ingest"},
        "SOURCE_ACTOR_PROJECTION_INCOMPLETE",
    )
    common = {
        "rolcanlogin": True,
        "rolsuper": False,
        "rolinherit": False,
        "rolcreatedb": False,
        "rolcreaterole": False,
        "rolreplication": False,
        "rolbypassrls": False,
        "membership": False,
        "database_create": False,
        "canonical_create": False,
        "canonical_write": False,
        "canonical_grant_option": False,
        "canonical_select_grant_count": 0,
    }
    for row in indexed.values():
        require(
            all(row[key] == expected for key, expected in common.items()),
            "SOURCE_ACTOR_CAPABILITY_UNSAFE",
        )
    owner = indexed["mfdata_nse_owner"]
    writer = indexed["mfdata_nse_ingest"]
    require(
        owner["source_usage"]
        and owner["source_create"]
        and owner["source_usage_grant"]
        and owner["source_create_grant"]
        and owner["canonical_select_count"] == 0,
        "OWNER_PRECOMMIT_CAPABILITY_UNSAFE",
    )
    require(
        not writer["source_usage"]
        and not writer["source_create"]
        and not writer["source_usage_grant"]
        and not writer["source_create_grant"]
        and writer["canonical_select_count"] == 4,
        "WRITER_PRECOMMIT_CAPABILITY_UNSAFE",
    )


class TrackedCursor:
    def __init__(self, raw, connection):
        self.raw = raw
        self.connection = connection

    def execute(self, query, *args, **kwargs):
        self.connection._mark_query()
        return self.raw.execute(query, *args, **kwargs)

    def executemany(self, query, *args, **kwargs):
        self.connection._mark_query()
        return self.raw.executemany(query, *args, **kwargs)

    def copy(self, statement, *args, **kwargs):
        self.connection._mark_query()
        return self.raw.copy(statement, *args, **kwargs)

    def __enter__(self):
        self.raw.__enter__()
        return self

    def __exit__(self, exc_type, exc, traceback):
        return self.raw.__exit__(exc_type, exc, traceback)

    def __iter__(self):
        return iter(self.raw)

    def __getattr__(self, name):
        return getattr(self.raw, name)


class TrackedConnection:
    def __init__(self, raw, state: State, principal: str):
        self.raw = raw
        self.state = state
        self.principal = principal
        self.closed = False

    @property
    def info(self):
        return self.raw.info

    def _mark_query(self):
        self.state.mark_query(self.principal)

    def execute(self, query, *args, **kwargs):
        self._mark_query()
        return self.raw.execute(query, *args, **kwargs)

    def cursor(self, *args, **kwargs):
        return TrackedCursor(self.raw.cursor(*args, **kwargs), self)

    def commit(self):
        return self.raw.commit()

    def rollback(self):
        return self.raw.rollback()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        status_error = rollback_error = close_error = None
        rollback_attempted = False
        effect = "TRANSACTION_STATUS_UNKNOWN"
        commit_operation = self.state.latest_phase_commit(self.principal)
        if commit_operation is not None and commit_operation["status"] == "OUTCOME_UNKNOWN":
            effect = "COMMIT_OUTCOME_UNKNOWN_PRESERVED"
        elif commit_operation is not None and commit_operation["status"] == "ACKNOWLEDGED":
            effect = "COMMIT_ACKNOWLEDGED_PRESERVED"
        else:
            try:
                status = self.raw.info.transaction_status
            except Exception as error:
                status_error = error
                effect = "TRANSACTION_STATUS_CHECK_FAILED"
            else:
                if getattr(status, "name", None) == "IDLE":
                    effect = "CLOSED_IDLE"
                else:
                    rollback_attempted = True
                    effect = "ROLLBACK_ATTEMPTED_ON_CONTEXT_EXIT"
                    try:
                        self.raw.rollback()
                    except Exception as error:
                        rollback_error = error
                        effect = "ROLLBACK_FAILED_ON_CONTEXT_EXIT"
                    else:
                        effect = "ROLLED_BACK_ON_CONTEXT_EXIT"
        try:
            self.raw.close()
        except Exception as error:
            close_error = error
        else:
            self.closed = True
        self.state.principal = self.principal
        self.state.transaction_effect = effect
        details = {
            "transaction_status_check_failed": status_error is not None,
            "rollback_attempted": rollback_attempted,
            "rollback_failed": rollback_error is not None,
            "close_failed": close_error is not None,
            "commit_operation_id": commit_operation["operation_id"] if commit_operation else None,
            "commit_status": commit_operation["status"] if commit_operation else None,
        }
        checkpoint_status = (
            "UNKNOWN"
            if commit_operation is not None and commit_operation["status"] == "OUTCOME_UNKNOWN"
            else "PASS"
            if not any((status_error, rollback_error, close_error))
            else "FAIL"
        )
        self.state.checkpoint("CONNECTION_CLOSED", checkpoint_status, details)
        if status_error is not None:
            raise status_error
        if rollback_error is not None:
            raise rollback_error
        if close_error is not None:
            raise close_error
        return False

    def __getattr__(self, name):
        return getattr(self.raw, name)


def connect(psycopg, state: State, principal: str, dsn: str, contract: dict, *, autocommit=False):
    raw = psycopg.connect(
        dsn,
        connect_timeout=contract["database_timeouts_seconds"]["connect"],
        autocommit=autocommit,
        row_factory=__import__("psycopg.rows", fromlist=["dict_row"]).dict_row,
    )
    state.principal = principal
    state.checkpoint("CONNECTION_AUTHENTICATED", "PASS", {"principal": principal})
    return TrackedConnection(raw, state, principal)


def set_timeouts(state: State, principal: str, connection, contract: dict):
    settings = (
        ("statement_timeout", str(contract["database_timeouts_seconds"]["statement"] * 1000)),
        ("lock_timeout", str(contract["database_timeouts_seconds"]["lock"] * 1000)),
        (
            "transaction_timeout",
            str(contract["database_timeouts_seconds"]["transaction_watchdog"] * 1000),
        ),
    )
    for name, value in settings:
        displayed = one(
            state,
            principal,
            connection,
            "SELECT set_config(%s,%s,true) AS displayed",
            (name, value),
        )
        require(
            displayed is not None
            and isinstance(displayed.get("displayed"), str)
            and displayed["displayed"],
            "TRANSACTION_LOCAL_TIMEOUT_SET_FAILED",
        )
        require(
            postgres_timeout_milliseconds(displayed["displayed"]) == Decimal(value),
            "TRANSACTION_LOCAL_TIMEOUT_DIFFERS",
        )


def postgres_timeout_milliseconds(value: str) -> Decimal:
    match = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)\s*(us|ms|s|min|h|d)?\s*", value)
    require(match is not None, "TRANSACTION_LOCAL_TIMEOUT_FORMAT_INVALID")
    try:
        number = Decimal(match.group(1))
    except InvalidOperation as error:
        raise RuntimeError("TRANSACTION_LOCAL_TIMEOUT_FORMAT_INVALID") from error
    multiplier = {
        None: Decimal(1),
        "us": Decimal("0.001"),
        "ms": Decimal(1),
        "s": Decimal(1000),
        "min": Decimal(60000),
        "h": Decimal(3600000),
        "d": Decimal(86400000),
    }[match.group(2)]
    return number * multiplier


def commit(state: State, label: str, connection):
    state.query_id = label
    operation_id = state.begin_operation("DATABASE_COMMIT", label)
    state.mark_operation_dispatched(operation_id)
    try:
        connection.commit()
    except Exception:
        state.transaction_effect = "COMMIT_OUTCOME_UNKNOWN"
        raise
    state.committed_phases.append(label)
    try:
        state.acknowledge_operation(operation_id, "COMMIT_RETURNED")
    except Exception:
        state.committed_phases.remove(label)
        raise
    state.checkpoint(label, "PASS")


def rollback(state: State, label: str, connection):
    state.query_id = label
    connection.rollback()
    state.transaction_effect = "ROLLBACK_RETURNED"
    state.checkpoint(label, "PASS")


def database_admission(state: State, contract: dict, source_root: Path, admin_dsn: str) -> dict:
    sys.path.insert(0, str(source_root / "src"))
    import psycopg
    from mfdataindia.review import broad_reader_policy, reader_access_profile

    admin = "mfdata_admin"
    state.enter("DATABASE_READ_ONLY_ADMISSION")
    with connect(psycopg, state, admin, admin_dsn, contract) as connection:
        tracked_execute(state, admin, connection, "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        set_timeouts(state, admin, connection, contract)
        identity = one(
            state,
            admin,
            connection,
            """
            SELECT current_database() AS database,current_user AS principal,session_user AS session,
                   r.oid,r.rolsuper,r.rolinherit,r.rolcreatedb,r.rolcreaterole,r.rolreplication,r.rolbypassrls,
                   has_database_privilege(r.oid,current_database(),'CREATE') AS database_create,
                   current_setting('createrole_self_grant',true) AS createrole_self_grant
            FROM pg_roles r WHERE r.rolname=current_user
        """,
        )
        state.validate(
            "ADMIN_IDENTITY",
            identity["database"] == contract["database"]
            and identity["principal"] == identity["session"] == admin
            and not identity["rolsuper"]
            and identity["rolinherit"]
            and identity["rolcreatedb"]
            and identity["rolcreaterole"]
            and identity["database_create"]
            and identity["createrole_self_grant"] == "",
        )
        bootstrap = one(
            state,
            admin,
            connection,
            """
            SELECT oid,rolname,rolsuper,rolinherit,rolcreaterole,rolcreatedb,rolcanlogin,
                   rolreplication,rolbypassrls FROM pg_roles WHERE oid=%s
        """,
            (BOOTSTRAP_OID,),
        )
        state.validate(
            "SERVER_BOOTSTRAP_ROLE",
            bootstrap is not None
            and bootstrap["oid"] == BOOTSTRAP_OID
            and bootstrap["rolsuper"] is True,
        )
        absent = one(
            state,
            admin,
            connection,
            "SELECT to_regrole('mfdata_nse_owner') AS owner_oid,to_regrole('mfdata_nse_ingest') AS writer_oid,to_regnamespace('mf_nse') AS schema_oid",
        )
        state.validate(
            "TARGETS_ABSENT", absent == {"owner_oid": None, "writer_oid": None, "schema_oid": None}
        )
        canonical = rows(
            state,
            admin,
            connection,
            """
            SELECT n.oid AS schema_oid,n.nspowner,c.oid,c.relname,c.relkind,c.relowner,
                   has_schema_privilege(current_user,n.oid,'USAGE WITH GRANT OPTION') AS schema_grant,
                   has_table_privilege(current_user,c.oid,'SELECT WITH GRANT OPTION') AS select_grant
            FROM pg_namespace n JOIN pg_class c ON c.relnamespace=n.oid
            WHERE n.nspname='mf' AND c.relname=ANY(%s)
            ORDER BY c.relname
        """,
            (["funds", "amcs", "nav_history", "dataset_summary"],),
        )
        state.validate(
            "CANONICAL_GRANT_AUTHORITY",
            {x["relname"] for x in canonical} == {"funds", "amcs", "nav_history", "dataset_summary"}
            and all(
                (x["nspowner"] == identity["oid"] or x["schema_grant"])
                and (x["relowner"] == identity["oid"] or x["select_grant"])
                for x in canonical
            ),
        )
        reader_catalogue_before = reader_access_profile._catalogue(connection)
        plan_before = reader_access_profile.prepare(reader_catalogue_before)
        broad_reader_policy.require_current_policy(reader_catalogue_before)
        state.validate(
            "RO01_PRESTATE_NO_PLAN",
            not plan_before["sql"] and not any(plan_before["delta"].values()),
        )
        reader_before_sha = digest(reader_catalogue_before)
        reader_capability_before = reader_capability_projection(state, admin, connection)
        default_acl_before = rows(state, admin, connection, DEFAULT_ACL_SQL)
        bootstrap_binding = {
            "oid": bootstrap["oid"],
            "rolname": bootstrap["rolname"],
            "flags_sha256": digest(bootstrap),
        }
        rollback(state, "ADMISSION_ROLLBACK_RETURNED", connection)
    state.result["admission"] = {
        "bootstrap_role": bootstrap_binding,
        "canonical_sha256": digest(canonical),
        "reader_catalogue_sha256": reader_before_sha,
        "reader_capability_sha256": reader_capability_before["sha256"],
        "default_acl_sha256": digest(default_acl_before),
    }
    state.checkpoint("DATABASE_READ_ONLY_ADMISSION_PASS", "PASS")
    return {
        "identity": identity,
        "bootstrap": bootstrap,
        "bootstrap_binding": bootstrap_binding,
        "canonical": canonical,
        "reader_before_sha": reader_before_sha,
        "reader_catalogue_before": reader_catalogue_before,
        "reader_capability_before": reader_capability_before,
        "default_acl_before": default_acl_before,
    }


def database_sequence(
    state: State,
    contract: dict,
    source_root: Path,
    admission: dict,
    admin_dsn: str,
    reader_dsn: str,
    owner_dsn: str,
    writer_dsn: str,
    owner_password: str,
    writer_password: str,
):
    sys.path.insert(0, str(source_root / "src"))
    import psycopg
    from psycopg import sql
    from mfdataindia.nse import (
        paired_read_install,
        paired_read_profile,
        source_roles,
        source_storage,
    )
    from mfdataindia.review import broad_reader_policy, reader_access_profile

    admin = "mfdata_admin"
    identity = admission["identity"]
    bootstrap = admission["bootstrap"]
    bootstrap_binding = admission["bootstrap_binding"]
    reader_before_sha = admission["reader_before_sha"]
    reader_catalogue_before = admission["reader_catalogue_before"]
    reader_capability_before = admission["reader_capability_before"]
    default_acl_before = admission["default_acl_before"]

    state.enter("ADMIN_CREATE")
    with connect(psycopg, state, admin, admin_dsn, contract) as connection:
        tracked_execute(state, admin, connection, "BEGIN")
        set_timeouts(state, admin, connection, contract)
        race = one(
            state,
            admin,
            connection,
            "SELECT to_regrole('mfdata_nse_owner') AS owner_oid,to_regrole('mfdata_nse_ingest') AS writer_oid,to_regnamespace('mf_nse') AS schema_oid",
        )
        state.validate(
            "ADMIN_RACE_RECHECK",
            race == {"owner_oid": None, "writer_oid": None, "schema_oid": None},
        )
        bootstrap_now = one(
            state,
            admin,
            connection,
            "SELECT oid,rolname,rolsuper,rolinherit,rolcreaterole,rolcreatedb,rolcanlogin,rolreplication,rolbypassrls FROM pg_roles WHERE oid=%s",
            (BOOTSTRAP_OID,),
        )
        state.validate("BOOTSTRAP_ROLE_UNCHANGED", bootstrap_now == bootstrap)
        tracked_execute(
            state,
            admin,
            connection,
            sql.SQL(
                "CREATE ROLE mfdata_nse_owner LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD {}"
            ).format(sql.Literal(owner_password)),
        )
        tracked_execute(
            state,
            admin,
            connection,
            sql.SQL(
                "CREATE ROLE mfdata_nse_ingest LOGIN NOINHERIT NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD {}"
            ).format(sql.Literal(writer_password)),
        )
        normal_edges = rows(state, admin, connection, MEMBERSHIP_SQL)
        expected_normal = {
            ("mfdata_nse_owner", admin, BOOTSTRAP_OID, True, False, False),
            ("mfdata_nse_ingest", admin, BOOTSTRAP_OID, True, False, False),
        }
        actual_normal = {
            (
                x["granted_role"],
                x["member"],
                x["grantor_oid"],
                x["admin_option"],
                x["inherit_option"],
                x["set_option"],
            )
            for x in normal_edges
        }
        state.validate(
            "AUTOMATIC_CREATOR_EDGES",
            actual_normal == expected_normal,
            {"edges_sha256": digest(normal_edges), "bootstrap_role": bootstrap_binding},
        )
        tracked_execute(
            state,
            admin,
            connection,
            "GRANT mfdata_nse_owner TO mfdata_admin WITH SET TRUE, INHERIT FALSE",
        )
        final_edges = rows(state, admin, connection, MEMBERSHIP_SQL)
        expected_final = expected_normal | {
            ("mfdata_nse_owner", admin, identity["oid"], False, False, True)
        }
        actual_final = {
            (
                x["granted_role"],
                x["member"],
                x["grantor_oid"],
                x["admin_option"],
                x["inherit_option"],
                x["set_option"],
            )
            for x in final_edges
        }
        state.validate(
            "FINAL_MEMBERSHIP_MATRIX",
            actual_final == expected_final,
            {"edges_sha256": digest(final_edges)},
        )
        tracked_execute(
            state, admin, connection, "CREATE SCHEMA mf_nse AUTHORIZATION mfdata_nse_owner"
        )
        tracked_execute(state, admin, connection, "GRANT USAGE ON SCHEMA mf TO mfdata_nse_ingest")
        tracked_execute(
            state,
            admin,
            connection,
            "GRANT SELECT ON mf.funds,mf.amcs,mf.nav_history,mf.dataset_summary TO mfdata_nse_ingest",
        )
        role_rows = rows(
            state,
            admin,
            connection,
            "SELECT rolname,rolcanlogin,rolsuper,rolinherit,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls FROM pg_roles WHERE rolname IN ('mfdata_nse_owner','mfdata_nse_ingest') ORDER BY rolname",
        )
        state.validate(
            "NEW_ROLE_FLAGS",
            len(role_rows) == 2
            and all(
                x["rolcanlogin"]
                and not any(
                    x[k]
                    for k in (
                        "rolsuper",
                        "rolinherit",
                        "rolcreatedb",
                        "rolcreaterole",
                        "rolreplication",
                        "rolbypassrls",
                    )
                )
                for x in role_rows
            ),
        )
        namespace = one(
            state,
            admin,
            connection,
            """
            SELECT n.oid,owner.rolname AS owner,n.nspacl::text AS stored_acl,
                   has_schema_privilege(to_regrole('mfdata_admin'),n.oid,'USAGE') AS admin_usage,
                   has_schema_privilege(to_regrole('mfdata_admin'),n.oid,'CREATE') AS admin_create,
                   has_schema_privilege(0,n.oid,'USAGE') AS public_usage,
                   has_schema_privilege(0,n.oid,'CREATE') AS public_create
            FROM pg_namespace n JOIN pg_roles owner ON owner.oid=n.nspowner WHERE n.nspname='mf_nse'
        """,
        )
        state.validate(
            "ADMIN_NAMESPACE_BOUNDARY",
            namespace["owner"] == "mfdata_nse_owner"
            and namespace["stored_acl"] is None
            and not namespace["admin_usage"]
            and not namespace["admin_create"]
            and not namespace["public_usage"]
            and not namespace["public_create"],
        )
        defaults_now = rows(state, admin, connection, DEFAULT_ACL_SQL)
        state.validate("ADMIN_DEFAULT_ACL_UNCHANGED", defaults_now == default_acl_before)
        actor_capabilities = source_actor_capability_projection(state, admin, connection)
        validate_source_actor_capabilities(actor_capabilities)
        state.checkpoint(
            "ADMIN_PRECOMMIT_SOURCE_ACTOR_CAPABILITIES_PASS",
            "PASS",
            {
                "projection_sha256": digest(actor_capabilities),
                "writer_select_count": 4,
                "owner_select_count": 0,
            },
        )
        commit(state, "ADMIN_COMMIT_RETURNED", connection)
    state.result["admin_precommit_source_actor_capabilities_sha256"] = digest(actor_capabilities)

    state.enter("DIRECT_IDENTITY")
    for principal, dsn, owner_flag in (
        ("mfdata_nse_owner", owner_dsn, True),
        ("mfdata_nse_ingest", writer_dsn, False),
    ):
        with connect(psycopg, state, principal, dsn, contract) as connection:
            tracked_execute(
                state, principal, connection, "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY"
            )
            set_timeouts(state, principal, connection, contract)
            source_roles.identity(connection, owner=owner_flag)
            rollback(state, principal.upper() + "_IDENTITY_ROLLBACK_RETURNED", connection)
    state.checkpoint("DIRECT_IDENTITIES_PASS", "PASS")

    state.enter("OWNER_INSTALL")
    with connect(psycopg, state, "mfdata_nse_owner", owner_dsn, contract) as connection:
        tracked_execute(state, "mfdata_nse_owner", connection, "BEGIN")
        set_timeouts(state, "mfdata_nse_owner", connection, contract)
        source_roles.identity(connection, owner=True)
        source_storage.install(connection)
        defaults_owner = rows(state, "mfdata_nse_owner", connection, DEFAULT_ACL_SQL)
        state.validate("OWNER_DEFAULT_ACL_UNCHANGED", defaults_owner == default_acl_before)
        tracked_execute(
            state,
            "mfdata_nse_owner",
            connection,
            "GRANT USAGE ON SCHEMA mf_nse TO mfdata_verified_reader",
        )
        tracked_execute(
            state,
            "mfdata_nse_owner",
            connection,
            "GRANT SELECT ON mf_nse.source_routes TO mfdata_verified_reader",
        )
        paired = paired_read_install.install(connection)
        source_roles.identity(connection, owner=True)
        commit(state, "OWNER_COMMIT_RETURNED", connection)
    state.result["paired_install"] = {"state": paired["state"], "changed": paired["changed"]}

    state.enter("POST_COMMIT_READBACK")
    with connect(psycopg, state, "mfdata_nse_ingest", writer_dsn, contract) as connection:
        tracked_execute(
            state,
            "mfdata_nse_ingest",
            connection,
            "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY",
        )
        set_timeouts(state, "mfdata_nse_ingest", connection, contract)
        source_roles.identity(connection)
        rollback(state, "WRITER_READBACK_ROLLBACK_RETURNED", connection)
    reader_surfaces = {}
    with connect(psycopg, state, "mfdata_verified_reader", reader_dsn, contract) as connection:
        tracked_execute(
            state,
            "mfdata_verified_reader",
            connection,
            "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY",
        )
        set_timeouts(state, "mfdata_verified_reader", connection, contract)
        tracked_execute(
            state,
            "mfdata_verified_reader",
            connection,
            "SELECT count(*)::integer AS count FROM mf.funds",
        )
        cursor = tracked_execute(
            state,
            "mfdata_verified_reader",
            connection,
            "SELECT * FROM mf_nse.source_routes LIMIT 0",
        )
        reader_surfaces["source_routes"] = [column.name for column in cursor.description]
        for view, expected_columns in paired_read_profile.VIEW_COLUMNS.items():
            cursor = tracked_execute(
                state,
                "mfdata_verified_reader",
                connection,
                sql.SQL("SELECT * FROM mf_nse.{} LIMIT 0").format(sql.Identifier(view)),
            )
            actual = tuple(column.name for column in cursor.description)
            state.validate("READER_COLUMNS_" + view.upper(), actual == expected_columns)
            reader_surfaces[view] = list(actual)
        rollback(state, "READER_READBACK_ROLLBACK_RETURNED", connection)
    with connect(psycopg, state, admin, admin_dsn, contract) as connection:
        tracked_execute(state, admin, connection, "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        set_timeouts(state, admin, connection, contract)
        reader_catalogue_after = reader_access_profile._catalogue(connection)
        plan_after = reader_access_profile.prepare(reader_catalogue_after)
        broad_reader_policy.require_current_policy(reader_catalogue_after)
        state.validate(
            "RO01_POSTSTATE_NO_PLAN",
            not plan_after["sql"] and not any(plan_after["delta"].values()),
        )
        reader_capability_after = reader_capability_projection(state, admin, connection)
        catalogue_delta = validate_poststate_catalogue(
            reader_catalogue_before,
            reader_catalogue_after,
            reader_capability_before,
            reader_capability_after,
            admin_oid=identity["oid"],
            bootstrap_oid=bootstrap["oid"],
        )
        state.validate(
            "READER_CAPABILITY_UNCHANGED", reader_capability_before == reader_capability_after
        )
        state.checkpoint("EXPECTED_BOOT03_FULL_CATALOGUE_DELTA", "PASS", catalogue_delta)
        final_membership = rows(state, admin, connection, MEMBERSHIP_SQL)
        post_admin_source = one(
            state,
            admin,
            connection,
            """
            SELECT has_schema_privilege(to_regrole('mfdata_admin'),to_regnamespace('mf_nse'),'USAGE') AS usage,
                   has_schema_privilege(to_regrole('mfdata_admin'),to_regnamespace('mf_nse'),'CREATE') AS create,
                   (EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                     WHERE n.nspname='mf_nse' AND c.relkind IN ('r','p','v','m')
                     AND (has_table_privilege(to_regrole('mfdata_admin'),c.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER,MAINTAIN')
                       OR has_any_column_privilege(to_regrole('mfdata_admin'),c.oid,'SELECT,INSERT,UPDATE,REFERENCES')))
                    OR EXISTS(SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                      WHERE n.nspname='mf_nse' AND c.relkind='S'
                      AND has_sequence_privilege(to_regrole('mfdata_admin'),c.oid,'USAGE,SELECT,UPDATE'))) AS relation_capability
        """,
        )
        state.validate(
            "ADMIN_HAS_NO_INHERITED_NSE_PRIVILEGES",
            post_admin_source == {"usage": False, "create": False, "relation_capability": False},
        )
        rollback(state, "ADMIN_READBACK_ROLLBACK_RETURNED", connection)
    with connect(psycopg, state, "mfdata_nse_owner", owner_dsn, contract) as connection:
        tracked_execute(
            state, "mfdata_nse_owner", connection, "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY"
        )
        set_timeouts(state, "mfdata_nse_owner", connection, contract)
        installed = {
            "configuration": one(
                state,
                "mfdata_nse_owner",
                connection,
                "SELECT version,definition_hash FROM mf_nse.configuration WHERE singleton",
            ),
            "source_head": one(
                state, "mfdata_nse_owner", connection, "SELECT * FROM mf_nse.source_head"
            ),
            "route_head": one(
                state, "mfdata_nse_owner", connection, "SELECT * FROM mf_nse.route_match_head"
            ),
        }
        rollback(state, "OWNER_READBACK_ROLLBACK_RETURNED", connection)
    state.result["postconditions"] = {
        "reader_surfaces": reader_surfaces,
        "reader_catalogue_before_sha256": reader_before_sha,
        "reader_catalogue_after_sha256": digest(reader_catalogue_after),
        "reader_capability_before_sha256": reader_capability_before["sha256"],
        "reader_capability_after_sha256": reader_capability_after["sha256"],
        "reader_canonical_capability_unchanged": True,
        "catalogue_delta": catalogue_delta,
        "membership_sha256": digest(final_membership),
        "installed_state_sha256": digest(installed),
        "row_values_recorded": False,
    }
    state.checkpoint("DATABASE_POSTCONDITIONS_PASS", "PASS")
