"""Private create-only offline batch composition; no provider or publication."""

import argparse
import hashlib
import json
import os
from pathlib import Path
from mfdataindia.tagging.batch import prepare
from mfdataindia.tagging.combined_batch import prepare as combined


def _write(path, raw):
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def main():
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--input", type=Path)
    mode.add_argument("--combined-roster", type=Path)
    parser.add_argument("--reuse-index", type=Path)
    parser.add_argument("--kotak-page", type=Path)
    parser.add_argument("--union-pages", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    extra = [args.reuse_index, args.kotak_page, args.union_pages]
    if args.combined_roster:
        if not all(extra):
            parser.error("combined mode requires three fixed enrolled source inputs")
        result = combined(args.combined_roster.read_bytes(), *(p.read_bytes() for p in extra))
    else:
        if any(extra):
            parser.error("source mode must not mix combined inputs")
        data = json.loads(args.input.read_bytes())
        result = prepare(
            data["codes"],
            [Path(n).read_bytes() for n in data["documents"]],
            data["assessments"],
            census=data.get("census"),
            census_receipt=data.get("census_receipt"),
        )
    raw = json.dumps(result, sort_keys=True, separators=(",", ":")).encode()
    digest = hashlib.sha256(raw).hexdigest()
    _write(args.output, raw)
    receipt = {
        "output_sha256": digest,
        "output_bytes": len(raw),
        "publication_permitted": False,
        "provider_calls": 0,
    }
    _write(
        args.output.with_name(args.output.name + ".COMPLETE.json"),
        json.dumps(receipt, sort_keys=True).encode(),
    )
    print(json.dumps(receipt, sort_keys=True))


if __name__ == "__main__":
    main()
