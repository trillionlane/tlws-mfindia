"""Exact Franklin physical7 candidate only; no model/runtime/publication enrollment."""

import hashlib
import json
import re

PDF = "6661635c84687ee63b8f9a19af7239cbd13012531806543c21e013869376bf37"
TEXT = "43b3caa4aec35d9805b64667d0a491a98f264abb18dd1d65418b2c9f174637a0"
IDENTITY = "99ccab4eb3e0cf1f5e63128f94879686e1f1e97127eff32689cd37da3c64dcba"
HEADING = "Franklin India Flexi Cap Fund"
DATE = "Portfolio Details as on 31 December 2025"


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _layout(text):
    lines = text.splitlines()
    headings = [
        i
        for i, line in enumerate(lines)
        if line.startswith("    Scheme Name") and line[167:196] == HEADING
    ]
    dates = [i for i, line in enumerate(lines) if line.strip() == DATE]
    rows = [i for i, line in enumerate(lines) if line.startswith("Top 10 Holdings %")]
    if (
        len(headings) != 1
        or len(dates) != 1
        or len(rows) != 1
        or not headings[0] < dates[0] < rows[0] <= dates[0] + 3
    ):
        return []
    row = lines[rows[0]]
    cells = list(re.finditer(r"(?<!\S)[0-9]+\.[0-9]{2}(?!\S)", row))
    if len(cells) != 8 or not all(0 <= int(m.group().replace(".", "")) <= 10000 for m in cells):
        return []
    target = cells[3]
    if not 167 <= target.start() < 200:
        return []
    return [
        {
            "field": "portfolio_concentration",
            "dimension": "top_10_holdings",
            "role": "fund",
            "value": target.group(),
            "unit": "PERCENT",
            "reporting_date": "2025-12-31",
            "publisher_edition": None,
            "quote": row,
            "column_index": 3,
            "denominator": None,
            "hold_reason": "DENOMINATOR_UNRESOLVED",
            "field_certified": False,
            "status": "held-denominator",
            "publication_permitted": False,
        }
    ]


def verify(raw, *, issuer, original_sha256, physical_page, codes, family_id):
    identity = json.dumps(
        {"codes": codes, "family_id": family_id}, sort_keys=True, separators=(",", ":")
    ).encode()
    if (
        issuer != "Franklin Templeton Mutual Fund"
        or original_sha256 != PDF
        or type(physical_page) is not int
        or physical_page != 7
        or type(raw) is not bytes
        or len(raw) > 65536
        or sha(raw) != TEXT
        or type(codes) is not list
        or any(type(c) is not int for c in codes)
        or sha(identity) != IDENTITY
    ):
        return []
    return _layout(raw.decode("utf-8"))
