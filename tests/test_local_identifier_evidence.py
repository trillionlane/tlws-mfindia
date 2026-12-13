"""Synthetic provider-free file/parser/CLI evidence; no retained private values."""

import base64
import hashlib
import json
import os
import subprocess
import sys
import zlib
from decimal import localcontext
from pathlib import Path

import pytest
from defusedxml import ElementTree

from mfdataindia.enrichment import local_identifier_evidence as tool, local_ter
from mfdataindia.enrichment.evidence import valid_isin
from mfdataindia.review.policy import fingerprint


def isin(prefix):
    return next(prefix + str(n) for n in range(10) if valid_isin(prefix + str(n)))


ISIN1, ISIN2 = isin("IN000000001"), isin("IN000000002")


def write(path, value):
    raw = value if type(value) is bytes else tool.encoded(value)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    return {"path": str(path), "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def capture(evidence):
    body = {"format": "synthetic-retained-capture", "evidence": evidence}
    return {"certificate": {**body, "sha256": fingerprint(body)}}


def original(ref, raw, **extra):
    return {
        "sha256": ref["sha256"],
        "bytes": ref["bytes"],
        "body_zlib_base64": base64.b64encode(zlib.compress(raw)).decode(),
        **extra,
    }


def row(code="SOURCE/01", name="SBI Example Fund", day="2040-01-01", **extra):
    return {
        "nsdl_scheme_code": code,
        "scheme_name": name,
        "scheme_type": "Open Ended",
        "scheme_category": "Synthetic category",
        "ter_date": day,
        **{field: 0 if field.endswith("brokerage") else 1 for field in local_ter.RATES},
        **extra,
    }


def bundle(tmp_path, *, records=None, xml=None, catalogue=None):
    records = records or [row(), row(day="2040-01-02")]
    source = {
        "source": "https://example.invalid/fixture",
        "financial_year": "2039-2040",
        "month": "01-2040",
        "captured_at": "2040-01-03T00:00:00",
        "total_records": len(records),
        "data": records,
    }
    json_ref = write(tmp_path / "ter.json", source)
    workbook = write(tmp_path / "ter.xlsx", b"PK\x03\x04synthetic-lineage-only")
    converter = write(tmp_path / "converter.txt", b"synthetic converter source; never executed")
    register = write(
        tmp_path / "register.json",
        {
            "nav_excluded": True,
            "files": [
                {
                    **ref,
                    "dataset": "TER",
                    "read_only_input": True,
                    "official_source_intake": "OWNER_ACCEPTED",
                }
                for ref in (json_ref, workbook)
            ],
        },
    )
    verification = write(
        tmp_path / "verification.json",
        {
            "workbook_headers": list(local_ter.HEADERS),
            "workbook_sheet": "TER_Revised",
            "workbook_json_equal_under_existing_converter": True,
            "json_rows": len(records),
            "workbook_rows": len(records),
            "skipped_blank_name_rows": 0,
            "source_metadata": {
                **{k: source[k] for k in ("source", "financial_year", "month", "captured_at")},
                "total_records": str(len(records)),
            },
        },
    )
    ter_manifest = write(
        tmp_path / "ter-manifest.json",
        {
            "format": local_ter.FORMAT,
            "source_profile": local_ter.PROFILE,
            "period": "01-2040",
            "financial_year": "2039-2040",
            "official_source_intake": "OWNER_ACCEPTED",
            "authority_reference": "synthetic fixture only",
            "converter_symbol": "_convert_ter_excel",
            "files": {
                "json": json_ref,
                "xlsx": workbook,
                "converter": converter,
                "register": register,
                "verification": verification,
            },
        },
    )
    rawxml = (
        xml
        or (
            f"<root><Fund_Name>SBI Example Fund</Fund_Name><SEBI_Codes>SOURCE/01</SEBI_Codes><Options_Names>"
            f"<item><AMFICode>123456</AMFICode><ISIN>{ISIN1}</ISIN><OptionsNames>Regular Plan - Growth</OptionsNames></item>"
            f"<item><AMFICode>123457</AMFICode><ISIN>{ISIN2}</ISIN><OptionsNames>Direct Plan - Growth</OptionsNames></item>"
            "</Options_Names></root>"
        ).encode()
    )
    xmlref = write(tmp_path / "source.xml", rawxml)
    originals = [{"kind": "xml", "file": xmlref}]
    index_originals, sources = [], []
    for sid in ("1", "2"):
        url = f"https://portal.amfiindia.com/spages/SSD_{sid}.xml"
        index_raw = tool.encoded({"data": [{"schemeId": sid, "summaryXmlUrl": url}]})
        index = write(tmp_path / f"index-{sid}.json", index_raw)
        originals.append({"kind": "index", "file": index})
        index_originals.append(
            original(
                index,
                index_raw,
                sid=sid,
                url=f"https://www.amfiindia.com/api/schemes/{sid}/documents",
            )
        )
        sources.append(
            {
                "sid": sid,
                "url": url,
                "sha256": xmlref["sha256"],
                "bytes": xmlref["bytes"],
                "link_original_hash": index["sha256"],
                "xml_root": "root",
                "identity_approved": False,
            }
        )
    research = write(tmp_path / "research.json", {"sources": sources})
    index_capture = write(tmp_path / "index-capture.json", capture({"originals": index_originals}))
    directory_raw = json.dumps({
        "mf_id": "22", "mf_name": "SBI Mutual Fund", "amc_name": "SBI Funds Management Limited"
    }, separators=(",", ":")).replace('"', '\\"').encode()
    directory = write(tmp_path / "directory.html", directory_raw)
    directory_capture = write(
        tmp_path / "directory-capture.json",
        capture(
            original(
                directory, directory_raw, url=tool.DIRECTORY_URL, observed_at="2039-12-01T00:00:00Z"
            )
        ),
    )
    scheme_raw = tool.encoded(
        [{"scheme_id": sid, "scheme_name": "SBI Example Fund"} for sid in ("1", "2")]
    )
    scheme = write(tmp_path / "schemes.json", scheme_raw)
    scheme_capture = write(
        tmp_path / "scheme-capture.json",
        capture({"originals": [original(scheme, scheme_raw, url=tool.SCHEMES_URL)]}),
    )
    funds = catalogue or [
        {
            "amfi_amc_name": tool.AMC,
            "amfi_scheme_code": code,
            "in_scope": plan == "REGULAR",
            "isin_growth_or_div_payout": identifier,
            "isin_div_reinvest": None,
            "plan_type": plan,
            "option_type": "GROWTH",
        }
        for code, identifier, plan in [(123456, ISIN1, "REGULAR"), (123457, ISIN2, "DIRECT")]
    ]
    cat = write(
        tmp_path / "catalogue.json",
        {
            "format": "nse01-mfdata-catalogue-v1",
            "as_of": "2039-12-31",
            "dataset_version": "7",
            "funds": funds,
        },
    )
    body = {
        "format": tool.FORMAT,
        "profile": "sbi-retained-v1",
        "ter_manifest": ter_manifest,
        "catalogue": cat,
        "research_manifests": [research],
        "issuer_scope": {
            "directory_capture": directory_capture,
            "directory_original": directory,
            "scheme_capture": scheme_capture,
            "scheme_original": scheme,
        },
        "index_captures": [index_capture],
        "originals": originals,
    }
    return write(tmp_path / "manifest.json", body), body


def update_manifest(ref, body):
    return write(Path(ref["path"]), body)


def test_exact_components_repeats_direct_and_dates_not_current(tmp_path):
    ref, _ = bundle(tmp_path)
    before = {p: p.read_bytes() for p in tmp_path.iterdir()}
    result = tool.prepare(ref)
    assert all(p.read_bytes() == raw for p, raw in before.items())
    counts = result["summary.json"]
    assert (
        counts["manifest_occurrences"],
        counts["distinct_XML_originals"],
        counts["literal_overlap_XML_occurrences"],
        counts["distinct_overlapping_TER_tokens"],
        counts["unique_overlapped_TER_source_rows"],
    ) == (2, 1, 2, 1, 2)
    assert counts["claim_assessments"] == {"historical_key_consistent": 4}
    assert counts["accepted_current_links"] == counts["expanded_measure_facts"] == 0
    assert {tuple(c["source_variant"]) for c in result["claims.json"]} == {
        ("REGULAR", "GROWTH"),
        ("DIRECT", "GROWTH"),
    }
    assert all(
        e["historical_catalogue_as_of"] == "2039-12-31"
        and e["measure_to_option_applicability"].startswith("UNRESOLVED")
        and not e["accepted_current_link"]
        for e in result["candidate-evidence.json"]
    )
    assert all(
        len(e["TER_row_ids"]) == 2 and len(e["child_claim_ids"]) == 2
        for e in result["candidate-evidence.json"]
    )


def test_untrusted_root_flags_rejected_research_flags_ignored(tmp_path):
    ref, body = bundle(tmp_path)
    research = Path(body["research_manifests"][0]["path"])
    doc = json.loads(research.read_bytes())
    for r in doc["sources"]:
        r.update(identity_approved=True, historical_key_consistent=True)
    body["research_manifests"] = [write(research, doc)]
    ref = update_manifest(ref, body)
    result = tool.prepare(ref)
    assert all(not c["accepted_current_link"] for c in result["claims.json"])
    assert "identity_approved" not in tool.encoded(result).decode()
    body["identity_approved"] = True
    with pytest.raises(tool.Invalid, match="MANIFEST_SCHEMA"):
        tool.prepare(update_manifest(ref, body))


@pytest.mark.parametrize("change", ["xml", "index", "ter", "scope"])
def test_input_drift_is_terminal(tmp_path, change):
    ref, body = bundle(tmp_path)
    path = {
        "xml": tmp_path / "source.xml",
        "index": tmp_path / "index-1.json",
        "ter": tmp_path / "ter.json",
        "scope": tmp_path / "directory.html",
    }[change]
    path.write_bytes(path.read_bytes() + b"changed")
    with pytest.raises((tool.Invalid, local_ter.LocalTerError)):
        tool.prepare(ref)
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("token", ["A,B", "A;B", "A|B", "A B", " A ", "A\nB"])
def test_literal_ambiguity_never_split_or_trim(token):
    node = ElementTree.fromstring(
        f"<root><SEBI_Codes>{token}</SEBI_Codes></root>",
        forbid_dtd=True,
        forbid_entities=True,
        forbid_external=True,
    )
    value = tool.identifier(node)
    assert value["literal"] is None and value["raw_fields"][0]["text"] == token


@pytest.mark.parametrize(
    "raw",
    [
        b"<root/>",
        b"<root><x><SEBI_Codes>A</SEBI_Codes></x></root>",
        b"<root><SEBI_Codes>A</SEBI_Codes><SEBI_Codes>A</SEBI_Codes></root>",
        b"<root><SEBI_Codes>A</SEBI_Codes><SEBI_Codes>B</SEBI_Codes></root>",
        b"<root><SEBI_Codes><x>A</x></SEBI_Codes></root>",
    ],
)
def test_missing_duplicate_nested_not_first_choice(raw):
    assert tool.identifier(ElementTree.fromstring(raw))["literal"] is None


def test_literal_opaque_spelling_preserved():
    raw = "Mixed/Case-001"
    assert (
        tool.identifier(ElementTree.fromstring(f"<root><SEBI_Codes>{raw}</SEBI_Codes></root>"))[
            "literal"
        ]
        == raw
    )


@pytest.mark.parametrize("mode", ["incomplete", "summary", "unsafe", "unknown"])
def test_one_unsupported_does_not_remove_other_sources(tmp_path, mode):
    ref, body = bundle(tmp_path)
    research_path = Path(body["research_manifests"][0]["path"])
    research = json.loads(research_path.read_bytes())
    if mode == "incomplete":
        research["sources"][1].pop("sha256")
        research["sources"][1].pop("bytes")
    else:
        raw = {
            "summary": b"<SchemeSummaryDocument><Fund_Name>SBI Example</Fund_Name><SEBI_Codes>SOURCE/01</SEBI_Codes></SchemeSummaryDocument>",
            "unsafe": b'<!DOCTYPE root [<!ENTITY x "bad">]><root>&x;</root>',
            "unknown": b"<Other><SEBI_Codes>SOURCE/01</SEBI_Codes></Other>",
        }[mode]
        pin = write(tmp_path / "unsupported.xml", raw)
        body["originals"].append({"kind": "xml", "file": pin})
        research["sources"][1].update(sha256=pin["sha256"], bytes=pin["bytes"])
    body["research_manifests"] = [write(research_path, research)]
    result = tool.prepare(update_manifest(ref, body))
    assert result["summary.json"]["manifest_occurrences"] == 2
    assert result["summary.json"]["parsed_claim_occurrences"] == 2
    target = result["occurrences.json"][1]
    assert target["disposition"] == (
        "incomplete_capture" if mode == "incomplete" else "unsupported_layout"
    )
    assert not target["claims"]
    if mode == "summary":
        assert (
            len(result["candidate-evidence.json"]) == 2
        )  # Literal overlap does not parse children.
        assert result["candidate-evidence.json"][1]["child_claim_ids"] == []


def test_missing_capture_is_component_hold_not_name_witness(tmp_path):
    ref, body = bundle(tmp_path)
    doc = json.loads((tmp_path / "index-capture.json").read_bytes())
    records = doc["certificate"]["evidence"]["originals"]
    body["index_captures"] = [
        write(tmp_path / "index-capture.json", capture({"originals": records[:1]}))
    ]
    result = tool.prepare(update_manifest(ref, body))
    assert result["occurrences.json"][1]["issuer_witness"] == "missing_issuer_witness"
    assert all("missing_issuer_witness" in c["reasons"] for c in result["claims.json"][2:])


def test_wrong_actual_index_id_cannot_be_repaired_by_hash_or_title(tmp_path):
    ref, body = bundle(tmp_path)
    new_raw = tool.encoded(
        {
            "data": [
                {
                    "schemeId": "999",
                    "summaryXmlUrl": "https://portal.amfiindia.com/spages/SSD_2.xml",
                }
            ]
        }
    )
    replacement = write(tmp_path / "index-2.json", new_raw)
    body["originals"][2]["file"] = replacement
    research = json.loads((tmp_path / "research.json").read_bytes())
    research["sources"][1]["link_original_hash"] = replacement["sha256"]
    body["research_manifests"] = [write(tmp_path / "research.json", research)]
    doc = json.loads((tmp_path / "index-capture.json").read_bytes())
    records = doc["certificate"]["evidence"]["originals"]
    records[1] = original(
        replacement, new_raw, sid="2", url="https://www.amfiindia.com/api/schemes/2/documents"
    )
    body["index_captures"] = [
        write(tmp_path / "index-capture.json", capture({"originals": records}))
    ]
    result = tool.prepare(update_manifest(ref, body))
    assert result["occurrences.json"][1]["disposition"] == "held_conflicting_claim"
    assert result["occurrences.json"][1]["claims"] == []


def test_wrong_parent_directory_relation_stops(tmp_path):
    ref, body = bundle(tmp_path)
    raw = b"SBI Mutual Fund but no mf_id relationship"
    body["issuer_scope"]["directory_original"] = write(tmp_path / "directory.html", raw)
    body["issuer_scope"]["directory_capture"] = write(
        tmp_path / "directory-capture.json",
        capture(original(body["issuer_scope"]["directory_original"], raw, url=tool.DIRECTORY_URL)),
    )
    with pytest.raises(tool.Invalid, match="ISSUER_DIRECTORY_FIELD_RELATION"):
        tool.prepare(update_manifest(ref, body))



@pytest.mark.parametrize("field", ["mf_id", "mf_name", "amc_name"])
@pytest.mark.parametrize("mutation", ["changed", "missing", "duplicate", "malformed"])
def test_exact_issuer_tuple_rejects_rehashed_capture_before_claims_or_complete(
    tmp_path, monkeypatch, field, mutation
):
    ref, body = bundle(tmp_path)
    expected = {
        "mf_id": "22", "mf_name": "SBI Mutual Fund", "amc_name": "SBI Funds Management Limited"
    }
    pairs = list(expected.items())
    if mutation == "changed":
        pairs = [(k, "23" if k == "mf_id" else "Wrong Manager") if k == field else (k, v)
                 for k, v in pairs]
    elif mutation == "missing":
        pairs = [(k, v) for k, v in pairs if k != field]
    elif mutation == "duplicate":
        pairs.append((field, expected[field]))
    else:
        pairs = [(k, [v]) if k == field else (k, v) for k, v in pairs]
    text = "{" + ",".join(json.dumps(k) + ":" + json.dumps(v) for k, v in pairs) + "}"
    if mutation == "changed" and field == "amc_name":
        # The exploit changes ONLY amc_name, not mf_id/mf_name or any other input.
        assert dict(pairs) == {**expected, "amc_name": "Wrong Manager"}
    raw = text.replace('"', '\\"').encode()
    scope = body["issuer_scope"]
    scope["directory_original"] = write(tmp_path / "directory.html", raw)
    doc = capture(original(scope["directory_original"], raw, url=tool.DIRECTORY_URL))
    scope["directory_capture"] = write(tmp_path / "directory-capture.json", doc)
    # No false pass from stale hashes: both reviewed relationship checks succeed.
    evidence = tool._capture(doc)
    assert tool._embedded(evidence, tool.XML_LIMIT) == raw
    assert tool.pinned(scope["directory_original"], tool.XML_LIMIT) == raw
    ref = update_manifest(ref, body)

    def no_claim(*args, **kwargs):
        pytest.fail("issuer admission must stop before any child claim")

    monkeypatch.setattr(tool, "_claim", no_claim)
    with pytest.raises(tool.Invalid, match="ISSUER_DIRECTORY_FIELD_RELATION"):
        tool.run_local(ref["path"], ref["sha256"], ref["bytes"], tmp_path / "output")
    assert not (tmp_path / "output").exists()
    assert not (tmp_path / "output/COMPLETE.json").exists()


@pytest.mark.parametrize("kind", ["duplicate_record", "invalid_JSON", "escaped_duplicate_key"])
def test_issuer_witness_ambiguous_or_malformed_stops_before_complete(tmp_path, monkeypatch, kind):
    ref, body = bundle(tmp_path)
    scope = body["issuer_scope"]
    raw = Path(scope["directory_original"]["path"]).read_bytes()
    if kind == "duplicate_record":
        raw += raw
    elif kind == "invalid_JSON":
        raw = raw[:-1]
    else:
        # JSON spelling differences cannot conceal duplicate amc_name keys.
        text = raw.decode().replace('\\"', '"')
        text = text[:-1] + ',"amc\\u005fname":"SBI Funds Management Limited"}'
        raw = text.replace('"', '\\"').encode()
    scope["directory_original"] = write(tmp_path / "directory.html", raw)
    doc = capture(original(scope["directory_original"], raw, url=tool.DIRECTORY_URL))
    scope["directory_capture"] = write(tmp_path / "directory-capture.json", doc)
    assert tool._embedded(tool._capture(doc), tool.XML_LIMIT) == raw
    ref = update_manifest(ref, body)
    monkeypatch.setattr(tool, "_claim", lambda *a, **k: pytest.fail("claim before issuer admission"))
    with pytest.raises(tool.Invalid, match="ISSUER_DIRECTORY_FIELD_RELATION"):
        tool.run_local(ref["path"], ref["sha256"], ref["bytes"], tmp_path / "output")
    assert not (tmp_path / "output").exists()


def test_good_exact_three_field_issuer_tuple_retains_historical_components(tmp_path):
    ref, body = bundle(tmp_path)
    assert tool._issuer_scope(body["issuer_scope"])[1]["state"] == "RETAINED_DIRECTORY_SCOPE_WITNESS"
    result = tool.prepare(ref)
    assert result["summary.json"]["claim_assessments"] == {"historical_key_consistent": 4}
    assert result["summary.json"]["accepted_current_links"] == 0
    assert result["summary.json"]["publication_allowed"] is False


def test_no_first_catalogue_slot_plan_issuer_option_choice(tmp_path):
    funds = [
        {
            "amfi_amc_name": tool.AMC,
            "amfi_scheme_code": 123456,
            "in_scope": True,
            "isin_growth_or_div_payout": ISIN1,
            "isin_div_reinvest": ISIN1,
            "plan_type": "REGULAR",
            "option_type": "GROWTH",
        },
        {
            "amfi_amc_name": "Different Issuer",
            "amfi_scheme_code": 123456,
            "in_scope": False,
            "isin_growth_or_div_payout": ISIN1,
            "isin_div_reinvest": None,
            "plan_type": "DIRECT",
            "option_type": "IDCW",
        },
    ]
    ref, _ = bundle(tmp_path, catalogue=funds)
    result = tool.prepare(ref)
    first = result["claims.json"][0]
    assert len(first["exact_code_isin_slot_hits"]) == 3
    assert {
        "multiple_catalogue_row_or_slot_hits",
        "plan_conflict",
        "option_conflict",
        "historical_catalogue_issuer_disagreement",
        "explicit_option_or_mode_slot_conflict",
    } <= set(first["reasons"])
    assert (
        first["historical_assessment"] == "held_conflicting_claim"
        and not first["canonical_attachment"]
    )


def test_cross_occurrence_conflict_and_raw_rejected_excluded(tmp_path):
    xml = (
        f"<root><Fund_Name>SBI Example Fund</Fund_Name><SEBI_Codes>SOURCE/01</SEBI_Codes><Options_Names>"
        f"<item><AMFICode>123456</AMFICode><ISIN>{ISIN1}</ISIN><OptionsNames>Regular Plan - Growth</OptionsNames></item>"
        f"<item><AMFICode>123456</AMFICode><ISIN>{ISIN1}</ISIN><OptionsNames>Direct Plan - Growth</OptionsNames></item>"
        "<item><AMFICode>123456F</AMFICode><ISIN/><OptionsNames>Regular Plan - Growth</OptionsNames></item></Options_Names></root>"
    ).encode()
    ref, _ = bundle(tmp_path, xml=xml)
    result = tool.prepare(ref)
    assert result["summary.json"]["raw_rejected_child_items"] == 2
    assert all(
        c["historical_assessment"] == "held_conflicting_claim" for c in result["claims.json"]
    )
    assert all(
        not e["historical_consistent_child_ids"] and len(e["held_child_ids"]) == 2
        for e in result["candidate-evidence.json"]
    )


def test_TER_names_dates_unmatched_zeros_missing_and_collisions(tmp_path):
    rows = [
        row(),
        row(name="Different literal name", day="2040-01-02", r_ber=None),
        row(code="UNMATCHED/02"),
        row(code="UNMATCHED/02", d_ter="N/A"),
    ]
    ref, _ = bundle(tmp_path, records=rows)
    result = tool.prepare(ref)
    assert result["summary.json"]["TER_records"] == 4
    assert result["summary.json"]["TER_name_change_tokens"] == 1
    assert result["summary.json"]["distinct_unmatched_TER_tokens"] == 1
    assert len(result["coverage.json"][0]["name_date_records"]) == 2
    assert result["ter-records.json"][1]["rate_gaps"]["r_ber"]["state"] == "MISSING"
    assert result["ter-records.json"][3]["rate_gaps"]["d_ter"]["state"] == "NOT_APPLICABLE"
    assert all(
        r["plan_availability"] == "NOT_INFERRED_FROM_ZERO" for r in result["ter-records.json"]
    )
    assert result["worklists.json"]["TER_date_collisions"]


def test_determinism_create_only_partial_failure(tmp_path, monkeypatch):
    ref, _ = bundle(tmp_path)
    one, two = tool.prepare(ref), tool.prepare(ref)
    assert tool.encoded(one) == tool.encoded(two)
    receipt = tool.write_outputs(one, tmp_path / "out")
    assert receipt == tool.write_outputs(two, tmp_path / "out2")
    with pytest.raises(FileExistsError):
        tool.write_outputs(two, tmp_path / "out")
    original_open = Path.open

    def fail(path, *args, **kwargs):
        if path.name == "ter-records.json":
            raise OSError("synthetic disk failure")
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail)
    with pytest.raises(OSError):
        tool.write_outputs(one, tmp_path / "partial")
    assert not (tmp_path / "partial/COMPLETE.json").exists()


def test_closed_cli_outputs_no_attachment_flag(tmp_path):
    ref, _ = bundle(tmp_path)
    script = Path(__file__).parents[1] / "scripts/qualify_local_identifiers.py"
    command = [
        sys.executable,
        str(script),
        "--manifest",
        ref["path"],
        "--manifest-sha256",
        ref["sha256"],
        "--manifest-bytes",
        str(ref["bytes"]),
        "--output",
        str(tmp_path / "cli"),
    ]
    env = {
        **os.environ,
        "PYTHONPATH": str(Path(__file__).parents[1] / "src"),
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["accepted_current_links"] == 0
    assert json.loads((tmp_path / "cli/COMPLETE.json").read_text())["publication_allowed"] is False
    denied = subprocess.run(command + ["--publish"], env=env, capture_output=True, timeout=30)
    assert denied.returncode != 0


def test_XML_bound_not_widened(tmp_path):
    ref, body = bundle(tmp_path)
    pin = write(tmp_path / "source.xml", b"x" * (tool.XML_LIMIT + 1))
    body["originals"][0]["file"] = pin
    with pytest.raises(local_ter.LocalTerError):
        tool.prepare(update_manifest(ref, body))


def test_supported_summary_keeps_unpaired_claims(tmp_path):
    xml = (
        f"<SchemeSummaryDocument><SEBI_Codes>SOURCE/01</SEBI_Codes><SchemeSummary><Fund_Name>SBI Example Fund</Fund_Name>"
        "<AMFI_Codes_To_be_phased_out>123456: Unknown Plan;123457: Direct Plan Growth</AMFI_Codes_To_be_phased_out>"
        f"<ISINs>Direct Plan Growth {ISIN2}</ISINs></SchemeSummary></SchemeSummaryDocument>"
    ).encode()
    ref, _ = bundle(tmp_path, xml=xml)
    result = tool.prepare(ref)
    unpaired = [c for c in result["claims.json"] if c["parser_claim"]["isin"] is None]
    assert len(unpaired) == 2
    assert all(
        c["historical_assessment"] == "unpaired_code_claim" and not c["accepted_current_link"]
        for c in unpaired
    )
    assert all(
        e["source_fund_names"] == ["SBI Example Fund"] and e["held_child_ids"]
        for e in result["candidate-evidence.json"]
    )


def test_summary_contradictory_code_claims_not_cleaned_by_catalogue(tmp_path):
    xml = (
        f"<SchemeSummaryDocument><SEBI_Codes>SOURCE/01</SEBI_Codes><SchemeSummary><Fund_Name>SBI Example Fund</Fund_Name>"
        "<AMFI_Codes_To_be_phased_out>123456: Regular Plan Growth;123456: Direct Plan Growth</AMFI_Codes_To_be_phased_out>"
        f"<ISINs>Regular Plan Growth {ISIN1};Direct Plan Growth {ISIN2}</ISINs></SchemeSummary></SchemeSummaryDocument>"
    ).encode()
    ref, _ = bundle(tmp_path, xml=xml)
    result = tool.prepare(ref)
    assert result["claims.json"]
    assert all(
        c["historical_assessment"] == "held_conflicting_claim" for c in result["claims.json"]
    )
    assert all("issuer_variant_identity_conflict" in c["reasons"] for c in result["claims.json"])


def test_nonfinite_duplicate_json_and_bad_catalogue_date_are_terminal(tmp_path):
    ref, body = bundle(tmp_path)
    for raw in [b'{"x":1,"x":2}', b'{"x":NaN}']:
        bad = write(tmp_path / "bad.json", raw)
        with pytest.raises(local_ter.LocalTerError):
            tool.prepare(bad)
    doc = json.loads((tmp_path / "catalogue.json").read_bytes())
    doc["as_of"] = "2040-02-31"
    body["catalogue"] = write(tmp_path / "catalogue.json", doc)
    with pytest.raises(ValueError):
        tool.prepare(update_manifest(ref, body))


def test_component_residual_is_exact_under_low_precision_caller(tmp_path):
    sample = row(
        r_ber=1.2345,
        r_brokerage=0.0055,
        r_transaction_cost=0.01,
        r_statutory_levies=0.02,
        r_ter=1.27,
    )
    ref, _ = bundle(tmp_path, records=[sample])
    normal = tool.prepare(ref)
    with localcontext() as context:
        context.prec = 2
        narrow = tool.prepare(ref)
    assert narrow["ter-records.json"][0]["component_checks"]["REGULAR"] == {
        "state": "EXACT",
        "residual": "0.0000",
    }
    assert tool.encoded(normal) == tool.encoded(narrow)
