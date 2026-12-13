"""Local-only E0 AAUM validation. No issuer/canonical acceptance or publication."""

import argparse
from dataclasses import dataclass
from decimal import Decimal, Inexact, Rounded, localcontext
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

COMPONENTS = (
    "ExcludingFundOfFundsDomesticButIncludingFundOfFundsOverseas",
    "FundOfFundsDomestic",
)
FUND_COMPONENTS = (
    "average_aum_excluding_domestic_including_overseas",
    "average_aum_fund_of_funds_domestic",
)
GRAND_COMPONENTS = ("excludingDomesticIncludingOverseas", "fundOfFundsDomestic")
PLACEHOLDERS = (
    "aum_excluding_fund_of_funds_domestic_but_including_fund_of_funds_overseas",
    "aum_fund_of_funds_domestic",
)
MISSING = object()
MAX_BYTES, MAX_ROWS = 16 * 1024 * 1024, 100000
QUARTER = re.compile(
    r"(?:January - March|April - June|July - September|October - December) [0-9]{4}"
)


class Invalid(ValueError):
    pass


@dataclass(frozen=True)
class Number:
    spelling: str


def unique(pairs):
    value = {}
    for key, item in pairs:
        if key in value:
            raise Invalid("DUPLICATE_JSON_KEY")
        value[key] = item
    return value


def nonfinite(_):
    raise Invalid("NONFINITE_JSON_NUMBER")


def literal(value):
    if type(value) is Number:
        return {"json_number": value.spelling}
    if type(value) is dict:
        return {k: literal(v) for k, v in value.items()}
    if type(value) is list:
        return [literal(v) for v in value]
    return value


def encoded(value):
    return (
        json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    ).encode()


def sum_pair(rows):
    # All accepted numbers have <=60 integer places and <=30 fraction places;
    # <=100,000 rows cannot exhaust 256 digits. Rounding is trapped regardless.
    return [
        None if any(r[i] is None for r in rows) else sum((r[i] for r in rows), Decimal(0))
        for i in range(2)
    ]


def delta(left, right):
    return [a - b if a is not None and b is not None else None for a, b in zip(left, right)]


def strings(pair):
    return [None if x is None else str(x) for x in pair]


def read_local(path):
    path = Path(path)
    before = path.lstat()
    if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_BYTES:
        raise Invalid("LOCAL_FILE_TYPE_OR_BOUND")
    with path.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    after = path.lstat()

    def identity(info):
        return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)

    if identity(before) != identity(after) or len(raw) != before.st_size:
        raise Invalid("LOCAL_INPUT_CHANGED_OR_BOUND")
    return raw


class Validation:
    def __init__(self, quarter):
        if type(quarter) is not str or not QUARTER.fullmatch(quarter):
            raise Invalid("REQUESTED_QUARTER_INVALID")
        self.quarter, self.issues, self.residuals, self.sources = quarter, [], [], {}

    def issue(self, code, source, pointer):
        self.issues.append({"code": code, "source": source, "pointer": pointer})

    def schema(self, value, keys, source, pointer):
        valid = type(value) is dict and set(value) == set(keys)
        if not valid:
            self.issue("SCHEMA_KEYS_OR_TYPE", source, pointer)
        return valid

    def text(self, value, source, pointer):
        if type(value) is not str or not value.strip():
            self.issue("TEXT_REQUIRED", source, pointer)
            return False
        return True

    def amount(self, value, source, pointer, detail=False):
        if type(value) is not Number:
            self.issue("AMOUNT_ABSENT" if value is MISSING else "AMOUNT_TYPE", source, pointer)
            return None
        spelling = value.spelling
        if len(spelling) > 96:
            self.issue("AMOUNT_NUMERIC_BOUND", source, pointer)
            return None
        try:
            number = Decimal(spelling)
        except ArithmeticError:
            self.issue("AMOUNT_NUMERIC_BOUND", source, pointer)
            return None
        if not number.is_finite():
            self.issue("AMOUNT_NONFINITE", source, pointer)
            return None
        if number.is_signed():
            self.issue("AMOUNT_SIGN", source, pointer)
            return None
        if number.adjusted() > 59 or number.as_tuple().exponent < -(2 if detail else 30):
            self.issue("AMOUNT_PRECISION", source, pointer)
            return None
        # Bound positive exponents too, including a zero with an extreme exponent.
        if abs(number.as_tuple().exponent) > 60:
            self.issue("AMOUNT_NUMERIC_BOUND", source, pointer)
            return None
        return number

    def pair(self, value, keys, source, pointer, detail=False):
        self.schema(value, keys, source, pointer)
        value = value if type(value) is dict else {}
        return [self.amount(value.get(k, MISSING), source, pointer + "/" + k, detail) for k in keys]

    def document(self, raw, locator, kind):
        self.sources[kind] = {
            "locator": locator,
            "sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw),
            "observed_quarter": None,
        }
        if len(raw) > MAX_BYTES:
            self.issue("INPUT_BYTE_BOUND", kind, "")
            return None
        try:
            doc = json.loads(
                raw,
                parse_int=Number,
                parse_float=Number,
                parse_constant=nonfinite,
                object_pairs_hook=unique,
            )
        except Invalid as error:
            self.issue(error.args[0], kind, "")
            return None
        except (ValueError, UnicodeError, RecursionError):
            self.issue("JSON_INVALID", kind, "")
            return None
        keys = (
            ("data", "selectedPeriod")
            if kind == "scheme"
            else ("data", "selectedPeriod", "fyId", "periodId", "grandTotals")
        )
        if not self.schema(doc, keys, kind, ""):
            return None
        self.sources[kind]["observed_quarter"] = literal(doc["selectedPeriod"])
        if doc["selectedPeriod"] != self.quarter:
            self.issue("QUARTER_MISMATCH", kind, "/selectedPeriod")
        if type(doc["data"]) is not list or len(doc["data"]) > MAX_ROWS:
            self.issue("DATA_LIST_OR_BOUND", kind, "/data")
            return None
        return doc

    def residual(self, kind, locator, left, right):
        values = delta(left, right)
        entry = {
            "kind": kind,
            "locator": locator,
            "left": strings(left),
            "right": strings(right),
            "residual": strings(values),
        }
        self.residuals.append(entry)
        return entry

    def run(self, scheme, fundwise):
        observations, groups, totals, fundrows, codes = [], [], [], [], {}
        by_amc, fund_amcs, categories, total_names = {}, {}, set(), set()
        source_groups = None
        if scheme is not None:
            source_groups = len(scheme["data"])
            for i, group in enumerate(scheme["data"]):
                ptr = "/data/" + str(i)
                if type(group) is not dict:
                    self.issue("GROUP_TYPE", "scheme", ptr)
                    groups.append({"pointer": ptr, "source_record": literal(group)})
                    continue
                is_total = group.get("SchemeCat_Desc") == "Total"
                keys = {"Mfname", "SchemeCat_Desc", "schemes", "totalAUM"} | (
                    set() if is_total else {"strMFId"}
                )
                self.schema(group, keys, "scheme", ptr)
                header = {k: v for k, v in group.items() if k != "schemes"}
                entry = {"pointer": ptr, "source_record": literal(header)}
                amc, category = group.get("Mfname"), group.get("SchemeCat_Desc")
                good_text = self.text(amc, "scheme", ptr + "/Mfname")
                good_text = self.text(category, "scheme", ptr + "/SchemeCat_Desc") and good_text
                reported = self.pair(group.get("totalAUM"), COMPONENTS, "scheme", ptr + "/totalAUM")
                rows = group.get("schemes")
                rows_valid = type(rows) is list and len(rows) + len(observations) <= MAX_ROWS
                if not rows_valid:
                    self.issue("SCHEMES_LIST_OR_BOUND", "scheme", ptr + "/schemes")
                    entry["unparsed_schemes"] = literal(rows)
                    rows = []
                if is_total:
                    if good_text:
                        if amc in total_names:
                            self.issue("DUPLICATE_EMBEDDED_TOTAL", "scheme", ptr)
                        total_names.add(amc)
                    entry["source_schemes"] = literal(rows)
                    totals.append(entry)
                    if rows:
                        self.issue("TOTAL_CONTAINS_DETAIL", "scheme", ptr + "/schemes")
                    continue
                groups.append(entry)
                if type(group.get("strMFId")) is not str:
                    self.issue("SOURCE_MF_ID_TYPE", "scheme", ptr + "/strMFId")
                if good_text:
                    key = (amc, category)
                    if key in categories:
                        self.issue("DUPLICATE_DETAIL_GROUP", "scheme", ptr)
                    categories.add(key)
                values = []
                for j, row in enumerate(rows):
                    loc = ptr + "/schemes/" + str(j)
                    issue_start = len(self.issues)
                    self.schema(
                        row, ("SchemeNAVName", "AMFI_Code", "AverageAumForTheMonth"), "scheme", loc
                    )
                    record = row if type(row) is dict else {}
                    self.text(record.get("SchemeNAVName"), "scheme", loc + "/SchemeNAVName")
                    code = record.get("AMFI_Code")
                    positive_integer = (
                        type(code) is Number
                        and re.fullmatch(r"[1-9][0-9]*", code.spelling) is not None
                    )
                    valid_code = positive_integer and len(code.spelling) <= 96
                    if not valid_code:
                        self.issue(
                            "AMFI_CODE_NUMERIC_BOUND"
                            if positive_integer
                            else "AMFI_CODE_POSITIVE_INTEGER_REQUIRED",
                            "scheme",
                            loc + "/AMFI_Code",
                        )
                    amounts = self.pair(
                        record.get("AverageAumForTheMonth"),
                        COMPONENTS,
                        "scheme",
                        loc + "/AverageAumForTheMonth",
                        detail=True,
                    )
                    observation = {
                        "pointer": loc,
                        "source_sha256": self.sources["scheme"]["sha256"],
                        "requested_quarter": self.quarter,
                        "observed_quarter": literal(scheme["selectedPeriod"]),
                        "source_amc": literal(amc),
                        "source_category": literal(category),
                        "source_mf_id": literal(group.get("strMFId")),
                        "amfi_code": int(code.spelling) if valid_code else None,
                        "source_record": literal(row),
                        "components": strings(amounts),
                        "row_field_checks_passed": len(self.issues) == issue_start,
                    }
                    observations.append(observation)
                    values.append(amounts)
                    if valid_code:
                        codes.setdefault(int(code.spelling), []).append(observation)
                computed = sum_pair(values) if rows_valid else [None, None]
                entry["detail_row_count"] = len(rows)
                self.residual("CATEGORY", ptr, computed, reported)
                if good_text:
                    by_amc.setdefault(amc, []).extend(values)
        for code, rows in sorted(codes.items()):
            if len(rows) > 1:
                signatures = [
                    encoded({k: r[k] for k in ("source_amc", "source_category", "source_record")})
                    for r in rows
                ]
                self.issue(
                    "DUPLICATE_AMFI_CODE" if len(set(signatures)) == 1 else "CONFLICTING_AMFI_CODE",
                    "scheme",
                    rows[0]["pointer"],
                )
        if fundwise is not None:
            for key in ("fyId", "periodId"):
                self.text(fundwise[key], "fundwise", "/" + key)
            for i, row in enumerate(fundwise["data"]):
                ptr = "/data/" + str(i)
                self.schema(row, ("Sr_No", "MutualFundName", "averageAUM"), "fundwise", ptr)
                record = row if type(row) is dict else {}
                amc = record.get("MutualFundName")
                valid = self.text(amc, "fundwise", ptr + "/MutualFundName")
                self.text(record.get("Sr_No"), "fundwise", ptr + "/Sr_No")
                amounts = self.pair(
                    record.get("averageAUM"), FUND_COMPONENTS, "fundwise", ptr + "/averageAUM"
                )
                fundrows.append(
                    {"pointer": ptr, "source_record": literal(row), "components": strings(amounts)}
                )
                if valid:
                    fund_amcs.setdefault(amc, []).append((ptr, amounts))
        amcs = []
        for name in sorted(set(by_amc) | set(fund_amcs)):
            detail, fund = by_amc.get(name), fund_amcs.get(name, [])
            item = {
                "source_amc": name,
                "detail_present": detail is not None,
                "fundwise_row_pointers": [r[0] for r in fund],
                "detail_sum": strings(sum_pair(detail)) if detail is not None else None,
                "fundwise_without_detail_zero_only": False,
            }
            if len(fund) > 1:
                self.issue("DUPLICATE_FUNDWISE_SOURCE_NAME", "fundwise", fund[0][0])
            elif not fund:
                self.issue("DETAIL_AMC_MISSING_FUNDWISE", "scheme", name)
            elif detail is None:
                item["fundwise_without_detail_zero_only"] = all(
                    x is not None and x == 0 for x in fund[0][1]
                )
                if not item["fundwise_without_detail_zero_only"]:
                    self.issue("FUNDWISE_NONZERO_WITHOUT_DETAIL", "fundwise", fund[0][0])
            else:
                item["comparison"] = self.residual(
                    "EXACT_SOURCE_AMC_NAME", name, sum_pair(detail), fund[0][1]
                )
            amcs.append(item)
        detail_values = [
            [None if x is None else Decimal(x) for x in row["components"]] for row in observations
        ]
        fund_values = [
            [None if x is None else Decimal(x) for x in row["components"]] for row in fundrows
        ]
        detail_sum = sum_pair(detail_values) if scheme is not None else [None, None]
        fund_sum = sum_pair(fund_values) if fundwise is not None else [None, None]
        category_sum = sum_pair(
            [
                [None if x is None else Decimal(x) for x in row["right"]]
                for row in self.residuals
                if row["kind"] == "CATEGORY"
            ]
        )
        if scheme is None:
            category_sum = [None, None]
        self.residual("DETAIL_MINUS_FUNDWISE", "all-source-rows", detail_sum, fund_sum)
        self.residual("DETAIL_MINUS_CATEGORY", "detail-groups-only", detail_sum, category_sum)
        grand = fundwise["grandTotals"] if fundwise else None
        if self.schema(grand, GRAND_COMPONENTS + PLACEHOLDERS, "fundwise", "/grandTotals"):
            named = [
                self.amount(grand[k], "fundwise", "/grandTotals/" + k) for k in GRAND_COMPONENTS
            ]
            for key in PLACEHOLDERS:
                value = self.amount(grand[key], "fundwise", "/grandTotals/" + key)
                if value is not None and value != 0:
                    self.issue("NONZERO_PLACEHOLDER", "fundwise", "/grandTotals/" + key)
            self.residual("FUNDWISE_MINUS_NAMED_GRAND", "/grandTotals", fund_sum, named)
        nonzero = [
            r
            for r in self.residuals
            if any(x is not None and Decimal(x) != 0 for x in r["residual"])
        ]
        return {
            "state": "VALIDATION_FAILED"
            if self.issues
            else ("PROVISIONAL_RESIDUALS_UNRESOLVED" if nonzero else "PROVISIONAL_CHECKS_PASSED"),
            "publication_allowed": False,
            "issuer_provenance": "UNVERIFIED_PROXY_OR_HELD_INPUT",
            "canonical_identity": "UNVERIFIED",
            "scope": "OFFLINE_E0_ONLY",
            "units_claim": "Rs lakh; retained analysis claim, issuer-original binding unverified",
            "requested_quarter": self.quarter,
            "sources": self.sources,
            "components": list(COMPONENTS),
            "summary": {
                "source_groups": source_groups,
                "detail_groups": len(groups) if scheme is not None else None,
                "embedded_total_groups": len(totals) if scheme is not None else None,
                "detail_rows": len(observations) if scheme is not None else None,
                "unique_codes": len(codes) if scheme is not None else None,
                "detail_amcs": len(by_amc) if scheme is not None else None,
                "fundwise_amcs": len(fund_amcs) if fundwise is not None else None,
                "detail_sums": strings(detail_sum),
                "category_sums": strings(category_sum),
                "fundwise_sums": strings(fund_sum),
                "nonzero_residual_count": len(nonzero),
            },
            "observations": observations,
            "detail_groups": groups,
            "embedded_totals": totals,
            "fundwise_rows": fundrows,
            "grandTotals_source": literal(grand),
            "fundwise_period_ids_source": {k: literal(fundwise[k]) for k in ("fyId", "periodId")}
            if fundwise
            else None,
            "amc_comparisons": amcs,
            "code_duplicates": [
                {"code": c, "pointers": [r["pointer"] for r in rows]}
                for c, rows in sorted(codes.items())
                if len(rows) > 1
            ],
            "residuals": self.residuals,
            "issues": self.issues,
        }


def validate(
    scheme_bytes,
    fundwise_bytes,
    quarter,
    scheme_locator="scheme-local",
    fundwise_locator="fundwise-local",
):
    with localcontext() as context:
        context.prec = 256
        context.traps[Inexact] = context.traps[Rounded] = True
        job = Validation(quarter)
        scheme = job.document(scheme_bytes, scheme_locator, "scheme")
        fundwise = job.document(fundwise_bytes, fundwise_locator, "fundwise")
        return job.run(scheme, fundwise)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scheme-file", type=Path, required=True)
    parser.add_argument("--fundwise-file", type=Path, required=True)
    parser.add_argument("--quarter", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.output.resolve() in {args.scheme_file.resolve(), args.fundwise_file.resolve()}:
            raise Invalid("OUTPUT_IS_INPUT")
        scheme, fundwise = read_local(args.scheme_file), read_local(args.fundwise_file)
        result = validate(
            scheme,
            fundwise,
            args.quarter,
            str(args.scheme_file.resolve()),
            str(args.fundwise_file.resolve()),
        )
        payload = encoded(result)
        fd = os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
        return {"PROVISIONAL_CHECKS_PASSED": 0, "PROVISIONAL_RESIDUALS_UNRESOLVED": 3}.get(
            result["state"], 2
        )
    except (OSError, ValueError, ArithmeticError, RecursionError):
        print("E0_LOCAL_VALIDATION_STOP", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
