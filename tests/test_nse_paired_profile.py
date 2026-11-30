from copy import deepcopy
from hashlib import sha256
import inspect
import json

from psycopg.pq import TransactionStatus
import pytest

from mfdataindia.nse import contract as c
from mfdataindia.nse import paired_read_install
from mfdataindia.nse import paired_read_profile as profile
from mfdataindia.nse import route_match_persistence as persistence
import nse_paired_fixture as fixture


def test_052_is_closed_nse_only_and_hash_pinned():
    sql = profile.MIGRATION.read_text()
    assert profile.migration_hash() == profile.MIGRATION_SHA256
    assert sql.count("CREATE VIEW mf_nse.paired_v2_") == 4
    assert sql.count("security_barrier=true, security_invoker=false") == 4
    assert "GRANT USAGE ON SCHEMA mf_nse TO mfdata_verified_reader" in sql
    assert sql.count("GRANT SELECT ON mf_nse.paired_v2_") == 1
    assert "mf.fund" not in sql and "SECURITY DEFINER" not in sql
    assert "GRANT SELECT ON mf_nse.source_routes" not in sql
    assert "COMMIT" not in sql and "SET ROLE" not in sql


def test_projection_columns_are_closed_and_ordered():
    assert tuple(profile.VIEW_COLUMNS) == (
        "paired_v2_header", "paired_v2_variants",
        "paired_v2_occurrences", "paired_v2_witnesses",
    )
    assert tuple(map(len, profile.VIEW_COLUMNS.values())) == (31, 17, 24, 19)
    assert profile.VIEW_COLUMNS["paired_v2_header"][-1] == "pair_consistent"
    assert profile.VIEW_COLUMNS["paired_v2_occurrences"][18] \
        == "literal_nse_reinvestment_flag"


def test_observed_legacy_seal_requires_exact_v2_delta(monkeypatch):
    base = {
        "profile": persistence.CATALOGUE_PROFILE,
        "namespace": {
            "nspname": "mf_nse", "owner": "mfdata_nse_owner",
            "acl": [
                ["mfdata_nse_owner", "mfdata_nse_owner", "CREATE", False],
                ["mfdata_nse_owner", "mfdata_nse_owner", "USAGE", False],
            ],
        },
        "relations": [], "constraints": [], "functions": [], "triggers": [],
    }
    expected = c.digest(base)
    extended = deepcopy(base)
    extended["namespace"]["acl"].append(
        ["mfdata_nse_owner", profile.READER, "USAGE", False]
    )
    monkeypatch.setattr(persistence, "_catalogue_document", lambda conn: extended)
    monkeypatch.setattr(persistence, "CATALOGUE_SHA256", expected)
    assert profile.observed_legacy_catalogue_sha256(object()) == expected

    extended["namespace"]["acl"].append(
        ["mfdata_nse_owner", "unexpected", "USAGE", False]
    )
    with pytest.raises(c.ImportError, match="PAIRED_READ_LEGACY_CATALOGUE_DIFFERS"):
        profile.observed_legacy_catalogue_sha256(object())


def test_reader_signature_and_observed_verifier_have_no_expected_hash_input():
    assert str(inspect.signature(profile.verify_reader)) == "(conn) -> 'None'"
    assert str(inspect.signature(profile.installed_document)) == "(conn)"
    assert str(inspect.signature(profile.verify_installed)) == "(conn)"


class _Info:
    transaction_status = TransactionStatus.INTRANS


class _Rows:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


class ReaderConnection:
    info = _Info()

    def __init__(self):
        self.queries = []

    def execute(self, query, params=None):
        self.queries.append((query, params))
        return _Rows({
            "database": "mfdataindia", "principal": profile.READER,
            "session": profile.READER, "read_only": "on",
            "isolation": "repeatable read", "rolsuper": False,
            "rolinherit": False, "rolcreatedb": False, "rolcreaterole": False,
            "rolreplication": False, "rolbypassrls": False, "membership": False,
        })


def test_verify_reader_is_read_only_and_calls_observed_installation(monkeypatch):
    conn = ReaderConnection()
    calls = []
    monkeypatch.setattr(profile, "_reference", lambda: {"format": profile.PROFILE})
    monkeypatch.setattr(profile, "verify_installed", lambda actual: calls.append(actual))
    assert profile.verify_reader(conn) is None
    assert calls == [conn]
    rendered = "\n".join(query for query, _ in conn.queries).upper()
    assert all(token not in rendered for token in (
        "INSERT ", "UPDATE ", "DELETE ", "CREATE ", "ALTER ", "GRANT ",
        "REVOKE ", "SET ROLE", "COMMIT", "ROLLBACK",
    ))


def test_dependency_queries_recurse_through_all_existing_nse_views():
    source = inspect.getsource(profile.installed_document)
    assert source.count("WITH RECURSIVE direct_edges") == 2
    assert "dependent.relkind='v'" in source
    assert "WHERE dependent=ANY(%s)" in source
    assert "e.ref_schema='mf_nse'" in source
    assert "dependent.relname=ANY(%s)" not in source
    assert "pg_operator" in source and "pg_type" in source
    verifier = inspect.getsource(profile.verify_installed)
    assert "PG_CATALOG_CLOSURE" in verifier
    assert profile.PG_CATALOG_CLOSURE["pg_depend_is_authority"] is False
    assert profile.PG_CATALOG_CLOSURE["types_bound_by"] \
        == "relations.columns_sha256"
    assert set(profile.PG_CATALOG_CLOSURE["functions"]) == {
        "pg_catalog.convert_to(text,name)",
        "pg_catalog.encode(bytea,text)",
        "pg_catalog.sha256(bytea)",
    }


def test_v2_inventory_and_capabilities_cover_the_closed_boundary():
    assert set(profile.PRIVATE_PRINCIPALS) == {"mfdata_verified_reader", "PUBLIC"}
    assert profile.PRIVATE_RELATION_SELECT == {
        "source_routes", "paired_v2_header", "paired_v2_variants",
        "paired_v2_occurrences", "paired_v2_witnesses",
    }
    verifier = inspect.getsource(profile.verify_installed)
    inventory = inspect.getsource(profile.extension_inventory)
    observed = inspect.getsource(profile.installed_document)
    defaults = inspect.getsource(profile.default_privilege_document)
    authority = inspect.getsource(profile.reader_authority_document)
    assert "extension_occupied_count(conn) == len(VIEWS)" in verifier
    assert "pg_class" in inventory and "pg_proc" in inventory
    assert "pg_type" in inventory and "pg_trigger" in inventory
    assert all(name in observed for name in (
        "has_schema_privilege", "has_table_privilege", "has_column_privilege",
        "has_sequence_privilege", "has_function_privilege",
        "WITH GRANT OPTION", "PRIVATE_PRINCIPALS",
    ))
    assert "pg_default_acl" in defaults and "acldefault" in defaults
    assert "pg_auth_members" in authority and "rolinherit" in authority


def _capability_row(
    role, kind, object_name, privilege, allowed, *,
    subobject=None, grant_option=False,
):
    return {
        "role_name": role, "kind": kind, "object_name": object_name,
        "subobject": subobject, "privilege": privilege,
        "grant_option": grant_option, "allowed": allowed,
    }


def _minimum_private_matrix():
    rows = []
    for role in profile.PRIVATE_PRINCIPALS:
        for privilege in ("USAGE", "CREATE"):
            for grant_option in (False, True):
                rows.append(_capability_row(
                    role, "schema", "mf_nse", privilege,
                    role == profile.READER and privilege == "USAGE"
                    and not grant_option,
                    grant_option=grant_option,
                ))
    return rows


def test_complete_private_matrix_allows_only_closed_reader_surface():
    rows = _minimum_private_matrix()
    rows.extend([
        _capability_row(
            profile.READER, "relation", "mf_nse.paired_v2_header",
            "SELECT", True,
        ),
        _capability_row(
            profile.READER, "column", "mf_nse.source_routes", "SELECT", True,
            subobject="snapshot_id",
        ),
        _capability_row(
            profile.READER, "relation", "mf_nse.unrelated_private",
            "SELECT", False,
        ),
        _capability_row(
            "PUBLIC", "function", "mf_nse.private_probe()", "EXECUTE", False,
        ),
    ])
    result = profile.verify_private_capability_matrix(rows)
    assert result["policy"] == profile.PRIVATE_CAPABILITY_POLICY
    assert c.HASH.fullmatch(result["policy_sha256"])


@pytest.mark.parametrize("unsafe", [
    _capability_row(
        profile.READER, "relation", "mf_nse.route_match_runs", "SELECT", True,
    ),
    _capability_row(
        profile.READER, "column", "mf_nse.route_match_runs", "SELECT", True,
        subobject="run_hash",
    ),
    _capability_row(
        "PUBLIC", "function", "mf_nse.new_private_probe()", "EXECUTE", True,
    ),
    _capability_row(
        profile.READER, "relation", "mf_nse.unprefixed_extra", "SELECT", True,
    ),
    _capability_row(
        profile.READER, "relation", "mf_nse.paired_v2_header", "SELECT", True,
        grant_option=True,
    ),
])
def test_complete_private_matrix_rejects_private_public_or_grant_option_drift(unsafe):
    with pytest.raises(c.ImportError, match="PAIRED_READ_PRIVATE_ACCESS_DIFFERS"):
        profile.verify_private_capability_matrix(_minimum_private_matrix() + [unsafe])


def test_unknown_writer_profile_fails_before_connection_use():
    class NoConnection:
        @property
        def info(self):
            raise AssertionError("connection observed")

    with pytest.raises(c.ImportError, match="ROUTE_MATCH_WRITER_PROFILE_INVALID"):
        persistence.install(NoConnection(), writer_profile="REQUEST_SELECTED")


def test_reviewed_reference_is_the_exact_approved_pin():
    assert profile.REFERENCE_REVIEW_STATUS == "REVIEWED_ACCEPTED"
    assert profile.REFERENCE_SHA256 \
        == "3f6da988bf4656f7bb4d9a13b6ebd00e43ef9e89893ef1a6627bfb7b7d5c6307"
    assert sha256(profile.REFERENCE.read_bytes()).hexdigest() == profile.REFERENCE_SHA256
    assert profile.require_accepted_reference()["format"] == profile.PROFILE


def test_missing_preserved_source_select_precedes_boundary_comparison(monkeypatch):
    class Connection:
        info = _Info()

    events = []
    monkeypatch.setattr(profile, "require_accepted_reference", lambda: {})
    monkeypatch.setattr(
        paired_read_install.source_roles, "identity", lambda conn, owner: None
    )
    monkeypatch.setattr(paired_read_install.source_storage, "verify", lambda conn: None)
    monkeypatch.setattr(
        paired_read_install.route_match_persistence, "_migration_hash", lambda: None
    )
    monkeypatch.setattr(profile, "migration_hash", lambda: None)
    monkeypatch.setattr(
        paired_read_install, "_reader_source_select",
        lambda conn: events.append("source-select") or False,
    )
    monkeypatch.setattr(
        profile, "verify_source_boundary",
        lambda conn: events.append("source-boundary"),
    )
    monkeypatch.setattr(
        paired_read_install, "_source_routes_acl",
        lambda conn: pytest.fail("ACL observed after missing SELECT"),
    )
    with pytest.raises(c.ImportError, match="LEGACY_SOURCE_ROUTES_SELECT_MISSING"):
        paired_read_install.install(Connection())
    assert events == ["source-select"]


def runtime_descriptor():
    task = "mfdata-pg18-paired-20261130-0123456789"
    address = "10.89.2.3"
    sealed = {"path": "/controlled/evidence/value.json", "sha256": "1" * 64}
    return {
        "format": "mfdata-paired-local-pg18-runtime-v1",
        "status": "READY_FOR_PAIRED_FIXTURE",
        "scope": "PAIRED_READ_DISPOSABLE_SYNTHETIC_ONLY",
        "runtime_owner_thread": fixture.RUNTIME_OWNER_THREAD,
        "task": task,
        "source_root": "/controlled/source",
        "source_binding_path": "/controlled/evidence/source.json",
        "source_binding_sha256": "2" * 64,
        "runtime_helper_path": "/controlled/evidence/helper.py",
        "runtime_helper_sha256": "3" * 64,
        "container_id": "4" * 64,
        "network_id": "5" * 64,
        "image_id": fixture.EXPECTED_IMAGE,
        "platform": "linux/arm64",
        "host": "127.0.0.1",
        "port": 61234,
        "container_address": address,
        "internal_network": True,
        "external_default_route": False,
        "binary_version": "postgres (PostgreSQL) 18.6",
        "server": {
            "version": "18.6", "version_num": "180006",
            "system_identifier": "123456789", "listen": "127.0.0.1," + address,
        },
        "bootstrap": {"database": "postgres", "principal": "mfdata_test_root"},
        "allowed_roles": list(fixture.ROLES),
        "credentials": {
            "kind": "CI_GENERATED_LOCAL_SCRAM",
            "passfile_path": "/controlled/evidence/credentials.pgpass",
            "passfile_sha256": "6" * 64,
            "file_mode": "0600",
        },
        "attestations": {
            name: {**sealed, "path": f"/controlled/evidence/{name}.json"}
            for name in ("image", "container", "network", "process_routes")
        },
    }


def test_authenticated_descriptor_exact_valid_contract():
    value = runtime_descriptor()
    assert fixture.validate_descriptor(value, expected_task=value["task"]) is None


@pytest.mark.parametrize("mutation", [
    lambda value: value.update(extra=True),
    lambda value: value.update(task="wrong"),
    lambda value: value.update(image_id="sha256:" + "0" * 64),
    lambda value: value.update(host="0.0.0.0"),
    lambda value: value.update(port=80),
    lambda value: value.update(container_address="8.8.8.8"),
    lambda value: value.update(internal_network=False),
    lambda value: value["server"].update(listen="*"),
    lambda value: value["allowed_roles"].append("extra"),
    lambda value: value["credentials"].update(kind="EMPTY_PASSWORD"),
    lambda value: value["attestations"].pop("network"),
])
def test_authenticated_descriptor_rejects_malformed_or_wrong_boundary(mutation):
    value = runtime_descriptor()
    mutation(value)
    with pytest.raises(fixture.FixtureContractError):
        fixture.validate_descriptor(value, expected_task=runtime_descriptor()["task"])


@pytest.mark.parametrize("forbidden", [
    "MF_TEST_DSN", "DATABASE_URL", "PGHOST", "GITHUB_ACTIONS",
    "GOOGLE_APPLICATION_CREDENTIALS", "AWS_SECRET_ACCESS_KEY",
])
def test_authenticated_environment_rejects_inherited_authority(forbidden):
    environment = {
        fixture.OPT_IN: "1", fixture.MANIFEST_ENV: "/controlled/manifest.json",
        fixture.MANIFEST_SHA_ENV: "1" * 64, fixture.SOURCE_SHA_ENV: "2" * 64,
        fixture.TASK_ENV: runtime_descriptor()["task"], forbidden: "secret-marker",
    }
    with pytest.raises(fixture.FixtureContractError) as error:
        fixture.validate_environment(environment)
    assert "secret-marker" not in str(error.value)


def test_authenticated_json_rejects_duplicate_members():
    with pytest.raises(fixture.FixtureContractError, match="PAIRED_FIXTURE_JSON_DUPLICATE"):
        fixture._decode_json(b'{"task":"one","task":"two"}', "INVALID")


def test_private_scram_passfile_is_closed_and_secret_safe():
    descriptor = runtime_descriptor()
    marker = "synthetic-secret-must-not-leak"
    lines = []
    for principal in (*fixture.ROLES, descriptor["bootstrap"]["principal"]):
        database = "postgres" if principal == "mfdata_test_root" else "mfdataindia"
        lines.append(f"127.0.0.1:61234:{database}:{principal}:{marker}-{principal}")
    parsed = fixture.parse_passfile(("\n".join(lines) + "\n").encode(),
                                    descriptor=descriptor)
    assert set(parsed) == {*fixture.ROLES, "mfdata_test_root"}
    assert all(value.startswith(marker) for value in parsed.values())
    with pytest.raises(fixture.FixtureContractError) as error:
        fixture.parse_passfile((lines[0] + "\n" + lines[0] + "\n").encode(),
                               descriptor=descriptor)
    assert marker not in str(error.value)


def attestation_documents(descriptor):
    task = descriptor["task"]
    container_id = descriptor["container_id"]
    network_id = descriptor["network_id"]
    return {
        "image": [{"Id": descriptor["image_id"], "Os": "linux", "Architecture": "arm64"}],
        "container": [{
            "Id": container_id, "Image": descriptor["image_id"],
            "State": {"Running": True},
            "Config": {"User": "70:70", "Labels": {"task": task}},
            "HostConfig": {
                "CapDrop": ["ALL"], "CapAdd": [], "Privileged": False,
                "SecurityOpt": ["no-new-privileges"],
                "ReadonlyRootfs": True, "Memory": 805306368,
                "NanoCpus": 2000000000, "PidsLimit": 128,
            },
            "NetworkSettings": {
                "Networks": {"internal": {
                    "NetworkID": network_id,
                    "IPAddress": descriptor["container_address"],
                }},
                "Ports": {"5432/tcp": [{
                    "HostIp": "127.0.0.1", "HostPort": str(descriptor["port"]),
                }]},
            },
        }],
        "network": [{
            "Id": network_id, "Internal": True, "Labels": {"task": task},
            "Containers": {container_id: {}},
        }],
        "process_routes": {
            "format": "mfdata-paired-process-routes-v1", "container_id": container_id,
            "uid": 70, "gid": 70, "cap_eff": "0000000000000000",
            "cap_bnd": "0000000000000000", "no_new_privs": True,
            "external_default_route": False, "tmpfs_only": True,
            "raw_observation": (
                "uid=70(postgres) gid=70(postgres) groups=70(postgres)\n"
                "CapInh:\t0000000000000000\nCapPrm:\t0000000000000000\n"
                "CapEff:\t0000000000000000\nCapBnd:\t0000000000000000\n"
                "CapAmb:\t0000000000000000\nNoNewPrivs:\t1\n"
            ),
        },
    }


def test_authenticated_attestations_pin_hardened_private_runtime():
    descriptor = runtime_descriptor()
    values = attestation_documents(descriptor)
    assert fixture.validate_attestations(values, descriptor=descriptor) is None
    changed = deepcopy(values)
    changed["container"][0]["HostConfig"]["ReadonlyRootfs"] = False
    with pytest.raises(fixture.FixtureContractError):
        fixture.validate_attestations(changed, descriptor=descriptor)


def test_podman_expanded_drop_all_is_equivalent_only_with_zero_capabilities():
    descriptor = runtime_descriptor()
    values = attestation_documents(descriptor)
    values["container"][0]["HostConfig"]["CapDrop"] = sorted(
        fixture.PODMAN_EXPANDED_CAP_DROP_ALL
    )
    assert fixture.validate_attestations(values, descriptor=descriptor) is None

    for field, raw_name in (("cap_eff", "CapEff"), ("cap_bnd", "CapBnd")):
        changed = deepcopy(values)
        changed["process_routes"][field] = "0000000000000001"
        with pytest.raises(
            fixture.FixtureContractError,
            match="PAIRED_FIXTURE_CONTAINER_ATTESTATION_DIFFERS",
        ):
            fixture.validate_attestations(changed, descriptor=descriptor)
        changed = deepcopy(values)
        changed["process_routes"]["raw_observation"] = changed[
            "process_routes"
        ]["raw_observation"].replace(
            raw_name + ":\t0000000000000000",
            raw_name + ":\t0000000000000001",
        )
        with pytest.raises(
            fixture.FixtureContractError,
            match="PAIRED_FIXTURE_CONTAINER_ATTESTATION_DIFFERS",
        ):
            fixture.validate_attestations(changed, descriptor=descriptor)


@pytest.mark.parametrize("mask", ["CapInh", "CapPrm", "CapAmb"])
def test_expanded_drop_all_rejects_nonzero_inheritable_permitted_or_ambient(mask):
    descriptor = runtime_descriptor()
    values = attestation_documents(descriptor)
    values["container"][0]["HostConfig"]["CapDrop"] = sorted(
        fixture.PODMAN_EXPANDED_CAP_DROP_ALL
    )
    values["process_routes"]["raw_observation"] = values[
        "process_routes"
    ]["raw_observation"].replace(
        mask + ":\t0000000000000000", mask + ":\t0000000000000001"
    )
    with pytest.raises(
        fixture.FixtureContractError,
        match="PAIRED_FIXTURE_CONTAINER_ATTESTATION_DIFFERS",
    ):
        fixture.validate_attestations(values, descriptor=descriptor)


@pytest.mark.parametrize("mutation", [
    lambda raw: raw.replace("CapAmb:\t0000000000000000\n", ""),
    lambda raw: raw + "CapAmb:\t0000000000000000\n",
    lambda raw: raw.replace("CapAmb:\t0000000000000000", "CapUnknown:\t0000000000000000"),
])
def test_expanded_drop_all_rejects_missing_duplicate_or_unknown_mask_shape(mutation):
    descriptor = runtime_descriptor()
    values = attestation_documents(descriptor)
    values["container"][0]["HostConfig"]["CapDrop"] = sorted(
        fixture.PODMAN_EXPANDED_CAP_DROP_ALL
    )
    values["process_routes"]["raw_observation"] = mutation(
        values["process_routes"]["raw_observation"]
    )
    with pytest.raises(
        fixture.FixtureContractError,
        match="PAIRED_FIXTURE_CONTAINER_ATTESTATION_DIFFERS",
    ):
        fixture.validate_attestations(values, descriptor=descriptor)


@pytest.mark.parametrize("mutation", [
    lambda values: values["container"][0]["HostConfig"].update(CapDrop=[]),
    lambda values: values["container"][0]["HostConfig"].update(
        CapDrop=sorted(fixture.PODMAN_EXPANDED_CAP_DROP_ALL - {"CHOWN"})
    ),
    lambda values: values["container"][0]["HostConfig"].update(
        CapDrop=sorted(fixture.PODMAN_EXPANDED_CAP_DROP_ALL | {"SYS_ADMIN"})
    ),
    lambda values: values["container"][0]["HostConfig"].update(
        CapAdd=["CHOWN"]
    ),
    lambda values: values["container"][0]["HostConfig"].update(Privileged=True),
])
def test_capability_attestation_rejects_partial_unknown_or_nonempty_state(mutation):
    descriptor = runtime_descriptor()
    values = attestation_documents(descriptor)
    values["container"][0]["HostConfig"]["CapDrop"] = sorted(
        fixture.PODMAN_EXPANDED_CAP_DROP_ALL
    )
    mutation(values)
    with pytest.raises(
        fixture.FixtureContractError,
        match="PAIRED_FIXTURE_CONTAINER_ATTESTATION_DIFFERS",
    ):
        fixture.validate_attestations(values, descriptor=descriptor)


def test_connection_plumbing_uses_validated_in_memory_secret_not_dsn(monkeypatch):
    descriptor = runtime_descriptor()
    marker = "synthetic-secret-must-not-leak"
    cluster = {
        "descriptor": descriptor,
        "passfile": "/controlled/evidence/credentials.pgpass",
        "passwords": {
            role: marker for role in (*fixture.ROLES, "mfdata_test_root")
        },
    }
    observed = {}
    sentinel = object()

    def fake_connect(**options):
        observed.update(options)
        return sentinel

    monkeypatch.setattr(fixture.psycopg, "connect", fake_connect)
    assert fixture.connect(cluster, "mfdata_verified_reader") is sentinel
    assert observed["password"] == marker
    assert "passfile" not in observed and "dsn" not in observed
    public_options = {key: value for key, value in observed.items() if key != "password"}
    assert marker not in json.dumps(public_options, default=str)


def test_bootstrap_credential_connects_to_both_fixed_databases(monkeypatch):
    descriptor = runtime_descriptor()
    marker = "synthetic-bootstrap-secret-must-not-leak"
    cluster = {
        "descriptor": descriptor,
        "passfile": "/controlled/evidence/credentials.pgpass",
        "passwords": {
            role: marker for role in (*fixture.ROLES, "mfdata_test_root")
        },
    }
    observed = []
    monkeypatch.setattr(
        fixture.psycopg, "connect",
        lambda **options: observed.append(options) or object(),
    )
    fixture.connect(cluster, "mfdata_test_root", database="postgres")
    fixture.connect(cluster, "mfdata_test_root", database="mfdataindia")
    assert [item["dbname"] for item in observed] == ["postgres", "mfdataindia"]
    assert all(item["user"] == "mfdata_test_root" for item in observed)
    assert all(item["password"] == marker for item in observed)
    assert all(item["host"] == "127.0.0.1" for item in observed)


@pytest.mark.parametrize(("mutation", "role", "database"), [
    (lambda cluster: None, "unknown", "mfdataindia"),
    (lambda cluster: None, "mfdata_test_root", "template1"),
    (lambda cluster: None, "mfdata_verified_reader", "postgres"),
    (lambda cluster: cluster["descriptor"].update(host="0.0.0.0"),
     "mfdata_test_root", "postgres"),
    (lambda cluster: cluster["descriptor"].update(port=80),
     "mfdata_test_root", "postgres"),
])
def test_connection_rejects_wrong_role_database_or_endpoint_before_connect(
    monkeypatch, mutation, role, database,
):
    marker = "synthetic-rejected-secret-must-not-leak"
    descriptor = runtime_descriptor()
    cluster = {
        "descriptor": descriptor,
        "passfile": "/controlled/evidence/credentials.pgpass",
        "passwords": {
            name: marker for name in (*fixture.ROLES, "mfdata_test_root")
        },
    }
    mutation(cluster)
    touched = []
    monkeypatch.setattr(
        fixture.psycopg, "connect", lambda **options: touched.append(options)
    )
    with pytest.raises(fixture.FixtureContractError) as error:
        fixture.connect(cluster, role, database=database)
    assert touched == [] and marker not in str(error.value)


def test_connection_failure_redacts_validated_secret(monkeypatch):
    marker = "synthetic-failed-secret-must-not-leak"
    descriptor = runtime_descriptor()
    cluster = {
        "descriptor": descriptor,
        "passfile": "/controlled/evidence/credentials.pgpass",
        "passwords": {
            name: marker for name in (*fixture.ROLES, "mfdata_test_root")
        },
    }

    def fail(**unused):
        raise fixture.psycopg.OperationalError(marker)

    monkeypatch.setattr(fixture.psycopg, "connect", fail)
    with pytest.raises(fixture.FixtureContractError) as error:
        fixture.connect(cluster, "mfdata_test_root", database="postgres")
    assert marker not in str(error.value)


class _FixtureResult:
    def __init__(self, value):
        self.value = value

    def fetchone(self):
        return self.value

    def fetchall(self):
        return self.value


class _FixtureRoot:
    def __init__(self, descriptor, failure):
        self.descriptor = descriptor
        self.failure = failure
        self.queries = []

    def __enter__(self):
        return self

    def __exit__(self, *unused):
        return False

    def execute(self, query, params=None):
        rendered = str(query)
        self.queries.append((rendered, params))
        if "pg_control_system" in rendered:
            observed = {
                "database": "postgres", "principal": "mfdata_test_root",
                "session": "mfdata_test_root", "version": "18.6",
                "version_num": "180006",
                "password_encryption": "scram-sha-256",
                "listen": self.descriptor["server"]["listen"],
                "system_identifier": self.descriptor["server"]["system_identifier"],
            }
            if self.failure == "server":
                observed["system_identifier"] = "0"
            return _FixtureResult(observed)
        if "pg_hba_file_rules" in rendered:
            method = "trust" if self.failure == "hba" else "scram-sha-256"
            return _FixtureResult([{"error": None, "auth_method": method}])
        if "FROM pg_roles" in rendered:
            roles = ([{"rolname": "mfdata_admin"}]
                     if self.failure == "roles" else [])
            return _FixtureResult(roles)
        if "FROM pg_database" in rendered:
            databases = ([{"datname": "mfdataindia"}]
                         if self.failure == "database" else [])
            return _FixtureResult(databases)
        return _FixtureResult(None)


def test_captured_real_sanitized_attestation_reaches_stub_database_preflight(
    monkeypatch,
):
    descriptor = runtime_descriptor()
    values = attestation_documents(descriptor)
    # Sanitized capability fields from stopped attempt f23da766f7; its exact
    # container/network were removed and are never reused by this source proof.
    values["container"][0]["HostConfig"]["CapDrop"] = [
        "CHOWN", "DAC_OVERRIDE", "FOWNER", "FSETID", "KILL",
        "NET_BIND_SERVICE", "SETFCAP", "SETGID", "SETPCAP", "SETUID",
        "SYS_CHROOT",
    ]
    values["process_routes"]["raw_observation"] = (
        "uid=70(postgres) gid=70(postgres) groups=70(postgres)\n"
        "Uid:\t70\t70\t70\t70\nGid:\t70\t70\t70\t70\n"
        "CapInh:\t0000000000000000\nCapPrm:\t0000000000000000\n"
        "CapEff:\t0000000000000000\nCapBnd:\t0000000000000000\n"
        "CapAmb:\t0000000000000000\nNoNewPrivs:\t1\n"
        "10.89.1.0/24 dev eth0 scope link src 10.89.1.2\n"
    )
    assert fixture.validate_attestations(values, descriptor=descriptor) is None

    root = _FixtureRoot(descriptor, None)
    cluster = {
        "descriptor": descriptor, "passfile": "/controlled/private.pgpass",
        "passwords": {
            role: "synthetic-secret-must-not-leak"
            for role in (*fixture.ROLES, "mfdata_test_root")
        },
    }
    monkeypatch.setattr(fixture, "connect", lambda *args, **kwargs: root)
    fixture._preflight_and_create_roles(cluster)
    rendered = "\n".join(query for query, _ in root.queries).upper()
    assert rendered.count("CREATE ROLE") == len(fixture.ROLES)
    assert "CREATE DATABASE" not in rendered


@pytest.mark.parametrize("failure", ["server", "hba", "roles", "database"])
def test_live_preflight_failures_create_no_roles_or_database(monkeypatch, failure):
    descriptor = runtime_descriptor()
    root = _FixtureRoot(descriptor, failure)
    cluster = {
        "descriptor": descriptor, "passfile": "/controlled/private.pgpass",
        "passwords": {role: "synthetic-secret-must-not-leak"
                      for role in fixture.ROLES},
    }
    monkeypatch.setattr(fixture, "connect", lambda *args, **kwargs: root)
    with pytest.raises(fixture.FixtureContractError) as error:
        fixture._preflight_and_create_roles(cluster)
    statements = "\n".join(query for query, _ in root.queries).upper()
    assert "CREATE ROLE" not in statements and "CREATE DATABASE" not in statements
    assert "synthetic-secret-must-not-leak" not in str(error.value)


def test_failed_bootstrap_connection_performs_zero_preflight_mutation(monkeypatch):
    marker = "synthetic-preflight-secret-must-not-leak"
    descriptor = runtime_descriptor()
    cluster = {
        "descriptor": descriptor,
        "passfile": "/controlled/private.pgpass",
        "passwords": {
            role: marker for role in (*fixture.ROLES, "mfdata_test_root")
        },
    }
    attempts = []

    def fail(**options):
        attempts.append({key: value for key, value in options.items()
                         if key != "password"})
        raise fixture.psycopg.OperationalError(marker)

    monkeypatch.setattr(fixture.psycopg, "connect", fail)
    with pytest.raises(fixture.FixtureContractError) as error:
        fixture._preflight_and_create_roles(cluster)
    assert len(attempts) == 1
    assert marker not in json.dumps(attempts, default=str)
    assert marker not in str(error.value)


def test_missing_path_failure_is_safe_and_has_no_fallback():
    marker = "synthetic-secret-path-must-not-leak"
    with pytest.raises(fixture.FixtureContractError) as error:
        fixture._safe_path(f"/private/tmp/{marker}/missing.json")
    assert marker not in str(error.value)
    source = inspect.getsource(fixture.load_controlled_runtime)
    assert "_external_runtime" not in source and "MF_TEST_DSN" not in source
