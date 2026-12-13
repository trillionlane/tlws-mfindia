"""EL-01 local source facts only. No acquisition, canonical joins or publication."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, Inexact, Rounded, localcontext
import hashlib
import json
import os
from pathlib import Path
import re
import stat

PROFILE = "amfi-revised-ter-15-v1"
FORMAT = "local-ter-input-v1"
PLANS = (("r", "REGULAR"), ("d", "DIRECT"))
MEASURES = (
    ("ber", "BER", "Base Expense Ratio (BER)", "BER", "base_expense_ratio"),
    ("brokerage", "BROKERAGE", "Brokerage cost", "COMPONENT", None),
    (
        "transaction_cost",
        "TRANSACTION_COST",
        "Transaction Cost incurred for the purpose of execution of trade",
        "COMPONENT",
        None,
    ),
    ("statutory_levies", "STATUTORY_LEVIES", "Statutory Levies (including GST)", "COMPONENT", None),
    ("ter", "TOTAL_TER", "Total TER", "TER", "reported_total_expense_ratio"),
)
TEXT_FIELDS = ("nsdl_scheme_code", "scheme_name", "scheme_type", "scheme_category", "ter_date")
RATES = tuple(prefix + "_" + m[0] for prefix, _ in PLANS for m in MEASURES)
FIELDS = TEXT_FIELDS + RATES
HEADERS = ("NSDL Scheme Code", "Scheme Name", "Scheme Type", "Scheme Category", "TER Date") + tuple(
    ("Regular" if plan == "REGULAR" else "Direct") + " Plan - " + m[2] + " (%)"
    for _, plan in PLANS
    for m in MEASURES
)
LIMITS = {
    "json": 16 * 1024 * 1024,
    "xlsx": 16 * 1024 * 1024,
    "converter": 1024 * 1024,
    "verification": 1024 * 1024,
    "register": 1024 * 1024,
}
MAX_ROWS, MAX_OUTPUT = 50000, 256 * 1024 * 1024
MISSING = object()


class LocalTerError(ValueError):
    """Fixed local stop; callers must not retry or replace existing output."""


@dataclass(frozen=True)
class Number:
    raw: str


def require(value, reason):
    if not value:
        raise LocalTerError(reason)


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "DUPLICATE_JSON_KEY")
        result[key] = value
    return result


def nonfinite(_):
    raise LocalTerError("NONFINITE_JSON_NUMBER")


def load(raw, *, tokens=False):
    try:
        return json.loads(
            raw,
            object_pairs_hook=unique,
            parse_constant=nonfinite,
            parse_int=Number if tokens else int,
            parse_float=Number if tokens else Decimal,
        )
    except (ValueError, UnicodeError, RecursionError):
        raise LocalTerError("JSON_INVALID_OR_DUPLICATE") from None


def literal(value):
    if type(value) is Number:
        return {"json_number": value.raw}
    if type(value) is dict:
        return {k: literal(v) for k, v in value.items()}
    if type(value) is list:
        return [literal(v) for v in value]
    return value


def encoded(value):
    return (
        json.dumps(
            value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
        + "\n"
    ).encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def profile():
    return {
        "id": PROFILE,
        "fields": list(FIELDS),
        "headers": list(HEADERS),
        "unit": "PERCENT",
        "measure_semantics": {
            measure: {"expense_basis": basis, "source_disclosure_field": semantic}
            for _, measure, _, basis, semantic in MEASURES
        },
        "plans": [p for _, p in PLANS],
        "rate_domain": "unsigned JSON number, 0..100, scale <=4, token <=64 characters",
        "not_applicable_token": "N/A",
        "zeros": "explicit source zero; plan availability not inferred",
        "reconciliation": "exact BER + brokerage + transaction cost + levies minus reported TER; no tolerance",
        "latest": "actual maximum source date; all equal-date occurrences retained and held; no forward fill",
        "identity": "opaque NSDL; no canonical crosswalk supplied; no AMFI derivation or fuzzy join",
        "publication_allowed": False,
    }


def local_file(pin, limit):
    require(type(pin) is dict and set(pin) == {"path", "sha256", "bytes"}, "FILE_PIN_SCHEMA")
    require(
        type(pin["path"]) is str
        and Path(pin["path"]).is_absolute()
        and type(pin["bytes"]) is int
        and 0 < pin["bytes"] <= limit
        and type(pin["sha256"]) is str
        and re.fullmatch(r"[0-9a-f]{64}", pin["sha256"]),
        "FILE_PIN_INVALID",
    )
    path = Path(pin["path"])
    before = path.lstat()
    require(stat.S_ISREG(before.st_mode) and before.st_size == pin["bytes"], "LOCAL_FILE_DRIFT")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as stream:
        opened = os.fstat(stream.fileno())
        require(
            (opened.st_dev, opened.st_ino) == (before.st_dev, before.st_ino), "LOCAL_FILE_DRIFT"
        )
        raw = stream.read(limit + 1)
    after = path.lstat()

    def fields(x):
        return (x.st_dev, x.st_ino, x.st_size, x.st_mtime_ns, x.st_ctime_ns)

    require(
        fields(before) == fields(after)
        and len(raw) == pin["bytes"]
        and digest(raw) == pin["sha256"],
        "LOCAL_FILE_DRIFT",
    )
    return raw


def month_contract(period):
    require(
        type(period) is str and re.fullmatch(r"(0[1-9]|1[0-2])-[1-9][0-9]{3}", period),
        "PERIOD_INVALID",
    )
    month, year = map(int, period.split("-"))
    start = year if month >= 4 else year - 1
    require(start >= 1 and start + 1 <= 9999, "FINANCIAL_YEAR_INVALID")
    return year, month, f"{start:04d}-{start + 1:04d}"


def intake(manifest_raw, period):
    manifest = load(manifest_raw)
    require(
        type(manifest) is dict
        and set(manifest)
        == {
            "format",
            "source_profile",
            "period",
            "financial_year",
            "official_source_intake",
            "authority_reference",
            "converter_symbol",
            "files",
        },
        "MANIFEST_SCHEMA",
    )
    year, month, fy = month_contract(period)
    require(
        manifest["format"] == FORMAT
        and manifest["source_profile"] == PROFILE
        and manifest["period"] == period
        and manifest["financial_year"] == fy
        and manifest["official_source_intake"] == "OWNER_ACCEPTED"
        and type(manifest["authority_reference"]) is str
        and manifest["authority_reference"].strip()
        and manifest["converter_symbol"] == "_convert_ter_excel"
        and type(manifest["files"]) is dict
        and set(manifest["files"]) == set(LIMITS),
        "MANIFEST_BINDING",
    )
    raw = {key: local_file(manifest["files"][key], limit) for key, limit in LIMITS.items()}
    require(raw["xlsx"].startswith(b"PK\x03\x04"), "WORKBOOK_SIGNATURE")
    register = load(raw["register"])
    require(
        type(register) is dict
        and register.get("nav_excluded") is True
        and type(register.get("files")) is list,
        "REGISTER_INVALID",
    )
    for kind in ("json", "xlsx"):
        pin = manifest["files"][kind]
        entries = [r for r in register["files"] if type(r) is dict and r.get("path") == pin["path"]]
        require(
            len(entries) == 1
            and all(entries[0].get(k) == pin[k] for k in ("path", "bytes", "sha256"))
            and entries[0].get("dataset") == "TER"
            and entries[0].get("read_only_input") is True
            and entries[0].get("official_source_intake") == "OWNER_ACCEPTED",
            "REGISTER_BINDING",
        )
    doc, verification = load(raw["json"], tokens=True), load(raw["verification"])
    require(
        type(doc) is dict
        and set(doc)
        == {"source", "financial_year", "month", "captured_at", "total_records", "data"}
        and type(doc["data"]) is list
        and len(doc["data"]) <= MAX_ROWS,
        "SOURCE_SCHEMA_OR_BOUND",
    )
    require(
        doc["month"] == period
        and doc["financial_year"] == fy
        and type(doc["total_records"]) is Number
        and doc["total_records"].raw == str(len(doc["data"])),
        "SOURCE_PERIOD_OR_COUNT",
    )
    require(
        type(doc["source"]) is str
        and 0 < len(doc["source"]) <= 2048
        and type(doc["captured_at"]) is str
        and re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-9]{2})?",
            doc["captured_at"],
        ),
        "SOURCE_METADATA",
    )
    try:
        capture = datetime.fromisoformat(doc["captured_at"])
    except ValueError:
        raise LocalTerError("CAPTURE_METADATA_INVALID") from None
    require(
        type(verification) is dict
        and verification.get("workbook_headers") == list(HEADERS)
        and verification.get("workbook_sheet") == "TER_Revised"
        and verification.get("workbook_json_equal_under_existing_converter") is True
        and type(verification.get("json_rows")) is int
        and verification.get("json_rows") == len(doc["data"])
        and type(verification.get("workbook_rows")) is int
        and verification.get("workbook_rows") == len(doc["data"])
        and type(verification.get("skipped_blank_name_rows")) is int
        and verification["skipped_blank_name_rows"] >= 0,
        "VERIFICATION_BINDING",
    )
    metadata = verification.get("source_metadata", {})
    require(
        type(metadata) is dict
        and all(
            metadata.get(k) == doc[k] for k in ("source", "financial_year", "month", "captured_at")
        )
        and metadata.get("total_records") == str(len(doc["data"])),
        "VERIFICATION_PERIOD_OR_SOURCE",
    )
    pins = {
        k: {p: v for p, v in pin.items() if p != "path"} for k, pin in manifest["files"].items()
    }
    engine_hash = digest(Path(__file__).read_bytes())
    binding = {
        "parser_sha256": engine_hash,
        "pins": pins,
        "period": period,
        "financial_year": fy,
        "profile_sha256": digest(encoded(profile())),
    }
    lineage = {
        "snapshot_id": digest(encoded(binding)),
        "binding": binding,
        "manifest_sha256": digest(manifest_raw),
        "files": manifest["files"],
        "authority_reference": manifest["authority_reference"],
        "official_source_intake": "OWNER_ACCEPTED",
        "source_metadata_claims": {
            k: doc[k] for k in ("source", "financial_year", "month", "captured_at")
        },
        "capture_timezone": "UNKNOWN_NO_OFFSET" if capture.tzinfo is None else "EXPLICIT_OFFSET",
        "converter_symbol": manifest["converter_symbol"],
        "workbook_json_equality": "PINNED_ALL_ROW_VERIFICATION",
        "json_numeric_spelling_preserved": True,
        "workbook_xml_numeric_spelling_preserved": False,
        "source_row_basis": "DERIVED_JSON_ORDINAL_1_BASED",
        "workbook_row_mapping": "NOT_RECONSTRUCTED_CONVERTER_SKIPS_BLANK_NAMES",
        "workbook_blank_name_rows_omitted_by_converter": verification["skipped_blank_name_rows"],
        "field_lineage": {
            key: {"workbook_header": HEADERS[i], "workbook_column": i + 1, "workbook_row": None}
            for i, key in enumerate(FIELDS)
        },
        "profile": profile(),
        "parser_sha256": engine_hash,
    }
    return doc, lineage, year, month


def text(value, maximum=512):
    return (
        type(value) is str
        and 0 < len(value) <= maximum
        and bool(value.strip())
        and not any(ord(c) < 32 for c in value)
    )


def cell(value):
    if value is MISSING:
        return None, "MISSING", "FIELD_ABSENT", None
    if value is None or value == "":
        return None, "MISSING", "NULL" if value is None else "EMPTY", None
    if type(value) is str and value == "N/A":
        return None, "NOT_APPLICABLE", "EXPLICIT_SOURCE_TOKEN", None
    if type(value) is not Number:
        return None, "INVALID", "NONNUMERIC_TYPE", None
    spelling = value.raw
    try:
        require(len(spelling) <= 64, "NUMERIC_BOUND")
        number = Decimal(spelling)
        require(number.is_finite() and not number.is_signed() and 0 <= number <= 100, "RATE_DOMAIN")
        require(-4 <= number.as_tuple().exponent <= 4, "RATE_PRECISION")
        return number, "ZERO" if number == 0 else "NUMERIC", None, spelling
    except (ValueError, ArithmeticError):
        return None, "INVALID", "RATE_DOMAIN_OR_PRECISION", spelling


def stage(manifest_raw, period):
    doc, lineage, year, month = intake(manifest_raw, period)
    snapshot = lineage["snapshot_id"]
    rows, facts, collisions, latest, worklist = [], [], [], [], []
    groups, by_code = defaultdict(list), defaultdict(list)
    stats = {k: Counter() for k in RATES}
    sums = {k: Decimal(0) for k in RATES}
    residuals = {
        plan: {"nonzero_exact_residuals": 0, "max_absolute_residual": Decimal(0), "unavailable": 0}
        for _, plan in PLANS
    }
    with localcontext() as context:
        context.prec = 128
        context.traps[Inexact] = context.traps[Rounded] = True
        for index, original in enumerate(doc["data"], 1):
            record = original if type(original) is dict else {}
            problems = []
            if type(original) is not dict or set(original) != set(FIELDS):
                problems.append("ROW_SCHEMA")
            for field in TEXT_FIELDS[:-1]:
                if not text(record.get(field)):
                    problems.append("TEXT:" + field)
            if type(record.get("scheme_type")) is not str or record["scheme_type"] not in {
                "Open Ended",
                "Close Ended",
                "Interval Fund",
            }:
                problems.append("SCHEME_TYPE")
            dated = None
            try:
                token = record.get("ter_date")
                require(
                    type(token) is str and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", token),
                    "DATE",
                )
                dated = date.fromisoformat(token)
                require((dated.year, dated.month) == (year, month), "DATE_PERIOD")
            except (ValueError, TypeError):
                problems.append("DATE_OR_PERIOD")
                dated = None
            amounts = {key: cell(record.get(key, MISSING)) for key in RATES}
            checks = {}
            for prefix, plan in PLANS:
                values = [amounts[prefix + "_" + m[0]][0] for m in MEASURES]
                difference = (
                    None
                    if any(v is None for v in values)
                    else sum(values[:4], Decimal(0)) - values[4]
                )
                checks[plan] = {
                    "state": "UNAVAILABLE"
                    if difference is None
                    else ("EXACT" if difference == 0 else "RESIDUAL_UNRESOLVED"),
                    "residual": None if difference is None else str(difference),
                }
                if difference is None:
                    residuals[plan]["unavailable"] += 1
                elif difference != 0:
                    residuals[plan]["nonzero_exact_residuals"] += 1
                    residuals[plan]["max_absolute_residual"] = max(
                        residuals[plan]["max_absolute_residual"], abs(difference)
                    )
            row = {
                "source_row": index,
                "pointer": "/data/" + str(index - 1),
                "source_record": literal(original),
                "source_date": dated.isoformat() if dated else None,
                "issues": problems,
                "component_checks": checks,
                "canonical_target": None,
                "mapping_state": "UNRESOLVED",
                "plan_availability": "NOT_INFERRED_FROM_RATES",
                "fact_start": len(facts),
            }
            rows.append(row)
            if text(record.get("nsdl_scheme_code")):
                by_code[record["nsdl_scheme_code"]].append(row)
                if dated:
                    groups[(record["nsdl_scheme_code"], dated.isoformat())].append(row)
            for prefix, plan in PLANS:
                for suffix, measure, _, basis, _ in MEASURES:
                    key = prefix + "_" + suffix
                    value, state, reason, spelling = amounts[key]
                    stats[key][state] += 1
                    if value is not None:
                        sums[key] += value
                    validation = (
                        "HELD_ROW"
                        if problems
                        else (
                            "HELD_MEASURE"
                            if value is None
                            else (
                                "HELD_RECONCILIATION"
                                if checks[plan]["state"] == "RESIDUAL_UNRESOLVED"
                                else "VALIDATED_SOURCE_VALUE"
                            )
                        )
                    )
                    facts.append(
                        {
                            "key": [snapshot, index, plan, measure],
                            "original_field": key,
                            "source_date": row["source_date"],
                            "value": None if value is None else str(value),
                            "numeric_spelling": spelling,
                            "value_state": state,
                            "reason": reason,
                            "unit": "PERCENT",
                            "expense_basis": basis,
                            "validation": validation,
                        }
                    )
        for (code, dated), occurrences in sorted(groups.items()):
            if len(occurrences) > 1:
                equal = len({encoded(r["source_record"]) for r in occurrences}) == 1
                collisions.append(
                    {
                        "nsdl_scheme_code": code,
                        "source_date": dated,
                        "source_rows": [r["source_row"] for r in occurrences],
                        "kind": "DUPLICATE_SOURCE_RECORD" if equal else "CONFLICTING_SOURCE_RECORD",
                    }
                )
                for row in occurrences:
                    row["issues"].append("CODE_DATE_COLLISION")
                    for fact in facts[row["fact_start"] : row["fact_start"] + 10]:
                        fact["validation"] = "HELD_COLLISION"
        for code, occurrences in sorted(by_code.items()):
            dates = [r["source_date"] for r in occurrences if r["source_date"]]
            maximum = max(dates) if dates else None
            candidates = [r for r in occurrences if r["source_date"] == maximum] if maximum else []
            unorderable = any(r["source_date"] is None for r in occurrences)
            state = (
                "HELD_UNORDERABLE_DATE"
                if unorderable
                else (
                    "HELD_EQUAL_DATE_COLLISION"
                    if len(candidates) != 1
                    else (
                        "HELD_SOURCE_VALUES"
                        if any(
                            f["validation"] != "VALIDATED_SOURCE_VALUE"
                            for f in facts[
                                candidates[0]["fact_start"] : candidates[0]["fact_start"] + 10
                            ]
                        )
                        else "DATED_SOURCE_VALUES"
                    )
                )
            )
            latest.append(
                {
                    "nsdl_scheme_code": code,
                    "latest_observed_source_date": maximum,
                    "state": state,
                    "candidate_source_rows": [r["source_row"] for r in candidates],
                    "selected_source_row": candidates[0]["source_row"]
                    if not unorderable and len(candidates) == 1
                    else None,
                    "canonical_target": None,
                    "forward_filled": False,
                }
            )
            names = sorted(
                {
                    r["source_record"]["scheme_name"]
                    for r in occurrences
                    if text(r["source_record"].get("scheme_name"))
                }
            )
            worklist.append(
                {
                    "nsdl_scheme_code": code,
                    "source_names": names,
                    "source_rows": [r["source_row"] for r in occurrences],
                    "plans": [p for _, p in PLANS],
                    "canonical_target": None,
                    "state": "UNRESOLVED",
                    "reason": "PINNED_REVIEWED_NSDL_CROSSWALK_NOT_SUPPLIED; plan/option applicability unresolved",
                }
            )
        row_counts = Counter()
        for row in rows:
            fs = facts[row["fact_start"] : row["fact_start"] + 10]
            row["disposition"] = (
                "VALIDATED_SOURCE_ROW"
                if all(f["validation"] == "VALIDATED_SOURCE_VALUE" for f in fs)
                else (
                    "PARTIALLY_VALIDATED_SOURCE_ROW"
                    if any(f["validation"] == "VALIDATED_SOURCE_VALUE" for f in fs)
                    else "HELD_SOURCE_ROW"
                )
            )
            row_counts[row["disposition"]] += 1
            del row["fact_start"]
    require(
        sum(row_counts.values()) == len(doc["data"]) and len(facts) == 10 * len(rows),
        "ACCOUNTING_INCOMPLETE",
    )
    return {
        "format": "local-ter-staged-source-facts-v1",
        "snapshot_id": snapshot,
        "state": "LOCAL_SOURCE_STAGED_WITH_HOLDS"
        if row_counts["VALIDATED_SOURCE_ROW"] != len(rows)
        else "LOCAL_SOURCE_STAGED",
        "official_source_intake": "OWNER_ACCEPTED",
        "canonical_identity": "UNRESOLVED",
        "publication_allowed": False,
        "database_loaded": False,
        "accepted_head_changed": False,
        "period": period,
        "lineage": lineage,
        "rows": rows,
        "facts": facts,
        "code_date_collisions": collisions,
        "dated_latest_by_source_code": latest,
        "mapping_worklist": worklist,
        "report": {
            "source_rows": len(rows),
            "row_dispositions": dict(row_counts),
            "projected_measure_occurrences": len(facts),
            "validated_source_value_count": sum(
                f["validation"] == "VALIDATED_SOURCE_VALUE" for f in facts
            ),
            "source_codes": len(by_code),
            "missing_source_code_rows": [
                r["source_row"]
                for r in rows
                if type(r["source_record"]) is not dict
                or not text(r["source_record"].get("nsdl_scheme_code"))
            ],
            "date_counts": dict(
                sorted(Counter(r["source_date"] for r in rows if r["source_date"]).items())
            ),
            "latest_source_date_counts": dict(
                sorted(
                    Counter(
                        v["latest_observed_source_date"]
                        for v in latest
                        if v["latest_observed_source_date"]
                    ).items()
                )
            ),
            "codes_with_multiple_source_names": {
                v["nsdl_scheme_code"]: v["source_names"]
                for v in worklist
                if len(v["source_names"]) > 1
            },
            "rate_states": {key: dict(stats[key]) for key in RATES},
            "component_sums": {
                key: str(sums[key])
                if stats[key]["NUMERIC"] + stats[key]["ZERO"] == len(rows)
                else None
                for key in RATES
            },
            "numeric_cell_sums": {key: str(sums[key]) for key in RATES},
            "sum_basis": "All numeric source cells including held occurrences; incomplete component totals are null, never missing-as-zero",
            "component_comparison": {
                plan: {k: str(v) if type(v) is Decimal else v for k, v in result.items()}
                for plan, result in residuals.items()
            },
            "json_rows_accounted": len(rows),
            "workbook_skipped_blank_name_rows": lineage[
                "workbook_blank_name_rows_omitted_by_converter"
            ],
            "canonical_links_verified": 0,
        },
    }


def run_local(manifest_path, expected_manifest_sha256, period, output):
    manifest_path, output = Path(manifest_path), Path(output)
    info = manifest_path.lstat()
    require(stat.S_ISREG(info.st_mode) and info.st_size <= 1024 * 1024, "MANIFEST_FILE_INVALID")
    raw = local_file(
        {
            "path": str(manifest_path.absolute()),
            "sha256": expected_manifest_sha256,
            "bytes": info.st_size,
        },
        1024 * 1024,
    )
    result = stage(raw, period)
    payload = encoded(result)
    require(len(payload) <= MAX_OUTPUT, "OUTPUT_BYTE_BOUND")
    fd = os.open(output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(payload)
    return result
