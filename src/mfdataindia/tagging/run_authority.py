"""Dormant finite capture and independent approval; no credential/URL fallback."""

import os
import time
from pathlib import Path
from datetime import date
from . import policy, schemas, source_evidence
from . import systemwide_runtime as r

ENROLLED_CAPTURE_PROFILE = None
ENROLLED_APPROVAL_AUTHORITY = None
REVISION_SQL = (
    "SELECT dataset_version, nav_last, source_content_hash FROM mf.dataset_summary WHERE singleton"
)
IDENTITY_SQL = "SELECT current_user, current_setting('transaction_read_only') AS read_only, current_setting('transaction_isolation') AS isolation"
ROUTES = ("/api/stats", "/api/fund-tags/v1", "/api/fund-tags/v1/funds")
TAG_CAP = 192 * 1024 * 1024


def store(root, name, raw, cap=TAG_CAP):
    r.require(type(raw) is bytes and 0 < len(raw) <= cap, "PRIVATE_BOUND")
    root = Path(root)
    r.require(root.is_dir() and not root.is_symlink(), "PRIVATE_DIRECTORY")
    fd = os.open(root / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as out:
        out.write(raw)
        out.flush()
        os.fsync(out.fileno())
    fd = os.open(root, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def attested(adapter, expected):
    r.require(
        type(expected) is dict and expected and adapter.attest() == expected, "TRANSPORT_AUTHORITY"
    )


def db_capture(db):
    with db.connection() as conn:
        try:
            conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
            identity = conn.read(IDENTITY_SQL, 2)
            r.require(
                identity
                == [
                    {
                        "current_user": "mfdata_verified_reader",
                        "read_only": "on",
                        "isolation": "repeatable read",
                    }
                ],
                "READER_IDENTITY",
            )
            state = conn.read(REVISION_SQL, 2)
            catalogue = conn.read(source_evidence.CATALOGUE_SQL, policy.MAX_FUNDS + 1)
            families = conn.read(source_evidence.FAMILY_SQL, policy.MAX_FUNDS + 1)
            r.require(len(state) == 1 and type(state[0]["dataset_version"]) is int, "DB_REVISION")
            # psycopg returns PostgreSQL DATE as a native date, not JSON text.
            nav_last = state[0]["nav_last"]
            if type(nav_last) is date:
                nav_last = nav_last.isoformat()
            elif nav_last is not None:
                try:
                    r.require(
                        type(nav_last) is str
                        and date.fromisoformat(nav_last).isoformat() == nav_last,
                        "DB_NAV_DATE",
                    )
                except (ValueError, TypeError):
                    raise ValueError("DB_NAV_DATE") from None
            state = [dict(state[0], nav_last=nav_last)]
            codes = [x["code"] for x in catalogue]
            r.require(
                0 < len(codes) <= policy.MAX_FUNDS
                and all(type(c) is int for c in codes)
                and len(set(codes)) == len(codes)
                and codes == [x["code"] for x in families],
                "CENSUS_KEYS",
            )
            rows = [{**c, **f} for c, f in zip(catalogue, families)]
            policy.validate(rows)
            return {"state": state[0], "catalogue": catalogue, "families": families, "rows": rows}
        finally:
            conn.rollback()


def api_read(api, path, params=None):
    r.require(path in ROUTES, "API_ROUTE")
    raw = api.get(path, params or {}, max_bytes=2_000_000, timeout=30)
    r.require(type(raw) is bytes and len(raw) <= 2_000_000, "API_BOUND")
    return r.decode(raw)


def capture(db, api, root):
    p = ENROLLED_CAPTURE_PROFILE
    r.require(type(p) is dict, "CAPTURE_UNARMED")
    attested(db, p["db_transport"])
    attested(api, p["api_transport"])
    started = time.monotonic()

    def remaining():
        r.require(time.monotonic() - started < 1800, "CAPTURE_DEADLINE")

    sequence = 0

    def get(path, params=None):
        nonlocal sequence
        remaining()
        r.require(path in ROUTES, "API_ROUTE")
        raw = api.get(path, params or {}, max_bytes=2_000_000, timeout=30)
        r.require(type(raw) is bytes and len(raw) <= 2_000_000, "API_BOUND")
        sequence += 1
        store(root, f"API_RESPONSE_{sequence:04d}.private.json", raw, 2_000_000)
        remaining()
        return r.decode(raw)

    before_db = db_capture(db)
    remaining()
    before, meta = get(ROUTES[0]), get(ROUTES[1])
    snapshot, expected = meta["snapshot_id"], meta["published_funds"]
    r.require(
        type(snapshot) is str
        and r.HEX.fullmatch(snapshot)
        and type(expected) is int
        and 0 < expected <= policy.MAX_FUNDS
        and meta["policy_version"] == policy.VERSION,
        "TAG_METADATA",
    )
    funds, codes, cursors, cursor = [], set(), set(), None
    total_bytes = 0
    for _ in range((expected + 49) // 50):
        page = get(ROUTES[2], dict(limit=50, **({"cursor": cursor} if cursor else {})))
        r.require(
            page["snapshot_id"] == snapshot
            and page["limit"] == 50
            and type(page["funds"]) is list
            and 0 < len(page["funds"]) <= 50,
            "TAG_PAGE",
        )
        total_bytes += len(r.canonical(page))
        r.require(total_bytes <= TAG_CAP, "CAPTURE_BOUND")
        for fund in page["funds"]:
            code = fund["code"]
            r.require(
                type(code) is int and code not in codes and fund["state"] == "found", "TAG_CODE"
            )
            assessments = fund["assessments"]
            r.require(
                len(assessments) == len(policy.DIMENSIONS)
                and {x["dimension"] for x in assessments} == set(policy.DIMENSIONS),
                "TAG_DIMENSIONS",
            )
            for value in assessments:
                record = schemas.TagAssessment.model_validate(value)
                r.require(
                    record.code == code
                    and record.snapshot_id == snapshot
                    and record.policy_version == meta["policy_version"],
                    "TAG_RECORD",
                )
            codes.add(code)
            funds.append(fund)
        cursor = page["next_cursor"]
        if len(funds) == expected:
            r.require(cursor is None, "TAG_TERMINAL_CURSOR")
            break
        r.require(
            type(cursor) is str
            and 0 < len(cursor) <= 4096
            and cursor not in cursors
            and len(funds) < expected,
            "TAG_CURSOR",
        )
        cursors.add(cursor)
    after, final = get(ROUTES[0]), get(ROUTES[1])
    after_db = db_capture(db)
    remaining()
    attested(db, p["db_transport"])
    attested(api, p["api_transport"])
    r.require(before_db == after_db, "DB_DRIFT")
    r.require(before == after and meta == final, "API_DRIFT")
    # Source-enrolled revision binding is mandatory, never caller self-hashes.
    r.require(
        before["dataset_version"] == before_db["state"]["dataset_version"]
        and before["source_content_hash"] == before_db["state"]["source_content_hash"],
        "CROSS_CHANNEL_REVISION",
    )
    r.require(
        len(funds) == expected and codes == {x["code"] for x in before_db["rows"]},
        "COMPLETE_TAG_SET",
    )
    prepared = policy.prepare(before_db["rows"])
    actual = sorted(
        [x for fund in funds for x in fund["assessments"]],
        key=lambda x: (x["code"], x["dimension"]),
    )
    expected_records = sorted(prepared["assessments"], key=lambda x: (x["code"], x["dimension"]))
    r.require(
        [{k: v for k, v in record.items() if k != "snapshot_id"} for record in actual]
        == [{k: v for k, v in record.items() if k != "snapshot_id"} for record in expected_records],
        "PUBLISHED_POLICY_EQUIVALENCE",
    )
    census_raw = r.canonical(before_db)
    tag_raw = r.canonical(
        {
            "dataset_version": before["dataset_version"],
            "snapshot_id": snapshot,
            "policy_version": policy.VERSION,
            "funds": funds,
        }
    )
    r.require(len(census_raw) <= 33554432 and len(tag_raw) <= TAG_CAP, "CAPTURE_BOUND")
    receipt = {
        "format": "mfdata-current-capture-v1",
        "dataset_version": before["dataset_version"],
        "source_content_hash": before["source_content_hash"],
        "snapshot_id": snapshot,
        "local_policy_snapshot_id": prepared["snapshot_id"],
        "policy_version": policy.VERSION,
        "canonical_codes": len(codes),
        "full_census_sha256": r.sha(census_raw),
        "family_projection_sha256": r.sha(r.canonical(before_db["families"])),
        "tag_capture_sha256": r.sha(tag_raw),
        "transport": {"db": p["db_transport"], "api": p["api_transport"]},
    }
    store(root, "CENSUS.private.json", census_raw, 33554432)
    store(root, "TAGS.private.json", tag_raw)
    store(root, "AUTHORITY.private.json", r.canonical(receipt), 32768)
    return receipt


def approve(raw, profile, now, selected, authority_adapter=None):
    from .approval_storage import selectors

    selected = selectors(**selected)
    from .approval_storage import ApprovalReader, ENROLLED_AUTHORITY_PROFILE, ADMIN

    authority = authority_adapter or ENROLLED_APPROVAL_AUTHORITY
    r.require(
        authority is not None
        and (
            authority is ENROLLED_APPROVAL_AUTHORITY
            or isinstance(authority, ApprovalReader)
            and authority.profile is ENROLLED_AUTHORITY_PROFILE
        ),
        "APPROVAL_UNARMED",
    )
    r.require(profile["approval_writer"] == ADMIN, "APPROVAL_WRITER")
    attested(authority, profile["approval_authority"])
    record_raw, proof = authority.read_immutable(profile["approval_locator"], max_bytes=32768)
    r.require(
        type(record_raw) is bytes and 0 < len(record_raw) <= 32768 and type(proof) is dict,
        "APPROVAL_BOUND",
    )
    r.require(
        all(proof.get(k) == v for k, v in selected.items())
        and proof.get("sha256") == r.sha(record_raw)
        and proof.get("bucket") == profile["approval_locator"]["bucket"]
        and proof.get("name") == profile["approval_locator"]["name"]
        and proof.get("temporaryHold") is True
        and proof.get("policy_receipt_sha256") == profile["authority_policy_receipt_sha256"],
        "APPROVAL_IMMUTABLE_PIN",
    )
    record = r.decode(record_raw)
    r.require(
        set(record)
        == {"format", "writer", "ready_sha256", "operation_id", "job", "window_start", "window_end"}
        and record["format"] == "mfdata-independent-ready-approval-v1",
        "APPROVAL_SHAPE",
    )
    r.require(
        record["writer"] == profile["approval_writer"]
        and record["writer"]
        not in {
            profile["operator_identity"],
            profile["pack_operator_identity"],
            profile["identity"],
        },
        "SELF_APPROVAL",
    )
    r.require(
        record["ready_sha256"] == r.sha(raw)
        and all(record[k] == profile[k] for k in ("operation_id", "job")),
        "APPROVAL_CONTEXT",
    )
    r.require(
        r.utc(record["window_start"]) <= now < r.utc(record["window_end"]), "APPROVAL_EXPIRED"
    )
    r.require(
        r.utc(proof["policy_valid_until"]) >= r.utc(record["window_end"]), "AUTHORITY_POLICY_WINDOW"
    )
    ready = r.validate_ready(raw, dict(profile, ready_sha256=record["ready_sha256"]), now)
    r.require(all(ready[k] == record[k] for k in ("window_start", "window_end")), "APPROVAL_WINDOW")
    return ready
