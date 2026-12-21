"""One fixed FL03 NAV/E9 read and create-only private result upload."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import sys

import fl03_paired_read as fixed
import fl03_preflight_phases as phases
import fl03_readonly_evidence as evidence
import fl03_wif_baseline as baseline
import fl03_wif_reader as reader

BUCKET = "tlws_mf_data_source"
NAME = "mfdata-reader-diagnostics/e9-nav/paired-1e9b0389-c7b7b6b-v3.private.json"
UPLOAD = "https://storage.googleapis.com/upload/storage/v1/b/" + BUCKET + "/o"
PROVIDER = (
    "projects/135678656281/locations/global/workloadIdentityPools/github-pool/"
    "providers/tlws-mf-data-github"
)
READER_ACQUIRE = "READER_ACQUIRE"
PROJECTION = "PAIRED_PROJECTION"
READER_CLEANUP = "READER_CLEANUP"
PRIVATE_CREATE = "PRIVATE_CREATE"
RECEIPT = "RECEIPT_WRITE"
PAIR_PHASES = frozenset((READER_ACQUIRE, PROJECTION, READER_CLEANUP, PRIVATE_CREATE, RECEIPT))


class UploadHTTPStop(fixed.Stop):
    """Only the fixed GCS upload phase and allowlisted HTTP status leave the worker."""

    def __init__(self, status):
        code = status if type(status) is int and status in (400, 401, 403, 404, 409, 412, 429) else "OTHER"
        self.reason = f"PRIVATE_CREATE_HTTP_{code}"
        super().__init__(self.reason)


def upload(auth, payload, window=None, *, session=evidence.session):
    """Never retry or reconcile an ambiguous create in this operation."""
    if type(payload) is not bytes or not 0 < len(payload) <= fixed.MAX_PRIVATE_BYTES:
        raise fixed.Stop("PRIVATE_BYTES_CAP")
    window = window or evidence.Window()
    window.remaining()
    auth.revalidate()
    token = auth.command("auth", "print-access-token")
    auth.revalidate()
    client = session()
    try:
        with client.post(
            UPLOAD,
            params={"uploadType": "media", "name": NAME, "ifGenerationMatch": "0"},
            headers={
                "Authorization": "Bearer " + token,
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Accept-Encoding": "identity",
            },
            data=payload,
            timeout=(5, window.remaining(30)),
            stream=True,
            allow_redirects=False,
        ) as response:
            if type(response.status_code) is not int or response.status_code not in (200, 201):
                raise UploadHTTPStop(response.status_code)
            raw = evidence.bounded(response, 16384, window)
        metadata = json.loads(raw, object_pairs_hook=evidence.unique)
        if (
            type(metadata) is not dict
            or metadata.get("bucket") != BUCKET
            or metadata.get("name") != NAME
            or type(metadata.get("generation")) is not str
            or not metadata["generation"].isdigit()
            or int(metadata["generation"]) <= 0
            or str(metadata.get("size")) != str(len(payload))
        ):
            raise fixed.Stop("PRIVATE_CREATE_UNCERTAIN")
        return {
            "state": "PRIVATE_RESULT_CREATED_REVIEW_REQUIRED",
            "bucket": BUCKET,
            "name": NAME,
            "generation": metadata["generation"],
            "bytes": len(payload),
            "sha256": hashlib.sha256(payload).hexdigest(),
            "public_rows": 0,
        }
    finally:
        client.close()


def run(output, env, *, acquire=reader.acquire, auth_type=baseline.Auth, uploader=upload):
    """The only public artifact is a bounded digest receipt or fixed STOP."""
    recorder = evidence.Recorder(output)
    diagnostic = None
    stage = phases.UNCLASSIFIED
    try:
        with phases.scope() as diagnostic:
            with phases.observe(phases.BINDING):
                if env.get("EXPECTED_WIF_PROVIDER") != PROVIDER:
                    raise fixed.Stop("WIF_PROVIDER_PIN")
                auth = auth_type(env)
            window = evidence.Window()
            stage = READER_ACQUIRE
            with acquire(auth, window, env) as lease:
                reader.identity_only(lease.connection, window)
                stage = PROJECTION
                payload = fixed._project(lease.connection)
            stage = READER_CLEANUP
            with phases.observe(phases.CLEANUP):
                if not (lease.proof["connection_closed"] and lease.proof["proxy_stopped"]):
                    raise fixed.Stop("READER_CLEANUP_UNCERTAIN")
            auth.revalidate()
            window.remaining()
            stage = PRIVATE_CREATE
            receipt = uploader(auth, payload, window)
            stage = RECEIPT
            recorder.json("paired-private-receipt.json", receipt)
            return receipt
    except UploadHTTPStop as error:
        recorder.json("paired-private-stop.json", {
            "state": "INCONCLUSIVE", "reason": error.reason,
            "phase": PRIVATE_CREATE,
        })
        raise fixed.Stop("PAIRED_PRIVATE_STOP_NO_RETRY") from None
    except Exception:
        observed_phase = phases.label(diagnostic)
        if observed_phase == phases.UNCLASSIFIED and stage in PAIR_PHASES:
            observed_phase = stage
        recorder.json("paired-private-stop.json", {
            "state": "INCONCLUSIVE", "reason": "PAIRED_PRIVATE_STOP_NO_RETRY",
            "phase": observed_phase,
            "diagnosis": phases.secret_diagnosis(diagnostic),
        })
        raise fixed.Stop("PAIRED_PRIVATE_STOP_NO_RETRY") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    try:
        run(Path(args.output), os.environ)
        print("PRIVATE_RESULT_RECEIPT_READY")
        return 0
    except Exception:
        print("INCONCLUSIVE_STOP_NO_RETRY", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
