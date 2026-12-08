"""Store and reconcile HDFC review drafts without touching published fund facts."""

import hashlib
import json
import re
from calendar import monthrange
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
from urllib.parse import urlsplit

from psycopg.types.json import Jsonb
from pydantic import Field, field_validator, model_validator

from mfdataindia.enrichment import monthly_pdf, store
from mfdataindia.enrichment.factsheet_reader import FIELDS, SHA, Evidence, Frozen
from mfdataindia.enrichment.schemas import Identity
from mfdataindia.review.policy import fingerprint

AMC = "HDFC Mutual Fund"
SCHEME = "HDFC Flexi Cap Fund"
OPTIONS = {101762: "GROWTH", 101763: "IDCW"}
SCOPES = {
    "closing_aum": "scheme",
    "ber": "regular_plan",
    "ter": "regular_plan",
    "primary_benchmark": "scheme",
    "managers": "scheme",
    "scheme_risk": "scheme",
}
UNITS = {
    "closing_aum": "INR_crore",
    "ber": "percent",
    "ter": "percent",
    "primary_benchmark": "name",
    "managers": "manager_assignments",
    "scheme_risk": "risk_category",
}
RISK_LEVELS = {"Low", "Low to Moderate", "Moderate", "Moderately High", "High", "Very High"}
DECIMAL_TEXT = re.compile(r"(?:0|[1-9][0-9]{0,12})(?:\.[0-9]{1,8})?")
ShortText = Annotated[str, Field(min_length=1, max_length=250, pattern=r"^\S(?:[^\r\n]*\S)?$")]


class Manager(Frozen):
    name: ShortText
    responsibility: ShortText | None = None
    managing_since: date | None = None


class Observation(Frozen):
    field: Literal["closing_aum", "ber", "ter", "primary_benchmark", "managers", "scheme_risk"]
    scope: Literal["scheme", "regular_plan"]
    unit: Literal["INR_crore", "percent", "name", "manager_assignments", "risk_category"]
    status: Literal["candidate", "unknown", "conflict"]
    value: ShortText | tuple[Manager, ...] | None = None
    as_of: date | None = None
    evidence: tuple[Evidence, ...] = Field(default=(), max_length=8)
    reason: ShortText | None = None

    @model_validator(mode="after")
    def validate_observation(self):
        if (self.scope, self.unit) != (SCOPES[self.field], UNITS[self.field]):
            raise ValueError("the field scope or unit differs from the HDFC pilot contract")
        if self.status != "candidate":
            if self.value is not None or not self.reason:
                raise ValueError("a withheld observation requires a reason and a null value")
            return self
        if self.value is None or not self.evidence or self.reason is not None:
            raise ValueError("a candidate requires a value and source evidence")
        if self.field == "managers":
            if not isinstance(self.value, tuple) or not 1 <= len(self.value) <= 15:
                raise ValueError("manager assignments must be a nonempty bounded list")
            if len(
                {(manager.name.casefold(), manager.responsibility) for manager in self.value}
            ) != len(self.value):
                raise ValueError("duplicate manager assignment")
        elif not isinstance(self.value, str):
            raise ValueError("this observation requires a scalar value")
        elif self.field in {"closing_aum", "ber", "ter"}:
            if not DECIMAL_TEXT.fullmatch(self.value):
                raise ValueError("financial amounts must be plain decimal strings")
            amount = Decimal(self.value)
            if self.field == "closing_aum" and self.as_of is None:
                raise ValueError("closing AUM requires an explicit date")
            if self.field in {"ber", "ter"} and (amount > 10 or self.as_of is None):
                raise ValueError("expense ratios require a percentage and an explicit date")
        elif self.field == "scheme_risk" and self.value not in RISK_LEVELS:
            raise ValueError("unsupported riskometer label")
        return self


class Factsheet(Frozen):
    identity: Identity
    reporting_date: date
    source_sha256: str = Field(pattern=SHA)
    source_url: str = Field(max_length=1000)
    pages: tuple[int, int]
    observations: tuple[Observation, ...] = Field(min_length=6, max_length=6)

    @field_validator("source_url")
    @classmethod
    def issuer_pdf(cls, url):
        parts = urlsplit(url)
        if (
            (parts.scheme, parts.netloc) != ("https", "files.hdfcfund.com")
            or not parts.path.lower().endswith(".pdf")
            or parts.fragment
        ):
            raise ValueError("an issuer-hosted HDFC PDF URL is required")
        return url

    @model_validator(mode="after")
    def validate_edition(self):
        first, second = self.pages
        if not 1 <= first < second <= 400 or second != first + 1:
            raise ValueError("the HDFC panel and its continuation must be adjacent")
        identity = self.identity
        if (
            identity.amc != AMC
            or identity.scheme_name != SCHEME
            or identity.plan != "REGULAR"
            or OPTIONS.get(identity.code) != identity.option
            or not identity.isins
        ):
            raise ValueError("only the exact HDFC Flexi Cap Regular pilot variants are supported")
        if {item.field for item in self.observations} != set(FIELDS):
            raise ValueError("each pilot field must be represented exactly once")
        day = self.reporting_date
        if day.day != monthrange(day.year, day.month)[1]:
            raise ValueError("HDFC reporting date must be month end")
        if any(item.as_of and item.as_of > self.reporting_date for item in self.observations):
            raise ValueError("a field date is later than the report")
        if any(
            manager.managing_since and manager.managing_since > self.reporting_date
            for item in self.observations
            if isinstance(item.value, tuple)
            for manager in item.value
        ):
            raise ValueError("manager appointment is later than the report")
        if any(
            e.source_sha256 != self.source_sha256 or e.page not in self.pages
            for item in self.observations
            for e in item.evidence
        ):
            raise ValueError("evidence is outside the pinned issuer edition and pages")
        return self


class Draft(Factsheet):
    format: Literal["hdfc-factsheet-draft-v1"] = "hdfc-factsheet-draft-v1"
    extractor_version: ShortText
    model_version: ShortText | None = None


class Reference(Factsheet):
    format: Literal["hdfc-factsheet-reference-v1"] = "hdfc-factsheet-reference-v1"
    reviewed_by: ShortText


def verify_evidence(factsheet: Factsheet, content: bytes):
    """Verify source bytes and exact line spans with the existing bounded decoder."""
    if hashlib.sha256(content).hexdigest() != factsheet.source_sha256:
        raise ValueError("HDFC PDF hash differs from the submitted edition")
    first, second = factsheet.pages
    decoded = monthly_pdf.extract(content, start=first, end=second)
    pages = {page["page"]: page for page in decoded["pages"]}
    printed_month = factsheet.reporting_date.strftime("%B %Y")
    for physical_page, page in pages.items():
        lines = {" ".join(line.split()) for line in page["text"].splitlines()}
        footer = re.compile(rf"{physical_page}\s*\|\s*{printed_month}")
        if SCHEME not in lines or not any(footer.fullmatch(line) for line in lines):
            raise ValueError("HDFC scheme or reporting month does not match the retained pages")
    for observation in factsheet.observations:
        for evidence in observation.evidence:
            page = pages[evidence.page]
            lines = page["text"].splitlines()
            if (
                page["text_hash"] != evidence.text_sha256
                or not 1 <= evidence.first_line <= evidence.last_line <= len(lines)
                or "\n".join(lines[evidence.first_line - 1 : evidence.last_line]) != evidence.quote
            ):
                raise ValueError(
                    f"HDFC {observation.field} evidence does not match the retained PDF"
                )


def _get(conn, draft_id):
    row = conn.execute(
        "SELECT draft FROM mf_hdfc.hdfc_factsheet WHERE draft_id = %s", (draft_id,)
    ).fetchone()
    if not row:
        raise ValueError("HDFC factsheet draft does not exist")
    return row["draft"]


def stage(conn, draft: Draft, content: bytes):
    verify_evidence(draft, content)
    if store.identity(conn, draft.identity.code) != draft.identity.model_dump(mode="json"):
        raise ValueError("HDFC draft identity differs from the existing scheme catalogue")
    document = draft.model_dump(mode="json")
    draft_id = fingerprint(document)
    cursor = conn.execute(
        """INSERT INTO mf_hdfc.hdfc_factsheet
               (draft_id, amfi_scheme_code, reporting_date, source_sha256, draft)
           VALUES (%s, %s, %s, %s, %s) ON CONFLICT (draft_id) DO NOTHING""",
        (draft_id, draft.identity.code, draft.reporting_date, draft.source_sha256, Jsonb(document)),
    )
    if _get(conn, draft_id) != document:
        raise ValueError("HDFC draft replay differs from saved content")
    return {"draft_id": draft_id, "inserted": cursor.rowcount == 1}


def _value(observation):
    if isinstance(observation.value, tuple):
        return sorted(
            (entry.name.casefold(), entry.responsibility or "", str(entry.managing_since))
            for entry in observation.value
        )
    if observation.field in {"closing_aum", "ber", "ter"}:
        return Decimal(observation.value)
    return observation.value


def compare(draft: Draft, reference: Reference):
    for key in ("identity", "reporting_date", "source_sha256", "source_url", "pages"):
        if getattr(draft, key) != getattr(reference, key):
            raise ValueError(f"HDFC reconciliation requires the same {key}")
    expected = {item.field: item for item in reference.observations}
    fields = []
    for actual in draft.observations:
        reviewed = expected[actual.field]
        if (
            actual.status == "conflict"
            or reviewed.status == "conflict"
            or actual.status != reviewed.status
        ):
            result = "difference"
        elif actual.status == "unknown":
            result = "unknown"
        elif _value(actual) == _value(reviewed) and actual.as_of == reviewed.as_of:
            result = "match"
        else:
            result = "difference"
        fields.append(
            {
                "field": actual.field,
                "scope": SCOPES[actual.field],
                "unit": UNITS[actual.field],
                "result": result,
                "draft": actual.model_dump(mode="json"),
                "reference": reviewed.model_dump(mode="json"),
            }
        )
    return fields


def reconcile(conn, draft_id: str, reference: Reference, content: bytes):
    draft = Draft.model_validate_json(json.dumps(_get(conn, draft_id)))
    fields = compare(draft, reference)
    verify_evidence(reference, content)
    report = {
        "format": "hdfc-factsheet-reconciliation-v1",
        "draft_id": draft_id,
        "reference_sha256": fingerprint(reference.model_dump(mode="json")),
        "reviewed_by": reference.reviewed_by,
        "counts": {
            result: sum(field["result"] == result for field in fields)
            for result in ("match", "difference", "unknown")
        },
        "fields": fields,
    }
    reconciliation_id = fingerprint(report)
    cursor = conn.execute(
        """INSERT INTO mf_hdfc.hdfc_factsheet_reconciliation (reconciliation_id, draft_id, report)
           VALUES (%s, %s, %s) ON CONFLICT (reconciliation_id) DO NOTHING""",
        (reconciliation_id, draft_id, Jsonb(report)),
    )
    saved = conn.execute(
        "SELECT report FROM mf_hdfc.hdfc_factsheet_reconciliation WHERE reconciliation_id = %s",
        (reconciliation_id,),
    ).fetchone()
    if not saved or saved["report"] != report:
        raise ValueError("HDFC reconciliation replay differs from saved content")
    return {"reconciliation_id": reconciliation_id, "inserted": cursor.rowcount == 1, **report}
