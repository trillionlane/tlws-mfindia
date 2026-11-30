"""Closed installed/read profile for the four paired NSE projections.

This module only observes an already installed boundary.  It never executes
DDL, grants, role changes, repair, fallback, or profile selection from input.
"""

from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

from psycopg.pq import TransactionStatus

from . import contract as c, source_roles, store


PROFILE = "nse-paired-read-installed-v2"
READER_PROFILE = "nse-paired-read-reader-v2"
READER = "mfdata_verified_reader"
MIGRATION = store.MIGRATION.with_name("052_nse_paired_read_v2.sql")
MIGRATION_SHA256 = "3aee136d1ffd576aa1667e9cd4f7bf0801dbbf3926dad15d0167513fe5584471"
REFERENCE = Path(__file__).resolve().parents[3] / "contracts" / "mfdataindia-nse-paired-installed-v2.json"
REFERENCE_SHA256 = "3f6da988bf4656f7bb4d9a13b6ebd00e43ef9e89893ef1a6627bfb7b7d5c6307"
REFERENCE_REVIEW_STATUS = "REVIEWED_ACCEPTED"
PRIVATE_PRINCIPALS = (READER, "PUBLIC")

VIEW_COLUMNS = {
    "paired_v2_header": (
        "source_snapshot_id", "source_generation", "match_snapshot_id",
        "match_run_id", "paired_source_generation", "match_generation", "mode",
        "run_hash", "matcher_profile", "source_sha256", "canonical_source_sha256",
        "issuer_policy_sha256", "snapshot_input_sha256", "canonical_input_sha256",
        "issuer_input_sha256", "filename_generation_date", "date_basis", "filename",
        "retrieved_at_utc", "source_product_review_sha256", "artifact_sha256",
        "schema_version", "source_rows", "canonical_variant_count", "assessment_count",
        "witness_count", "confirmed_link_count", "confirmed_variant_count",
        "unlinked_variant_count", "assessment_state_counts", "pair_consistent",
    ),
    "paired_v2_variants": (
        "snapshot_id", "match_run_id", "source_generation", "match_generation",
        "variant_key", "amc_id", "amfi_scheme_code", "durable_family_id",
        "option_type", "periodicity", "isin_growth_or_div_payout",
        "isin_div_reinvest", "match_scope", "variant_state", "variant_reason",
        "confirmed_occurrence_count", "witness_occurrence_count",
    ),
    "paired_v2_occurrences": (
        "snapshot_id", "match_run_id", "source_generation", "match_generation",
        "row_ordinal", "source_line", "original_cells", "field_holds",
        "provider_amc_code", "assessment_state", "assessment_reason",
        "confirmed_variant_key", "confirmed_isin_slot", "confirmed_amc_id",
        "confirmed_amfi_scheme_code", "transaction_eligibility", "runtime_activation",
        "source_sha256", "literal_nse_reinvestment_flag", "issuer_state",
        "issuer_amc_id", "issuer_evidence_reference_sha256",
        "source_product_review_disposition", "source_product_review_reason_sha256",
    ),
    "paired_v2_witnesses": (
        "snapshot_id", "match_run_id", "source_generation", "match_generation",
        "row_ordinal", "source_line", "variant_key", "matched_isin_slot",
        "matched_isin", "issuer_gate", "confirmed", "pinned_amc_id",
        "pinned_amfi_scheme_code", "pinned_durable_family_id", "pinned_option_type",
        "pinned_periodicity", "pinned_isin_growth_or_div_payout",
        "pinned_isin_div_reinvest", "pinned_match_scope",
    ),
}
VIEWS = tuple(VIEW_COLUMNS)
PRIVATE_RELATION_SELECT = frozenset({"source_routes", *VIEWS})
PRIVATE_CAPABILITY_POLICY = {
    "principals": list(PRIVATE_PRINCIPALS),
    "reader_schema": {"mf_nse": ["USAGE"]},
    "reader_relation_select": sorted(PRIVATE_RELATION_SELECT),
    "reader_column_select": sorted(PRIVATE_RELATION_SELECT),
    "grant_options": [],
    "public": [],
}
PG_CATALOG_CLOSURE = {
    "format": "nse-paired-v2-reviewed-pg-catalog-closure-v1",
    "functions": [
        "pg_catalog.convert_to(text,name)",
        "pg_catalog.encode(bytea,text)",
        "pg_catalog.sha256(bytea)",
    ],
    "sql_constructs": ["COALESCE"],
    "operators": [
        "pg_catalog.=(boolean,boolean)", "pg_catalog.=(uuid,uuid)",
        "pg_catalog.=(bigint,bigint)", "pg_catalog.=(text,text)",
        "pg_catalog.>(bigint,bigint)", "pg_catalog.->(jsonb,text)",
        "pg_catalog.->>(jsonb,text)", "pg_catalog.->>(jsonb,integer)",
    ],
    "types_bound_by": "relations.columns_sha256",
    "definitions_bound_by": "relations.view_definition_sha256",
    "pg_depend_is_authority": False,
}


def migration_hash():
    c.require(MIGRATION.is_file(), "PAIRED_READ_MIGRATION_MISSING")
    value = sha256(MIGRATION.read_bytes()).hexdigest()
    c.require(value == MIGRATION_SHA256, "PAIRED_READ_MIGRATION_DIFFERS")
    return value


def _private_capability_allowed(row):
    if row["role_name"] != READER or row["grant_option"]:
        return False
    if row["kind"] == "schema":
        return (
            row["object_name"] == "mf_nse"
            and row["subobject"] is None
            and row["privilege"] == "USAGE"
        )
    relation = row["object_name"].removeprefix("mf_nse.")
    return (
        relation in PRIVATE_RELATION_SELECT
        and row["kind"] in {"relation", "column"}
        and row["privilege"] == "SELECT"
    )


def verify_private_capability_matrix(rows):
    """Validate every observed reader/PUBLIC capability against the closed policy."""
    c.require(type(rows) is list and bool(rows), "PAIRED_READ_PRIVATE_ACCESS_DIFFERS")
    keys = {
        "role_name", "kind", "object_name", "subobject",
        "privilege", "grant_option", "allowed",
    }
    identities = set()
    principals = set()
    for row in rows:
        c.require(
            type(row) is dict and set(row) == keys
            and row["role_name"] in PRIVATE_PRINCIPALS
            and row["kind"] in {"schema", "relation", "column", "sequence", "function"}
            and type(row["object_name"]) is str and bool(row["object_name"])
            and (row["subobject"] is None or type(row["subobject"]) is str)
            and type(row["privilege"]) is str and bool(row["privilege"])
            and type(row["grant_option"]) is bool
            and type(row["allowed"]) is bool,
            "PAIRED_READ_PRIVATE_ACCESS_DIFFERS",
        )
        identity = tuple(row[name] for name in (
            "role_name", "kind", "object_name", "subobject",
            "privilege", "grant_option",
        ))
        c.require(identity not in identities, "PAIRED_READ_PRIVATE_ACCESS_DIFFERS")
        identities.add(identity)
        principals.add(row["role_name"])
        c.require(
            row["allowed"] is _private_capability_allowed(row),
            "PAIRED_READ_PRIVATE_ACCESS_DIFFERS",
        )
    c.require(
        principals == set(PRIVATE_PRINCIPALS)
        and all(
            any(
                row["role_name"] == role and row["kind"] == "schema"
                and row["object_name"] == "mf_nse"
                and row["privilege"] == privilege
                and row["grant_option"] is grant_option
                for row in rows
            )
            for role in PRIVATE_PRINCIPALS
            for privilege in ("USAGE", "CREATE")
            for grant_option in (False, True)
        ),
        "PAIRED_READ_PRIVATE_ACCESS_DIFFERS",
    )
    return {
        "policy_sha256": c.digest(PRIVATE_CAPABILITY_POLICY),
        "policy": PRIVATE_CAPABILITY_POLICY,
    }


def candidate_reference():
    """Authenticate and return the historical candidate without activating it."""
    c.require(
        REFERENCE_SHA256 != "PENDING" and REFERENCE.is_file(),
        "PAIRED_READ_REFERENCE_UNAVAILABLE",
    )
    raw = REFERENCE.read_bytes()
    c.require(sha256(raw).hexdigest() == REFERENCE_SHA256,
              "PAIRED_READ_REFERENCE_DIFFERS")
    try:
        value = json.loads(raw)
    except (ValueError, TypeError):
        raise c.ImportError("PAIRED_READ_REFERENCE_DIFFERS") from None
    c.require(
        type(value) is dict
        and value.get("format") == PROFILE
        and value.get("migration_sha256") == MIGRATION_SHA256,
        "PAIRED_READ_REFERENCE_DIFFERS",
    )
    return value


def require_accepted_reference():
    c.require(
        REFERENCE_REVIEW_STATUS == "REVIEWED_ACCEPTED",
        "PAIRED_READ_REFERENCE_UNACCEPTED",
    )
    return candidate_reference()


def _reference():
    return require_accepted_reference()


def extension_installed_count(conn):
    return conn.execute(
        """SELECT count(*)::integer AS count FROM pg_class c
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='mf_nse' AND c.relname=ANY(%s) AND c.relkind='v'""",
        (list(VIEWS),),
    ).fetchone()["count"]


def extension_occupied_count(conn):
    """Count every object in the closed paired_v2 managed prefix."""
    return conn.execute(
        """SELECT
        (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
          WHERE n.nspname='mf_nse' AND c.relname LIKE 'paired_v2_%%')
        + (SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
          WHERE n.nspname='mf_nse' AND p.proname LIKE 'paired_v2_%%')
        + (SELECT count(*) FROM pg_type t JOIN pg_namespace n ON n.oid=t.typnamespace
          WHERE n.nspname='mf_nse' AND t.typname LIKE 'paired_v2_%%'
            AND t.typrelid=0)
        + (SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
          JOIN pg_namespace n ON n.oid=c.relnamespace
          WHERE n.nspname='mf_nse' AND NOT t.tgisinternal
            AND (t.tgname LIKE 'paired_v2_%%' OR c.relname LIKE 'paired_v2_%%'))
          AS count"""
    ).fetchone()["count"]


def extension_inventory(conn):
    """Return the complete named-object inventory for the V2 prefix."""
    relations = conn.execute(
        """SELECT c.relname,c.relkind,pg_get_userbyid(c.relowner) AS owner
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='mf_nse' AND c.relname LIKE 'paired_v2_%%'
        ORDER BY c.relname,c.relkind"""
    ).fetchall()
    functions = conn.execute(
        """SELECT p.proname,pg_get_function_identity_arguments(p.oid) AS arguments,
        pg_get_userbyid(p.proowner) AS owner
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname='mf_nse' AND p.proname LIKE 'paired_v2_%%'
        ORDER BY p.proname,pg_get_function_identity_arguments(p.oid)"""
    ).fetchall()
    types = conn.execute(
        """SELECT t.typname,t.typtype,pg_get_userbyid(t.typowner) AS owner,
        CASE WHEN t.typrelid=0 THEN NULL ELSE rn.nspname||'.'||c.relname END AS relation
        FROM pg_type t JOIN pg_namespace n ON n.oid=t.typnamespace
        LEFT JOIN pg_class c ON c.oid=t.typrelid
        LEFT JOIN pg_namespace rn ON rn.oid=c.relnamespace
        WHERE n.nspname='mf_nse' AND t.typname LIKE 'paired_v2_%%'
        ORDER BY t.typname,t.typtype"""
    ).fetchall()
    triggers = conn.execute(
        """SELECT t.tgname,c.relname AS relation
        FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='mf_nse' AND NOT t.tgisinternal
          AND (t.tgname LIKE 'paired_v2_%%' OR c.relname LIKE 'paired_v2_%%')
        ORDER BY t.tgname,c.relname"""
    ).fetchall()
    return {
        "relations": relations, "functions": functions,
        "types": types, "triggers": triggers,
    }


def observed_legacy_catalogue_sha256(conn):
    """Seal the observed 051 catalogue after proving the one V2 namespace delta.

    The complete unmodified V2 namespace is still compared in the installed
    reference.  This structural subcomparison removes exactly one approved
    atom only to prove that every frozen 051 object remains byte-for-byte at its
    accepted hash; it is not itself V2 verification.
    """
    from . import route_match_persistence

    document = deepcopy(route_match_persistence._catalogue_document(conn))
    approved = [source_roles.OWNER, READER, "USAGE", False]
    c.require(
        document["namespace"]["acl"].count(approved) == 1,
        "PAIRED_READ_NAMESPACE_DELTA_DIFFERS",
    )
    document["namespace"]["acl"].remove(approved)
    observed = c.digest(document)
    c.require(
        observed == route_match_persistence.CATALOGUE_SHA256,
        "PAIRED_READ_LEGACY_CATALOGUE_DIFFERS",
    )
    return observed


def source_boundary_document(conn):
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
    source_routes = conn.execute(
        """SELECT pg_get_userbyid(c.relowner) AS owner,c.relacl::text AS raw_acl,
        COALESCE((SELECT jsonb_agg(jsonb_build_array(
          pg_get_userbyid(x.grantor),CASE WHEN x.grantee=0 THEN 'PUBLIC'
            ELSE pg_get_userbyid(x.grantee) END,x.privilege_type,x.is_grantable)
          ORDER BY CASE WHEN x.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(x.grantee) END,
            x.privilege_type,x.is_grantable,pg_get_userbyid(x.grantor))
          FROM aclexplode(COALESCE(c.relacl,acldefault('r',c.relowner))) x
          WHERE NOT (x.privilege_type='MAINTAIN' AND x.grantee=c.relowner)),'[]') AS acl
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='mf_nse' AND c.relname='source_routes' AND c.relkind='v'"""
    ).fetchone()
    return {"namespace": namespace, "source_routes": source_routes}


def verify_source_boundary(conn):
    """Verify either reviewed latent or enrolled source-only reader state."""
    expected = candidate_reference()
    observed = source_boundary_document(conn)
    latent_namespace = deepcopy(expected["namespace"])
    reader_usage = [source_roles.OWNER, READER, "USAGE", False]
    c.require(latent_namespace["acl"].count(reader_usage) == 1,
              "PAIRED_READ_REFERENCE_DIFFERS")
    latent_namespace["acl"].remove(reader_usage)
    c.require(
        observed["source_routes"] == expected["source_routes"]
        and observed["namespace"] in (expected["namespace"], latent_namespace),
        "PAIRED_READ_SOURCE_BOUNDARY_DIFFERS",
    )


def default_privilege_document(conn):
    """Capture PG18 intrinsic defaults plus actual owner global/schema overrides."""
    intrinsic = conn.execute(
        """WITH kinds(objtype,object_kind) AS (VALUES
          ('r'::"char",'TABLE'),('S'::"char",'SEQUENCE'),
          ('f'::"char",'FUNCTION'),('T'::"char",'TYPE'),('n'::"char",'SCHEMA'))
        SELECT k.object_kind,pg_get_userbyid(x.grantor) AS grantor,
        CASE WHEN x.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(x.grantee) END AS grantee,
        x.privilege_type,x.is_grantable
        FROM kinds k CROSS JOIN LATERAL
          aclexplode(acldefault(k.objtype,to_regrole(%s))) x
        ORDER BY k.object_kind,grantee,x.privilege_type,x.is_grantable,grantor""",
        (source_roles.OWNER,),
    ).fetchall()
    overrides = conn.execute(
        """SELECT CASE WHEN d.defaclnamespace=0 THEN 'GLOBAL' ELSE n.nspname END AS scope,
        CASE d.defaclobjtype WHEN 'r' THEN 'TABLE' WHEN 'S' THEN 'SEQUENCE'
          WHEN 'f' THEN 'FUNCTION' WHEN 'T' THEN 'TYPE' WHEN 'n' THEN 'SCHEMA'
          ELSE d.defaclobjtype::text END AS object_kind,
        pg_get_userbyid(d.defaclrole) AS owner,pg_get_userbyid(x.grantor) AS grantor,
        CASE WHEN x.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(x.grantee) END AS grantee,
        x.privilege_type,x.is_grantable
        FROM pg_default_acl d LEFT JOIN pg_namespace n ON n.oid=d.defaclnamespace
        CROSS JOIN LATERAL aclexplode(d.defaclacl) x
        WHERE d.defaclrole=to_regrole(%s)
          AND (d.defaclnamespace=0 OR n.nspname='mf_nse')
        ORDER BY scope,object_kind,grantee,x.privilege_type,x.is_grantable,grantor""",
        (source_roles.OWNER,),
    ).fetchall()
    return {"intrinsic": intrinsic, "overrides": overrides}


def reader_authority_document(conn):
    """Pin the reader's non-inherited, non-administrative role boundary."""
    row = conn.execute(
        """SELECT r.rolname,r.rolsuper,r.rolinherit,r.rolcreatedb,r.rolcreaterole,
        r.rolreplication,r.rolbypassrls,
        EXISTS(SELECT 1 FROM pg_auth_members WHERE member=r.oid) AS membership
        FROM pg_roles r WHERE r.rolname=%s""",
        (READER,),
    ).fetchone()
    c.require(
        row is not None and row["rolname"] == READER
        and not any(row[name] for name in (
            "rolsuper", "rolinherit", "rolcreatedb", "rolcreaterole",
            "rolreplication", "rolbypassrls", "membership",
        )),
        "PAIRED_READER_IDENTITY_UNSAFE",
    )
    return row


def installed_document(conn):
    """Return the OID-free complete managed extension observation."""
    relation_rows = conn.execute(
        """SELECT c.relname,c.relkind,pg_get_userbyid(c.relowner) AS owner,
        COALESCE(to_jsonb(c.reloptions),'[]') AS options,
        COALESCE((SELECT jsonb_agg(jsonb_build_object(
          'name',a.attname,'type',format_type(a.atttypid,a.atttypmod),
          'not_null',a.attnotnull,'identity',a.attidentity,'generated',a.attgenerated,
          'acl',COALESCE((SELECT jsonb_agg(jsonb_build_array(
            pg_get_userbyid(x.grantor),CASE WHEN x.grantee=0 THEN 'PUBLIC'
              ELSE pg_get_userbyid(x.grantee) END,x.privilege_type,x.is_grantable)
            ORDER BY CASE WHEN x.grantee=0 THEN 'PUBLIC'
              ELSE pg_get_userbyid(x.grantee) END,x.privilege_type,x.is_grantable,
              pg_get_userbyid(x.grantor)) FROM aclexplode(a.attacl) x),'[]'))
          ORDER BY a.attnum) FROM pg_attribute a
          WHERE a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped),'[]') AS columns,
        COALESCE((SELECT jsonb_agg(jsonb_build_array(
          pg_get_userbyid(x.grantor),CASE WHEN x.grantee=0 THEN 'PUBLIC'
            ELSE pg_get_userbyid(x.grantee) END,x.privilege_type,x.is_grantable)
          ORDER BY CASE WHEN x.grantee=0 THEN 'PUBLIC' ELSE pg_get_userbyid(x.grantee) END,
            x.privilege_type,x.is_grantable,pg_get_userbyid(x.grantor))
          FROM aclexplode(COALESCE(c.relacl,acldefault('r',c.relowner))) x
          WHERE NOT (x.privilege_type='MAINTAIN' AND x.grantee=c.relowner)),'[]') AS acl,
        pg_get_viewdef(c.oid,false) AS view_definition
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='mf_nse' AND c.relname=ANY(%s) AND c.relkind='v'
        ORDER BY c.relname""",
        (list(VIEWS),),
    ).fetchall()
    relations = []
    for row in relation_rows:
        value = dict(row)
        definition = value.pop("view_definition")
        columns = value.pop("columns")
        value["view_definition_sha256"] = sha256(definition.encode()).hexdigest()
        value["columns_sha256"] = c.digest(columns)
        value["column_names"] = [column["name"] for column in columns]
        relations.append(value)
    source_boundary = source_boundary_document(conn)
    edges = conn.execute(
        """WITH RECURSIVE direct_edges AS (
          SELECT dependent.relname AS dependent,refns.nspname||'.'||referenced.relname AS referenced
          FROM pg_rewrite r JOIN pg_class dependent ON dependent.oid=r.ev_class
          JOIN pg_namespace depns ON depns.oid=dependent.relnamespace
          JOIN pg_depend d ON d.classid='pg_rewrite'::regclass AND d.objid=r.oid
          JOIN pg_class referenced ON d.refclassid='pg_class'::regclass
            AND d.refobjid=referenced.oid
          JOIN pg_namespace refns ON refns.oid=referenced.relnamespace
          WHERE depns.nspname='mf_nse' AND dependent.relkind='v'
            AND referenced.oid<>dependent.oid
        ), closure(root,referenced) AS (
          SELECT dependent,referenced FROM direct_edges WHERE dependent=ANY(%s)
          UNION
          SELECT c.root,e.referenced FROM closure c JOIN direct_edges e
            ON e.dependent=split_part(c.referenced,'.',2)
        )
        SELECT root,array_agg(DISTINCT referenced ORDER BY referenced) AS relations
        FROM closure GROUP BY root ORDER BY root""",
        (list(VIEWS),),
    ).fetchall()
    call_dependencies = conn.execute(
        """WITH RECURSIVE direct_edges AS (
          SELECT dependent.relname AS dependent,refns.nspname AS ref_schema,
            referenced.relname AS referenced
          FROM pg_rewrite r JOIN pg_class dependent ON dependent.oid=r.ev_class
          JOIN pg_namespace depns ON depns.oid=dependent.relnamespace
          JOIN pg_depend d ON d.classid='pg_rewrite'::regclass AND d.objid=r.oid
          JOIN pg_class referenced ON d.refclassid='pg_class'::regclass
            AND d.refobjid=referenced.oid
          JOIN pg_namespace refns ON refns.oid=referenced.relnamespace
          WHERE depns.nspname='mf_nse' AND dependent.relkind='v'
            AND referenced.oid<>dependent.oid
        ), reachable(root,view_name) AS (
          SELECT value,value COLLATE "C" FROM unnest(%s::text[]) value
          UNION
          SELECT r.root,e.referenced FROM reachable r JOIN direct_edges e
            ON e.dependent=r.view_name WHERE e.ref_schema='mf_nse'
        ), dependencies AS (
          SELECT reachable.root,'function'::text AS kind,
            pns.nspname||'.'||p.proname||'('||
              pg_get_function_identity_arguments(p.oid)||')' AS identity
          FROM reachable JOIN pg_class dependent ON dependent.relname=reachable.view_name
          JOIN pg_namespace depns ON depns.oid=dependent.relnamespace
          JOIN pg_rewrite r ON r.ev_class=dependent.oid
          JOIN pg_depend d ON d.classid='pg_rewrite'::regclass AND d.objid=r.oid
          JOIN pg_proc p ON d.refclassid='pg_proc'::regclass AND d.refobjid=p.oid
          JOIN pg_namespace pns ON pns.oid=p.pronamespace
          WHERE depns.nspname='mf_nse'
          UNION
          SELECT reachable.root,'operator'::text,
            ons.nspname||'.'||o.oprname||'('||
              CASE WHEN o.oprleft=0 THEN 'NONE' ELSE format_type(o.oprleft,NULL) END||','||
              CASE WHEN o.oprright=0 THEN 'NONE' ELSE format_type(o.oprright,NULL) END||')'
          FROM reachable JOIN pg_class dependent ON dependent.relname=reachable.view_name
          JOIN pg_namespace depns ON depns.oid=dependent.relnamespace
          JOIN pg_rewrite r ON r.ev_class=dependent.oid
          JOIN pg_depend d ON d.classid='pg_rewrite'::regclass AND d.objid=r.oid
          JOIN pg_operator o ON d.refclassid='pg_operator'::regclass AND d.refobjid=o.oid
          JOIN pg_namespace ons ON ons.oid=o.oprnamespace
          WHERE depns.nspname='mf_nse'
          UNION
          SELECT reachable.root,'type'::text,tns.nspname||'.'||t.typname
          FROM reachable JOIN pg_class dependent ON dependent.relname=reachable.view_name
          JOIN pg_namespace depns ON depns.oid=dependent.relnamespace
          JOIN pg_rewrite r ON r.ev_class=dependent.oid
          JOIN pg_depend d ON d.classid='pg_rewrite'::regclass AND d.objid=r.oid
          JOIN pg_type t ON d.refclassid='pg_type'::regclass AND d.refobjid=t.oid
          JOIN pg_namespace tns ON tns.oid=t.typnamespace
          WHERE depns.nspname='mf_nse'
        )
        SELECT root AS view_name,kind,
          array_agg(DISTINCT identity ORDER BY identity) AS identities
        FROM dependencies GROUP BY root,kind ORDER BY root,kind""",
        (list(VIEWS),),
    ).fetchall()
    capabilities = conn.execute(
        """WITH roles AS (
          SELECT role_name,CASE WHEN role_name='PUBLIC' THEN 0::oid
            ELSE to_regrole(role_name)::oid END AS role_oid
          FROM unnest(%s::text[]) role_name
        ), grant_state AS (
          SELECT value AS grant_option FROM unnest(ARRAY[false,true]) value
        )
        SELECT role_name,kind,object_name,subobject,privilege,grant_option,allowed FROM (
          SELECT role_name,'schema'::text AS kind,'mf_nse'::text AS object_name,
            NULL::text AS subobject,privilege_name AS privilege,g.grant_option,
            has_schema_privilege(role_oid,n.oid,privilege_name||
              CASE WHEN g.grant_option THEN ' WITH GRANT OPTION' ELSE '' END) AS allowed
          FROM roles CROSS JOIN pg_namespace n CROSS JOIN grant_state g
          CROSS JOIN unnest(ARRAY['USAGE','CREATE']::text[]) privilege_name
          WHERE n.nspname='mf_nse'
          UNION ALL
          SELECT role_name,'relation',n.nspname||'.'||c.relname,NULL,
            privilege_name,g.grant_option,
            has_table_privilege(role_oid,c.oid,privilege_name||
              CASE WHEN g.grant_option THEN ' WITH GRANT OPTION' ELSE '' END)
          FROM roles CROSS JOIN pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
          CROSS JOIN grant_state g
          CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','DELETE','TRUNCATE',
            'REFERENCES','TRIGGER','MAINTAIN']::text[]) privilege_name
          WHERE n.nspname='mf_nse' AND c.relkind IN ('r','p','v','m','f')
          UNION ALL
          SELECT role_name,'column',n.nspname||'.'||c.relname,a.attname,
            privilege_name,g.grant_option,
            has_column_privilege(role_oid,c.oid,a.attnum,privilege_name||
              CASE WHEN g.grant_option THEN ' WITH GRANT OPTION' ELSE '' END)
          FROM roles CROSS JOIN pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
          JOIN pg_attribute a ON a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped
          CROSS JOIN grant_state g
          CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']::text[]) privilege_name
          WHERE n.nspname='mf_nse' AND c.relkind IN ('r','p','v','m','f')
          UNION ALL
          SELECT role_name,'sequence',n.nspname||'.'||c.relname,NULL,
            privilege_name,g.grant_option,
            has_sequence_privilege(role_oid,c.oid,privilege_name||
              CASE WHEN g.grant_option THEN ' WITH GRANT OPTION' ELSE '' END)
          FROM roles CROSS JOIN pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
          CROSS JOIN grant_state g
          CROSS JOIN unnest(ARRAY['SELECT','UPDATE','USAGE']::text[]) privilege_name
          WHERE n.nspname='mf_nse' AND c.relkind='S'
          UNION ALL
          SELECT role_name,'function',n.nspname||'.'||p.proname||'('||
            pg_get_function_identity_arguments(p.oid)||')',NULL,
            'EXECUTE',g.grant_option,
            has_function_privilege(role_oid,p.oid,'EXECUTE'||
              CASE WHEN g.grant_option THEN ' WITH GRANT OPTION' ELSE '' END)
          FROM roles CROSS JOIN pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
          CROSS JOIN grant_state g WHERE n.nspname='mf_nse'
        ) observed
        ORDER BY role_name,kind,object_name,subobject NULLS FIRST,privilege,grant_option""",
        (list(PRIVATE_PRINCIPALS),),
    ).fetchall()
    capability_policy = verify_private_capability_matrix(capabilities)
    return {
        "format": PROFILE,
        "migration_sha256": MIGRATION_SHA256,
        "legacy_catalogue_sha256": observed_legacy_catalogue_sha256(conn),
        **source_boundary,
        "extension_inventory": extension_inventory(conn),
        "relations": relations,
        "relation_dependencies": edges,
        "call_dependencies": call_dependencies,
        "pg_catalog_closure": PG_CATALOG_CLOSURE,
        "default_privileges": default_privilege_document(conn),
        "reader_authority": reader_authority_document(conn),
        "capability_policy": capability_policy,
    }


def verify_installed(conn):
    migration_hash()
    c.require(
        extension_installed_count(conn) == len(VIEWS)
        and extension_occupied_count(conn) == len(VIEWS),
              "PAIRED_READ_INSTALLATION_DIFFERS")
    observed = installed_document(conn)
    c.require(observed == _reference(), "PAIRED_READ_INSTALLATION_DIFFERS")
    inventory = observed["extension_inventory"]
    c.require(
        inventory["relations"] == [
            {"relname": name, "relkind": "v", "owner": source_roles.OWNER}
            for name in sorted(VIEWS)
        ]
        and inventory["types"] == [
            {
                "typname": name, "typtype": "c", "owner": source_roles.OWNER,
                "relation": "mf_nse." + name,
            }
            for name in sorted(VIEWS)
        ]
        and inventory["functions"] == [] and inventory["triggers"] == [],
        "PAIRED_READ_INSTALLATION_DIFFERS",
    )
    for relation in observed["relations"]:
        expected = VIEW_COLUMNS[relation["relname"]]
        c.require(
            relation["owner"] == source_roles.OWNER
            and relation["relkind"] == "v"
            and tuple(relation["column_names"]) == expected
            and c.HASH.fullmatch(relation["columns_sha256"])
            and sorted(relation["options"])
                == ["security_barrier=true", "security_invoker=false"],
            "PAIRED_READ_INSTALLATION_DIFFERS",
        )
    dependencies = {
        dependency for row in observed["relation_dependencies"]
        for dependency in row["relations"]
    }
    c.require(
        dependencies and all(value.startswith("mf_nse.") for value in dependencies),
        "PAIRED_READ_DEPENDENCY_UNSAFE",
    )
    c.require(
        observed["pg_catalog_closure"] == PG_CATALOG_CLOSURE
        and all(row["kind"] in {"function", "operator", "type"}
                for row in observed["call_dependencies"])
        and all(
            identity.startswith("pg_catalog.")
            for row in observed["call_dependencies"]
            for identity in row["identities"]
        ),
        "PAIRED_READ_DEPENDENCY_UNSAFE",
    )
    return observed


def verify_reader(conn) -> None:
    """Verify one dedicated reader in its existing read-only RR transaction."""
    c.require(conn.info.transaction_status == TransactionStatus.INTRANS,
              "PAIRED_READER_TRANSACTION_REQUIRED")
    identity = conn.execute(
        """SELECT current_database() AS database,current_user AS principal,
        session_user AS session,current_setting('transaction_read_only') AS read_only,
        current_setting('transaction_isolation') AS isolation,
        r.rolsuper,r.rolinherit,r.rolcreatedb,r.rolcreaterole,r.rolreplication,r.rolbypassrls,
        EXISTS(SELECT 1 FROM pg_auth_members WHERE member=r.oid) AS membership
        FROM pg_roles r WHERE r.rolname=%s""",
        (READER,),
    ).fetchone()
    c.require(
        identity is not None
        and identity["database"] == "mfdataindia"
        and identity["principal"] == identity["session"] == READER
        and identity["read_only"] == "on"
        and identity["isolation"] == "repeatable read"
        and not any(identity[name] for name in (
            "rolsuper", "rolinherit", "rolcreatedb", "rolcreaterole",
            "rolreplication", "rolbypassrls", "membership",
        )),
        "PAIRED_READER_IDENTITY_UNSAFE",
    )
    # The V2 document itself pins the legacy catalogue hash; no writer verifier,
    # owner connection, role fallback, or mutation is invoked here.
    _reference()
    verify_installed(conn)
    return None
