"""Unallocated pypdf 7.2.0 decoder contract; historical allocations stay exact."""

from importlib.metadata import version

from mfdataindia.enrichment import pdf_security_v3
from mfdataindia.review.policy import fingerprint

PYPDF_VERSION = "7.2.0"
WHEEL_SHA256 = "5edb9b033dd55cecead9303370e6854c1a3b979669bde1c46024cde0228405b1"
SDIST_SHA256 = "b2c637b6f0be3def1f762fd8be20118736bafdffc75badab80db003d7a9ed110"


def dependency_contract():
    previous = pdf_security_v3.dependency_contract()
    return {
        "format": "patched-pdf-dependency-v4",
        "distribution": "pypdf",
        "version": PYPDF_VERSION,
        "wheel_sha256": WHEEL_SHA256,
        "sdist_sha256": SDIST_SHA256,
        "advisories": [*previous["advisories"], "GHSA-vxwm-8m4v-3m2w"],
        "previous_contract_sha256": fingerprint(previous),
        "missing_contents": "reject; explicit zero-byte stream accepted",
        "historical_allocation": "not retargeted",
    }


def require_runtime():
    if version("pypdf") != PYPDF_VERSION:
        raise ValueError("exact reviewed pypdf 7.2.0 runtime required")


def reject_unallocated_source_authority():
    """Keep this version from becoming a live PDF source by mere installation."""
    raise ValueError("PDF source authority unallocated for pypdf 7.2.0")


def admit_extraction(extraction, *, dependency, engine_hash, policy_hash):
    require_runtime()
    if dependency != dependency_contract():
        raise ValueError("pypdf 7.2.0 dependency contract differs")
    if extraction.get("extractor_version") != PYPDF_VERSION:
        raise ValueError("exact PDF extractor version differs")
    if extraction.get("engine_hash") != engine_hash:
        raise ValueError("PDF decoder engine differs")
    if extraction.get("policy_hash") != policy_hash:
        raise ValueError("PDF decoder policy differs")
    body = {k: v for k, v in extraction.items() if k != "extraction_hash"}
    if extraction.get("extraction_hash") != fingerprint(body):
        raise ValueError("PDF extraction self-hash differs")
    return extraction
