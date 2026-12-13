"""Opt-in SBI primary benchmark evidence from pinned retained text."""

import csv
import io
import os
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from mfdataindia.review.policy import fingerprint

from mfdataindia.enrichment import (
    absl_expansion,
    monthly_facts,
    monthly_pdf,
    pdf_security_v3,
    sbi_book,
)
from mfdataindia.enrichment import (
    local_factsheets as v1,
)

VERSION = "local-sbi-primary-benchmark-evidence-v1"
OUTPUTS = {"manifest.json", "benchmark-observations.json", "worklists.json"}
V1_OUTPUTS = {
    "manifest.json",
    "evidence.json",
    "candidates.json",
    "worklists.json",
    "latest-source-fields.json",
    "summary.json",
}
GRAMMAR = {
    "primary_attempt": r"^[ \t]*Benchmark[ \t]+Index(?=[ \t:]|$)",
    "primary": r"Benchmark Index[ \t]*:[ \t]*(.+)",
    "name": r"[A-Za-z0-9 \t&()./+\-]+",
    "inline_tri": r"(.+)[ \t]+(?:TRI|\(TRI\))",
    "wrap": r"[0-9]{1,3}:[0-9]{1,3}:[0-9]{1,3}[ \t]+TRI",
    "preceding_layout": ["Date of Inception / :", "Allotment"],
    "optional_preceding_marker": "NAV :",
    "preceding_date_shape": r"[0-9]{2}/[0-9]{2}/[0-9]{4}",
    "objective_boundary": "Investment Objective:",
    "performance_boundary": "Past Performance is not an indicator or guarantee of future results",
    "maximum_value_characters": 250,
}
INDEX_ITEM = re.compile(r".*?\b(?P<heading>SBI .+?)[ \t]+(?P<number>[0-9]{2,3})[ \t]*")
CHANGES = re.compile(
    r"Major Changes w\.r\.t previous month(?:[ \t]+[–-])?", re.IGNORECASE
)


def require(condition, reason):
    if not condition:
        raise v1.Invalid(reason)


def read_json(ref):
    return v1._json(v1.pinned(ref))


def file_hash(path):
    return v1.digest(path.read_bytes())


def implementation(cli):
    module = Path(__file__)
    decoder = Path(monthly_pdf.__file__)
    worker = decoder.with_name("_monthly_pdf_worker.py")
    helpers = [
        v1,
        sbi_book,
        absl_expansion,
        monthly_facts,
        monthly_pdf,
        pdf_security_v3,
    ]
    return {
        "version": VERSION,
        "module_sha256": file_hash(module),
        "cli_sha256": file_hash(cli),
        "helper_sha256": {
            helper.__name__: file_hash(Path(helper.__file__)) for helper in helpers
        },
        "worker_sha256": file_hash(worker),
        "lockfile_sha256": file_hash(cli.resolve().parents[1] / "uv.lock"),
        "python_version": sys.version.split()[0],
        "platform": sys.platform,
        "grammar_sha256": fingerprint(GRAMMAR),
        "decoder_engine_sha256": v1.digest(decoder.read_bytes() + worker.read_bytes()),
        "decoder_policy_sha256": fingerprint(monthly_pdf.policy()),
        "pdf_dependency_contract": pdf_security_v3.dependency_contract(),
    }


def registered_inputs(register, original):
    require(
        isinstance(register, dict) and isinstance(register.get("files"), list),
        "register schema",
    )
    entries = [item for item in register["files"] if item["dataset"] == "FACTSHEETS"]
    books = [item for item in entries if item["path"].endswith(".pdf")]
    reports = [item for item in entries if item["path"].endswith(".csv")]
    matches = [item for item in books if item["path"] == original["path"]]
    require(
        1 <= len(books) <= 100
        and len(reports) == len(matches) == 1
        and len(entries) == len(books) + 1
        and len({b["path"] for b in books}) == len(books),
        "register original or report is ambiguous",
    )
    require(
        all(matches[0][key] == value for key, value in original.items()),
        "register original drift",
    )
    return books, {key: reports[0][key] for key in original}


def lineage(plan, contract, books, report_ref):
    refs = plan["lineage"]
    v1._shape(refs, "receipt manifest evidence")
    receipt = read_json(refs["receipt"])
    v1._shape(receipt, "version complete publication_allowed outputs")
    require(
        receipt["version"] == v1.VERSION
        and receipt["complete"] is True
        and receipt["publication_allowed"] is False
        and set(receipt["outputs"]) == V1_OUTPUTS,
        "v1 completion binding",
    )
    for key in ("manifest", "evidence"):
        require(
            receipt["outputs"][key + ".json"]
            == {name: refs[key][name] for name in ("bytes", "sha256")},
            "v1 completion output drift",
        )
    manifest = read_json(refs["manifest"])
    v1._shape(
        manifest,
        "version books dependency_contract evidence implementation_sha256 parser_hashes plan register report",
    )
    require(
        manifest["version"] == v1.VERSION
        and manifest["register"] == plan["register"]
        and manifest["report"] == report_ref
        and manifest["implementation_sha256"] == contract["helper_sha256"][v1.__name__]
        and manifest["parser_hashes"]["SBI"]
        == contract["helper_sha256"][sbi_book.__name__]
        and manifest["dependency_contract"] == contract["pdf_dependency_contract"],
        "v1 manifest binding",
    )
    v1_plan = read_json(manifest["plan"])
    require(
        v1_plan["register_sha256"] == plan["register"]["sha256"]
        and v1_plan["evidence"] == manifest["evidence"],
        "v1 selection binding",
    )
    original = plan["original"]
    decision = v1._plan(v1_plan, books)[original["path"]]
    require(
        decision["issuer"] == sbi_book.AMC and decision["profile"] == "SBI",
        "v1 SBI issuer or profile differs",
    )
    matched = [item for item in manifest["books"] if item["path"] == original["path"]]
    require(len(matched) == 1, "v1 original lineage ambiguous")
    book = matched[0]
    report_bytes = v1.pinned(report_ref)
    rows = list(csv.DictReader(io.StringIO(report_bytes.decode("utf-8-sig"))))
    claims = [row for row in rows if row.get("file") == original["path"]]
    require(
        1 <= len(rows) <= 100
        and len(claims) == 1
        and claims[0].get("amc") == sbi_book.AMC
        and claims == book["report_claims"]
        and all(book[key] == value for key, value in original.items())
        and book["issuer"] == sbi_book.AMC
        and book["profile"] == "SBI"
        and book["document_kind"] == "monthly"
        and book["windows"] == decision["windows"]
        and book["observed_sha256"] == original["sha256"]
        and book["observed_bytes"] == original["bytes"],
        "v1 observed source or issuer claim differs",
    )
    evidence = read_json(refs["evidence"])
    require(
        isinstance(evidence, list) and 1 <= len(evidence) <= 16,
        "v1 retained evidence bound",
    )
    return decision["windows"], [
        row["extraction"]
        for row in evidence
        if row["book_sha256"] == original["sha256"]
    ]


def bind_extraction(extraction, original, contract, limits):
    v1._shape(
        extraction,
        "source_hash policy_hash extractor_version engine_hash document_pages whole_document_coverage pages extraction_hash",
    )
    count, pages = extraction["document_pages"], extraction["pages"]
    require(
        extraction["source_hash"] == original["sha256"]
        and extraction["whole_document_coverage"] is False
        and type(count) is int
        and 1 <= count <= limits["maximum_pages"]
        and isinstance(pages, list)
        and 1 <= len(pages) <= 8,
        "retained extraction source or page bound",
    )
    for page in pages:
        v1._shape(page, "page text text_hash")
        require(
            type(page["page"]) is int
            and 1 <= page["page"] <= count
            and isinstance(page["text"], str)
            and len(page["text"]) <= limits["maximum_page_characters"]
            and v1.digest(page["text"].encode()) == page["text_hash"],
            "retained physical page or text hash differs",
        )
    require(
        [p["page"] for p in pages]
        == list(range(pages[0]["page"], pages[-1]["page"] + 1))
        and sum(len(p["text"]) for p in pages) <= limits["maximum_total_characters"],
        "retained ordinal or text bound",
    )
    pdf_security_v3.admit_extraction(
        extraction,
        dependency=contract["pdf_dependency_contract"],
        engine_hash=contract["decoder_engine_sha256"],
        policy_hash=contract["decoder_policy_sha256"],
    )
    return {p["page"]: p for p in pages}


def printed_page(page):
    head = page["text"].split("\n", 1)[0].strip(" \t\r")
    return int(head) if re.fullmatch(r"[0-9]{1,3}", head) else None


def indexed_selection(ref, original, count, retained):
    inventory = read_json(ref)
    require(
        isinstance(inventory["pdfs"], list) and 1 <= len(inventory["pdfs"]) <= 100,
        "index inventory bound",
    )
    records = [row for row in inventory["pdfs"] if row["path"] == original["path"]]
    require(
        len(records) == 1
        and all(records[0][key] == value for key, value in original.items())
        and records[0]["pages"] == count,
        "index original or page count differs",
    )
    prefix = records[0]["first_two_pages_text"]
    require(
        isinstance(prefix, list)
        and len(prefix) == 2
        and isinstance(prefix[1], str)
        and len(prefix[1]) < 16000,
        "retained second-page index bound",
    )
    lines = prefix[1].splitlines()
    require(
        lines[:2] == ["INDEX", "Category Scheme Name No."],
        "retained second-page index header differs",
    )
    entries = []
    for number, line in enumerate(lines, 1):
        if not re.search(r"\bSBI ", line):
            continue
        match = INDEX_ITEM.fullmatch(line)
        if match is None:
            return {}, {
                "reason": "index_heading_location_ambiguous",
                "line": number,
                "literal": line,
            }
        entries.append(
            {
                "line": number,
                "literal": line,
                "printed": int(match["number"]),
                "heading": sbi_book.normalize(match["heading"]),
            }
        )
    headings = Counter(entry["heading"] for entry in entries)
    numbers = [entry["printed"] for entry in entries]
    if not retained or numbers != sorted(set(numbers)):
        return {}, {
            "reason": "printed_index_order_or_anchors_unavailable",
            "occurrences": entries,
        }
    anchors = []
    for pages, details in retained:
        for number, (name, _, reason) in details.items():
            matching = [e for e in entries if e["heading"] == sbi_book.normalize(name)]
            if (
                reason is None
                and len(matching) == 1
                and matching[0]["printed"] == printed_page(pages[number])
            ):
                anchors.append(
                    {
                        "entry": matching[0],
                        "physical": number,
                        "text_hash": pages[number]["text_hash"],
                    }
                )
    offsets = {a["physical"] - a["entry"]["printed"] for a in anchors}
    if len({a["entry"]["heading"] for a in anchors}) < 2 or len(offsets) != 1:
        return {}, {
            "reason": "printed_to_physical_offset_unproved",
            "anchors": anchors,
            "occurrences": entries,
        }
    (offset,) = offsets
    last = max(max(pages) for pages, _ in retained)
    if any(
        printed_page(page) != number - offset
        for pages, _ in retained
        for number, page in pages.items()
    ):
        return {}, {
            "reason": "retained_printed_labels_disagree",
            "anchors": anchors,
            "occurrences": entries,
        }
    following = [e for e in entries if e["printed"] + offset > last][:2]
    if len(following) != 2 or any(headings[e["heading"]] != 1 for e in following):
        return {}, {
            "reason": "next_two_index_headings_unproved",
            "anchors": anchors,
            "occurrences": entries,
        }
    selected = {entry["printed"] + offset: entry for entry in following}
    return selected, {
        "index_text_sha256": v1.digest(prefix[1].encode()),
        "anchors": anchors,
        "printed_to_physical_offset": offset,
        "next_index_entries": following,
    }


def line_witness(lines, n):
    return {"line": n + 1, "literal": lines[n]}


def primary_span(text):
    raw = text.split("\n")
    clean = [line.strip(" \t\r") for line in raw]
    attempts = [
        n
        for n, line in enumerate(clean)
        if re.match(GRAMMAR["primary_attempt"], line, re.ASCII | re.IGNORECASE)
    ]
    evidence = {"primary_attempts": [line_witness(raw, n) for n in attempts]}
    if len(attempts) != 1:
        return (
            None,
            "competing_primary_labels" if attempts else "primary_label_unavailable",
            evidence,
        )
    (n,) = attempts
    label = re.fullmatch(GRAMMAR["primary"], clean[n])
    if not label:
        return None, "primary_label_malformed", evidence
    prefix = GRAMMAR["preceding_layout"]
    if n >= 4 and clean[n - 2] == GRAMMAR["optional_preceding_marker"]:
        prefix = [*prefix, GRAMMAR["optional_preceding_marker"]]
    start = n - len(prefix) - 1
    if (
        start < 0
        or clean[start : n - 1] != prefix
        or not re.fullmatch(GRAMMAR["preceding_date_shape"], clean[n - 1])
    ):
        return None, "primary_layout_witness_unavailable", evidence
    # The last predecessor line is a layout witness only.
    evidence["predecessor"] = [line_witness(raw, i) for i in range(start, n)]
    evidence["predecessor_date_shape_line"] = n
    inline = label[1].strip(" \t")
    inline_tri = re.fullmatch(GRAMMAR["inline_tri"], inline)
    name = inline_tri[1] if inline_tri else inline
    if not re.fullmatch(GRAMMAR["name"], name) or not re.search(r"[A-Za-z]", name):
        return None, "primary_value_shape_unsupported", evidence
    fragments = [inline]
    if inline_tri is None:
        if (
            re.search(r"(?:^|[ \t])(?:TRI|\(TRI\))$", inline, re.IGNORECASE)
            or n + 1 >= len(clean)
            or not re.fullmatch(GRAMMAR["wrap"], clean[n + 1])
        ):
            if n + 1 < len(clean):
                evidence["following_line"] = line_witness(raw, n + 1)
            return None, "primary_continuation_unsupported", evidence
        fragments.append(clean[n + 1])
    stop = n + len(fragments)
    evidence["label_and_value"] = [line_witness(raw, i) for i in range(n, stop)]
    if stop >= len(clean) or not (
        clean[stop].startswith(GRAMMAR["objective_boundary"])
        or clean[stop] == GRAMMAR["performance_boundary"]
    ):
        if stop < len(clean):
            evidence["following_line"] = line_witness(raw, stop)
        return None, "primary_section_boundary_unavailable", evidence
    evidence["terminator"] = line_witness(raw, stop)
    value = " ".join(fragments)
    if len(value) > GRAMMAR["maximum_value_characters"]:
        return None, "primary_value_bound", evidence
    return value, None, evidence


def support_check(item, page, pages, details, index, context):
    support = item["support"]
    if support is None:
        return "indexed_support_unavailable", None
    evidence = {"requested": support, "index": index}
    if (
        index is None
        or sbi_book.normalize(item["heading"]) != index["heading"]
        or printed_page(page) != index["printed"]
    ):
        return "indexed_detail_location_differs", evidence
    adjacent = pages.get(page["page"] + 1)
    if (
        adjacent is None
        or adjacent["page"] != support["page"]
        or adjacent["text_hash"] != support["text_hash"]
    ):
        return "indexed_support_location_differs", evidence
    raw = adjacent["text"].split("\n")
    named = [
        line_witness(raw, i)
        for i, line in enumerate(raw)
        if sbi_book.normalize(line) == index["heading"]
    ]
    changes = [
        line_witness(raw, i)
        for i, line in enumerate(raw)
        if CHANGES.fullmatch(line.strip(" \t\r"))
    ]
    evidence.update(
        heading_witnesses=named,
        changes_witnesses=changes,
        printed=printed_page(adjacent),
    )
    if (
        len(named) != 1
        or len(changes) != 1
        or printed_page(adjacent) != index["printed"] + 1
        or adjacent["page"] in details
    ):
        return "indexed_support_heading_or_layout_differs", evidence
    try:
        dates = v1._context("SBI", adjacent["text"])
    except ValueError:
        return "indexed_support_context_differs", evidence
    evidence["declared_context_dates"] = dates
    return (
        "indexed_support_context_differs" if dates and dates != [context] else None
    ), evidence


def detail_map(extraction):
    try:
        return {
            pages[0]["page"]: (name, values, reason)
            for name, pages, values, reason in v1.source_fields("SBI", extraction)
        }
    except ValueError:
        # Isolate a malformed retained date/field to its page without changing v1's parser.
        result = {}
        for page in extraction["pages"]:
            try:
                result.update(
                    {
                        pages[0]["page"]: (name, values, reason)
                        for name, pages, values, reason in v1.source_fields(
                            "SBI", {**extraction, "pages": [page]}
                        )
                    }
                )
            except ValueError:
                continue
        return result


def observe(plan, receipts, index):
    observations, worklists = [], []
    requested = Counter(item["page"] for item in plan["details"])
    variants = defaultdict(set)
    for pages, _, _ in receipts:
        for number, page in pages.items():
            variants[number].add(page["text_hash"])
    for occurrence, item in enumerate(plan["details"], 1):
        pages, details, legacy = receipts[item["extraction"]]
        page = pages.get(item["page"])
        record = {
            "occurrence": occurrence,
            "original_sha256": plan["original"]["sha256"],
            "issuer": sbi_book.AMC,
            "profile": "SBI",
            "requested": item,
            "extraction": plan["extractions"][item["extraction"]],
            "field": "benchmark_name",
            "observed_text_hash": page["text_hash"] if page else None,
            "canonical_identity": "UNRESOLVED",
            "canonical_index": None,
            "official_series": None,
            "publication_allowed": False,
        }
        if page:
            value, grammar_hold, witnesses = primary_span(page["text"])
            record["primary_witnesses"] = witnesses
        reason = None
        if requested[item["page"]] != 1 or len(variants[item["page"]]) > 1:
            reason = "duplicate_or_conflicting_retained_per_page_occurrences"
            record["retained_text_hashes"] = sorted(variants[item["page"]])
        elif not page or page["text_hash"] != item["text_hash"]:
            reason = "selected_page_text_binding_differs"
        elif item["page"] not in details:
            reason = "selected_sbi_detail_unavailable"
        else:
            heading, values, reason = details[item["page"]]
            record["raw_source_heading"] = heading
            if heading != item["heading"]:
                reason = "selected_heading_differs"
            if reason is None:
                previous = values["benchmark_name"]
                context = previous["disclosure_as_of"]
                record["disclosure_as_of"] = context
                record["field_effective_date"] = None
                record["date_basis"] = "document_context_not_field_effective_date"
                if legacy:
                    reason = (
                        "v1_detail_support_override"
                        if item["support"] is not None
                        else None
                    )
                else:
                    reason, support = support_check(
                        item, page, pages, details, index.get(item["page"]), context
                    )
                    record["support_witnesses"] = support
                if reason is None:
                    reason = (
                        "existing_v1_benchmark_preserved"
                        if previous["status"] == "accepted"
                        else grammar_hold
                    )
        if reason is not None:
            worklists.append({**record, "status": "held", "reason": reason})
            continue
        candidate = {
            **record,
            "value": value,
            "unit": "name",
            "scope": "fund",
            "status": "source_candidate",
        }
        observations.append({**candidate, "id": v1.digest(v1.encoded(candidate))})
    return observations, worklists


def prepare(plan_ref, cli):
    plan = read_json(plan_ref)
    v1._shape(
        plan,
        "version issuer profile register original lineage index extractions details",
    )
    require(
        plan["version"] == VERSION
        and plan["issuer"] == sbi_book.AMC
        and plan["profile"] == "SBI",
        "exact SBI supplement binding required",
    )
    extracts, details = plan["extractions"], plan["details"]
    require(
        isinstance(extracts, list)
        and 1 <= len(extracts) <= 2
        and isinstance(details, list)
        and 1 <= len(details) <= 4,
        "retained extract or detail selection bound",
    )
    for item in details:
        v1._shape(item, "extraction page text_hash heading support")
        require(
            type(item["extraction"]) is int
            and 0 <= item["extraction"] < len(extracts)
            and type(item["page"]) is int
            and 1 <= item["page"] <= 400
            and isinstance(item["heading"], str)
            and 1 <= len(item["heading"]) <= 260
            and isinstance(item["text_hash"], str)
            and re.fullmatch(r"[a-f0-9]{64}", item["text_hash"]),
            "invalid detail locator",
        )
        if item["support"] is not None:
            v1._shape(item["support"], "page text_hash")
            require(
                type(item["support"]["page"]) is int
                and 1 <= item["support"]["page"] <= 400
                and isinstance(item["support"]["text_hash"], str)
                and re.fullmatch(r"[a-f0-9]{64}", item["support"]["text_hash"]),
                "invalid support locator",
            )
    limits = monthly_pdf.policy()
    original = plan["original"]
    require(
        v1.pinned(original, limits["maximum_source_bytes"]).startswith(b"%PDF-"),
        "registered SBI original type",
    )
    books, report_ref = registered_inputs(read_json(plan["register"]), original)
    contract = implementation(cli)
    windows, legacy = lineage(plan, contract, books, report_ref)
    receipts, counts = [], set()
    for ref in extracts:
        extraction = read_json(ref)
        pages = bind_extraction(extraction, original, contract, limits)
        counts.add(extraction["document_pages"])
        is_legacy = extraction in legacy and [min(pages), max(pages)] in windows
        receipts.append((pages, detail_map(extraction), is_legacy))
    require(
        sum(len(pages) for pages, _, _ in receipts) <= 8 and len(counts) == 1,
        "combined retained pages or original count differs",
    )
    index, index_evidence = {}, None
    if plan["index"] is not None:
        index, index_evidence = indexed_selection(
            plan["index"],
            original,
            next(iter(counts)),
            [(p, d) for p, d, legacy_item in receipts if legacy_item],
        )
    observations, worklists = observe(plan, receipts, index)
    return {
        "manifest.json": {
            "version": VERSION,
            "plan": plan_ref,
            "inputs": plan,
            "source_report": report_ref,
            "composition": contract,
            "composition_sha256": fingerprint(contract),
            "index_evidence": index_evidence,
            "source_candidates": len(observations),
            "held_occurrences": len(worklists),
            "canonical_identity": "UNRESOLVED",
            "publication_allowed": False,
        },
        "benchmark-observations.json": observations,
        "worklists.json": worklists,
    }


def write_outputs(result, output):
    require(set(result) == OUTPUTS, "incomplete supplement output set")
    output = Path(output)
    output.mkdir(mode=0o700, exist_ok=False)

    def write(path, content):
        with path.open("xb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())

    hashes = {}
    for name in sorted(OUTPUTS):
        content = v1.encoded(result[name])
        write(output / name, content)
        hashes[name] = {"bytes": len(content), "sha256": v1.digest(content)}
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
