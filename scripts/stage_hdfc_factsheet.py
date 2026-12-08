#!/usr/bin/env python3
"""Save or reconcile a typed HDFC factsheet review record in the opt-in PostgreSQL schema."""

import argparse
import json
from pathlib import Path

import psycopg
from psycopg.rows import dict_row

from mfdataindia.enrichment import hdfc_factsheet_staging as staging, monthly_pdf
from mfdataindia.store.dsn import resolve_dsn


def bounded_read(path, limit):
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if not 0 < len(data) <= limit:
        raise ValueError(f"{path.name} exceeds the supported input bound or is empty")
    return data


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", help="PostgreSQL connection for the installed review schema")
    subcommands = parser.add_subparsers(dest="action", required=True)
    for action in ("stage", "reconcile"):
        command = subcommands.add_parser(action)
        command.add_argument("--pdf", type=Path, required=True)
        command.add_argument(
            "--draft" if action == "stage" else "--reference", type=Path, required=True
        )
        if action == "reconcile":
            command.add_argument("--draft-id", required=True)
    args = parser.parse_args(argv)
    source = bounded_read(args.pdf, monthly_pdf.policy()["maximum_source_bytes"])
    model = staging.Draft if args.action == "stage" else staging.Reference
    payload = model.model_validate_json(
        bounded_read(args.draft if args.action == "stage" else args.reference, 524288)
    )
    with psycopg.connect(
        resolve_dsn(args.dsn, purpose="HDFC factsheet review"), row_factory=dict_row
    ) as conn:
        if args.action == "stage":
            result = staging.stage(conn, payload, source)
        else:
            result = staging.reconcile(conn, args.draft_id, payload, source)
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
