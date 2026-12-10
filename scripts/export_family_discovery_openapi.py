#!/usr/bin/env python3
"""Export supplemental private family-discovery V2 without database access."""

import argparse
import json
from pathlib import Path

from mfdataindia.api.family_discovery import PATH
from mfdataindia.nse.read_app import create_enabled_app

CONTRACT_PATH = (
    Path(__file__).resolve().parents[1] / "contracts/mfdataindia-family-discovery-v2.json"
)


def render_contract():
    schema = create_enabled_app("postgresql://contract:contract@127.0.0.1:1/contract").openapi()
    return (
        json.dumps(
            {
                "openapi": schema["openapi"],
                "paths": {PATH: schema["paths"][PATH]},
                "components": {
                    "schemas": {
                        k: v
                        for k, v in schema["components"]["schemas"].items()
                        if k.startswith("FamilyDiscovery")
                        or k in {"HTTPValidationError", "ValidationError"}
                    }
                },
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    rendered = render_contract()
    if args.check:
        if CONTRACT_PATH.read_text() != rendered:
            parser.exit(1, "Family discovery V2 contract drift\n")
    else:
        CONTRACT_PATH.write_text(rendered)
