"""EL-01 synthetic files only; original workbook/converter never executed."""

import ast
from decimal import localcontext
import importlib.util
import json
from pathlib import Path

import pytest

from mfdataindia.enrichment import local_ter as t

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/stage_ter_local.py"
spec = importlib.util.spec_from_file_location("stage_ter_local_cli", SCRIPT)
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)
PERIOD = "12-2026"


@pytest.fixture(autouse=True)
def no_live(monkeypatch):
    import socket
    import subprocess
    import psycopg
    import requests

    calls = []

    def forbidden(*args, **kwargs):
        calls.append(True)
        raise AssertionError("LIVE_OPERATION_FORBIDDEN")

    for obj, key in [
        (socket, "socket"),
        (subprocess, "run"),
        (subprocess, "Popen"),
        (psycopg, "connect"),
        (requests.sessions.Session, "request"),
    ]:
        monkeypatch.setattr(obj, key, forbidden)
    yield
    assert not calls


def row(code="OPAQUE/SOURCE/1", date="2026-12-01"):
    return dict(
        zip(
            t.FIELDS,
            [
                code,
                "Synthetic scheme",
                "Open Ended",
                "Synthetic category",
                date,
                1,
                0,
                0,
                0,
                1,
                0,
                0,
                0,
                0,
                0,
            ],
        )
    )


def bundle(tmp_path, rows=None, *, source_transform=None, verification_transform=None):
    rows = [row()] if rows is None else rows
    doc = {
        "source": "synthetic-official-source-claim",
        "financial_year": "2026-2027",
        "month": PERIOD,
        "captured_at": "2026-12-13T05:22:18",
        "total_records": len(rows),
        "data": rows,
    }
    if source_transform:
        source_transform(doc)
    verification = {
        "source_metadata": {
            k: doc[k] for k in ("source", "financial_year", "month", "captured_at")
        },
        "workbook_headers": list(t.HEADERS),
        "workbook_sheet": "TER_Revised",
        "workbook_rows": len(rows),
        "json_rows": len(rows),
        "skipped_blank_name_rows": 2,
        "workbook_json_equal_under_existing_converter": True,
    }
    verification["source_metadata"]["total_records"] = str(len(rows))
    if verification_transform:
        verification_transform(verification)
    raw = json.dumps(doc, allow_nan=False).encode()
    files = {
        "json": raw,
        "xlsx": b"PK\x03\x04SYNTHETIC_ORIGINAL_NOT_PARSED",
        "converter": b"raise AssertionError('MUST_NOT_EXECUTE')\n",
        "verification": json.dumps(verification).encode(),
    }
    pins = {}
    for key, content in files.items():
        path = tmp_path / key
        path.write_bytes(content)
        pins[key] = {"path": str(path), "bytes": len(content), "sha256": t.digest(content)}
    register = {
        "nav_excluded": True,
        "files": [
            dict(
                pins[k],
                dataset="TER",
                read_only_input=True,
                official_source_intake="OWNER_ACCEPTED",
            )
            for k in ("json", "xlsx")
        ],
    }
    path = tmp_path / "register"
    content = json.dumps(register).encode()
    path.write_bytes(content)
    pins["register"] = {"path": str(path), "bytes": len(content), "sha256": t.digest(content)}
    manifest = {
        "format": t.FORMAT,
        "source_profile": t.PROFILE,
        "period": PERIOD,
        "financial_year": "2026-2027",
        "official_source_intake": "OWNER_ACCEPTED",
        "authority_reference": "synthetic owner source-only authorization",
        "converter_symbol": "_convert_ter_excel",
        "files": pins,
    }
    path = tmp_path / "manifest.json"
    content = json.dumps(manifest).encode()
    path.write_bytes(content)
    return path, t.digest(content), manifest


def invoke(manifest, digest, output, period=PERIOD):
    return cli.main(
        [
            "--manifest",
            str(manifest),
            "--manifest-sha256",
            digest,
            "--period",
            period,
            "--output",
            str(output),
        ]
    )


def staged(tmp_path, rows=None):
    path, digest, manifest = bundle(tmp_path, rows)
    out = tmp_path / "result.json"
    code = invoke(path, digest, out)
    return json.loads(out.read_bytes()), code, manifest


def assert_local(result):
    assert result["official_source_intake"] == "OWNER_ACCEPTED"
    assert result["canonical_identity"] == "UNRESOLVED"
    assert (
        result["publication_allowed"]
        is result["database_loaded"]
        is result["accepted_head_changed"]
        is False
    )
    assert all(r["canonical_target"] is None for r in result["rows"])
    assert result["lineage"]["workbook_xml_numeric_spelling_preserved"] is False


def test_source_fact_grain_both_plans_percent_and_complete_lineage(tmp_path):
    result, code, manifest = staged(tmp_path)
    assert code == 0
    assert_local(result)
    assert result["report"]["source_rows"] == 1 and len(result["facts"]) == 10
    assert {tuple(f["key"]) for f in result["facts"]} == {
        (result["snapshot_id"], 1, plan, measure[1])
        for _, plan in t.PLANS
        for measure in t.MEASURES
    }
    assert {f["unit"] for f in result["facts"]} == {"PERCENT"}
    assert (
        result["facts"][0]["expense_basis"] == "BER"
        and result["facts"][4]["expense_basis"] == "TER"
    )
    assert result["facts"][0]["value"] == "1"  # Never /100.
    assert result["lineage"]["field_lineage"]["r_ber"]["workbook_column"] == 6
    assert result["lineage"]["field_lineage"]["r_ber"]["workbook_row"] is None
    assert result["lineage"]["workbook_blank_name_rows_omitted_by_converter"] == 2
    assert result["lineage"]["capture_timezone"] == "UNKNOWN_NO_OFFSET"
    assert result["mapping_worklist"][0]["state"] == "UNRESOLVED"
    assert result["rows"][0]["plan_availability"] == "NOT_INFERRED_FROM_RATES"


@pytest.mark.parametrize(
    "field,value,state",
    [
        ("r_ber", None, "MISSING"),
        ("r_ber", "", "MISSING"),
        ("r_ber", "N/A", "NOT_APPLICABLE"),
        ("r_ber", True, "INVALID"),
        ("r_ber", "1.0", "INVALID"),
        ("r_ber", -1, "INVALID"),
        ("r_ber", 101, "INVALID"),
        ("r_ber", 0.00001, "INVALID"),
    ],
)
def test_missing_invalid_not_applicable_do_not_become_zero_or_block_other_plan(
    tmp_path, field, value, state
):
    item = row()
    item[field] = value
    result, code, _ = staged(tmp_path, [item])
    assert code == 3 and result["facts"][0]["value_state"] == state
    assert result["facts"][0]["value"] is None
    assert result["report"]["component_sums"][field] is None
    assert all(f["validation"] == "VALIDATED_SOURCE_VALUE" for f in result["facts"][5:])
    assert len(result["facts"]) == 10
    assert_local(result)


def test_absent_rate_is_accounted_and_extra_field_is_held_without_dropping_other_row(tmp_path):
    bad = row()
    del bad["r_ber"]
    bad["unexpected"] = 42
    result, code, _ = staged(tmp_path, [bad, row("OTHER")])
    assert code == 3 and len(result["rows"]) == 2 and len(result["facts"]) == 20
    assert result["facts"][0]["reason"] == "FIELD_ABSENT"
    assert result["facts"][0]["validation"] == "HELD_ROW"
    assert result["rows"][1]["disposition"] == "VALIDATED_SOURCE_ROW"
    assert sum(result["report"]["row_dispositions"].values()) == 2


@pytest.mark.parametrize("dated", ["2026-11-30", "2026-12-32", "2026-12-1", None])
def test_bad_date_or_month_retains_row_and_never_uses_capture_time(tmp_path, dated):
    item = row()
    item["ter_date"] = dated
    result, code, _ = staged(tmp_path, [item])
    assert code == 3 and result["rows"][0]["source_date"] is None
    assert result["dated_latest_by_source_code"][0]["state"] == "HELD_UNORDERABLE_DATE"
    assert result["dated_latest_by_source_code"][0]["selected_source_row"] is None
    assert all(f["source_date"] is None for f in result["facts"])


@pytest.mark.parametrize(
    "change", ["period", "fy", "count", "capture", "headers", "equality", "verification-period"]
)
def test_binding_or_metadata_drift_stops_before_output(tmp_path, change, capsys):
    def source(doc):
        if change == "period":
            doc["month"] = "11-2026"
        if change == "fy":
            doc["financial_year"] = "2025-2026"
        if change == "count":
            doc["total_records"] = True
        if change == "capture":
            doc["captured_at"] = "2026-12-13"

    def verification(v):
        if change == "headers":
            v["workbook_headers"][5:7] = reversed(v["workbook_headers"][5:7])
        if change == "equality":
            v["workbook_json_equal_under_existing_converter"] = False
        if change == "verification-period":
            v["source_metadata"]["month"] = "11-2026"

    path, digest, _ = bundle(tmp_path, source_transform=source, verification_transform=verification)
    out = tmp_path / "result"
    assert invoke(path, digest, out) == 2 and not out.exists()
    assert capsys.readouterr() == ("", "TER_LOCAL_INTAKE_STOP\n")


@pytest.mark.parametrize(
    "kind", ["json", "xlsx", "converter", "verification", "register", "manifest"]
)
def test_each_pinned_original_rejects_changed_bytes_no_fallback(tmp_path, kind):
    path, digest, manifest = bundle(tmp_path)
    changed = path if kind == "manifest" else Path(manifest["files"][kind]["path"])
    changed.write_bytes(changed.read_bytes() + b" ")
    assert invoke(path, digest, tmp_path / "out") == 2
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize("conflicting", [False, True])
def test_equal_date_duplicates_and_conflicts_preserve_occurrences_hold_latest(
    tmp_path, conflicting
):
    first, second = row(), row()
    if conflicting:
        second["scheme_name"] = "Different observed name"
    result, code, _ = staged(tmp_path, [first, second])
    assert code == 3 and len(result["rows"]) == 2 and len(result["facts"]) == 20
    assert len(result["code_date_collisions"]) == 1
    assert result["code_date_collisions"][0]["source_rows"] == [1, 2]
    assert result["dated_latest_by_source_code"][0]["state"] == "HELD_EQUAL_DATE_COLLISION"
    assert result["dated_latest_by_source_code"][0]["selected_source_row"] is None
    assert all(f["validation"] == "HELD_COLLISION" for f in result["facts"])


def test_latest_uses_actual_date_not_row_order_or_forward_filling(tmp_path):
    newest, old = row(date="2026-12-13"), row(date="2026-12-01")
    newest["scheme_name"] = "Observed different name"
    newest["r_ber"] = None
    result, code, _ = staged(tmp_path, [newest, old])
    latest = result["dated_latest_by_source_code"][0]
    assert code == 3 and latest["selected_source_row"] == 1
    assert (
        latest["latest_observed_source_date"] == "2026-12-13" and latest["forward_filled"] is False
    )
    assert result["facts"][0]["value"] is None
    assert len(result["report"]["codes_with_multiple_source_names"]) == 1
    assert result["report"]["canonical_links_verified"] == 0


def test_component_residual_is_exact_held_and_not_repaired(tmp_path):
    item = row()
    item["r_ter"] = 1.0001
    with localcontext() as context:
        context.prec = 3
        result, code, _ = staged(tmp_path, [item])
    assert code == 3
    assert result["rows"][0]["component_checks"]["REGULAR"]["residual"] == "-0.0001"
    assert result["facts"][4]["value"] == "1.0001"
    assert all(f["validation"] == "HELD_RECONCILIATION" for f in result["facts"][:5])
    assert all(f["validation"] == "VALIDATED_SOURCE_VALUE" for f in result["facts"][5:])


def test_create_only_replay_and_originals_unchanged(tmp_path, capsys):
    path, digest, manifest = bundle(tmp_path)
    before = {k: Path(v["path"]).read_bytes() for k, v in manifest["files"].items()}
    one, two = tmp_path / "one", tmp_path / "two"
    assert invoke(path, digest, one) == invoke(path, digest, two) == 0
    assert one.read_bytes() == two.read_bytes()
    assert invoke(path, digest, one) == 2
    assert invoke(path, digest, manifest["files"]["json"]["path"]) == 2
    assert all(Path(manifest["files"][k]["path"]).read_bytes() == raw for k, raw in before.items())
    assert capsys.readouterr() == ("", "TER_LOCAL_INTAKE_STOP\nTER_LOCAL_INTAKE_STOP\n")


def test_changed_source_revision_has_distinct_snapshot(tmp_path):
    first_dir, second_dir = tmp_path / "a", tmp_path / "b"
    first_dir.mkdir()
    second_dir.mkdir()
    first, _, _ = staged(first_dir)
    item = row()
    item["scheme_name"] = "Changed export revision"
    second, _, _ = staged(second_dir, [item])
    assert first["snapshot_id"] != second["snapshot_id"]
    assert_local(first)
    assert_local(second)


def test_import_graph_is_local_and_no_acceptance_or_collector_entrypoint():
    tree = ast.parse(Path(t.__file__).read_text())
    modules = {n.module.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    modules |= {
        v.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import) for v in n.names
    }
    assert modules == {
        "collections",
        "dataclasses",
        "datetime",
        "decimal",
        "hashlib",
        "json",
        "os",
        "pathlib",
        "re",
        "stat",
    }
    assert not any(
        v in Path(t.__file__).read_text()
        for v in ("psycopg", "requests", "openpyxl", "subprocess", "getenv")
    )


def repin_json(tmp_path, manifest, raw):
    path = Path(manifest["files"]["json"]["path"])
    path.write_bytes(raw)
    manifest["files"]["json"].update(bytes=len(raw), sha256=t.digest(raw))
    register_path = Path(manifest["files"]["register"]["path"])
    register = json.loads(register_path.read_bytes())
    register["files"][0].update(bytes=len(raw), sha256=t.digest(raw))
    content = json.dumps(register).encode()
    register_path.write_bytes(content)
    manifest["files"]["register"].update(bytes=len(content), sha256=t.digest(content))
    path = tmp_path / "manifest.json"
    content = json.dumps(manifest).encode()
    path.write_bytes(content)
    return path, t.digest(content)


@pytest.mark.parametrize("token", [b"NaN", b"Infinity", b"-Infinity", b'1,"r_ber":1'])
def test_duplicate_and_nonfinite_json_fail_at_real_cli_boundary(tmp_path, token, capsys):
    path, digest, manifest = bundle(tmp_path)
    raw = (
        Path(manifest["files"]["json"]["path"])
        .read_bytes()
        .replace(b'"r_ber": 1', b'"r_ber": ' + token, 1)
    )
    path, digest = repin_json(tmp_path, manifest, raw)
    assert invoke(path, digest, tmp_path / "out") == 2
    assert not (tmp_path / "out").exists()
    assert capsys.readouterr() == ("", "TER_LOCAL_INTAKE_STOP\n")


def test_raw_numeric_spelling_is_json_not_xml_and_no_rounding(tmp_path):
    path, digest, manifest = bundle(tmp_path)
    raw = (
        Path(manifest["files"]["json"]["path"])
        .read_bytes()
        .replace(b'"r_ber": 1', b'"r_ber": 1.0000', 1)
    )
    path, digest = repin_json(tmp_path, manifest, raw)
    assert invoke(path, digest, tmp_path / "out") == 0
    result = json.loads((tmp_path / "out").read_bytes())
    assert result["facts"][0]["numeric_spelling"] == result["facts"][0]["value"] == "1.0000"
    assert result["rows"][0]["source_record"]["r_ber"] == {"json_number": "1.0000"}
    assert result["lineage"]["workbook_xml_numeric_spelling_preserved"] is False


@pytest.mark.parametrize("invalid", [None, "", [], {"type": "Open Ended"}])
def test_invalid_source_identity_fields_hold_only_that_row(tmp_path, invalid):
    bad = row()
    bad["scheme_type"] = invalid
    result, code, _ = staged(tmp_path, [bad, row("OTHER")])
    assert code == 3 and result["rows"][0]["disposition"] == "HELD_SOURCE_ROW"
    assert result["rows"][1]["disposition"] == "VALIDATED_SOURCE_ROW"
    assert len(result["facts"]) == 20


def test_missing_code_and_malformed_row_remain_accounted_not_name_joined(tmp_path):
    missing = row()
    missing["nsdl_scheme_code"] = None
    result, code, _ = staged(tmp_path, [missing, "MALFORMED_ROW", row("OPAQUE")])
    assert code == 3
    assert result["report"]["missing_source_code_rows"] == [1, 2]
    assert len(result["rows"]) == 3 and len(result["facts"]) == 30
    assert len(result["mapping_worklist"]) == 1
    assert_local(result)


def test_symlink_and_wrong_registration_are_not_fallbacks(tmp_path):
    path, digest, manifest = bundle(tmp_path)
    actual = Path(manifest["files"]["xlsx"]["path"])
    backup = tmp_path / "original-copy"
    actual.rename(backup)
    actual.symlink_to(backup)
    assert invoke(path, digest, tmp_path / "out") == 2
    assert not (tmp_path / "out").exists()


def test_zero_rates_cannot_assert_plan_availability_or_amfi_identity(tmp_path):
    item = row("123456")
    for key in t.RATES:
        item[key] = 0
    result, code, _ = staged(tmp_path, [item])
    assert code == 0 and {f["value_state"] for f in result["facts"]} == {"ZERO"}
    assert result["rows"][0]["plan_availability"] == "NOT_INFERRED_FROM_RATES"
    assert result["mapping_worklist"][0]["nsdl_scheme_code"] == "123456"
    assert (
        "amfi_code" not in result["rows"][0] and result["report"]["canonical_links_verified"] == 0
    )


def test_transform_revision_is_part_of_snapshot_binding(tmp_path, monkeypatch):
    path, digest, manifest = bundle(tmp_path)
    original = t.stage(path.read_bytes(), PERIOD)
    changed_parser = tmp_path / "synthetic-parser.py"
    changed_parser.write_text("# synthetic parser revision\n")
    monkeypatch.setattr(t, "__file__", str(changed_parser))
    revised = t.stage(path.read_bytes(), PERIOD)
    assert original["snapshot_id"] != revised["snapshot_id"]
    assert revised["lineage"]["binding"]["parser_sha256"] == t.digest(changed_parser.read_bytes())


@pytest.mark.parametrize("key", ["json_rows", "workbook_rows", "skipped_blank_name_rows"])
def test_verification_boolean_is_not_a_row_count(tmp_path, key):
    path, digest, manifest = bundle(
        tmp_path, verification_transform=lambda v: v.update({key: True})
    )
    assert invoke(path, digest, tmp_path / "out") == 2
    assert not (tmp_path / "out").exists()


def test_unknown_source_date_prevents_selecting_an_older_known_row(tmp_path):
    unknown = row()
    unknown["ter_date"] = "invalid"
    result, code, _ = staged(tmp_path, [row(), unknown])
    latest = result["dated_latest_by_source_code"][0]
    assert code == 3 and latest["state"] == "HELD_UNORDERABLE_DATE"
    assert latest["latest_observed_source_date"] == "2026-12-01"
    assert latest["selected_source_row"] is None


def test_registered_source_mismatch_fails_even_with_a_pinned_manifest(tmp_path):
    path, digest, manifest = bundle(tmp_path)
    rp = Path(manifest["files"]["register"]["path"])
    register = json.loads(rp.read_bytes())
    register["files"][0]["official_source_intake"] = "UNKNOWN"
    raw = json.dumps(register).encode()
    rp.write_bytes(raw)
    manifest["files"]["register"].update(sha256=t.digest(raw), bytes=len(raw))
    raw = json.dumps(manifest).encode()
    path.write_bytes(raw)
    assert invoke(path, t.digest(raw), tmp_path / "out") == 2
    assert not (tmp_path / "out").exists()
