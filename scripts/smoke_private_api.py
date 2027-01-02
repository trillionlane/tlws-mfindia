#!/usr/bin/env python3
"""Verify the private MFDataIndia API from an internal Cloud Run job.

The job uses its attached service account to obtain a short-lived Google-signed
OIDC token. It performs only bounded GET requests and never prints tokens or
response bodies.
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any
from urllib.parse import urlsplit

import requests

METADATA_IDENTITY_URL = (
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/identity"
)
# Correctness, not latency: on DEV the slowest smoked routes average 42 s (batch), 31 s
# (search), 24 s (detail) and 20 s (tags) before and after deploys; latency is plan 1.7.
REQUEST_TIMEOUT_SECONDS = 90
METADATA_TIMEOUT_SECONDS = 3
EXPECTED_TAG_DIMENSIONS = (
    "amc",
    "scheme-category",
    "scheme-structure",
    "plan",
    "option",
    "vehicle",
    "asset-class",
    "risk",
    "strategy",
    "market-cap",
    "geography",
    "sector",
    "theme",
    "duration-credit",
    "benchmark",
    "esg-strategy",
    "environment",
    "values-screen",
    "entity-exposure",
    "assessment",
)


class PrivateSmokeError(RuntimeError):
    """The internal API did not satisfy the private smoke contract."""


def _service_url(raw: str, *, name: str) -> str:
    value = raw.strip().rstrip("/")
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or parsed.path not in ("", "/")
    ):
        raise PrivateSmokeError(f"{name} must be an HTTPS service origin")
    return value


def _identity_token(session: requests.Session, audience: str) -> str:
    response = session.get(
        METADATA_IDENTITY_URL,
        params={"audience": audience},
        headers={"Metadata-Flavor": "Google"},
        timeout=METADATA_TIMEOUT_SECONDS,
        allow_redirects=False,
    )
    if response.status_code != 200:
        raise PrivateSmokeError(f"workload identity token unavailable: HTTP {response.status_code}")
    token = response.text.strip()
    if not token:
        raise PrivateSmokeError("workload identity token unavailable: empty response")
    return token


def _get_json(
    session: requests.Session,
    base_url: str,
    path: str,
    token: str,
    *,
    label: str,
) -> Any:
    response = session.get(
        f"{base_url}{path}",
        headers={
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
            "User-Agent": "mfdataindia-private-smoke/1.0",
        },
        timeout=REQUEST_TIMEOUT_SECONDS,
        allow_redirects=False,
    )
    if response.status_code != 200:
        raise PrivateSmokeError(
            f"private API smoke failed for {label}: HTTP {response.status_code}"
        )
    try:
        return response.json()
    except ValueError as exc:
        raise PrivateSmokeError(f"private API returned invalid JSON for {label}") from exc


def run_smoke(
    base_url: str,
    audience: str,
    session: requests.Session,
    *,
    require_tags: bool = False,
    expected_tag_snapshot: str | None = None,
) -> None:
    base_url = _service_url(base_url, name="MFDATAINDIA_PRIVATE_BASE_URL")
    audience = _service_url(audience, name="MFDATAINDIA_PRIVATE_AUDIENCE")
    if audience != base_url:
        raise PrivateSmokeError("private API audience must exactly match the service origin")

    token = _identity_token(session, audience)

    health = _get_json(session, base_url, "/api/health", token, label="health")
    if not isinstance(health, dict) or health.get("ok") is not True:
        raise PrivateSmokeError("private API health contract failed")
    if not str(health.get("db", "")).startswith("PostgreSQL 18."):
        raise PrivateSmokeError("private API database contract failed")

    stats = _get_json(session, base_url, "/api/stats", token, label="stats")
    required_positive = ("schemes_total", "in_scope_live", "nav_rows", "dataset_version")
    if not isinstance(stats, dict) or any(
        not isinstance(stats.get(key), int) or stats[key] < 1 for key in required_positive
    ):
        raise PrivateSmokeError("private API statistics contract failed")
    if not stats.get("nav_first") or not stats.get("nav_last"):
        raise PrivateSmokeError("private API NAV bounds are absent")

    search = _get_json(session, base_url, "/api/funds?q=360&per_page=1", token, label="fund search")
    results = search.get("results") if isinstance(search, dict) else None
    if not isinstance(results, list) or len(results) != 1:
        raise PrivateSmokeError("private API search contract failed")
    code = results[0].get("amfi_scheme_code") if isinstance(results[0], dict) else None
    if not isinstance(code, int):
        raise PrivateSmokeError("private API search returned no AMFI code")

    detail = _get_json(session, base_url, f"/api/funds/{code}", token, label="fund detail")
    if not isinstance(detail, dict):
        raise PrivateSmokeError("private API fund-detail contract failed")
    family = detail.get("family")
    if detail.get("amfi_scheme_code") != code or not isinstance(family, dict):
        raise PrivateSmokeError("private API fund-detail contract failed")
    if not family.get("tlws_mf_id"):
        raise PrivateSmokeError("private API family identity is absent")

    nav = _get_json(session, base_url, f"/api/funds/{code}/nav?years=1", token, label="NAV")
    if not isinstance(nav, dict):
        raise PrivateSmokeError("private API NAV contract failed")
    points = nav.get("points")
    if nav.get("code") != code or not isinstance(points, list) or not points:
        raise PrivateSmokeError("private API NAV contract failed")

    if require_tags:
        if (
            not isinstance(expected_tag_snapshot, str)
            or len(expected_tag_snapshot) != 64
            or any(
                character not in "0123456789abcdef"
                for character in expected_tag_snapshot
            )
        ):
            raise PrivateSmokeError("expected factual-tag publication snapshot is absent")
        discovery = _get_json(
            session,
            base_url,
            "/api/fund-tags/v1",
            token,
            label="factual-tag discovery",
        )
        published_snapshot = (
            discovery.get("snapshot_id") if isinstance(discovery, dict) else None
        )
        if (
            not isinstance(published_snapshot, str)
            or published_snapshot != expected_tag_snapshot
            or discovery.get("dimensions") != list(EXPECTED_TAG_DIMENSIONS)
            or not isinstance(discovery.get("published_funds"), int)
            or discovery["published_funds"] < 1
        ):
            raise PrivateSmokeError("private API factual-tag discovery contract failed")
        tags = _get_json(
            session,
            base_url,
            f"/api/fund-tags/v1/funds/{code}",
            token,
            label="factual tags",
        )
        funds = tags.get("funds") if isinstance(tags, dict) else None
        snapshot_id = tags.get("snapshot_id") if isinstance(tags, dict) else None
        assessments = funds[0].get("assessments") if (
            isinstance(funds, list) and len(funds) == 1 and isinstance(funds[0], dict)
        ) else None
        if (
            not isinstance(snapshot_id, str)
            or snapshot_id != published_snapshot
            or not isinstance(funds, list)
            or len(funds) != 1
            or not isinstance(funds[0], dict)
            or funds[0].get("code") != code
            or funds[0].get("state") != "found"
            or not isinstance(assessments, list)
            or len(assessments) != len(EXPECTED_TAG_DIMENSIONS)
            or {
                assessment.get("dimension")
                for assessment in assessments
                if isinstance(assessment, dict)
            }
            != set(EXPECTED_TAG_DIMENSIONS)
            or any(
                not isinstance(assessment, dict)
                or assessment.get("snapshot_id") != snapshot_id
                for assessment in assessments
            )
        ):
            raise PrivateSmokeError("private API factual-tag contract failed")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--require-tags", action="store_true")
    parser.add_argument("--expected-tag-snapshot")
    args = parser.parse_args(argv)
    base_url = os.environ.get("MFDATAINDIA_PRIVATE_BASE_URL", "")
    audience = os.environ.get("MFDATAINDIA_PRIVATE_AUDIENCE", "")
    session = requests.Session()
    session.trust_env = False
    try:
        run_smoke(
            base_url,
            audience,
            session,
            require_tags=args.require_tags,
            expected_tag_snapshot=args.expected_tag_snapshot,
        )
    except (PrivateSmokeError, requests.RequestException) as exc:
        print(f"private MFDataIndia smoke failed: {exc}", file=sys.stderr)
        return 1
    finally:
        session.close()
    print(f"private MFDataIndia smoke passed: endpoints={7 if args.require_tags else 5}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
