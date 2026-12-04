"""Offline, evidence-first AMC reader candidates. Never a source publication path.

This module deliberately has no database, provider client, credential lookup or
allocation/registry selection. Published facts and their frozen adapters remain
separate. A model adapter may propose claims; it cannot certify a fund identity.
"""

from __future__ import annotations

from datetime import date
from itertools import islice
from decimal import Decimal
import hashlib
import re
import time
from pathlib import Path
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

from mfdataindia.enrichment import (
    absl_expansion,
    monthly_facts,
    monthly_pdf,
    pdf_security_v3,
    sbi_book,
)
from mfdataindia.enrichment.evidence import normalized, valid_isin
from mfdataindia.review.policy import fingerprint

FIELDS = ("closing_aum", "ber", "ter", "primary_benchmark", "managers", "scheme_risk")
AMCS = {"sbi": sbi_book.AMC, "absl": absl_expansion.AMC, "abakkus": "Abakkus Mutual Fund"}
SHA = r"^[0-9a-f]{64}$"


class Frozen(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Variant(Frozen):
    amfi_code: StrictInt = Field(gt=0)
    isin: str
    amc: str = Field(min_length=1, max_length=250)
    fund_name: str = Field(min_length=3, max_length=250)
    plan: Literal["REGULAR", "DIRECT"]
    option: Literal["GROWTH", "IDCW"]
    catalogue_version: str = Field(min_length=1, max_length=100)
    catalogue_sha256: str = Field(pattern=SHA)

    @field_validator("isin")
    @classmethod
    def checksum(cls, value):
        if not valid_isin(value):
            raise ValueError("checksum-valid exact catalogue ISIN required")
        return value


class Request(Frozen):
    profile: Literal["sbi", "absl", "abakkus"]
    source_sha256: str = Field(pattern=SHA)
    reporting_month: str = Field(pattern=r"^[0-9]{4}-(?:0[1-9]|1[0-2])$")
    variant: Variant
    pages: tuple[StrictInt, ...] = Field(min_length=1, max_length=24)
    detail_page: StrictInt = Field(ge=1, le=400)
    document_date_page: StrictInt | None = Field(default=None, ge=1, le=400)
    identity_sha256: str | None = Field(default=None, pattern=SHA)
    identity_page: StrictInt | None = Field(default=None, ge=1, le=400)

    @field_validator("pages")
    @classmethod
    def physical_pages(cls, values):
        if tuple(sorted(set(values))) != values or any(not 1 <= p <= 400 for p in values):
            raise ValueError("unique increasing physical pages required")
        ranges = 1 + sum(b != a + 1 for a, b in zip(values, values[1:]))
        if ranges > 3:
            raise ValueError("at most three bounded page windows required")
        return values


class Evidence(Frozen):
    source_sha256: str = Field(pattern=SHA)
    page: StrictInt = Field(ge=1, le=400)
    text_sha256: str = Field(pattern=SHA)
    first_line: StrictInt = Field(ge=1)
    last_line: StrictInt = Field(ge=1)
    quote: str = Field(min_length=1, max_length=12000)


class Claim(Frozen):
    field: Literal["closing_aum", "ber", "ter", "primary_benchmark", "managers", "scheme_risk"]
    value: str | tuple[str, ...]
    raw_value: str = Field(min_length=1, max_length=5000)
    unit: Literal["INR_crore", "percent", "name", "names", "risk_category"]
    field_date: str | None = None
    date_basis: Literal["explicit_field_date", "document_context_not_field_effective_date"]
    evidence: tuple[Evidence, ...] = Field(min_length=1, max_length=8)

    @field_validator("value")
    @classmethod
    def bounded_value(cls, value):
        if isinstance(value, str):
            if not 1 <= len(value) <= 250:
                raise ValueError("bounded candidate value required")
        elif not 1 <= len(value) <= 15 or any(not 1 <= len(item) <= 150 for item in value):
            raise ValueError("bounded manager list required")
        return value


class FieldResult(Frozen):
    field: str
    status: Literal["candidate", "conflict", "gap"]
    reason: str | None
    claims: tuple[Claim, ...] = ()
    observations: tuple[Evidence, ...] = ()


class CandidateAdapter(Protocol):
    """Vertex integration seam only. No paid implementation or SDK is supplied."""

    def propose(self, request: Request, pages: tuple[dict, ...]) -> tuple[Claim, ...]: ...


class MockVertexAdapter(Frozen):
    """Fixed local responses only. A real paid implementation is not enabled."""

    responses: tuple[Claim, ...] = Field(max_length=24)

    def propose(self, request: Request, pages: tuple[dict, ...]) -> tuple[Claim, ...]:
        return self.responses


def _ranges(numbers):
    start = end = numbers[0]
    for number in numbers[1:]:
        if number == end + 1:
            end = number
        else:
            yield start, end
            start = end = number
    yield start, end


def select_pages(content: bytes, request: Request):
    if (
        not isinstance(content, bytes)
        or hashlib.sha256(content).hexdigest() != request.source_sha256
    ):
        raise ValueError("original PDF hash differs")
    if request.detail_page not in request.pages or (
        request.document_date_page is not None and request.document_date_page not in request.pages
    ):
        raise ValueError("detail/date page must be explicitly selected")
    pdf_security_v3.require_runtime()
    started = time.monotonic()
    pages, decoder = [], []
    for start, end in _ranges(request.pages):
        extraction = monthly_pdf.extract(content, start=start, end=end)
        if extraction["source_hash"] != request.source_sha256:
            raise ValueError("worker source identity differs")
        if extraction["extraction_hash"] != fingerprint(
            {k: v for k, v in extraction.items() if k != "extraction_hash"}
        ):
            raise ValueError("worker evidence hash differs")
        for page in extraction["pages"]:
            if page["text_hash"] != hashlib.sha256(page["text"].encode()).hexdigest():
                raise ValueError("page text hash differs")
        pages.extend(extraction["pages"])
        decoder.append(
            {
                k: extraction[k]
                for k in ("policy_hash", "engine_hash", "extractor_version", "document_pages")
            }
        )
    if tuple(p["page"] for p in pages) != request.pages:
        raise ValueError("physical page selection differs")
    return tuple(pages), tuple(decoder), time.monotonic() - started


def _evidence(page, source_hash, start=0, end=None):
    text = page["text"]
    end = len(text) if end is None else end
    first, last = text.count("\n", 0, start) + 1, text.count("\n", 0, end) + 1
    lines = text.splitlines()
    first, last = max(1, first - 3), min(len(lines), last + 1)
    quote = "\n".join(lines[first - 1 : last])
    if not quote or len(quote) > 12000:
        raise ValueError("bounded evidence excerpt required")
    return Evidence(
        source_sha256=source_hash,
        page=page["page"],
        text_sha256=page["text_hash"],
        first_line=first,
        last_line=last,
        quote=quote,
    )


def _locate(raw, pages, source_hash):
    pattern = r"\s+".join(re.escape(part) for part in raw.split())
    result = []
    for page in pages:
        for match in re.finditer(pattern, page["text"]):
            result.append(_evidence(page, source_hash, match.start(), match.end()))
            if len(result) == 8:
                return tuple(result)
    return tuple(result)


def _date(token):
    token = " ".join(token.strip().split())
    if re.fullmatch(r"[0-9]{2}/[0-9]{2}/[0-9]{4}", token):
        d, m, y = map(int, token.split("/"))
        return date(y, m, d).isoformat()
    return monthly_facts.english_date(token)


def identity(request, identity_content):
    target = request.variant
    if target.amc != AMCS[request.profile]:
        return {"status": "held", "reason": "ISSUER_CONFLICT"}
    if target.plan != "REGULAR":
        return {"status": "held", "reason": "UNSUPPORTED_PLAN"}
    if identity_content is None or request.identity_sha256 is None:
        return {"status": "held", "reason": "EXACT_ISSUER_CODE_ISIN_BRIDGE_MISSING"}
    if hashlib.sha256(identity_content).hexdigest() != request.identity_sha256:
        raise ValueError("identity original hash differs")
    if request.profile == "sbi":
        rows = sbi_book.identity_rows(
            identity_content, "https://portal.amfiindia.com/", request.identity_sha256
        )
        matches = [r for r in rows if r["code"] == target.amfi_code and r["isin"] == target.isin]
    elif request.profile == "absl" and request.identity_page is not None:
        pdf_security_v3.require_runtime()
        original = monthly_pdf.extract(
            identity_content, start=request.identity_page, end=request.identity_page
        )
        rows = absl_expansion.summary_pages(original)
        matches = [r for r in rows if r["code"] == target.amfi_code and r["isin"] == target.isin]
    else:
        return {"status": "held", "reason": "UNSUPPORTED_ISSUER_IDENTITY_LAYOUT"}
    if len(matches) != 1:
        return {"status": "held", "reason": "EXACT_BRIDGE_MISSING_OR_AMBIGUOUS"}
    row = matches[0]
    words = set(normalized(row["label"]).split())
    options = {
        name
        for name, tokens in (("GROWTH", {"growth"}), ("IDCW", {"idcw", "dividend"}))
        if words & tokens
    }
    if "direct" in words or words & {"retail", "institutional"} or options != {target.option}:
        return {"status": "held", "reason": "PLAN_OPTION_CONFLICT"}
    if request.profile == "sbi" and "regular" not in words:
        return {"status": "held", "reason": "PLAN_EVIDENCE_MISSING"}
    if normalized(row["fund_name"]) != normalized(target.fund_name):
        return {"status": "held", "reason": "FUND_HEADING_CONFLICT"}
    return {
        "status": "exact_keys_match",
        "reason": None,
        "source_sha256": request.identity_sha256,
        "code": target.amfi_code,
        "isin": target.isin,
        "plan": target.plan,
        "option": target.option,
        "locator": row.get("locator") or {"page": row["page"], "text_sha256": row["text_hash"]},
    }


def catalogue_identity(request, content):
    """Verify the target against bytes, never a caller's catalogue hash alone."""
    if content is None:
        return {"status": "held", "reason": "PINNED_CATALOGUE_BYTES_MISSING"}
    if not isinstance(content, bytes) or len(content) > 16 * 1024 * 1024:
        raise ValueError("bounded retained catalogue bytes required")
    if hashlib.sha256(content).hexdigest() != request.variant.catalogue_sha256:
        raise ValueError("retained catalogue hash differs")
    import json

    document = json.loads(content)
    if not isinstance(document, dict):
        raise ValueError("retained catalogue object required")
    target = request.variant
    rows = document.get("funds")
    if (
        document.get("format") != "nse01-mfdata-catalogue-v1"
        or not isinstance(rows, list)
        or not 1 <= len(rows) <= 50000
        or any(not isinstance(row, dict) for row in rows)
    ):
        raise ValueError("retained catalogue rows required")
    try:
        date.fromisoformat(document["as_of"])
    except (KeyError, ValueError, TypeError):
        raise ValueError("dated retained catalogue required") from None
    if str(document.get("dataset_version")) != target.catalogue_version:
        return {"status": "held", "reason": "CATALOGUE_VERSION_CONFLICT"}
    matches = [row for row in rows if row.get("amfi_scheme_code") == target.amfi_code]
    if len(matches) != 1:
        return {"status": "held", "reason": "CATALOGUE_CODE_MISSING_OR_AMBIGUOUS"}
    row = matches[0]
    slots = [
        slot
        for slot in ("isin_growth_or_div_payout", "isin_div_reinvest")
        if row.get(slot) == target.isin
    ]
    if (row.get("amfi_amc_name"), row.get("plan_type"), row.get("option_type")) != (
        target.amc,
        target.plan,
        target.option,
    ) or len(slots) != 1:
        return {"status": "held", "reason": "CATALOGUE_ISSUER_PLAN_OPTION_ISIN_CONFLICT"}
    return {
        "status": "exact_keys_match",
        "reason": None,
        "catalogue_sha256": target.catalogue_sha256,
        "catalogue_version": target.catalogue_version,
        "isin_slot": slots[0],
    }


def _claim(field, value, unit, raw, pages, request, field_date=None):
    evidence = _locate(raw, pages, request.source_sha256)
    if not evidence:
        return None
    return Claim(
        field=field,
        value=tuple(value) if isinstance(value, list) else value,
        unit=unit,
        raw_value=raw,
        evidence=evidence,
        field_date=field_date,
        date_basis="explicit_field_date"
        if field_date
        else "document_context_not_field_effective_date",
    )


def _abakkus(request, detail, pages):
    text = detail["text"]
    fields = {}

    def store(key, value, unit, raw, field_date=None):
        fields[key] = _claim(key, value, unit, raw, pages, request, field_date)

    aums = list(
        re.finditer(
            r"(?m)^AUM \(latest month end\)\s*:\s*[`₹]?\s*([0-9,]+\.[0-9]+)\s+Crores\b", text
        )
    )
    if len(aums) == 1:
        match = aums[0]
        store("closing_aum", monthly_facts.decimal(match[1]), "INR_crore", match.group())
    benchmarks = list(re.finditer(r"(?m)^Benchmark\s*:\s*(.+)$", text))
    if len(benchmarks) == 1:
        m = benchmarks[0]
        store("primary_benchmark", m[1].strip(), "name", m.group())
    blocks = list(re.finditer(r"Name of Fund Managers:\s*\n([\s\S]{1,1000}?)\nMinimum SIP", text))
    if len(blocks) == 1:
        m = blocks[0]
        names = [
            re.sub(r"\s*\([^)]*\)", "", s.strip().removeprefix("•").strip())
            for s in m[1].splitlines()
            if s.strip()
        ]
        if 1 <= len(names) <= 10 and all(
            re.fullmatch(r"(?:Mr|Ms|Mrs)\. [A-Za-z]+(?:[ .]+[A-Za-z]+)*\.?", name) for name in names
        ):
            store("managers", names, "names", m[1])
    risks = list(
        re.finditer(r"The risk of the scheme is (" + monthly_facts.RISK + r")\b", text, re.I)
    )
    if len(risks) == 1:
        store("scheme_risk", risks[0][1], "risk_category", risks[0].group())
    fees = list(re.finditer(r"(?m)^Regular Plan\s*:\s*([0-9]+\.[0-9]+)%\s*$", text))
    support = [
        p
        for p in pages
        if normalized(request.variant.fund_name)
        in {normalized(line.split(" - Managed by")[0]) for line in p["text"].splitlines()}
    ]
    footnotes = [
        (p, m)
        for p in support
        for m in re.finditer(
            r"Base Expense Ratio as on ([A-Za-z]+ [0-9]{1,2},\s*20[0-9]{2})", p["text"], re.I
        )
    ]
    if len(fees) == 1 and len(footnotes) == 1:
        fee, (p, note) = fees[0], footnotes[0]
        claim = _claim(
            "ber",
            monthly_facts.decimal(fee[1], high=Decimal("10")),
            "percent",
            fee.group(),
            pages,
            request,
            _date(note[1]),
        )
        if claim:
            fields["ber"] = claim.model_copy(
                update={
                    "evidence": claim.evidence
                    + (_evidence(p, request.source_sha256, note.start(), note.end()),)
                }
            )
    return {k: v for k, v in fields.items() if v is not None}


def _default_claims(request, pages):
    detail = next(p for p in pages if p["page"] == request.detail_page)
    primary = [
        p
        for p in pages
        if re.search(r"(?m)^Fund Details\s*$", p["text"])
        and normalized(request.variant.fund_name)
        in {normalized(line) for line in p["text"].splitlines()}
    ]
    if len(primary) > 1:
        return {}, "AMBIGUOUS_PRIMARY_DETAIL_PAGES"
    if normalized(request.variant.fund_name) not in {
        normalized(line) for line in detail["text"].splitlines()
    }:
        return {}, "EXACT_FUND_HEADING_MISSING"
    if not re.search(r"(?m)^Fund Details\s*$", detail["text"]):
        return {}, "PRIMARY_DETAIL_PAGE_MISSING"
    if request.variant.plan != "REGULAR":
        return {}, "UNSUPPORTED_PLAN"
    if not re.search(
        r"Regular\s+(?:Plan\s*)?-\s*"
        + ("Growth" if request.variant.option == "GROWTH" else "(?:IDCW|Annual IDCW)"),
        detail["text"],
        re.I,
    ):
        return {}, "EXPLICIT_PLAN_OPTION_MISSING"
    if request.profile == "abakkus":
        tokens = re.findall(
            r"Performance of scheme as on ([A-Za-z]+ [0-9]{1,2},\s*20[0-9]{2})", detail["text"]
        )
        periods = {_date(token)[:7] for token in tokens}
        if periods != {request.reporting_month}:
            return {}, "REPORTING_MONTH_EVIDENCE_MISSING_OR_CONFLICTING"
        return _abakkus(request, detail, pages), None
    text = detail["text"]
    dates = re.findall(
        r"(?m)^(?:AUM as on|NAV as on)\s+([0-9]{2}/[0-9]{2}/[0-9]{4}|[A-Za-z]+ [0-9]{1,2},\s*20[0-9]{2})",
        text,
    )
    days = {_date(token) for token in dates}
    if len(days) != 1:
        return {}, "FIELD_DATE_MISSING_OR_CONFLICTING"
    day = days.pop()
    if day[:7] != request.reporting_month:
        return {}, "REPORTING_MONTH_CONFLICT"
    if request.profile == "sbi":
        values = sbi_book.fields(text, day)
    else:
        changes = next((p for p in pages if p["page"] == request.detail_page + 1), None)
        if changes is None:
            return {}, "CORROBORATING_CHANGE_PAGE_MISSING"
        values = absl_expansion.fields(
            {"scheme_name": request.variant.fund_name},
            text,
            changes["text"],
            as_of=day,
            regular_ber_allowed=True,
        )
    names = {
        "aum": "closing_aum",
        "base_expense_ratio": "ber",
        "benchmark_name": "primary_benchmark",
        "fund_managers": "managers",
        "risk_level": "scheme_risk",
    }
    fields = {}
    for old, new in names.items():
        row = values[old]
        if row["status"] == "accepted":
            field_pages = (
                (changes,) if request.profile == "absl" and new == "scheme_risk" else (detail,)
            )
            claim = _claim(
                new,
                row["value"],
                row["unit"],
                row["raw_value"],
                field_pages,
                request,
                row.get("field_effective_date"),
            )
            if claim:
                fields[new] = claim
    if request.profile == "sbi":
        ratios = list(
            re.finditer(r"(?m)^TER BER\s*\nRegular:?\s+([0-9]+\.[0-9]+)%\s+([0-9]+\.[0-9]+)%", text)
        )
        if len(ratios) == 1:
            m = ratios[0]
            fields["ter"] = _claim(
                "ter",
                monthly_facts.decimal(m[1], high=Decimal("10")),
                "percent",
                m.group(),
                (detail,),
                request,
            )
    return {k: v for k, v in fields.items() if v is not None}, None


def _conflict_reason(field, request, pages):
    detail = next(p["text"] for p in pages if p["page"] == request.detail_page)
    if request.profile == "absl" and field == "ber":
        primary = re.findall(r"(?m)^Regular Plan: BER ([0-9]+\.[0-9]+)%", detail)
        changes = next((p["text"] for p in pages if p["page"] == request.detail_page + 1), "")
        year, month = request.reporting_month.split("-")
        period = (
            next(name for name, number in monthly_facts.MONTHS.items() if number == int(month))
            + " "
            + year
        )
        same_fund = normalized(request.variant.fund_name) in {
            normalized(line) for line in changes.splitlines()
        }
        if same_fund and period in {line.strip() for line in changes.splitlines()}:
            rows = re.findall(r"(?m)^Regular ([0-9]+\.[0-9]+)% ([0-9]+\.[0-9]+)%\s*$", changes)
            if (
                len(primary) > 1
                or len(rows) > 1
                or (len(primary) == len(rows) == 1 and Decimal(primary[0]) != Decimal(rows[0][1]))
            ):
                return "CONFLICTING_OR_AMBIGUOUS_REGULAR_BER"
    if (
        request.profile == "abakkus"
        and field == "closing_aum"
        and len(re.findall(r"(?m)^AUM \(latest month end\)", detail)) > 1
    ):
        return "AMBIGUOUS_CLOSING_AUM_ANCHORS"
    if (
        request.profile == "sbi"
        and field in {"ber", "ter"}
        and len(re.findall(r"(?m)^TER BER\s*\nRegular", detail)) > 1
    ):
        return "AMBIGUOUS_EXPENSE_ROWS"
    return None


def _validate_claim(claim, pages, request):
    for evidence in claim.evidence:
        page = next((p for p in pages if p["page"] == evidence.page), None)
        if (
            page is None
            or evidence.source_sha256 != request.source_sha256
            or evidence.text_sha256 != page["text_hash"]
        ):
            return False
        lines = page["text"].splitlines()
        if not 1 <= evidence.first_line <= evidence.last_line <= len(
            lines
        ) or evidence.quote != "\n".join(lines[evidence.first_line - 1 : evidence.last_line]):
            return False
    if not any(
        " ".join(claim.raw_value.split()) in " ".join(e.quote.split()) for e in claim.evidence
    ):
        return False
    if claim.field_date:
        try:
            if (
                date.fromisoformat(claim.field_date).isoformat() != claim.field_date
                or claim.field_date[:7] != request.reporting_month
            ):
                return False
        except ValueError:
            return False
    if claim.field in {"closing_aum", "ber", "ter"}:
        try:
            value = monthly_facts.decimal(
                claim.value,
                high=Decimal("10") if claim.field != "closing_aum" else Decimal("1000000000000"),
            )
        except (ValueError, TypeError):
            return False
        tokens = re.findall(r"[0-9][0-9,]*(?:\.[0-9]+)?", claim.raw_value)
        supported = []
        for token in tokens:
            try:
                supported.append(monthly_facts.decimal(token))
            except ValueError:
                continue
        if value not in supported:
            return False
    return True


def read(
    content: bytes,
    request: Request,
    *,
    identity_content: bytes | None = None,
    catalogue_content: bytes | None = None,
    adapter: CandidateAdapter | None = None,
):
    if adapter is not None and type(adapter) is not MockVertexAdapter:
        raise ValueError("only the fixed provider-free mock adapter is enabled")
    windows = len(tuple(_ranges(request.pages)))
    extra = int(identity_content is not None and request.profile == "absl")
    if windows + extra > 3 or len(request.pages) + extra > 24:
        raise ValueError("bounded total source and identity page selection required")
    if identity_content is not None and (
        not isinstance(identity_content, bytes)
        or hashlib.sha256(identity_content).hexdigest() != request.identity_sha256
    ):
        raise ValueError("identity original hash differs")
    catalogue = catalogue_identity(request, catalogue_content)
    pages, decoder, decode_seconds = select_pages(content, request)
    started = time.monotonic()
    bridge = identity(request, identity_content)
    link = {
        "status": "exact_keys_match"
        if catalogue["status"] == bridge["status"] == "exact_keys_match"
        else "held",
        "reason": catalogue["reason"] or bridge["reason"],
        "catalogue": catalogue,
        "issuer_bridge": bridge,
    }
    try:
        fields, failure = _default_claims(request, pages)
    except ValueError:
        fields, failure = {}, "SOURCE_FIELD_VALIDATION_FAILED"
    claims = adapter.propose(request, pages) if adapter is not None else tuple(fields.values())
    grouped = {field: [] for field in FIELDS}
    for claim in claims:
        if not isinstance(claim, Claim):
            raise ValueError("typed candidate claims required")
        grouped[claim.field].append(claim)
    results = []
    for field in FIELDS:
        rows = grouped[field]
        baseline = fields.get(field)
        valid = all(
            _validate_claim(c, pages, request)
            and baseline is not None
            and (c.value, c.unit, c.field_date, c.date_basis)
            == (baseline.value, baseline.unit, baseline.field_date, baseline.date_basis)
            and all(e in c.evidence for e in baseline.evidence)
            for c in rows
        )
        status = (
            "candidate"
            if len(rows) == 1 and valid and failure is None
            else "conflict"
            if rows
            else "gap"
        )
        reason = (
            None
            if status == "candidate"
            else failure
            or (
                "CLAIM_EVIDENCE_INVALID"
                if not valid
                else "MULTIPLE_CLAIMS"
                if rows
                else "UNSUPPORTED_OR_UNCORROBORATED_FIELD"
            )
        )
        markers = {
            "closing_aum": r"(?m)^AUM\b",
            "ber": r"\bBER\b|\bBase Expense Ratio\b|(?m:^Regular(?:\s+Plan)?[ :]+(?=(?:BER\s+)?[0-9]))",
            "ter": r"\bTER\b|\bTotal Expense Ratio\b|(?m:^Regular(?:\s+Plan)?[ :]+(?=(?:TER\s+)?[0-9]))",
            "primary_benchmark": r"Benchmark(?: Name| Index)?\s*:?",
            "managers": r"Name of Fund\s+Managers?",
            "scheme_risk": r"risk of the scheme|Scheme Riskometer",
        }
        observations = tuple(
            islice(
                (
                    _evidence(p, request.source_sha256, m.start(), m.end())
                    for p in pages
                    for m in re.finditer(markers[field], p["text"], re.I)
                ),
                8,
            )
        )
        conflict = _conflict_reason(field, request, pages) if not rows else None
        if conflict:
            status, reason = "conflict", conflict
        results.append(
            FieldResult(
                field=field,
                status=status,
                reason=reason,
                claims=tuple(rows),
                observations=observations,
            )
        )
    document_date = None
    document_date_state = "not_reported"
    document_evidence = ()
    if request.document_date_page is not None:
        cover = next(p for p in pages if p["page"] == request.document_date_page)
        found = list(
            re.finditer(
                r"factsheet\s+as\s+on\s+([A-Za-z]+)\s+([0-9]{1,2})(?:st|nd|rd|th)?\s*,?\s*(20[0-9]{2})",
                cover["text"],
                re.I,
            )
        )
        try:
            resolved = {_date(m[1].title() + " " + m[2] + ", " + m[3]) for m in found}
        except ValueError:
            resolved = set()
        document_evidence = tuple(
            _evidence(cover, request.source_sha256, m.start(), m.end()) for m in found[:8]
        )
        if len(resolved) == 1 and len(found) <= 8:
            document_date = resolved.pop()
            document_date_state = "explicit_source_date"
        elif found:
            document_date_state = "conflict"
    if document_date_state == "conflict" or (
        document_date is not None and document_date[:7] != request.reporting_month
    ):
        results = [
            r.model_copy(
                update={"status": "conflict", "reason": "DOCUMENT_REPORTING_MONTH_CONFLICT"}
            )
            if r.claims
            else r
            for r in results
        ]
    result = {
        "format": "mfdata-amc-reader-candidates-v1",
        "reader_version": "amc-factsheet-candidate-reader-1",
        "reader_code_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "parser_dependencies_sha256": {
            module.__name__: hashlib.sha256(Path(module.__file__).read_bytes()).hexdigest()
            for module in (sbi_book, absl_expansion, monthly_facts)
        },
        "adapter_mode": "fixed_mock_vertex"
        if adapter is not None
        else "provider_free_deterministic",
        "source_sha256": request.source_sha256,
        "request": request.model_dump(mode="json"),
        "identity": link,
        "reporting_month": request.reporting_month,
        "document_date": document_date,
        "document_date_state": document_date_state,
        "document_date_evidence": [e.model_dump(mode="json") for e in document_evidence],
        "document_date_basis": "explicit_cover_text"
        if document_date
        else "conflicting_cover_text"
        if document_date_state == "conflict"
        else "not_reported",
        "selected_physical_pages": list(request.pages),
        "coverage": "selected_pages_only",
        "whole_document_semantic_coverage": False,
        "decoder": list(decoder),
        "fields": [r.model_dump(mode="json") for r in results],
        "facts_accepted": False,
        "publication": "NOT_ATTEMPTED",
        "source_rows_changed": 0,
        "paid_provider_calls": 0,
        "timings_seconds": {
            "decode": decode_seconds,
            "candidate_analysis": time.monotonic() - started,
        },
    }
    result["candidate_hash"] = fingerprint(
        {k: v for k, v in result.items() if k != "timings_seconds"}
    )
    return result
