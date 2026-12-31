"""Closed offline capture/pack entrypoint; real capture transport is not enrolled."""

import argparse
import base64
from pathlib import Path
from mfdataindia.tagging import run_authority as a
from mfdataindia.tagging import systemwide_runtime as r

ENROLLED_PREPARATION = None
ENROLLED_CAPTURE_ADAPTERS = None


def compact(tags_raw):
    tags = r.decode(tags_raw)
    funds = []
    for fund in tags["funds"]:
        selected = [
            {
                k: x[k]
                for k in (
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
            for x in fund["assessments"]
            if x["state"] == "supported"
        ]
        if selected:
            funds.append(
                {"code": fund["code"], "tags": sorted(selected, key=lambda x: x["dimension"])}
            )
    return r.canonical(
        {
            "format": "mfdata-t8-private-semantic-index-v1",
            "dataset_version": tags["dataset_version"],
            "capture_sha256": r.sha(tags_raw),
            "snapshot_id": tags["snapshot_id"],
            "policy_version": tags["policy_version"],
            "funds": sorted(funds, key=lambda x: x["code"]),
            "publication_permitted": False,
        }
    )


JOIN_FORMAT = "mfdata-status-joined-capture-v1"
JOIN_SELECTION = "Nondefunct across ALL plans; is_active and in_scope are not selection predicates"


def join_authority(census_raw, tags_raw, baseline_raw, status_authority_raw, status_raw):
    """Only source-enrolled independent pins may join retained bytes to newer status."""
    from mfdataindia.tagging import current_status as status, policy

    p = ENROLLED_PREPARATION
    pins = p.get("status_join") if type(p) is dict else None
    r.require(
        type(pins) is dict
        and set(pins)
        == {
            "baseline_authority_sha256",
            "status_authority_sha256",
            "status_projection_sha256",
            "baseline_dataset_version",
            "dataset_version",
        },
        "JOIN_UNARMED",
    )
    for key, raw, cap in (
        ("baseline_authority_sha256", baseline_raw, 32768),
        ("status_authority_sha256", status_authority_raw, 32768),
        ("status_projection_sha256", status_raw, 8388608),
    ):
        r.require(
            type(pins[key]) is str
            and r.HEX.fullmatch(pins[key])
            and type(raw) is bytes
            and 0 < len(raw) <= cap
            and r.sha(raw) == pins[key],
            "JOIN_AUTHORITY",
        )
    r.require(
        all(type(pins[k]) is int for k in ("baseline_dataset_version", "dataset_version"))
        and 0 < pins["baseline_dataset_version"] < pins["dataset_version"]
        and type(census_raw) is bytes
        and 0 < len(census_raw) <= 33554432
        and type(tags_raw) is bytes
        and 0 < len(tags_raw) <= a.TAG_CAP,
        "JOIN_BOUND",
    )
    base, current, projection = map(r.decode, (baseline_raw, status_authority_raw, status_raw))
    census, tags = r.decode(census_raw), r.decode(tags_raw)
    policy.validate(census["rows"])
    codes = [row["code"] for row in census["rows"]]
    r.require(codes == sorted(set(codes)), "JOIN_CENSUS")
    r.require(
        base["format"] == "mfdata-current-capture-v1"
        and base["dataset_version"] == pins["baseline_dataset_version"]
        and type(base["dataset_version"]) is int
        and base["dataset_version"] == census["state"]["dataset_version"] == tags["dataset_version"]
        and type(tags["dataset_version"]) is int
        and set(tags) == {"dataset_version", "snapshot_id", "policy_version", "funds"}
        and type(census["state"]["dataset_version"]) is int
        and base["source_content_hash"] == census["state"]["source_content_hash"]
        and base["full_census_sha256"] == r.sha(census_raw)
        and base["tag_capture_sha256"] == r.sha(tags_raw)
        and base["family_projection_sha256"] == r.sha(r.canonical(census["families"]))
        and base["canonical_codes"] == len(codes)
        and type(base["canonical_codes"]) is int
        and base["snapshot_id"] == tags["snapshot_id"]
        and base["policy_version"] == tags["policy_version"] == policy.VERSION,
        "JOIN_BASELINE",
    )
    before = status.revision([current["baseline_revision"]])
    actual = status.revision([current["actual_revision"]])
    r.require(
        current["format"] == "mfdata-t8-status-authority-v1"
        and current["mode"] == "nav-equivalence"
        and current["read_only"] is True
        and current["baseline_authority_sha256"] == r.sha(baseline_raw)
        and before == census["state"]
        and actual["dataset_version"] == pins["dataset_version"]
        and actual["source_content_hash"] == before["source_content_hash"]
        and current["v5_tags_sha256"] == r.sha(tags_raw)
        and current["status_sha256"] == r.sha(status_raw)
        and current["status_bytes"] == len(status_raw)
        and type(current["status_bytes"]) is int
        and current["tag_proof_kind"] == "SAME_TRANSACTION_FULL_DOCUMENT_DIGEST"
        and current["selection"] == JOIN_SELECTION
        and all(
            current[k] is False
            for k in (
                "old_status_equality_claimed",
                "pack_enrollment_authorized",
                "paid_execution_authorized",
                "publication_permitted",
            )
        )
        and set(projection) == {"format", "dataset_version", "rows"}
        and projection["format"] == "mfdata-t8-status-projection-v1"
        and type(projection["dataset_version"]) is int
        and projection["dataset_version"] == actual["dataset_version"],
        "JOIN_STATUS",
    )
    for name, revision in (("baseline_nav_metadata", before), ("actual_nav_metadata", actual)):
        status.validate_stats(current[name])
        r.require(
            current[name]["dataset_version"] == revision["dataset_version"]
            and current[name]["nav_last"] == revision["nav_last"],
            "JOIN_NAV",
        )
    flags = status.flags(projection["rows"], codes)
    counts = {
        "canonical_codes": len(flags),
        "nondefunct": sum(not row["is_defunct"] for row in flags),
        "active_nondefunct": sum(row["is_active"] and not row["is_defunct"] for row in flags),
        "inactive_nondefunct": sum(not row["is_active"] and not row["is_defunct"] for row in flags),
        "defunct": sum(row["is_defunct"] for row in flags),
    }
    r.require(
        type(current["counts"]) is dict
        and set(current["counts"]) == set(counts)
        and all(type(x) is int for x in current["counts"].values())
        and current["counts"] == counts,
        "JOIN_COUNTS",
    )
    proof = current["tag_projection_proof"]
    r.require(
        type(proof) is dict
        and set(proof) == {"rows", "canonical_bytes", "sha256"}
        and type(proof["rows"]) is int
        and proof["rows"] == len(codes) * len(policy.DIMENSIONS)
        and type(proof["canonical_bytes"]) is int
        and 0 < proof["canonical_bytes"] <= status.TAG_CAP
        and type(proof["sha256"]) is str
        and r.HEX.fullmatch(proof["sha256"])
        and type(tags["funds"]) is list
        and [fund["code"] for fund in tags["funds"]] == codes
        and all(type(fund["code"]) is int and fund["state"] == "found" for fund in tags["funds"]),
        "JOIN_TAG_PROOF",
    )

    def documents():
        for fund in tags["funds"]:
            r.require(type(fund["assessments"]) is list, "JOIN_TAG_PROOF")
            for document in sorted(fund["assessments"], key=lambda item: item["dimension"]):
                yield {
                    "code": fund["code"],
                    "dimension": document["dimension"],
                    "document": document,
                }

    status.tag_digest(
        documents(),
        {
            "metadata": {
                "snapshot_id": base["snapshot_id"],
                "policy_version": base["policy_version"],
            },
            "tag_rows": proof["rows"],
            "tag_bytes": proof["canonical_bytes"],
            "tag_digest": proof["sha256"],
        },
        codes,
        lambda: None,
    )
    fields = (
        "dataset_version",
        "full_census_sha256",
        "family_projection_sha256",
        "tag_capture_sha256",
        "snapshot_id",
        "policy_version",
        "canonical_codes",
    )
    composite = {key: base[key] for key in fields}
    composite.update(
        format=JOIN_FORMAT,
        dataset_version=actual["dataset_version"],
        baseline_capture={key: base[key] for key in fields}
        | {"authority_sha256": r.sha(baseline_raw)},
        status_authority={
            "sha256": r.sha(status_authority_raw),
            "projection_sha256": r.sha(status_raw),
            **{
                key: current[key]
                for key in (
                    "mode",
                    "baseline_revision",
                    "actual_revision",
                    "tag_proof_kind",
                    "tag_projection_proof",
                    "baseline_nav_metadata",
                    "actual_nav_metadata",
                )
            },
        },
        selection=JOIN_SELECTION,
        counts=counts,
        pack_enrollment_authorized=False,
        paid_execution_authorized=False,
        publication_permitted=False,
    )
    index = r.decode(compact(tags_raw))
    index["dataset_version"] = actual["dataset_version"]
    return r.canonical(composite), r.canonical(index), flags


def prepare(
    census_raw,
    tags_raw,
    receipt_raw,
    roster_raw,
    pages,
    eligible,
    witnesses,
    ready,
    root,
    *,
    baseline_receipt_raw=None,
    status_authority_raw=None,
    status_raw=None,
):
    p = ENROLLED_PREPARATION
    r.require(
        type(p) is dict and r.sha(receipt_raw) == p["authority_receipt_sha256"], "CAPTURE_AUTHORITY"
    )
    receipt, census = r.decode(receipt_raw), r.decode(census_raw)
    r.require(
        receipt["full_census_sha256"] == r.sha(census_raw)
        and receipt["tag_capture_sha256"] == r.sha(tags_raw)
        and receipt["family_projection_sha256"] == r.sha(r.canonical(census["families"])),
        "CAPTURE_BYTES",
    )
    r.require(
        r.sha(r.canonical(eligible)) == p["eligible_manifest_sha256"]
        and r.sha(r.canonical(witnesses)) == p["witness_manifest_sha256"],
        "QUEUE_AUTHORITY",
    )
    joined_flags = None
    if p.get("status_join") is not None:
        expected, index_raw, joined_flags = join_authority(
            census_raw, tags_raw, baseline_receipt_raw, status_authority_raw, status_raw
        )
        r.require(receipt_raw == expected, "JOIN_RECEIPT")
    else:
        r.require(
            receipt.get("format") != JOIN_FORMAT
            and baseline_receipt_raw is status_authority_raw is status_raw is None,
            "JOIN_MODE",
        )
        index_raw = compact(tags_raw)
    roster = r.decode(roster_raw)
    from mfdataindia.tagging import policy

    prepared = policy.prepare(census["rows"])
    mapping = {
        x["code"]: x for x in prepared["assessments"] if x["dimension"] == policy.DIMENSIONS[0]
    }
    expected_codes = {x["code"] for x in census["rows"]}
    exclusions = roster["excluded_canonical_codes"]
    if joined_flags is not None:
        r.require(
            exclusions == [row["code"] for row in joined_flags if row["is_defunct"]]
            and {row["code"] for row in roster["rows"]}
            == {row["code"] for row in joined_flags if not row["is_defunct"]},
            "JOIN_SELECTION",
        )
    r.require(exclusions == p["excluded_canonical_codes"], "EXCLUSION_AUTHORITY")
    r.require({x["code"] for x in roster["rows"]} | set(exclusions) == expected_codes, "ROSTER_SET")
    originals = {x["code"]: x for x in census["rows"]}
    for row in roster["rows"]:
        original, m = originals[row["code"]], mapping[row["code"]]
        r.require(
            row["plan_type"] == original["plan_type"]
            and row["family_id"] == m["family_id"]
            and row["mapping_state"] == m["mapping_state"],
            "ROSTER_FAMILY",
        )
    capture = ready["capture"]
    for key in (
        "dataset_version",
        "full_census_sha256",
        "family_projection_sha256",
        "tag_capture_sha256",
        "snapshot_id",
        "policy_version",
        "canonical_codes",
    ):
        r.require(capture[key] == receipt[key], "READY_CAPTURE")
    r.require(
        capture["authority_receipt_sha256"] == r.sha(receipt_raw)
        and capture["roster_sha256"] == r.sha(roster_raw)
        and capture["reuse_index_sha256"] == r.sha(index_raw),
        "PROJECTION_PIN",
    )
    pack = {
        "capture": capture,
        "roster_raw_b64": base64.b64encode(roster_raw).decode(),
        "reuse_index_raw_b64": base64.b64encode(index_raw).decode(),
        "pages": pages,
        "eligible_page_keys": eligible,
        "source_witness_receipts": witnesses,
    }
    raw = r.canonical(pack)
    r.require(
        0 < len(raw) <= r.MAX_PACK
        and ready["input_pack"]["size"] in (None, len(raw))
        and ready["input_pack"]["sha256"] in (None, r.sha(raw)),
        "PACK_PIN",
    )
    r.validate_pack(pack, ready)
    a.store(root, "RUN_INPUTS.private.json", raw, r.MAX_PACK)
    a.store(
        root,
        "PACK_RECEIPT.json",
        r.canonical(
            {
                "sha256": r.sha(raw),
                "size": len(raw),
                "eligible_pages": len(eligible),
                "roster_codes": capture["roster_codes"],
                "field_slots": capture["field_slots"],
                "publication_permitted": False,
            }
        ),
        32768,
    )
    return raw


def _main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["capture", "pack"])
    parser.add_argument("--inputs", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.action == "pack":
        if ENROLLED_PREPARATION is None:
            print("STOP_PREPARATION_UNARMED")
            return 1
        r.require(args.inputs is not None, "INPUT_DIRECTORY")

        def read(name, cap):
            path = args.inputs / name
            r.require(path.is_file() and not path.is_symlink(), "INPUT_FILE")
            with path.open("rb") as source:
                raw = source.read(cap + 1)
            r.require(0 < len(raw) <= cap, "INPUT_BOUND")
            return raw

        census = read("CENSUS.private.json", 33554432)
        tags = read("TAGS.private.json", a.TAG_CAP)
        receipt = read("AUTHORITY.private.json", 32768)
        roster = read("ROSTER.private.json", 33554432)
        queue = r.decode(read("QUEUE.private.json", r.MAX_PACK))
        draft = r.decode(read("READY_DRAFT.private.json", 32768))
        joined = {}
        if ENROLLED_PREPARATION.get("status_join") is not None:
            joined = {
                "baseline_receipt_raw": read("BASELINE_AUTHORITY.private.json", 32768),
                "status_authority_raw": read("STATUS_AUTHORITY.private.json", 32768),
                "status_raw": read("STATUS.private.json", 8388608),
            }
        prepare(
            census,
            tags,
            receipt,
            roster,
            queue["pages"],
            queue["eligible_page_keys"],
            queue["source_witness_receipts"],
            draft,
            args.output,
            **joined,
        )
        return 0
    if ENROLLED_CAPTURE_ADAPTERS is None:
        import tagging_systemwide_production_adapters as production

        if production.CAPTURE_PROFILE is None:
            print("STOP_CAPTURE_UNARMED")
            return 1
        with production.capture_adapters() as (db, api):
            a.capture(db, api, args.output)
        return 0
    db, api = ENROLLED_CAPTURE_ADAPTERS
    a.capture(db, api, args.output)
    return 0


def main(argv=None):
    try:
        return _main(argv)
    except Exception:
        print("STOP_PREPARE_INSPECT_ONLY")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
