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


def prepare(census_raw, tags_raw, receipt_raw, roster_raw, pages, eligible, witnesses, ready, root):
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
    index_raw = compact(tags_raw)
    roster = r.decode(roster_raw)
    from mfdataindia.tagging import policy

    prepared = policy.prepare(census["rows"])
    mapping = {
        x["code"]: x for x in prepared["assessments"] if x["dimension"] == policy.DIMENSIONS[0]
    }
    expected_codes = {x["code"] for x in census["rows"]}
    exclusions = roster["excluded_canonical_codes"]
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
