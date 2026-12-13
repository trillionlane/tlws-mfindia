"""Synthetic offline validation: no held files, DB, source fetch or acceptance."""

import ast
import copy
from decimal import localcontext
import hashlib
import importlib.util
import json
from pathlib import Path
import sys

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/validate_aaum_offline.py"
spec = importlib.util.spec_from_file_location("aaum_offline", SCRIPT)
a = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = a
spec.loader.exec_module(a)
Q = "April - June 2026"


@pytest.fixture(autouse=True)
def no_live(monkeypatch):
    import socket
    import subprocess
    import psycopg
    import requests

    calls = []

    def forbidden(*args, **kwargs):
        calls.append(True)
        raise AssertionError("LIVE_OPERATION_FORBIDDEN")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(psycopg, "connect", forbidden)
    monkeypatch.setattr(requests.sessions.Session, "request", forbidden)
    yield
    assert not calls


def inputs():
    pair = dict(zip(a.COMPONENTS, [12, 0]))
    row = {
        "SchemeNAVName": "Synthetic scheme - Regular Growth",
        "AMFI_Code": 101,
        "AverageAumForTheMonth": pair,
    }
    group = {
        "strMFId": "0",
        "Mfname": "Synthetic AMC",
        "SchemeCat_Desc": "Synthetic category",
        "schemes": [row],
        "totalAUM": pair,
    }
    total = {
        "Mfname": "Synthetic AMC Total",
        "SchemeCat_Desc": "Total",
        "schemes": [],
        "totalAUM": pair,
    }
    scheme = {"selectedPeriod": Q, "data": [group, total]}
    fund = {
        "selectedPeriod": Q,
        "fyId": "opaque-fy",
        "periodId": "opaque-period",
        "data": [
            {
                "Sr_No": "1",
                "MutualFundName": "Synthetic AMC",
                "averageAUM": dict(zip(a.FUND_COMPONENTS, [12, 0])),
            }
        ],
        "grandTotals": dict(zip(a.GRAND_COMPONENTS + a.PLACEHOLDERS, [12, 0, 0, 0])),
    }
    return scheme, fund


def dumps(doc):
    return json.dumps(doc, allow_nan=False).encode()


def validate(scheme=None, fund=None):
    s, f = inputs()
    return a.validate(dumps(s if scheme is None else scheme), dumps(f if fund is None else fund), Q)


def codes(report):
    return {i["code"] for i in report["issues"]}


def assert_provisional(report):
    assert report["publication_allowed"] is False
    assert report["canonical_identity"] == "UNVERIFIED"
    assert report["issuer_provenance"] == "UNVERIFIED_PROXY_OR_HELD_INPUT"
    assert report["scope"] == "OFFLINE_E0_ONLY"


def test_exact_components_and_no_embedded_total_double_counting():
    report = validate()
    assert_provisional(report)
    assert report["state"] == "PROVISIONAL_CHECKS_PASSED"
    assert report["summary"]["detail_sums"] == ["12", "0"]
    assert report["summary"]["source_groups"] == 2
    assert report["summary"]["detail_groups"] == report["summary"]["embedded_total_groups"] == 1
    assert len(report["observations"]) == 1
    assert report["observations"][0]["source_mf_id"] == "0"
    assert report["grandTotals_source"][a.PLACEHOLDERS[0]] == {"json_number": "0"}
    assert report["sources"]["scheme"]["sha256"] == hashlib.sha256(dumps(inputs()[0])).hexdigest()


@pytest.mark.parametrize("code", [True, False, 0, -1, 1.0, "101", None])
def test_code_is_positive_json_integer_only(code):
    scheme, _ = inputs()
    scheme["data"][0]["schemes"][0]["AMFI_Code"] = code
    report = validate(scheme)
    assert report["state"] == "VALIDATION_FAILED"
    assert "AMFI_CODE_POSITIVE_INTEGER_REQUIRED" in codes(report)
    assert len(report["observations"]) == 1 and report["observations"][0]["amfi_code"] is None
    assert_provisional(report)


@pytest.mark.parametrize("conflict", [False, True])
def test_duplicate_or_conflicting_code_never_deduplicates(conflict):
    scheme, _ = inputs()
    row = copy.deepcopy(scheme["data"][0]["schemes"][0])
    if conflict:
        row["SchemeNAVName"] = "Different variant"
    scheme["data"][0]["schemes"].append(row)
    report = validate(scheme)
    assert len(report["observations"]) == 2 and report["summary"]["unique_codes"] == 1
    assert ("CONFLICTING_AMFI_CODE" if conflict else "DUPLICATE_AMFI_CODE") in codes(report)
    assert len(report["code_duplicates"][0]["pointers"]) == 2
    assert report["state"] == "VALIDATION_FAILED"


@pytest.mark.parametrize(
    "value,reason",
    [
        (None, "AMOUNT_TYPE"),
        (True, "AMOUNT_TYPE"),
        ("0", "AMOUNT_TYPE"),
        (-1, "AMOUNT_SIGN"),
        (0.001, "AMOUNT_PRECISION"),
    ],
)
def test_malformed_amount_is_preserved_and_not_zero_filled(value, reason):
    scheme, _ = inputs()
    scheme["data"][0]["schemes"][0]["AverageAumForTheMonth"][a.COMPONENTS[0]] = value
    report = validate(scheme)
    assert reason in codes(report)
    assert report["observations"][0]["components"] == [None, "0"]
    assert report["summary"]["detail_sums"] == [None, "0"]
    assert report["state"] == "VALIDATION_FAILED"
    assert_provisional(report)


def test_absent_component_is_distinct_from_zero_or_malformed():
    scheme, _ = inputs()
    del scheme["data"][0]["schemes"][0]["AverageAumForTheMonth"][a.COMPONENTS[0]]
    report = validate(scheme)
    assert "AMOUNT_ABSENT" in codes(report) and "SCHEMA_KEYS_OR_TYPE" in codes(report)
    assert report["observations"][0]["components"] == [None, "0"]


@pytest.mark.parametrize(
    "raw,code",
    [
        (b'{"data":[],"data":[],"selectedPeriod":"April - June 2026"}', "DUPLICATE_JSON_KEY"),
        (b'{"data":NaN}', "NONFINITE_JSON_NUMBER"),
        (b'{"data":Infinity}', "NONFINITE_JSON_NUMBER"),
        (b'{"data":-Infinity}', "NONFINITE_JSON_NUMBER"),
        (b"{}", "SCHEMA_KEYS_OR_TYPE"),
    ],
)
def test_bad_document_cannot_emit_a_success_or_fabricate_zero(raw, code):
    report = a.validate(raw, dumps(inputs()[1]), Q)
    assert code in codes(report) and report["state"] == "VALIDATION_FAILED"
    assert report["summary"]["detail_rows"] is None
    assert report["summary"]["detail_sums"] == [None, None]
    assert_provisional(report)


@pytest.mark.parametrize("target", ["scheme", "fundwise"])
def test_requested_and_both_observed_quarters_must_agree(target):
    scheme, fund = inputs()
    (scheme if target == "scheme" else fund)["selectedPeriod"] = "July - September 2026"
    report = validate(scheme, fund)
    assert "QUARTER_MISMATCH" in codes(report) and report["state"] == "VALIDATION_FAILED"
    assert report["sources"][target]["observed_quarter"] == "July - September 2026"


@pytest.mark.parametrize(
    "mutation",
    ["grand-alias", "extra-grand", "missing-grand", "row-field", "group-field", "total-row"],
)
def test_closed_schema_and_ambiguous_totals_are_held(mutation):
    scheme, fund = inputs()
    if mutation == "grand-alias":
        fund["grandTotals"]["similarTotal"] = fund["grandTotals"].pop(a.GRAND_COMPONENTS[0])
    elif mutation == "extra-grand":
        fund["grandTotals"]["anotherTotal"] = 12
    elif mutation == "missing-grand":
        del fund["grandTotals"][a.GRAND_COMPONENTS[0]]
    elif mutation == "row-field":
        scheme["data"][0]["schemes"][0]["extra"] = 1
    elif mutation == "group-field":
        del scheme["data"][0]["strMFId"]
    else:
        scheme["data"][1]["schemes"] = [copy.deepcopy(scheme["data"][0]["schemes"][0])]
    report = validate(scheme, fund)
    assert report["state"] == "VALIDATION_FAILED"
    assert report["summary"]["detail_rows"] == 1
    assert_provisional(report)


def test_exact_source_amc_names_zero_only_and_no_canonical_id_inference():
    scheme, fund = inputs()
    fund["data"].append(
        {
            "Sr_No": "2",
            "MutualFundName": "Missing detail AMC",
            "averageAUM": dict(zip(a.FUND_COMPONENTS, [0, 0])),
        }
    )
    report = validate(scheme, fund)
    absent = next(r for r in report["amc_comparisons"] if r["source_amc"] == "Missing detail AMC")
    assert absent["detail_sum"] is None and absent["fundwise_without_detail_zero_only"]
    fund["data"][0]["MutualFundName"] = "SYNTHETIC AMC"
    report = validate(scheme, fund)
    assert "DETAIL_AMC_MISSING_FUNDWISE" in codes(report)
    assert "FUNDWISE_NONZERO_WITHOUT_DETAIL" in codes(report)
    assert not any("canonical_id" in row for row in report["observations"])


def test_duplicate_fundwise_name_and_detail_group_are_not_arbitrarily_selected():
    scheme, fund = inputs()
    scheme["data"].append(copy.deepcopy(scheme["data"][0]))
    fund["data"].append(copy.deepcopy(fund["data"][0]))
    report = validate(scheme, fund)
    assert {"DUPLICATE_FUNDWISE_SOURCE_NAME", "DUPLICATE_DETAIL_GROUP"} <= codes(report)
    assert "comparison" not in report["amc_comparisons"][0]


def test_numeric_spelling_exact_residual_and_host_decimal_context_independence():
    scheme, fund = inputs()
    raw = dumps(scheme).replace(b"12", b"12.00")
    raw = raw.replace(
        b'"totalAUM": {"' + a.COMPONENTS[0].encode() + b'": 12.00',
        b'"totalAUM": {"' + a.COMPONENTS[0].encode() + b'": 12.000000000000001',
        1,
    )
    with localcontext() as context:
        context.prec = 3
        report = a.validate(raw, dumps(fund), Q)
    assert report["observations"][0]["source_record"]["AverageAumForTheMonth"][a.COMPONENTS[0]] == {
        "json_number": "12.00"
    }
    category = next(r for r in report["residuals"] if r["kind"] == "CATEGORY")
    assert category["residual"] == ["-1E-15", "0"]
    assert report["state"] == "PROVISIONAL_RESIDUALS_UNRESOLVED"
    assert_provisional(report)


def test_distinct_quarter_populations_do_not_create_absent_scheme_rows():
    first, fund = inputs()
    second = copy.deepcopy(first)
    second["selectedPeriod"] = "July - September 2026"
    second["data"][0]["schemes"][0]["AMFI_Code"] = 202
    fund["selectedPeriod"] = second["selectedPeriod"]
    before = validate(first)
    after = a.validate(dumps(second), dumps(fund), second["selectedPeriod"])
    assert [r["amfi_code"] for r in before["observations"]] == [101]
    assert [r["amfi_code"] for r in after["observations"]] == [202]


def test_cli_deterministic_outputs_originals_unchanged_and_create_only(tmp_path, capsys):
    scheme, fund = inputs()
    sp, fp = tmp_path / "scheme.json", tmp_path / "fund.json"
    sp.write_bytes(dumps(scheme))
    fp.write_bytes(dumps(fund))
    hashes = [hashlib.sha256(p.read_bytes()).hexdigest() for p in (sp, fp)]

    def run(out):
        return a.main(
            [
                "--scheme-file",
                str(sp),
                "--fundwise-file",
                str(fp),
                "--quarter",
                Q,
                "--output",
                str(out),
            ]
        )

    one, two = tmp_path / "one.json", tmp_path / "two.json"
    assert run(one) == run(two) == 0
    assert one.read_bytes() == two.read_bytes()
    assert run(one) == run(sp) == 2
    assert [hashlib.sha256(p.read_bytes()).hexdigest() for p in (sp, fp)] == hashes
    assert capsys.readouterr() == ("", "E0_LOCAL_VALIDATION_STOP\nE0_LOCAL_VALIDATION_STOP\n")
    scheme["selectedPeriod"] = "wrong"
    sp.write_bytes(dumps(scheme))
    failed = tmp_path / "failed.json"
    assert run(failed) == 2
    assert json.loads(failed.read_bytes())["state"] == "VALIDATION_FAILED"


def test_offline_import_graph_and_no_business_runtime_surface():
    tree = ast.parse(SCRIPT.read_text())
    imports = {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    imports |= {
        v.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for v in n.names
    }
    assert imports == {
        "argparse",
        "dataclasses",
        "decimal",
        "hashlib",
        "json",
        "os",
        "pathlib",
        "re",
        "stat",
        "sys",
    }
    assert not any(
        s in SCRIPT.read_text()
        for s in ("http://", "https://", "psycopg", "requests", "subprocess")
    )


@pytest.mark.parametrize(
    "token", [b"-0.00", b"1e-3", b"1e99999999999999999999999999999999999", b"1" * 97]
)
def test_unsupported_numeric_sign_exponent_precision_keeps_the_row(token):
    scheme, fund = inputs()
    raw = dumps(scheme).replace(b"12", token, 1)
    report = a.validate(raw, dumps(fund), Q)
    assert report["state"] == "VALIDATION_FAILED"
    assert len(report["observations"]) == 1
    assert report["observations"][0]["components"][0] is None
    assert report["observations"][0]["source_record"]["AverageAumForTheMonth"][a.COMPONENTS[0]] == {
        "json_number": token.decode()
    }
    assert_provisional(report)


def test_two_source_amcs_sharing_placeholder_id_are_kept_separate():
    scheme, fund = inputs()
    group = copy.deepcopy(scheme["data"][0])
    group["Mfname"] = "Different synthetic AMC"
    group["schemes"][0]["AMFI_Code"] = 202
    scheme["data"].append(group)
    other = copy.deepcopy(fund["data"][0])
    other["MutualFundName"] = group["Mfname"]
    fund["data"].append(other)
    fund["grandTotals"][a.GRAND_COMPONENTS[0]] = 24
    report = validate(scheme, fund)
    assert report["summary"]["detail_amcs"] == report["summary"]["fundwise_amcs"] == 2
    assert {row["source_mf_id"] for row in report["observations"]} == {"0"}
    assert len(report["amc_comparisons"]) == 2
    assert_provisional(report)


def test_duplicate_embedded_total_and_nonzero_placeholder_fail_closed():
    scheme, fund = inputs()
    scheme["data"].append(copy.deepcopy(scheme["data"][1]))
    fund["grandTotals"][a.PLACEHOLDERS[0]] = 1
    report = validate(scheme, fund)
    assert {"DUPLICATE_EMBEDDED_TOTAL", "NONZERO_PLACEHOLDER"} <= codes(report)
    assert report["summary"]["detail_sums"] == ["12", "0"]
    assert len(report["embedded_totals"]) == 2
    assert report["state"] == "VALIDATION_FAILED"


def test_local_regular_file_and_size_bounds_without_source_mutation(tmp_path, monkeypatch):
    path = tmp_path / "input.json"
    path.write_bytes(b"{}")
    link = tmp_path / "link.json"
    link.symlink_to(path)
    with pytest.raises(a.Invalid):
        a.read_local(link)
    monkeypatch.setattr(a, "MAX_BYTES", 1)
    with pytest.raises(a.Invalid):
        a.read_local(path)
    assert path.read_bytes() == b"{}"


def test_cli_residual_exit_is_held_and_requested_quarter_is_closed(tmp_path):
    scheme, fund = inputs()
    scheme["data"][0]["totalAUM"] = dict(zip(a.COMPONENTS, [13, 0]))
    sp, fp = tmp_path / "scheme", tmp_path / "fund"
    sp.write_bytes(dumps(scheme))
    fp.write_bytes(dumps(fund))
    output = tmp_path / "report"
    assert (
        a.main(
            [
                "--scheme-file",
                str(sp),
                "--fundwise-file",
                str(fp),
                "--quarter",
                Q,
                "--output",
                str(output),
            ]
        )
        == 3
    )
    assert json.loads(output.read_bytes())["publication_allowed"] is False
    for quarter in ("", "April - July 2026", "April - June 26"):
        with pytest.raises(a.Invalid, match="REQUESTED_QUARTER_INVALID"):
            a.validate(dumps(scheme), dumps(fund), quarter)


@pytest.mark.parametrize("value,bounded", [(10**20, False), (10**96, True)])
def test_positive_code_numeric_bound_is_separate_from_type_or_sign(value, bounded):
    scheme, _ = inputs()
    scheme["data"][0]["schemes"][0]["AMFI_Code"] = value
    report = validate(scheme)
    assert ("AMFI_CODE_NUMERIC_BOUND" in codes(report)) == bounded
    assert report["observations"][0]["amfi_code"] == (None if bounded else value)
    assert "AMFI_CODE_POSITIVE_INTEGER_REQUIRED" not in codes(report)
