"""Synthetic, provider-free first-batch contract; not October source evidence."""

import base64
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from importlib.metadata import version
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path

from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
import pytest

from mfdataindia.enrichment import factsheet_vertex as vertex, factsheet_vertex_run as runner
from mfdataindia.enrichment import hdfc_review_pilot as pilot, hdfc_review_vertex as profile
from mfdataindia.enrichment import hdfc_review_store as store
from mfdataindia.review.policy import fingerprint

pytestmark = pytest.mark.skipif(
    version("pypdf") != "6.21.4",
    reason="retained HDFC pilot requires its original pinned PDF image",
)

ROOT = Path(__file__).resolve().parents[1]
OP = "op-hdfc-pro-review-20261209a"


def fixture_inputs(edition_text="31 October 2026"):
    writer = PdfWriter()
    text = [
        "HDFC Synthetic Fund Regular GROWTH INF179K01608",
        "Closing AUM 123.45 INR crore as of " + edition_text,
        "Regular BER 1.27 percent. Not TER.",
    ]
    for _ in range(5):
        page = writer.add_blank_page(width=400, height=400)
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        page[NameObject("/Resources")] = DictionaryObject(
            {NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})}
        )
        stream = DecodedStreamObject()
        stream.set_data(
            (
                "BT /F1 10 Tf 10 380 Td " + " T* ".join(f"({line}) Tj" for line in text) + " ET"
            ).encode()
        )
        page[NameObject("/Contents")] = writer._add_object(stream)
    out = io.BytesIO()
    writer.write(out)
    pdf = out.getvalue()
    sha = hashlib.sha256(pdf).hexdigest()
    catalogue = vertex.canonical(
        {
            "catalogue_version": 126,
            "rows": [
                {
                    "amfi_scheme_code": 101762,
                    "scheme_name": "HDFC Synthetic Fund",
                    "plan_type": "REGULAR",
                    "option_type": "GROWTH",
                    "isin_growth_or_div_payout": "INF179K01608",
                    "isin_div_reinvest": None,
                }
            ],
        }
    )
    evidence = {"page": 1, "first_line": 1, "last_line": 1, "quote": "\n".join(text)}
    # pypdf may join T* lines when no leading is set. Use its actual output.
    pages = pilot.monthly_pdf.extract(pdf, start=1, end=2)["pages"]
    evidence["quote"] = pages[0]["text"].splitlines()[0]
    reference = [
        {
            "subject": "regular",
            "field": "closing_aum",
            "expected_raw": "123.45",
            "evidence": [evidence],
            "reason": "Independent synthetic reference, not issuer acceptance",
        },
        {
            "subject": "regular",
            "field": "ter",
            "expected_raw": None,
            "evidence": [],
            "reason": "Not disclosed",
        },
    ]
    reference_raw = vertex.canonical(reference)
    manifest = {
        "format": "hdfc-pro-first-batch-v1",
        "edition_evidence": [evidence],
        "original": {
            "format": "hdfc-original-reference-v1",
            "sha256": sha,
            "byte_length": len(pdf),
            "reporting_date": "2026-10-31",
            "physical_page_count": 5,
            "source_url": "https://files.hdfcfund.com/synthetic.pdf",
            "archive_uri": "gs://tlws_mf_data_source/official-monthly-facts/hdfc-flexi-cap/synthetic/"
            + sha
            + ".pdf",
            "archive_generation": "1",
            "capture_receipt_sha256": "a" * 64,
            "captured_at": "2026-12-09T00:00:00Z",
        },
        "catalogue_version": 126,
        "catalogue_sha256": hashlib.sha256(catalogue).hexdigest(),
        "selected_pages": [1, 2],
        "decoder_windows": [[1, 2]],
        "subjects": [
            {
                "key": "regular",
                "label": "Synthetic Regular variant",
                "scope": "regular_variant",
                "identity": {
                    "code": 101762,
                    "amc": "HDFC Mutual Fund",
                    "scheme_name": "HDFC Synthetic Fund",
                    "plan": "REGULAR",
                    "option": "GROWTH",
                    "isins": ["INF179K01608"],
                },
                "candidate_codes": [],
                "identity_evidence": [evidence],
                "reason": "Independent synthetic source/catalogue bridge",
            },
            {
                "key": "direct",
                "label": "Wrong-plan context",
                "scope": "wrong_scope",
                "identity": None,
                "candidate_codes": [],
                "identity_evidence": [],
                "reason": "Direct excluded from Regular claims",
            },
        ],
        "sections": ["Synthetic detail"],
        "references": reference,
        "independent_reference_sha256": hashlib.sha256(reference_raw).hexdigest(),
    }
    now = datetime.now(timezone.utc).replace(microsecond=0)
    runtime = {
        "format": "hdfc-pro-review-runtime-v1",
        "source_commit": "b" * 40,
        "image": "asia-south1-docker.pkg.dev/trillionlane-dev/tlws-mf-data-dev/mfdataindia@sha256:"
        + "c" * 64,
        "start_window_start": (now - timedelta(minutes=1)).isoformat(),
        "start_window_end": (now + timedelta(minutes=10)).isoformat(),
        "process_seconds": 1500,
        "job_seconds": 1500,
        "parallelism": 1,
        "retries": 0,
        "reserve_usd": "9",
    }
    return manifest, pdf, catalogue, reference_raw, runtime


@pytest.fixture(scope="module")
def prepared():
    return profile.prepare_case(*fixture_inputs())


def claim(prepared, **changes):
    return {
        "key": "aum",
        "kind": "fact",
        "subject": "regular",
        "field": "closing_aum",
        "raw_label": "Closing AUM",
        "raw_value": "123.45",
        "normalized_value": "123.45",
        "unit": "INR_crore",
        "field_date": "2026-10-31",
        "origin": "printed",
        "status": "candidate",
        "evidence": prepared["manifest"]["references"][0]["evidence"],
        "calculation_inputs": [],
        "formula": None,
        "reason": "Review candidate",
        **changes,
    }


class Transport:
    def __init__(self, case, *, fault=None):
        self.case, self.fault, self.calls = case, fault, []

    def call(self, method, body):
        self.calls.append(method)
        if self.fault == method:
            raise OSError("SYNTHETIC_SECRET_MARKER")
        if method == "countTokens":
            return {"totalTokens": 1000}
        return {
            "modelVersion": profile.MODEL,
            "usageMetadata": {
                "promptTokenCount": 1000,
                "candidatesTokenCount": 200,
                "thoughtsTokenCount": 100,
            },
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {"parts": [{"text": json.dumps({"claims": [claim(self.case)]})}]},
                }
            ],
        }


def execute(case, tmp_path, *, transport=None, ledger=None):
    plan = profile.prepare_plan(OP, [case], runtime_identity=profile.IDENTITY)
    transport = transport or Transport(case)
    result = runner.execute_reviewed(
        plan,
        [case],
        approved_plan_sha256=plan["plan_sha256"],
        transport=transport,
        ledger=ledger or runner.FileLedger(tmp_path),
        profile=profile.PROFILE,
    )
    return result, transport


def test_real_bounded_decoder_bundle_reference_and_no_reference_sent(prepared):
    profile.verify_prepared(prepared)
    assert prepared["bundle"]["physical_pages"] == [1, 2]
    assert base64.b64decode(prepared["bundle"]["derived_pdf_base64"]).startswith(b"%PDF-")
    prompt = vertex.canonical(prepared["vertex_request"]).decode()
    assert "Independent synthetic reference" not in prompt
    assert "candidate_codes" not in prompt
    assert profile.generation_config()["maxOutputTokens"] == 16384
    assert vertex.generation_config()["maxOutputTokens"] == 8192


@pytest.mark.parametrize(
    "change",
    [
        "missing-source",
        "wrong-hash",
        "wrong-count",
        "september",
        "five-pages",
        "four-windows",
        "direct",
        "wrong-plan-proof",
        "catalogue",
        "reference",
    ],
)
def test_rejects_bad_original_selection_identity_and_independent_inputs(change):
    manifest, pdf, catalogue, reference, runtime = fixture_inputs()
    if change == "missing-source":
        manifest["original"]["sha256"] = None
    elif change == "wrong-hash":
        manifest["original"]["sha256"] = "0" * 64
    elif change == "wrong-count":
        manifest["original"]["physical_page_count"] = 136
    elif change == "september":
        manifest["original"]["reporting_date"] = "2026-09-30"
    elif change == "five-pages":
        manifest["selected_pages"] = [1, 2, 3, 4, 5]
    elif change == "four-windows":
        manifest["decoder_windows"] = [[1, 1]] * 4
    elif change == "direct":
        manifest["subjects"][0]["identity"]["plan"] = "DIRECT"
    elif change == "wrong-plan-proof":
        manifest["subjects"][0]["identity_evidence"][0]["quote"] = "Direct"
    elif change == "catalogue":
        catalogue += b" "
    else:
        reference += b" "
    with pytest.raises(ValueError):
        profile.prepare_case(manifest, pdf, catalogue, reference, runtime)


def test_quality_origins_wrong_scope_omission_and_every_page(prepared):
    claims = [
        claim(prepared),
        claim(prepared, key="wrong", subject="direct", field="ber"),
        claim(prepared, key="inferred", field="style", kind="tag", origin="ai_inferred"),
        claim(
            prepared,
            key="derived",
            field="derived_aum",
            origin="calculated",
            calculation_inputs=["aum"],
            formula="__import__('os')",
        ),
    ]
    result = pilot.compare_reply(prepared, vertex.canonical({"claims": claims}))
    assert [r["reason"] for r in result["claims"]] == [
        "SEMANTICS_REQUIRE_OWNER_REVIEW",
        "WRONG_SCOPE_OR_IDENTITY_HELD",
        "AI_INFERENCE_REVIEW_REQUIRED",
        "CALCULATION_REVIEW_REQUIRED",
    ]
    assert result["quality_counts"] == {"MISSING": 1, "RAW_MATCH_PENDING_REVIEW": 1}
    assert len(result["page_coverage"]) == 5
    assert sum(p["state"] == "NOT_IN_FIRST_BATCH" for p in result["page_coverage"]) == 3
    assert not result["facts_accepted"]
    assert claims[0]["raw_value"] == result["claims"][0]["claim"]["raw_value"]


def test_one_count_one_generation_zero_reentry_and_report(prepared, tmp_path):
    result, transport = execute(prepared, tmp_path)
    assert result["state"] == "COMPLETED_CANDIDATES_ONLY"
    assert transport.calls == ["countTokens", "generateContent"]
    assert result["paid_submissions"] == 1
    source, batch = store.batch_document(prepared, result)
    assert source == prepared["manifest"]["original"]
    report = pilot.owner_report(fingerprint(batch), batch)
    assert "UNREVIEWED" in report and "NOT_IN_FIRST_BATCH" in report and "STOP" in report
    assert "MISSING" in report and "123.45" in report
    again, second = execute(prepared, tmp_path)
    assert not second.calls and again["disposition"] == "INSPECT_ONLY"
    assert len(list(tmp_path.glob("*.json"))) <= 7


@pytest.mark.parametrize("fault", ["generateContent", "response-write", "stop-write"])
def test_submission_ambiguity_and_known_response_survive_ledger_failure(prepared, tmp_path, fault):
    class Ledger(runner.FileLedger):
        def create(self, name, value):
            if (
                name in {"hdfc-first-batch-generatecontent-response.json", "stopped.json"}
                and fault != "generateContent"
            ):
                raise OSError("SYNTHETIC_SECRET_MARKER")
            return super().create(name, value)

    result, transport = execute(
        prepared, tmp_path, transport=Transport(prepared, fault=fault), ledger=Ledger(tmp_path)
    )
    assert transport.calls == ["countTokens", "generateContent"]
    assert result["effect"] == (
        "SUBMISSION_POSSIBLE" if fault == "generateContent" else "RESPONSE_RECEIVED"
    )
    assert result["state"] != "LOCAL_VALIDATION_FAILED_NO_DISPATCH_THIS_INVOCATION"
    assert "SYNTHETIC_SECRET_MARKER" not in json.dumps(result)


def test_expired_preflight_and_unknown_profile_never_reserve(prepared, tmp_path):
    changed = deepcopy(prepared)
    for key in ("start_window_start", "start_window_end"):
        changed["runtime"][key] = (
            datetime.fromisoformat(changed["runtime"][key]) - timedelta(days=1)
        ).isoformat()
    result, transport = execute(changed, tmp_path)
    assert not transport.calls and not list(tmp_path.iterdir())
    assert result["effect"] == "NO_VERTEX_SUBMISSION_THIS_INVOCATION"
    with pytest.raises(runner.Stop):
        runner.reviewed_profile("arbitrary-model")


def cli():
    spec = importlib.util.spec_from_file_location(
        "hdfc_pilot_cli", ROOT / "scripts/prepare_hdfc_review_pilot.py"
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_actual_cli_mapping_environment_prepare_and_undispatched_missing_source(tmp_path, capsys):
    values = fixture_inputs()
    names = ("manifest", "pdf", "catalogue", "reference", "runtime")
    paths = []
    for name, value in zip(names, values):
        path = tmp_path / name
        path.write_bytes(value if isinstance(value, bytes) else vertex.canonical(value))
        paths += ["--" + name, str(path)]
    output = tmp_path / "prepared"
    assert (
        cli().main(
            ["prepare", *paths, "--operation-id", OP, "--output-dir", str(output)],
            environ=os.environ,
        )
        == 0
    )
    receipt = json.loads(capsys.readouterr().out)
    assert not receipt["spent_operation_identity"] and receipt["provider_calls"] == 0
    assert (output / "PLAN.private.json").exists()
    bad = deepcopy(values[0])
    bad["original"]["sha256"] = None
    (tmp_path / "manifest").write_bytes(vertex.canonical(bad))
    assert (
        cli().main(["prepare", *paths, "--operation-id", OP, "--output-dir", str(tmp_path / "bad")])
        == 1
    )
    assert not (tmp_path / "bad").exists()
    assert json.loads(capsys.readouterr().out)["provider_calls"] == 0


def test_duplicate_json_members_and_claim_limits():
    with pytest.raises(ValueError):
        pilot.load(pilot.Reply, b'{"claims":[],"claims":[]}')
    with pytest.raises(ValueError):
        pilot.load(pilot.Reply, {"claims": [], "publish": True})


def test_historical_pdf_cannot_be_relabelled_october_even_with_recomputed_hashes():
    with pytest.raises(ValueError, match="PRINTED_EDITION"):
        profile.prepare_case(*fixture_inputs(edition_text="30 September 2026"))


def test_historical_migrations_byte_identical():
    for name, expected in {
        "023_verified_fund_review.sql": "16e18cd8092fc12baa0216687ece92124f82953abb1b61b500128951e8dce0b6",
        "054_hdfc_factsheet_staging.sql": "4b582a6b57f72d649aae79d5505cca86a16d715765cc2c11f0e5591f3a0572de",
    }.items():
        assert hashlib.sha256((ROOT / "sql/optional" / name).read_bytes()).hexdigest() == expected


@pytest.mark.parametrize("fault", ["commit", "rollback", "cleanup", "readback", "report-clock"])
def test_staging_failure_and_cleanup_keep_strongest_effect(prepared, tmp_path, monkeypatch, fault):
    from types import SimpleNamespace
    from psycopg.pq import TransactionStatus

    outcome, _ = execute(prepared, tmp_path / "ledger")
    calls = []

    class Connection:
        autocommit = True
        info = SimpleNamespace(transaction_status=TransactionStatus.IDLE)

        def execute(self, statement):
            calls.append(statement)
            if statement == "COMMIT" and fault == "commit":
                raise OSError("SYNTHETIC_SECRET_MARKER")
            if statement == "ROLLBACK" and fault == "rollback":
                raise OSError("SYNTHETIC_SECRET_MARKER")

        def close(self):
            calls.append("CLOSE")
            if fault == "cleanup":
                raise OSError("SYNTHETIC_SECRET_MARKER")

    monkeypatch.setattr(store, "verify_writer", lambda conn: None)

    def append(conn, source, document):
        if fault in {"readback", "rollback"}:
            raise ValueError("SYNTHETIC_SECRET_MARKER")
        return {
            "source_id": fingerprint(source),
            "batch_id": fingerprint(document),
            "inserted_source": True,
            "inserted_batch": True,
        }

    monkeypatch.setattr(store, "_append_and_readback", append)

    def clock():
        if fault == "report-clock" and "COMMIT" in calls:
            raise OSError("SYNTHETIC_SECRET_MARKER")
        return 0

    result = store.stage(Connection, prepared, outcome, monotonic=clock)
    assert (
        result["effect"]
        == {
            "commit": "UNKNOWN",
            "rollback": "UNKNOWN",
            "cleanup": "COMMITTED_DRAFT_VERIFIED",
            "readback": "ROLLBACK_CONFIRMED",
            "report-clock": "COMMITTED_DRAFT_VERIFIED",
        }[fault]
    )
    assert calls.count("COMMIT") <= 1 and calls.count("ROLLBACK") <= 1
    if fault == "commit":
        assert "ROLLBACK" not in calls
    if fault == "cleanup":
        assert result["state"] == "STAGED_REPORT_PENDING" and result["cleanup_failed"]
    if fault == "report-clock":
        assert result["state"] == "STAGED_REPORT_PENDING"
        assert result["reporting_failed"] and result["timing_failed"]
    assert result["paid_effect"] == "RESPONSE_RECEIVED"
    assert "SYNTHETIC_SECRET_MARKER" not in json.dumps(result)


def test_invalid_response_does_not_open_database_or_resubmit_model(prepared):
    def forbidden():
        raise AssertionError("must not connect")

    result = store.stage(forbidden, prepared, {"effect": "RESPONSE_RECEIVED"})
    assert result["state"] == "LOCAL_VALIDATION_FAILED"
    assert result["paid_effect"] == "RESPONSE_RECEIVED"
