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
        or original_pdf_sha256 != "f61dfb6e4fa6b5f63c3785d18b44d7b7fc50630be6f96983dedc0f694d142462"
        or type(physical_page) is not int
        or physical_page != 8
        or publisher_edition != "2026-10"
        or exact_heading != "KOTAK LARGE CAP FUND"
    ):
        raise ValueError("SOURCE_BINDING_DIFFERS")
    text = raw.decode("utf-8", errors="strict")
    if (
        sum(
            re.split(r"\s{2,}", line.strip())[0] == exact_heading
            for line in text.splitlines()
            if line.strip()
        )
        != 1
    ):
        raise ValueError("SOURCE_HEADING_DIFFERS")
    rows = []
    labels = ("Large Cap", "Mid Cap", "Small Cap", "Debt & Money Market")
    for label in labels:
        hits = list(re.finditer(r"^\s*" + re.escape(label) + r"\s+([0-9]+\.[0-9]{2})%", text, re.M))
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
    if (
        len(rows) != 4
        or any(not 0 <= Decimal(r["value"]) <= 100 for r in rows)
        or sum(int(r["value"].replace(".", "")) for r in rows) != 10000
    ):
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


def extract_registered_page(
    original, *, expected_pdf_sha256, page, tool, expected_tool_sha256, expected_text_sha256
):
    """One bounded local extraction; all expected pins need trusted composition."""
    from pathlib import Path
    import subprocess
    import tempfile
    import time
    import os

    original, tool = Path(original), Path(tool)

    def file_hash(path):
        h = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1048576), b""):
                h.update(block)
        return h.hexdigest()

    if (
        type(page) is not int
        or not 1 <= page <= 500
        or original.is_symlink()
        or tool.is_symlink()
        or not original.is_file()
        or not tool.is_file()
        or original.stat().st_size > 33554432
        or file_hash(original) != expected_pdf_sha256
        or file_hash(tool) != expected_tool_sha256
    ):
        raise ValueError("EXTRACTION_PIN_DIFFERS")
    with tempfile.TemporaryFile() as output:
        process = subprocess.Popen(
            [str(tool), "-layout", "-f", str(page), "-l", str(page), str(original), "-"],
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.DEVNULL,
        )
        start = time.monotonic()
        try:
            while process.poll() is None:
                if time.monotonic() - start > 30 or os.fstat(output.fileno()).st_size > 1048576:
                    raise ValueError("EXTRACTION_BOUND")
                time.sleep(0.01)
            if process.returncode != 0 or os.fstat(output.fileno()).st_size > 1048576:
                raise ValueError("EXTRACTION_STOP")
            output.seek(0)
            raw = output.read(1048577)
        finally:
            if process.poll() is None:
                process.kill()
            process.wait()
    if (
        file_hash(original) != expected_pdf_sha256
        or file_hash(tool) != expected_tool_sha256
        or hashlib.sha256(raw).hexdigest() != expected_text_sha256
    ):
        raise ValueError("EXTRACTION_READBACK_DIFFERS")
    return raw


def union_pages(raw, *, expected_text_sha256, original_pdf_sha256, publisher_edition):
    """Closed fund-vs-benchmark table; no NAV/AUM date inheritance."""
    if (
        type(raw) is not bytes
        or len(raw) > 262144
        or hashlib.sha256(raw).hexdigest() != expected_text_sha256
        or original_pdf_sha256 != "0904ffb21ebc305f29f1a34079df3201aa59b7c9951b037a9bbab9c4f7450d04"
        or publisher_edition != "2026-11"
    ):
        raise ValueError("UNION_SOURCE_BINDING_DIFFERS")
    pages = raw.decode("utf-8", errors="strict").split("\f")
    if pages and not pages[-1].strip():
        pages.pop()
    if len(pages) != 2 or any(
        p.splitlines()[0].strip() != "Union Active Momentum Fund" for p in pages
    ):
        raise ValueError("UNION_PAGE_HEADING_DIFFERS")
    headers = list(
        re.finditer(
            r"^Market Cap Category[ \t]+Union Active[ \t]+Nifty 500[ \t]+Top 5 Overweight[ \t]+Top 5 Underweight[ \t]*$",
            pages[0],
            re.M,
        )
    )
    ends = list(re.finditer(r"^Wtd Avg Market Capitalisation\b", pages[0], re.M))
    if len(headers) != 1 or len(ends) != 1 or ends[0].start() <= headers[0].end():
        table = ""
    else:
        table = pages[0][headers[0].end() : ends[0].start()]
    rows = []
    for label, field in [
        ("Large Cap", "market_cap_mix"),
        ("Mid Cap", "market_cap_mix"),
        ("Small Cap", "market_cap_mix"),
        ("Top 10 Holdings", "portfolio_concentration"),
    ]:
        matches = list(
            re.finditer(
                r"^" + re.escape(label) + r"\s+([0-9]+\.[0-9]{2})%\s+([0-9]+\.[0-9]{2})%",
                table,
                re.M,
            )
        )
        if (
            len(matches) == 1
            and 0 <= Decimal(matches[0].group(1)) <= 100
            and 0 <= Decimal(matches[0].group(2)) <= 100
        ):
            m = matches[0]
            rows.append(
                {
                    "field": field,
                    "dimension": label,
                    "role": "fund",
                    "value": m.group(1),
                    "benchmark_value_not_fund": m.group(2),
                    "unit": "PERCENT",
                    "quote": m.group(0),
                    "physical_page": 29,
                }
            )
    counts = list(re.finditer(r"^No\. of Stocks\s+([0-9]+)\s+([0-9]+)", table, re.M))
    if len(counts) == 1:
        m = counts[0]
        rows.append(
            {
                "field": "portfolio_concentration",
                "dimension": "stock_count",
                "role": "fund",
                "value": m.group(1),
                "benchmark_value_not_fund": m.group(2),
                "unit": "COUNT",
                "quote": m.group(0),
                "physical_page": 29,
            }
        )
    method = re.search(r"selected, weighted and rebalanced using ([a-z ]+)\.", pages[1])
    if method:
        rows.append(
            {
                "field": "selection_method",
                "dimension": "selection_weighting_rebalancing",
                "role": "stated",
                "value": method.group(0),
                "unit": "LITERAL",
                "quote": method.group(0),
                "physical_page": 30,
            }
        )
    for row in rows:
        row.update(
            original_pdf_sha256=original_pdf_sha256,
            extraction_sha256=expected_text_sha256,
            publisher_edition=publisher_edition,
            reporting_date=None,
            status="held-date",
            source_chain_status="ORIGINAL_TO_TEXT_RECEIPT_REQUIRED",
            publication_permitted=False,
        )
        if row["quote"] not in pages[row["physical_page"] - 29]:
            raise ValueError("UNION_QUOTE_DIFFERS")
    return rows
