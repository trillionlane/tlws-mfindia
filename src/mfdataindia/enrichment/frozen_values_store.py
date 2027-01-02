"""Frozen official values: one evaluation of the live graph, served until the next freeze.

Additive to the live-facts installation and reversible. The migration creates a
sibling schema holding the serving copy, a staging table and the one function
that writes the copy; it changes no existing row and leaves the live graph
untouched. The serving view over the frozen copy is a reviewed projection,
executed only by a fenced activation that seals it as a new configuration
generation (the hook's work, not this module's).
"""

import hashlib
from pathlib import Path

MIGRATION = "059_frozen_current_values.sql"
# Filled from the reviewed migration bytes; drift must fail before DDL.
SCHEMA_SHA256 = "911fa6a5be9e4711dafdc46b7a43d0281edba258a9c94174350fd0dde43e7b64"
PROJECTION = "frozen_values_projection.sql.inc"
# The reviewed serving view over the frozen copy; executed by activation only.
PROJECTION_SHA256 = "d70d8ffb8b212b69a5276d6b3736f20fd9d97515f82bc92685db8f8e9070c8c2"
PROJECTION_MARKER = "DO $$ DECLARE baseline_projection text;"
SCHEMA = "mf_frozen_facts"
OWNERS = ("postgres", "mfdata_admin")
TABLES = {"current_values_frozen", "current_values_staging"}
FUNCTIONS = {"reject_unless_swap", "swap_frozen_values"}


def source(root: Path, name: str, pin: str) -> str:
    """A reviewed SQL file, byte-exact against its pin."""
    raw = (root / "sql/optional" / name).read_text(encoding="utf-8")
    if hashlib.sha256(raw.encode()).hexdigest() != pin:
        raise ValueError(f"{name} differs from its reviewed pin")
    return raw


def projection(root: Path) -> str:
    """The reviewed builder for ``mf_live_facts.resolved`` over the frozen copy."""
    raw = source(root, PROJECTION, PROJECTION_SHA256)
    if raw.count(PROJECTION_MARKER) != 1:
        raise ValueError("frozen projection differs from the reviewed original SQL")
    block = raw[raw.index(PROJECTION_MARKER):]
    if block.count(f"{SCHEMA}.current_values_frozen") != 2 or "mf_live_facts.current_values" in block:
        raise ValueError("frozen projection differs from the reviewed original SQL")
    return block


def installed(conn) -> bool:
    row = conn.execute("SELECT to_regnamespace(%s) AS namespace", (SCHEMA,)).fetchone()
    return bool(row["namespace"])


def install(conn, root: Path):
    """Owner-only, repeatable read, under the navigation data lock; idempotent.

    The caller sets the isolation level before the transaction begins and holds
    an owner's direct connection, as for the live-facts installation. Changes no
    row of any existing table.
    """
    from mfdataindia.enrichment import current_facts_store as live
    from mfdataindia.store.locks import acquire_nav_data_operation_lock

    with conn.transaction():
        who = conn.execute(
            "SELECT session_user AS principal,current_user=session_user AS direct"
        ).fetchone()
        if not who["direct"] or who["principal"] not in OWNERS:
            raise ValueError("direct migration owner required")
        if (
            conn.execute("SHOW transaction_isolation").fetchone()["transaction_isolation"]
            != "repeatable read"
        ):
            raise ValueError("consistent frozen-values installation required")
        acquire_nav_data_operation_lock(conn)
        if installed(conn):
            verify_acl(conn)
            return {"status": "ALREADY_INSTALLED", "source_rows_changed": 0}
        if not conn.execute("SELECT to_regnamespace('mf_live_facts') AS namespace").fetchone()[
            "namespace"
        ]:
            raise ValueError("the live-facts installation is required before its frozen copy")
        live.verify_acl(conn)
        ddl = source(root, MIGRATION, SCHEMA_SHA256)
        if ddl.count("\nBEGIN;\n") != 1 or not ddl.rstrip().endswith("COMMIT;"):
            raise ValueError("frozen-values migration differs from reviewed pin")
        conn.execute(ddl.replace("\nBEGIN;\n", "\n", 1).rstrip()[: -len("COMMIT;")])
        verify_acl(conn)
        return {"status": "INSTALLED", "source_rows_changed": 0}


def verify_acl(conn):
    """The schema holds exactly the modelled relations and functions, owned by
    the owner; the serving copy changes only through the security-definer swap,
    and the trigger that enforces it is no definer itself; and grants are
    read-only, to the verified roles, on the serving copy alone — a grant to
    PUBLIC is a grant to everyone and is refused like any other.
    """
    from mfdataindia.enrichment import store as evidence

    owner = conn.execute(
        "SELECT pg_get_userbyid(nspowner) AS owner FROM pg_namespace WHERE nspname=%s",
        (SCHEMA,),
    ).fetchone()["owner"]
    relations = conn.execute(
        "SELECT c.relname,c.relkind,pg_get_userbyid(c.relowner) AS owner FROM pg_class c "
        "WHERE c.relnamespace=%s::regnamespace AND c.relkind IN('r','p','v','m','S') ORDER BY c.relname",
        (SCHEMA,),
    ).fetchall()
    functions = conn.execute(
        "SELECT p.proname,pg_get_userbyid(p.proowner) AS owner,p.prosecdef AS definer "
        "FROM pg_proc p WHERE p.pronamespace=%s::regnamespace ORDER BY p.proname",
        (SCHEMA,),
    ).fetchall()
    triggers = conn.execute(
        "SELECT tgname,tgenabled FROM pg_trigger "
        "WHERE tgrelid=%s::regclass AND NOT tgisinternal ORDER BY tgname",
        (f"{SCHEMA}.current_values_frozen",),
    ).fetchall()
    definers = {f["proname"]: f["definer"] for f in functions}
    if (
        owner not in OWNERS
        or {r["relname"] for r in relations} != TABLES
        or any(r["owner"] != owner or r["relkind"] != "r" for r in relations)
        or set(definers) != FUNCTIONS
        or any(f["owner"] != owner for f in functions)
        or definers != {"reject_unless_swap": False, "swap_frozen_values": True}
        or [t["tgname"] for t in triggers] != ["frozen_values_immutable"]
        or any(t["tgenabled"] != "O" for t in triggers)
    ):
        raise ValueError("frozen-values relation inventory/ownership differs")
    owner_oid = conn.execute("SELECT oid::bigint AS oid FROM pg_roles WHERE rolname=%s", (owner,)).fetchone()[
        "oid"
    ]
    grants = conn.execute(
        """SELECT 'schema' AS kind,nspname::text AS name,x.grantee,
                  pg_get_userbyid(x.grantee) AS principal,x.privilege_type
             FROM pg_namespace n CROSS JOIN LATERAL aclexplode(n.nspacl) x WHERE n.nspname=%s
           UNION ALL
           SELECT 'table',c.relname::text,x.grantee,pg_get_userbyid(x.grantee),x.privilege_type
             FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) x
            WHERE c.relnamespace=%s::regnamespace AND c.relkind='r'
           UNION ALL
           SELECT 'function',p.proname::text,x.grantee,pg_get_userbyid(x.grantee),x.privilege_type
             FROM pg_proc p CROSS JOIN LATERAL aclexplode(p.proacl) x
            WHERE p.pronamespace=%s::regnamespace""",
        (SCHEMA, SCHEMA, SCHEMA),
    ).fetchall()
    # Only the owner's own entries are passed over. PUBLIC (grantee 0) is kept:
    # a grant to PUBLIC is a grant to everyone.
    actual = {
        (g["kind"], g["name"], g["principal"], g["privilege_type"])
        for g in grants
        if g["grantee"] != owner_oid
    }
    allowed = {
        ("schema", SCHEMA, role, "USAGE") for role in evidence.ROLES
    } | {("table", "current_values_frozen", role, "SELECT") for role in evidence.ROLES}
    if not actual <= allowed:
        raise ValueError("frozen-values grants escape the read-only role boundary")


def capture(conn):
    """What health exposes: the serving copy's size, generation, input fence and
    refresh time, and whether anything is staged. None where the schema is
    absent. The copy is one swap's worth: one generation, one fence.
    """
    if not installed(conn):
        return None
    verify_acl(conn)
    row = conn.execute(
        "SELECT count(*)::integer AS rows,"
        " count(DISTINCT configuration_generation)::integer AS generations,"
        " count(DISTINCT source_hash)::integer AS fences,"
        " min(configuration_generation) AS generation,min(source_hash) AS source_hash,"
        " max(refreshed_at)::text AS refreshed_at"
        " FROM mf_frozen_facts.current_values_frozen"
    ).fetchone()
    if row["rows"] and (row["generations"], row["fences"]) != (1, 1):
        raise ValueError("frozen values span more than one generation or fence")
    staged = conn.execute(
        "SELECT count(*)::integer AS rows FROM mf_frozen_facts.current_values_staging"
    ).fetchone()["rows"]
    return {
        "rows": row["rows"],
        "generation": row["generation"],
        "source_hash": row["source_hash"],
        "refreshed_at": row["refreshed_at"],
        "staged_rows": staged,
    }
