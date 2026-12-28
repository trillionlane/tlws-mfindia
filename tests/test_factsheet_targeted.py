import hashlib
import json
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from mfdataindia.enrichment import factsheet_targeted as targeted
from mfdataindia.enrichment import factsheet_vertex as vertex
from mfdataindia.enrichment import monthly_pdf, pdf_security_v3
from mfdataindia.enrichment.factsheet_vertex_run import FileLedger, reviewed_profile
from mfdataindia.review.policy import fingerprint

HEADING = "Synthetic Flexi Fund"
AUM = "AUM as on 30th Nov. 2098: " + chr(96) + " 568.35 crore"


@pytest.fixture(autouse=True)
def retained_pdf_contract(monkeypatch):
    # These tests pass synthetic v3 receipts through the old candidate schema.
    # They do not execute a 6.21.4 worker or admit it on the installed runtime.
    monkeypatch.setattr(pdf_security_v3, "version", lambda _: "6.21.4")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def source(text, metric, **overrides):
    decoder = Path(monthly_pdf.__file__)
    raw = {
        "source_hash": "1" * 64,
        "policy_hash": fingerprint(monthly_pdf.policy()),
        "extractor_version": pdf_security_v3.dependency_contract()["version"],
        "engine_hash": digest(
            decoder.read_bytes() + decoder.with_name("_monthly_pdf_worker.py").read_bytes()
        ),
        "document_pages": 8,
        "whole_document_coverage": False,
        "pages": [{"page": 3, "text": text, "text_hash": digest(text.encode())}],
    }
    receipt = vertex.canonical({**raw, "extraction_hash": fingerprint(raw)})
    return {
        "source_sha256": raw["source_hash"],
        "extraction_sha256": digest(receipt),
        "text_sha256": raw["pages"][0]["text_hash"],
        "physical_page": 3,
        "source_heading": HEADING,
        "heading_line": 1,
        "first_line": 1,
        "last_line": len(text.splitlines()),
        "requested_field": metric,
        **overrides,
    }, receipt


def prepare(text, metric="closing_aum", **overrides):
    question, receipt = source(text, metric, **overrides)
    raw = vertex.canonical(question)
    return targeted.prepare_question(raw, receipt, reviewed_question_sha256=digest(raw))


def span(case, start, end=None):
    return {"first_id": case.line_ids[start - 1], "last_id": case.line_ids[(end or start) - 1]}


def reply(case, **fields):
    return {
        "question_id": case.question_id,
        "source_heading": case.question.source_heading,
        "requested_field": case.question.requested_field,
        "status": "candidate",
        **fields,
    }


def compare(case, result):
    return targeted.compare_reply(case, vertex.canonical(result))


@pytest.fixture
def union_like():
    case = prepare(HEADING + "\nAAUM as on Nov. 2098: 13.00 crore\n" + AUM)
    response = reply(
        case,
        raw_value=chr(96) + " 568.35 crore",
        value="568.35",
        unit="crore",
        currency_marker=chr(96),
        field_effective_date="2098-11-30",
        value_span=span(case, 3),
    )
    return case, response


def test_raw_union_currency_with_explicit_date(union_like):
    case, response = union_like
    result = compare(case, response)
    assert result["status"] == "source_candidate"
    assert result["value"] == "568.35"
    assert result["field_effective_date"] == "2098-11-30"
    assert result["printed_field_date"] == "30th Nov. 2098"
    assert result["report_date"] is None
    assert result["currency_marker"] == chr(96)
    assert result["normalized_currency"] is None and result["currency_unresolved"]
    assert result["evidence"]["page"] == 3
    assert result["evidence"]["quote"] == AUM
    assert result["canonical_identity"] == "UNRESOLVED"
    assert not result["facts_accepted"] and not result["publication_allowed"]


def test_helios_context_date_remains_separate():
    case = prepare(
        HEADING + "\nProduct Labelling Data as on November 30, 2098\nAUM: ₹  104.23 Crores"
    )
    response = reply(
        case,
        raw_value="₹  104.23 Crores",
        value="104.23",
        unit="Crores",
        currency_marker="₹",
        report_date="2098-11-30",
        report_span=span(case, 2),
        value_span=span(case, 3),
    )
    result = compare(case, response)
    assert result["status"] == "source_candidate"
    assert result["normalized_currency"] == "INR"
    assert result["field_effective_date"] is None
    assert result["report_date"] == "2098-11-30"
    assert result["date_basis"] == "report_context_only"
    assert compare(case, {**response, "field_effective_date": "2098-11-30"})["status"] == "held"
    assert compare(case, {**response, "report_date": "2098-11-29"})["status"] == "held"


def test_benchmark_complete_wrap_and_tight_colon():
    case = prepare(
        HEADING + "\nBenchmark Name: Synthetic Total Return Index\n(TRI)\nFund Details",
        "primary_benchmark",
    )
    response = reply(
        case,
        raw_value="Synthetic Total Return Index\n(TRI)",
        value="Synthetic Total Return Index (TRI)",
        unit="name",
        value_span=span(case, 2, 3),
    )
    assert compare(case, response)["value"] == "Synthetic Total Return Index (TRI)"
    response.update(
        raw_value="Synthetic Total Return Index",
        value="Synthetic Total Return Index",
        value_span=span(case, 2),
    )
    assert compare(case, response)["status"] == "held"

    tight = prepare(HEADING + "\nBenchmark Index :Synthetic TRI", "primary_benchmark")
    assert (
        compare(
            tight,
            reply(
                tight,
                raw_value="Synthetic TRI",
                value="Synthetic TRI",
                unit="name",
                value_span=span(tight, 2),
            ),
        )["status"]
        == "source_candidate"
    )


@pytest.mark.parametrize(
    ("key", "value", "reason"),
    [
        ("requested_field", "primary_benchmark", "WRONG_TARGET"),
        ("source_heading", "Other Fund", "WRONG_TARGET"),
        ("question_id", "q_" + "f" * 64, "WRONG_TARGET"),
        (
            "value_span",
            {"first_id": "sp1_" + "f" * 64, "last_id": "sp1_" + "f" * 64},
            "SOURCE_SUPPORT_DIFFERS",
        ),
        ("plan", "REGULAR", "SOURCE_SUPPORT_DIFFERS"),
        ("option", "GROWTH", "SOURCE_SUPPORT_DIFFERS"),
        ("unit", "percent", "SOURCE_SUPPORT_DIFFERS"),
        ("currency_marker", "₹", "SOURCE_SUPPORT_DIFFERS"),
        ("value", "5.6835e2", "SOURCE_SUPPORT_DIFFERS"),
        ("value", 568.35, "REPLY_INVALID"),
        ("raw_value", "568.35", "SOURCE_SUPPORT_DIFFERS"),
        ("field_effective_date", "2098-11-31", "REPLY_INVALID"),
        ("field_effective_date", None, "SOURCE_SUPPORT_DIFFERS"),
        ("reason", "UNSUPPORTED", "SOURCE_SUPPORT_DIFFERS"),
        ("canonical_code", "100001", "REPLY_INVALID"),
    ],
)
def test_wrong_or_unsupported_candidate(union_like, key, value, reason):
    case, response = union_like
    result = compare(case, {**response, key: value})
    assert result["status"] == "held"
    assert result["reason"] == reason
    assert not result["retry_allowed"]


def test_associations_require_exact_label_and_scope(union_like):
    case, response = union_like
    assert compare(case, {**response, "value_span": span(case, 2)})["status"] == "held"
    assert compare(case, {**response, "value_span": span(case, 3, 2)})["status"] == "held"

    detached = prepare(HEADING + "\nAUM as on 30th Nov. 2098:\nAAUM as on Nov. 2098:\n568.35 crore")
    assert (
        compare(
            detached,
            reply(
                detached,
                raw_value="568.35 crore",
                value="568.35",
                unit="crore",
                field_effective_date="2098-11-30",
                value_span=span(detached, 2, 4),
            ),
        )["status"]
        == "held"
    )
    scoped = prepare(HEADING + "\nAUM (Direct Plan - Growth): INR 45.20 Cr")
    facts = reply(
        scoped,
        raw_value="INR 45.20 Cr",
        value="45.20",
        unit="Cr",
        currency_marker="INR",
        value_span=span(scoped, 2),
        plan="DIRECT",
        option="GROWTH",
    )
    assert compare(scoped, facts)["status"] == "source_candidate"
    assert compare(scoped, {**facts, "plan": "REGULAR"})["status"] == "held"


def test_distinct_omitted_unavailable_and_conflict(union_like):
    case, response = union_like
    assert targeted.compare_reply(case, None)["reason"] == "MODEL_OMITTED"
    assert compare(case, {})["reason"] == "MODEL_OMITTED"
    assert (
        compare(case, reply(case, status="unavailable", reason="MISSING"))["status"]
        == "unavailable"
    )
    assert compare(case, reply(case, status="conflict", reason="AMBIGUOUS"))["status"] == "conflict"
    assert compare(case, {**response, "status": "conflict", "reason": "AMBIGUOUS"})["reason"] == (
        "INCONSISTENT_REPLY"
    )
    assert compare(case, [response, response])["reason"] == "REPLY_INVALID"
    duplicate = vertex.canonical(response)[:-1] + b',"value":"568.35"}'
    assert targeted.compare_reply(case, duplicate)["reason"] == "REPLY_INVALID"
    assert targeted.compare_reply(case, b" " * (vertex.MAX_RESPONSE + 1))["reason"] == (
        "REPLY_BOUND_OR_TYPE"
    )


def test_request_closes_leakage_and_uses_fixed_budget(union_like):
    case, _ = union_like
    wire = json.loads(case.request)
    context = json.loads(wire["contents"][0]["parts"][0]["text"])
    assert set(context) == {
        "format",
        "question_id",
        "source_heading",
        "requested_field",
        "physical_page",
        "lines",
    }
    assert all(set(line) == {"id", "text"} for line in context["lines"])
    assert wire["generationConfig"]["maxOutputTokens"] == 2048
    assert "tools" not in wire
    assert b'"oracle"' not in case.request and b'"variant"' not in case.request
    assert b'"baseline"' not in case.request and b'"catalogue"' not in case.request
    for extra in ("oracle", "baseline", "catalogue", "variant"):
        with pytest.raises(ValueError):
            prepare(HEADING + "\n" + AUM, **{extra: "hidden answer"})


def test_pins_section_scope_and_text_bound():
    text = HEADING + "\n" + AUM
    question, extraction = source(text, "closing_aum")
    raw = vertex.canonical(question)
    with pytest.raises(ValueError, match="reviewed question"):
        targeted.prepare_question(raw, extraction, reviewed_question_sha256="0" * 64)
    with pytest.raises(ValueError, match="extraction pin"):
        targeted.prepare_question(raw, extraction + b" ", reviewed_question_sha256=digest(raw))
    with pytest.raises(ValueError, match="physical page"):
        prepare(text, physical_page=4)
    with pytest.raises(ValueError, match="heading"):
        prepare(text, first_line=2)
    with pytest.raises(ValueError, match="page budget"):
        prepare(HEADING + "\n" + "x" * vertex.MAX_PAGE_TEXT)


@pytest.mark.parametrize(
    "usage", [(32769, 300, 100, 0), (3, 32769, 20, 0), (3, 400, 2000, 49), (True, 1, 0, 0)]
)
def test_budget(usage):
    targeted.validate_usage(32768, 32768, 2000, 48)
    with pytest.raises(ValueError, match="token bounds"):
        targeted.validate_usage(*usage)


def test_immutable_repeat_and_legacy_reservation(union_like, tmp_path):
    case, response = union_like
    original_request = case.request
    first = compare(case, response)
    assert compare(case, {**response, "value": "0"})["status"] == "held"
    assert compare(case, response) == first
    assert case.request == original_request
    with pytest.raises(FrozenInstanceError):
        case.request = b"changed"
    ledger = FileLedger(tmp_path)
    ledger.create("operation.json", {"question_id": case.question_id})
    with pytest.raises(FileExistsError):
        ledger.create("operation.json", {"question_id": case.question_id})
    assert reviewed_profile("legacy") is vertex
