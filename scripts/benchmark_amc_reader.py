#!/usr/bin/env python3
"""Local, provider-free comparison with pinned manually checked references."""

import argparse
import json
from pathlib import Path
import time

from mfdataindia.enrichment.factsheet_reader import FIELDS, Request, read


def bounded(path):
    with Path(path).open("rb") as stream:
        return stream.read(16 * 1024 * 1024 + 1)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--repetitions", type=int, choices=(1, 2, 3), default=2)
    args = parser.parse_args(argv)
    document = json.loads(args.manifest.read_text())
    if (
        document.get("format") != "amc-reader-benchmark-v1"
        or not 1 <= len(document.get("cases", [])) <= 12
    ):
        raise ValueError("bounded reviewed local benchmark manifest required")
    results = []
    for case in document["cases"]:
        if set(case["expected"]) != set(FIELDS):
            raise ValueError("all six field references or explicit expected gaps required")
        expected_identity = case.get("expected_identity")
        if (
            not isinstance(expected_identity, dict)
            or set(expected_identity) != {"status", "reason"}
            or expected_identity["status"] not in {"exact_keys_match", "held"}
            or (
                expected_identity["status"] == "exact_keys_match"
                and expected_identity["reason"] is not None
            )
            or (
                expected_identity["status"] == "held"
                and not (
                    isinstance(expected_identity["reason"], str) and expected_identity["reason"]
                )
            )
        ):
            raise ValueError("explicit per-case identity status and reason required")
        request = Request.model_validate_json(json.dumps(case["request"]))
        raw = bounded(case["pdf"])
        identity = bounded(case["identity_original"]) if case.get("identity_original") else None
        catalogue = bounded(case["catalogue_original"]) if case.get("catalogue_original") else None
        trials = []
        for _ in range(args.repetitions):
            started = time.monotonic()
            candidate = read(raw, request, identity_content=identity, catalogue_content=catalogue)
            trials.append({"candidate": candidate, "total_seconds": time.monotonic() - started})
        hashes = {trial["candidate"]["candidate_hash"] for trial in trials}
        identity_matches = all(
            {key: trial["candidate"]["identity"][key] for key in ("status", "reason")}
            == expected_identity
            for trial in trials
        )
        if len(candidate["fields"]) != len(FIELDS) or {
            field["field"] for field in candidate["fields"]
        } != set(FIELDS):
            raise ValueError("all six candidate field results required")
        comparison = []
        for field in candidate["fields"]:
            expected = case["expected"][field["field"]]
            actual = field["claims"][0]["value"] if field["status"] == "candidate" else None
            state = (
                "MATCH"
                if actual == expected and actual is not None
                else "EXPECTED_GAP"
                if actual is None and expected is None
                else "COVERAGE_GAP"
                if actual is None
                else "VALUE_MISMATCH"
            )
            comparison.append(
                {
                    "field": field["field"],
                    "state": state,
                    "expected": expected,
                    "actual": actual,
                    "reason": field["reason"],
                }
            )
        results.append(
            {
                "id": case["id"],
                "edition_role": case["edition_role"],
                "source_sha256": request.source_sha256,
                "source_bytes": len(raw),
                "selected_pages": list(request.pages),
                "identity": candidate["identity"],
                "identity_comparison": {
                    "expected": expected_identity,
                    "actual": {key: candidate["identity"][key] for key in ("status", "reason")},
                    "state": "MATCH" if identity_matches else "IDENTITY_MISMATCH",
                },
                "comparison": comparison,
                "deterministic": len(hashes) == 1,
                "trials": trials,
            }
        )
    mismatches = sum(c["state"] == "VALUE_MISMATCH" for r in results for c in r["comparison"])
    gaps = sum(c["state"] == "COVERAGE_GAP" for r in results for c in r["comparison"])
    identity_mismatches = sum(
        r["identity_comparison"]["state"] == "IDENTITY_MISMATCH" for r in results
    )
    report = {
        "format": "amc-reader-benchmark-result-v1",
        "cases": results,
        "value_mismatches": mismatches,
        "coverage_gaps": gaps,
        "identity_mismatches": identity_mismatches,
        "deterministic": all(r["deterministic"] for r in results),
        "paid_provider_calls": 0,
        "database_connections": 0,
        "publication": "NOT_ATTEMPTED",
        "interpretation": "Field evidence and identity-link coverage are separate. Candidate values are never published facts.",
    }
    with args.output.open("x") as stream:
        json.dump(report, stream, sort_keys=True, indent=2)
        stream.write("\n")
    print(
        json.dumps(
            {
                k: report[k]
                for k in (
                    "value_mismatches",
                    "coverage_gaps",
                    "identity_mismatches",
                    "deterministic",
                    "publication",
                )
            }
        )
    )
    return 1 if mismatches or gaps or identity_mismatches or not report["deterministic"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
