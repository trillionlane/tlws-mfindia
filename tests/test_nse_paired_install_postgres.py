"""Atomic initial-state and drift proof on the task-owned disposable PG18."""

import pytest

from mfdataindia.nse import contract as c
from mfdataindia.nse import paired_read_install, paired_read_profile
from mfdataindia.nse import route_match_persistence as persistence
from nse_paired_fixture import (
    owner_connection, paired_database_factory as paired_database_factory,
    paired_cluster as paired_cluster, reader_connection,
)


pytestmark = [
    pytest.mark.postgres,
    pytest.mark.skipif(
        paired_read_profile.REFERENCE_REVIEW_STATUS != "REVIEWED_ACCEPTED",
        reason="candidate installed reference awaits independent review",
    ),
]


def _state(conn):
    return {
        "source_head": conn.execute(
            "SELECT snapshot_id,generation FROM mf_nse.source_head WHERE singleton"
        ).fetchone(),
        "source_routes_acl": conn.execute(
            "SELECT relacl::text AS acl FROM pg_class WHERE oid='mf_nse.source_routes'::regclass"
        ).fetchone(),
        "full_head": conn.execute(
            "SELECT family,snapshot_id,generation FROM mf_nse.family_heads ORDER BY family"
        ).fetchall(),
    }


def _v2_definitions(conn):
    return conn.execute(
        """SELECT c.relname,pg_get_viewdef(c.oid,false) AS definition
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='mf_nse' AND c.relname=ANY(%s) ORDER BY c.relname""",
        (list(paired_read_profile.VIEWS),),
    ).fetchall()


@pytest.mark.parametrize("reader_usage", [False, True])
def test_source_only_atomic_install_and_exact_reentry(
    paired_database_factory, reader_usage,
):
    with paired_database_factory(reader_usage=reader_usage) as cluster:
        with owner_connection(cluster) as owner:
            owner.execute("BEGIN")
            before = _state(owner)
            installed = paired_read_install.install(owner)
            assert installed["state"] == "SOURCE_ONLY" and installed["changed"] is True
            assert _state(owner) == before
            owner.commit()

        with owner_connection(cluster) as owner:
            owner.execute("BEGIN")
            before = _state(owner)
            reentry = paired_read_install.install(owner)
            assert reentry["state"] == "PAIRED_V2_INSTALLED"
            assert reentry["changed"] is False and _state(owner) == before
            owner.rollback()

        with reader_connection(cluster) as reader:
            assert paired_read_profile.verify_reader(reader) is None
            assert reader.execute(
                "SELECT count(*)::integer AS count FROM mf_nse.paired_v2_header"
            ).fetchone()["count"] == 1
            reader.rollback()


def test_legacy_051_transition_and_v1_rejects_v2(paired_database_factory):
    with paired_database_factory(reader_usage=False) as cluster:
        with owner_connection(cluster) as owner:
            owner.execute("BEGIN")
            persistence.install(owner)
            owner.commit()
        with owner_connection(cluster) as owner:
            owner.execute("BEGIN")
            before = _state(owner)
            installed = paired_read_install.install(owner)
            assert installed["state"] == "LEGACY_051"
            assert _state(owner) == before
            with pytest.raises(c.ImportError, match="ROUTE_MATCH_CATALOGUE_DIFFERS"):
                persistence.verify(owner, owner=True)
            owner.commit()


def test_missing_source_routes_select_fails_before_ddl(paired_database_factory):
    with paired_database_factory(reader_usage=False) as cluster:
        with owner_connection(cluster) as owner:
            owner.execute("BEGIN")
            owner.execute("REVOKE SELECT ON mf_nse.source_routes FROM mfdata_verified_reader")
            with pytest.raises(c.ImportError, match="LEGACY_SOURCE_ROUTES_SELECT_MISSING"):
                paired_read_install.install(owner)
            assert paired_read_profile.extension_installed_count(owner) == 0
            assert not persistence._installed(owner)
            owner.rollback()


def test_partial_extension_fails_without_repair(paired_database_factory):
    with paired_database_factory(reader_usage=False) as cluster:
        with owner_connection(cluster) as owner:
            owner.execute("BEGIN")
            persistence.install(owner)
            owner.execute("CREATE VIEW mf_nse.paired_v2_header AS SELECT 1 AS wrong")
            with pytest.raises(c.ImportError, match="PAIRED_READ_PARTIAL_OR_DRIFT"):
                paired_read_install.install(owner)
            assert owner.execute(
                "SELECT definition FROM (SELECT pg_get_viewdef('mf_nse.paired_v2_header'::regclass,false) AS definition) x"
            ).fetchone()["definition"] == " SELECT 1 AS wrong;"
            owner.rollback()


@pytest.mark.parametrize("drift", ["view", "acl", "trigger", "namespace"])
def test_reader_detects_actual_private_or_extension_drift(
    paired_database_factory, drift,
):
    with paired_database_factory(reader_usage=False) as cluster:
        with owner_connection(cluster) as owner:
            owner.execute("BEGIN")
            paired_read_install.install(owner)
            owner.commit()
        with owner_connection(cluster) as owner:
            owner.execute("BEGIN")
            if drift == "view":
                owner.execute("ALTER VIEW mf_nse.paired_v2_header SET (security_barrier=false)")
            elif drift == "acl":
                owner.execute("GRANT SELECT ON mf_nse.route_match_head TO mfdata_verified_reader")
            elif drift == "trigger":
                owner.execute("ALTER TABLE mf_nse.route_match_head DISABLE TRIGGER route_match_guard_match_head")
            else:
                owner.execute("GRANT USAGE ON SCHEMA mf_nse TO mfdata_admin")
            owner.commit()
        with reader_connection(cluster) as reader:
            with pytest.raises(c.ImportError):
                paired_read_profile.verify_reader(reader)
            reader.rollback()


@pytest.mark.parametrize("drift", [
    "private_table_select", "private_column_select",
    "public_new_function_execute", "default_table_select",
    "unprefixed_extra_select",
])
def test_reader_rejects_full_namespace_capability_drift_without_repair(
    paired_database_factory, drift, monkeypatch,
):
    with paired_database_factory(reader_usage=False) as cluster:
        with owner_connection(cluster) as owner:
            owner.execute("BEGIN")
            paired_read_install.install(owner)
            owner.commit()
        with owner_connection(cluster) as owner:
            owner.execute("BEGIN")
            catalogue_before = c.digest(persistence._catalogue_document(owner))
            definitions_before = _v2_definitions(owner)
            if drift == "private_table_select":
                owner.execute(
                    "GRANT SELECT ON mf_nse.source_artifacts "
                    "TO mfdata_verified_reader"
                )
            elif drift == "private_column_select":
                owner.execute(
                    "GRANT SELECT(original_bytes) ON mf_nse.source_artifacts "
                    "TO mfdata_verified_reader"
                )
            elif drift == "public_new_function_execute":
                owner.execute(
                    "CREATE FUNCTION mf_nse.unprefixed_private_probe() RETURNS integer "
                    "LANGUAGE sql IMMUTABLE AS 'SELECT 1'"
                )
            elif drift == "default_table_select":
                owner.execute(
                    "ALTER DEFAULT PRIVILEGES FOR ROLE mfdata_nse_owner "
                    "GRANT SELECT ON TABLES TO mfdata_verified_reader"
                )
            else:
                owner.execute("CREATE TABLE mf_nse.unprefixed_private(id integer)")
                owner.execute(
                    "GRANT SELECT ON mf_nse.unprefixed_private TO mfdata_verified_reader"
                )
            assert c.digest(persistence._catalogue_document(owner)) == catalogue_before
            assert _v2_definitions(owner) == definitions_before
            owner.commit()
        with reader_connection(cluster) as reader:
            with pytest.raises(c.ImportError):
                paired_read_profile.verify_reader(reader)
            from mfdataindia.nse import paired_reads

            monkeypatch.setattr(paired_reads.catalogue, "verify_reader", lambda conn: None)
            with pytest.raises(c.ImportError):
                paired_reads.verify_access(reader)
            if drift == "private_table_select":
                remains = reader.execute(
                    "SELECT has_table_privilege(current_user,"
                    "'mf_nse.source_artifacts','SELECT') AS value"
                ).fetchone()["value"]
            elif drift == "private_column_select":
                remains = reader.execute(
                    "SELECT has_column_privilege(current_user,"
                    "'mf_nse.source_artifacts','original_bytes','SELECT') AS value"
                ).fetchone()["value"]
            elif drift == "public_new_function_execute":
                remains = reader.execute(
                    "SELECT has_function_privilege(0::oid,"
                    "'mf_nse.unprefixed_private_probe()','EXECUTE') AS value"
                ).fetchone()["value"]
            elif drift == "default_table_select":
                remains = reader.execute(
                    """SELECT EXISTS(SELECT 1 FROM pg_default_acl d
                    CROSS JOIN LATERAL aclexplode(d.defaclacl) x
                    WHERE d.defaclrole=to_regrole('mfdata_nse_owner')
                      AND d.defaclobjtype='r' AND x.grantee=to_regrole(current_user))
                    AS value"""
                ).fetchone()["value"]
            else:
                remains = reader.execute(
                    "SELECT has_table_privilege(current_user,"
                    "'mf_nse.unprefixed_private','SELECT') AS value"
                ).fetchone()["value"]
            assert remains is True
            reader.rollback()


def test_unprefixed_extra_object_remains_compatible_when_private(
    paired_database_factory,
):
    with paired_database_factory(reader_usage=False) as cluster:
        with owner_connection(cluster) as owner:
            owner.execute("BEGIN")
            paired_read_install.install(owner)
            owner.commit()
        with owner_connection(cluster) as owner:
            owner.execute("BEGIN")
            owner.execute("CREATE TABLE mf_nse.unprefixed_private(id integer)")
            owner.commit()
        with reader_connection(cluster) as reader:
            assert paired_read_profile.verify_reader(reader) is None
            reader.rollback()
