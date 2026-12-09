"""Bounded HDFC provenance extension by composition of the frozen AMFI parser.

This discovery view never allocates acquisition authority. The separate exact
owner allocation lives in hdfc_review_source; dated directory evidence remains
literal even when it points to a different edition.
"""

from datetime import datetime
import re
from urllib.parse import urlsplit
from mfdataindia.enrichment.amc_register import DIRECTORY, parse_directory
from mfdataindia.review.policy import fingerprint

# Candidate-only provenance; neither this census nor a matching href allocates
# source authority. September register/policy/receipts remain unchanged.
HDFC_OCTOBER_CANONICAL = (
    "https://files.hdfcfund.com/s3fs-public/2026-11/"
    "HDFC%20MF%20Factsheet%20-%2031st%20Oct%202026.pdf"
)
HDFC_OCTOBER_OWNER_TARGET = HDFC_OCTOBER_CANONICAL + "?VersionId=pGNpRf2MGweRjpP8Yizj2OYxoe9liE9G"


def parse_hdfc_candidate(content, *, expected_sha256, observed_at, capture_receipt_sha256):
    """Extend parse_directory without changing its census shape or URL policy.

    Call only on retained AMFI-original HTML. Timestamps/receipt are supplied
    provenance, not a claim that code independently observed a current fetch.
    Exact hrefs are retained verbatim; owner-supplied VersionId is never filled
    into an observed href. Even a match remains NOT_ALLOCATED.
    """
    import hashlib
    from urllib.parse import parse_qsl

    if (
        not isinstance(content, bytes)
        or len(content) > 4 * 1024 * 1024
        or hashlib.sha256(content).hexdigest() != expected_sha256
        or not isinstance(capture_receipt_sha256, str)
        or not re.fullmatch(r"[0-9a-f]{64}", capture_receipt_sha256)
        or not isinstance(observed_at, datetime)
        or observed_at.tzinfo is None
    ):
        raise ValueError("HDFC_DIRECTORY_PROVENANCE_INVALID")
    members = parse_directory(content)
    hdfc = [m for m in members if m["member_id"] == "9" or m["name"] == "HDFC Mutual Fund"]
    if len(hdfc) > 1 or (
        hdfc and (hdfc[0]["member_id"] != "9" or hdfc[0]["name"] != "HDFC Mutual Fund")
    ):
        raise ValueError("HDFC_DIRECTORY_IDENTITY_DIFFERS")
    href = hdfc[0]["listed_factsheet_url"] if hdfc else None
    version = None
    if href:
        pairs = parse_qsl(urlsplit(href).query, keep_blank_values=True)
        if (
            len(pairs) == 1
            and pairs[0][0] == "VersionId"
            and re.fullmatch(r"[A-Za-z0-9._-]{1,200}", pairs[0][1])
        ):
            version = pairs[0][1]
    result = {
        "format": "hdfc-october-directory-candidate-v1",
        "directory_url": DIRECTORY,
        "directory_sha256": expected_sha256,
        "directory_bytes": len(content),
        "directory_observed_at": observed_at.isoformat(),
        "capture_receipt_sha256": capture_receipt_sha256,
        "observed_hdfc_href": href,
        "observed_version_id": version,
        "canonical_listing_candidate": HDFC_OCTOBER_CANONICAL,
        "owner_supplied_target": HDFC_OCTOBER_OWNER_TARGET,
        "owner_target_basis": "OWNER_SUPPLIED_NOT_SUBSTITUTED_FOR_DIRECTORY_EVIDENCE",
        "comparison": "EXACT_TARGET_OBSERVED"
        if href == HDFC_OCTOBER_OWNER_TARGET
        else "CANONICAL_ONLY_VERSION_UNVERIFIED"
        if href == HDFC_OCTOBER_CANONICAL
        else "HDFC_HREF_DIFFERS"
        if href
        else "HDFC_HREF_NOT_OBSERVED",
        "acquisition_authorized": False,
        "allocation": "NOT_ALLOCATED",
        "original_bytes_hash_date_size_generation": "UNVERIFIED",
        "publication": "NOT_ATTEMPTED",
    }
    return {**result, "candidate_sha256": fingerprint(result)}
