"""One fixed held pack upload. No credentials, profile or transport enrolled."""

import argparse
from pathlib import Path
from urllib.parse import quote
from mfdataindia.enrichment.factsheet_tagging_batch_worker import crc32c
from mfdataindia.tagging import run_authority as a
from mfdataindia.tagging import systemwide_runtime as r

ENROLLED_STAGE = None
ENROLLED_AUTHENTICATE = None


def read_response(response, cap):
    with response:
        r.require(response.status_code == 200, "STAGE_HTTP")
        raw = response.raw.read(cap + 1, decode_content=True)
    r.require(len(raw) <= cap, "STAGE_RESPONSE_BOUND")
    return raw


def stage(pack_path, root, authenticate):
    p = ENROLLED_STAGE
    r.require(
        type(p) is dict and authenticate is ENROLLED_AUTHENTICATE and authenticate is not None,
        "STAGE_UNARMED",
    )
    path = Path(pack_path)
    r.require(
        not path.is_symlink() and path.is_file() and 0 < path.stat().st_size <= r.MAX_PACK,
        "PACK_FILE",
    )
    with path.open("rb") as source:
        raw = source.read(r.MAX_PACK + 1)
    r.require(len(raw) == p["size"] and r.sha(raw) == p["sha256"], "PACK_BYTES")
    r.require(
        p["operation_id"].startswith("t8-")
        and p["name"] == p["prefix"] + "inputs/RUN_INPUTS.private.json"
        and p["prefix"].endswith("/" + p["operation_id"] + "/"),
        "STAGE_SCOPE",
    )
    a.store(
        root,
        "STAGE_INTENT.json",
        r.canonical(
            {
                "operation_id": p["operation_id"],
                "name": p["name"],
                "sha256": p["sha256"],
                "size": p["size"],
                "attempt": 1,
            }
        ),
        32768,
    )
    phase = "auth"
    try:
        with authenticate() as access:
            r.require(
                access.identity == p["identity"] and access.attest() == p["transport"],
                "STAGE_IDENTITY",
            )
            url = "https://storage.googleapis.com/upload/storage/v1/b/" + p["bucket"] + "/o"
            boundary = "t8_closed_pack_boundary"
            # Raw binary cannot escape a multipart delimiter chosen after collision check.
            r.require(boundary.encode() not in raw, "MULTIPART_COLLISION")
            meta = r.canonical({"name": p["name"], "temporaryHold": True})
            body = (
                b"--"
                + boundary.encode()
                + b"\r\nContent-Type: application/json\r\n\r\n"
                + meta
                + b"\r\n--"
                + boundary.encode()
                + b"\r\nContent-Type: application/octet-stream\r\n\r\n"
                + raw
                + b"\r\n--"
                + boundary.encode()
                + b"--\r\n"
            )
            phase = "create"
            ack = r.decode(
                read_response(
                    access.post(
                        url,
                        params={"uploadType": "multipart", "ifGenerationMatch": "0"},
                        data=body,
                        content_type="multipart/related; boundary=" + boundary,
                        timeout=(5, 90),
                        allow_redirects=False,
                    ),
                    16384,
                )
            )
            generation = ack.get("generation")
            r.require(
                type(generation) is str
                and generation.isascii()
                and generation.isdigit()
                and int(generation) > 0,
                "STAGE_GENERATION",
            )

            def check(value):
                r.require(
                    value.get("bucket") == p["bucket"]
                    and value.get("name") == p["name"]
                    and value.get("generation") == generation
                    and value.get("size") == str(len(raw))
                    and value.get("temporaryHold") is True
                    and value.get("crc32c") == crc32c(raw),
                    "STAGE_METADATA",
                )

            check(ack)
            object_url = (
                "https://storage.googleapis.com/storage/v1/b/"
                + p["bucket"]
                + "/o/"
                + quote(p["name"], safe="")
            )
            phase = "metadata"
            check(
                r.decode(
                    read_response(
                        access.get(
                            object_url,
                            params={"generation": generation},
                            timeout=(5, 30),
                            allow_redirects=False,
                        ),
                        16384,
                    )
                )
            )
            phase = "media"
            media = read_response(
                access.get(
                    object_url,
                    params={"alt": "media", "generation": generation},
                    timeout=(5, 90),
                    allow_redirects=False,
                ),
                len(raw),
            )
            r.require(len(media) == len(raw) and r.sha(media) == p["sha256"], "STAGE_MEDIA")
            receipt = {
                "bucket": p["bucket"],
                "name": p["name"],
                "generation": generation,
                "size": len(raw),
                "sha256": r.sha(raw),
                "crc32c": crc32c(raw),
                "temporaryHold": True,
            }
            a.store(root, "STAGE_RECEIPT.json", r.canonical(receipt), 32768)
            return receipt
    except BaseException:
        a.store(
            root,
            "STAGE_STOP.json",
            r.canonical(
                {
                    "state": "INSPECT_ONLY",
                    "stage": phase,
                    "submission_possible": phase != "auth",
                    "retry_permitted": False,
                }
            ),
            32768,
        )
        raise


def _main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    global ENROLLED_AUTHENTICATE
    if ENROLLED_AUTHENTICATE is None:
        import tagging_systemwide_production_adapters as production

        if production.PRIVATE_WRITER_PROFILE is not None:
            r.require(
                type(ENROLLED_STAGE) is dict
                and ENROLLED_STAGE["identity"] == production.PRIVATE_WRITER_PROFILE["email"]
                and all(
                    ENROLLED_STAGE[k] == production.PRIVATE_WRITER_PROFILE[k]
                    for k in ("bucket", "name", "size", "sha256", "transport")
                ),
                "PRIVATE_WRITER_CONTEXT",
            )
            ENROLLED_AUTHENTICATE = production.private_writer
    if ENROLLED_STAGE is None or ENROLLED_AUTHENTICATE is None:
        print("STOP_STAGE_UNARMED")
        return 1
    stage(args.pack, args.output, ENROLLED_AUTHENTICATE)
    return 0


def main(argv=None):
    try:
        return _main(argv)
    except Exception:
        print("STOP_STAGE_INSPECT_ONLY")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
