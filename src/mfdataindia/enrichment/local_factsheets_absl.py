"""Source-only evidence for three index-proven ABSL monthly factsheet pairs."""

import os
import re
from datetime import date
from pathlib import Path

from mfdataindia.enrichment import absl_expansion, monthly_facts, monthly_pdf, pdf_security_v3
from mfdataindia.enrichment import local_factsheets as v1
from mfdataindia.review.policy import fingerprint

VERSION = "local-factsheet-evidence-absl-v2"
WINDOW = (14, 21)
DETAIL_PAGES = (14, 17, 20)
INDEX_PAGE = 2
PADDING = {16, 19}
DATE = r"[A-Za-z]+ [0-9]{1,2},\s*[0-9]{4}"
SHA256 = r"[a-f0-9]{64}"


def composition():
    decoder = Path(monthly_pdf.__file__)
    worker = decoder.with_name("_monthly_pdf_worker.py")
    paths = [
        Path(module.__file__) for module in (v1, absl_expansion, monthly_facts, pdf_security_v3)
    ]
    contract = {
        "version": VERSION,
        "implementation_sha256": v1.digest(Path(__file__).read_bytes()),
        "module_sha256": {
            path.name: v1.digest(path.read_bytes()) for path in [*paths, decoder, worker]
        },
        "dependency": pdf_security_v3.dependency_contract(),
        "decoder_engine_sha256": v1.digest(decoder.read_bytes() + worker.read_bytes()),
        "decoder_policy_sha256": fingerprint(monthly_pdf.policy()),
        "window": list(WINDOW),
    }
    return {**contract, "composition_sha256": fingerprint(contract)}


def _plan(ref, contract):
    plan = v1._json(v1.pinned(ref))
    v1._shape(plan, "version composition_sha256 original index reporting_date document_pages pairs")
    if (
        plan["version"] != VERSION
        or plan["composition_sha256"] != contract["composition_sha256"]
        or type(plan["document_pages"]) is not int
        or not WINDOW[1] <= plan["document_pages"] <= monthly_pdf.policy()["maximum_pages"]
        or not isinstance(plan["pairs"], list)
        or len(plan["pairs"]) != len(DETAIL_PAGES)
        or not isinstance(plan["reporting_date"], str)
        or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", plan["reporting_date"])
    ):
        raise v1.Invalid("exact ABSL selection and composition pins required")
    date.fromisoformat(plan["reporting_date"])
    headings = set()
    for item, number in zip(plan["pairs"], DETAIL_PAGES, strict=True):
        v1._shape(item, "heading detail_page changes_page detail_sha256 changes_sha256")
        if (
            item["detail_page"] != number
            or type(item["detail_page"]) is not int
            or item["changes_page"] != number + 1
            or type(item["changes_page"]) is not int
            or not isinstance(item["heading"], str)
            or not re.fullmatch(r"Aditya Birla Sun Life [^\r\n]{1,140} Fund", item["heading"])
            or item["heading"].casefold() in headings
            or any(
                not isinstance(item[key], str) or not re.fullmatch(SHA256, item[key])
                for key in ("detail_sha256", "changes_sha256")
            )
        ):
            raise v1.Invalid("exact ordered ABSL pairs and page-text pins required")
        headings.add(item["heading"].casefold())
    return plan


def _page(page, number):
    v1._shape(page, "page text text_hash")
    if (
        type(page["page"]) is not int
        or page["page"] != number
        or not isinstance(page["text"], str)
        or page["text_hash"] != v1.digest(page["text"].encode())
    ):
        raise v1.Invalid(f"physical page or text digest differs on page {number}")
    return page


def _index(plan):
    raw = v1._json(v1.pinned(plan["index"]))
    body = {key: value for key, value in raw.items() if key != "extraction_hash"}
    if (
        raw["source_hash"] != plan["original"]["sha256"]
        or raw["document_pages"] != plan["document_pages"]
        or raw["extraction_hash"] != fingerprint(body)
    ):
        raise v1.Invalid("retained index is not bound to the exact original")
    pages = [page for page in raw["pages"] if page["page"] == INDEX_PAGE]
    if len(pages) != 1:
        raise v1.Invalid("exactly one retained index page required")
    index = _page(pages[0], INDEX_PAGE)
    lines = index["text"].splitlines()
    if lines.count("INDEX") != 1:
        raise v1.Invalid("explicit ABSL index heading required")
    rows = []
    for pair in plan["pairs"]:
        prefix = pair["heading"].upper() + " "
        matches = [line for line in lines if line.startswith(prefix)]
        if matches != [prefix + str(pair["detail_page"])]:
            raise v1.Invalid("index row is missing, ambiguous or points to a different detail")
        rows.extend(matches)
    return {
        "page": index,
        "rows": rows,
        "extraction_sha256": raw["extraction_hash"],
        "extractor_version": raw["extractor_version"],
    }


def _pair(detail, changes, item, reporting_date):
    detail_lines = detail["text"].splitlines()
    change_lines = changes["text"].splitlines()
    heading = item["heading"]

    def headings(lines):
        return [
            {"line": number, "text": line}
            for number, line in enumerate(lines, 1)
            if re.fullmatch(r"Aditya Birla Sun Life .+ Fund", line)
        ]

    detail_headings = headings(detail_lines)
    change_headings = headings(change_lines)
    # The parser-facing date comes from a field label on the same detail, not the edition.
    context = re.findall(rf"(?m)^NAV as on ({DATE})[^\S\n]*$", detail["text"])
    if (
        not detail_headings
        or {row["text"] for row in detail_headings} != {heading}
        or [row["text"] for row in change_headings] != [heading]
        or not change_lines[0].startswith("Major Changes w.r.t previous month")
        or detail_lines[-1] != str(detail["page"])
        or change_lines[-1] != str(changes["page"])
        or len(context) != 1
        or monthly_facts.english_date(context[0]) != reporting_date
    ):
        raise v1.Invalid("same-fund detail, changes and reporting context required")
    month = context[0].split()[0] + " " + reporting_date[:4]
    month_lines = [line for line in change_lines if re.fullmatch(r"[A-Za-z]+ [0-9]{4}", line)]
    if month_lines != [month] or detail_lines.count(month) != 1:
        raise v1.Invalid("same-fund reporting month missing or contradictory")
    aum_dates = re.findall(rf"(?m)^AUM as on ({DATE})(?= )", detail["text"])
    if any(monthly_facts.english_date(value) != reporting_date for value in aum_dates):
        raise v1.Invalid("closing AUM date conflicts with the detail context")
    profile = absl_expansion.detail_pages({"pages": [detail, changes], "source_hash": ""})
    if len(profile) != 1 or profile[0]["name"] != heading:
        raise v1.Invalid("pure ABSL parser identifies a different or unsupported detail")
    return {"detail": detail_headings, "changes": change_headings}


def _regular_corroboration(text):
    """Check that the pure parser's Regular row belongs to the labelled expense table."""
    block = re.findall(
        r"(?m)^Changes in Expense Ratio of the scheme\nChange in Previous Month Current Month\n"
        r"Direct [0-9.]+% [0-9.]+%\n(Regular [0-9.]+% [0-9.]+%)$",
        text,
    )
    return len(block) == 1 and len(re.findall(r"(?m)^Regular ", text)) == 1


def _observe(extraction, plan):
    pages = extraction["pages"]
    if (
        extraction["source_hash"] != plan["original"]["sha256"]
        or extraction["document_pages"] != plan["document_pages"]
        or extraction["whole_document_coverage"] is not False
        or len(pages) != WINDOW[1] - WINDOW[0] + 1
    ):
        raise v1.Invalid("ABSL decoder source, page count or coverage differs")
    by_page = {
        n: _page(page, n) for n, page in zip(range(WINDOW[0], WINDOW[1] + 1), pages, strict=True)
    }
    selections, candidates, worklist = [], [], []
    reporting_date = plan["reporting_date"]
    for item in plan["pairs"]:
        detail = by_page[item["detail_page"]]
        changes = by_page[item["changes_page"]]
        for role, page in (("detail", detail), ("changes", changes)):
            if page["text_hash"] != item[role + "_sha256"]:
                raise v1.Invalid(
                    f"historical text differs on page {page['page']}: {page['text_hash']}"
                )
        headings = _pair(detail, changes, item, reporting_date)
        selection = {
            "heading": item["heading"],
            "physical_pages": [detail["page"], changes["page"]],
            "heading_occurrences": headings,
            "role": "CONTROL" if detail["page"] == DETAIL_PAGES[0] else "SOURCE_CANDIDATE",
        }
        selections.append(selection)
        if selection["role"] == "CONTROL":
            continue
        common = {
            "issuer": absl_expansion.AMC,
            "source_scheme": item["heading"],
            "book_sha256": extraction["source_hash"],
            "pages": [
                {"page": page["page"], "text_hash": page["text_hash"]} for page in (detail, changes)
            ],
        }
        values = absl_expansion.fields(
            {"scheme_name": item["heading"]},
            detail["text"],
            changes["text"],
            as_of=reporting_date,
            regular_ber_allowed=_regular_corroboration(changes["text"]),
        )
        for field in (*v1.FIELDS, "average_aum"):
            value = values.get(field)
            if not value or value["status"] != "accepted":
                worklist.append(
                    {
                        **common,
                        "field": field,
                        "reason": (value or {}).get("reason") or "unsupported_by_pure_parser",
                    }
                )
                continue
            raw = value["raw_value"]
            anchor = re.search(
                r"\s+".join(map(re.escape, raw.split())),
                changes["text"] if field == "risk_level" else detail["text"],
            )
            if not anchor:
                worklist.append({**common, "field": field, "reason": "literal_evidence_missing"})
                continue
            candidate = {
                **common,
                **{key: val for key, val in value.items() if key != "status"},
                "field": field,
                "raw_witness": anchor.group(),
                "status": "source_candidate",
                "canonical_identity": "UNRESOLVED",
                "publication_allowed": False,
            }
            candidates.append({**candidate, "id": v1.digest(v1.encoded(candidate))})
        worklist.append({**common, "reason": "issuer_to_variant_identity_unresolved"})
    return selections, candidates, worklist


def _write(output, name, value):
    data = v1.encoded(value)
    with os.fdopen(
        os.open(output / name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
    ) as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    return {"sha256": v1.digest(data), "bytes": len(data)}


def run(plan_ref, output):
    """Reserve one private output, preserve the unfiltered decoder receipt, then interpret."""
    output = Path(output)
    if os.path.lexists(output):
        raise FileExistsError("create-only local output already exists")
    contract = composition()
    plan = _plan(plan_ref, contract)
    original = v1.pinned(plan["original"], monthly_pdf.policy()["maximum_source_bytes"])
    index = _index(plan)
    pdf_security_v3.require_runtime()
    output.mkdir(mode=0o700, exist_ok=False)
    extraction = monthly_pdf.extract(original, start=WINDOW[0], end=WINDOW[1])
    pdf_security_v3.admit_extraction(
        extraction,
        dependency=contract["dependency"],
        engine_hash=contract["decoder_engine_sha256"],
        policy_hash=contract["decoder_policy_sha256"],
    )
    raw = _write(output, "raw-extraction.json", extraction)
    selections, candidates, worklist = _observe(extraction, plan)
    outputs = {
        "manifest.json": {
            "version": VERSION,
            "plan": plan_ref,
            "source": plan["original"],
            "index_source": plan["index"],
            "composition": contract,
        },
        "evidence.json": {
            "retained_index": index,
            "raw_extraction": {"name": "raw-extraction.json", **raw},
            "page_roles": {
                str(page): "UNSELECTED_PADDING" if page in PADDING else "SELECTED"
                for page in range(WINDOW[0], WINDOW[1] + 1)
            },
            "selected_pairs": selections,
        },
        "candidates.json": candidates,
        "worklists.json": worklist,
        "latest-source-fields.json": v1.dated_latest(candidates),
        "summary.json": {
            "version": VERSION,
            "decoded_physical_pages": len(extraction["pages"]),
            "selected_detail_and_changes_pages": 2 * len(selections),
            "source_candidates": len(candidates),
            "canonical_links": 0,
            "accepted_head_comparison": "UNAVAILABLE_NO_PINNED_ACCEPTED_HEAD",
            "publication_allowed": False,
        },
    }

    pins = {"raw-extraction.json": raw}
    for name, result in outputs.items():
        pins[name] = _write(output, name, result)
    _write(output, "COMPLETE.json", {"version": VERSION, "complete": True, "outputs": pins})
    return outputs["summary.json"]
