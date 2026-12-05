#!/usr/bin/env python3
"""Read a local retained PDF into review candidates; no fetch or publication."""

import argparse
import json
from pathlib import Path

from mfdataindia.enrichment.factsheet_reader import Request, read


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pdf", type=Path, required=True)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--identity-original", type=Path)
    parser.add_argument("--catalogue-original", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    request = Request.model_validate_json(args.request.read_bytes())
    # The same bounded maximum as the reused monthly PDF worker.
    with args.pdf.open("rb") as stream:
        content = stream.read(16 * 1024 * 1024 + 1)
    identity = None
    if args.identity_original:
        with args.identity_original.open("rb") as stream:
            identity = stream.read(16 * 1024 * 1024 + 1)
    catalogue = None
    if args.catalogue_original:
        with args.catalogue_original.open("rb") as stream:
            catalogue = stream.read(16 * 1024 * 1024 + 1)
    result = read(content, request, identity_content=identity, catalogue_content=catalogue)
    # Local create-only candidate output cannot replace a prior result.
    with args.output.open("x") as stream:
        json.dump(result, stream, sort_keys=True, indent=2)
        stream.write("\n")
    print(
        json.dumps(
            {
                "candidate_hash": result["candidate_hash"],
                "identity": result["identity"]["status"],
                "facts_accepted": False,
                "publication": "NOT_ATTEMPTED",
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
