#!/usr/bin/env python3
"""Export/check the separate default-off paired NSE contract without DB access."""
import argparse
import json
from pathlib import Path

from mfdataindia.nse.read_app import create_enabled_app
from mfdataindia.nse.paired_reads import PREFIX


def contract(document):
    return {
        'openapi': document['openapi'],
        'paths': {key: value for key, value in document['paths'].items()
                  if key.startswith(PREFIX + '/')},
        'components': {'schemas': {
            key: value for key, value in document['components']['schemas'].items()
            if key.startswith('Paired')
        }},
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path,
                        default=Path('contracts/mfdataindia-nse-paired-v2.json'))
    parser.add_argument('--check', action='store_true')
    args = parser.parse_args(argv)
    content = json.dumps(contract(create_enabled_app(
        'postgresql://fixture:fixture@127.0.0.1:1/fixture').openapi()),
        sort_keys=True, indent=2) + '\n'
    if args.check:
        if not args.output.exists() or args.output.read_text() != content:
            parser.exit(1, 'NSE paired contract drift\n')
    else:
        args.output.write_text(content)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
