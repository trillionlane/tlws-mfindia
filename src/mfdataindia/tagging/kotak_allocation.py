"""Three enrolled Kotak allocation pages; no generic issuer/layout enrollment."""

import hashlib
import json
import re

PDF_SHA = "f61dfb6e4fa6b5f63c3785d18b44d7b7fc50630be6f96983dedc0f694d142462"
PROFILES = {
    9: (
        "07a86ef556718f48ce88d8a64158078fd2a52e16ca1b1e1624792b169a9cb995",
        "77becf787991896945bb7592326d5d303be8fbd33144026eea1cfb756e9b332b",
        "0c27fffe3d77b922fe1e53633f08e08567e7e88806ed18a16218091e94fb50be",
    ),
    10: (
        "27d8650a952726a52a8f35df06359293d2a2a5ae46e252bb68afaeb8766a18c1",
        "fc04bc274fb979a6255451bd254d6103b5dbd773262033fe131fb36216cce5b5",
        "0fad4dda07be202552a19276d212cab1c8ad42e80adaa1b8d058ac7f14c13397",
    ),
    12: (
        "589f02707b2a7615b36619962f5664c5a7f9dae9e498eeed572f9bde128fccdc",
        "b9a195afeff2805ca39dfb7d63ca0560edce70079e5b830409236d43d3d6b5a9",
        "03df04afa1d13dd04ededb7ef8a4b14ee1f1b9691e3f236be28cdab5d264a692",
    ),
}
LABELS = ("Large Cap", "Mid Cap", "Small Cap", "Debt & Money Market")
DATE_LINE = "Data as on 30th September, 2026 unless"


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _layout(text, heading, *, page12_date=False):
    """Pure layout primitive. Only verify() supplies enrollment authority."""
    lines = text.splitlines(keepends=True)
    left = [line[:68].strip() for line in lines]
    heading_hits = [i for i, value in enumerate(left) if value == heading]
    starts = [i for i, value in enumerate(left) if value == "Market Capitalisation*"]
    ends = [i for i, value in enumerate(left) if value == "*% of Net Asset"]
    dates = [i for i, value in enumerate(left) if value == DATE_LINE]
    if (
        len(heading_hits) != 1
        or heading_hits[0] >= 35
        or len(starts) != 1
        or len(ends) != 1
        or not heading_hits[0] < starts[0] < ends[0] <= starts[0] + 12
        or len(dates) != 1
        or dates[0] <= ends[0]
    ):
        return []
    if page12_date:
        # Exact enrolled page12 spacing, never a general date-window extension.
        suffixes = [i for i, value in enumerate(left) if value == "otherwise specified."]
        if dates[0] != 126 or suffixes != [139] or any(left[127:139]):
            return []
    else:
        following = [v for v in left[dates[0] + 1 : dates[0] + 5] if v]
        if not following or following[0] != "otherwise specified.":
            return []
    found = {}
    for i in range(starts[0] + 1, ends[0]):
        if not left[i]:
            continue
        hits = [
            (label, re.fullmatch(re.escape(label) + r"\s+([0-9]+\.[0-9]{2})%", left[i]))
            for label in LABELS
        ]
        hits = [(label, match) for label, match in hits if match]
        if len(hits) != 1 or hits[0][0] in found:
            return []
        label, match = hits[0]
        value = match.group(1)
        hundredths = int(value.replace(".", ""))
        if not 0 <= hundredths <= 10000:
            return []
        found[label] = (i, value, hundredths)
    if set(found) != set(LABELS) or sum(v[2] for v in found.values()) != 10000:
        return []

    def span(i, quote):
        # UTF-8 byte offsets, not layout columns or character offsets.
        begin = len("".join(lines[:i]).encode()) + len(lines[i][: lines[i].index(quote)].encode())
        return [begin, begin + len(quote.encode())]

    witnesses = {
        "heading": span(heading_hits[0], heading),
        "table_header": span(starts[0], "Market Capitalisation*"),
        "fund_net_asset_basis": span(ends[0], "*% of Net Asset"),
        "page_default_date": span(dates[0], DATE_LINE),
        "column_range": [0, 68],
        "date_scope": "page-default-for-this-fund-allocation-no-override-in-enrolled-bytes",
    }
    return [
        {
            "field": "market_cap_mix",
            "dimension": label,
            "role": "fund",
            "value": found[label][1],
            "unit": "PERCENT",
            "reporting_date": "2026-09-30",
            "quote": left[found[label][0]],
            "status": "candidate",
            "witness": dict(witnesses, value_row=span(found[label][0], left[found[label][0]])),
            "publication_permitted": False,
        }
        for label in LABELS
    ]


def verify(page):
    """Hold unless exact original, page bytes, heading and full-family binding match."""
    if type(page) is not dict:
        return []
    try:
        if (
            type(page.get("page")) is not int
            or page["page"] not in PROFILES
            or page.get("pdf_sha256") != PDF_SHA
            or page.get("edition") != "2026-10"
            or page.get("mapping_state") != "FAMILY_VERIFIED"
            or type(page.get("text")) is not str
            or len(page["text"].encode()) > 65536
            or type(page.get("scheme_label")) is not str
            or type(page.get("codes")) is not list
            or any(type(c) is not int for c in page["codes"])
        ):
            return []
        text_pin, heading_pin, identity_pin = PROFILES[page["page"]]
        identity = {k: page[k] for k in ("codes", "family_id", "mapping_state", "scheme_label")}
        if (
            _sha(page["text"].encode()) != text_pin
            or page.get("text_sha256") != text_pin
            or _sha(page["scheme_label"].encode()) != heading_pin
            or _sha(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode())
            != identity_pin
        ):
            return []
        return _layout(page["text"], page["scheme_label"], page12_date=page["page"] == 12)
    except (ValueError, KeyError, TypeError, UnicodeError):
        return []
