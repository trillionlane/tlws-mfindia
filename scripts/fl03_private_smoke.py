"""Bounded GET-only smoke for a later approved existing-job invocation.

Standalone stdlib: the existing smoke image need not contain this tooling PR.
Source review/testing must inject transport; do not invoke main in DEV now.
HTTP semantics do not independently prove a serving revision's identity.
"""

from datetime import date
import hashlib
import json
import math
import re
import signal
import sys
from time import monotonic
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

ROOT = "https://tlws-mf-data-dev-kazxufb4wa-el.a.run.app"
PATH = "/api/internal/v2/fund-families"
SOURCE = "f3beae5771d4849f89db5f8ef8255e7383011355"
CANDIDATE = "tlws-mf-data-dev-fl03-f3beae57"
RUNTIME = "tlws-mf-data-runtime-dev@trillionlane-dev.iam.gserviceaccount.com"
CONTRACT_HASH = "44b6734f7c5837bc2c92aec989a003dbe74a8ed2022a57c91d10a44586d5685a"
MAPPING_HASH = "6b16a030c8a681e7ae6d765f847de10b850888e955e59d487ffe43654200fa78"
MAX_GETS, MAX_SECONDS, MAX_BYTES = 14, 90, 2 * 1024 * 1024
ALLOWED_PATHS = {
    PATH,
    "/api/health",
    "/openapi.json",
    "/api/fund-families",
    "/api/internal/v1/fund-roster",
    "/api/nse/v2/funds/100033",
}


class SmokeError(ValueError):
    pass


def require(value, code):
    if not value:
        raise SmokeError(code)


def page(value, revision=None):
    require(
        value["plan"] == "regular"
        and type(value["total"]) is int
        and value["total"] >= 0
        and len(value["results"]) <= 50
        and value["mapping_sha256"] == MAPPING_HASH,
        "FL03_PAGE_DIFFERS",
    )
    require(
        re.fullmatch(r"[0-9a-f]{64}", value["catalogue_revision"]) is not None
        and (revision is None or value["catalogue_revision"] == revision),
        "FL03_REVISION_CHANGED",
    )
    require(
        len({x["tlws_mf_id"] for x in value["results"]}) == len(value["results"]),
        "FL03_DUPLICATE_FAMILY",
    )
    for item in value["results"]:
        require(
            item["plan_type"] == "REGULAR"
            or (item["plan_type"] == "UNLABELLED" and item["plan_source"] == "NAME"),
            "FL03_PLAN_LEAK",
        )
        nav, day = item["latest_nav"], item["latest_nav_date"]
        require((nav is None) == (day is None), "FL03_NAV_DATE_DIFFERS")
        if nav is not None:
            require(
                type(nav) in (int, float) and math.isfinite(nav) and nav > 0,
                "FL03_NAV_DIFFERS",
            )
            require(date.fromisoformat(day).isoformat() == day, "FL03_NAV_DATE_DIFFERS")
    return value


def run(get):
    require(get("/api/health")["ok"] is True, "FL03_HEALTH_FAILED")
    schema = get("/openapi.json")
    require(
        all(
            p in schema["paths"]
            for p in (
                PATH,
                "/api/fund-families",
                "/api/internal/v1/fund-roster",
                "/api/nse/v2/funds/{code}",
            )
        ),
        "FL03_ROUTE_MISSING",
    )
    projection = {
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
    }
    raw = (json.dumps(projection, indent=2, sort_keys=True) + "\n").encode()
    require(hashlib.sha256(raw).hexdigest() == CONTRACT_HASH, "FL03_OPENAPI_DIFFERS")
    common = {"plan": "regular", "live": "true", "sort": "name", "per_page": 50}
    first = page(get(PATH, {**common, "page": 1}))
    require(
        first["total"] > 0 and sum(first["broad_family_counts"].values()) == first["total"],
        "FL03_COUNTS_DIFFERS",
    )
    require(len(first["results"]) == min(50, first["total"]), "FL03_PAGE_SIZE_DIFFERS")
    revision = first["catalogue_revision"]
    bound = {**common, "expected_revision": revision}
    last = (first["total"] + 49) // 50
    observed = {x["tlws_mf_id"] for x in first["results"]}
    for number in sorted({max(1, (last + 1) // 2), last} - {1}):
        result = page(get(PATH, {**bound, "page": number}), revision)
        require(
            result["total"] == first["total"]
            and result["broad_family_counts"] == first["broad_family_counts"]
            and len(result["results"]) == min(50, first["total"] - (number - 1) * 50),
            "FL03_COUNTS_DIFFERS",
        )
        ids = {x["tlws_mf_id"] for x in result["results"]}
        require(not observed & ids, "FL03_DUPLICATE_PAGE")
        observed |= ids
    empty = page(get(PATH, {**bound, "page": last + 1}), revision)
    require(
        empty["total"] == first["total"] and not empty["results"],
        "FL03_EMPTY_PAGE_DIFFERS",
    )
    child = page(
        get(PATH, {**bound, "collection": "childrens_funds", "page": 1, "per_page": 1}),
        revision,
    )
    require(len(child["results"]) == min(1, child["total"]), "FL03_CHILDRENS_COUNT_DIFFERS")
    require(
        all("childrens_funds" in x["collections"] for x in child["results"]),
        "FL03_CHILDRENS_DIFFERS",
    )
    sample = next(x for x in first["results"] if x["mapping_status"] == "mapped")
    other = next(k for k in first["broad_family_labels"] if k != sample["broad_family"])
    contradiction = page(
        get(
            PATH,
            {
                **bound,
                "page": 1,
                "category": sample["scheme_category"],
                "broad_family": other,
            },
        ),
        revision,
    )
    require(
        contradiction["total"] == 0
        and not contradiction["results"]
        and contradiction["broad_family_counts"].get(sample["broad_family"], 0) > 0,
        "FL03_CONTRADICTION_DIFFERS",
    )
    get(PATH, {"plan": "direct"}, status=422)
    get(PATH, {"per_page": 51}, status=422)
    require(get("/api/fund-families", {"per_page": 1})["total"] > 0, "FL03_V1_FAILED")
    require(
        get("/api/internal/v1/fund-roster", {"scope": "regular", "limit": 1})["total"] > 0,
        "FL03_ROSTER_FAILED",
    )
    nse = get("/api/nse/v2/funds/100033", {"limit": 1})
    require(
        nse["version"] == "nse-sch44-paired-v2" and nse["state"] == "AVAILABLE",
        "FL03_NSE_FAILED",
    )
    get(PATH, {"per_page": 1}, status=403, auth=False)
    return {
        "total_families": first["total"],
        "childrens_families": child["total"],
        "catalogue_revision": revision,
        "openapi_sha256": CONTRACT_HASH,
        "paging": "NAME_SAMPLE_FIRST_MIDDLE_LAST_EMPTY_NOT_FULL_TRAVERSAL",
        "nav_identity": "EXACT_REPRESENTATIVE_GUARANTEE_NATIVE_TESTED_NOT_INFERRED_FROM_HTTP",
    }


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class Http:
    def __init__(self):
        self.started, self.requests = monotonic(), []
        self.opener = build_opener(ProxyHandler({}), NoRedirect())
        base = (
            "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/"
        )

        def metadata(path):
            with self.opener.open(
                Request(base + path, headers={"Metadata-Flavor": "Google"}), timeout=3
            ) as response:
                require(response.status == 200, "FL03_INVOCATION_IDENTITY_UNAVAILABLE")
                raw = response.read(16385)
                require(len(raw) <= 16384, "FL03_INVOCATION_IDENTITY_UNAVAILABLE")
                return raw.decode().strip()

        require(metadata("email") == RUNTIME, "FL03_INVOCATION_IDENTITY_DIFFERS")
        self.token = metadata("identity?" + urlencode({"audience": ROOT}))
        require(bool(self.token), "FL03_INVOCATION_IDENTITY_UNAVAILABLE")

    def __call__(self, path, query=None, *, status=200, auth=True):
        require(
            path in ALLOWED_PATHS and len(self.requests) < MAX_GETS,
            "FL03_REQUEST_BOUND",
        )
        remaining = MAX_SECONDS - (monotonic() - self.started)
        require(remaining > 0, "FL03_SMOKE_DEADLINE")
        headers = {
            "Accept": "application/json",
            "User-Agent": "mfdata-fl03-readonly-smoke/1",
        }
        if auth:
            headers["Authorization"] = "Bearer " + self.token
        try:
            response = self.opener.open(
                Request(
                    ROOT + path + ("?" + urlencode(query) if query else ""),
                    headers=headers,
                    method="GET",
                ),
                timeout=min(10, remaining),
            )
        except HTTPError as error:
            response = error
        with response:
            self.requests.append({"path": path, "status": response.status, "authorized": auth})
            require(response.status == status, "FL03_HTTP_STATUS_DIFFERS")
            if status != 200:
                return None
            raw = response.read(MAX_BYTES + 1)
            require(len(raw) <= MAX_BYTES, "FL03_RESPONSE_BOUND")
            require(monotonic() - self.started <= MAX_SECONDS, "FL03_SMOKE_DEADLINE")
            return json.loads(raw)


def main(argv=None):
    # This file is later injected into the existing job as reviewed source. The
    # adjacent operator must first pass assert-routed against fresh real metadata.
    args = sys.argv[1:] if argv is None else argv
    http = None
    old_alarm = None
    receipt = {
        "format": "fl03-private-smoke-v1",
        "state": "STOPPED",
        "expected_source": SOURCE,
        "expected_revision": CANDIDATE,
        "identity_evidence": "HTTP_SEMANTICS_REQUIRES_EXTERNAL_ROUTING_READBACK",
    }
    try:
        require(len(args) == 1, "FL03_ROUTING_EVIDENCE_REQUIRED")
        routing = json.loads(args[0])
        require(
            routing["source_sha"] == SOURCE
            and routing["revision"] == CANDIDATE
            and re.fullmatch(r"[0-9a-f]{64}", routing["routing_snapshot_sha256"]) is not None,
            "FL03_ROUTING_EVIDENCE_REQUIRED",
        )
        receipt["routing_snapshot_sha256"] = routing["routing_snapshot_sha256"]

        def deadline(*_):
            raise SmokeError("FL03_SMOKE_DEADLINE")

        old_alarm = signal.signal(signal.SIGALRM, deadline)
        signal.alarm(MAX_SECONDS)
        http = Http()
        receipt.update(run(http), state="PASSED_HTTP_SEMANTICS")
    except SmokeError as error:
        receipt["cause"] = str(error)
    except Exception:
        receipt["cause"] = "FL03_READBACK_UNAVAILABLE"
    finally:
        if old_alarm is not None:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, old_alarm)
        if http is not None:
            receipt["requests"] = http.requests
            receipt["elapsed_seconds"] = round(monotonic() - http.started, 3)
            http.token = None
        print(json.dumps(receipt))
    return 0 if receipt["state"] == "PASSED_HTTP_SEMANTICS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
