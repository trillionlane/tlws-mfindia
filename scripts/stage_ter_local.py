"""Explicit pinned local TER facts. Never a source fetch, data load or publication."""

import argparse
import sys

from mfdataindia.enrichment.local_ter import run_local


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--period", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    try:
        result = run_local(args.manifest, args.manifest_sha256, args.period, args.output)
        return 0 if result["state"] == "LOCAL_SOURCE_STAGED" else 3
    except (OSError, ValueError, ArithmeticError, RecursionError):
        print("TER_LOCAL_INTAKE_STOP", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
