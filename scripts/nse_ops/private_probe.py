"""Prepared HTTP-only override for the existing internal smoke job; NOT executed."""

import json
import os
import re
import sys
import time
from hashlib import sha256
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

ROOT = "https://tlws-mf-data-dev-kazxufb4wa-el.a.run.app"
TAGGED = "https://nse-v2-review---tlws-mf-data-dev-kazxufb4wa-el.a.run.app"
MAX_BYTES = 2 * 1024 * 1024
PROGRESS = {"stage": "validation", "probes": []}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def validate(config):
    assert type(config) is dict and set(config) == {
        "phase",
        "canonical_origin",
        "candidate_origin",
        "amfi_code",
        "family_id",
        "source_snapshot_id",
        "match_run_id",
        "source_sha256",
        "source_generation",
        "match_generation",
        "population",
    }
    assert config["phase"] in ("pre", "post")
    assert config["canonical_origin"] == ROOT and config["candidate_origin"] == TAGGED
    assert type(config["amfi_code"]) is int and 0 < config["amfi_code"] < 2**31
    assert type(config["family_id"]) is str and re.fullmatch(
        r"[A-Za-z0-9_-]{1,256}", config["family_id"]
    )
    for key in ("source_snapshot_id", "match_run_id"):
        assert re.fullmatch(r"[0-9a-f-]{36}", config[key])
    assert re.fullmatch(r"[0-9a-f]{64}", config["source_sha256"])
    assert type(config["source_generation"]) is int and config["source_generation"] > 0
    assert type(config["match_generation"]) is int and config["match_generation"] > 0
    assert (
        type(config["population"]) is dict and config["population"]["source_occurrences"] == 13912
    )


def main():
    config = json.loads(os.environ.get("MFDATA_NSE_PRIVATE_PROBE_CONFIG", "null"))
    validate(config)  # Must fail BEFORE metadata/network if final bindings absent.
    opener = build_opener(NoRedirect())
    started = time.monotonic()
    deadline = started + 105
    records = []
    PROGRESS["probes"] = records
    PROGRESS["stage"] = "workload_identity"
    with opener.open(
        Request(
            "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/identity?"
            + urlencode({"audience": ROOT}),
            headers={"Metadata-Flavor": "Google"},
        ),
        timeout=3,
    ) as response:
        assert response.status == 200
        token = response.read(16385).decode().strip()
        assert 0 < len(token) <= 16384

    def get(label, origin, path, *, authenticated=True):
        PROGRESS["stage"] = label
        assert len(records) < 8 and origin in (ROOT, TAGGED)
        assert time.monotonic() < deadline
        headers = {"Accept": "application/json", "User-Agent": "mfdata-nse-private-probe/1"}
        if authenticated:
            headers["Authorization"] = "Bearer " + token
        begin = time.monotonic()
        try:
            response = opener.open(
                Request(origin + path, headers=headers), timeout=min(10, deadline - begin)
            )
        except HTTPError as error:
            response = error
        with response:
            status = response.status
            record = {"probe": label, "status": status, "seconds": time.monotonic() - begin}
            records.append(record)
            if not authenticated:
                assert status in (401, 403)
                return None
            assert status == 200
            raw = response.read(MAX_BYTES + 1)
            assert len(raw) <= MAX_BYTES
            record.update(response_bytes=len(raw), response_sha256=sha256(raw).hexdigest())
            return json.loads(raw)

    def paired(value):
        assert value["version"] == "nse-sch44-paired-v2" and value["state"] == "AVAILABLE"
        assert (
            value["transaction_eligibility"] == "NOT_ESTABLISHED"
            and value["runtime_activation"] == "NOT_EVALUATED"
        )
        assert value["expires_at"] is None and len(value["field_headers"]) == 44
        for name in (
            "source_snapshot_id",
            "match_run_id",
            "source_sha256",
            "source_generation",
            "match_generation",
        ):
            field = "snapshot_id" if name == "source_snapshot_id" else name
            assert value["header"][field] == config[name]
        assert value["population"] == config["population"]
        for occurrence in value["routes"] + value["candidate_assessments"]:
            assert len(occurrence["original_cells"]) == 44
            assert occurrence["transaction_eligibility"] == "NOT_ESTABLISHED"
        return value

    code, family = config["amfi_code"], quote(config["family_id"], safe="")
    health = get("core-health", ROOT, "/api/health")
    assert health["ok"] is True
    detail = get("core-fund", ROOT, f"/api/funds/{code}")
    assert detail["amfi_scheme_code"] == code
    tags = get("core-tags", ROOT, "/api/fund-tags/v1")
    assert type(tags) is dict
    origin = TAGGED if config["phase"] == "pre" else ROOT
    if config["phase"] == "pre":
        assert get("candidate-health", origin, "/api/health")["ok"] is True
    else:
        assert type(get("core-nav", ROOT, f"/api/funds/{code}/nav?years=1")) is dict
    first = paired(get("paired-confirmed", origin, f"/api/nse/v2/funds/{code}?limit=1"))
    paired(get("paired-family", origin, f"/api/nse/v2/families/{family}?limit=1"))
    if config["phase"] == "pre":
        assert first["next_cursor"] is not None
        second = paired(
            get(
                "paired-next-page",
                origin,
                f"/api/nse/v2/funds/{code}?"
                + urlencode({"limit": 1, "cursor": first["next_cursor"]}),
            )
        )
        assert first["routes"] and second["routes"]
        assert first["routes"][0]["row_ordinal"] != second["routes"][0]["row_ordinal"]
    else:
        paired(
            get("paired-candidates", origin, f"/api/nse/v2/funds/{code}?view=candidates&limit=1")
        )
    get("anonymous-internal-denied", origin, "/api/health", authenticated=False)
    assert len(records) == 8
    token = ""
    print(
        json.dumps(
            {
                "format": "mfdata-nse-private-probe-result-v1",
                "phase": config["phase"],
                "state": "PASSED",
                "seconds": time.monotonic() - started,
                "probes": records,
                "api_bodies_or_credentials_logged": False,
            },
            separators=(",", ":"),
        )
    )


if __name__ == "__main__":
    try:
        main()
    except BaseException as error:
        print(
            json.dumps(
                {
                    "format": "mfdata-nse-private-probe-result-v1",
                    "state": "FAILED_STOP",
                    "safe_error_type": type(error).__name__,
                    "mutation_attempted": False,
                    "stage": PROGRESS["stage"],
                    "probes": PROGRESS["probes"],
                }
            )
        )
        sys.exit(1)
