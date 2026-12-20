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
E9_SOURCE_ROWS = frozenset(range(1, 19))
NAV_CODES = frozenset((
    134026, 136110, 144836, 144839, 145044, 145051, 146960, 146962,
    148505, 148508, 150569, 150573, 151533, 152315, 152316, 152674,
    152676, 153670, 153671, 154855, 154856, 154866, 154867, 154868,
    154869,
))
HOLD_SOURCE_SHA256 = "634e12b008cda37a97588b8e7866a1c1c077f1036ced0b2d169cd4c2455b3ee8"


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
        for index, (name, query, cap) in enumerate(fixed):
            rows = conn.execute(query).fetchmany(cap + 1)
            if len(rows) >= cap:
                raise Stop("ROW_CAP")
            if any(type(row) is not dict for row in rows):
                raise Stop("ROW_SHAPE")
            if index == 0:
                if any(
                    type(row.get("source_row")) is not int
                    or type(row.get("amfi_scheme_code")) is not int
                    for row in rows
                ) or {row["source_row"] for row in rows} != E9_SOURCE_ROWS:
                    raise Stop("E9_SOURCE_COVERAGE")
            elif index == 1:
                if len(rows) != 1 or rows[0].get("source_hash") != HOLD_SOURCE_SHA256:
                    raise Stop("NAV_HOLD_COVERAGE")
            elif index == 2:
                if len(rows) != len(NAV_CODES) or any(
                    type(row.get("requested_amfi_code")) is not int for row in rows
                ) or {row["requested_amfi_code"] for row in rows} != NAV_CODES:
                    raise Stop("NAV_CODE_COVERAGE")
            elif index in (3, 4, 5) and not rows:
                raise Stop("REQUIRED_ROWS_MISSING")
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
