"""One-use source-pinned lifecycle evidence; no staging, paid call or publication."""

from datetime import date, datetime
import hashlib
import os
from pathlib import Path
import stat
import sys
from . import policy, schemas, run_authority as a, systemwide_runtime as r

MODES = frozenset({"exact176", "nav-equivalence"})
STATUS_SQL = (
    "SELECT amfi_scheme_code AS code,is_active,is_defunct FROM mf.funds "
    "ORDER BY amfi_scheme_code LIMIT 50001"
)
TAG_ROWS = 292220
TAG_FETCH = 2048
TAG_DOCUMENT_CAP = 1024
TAG_ROW_CAP = 1024
TAG_BATCH_CAP = 4194304
TAG_CAP = 192 * 1024 * 1024
# No WHERE: oversized keys/documents remain visible and force a stop, including the sentinel.
TAG_SQL = (
    "SELECT code,CASE WHEN octet_length(dimension)<=64 THEN dimension ELSE NULL END AS dimension,"
    "octet_length(document::text) AS document_bytes,"
    "CASE WHEN octet_length(document::text)<=1024 THEN document ELSE NULL END AS document "
    'FROM mf_tagging.current ORDER BY code,mf_tagging.current.dimension COLLATE "C" LIMIT 292221'
)
V5_ROOT = Path("/Users/deviojha/projects/codex/artifacts/mfdata-t8-current-capture-20261231-v5")
PINS = {
    "AUTHORITY.private.json": (
        "094b20d82c4ef13ea0a91e839fae82ffa79771326df27ed1e9ed92a8c265eae7",
        32768,
    ),
    "CENSUS.private.json": (
        "750ebc916e0567e8c0410ba2e192e3875a7071a788bb8ef8796d4c1dfda51142",
        33554432,
    ),
    "observations/API_RESPONSE_0001.private.json": (
        "ba29318e853778037d2ff5c1bb4ac1b8cdd8611dff506ff15a90fd79e96f59e5",
        2000000,
    ),
    "observations/API_RESPONSE_0002.private.json": (
        "6c583f3e1f143b52dce071d95d1d1eb0c5c634bfb25d4f4b579ea990467a1806",
        2000000,
    ),
}
TAGS_SHA = "84774fe6ff4f76f250dda3483f4da948f4fec6465a60583ff110e14ddea5838b"
TAG_DIGEST = "2ce12992ac412219e2030ecc495b2813f217ee3afe260a6f80943e8a0d98bec2"
TAG_BYTES = 165447142
NAV_STATS = frozenset(
    {"dataset_version", "dataset_refreshed_at", "nav_first", "nav_last", "nav_rows"}
)


def same(left, right):
    return r.canonical(left) == r.canonical(right)


def baseline():
    """Only production composition: fixed private bytes, never caller hashes or ports."""
    root = V5_ROOT.lstat()
    r.require(
        stat.S_ISDIR(root.st_mode)
        and not V5_ROOT.is_symlink()
        and root.st_uid == os.getuid()
        and stat.S_IMODE(root.st_mode) == 0o700
        and V5_ROOT.resolve() == V5_ROOT,
        "STATUS_BASELINE_ROOT",
    )
    values = {}
    for name, (digest, cap) in PINS.items():
        path = V5_ROOT / name
        info = path.lstat()
        r.require(
            stat.S_ISREG(info.st_mode)
            and not path.is_symlink()
            and info.st_uid == os.getuid()
            and stat.S_IMODE(info.st_mode) == 0o600
            and path.parent.resolve() == path.parent,
            "STATUS_BASELINE_FILE",
        )
        with path.open("rb") as source:
            raw = source.read(cap + 1)
        r.require(0 < len(raw) <= cap and r.sha(raw) == digest, "STATUS_BASELINE_BYTES")
        values[name] = r.decode(raw)
    authority, census = values["AUTHORITY.private.json"], values["CENSUS.private.json"]
    r.require(
        authority["dataset_version"] == 176
        and authority["full_census_sha256"] == PINS["CENSUS.private.json"][0]
        and authority["tag_capture_sha256"] == TAGS_SHA
        and authority["family_projection_sha256"] == r.sha(r.canonical(census["families"])),
        "STATUS_BASELINE_AUTHORITY",
    )
    policy.validate(census["rows"])
    return {
        "authority_sha256": PINS["AUTHORITY.private.json"][0],
        "census": census,
        "stats": values["observations/API_RESPONSE_0001.private.json"],
        "metadata": values["observations/API_RESPONSE_0002.private.json"],
        "serving": authority["capture_execution"]["serving"],
        "tag_rows": TAG_ROWS,
        "tag_digest": TAG_DIGEST,
        "tag_bytes": TAG_BYTES,
        "tags_sha256": TAGS_SHA,
    }


def revision(rows):
    r.require(
        type(rows) is list
        and len(rows) == 1
        and type(rows[0]) is dict
        and set(rows[0]) == {"dataset_version", "nav_last", "source_content_hash"},
        "STATUS_REVISION",
    )
    value = dict(rows[0])
    r.require(
        type(value["dataset_version"]) is int
        and value["dataset_version"] > 0
        and type(value["source_content_hash"]) is str
        and r.HEX.fullmatch(value["source_content_hash"]),
        "STATUS_REVISION",
    )
    nav = value["nav_last"]
    if type(nav) is date:
        nav = nav.isoformat()
    elif nav is not None:
        r.require(
            type(nav) is str and date.fromisoformat(nav).isoformat() == nav, "STATUS_NAV_DATE"
        )
    value["nav_last"] = nav
    return value


def flags(rows, codes):
    r.require(
        type(rows) is list and len(rows) == len(codes) and 0 < len(rows) <= policy.MAX_FUNDS,
        "STATUS_COMPLETE_SET",
    )
    for code, row in zip(codes, rows):
        r.require(
            type(row) is dict
            and set(row) == {"code", "is_active", "is_defunct"}
            and type(row["code"]) is int
            and row["code"] == code
            and type(row["is_active"]) is bool
            and type(row["is_defunct"]) is bool,
            "STATUS_ROW",
        )
    return rows


def tag_digest(rows, expected, codes, remaining):
    digest, size, count = hashlib.sha256(), 0, 0
    previous, seen_codes, dimensions = None, [], set()
    for row in rows:
        remaining()
        r.require(
            type(row) is dict and set(row) == {"code", "dimension", "document"}, "STATUS_TAG_ROW"
        )
        code, dimension, document = row["code"], row["dimension"], row["document"]
        r.require(
            type(code) is int
            and code > 0
            and type(dimension) is str
            and dimension in policy.DIMENSIONS
            and type(document) is dict,
            "STATUS_TAG_ROW",
        )
        rank = code, dimension
        r.require(previous is None or previous < rank, "STATUS_TAG_ORDER")
        if previous is None or code != previous[0]:
            if previous is not None:
                r.require(dimensions == set(policy.DIMENSIONS), "STATUS_TAG_DIMENSIONS")
            seen_codes.append(code)
            dimensions = set()
        dimensions.add(dimension)
        r.require(
            type(document.get("code")) is int
            and document["code"] == code
            and document.get("dimension") == dimension
            and document.get("snapshot_id") == expected["metadata"]["snapshot_id"]
            and document.get("policy_version") == expected["metadata"]["policy_version"],
            "STATUS_TAG_CONTEXT",
        )
        schemas.TagAssessment.model_validate(document)
        raw = r.canonical(row) + b"\n"
        size, count = size + len(raw), count + 1
        r.require(
            len(raw) <= TAG_ROW_CAP and size <= TAG_CAP and count <= expected["tag_rows"],
            "STATUS_TAG_BOUND",
        )
        digest.update(raw)
        previous = rank
    r.require(
        seen_codes == codes
        and dimensions == set(policy.DIMENSIONS)
        and count == expected["tag_rows"]
        and size == expected["tag_bytes"]
        and digest.hexdigest() == expected["tag_digest"],
        "STATUS_TAG_CONTINUITY",
    )
    return {"rows": count, "canonical_bytes": size, "sha256": digest.hexdigest()}


def validate_stats(value):
    r.require(
        type(value) is dict
        and NAV_STATS <= set(value)
        and type(value["dataset_version"]) is int
        and value["dataset_version"] > 0
        and type(value["nav_rows"]) is int
        and value["nav_rows"] >= 0,
        "STATUS_NAV_METADATA",
    )
    try:
        for key in ("nav_first", "nav_last"):
            item = value[key]
            r.require(
                item is None
                or (type(item) is str and date.fromisoformat(item).isoformat() == item),
                "STATUS_NAV_METADATA",
            )
        refreshed = value["dataset_refreshed_at"]
        r.require(
            refreshed is None
            or (type(refreshed) is str and len(refreshed) <= 128 and "T" in refreshed),
            "STATUS_NAV_METADATA",
        )
        if refreshed is not None:
            datetime.fromisoformat(refreshed.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        raise ValueError("STATUS_NAV_METADATA") from None


def api_pair(api):
    return a.api_read(api, a.ROUTES[0]), a.api_read(api, a.ROUTES[1])


def capture(db, api, expected, mode, profile, *, started, monotonic, context):
    """Pure injected capture protocol. Live entry supplies only baseline() and fixed adapters."""
    r.require(mode in MODES, "STATUS_MODE")

    def mark(stage):
        context["stage"] = stage
        r.require(monotonic() - started < 1800, "STATUS_WALL")

    codes = [x["code"] for x in expected["census"]["catalogue"]]
    r.require(
        codes == sorted(set(codes))
        and 0 < len(codes) <= policy.MAX_FUNDS
        and all(type(code) is int and 0 < code < 2**31 for code in codes)
        and type(expected["metadata"]["published_funds"]) is int
        and expected["metadata"]["published_funds"] == len(codes)
        and expected["tag_rows"] == len(codes) * len(policy.DIMENSIONS),
        "STATUS_BASELINE_CODES",
    )
    mark("status-attest")
    a.attested(db, profile["db_transport"])
    a.attested(api, profile["api_transport"])
    mark("status-api-before")
    before, metadata = api_pair(api)
    validate_stats(before)
    r.require(same(metadata, expected["metadata"]), "STATUS_TAG_METADATA")
    if mode == "exact176":
        r.require(same(before, expected["stats"]), "STATUS_EXACT_REVISION")
    else:
        r.require(
            set(before) == set(expected["stats"])
            and same(
                {k: v for k, v in before.items() if k not in NAV_STATS},
                {k: v for k, v in expected["stats"].items() if k not in NAV_STATS},
            ),
            "STATUS_NON_NAV_API_DRIFT",
        )
    mark("status-db-open")
    proof = None
    with db.connection() as conn:
        try:
            conn.execute("BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY")
            mark("status-identity")
            r.require(
                same(
                    conn.read(a.IDENTITY_SQL, 2),
                    [
                        {
                            "current_user": "mfdata_verified_reader",
                            "read_only": "on",
                            "isolation": "repeatable read",
                        }
                    ],
                ),
                "STATUS_IDENTITY",
            )
            mark("status-revision")
            actual = revision(conn.read(a.REVISION_SQL, 2))
            old = revision([expected["census"]["state"]])
            r.require(
                type(before["dataset_version"]) is int
                and actual["dataset_version"] == before["dataset_version"]
                and actual["source_content_hash"]
                == old["source_content_hash"]
                == before["source_content_hash"]
                and actual["nav_last"] == before["nav_last"],
                "STATUS_CROSS_REVISION",
            )
            if mode == "exact176":
                r.require(same(actual, old), "STATUS_EXACT_REVISION")
            else:
                r.require(
                    actual["dataset_version"] > old["dataset_version"], "STATUS_NEWER_REQUIRED"
                )
                mark("status-catalogue")
                r.require(
                    same(
                        conn.read(a.source_evidence.CATALOGUE_SQL, policy.MAX_FUNDS + 1),
                        expected["census"]["catalogue"],
                    ),
                    "STATUS_CATALOGUE_DRIFT",
                )
                mark("status-family")
                r.require(
                    same(
                        conn.read(a.source_evidence.FAMILY_SQL, policy.MAX_FUNDS + 1),
                        expected["census"]["families"],
                    ),
                    "STATUS_FAMILY_DRIFT",
                )
            mark("status-flags")
            projection = flags(conn.read(STATUS_SQL, policy.MAX_FUNDS + 1), codes)
            if mode == "nav-equivalence":
                mark("status-tag-projection")
                with conn.tag_projection() as rows:
                    proof = tag_digest(rows, expected, codes, lambda: mark("status-tag-projection"))
        finally:
            if sys.exc_info()[0] is None:
                mark("status-rollback")
            conn.rollback()
    mark("status-api-after")
    after, final = api_pair(api)
    r.require(same(before, after) and same(metadata, final), "STATUS_API_DRIFT")
    a.attested(db, profile["db_transport"])
    a.attested(api, profile["api_transport"])
    mark("status-complete")
    raw = r.canonical(
        {
            "format": "mfdata-t8-status-projection-v1",
            "dataset_version": actual["dataset_version"],
            "rows": projection,
        }
    )
    counts = {
        "canonical_codes": len(projection),
        "nondefunct": sum(not x["is_defunct"] for x in projection),
        "active_nondefunct": sum(x["is_active"] and not x["is_defunct"] for x in projection),
        "defunct": sum(x["is_defunct"] for x in projection),
        "inactive_nondefunct": sum(not x["is_active"] and not x["is_defunct"] for x in projection),
    }
    return raw, {
        "format": "mfdata-t8-status-authority-v1",
        "mode": mode,
        "baseline_authority_sha256": expected["authority_sha256"],
        "baseline_revision": old,
        "actual_revision": actual,
        "counts": counts,
        "status_sha256": r.sha(raw),
        "status_bytes": len(raw),
        "tag_projection_proof": proof,
        "tag_proof_kind": "SAME_TRANSACTION_FULL_DOCUMENT_DIGEST"
        if proof
        else "V5_CAPTURE_SAME_REVISION_METADATA_ONLY_NO_TAG_REREAD",
        "v5_tags_sha256": expected["tags_sha256"],
        "api_stats_sha256": r.sha(r.canonical(after)),
        "tag_metadata_sha256": r.sha(r.canonical(final)),
        "baseline_nav_metadata": {k: expected["stats"][k] for k in sorted(NAV_STATS)},
        "actual_nav_metadata": {k: after[k] for k in sorted(NAV_STATS)},
        "selection": "Nondefunct across ALL plans; is_active and in_scope are not selection predicates",
        "old_status_equality_claimed": False,
        "pack_enrollment_authorized": False,
        "paid_execution_authorized": False,
        "publication_permitted": False,
    }


STOP_CODES = frozenset(
    [
        "STATUS_API_DRIFT",
        "STATUS_NAV_METADATA",
        "STATUS_SERVING_DRIFT",
        "STATUS_FINAL_CONTROL_DRIFT",
        "STATUS_FINAL_SOURCE_OR_WINDOW",
        "STATUS_BASELINE_AUTHORITY",
        "STATUS_BASELINE_BYTES",
        "STATUS_BASELINE_CODES",
        "STATUS_BASELINE_FILE",
        "STATUS_BASELINE_ROOT",
        "STATUS_CATALOGUE_DRIFT",
        "STATUS_COMPLETE_SET",
        "STATUS_CROSS_REVISION",
        "STATUS_EXACT_REVISION",
        "STATUS_FAMILY_DRIFT",
        "STATUS_IDENTITY",
        "STATUS_MODE",
        "STATUS_NAV_DATE",
        "STATUS_NEWER_REQUIRED",
        "STATUS_NON_NAV_API_DRIFT",
        "STATUS_REVISION",
        "STATUS_ROW",
        "STATUS_TAG_BATCH",
        "STATUS_TAG_BOUND",
        "STATUS_TAG_CONTEXT",
        "STATUS_TAG_CONTINUITY",
        "STATUS_TAG_DIMENSIONS",
        "STATUS_TAG_METADATA",
        "STATUS_TAG_ORDER",
        "STATUS_TAG_ROW",
        "STATUS_WALL",
    ]
)
STAGES = frozenset(
    [
        "baseline",
        "final-controls",
        "final-source",
        "intent",
        "local-db-construction",
        "owned-bridge",
        "private-status-receipt",
        "source",
        "status-api-after",
        "status-api-before",
        "status-attest",
        "status-catalogue",
        "status-complete",
        "status-db-open",
        "status-family",
        "status-flags",
        "status-identity",
        "status-revision",
        "status-rollback",
        "status-tag-projection",
    ]
)
