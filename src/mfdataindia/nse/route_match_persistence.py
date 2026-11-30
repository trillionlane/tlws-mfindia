"""Approved Rev3 route-match persistence and publication composition.

No API, enrollment, provider transport or activation lives here. Preparation is
pure. Publication reuses the source transaction boundary and stores only the
reviewed matcher result, complete witnesses and authoritative receipt pairs.
"""

from __future__ import annotations

from collections import Counter
from copy import deepcopy
from hashlib import sha256
from uuid import UUID, uuid5

from psycopg.pq import TransactionStatus
from psycopg.types.json import Jsonb

from . import contract as c, route_match, source_roles, source_storage, store
from .schema import HEADERS44


PROFILE = "nse-route-match-persistence-v1"
LEGACY_051 = "LEGACY_051"
PAIRED_READ_V2 = "PAIRED_READ_V2"
WRITER_PROFILES = frozenset({LEGACY_051, PAIRED_READ_V2})
MIGRATION = store.MIGRATION.with_name("051_nse_route_match_persistence.sql")
MIGRATION_SHA256 = "91d92bbacdca138210e3b0e85a4663948856f28f5e57e426e05efb06fce8bcc0"
CATALOGUE_PROFILE = "nse-route-match-installed-051-pg18-v2"
CATALOGUE_SHA256 = "979e5f44d1dc37ec238e5b88ee690c4c7d959bf590d8122cf4ac9ab8f08ce3c1"
NAMESPACE = UUID("82bc73ef-317f-4eeb-bbde-071bac26ad7d")
PUBLICATION_KEYS = frozenset(
    {
        "format",
        "result",
        "canonical",
        "issuer_references",
        "reviewed_sha256",
        "run_hash",
        "match_run_id",
        "expected_source_snapshot_id",
        "expected_source_generation",
        "expected_match_run_id",
        "expected_match_generation",
    }
)
IMMUTABLE_TABLES = (
    "route_match_runs",
    "route_match_issuer_references",
    "route_match_operations",
    "route_match_variants",
    "route_match_assessments",
    "route_match_witnesses",
    "route_match_links",
    "route_match_variant_results",
)
SINGLETON_TABLES = ("route_match_head", "route_match_publication_control")
VIEWS = ("route_match_current_occurrences", "route_match_current_witnesses")
FUNCTIONS = (
    "assert_route_match_paired_heads",
    "enforce_route_match_control_transition",
)


def writer_profile(value=LEGACY_051):
    c.require(type(value) is str and value in WRITER_PROFILES,
              "ROUTE_MATCH_WRITER_PROFILE_INVALID")
    return value


def installed_catalogue_sha256(selected):
    selected = writer_profile(selected)
    if selected == LEGACY_051:
        return CATALOGUE_SHA256
    from . import paired_read_profile

    paired_read_profile.require_accepted_reference()
    return paired_read_profile.REFERENCE_SHA256


def _migration_hash():
    c.require(MIGRATION.is_file(), "ROUTE_MATCH_MIGRATION_MISSING")
    value = sha256(MIGRATION.read_bytes()).hexdigest()
    c.require(value == MIGRATION_SHA256, "ROUTE_MATCH_MIGRATION_DIFFERS")
    return value


def _installed(conn):
    return bool(
        conn.execute(
            "SELECT to_regclass('mf_nse.route_match_publication_control') AS value"
        ).fetchone()["value"]
    )


def _require_source_only(conn):
    """Positive absence proof; a missing sentinel is not a legacy profile."""
    absent = conn.execute(
        """SELECT NOT EXISTS (SELECT 1 FROM (
        SELECT c.relname AS name FROM pg_class c
          JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='mf_nse'
        UNION ALL SELECT t.typname FROM pg_type t
          JOIN pg_namespace n ON n.oid=t.typnamespace WHERE n.nspname='mf_nse'
        UNION ALL SELECT p.proname FROM pg_proc p
          JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='mf_nse'
        UNION ALL SELECT t.tgname FROM pg_trigger t
          JOIN pg_class c ON c.oid=t.tgrelid
          JOIN pg_namespace n ON n.oid=c.relnamespace
          WHERE n.nspname='mf_nse' AND NOT t.tgisinternal
        ) objects WHERE name LIKE 'route_match_%%' OR name LIKE 'paired_v2_%%'
          OR name=ANY(%s)) AS absent""",
        (list(FUNCTIONS),),
    ).fetchone()
    c.require(absent and absent["absent"] is True, "ROUTE_MATCH_SOURCE_ONLY_DIFFERS")


def _canonical_constraints(rows):
    # PostgreSQL 18 repeats column NOT NULL flags in pg_constraint as type "n".
    # Column attnotnull is already sealed above; retain every semantic constraint
    # while removing only that version-specific duplicate representation.
    return [row for row in rows if row["contype"] != "n"]


def _catalogue_document(conn):
    """Return an OID-free exact installed-051 definition and ACL document."""
    namespace = conn.execute(
        """SELECT n.nspname,pg_get_userbyid(n.nspowner) AS owner,
        COALESCE((SELECT jsonb_agg(jsonb_build_array(
          pg_get_userbyid(x.grantor),CASE WHEN x.grantee=0 THEN 'PUBLIC'
            ELSE pg_get_userbyid(x.grantee) END,x.privilege_type,x.is_grantable)
          ORDER BY CASE WHEN x.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(x.grantee) END,
            x.privilege_type,x.is_grantable,pg_get_userbyid(x.grantor))
          FROM aclexplode(COALESCE(n.nspacl,acldefault('n',n.nspowner))) x),'[]') AS acl
        FROM pg_namespace n WHERE n.nspname='mf_nse'"""
    ).fetchone()
    relations = conn.execute(
        """SELECT c.relname,c.relkind,pg_get_userbyid(c.relowner) AS owner,
        COALESCE(to_jsonb(c.reloptions),'[]') AS options,
        COALESCE((SELECT jsonb_agg(jsonb_build_object(
          'name',a.attname,'type',format_type(a.atttypid,a.atttypmod),
          'not_null',a.attnotnull,'identity',a.attidentity,'generated',a.attgenerated,
          'default',pg_get_expr(d.adbin,d.adrelid,false),
          'acl',COALESCE((SELECT jsonb_agg(jsonb_build_array(
            pg_get_userbyid(x.grantor),CASE WHEN x.grantee=0 THEN 'PUBLIC'
              ELSE pg_get_userbyid(x.grantee) END,x.privilege_type,x.is_grantable)
            ORDER BY CASE WHEN x.grantee=0 THEN 'PUBLIC'
              ELSE pg_get_userbyid(x.grantee) END,x.privilege_type,
              x.is_grantable,pg_get_userbyid(x.grantor))
            FROM aclexplode(a.attacl) x),'[]'))
          ORDER BY a.attnum)
          FROM pg_attribute a LEFT JOIN pg_attrdef d
            ON (d.adrelid,d.adnum)=(a.attrelid,a.attnum)
          WHERE a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped),'[]') AS columns,
        COALESCE((SELECT jsonb_agg(jsonb_build_array(
          pg_get_userbyid(x.grantor),CASE WHEN x.grantee=0 THEN 'PUBLIC'
            ELSE pg_get_userbyid(x.grantee) END,x.privilege_type,x.is_grantable)
          ORDER BY CASE WHEN x.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(x.grantee) END,
            x.privilege_type,x.is_grantable,pg_get_userbyid(x.grantor))
          FROM aclexplode(COALESCE(c.relacl,acldefault('r',c.relowner))) x
          WHERE NOT (x.privilege_type='MAINTAIN' AND x.grantee=c.relowner)),'[]') AS acl,
        CASE WHEN c.relkind='v' THEN pg_get_viewdef(c.oid,false) END AS view_definition
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='mf_nse' AND c.relname LIKE 'route_match_%%'
          AND c.relkind IN ('r','v') ORDER BY c.relname"""
    ).fetchall()
    constraints = _canonical_constraints(conn.execute(
        """SELECT c.relname AS relation,k.conname,k.contype,k.condeferrable,k.condeferred,
        k.convalidated,pg_get_constraintdef(k.oid,false) AS definition
        FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='mf_nse' AND c.relname LIKE 'route_match_%%'
        ORDER BY c.relname,k.conname"""
    ).fetchall())
    functions = conn.execute(
        """SELECT p.proname,pg_get_userbyid(p.proowner) AS owner,l.lanname AS language,
        p.prosecdef AS security_definer,p.proleakproof AS leakproof,p.proisstrict AS strict,
        p.provolatile AS volatility,p.proparallel AS parallel,p.prokind,
        pg_get_function_result(p.oid) AS result,
        pg_get_function_arguments(p.oid) AS arguments,
        pg_get_function_identity_arguments(p.oid) AS identity_arguments,
        COALESCE(to_jsonb(p.proconfig),'null') AS configuration,
        pg_get_functiondef(p.oid) AS definition,
        COALESCE((SELECT jsonb_agg(jsonb_build_array(
          pg_get_userbyid(x.grantor),CASE WHEN x.grantee=0 THEN 'PUBLIC'
            ELSE pg_get_userbyid(x.grantee) END,x.privilege_type,x.is_grantable)
          ORDER BY CASE WHEN x.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(x.grantee) END,
            x.privilege_type,x.is_grantable,pg_get_userbyid(x.grantor))
          FROM aclexplode(COALESCE(p.proacl,acldefault('f',p.proowner))) x),'[]') AS acl
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        JOIN pg_language l ON l.oid=p.prolang
        WHERE n.nspname='mf_nse'
          AND (p.proname=ANY(%s) OR p.proname LIKE 'route_match_%%')
        ORDER BY p.proname,pg_get_function_identity_arguments(p.oid)""",
        (list(FUNCTIONS),),
    ).fetchall()
    triggers = conn.execute(
        """SELECT t.tgname,c.relname AS relation,t.tgenabled,
        t.tgconstraint<>0 AS constraint_trigger,t.tgdeferrable,t.tginitdeferred,
        pg_get_triggerdef(t.oid,false) AS definition
        FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='mf_nse' AND NOT t.tgisinternal
          AND (c.relname LIKE 'route_match_%%' OR t.tgname LIKE 'route_match_%%')
        ORDER BY t.tgname,c.relname"""
    ).fetchall()
    return {
        "profile": CATALOGUE_PROFILE,
        "namespace": namespace,
        "relations": relations,
        "constraints": constraints,
        "functions": functions,
        "triggers": triggers,
    }


def _verify_state(conn, *, require_initial=False):
    head = conn.execute(
        """SELECT singleton,snapshot_id,match_run_id,source_generation,match_generation
        FROM mf_nse.route_match_head"""
    ).fetchall()
    control = conn.execute(
        """SELECT singleton,mode,enabled_operation_id,enabled_snapshot_id,
        enabled_source_generation,enabled_match_run_id,enabled_match_generation,enabled_at
        FROM mf_nse.route_match_publication_control"""
    ).fetchall()
    c.require(len(head) == len(control) == 1, "ROUTE_MATCH_SINGLETON_STATE_DIFFERS")
    h, state = head[0], control[0]
    if state["mode"] == "LEGACY_SOURCE_ONLY":
        c.require(
            h == {
                "singleton": True, "snapshot_id": None, "match_run_id": None,
                "source_generation": 0, "match_generation": 0,
            }
            and all(state[key] is None for key in (
                "enabled_operation_id", "enabled_snapshot_id", "enabled_source_generation",
                "enabled_match_run_id", "enabled_match_generation", "enabled_at",
            )),
            "ROUTE_MATCH_SINGLETON_STATE_DIFFERS",
        )
        return
    c.require(not require_initial and state["mode"] == "PAIRED_REQUIRED",
              "ROUTE_MATCH_SINGLETON_STATE_DIFFERS")
    enabling = conn.execute(
        """SELECT operation_kind,disposition,target_source_snapshot_id,
        target_source_generation,target_match_run_id,target_match_generation
        FROM mf_nse.route_match_operations WHERE operation_id=%s""",
        (state["enabled_operation_id"],),
    ).fetchone()
    c.require(
        enabling is not None
        and enabling["operation_kind"] in {"INITIAL_PAIR", "SOURCE_AND_MATCH"}
        and enabling["disposition"] == "PUBLISHED"
        and (
            enabling["target_source_snapshot_id"], enabling["target_source_generation"],
            enabling["target_match_run_id"], enabling["target_match_generation"],
        )
        == (
            state["enabled_snapshot_id"], state["enabled_source_generation"],
            state["enabled_match_run_id"], state["enabled_match_generation"],
        ),
        "ROUTE_MATCH_SINGLETON_STATE_DIFFERS",
    )


def verify(conn, *, owner=False, require_initial=False, writer_profile=LEGACY_051):
    """Verify the exact narrow 051 surface under the fixed source identity."""
    selected = globals()["writer_profile"](writer_profile)
    source_roles.identity(conn, owner=owner)
    source_storage.verify(conn)
    _migration_hash()
    catalogue = _catalogue_document(conn)
    if selected == LEGACY_051:
        c.require(
            CATALOGUE_SHA256 != "PENDING"
            and c.digest(catalogue) == CATALOGUE_SHA256,
            "ROUTE_MATCH_CATALOGUE_DIFFERS",
        )
    inventory = conn.execute(
        """SELECT
        count(*) FILTER (WHERE c.relkind='r')::integer AS tables,
        count(*) FILTER (WHERE c.relkind='v')::integer AS views,
        count(*) FILTER (WHERE c.relkind IN ('r','v')
          AND pg_get_userbyid(c.relowner)=%s)::integer AS owner_relations
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='mf_nse' AND c.relname LIKE 'route_match_%%'
          AND c.relkind IN ('r','v')""",
        (source_roles.OWNER,),
    ).fetchone()
    functions = conn.execute(
        """SELECT count(*)::integer AS count,
        count(*) FILTER (WHERE pg_get_userbyid(p.proowner)=%s)::integer AS owned
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='mf_nse' AND p.proname=ANY(%s)""",
        (
            source_roles.OWNER,
            ["assert_route_match_paired_heads", "enforce_route_match_control_transition"],
        ),
    ).fetchone()
    triggers = conn.execute(
        """SELECT count(*)::integer AS count FROM pg_trigger t
        JOIN pg_class c ON c.oid=t.tgrelid JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='mf_nse' AND t.tgname LIKE 'route_match_%%' AND NOT t.tgisinternal"""
    ).fetchone()["count"]
    c.require(
        inventory == {"tables": 10, "views": 2, "owner_relations": 12}
        and functions == {"count": 2, "owned": 2}
        and triggers == 4,
        "ROUTE_MATCH_INSTALLATION_DIFFERS",
    )
    roles = (source_roles.WRITER, "PUBLIC", "mfdata_verified_reader")
    relation_names = (*IMMUTABLE_TABLES, *SINGLETON_TABLES, *VIEWS)
    privilege_names = (
        "SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES",
        "TRIGGER", "MAINTAIN",
    )
    observed = conn.execute(
        """SELECT role_name,relation_name,privilege_name,
        has_table_privilege(role_oid,'mf_nse.'||relation_name,privilege_name) AS allowed
        FROM (SELECT role_name,CASE WHEN role_name='PUBLIC' THEN 0::oid
          ELSE to_regrole(role_name)::oid END AS role_oid FROM unnest(%s::text[]) role_name) roles
        CROSS JOIN unnest(%s::text[]) relation_name
        CROSS JOIN unnest(%s::text[]) privilege_name
        ORDER BY role_name,relation_name,privilege_name""",
        (list(roles), list(relation_names), list(privilege_names)),
    ).fetchall()
    observed.sort(
        key=lambda row: (row["role_name"], row["relation_name"], row["privilege_name"])
    )
    expected = []
    for role in sorted(roles):
        for relation in sorted(relation_names):
            for privilege in sorted(privilege_names):
                allowed = False
                if role == source_roles.WRITER:
                    if relation in IMMUTABLE_TABLES:
                        allowed = privilege in {"SELECT", "INSERT"}
                    elif relation in SINGLETON_TABLES:
                        allowed = privilege in {"SELECT", "UPDATE"}
                    elif relation in VIEWS:
                        allowed = privilege == "SELECT"
                expected.append({
                    "role_name": role,
                    "relation_name": relation,
                    "privilege_name": privilege,
                    "allowed": allowed,
                })
    schema = conn.execute(
        """SELECT role_name,privilege_name,
        has_schema_privilege(role_oid,'mf_nse',privilege_name) AS allowed
        FROM (SELECT role_name,CASE WHEN role_name='PUBLIC' THEN 0::oid
          ELSE to_regrole(role_name)::oid END AS role_oid FROM unnest(%s::text[]) role_name) roles
        CROSS JOIN unnest(ARRAY['USAGE','CREATE']::text[]) privilege_name
        ORDER BY role_name,privilege_name""",
        (list(roles),),
    ).fetchall()
    schema.sort(key=lambda row: (row["role_name"], row["privilege_name"]))
    expected_schema = [
        {
            "role_name": role,
            "privilege_name": privilege,
            "allowed": privilege == "USAGE" and (
                role == source_roles.WRITER
                or (selected == PAIRED_READ_V2 and role == "mfdata_verified_reader")
            ),
        }
        for role in sorted(roles)
        for privilege in ("CREATE", "USAGE")
    ]
    function_acl = conn.execute(
        """SELECT role_name,function_name,
        has_function_privilege(role_oid,'mf_nse.'||function_name||'()','EXECUTE') AS allowed
        FROM (SELECT role_name,CASE WHEN role_name='PUBLIC' THEN 0::oid
          ELSE to_regrole(role_name)::oid END AS role_oid FROM unnest(%s::text[]) role_name) roles
        CROSS JOIN unnest(%s::text[]) function_name
        ORDER BY role_name,function_name""",
        (list(roles), list(FUNCTIONS)),
    ).fetchall()
    function_acl.sort(key=lambda row: (row["role_name"], row["function_name"]))
    expected_functions = [
        {"role_name": role, "function_name": name,
         "allowed": role == source_roles.WRITER}
        for role in sorted(roles) for name in sorted(FUNCTIONS)
    ]
    column_denials = conn.execute(
        """SELECT role_name,relation_name,privilege_name,
        has_any_column_privilege(role_oid,'mf_nse.'||relation_name,privilege_name) AS allowed
        FROM (SELECT role_name,CASE WHEN role_name='PUBLIC' THEN 0::oid
          ELSE to_regrole(role_name)::oid END AS role_oid
          FROM unnest(%s::text[]) role_name) roles
        CROSS JOIN unnest(%s::text[]) relation_name
        CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']::text[]) privilege_name
        ORDER BY role_name,relation_name,privilege_name""",
        (["PUBLIC", "mfdata_verified_reader"], list(relation_names)),
    ).fetchall()
    c.require(
        observed == expected and schema == expected_schema
        and function_acl == expected_functions
        and not any(row["allowed"] for row in column_denials),
        "ROUTE_MATCH_PRIVILEGES_DIFFER",
    )
    installed_profile = None
    installed_sha256 = CATALOGUE_SHA256
    if selected == PAIRED_READ_V2:
        from . import paired_read_profile

        installed = paired_read_profile.verify_installed(conn)
        installed_profile = installed["format"]
        installed_sha256 = c.digest(installed)
    _verify_state(conn, require_initial=require_initial)
    return {
        "profile": PROFILE,
        "writer_profile": selected,
        "migration_sha256": MIGRATION_SHA256,
        "catalogue_profile": CATALOGUE_PROFILE,
        "catalogue_sha256": CATALOGUE_SHA256,
        "installed_profile": installed_profile,
        "installed_sha256": installed_sha256,
    }


def install(conn, *, writer_profile=LEGACY_051):
    """Explicit non-elevated source-owner installation of frozen 051 only."""
    selected = globals()["writer_profile"](writer_profile)
    c.require(
        conn.info.transaction_status == TransactionStatus.INTRANS,
        "INSTALL_TRANSACTION_REQUIRED",
    )
    source_roles.identity(conn, owner=True)
    source_storage.verify(conn)
    _migration_hash()
    installed = _installed(conn)
    if selected == PAIRED_READ_V2:
        c.require(installed, "ROUTE_MATCH_PERSISTENCE_NOT_INSTALLED")
        return verify(conn, owner=True, writer_profile=selected)
    if not installed:
        occupied = conn.execute(
            """SELECT count(*)::integer AS count FROM pg_class c
            JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='mf_nse' AND c.relname LIKE 'route_match_%%'"""
        ).fetchone()["count"]
        c.require(occupied == 0, "ROUTE_MATCH_NAMESPACE_INCOMPATIBLE")
        conn.execute(MIGRATION.read_text())
    return verify(conn, owner=True, require_initial=not installed,
                  writer_profile=selected)


def _uuid(value, reason, *, nullable=False):
    if value is None and nullable:
        return None
    try:
        return str(UUID(str(value)))
    except (ValueError, TypeError, AttributeError):
        raise c.ImportError(reason) from None


def _expected_pair(source_snapshot, source_generation, match_run, match_generation):
    c.require(
        type(source_generation) is int
        and source_generation >= 0
        and type(match_generation) is int
        and match_generation >= 0,
        "ROUTE_MATCH_EXPECTED_PAIR_INVALID",
    )
    source_snapshot = _uuid(
        source_snapshot, "ROUTE_MATCH_EXPECTED_PAIR_INVALID", nullable=True
    )
    match_run = _uuid(match_run, "ROUTE_MATCH_EXPECTED_PAIR_INVALID", nullable=True)
    c.require(
        (source_snapshot is None) == (source_generation == 0)
        and (match_run is None) == (match_generation == 0),
        "ROUTE_MATCH_EXPECTED_PAIR_INVALID",
    )
    return source_snapshot, source_generation, match_run, match_generation


def _run_hash(result):
    return c.digest(
        {
            "snapshot_id": result["snapshot_id"],
            "source_sha256": result["source_sha256"],
            "canonical_source_sha256": result["canonical_source_sha256"],
            "issuer_policy_sha256": result["issuer_policy_sha256"],
            "matcher_profile": result["format"],
            "input_sha256": result["input_sha256"],
        }
    )


def prepare(
    result,
    canonical,
    issuer_references,
    reviewed_sha256,
    *,
    expected_source_snapshot_id,
    expected_source_generation,
    expected_match_run_id,
    expected_match_generation,
):
    """Pin one deterministic matcher result plus its complete expected pair."""
    payload = {
        "result": result,
        "canonical": canonical,
        "issuer_references": issuer_references,
    }
    c.require(
        type(reviewed_sha256) is str
        and c.HASH.fullmatch(reviewed_sha256)
        and c.digest(payload) == reviewed_sha256,
        "ROUTE_MATCH_PUBLICATION_UNREVIEWED",
    )
    c.require(
        type(result) is dict
        and result.get("format") == route_match.PROFILE
        and type(result.get("assessments")) is list
        and bool(result["assessments"]),
        "ROUTE_MATCH_RESULT_INVALID",
    )
    snapshot = {
        "snapshot_id": _uuid(result.get("snapshot_id"), "ROUTE_MATCH_RESULT_INVALID"),
        "source_sha256": result.get("source_sha256"),
        "headers": list(HEADERS44),
        "occurrences": [
            {
                "row_ordinal": row["occurrence"]["row_ordinal"],
                "source_line": row["occurrence"]["source_line"],
                "fields": row["fields"],
            }
            for row in result["assessments"]
        ],
    }
    recomputed = route_match.assess(snapshot, canonical, issuer_references)
    c.require(c.canonical(recomputed) == c.canonical(result), "ROUTE_MATCH_RESULT_DIFFERS")
    expected = _expected_pair(
        expected_source_snapshot_id,
        expected_source_generation,
        expected_match_run_id,
        expected_match_generation,
    )
    run_hash = _run_hash(result)
    return {
        "format": PROFILE,
        "result": deepcopy(result),
        "canonical": deepcopy(canonical),
        "issuer_references": deepcopy(issuer_references),
        "reviewed_sha256": reviewed_sha256,
        "run_hash": run_hash,
        "match_run_id": str(uuid5(NAMESPACE, run_hash)),
        "expected_source_snapshot_id": expected[0],
        "expected_source_generation": expected[1],
        "expected_match_run_id": expected[2],
        "expected_match_generation": expected[3],
    }


def _validate_publication(publication):
    c.require(
        type(publication) is dict
        and set(publication) == PUBLICATION_KEYS
        and publication["format"] == PROFILE,
        "ROUTE_MATCH_PUBLICATION_INVALID",
    )
    payload = {
        "result": publication["result"],
        "canonical": publication["canonical"],
        "issuer_references": publication["issuer_references"],
    }
    c.require(
        c.digest(payload) == publication["reviewed_sha256"],
        "ROUTE_MATCH_PUBLICATION_DIFFERS",
    )
    expected = _expected_pair(
        publication["expected_source_snapshot_id"],
        publication["expected_source_generation"],
        publication["expected_match_run_id"],
        publication["expected_match_generation"],
    )
    try:
        run_hash = _run_hash(publication["result"])
        match_run_id = str(uuid5(NAMESPACE, publication["run_hash"]))
    except (KeyError, TypeError, AttributeError):
        raise c.ImportError("ROUTE_MATCH_RUN_ID_DIFFERS") from None
    c.require(
        publication["run_hash"] == run_hash
        and publication["match_run_id"] == match_run_id,
        "ROUTE_MATCH_RUN_ID_DIFFERS",
    )
    return expected


def preflight(
    conn, source_head, expected_head, operation_id, publication, *,
    writer_profile=LEGACY_051,
):
    """Lock and compare the complete pair before source prior/no-op handling."""
    selected = globals()["writer_profile"](writer_profile)
    if not _installed(conn):
        c.require(selected == LEGACY_051, "ROUTE_MATCH_PERSISTENCE_NOT_INSTALLED")
        c.require(publication is None, "ROUTE_MATCH_PERSISTENCE_NOT_INSTALLED")
        _require_source_only(conn)
        return {"active": False, "installed": False, "writer_profile": selected}
    verify(conn, writer_profile=selected)
    match_head = conn.execute(
        """SELECT snapshot_id,match_run_id,source_generation,match_generation
        FROM mf_nse.route_match_head WHERE singleton FOR UPDATE"""
    ).fetchone()
    control = conn.execute(
        """SELECT mode,enabled_operation_id,enabled_snapshot_id,enabled_source_generation,
        enabled_match_run_id,enabled_match_generation,enabled_at
        FROM mf_nse.route_match_publication_control WHERE singleton FOR UPDATE"""
    ).fetchone()
    c.require(match_head is not None and control is not None, "ROUTE_MATCH_INSTALLATION_DIFFERS")
    if publication is None:
        c.require(control["mode"] == "LEGACY_SOURCE_ONLY", "PAIRED_MATCH_REQUIRED")
        return {"active": False, "installed": True, "control": control,
                "writer_profile": selected}
    expected = _validate_publication(publication)
    actual_source = str(source_head["snapshot_id"]) if source_head["snapshot_id"] else None
    actual_match = str(match_head["match_run_id"]) if match_head["match_run_id"] else None
    c.require(
        actual_source == expected[0]
        and source_head["generation"] == expected[1]
        and actual_source == expected_head,
        "ROUTE_MATCH_EXPECTED_PAIR_CHANGED",
    )
    if control["mode"] == "LEGACY_SOURCE_ONLY":
        c.require(
            expected[2:] == (None, 0)
            and match_head
            == {
                "snapshot_id": None,
                "match_run_id": None,
                "source_generation": 0,
                "match_generation": 0,
            },
            "ROUTE_MATCH_EXPECTED_PAIR_CHANGED",
        )
    else:
        c.require(control["mode"] == "PAIRED_REQUIRED", "ROUTE_MATCH_CONTROL_INVALID")
        c.require(
            actual_match == expected[2]
            and match_head["match_generation"] == expected[3]
            and (str(match_head["snapshot_id"]) if match_head["snapshot_id"] else None)
            == expected[0]
            and match_head["source_generation"] == expected[1],
            "ROUTE_MATCH_EXPECTED_PAIR_CHANGED",
        )
    c.require(
        not conn.execute(
            "SELECT 1 FROM mf_nse.route_match_operations WHERE operation_id=%s",
            (operation_id,),
        ).fetchone(),
        "OPERATION_SPENT",
    )
    return {
        "active": True,
        "installed": True,
        "source_head": source_head,
        "match_head": match_head,
        "control": control,
        "publication": publication,
        "operation_id": operation_id,
        "writer_profile": selected,
    }


def _insert_run(conn, publication, snapshot_id):
    result = publication["result"]
    canonical = publication["canonical"]
    run_id = publication["match_run_id"]
    counts = result["counts"]
    conn.execute(
        """INSERT INTO mf_nse.route_match_runs(
        match_run_id,snapshot_id,run_hash,source_sha256,canonical_source_sha256,
        issuer_policy_sha256,matcher_profile,snapshot_input_sha256,canonical_input_sha256,
        issuer_input_sha256,canonical_variant_count,assessment_count,witness_count,
        confirmed_link_count,confirmed_variant_count,unlinked_variant_count,report)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            run_id,
            snapshot_id,
            publication["run_hash"],
            result["source_sha256"],
            result["canonical_source_sha256"],
            result["issuer_policy_sha256"],
            result["format"],
            result["input_sha256"]["snapshot"],
            result["input_sha256"]["canonical"],
            result["input_sha256"]["issuer_references"],
            counts["canonical_variants"],
            counts["assessments"],
            counts["candidate_witness_links"],
            counts["confirmed_links"],
            counts["confirmed_variants"],
            counts["unlinked_variants"],
            Jsonb(result),
        ),
    )
    issuers = {}
    for item in publication["issuer_references"]["issuers"]:
        issuers[item["provider_amc_code"]] = item
    for assessment in result["assessments"]:
        item = assessment["issuer_reference"]
        prior = issuers.setdefault(item["provider_amc_code"], item)
        c.require(prior == item, "ROUTE_MATCH_ISSUER_REFERENCE_DIFFERS")
    with conn.cursor() as cursor:
        cursor.executemany(
            """INSERT INTO mf_nse.route_match_issuer_references
            VALUES(%s,%s,%s,%s,%s,%s)""",
            [
                (
                    run_id,
                    code,
                    item["state"],
                    item["amc_id"],
                    item["reason"],
                    item["evidence_ref"],
                )
                for code, item in sorted(issuers.items())
            ],
        )
        cursor.executemany(
            """INSERT INTO mf_nse.route_match_variants VALUES(
            %s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            [
                (
                    run_id,
                    item["variant_key"],
                    item["amc_id"],
                    item["amfi_scheme_code"],
                    item["durable_family_id"],
                    item["option_type"],
                    item["periodicity"],
                    item["isin_growth_or_div_payout"],
                    item["isin_div_reinvest"],
                    item["match_scope"],
                )
                for item in canonical["variants"]
            ],
        )
        cursor.executemany(
            """INSERT INTO mf_nse.route_match_assessments VALUES(
            %s,%s,%s,%s,%s,%s,%s,'NOT_ESTABLISHED','NOT_EVALUATED')""",
            [
                (
                    run_id,
                    snapshot_id,
                    item["occurrence"]["row_ordinal"],
                    item["issuer_reference"]["provider_amc_code"],
                    item["state"],
                    item["reason"],
                    Jsonb(item["candidate_signals"]),
                )
                for item in result["assessments"]
            ],
        )
    assessments = {
        item["occurrence"]["row_ordinal"]: item for item in result["assessments"]
    }
    witness_rows = []
    for item in result["candidate_witness_links"]:
        ordinal = item["occurrence"]["row_ordinal"]
        issuer = assessments[ordinal]["issuer_reference"]
        gate = (
            "ISSUER_NOT_APPROVED"
            if issuer["state"] != "APPROVED"
            else "PASS"
            if issuer["amc_id"] == item["amc_id"]
            else "CROSS_ISSUER"
        )
        witness_rows.append(
            (
                run_id,
                ordinal,
                item["variant_key"],
                item["matched_isin_slot"],
                item["matched_isin"],
                gate,
            )
        )
    with conn.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO mf_nse.route_match_witnesses VALUES(%s,%s,%s,%s,%s,%s)",
            witness_rows,
        )
        cursor.executemany(
            """INSERT INTO mf_nse.route_match_links VALUES(
            %s,%s,%s,%s,'APPROVED_ISSUER_EXACT_VARIANT_SLOT',
            'NOT_ESTABLISHED','NOT_EVALUATED')""",
            [
                (
                    run_id,
                    item["occurrence"]["row_ordinal"],
                    item["variant_key"],
                    item["matched_isin_slot"],
                )
                for item in result["confirmed_links"]
            ],
        )
    confirmed = Counter(item["variant_key"] for item in result["confirmed_links"])
    witnessed = Counter(item["variant_key"] for item in result["candidate_witness_links"])
    unlinked = {item["variant_key"]: item["reason"] for item in result["unlinked_variants"]}
    with conn.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO mf_nse.route_match_variant_results VALUES(%s,%s,%s,%s,%s,%s)",
            [
                (
                    run_id,
                    item["variant_key"],
                    "LINKED" if confirmed[item["variant_key"]] else "UNLINKED",
                    (
                        "CONFIRMED_OCCURRENCE_PRESENT"
                        if confirmed[item["variant_key"]]
                        else unlinked[item["variant_key"]]
                    ),
                    confirmed[item["variant_key"]],
                    witnessed[item["variant_key"]],
                )
                for item in canonical["variants"]
            ],
        )
    _verify_run(conn, publication, snapshot_id)


def _verify_source_input(conn, publication, snapshot_id):
    result = publication["result"]
    artifact = conn.execute(
        """SELECT a.content_hash FROM mf_nse.snapshots s
        JOIN mf_nse.source_artifacts a USING(artifact_id) WHERE s.snapshot_id=%s""",
        (snapshot_id,),
    ).fetchone()
    rows = conn.execute(
        """SELECT row_ordinal,original_cells FROM mf_nse.sch_rows
        WHERE snapshot_id=%s ORDER BY row_ordinal""",
        (snapshot_id,),
    ).fetchall()
    expected = [
        {
            "row_ordinal": item["occurrence"]["row_ordinal"],
            "original_cells": list(item["fields"].values()),
        }
        for item in result["assessments"]
    ]
    c.require(
        artifact == {"content_hash": result["source_sha256"]} and rows == expected,
        "ROUTE_MATCH_SOURCE_INPUT_DIFFERS",
    )


def _verify_run(conn, publication, snapshot_id):
    run_id = publication["match_run_id"]
    result = publication["result"]
    canonical = publication["canonical"]
    counts = result["counts"]
    header = conn.execute(
        """SELECT match_run_id::text,snapshot_id::text,run_hash,source_sha256,
        canonical_source_sha256,issuer_policy_sha256,matcher_profile,
        snapshot_input_sha256,canonical_input_sha256,issuer_input_sha256,
        canonical_variant_count,assessment_count,witness_count,confirmed_link_count,
        confirmed_variant_count,unlinked_variant_count,report
        FROM mf_nse.route_match_runs WHERE match_run_id=%s""",
        (run_id,),
    ).fetchone()
    expected_header = {
        "match_run_id": run_id,
        "snapshot_id": snapshot_id,
        "run_hash": publication["run_hash"],
        "source_sha256": result["source_sha256"],
        "canonical_source_sha256": result["canonical_source_sha256"],
        "issuer_policy_sha256": result["issuer_policy_sha256"],
        "matcher_profile": result["format"],
        "snapshot_input_sha256": result["input_sha256"]["snapshot"],
        "canonical_input_sha256": result["input_sha256"]["canonical"],
        "issuer_input_sha256": result["input_sha256"]["issuer_references"],
        "canonical_variant_count": counts["canonical_variants"],
        "assessment_count": counts["assessments"],
        "witness_count": counts["candidate_witness_links"],
        "confirmed_link_count": counts["confirmed_links"],
        "confirmed_variant_count": counts["confirmed_variants"],
        "unlinked_variant_count": counts["unlinked_variants"],
        "report": result,
    }

    issuers = {
        item["provider_amc_code"]: item
        for item in publication["issuer_references"]["issuers"]
    }
    assessments = {}
    for item in result["assessments"]:
        ordinal = item["occurrence"]["row_ordinal"]
        assessments[ordinal] = item
        issuer = item["issuer_reference"]
        prior = issuers.setdefault(issuer["provider_amc_code"], issuer)
        c.require(prior == issuer, "ROUTE_MATCH_ISSUER_REFERENCE_DIFFERS")
    expected_issuers = [
        {
            "provider_amc_code": code,
            "state": item["state"],
            "amc_id": item["amc_id"],
            "reason": item["reason"],
            "evidence_ref": item["evidence_ref"],
        }
        for code, item in sorted(issuers.items())
    ]
    expected_variants = [
        {key: item[key] for key in (
            "variant_key", "amc_id", "amfi_scheme_code", "durable_family_id",
            "option_type", "periodicity", "isin_growth_or_div_payout",
            "isin_div_reinvest", "match_scope",
        )}
        for item in sorted(canonical["variants"], key=lambda row: row["variant_key"])
    ]
    expected_assessments = [
        {
            "snapshot_id": snapshot_id,
            "row_ordinal": ordinal,
            "provider_amc_code": item["issuer_reference"]["provider_amc_code"],
            "state": item["state"],
            "reason": item["reason"],
            "candidate_signals": item["candidate_signals"],
            "transaction_eligibility": "NOT_ESTABLISHED",
            "runtime_activation": "NOT_EVALUATED",
        }
        for ordinal, item in sorted(assessments.items())
    ]
    expected_witnesses = []
    for item in result["candidate_witness_links"]:
        ordinal = item["occurrence"]["row_ordinal"]
        issuer = assessments[ordinal]["issuer_reference"]
        gate = (
            "ISSUER_NOT_APPROVED" if issuer["state"] != "APPROVED"
            else "PASS" if issuer["amc_id"] == item["amc_id"]
            else "CROSS_ISSUER"
        )
        expected_witnesses.append({
            "row_ordinal": ordinal,
            "variant_key": item["variant_key"],
            "matched_isin_slot": item["matched_isin_slot"],
            "matched_isin": item["matched_isin"],
            "issuer_gate": gate,
        })
    expected_witnesses.sort(
        key=lambda row: (row["row_ordinal"], row["variant_key"], row["matched_isin_slot"])
    )
    expected_links = sorted(
        [
            {
                "row_ordinal": item["occurrence"]["row_ordinal"],
                "variant_key": item["variant_key"],
                "matched_isin_slot": item["matched_isin_slot"],
                "link_basis": "APPROVED_ISSUER_EXACT_VARIANT_SLOT",
                "transaction_eligibility": "NOT_ESTABLISHED",
                "runtime_activation": "NOT_EVALUATED",
            }
            for item in result["confirmed_links"]
        ],
        key=lambda row: row["row_ordinal"],
    )
    confirmed = Counter(item["variant_key"] for item in result["confirmed_links"])
    witnessed = Counter(item["variant_key"] for item in result["candidate_witness_links"])
    unlinked = {item["variant_key"]: item["reason"] for item in result["unlinked_variants"]}
    expected_results = [
        {
            "variant_key": item["variant_key"],
            "state": "LINKED" if confirmed[item["variant_key"]] else "UNLINKED",
            "reason": (
                "CONFIRMED_OCCURRENCE_PRESENT"
                if confirmed[item["variant_key"]]
                else unlinked[item["variant_key"]]
            ),
            "confirmed_occurrence_count": confirmed[item["variant_key"]],
            "witness_occurrence_count": witnessed[item["variant_key"]],
        }
        for item in sorted(canonical["variants"], key=lambda row: row["variant_key"])
    ]

    queries = (
        ("""SELECT provider_amc_code,state,amc_id,reason,evidence_ref
            FROM mf_nse.route_match_issuer_references WHERE match_run_id=%s
            ORDER BY provider_amc_code""", expected_issuers),
        ("""SELECT variant_key,amc_id,amfi_scheme_code,durable_family_id,option_type,
            periodicity,isin_growth_or_div_payout,isin_div_reinvest,match_scope
            FROM mf_nse.route_match_variants WHERE match_run_id=%s ORDER BY variant_key""",
         expected_variants),
        ("""SELECT snapshot_id::text,row_ordinal,provider_amc_code,state,reason,
            candidate_signals,transaction_eligibility,runtime_activation
            FROM mf_nse.route_match_assessments WHERE match_run_id=%s ORDER BY row_ordinal""",
         expected_assessments),
        ("""SELECT row_ordinal,variant_key,matched_isin_slot,matched_isin,issuer_gate
            FROM mf_nse.route_match_witnesses WHERE match_run_id=%s
            ORDER BY row_ordinal,variant_key,matched_isin_slot""", expected_witnesses),
        ("""SELECT row_ordinal,variant_key,matched_isin_slot,link_basis,
            transaction_eligibility,runtime_activation FROM mf_nse.route_match_links
            WHERE match_run_id=%s ORDER BY row_ordinal""", expected_links),
        ("""SELECT variant_key,state,reason,confirmed_occurrence_count,
            witness_occurrence_count FROM mf_nse.route_match_variant_results
            WHERE match_run_id=%s ORDER BY variant_key""", expected_results),
    )
    c.require(header == expected_header, "ROUTE_MATCH_FULL_READBACK_DIFFERS")
    for query, expected_rows in queries:
        c.require(
            conn.execute(query, (run_id,)).fetchall() == expected_rows,
            "ROUTE_MATCH_FULL_READBACK_DIFFERS",
        )
    missing = conn.execute(
        """SELECT count(*)::integer AS count FROM mf_nse.sch_rows s
        LEFT JOIN mf_nse.route_match_assessments a
          ON (a.snapshot_id,a.row_ordinal)=(s.snapshot_id,s.row_ordinal)
          AND a.match_run_id=%s
        WHERE s.snapshot_id=%s AND a.row_ordinal IS NULL""",
        (run_id, snapshot_id),
    ).fetchone()["count"]
    unsafe = conn.execute(
        """SELECT count(*)::integer AS count FROM mf_nse.route_match_links l
        JOIN mf_nse.route_match_witnesses w
          USING(match_run_id,row_ordinal,variant_key,matched_isin_slot)
        JOIN mf_nse.route_match_assessments a USING(match_run_id,row_ordinal)
        JOIN mf_nse.sch_rows s ON (s.snapshot_id,s.row_ordinal)=(a.snapshot_id,a.row_ordinal)
        JOIN mf_nse.route_match_issuer_references i
          USING(match_run_id,provider_amc_code)
        JOIN mf_nse.route_match_variants v USING(match_run_id,variant_key)
        WHERE l.match_run_id=%s AND (w.issuer_gate<>'PASS' OR a.state<>'CONFIRMED'
          OR i.state<>'APPROVED' OR i.amc_id IS DISTINCT FROM v.amc_id
          OR s.original_cells->>4 IS DISTINCT FROM w.matched_isin
          OR w.matched_isin IS DISTINCT FROM CASE w.matched_isin_slot
            WHEN 'GROWTH_OR_DIV_PAYOUT' THEN v.isin_growth_or_div_payout
            WHEN 'DIV_REINVEST' THEN v.isin_div_reinvest END)""",
        (run_id,),
    ).fetchone()["count"]
    c.require(missing == unsafe == 0, "ROUTE_MATCH_CONSERVATION_DIFFERS")


def _receipt(row):
    return {
        "operation_id": str(row["operation_id"]),
        "operation_kind": row["operation_kind"],
        "disposition": row["disposition"],
        "expected_source_snapshot_id": (
            str(row["expected_source_snapshot_id"])
            if row["expected_source_snapshot_id"]
            else None
        ),
        "expected_source_generation": row["expected_source_generation"],
        "expected_match_run_id": (
            str(row["expected_match_run_id"]) if row["expected_match_run_id"] else None
        ),
        "expected_match_generation": row["expected_match_generation"],
        "target_source_snapshot_id": str(row["target_source_snapshot_id"]),
        "target_source_generation": row["target_source_generation"],
        "target_match_run_id": str(row["target_match_run_id"]),
        "target_match_generation": row["target_match_generation"],
    }


def stage_pair(
    conn, context, source_result, *, source_advanced,
    writer_profile=LEGACY_051,
):
    """Persist/read back the run, then atomically pair heads and receipt."""
    selected = globals()["writer_profile"](writer_profile)
    c.require(context.get("writer_profile") == selected,
              "ROUTE_MATCH_WRITER_PROFILE_CHANGED")
    publication = context["publication"]
    result = publication["result"]
    target_source = _uuid(source_result["snapshot_id"], "ROUTE_MATCH_SOURCE_DIFFERS")
    c.require(
        target_source == result["snapshot_id"]
        and source_result["source_sha256"] == result["source_sha256"],
        "ROUTE_MATCH_SOURCE_DIFFERS",
    )
    source_head = context["source_head"]
    match_head = context["match_head"]
    control = context["control"]
    expected_source = str(source_head["snapshot_id"]) if source_head["snapshot_id"] else None
    expected_match = str(match_head["match_run_id"]) if match_head["match_run_id"] else None
    c.require(
        (source_advanced and target_source != expected_source)
        or (not source_advanced and target_source == expected_source),
        "ROUTE_MATCH_SOURCE_DIRECTION_DIFFERS",
    )
    _verify_source_input(conn, publication, target_source)
    target_source_generation = source_head["generation"] + (1 if source_advanced else 0)
    existing = conn.execute(
        "SELECT match_run_id,snapshot_id FROM mf_nse.route_match_runs WHERE run_hash=%s",
        (publication["run_hash"],),
    ).fetchone()
    if existing:
        c.require(
            not source_advanced
            and str(existing["match_run_id"]) == expected_match
            and str(existing["snapshot_id"]) == target_source,
            "MATCH_RUN_NOT_CURRENT",
        )
        disposition = "UNCHANGED"
        target_match = expected_match
        target_match_generation = match_head["match_generation"]
        _verify_run(conn, publication, target_source)
    else:
        _insert_run(conn, publication, target_source)
        disposition = "PUBLISHED"
        target_match = publication["match_run_id"]
        target_match_generation = match_head["match_generation"] + 1
    if control["mode"] == "LEGACY_SOURCE_ONLY":
        operation_kind = "SOURCE_AND_MATCH" if source_advanced else "INITIAL_PAIR"
    else:
        operation_kind = "SOURCE_AND_MATCH" if source_advanced else "MATCH_ONLY"
    c.require(
        disposition != "UNCHANGED" or operation_kind == "MATCH_ONLY",
        "ROUTE_MATCH_INITIAL_PAIR_REQUIRED",
    )
    report = {
        "format": PROFILE,
        "operation_id": context["operation_id"],
        "operation_kind": operation_kind,
        "state": disposition,
        "snapshot_id": target_source,
        "match_run_id": target_match,
        "source_state": source_result["state"],
        "source_advanced": source_advanced,
        "transaction_eligibility": "NOT_ESTABLISHED",
        "runtime_activation": "NOT_EVALUATED",
        "writer_profile": selected,
        "installed_catalogue_sha256": installed_catalogue_sha256(selected),
    }
    if disposition == "PUBLISHED":
        if source_advanced:
            changed = conn.execute(
                """UPDATE mf_nse.source_head SET snapshot_id=%s,generation=%s
                WHERE singleton AND snapshot_id IS NOT DISTINCT FROM %s AND generation=%s""",
                (
                    target_source,
                    target_source_generation,
                    source_head["snapshot_id"],
                    source_head["generation"],
                ),
            )
            c.require(changed.rowcount == 1, "HEAD_CHANGED")
        changed = conn.execute(
            """UPDATE mf_nse.route_match_head SET snapshot_id=%s,match_run_id=%s,
            source_generation=%s,match_generation=%s WHERE singleton
            AND snapshot_id IS NOT DISTINCT FROM %s AND match_run_id IS NOT DISTINCT FROM %s
            AND source_generation=%s AND match_generation=%s""",
            (
                target_source,
                target_match,
                target_source_generation,
                target_match_generation,
                match_head["snapshot_id"],
                match_head["match_run_id"],
                match_head["source_generation"],
                match_head["match_generation"],
            ),
        )
        c.require(changed.rowcount == 1, "MATCH_HEAD_CHANGED")
    conn.execute(
        """INSERT INTO mf_nse.route_match_operations(
        operation_id,operation_kind,expected_source_snapshot_id,expected_source_generation,
        expected_match_run_id,expected_match_generation,target_source_snapshot_id,
        target_source_generation,target_match_run_id,target_match_generation,disposition,report)
        VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            context["operation_id"],
            operation_kind,
            expected_source,
            source_head["generation"],
            expected_match,
            match_head["match_generation"],
            target_source,
            target_source_generation,
            target_match,
            target_match_generation,
            disposition,
            Jsonb(report),
        ),
    )
    if control["mode"] == "LEGACY_SOURCE_ONLY":
        conn.execute(
            """UPDATE mf_nse.route_match_publication_control SET mode='PAIRED_REQUIRED',
            enabled_operation_id=%s,enabled_snapshot_id=%s,enabled_source_generation=%s,
            enabled_match_run_id=%s,enabled_match_generation=%s,enabled_at=clock_timestamp()
            WHERE singleton""",
            (
                context["operation_id"],
                target_source,
                target_source_generation,
                target_match,
                target_match_generation,
            ),
        )
    row = conn.execute(
        """SELECT operation_id,operation_kind,disposition,expected_source_snapshot_id,
        expected_source_generation,expected_match_run_id,expected_match_generation,
        target_source_snapshot_id,target_source_generation,target_match_run_id,
        target_match_generation FROM mf_nse.route_match_operations WHERE operation_id=%s""",
        (context["operation_id"],),
    ).fetchone()
    receipt = _receipt(row)
    return {
        **source_result,
        **report,
        "route_match_operation_id": context["operation_id"],
        "route_match_receipt": receipt,
        "head_advanced": source_advanced or disposition == "PUBLISHED",
    }


def _stage_route_match(
    conn, parsed, publication, operation_id, expected_head, *,
    writer_profile=LEGACY_051, **unused,
):
    """Publish only match state for the exact current immutable source snapshot."""
    source_roles.identity(conn)
    source_storage.verify(conn)
    source_head = conn.execute(
        "SELECT snapshot_id,generation FROM mf_nse.source_head WHERE singleton FOR UPDATE"
    ).fetchone()
    selected = globals()["writer_profile"](writer_profile)
    context = preflight(
        conn, source_head, expected_head, operation_id, publication,
        writer_profile=selected,
    )
    c.require(context["active"] and source_head["snapshot_id"] is not None,
              "ROUTE_MATCH_CURRENT_SOURCE_REQUIRED")
    artifact = conn.execute(
        """SELECT a.content_hash FROM mf_nse.snapshots s
        JOIN mf_nse.source_artifacts a USING(artifact_id) WHERE s.snapshot_id=%s""",
        (source_head["snapshot_id"],),
    ).fetchone()
    c.require(artifact is not None, "ROUTE_MATCH_CURRENT_SOURCE_REQUIRED")
    result = stage_pair(
        conn,
        context,
        {
            "snapshot_id": str(source_head["snapshot_id"]),
            "source_sha256": artifact["content_hash"],
            "state": "UNCHANGED",
        },
        source_advanced=False,
        writer_profile=selected,
    )
    source_roles.identity(conn)
    source_storage.verify(conn)
    verify(conn, writer_profile=selected)
    return result


def publish_route_match(
    conn, publication, operation_id, *, writer_profile=LEGACY_051,
):
    """Standalone reviewed MATCH_ONLY/INITIAL_PAIR publication; no source writes."""
    c.operation(operation_id)
    selected = globals()["writer_profile"](writer_profile)
    _validate_publication(publication)
    try:
        def stage(conn, parsed, publication, operation_id, expected_head, **options):
            return _stage_route_match(
                conn, parsed, publication, operation_id, expected_head,
                writer_profile=selected, **options,
            )

        def selected_readback(conn, operation_id, staged):
            return readback(
                conn, operation_id, staged, writer_profile=selected
            )

        report = store._publish_transaction(
            conn,
            b"",
            publication,
            operation_id,
            expected_head=publication["expected_source_snapshot_id"],
            stage=_stage_route_match if selected == LEGACY_051 else stage,
            readback=readback if selected == LEGACY_051 else selected_readback,
        )
        return contextualize_outcome(report)
    except store.OutcomeError as error:
        contextualize_outcome(error.report)
        raise


def readback(conn, operation_id, staged, *, writer_profile=LEGACY_051,
             expected_installed=True):
    """Post-commit readback for both legacy and route-aware source publication."""
    selected = globals()["writer_profile"](writer_profile)
    c.require(type(expected_installed) is bool, "ROUTE_MATCH_INSTALLATION_DIFFERS")
    installed = _installed(conn)
    c.require(installed == expected_installed, "ROUTE_MATCH_INSTALLATION_DIFFERS")
    if installed:
        verify(conn, writer_profile=selected)
    else:
        c.require(selected == LEGACY_051 and not staged.get("route_match_operation_id"),
                  "ROUTE_MATCH_PERSISTENCE_NOT_INSTALLED")
        source_roles.identity(conn)
        source_storage.verify(conn)
        _require_source_only(conn)
    if not staged.get("route_match_operation_id"):
        observed = conn.execute(
            "SELECT snapshot_id,disposition FROM mf_nse.observations WHERE operation_id=%s",
            (operation_id,),
        ).fetchone()
        c.require(
            observed
            and str(observed["snapshot_id"]) == staged["snapshot_id"]
            and observed["disposition"] == staged["state"],
            "READBACK_DIFFERS",
        )
        return
    row = conn.execute(
        """SELECT operation_id,operation_kind,disposition,expected_source_snapshot_id,
        expected_source_generation,expected_match_run_id,expected_match_generation,
        target_source_snapshot_id,target_source_generation,target_match_run_id,
        target_match_generation FROM mf_nse.route_match_operations WHERE operation_id=%s""",
        (operation_id,),
    ).fetchone()
    c.require(
        row is not None and _receipt(row) == staged["route_match_receipt"],
        "ROUTE_MATCH_RECEIPT_READBACK_DIFFERS",
    )


def contextualize_outcome(report):
    """Expose Rev3 wording without weakening the shared store phase semantics."""
    report["format"] = "nse-route-match-persistence-result-v1"
    if report.get("effect") == "UNKNOWN" and report.get("state") == "COMMIT_UNKNOWN":
        report["state"] = "UNKNOWN_COMMIT_STATE"
    return report


def inspect(conn, operation_id, *, writer_profile=LEGACY_051):
    """Read one immutable receipt; absence remains UNKNOWN, never no-effect proof."""
    c.operation(operation_id)
    selected = globals()["writer_profile"](writer_profile)
    c.require(
        conn.info.transaction_status == TransactionStatus.IDLE,
        "IMPORT_IDLE_CONNECTION_REQUIRED",
    )
    conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
    conn.execute(store.LIMITS)
    try:
        verified = verify(conn, writer_profile=selected)
        row = conn.execute(
            """SELECT operation_id,operation_kind,disposition,expected_source_snapshot_id,
            expected_source_generation,expected_match_run_id,expected_match_generation,
            target_source_snapshot_id,target_source_generation,target_match_run_id,
            target_match_generation FROM mf_nse.route_match_operations WHERE operation_id=%s""",
            (operation_id,),
        ).fetchone()
        return {
            "format": PROFILE,
            "operation_id": operation_id,
            "effect": "COMMITTED_VERIFIED" if row else "UNKNOWN",
            "state": row["disposition"] if row else "UNKNOWN",
            "receipt": _receipt(row) if row else None,
            "disposition": "INSPECT_ONLY",
            "writer_profile": selected,
            "installed_catalogue_sha256": verified["installed_sha256"],
        }
    finally:
        conn.rollback()
