"""Pure exact-record reuse checks. Trusted capture composition remains external."""

import hashlib
import json
from datetime import date
from . import policy, schemas


def compare_record(
    raw, *, captured_sha256, snapshot_id, code, dimension, value, source_date, policy_version
):
    """Never rewrite accepted bytes. A match is not permission to publish."""
    if type(raw) is not bytes or len(raw) > 16384:
        raise ValueError("REUSE_RECORD_BOUND")
    if hashlib.sha256(raw).hexdigest() != captured_sha256:
        raise ValueError("REUSE_CAPTURE_DIFFERS")

    def unique(pairs):
        result = {}
        for key, item in pairs:
            if key in result:
                raise ValueError("REUSE_DUPLICATE_KEY")
            result[key] = item
        return result

    record = schemas.TagAssessment.model_validate(json.loads(raw, object_pairs_hook=unique))
    if type(code) is not int or type(value) is not str or type(source_date) is not str:
        raise ValueError("REUSE_PROPOSAL_INVALID")
    if date.fromisoformat(source_date).isoformat() != source_date:
        raise ValueError("REUSE_PROPOSAL_INVALID")
    match = (
        record.snapshot_id == snapshot_id
        and record.policy_version == policy_version == policy.VERSION
        and record.code == code
        and record.dimension == dimension
        and record.value == value
        and record.as_of == source_date
        and record.state == "supported"
    )
    return {
        "status": "reused" if match else "held-difference",
        "accepted_raw": raw,
        "accepted_sha256": captured_sha256,
        "accepted_records_modified": False,
        "publication_permitted": False,
    }


CURRENT_CENSUS_SHA256 = "6eeb5eb3119c7863f255fe6439c18f9fa1a595f52c3f9e215c97fa52c30fdff7"


def bind_census(census, *, catalogue_census_hash, family_projection_hash, captured_raw=None):
    """Check exact projections against externally trusted current receipt hashes."""
    if (
        type(captured_raw) is not bytes
        or hashlib.sha256(captured_raw).hexdigest() != CURRENT_CENSUS_SHA256
    ):
        raise ValueError("FULL_CENSUS_AUTHORITY_UNAVAILABLE")
    captured = json.loads(captured_raw)
    if (
        captured.get("dataset_version") != 174
        or captured.get("rows") != census
        or len(census) != 14611
        or len({r["code"] for r in census}) != 14611
    ):
        raise ValueError("FULL_CENSUS_DIFFERS")
    result = policy.prepare(census)
    if (
        result["catalogue_census_hash"] != catalogue_census_hash
        or result["family_projection_hash"] != family_projection_hash
    ):
        raise ValueError("CURRENT_FAMILY_RECEIPT_DIFFERS")
    return result
