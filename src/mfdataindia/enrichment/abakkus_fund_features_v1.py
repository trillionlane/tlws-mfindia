"""Opt-in, original-bound Abakkus retained text; no acquisition or canonical link."""

import os
import re
from pathlib import Path

from mfdataindia.enrichment import factsheet_reader as reader
from mfdataindia.enrichment import local_factsheets as local
from mfdataindia.enrichment import monthly_facts, monthly_pdf, pdf_security_v3
from mfdataindia.enrichment.factsheet_reader import Evidence
from mfdataindia.review.policy import fingerprint

VERSION = "abakkus-fund-features-text-v1"
OUTPUTS = {"manifest.json", "candidates.json", "worklists.json", "source-reports.json"}
# Independently reviewed byte roots, not caller assertions. Future originals need
# a separate source qualification/review; no environment or plan can enroll one.
_QUALIFIED_INPUTS = {
    "0e933856002ca576714472e3d4718934955e7109aa8515663f5cdb04f770bd9b": {
        "bytes": 10162186,
        "register": "41faf50db765d54856346429bbccb3a9982f1f8f504d80af6258896c939ddefe",
        "cover": "9c8fe9044e0c149639f1a15154758ad4573fbca0de082c36a1ace707302346e6",
        "detail": "636739d3e41d691e1654b795d33149491ff6ac0810ca2e8c0ab242805e3f7746",
    }
}
SLOTS = [
    ("closing_aum", None),
    ("ter", "REGULAR"),
    ("ter", "DIRECT"),
    ("primary_benchmark", None),
    ("managers", None),
    ("ber", None),
    ("scheme_risk", None),
]


def require(condition, reason):
    if not condition:
        raise local.Invalid(reason)


def load(ref):
    return local._json(local.pinned(ref))


def composition(cli):
    decoder = Path(monthly_pdf.__file__)
    worker = decoder.with_name("_monthly_pdf_worker.py")
    return {
        "module_sha256": local.digest(Path(__file__).read_bytes()),
        "cli_sha256": local.digest(Path(cli).read_bytes()),
        "lockfile_sha256": local.digest((Path(cli).resolve().parents[1] / "uv.lock").read_bytes()),
        "helper_sha256": {
            m.__name__: local.digest(Path(m.__file__).read_bytes())
            for m in (local, reader, monthly_facts, monthly_pdf, pdf_security_v3)
        },
        "engine_hash": local.digest(decoder.read_bytes() + worker.read_bytes()),
        "policy_hash": fingerprint(monthly_pdf.policy()),
        "dependency": pdf_security_v3.dependency_contract(),
        "qualified_input_roster_sha256": fingerprint(_QUALIFIED_INPUTS),
    }


def bind_extraction(document, source, contract, expected):
    local._shape(
        document,
        "source_hash policy_hash extractor_version engine_hash document_pages whole_document_coverage pages extraction_hash",
    )
    require(
        document["source_hash"] == source["sha256"]
        and document["policy_hash"] == contract["policy_hash"]
        and document["engine_hash"] == contract["engine_hash"]
        and document["extractor_version"] == contract["dependency"]["version"]
        and document["whole_document_coverage"] is False
        and type(document["document_pages"]) is int
        and document["document_pages"] == 11
        and document["extraction_hash"]
        == fingerprint({k: v for k, v in document.items() if k != "extraction_hash"}),
        "retained extraction binding",
    )
    pages = document["pages"]
    require(isinstance(pages, list) and len(pages) == 2, "two retained pages required")
    limits = monthly_pdf.policy()
    for page in pages:
        local._shape(page, "page text text_hash")
        require(
            type(page["page"]) is int
            and isinstance(page["text"], str)
            and len(page["text"]) <= limits["maximum_page_characters"]
            and local.digest(page["text"].encode()) == page["text_hash"],
            "retained page text binding",
        )
    require(
        [p["page"] for p in pages] == expected
        and sum(len(p["text"]) for p in pages) <= limits["maximum_total_characters"],
        "retained page ordinals or text bound",
    )
    return pages


def evidence(page, source_hash, first, last=None):
    lines = page["text"].splitlines()
    last = first if last is None else last
    return Evidence(
        source_sha256=source_hash,
        page=page["page"],
        text_sha256=page["text_hash"],
        first_line=first + 1,
        last_line=last + 1,
        quote="\n".join(lines[first : last + 1]),
    ).model_dump()


def _one(indices, reason):
    require(len(indices) == 1, reason)
    return indices[0]


def _cover(pages):
    lines = pages[0]["text"].splitlines()
    require(3 <= len(lines) <= 100 and lines[1:3] == ["Monthly", "Factsheet"], "cover layout")
    tokens = [re.fullmatch(r"([A-Za-z]+) (20[0-9]{2})", x) for x in lines]
    dates = [x for x in tokens if x is not None]
    require(len(dates) == 1 and tokens[0] is not None, "unique cover month")
    month, year = dates[0].groups()
    require(month in monthly_facts.MONTHS, "cover month spelling")
    period = f"{year}-{monthly_facts.MONTHS[month]:02d}"
    index = pages[1]["text"].splitlines()
    require(
        1 <= len(index) <= 32 and index[0] == "Sr. No. Content Page No.", "contents header or bound"
    )
    result = {}
    for number in (9, 10):
        matches = [
            (i, m)
            for i, line in enumerate(index)
            if (
                m := re.fullmatch(
                    r"[1-9][0-9]? (Abakkus [A-Za-z0-9 &().'-]{3,200}) " + str(number), line
                )
            )
        ]
        i, match = _one(matches, "contents heading missing or ambiguous")
        result[number] = {"heading": match[1], "line": i}
    require(result[9]["heading"] != result[10]["heading"], "distinct contents headings")
    return period, result


def page_context(page, title, period, source):
    lines = [line.strip(" \t\r") for line in page["text"].splitlines()]
    require(10 <= len(lines) <= 1000, "detail line bound")
    heading = _one([i for i, x in enumerate(lines) if x == title], "primary heading ambiguity")
    folio = _one([i for i, x in enumerate(lines) if x == str(page["page"])], "folio ambiguity")
    require(heading == folio + 1 and len(lines) - folio <= 10, "adjacent tail folio")
    require(not any(x == "Fund Details" for x in lines), "distinct layout only")
    positions = {}
    labels = {
        "objective": lambda x: x == "INVESTMENT OBJECTIVE",
        "features": lambda x: x in {"FUND FEATURES", "FUND FEATURES PORTFOLIO"},
        "aum": lambda x: x == "AUM DETAILS",
        "expense": lambda x: x == "TOTAL EXPENSE RATIO",
        "benchmark": lambda x: x.startswith("Benchmark:"),
        "plans": lambda x: x == "Plans and Options: Regular & Direct",
        "manager": lambda x: x.startswith("Fund Manager:"),
    }
    for key, predicate in labels.items():
        positions[key] = _one(
            [i for i, x in enumerate(lines) if predicate(x)], "section missing or ambiguous: " + key
        )
    ordered = [positions[k] for k in labels] + [folio, heading]
    require(ordered == sorted(set(ordered)), "section order")
    attempts = [i for i, x in enumerate(lines) if x.startswith("(All the above data is as on")]
    d = _one(attempts, "page report date missing or ambiguous")
    match = re.fullmatch(
        r"\(All the above data is as on ([A-Za-z]+ [0-9]{1,2},\s*20[0-9]{2})\)", lines[d]
    )
    require(match is not None and d == len(lines) - 1 and heading < d, "page report date boundary")
    report_date = monthly_facts.english_date(match[1])
    require(report_date[:7] == period, "cover and page report month conflict")
    return (
        lines,
        positions,
        {
            "source_report_date": report_date,
            "source_report_date_basis": "PAGE_ALL_ABOVE_DATA_STATEMENT",
            "source_report_date_evidence": evidence(page, source, d),
            "heading_evidence": evidence(page, source, heading),
            "folio_evidence": evidence(page, source, folio, heading),
            "layout_evidence": [evidence(page, source, positions[k]) for k in labels],
        },
    )


def _values(page, lines, pos):
    """New source grammar; never call the legacy Request/BER parser."""
    values, failures = {}, {}
    try:
        attempts = [(i, line) for i, line in enumerate(lines) if line.startswith("Month end AUM")]
        i, line = _one(attempts, "closing AUM missing or ambiguous")
        m = re.fullmatch(r"Month end AUM[ \t]+[`₹]?[ \t]*([0-9,]+(?:\.[0-9]+)?)[ \t]+Crores", line)
        require(m is not None and pos["aum"] < i < pos["expense"], "closing AUM label or unit")
        values[("closing_aum", None)] = (monthly_facts.decimal(m[1]), m[1], "INR_crore", i, i)
    except ValueError as exc:
        failures[("closing_aum", None)] = str(exc)
    try:
        n = pos["expense"]
        require(
            n + 3 < len(lines)
            and (lines[n + 3].startswith("NAV (") or lines[n + 3].startswith("ASSET ALLOCATION ")),
            "expense section boundary",
        )
        rows = [
            re.fullmatch(r"(Regular|Direct) Plan[ \t]+([0-9]+(?:\.[0-9]+)?)%", x)
            for x in lines[n + 1 : n + 3]
        ]
        require(all(rows) and {m[1] for m in rows} == {"Regular", "Direct"}, "expense plan rows")
        # Any additional plan fee-like row makes this source section ambiguous.
        fees = [
            (i, x)
            for i, x in enumerate(lines)
            if re.match(r"(?:Regular|Direct) Plan[ \t]+[0-9]", x)
        ]
        require([i for i, _ in fees] == [n + 1, n + 2], "competing expense rows")
        from decimal import Decimal

        parsed = [
            (m[1].upper(), monthly_facts.decimal(m[2], high=Decimal("10")), m[2], n + j)
            for j, m in enumerate(rows, 1)
        ]
        for plan, value, raw, i in parsed:
            values[("ter", plan)] = (value, raw, "percent", i, i)
    except ValueError as exc:
        failures.update({("ter", plan): str(exc) for plan in ("REGULAR", "DIRECT")})
    try:
        n = pos["benchmark"]
        attempts = [x for x in lines if x.startswith("Benchmark")]
        require(len(attempts) == 1, "benchmark label ambiguity")
        value = lines[n].removeprefix("Benchmark:").strip()
        require(1 <= len(value) <= 250 and ":" not in value, "benchmark literal bound")
        values[("primary_benchmark", None)] = (value, value, "name", n, n)
    except ValueError as exc:
        failures[("primary_benchmark", None)] = str(exc)
    try:
        n = pos["manager"]
        match = re.fullmatch(
            r"Fund Manager: ((?:Mr|Ms|Mrs)\. [A-Za-z]+(?:[ .'-]+[A-Za-z]+)*), "
            r"[0-9]{1,2} Years of",
            lines[n],
        )
        require(
            match is not None
            and n + 1 < len(lines)
            and lines[n + 1] == "experience, Managing since inception"
            and n + 2 < len(lines)
            and lines[n + 2].startswith("Entry Load:"),
            "single manager layout",
        )
        require(
            len(match[1]) <= 150
            and " and " not in match[1]
            and not re.search(r"\b(?:Mr|Ms|Mrs)\.", match[1][4:])
            and len([x for x in lines if re.match(r"Fund Managers?\b", x)]) == 1,
            "single manager name bound or ambiguity",
        )
        values[("managers", None)] = ([match[1]], match[1], "names", n, n + 1)
    except ValueError as exc:
        failures[("managers", None)] = str(exc)
    return values, failures


def observe(page, title, period, source):
    identity = {
        "source_sha256": source,
        "page": page["page"],
        "text_sha256": page["text_hash"],
        "source_heading": title,
        "canonical_identity": "UNRESOLVED",
        "legal_issuer_identity": "UNVERIFIED",
        "index_series_identity": "UNRESOLVED",
        "publication_allowed": False,
    }
    candidates, gaps = [], []
    try:
        lines, positions, context = page_context(page, title, period, source)
        values, failures = _values(page, lines, positions)
    except ValueError as exc:
        context, values, failures = (
            None,
            {},
            {slot: "page admission held: " + str(exc) for slot in SLOTS},
        )
    report = {
        **identity,
        "document_month": period,
        "page_context": context,
        "status": "source_layout_admitted" if context else "held",
    }
    for field, plan in SLOTS:
        base = {
            **identity,
            "field": field,
            "plan": plan,
            "option": None,
            "scope": "source_plan" if plan else "source_scheme",
            "field_effective_date": None,
            "date_basis": "document_context_not_field_effective_date",
        }
        base["id"] = fingerprint({"version": VERSION, **base})
        slot = (field, plan)
        if slot in values:
            value, raw, unit, first, last = values[slot]
            candidates.append(
                {
                    **base,
                    "status": "source_candidate",
                    "value": value,
                    "raw_value": raw,
                    "unit": unit,
                    "evidence": [evidence(page, source, first, last)],
                    "section_evidence": context["layout_evidence"],
                    "source_report_date": context["source_report_date"],
                    "source_report_date_basis": context["source_report_date_basis"],
                    "report_evidence": context["source_report_date_evidence"],
                }
            )
        else:
            gaps.append(
                {
                    **base,
                    "status": "held",
                    "reason": failures.get(
                        slot,
                        "BER requires its own dated witness"
                        if field == "ber"
                        else "explicit categorical scheme risk unavailable",
                    ),
                }
            )
    gaps.append(
        {
            **identity,
            "field": "monthly_average_aum",
            "plan": None,
            "status": "excluded",
            "reason": "separate source measure; never substitute for closing AUM",
        }
    )
    return report, candidates, gaps


def prepare(plan_ref, cli):
    plan = load(plan_ref)
    local._shape(plan, "version original register cover detail")
    require(plan["version"] == VERSION, "distinct profile version")
    for key in ("original", "register", "cover", "detail"):
        local._shape(plan[key], "path bytes sha256")
    source = plan["original"]
    root = _QUALIFIED_INPUTS.get(source["sha256"])
    require(
        root is not None and source["bytes"] == root["bytes"], "source not independently qualified"
    )
    require(
        all(plan[key]["sha256"] == root[key] for key in ("register", "cover", "detail")),
        "reviewed input byte roots differ",
    )
    original = local.pinned(source, monthly_pdf.policy()["maximum_source_bytes"])
    require(original.startswith(b"%PDF-"), "registered original header")
    register = load(plan["register"])
    require(
        isinstance(register, dict)
        and isinstance(register.get("files"), list)
        and 1 <= len(register["files"]) <= 100,
        "register bound",
    )
    matches = [
        r for r in register["files"] if isinstance(r, dict) and r.get("path") == source["path"]
    ]
    require(
        len(matches) == 1
        and matches[0].get("dataset") == "FACTSHEETS"
        and all(matches[0].get(k) == v for k, v in source.items()),
        "registered source relationship",
    )
    contract = composition(cli)
    covers = bind_extraction(load(plan["cover"]), source, contract, [1, 2])
    details = bind_extraction(load(plan["detail"]), source, contract, [9, 10])
    period, headings = _cover(covers)
    reports, candidates, gaps = [], [], []
    for page in details:
        report, rows, work = observe(
            page, headings[page["page"]]["heading"], period, source["sha256"]
        )
        report["index_evidence"] = evidence(
            covers[1], source["sha256"], headings[page["page"]]["line"]
        )
        report["cover_month_evidence"] = evidence(covers[0], source["sha256"], 0, 2)
        reports.append(report)
        candidates.extend(rows)
        gaps.extend(work)
    require(
        len(candidates) <= 10
        and len(gaps) <= 16
        and len(reports) == 2
        and len({x["id"] for x in candidates}) == len(candidates),
        "output occurrence bounds",
    )
    require(
        len(candidates) + sum(g["status"] == "held" for g in gaps) == 14, "field-slot accounting"
    )
    return {
        "manifest.json": {
            "version": VERSION,
            "plan": plan_ref,
            "inputs": plan,
            "composition": contract,
            "composition_sha256": fingerprint(contract),
            "source_detail_occurrences": 2,
            "source_candidates": len(candidates),
            "held_field_slots": sum(g["status"] == "held" for g in gaps),
            "excluded_measure_occurrences": 2,
            "field_slots": 14,
            "canonical_identity": "UNRESOLVED",
            "current_links": 0,
            "publication_allowed": False,
        },
        "source-reports.json": reports,
        "candidates.json": candidates,
        "worklists.json": gaps,
    }


def write_outputs(result, output):
    require(set(result) == OUTPUTS, "complete output set required")
    output = Path(output)
    output.mkdir(mode=0o700, exist_ok=False)

    def write(path, content):
        with path.open("xb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())

    hashes = {}
    for name in sorted(OUTPUTS):
        content = local.encoded(result[name])
        write(output / name, content)
        hashes[name] = {"bytes": len(content), "sha256": local.digest(content)}
    receipt = {
        "version": VERSION,
        "complete": True,
        "outputs": hashes,
        "publication_allowed": False,
    }
    pending = output / ".complete.part"
    write(pending, local.encoded(receipt))
    os.link(pending, output / "COMPLETE.json")
    pending.unlink()
    return receipt
