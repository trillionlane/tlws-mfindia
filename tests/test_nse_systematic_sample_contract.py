from dataclasses import replace
from hashlib import sha256

import pytest

from mfdataindia.nse import schema, sip27, sip27_schema
from mfdataindia.nse.contract import ImportError as NSEImportError
from mfdataindia.nse.systematic_sample_contract import (
    MAX_SAMPLE_BYTES,
    STEPUP_SIP28_HEADER,
    STP26_HEADER,
    SWP21_HEADER,
    assess_sample_prefix,
    rebuild,
)


def prefix(header, *rows):
    return "".join("|".join(record) + "\r\n" for record in (header, *rows)).encode("utf-8")


def synthetic_cells(header):
    return ("0007", " SIF synthetic É ", "0010", "", "000", "0", "9999", "9999999999") + ("",) * (
        len(header) - 8
    )


# Digests bind the separately verified observed headers without adding source rows.
@pytest.mark.parametrize(
    ("header", "width", "observed_header_sha256"),
    [
        (schema.HEADERS44, 44, "220a5606aa2c38706b9d1a8543b9849d85ea42cc79183a8c60b9287379f9deb7"),
        (
            sip27_schema.HEADERS27,
            27,
            "59f707d7b89d21dfcb5ef7d7a9154fa2c25bf8c286441f2c00efe7f00cf74a88",
        ),
        (
            STEPUP_SIP28_HEADER,
            28,
            "7646ef81a1c932efdad10098083649aa10d119132c87fa249f2430393f916893",
        ),
        (STP26_HEADER, 26, "60d268b9335ddf511a5c4b5d3007c698010be0265227be29c90e87591cbc6958"),
        (SWP21_HEADER, 21, "f1f91f3bc67014e10ae75f533b55d4f85af9ccb034b4e22fc92ab89e1dae8b30"),
    ],
)
def test_exact_observed_header_positions(header, width, observed_header_sha256):
    assert len(header) == width
    assert sha256("|".join(header).encode()).hexdigest() == observed_header_sha256


@pytest.mark.parametrize(
    ("family", "header", "position", "column"),
    [
        ("STEPUP SIP", STEPUP_SIP28_HEADER, 23, "STEPUP_FLAG"),
        ("STP", STP26_HEADER, 19, "ASTP REG IN"),
        ("SWP", SWP21_HEADER, 20, "ASWP_INSTALLMENT GAP"),
    ],
)
def test_preserves_literal_cells_and_duplicate_occurrences(family, header, position, column):
    cells = synthetic_cells(header)
    third = (*cells[:3], "0", *cells[4:])
    raw = prefix(header, cells, cells, third)
    assessment = assess_sample_prefix(family, raw)

    assert assessment.family == family
    assert assessment.header[position - 1] == column
    assert [(row.row_ordinal, row.source_line) for row in assessment.occurrences] == [
        (1, 2),
        (2, 3),
        (3, 4),
    ]
    assert [row.cells for row in assessment.occurrences] == [cells, cells, third]
    assert assessment.occurrences[0].cells[:8] == (
        "0007",
        " SIF synthetic É ",
        "0010",
        "",
        "000",
        "0",
        "9999",
        "9999999999",
    )
    assert assessment.occurrences[2].cells[3] == "0"
    assert assessment.raw == rebuild(assessment) == raw
    assert assessment.sha256 == sha256(raw).hexdigest()
    assert assessment.scope == "SAMPLE_ONLY"
    assert assessment.semantics == "SEMANTICS_UNKNOWN"
    assert set(assessment.holds) == {
        "FULL_EXPORT_FRAMING_UNVERIFIED",
        "FIELD_AUTHORITY_UNVERIFIED",
        "CANONICAL_IDENTITY_UNRESOLVED",
        "ORDER_ELIGIBILITY_UNESTABLISHED",
    }


@pytest.mark.parametrize(("index", "replacement"), [(3, "0"), (5, ""), (2, "10"), (6, "0")])
def test_rebuild_detects_literal_loss_even_with_same_width(index, replacement):
    cells = synthetic_cells(SWP21_HEADER)
    assessment = assess_sample_prefix("SWP", prefix(SWP21_HEADER, cells, cells, cells))
    first, *rest = assessment.occurrences
    changed = (*cells[:index], replacement, *cells[index + 1 :])
    altered = replace(assessment, occurrences=(replace(first, cells=changed), *rest))

    with pytest.raises(NSEImportError, match="^SAMPLE_LITERAL_CONSERVATION_DIFFERS$"):
        rebuild(altered)


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        (
            lambda raw: raw.replace(b"AMC CODE|AMC NAME", b"AMC NAME|AMC CODE", 1),
            "SAMPLE_UNSUPPORTED_HEADER",
        ),
        (
            lambda raw: raw.replace(b"ASWP_INSTALLMENT GAP", b"ASWP INSTALLMENT GAP", 1),
            "SAMPLE_UNSUPPORTED_HEADER",
        ),
        (lambda raw: raw.replace(b"0007|", b"0007", 1), "SAMPLE_UNSUPPORTED_FIELD_COUNT"),
        (lambda raw: raw.replace(b"0007|", b"0007||", 1), "SAMPLE_UNSUPPORTED_FIELD_COUNT"),
        (lambda raw: raw.replace(b"0007", b"000\x00", 1), "SAMPLE_INVALID_CELL"),
        (lambda raw: raw.replace(b"0007", b"000\t", 1), "SAMPLE_INVALID_CELL"),
        (lambda raw: raw.replace(b"0007", b"000\x7f", 1), "SAMPLE_INVALID_CELL"),
        (lambda raw: raw.replace(b"0007", b"000\xc2\x85", 1), "SAMPLE_INVALID_CELL"),
        (lambda raw: raw.replace(b"0007", b"000\xff", 1), "SAMPLE_UNSUPPORTED_ENCODING"),
        (lambda raw: b"\xef\xbb\xbf" + raw, "SAMPLE_UNSUPPORTED_ENCODING"),
        (lambda raw: raw[:-2], "SAMPLE_UNSUPPORTED_FRAMING"),
        (lambda raw: raw.replace(b"\r\n", b"\n", 1), "SAMPLE_UNSUPPORTED_FRAMING"),
        (lambda raw: raw.replace(b"\r\n", b"\r", 1), "SAMPLE_UNSUPPORTED_FRAMING"),
        (lambda raw: raw + b"\r\n", "SAMPLE_INVALID_RECORD_COUNT"),
        (
            lambda raw: b"\r\n".join(raw.split(b"\r\n")[:-2]) + b"\r\n",
            "SAMPLE_INVALID_RECORD_COUNT",
        ),
        (lambda raw: raw + raw.split(b"\r\n")[1] + b"\r\n", "SAMPLE_INVALID_RECORD_COUNT"),
        (lambda raw: b" " * MAX_SAMPLE_BYTES + raw, "SAMPLE_INVALID_BYTES"),
        (lambda raw: bytearray(raw), "SAMPLE_INVALID_BYTES"),
        (lambda raw: b"", "SAMPLE_INVALID_BYTES"),
    ],
)
def test_rejects_malformed_sample_with_fixed_reason(change, reason):
    cells = synthetic_cells(SWP21_HEADER)
    raw = prefix(SWP21_HEADER, cells, cells, cells)

    with pytest.raises(NSEImportError, match=f"^{reason}$"):
        assess_sample_prefix("SWP", change(raw))


@pytest.mark.parametrize("family", ["SCH", "SIP", "STEPUP_SIP", "ASTP", "ASWP", "FULL", None])
def test_only_explicit_sample_family_names_are_supported(family):
    cells = synthetic_cells(STEPUP_SIP28_HEADER)

    with pytest.raises(NSEImportError, match="^SAMPLE_UNSUPPORTED_FAMILY$"):
        assess_sample_prefix(family, prefix(STEPUP_SIP28_HEADER, cells, cells, cells))


def test_sip_and_stepup_headers_are_not_interchangeable():
    sip_cells = synthetic_cells(sip27_schema.HEADERS27)
    sip_cut = prefix(sip27_schema.HEADERS27, sip_cells, sip_cells, sip_cells)
    # The cut cannot become a Step-up sample or a complete SIP27 file.
    with pytest.raises(NSEImportError, match="^SAMPLE_UNSUPPORTED_HEADER$"):
        assess_sample_prefix("STEPUP SIP", sip_cut)
    with pytest.raises(NSEImportError, match="^SIP27_UNSUPPORTED_LINE_ENDING$"):
        sip27.parse(sip_cut)


def test_matching_header_and_business_like_values_do_not_enable_semantic_promotion():
    header = STEPUP_SIP28_HEADER
    literals = {"SIP STATUS": "YES", "STEPUP_FLAG": "Y", "SIP DATES": "01,05"}
    cells = tuple(literals.get(name, "") for name in header)
    raw = prefix(header, cells, cells, cells)
    source = assess_sample_prefix("STEPUP SIP", raw)

    assert source.occurrences[0].cells[22] == "Y"
    assert source.scope == "SAMPLE_ONLY"
    assert source.semantics == "SEMANTICS_UNKNOWN"
    assert "ORDER_ELIGIBILITY_UNESTABLISHED" in source.holds
    with pytest.raises(TypeError):
        assess_sample_prefix("STEPUP SIP", raw, scope="FULL")
