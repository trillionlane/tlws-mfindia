#!/usr/bin/env python3
"""Create-only local evidence for the frozen selection and one pinned Kotak book."""

import argparse
import json
import os
from pathlib import Path

from mfdataindia.enrichment.local_factsheets_kotak import prepare, write_outputs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for kind in ("register", "plan"):
        parser.add_argument("--" + kind, required=True, type=Path)
        parser.add_argument("--" + kind + "-sha256", required=True)
        parser.add_argument("--" + kind + "-bytes", required=True, type=int)
    parser.add_argument("--output", required=True, type=Path)
    args = vars(parser.parse_args())
    if os.path.lexists(args["output"]):
        raise FileExistsError("create-only local output already exists")
    refs = [
        {
            "path": str(args[k]),
            "sha256": args[k + "_sha256"],
            "bytes": args[k + "_bytes"],
        }
        for k in ("register", "plan")
    ]
    result = prepare(*refs)
    write_outputs(result, args["output"])
    print(json.dumps(result["summary.json"], sort_keys=True))


if __name__ == "__main__":
    main()
