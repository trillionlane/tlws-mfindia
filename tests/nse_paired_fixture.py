"""Authenticated task-owned PostgreSQL 18 fixture for paired NSE tests only.

Product modules must never import this file. This adapter accepts one exact
CI-owned local descriptor/source binding and a private SCRAM passfile. It never
uses application/shared DSNs, trust, empty passwords, GITHUB_ACTIONS, the legacy
publisher adapter, a provider, or a fallback runtime.
"""

from contextlib import contextmanager
from hashlib import sha256
import ipaddress
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
import pytest

from mfdataindia.nse import source_roles, source_storage


OPT_IN = "MFDATA_NSE_PAIRED_LOCAL_PG"
MANIFEST_ENV = "MFDATA_NSE_PAIRED_RUNTIME_MANIFEST"
MANIFEST_SHA_ENV = "MFDATA_NSE_PAIRED_RUNTIME_MANIFEST_SHA256"
SOURCE_SHA_ENV = "MFDATA_NSE_PAIRED_SOURCE_BINDING_SHA256"
TASK_ENV = "MFDATA_NSE_PAIRED_TASK"
EXPECTED_BASE = "25b22da659afadf419ef8c3987f4eae70ba54b7d"
EXPECTED_FOUNDATION = "1f28f560614416e7d1879f27f4e30c45da870d398c92345d79b647e1891c3a09"
EXPECTED_IMAGE = "sha256:bc06ed2188a33388c6952bc58b9ce06dac389bbded2d70101c7c138218900f2f"
RUNTIME_OWNER_THREAD = "01a12f75-1494-7f90-98aa-9f44a940aa61"
TASK = re.compile(r"mfdata-pg18-paired-20261130-[0-9a-f]{10}")
HASH = re.compile(r"[0-9a-f]{64}")
IDS = re.compile(r"[0-9a-f]{64}")
ROLES = (
    "mfdata_admin", "mfdata_verified_reader", "mfdata_ingest",
    source_roles.OWNER, source_roles.WRITER,
)
PODMAN_EXPANDED_CAP_DROP_ALL = frozenset({
    "CHOWN", "DAC_OVERRIDE", "FOWNER", "FSETID", "KILL",
    "NET_BIND_SERVICE", "SETFCAP", "SETGID", "SETPCAP", "SETUID",
    "SYS_CHROOT",
})
MANIFEST_KEYS = {
    "format", "status", "scope", "runtime_owner_thread", "task", "source_root",
    "source_binding_path", "source_binding_sha256", "runtime_helper_path",
    "runtime_helper_sha256", "container_id", "network_id", "image_id", "platform",
    "host", "port", "container_address", "internal_network",
    "external_default_route", "binary_version", "server", "bootstrap",
    "allowed_roles", "credentials", "attestations",
}
BINDING_KEYS = {
    "base", "candidate_reference_status", "child_paths", "combined_unique_paths",
    "format", "foundation_diff_sha256", "runtime_owner_thread", "scope",
    "source_file_count", "source_root", "source_sha256",
}
DB_ENV = {
    "MF_TEST_DSN", "MFDATAINDIA_DSN", "DATABASE_URL", "PGHOST", "PGPORT",
    "PGDATABASE", "PGUSER", "PGPASSWORD", "PGPASSFILE", "PGSERVICE",
    "PGSERVICEFILE", "PGDATA", "PGOPTIONS", "PGAPPNAME", "PGSSLMODE",
    "PGREQUIRESSL", "PGCHANNELBINDING", "PGTARGETSESSIONATTRS",
}
CLOUD_CREDENTIAL_ENV = {
    "GOOGLE_APPLICATION_CREDENTIALS", "CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE",
    "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN",
    "AZURE_CLIENT_SECRET", "AZURE_CLIENT_CERTIFICATE_PATH",
}

SYNTHETIC_SOURCE_ROWS = (
    {"row_ordinal": 1, "provider_amc_code": "FIXTURE_AMC",
     "assessment_state": "CONFIRMED", "confirmed_amfi_scheme_code": 1},
    {"row_ordinal": 2, "provider_amc_code": "FIXTURE_AMC",
     "assessment_state": "HELD", "confirmed_amfi_scheme_code": None},
)
SYNTHETIC_CANONICAL_ROWS = (
    {"amfi_scheme_code": 1, "amc_id": 1, "group_key": "fixture-family",
     "tlws_mf_id": "fixture-mf-1", "plan_type": "REGULAR",
     "option_type": "GROWTH", "periodicity": None,
     "isin_growth_or_div_payout": "INZZ00000019", "isin_div_reinvest": None,
     "in_scope": True},
)


class FixtureContractError(RuntimeError):
    """Safe allowlisted fixture failure; never includes a secret or raw value."""


def _require(condition, reason):
    if not condition:
        raise FixtureContractError(reason)


def _strict_object(pairs):
    value = {}
    for key, item in pairs:
        _require(key not in value, "PAIRED_FIXTURE_JSON_DUPLICATE")
        value[key] = item
    return value


def _decode_json(raw, reason):
    try:
        return json.loads(raw, object_pairs_hook=_strict_object)
    except FixtureContractError:
        raise
    except (UnicodeDecodeError, ValueError, TypeError):
        raise FixtureContractError(reason) from None


def _safe_path(value, *, root=None, file=True):
    _require(type(value) is str and value.startswith("/"), "PAIRED_FIXTURE_PATH_UNSAFE")
    path = Path(value)
    _require(not path.is_symlink(), "PAIRED_FIXTURE_PATH_UNSAFE")
    try:
        resolved = path.resolve(strict=True)
    except OSError:
        raise FixtureContractError("PAIRED_FIXTURE_PATH_UNSAFE") from None
    _require(path == resolved, "PAIRED_FIXTURE_PATH_UNSAFE")
    if root is not None:
        try:
            resolved.relative_to(root)
        except ValueError:
            raise FixtureContractError("PAIRED_FIXTURE_PATH_UNSAFE") from None
    _require(resolved.is_file() if file else resolved.is_dir(),
             "PAIRED_FIXTURE_PATH_UNSAFE")
    return resolved


def _read_sealed(path, expected, *, root=None, private=False):
    _require(type(expected) is str and HASH.fullmatch(expected),
             "PAIRED_FIXTURE_HASH_INVALID")
    resolved = _safe_path(path, root=root)
    mode = stat.S_IMODE(resolved.stat().st_mode)
    if private:
        _require(mode == 0o600, "PAIRED_FIXTURE_CREDENTIAL_MODE_UNSAFE")
    raw = resolved.read_bytes()
    _require(sha256(raw).hexdigest() == expected, "PAIRED_FIXTURE_HASH_DIFFERS")
    return resolved, raw


def validate_environment(environment):
    _require(environment.get(OPT_IN) == "1", "PAIRED_FIXTURE_OPT_IN_REQUIRED")
    _require(not (DB_ENV & set(environment)), "PAIRED_FIXTURE_INHERITED_DATABASE_ENV")
    _require(not (CLOUD_CREDENTIAL_ENV & set(environment)),
             "PAIRED_FIXTURE_INHERITED_CLOUD_CREDENTIAL_ENV")
    _require(environment.get("GITHUB_ACTIONS") is None,
             "PAIRED_FIXTURE_GITHUB_ACTIONS_FORBIDDEN")
    for name in (MANIFEST_ENV, MANIFEST_SHA_ENV, SOURCE_SHA_ENV, TASK_ENV):
        _require(type(environment.get(name)) is str and environment[name],
                 "PAIRED_FIXTURE_INPUT_MISSING")


def validate_descriptor(value, *, expected_task):
    _require(type(value) is dict and set(value) == MANIFEST_KEYS,
             "PAIRED_FIXTURE_DESCRIPTOR_KEYS_DIFFER")
    _require(
        value["format"] == "mfdata-paired-local-pg18-runtime-v1"
        and value["status"] == "READY_FOR_PAIRED_FIXTURE"
        and value["scope"] == "PAIRED_READ_DISPOSABLE_SYNTHETIC_ONLY"
        and value["runtime_owner_thread"] == RUNTIME_OWNER_THREAD
        and type(expected_task) is str and TASK.fullmatch(expected_task)
        and value["task"] == expected_task,
        "PAIRED_FIXTURE_DESCRIPTOR_IDENTITY_DIFFERS",
    )
    _require(
        IDS.fullmatch(value["container_id"] or "")
        and IDS.fullmatch(value["network_id"] or "")
        and value["image_id"] == EXPECTED_IMAGE
        and value["platform"] == "linux/arm64"
        and value["host"] == "127.0.0.1"
        and type(value["port"]) is int and 1024 <= value["port"] <= 65535
        and type(value["internal_network"]) is bool and value["internal_network"]
        and type(value["external_default_route"]) is bool
        and not value["external_default_route"]
        and value["binary_version"] == "postgres (PostgreSQL) 18.6",
        "PAIRED_FIXTURE_RUNTIME_BOUNDARY_DIFFERS",
    )
    try:
        address = ipaddress.ip_address(value["container_address"])
    except ValueError:
        raise FixtureContractError("PAIRED_FIXTURE_RUNTIME_BOUNDARY_DIFFERS") from None
    _require(address.version == 4 and address.is_private and not address.is_loopback,
             "PAIRED_FIXTURE_RUNTIME_BOUNDARY_DIFFERS")
    _require(
        type(value["server"]) is dict
        and set(value["server"]) == {"version", "version_num", "system_identifier", "listen"}
        and value["server"]["version"] == "18.6"
        and value["server"]["version_num"] == "180006"
        and re.fullmatch(r"[0-9]+", value["server"]["system_identifier"] or "")
        and value["server"]["listen"]
            == "127.0.0.1," + value["container_address"],
        "PAIRED_FIXTURE_SERVER_BOUNDARY_DIFFERS",
    )
    _require(
        value["bootstrap"] == {"database": "postgres", "principal": "mfdata_test_root"}
        and value["allowed_roles"] == list(ROLES),
        "PAIRED_FIXTURE_ROLE_BOUNDARY_DIFFERS",
    )
    _require(
        type(value["credentials"]) is dict
        and set(value["credentials"]) == {
            "kind", "passfile_path", "passfile_sha256", "file_mode"
        }
        and value["credentials"]["kind"] == "CI_GENERATED_LOCAL_SCRAM"
        and value["credentials"]["file_mode"] == "0600"
        and HASH.fullmatch(value["credentials"]["passfile_sha256"] or ""),
        "PAIRED_FIXTURE_CREDENTIAL_BOUNDARY_DIFFERS",
    )
    _require(
        type(value["attestations"]) is dict
        and set(value["attestations"]) == {"image", "container", "network", "process_routes"}
        and all(
            type(item) is dict and set(item) == {"path", "sha256"}
            and HASH.fullmatch(item["sha256"] or "")
            for item in value["attestations"].values()
        ),
        "PAIRED_FIXTURE_ATTESTATION_BOUNDARY_DIFFERS",
    )


def _safe_relative(value):
    _require(type(value) is str and value and not value.startswith("/"),
             "PAIRED_FIXTURE_SOURCE_PATH_UNSAFE")
    path = PurePosixPath(value)
    _require(".." not in path.parts and "." not in path.parts,
             "PAIRED_FIXTURE_SOURCE_PATH_UNSAFE")
    return path


def validate_source_binding(value, *, descriptor):
    _require(type(value) is dict and set(value) == BINDING_KEYS,
             "PAIRED_FIXTURE_SOURCE_BINDING_KEYS_DIFFER")
    _require(
        value["format"] == "paired-clean-integration-source-v1"
        and value["base"] == EXPECTED_BASE
        and value["foundation_diff_sha256"] == EXPECTED_FOUNDATION
        and value["combined_unique_paths"] == 28
        and value["runtime_owner_thread"] == RUNTIME_OWNER_THREAD
        and value["scope"] == "DISPOSABLE_LOCAL_SOURCE_AND_REFERENCE_INSPECTION_ONLY"
        and value["candidate_reference_status"]
            == "UNACCEPTED; not authority for acceptance installation"
        and value["source_root"] == descriptor["source_root"],
        "PAIRED_FIXTURE_SOURCE_BINDING_DIFFERS",
    )
    _require(
        type(value["source_sha256"]) is dict
        and type(value["source_file_count"]) is int
        and value["source_file_count"] == len(value["source_sha256"])
        and all(type(digest) is str and HASH.fullmatch(digest)
                for digest in value["source_sha256"].values()),
        "PAIRED_FIXTURE_SOURCE_BINDING_DIFFERS",
    )
    source_root = _safe_path(value["source_root"], file=False)
    observed = {}
    for relative, expected in value["source_sha256"].items():
        safe = _safe_relative(relative)
        path = _safe_path(str(source_root / safe), root=source_root)
        raw = path.read_bytes()
        digest = sha256(raw).hexdigest()
        _require(digest == expected, "PAIRED_FIXTURE_SOURCE_FILE_DIFFERS")
        observed[str(safe)] = (len(raw), digest)
    _require(
        "src/mfdataindia/nse/__init__.py" in observed
        and "tests/nse_paired_fixture.py" in observed,
        "PAIRED_FIXTURE_IMPORT_ROOTS_MISSING",
    )
    _require(type(value["child_paths"]) is list and len(value["child_paths"]) == 20,
             "PAIRED_FIXTURE_CHILD_BINDING_DIFFERS")
    children = set()
    for child in value["child_paths"]:
        _require(
            type(child) is dict
            and set(child) == {"bytes", "lane", "path", "sha256"}
            and child["lane"] in {"ACCESS_WRITER", "API"}
            and type(child["bytes"]) is int and child["bytes"] >= 0
            and HASH.fullmatch(child["sha256"] or ""),
            "PAIRED_FIXTURE_CHILD_BINDING_DIFFERS",
        )
        safe = str(_safe_relative(child["path"]))
        _require(safe not in children and observed.get(safe) == (
            child["bytes"], child["sha256"]
        ), "PAIRED_FIXTURE_CHILD_BINDING_DIFFERS")
        children.add(safe)
    return source_root


def _one(value, reason):
    if type(value) is list:
        _require(len(value) == 1 and type(value[0]) is dict, reason)
        return value[0]
    _require(type(value) is dict, reason)
    return value


def _capabilities_closed(host, process):
    dropped = host.get("CapDrop")
    expanded_all = (
        type(dropped) is list
        and len(dropped) == len(PODMAN_EXPANDED_CAP_DROP_ALL)
        and set(dropped) == PODMAN_EXPANDED_CAP_DROP_ALL
    )
    raw = process.get("raw_observation")
    masks = re.findall(
        r"^(CapInh|CapPrm|CapEff|CapBnd|CapAmb):\s*([0-9A-Fa-f]{16})$",
        raw if type(raw) is str else "",
        re.MULTILINE,
    )
    observed_masks = {name: value.lower() for name, value in masks}
    all_masks_zero = (
        len(masks) == 5
        and set(observed_masks) == {"CapInh", "CapPrm", "CapEff", "CapBnd", "CapAmb"}
        and set(observed_masks.values()) == {"0000000000000000"}
        and process.get("cap_eff") == observed_masks.get("CapEff")
        and process.get("cap_bnd") == observed_masks.get("CapBnd")
    )
    return (
        (dropped == ["ALL"] or expanded_all)
        and host.get("CapAdd") == []
        and host.get("Privileged") is False
        and all_masks_zero
    )


def validate_attestations(values, *, descriptor):
    image = _one(values["image"], "PAIRED_FIXTURE_IMAGE_ATTESTATION_DIFFERS")
    container = _one(values["container"], "PAIRED_FIXTURE_CONTAINER_ATTESTATION_DIFFERS")
    network = _one(values["network"], "PAIRED_FIXTURE_NETWORK_ATTESTATION_DIFFERS")
    process = _one(values["process_routes"], "PAIRED_FIXTURE_PROCESS_ATTESTATION_DIFFERS")
    _require(
        image.get("Id") == descriptor["image_id"]
        and image.get("Os") == "linux" and image.get("Architecture") == "arm64",
        "PAIRED_FIXTURE_IMAGE_ATTESTATION_DIFFERS",
    )
    config = container.get("Config", {})
    host = container.get("HostConfig", {})
    state = container.get("State", {})
    networks = container.get("NetworkSettings", {}).get("Networks", {})
    ports = container.get("NetworkSettings", {}).get("Ports", {})
    labels = config.get("Labels") or {}
    _require(
        container.get("Id") == descriptor["container_id"]
        and container.get("Image") == descriptor["image_id"]
        and state.get("Running") is True
        and str(config.get("User", "")).split(":")[0] == "70"
        and descriptor["task"] in labels.values()
        and _capabilities_closed(host, process)
        and "no-new-privileges" in (host.get("SecurityOpt") or [])
        and host.get("ReadonlyRootfs") is True
        and host.get("Memory") == 805306368
        and host.get("NanoCpus") == 2000000000
        and host.get("PidsLimit") == 128
        and len(networks) == 1
        and next(iter(networks.values())).get("NetworkID") == descriptor["network_id"]
        and next(iter(networks.values())).get("IPAddress") == descriptor["container_address"]
        and ports.get("5432/tcp") == [{
            "HostIp": "127.0.0.1", "HostPort": str(descriptor["port"])
        }],
        "PAIRED_FIXTURE_CONTAINER_ATTESTATION_DIFFERS",
    )
    network_labels = network.get("Labels") or {}
    containers = network.get("Containers") or {}
    _require(
        network.get("Id") == descriptor["network_id"]
        and network.get("Internal") is True
        and descriptor["task"] in network_labels.values()
        and set(containers) == {descriptor["container_id"]},
        "PAIRED_FIXTURE_NETWORK_ATTESTATION_DIFFERS",
    )
    _require(
        process.get("format") == "mfdata-paired-process-routes-v1"
        and process.get("container_id") == descriptor["container_id"]
        and process.get("uid") == 70 and process.get("gid") == 70
        and process.get("cap_eff") == "0000000000000000"
        and process.get("cap_bnd") == "0000000000000000"
        and process.get("no_new_privs") is True
        and process.get("external_default_route") is False
        and process.get("tmpfs_only") is True,
        "PAIRED_FIXTURE_PROCESS_ATTESTATION_DIFFERS",
    )


def _split_pgpass(line):
    fields, current, escaped = [], [], False
    for character in line:
        if escaped:
            current.append(character)
            escaped = False
        elif character == "\\":
            escaped = True
        elif character == ":":
            fields.append("".join(current))
            current = []
        else:
            current.append(character)
    _require(not escaped, "PAIRED_FIXTURE_CREDENTIAL_FORMAT_DIFFERS")
    fields.append("".join(current))
    _require(len(fields) == 5, "PAIRED_FIXTURE_CREDENTIAL_FORMAT_DIFFERS")
    return fields


def parse_passfile(raw, *, descriptor):
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise FixtureContractError("PAIRED_FIXTURE_CREDENTIAL_FORMAT_DIFFERS") from None
    entries = {}
    for line in text.splitlines():
        _require(line and not line.startswith("#"),
                 "PAIRED_FIXTURE_CREDENTIAL_FORMAT_DIFFERS")
        host, port, database, principal, password = _split_pgpass(line)
        _require(
            host == descriptor["host"] and port == str(descriptor["port"])
            and database in {"postgres", "mfdataindia"}
            and principal in {*ROLES, descriptor["bootstrap"]["principal"]}
            and password and principal not in entries,
            "PAIRED_FIXTURE_CREDENTIAL_FORMAT_DIFFERS",
        )
        entries[principal] = password
    _require(
        set(entries) == {*ROLES, descriptor["bootstrap"]["principal"]},
        "PAIRED_FIXTURE_CREDENTIAL_FORMAT_DIFFERS",
    )
    return entries


def load_controlled_runtime(environment=None):
    environment = dict(os.environ if environment is None else environment)
    validate_environment(environment)
    manifest_path, manifest_raw = _read_sealed(
        environment[MANIFEST_ENV], environment[MANIFEST_SHA_ENV]
    )
    descriptor = _decode_json(manifest_raw, "PAIRED_FIXTURE_DESCRIPTOR_INVALID")
    validate_descriptor(descriptor, expected_task=environment[TASK_ENV])
    evidence_root = manifest_path.parent.resolve()
    _require(descriptor["source_binding_sha256"] == environment[SOURCE_SHA_ENV],
             "PAIRED_FIXTURE_SOURCE_BINDING_DIFFERS")
    _, binding_raw = _read_sealed(
        descriptor["source_binding_path"], descriptor["source_binding_sha256"],
        root=evidence_root,
    )
    binding = _decode_json(binding_raw, "PAIRED_FIXTURE_SOURCE_BINDING_INVALID")
    source_root = validate_source_binding(binding, descriptor=descriptor)
    _read_sealed(
        descriptor["runtime_helper_path"], descriptor["runtime_helper_sha256"],
        root=evidence_root,
    )
    attestations = {}
    for name, item in descriptor["attestations"].items():
        _, raw = _read_sealed(item["path"], item["sha256"], root=evidence_root)
        attestations[name] = _decode_json(raw, "PAIRED_FIXTURE_ATTESTATION_INVALID")
    validate_attestations(attestations, descriptor=descriptor)
    passfile, credential_raw = _read_sealed(
        descriptor["credentials"]["passfile_path"],
        descriptor["credentials"]["passfile_sha256"],
        root=evidence_root, private=True,
    )
    passwords = parse_passfile(credential_raw, descriptor=descriptor)
    return {"descriptor": descriptor, "source_root": source_root,
            "passfile": passfile, "passwords": passwords}


def connect(cluster, role, *, database="mfdataindia", autocommit=True):
    descriptor = cluster["descriptor"]
    bootstrap = descriptor["bootstrap"]["principal"]
    principals = {*ROLES, bootstrap}
    _require(
        descriptor["host"] == "127.0.0.1"
        and type(descriptor["port"]) is int
        and 1024 <= descriptor["port"] <= 65535
        and type(descriptor["task"]) is str and TASK.fullmatch(descriptor["task"]),
        "PAIRED_FIXTURE_RUNTIME_BOUNDARY_DIFFERS",
    )
    _require(role in principals,
             "PAIRED_FIXTURE_ROLE_BOUNDARY_DIFFERS")
    _require(
        type(database) is str
        and database in ({"postgres", "mfdataindia"} if role == bootstrap
                         else {"mfdataindia"}),
        "PAIRED_FIXTURE_DATABASE_BOUNDARY_DIFFERS",
    )
    passwords = cluster.get("passwords")
    _require(
        type(passwords) is dict and set(passwords) == principals
        and all(type(passwords[name]) is str and passwords[name]
                for name in principals),
        "PAIRED_FIXTURE_CREDENTIAL_FORMAT_DIFFERS",
    )
    try:
        return psycopg.connect(
            host=descriptor["host"], port=descriptor["port"], dbname=database,
            user=role, password=passwords[role], sslmode="disable",
            gssencmode="disable", connect_timeout=5, autocommit=autocommit,
            row_factory=dict_row,
        )
    except psycopg.Error:
        raise FixtureContractError("PAIRED_FIXTURE_CONNECTION_FAILED") from None


def _preflight_and_create_roles(cluster):
    descriptor = cluster["descriptor"]
    principal = descriptor["bootstrap"]["principal"]
    with connect(cluster, principal, database="postgres") as root:
        observed = root.execute(
            """SELECT current_database() AS database,current_user AS principal,
            session_user AS session,current_setting('server_version') AS version,
            current_setting('server_version_num') AS version_num,
            current_setting('password_encryption') AS password_encryption,
            current_setting('listen_addresses') AS listen,
            (SELECT system_identifier::text FROM pg_control_system()) AS system_identifier"""
        ).fetchone()
        _require(observed == {
            "database": "postgres", "principal": principal, "session": principal,
            "version": descriptor["server"]["version"],
            "version_num": descriptor["server"]["version_num"],
            "password_encryption": "scram-sha-256",
            "listen": descriptor["server"]["listen"],
            "system_identifier": descriptor["server"]["system_identifier"],
        }, "PAIRED_FIXTURE_LIVE_SERVER_DIFFERS")
        hba = root.execute(
            """SELECT type,database,user_name,address,auth_method,error
            FROM pg_hba_file_rules WHERE type LIKE 'host%' ORDER BY line_number"""
        ).fetchall()
        _require(
            hba and all(
                not row["error"] and row["auth_method"] == "scram-sha-256"
                for row in hba
            ),
            "PAIRED_FIXTURE_AUTHENTICATION_UNSAFE",
        )
        existing_roles = root.execute(
            "SELECT rolname FROM pg_roles WHERE rolname=ANY(%s) ORDER BY rolname",
            (list(ROLES),),
        ).fetchall()
        database = root.execute(
            "SELECT datname FROM pg_database WHERE datname='mfdataindia'"
        ).fetchall()
        _require(existing_roles == [] and database == [], "PAIRED_FIXTURE_NOT_FRESH")
        for role in ROLES:
            root.execute(sql.SQL(
                "CREATE ROLE {} LOGIN PASSWORD {} NOINHERIT NOSUPERUSER NOCREATEDB "
                "NOCREATEROLE NOREPLICATION NOBYPASSRLS"
            ).format(sql.Identifier(role), sql.Literal(cluster["passwords"][role])))


@pytest.fixture(scope="session")
def paired_cluster():
    if os.environ.get(OPT_IN) != "1":
        pytest.skip(f"set {OPT_IN}=1 with the reviewed authenticated descriptor")
    cluster = load_controlled_runtime()
    _preflight_and_create_roles(cluster)
    yield cluster


def _create_database(cluster, *, reader_usage):
    principal = cluster["descriptor"]["bootstrap"]["principal"]
    with connect(cluster, principal, database="postgres") as root:
        _require(not root.execute(
            "SELECT 1 FROM pg_database WHERE datname='mfdataindia'"
        ).fetchone(), "PAIRED_FIXTURE_DATABASE_REENTRY")
        root.execute("CREATE DATABASE mfdataindia")
    with connect(cluster, principal) as root:
        root.execute("CREATE SCHEMA mf AUTHORIZATION mfdata_admin")
        root.execute(sql.SQL("CREATE SCHEMA mf_nse AUTHORIZATION {}").format(
            sql.Identifier(source_roles.OWNER)
        ))
        root.execute("CREATE TABLE mf.amcs(amc_id integer PRIMARY KEY,amfi_amc_name text NOT NULL)")
        root.execute("""CREATE TABLE mf.funds(
            amfi_scheme_code integer PRIMARY KEY,amc_id integer NOT NULL REFERENCES mf.amcs,
            plan_type text NOT NULL,option_type text NOT NULL,in_scope boolean NOT NULL,
            isin_growth_or_div_payout text,isin_div_reinvest text)""")
        root.execute("CREATE TABLE mf.nav_history(amfi_scheme_code integer,nav_date date,nav numeric,source text)")
        root.execute("CREATE TABLE mf.dataset_summary(singleton boolean PRIMARY KEY CHECK(singleton),dataset_version text NOT NULL)")
        root.execute("INSERT INTO mf.amcs VALUES(1,'Fixture Mutual Fund')")
        root.execute("INSERT INTO mf.funds VALUES(1,1,'REGULAR','GROWTH',true,'INZZ00000019',NULL)")
        root.execute("INSERT INTO mf.dataset_summary VALUES(true,'fixture-v1')")
        root.execute(sql.SQL("GRANT USAGE ON SCHEMA mf TO {}").format(
            sql.Identifier(source_roles.WRITER)
        ))
        root.execute(sql.SQL(
            "GRANT SELECT ON mf.amcs,mf.funds,mf.nav_history,mf.dataset_summary TO {}"
        ).format(sql.Identifier(source_roles.WRITER)))
    with connect(cluster, source_roles.OWNER, autocommit=False) as owner:
        owner.execute("BEGIN")
        source_storage.install(owner)
        owner.execute("GRANT SELECT ON mf_nse.source_routes TO mfdata_verified_reader")
        if reader_usage:
            owner.execute("GRANT USAGE ON SCHEMA mf_nse TO mfdata_verified_reader")
        owner.commit()


@pytest.fixture
def paired_database_factory(paired_cluster):
    @contextmanager
    def factory(*, reader_usage=False):
        _create_database(paired_cluster, reader_usage=reader_usage)
        try:
            yield paired_cluster
        finally:
            principal = paired_cluster["descriptor"]["bootstrap"]["principal"]
            with connect(paired_cluster, principal, database="postgres") as root:
                root.execute("DROP DATABASE mfdataindia WITH (FORCE)")

    yield factory


def owner_connection(cluster, *, autocommit=False):
    return connect(cluster, source_roles.OWNER, autocommit=autocommit)


def writer_connection(cluster, *, autocommit=True):
    return connect(cluster, source_roles.WRITER, autocommit=autocommit)


def reader_connection(cluster):
    conn = connect(cluster, "mfdata_verified_reader", autocommit=False)
    conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
    return conn
