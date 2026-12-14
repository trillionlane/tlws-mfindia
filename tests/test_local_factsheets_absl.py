import json

import pytest

from mfdataindia.enrichment import local_factsheets_absl as absl
from mfdataindia.enrichment import local_factsheets as v1
from mfdataindia.review.policy import fingerprint


def _page(number, text):
    return {"page": number, "text": text, "text_hash": v1.digest(text.encode())}


def _pin(path, content):
    path.write_bytes(content)
    return {"path": str(path), "sha256": v1.digest(content), "bytes": len(content)}


def _detail(name, number):
    return (
        f"{name}\nType of Scheme: Synthetic test fund\nFund Details\n{name}\n"
        "Benchmark Name Test Benchmark\nNAV as on April 30, 2025\n"
        "AUM as on April 30, 2025 12,345.670 Cr\n"
        "AAUM as on April 30, 2025 99,999.99 Cr\n"
        "Regular Plan: BER 1.230%\nDirect Plan: BER 0.81%\nTER 8.00%\n"
        "Name of Fund Managers\nTest Manager\nTotal Experience\n"
        f"April 2025\n{number}\n"
    )


def _changes(name, number):
    return (
        "Major Changes w.r.t previous month –\n"
        "Changes in Risk-o-Meter of scheme\nScheme Riskometer High Very High\n"
        "Changes in Expense Ratio of the scheme\nChange in Previous Month Current Month\n"
        f"Direct 0.80% 0.81%\nRegular 1.25% 1.230%\n{name}\nApril 2025\n{number}\n"
    )


@pytest.fixture
def case(tmp_path, monkeypatch):
    original = _pin(tmp_path / "source.pdf", b"%PDF- synthetic decoder input")
    titles = [f"Aditya Birla Sun Life {label} Fund" for label in ("One", "Two", "Three")]
    contract = absl.composition()
    report_date = "2025-04-30"
    pages = {index: _page(index, "Deliberately unusable padding") for index in range(14, 22)}
    pairs = []
    for name, number in zip(titles, absl.DETAIL_PAGES, strict=True):
        pages[number] = _page(number, _detail(name, number))
        pages[number + 1] = _page(number + 1, _changes(name, number + 1))
        pairs.append(
            {
                "heading": name,
                "detail_page": number,
                "changes_page": number + 1,
                "detail_sha256": pages[number]["text_hash"],
                "changes_sha256": pages[number + 1]["text_hash"],
            }
        )
    history = {
        "source_hash": original["sha256"],
        "document_pages": 40,
        "extractor_version": "synthetic-historical",
        "pages": [
            _page(
                2,
                "INDEX\n"
                + "\n".join(f"{pair['heading'].upper()} {pair['detail_page']}" for pair in pairs),
            )
        ],
    }
    plan = {
        "version": absl.VERSION,
        "composition_sha256": contract["composition_sha256"],
        "original": original,
        "reporting_date": report_date,
        "document_pages": 40,
        "pairs": pairs,
    }
    calls = []

    def synthetic_extract(data, *, start, end):
        calls.append((v1.digest(data), start, end))
        body = {
            "source_hash": original["sha256"],
            "document_pages": 40,
            "extractor_version": contract["dependency"]["version"],
            "engine_hash": contract["decoder_engine_sha256"],
            "policy_hash": contract["decoder_policy_sha256"],
            "whole_document_coverage": False,
            "pages": list(pages.values()),
        }
        return {**body, "extraction_hash": fingerprint(body)}

    monkeypatch.setattr(absl.pdf_security_v3, "require_runtime", lambda: None)
    monkeypatch.setattr(absl.monthly_pdf, "extract", synthetic_extract)

    def plan_ref():
        plan["index"] = _pin(
            tmp_path / "index.json",
            v1.encoded({**history, "extraction_hash": fingerprint(history)}),
        )
        return _pin(tmp_path / "plan.json", v1.encoded(plan))

    return plan, history, pages, calls, plan_ref


def _load(output, name):
    return json.loads((output / name).read_bytes())


def test_complete_envelope_source_fields_and_create_only(case, tmp_path):
    plan, _, pages, calls, plan_ref = case
    output = tmp_path / "packet"
    ref = plan_ref()
    result = absl.run(ref, output)
    assert result["decoded_physical_pages"] == 8
    assert result["selected_detail_and_changes_pages"] == 6
    raw = _load(output, "raw-extraction.json")
    assert raw["pages"] == list(pages.values())
    assert raw["extraction_hash"] == fingerprint(
        {key: value for key, value in raw.items() if key != "extraction_hash"}
    )
    evidence = _load(output, "evidence.json")
    assert [
        num for num, role in evidence["page_roles"].items() if role == "UNSELECTED_PADDING"
    ] == ["16", "19"]
    assert len(evidence["selected_pairs"][0]["heading_occurrences"]["detail"]) == 2
    candidates = _load(output, "candidates.json")
    assert {row["source_scheme"] for row in candidates} == {p["heading"] for p in plan["pairs"][1:]}
    fields = {row["field"]: row for row in candidates}
    assert fields["aum"]["value"] == "12345.670"
    assert fields["aum"]["field_effective_date"] == "2025-04-30"
    assert fields["base_expense_ratio"]["value"] == "1.230"
    assert fields["base_expense_ratio"]["field_effective_date"] is None
    assert fields["base_expense_ratio"]["scope"] == "regular_plan"
    assert {"average_aum", "total_expense_ratio"} <= {
        row.get("field") for row in _load(output, "worklists.json")
    }
    assert all(row["canonical_identity"] == "UNRESOLVED" for row in candidates)
    old = fields["aum"]
    newer = {**old, "field_effective_date": "2025-05-31", "id": "newer"}
    assert v1.dated_latest([newer, old])[0]["candidate_ids"] == ["newer"]
    complete = _load(output, "COMPLETE.json")
    for name, pin in complete["outputs"].items():
        content = (output / name).read_bytes()
        assert pin == {"sha256": v1.digest(content), "bytes": len(content)}
    with pytest.raises(FileExistsError):
        absl.run(ref, output)
    assert calls == [(plan["original"]["sha256"], 14, 21)]


@pytest.mark.parametrize("kind", ["wrong_edition", "repeated_index", "wrong_decoder_pin", "bound"])
def test_predecode_stops(case, tmp_path, kind):
    plan, history, _, calls, plan_ref = case
    if kind == "wrong_edition":
        history["source_hash"] = "0" * 64
    elif kind == "repeated_index":
        p = history["pages"][0]
        history["pages"][0] = _page(2, p["text"] + "\n" + p["text"].splitlines()[2])
    elif kind == "wrong_decoder_pin":
        plan["composition_sha256"] = "0" * 64
    else:
        plan["document_pages"] = 401
    with pytest.raises(v1.Invalid):
        absl.run(plan_ref(), tmp_path / "packet")
    assert calls == []


@pytest.mark.parametrize(
    "kind", ["cross_fund", "swapped", "repeated_page", "conflicting_date", "drift"]
)
def test_invalid_pairs_preserve_raw_without_completion(case, tmp_path, kind):
    plan, _, pages, calls, plan_ref = case
    if kind == "cross_fund":
        pages[18] = _page(18, _changes(plan["pairs"][2]["heading"], 18))
    elif kind == "swapped":
        pages[18] = _page(18, pages[17]["text"])
    elif kind == "repeated_page":
        pages[18] = pages[17]
    elif kind == "conflicting_date":
        pages[17] = _page(17, pages[17]["text"].replace("AUM as on April 30", "AUM as on April 29"))
    else:
        pages[17] = _page(17, pages[17]["text"] + "unexpected text")
    if kind != "drift":
        plan["pairs"][1]["detail_sha256"] = pages[17]["text_hash"]
        plan["pairs"][1]["changes_sha256"] = pages[18]["text_hash"]
    output = tmp_path / "packet"
    with pytest.raises(v1.Invalid):
        absl.run(plan_ref(), output)
    assert len(calls) == 1
    assert (output / "raw-extraction.json").is_file()
    assert not (output / "COMPLETE.json").exists()


def test_missing_aum_date_and_ber_outside_table_remain_gaps(case, tmp_path):
    plan, _, pages, _, plan_ref = case
    pages[17] = _page(17, pages[17]["text"].replace("AUM as on April 30, 2025 ", "AUM "))
    pages[18] = _page(
        18, pages[18]["text"].replace("Changes in Expense Ratio of the scheme", "Other changes")
    )
    plan["pairs"][1]["detail_sha256"] = pages[17]["text_hash"]
    plan["pairs"][1]["changes_sha256"] = pages[18]["text_hash"]
    output = tmp_path / "packet"
    absl.run(plan_ref(), output)
    fields = {
        row["field"]
        for row in _load(output, "candidates.json")
        if row["source_scheme"] == plan["pairs"][1]["heading"]
    }
    assert "aum" not in fields
    assert "base_expense_ratio" not in fields


def test_decoder_guard_leaves_reserved_output(case, tmp_path, monkeypatch):
    _, _, _, _, plan_ref = case

    def refuse(*args, **kwargs):
        raise ValueError("monthly book extraction failed or exceeded bounds")

    monkeypatch.setattr(absl.monthly_pdf, "extract", refuse)
    output = tmp_path / "packet"
    ref = plan_ref()
    with pytest.raises(ValueError, match="exceeded bounds"):
        absl.run(ref, output)
    assert output.is_dir()
    with pytest.raises(FileExistsError):
        absl.run(ref, output)
