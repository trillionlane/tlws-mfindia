"""Pinned additive storage definition for the independent SIP27 master.

The existing non-elevated NSE owner installs this migration explicitly. Routine
SIP publication cannot create roles, grant readers, mutate SCH/match state, or
change any canonical/legacy ACL.
"""

from __future__ import annotations

from hashlib import sha256

from psycopg.pq import TransactionStatus

from . import contract as c, source_roles, source_storage, store


PROFILE = "nse-sip27-persistence-v1"
CATALOGUE_PROFILE = "nse-sip27-installed-053-pg18-v1"
MIGRATION = store.MIGRATION.with_name("053_nse_sip27_persistence.sql")
MIGRATION_SHA256 = "eca326289daedb34630316e1d5e9ddce418e5e9c11e901e99d30a4087e747507"
IMMUTABLE_TABLES = (
    "sip_artifacts",
    "sip_snapshots",
    "sip_occurrences",
    "sip_operations",
)
SINGLETON_TABLES = ("sip_configuration", "sip_head")
RELATIONS = (*IMMUTABLE_TABLES, *SINGLETON_TABLES)
DENIED_ROLES = (
    "PUBLIC",
    "mfdata_verified_reader",
    "mfdata_ingest",
    "mfdata_public_fixture",
)
PRIVILEGES = (
    "SELECT",
    "INSERT",
    "UPDATE",
    "DELETE",
    "TRUNCATE",
    "REFERENCES",
    "TRIGGER",
    "MAINTAIN",
)


def _migration_hash():
    c.require(MIGRATION.is_file(), "SIP27_MIGRATION_MISSING")
    value = sha256(MIGRATION.read_bytes()).hexdigest()
    c.require(value == MIGRATION_SHA256, "SIP27_MIGRATION_DIFFERS")
    return value


def _canonical_constraints(rows):
    # PostgreSQL 18 exposes column NOT NULL flags both on pg_attribute and as
    # contype=n rows. attnotnull is already in the catalogue document.
    return [row for row in rows if row["contype"] != "n"]


def _catalogue_document(conn):
    namespace = conn.execute(
        """SELECT n.nspname,pg_get_userbyid(n.nspowner) AS owner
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
          WHERE NOT (x.privilege_type='MAINTAIN' AND x.grantee=c.relowner)),'[]') AS acl
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='mf_nse' AND c.relname LIKE 'sip_%%' AND c.relkind='r'
        ORDER BY c.relname"""
    ).fetchall()
    constraints = _canonical_constraints(
        conn.execute(
            """SELECT c.relname AS relation,k.conname,k.contype,k.condeferrable,
            k.condeferred,k.convalidated,pg_get_constraintdef(k.oid,false) AS definition
            FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid
            JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname='mf_nse' AND c.relname LIKE 'sip_%%'
            ORDER BY c.relname,k.conname"""
        ).fetchall()
    )
    indexes = conn.execute(
        """SELECT t.relname AS relation,i.relname AS index_name,
        pg_get_indexdef(i.oid) AS definition
        FROM pg_index x JOIN pg_class i ON i.oid=x.indexrelid
        JOIN pg_class t ON t.oid=x.indrelid
        JOIN pg_namespace n ON n.oid=t.relnamespace
        WHERE n.nspname='mf_nse' AND t.relname LIKE 'sip_%%'
        ORDER BY t.relname,i.relname"""
    ).fetchall()
    return {
        "profile": CATALOGUE_PROFILE,
        "namespace": namespace,
        "relations": relations,
        "constraints": constraints,
        "indexes": indexes,
    }


def catalogue_digest(conn):
    """Expose the OID-free catalogue digest for the isolated install proof."""
    return c.digest(_catalogue_document(conn))


def _roles(conn):
    names = (source_roles.WRITER, *DENIED_ROLES[1:])
    existing = conn.execute(
        "SELECT rolname FROM pg_roles WHERE rolname=ANY(%s) ORDER BY rolname",
        (list(names),),
    ).fetchall()
    return ("PUBLIC", *(row["rolname"] for row in existing))


def _verify_acl(conn):
    roles = _roles(conn)
    observed = conn.execute(
        """SELECT role_name,relation_name,privilege_name,
        has_table_privilege(role_oid,'mf_nse.'||relation_name,privilege_name) AS allowed
        FROM (SELECT role_name,CASE WHEN role_name='PUBLIC' THEN 0::oid
          ELSE to_regrole(role_name)::oid END AS role_oid
          FROM unnest(%s::text[]) role_name) roles
        CROSS JOIN unnest(%s::text[]) relation_name
        CROSS JOIN unnest(%s::text[]) privilege_name
        ORDER BY role_name,relation_name,privilege_name""",
        (list(roles), list(RELATIONS), list(PRIVILEGES)),
    ).fetchall()
    expected = []
    for role in sorted(roles):
        for relation in sorted(RELATIONS):
            for privilege in PRIVILEGES:
                allowed = False
                if role == source_roles.WRITER:
                    if relation in IMMUTABLE_TABLES:
                        allowed = privilege in {"SELECT", "INSERT"}
                    elif relation == "sip_head":
                        allowed = privilege in {"SELECT", "UPDATE"}
                    elif relation == "sip_configuration":
                        allowed = privilege == "SELECT"
                expected.append(
                    {
                        "role_name": role,
                        "relation_name": relation,
                        "privilege_name": privilege,
                        "allowed": allowed,
                    }
                )
    expected.sort(
        key=lambda row: (
            row["role_name"],
            row["relation_name"],
            row["privilege_name"],
        )
    )
    c.require(observed == expected, "SIP27_RELATION_ACL_DIFFERS")

    denied = [role for role in roles if role != source_roles.WRITER]
    columns = conn.execute(
        """SELECT role_name,relation_name,privilege_name,
        has_any_column_privilege(role_oid,'mf_nse.'||relation_name,privilege_name)
          AS allowed
        FROM (SELECT role_name,CASE WHEN role_name='PUBLIC' THEN 0::oid
          ELSE to_regrole(role_name)::oid END AS role_oid
          FROM unnest(%s::text[]) role_name) roles
        CROSS JOIN unnest(%s::text[]) relation_name
        CROSS JOIN unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']::text[])
          privilege_name
        ORDER BY role_name,relation_name,privilege_name""",
        (denied, list(RELATIONS)),
    ).fetchall()
    c.require(not any(row["allowed"] for row in columns), "SIP27_COLUMN_ACL_DIFFERS")

    schema = conn.execute(
        """SELECT privilege_name,
        has_schema_privilege(to_regrole(%s),'mf_nse',privilege_name) AS allowed
        FROM unnest(ARRAY['USAGE','CREATE']::text[]) privilege_name
        ORDER BY privilege_name""",
        (source_roles.WRITER,),
    ).fetchall()
    c.require(
        schema
        == [
            {"privilege_name": "CREATE", "allowed": False},
            {"privilege_name": "USAGE", "allowed": True},
        ],
        "SIP27_SCHEMA_ACL_DIFFERS",
    )


def verify(conn, *, owner=False):
    source_roles.identity(conn, owner=owner)
    source_storage.verify(conn)
    expected = _migration_hash()
    configuration = conn.execute(
        """SELECT version,definition_hash,catalogue_hash
        FROM mf_nse.sip_configuration
        WHERE singleton"""
    ).fetchone()
    c.require(
        configuration is not None
        and configuration["version"] == PROFILE
        and configuration["definition_hash"] == expected
        and c.HASH.fullmatch(configuration["catalogue_hash"])
        and catalogue_digest(conn) == configuration["catalogue_hash"],
        "SIP27_INSTALLATION_DIFFERS",
    )
    inventory = conn.execute(
        """SELECT count(*)::integer AS tables,
        count(*) FILTER (WHERE pg_get_userbyid(c.relowner)=%s)::integer AS owned
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname='mf_nse' AND c.relname LIKE 'sip_%%' AND c.relkind='r'""",
        (source_roles.OWNER,),
    ).fetchone()
    c.require(
        inventory == {"tables": len(RELATIONS), "owned": len(RELATIONS)},
        "SIP27_INSTALLATION_DIFFERS",
    )
    _verify_acl(conn)


def install(conn):
    """Install only into the already-reviewed source-native namespace."""
    c.require(
        conn.info.transaction_status == TransactionStatus.INTRANS,
        "INSTALL_TRANSACTION_REQUIRED",
    )
    source_roles.identity(conn, owner=True)
    source_storage.verify(conn)
    _migration_hash()
    exists = conn.execute(
        "SELECT to_regclass('mf_nse.sip_configuration') AS value"
    ).fetchone()["value"]
    if exists:
        verify(conn, owner=True)
        return
    occupied = conn.execute(
        """SELECT EXISTS(
          SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
          WHERE n.nspname='mf_nse' AND c.relname LIKE 'sip_%%'
        ) AS value"""
    ).fetchone()["value"]
    c.require(not occupied, "SIP27_EXISTING_OBJECTS_INCOMPATIBLE")
    conn.execute(MIGRATION.read_text())
    catalogue_hash = catalogue_digest(conn)
    conn.execute(
        "INSERT INTO mf_nse.sip_configuration VALUES(true,%s,%s,%s)",
        (PROFILE, MIGRATION_SHA256, catalogue_hash),
    )
    verify(conn, owner=True)
