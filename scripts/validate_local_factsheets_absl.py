#!/usr/bin/env python3
"""Create private source-only evidence for one pinned ABSL selection."""

import argparse
import json
from pathlib import Path

from mfdataindia.enrichment.local_factsheets_absl import run


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--plan-sha256", required=True)
    parser.add_argument("--plan-bytes", required=True, type=int)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    summary = run(
        {"path": str(args.plan), "sha256": args.plan_sha256, "bytes": args.plan_bytes},
        args.output,
    )
    print(json.dumps(summary, sort_keys=True))


if __name__ == "__main__":
    main()
