"""Lossless assessment of the observed four-record NSE systematic sample cuts."""

from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
from typing import ClassVar
from unicodedata import category

from . import contract as c

STEPUP_SIP28_HEADER = (
    "AMC CODE",
    "AMC NAME",
    "SCHEME CODE",
    "SCHEME_NAME",
    "SIP TRANSACTION MODE",
    "SIP FREQUENCY",
    "SIP DATES",
    "SIP MINIMUM GAP",
    "SIP MAXIMUM GAP",
    "SIP INSTALLMENT GAP",
    "SIP STATUS",
    "SIP MINIMUM INSTALLMENT AMOUNT",
    "SIP MAXIMUM INSTALLMENT AMOUNT",
    "SIP MULTIPLIER AMOUNT",
    "SIP MINIMUM INSTALLMENT NUMBERS",
    "SIP MAXIMUM INSTALLMENT NUMBERS",
    "SCHEME ISIN",
    "SCHEME TYPE",
    "PAUSE FLAG",
    "PAUSE MINIMUM INSTALLMENTS",
    "PAUSE MAXIMUM INSTALLMENTS",
    "PAUSE MODIFICATION COUNT",
    "STEPUP_FLAG",
    "FILLER 1",
    "FILLER 2",
    "FILLER 3",
    "FILLER 4",
    "FILLER 5",
)
STP26_HEADER = (
    "AMC CODE",
    "AMC NAME",
    "NSE SCHEME CODE",
    "SCHEME NAME",
    "SCHEME ISIN",
    "SCHEME TYPE",
    "ASTP TRANSACTION MODE",
    "ASTP IN MINIMUM INSTALLMENT AMOUNT",
    "ASTP IN MAXIMUM INSTALLMENT AMOUNT",
    "ASTP IN MULTIPLIER AMOUNT",
    "ASTP OUT MINIMUM INSTALLMENT AMOUNT",
    "ASTP OUT MAXIMUM INSTALLMENT AMOUNT",
    "ASTP OUT MULTIPLIER AMOUNT",
    "ASTP MINIMUM INSTALLMENT UNITS",
    "ASTP MAXIMUM INSTALLMENT UNITS",
    "ASTP MULTIPLIER UNITS",
    "ASTP MINIMUM INSTALLMENT NUMBERS",
    "ASTP MAXIMUM INSTALLMENT NUMBERS",
    "ASTP REG IN",
    "ASTP REG OUT",
    "ASTP FREQUENCY",
    "ASTP DATES",
    "ASTP MINIMUM GAP",
    "ASTP MAXIMUM GAP",
    "ASTP INSTALLMENT GAP",
    "ASTP STATUS",
)
SWP21_HEADER = (
    "AMC CODE",
    "AMC NAME",
    "NSE SCHEME CODE",
    "SCHEME NAME",
    "SCHEME ISIN",
    "SCHEME TYPE",
    "ASWP TRANSACTION MODE",
    "ASWP MINIMUM INSTALLMENT AMOUNT",
    "ASWP MAXIMUM INSTALLMENT AMOUNT",
    "ASWP MULTIPLIER AMOUNT",
    "ASWP MINIMUM INSTALLMENT UNITS",
    "ASWP MAXIMUM INSTALLMENT UNITS",
    "ASWP MULTIPLIER UNITS",
    "ASWP MINIMUM INSTALLMENT NUMBERS",
    "ASWP MAXIMUM INSTALLMENT NUMBERS",
    "ASWP FREQUENCY",
    "ASWP DATES",
    "ASWP MINIMUM GAP",
    "ASWP MAXIMUM GAP",
    "ASWP_INSTALLMENT GAP",
    "ASWP STATUS",
)
_HEADERS = {
    "STEPUP SIP": STEPUP_SIP28_HEADER,
    "STP": STP26_HEADER,
    "SWP": SWP21_HEADER,
}
MAX_SAMPLE_BYTES = 4 * 1024
_SAMPLE_DATA_ROWS = 3
_CRLF = "\r\n"


@dataclass(frozen=True, slots=True)
class SampleOccurrence:
    """Identity is the occurrence ordinal within the prefix."""

    row_ordinal: int
    source_line: int
    cells: tuple[str, ...] = field(repr=False)


@dataclass(frozen=True, slots=True)
class SampleAssessment:
    """Literal evidence with the same authority holds for every profile match."""

    family: str
    raw: bytes = field(repr=False)
    sha256: str
    header: tuple[str, ...]
    occurrences: tuple[SampleOccurrence, ...]

    scope: ClassVar[str] = "SAMPLE_ONLY"
    semantics: ClassVar[str] = "SEMANTICS_UNKNOWN"
    holds: ClassVar[tuple[str, ...]] = (
        "FULL_EXPORT_FRAMING_UNVERIFIED",
        "FIELD_AUTHORITY_UNVERIFIED",
        "CANONICAL_IDENTITY_UNRESOLVED",
        "ORDER_ELIGIBILITY_UNESTABLISHED",
    )


def assess_sample_prefix(family: str, raw: bytes) -> SampleAssessment:
    """Assess one exact-header prefix cut after its third data record."""

    c.require(type(family) is str and family in _HEADERS, "SAMPLE_UNSUPPORTED_FAMILY")
    c.require(type(raw) is bytes and 0 < len(raw) <= MAX_SAMPLE_BYTES, "SAMPLE_INVALID_BYTES")
    c.require(not raw.startswith(b"\xef\xbb\xbf"), "SAMPLE_UNSUPPORTED_ENCODING")
    try:
        text = raw.decode("utf-8")
    except UnicodeError:
        raise c.ImportError("SAMPLE_UNSUPPORTED_ENCODING") from None

    # The CRLF at the cut is part of the prefix. It gives no EOF evidence.
    c.require(text.endswith(_CRLF), "SAMPLE_UNSUPPORTED_FRAMING")
    lines = text.removesuffix(_CRLF).split(_CRLF)
    c.require(
        all("\r" not in line and "\n" not in line for line in lines),
        "SAMPLE_UNSUPPORTED_FRAMING",
    )
    c.require(len(lines) == _SAMPLE_DATA_ROWS + 1, "SAMPLE_INVALID_RECORD_COUNT")
    header = tuple(lines[0].split("|"))
    c.require(header == _HEADERS[family], "SAMPLE_UNSUPPORTED_HEADER")

    occurrences = []
    for ordinal, line in enumerate(lines[1:], 1):
        cells = tuple(line.split("|"))
        c.require(len(cells) == len(header), "SAMPLE_UNSUPPORTED_FIELD_COUNT")
        c.require(
            all(category(character) != "Cc" for character in line),
            "SAMPLE_INVALID_CELL",
        )
        occurrences.append(SampleOccurrence(ordinal, ordinal + 1, cells))

    return SampleAssessment(family, raw, sha256(raw).hexdigest(), header, tuple(occurrences))


def rebuild(source: SampleAssessment) -> bytes:
    """Reconstruct and check the prefix from the assessed header and cells."""

    c.require(type(source) is SampleAssessment, "SAMPLE_SOURCE_INVALID")
    lines = ["|".join(source.header), *("|".join(row.cells) for row in source.occurrences)]
    rebuilt = (_CRLF.join(lines) + _CRLF).encode("utf-8")
    c.require(rebuilt == source.raw, "SAMPLE_LITERAL_CONSERVATION_DIFFERS")
    return rebuilt
