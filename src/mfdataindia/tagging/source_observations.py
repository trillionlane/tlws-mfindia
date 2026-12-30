"""Bounded retained-text candidate observations, never publication authority."""

import hashlib
import re
from decimal import Decimal


def kotak_page(
    raw,
    *,
    expected_text_sha256,
    original_pdf_sha256,
    physical_page,
    publisher_edition,
    exact_heading,
):
    """Extract a closed layout; caller must independently bind original/page receipt."""
    if (
        type(raw) is not bytes
        or len(raw) > 131072
        or hashlib.sha256(raw).hexdigest() != expected_text_sha256
        or not re.fullmatch("[0-9a-f]{64}", original_pdf_sha256)
        or type(physical_page) is not int
        or physical_page <= 0
        or not re.fullmatch(r"[0-9]{4}-(?:0[1-9]|1[0-2])", publisher_edition)
    ):
        raise ValueError("SOURCE_BINDING_DIFFERS")
    text = raw.decode("utf-8", errors="strict")
    if sum(line.strip().startswith(exact_heading) for line in text.splitlines()) != 1:
        raise ValueError("SOURCE_HEADING_DIFFERS")
    rows = []
    labels = ("Large Cap", "Mid Cap", "Small Cap", "Debt & Money Market")
    for label in labels:
        hits = list(re.finditer(r"^\s*" + re.escape(label) + r"\s+([0-9]+\.[0-9]+)%", text, re.M))
        if len(hits) == 1:
            m = hits[0]
            rows.append(
                {
                    "field": "market_cap_mix",
                    "dimension": label,
                    "role": "fund",
                    "value": m.group(1),
                    "unit": "PERCENT",
                    "quote": m.group(0).strip(),
                }
            )
    if len(rows) == 4 and sum(Decimal(r["value"]) for r in rows) != 100:
        rows = []
    for tier in (1, 2):
        hits = list(re.finditer(r"(Nifty [0-9]+ TRI) \(Tier " + str(tier) + r"\)", text))
        if len(hits) == 1:
            rows.append(
                {
                    "field": "benchmark_tiers",
                    "dimension": "tier_" + str(tier),
                    "role": "benchmark",
                    "value": hits[0].group(1),
                    "unit": "LITERAL",
                    "quote": hits[0].group(0),
                }
            )
    horizon = re.search(
        r"Ideal Investments Horizon[\s\S]{0,1000}?\n\s*([0-9]+) years & above", text
    )
    if horizon:
        rows.append(
            {
                "field": "stated_horizon",
                "dimension": "minimum",
                "role": "stated",
                "value": horizon.group(1),
                "unit": "YEARS",
                "comparator": "at_least",
                "quote": horizon.group(1) + " years & above",
            }
        )
    has_default = "Data as on 30th September, 2026 unless" in text
    for row in rows:
        row.update(
            original_pdf_sha256=original_pdf_sha256,
            extraction_sha256=expected_text_sha256,
            physical_page=physical_page,
            publisher_edition=publisher_edition,
            reporting_date="2026-09-30"
            if has_default and row["field"] == "market_cap_mix"
            else None,
            status="candidate" if has_default and row["field"] == "market_cap_mix" else "held-date",
            source_chain_status="ORIGINAL_TO_TEXT_RECEIPT_REQUIRED",
            publication_permitted=False,
        )
        if row["quote"] not in text:
            raise ValueError("SOURCE_QUOTE_DIFFERS")
    return rows
