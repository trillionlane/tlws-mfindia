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


CURRENT_TAG_CAPTURE_SHA256 = "87d886d0ff976f7a0a93ecf590e58d7c124f200c76aa4df972d416682b5fef44"
CURRENT_TAG_SNAPSHOT = "a4c5c41ff87290eba7c6d5cba68e8646d727a368e815d8bca08cf1a6bc5d13d9"
CAPTURE_FUNDS = 14611


def reuse_from_capture(raw, proposals):
    """Derive record bytes only after full independently enrolled envelope proof."""
    from collections import Counter

    if (
        type(raw) is not bytes
        or len(raw) > 268435456
        or hashlib.sha256(raw).hexdigest() != CURRENT_TAG_CAPTURE_SHA256
    ):
        raise ValueError("TAG_CAPTURE_AUTHORITY_UNAVAILABLE")

    def unique(pairs):
        out = {}
        for k, v in pairs:
            if k in out:
                raise ValueError("TAG_CAPTURE_DUPLICATE_KEY")
            out[k] = v
        return out

    capture = json.loads(raw, object_pairs_hook=unique)
    if (
        capture.get("dataset_version") != 174
        or capture.get("policy_version") != policy.VERSION
        or capture.get("snapshot_id") != CURRENT_TAG_SNAPSHOT
        or len(capture.get("funds", [])) != CAPTURE_FUNDS
    ):
        raise ValueError("TAG_CAPTURE_METADATA_DIFFERS")
    index, codes, states = {}, set(), Counter()
    for fund in capture["funds"]:
        parsed = schemas.TaggedFund.model_validate(fund)
        if parsed.state != "found" or parsed.code in codes:
            raise ValueError("TAG_CAPTURE_CODE_DIFFERS")
        codes.add(parsed.code)
        dimensions = [a["dimension"] for a in fund["assessments"]]
        if len(dimensions) != len(policy.DIMENSIONS) or set(dimensions) != set(policy.DIMENSIONS):
            raise ValueError("TAG_CAPTURE_DIMENSIONS_DIFFERS")
        for record in fund["assessments"]:
            if (
                record["code"] != parsed.code
                or record["snapshot_id"] != CURRENT_TAG_SNAPSHOT
                or record["policy_version"] != policy.VERSION
            ):
                raise ValueError("TAG_CAPTURE_RECORD_DIFFERS")
            states[record["state"]] += 1
            index[parsed.code, record["dimension"]] = policy.canonical(record)
    if dict(states) != capture.get("assessment_counts"):
        raise ValueError("TAG_CAPTURE_COUNTS_DIFFERS")
    output = []
    seen = set()
    for proposal in proposals:
        if set(proposal) != {"code", "dimension", "value", "source_date"}:
            raise ValueError("REUSE_PROPOSAL_INVALID")
        key = proposal["code"], proposal["dimension"]
        if type(proposal["code"]) is not int or key in seen:
            raise ValueError("REUSE_PROPOSAL_INVALID")
        seen.add(key)
        record = index.get(key)
        if record is None:
            output.append({"status": "held-missing-record", "code": key[0], "dimension": key[1]})
            continue
        result = compare_record(
            record,
            captured_sha256=hashlib.sha256(record).hexdigest(),
            snapshot_id=CURRENT_TAG_SNAPSHOT,
            policy_version=policy.VERSION,
            **proposal,
        )
        result.update(code=key[0], dimension=key[1], full_capture_sha256=CURRENT_TAG_CAPTURE_SHA256)
        output.append(result)
    return output


def compact_reuse_index(raw):
    """Offline full-envelope validation; compact private supported records only."""
    reuse_from_capture(raw, [])
    capture = json.loads(raw)
    funds = []
    for fund in capture["funds"]:
        tags = [
            {
                key: record[key]
                for key in (
                    "dimension",
                    "value",
                    "tag_id",
                    "as_of",
                    "family_id",
                    "mapping_state",
                    "evidence_hash",
                    "basis",
                    "in_scope",
                )
            }
            for record in fund["assessments"]
            if record["state"] == "supported"
        ]
        if tags:
            funds.append({"code": fund["code"], "tags": sorted(tags, key=lambda r: r["dimension"])})
    return {
        "format": "mfdata-t8-private-semantic-index-v1",
        "dataset_version": 174,
        "capture_sha256": CURRENT_TAG_CAPTURE_SHA256,
        "snapshot_id": CURRENT_TAG_SNAPSHOT,
        "policy_version": policy.VERSION,
        "funds": sorted(funds, key=lambda r: r["code"]),
        "publication_permitted": False,
    }
