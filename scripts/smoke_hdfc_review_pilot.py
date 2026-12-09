#!/usr/bin/env python3
"""Packaged real-main preparation with a synthetic PDF; zero providers/DB calls."""

from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
from pathlib import Path
import tempfile

from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject

from mfdataindia.enrichment.factsheet_vertex import canonical
from prepare_hdfc_review_pilot import main


def smoke():
    writer = PdfWriter()
    page = writer.add_blank_page(width=200, height=200)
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
    content = DecodedStreamObject()
    content.set_data(b"BT /F1 10 Tf 10 180 Td (31 October 2026) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(content)
    stream = io.BytesIO()
    writer.write(stream)
    pdf = stream.getvalue()
    digest = hashlib.sha256(pdf).hexdigest()
    catalogue = canonical({"catalogue_version": 1, "rows": []})
    reference = canonical(
        [
            {
                "subject": "document",
                "field": "ter",
                "expected_raw": None,
                "evidence": [],
                "reason": "Synthetic blank page; unavailable",
            }
        ]
    )
    manifest = {
        "format": "hdfc-pro-first-batch-v1",
        "edition_evidence": [
            {"page": 1, "first_line": 1, "last_line": 1, "quote": "31 October 2026"}
        ],
        "original": {
            "format": "hdfc-original-reference-v1",
            "sha256": digest,
            "byte_length": len(pdf),
            "reporting_date": "2026-10-31",
            "physical_page_count": 1,
            "source_url": "https://files.hdfcfund.com/SYNTHETIC.pdf",
            "archive_uri": "gs://tlws_mf_data_source/official-monthly-facts/hdfc-flexi-cap/SYNTHETIC.pdf",
            "archive_generation": "1",
            "capture_receipt_sha256": "0" * 64,
            "captured_at": "2026-12-09T00:00:00Z",
        },
        "catalogue_version": 1,
        "catalogue_sha256": hashlib.sha256(catalogue).hexdigest(),
        "selected_pages": [1],
        "decoder_windows": [[1, 1]],
        "subjects": [
            {
                "key": "document",
                "label": "SYNTHETIC blank PDF",
                "scope": "document",
                "identity": None,
                "candidate_codes": [],
                "identity_evidence": [],
                "reason": "Package mechanics only, not issuer evidence",
            }
        ],
        "sections": ["SYNTHETIC"],
        "references": json.loads(reference),
        "independent_reference_sha256": hashlib.sha256(reference).hexdigest(),
    }
    now = datetime.now(timezone.utc)
    runtime = {
        "format": "hdfc-pro-review-runtime-v1",
        "source_commit": "0" * 40,
        "image": "asia-south1-docker.pkg.dev/trillionlane-dev/tlws-mf-data-dev/mfdataindia@sha256:"
        + "0" * 64,
        "start_window_start": now.isoformat(),
        "start_window_end": (now + timedelta(minutes=10)).isoformat(),
        "process_seconds": 1500,
        "job_seconds": 1500,
        "parallelism": 1,
        "retries": 0,
        "reserve_usd": "9",
    }
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        args = ["prepare"]
        for key, value in {
            "manifest": manifest,
            "pdf": pdf,
            "catalogue": catalogue,
            "reference": reference,
            "runtime": runtime,
        }.items():
            path = root / key
            path.write_bytes(value if isinstance(value, bytes) else canonical(value))
            args.extend(["--" + key, str(path)])
        output = root / "prepared"
        args.extend(["--operation-id", "op-hdfc-pro-review-20990101z", "--output-dir", str(output)])
        captured = io.StringIO()
        with redirect_stdout(captured):
            code = main(args)
        assert code == 0
        receipt = json.loads(captured.getvalue())
        assert receipt["provider_calls"] == receipt["database_connections"] == 0
        assert receipt["spent_operation_identity"] is False
        plan = json.loads((output / "PLAN.private.json").read_bytes())
        assert plan["maximum_vertex_rpcs"] == 2 and plan["paid_execution_authorized"] is False
        assert plan["model"] == "gemini-3.1-pro-preview"
    print("HDFC packaged zero-call preparation passed")


if __name__ == "__main__":
    smoke()
