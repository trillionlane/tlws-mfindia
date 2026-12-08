"""The isolated HDFC review path preserves source bytes, variants and history."""

import copy
import json
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row
from pydantic import ValidationError

from mfdataindia.enrichment import hdfc_factsheet_staging as hdfc
from mfdataindia.store.postgres import PostgresStore

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "tests/fixtures/hdfc"
SEPTEMBER = "2026-09-30"


@pytest.fixture(scope="module")
def source():
    pdf = (FIXTURE / "monthly-original-september-2026.pdf").read_bytes()
    extracted = hdfc.monthly_pdf.extract(pdf, start=7, end=8)
    pages = {page["page"]: page for page in extracted["pages"]}
    return pdf, extracted["source_hash"], pages


def anchor(source, page_number, needle):
    _, source_hash, pages = source
    page = pages[page_number]
    for number, line in enumerate(page["text"].splitlines(), start=1):
        if needle in line:
            return {
                "source_sha256": source_hash,
                "page": page_number,
                "text_sha256": page["text_hash"],
                "first_line": number,
                "last_line": number,
                "quote": line,
            }
    raise AssertionError(f"missing retained PDF evidence for {needle!r}")


def observed(field, value=None, *, day=None, evidence=(), reason=None):
    return {
        "field": field,
        "status": "candidate" if value is not None else "unknown",
        "scope": hdfc.SCOPES[field],
        "unit": hdfc.UNITS[field],
        "value": value,
        "as_of": day,
        "evidence": list(evidence),
        "reason": reason,
    }


def payload(source, code=101762):
    _, source_hash, _ = source
    return {
        "identity": {
            "code": code,
            "amc": hdfc.AMC,
            "scheme_name": hdfc.SCHEME,
            "plan": "REGULAR",
            "option": hdfc.OPTIONS[code],
            "isins": ["INF179K01608"] if code == 101762 else ["INF179K01582", "INF179K01590"],
        },
        "reporting_date": SEPTEMBER,
        "source_sha256": source_hash,
        "pages": [7, 8],
        "source_url": "https://files.hdfcfund.com/s3fs-public/2026-10/HDFC%20MF%20Factsheet%20-%20September%202026.pdf",
        "observations": [
            observed(
                "closing_aum",
                "108546.98",
                day=SEPTEMBER,
                evidence=[anchor(source, 7, "108,546.98")],
            ),
            observed("ber", "1.27", day=SEPTEMBER, evidence=[anchor(source, 7, "Regular: 1.27%")]),
            observed("ter", reason="TER not disclosed in the retained factsheet"),
            observed(
                "primary_benchmark",
                "NIFTY 500 Index (TRI)",
                evidence=[anchor(source, 7, "NIFTY 500 Index")],
            ),
            observed(
                "managers",
                [
                    {"name": "Amit Ganatra", "managing_since": "2026-02-01"},
                    {
                        "name": "Bhagyesh Kagalkar",
                        "responsibility": "Gold and silver instruments",
                        "managing_since": "2026-08-26",
                    },
                    {
                        "name": "Gopal Agrawal",
                        "responsibility": "Overseas investments",
                        "managing_since": "2026-09-01",
                    },
                ],
                evidence=[
                    anchor(source, 7, "Amit Ganatra"),
                    anchor(source, 7, "Bhagyesh Kagalkar"),
                    anchor(source, 8, "Mr. Gopal Agrawal"),
                ],
            ),
            observed("scheme_risk", reason="Retained text has no reliable riskometer pointer"),
        ],
    }


def draft(data):
    return hdfc.Draft.model_validate_json(json.dumps({**data, "extractor_version": "test-v1"}))


def reference(data):
    return hdfc.Reference.model_validate_json(
        json.dumps({**data, "reviewed_by": "fixture reviewer"})
    )


def test_verifies_retained_issuer_pages_and_rejects_bad_evidence(source):
    pdf, _, _ = source
    data = payload(source)
    hdfc.verify_evidence(draft(data), pdf)
    changed = copy.deepcopy(data)
    changed["observations"][1]["evidence"][0]["quote"] = "Wrong cell"
    with pytest.raises(ValueError, match="evidence does not match"):
        hdfc.verify_evidence(draft(changed), pdf)
    changed = {**data, "reporting_date": "2026-10-31"}
    with pytest.raises(ValueError, match="reporting month"):
        hdfc.verify_evidence(draft(changed), pdf)


def test_scope_cannot_leak_between_plans_or_into_nav(source):
    data = payload(source)
    data["identity"]["plan"] = "DIRECT"
    with pytest.raises(ValidationError, match="Regular pilot"):
        draft(data)
    data = payload(source)
    data["observations"][1]["scope"] = "scheme"
    with pytest.raises(ValidationError, match="field scope"):
        draft(data)
    data = payload(source)
    data["observations"][0]["field"] = "nav"
    with pytest.raises(ValidationError, match="closing_aum"):
        draft(data)


def test_reconciliation_preserves_unknown_and_flags_wrong_value(source):
    data = payload(source)
    changed = copy.deepcopy(data)
    changed["observations"][1]["value"] = "0.67"
    actual = hdfc.compare(draft(changed), reference(data))
    results = {row["field"]: row["result"] for row in actual}
    assert results == {
        "closing_aum": "match",
        "ber": "difference",
        "ter": "unknown",
        "primary_benchmark": "match",
        "managers": "match",
        "scheme_risk": "unknown",
    }
    with pytest.raises(ValueError, match="same identity"):
        hdfc.compare(draft(data), reference(payload(source, 101763)))


@pytest.mark.postgres
def test_staging_round_trip_replay_and_preservation(pg_dsn, source):
    if not pg_dsn:
        pytest.skip("MF_TEST_DSN not set")
    db = "hdfc_stage_" + uuid4().hex
    with psycopg.connect(pg_dsn, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(db)))
        try:
            target = make_conninfo(pg_dsn, dbname=db)
            with PostgresStore(target) as db_store:
                db_store.apply_migrations(ROOT / "sql")
                db_store.apply_migrations(
                    ROOT / "sql/optional",
                    files=(
                        "023_verified_fund_review.sql",
                        "054_hdfc_factsheet_staging.sql",
                    ),
                )
            with psycopg.connect(target, row_factory=dict_row) as conn:
                conn.execute(
                    "INSERT INTO mf.amcs(amfi_amc_name,normalised_name) VALUES(%s,'HDFC')",
                    (hdfc.AMC,),
                )
                for code in (101762, 101763):
                    data = payload(source, code)
                    payout, *reinvestment = data["identity"]["isins"]
                    conn.execute(
                        """INSERT INTO mf.funds(amfi_scheme_code, amc_id, scheme_name, scheme_name_norm,
                                                scheme_type, scheme_category, plan_type, option_type,
                                                isin_growth_or_div_payout, isin_div_reinvest)
                           VALUES (%s, 1, %s, %s, 'OPEN_ENDED', 'Equity', 'REGULAR', %s, %s, %s)""",
                        (
                            code,
                            hdfc.SCHEME,
                            hdfc.SCHEME.upper(),
                            hdfc.OPTIONS[code],
                            payout,
                            reinvestment[0] if reinvestment else None,
                        ),
                    )
                before = conn.execute("SELECT count(*) FROM mf.fund_facts").fetchone()
                first_payload = payload(source)
                original = hdfc.stage(conn, draft(first_payload), source[0])
                assert original["inserted"] is True
                again = hdfc.stage(conn, draft(first_payload), source[0])
                assert again == {"draft_id": original["draft_id"], "inserted": False}
                with pytest.raises(ValueError, match="catalogue"):
                    invalid_identity = copy.deepcopy(first_payload)
                    invalid_identity["identity"]["isins"] = ["INF179K01582"]
                    hdfc.stage(conn, draft(invalid_identity), source[0])
                second = hdfc.stage(conn, draft(payload(source, 101763)), source[0])
                assert second["inserted"] and second["draft_id"] != original["draft_id"]
                report = hdfc.reconcile(
                    conn, original["draft_id"], reference(first_payload), source[0]
                )
                assert report["inserted"] and report["counts"] == {
                    "match": 4,
                    "difference": 0,
                    "unknown": 2,
                }
                assert not hdfc.reconcile(
                    conn, original["draft_id"], reference(first_payload), source[0]
                )["inserted"]
                assert conn.execute("SELECT count(*) FROM mf.fund_facts").fetchone() == before
                with (
                    pytest.raises(psycopg.errors.RaiseException, match="append-only"),
                    conn.transaction(),
                ):
                    conn.execute(
                        "DELETE FROM mf_hdfc.hdfc_factsheet WHERE draft_id = %s",
                        (original["draft_id"],),
                    )
                with (
                    pytest.raises(psycopg.errors.RaiseException, match="append-only"),
                    conn.transaction(),
                ):
                    conn.execute("TRUNCATE mf_hdfc.hdfc_factsheet_reconciliation")
        finally:
            admin.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(db)))
