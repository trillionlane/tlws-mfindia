"""Local create-only candidate staging; no network or publication."""

import argparse
import json
from pathlib import Path
from mfdataindia.tagging.batch import prepare


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--input", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    data = json.loads(a.input.read_bytes())
    result = prepare(
        data["codes"],
        [Path(n).read_bytes() for n in data["documents"]],
        data["assessments"],
        census=data.get("census"),
        census_receipt=data.get("census_receipt"),
    )
    with a.output.open("x") as f:
        json.dump(result, f, sort_keys=True, separators=(",", ":"))


if __name__ == "__main__":
    main()
