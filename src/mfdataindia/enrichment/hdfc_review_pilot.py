"""Offline HDFC review contract. Source assertions and AI proposals stay separate.

No acquisition, credentials, database connection or paid entrypoint lives here.
October's pages/codes cannot be filled from chat text or a historical edition.
"""

from __future__ import annotations

from collections import Counter
from datetime import date, datetime
import hashlib
import json
import re
from typing import Annotated, Literal

from pydantic import Field, StrictInt, model_validator, field_validator

from mfdataindia.enrichment import factsheet_vertex as vertex, monthly_pdf
from mfdataindia.enrichment.factsheet_reader import Frozen, SHA
from mfdataindia.enrichment.schemas import Identity
from mfdataindia.review.policy import fingerprint

MAX_DOCUMENT = 1024 * 1024
Text = Annotated[str, Field(min_length=1, max_length=1000)]
Key = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,63}$")]
Hash = Annotated[str, Field(pattern=SHA)]


def load(model, value):
    """Strict typed JSON, with duplicate members rejected before Pydantic."""
    raw = value if isinstance(value, bytes) else vertex.canonical(value)
    if not 0 < len(raw) <= MAX_DOCUMENT:
        raise ValueError("HDFC_DOCUMENT_BOUND")
    return model.model_validate_json(vertex.canonical(vertex.decode(raw)))


class Original(Frozen):
    format: Literal["hdfc-original-reference-v1"] = "hdfc-original-reference-v1"
    sha256: Hash
    byte_length: StrictInt = Field(gt=0, le=16 * 1024 * 1024)
    reporting_date: date
    physical_page_count: StrictInt = Field(ge=1, le=400)
    source_url: str = Field(max_length=2048)

    @field_validator("source_url")
    @classmethod
    def allocated_source_url(cls, value):
        from mfdataindia.enrichment.hdfc_directory_candidate import HDFC_OCTOBER_OWNER_TARGET

        if value != HDFC_OCTOBER_OWNER_TARGET and not re.fullmatch(
            r"https://files\.hdfcfund\.com/[^?#]+\.pdf", value
        ):
            raise ValueError("HDFC_ORIGINAL_SOURCE_URL_DIFFERS")
        return value

    archive_uri: str = Field(
        pattern=r"^gs://tlws_mf_data_source/official-monthly-facts/hdfc-flexi-cap/[^?#]+$"
    )
    archive_generation: str = Field(pattern=r"^[1-9][0-9]*$")
    capture_receipt_sha256: Hash
    captured_at: datetime

    @model_validator(mode="after")
    def dated(self):
        if self.captured_at.tzinfo is None or self.reporting_date > self.captured_at.date():
            raise ValueError("HDFC_ORIGINAL_DATE_UNVERIFIED")
        return self


class Span(Frozen):
    page: StrictInt = Field(ge=1, le=400)
    first_line: StrictInt = Field(ge=1, le=200001)
    last_line: StrictInt = Field(ge=1, le=200001)
    quote: str = Field(min_length=1, max_length=12000)


class Subject(Frozen):
    key: Key
    label: Text
    scope: Literal["document", "amc", "scheme", "regular_variant", "wrong_scope", "held"]
    identity: Identity | None
    candidate_codes: tuple[StrictInt, ...] = Field(max_length=16)
    identity_evidence: tuple[Span, ...] = Field(max_length=8)
    reason: Text

    @model_validator(mode="after")
    def independent_identity(self):
        if self.scope == "regular_variant":
            if (
                not self.identity
                or self.identity.plan != "REGULAR"
                or self.identity.amc != "HDFC Mutual Fund"
                or not self.identity.isins
                or not self.identity_evidence
                or self.candidate_codes
            ):
                raise ValueError("HDFC_INDEPENDENT_REGULAR_IDENTITY_REQUIRED")
        elif self.identity is not None:
            raise ValueError("HDFC_NONVARIANT_CANNOT_ASSIGN_CODE")
        return self


class Reference(Frozen):
    subject: Key
    field: Key
    expected_raw: str | None = Field(max_length=5000)
    evidence: tuple[Span, ...] = Field(max_length=8)
    reason: Text


class Manifest(Frozen):
    format: Literal["hdfc-pro-first-batch-v1"] = "hdfc-pro-first-batch-v1"
    original: Original
    edition_evidence: tuple[Span, ...] = Field(min_length=1, max_length=4)
    catalogue_version: StrictInt = Field(gt=0)
    catalogue_sha256: Hash
    selected_pages: tuple[StrictInt, ...] = Field(min_length=1, max_length=4)
    decoder_windows: tuple[tuple[StrictInt, StrictInt], ...] = Field(min_length=1, max_length=3)
    subjects: tuple[Subject, ...] = Field(min_length=1, max_length=64)
    sections: tuple[Text, ...] = Field(min_length=1, max_length=128)
    references: tuple[Reference, ...] = Field(min_length=1, max_length=256)
    independent_reference_sha256: Hash

    @model_validator(mode="after")
    def bounded_selection(self):
        if self.original.reporting_date != date(2026, 10, 31):
            raise ValueError("HDFC_OCTOBER_ORIGINAL_REQUIRED")
        pages = self.selected_pages
        covered = []
        for start, end in self.decoder_windows:
            if not 1 <= start <= end <= self.original.physical_page_count or end - start >= 4:
                raise ValueError("HDFC_DECODER_WINDOW_BOUND")
            covered.extend(range(start, end + 1))
        if (
            pages != tuple(sorted(set(pages)))
            or tuple(sorted(covered)) != pages
            or len(covered) != len(set(covered))
        ):
            raise ValueError("HDFC_EXACT_PAGE_WINDOWS_REQUIRED")
        subjects = {s.key for s in self.subjects}
        if len(subjects) != len(self.subjects) or len(set(self.sections)) != len(self.sections):
            raise ValueError("HDFC_DUPLICATE_CONTEXT")
        refs = {(r.subject, r.field) for r in self.references}
        if len(refs) != len(self.references) or any(
            r.subject not in subjects for r in self.references
        ):
            raise ValueError("HDFC_REFERENCE_CONTEXT_DIFFERS")
        return self


class Claim(Frozen):
    key: Key
    kind: Literal["fact", "category", "tag"]
    subject: Key
    field: Key
    raw_label: Text
    raw_value: str | None = Field(max_length=5000)
    normalized_value: str | None = Field(max_length=5000)
    unit: str | None = Field(max_length=100)
    field_date: date | None
    origin: Literal["printed", "calculated", "ai_inferred", "unknown"]
    status: Literal["candidate", "unknown", "conflict"]
    evidence: tuple[Span, ...] = Field(max_length=8)
    calculation_inputs: tuple[Key, ...] = Field(max_length=16)
    formula: str | None = Field(max_length=1000)
    reason: Text

    @model_validator(mode="after")
    def provenance(self):
        if self.status == "candidate" and self.raw_value is None:
            raise ValueError("HDFC_CANDIDATE_VALUE_REQUIRED")
        if self.origin == "calculated":
            if not self.calculation_inputs or not self.formula:
                raise ValueError("HDFC_CALCULATION_INPUTS_REQUIRED")
        elif self.calculation_inputs or self.formula is not None:
            raise ValueError("HDFC_CALCULATION_ORIGIN_DIFFERS")
        return self


class Reply(Frozen):
    claims: tuple[Claim, ...] = Field(max_length=384)

    @model_validator(mode="after")
    def limits(self):
        if (
            len({c.key for c in self.claims}) != len(self.claims)
            or sum(c.kind != "tag" for c in self.claims) > 256
            or sum(c.kind == "tag" for c in self.claims) > 128
        ):
            raise ValueError("HDFC_CLAIM_COUNT_BOUND")
        keys = {c.key for c in self.claims}
        if any(
            c.key in c.calculation_inputs or set(c.calculation_inputs) - keys for c in self.claims
        ):
            raise ValueError("HDFC_CALCULATION_REFERENCE_DIFFERS")
        return self


def span_valid(span, pages):
    page = next((p for p in pages if p["page"] == span.page), None)
    if page is None:
        return False
    lines = page["text"].splitlines()
    return bool(
        1 <= span.first_line <= span.last_line <= len(lines)
        and "\n".join(lines[span.first_line - 1 : span.last_line]) == span.quote
        and hashlib.sha256(page["text"].encode()).hexdigest() == page["text_hash"]
    )


def verify_inputs(manifest, content, catalogue_content, reference_content):
    """Original, independently selected reference and dated catalogue are local inputs."""
    spec = load(Manifest, manifest)
    source = spec.original
    if (
        not isinstance(content, bytes)
        or len(content) != source.byte_length
        or hashlib.sha256(content).hexdigest() != source.sha256
        or not content.startswith(b"%PDF-")
        or hashlib.sha256(catalogue_content).hexdigest() != spec.catalogue_sha256
        or hashlib.sha256(reference_content).hexdigest() != spec.independent_reference_sha256
        or vertex.decode(reference_content) != [r.model_dump(mode="json") for r in spec.references]
    ):
        raise ValueError("HDFC_PINNED_INPUT_DIFFERS")
    catalogue = vertex.decode(catalogue_content)
    if catalogue.get("catalogue_version") != spec.catalogue_version:
        raise ValueError("HDFC_CATALOGUE_VERSION_DIFFERS")
    rows = catalogue["rows"]
    pages = []
    for start, end in spec.decoder_windows:
        extracted = monthly_pdf.extract(content, start=start, end=end)
        if extracted["document_pages"] != source.physical_page_count:
            raise ValueError("HDFC_ORIGINAL_PAGE_COUNT_DIFFERS")
        pages.extend(extracted["pages"])
    pages.sort(key=lambda p: p["page"])
    edition_text = " ".join(" ".join(e.quote.split()).casefold() for e in spec.edition_evidence)
    printed_dates = (
        source.reporting_date.isoformat(),
        source.reporting_date.strftime("%d %B %Y").casefold(),
        source.reporting_date.strftime("%d %b %Y").casefold(),
    )
    if any(not span_valid(e, pages) for e in spec.edition_evidence) or not any(
        day in edition_text for day in printed_dates
    ):
        raise ValueError("HDFC_PRINTED_EDITION_EVIDENCE_REQUIRED")
    for subject in spec.subjects:
        if any(not span_valid(e, pages) for e in subject.identity_evidence):
            raise ValueError("HDFC_IDENTITY_SPAN_DIFFERS")
        if subject.identity:
            identity = subject.identity
            hits = [r for r in rows if r["amfi_scheme_code"] == identity.code]
            if len(hits) != 1:
                raise ValueError("HDFC_UNIQUE_CATALOGUE_IDENTITY_REQUIRED")
            row = hits[0]
            isins = sorted(
                filter(None, (row["isin_growth_or_div_payout"], row["isin_div_reinvest"]))
            )
            proof = "\n".join(e.quote for e in subject.identity_evidence)
            if (
                row["plan_type"] != identity.plan
                or row["option_type"] != identity.option
                or row["scheme_name"] != identity.scheme_name
                or isins != sorted(identity.isins)
                or identity.scheme_name not in proof
                or not any(isin in proof for isin in identity.isins)
                or "regular" not in proof.casefold()
                or identity.option.casefold() not in proof.casefold()
            ):
                raise ValueError("HDFC_SOURCE_CATALOGUE_IDENTITY_DIFFERS")
    if any(not span_valid(e, pages) for r in spec.references for e in r.evidence):
        raise ValueError("HDFC_REFERENCE_SPAN_DIFFERS")
    return spec, pages


def compare_reply(case, raw):
    """Ground spans and expose quality gaps; never certify model semantics or identity."""
    if len(raw) > vertex.MAX_RESPONSE:
        raise ValueError("HDFC_RESPONSE_BOUND")
    reply = load(Reply, raw)
    spec = load(Manifest, case["manifest"])
    subjects = {s.key: s for s in spec.subjects}
    evaluated = []
    for claim in reply.claims:
        subject = subjects.get(claim.subject)
        reason = (
            "UNKNOWN_SUBJECT"
            if subject is None
            else "WRONG_SCOPE_OR_IDENTITY_HELD"
            if subject.scope in {"wrong_scope", "held"}
            else "SOURCE_EVIDENCE_INVALID"
            if not claim.evidence or any(not span_valid(e, case["pages"]) for e in claim.evidence)
            else "MODEL_WITHHELD"
            if claim.status != "candidate"
            else "CALCULATION_REVIEW_REQUIRED"
            if claim.origin == "calculated"
            else "AI_INFERENCE_REVIEW_REQUIRED"
            if claim.origin == "ai_inferred"
            else "UNKNOWN_ORIGIN"
            if claim.origin == "unknown"
            else "SOURCE_VALUE_NOT_IN_SPAN"
            if claim.raw_value not in "\n".join(e.quote for e in claim.evidence)
            else "SEMANTICS_REQUIRE_OWNER_REVIEW"
        )
        evaluated.append(
            {
                "claim": claim.model_dump(mode="json"),
                "subject": subject.model_dump(mode="json") if subject else None,
                "reason": reason,
                "review_state": "UNREVIEWED",
                "facts_accepted": False,
            }
        )
    references = []
    for ref in spec.references:
        claims = [
            c
            for c in evaluated
            if (c["claim"]["subject"], c["claim"]["field"]) == (ref.subject, ref.field)
        ]
        status = (
            "MISSING"
            if not claims
            else "CONFLICTING_CLAIMS"
            if len(claims) != 1
            else "WRONG_SCOPE"
            if claims[0]["reason"] in {"UNKNOWN_SUBJECT", "WRONG_SCOPE_OR_IDENTITY_HELD"}
            else "UNSUPPORTED"
            if claims[0]["reason"] != "SEMANTICS_REQUIRE_OWNER_REVIEW"
            else "RAW_MATCH_PENDING_REVIEW"
            if claims[0]["claim"]["raw_value"] == ref.expected_raw
            else "VALUE_DIFFERENCE"
        )
        references.append({"reference": ref.model_dump(mode="json"), "status": status})
    selected = set(spec.selected_pages)
    return {
        "format": "hdfc-review-candidates-v1",
        "manifest_sha256": fingerprint(case["manifest"]),
        "claims": evaluated,
        "reference_checks": references,
        "quality_counts": dict(sorted(Counter(r["status"] for r in references).items())),
        "page_coverage": [
            {
                "page": p,
                "state": "EXTRACTED_REVIEW_CANDIDATES" if p in selected else "NOT_IN_FIRST_BATCH",
            }
            for p in range(1, spec.original.physical_page_count + 1)
        ],
        "sections": list(spec.sections),
        "subjects": [s.model_dump(mode="json") for s in spec.subjects],
        "review_state": "UNREVIEWED",
        "facts_accepted": False,
        "publication": "NOT_ATTEMPTED",
    }


def owner_report(batch_id, document):
    """Readable private report from known staged content; no business reconciliation."""
    result = document["candidates"]
    lines = [
        "HDFC first-batch review — UNREVIEWED",
        f"Batch: {batch_id}",
        f"Source: {document['source_id']}",
        "Original provenance: " + json.dumps(document["manifest"]["original"], sort_keys=True),
        "Runtime/source/image binding: " + json.dumps(document["runtime"], sort_keys=True),
        "Catalogue: "
        + json.dumps(
            {k: document["manifest"][k] for k in ("catalogue_version", "catalogue_sha256")},
            sort_keys=True,
        ),
        f"Model: {document['model']}; request: {document['request_sha256']}",
        f"Selected pages: {document['selected_pages']}",
        "Printed span agreement is not a semantic acceptance or a canonical fact.",
        "Claims (literal values; calculated and AI-inferred remain separate):",
    ]
    for item in result["claims"]:
        c = item["claim"]
        # JSON encoding keeps source-controlled newlines/control characters unambiguous.
        lines.append(
            json.dumps(
                {
                    "subject": c["subject"],
                    "kind": c["kind"],
                    "field": c["field"],
                    "raw_label": c["raw_label"],
                    "raw_value": c["raw_value"],
                    "normalized_value": c["normalized_value"],
                    "unit": c["unit"],
                    "date": c["field_date"],
                    "origin": c["origin"],
                    "reason": item["reason"],
                    "evidence": c["evidence"],
                    "formula": c["formula"],
                    "inputs": c["calculation_inputs"],
                },
                ensure_ascii=False,
            )
        )
    lines.extend(
        [
            "Reference checks: " + json.dumps(result["reference_checks"], ensure_ascii=False),
            "Quality counts: " + json.dumps(result["quality_counts"], sort_keys=True),
            "All-page coverage: " + json.dumps(result["page_coverage"]),
            "Sections: " + json.dumps(result["sections"], ensure_ascii=False),
            "Subjects: " + json.dumps(result["subjects"], ensure_ascii=False),
            "Model receipt/usage/timings: " + json.dumps(document["model_receipt"], sort_keys=True),
            "Cost reserve USD9; actual billing remains unverified.",
            "STOP. No further batch, business reconciliation or publication.",
        ]
    )
    return "\n".join(lines) + "\n"
