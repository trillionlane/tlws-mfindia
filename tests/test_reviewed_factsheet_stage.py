"""Provider-free validation of the fixed E9 reviewed evidence roster."""

from __future__ import annotations

from pathlib import Path

import pytest

from mfdataindia.enrichment.reviewed_factsheet_stage import (
    parse_reviewed_batch,
    stage_reviewed_batch,
)

FIXTURE = Path(__file__).parent / "fixtures/e9_reviewed_batch.json"


def test_exact_reviewed_batch_retains_all_field_dates_and_units():
    rows = parse_reviewed_batch(FIXTURE.read_bytes())
    assert len(rows) == 36
    assert len({r["candidate_tlws_mf_id"] for r in rows}) == 18
    aum = [r for r in rows if r["field"] == "closing_aum_crore_inr"]
    benchmark = [r for r in rows if r["field"] == "primary_benchmark"]
    assert len(aum) == len(benchmark) == 18
    assert sum(r["date_state"] == "KNOWN" for r in aum) == 13
    assert sum(r["date_state"] == "UNKNOWN_NOT_STATED" for r in aum) == 5
    assert all(r["date_state"] == "UNKNOWN_NOT_STATED" for r in benchmark)
    assert all(r["identity_state"] == "CANDIDATE_UNVERIFIED" for r in rows)
    assert all(r["source_pdf_page"] > 0 and len(r["source_pdf_sha256"]) == 64 for r in rows)


def test_changed_batch_stops_before_opening_a_database_transaction():
    raw = bytearray(FIXTURE.read_bytes())
    raw[15] ^= 1

    class NoDatabase:
        def transaction(self):
            raise AssertionError("invalid bytes reached database")

    with pytest.raises(ValueError, match="reviewed source"):
        stage_reviewed_batch(NoDatabase(), bytes(raw))


def test_current_source_cannot_stage_on_an_unreviewed_database():
    class NoDatabase:
        info = type("Info", (), {"dbname": "mfdataindia"})()

        def transaction(self):
            raise AssertionError("wrong DB reached transaction")

    with pytest.raises(ValueError, match="isolated test database"):
        stage_reviewed_batch(NoDatabase(), FIXTURE.read_bytes())
