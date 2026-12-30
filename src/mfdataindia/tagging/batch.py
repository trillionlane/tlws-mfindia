"""Offline candidate staging. No source certification, tag write or provider path."""

from datetime import date
from decimal import Decimal, InvalidOperation
import hashlib
import json
from . import policy

VERSION = "mfdata-tag-batch-candidate-v1"
FIELDS = (
    "market_cap_mix",
    "benchmark_tiers",
    "stated_horizon",
    "portfolio_concentration",
    "selection_method",
)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def prepare(codes, documents, assessments, *, census=None, existing=()):
    """Reconcile every code/field; supported means candidate, never accepted tag."""
    if (
        type(codes) is not list
        or not codes
        or len(codes) > policy.MAX_FUNDS
        or any(type(c) is not int or c <= 0 for c in codes)
        or len(set(codes)) != len(codes)
    ):
        raise ValueError("BATCH_ROSTER_INVALID")
    mappings = {}
    if census is not None:
        prepared = policy.prepare(census)
        if {r["code"] for r in census} != set(codes):
            raise ValueError("BATCH_CENSUS_DIFFERS")
        mappings = {a["code"]: a["family_id"] for a in prepared["assessments"]}
    source = {}
    for raw in documents:
        if type(raw) is not bytes or len(raw) > 1048576:
            raise ValueError("BATCH_SOURCE_BOUND")
        key = digest(raw)
        if key in source:
            raise ValueError("BATCH_DUPLICATE_SOURCE")
        source[key] = json.loads(raw, parse_float=Decimal)
    slots = {(c, f): [] for c in codes for f in FIELDS}
    for a in assessments:
        if type(a) is not dict or (a.get("code"), a.get("field")) not in slots:
            raise ValueError("BATCH_ASSESSMENT_TARGET")
        slots[a["code"], a["field"]].append(a)
    output = []
    for (code, field), claims in sorted(slots.items()):
        row = {
            "code": code,
            "field": field,
            "family_id": mappings.get(code),
            "status": "held",
            "reason": "MISSING_EVIDENCE",
            "facts": [],
        }
        facts = []
        reasons = []
        for a in claims:
            try:
                doc = source[a["source_sha256"]]
                # Documents are structured retained source observations, not page hints.
                if set(a) != {"code", "field", "source_sha256", "page", "edition", "scope"}:
                    raise ValueError("CLAIM_SHAPE")
                if a["scope"] not in ("code", "family"):
                    raise ValueError("IDENTITY_HOLD")
                if a["scope"] == "family" and not mappings.get(code):
                    raise ValueError("FAMILY_AMBIGUOUS")
                if (
                    doc["page"] != a["page"]
                    or type(a["page"]) is not int
                    or a["page"] <= 0
                    or doc["edition"] != a["edition"]
                    or code not in doc["exact_codes"]
                ):
                    raise ValueError("SOURCE_IDENTITY_PAGE_EDITION")
                date.fromisoformat(doc["edition"])
                values = doc["fields"][field]
                for v in values:
                    if set(v) != {"value", "unit", "reporting_date", "kind", "quote"}:
                        raise ValueError("FIELD_SHAPE")
                    if not v["reporting_date"]:
                        raise ValueError("MISSING_DATE")
                    date.fromisoformat(v["reporting_date"])
                    if v["kind"] != (
                        "holdings"
                        if field in ("market_cap_mix", "portfolio_concentration")
                        else "stated"
                    ):
                        raise ValueError("HOLDINGS_NOT_MANDATE")
                    if v["unit"] not in ("PERCENT", "YEARS", "LITERAL") or not v["quote"]:
                        raise ValueError("UNIT_OR_QUOTE")
                    value = v["value"]
                    if v["unit"] != "LITERAL":
                        value = Decimal(str(value))
                        if (
                            not value.is_finite()
                            or value < 0
                            or (v["unit"] == "PERCENT" and value > 100)
                        ):
                            raise ValueError("NUMERIC_BOUND")
                        value = str(value)
                    if str(v["value"]) not in v["quote"]:
                        raise ValueError("VALUE_WITNESS")
                    facts.append(
                        dict(
                            v,
                            value=value,
                            source_sha256=a["source_sha256"],
                            page=a["page"],
                            edition=a["edition"],
                            scope=a["scope"],
                        )
                    )
            except (KeyError, TypeError, ValueError, InvalidOperation):
                reasons.append("FIELD_EVIDENCE_HELD")
        keys = {policy.digest(f): f for f in facts}
        if len(keys) != len(facts):
            reasons.append("DUPLICATE_EVIDENCE")
        # Independent dimensions retained; conflicting sources remain visible, never last-wins.
        identities = {(f["unit"], f["reporting_date"], f["quote"]) for f in facts}
        if len(identities) > 1 and len({f["source_sha256"] for f in facts}) > 1:
            reasons.append("SOURCE_CONFLICT")
        row["facts"] = [keys[k] for k in sorted(keys)]
        if facts and not reasons:
            row.update(status="candidate", reason="STRUCTURED_SOURCE_CANDIDATE_NOT_CERTIFIED")
        elif reasons:
            row["reason"] = sorted(set(reasons))
        row["evidence_key"] = policy.digest(
            {
                "version": VERSION,
                "taxonomy": policy.VERSION,
                "code": code,
                "field": field,
                "facts": row["facts"],
            }
        )
        row["existing_equivalent"] = row["evidence_key"] in existing
        output.append(row)
    return {
        "format": VERSION,
        "taxonomy": policy.VERSION,
        "rows": output,
        "codes": len(codes),
        "slots": len(output),
        "tags_published": 0,
        "publication_permitted": False,
        "accepted_tags_unchanged": True,
    }
