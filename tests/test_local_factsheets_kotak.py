"""Synthetic PDFs through both local CLIs and the isolated Kotak v4 decoder."""

import csv
import io
import json
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

import pytest
from mfdataindia.review.policy import fingerprint
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
from test_local_factsheets import SBI, dataset, ref, save

from mfdataindia.enrichment import kotak_book, layout_book_pdf_v4, pdf_security_v3
from mfdataindia.enrichment import local_factsheets as v1
from mfdataindia.enrichment import local_factsheets_kotak as intake

ROOT = Path(__file__).resolve().parents[1]
DATE = "Data as on 30th September, 2026"


def pdf(*pages):
    writer = PdfWriter()
    names = {
        "Type": "Font",
        "Subtype": "Type1",
        "BaseFont": "Courier",
        "Encoding": "WinAnsiEncoding",
    }
    font = DictionaryObject(
        {NameObject("/" + k): NameObject("/" + v) for k, v in names.items()}
    )
    resources = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
    )
    for lines in pages:
        page = writer.add_blank_page(width=800, height=800)
        page[NameObject("/Resources")] = resources
        content = []
        for n, line in enumerate(lines):
            for column, text in enumerate(line if isinstance(line, tuple) else (line,)):
                x = (36, 408)[column]
                literal = (
                    text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
                )
                content.append(
                    f"BT /F1 10 Tf 1 0 0 1 {x} {770 - n * 12} Tm ({literal}) Tj ET"
                )
        stream = DecodedStreamObject()
        stream.set_data("\n".join(content).encode())
        page.replace_contents(stream)
    result = io.BytesIO()
    writer.write(result)
    return result.getvalue()


def detail(heading, *, date=DATE, footnote=True):
    lines = [
        heading,
        "(ERSTWHILE KNOWN AS SYNTHETIC EARLIER NAME)",
        (date, "Issuer/Instrument"),
        "Fund Manager: Mr. Sample Person",
        "AAUM: ` 9,999.99 crs",
        "AUM: ` 1,234.50 crs",
        "Benchmark: Nifty 100 TRI",
        "Allotment Date: not reporting context",
        "Expense Ratio**",
        "Regular Plan: 1.2300%",
        "Direct Plan: 0.2500%",
        "The risk of the scheme is Very High",
    ]
    if footnote:
        lines += [
            "The expense ratio disclosed above represents the",
            "Base Expense Ratio (BER)",
        ]
    return lines


def inputs(folder, content, *, report_issuer=kotak_book.AMC):
    kotak = folder / "sample-kotak.pdf"
    register, base, plan = dataset(folder, extra=[(kotak, "monthly")])
    sbi = Path(plan["books"][0]["path"])
    sbi.write_bytes(pdf(SBI.splitlines()))
    kotak.write_bytes(content)
    books = json.loads(Path(register["path"]).read_bytes())
    books["files"][0].update(ref(sbi))
    books["files"][1].update(ref(kotak))
    report = Path(books["files"][2]["path"])
    with report.open() as stream:
        rows = list(csv.DictReader(stream))
    rows[1]["amc"] = report_issuer
    with report.open("w") as stream:
        writer = csv.DictWriter(stream, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
    books["files"][2].update(ref(report))
    register = save(Path(register["path"]), books)
    plan["books"][0]["sha256"] = ref(sbi)["sha256"]
    plan["books"][1].update(sha256=ref(kotak)["sha256"], issuer=kotak_book.AMC)
    plan["register_sha256"] = register["sha256"]
    base = save(Path(base["path"]), plan)
    overlay = {
        "version": intake.VERSION,
        "register_sha256": register["sha256"],
        "base_plan": base,
        "issuer": kotak_book.AMC,
        "profile": intake.PROFILE,
        "source": ref(kotak),
        "observed_on": "2026-12-13",
    }
    return register, save(folder / "overlay.json", overlay), overlay


def cli(register, plan, output, *, kotak=True):
    script = (
        "validate_local_factsheets_kotak.py"
        if kotak
        else "validate_local_factsheets.py"
    )
    command = [sys.executable, "-I", "-B", str(ROOT / "scripts" / script)]
    for name, value in [("register", register), ("plan", plan)]:
        command.extend(
            [
                f"--{name}",
                value["path"],
                f"--{name}-sha256",
                value["sha256"],
                f"--{name}-bytes",
                str(value["bytes"]),
            ]
        )
    return subprocess.run(
        [*command, "--output", str(output)],
        capture_output=True,
        timeout=30,
        check=False,
    )


def decoded(output, name):
    return json.loads((output / name).read_bytes())


@pytest.mark.skipif(version("pypdf") != "6.21.4", reason="retained Kotak v4 decoder requires old pinned PDF image")
def test_actual_cli_decoder_selection_output_and_frozen_v1_bytes(tmp_path):
    raw = pdf(
        [DATE],
        detail("KOTAK SAMPLE ONE"),
        ["KOTAK INDEX ONLY", DATE],
        detail("KOTAK SAMPLE TWO", date="Data as on 31st August, 2026"),
        detail("KOTAK SAMPLE THREE", footnote=False),
        detail("KOTAK UNSELECTED VALUE RICH PAGE"),
    )
    register, plan, overlay = inputs(tmp_path, raw)
    before, after, out, replay = (
        tmp_path / name for name in ("old", "old-replay", "new", "new-replay")
    )
    for command in [
        (register, overlay["base_plan"], before, False),
        (register, plan, out, True),
        (register, plan, replay, True),
        (register, overlay["base_plan"], after, False),
    ]:
        r, p, target, kotak = command
        result = cli(r, p, target, kotak=kotak)
        assert result.returncode == 0, result.stderr

    def files(folder):
        return {p.name: p.read_bytes() for p in folder.iterdir()}

    assert files(before) == files(after)
    assert files(out) == files(replay)
    assert cli(register, plan, out).returncode != 0
    manifest = decoded(out, "manifest.json")
    old = decoded(before, "manifest.json")
    row, unchanged = manifest["books"]
    assert unchanged == old["books"][1]
    assert (
        row["v1_state"] == old["books"][0]["state"] == "UNSUPPORTED_PROFILE_NOT_DECODED"
    )
    assert row["profile"] == intake.PROFILE and row["state"] == intake.SELECTED
    assert row["actual_source_reporting_date"] == "2026-09-30"
    assert [page["page"] for page in row["selected_pages"]] == [2, 4, 5]
    assert (
        row["unselected_supported_pages"] == 1 and row["unselected_physical_pages"] == 3
    )
    assert row["selected_pages"][0]["raw_source_heading"] == "KOTAK SAMPLE ONE"
    assert row["selected_pages"][0]["normalized_aliases"] == ["synthetic earlier name"]
    assert row["selected_pages"][1]["same_detail_reporting_dates"] == ["2026-08-31"]
    original = decoded(before, "candidates.json")
    candidates = decoded(out, "candidates.json")
    assert original and candidates[: len(original)] == original
    candidates = candidates[len(original) :]
    assert all(c["pages"][0]["page"] in {2, 5} for c in candidates)
    assert {c["field"] for c in candidates} == set(kotak_book.FIELDS)
    assert all(
        c["canonical_identity"] == "UNRESOLVED" and not c["publication_allowed"]
        for c in candidates
    )
    assert all(
        (c["field_effective_date"] == "2026-09-30") == (c["field"] == "aum")
        for c in candidates
    )
    assert all(
        c["field_effective_date"] is None for c in candidates if c["field"] != "aum"
    )
    aum = next(c for c in candidates if c["field"] == "aum")
    assert (aum["value"], aum["unit"], aum["raw_witness"]) == (
        "1234.50",
        "INR_crore",
        "1,234.50",
    )
    (ber,) = [c for c in candidates if c["field"] == "base_expense_ratio"]
    assert (
        ber["value"] == "1.2300"
        and ber["unit"] == "percent"
        and ber["scope"] == "regular_plan"
    )
    assert "Base Expense Ratio (BER)" in ber["ber_footnote"]
    assert all(
        c["composition_sha256"] == manifest["composition"]["composition_sha256"]
        for c in candidates
    )
    gaps = [
        g
        for g in decoded(out, "worklists.json")
        if g.get("pages") and g["issuer"] == kotak_book.AMC
    ]
    assert (
        sum(g["reason"] == "same_fund_reporting_context_unavailable" for g in gaps) == 6
    )
    assert sum(g["field"] == "total_expense_ratio" for g in gaps) == 3
    assert any(
        g["field"] == "base_expense_ratio" and g["pages"][0]["page"] == 5 for g in gaps
    )
    summary = decoded(out, "summary.json")
    assert summary["books"] == 2 and summary["kotak_field_gaps"] == len(gaps)
    assert summary["accepted_head_comparison"].startswith("UNAVAILABLE")
    receipt = decoded(out, "COMPLETE.json")
    assert receipt["version"] == intake.VERSION and not receipt["publication_allowed"]
    assert receipt["outputs"] == {
        name: {key: ref(out / name)[key] for key in ("bytes", "sha256")}
        for name in intake.OUTPUTS
    }
    assert Path(overlay["source"]["path"]).read_bytes() == raw


@pytest.mark.parametrize(
    "change", ["source", "profile", "issuer", "register", "base_plan"]
)
def test_wrong_overlays_never_dispatch_kotak_decoder(tmp_path, monkeypatch, change):
    register, plan, overlay = inputs(tmp_path, pdf([DATE]))
    changes = {
        "source": {**overlay["source"], "sha256": "0" * 64},
        "profile": "UTI",
        "issuer": "Wrong issuer",
        "register_sha256": "0" * 64,
        "base_plan": {**overlay["base_plan"], "sha256": "0" * 64},
    }
    key = "register_sha256" if change == "register" else change
    monkeypatch.setattr(
        layout_book_pdf_v4,
        "extract",
        lambda *a, **k: pytest.fail("Kotak decoder spawned"),
    )
    with pytest.raises(v1.Invalid):
        intake.prepare(
            register, save(Path(plan["path"]), {**overlay, key: changes[key]})
        )


@pytest.mark.parametrize(
    ("fault", "state"),
    [
        ("drift", "DRIFT"),
        ("oversize", "KOTAK_V4_DECODER_BYTE_BOUND"),
        ("wrong issuer claim", "KOTAK_REPORT_ISSUER_MISSING_OR_AMBIGUOUS"),
        ("too many pages", "KOTAK_V4_BOUNDED_DECODER_FAILURE"),
        ("runtime", "KOTAK_V4_BOUNDED_DECODER_FAILURE"),
        pytest.param("ambiguous date", "KOTAK_FIRST_PAGE_REPORTING_DATE_UNAVAILABLE",
                     marks=pytest.mark.skipif(version("pypdf") != "6.21.4", reason="retained Kotak v4 decoder unavailable")),
        pytest.param("only non-detail", "KOTAK_NO_SUPPORTED_DETAIL",
                     marks=pytest.mark.skipif(version("pypdf") != "6.21.4", reason="retained Kotak v4 decoder unavailable")),
    ],
)
def test_fail_closed_book_dispositions(tmp_path, monkeypatch, fault, state):
    content = {
        "too many pages": lambda: pdf(*([[]] * 401)),
        "oversize": lambda: b"%PDF-" + bytes(32 * 1024 * 1024),
        "ambiguous date": lambda: pdf([DATE, "Data as on 31st August, 2026"]),
    }.get(fault, lambda: pdf([DATE]))()
    issuer = "Other issuer" if fault == "wrong issuer claim" else kotak_book.AMC
    register, plan, overlay = inputs(tmp_path, content, report_issuer=issuer)
    if fault == "drift":
        Path(overlay["source"]["path"]).write_bytes(b"%PDF-different bytes")
    if fault == "runtime":
        monkeypatch.setattr(pdf_security_v3, "version", lambda _: "0.0.0")
    if fault in {"drift", "oversize", "wrong issuer claim"}:
        monkeypatch.setattr(
            layout_book_pdf_v4,
            "extract",
            lambda *a, **k: pytest.fail("decoder spawned"),
        )
    result = intake.prepare(register, plan)
    assert result["summary.json"]["kotak_state"] == state
    assert result["summary.json"]["kotak_candidates"] == 0
    assert result["summary.json"]["books"] == 2


def test_bad_text_hash_and_failed_receipt_link(tmp_path, monkeypatch):
    register, plan, _ = inputs(tmp_path, pdf([DATE]))
    extract = layout_book_pdf_v4.extract

    def bad(*args, **kwargs):
        extraction = extract(*args, **kwargs)
        extraction["pages"][0]["text_hash"] = "0" * 64
        extraction.pop("extraction_hash")
        return {**extraction, "extraction_hash": fingerprint(extraction)}

    monkeypatch.setattr(layout_book_pdf_v4, "extract", bad)
    result = intake.prepare(register, plan)
    assert result["summary.json"]["kotak_state"] == "KOTAK_V4_BOUNDED_DECODER_FAILURE"

    def link_failure(*_):
        raise OSError("synthetic receipt link failure")

    with monkeypatch.context() as patch:
        patch.setattr(intake.os, "link", link_failure)
        with pytest.raises(OSError, match="receipt link failure"):
            intake.write_outputs(result, tmp_path / "partial")
    assert not (tmp_path / "partial/COMPLETE.json").exists()
    with pytest.raises(FileExistsError):
        intake.write_outputs(result, tmp_path / "partial")


@pytest.mark.skipif(
    sys.platform != "linux", reason="RLIMIT_AS is enforced only on Linux"
)
@pytest.mark.skipif(
    version("pypdf") != pdf_security_v3.PYPDF_VERSION,
    reason="retained Kotak RLIMIT proof requires its exact reviewed runtime",
)
def test_actual_kotak_worker_sets_native_linux_address_space_limit():
    program = """
import resource, sys
from mfdataindia.enrichment._layout_book_pdf_worker_v4 import main
original = resource.setrlimit
seen = []
def record(kind, limits):
    original(kind, limits)
    if kind == resource.RLIMIT_AS:
        seen.append(resource.getrlimit(kind))
resource.setrlimit = record
sys.argv = ['', 'kotak']
main()
assert seen == [(1024**3, 1024**3)]
"""
    result = subprocess.run(
        [sys.executable, "-I", "-c", program],
        input=pdf([DATE]),
        capture_output=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["document_pages"] == 1


@pytest.mark.skipif(
    version("pypdf") == pdf_security_v3.PYPDF_VERSION,
    reason="different-runtime rejection applies only outside retained runtime",
)
def test_actual_kotak_worker_rejects_unallocated_runtime_before_limits():
    program = """
import resource, sys
from mfdataindia.enrichment._layout_book_pdf_worker_v4 import main
seen = []
resource.setrlimit = lambda *args: seen.append(args)
sys.argv = ['', 'kotak']
try:
    main()
except ValueError as error:
    assert str(error) == 'exact reviewed patched pypdf runtime required'
    assert seen == []
    print('RETAINED_RUNTIME_REJECTED_BEFORE_LIMITS')
else:
    raise AssertionError('unallocated runtime accepted')
"""
    result = subprocess.run(
        [sys.executable, "-I", "-c", program],
        input=pdf([DATE]), capture_output=True, timeout=10, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == b"RETAINED_RUNTIME_REJECTED_BEFORE_LIMITS"
