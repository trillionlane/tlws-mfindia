"""Add one pinned Kotak layout book to frozen local factsheet v1 evidence."""

import os
import re
from collections import Counter
from datetime import datetime
from decimal import Decimal
from pathlib import Path

from mfdataindia.review.policy import fingerprint

from mfdataindia.enrichment import (
    absl_expansion,
    kotak_book,
    layout_book_pdf,
    layout_book_pdf_v4,
    monthly_facts,
    pdf_security_v3,
)
from mfdataindia.enrichment import (
    local_factsheets as v1,
)

VERSION = "local-factsheet-evidence-kotak-v2"
PROFILE = "KOTAK_V4"
SELECTED = "KOTAK_V4_SELECTED_PAGES"
SELECTION = "first_three_structurally_supported_physical_pages_in_order"
OUTPUTS = {
    "manifest.json",
    "evidence.json",
    "candidates.json",
    "worklists.json",
    "latest-source-fields.json",
    "summary.json",
}
BER_FOOTNOTE = re.compile(
    r"expense\s+ratio\s+disclosed\s+above\s+represents\s+the\s+Base\s+Expense\s+Ratio\s*\(BER\)",
    re.IGNORECASE,
)


def composition():
    decoder = Path(layout_book_pdf_v4.__file__)
    worker = decoder.with_name("_layout_book_pdf_worker_v4.py")
    security = Path(pdf_security_v3.__file__)
    sources = {path.name: path.read_bytes() for path in (decoder, worker, security)}
    historical = (kotak_book, layout_book_pdf, absl_expansion, monthly_facts)
    policy = layout_book_pdf_v4.policy("kotak")
    contract = {
        "version": VERSION,
        "issuer": kotak_book.AMC,
        "profile": PROFILE,
        "selection_rule": SELECTION,
        "implementation_sha256": v1.digest(Path(__file__).read_bytes()),
        "base_intake_sha256": v1.digest(Path(v1.__file__).read_bytes()),
        "decoder_policy": policy,
        "decoder_policy_sha256": fingerprint(policy),
        "decoder_engine_sha256": v1.digest(b"".join(sources.values())),
        "decoder_modules": {
            name: v1.digest(content) for name, content in sources.items()
        },
        "pure_modules": {
            module.__name__: v1.digest(Path(module.__file__).read_bytes())
            for module in historical
        },
        "historical_pure_policy_sha256": fingerprint(kotak_book.policy()),
        "dependency_contract": pdf_security_v3.dependency_contract(),
    }
    return {**contract, "composition_sha256": fingerprint(contract)}


def read_plan(register_ref, plan_ref):
    plan = v1._json(v1.pinned(plan_ref))
    v1._shape(
        plan, "version register_sha256 base_plan profile issuer source observed_on"
    )
    source = plan["source"]
    v1._shape(source, "path bytes sha256")
    if (
        plan["version"] != VERSION
        or plan["register_sha256"] != register_ref["sha256"]
        or plan["profile"] != PROFILE
        or plan["issuer"] != kotak_book.AMC
        or type(source["path"]) is not str
        or type(source["bytes"]) is not int
        or type(source["sha256"]) is not str
        or not re.fullmatch(r"[a-f0-9]{64}", source["sha256"])
        or type(plan["observed_on"]) is not str
        or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", plan["observed_on"])
    ):
        raise v1.Invalid("exact Kotak composition plan and source pin required")
    return plan, datetime.fromisoformat(plan["observed_on"])


def exact_extraction(content, source, contract):
    extraction = layout_book_pdf_v4.extract(content, profile="kotak")
    pdf_security_v3.admit_extraction(
        extraction,
        dependency=contract["dependency_contract"],
        engine_hash=contract["decoder_engine_sha256"],
        policy_hash=contract["decoder_policy_sha256"],
    )
    if (
        extraction["source_hash"] != source["sha256"]
        or extraction["whole_document_semantic_coverage"] is not False
        or any(
            page["page"] != index
            or page["text_hash"] != v1.digest(page["text"].encode())
            for index, page in enumerate(extraction["pages"], 1)
        )
    ):
        raise v1.Invalid("Kotak decoder evidence binding differs")
    return extraction


def page_ref(page):
    return {key: page[key] for key in ("page", "text_hash")}


def detail_dates(detail):
    try:
        return kotak_book.reporting_dates(detail["left"])
    except ValueError:
        return set()


def observe_fields(extraction, actual, source, contract, record):
    details = sorted(
        kotak_book.detail_pages(extraction), key=lambda detail: detail["page"]["page"]
    )
    selected = details[:3]
    record.update(
        actual_source_reporting_date=actual,
        first_page=page_ref(extraction["pages"][0]),
        document_pages=extraction["document_pages"],
        selection_rule=SELECTION,
        structurally_supported_pages=len(details),
        unselected_supported_pages=len(details) - len(selected),
        unselected_physical_pages=extraction["document_pages"] - len(selected),
        selected_pages=[],
    )
    candidates, gaps = [], []
    for detail in selected:
        page = detail["page"]
        heading = re.search(
            r"(?m)^KOTAK [A-Z0-9 &()/+-]{3,180}$",
            "\n".join(detail["left"].splitlines()[:7]),
        ).group()
        aliases = sorted(detail["names"] - {kotak_book.normalize(heading)})
        dates = detail_dates(detail)
        footnote = BER_FOOTNOTE.search(page["text"])
        record["selected_pages"].append(
            {
                **page_ref(page),
                "raw_source_heading": heading,
                "normalized_aliases": aliases,
                "same_detail_reporting_dates": sorted(dates),
                "ber_footnote": footnote.group() if footnote else None,
            }
        )
        values = kotak_book.fields(detail, actual) if dates == {actual} else {}
        for field in v1.FIELDS:
            common = {
                "book_sha256": source["sha256"],
                "issuer": kotak_book.AMC,
                "source_scheme": heading,
                "normalized_aliases": aliases,
                "field": field,
                "pages": [page_ref(page)],
            }
            value = values.get(field)
            if not value or value["status"] != "accepted":
                reason = (
                    "same_fund_reporting_context_unavailable"
                    if not values
                    else (value or {}).get(
                        "reason", "pure_kotak_parser_does_not_support_TER"
                    )
                )
                gaps.append({**common, "reason": reason})
                continue
            witness = detail["left"] if field != "risk_level" else page["text"]
            raw = re.search(
                r"\s+".join(map(re.escape, value["raw_value"].split())), witness
            )
            if not raw or (field == "base_expense_ratio" and not footnote):
                gaps.append({**common, "reason": "literal_field_evidence_unavailable"})
                continue
            if field in {"aum", "base_expense_ratio"} and (
                value["unit"] != ("INR_crore" if field == "aum" else "percent")
                or not isinstance(value["value"], str)
                or not Decimal(value["value"]).is_finite()
            ):
                raise v1.Invalid("exact Kotak numeric value and unit required")
            candidate = {
                **common,
                **{key: item for key, item in value.items() if key != "status"},
                "raw_witness": raw.group(),
                "ber_footnote": footnote.group()
                if field == "base_expense_ratio"
                else None,
                "status": "source_candidate",
                "canonical_identity": "UNRESOLVED",
                "canonical_fund": None,
                "publication_allowed": False,
                "profile": PROFILE,
                "extractor_hash": extraction["engine_hash"],
                "policy_hash": extraction["policy_hash"],
                "composition_sha256": contract["composition_sha256"],
            }
            candidate["id"] = v1.digest(v1.encoded(candidate))
            candidates.append(candidate)
    return candidates, gaps


def extend_book(result, record, source, contract, observed):
    if record["v1_state"] not in {
        "MONTHLY_DECODER_BYTE_BOUND",
        "UNSUPPORTED_PROFILE_NOT_DECODED",
    }:
        return [], []
    if (
        len(record["report_claims"]) != 1
        or record["report_claims"][0]["amc"] != kotak_book.AMC
    ):
        record["state"] = "KOTAK_REPORT_ISSUER_MISSING_OR_AMBIGUOUS"
        return [], []
    limit = contract["decoder_policy"]["maximum_source_bytes"]
    if source["bytes"] > limit:
        record["state"] = "KOTAK_V4_DECODER_BYTE_BOUND"
        return [], []
    try:
        content = v1.pinned(source, limit)
    except (OSError, v1.Invalid):
        record["state"] = "KOTAK_ORIGINAL_DRIFT_OR_UNAVAILABLE"
        return [], []
    try:
        extraction = exact_extraction(content, source, contract)
    except (ValueError, RuntimeError, KeyError, TypeError):
        record["state"] = "KOTAK_V4_BOUNDED_DECODER_FAILURE"
        return [], []
    result["evidence.json"].append(
        {"book_sha256": source["sha256"], "extraction": extraction}
    )
    try:
        actual = kotak_book.period(extraction, observed)
    except ValueError:
        record["state"] = "KOTAK_FIRST_PAGE_REPORTING_DATE_UNAVAILABLE"
        return [], []
    candidates, gaps = observe_fields(extraction, actual, source, contract, record)
    record["state"] = (
        SELECTED if record["selected_pages"] else "KOTAK_NO_SUPPORTED_DETAIL"
    )
    return candidates, gaps


def prepare(register_ref, plan_ref):
    plan, observed = read_plan(register_ref, plan_ref)
    source = plan["source"]
    result = v1.prepare(register_ref, plan["base_plan"])
    manifest = result["manifest.json"]
    books = manifest["books"]
    record = next((book for book in books if book["path"] == source["path"]), None)
    if (
        record is None
        or any(record[key] != source[key] for key in source)
        or record["issuer"] != kotak_book.AMC
        or record["document_kind"] != "monthly"
        or record["profile"] is not None
    ):
        raise v1.Invalid(
            "Kotak source must match one unselected monthly v1 register entry"
        )

    contract = composition()
    record.update(v1_state=record["state"], profile=PROFILE)
    new_candidates, gaps = extend_book(result, record, source, contract, observed)
    candidates = result["candidates.json"]
    candidates.extend(new_candidates)
    if len({item["id"] for item in candidates}) != len(candidates):
        raise v1.Invalid("duplicate source candidate")
    worklists = result["worklists.json"]
    worklists.extend(gaps)
    worklists.append(
        {
            "book_path": source["path"],
            "book_sha256": source["sha256"],
            "issuer": kotak_book.AMC,
            "profile": PROFILE,
            "previous_state": record["v1_state"],
            "state": record["state"],
            "reason": "canonical_identity_unresolved"
            if record["state"] == SELECTED
            else record["state"],
        }
    )
    result["latest-source-fields.json"] = v1.dated_latest(candidates)
    manifest.update(
        version=VERSION,
        v1_implementation_sha256=manifest["implementation_sha256"],
        implementation_sha256=contract["implementation_sha256"],
        composition_plan=plan_ref,
        composition=contract,
    )
    result["summary.json"].update(
        version=VERSION,
        states=dict(sorted(Counter(book["state"] for book in books).items())),
        source_candidates=len(candidates),
        candidate_fields=dict(
            sorted(Counter(item["field"] for item in candidates).items())
        ),
        worklist_items=len(worklists),
        kotak_candidates=len(new_candidates),
        kotak_field_gaps=len(gaps),
        kotak_state=record["state"],
    )
    return result


def write_outputs(result, output):
    output = Path(output)
    output.mkdir(mode=0o700, parents=False, exist_ok=False)
    if set(result) != OUTPUTS:
        raise v1.Invalid("incomplete composition output set")

    def write(path, content):
        with path.open("xb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())

    hashes = {}
    for name in sorted(OUTPUTS):
        content = v1.encoded(result[name])
        write(output / name, content)
        hashes[name] = {"sha256": v1.digest(content), "bytes": len(content)}
    receipt = {
        "version": VERSION,
        "complete": True,
        "outputs": hashes,
        "publication_allowed": False,
    }
    pending = output / ".complete.part"
    write(pending, v1.encoded(receipt))
    os.link(pending, output / "COMPLETE.json")
    pending.unlink()
    return receipt
