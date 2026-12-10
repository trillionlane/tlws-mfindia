"""Capture private metadata for FL-03 checks; GET only, no database access."""

import argparse
import json
import os
from pathlib import Path
import subprocess
from time import monotonic
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from prepare_fl03_release import (
    CANDIDATE,
    JOB,
    PREDECESSOR,
    SERVICE,
    ReleaseError,
    fingerprint,
    require,
)

PARENT = "projects/trillionlane-dev/locations/asia-south1"
RUN = "https://run.googleapis.com/v2/"
SCHEDULER = "https://cloudscheduler.googleapis.com/v1/"
URLS = {
    "service": RUN + SERVICE,
    "iam": RUN + SERVICE + ":getIamPolicy",
    "job": RUN + JOB,
    "other_jobs": RUN + PARENT + "/jobs?pageSize=100",
    "schedules": SCHEDULER + PARENT + "/jobs?pageSize=100",
    "predecessor_revision": RUN + SERVICE + "/revisions/" + PREDECESSOR,
    "candidate_lookup": RUN + SERVICE + "/revisions/" + CANDIDATE,
}


def capture(get, database, predecessor_image):
    result = {}
    for key, url in URLS.items():
        status, body = get(url)
        if key == "candidate_lookup":
            require(status in (200, 404), "FL03_CANDIDATE_LOOKUP_UNAVAILABLE")
            result[key] = {
                "name": SERVICE + "/revisions/" + CANDIDATE,
                "http_status": status,
            }
            if status == 200:
                result["candidate_revision"] = body
        else:
            require(status == 200, "FL03_METADATA_UNAVAILABLE")
            if key in ("other_jobs", "schedules"):
                require(not body.get("nextPageToken"), "FL03_METADATA_PAGINATION_REQUIRED")
                result[key] = sorted(body.get("jobs", []), key=lambda x: x["name"])
            else:
                result[key] = body
    result["predecessor_image"] = predecessor_image
    result["database"] = database
    return result


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database-evidence", required=True)
    parser.add_argument("--predecessor-image", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    token = None
    try:
        database = json.loads(Path(args.database_evidence).read_text())
        predecessor_image = json.loads(Path(args.predecessor_image).read_text())
        token = subprocess.check_output(
            [
                "gcloud",
                "--configuration=codex-dev-observer",
                "auth",
                "print-access-token",
            ],
            stderr=subprocess.DEVNULL,
            timeout=30,
            text=True,
        ).strip()
        require(bool(token), "FL03_METADATA_AUTH_UNAVAILABLE")
        opener = build_opener(ProxyHandler({}), NoRedirect())
        started = monotonic()

        def get(url):
            require(url in URLS.values(), "FL03_METADATA_ORIGIN_DIFFERS")
            remaining = 90 - (monotonic() - started)
            require(remaining > 0, "FL03_METADATA_DEADLINE")
            request = Request(
                url,
                headers={
                    "Authorization": "Bearer " + token,
                    "Accept": "application/json",
                },
                method="GET",
            )
            try:
                response = opener.open(request, timeout=min(20, remaining))
            except HTTPError as error:
                response = error
            with response:
                if response.status != 200:
                    return response.status, {}
                raw = response.read(4 * 1024 * 1024 + 1)
                require(len(raw) <= 4 * 1024 * 1024, "FL03_METADATA_RESPONSE_BOUND")
                return response.status, json.loads(raw)

        result = capture(get, database, predecessor_image)
        fd = os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as out:
            json.dump(result, out, sort_keys=True, indent=2)
            out.write("\n")
        print(json.dumps({"state": "READONLY_METADATA_CAPTURED", "sha256": fingerprint(result)}))
        return 0
    except ReleaseError as error:
        print(json.dumps({"state": "STOPPED", "cause": str(error)}))
    except Exception:
        print(json.dumps({"state": "STOPPED", "cause": "FL03_METADATA_UNAVAILABLE"}))
    finally:
        token = None
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
