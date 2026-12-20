"""Fixed E9/NAV read projection. The private output carrier is deliberately unarmed."""

import hashlib
import json
from pathlib import Path
import re

SQL_DIR = Path(__file__).with_name("fl03_paired_sql")
FILES = (
    ("e9.sql", "3d3ba590abc09f0e35c8e284fe20cfdc2b790914a105797b8db5f813a7215a0f", (5001,)),
    ("nav_identity.sql", "e24d7f1970802830789eddf71eccc2a44ca0c43eed8fc2d5a9ff6e004e3cc66e", (2, 26)),
    ("nav_resolver.sql", "c291e12d9925045d7e2384ead640a515fc9013dfb131b9f5241df0eda1a43f44", (20001, 5001)),
    ("nav_coverage.sql", "1f618ef3073ef85006aab238c403064193620c50a0c4b459523e28a811995ff1", (2, 17, 65)),
)
MAX_PRIVATE_BYTES = 8 * 1024 * 1024
SNAPSHOT = "SELECT pg_current_snapshot()::text AS reader_snapshot"


class Stop(Exception):
    """Fixed, non-sensitive guard failure."""


def statements():
    """Load only the four reviewed SQL byte strings and their eight SELECTs."""
    result = []
    for name, digest, caps in FILES:
        raw = (SQL_DIR / name).read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise Stop("FIXED_SQL_HASH")
        text = raw.decode("utf-8")
        text = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("--"))
        parts = [part.strip() for part in text.split(";") if part.strip()]
        if len(parts) != len(caps):
            raise Stop("FIXED_SQL_COUNT")
        for part, cap in zip(parts, caps, strict=True):
            if not re.match(r"^(SELECT|WITH)\s", part, flags=re.IGNORECASE):
                raise Stop("FIXED_SQL_SHAPE")
            result.append((name, part, cap))
    return tuple(result)


def _snapshot(conn):
    rows = conn.execute(SNAPSHOT).fetchmany(2)
    if len(rows) != 1 or type(rows[0]) is not dict:
        raise Stop("SNAPSHOT_SHAPE")
    token = rows[0].get("reader_snapshot")
    if type(token) is not str or not (1 <= len(token) <= 128):
        raise Stop("SNAPSHOT_TOKEN")
    return token


def _project(conn):
    """Provider-free test seam; caller must already hold the exact reader lease."""
    fixed = statements()  # All source pins are checked before BEGIN.
    results = []
    try:
        conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
        snapshot = _snapshot(conn)
        for name, query, cap in fixed:
            rows = conn.execute(query).fetchmany(cap + 1)
            if len(rows) >= cap:
                raise Stop("ROW_CAP")
            if any(type(row) is not dict for row in rows):
                raise Stop("ROW_SHAPE")
            for row in rows:
                token = row.get("reader_snapshot", row.get("nav_reader_snapshot"))
                if name != "e9.sql" and type(token) is not str:
                    raise Stop("SNAPSHOT_FIELD")
                if token is not None and token != snapshot:
                    raise Stop("SNAPSHOT_DRIFT")
            key = next(
                (fields for fields in (
                    ("source_row", "amfi_scheme_code"),
                    ("requested_amfi_code",),
                    ("amfi_scheme_code",),
                    ("group_key",),
                    ("nav_date",),
                    ("fetched_at", "entity_key"),
                ) if rows and all(all(field in row for field in fields) for row in rows)),
                None,
            )
            if key is not None:
                identifiers = [tuple(row[field] for field in key) for row in rows]
                if len(set(identifiers)) != len(identifiers):
                    raise Stop("DUPLICATE_KEY")
            results.append({"source": name, "rows": rows})
        if _snapshot(conn) != snapshot:
            raise Stop("SNAPSHOT_DRIFT")
        payload = json.dumps(
            {"reader_snapshot": snapshot, "queries": results},
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ).encode("utf-8")
        if len(payload) > MAX_PRIVATE_BYTES:
            raise Stop("PRIVATE_BYTES_CAP")
        return payload
    finally:
        conn.rollback()


def run(_lease):
    """No live invocation until an exact private sink and reader are reviewed."""
    raise Stop("PRIVATE_CARRIER_UNARMED")
