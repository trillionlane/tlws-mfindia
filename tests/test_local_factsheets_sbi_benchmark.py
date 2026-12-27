"""Provider-free source, label and output checks with synthetic retained receipts."""

import csv
import json
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

import pytest
from mfdataindia.review.policy import fingerprint

from mfdataindia.enrichment import local_factsheets as v1
from mfdataindia.enrichment import local_factsheets_sbi_benchmark as benchmark
from mfdataindia.enrichment import monthly_pdf, pdf_security_v3

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts/validate_local_sbi_benchmark.py"
PREDECESSOR = "Date of Inception / :\nAllotment\n05/01/2001\n"
OBJECTIVE = "Investment Objective: synthetic fund"
PERFORMANCE = "Past Performance is not an indicator or guarantee of future results"
INLINE = "Benchmark Index :EXAMPLE BROAD (TRI)"
WRAPPED = "Benchmark Index :EXAMPLE MULTICAP\n40:35:25 TRI"
DATE = "2025-02-28"


@pytest.fixture(autouse=True)
def retained_synthetic_receipt_contract(monkeypatch):
    # These tests use synthetic already-decoded v3 receipts, never a PDF worker.
    monkeypatch.setattr(pdf_security_v3, "version", lambda _: "6.21.4")


def ref(path):
    raw = path.read_bytes()
    return {"path": str(path), "bytes": len(raw), "sha256": v1.digest(raw)}


def save(path, value):
    path.write_bytes(v1.encoded(value))
    return ref(path)


def detail(printed, heading, block=INLINE + "\n" + OBJECTIVE):
    return (
        f"{printed:02d}\n{heading}\nType of Scheme: Synthetic test only\n"
        "AUM as on 28/02/2025: `\nAAUM as on 28/02/2025: `\n"
        "100.10 Cr\n90.10 Cr\nTER BER\nRegular\nDirect\n1.61% 1.01%\n0.61% 0.21%\n"
        + PREDECESSOR
        + block
        + "\nFund Details\nRegular Plan Direct Plan Benchmark: UNRELATED TRI"
    )


def support(printed, heading, suffix=""):
    return f"{printed:02d}\nMajor Changes w.r.t previous month –\n{heading}\n{suffix}"


def extraction(sha, start, texts, contract, **changes):
    body = {
        "source_hash": sha,
        "document_pages": 24,
        "whole_document_coverage": False,
        "policy_hash": contract["decoder_policy_sha256"],
        "engine_hash": contract["decoder_engine_sha256"],
        "extractor_version": pdf_security_v3.PYPDF_VERSION,
        "pages": [
            {"page": n, "text": text, "text_hash": v1.digest(text.encode())}
            for n, text in enumerate(texts, start)
        ],
        **changes,
    }
    return {**body, "extraction_hash": fingerprint(body)}


def dataset(folder, *, first=INLINE + "\n" + OBJECTIVE, new_support=None):
    original = folder / "synthetic.pdf"
    original.write_bytes(b"%PDF- synthetic original receipt")
    source = ref(original)
    report = folder / "report.csv"
    claim = {
        "amc": "SBI Mutual Fund",
        "file": str(original),
        "edition_month": "synthetic",
        "as_on_date": DATE,
        "coverage": "partial",
        "validation": "valid",
        "parts": "retained fixture",
    }
    with report.open("w") as stream:
        writer = csv.DictWriter(stream, fieldnames=claim)
        writer.writeheader()
        writer.writerow(claim)
    report_record = {
        **ref(report),
        "dataset": "FACTSHEETS",
        "relative_path": "reports/synthetic.csv",
    }
    register = save(
        folder / "register.json",
        {
            "files": [
                {**source, "dataset": "FACTSHEETS"},
                report_record,
            ]
        },
    )
    contract = benchmark.implementation(CLI)
    names = [
        "SBI TEST FIRST FUND",
        "SBI TEST SECOND FUND",
        "SBI TEST THIRD FUND",
        "SBI TEST FOURTH FUND",
    ]
    old = extraction(
        source["sha256"],
        6,
        [
            detail(4, names[0], first),
            support(5, names[0]),
            detail(6, names[1]),
            support(7, names[1]),
        ],
        contract,
    )
    new = extraction(
        source["sha256"],
        10,
        [
            detail(8, names[2]),
            new_support if new_support is not None else support(9, names[2]),
            detail(10, names[3], WRAPPED + "\n" + PERFORMANCE),
            support(11, names[3]),
        ],
        contract,
    )
    receipt_refs = [save(folder / "old.json", old), save(folder / "new.json", new)]
    assessment = folder / "assessment.txt"
    assessment.write_text("Synthetic retained assessment")
    book = {
        "path": str(original),
        "sha256": source["sha256"],
        "issuer": "SBI Mutual Fund",
        "profile": "SBI",
        "windows": [[6, 9]],
        "document_kind": "monthly",
        "prior_assessment": "Synthetic selection",
    }
    old_plan = save(
        folder / "v1-plan.json",
        {
            "version": v1.VERSION,
            "register_sha256": register["sha256"],
            "evidence": [ref(assessment)],
            "books": [book],
        },
    )
    manifest = save(
        folder / "v1-manifest.json",
        {
            "version": v1.VERSION,
            "register": register,
            "report": report_record,
            "plan": old_plan,
            "evidence": [ref(assessment)],
            "implementation_sha256": contract["helper_sha256"][v1.__name__],
            "dependency_contract": pdf_security_v3.dependency_contract(),
            "parser_hashes": {
                "SBI": contract["helper_sha256"][benchmark.sbi_book.__name__]
            },
            "books": [
                {
                    **book,
                    "bytes": source["bytes"],
                    "observed_sha256": source["sha256"],
                    "observed_bytes": source["bytes"],
                    "report_claims": [claim],
                }
            ],
        },
    )
    evidence = save(
        folder / "v1-evidence.json",
        [{"book_sha256": source["sha256"], "extraction": old}],
    )
    outputs = {key: {"bytes": 1, "sha256": "0" * 64} for key in benchmark.V1_OUTPUTS}
    for key, file in [("manifest.json", manifest), ("evidence.json", evidence)]:
        outputs[key] = {k: file[k] for k in ("bytes", "sha256")}
    completed = save(
        folder / "v1-COMPLETE.json",
        {
            "version": v1.VERSION,
            "complete": True,
            "publication_allowed": False,
            "outputs": outputs,
        },
    )
    index = save(
        folder / "index.json",
        {
            "pdfs": [
                {
                    **source,
                    "pages": 24,
                    "first_two_pages_text": [
                        "cover",
                        "INDEX\nCategory Scheme Name No.\n"
                        + "\n".join(
                            f"Synthetic SBI {name.removeprefix('SBI ').title()} {p:02d}"
                            for name, p in zip(names, (4, 6, 8, 10), strict=True)
                        ),
                    ],
                }
            ]
        },
    )
    details = []
    for i, x in enumerate((old, new)):
        for j in (0, 2):
            page, changes = x["pages"][j : j + 2]
            details.append(
                {
                    "extraction": i,
                    "heading": names[2 * i + j // 2],
                    "page": page["page"],
                    "text_hash": page["text_hash"],
                    "support": None
                    if i == 0
                    else {k: changes[k] for k in ("page", "text_hash")},
                }
            )
    plan = {
        "version": benchmark.VERSION,
        "issuer": "SBI Mutual Fund",
        "profile": "SBI",
        "register": register,
        "original": source,
        "index": index,
        "extractions": receipt_refs,
        "lineage": {"receipt": completed, "manifest": manifest, "evidence": evidence},
        "details": details,
    }
    return plan, save(folder / "plan.json", plan)


def run_cli(plan, output):
    return subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            str(CLI),
            "--plan",
            plan["path"],
            "--plan-bytes",
            str(plan["bytes"]),
            "--plan-sha256",
            plan["sha256"],
            "--output",
            str(output),
        ],
        capture_output=True,
        timeout=20,
        check=False,
    )


def load(path):
    return json.loads(Path(path).read_bytes())


@pytest.mark.skipif(version("pypdf") != "6.21.4", reason="retained CLI is tied to the old pinned PDF image")
def test_actual_cli_preserves_occurrences_and_writes_deterministic_supplement(tmp_path):
    _, plan = dataset(tmp_path)
    before = {path: ref(path) for path in tmp_path.iterdir()}
    first, second = tmp_path / "first", tmp_path / "second"
    for output in (first, second):
        result = run_cli(plan, output)
        assert result.returncode == 0, result.stderr
        assert json.loads(result.stdout)["source_candidates"] == 4
    assert {p.name: p.read_bytes() for p in first.iterdir()} == {
        p.name: p.read_bytes() for p in second.iterdir()
    }
    assert all(ref(path) == old for path, old in before.items())
    rows = load(first / "benchmark-observations.json")
    assert [row["requested"]["page"] for row in rows] == [6, 8, 10, 12]
    assert [row["value"] for row in rows] == ["EXAMPLE BROAD (TRI)"] * 3 + [
        "EXAMPLE MULTICAP 40:35:25 TRI"
    ]
    assert len({row["id"] for row in rows}) == len(rows)
    assert all(
        row["field"] == "benchmark_name"
        and row["scope"] == "fund"
        and row["unit"] == "name"
        for row in rows
    )
    assert all(
        row["disclosure_as_of"] == DATE and row["field_effective_date"] is None
        for row in rows
    )
    assert all(
        row["canonical_identity"] == "UNRESOLVED"
        and row["official_series"] is None
        and not row["publication_allowed"]
        for row in rows
    )
    assert (
        rows[-1]["primary_witnesses"]["label_and_value"][1]["literal"] == "40:35:25 TRI"
    )
    assert rows[-1]["support_witnesses"]["index"]["printed"] == 10
    receipt = load(first / "COMPLETE.json")
    assert (
        receipt["version"] == benchmark.VERSION
        and receipt["complete"]
        and not receipt["publication_allowed"]
    )
    assert receipt["outputs"] == {
        name: {k: ref(first / name)[k] for k in ("bytes", "sha256")}
        for name in benchmark.OUTPUTS
    }
    assert run_cli(plan, first).returncode != 0


@pytest.mark.parametrize(
    ("fragment", "status"),
    [
        (INLINE + "\n" + OBJECTIVE, None),
        (WRAPPED + "\n" + PERFORMANCE, None),
        ("Benchmark Index :SAMPLE-NAME & SMALL (TRI)\n" + OBJECTIVE, None),
        (INLINE + "\n" + OBJECTIVE + "\n" + INLINE, "competing_primary_labels"),
        (
            INLINE + "\n" + OBJECTIVE + "\nBENCHMARK INDEX :CONFLICT TRI",
            "competing_primary_labels",
        ),
        (
            INLINE + "\n" + OBJECTIVE + "\nBenchmark Index malformed",
            "competing_primary_labels",
        ),
        ("Benchmark Index: \n" + OBJECTIVE, "primary_label_malformed"),
        (
            "Regular Plan Direct Plan Benchmark: EXAMPLE TRI",
            "primary_label_unavailable",
        ),
        (
            "Benchmark Index :EXAMPLE TRI\nUnknown",
            "primary_section_boundary_unavailable",
        ),
        (INLINE + "\n\n" + OBJECTIVE, "primary_section_boundary_unavailable"),
        (
            WRAPPED + "\nTHIRD LINE\n" + PERFORMANCE,
            "primary_section_boundary_unavailable",
        ),
        (
            "Benchmark Index :EXAMPLE BASE\nnot a ratio\n" + OBJECTIVE,
            "primary_continuation_unsupported",
        ),
        (
            "Benchmark Index :EXAMPLE:SERIES TRI\n" + OBJECTIVE,
            "primary_value_shape_unsupported",
        ),
        ("Benchmark Index :" + "X" * 255 + " TRI\n" + OBJECTIVE, "primary_value_bound"),
    ],
)
def test_lexical_primary_and_section_boundaries(fragment, status):
    value, reason, witnesses = benchmark.primary_span(PREDECESSOR + fragment)
    assert reason == status
    if status is None:
        assert value and witnesses["terminator"]["literal"] in {OBJECTIVE, PERFORMANCE}
    else:
        assert value is None


def test_chart_location_and_optional_predecessor_marker():
    assert (
        benchmark.primary_span(INLINE + "\n" + PERFORMANCE)[1]
        == "primary_layout_witness_unavailable"
    )
    text = (
        PREDECESSOR.replace("05/01/2001", "NAV :\n05/01/2001")
        + INLINE
        + "\n"
        + PERFORMANCE
    )
    value, reason, evidence = benchmark.primary_span(text)
    assert value == "EXAMPLE BROAD (TRI)" and reason is None
    assert evidence["predecessor"][2]["literal"] == "NAV :"


@pytest.mark.parametrize(
    "fault",
    [
        "profile",
        "issuer",
        "original",
        "oversized",
        "register",
        "v1-receipt",
        "v1-report-record",
        "dependency",
        "policy",
        "ordinal",
        "text-hash",
        "false-authority",
        "self-hash",
        "combined-page-bound",
        "too-many-details",
    ],
)
def test_malformed_or_drifted_source_has_no_output(tmp_path, fault):
    plan, plan_ref = dataset(tmp_path)
    if fault == "profile":
        plan["profile"] = "KOTAK"
    elif fault == "issuer":
        plan["issuer"] = "Unreviewed issuer"
    elif fault == "original":
        Path(plan["original"]["path"]).write_bytes(b"%PDF-drifted")
    elif fault == "oversized":
        path = Path(plan["index"]["path"])
        path.write_bytes(b" " * (v1.METADATA_BYTES + 1))
        plan["index"] = ref(path)
    elif fault == "register":
        Path(plan["register"]["path"]).write_bytes(b"{}")
    elif fault == "v1-receipt":
        path = Path(plan["lineage"]["receipt"]["path"])
        document = load(path)
        document["outputs"]["evidence.json"]["sha256"] = "0" * 64
        plan["lineage"]["receipt"] = save(path, document)
    elif fault == "v1-report-record":
        path = Path(plan["lineage"]["manifest"]["path"])
        document = load(path)
        del document["report"]["relative_path"]
        manifest = save(path, document)
        plan["lineage"]["manifest"] = manifest
        path = Path(plan["lineage"]["receipt"]["path"])
        document = load(path)
        document["outputs"]["manifest.json"] = {
            key: manifest[key] for key in ("bytes", "sha256")
        }
        plan["lineage"]["receipt"] = save(path, document)
    elif fault == "too-many-details":
        plan["details"].append(plan["details"][0])
    elif fault == "false-authority":
        plan["source_already_approved"] = True
    else:
        path = Path(plan["extractions"][1]["path"])
        document = load(path)
        if fault == "dependency":
            document["extractor_version"] = "0.0.0"
        elif fault == "policy":
            document["policy_hash"] = "0" * 64
        elif fault == "ordinal":
            document["pages"][0]["page"] += 1
        elif fault == "text-hash":
            document["pages"][0]["text_hash"] = "0" * 64
        elif fault == "combined-page-bound":
            document["pages"].append(
                {
                    "page": 14,
                    "text": "extra page",
                    "text_hash": v1.digest(b"extra page"),
                }
            )
        del document["extraction_hash"]
        plan["extractions"][1] = save(
            path,
            {
                **document,
                "extraction_hash": "0" * 64
                if fault == "self-hash"
                else fingerprint(document),
            },
        )
    updated = save(Path(plan_ref["path"]), plan)
    out = tmp_path / "must-not-exist"
    assert run_cli(updated, out).returncode != 0
    assert not out.exists()


@pytest.mark.parametrize(
    ("fault", "held"),
    [
        ("heading", "selected_heading_differs"),
        ("support-heading", "indexed_support_heading_or_layout_differs"),
        ("support-date", "indexed_support_context_differs"),
        ("index", "indexed_detail_location_differs"),
        ("duplicate", "duplicate_or_conflicting_retained_per_page_occurrences"),
    ],
)
def test_affected_occurrence_held_and_no_decoder(tmp_path, monkeypatch, fault, held):
    changes = {
        "support-heading": support(9, "SBI WRONG TEST FUND"),
        "support-date": support(9, "SBI TEST THIRD FUND", "AUM as on 31/01/2025: `"),
    }
    plan, plan_ref = dataset(tmp_path, new_support=changes.get(fault))
    if fault == "heading":
        plan["details"][2]["heading"] = "SBI IMPRECISE FUND"
    elif fault == "index":
        plan["index"] = None
    elif fault == "duplicate":
        plan["details"][3] = {**plan["details"][2]}
    monkeypatch.setattr(
        monthly_pdf, "extract", lambda *a, **k: pytest.fail("decoder invocation")
    )
    result = benchmark.prepare(save(Path(plan_ref["path"]), plan), CLI)
    gaps = result["worklists.json"]
    assert gaps and all(item["reason"] == held for item in gaps)
    assert any(item["requested"]["page"] == 10 for item in gaps)
    assert result["benchmark-observations.json"][0]["requested"]["page"] == 6


def test_same_original_conflicting_page_receipts_are_preserved_and_held(tmp_path):
    plan, plan_ref = dataset(tmp_path)
    contract = benchmark.implementation(CLI)
    conflicting = extraction(
        plan["original"]["sha256"],
        8,
        [
            detail(
                6,
                "SBI TEST SECOND FUND",
                "Benchmark Index :DIFFERENT (TRI)\n" + OBJECTIVE,
            ),
            support(7, "SBI TEST SECOND FUND"),
        ],
        contract,
    )
    plan["extractions"][1] = save(Path(plan["extractions"][1]["path"]), conflicting)
    plan["details"] = plan["details"][:2]
    result = benchmark.prepare(save(Path(plan_ref["path"]), plan), CLI)
    (held,) = result["worklists.json"]
    assert held["requested"]["page"] == 8
    assert held["reason"] == "duplicate_or_conflicting_retained_per_page_occurrences"
    assert len(held["retained_text_hashes"]) == 2
    assert result["benchmark-observations.json"][0]["requested"]["page"] == 6


def test_populated_v1_benchmark_has_no_replacement_and_partial_receipt_is_absent(
    tmp_path, monkeypatch
):
    _, plan = dataset(tmp_path, first="Benchmark Index EXAMPLE LEGACY TRI\nNAV")
    result = benchmark.prepare(plan, CLI)
    assert result["worklists.json"][0]["reason"] == "existing_v1_benchmark_preserved"
    assert [
        row["requested"]["page"] for row in result["benchmark-observations.json"]
    ] == [8, 10, 12]
    assert all(
        item["field"] == "benchmark_name"
        for key in ("benchmark-observations.json", "worklists.json")
        for item in result[key]
    )

    def failed_link(*_):
        raise OSError("synthetic receipt link failure")

    monkeypatch.setattr(benchmark.os, "link", failed_link)
    output = tmp_path / "partial"
    with pytest.raises(OSError, match="receipt link failure"):
        benchmark.write_outputs(result, output)
    assert not (output / "COMPLETE.json").exists()
    with pytest.raises(FileExistsError):
        benchmark.write_outputs(result, output)
