"""Provider-free reader mechanics and retained page-text checks, not publication."""

import hashlib
import importlib.util
import io
import json
from importlib.metadata import version
from pathlib import Path

import pytest
from pydantic import ValidationError
from pypdf import PdfWriter

from mfdataindia.enrichment import factsheet_reader as reader, monthly_pdf

FIXTURES = Path(__file__).parent / "fixtures/factsheet_reader"
TARGETS = {
    "sbi": ("SBI Flexicap Fund", 103215, "INF200K01222", (18, 19), 18),
    "absl": ("Aditya Birla Sun Life Large Cap Fund", 103174, "INF209K01BR9", (14, 15), 14),
    "abakkus": ("Abakkus Small Cap Fund", 154214, "INF2JJD01185", (8, 9, 10), 8),
}
EXPECTED = {
    "sbi": {
        "closing_aum": "22109.87",
        "ber": "1.40",
        "ter": "2.04",
        "primary_benchmark": "BSE 500 (TRI)",
        "managers": ("Mr. Anup Upadhyay",),
        "scheme_risk": "Very High",
    },
    "absl": {
        "closing_aum": "27932.68",
        "ber": "1.36",
        "primary_benchmark": "Nifty 100 TRI",
        "managers": ("Mr. Harish Krishnan",),
        "scheme_risk": "Very High",
    },
    "abakkus": {
        "closing_aum": "3248.33",
        "ber": "1.66",
        "primary_benchmark": "Nifty Smallcap 250 TRI",
        "managers": ("Mr. Sanjay Doshi", "Mr. Abhishek K S"),
        "scheme_risk": "Very High",
    },
}


def fixture(profile):
    return json.loads((FIXTURES / (profile + ".json")).read_text())


def request(profile="sbi", **kwargs):
    name, code, isin, pages, detail = TARGETS[profile]
    variant = reader.Variant(
        amfi_code=code,
        isin=isin,
        amc=reader.AMCS[profile],
        fund_name=name,
        plan="REGULAR",
        option="GROWTH",
        catalogue_version="SANITIZED_BENCHMARK_VARIANT_FIXTURE",
        catalogue_sha256=hashlib.sha256(json.dumps(TARGETS, sort_keys=True).encode()).hexdigest(),
    )
    return reader.Request(
        profile=profile,
        source_sha256=fixture(profile)["source_sha256"],
        reporting_month="2026-09",
        variant=variant,
        pages=pages,
        detail_page=detail,
        **kwargs,
    )


@pytest.mark.parametrize("profile", TARGETS)
def test_manually_checked_retained_values_and_exact_quote_roundtrip(profile):
    req, doc = request(profile), fixture(profile)
    pages = tuple(doc["pages"])
    fields, failure = reader._default_claims(req, pages)
    assert failure is None
    assert {key: claim.value for key, claim in fields.items()} == EXPECTED[profile]
    for key, claim in fields.items():
        assert reader._validate_claim(claim, pages, req)
        for evidence in claim.evidence:
            page = next(p for p in pages if p["page"] == evidence.page)
            assert evidence.source_sha256 == doc["source_sha256"]
            assert evidence.quote == "\n".join(
                page["text"].splitlines()[evidence.first_line - 1 : evidence.last_line]
            )
    assert fields["closing_aum"].field_date == ("2026-09-30" if profile != "abakkus" else None)
    assert fields["ber"].field_date == ("2026-09-30" if profile == "abakkus" else None)
    if profile != "sbi":
        assert "ter" not in fields  # BER and generic fee labels never become TER.


def edited(profile, transform):
    doc = fixture(profile)
    for page in doc["pages"]:
        page["text"] = transform(page["text"])
        page["text_hash"] = hashlib.sha256(page["text"].encode()).hexdigest()
    return tuple(doc["pages"])


@pytest.mark.parametrize("profile", TARGETS)
def test_aaum_is_not_closing_aum(profile):
    pages = edited(
        profile,
        lambda t: t.replace("AUM as on", "AAUM as on").replace(
            "AUM (latest month end)", "AAUM (latest month end)"
        ),
    )
    fields, _ = reader._default_claims(request(profile), pages)
    assert "closing_aum" not in fields


@pytest.mark.parametrize("profile", TARGETS)
def test_other_fund_and_prefix_match_are_never_selected(profile):
    req = request(profile)
    req = req.model_copy(
        update={
            "variant": req.variant.model_copy(update={"fund_name": req.variant.fund_name + " II"})
        }
    )
    fields, why = reader._default_claims(req, tuple(fixture(profile)["pages"]))
    assert fields == {} and why == "EXACT_FUND_HEADING_MISSING"


@pytest.mark.parametrize("profile", TARGETS)
def test_direct_variant_never_borrows_regular_fields(profile):
    req = request(profile)
    req = req.model_copy(update={"variant": req.variant.model_copy(update={"plan": "DIRECT"})})
    fields, why = reader._default_claims(req, tuple(fixture(profile)["pages"]))
    assert fields == {} and why == "UNSUPPORTED_PLAN"


def test_absl_duplicate_regular_change_row_withholds_ber():
    pages = edited(
        "absl",
        lambda t: t.replace("Regular 1.35% 1.36%", "Regular 1.35% 1.36%\nRegular 1.35% 1.36%"),
    )
    # Make the perturbation explicit rather than passing if the source changed.
    assert sum(p["text"].count("Regular 1.35% 1.36%") for p in pages) == 2
    fields, _ = reader._default_claims(request("absl"), pages)
    assert "ber" not in fields and fields["closing_aum"].value == "27932.68"


def test_absl_conflicting_current_ber_is_held():
    pages = edited("absl", lambda t: t.replace("Regular 1.35% 1.36%", "Regular 1.35% 1.37%"))
    fields, _ = reader._default_claims(request("absl"), pages)
    assert "ber" not in fields


def test_abakkus_duplicate_aum_not_last_value_wins():
    pages = edited(
        "abakkus",
        lambda t: t.replace(
            "AUM (latest month end) : ` 3,248.33 Crores",
            "AUM (latest month end) : ` 3,248.33 Crores\nAUM (latest month end) : ` 9,999.99 Crores",
        ),
    )
    assert sum(p["text"].count("AUM (latest month end) :") for p in pages) >= 3
    fields, _ = reader._default_claims(request("abakkus"), pages)
    assert "closing_aum" not in fields


def test_abakkus_expense_basis_requires_same_fund_footnote():
    pages = edited(
        "abakkus", lambda t: t.replace("Base Expense Ratio as on", "Total Expense Ratio as on")
    )
    fields, _ = reader._default_claims(request("abakkus"), pages)
    assert "ber" not in fields and "ter" not in fields


def test_scheme_risk_never_uses_benchmark_or_gauge_legend():
    pages = edited(
        "sbi",
        lambda t: t.replace("The risk of the scheme is Very High", "Scheme risk not reported"),
    )
    fields, _ = reader._default_claims(request("sbi"), pages)
    assert "scheme_risk" not in fields


@pytest.mark.parametrize("pages", [(19, 18), (18, 18), (0,), (401,), (True,), (1, 3, 5, 7)])
def test_bad_page_selection_rejected(pages):
    with pytest.raises(ValidationError):
        request().model_copy().model_validate({**request().model_dump(), "pages": pages})


def test_invalid_exact_isin_cannot_reach_worker():
    with pytest.raises(ValidationError, match="checksum"):
        reader.Variant(**{**request().variant.model_dump(), "isin": "INF200K01223"})


def test_hash_mismatch_before_subprocess(monkeypatch):
    monkeypatch.setattr(monthly_pdf, "extract", lambda *a, **k: pytest.fail("must not dispatch"))
    with pytest.raises(ValueError, match="hash differs"):
        reader.select_pages(b"%PDF-other", request())


@pytest.mark.skipif(version("pypdf") != "6.21.4", reason="retained PDF worker requires old pinned image")
def test_source_selection_and_worker_seal_are_verified(monkeypatch):
    content = b"%PDF-synthetic-only"
    req = request().model_copy(update={"source_sha256": hashlib.sha256(content).hexdigest()})
    monkeypatch.setattr(
        monthly_pdf,
        "extract",
        lambda *a, **k: {"source_hash": req.source_sha256, "extraction_hash": "0" * 64},
    )
    with pytest.raises(ValueError, match="evidence hash"):
        reader.select_pages(content, req)


def identity_xml(**changes):
    values = {
        "code": "103215",
        "isin": "INF200K01222",
        "fund": "SBI Flexicap Fund",
        "label": "Regular Plan - Growth",
        **changes,
    }
    return (
        f"<root><Fund_Name>{values['fund']}</Fund_Name><Options_Names><item>"
        f"<AMFICode>{values['code']}</AMFICode><ISIN>{values['isin']}</ISIN>"
        f"<OptionsNames>{values['label']}</OptionsNames></item></Options_Names></root>"
    ).encode()


def test_exact_identity_keys_match_but_missing_bridge_is_a_hold():
    raw = identity_xml()
    req = request(identity_sha256=hashlib.sha256(raw).hexdigest())
    assert reader.identity(req, raw)["status"] == "exact_keys_match"
    assert reader.identity(request(), None)["status"] == "held"


@pytest.mark.parametrize(
    "change",
    [
        {"code": "103216"},
        {"isin": "INF200K01248"},
        {"label": "Direct Plan - Growth"},
        {"label": "Regular Plan - IDCW"},
        {"fund": "SBI Other Fund"},
    ],
)
def test_wrong_code_isin_plan_option_or_fund_never_exact(change):
    raw = identity_xml(**change)
    req = request(identity_sha256=hashlib.sha256(raw).hexdigest())
    assert reader.identity(req, raw)["status"] == "held"


def test_duplicate_bridge_is_ambiguous():
    raw = identity_xml().replace(
        b"</Options_Names>",
        identity_xml().split(b"<Options_Names>")[1].split(b"</Options_Names>")[0]
        + b"</Options_Names>",
    )
    req = request(identity_sha256=hashlib.sha256(raw).hexdigest())
    assert reader.identity(req, raw)["reason"] == "EXACT_BRIDGE_MISSING_OR_AMBIGUOUS"


def test_adapter_cannot_invent_value_page_or_promote_to_published(monkeypatch):
    req = request()
    pages = tuple(fixture("sbi")["pages"])
    fields, _ = reader._default_claims(req, pages)
    monkeypatch.setattr(reader, "select_pages", lambda *a, **k: (pages, (), 0.0))

    mock = reader.MockVertexAdapter(responses=(fields["ber"].model_copy(update={"value": "9.99"}),))
    result = reader.read(b"not-used-by-pure-mock", req, adapter=mock)
    assert next(f for f in result["fields"] if f["field"] == "ber")["status"] == "conflict"
    assert result["paid_provider_calls"] == 0 and result["facts_accepted"] is False
    assert result["publication"] == "NOT_ATTEMPTED" and result["source_rows_changed"] == 0
    assert result["identity"]["status"] == "held"


def test_page_quote_and_date_tampering_are_detected():
    req = request()
    pages = tuple(fixture("sbi")["pages"])
    fields, _ = reader._default_claims(req, pages)
    for update in [
        {"page": 17},
        {"quote": "invented"},
        {"text_sha256": "0" * 64},
        {"source_sha256": "0" * 64},
    ]:
        claim = fields["ber"].model_copy(
            update={"evidence": (fields["ber"].evidence[0].model_copy(update=update),)}
        )
        assert not reader._validate_claim(claim, pages, req)
    assert not reader._validate_claim(
        fields["closing_aum"].model_copy(update={"field_date": "2026-08-31"}), pages, req
    )


def test_document_date_is_not_filled_from_aum_or_page_observation(monkeypatch):
    req = request()
    pages = tuple(fixture("sbi")["pages"])
    monkeypatch.setattr(reader, "select_pages", lambda *a, **k: (pages, (), 0.0))
    result = reader.read(b"unused", req)
    assert result["document_date"] is None
    assert result["reporting_month"] == "2026-09"
    assert result["document_date_basis"] == "not_reported"


@pytest.mark.skipif(version("pypdf") != "6.21.4", reason="retained PDF worker requires old pinned image")
def test_actual_entrypoint_runs_worker_on_blank_local_pdf_and_refuses_overwrite(tmp_path, capsys):
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    stream = io.BytesIO()
    writer.write(stream)
    raw = stream.getvalue()
    pdf = tmp_path / "blank.pdf"
    pdf.write_bytes(raw)
    req = request().model_copy(
        update={"source_sha256": hashlib.sha256(raw).hexdigest(), "pages": (1,), "detail_page": 1}
    )
    reqpath = tmp_path / "request.json"
    reqpath.write_text(req.model_dump_json())
    output = tmp_path / "candidates.json"
    path = Path(__file__).parents[1] / "scripts/read_amc_factsheet.py"
    spec = importlib.util.spec_from_file_location("reader_cli", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    args = ["--pdf", str(pdf), "--request", str(reqpath), "--output", str(output)]
    assert module.main(args) == 0
    result = json.loads(output.read_text())
    assert all(f["status"] == "gap" for f in result["fields"])
    assert result["selected_physical_pages"] == [1] and result["paid_provider_calls"] == 0
    before = output.read_bytes()
    with pytest.raises(FileExistsError):
        module.main(args)
    assert output.read_bytes() == before
    assert json.loads(capsys.readouterr().out)["publication"] == "NOT_ATTEMPTED"


def catalogue_record(**changes):
    row = {
        "amfi_scheme_code": 103215,
        "amfi_amc_name": reader.AMCS["sbi"],
        "plan_type": "REGULAR",
        "option_type": "GROWTH",
        "isin_growth_or_div_payout": "INF200K01222",
        "isin_div_reinvest": None,
        **changes,
    }
    return {
        "format": "nse01-mfdata-catalogue-v1",
        "dataset_version": "119",
        "as_of": "2026-12-04",
        "funds": [row],
    }


def catalogue_request(document):
    raw = json.dumps(document).encode()
    req = request()
    req = req.model_copy(
        update={
            "variant": req.variant.model_copy(
                update={
                    "catalogue_version": "119",
                    "catalogue_sha256": hashlib.sha256(raw).hexdigest(),
                }
            )
        }
    )
    return req, raw


def test_catalogue_proof_requires_original_bytes_not_just_claimed_hash():
    req, raw = catalogue_request(catalogue_record())
    assert reader.catalogue_identity(req, raw)["status"] == "exact_keys_match"
    assert reader.catalogue_identity(req, None)["status"] == "held"
    with pytest.raises(ValueError, match="catalogue hash"):
        reader.catalogue_identity(req, raw + b" ")


@pytest.mark.parametrize(
    "change",
    [
        {"amfi_scheme_code": 103216},
        {"amfi_amc_name": "Other AMC"},
        {"plan_type": "DIRECT"},
        {"option_type": "IDCW"},
        {"isin_growth_or_div_payout": "INF200K01248"},
        {"isin_div_reinvest": "INF200K01222"},
    ],
)
def test_catalogue_code_issuer_plan_option_and_slot_conflicts_are_held(change):
    req, raw = catalogue_request(catalogue_record(**change))
    assert reader.catalogue_identity(req, raw)["status"] == "held"


def test_catalogue_duplicate_and_version_drift_are_held():
    doc = catalogue_record()
    doc["funds"] += doc["funds"]
    req, raw = catalogue_request(doc)
    assert reader.catalogue_identity(req, raw)["status"] == "held"
    doc = catalogue_record()
    req, raw = catalogue_request(doc)
    req = req.model_copy(
        update={"variant": req.variant.model_copy(update={"catalogue_version": "120"})}
    )
    assert reader.catalogue_identity(req, raw)["status"] == "held"


def test_unknown_adapter_cannot_call_a_provider_or_decode(monkeypatch):
    class PaidLookingAdapter:
        def propose(self, *args):
            pytest.fail("must never enter unknown adapter")

    monkeypatch.setattr(reader, "select_pages", lambda *a, **k: pytest.fail("preflight must deny"))
    with pytest.raises(ValueError, match="provider-free mock"):
        reader.read(b"unused", request(), adapter=PaidLookingAdapter())


def test_mock_response_and_manager_sizes_are_bounded():
    pages = tuple(fixture("sbi")["pages"])
    fields, _ = reader._default_claims(request(), pages)
    with pytest.raises(ValidationError):
        reader.MockVertexAdapter(responses=(fields["ber"],) * 25)
    with pytest.raises(ValidationError):
        reader.Claim(**{**fields["managers"].model_dump(), "value": ("long",) * 16})


def test_deterministic_mock_cannot_promote_an_unsupported_field(monkeypatch):
    req = request("absl")
    pages = tuple(fixture("absl")["pages"])
    fields, _ = reader._default_claims(req, pages)
    fake = fields["ber"].model_copy(update={"field": "ter"})
    monkeypatch.setattr(reader, "select_pages", lambda *a, **k: (pages, (), 0.0))
    result = reader.read(b"unused", req, adapter=reader.MockVertexAdapter(responses=(fake,)))
    ter = next(f for f in result["fields"] if f["field"] == "ter")
    assert ter["status"] == "conflict" and ter["reason"] == "CLAIM_EVIDENCE_INVALID"
    assert ter["claims"][0]["raw_value"]  # Preserve the unsupported proposal for review.


def test_reading_does_not_change_frozen_parser_or_decoder_policies():
    before = monthly_pdf.policy()
    request()
    assert monthly_pdf.policy() == before
    assert before["worker_wall_seconds"] == 45 and before["worker_cpu_seconds"] == 30
    assert before["maximum_selected_pages"] == 24


def test_two_primary_pages_are_not_arbitrarily_collapsed():
    req = request()
    pages = fixture("sbi")["pages"]
    duplicate = {**pages[0], "page": 20}
    fields, reason = reader._default_claims(req, tuple(pages + [duplicate]))
    assert fields == {} and reason == "AMBIGUOUS_PRIMARY_DETAIL_PAGES"


def test_explicit_midmonth_cover_and_field_dates_are_independent(monkeypatch):
    req = request()
    pages = fixture("sbi")["pages"]
    text = "Factsheet as on September 13th, 2026\n"
    cover = {"page": 1, "text": text, "text_hash": hashlib.sha256(text.encode()).hexdigest()}
    req = req.model_copy(update={"pages": (1, 18, 19), "document_date_page": 1})
    monkeypatch.setattr(reader, "select_pages", lambda *a, **k: ((cover, *pages), (), 0.0))
    result = reader.read(b"unused", req)
    assert result["reporting_month"] == "2026-09"
    assert result["document_date"] == "2026-09-13"
    assert result["document_date_evidence"][0]["page"] == 1
    aum = next(f for f in result["fields"] if f["field"] == "closing_aum")
    assert aum["claims"][0]["field_date"] == "2026-09-30"


def test_wrong_reporting_month_never_renames_source_field_period():
    req = request().model_copy(update={"reporting_month": "2026-10"})
    fields, why = reader._default_claims(req, tuple(fixture("sbi")["pages"]))
    assert fields == {} and why == "REPORTING_MONTH_CONFLICT"


def test_total_page_bounds_include_identity_pdf_before_dispatch(monkeypatch):
    raw = b"%PDF-identity-not-decoded"
    req = request("absl").model_copy(
        update={
            "pages": tuple(range(1, 25)),
            "detail_page": 14,
            "identity_page": 28,
            "identity_sha256": hashlib.sha256(raw).hexdigest(),
        }
    )
    monkeypatch.setattr(
        reader, "select_pages", lambda *a, **k: pytest.fail("must stop before decoder")
    )
    with pytest.raises(ValueError, match="total source and identity"):
        reader.read(b"unused", req, identity_content=raw)


def test_catalogue_missing_date_or_non_object_fails_closed():
    doc = catalogue_record()
    del doc["as_of"]
    req, raw = catalogue_request(doc)
    with pytest.raises(ValueError, match="dated retained catalogue"):
        reader.catalogue_identity(req, raw)
    raw = b"[]"
    req = request().model_copy(
        update={
            "variant": request().variant.model_copy(
                update={"catalogue_sha256": hashlib.sha256(raw).hexdigest()}
            )
        }
    )
    with pytest.raises(ValueError, match="catalogue object"):
        reader.catalogue_identity(req, raw)


def test_conflicting_adjacent_current_value_is_retained_in_review_evidence(monkeypatch):
    req = request("absl")
    pages = edited("absl", lambda t: t.replace("Regular 1.35% 1.36%", "Regular 1.35% 1.37%"))
    monkeypatch.setattr(reader, "select_pages", lambda *a, **k: (pages, (), 0.0))
    result = reader.read(b"unused", req)
    ber = next(f for f in result["fields"] if f["field"] == "ber")
    assert ber["status"] == "conflict"
    assert ber["reason"] == "CONFLICTING_OR_AMBIGUOUS_REGULAR_BER"
    assert any("1.37%" in e["quote"] for e in ber["observations"])
    aum = next(f for f in result["fields"] if f["field"] == "closing_aum")
    assert aum["status"] == "candidate" and aum["claims"][0]["value"] == "27932.68"


def test_conflicting_cover_dates_are_retained_not_called_missing(monkeypatch):
    req = request().model_copy(update={"pages": (1, 18, 19), "document_date_page": 1})
    text = "Factsheet as on September 13, 2026\nFactsheet as on September 14, 2026\n"
    cover = {"page": 1, "text": text, "text_hash": hashlib.sha256(text.encode()).hexdigest()}
    pages = tuple(fixture("sbi")["pages"])
    monkeypatch.setattr(reader, "select_pages", lambda *a, **k: ((cover, *pages), (), 0.0))
    result = reader.read(b"unused", req)
    assert result["document_date"] is None and result["document_date_state"] == "conflict"
    assert result["document_date_basis"] == "conflicting_cover_text"
    assert len(result["document_date_evidence"]) == 2
    assert all(f["status"] == "conflict" for f in result["fields"] if f["claims"])


def test_unsupported_numeric_source_is_an_explicit_gap_with_raw_observations(monkeypatch):
    req = request()
    pages = edited("sbi", lambda t: t.replace("Regular 2.04% 1.40%", "Regular 2.04% 99.99%"))
    monkeypatch.setattr(reader, "select_pages", lambda *a, **k: (pages, (), 0.0))
    result = reader.read(b"unused", req)
    assert all(f["reason"] == "SOURCE_FIELD_VALIDATION_FAILED" for f in result["fields"])
    assert any("99.99%" in e["quote"] for f in result["fields"] for e in f["observations"])
    assert result["facts_accepted"] is False


@pytest.mark.parametrize(
    "profile,expected_identity,actual_identity,missing_field,exit_code,identity_mismatches",
    [
        (
            "sbi",
            {"status": "exact_keys_match", "reason": None},
            {"status": "exact_keys_match", "reason": None},
            "closing_aum",
            1,
            0,
        ),
        (
            "sbi",
            {"status": "exact_keys_match", "reason": None},
            {"status": "held", "reason": "EXACT_ISSUER_CODE_ISIN_BRIDGE_MISSING"},
            None,
            1,
            1,
        ),
        *[
            (
                profile,
                {"status": "held", "reason": "EXACT_ISSUER_CODE_ISIN_BRIDGE_MISSING"},
                {"status": "held", "reason": "EXACT_ISSUER_CODE_ISIN_BRIDGE_MISSING"},
                None,
                0,
                0,
            )
            for profile in ("absl", "abakkus")
        ],
        (
            "absl",
            {"status": "held", "reason": "EXACT_ISSUER_CODE_ISIN_BRIDGE_MISSING"},
            {"status": "held", "reason": "PLAN_OPTION_CONFLICT"},
            None,
            1,
            1,
        ),
        (
            "sbi",
            {"status": "exact_keys_match", "reason": None},
            {"status": "exact_keys_match", "reason": None},
            None,
            0,
            0,
        ),
    ],
    ids=[
        "unexpected-field-gap",
        "exact-SBI-downgraded",
        "intentional-ABSL-hold",
        "intentional-Abakkus-hold",
        "hold-reason-changed",
        "expected-exact-SBI",
    ],
)
def test_benchmark_cli_enforces_field_and_identity_expectations(
    tmp_path,
    monkeypatch,
    capsys,
    profile,
    expected_identity,
    actual_identity,
    missing_field,
    exit_code,
    identity_mismatches,
):
    """Score the actual CLI main boundary; extraction has separate real-PDF trials."""
    path = Path(__file__).parents[1] / "scripts/benchmark_amc_reader.py"
    spec = importlib.util.spec_from_file_location("reader_benchmark_cli", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    expected = json.loads(
        json.dumps({field: EXPECTED[profile].get(field) for field in reader.FIELDS})
    )
    fields = [
        {
            "field": field,
            "status": "candidate" if value is not None else "gap",
            "claims": [{"value": value}] if value is not None else [],
            "reason": None,
        }
        for field, value in expected.items()
    ]
    if missing_field:
        field = next(f for f in fields if f["field"] == missing_field)
        field.update(status="gap", claims=[], reason="SOURCE_FIELD_VALIDATION_FAILED")
    candidate = {
        "fields": fields,
        "identity": actual_identity,
        "candidate_hash": "fixed-fixture-hash",
    }
    calls = []

    def fake_read(content, req, **kwargs):
        calls.append(req.profile)
        return candidate

    monkeypatch.setattr(module, "read", fake_read)
    pdf = tmp_path / "not-decoded-in-score-test.pdf"
    pdf.write_bytes(b"synthetic score-contract transport")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "format": "amc-reader-benchmark-v1",
                "cases": [
                    {
                        "id": profile,
                        "edition_role": "synthetic CLI scoring regression",
                        "pdf": str(pdf),
                        "request": request(profile).model_dump(mode="json"),
                        "expected": expected,
                        "expected_identity": expected_identity,
                    }
                ],
            }
        )
    )
    output = tmp_path / "result.json"
    assert (
        module.main(["--manifest", str(manifest), "--output", str(output), "--repetitions", "2"])
        == exit_code
    )
    report = json.loads(output.read_text())
    assert calls == [profile, profile]
    assert report["coverage_gaps"] == int(missing_field is not None)
    assert report["identity_mismatches"] == identity_mismatches
    assert report["cases"][0]["identity_comparison"]["expected"] == expected_identity
    assert report["cases"][0]["identity_comparison"]["actual"] == actual_identity
    assert json.loads(capsys.readouterr().out)["identity_mismatches"] == identity_mismatches
