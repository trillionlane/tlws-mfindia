"""Direct-owner atomic transition to the closed paired-read V2 profile."""

from psycopg.pq import TransactionStatus

from . import (
    contract as c,
    paired_read_profile,
    route_match_persistence,
    source_roles,
    source_storage,
)


def _reader_source_select(conn):
    return bool(conn.execute(
        """SELECT has_table_privilege(to_regrole(%s),
        'mf_nse.source_routes','SELECT') AS allowed""",
        (paired_read_profile.READER,),
    ).fetchone()["allowed"])


def _source_routes_acl(conn):
    return conn.execute(
        """SELECT c.relacl::text AS acl FROM pg_class c
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='mf_nse' AND c.relname='source_routes' AND c.relkind='v'"""
    ).fetchone()


def _route_occupied(conn):
    return conn.execute(
        """SELECT
        (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
          WHERE n.nspname='mf_nse' AND c.relname LIKE 'route_match_%')::integer
        + (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
          WHERE n.nspname='mf_nse' AND (p.proname LIKE 'route_match_%'
            OR p.proname IN ('assert_route_match_paired_heads',
              'enforce_route_match_control_transition')))::integer AS count"""
    ).fetchone()["count"]


def _extension_occupied(conn):
    return paired_read_profile.extension_occupied_count(conn)


def install(conn):
    """Install 051+052 or 052 in the caller's existing owner transaction.

    Supported inputs are exact source-only, exact legacy 051, and exact V2.
    Every other state fails without commit, rollback, repair, enrollment, role
    switch, retry, provider access, or canonical grant.
    """
    # A generated catalogue candidate is never self-authorizing.  This guard is
    # evaluated before observing the connection or executing any SQL/DDL.
    paired_read_profile.require_accepted_reference()
    c.require(
        conn.info.transaction_status == TransactionStatus.INTRANS,
        "INSTALL_TRANSACTION_REQUIRED",
    )
    source_roles.identity(conn, owner=True)
    source_storage.verify(conn)
    route_match_persistence._migration_hash()
    paired_read_profile.migration_hash()
    c.require(_reader_source_select(conn), "LEGACY_SOURCE_ROUTES_SELECT_MISSING")
    paired_read_profile.verify_source_boundary(conn)
    source_acl = _source_routes_acl(conn)
    c.require(source_acl is not None, "SOURCE_INSTALLATION_DIFFERS")

    route_installed = route_match_persistence._installed(conn)
    extension_objects = _extension_occupied(conn)
    extension_views = paired_read_profile.extension_installed_count(conn)
    c.require(
        extension_objects == extension_views
        and extension_views in {0, len(paired_read_profile.VIEWS)},
        "PAIRED_READ_PARTIAL_OR_DRIFT",
    )

    if extension_views == len(paired_read_profile.VIEWS):
        c.require(route_installed, "PAIRED_READ_PARTIAL_OR_DRIFT")
        verified = route_match_persistence.verify(
            conn, owner=True,
            writer_profile=route_match_persistence.PAIRED_READ_V2,
        )
        return {"state": "PAIRED_V2_INSTALLED", "changed": False, **verified}

    if route_installed:
        route_match_persistence.verify(
            conn, owner=True,
            writer_profile=route_match_persistence.LEGACY_051,
        )
        initial = "LEGACY_051"
    else:
        c.require(_route_occupied(conn) == 0, "PAIRED_READ_PARTIAL_OR_DRIFT")
        initial = "SOURCE_ONLY"

    if not route_installed:
        conn.execute(route_match_persistence.MIGRATION.read_text())
    conn.execute(paired_read_profile.MIGRATION.read_text())
    c.require(_source_routes_acl(conn) == source_acl,
              "SOURCE_ROUTES_ACL_CHANGED")
    verified = route_match_persistence.verify(
        conn, owner=True,
        require_initial=not route_installed,
        writer_profile=route_match_persistence.PAIRED_READ_V2,
    )
    return {"state": initial, "changed": True, **verified}
