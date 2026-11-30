from hashlib import sha256
from pathlib import Path

import pytest

from mfdataindia.nse import contract as c, sip27, sip27_schema


SOURCE = (Path(__file__).parent / "fixtures/nse_sip27/source.psv").read_bytes()


def test_exact_profile_roundtrip_and_literal_conservation():
    source = sip27.parse(SOURCE)
    assert source.outcome == sip27.ACCEPTED
    assert source.profile == sip27_schema.PROFILE
    assert source.raw is SOURCE
    assert source.sha256 == sha256(SOURCE).hexdigest()
    assert source.byte_length == len(SOURCE)
    assert source.encoding == "UTF-8"
    assert source.line_ending == "CRLF"
    assert not SOURCE.endswith(b"\r\n")
    assert source.header == sip27_schema.HEADERS27
    assert len(source.occurrences) == 3
    assert sum(len(row.cells) for row in source.occurrences) == 3 * 27
    assert [(row.row_ordinal, row.source_line) for row in source.occurrences] == [
        (1, 2),
        (2, 3),
        (3, 4),
    ]
    assert all(type(value) is str for row in source.occurrences for value in row.cells)
    assert sip27.rebuild(source) == SOURCE


def test_duplicate_occurrences_remain_distinct():
    source = sip27.parse(SOURCE)
    first, second = source.occurrences[:2]
    assert first.cells == second.cells
    assert first.row_ordinal != second.row_ordinal
    assert first.source_line != second.source_line


def test_blank_zero_date_numeric_and_unknown_literals_are_not_coerced():
    fields = sip27.parse(SOURCE).occurrences[2].fields
    assert fields["AMC NAME"] == ""
    assert fields["SCHEME CODE"] == "0007"
    assert fields["SIP DATES"] == "2026-11-29"
    assert fields["SIP MINIMUM GAP"] == "0"
    assert fields["SIP MAXIMUM GAP"] == "000"
    assert fields["SIP MAXIMUM INSTALLMENT AMOUNT"] == "000.00"
    assert fields["SIP MULTIPLIER AMOUNT"] == ".25"
    assert fields["SIP FREQUENCY"] == "FUTURE_TOKEN"
    assert fields["FILLER 1"] == "future"
    assert fields["FILLER 3"] == ""


@pytest.mark.parametrize(
    ("original", "replacement"),
    [
        (b"SCHEME_NAME", b"SCHEME NAME"),
        (b"SIP STATUS", b"SIP STATE"),
    ],
)
def test_header_change_is_held_with_raw_bytes(original, replacement):
    changed = SOURCE.replace(original, replacement, 1)
    assessed = sip27.assess(changed)
    assert assessed.raw is changed
    assert assessed.sha256 == sha256(changed).hexdigest()
    assert assessed.outcome == sip27.HELD
    assert assessed.reason == "SIP27_UNSUPPORTED_HEADER"
    assert assessed.occurrences == ()
    with pytest.raises(c.ImportError, match="SIP27_UNSUPPORTED_HEADER"):
        sip27.parse(changed)


def test_changed_field_count_is_never_misread():
    changed = SOURCE.replace(b"|future|token|||", b"|future|token||||")
    assessed = sip27.assess(changed)
    assert assessed.raw == changed
    assert assessed.reason == "SIP27_UNSUPPORTED_FIELD_COUNT"
    assert assessed.occurrences == ()


@pytest.mark.parametrize(
    ("changed", "reason"),
    [
        (SOURCE.replace(b"\r\n", b"\n"), "SIP27_UNSUPPORTED_LINE_ENDING"),
        (SOURCE + b"\r\n", "SIP27_UNSUPPORTED_LINE_ENDING"),
        (b"\xef\xbb\xbf" + SOURCE, "SIP27_UNSUPPORTED_ENCODING"),
        (SOURCE.replace(b"Synthetic AMC", b"Synthetic\tAMC", 1), "SIP27_INVALID_CELL"),
    ],
)
def test_encoding_and_line_contract_fail_closed_with_retained_bytes(changed, reason):
    assessed = sip27.assess(changed)
    assert assessed.raw == changed
    assert assessed.sha256 == sha256(changed).hexdigest()
    assert assessed.outcome == sip27.HELD
    assert assessed.reason == reason
    assert assessed.occurrences == ()


def test_invalid_utf8_is_retained_and_held():
    changed = SOURCE.replace(b"Synthetic AMC", b"Synthetic \xff AMC", 1)
    assessed = sip27.assess(changed)
    assert assessed.raw == changed
    assert assessed.reason == "SIP27_UNSUPPORTED_ENCODING"
    with pytest.raises(c.ImportError, match="SIP27_UNSUPPORTED_ENCODING"):
        sip27.parse(changed)


def test_safe_report_contains_structure_not_source_rows():
    report = sip27.safe_report(sip27.parse(SOURCE))
    assert report == {
        "format": sip27.ASSESSMENT_PROFILE,
        "profile": sip27_schema.PROFILE,
        "outcome": sip27.ACCEPTED,
        "reason": None,
        "sha256": sha256(SOURCE).hexdigest(),
        "byte_length": len(SOURCE),
        "encoding": "UTF-8",
        "line_ending": "CRLF",
        "terminal_record_delimiter": False,
        "header": list(sip27_schema.HEADERS27),
        "header_fields": 27,
        "data_occurrences": 3,
        "literal_cells": 81,
        "roundtrip_sha256": sha256(SOURCE).hexdigest(),
        "matching": "NOT_ATTEMPTED",
        "eligibility": "NOT_ESTABLISHED",
        "publication": "NOT_ATTEMPTED",
    }
    assert "raw" not in report and "cells" not in report

