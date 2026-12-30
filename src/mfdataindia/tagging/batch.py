"""Offline candidate staging. No source certification, tag write or provider path."""

from datetime import date
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re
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


def _numeric_witness(quote, value, unit_pattern):
    """Inspect the maximal number-like expression, never a numeric suffix."""
    if not quote.isascii() or len(quote) > 256:
        return False
    signs = "+-"
    for unit in re.finditer(unit_pattern + r"(?!\w)", quote, re.IGNORECASE):
        end = unit.start()
        start = end
        while start:
            c = quote[start - 1]
            if c.isdecimal() or c.isspace() or c in signs + ".,/":
                start -= 1
            else:
                break
        expression = quote[start:end].strip()
        if (
            start
            and (quote[start - 1].isalnum() or quote[start - 1] == "_")
            and not quote[start:end][:1].isspace()
        ):
            continue
        if re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)", expression):
            if Decimal(expression) == Decimal(value):
                return True
    return False


def prepare(
    codes, documents, assessments, *, census=None, census_receipt=None, census_raw=None, existing=()
):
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
        if not set(codes) <= {r["code"] for r in census}:
            raise ValueError("BATCH_CENSUS_DIFFERS")
        if (
            type(census_receipt) is not dict
            or census_receipt.get("catalogue_census_hash") != prepared["catalogue_census_hash"]
            or census_receipt.get("family_projection_hash") != prepared["family_projection_hash"]
        ):
            raise ValueError("CURRENT_FAMILY_CAPTURE_DIFFERS")
        if census_raw is not None:
            from .semantic_reuse import bind_census

            trusted = bind_census(
                census,
                captured_raw=census_raw,
                catalogue_census_hash=prepared["catalogue_census_hash"],
                family_projection_hash=prepared["family_projection_hash"],
            )
            mappings = {a["code"]: a["family_id"] for a in trusted["assessments"]}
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
        if (
            type(a) is not dict
            or type(a.get("code")) is not int
            or type(a.get("field")) is not str
            or (a.get("code"), a.get("field")) not in slots
        ):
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
                    type(doc["page"]) is not int
                    or type(doc["exact_codes"]) is not list
                    or any(type(c) is not int for c in doc["exact_codes"])
                    or type(doc["edition"]) is not str
                    or type(a["edition"]) is not str
                    or doc["page"] != a["page"]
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
                    expected_unit = {
                        "market_cap_mix": "PERCENT",
                        "portfolio_concentration": "PERCENT",
                        "stated_horizon": "YEARS",
                        "benchmark_tiers": "LITERAL",
                        "selection_method": "LITERAL",
                    }[field]
                    if (
                        v["unit"] != expected_unit
                        or type(v["quote"]) is not str
                        or not v["quote"]
                        or type(v["value"]) is not str
                        or not v["value"]
                    ):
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
                    unit_pattern = {"YEARS": r"years?", "PERCENT": r"(?:%|percent)"}.get(v["unit"])
                    if unit_pattern:
                        witnessed = _numeric_witness(v["quote"], v["value"], unit_pattern)
                    else:
                        pattern = r"(?<!\w)" + re.escape(v["value"]) + r"(?!\w)"
                        witnessed = bool(re.search(pattern, v["quote"], re.IGNORECASE))
                    if not witnessed:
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
        by_date = {}
        for f in facts:
            normalized = Decimal(f["value"]) if f["unit"] != "LITERAL" else f["value"]
            by_date.setdefault((f["unit"], f["reporting_date"]), set()).add(normalized)
        if any(len(values) > 1 for values in by_date.values()):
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
        row["existing_equivalent"] = False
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
        "excluded_census_codes": sorted({r["code"] for r in census} - set(codes)) if census else [],
        "publication_receipt_verified": False,
    }
