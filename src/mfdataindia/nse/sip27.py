"""Literal, provider-free SIP27 source assessment and parsing.

The accepted profile is the exact observed 29-Nov-2026 production layout.
Unsupported input is retained with a fixed hold reason and is never reinterpreted
as this profile. No name matching, rule collapse, eligibility or publication.
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256

from . import contract as c
from . import sip27_schema as schema


ASSESSMENT_PROFILE = "nse-sip27-source-assessment-v1"
ACCEPTED = "ACCEPTED"
HELD = "HELD_UNSUPPORTED"


@dataclass(frozen=True)
class Occurrence:
    """One literal provider row; ordinal is the identity, not its cell values."""

    row_ordinal: int
    source_line: int
    cells: tuple[str, ...]

    @property
    def fields(self):
        return dict(zip(schema.HEADERS27, self.cells, strict=True))


@dataclass(frozen=True)
class SourceAssessment:
    """Raw evidence plus an accepted parse or an explicit unsupported hold."""

    raw: bytes
    sha256: str
    byte_length: int
    encoding: str | None
    line_ending: str | None
    header: tuple[str, ...]
    outcome: str
    reason: str | None
    occurrences: tuple[Occurrence, ...]

    @property
    def profile(self):
        return schema.PROFILE if self.outcome == ACCEPTED else None


def _held(raw, digest, *, reason, encoding=None, line_ending=None, header=()):
    return SourceAssessment(
        raw=raw,
        sha256=digest,
        byte_length=len(raw),
        encoding=encoding,
        line_ending=line_ending,
        header=tuple(header),
        outcome=HELD,
        reason=reason,
        occurrences=(),
    )


def assess(raw):
    """Retain bytes and classify only the exact accepted SIP27 profile."""
    c.require(type(raw) is bytes and 0 < len(raw) <= c.MAX_BYTES, "SIP27_INVALID_FILE")
    digest = sha256(raw).hexdigest()
    if raw.startswith(b"\xef\xbb\xbf"):
        return _held(raw, digest, reason="SIP27_UNSUPPORTED_ENCODING")
    try:
        text = raw.decode("utf-8")
    except UnicodeError:
        return _held(raw, digest, reason="SIP27_UNSUPPORTED_ENCODING")
    # The accepted source has CRLF between records and no terminal delimiter.
    if "\r\n" not in text or text.endswith("\r\n"):
        return _held(
            raw,
            digest,
            reason="SIP27_UNSUPPORTED_LINE_ENDING",
            encoding=schema.ENCODING,
        )
    without_crlf = text.replace("\r\n", "")
    if "\r" in without_crlf or "\n" in without_crlf:
        return _held(
            raw,
            digest,
            reason="SIP27_UNSUPPORTED_LINE_ENDING",
            encoding=schema.ENCODING,
        )
    lines = text.split("\r\n")
    header = tuple(lines[0].split("|"))
    if header != schema.HEADERS27:
        return _held(
            raw,
            digest,
            reason="SIP27_UNSUPPORTED_HEADER",
            encoding=schema.ENCODING,
            line_ending=schema.LINE_ENDING,
            header=header,
        )
    if not 1 <= len(lines) - 1 <= c.MAX_ROWS:
        return _held(
            raw,
            digest,
            reason="SIP27_INVALID_ROW_COUNT",
            encoding=schema.ENCODING,
            line_ending=schema.LINE_ENDING,
            header=header,
        )
    occurrences = []
    for row_ordinal, line in enumerate(lines[1:], 1):
        if not 0 < len(line.encode("utf-8")) <= c.MAX_ROW_BYTES:
            return _held(
                raw,
                digest,
                reason="SIP27_INVALID_ROW_BYTES",
                encoding=schema.ENCODING,
                line_ending=schema.LINE_ENDING,
                header=header,
            )
        cells = tuple(line.split("|"))
        if len(cells) != schema.FIELD_COUNT:
            return _held(
                raw,
                digest,
                reason="SIP27_UNSUPPORTED_FIELD_COUNT",
                encoding=schema.ENCODING,
                line_ending=schema.LINE_ENDING,
                header=header,
            )
        if any(ord(character) < 32 or ord(character) == 127 for character in line):
            return _held(
                raw,
                digest,
                reason="SIP27_INVALID_CELL",
                encoding=schema.ENCODING,
                line_ending=schema.LINE_ENDING,
                header=header,
            )
        occurrences.append(
            Occurrence(
                row_ordinal=row_ordinal,
                source_line=row_ordinal + 1,
                cells=cells,
            )
        )
    return SourceAssessment(
        raw=raw,
        sha256=digest,
        byte_length=len(raw),
        encoding=schema.ENCODING,
        line_ending=schema.LINE_ENDING,
        header=header,
        outcome=ACCEPTED,
        reason=None,
        occurrences=tuple(occurrences),
    )


def parse(raw):
    """Return only the exact accepted profile; fixed reason otherwise."""
    source = assess(raw)
    c.require(source.outcome == ACCEPTED, source.reason)
    return source


def rebuild(source):
    """Rebuild accepted bytes exactly for literal conservation checks."""
    c.require(
        type(source) is SourceAssessment and source.outcome == ACCEPTED,
        "SIP27_SOURCE_NOT_ACCEPTED",
    )
    header = "|".join(source.header)
    rows = ["|".join(occurrence.cells) for occurrence in source.occurrences]
    rebuilt = "\r\n".join([header, *rows]).encode("utf-8")
    c.require(rebuilt == source.raw, "SIP27_LITERAL_CONSERVATION_DIFFERS")
    return rebuilt


def safe_report(source):
    """Return bounded structural evidence; never source cells or raw bytes."""
    c.require(type(source) is SourceAssessment, "SIP27_SOURCE_INVALID")
    return {
        "format": ASSESSMENT_PROFILE,
        "profile": source.profile,
        "outcome": source.outcome,
        "reason": source.reason,
        "sha256": source.sha256,
        "byte_length": source.byte_length,
        "encoding": source.encoding,
        "line_ending": source.line_ending,
        "terminal_record_delimiter": schema.TERMINAL_RECORD_DELIMITER,
        "header": list(source.header),
        "header_fields": len(source.header),
        "data_occurrences": len(source.occurrences),
        "literal_cells": sum(len(row.cells) for row in source.occurrences),
        "roundtrip_sha256": (
            sha256(rebuild(source)).hexdigest() if source.outcome == ACCEPTED else None
        ),
        "matching": "NOT_ATTEMPTED",
        "eligibility": "NOT_ESTABLISHED",
        "publication": "NOT_ATTEMPTED",
    }

