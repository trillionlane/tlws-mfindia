#!/usr/bin/env python3
"""Create-only local TER/issuer candidate evidence; no attachment/publication mode."""

import argparse
import json
from pathlib import Path

from mfdataindia.enrichment.local_identifier_evidence import run_local


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--manifest-bytes", required=True, type=int)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    summary = run_local(args.manifest, args.manifest_sha256, args.manifest_bytes, args.output)
    print(json.dumps(summary, sort_keys=True))


if __name__ == "__main__":
    main()
