#!/usr/bin/env python3
"""Create source-only Abakkus evidence from reviewed, pinned retained text."""

import argparse
import json
from pathlib import Path

from mfdataindia.enrichment import abakkus_fund_features_v1 as profile


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", type=Path, required=True)
    parser.add_argument("--plan-bytes", type=int, required=True)
    parser.add_argument("--plan-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        result = profile.prepare(
            {"path": str(args.plan), "bytes": args.plan_bytes, "sha256": args.plan_sha256},
            Path(__file__),
        )
        profile.write_outputs(result, args.output)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        parser.error(f"local retained evidence failed ({type(exc).__name__})")
    manifest = result["manifest.json"]
    print(
        json.dumps(
            {k: manifest[k] for k in ("version", "source_candidates", "held_field_slots")},
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    main()
