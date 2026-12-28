"""Synthetic local sources only; no canonical identities, model or live services."""

import csv
import io
import json
from importlib.metadata import version
from pathlib import Path

import pytest
from pypdf import PdfWriter

from mfdataindia.enrichment import local_factsheets as local, monthly_pdf
from mfdataindia.review.policy import fingerprint

SBI = """SBI TEST FUND
Fund Details
Type of Scheme: Equity
AUM as on 30/09/2026: ` 1,234.50 Cr
TER BER
Regular 2.00% 1.2300%
Direct 1.00% 0.5000%
The risk of the scheme is Very High
Name of Fund Managers
Mr. Sample Person 12 years
Total Experience
"""
ABSL = """Aditya Birla Sun Life Sample Fund
Fund Details
Type of Scheme: Equity
AUM as on September 30, 2026 1,234.50 Cr
NAV as on September 30, 2026
Regular Plan: BER 1.2300%
"""


def ref(path):
    data = path.read_bytes()
    return {"path": str(path), "bytes": len(data), "sha256": local.digest(data)}


def save(path, body):
    path.write_bytes(local.encoded(body))
    return ref(path)


def dataset(tmp_path, *, extra=()):
    book = tmp_path / "sbi.pdf"
    book.write_bytes(b"%PDF-synthetic-fixture")
    rows = [
        {
            "amc": "SBI Mutual Fund",
            "file": str(book),
            "edition_month": "2026-10",
            "as_on_date": "2026-09-30",
            "coverage": "partial",
            "validation": "valid",
            "parts": "retained-part-reference",
        }
    ]
    for path, _ in extra:
        path.write_bytes(b"%PDF-other-synthetic")
        rows.append({**rows[0], "file": str(path), "amc": "Other AMC"})
    report = tmp_path / "report.csv"
    with report.open("w") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    files = [
        {**ref(book), "dataset": "FACTSHEETS"},
        *[{**ref(p), "dataset": "FACTSHEETS"} for p, _ in extra],
        {**ref(report), "dataset": "FACTSHEETS"},
        {"dataset": "NAV", "path": "/must-not-open/NAV.txt"},
    ]
    register = save(tmp_path / "register.json", {"files": files})
    evidence = tmp_path / "assessment.txt"
    evidence.write_text(
        "Synthetic retained assessment: edition October, field September; partial book"
    )
    books = [
        {
            "path": str(book),
            "sha256": ref(book)["sha256"],
            "issuer": "SBI Mutual Fund",
            "profile": "SBI",
            "windows": [[1, 1]],
            "document_kind": "monthly",
            "prior_assessment": "October edition, September field date; partial book, not full AMC",
        }
    ]
    for path, kind in extra:
        books.append(
            {
                **books[0],
                "path": str(path),
                "sha256": ref(path)["sha256"],
                "issuer": "Other AMC",
                "profile": None,
                "windows": [],
                "document_kind": kind,
            }
        )
    plan_body = {
        "version": local.VERSION,
        "register_sha256": register["sha256"],
        "evidence": [ref(evidence)],
        "books": books,
    }
    plan = save(tmp_path / "plan.json", plan_body)
    return register, plan, plan_body


def extraction(content, *, start, end):
    pages = [
        {"page": p, "text": SBI, "text_hash": local.digest(SBI.encode())}
        for p in range(start, end + 1)
    ]
    body = {
        "source_hash": local.digest(content),
        "policy_hash": fingerprint(monthly_pdf.policy()),
        "extractor_version": local.pdf_security_v3.PYPDF_VERSION,
        "document_pages": end,
        "engine_hash": local.digest(
            Path(monthly_pdf.__file__).read_bytes()
            + Path(monthly_pdf.__file__).with_name("_monthly_pdf_worker.py").read_bytes()
        ),
        "whole_document_coverage": False,
        "pages": pages,
    }
    return {**body, "extraction_hash": fingerprint(body)}


@pytest.fixture
def decode(monkeypatch):
    calls = []

    def run(content, **window):
        calls.append(window)
        return extraction(content, **window)

    monkeypatch.setattr(monthly_pdf, "extract", run)
    return calls


@pytest.mark.skipif(version("pypdf") != "6.21.4", reason="retained source receipt requires old pinned PDF image")
def test_source_only_exact_values_dates_partial_coverage_and_no_nav(tmp_path, decode):
    r, p, _ = dataset(tmp_path)
    before = {f: f.read_bytes() for f in tmp_path.iterdir()}
    result = local.prepare(r, p)
    assert all(f.read_bytes() == value for f, value in before.items())
    assert decode == [{"start": 1, "end": 1}]
    candidates = result["candidates.json"]
    aum = next(c for c in candidates if c["field"] == "aum")
    ber = next(c for c in candidates if c["field"] == "base_expense_ratio")
    assert (aum["value"], aum["raw_value"], aum["unit"], aum["field_effective_date"]) == (
        "1234.50",
        "1,234.50",
        "INR_crore",
        "2026-09-30",
    )
    assert (ber["value"], ber["raw_value"], ber["scope"]) == ("1.2300", "1.2300", "regular_plan")
    assert ber["field_effective_date"] is None
    assert ber["disclosure_as_of"] == "2026-09-30"
    assert all(
        c["status"] == "source_candidate"
        and c["canonical_fund"] is None
        and not c["publication_allowed"]
        for c in candidates
    )
    assert not any("nav" in c["field"] or "aaum" in c["field"] for c in candidates)
    book = result["manifest.json"]["books"][0]
    assert not book["whole_book_coverage"]
    assert book["report_claims"][0]["edition_month"] == "2026-10"
    assert book["report_claims"][0]["parts"] == "retained-part-reference"
    assert result["summary.json"]["canonical_links"] == 0
    assert result["summary.json"]["accepted_head_comparison"].startswith("UNAVAILABLE")
    assert any(w.get("field") == "total_expense_ratio" for w in result["worklists.json"])


@pytest.mark.skipif(version("pypdf") != "6.21.4", reason="retained source receipt requires old pinned PDF image")
@pytest.mark.parametrize(
    "bad", ["missing", "drift", "not_pdf", "reference", "unsupported", "symlink"]
)
def test_mixed_books_continue_and_account_once(tmp_path, decode, bad):
    other = tmp_path / "other.pdf"
    r, p, _ = dataset(tmp_path, extra=[(other, "reference" if bad == "reference" else "monthly")])
    if bad == "missing":
        other.unlink()
    elif bad == "drift":
        other.write_bytes(b"%PDF-changed")
    elif bad == "not_pdf":
        other.write_bytes(b"not a PDF")
        data = json.loads(Path(r["path"]).read_bytes())
        data["files"][1].update(ref(other))
        r = save(Path(r["path"]), data)
        plan = json.loads(Path(p["path"]).read_bytes())
        plan["register_sha256"] = r["sha256"]
        plan["books"][1]["sha256"] = ref(other)["sha256"]
        p = save(Path(p["path"]), plan)
    elif bad == "symlink":
        other.unlink()
        other.symlink_to(tmp_path / "sbi.pdf")
    result = local.prepare(r, p)
    books = result["manifest.json"]["books"]
    assert len(books) == 2 and sum(result["summary.json"]["states"].values()) == 2
    assert (
        next(b for b in books if b["path"] == str(other))["state"]
        == {
            "missing": "MISSING",
            "drift": "DRIFT",
            "not_pdf": "INVALID_PDF",
            "reference": "NOT_MONTHLY_OR_UNCLASSIFIED",
            "unsupported": "UNSUPPORTED_PROFILE_NOT_DECODED",
            "symlink": "INVALID_OR_BOUND",
        }[bad]
    )
    assert result["candidates.json"]
    assert len(decode) == 1


@pytest.mark.parametrize(
    "change",
    ["issuer", "profile", "window", "overlap", "canonical", "hash", "missing_book", "evidence"],
)
def test_invalid_plan_stops_before_decode(tmp_path, decode, change):
    r, p, body = dataset(tmp_path)
    if change == "issuer":
        body["books"][0]["issuer"] = "Other"
    elif change == "profile":
        body["books"][0]["profile"] = "UNIVERSAL"
    elif change == "window":
        body["books"][0]["windows"] = [[1, 25]]
    elif change == "overlap":
        body["books"][0]["windows"] = [[1, 2], [2, 3]]
    elif change == "canonical":
        body["books"][0]["amfi_code"] = 123456
    elif change == "hash":
        body["books"][0]["sha256"] = "0" * 64
    elif change == "missing_book":
        body["books"] = []
    else:
        Path(body["evidence"][0]["path"]).write_text("changed")
    p = save(Path(p["path"]), body)
    with pytest.raises(local.Invalid):
        local.prepare(r, p)
    assert not decode


def test_metadata_drift_duplicate_json_and_float_forbidden(tmp_path, decode):
    r, p, _ = dataset(tmp_path)
    Path(p["path"]).write_text("changed")
    with pytest.raises(local.Invalid):
        local.prepare(r, p)
    for content in [b'{"a":1,"a":2}', b'{"a":1.23}', b'{"a":NaN}']:
        with pytest.raises(local.Invalid):
            local._json(content)
    assert not decode


@pytest.mark.parametrize("failure", ["decoder", "text", "selfhash", "policy"])
def test_bad_decoder_stays_per_book_without_candidates(tmp_path, monkeypatch, failure):
    r, p, _ = dataset(tmp_path)

    def bad(content, **window):
        if failure == "decoder":
            raise ValueError("unsupported real layout")
        result = extraction(content, **window)
        if failure == "text":
            result["pages"][0]["text_hash"] = "0" * 64
        elif failure == "policy":
            result["policy_hash"] = "0" * 64
        else:
            result["extraction_hash"] = "0" * 64
        return result

    monkeypatch.setattr(monthly_pdf, "extract", bad)
    result = local.prepare(r, p)
    assert result["candidates.json"] == []
    assert result["manifest.json"]["books"][0]["state"] == "BOUNDED_DECODER_OR_LAYOUT_FAILURE"


def test_absent_aaum_conflicting_context_and_no_plan_borrowing():
    for text in [SBI.replace("AUM as on", "AAUM as on"), SBI + "\nAUM as on 31/10/2026: ` 1.00 Cr"]:
        x = extraction(b"%PDF-source", start=1, end=1)
        x["pages"][0]["text"] = text
        values = local.source_fields("SBI", x)
        assert values and values[0][2] == {} and "context" in values[0][3]
    text = SBI.replace("Regular 2.00% 1.2300%", "Institutional 2.00% 1.2300%")
    assert (
        local.sbi_book.fields(text, "2026-09-30")["base_expense_ratio"]["status"] == "unavailable"
    )


def candidate(day="2026-09-30", value="1.00", **kw):
    return {
        "issuer": "AMC",
        "source_scheme": "Exact Source Label",
        "field": "aum",
        "scope": "fund",
        "field_effective_date": day,
        "value": value,
        "unit": "INR_crore",
        "id": local.digest(local.encoded([day, value, kw])),
        **kw,
    }


def test_latest_per_issuer_field_actual_date_missing_newer_and_equal_date_revision():
    older = candidate(edition="2026-10", source_hash="old")
    undated = candidate(None, "9.00", edition="2026-12", source_hash="new")
    values = local.dated_latest([older, undated])
    assert values[0]["latest_eligible_field_date"] == "2026-09-30"
    assert values[0]["candidate_ids"] == [older["id"]]
    assert (
        local.dated_latest(
            [older, candidate(value="2.00", edition="2026-10", source_hash="changed")]
        )[0]["status"]
        == "equal_date_conflict"
    )
    same_value = local.dated_latest([older, candidate(edition="2026-10", source_hash="changed")])[0]
    assert len(same_value["candidate_ids"]) == 2  # Neither source occurrence is erased.
    assert local.dated_latest([undated])[0]["status"] == "no_explicit_field_date"
    assert len(local.dated_latest([older, candidate(issuer="Other AMC")])) == 2
    assert older["edition"] == "2026-10"  # Never rewrite stale history.


def test_deterministic_outputs_replay_and_complete_receipt_last(tmp_path, decode, monkeypatch):
    r, p, _ = dataset(tmp_path)
    one, two = local.prepare(r, p), local.prepare(r, p)
    assert local.encoded(one) == local.encoded(two)
    out = tmp_path / "out"
    receipt = local.write_outputs(one, out)
    assert receipt["complete"] and (out / "COMPLETE.json").exists()
    for name, pin in receipt["outputs"].items():
        assert ref(out / name)["sha256"] == pin["sha256"]
    with pytest.raises(FileExistsError):
        local.write_outputs(two, out)
    assert local.write_outputs(two, tmp_path / "second") == receipt
    original = Path.open

    def fail(path, *args, **kwargs):
        if path.name == "summary.json":
            raise OSError("synthetic full disk")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail)
    with pytest.raises(OSError):
        local.write_outputs(one, tmp_path / "partial")
    assert not (tmp_path / "partial/COMPLETE.json").exists()


def test_real_reviewed_decoder_with_synthetic_blank_pdf(tmp_path):
    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    data = io.BytesIO()
    writer.write(data)
    x = monthly_pdf.extract(data.getvalue(), start=1, end=1)
    assert x["source_hash"] == local.digest(data.getvalue())
    assert x["pages"] == [{"page": 1, "text": "", "text_hash": local.digest(b"")}]
    assert not x["whole_document_coverage"]
    assert local.source_fields("SBI", x) == []


def test_oversize_book_hashed_but_never_decoded(tmp_path, decode):
    r, p, body = dataset(tmp_path)
    book = Path(body["books"][0]["path"])
    book.write_bytes(b"%PDF-" + b"x" * (16 * 1024 * 1024))
    register = json.loads(Path(r["path"]).read_bytes())
    register["files"][0].update(ref(book))
    r = save(Path(r["path"]), register)
    body["register_sha256"] = r["sha256"]
    body["books"][0]["sha256"] = ref(book)["sha256"]
    p = save(Path(p["path"]), body)
    result = local.prepare(r, p)
    assert result["manifest.json"]["books"][0]["state"] == "MONTHLY_DECODER_BYTE_BOUND"
    assert not decode and not result["candidates.json"]


def test_missing_ambiguous_report_identity_never_attaches(tmp_path, decode):
    r, p, body = dataset(tmp_path)
    register = json.loads(Path(r["path"]).read_bytes())
    report = Path(register["files"][1]["path"])
    report.write_text(report.read_text().replace("SBI Mutual Fund", "Wrong issuer"))
    register["files"][1].update(ref(report))
    r = save(Path(r["path"]), register)
    body["register_sha256"] = r["sha256"]
    p = save(Path(p["path"]), body)
    result = local.prepare(r, p)
    assert result["manifest.json"]["books"][0]["state"] == "REPORT_ISSUER_MISSING_OR_AMBIGUOUS"
    assert not decode and not result["candidates.json"]


def test_absl_pure_seam_preserves_date_and_independent_changes_corroboration():
    # Synthetic source text matching the existing supported layout, no Variant.
    text = (
        ABSL
        + "Benchmark Name Nifty Synthetic TRI\nFund Manager Details\nName of Fund Managers\n• Mr. Sample Person\nTotal Experience\n"
    )
    changes = "Aditya Birla Sun Life Sample Fund\nChanges in Risk-o-Meter of scheme\nSeptember 2026\nRegular 1.20% 1.2300%\nScheme Riskometer High Very High\n"
    values = local.absl_expansion.fields(
        {"scheme_name": "Aditya Birla Sun Life Sample Fund"},
        text,
        changes,
        as_of="2026-09-30",
        regular_ber_allowed=True,
    )
    assert (
        values["aum"]["value"] == "1234.50"
        and values["aum"]["field_effective_date"] == "2026-09-30"
    )
    assert values["base_expense_ratio"]["status"] == "accepted"
    assert values["base_expense_ratio"]["value"] == "1.2300"
    rejected = local.absl_expansion.fields(
        {"scheme_name": "Aditya Birla Sun Life Sample Fund"},
        text,
        changes,
        as_of="2026-09-30",
        regular_ber_allowed=False,
    )
    assert rejected["base_expense_ratio"]["status"] == "unavailable"
    with pytest.raises(ValueError, match="exact monthly NAV as-on date required"):
        local.absl_expansion.fields(
            {"scheme_name": "Aditya Birla Sun Life Sample Fund"},
            text,
            changes,
            as_of="2026-10-31",
            regular_ber_allowed=True,
        )
