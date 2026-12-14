"""Synthetic, provider-free tests; no private page values or paths."""

import json
from pathlib import Path

import pytest
from mfdataindia.enrichment import abakkus_fund_features_v1 as profile
from mfdataindia.enrichment import factsheet_reader as legacy
from mfdataindia.enrichment import local_factsheets as local
from mfdataindia.enrichment import monthly_pdf, pdf_security_v3
from mfdataindia.review.policy import fingerprint

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts/validate_local_abakkus.py"
TITLES = {9: "Abakkus Synthetic Equity Fund", 10: "Abakkus Synthetic Debt Fund"}
DATE = "January 31, 2025"


def ref(path):
    raw = path.read_bytes()
    return {"path": str(path), "bytes": len(raw), "sha256": local.digest(raw)}


def save(path, value):
    path.write_bytes(local.encoded(value))
    return ref(path)


def text(number):
    return "\n".join(
        [
            "Synthetic objective",
            "INVESTMENT OBJECTIVE",
            "FUND FEATURES PORTFOLIO" if number == 9 else "FUND FEATURES",
            "AUM DETAILS",
            "Monthly Avg AUM  ` 11.00 Crores",
            "Month end AUM  ` 123.4500 Crores",
            "TOTAL EXPENSE RATIO",
            "Regular Plan  1.200%",
            "Direct Plan  0.30%",
            "NAV (As On December 31, 1999)" if number == 9 else "ASSET ALLOCATION Synthetic",
            "Benchmark: SYNTHETIC TOTAL RETURN (TRI)",
            "Plans and Options: Regular & Direct",
            "Fund Manager: Mr. Sample Person, 20 Years of",
            "experience, Managing since inception",
            "Entry Load: Nil",
            str(number),
            TITLES[number],
            "Synthetic source descriptor",
            f"(All the above data is as on {DATE})",
        ]
    )


def extracted(source, texts, numbers, contract):
    value = {
        "source_hash": source["sha256"],
        "document_pages": 11,
        "whole_document_coverage": False,
        "policy_hash": contract["policy_hash"],
        "engine_hash": contract["engine_hash"],
        "extractor_version": pdf_security_v3.PYPDF_VERSION,
        "pages": [
            {"page": n, "text": t, "text_hash": local.digest(t.encode())}
            for n, t in zip(numbers, texts)
        ],
    }
    return {**value, "extraction_hash": fingerprint(value)}


def qualify(monkeypatch, plan):
    # Test-only substitution of an independently bound synthetic qualification.
    # There is no corresponding runtime plan, environment or CLI option.
    monkeypatch.setattr(
        profile,
        "_QUALIFIED_INPUTS",
        {
            plan["original"]["sha256"]: {
                "bytes": plan["original"]["bytes"],
                **{k: plan[k]["sha256"] for k in ("register", "cover", "detail")},
            }
        },
    )


def dataset(tmp_path, monkeypatch):
    original = tmp_path / "synthetic.pdf"
    original.write_bytes(b"%PDF- synthetic original; never decoded")
    source = ref(original)
    register = save(tmp_path / "register.json", {"files": [{**source, "dataset": "FACTSHEETS"}]})
    contract = profile.composition(CLI)
    covers = [
        "January 2025\nMonthly\nFactsheet\nSynthetic disclaimer",
        "Sr. No. Content Page No.\n6 " + TITLES[9] + " 9\n7 " + TITLES[10] + " 10",
    ]
    plan = {
        "version": profile.VERSION,
        "original": source,
        "register": register,
        "cover": save(tmp_path / "cover.json", extracted(source, covers, [1, 2], contract)),
        "detail": save(
            tmp_path / "detail.json", extracted(source, [text(9), text(10)], [9, 10], contract)
        ),
    }
    qualify(monkeypatch, plan)
    return plan, save(tmp_path / "plan.json", plan)


def change_text(plan, monkeypatch, transform, page=9, key="detail", trusted=True):
    path = Path(plan[key]["path"])
    doc = json.loads(path.read_text())
    target = next(x for x in doc["pages"] if x["page"] == page)
    target["text"] = transform(target["text"])
    target["text_hash"] = local.digest(target["text"].encode())
    doc["extraction_hash"] = fingerprint({k: v for k, v in doc.items() if k != "extraction_hash"})
    plan[key] = save(path, doc)
    if trusted:
        qualify(monkeypatch, plan)
    return save(Path(plan["register"]["path"]).with_name("plan.json"), plan)


def test_exact_source_facts_dates_plans_gaps_and_deterministic_outputs(tmp_path, monkeypatch):
    plan, plan_ref = dataset(tmp_path, monkeypatch)
    monkeypatch.setattr(monthly_pdf, "extract", lambda *a, **k: pytest.fail("decoder invocation"))
    result = profile.prepare(plan_ref, CLI)
    rows = result["candidates.json"]
    assert len(rows) == 10 and len({r["id"] for r in rows}) == 10
    for number in [9, 10]:
        group = [r for r in rows if r["page"] == number]
        aum = next(r for r in group if r["field"] == "closing_aum")
        assert (aum["value"], aum["raw_value"], aum["unit"]) == (
            "123.4500",
            "123.4500",
            "INR_crore",
        )
        ter = [r for r in group if r["field"] == "ter"]
        assert {(r["plan"], r["value"], r["option"]) for r in ter} == {
            ("REGULAR", "1.200", None),
            ("DIRECT", "0.30", None),
        }
        assert next(r for r in group if r["field"] == "managers")["value"] == ["Mr. Sample Person"]
    assert all(
        r["field_effective_date"] is None
        and r["source_report_date"] == "2025-01-31"
        and r["canonical_identity"] == "UNRESOLVED"
        and not r["publication_allowed"]
        for r in rows
    )
    assert all(r["date_basis"] == "document_context_not_field_effective_date" for r in rows)
    assert {g["field"] for g in result["worklists.json"] if g["status"] == "held"} == {
        "ber",
        "scheme_risk",
    }
    assert (
        result["manifest.json"]["source_candidates"] + result["manifest.json"]["held_field_slots"]
        == 14
    )
    for suffix in ["one", "two"]:
        output = tmp_path / suffix
        receipt = profile.write_outputs(result, output)
        assert receipt["outputs"] == {
            name: {k: ref(output / name)[k] for k in ("bytes", "sha256")}
            for name in profile.OUTPUTS
        }
    assert {(f.name, f.read_bytes()) for f in (tmp_path / "one").iterdir()} == {
        (f.name, f.read_bytes()) for f in (tmp_path / "two").iterdir()
    }
    with pytest.raises(FileExistsError):
        profile.write_outputs(result, tmp_path / "one")


@pytest.mark.parametrize(
    "replacement",
    [
        lambda t: t.replace(TITLES[9], "Wrong primary heading"),
        lambda t: t + "\n" + TITLES[9],
        lambda t: t.replace("\n9\n", "\n8\n"),
        lambda t: t.replace("\n9\n", "\n9\n9\n"),
        lambda t: t.replace("FUND FEATURES PORTFOLIO", "Fund Details"),
        lambda t: t.replace("AUM DETAILS", "UNKNOWN SECTION"),
        lambda t: t.replace("TOTAL EXPENSE RATIO", "EXPENSE"),
        lambda t: t.replace("Plans and Options: Regular & Direct", "Plans: inferred"),
        lambda t: t.replace("(All the above data is as on " + DATE + ")", ""),
        lambda t: t + "\n(All the above data is as on " + DATE + ")",
        lambda t: t.replace(DATE, "February 28, 2025"),
        lambda t: t.replace(DATE, "January 99, 2025"),
    ],
)
def test_complete_distinct_page_admission_and_no_first_match(tmp_path, monkeypatch, replacement):
    plan, _ = dataset(tmp_path, monkeypatch)
    result = profile.prepare(change_text(plan, monkeypatch, replacement), CLI)
    assert not [r for r in result["candidates.json"] if r["page"] == 9]
    assert len([r for r in result["candidates.json"] if r["page"] == 10]) == 5
    assert result["source-reports.json"][0]["status"] == "held"
    assert (
        len([r for r in result["worklists.json"] if r["page"] == 9 and r["status"] == "held"]) == 7
    )


@pytest.mark.parametrize(
    ("fragment", "field"),
    [
        ("Month end AUM  ` 123.4500 Crores\nMonth end AUM  ` 12.00 Crores", "closing_aum"),
        ("Month end AUM  ` 123.4500 Rupees", "closing_aum"),
        ("Month end AUM  ` -1 Crores", "closing_aum"),
        ("Month end AUM  ` NaN Crores", "closing_aum"),
        ("Monthly Avg AUM  ` 123.4500 Crores", "closing_aum"),
    ],
)
def test_aum_distinction_and_invalid_values(tmp_path, monkeypatch, fragment, field):
    plan, _ = dataset(tmp_path, monkeypatch)
    updated = change_text(
        plan, monkeypatch, lambda t: t.replace("Month end AUM  ` 123.4500 Crores", fragment)
    )
    result = profile.prepare(updated, CLI)
    assert not [r for r in result["candidates.json"] if r["page"] == 9 and r["field"] == field]
    assert any(
        g["page"] == 9 and g["field"] == field and g["status"] == "held"
        for g in result["worklists.json"]
    )


@pytest.mark.parametrize(
    "change",
    [
        lambda t: t.replace("Direct Plan  0.30%", "Regular Plan  0.30%"),
        lambda t: t.replace("Direct Plan  0.30%", "Institutional Plan  0.30%"),
        lambda t: t.replace("Regular Plan  1.200%", "Regular Plan  11.000%"),
        lambda t: t.replace("Regular Plan  1.200%", "Regular Plan  NaN%"),
        lambda t: t.replace("Regular Plan  1.200%", "Regular Plan  1.200%\nDirect Plan  0.20%"),
        lambda t: t.replace("NAV (As On December 31, 1999)", "UNKNOWN SECTION"),
    ],
)
def test_ter_section_plan_and_metric_guards(tmp_path, monkeypatch, change):
    plan, _ = dataset(tmp_path, monkeypatch)
    result = profile.prepare(change_text(plan, monkeypatch, change), CLI)
    assert not [r for r in result["candidates.json"] if r["page"] == 9 and r["field"] == "ter"]
    assert not [r for r in result["candidates.json"] if r["field"] == "ber"]


@pytest.mark.parametrize(
    "change",
    [
        lambda t: t.replace(
            "Mr. Sample Person, 20 Years of", "Mr. Sample Person and Ms. Other Person, 20 Years of"
        ),
        lambda t: t.replace("Mr. Sample Person", "Dr. Sample Person"),
        lambda t: t.replace("experience, Managing since inception", "unknown continuation"),
        lambda t: t.replace(
            "Fund Manager: Mr. Sample Person, 20 Years of", "Fund Manager: managing since inception"
        ),
    ],
)
def test_single_manager_only_no_tenure_inference(tmp_path, monkeypatch, change):
    plan, _ = dataset(tmp_path, monkeypatch)
    result = profile.prepare(change_text(plan, monkeypatch, change), CLI)
    assert not [r for r in result["candidates.json"] if r["page"] == 9 and r["field"] == "managers"]


def test_rehashed_caller_context_does_not_enroll_or_validate_input(tmp_path, monkeypatch):
    plan, _ = dataset(tmp_path, monkeypatch)
    with pytest.raises(local.Invalid, match="reviewed input byte roots"):
        profile.prepare(
            change_text(
                plan, monkeypatch, lambda t: t.replace("123.4500", "999.00"), trusted=False
            ),
            CLI,
        )
    plan["source_verified"] = True
    with pytest.raises(local.Invalid):
        profile.prepare(save(tmp_path / "plan.json", plan), CLI)


@pytest.mark.parametrize(
    "fault",
    [
        "original",
        "register",
        "source",
        "page",
        "text",
        "self",
        "engine",
        "policy",
        "version",
        "large",
        "extra_page",
        "duplicate_index",
    ],
)
def test_source_manifest_and_metadata_guards(tmp_path, monkeypatch, fault):
    plan, _ = dataset(tmp_path, monkeypatch)
    if fault == "original":
        Path(plan["original"]["path"]).write_bytes(b"%PDF-different original")
    elif fault == "register":
        register = json.loads(Path(plan["register"]["path"]).read_text())
        register["files"].append(register["files"][0])
        plan["register"] = save(Path(plan["register"]["path"]), register)
        qualify(monkeypatch, plan)
    elif fault == "large":
        file = Path(plan["detail"]["path"])
        file.write_bytes(b" " * (local.METADATA_BYTES + 1))
        plan["detail"] = ref(file)
        qualify(monkeypatch, plan)
    elif fault == "duplicate_index":
        change_text(plan, monkeypatch, lambda t: t + "\n6 " + TITLES[9] + " 9", page=2, key="cover")
    else:
        path = Path(plan["detail"]["path"])
        doc = json.loads(path.read_text())
        if fault == "source":
            doc["source_hash"] = "0" * 64
        elif fault == "page":
            doc["pages"][0]["page"] = 8
        elif fault == "text":
            doc["pages"][0]["text_hash"] = "0" * 64
        elif fault == "self":
            doc["extraction_hash"] = "0" * 64
        elif fault == "engine":
            doc["engine_hash"] = "0" * 64
        elif fault == "policy":
            doc["policy_hash"] = "0" * 64
        elif fault == "version":
            doc["extractor_version"] = "0.0.0"
        elif fault == "extra_page":
            doc["pages"].append(doc["pages"][0])
        if fault != "self":
            doc["extraction_hash"] = fingerprint(
                {k: v for k, v in doc.items() if k != "extraction_hash"}
            )
        plan["detail"] = save(path, doc)
        qualify(monkeypatch, plan)
    with pytest.raises((ValueError, KeyError)):
        profile.prepare(save(tmp_path / "plan.json", plan), CLI)


def test_zero_literal_benchmark_ambiguity_and_risk_not_promoted(tmp_path, monkeypatch):
    plan, _ = dataset(tmp_path, monkeypatch)

    def change(t):
        return (
            t.replace("123.4500", "0.0000")
            .replace(
                "Benchmark: SYNTHETIC TOTAL RETURN (TRI)", "Benchmark: ONE\nBenchmark malformed TWO"
            )
            .replace(
                "Synthetic source descriptor",
                "A relatively low interest rate risk and moderate Credit Risk",
            )
        )

    result = profile.prepare(change_text(plan, monkeypatch, change), CLI)
    assert (
        next(
            r for r in result["candidates.json"] if r["page"] == 9 and r["field"] == "closing_aum"
        )["value"]
        == "0.0000"
    )
    assert not [
        r for r in result["candidates.json"] if r["page"] == 9 and r["field"] == "primary_benchmark"
    ]
    assert not [r for r in result["candidates.json"] if r["field"] == "scheme_risk"]


def test_legacy_request_still_held_and_no_registry_enrollment(tmp_path, monkeypatch):
    plan, _ = dataset(tmp_path, monkeypatch)
    from mfdataindia.enrichment.evidence import valid_isin

    # A strictly typed synthetic unit-test identity, never used for held-source
    # admission or private replay. No duck-typed/fake Request bypass.
    isin = next("INF000A0000" + str(n) for n in range(10) if valid_isin("INF000A0000" + str(n)))
    variant = legacy.Variant(
        amfi_code=12345,
        isin=isin,
        amc="Abakkus Mutual Fund",
        fund_name=TITLES[9],
        plan="REGULAR",
        option="GROWTH",
        catalogue_version="SYNTHETIC_TEST_ONLY",
        catalogue_sha256="0" * 64,
    )
    request = legacy.Request(
        profile="abakkus",
        source_sha256=plan["original"]["sha256"],
        reporting_month="2025-01",
        variant=variant,
        pages=(9, 10),
        detail_page=9,
    )
    pages = json.loads(Path(plan["detail"]["path"]).read_text())["pages"]
    assert legacy._default_claims(request, pages) == ({}, "PRIMARY_DETAIL_PAGE_MISSING")
    assert set(local.PROFILES) == {"SBI", "ABSL"}


def test_partial_output_never_has_complete_receipt(tmp_path, monkeypatch):
    _, plan = dataset(tmp_path, monkeypatch)
    result = profile.prepare(plan, CLI)
    monkeypatch.setattr(
        profile.os, "link", lambda *a: (_ for _ in ()).throw(OSError("synthetic failure"))
    )
    output = tmp_path / "partial"
    with pytest.raises(OSError, match="synthetic failure"):
        profile.write_outputs(result, output)
    assert not (output / "COMPLETE.json").exists()
