#!/usr/bin/env python3
"""Write a create-only SBI primary benchmark supplement from pinned retained text."""

import argparse
import json
import os
from pathlib import Path

from mfdataindia.enrichment import local_factsheets as v1
from mfdataindia.enrichment import local_factsheets_sbi_benchmark as benchmark


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--plan-sha256", required=True)
    parser.add_argument("--plan-bytes", type=int, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if os.path.lexists(args.output):
        parser.error("create-only local output already exists")
    ref = {"path": str(args.plan), "sha256": args.plan_sha256, "bytes": args.plan_bytes}
    try:
        result = benchmark.prepare(ref, Path(__file__))
        benchmark.write_outputs(result, args.output)
    except v1.Invalid as exc:
        parser.error(str(exc))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.error(f"pinned local input or output failed ({type(exc).__name__})")
    manifest = result["manifest.json"]
    print(
        json.dumps(
            {
                key: manifest[key]
                for key in ("version", "source_candidates", "held_occurrences")
            },
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
