"""Synthetic directory/browser/HTTPS/archive evidence. No live source request."""

from datetime import datetime, timedelta, timezone
import hashlib
import json

import pytest

from mfdataindia.enrichment import (
    hdfc_directory_candidate as register,
    hdfc_review_source as source,
)
from mfdataindia.enrichment import factsheet_vertex as v, factsheet_vertex_run as runner
from mfdataindia.enrichment import hdfc_review_pilot as pilot
from mfdataindia.review.policy import fingerprint
from test_amc_coverage import frame
from test_hdfc_review_pilot import fixture_inputs


@pytest.mark.parametrize(
    "href,status",
    [
        (source.TARGET, "EXACT_TARGET_OBSERVED"),
        (source.CANONICAL, "CANONICAL_ONLY_VERSION_UNVERIFIED"),
        ("https://files.hdfcfund.com/December.pdf", "HDFC_HREF_DIFFERS"),
        (source.CANONICAL + "?VersionId=OTHER", "HDFC_HREF_DIFFERS"),
        ("", "HDFC_HREF_NOT_OBSERVED"),
    ],
)
def test_directory_preserves_observed_href_separate_from_owner_candidate(href, status):
    content = frame(
        [{"mf_id": "9", "mf_name": "HDFC Mutual Fund", "amc_monthly_mf_factsheets": href}],
        ["HDFC Mutual Fund"] if href else [],
    )
    digest = hashlib.sha256(content).hexdigest()
    result = register.parse_hdfc_candidate(
        content,
        expected_sha256=digest,
        observed_at=datetime(2026, 12, 9, tzinfo=timezone.utc),
        capture_receipt_sha256="a" * 64,
    )
    assert result["comparison"] == status and result["observed_hdfc_href"] == (href or None)
    assert result["owner_supplied_target"] == source.TARGET
    assert result["acquisition_authorized"] is False  # census never allocates.
    assert result["original_bytes_hash_date_size_generation"] == "UNVERIFIED"
    assert result["candidate_sha256"] == fingerprint(
        {k: val for k, val in result.items() if k != "candidate_sha256"}
    )
    if href == source.CANONICAL:
        assert result["observed_version_id"] is None
    # Historical parse_directory still returns its original census shape.
    assert set(register.parse_directory(content)[0]) == {
        "member_id",
        "name",
        "listed_factsheet_url",
    }


def test_directory_missing_or_bad_original_cannot_claim_current_evidence():
    with pytest.raises(ValueError):
        register.parse_hdfc_candidate(
            b"<html/>",
            expected_sha256="0" * 64,
            observed_at=datetime.now(timezone.utc),
            capture_receipt_sha256="a" * 64,
        )


def plan_for(root, delivery="official_https"):
    stamp = datetime.now(timezone.utc)
    return {
        "format": "hdfc-october-source-plan-v1",
        "operation_id": "op-hdfc-source-20990101a",
        "source_url": source.TARGET,
        "canonical_listing_url": source.CANONICAL,
        "authority_sha256": fingerprint(source.policy()),
        "history_root": str(root.resolve()),
        "prior_effects": "RECONCILED_NO_ACTIVE_OR_UNCERTAIN_DELIVERY",
        "prior_reconciliation_sha256": "a" * 64,
        "delivery": delivery,
        "edition_page": 1,
        "start_window_start": (stamp - timedelta(minutes=1)).isoformat(),
        "start_window_end": (stamp + timedelta(minutes=10)).isoformat(),
    }


def cli(root, plan, mode, extra=()):
    path = root / "source-plan.json"
    path.write_bytes(v.canonical(plan))
    return [
        mode,
        "--plan",
        str(path),
        "--history",
        str(root),
        "--approved-plan-sha256",
        hashlib.sha256(path.read_bytes()).hexdigest(),
        *extra,
    ]


def test_exact_allocation_does_not_relax_generic_query_or_discovery_guards():
    from mfdataindia.enrichment import acquisition, hdfc_discovery, pdf_source_dispatch

    assert source._exact(source.TARGET, {"files.hdfcfund.com"}) == source.TARGET
    for url in (
        source.CANONICAL,
        source.TARGET + "&x=1",
        source.TARGET + "#x",
        source.CANONICAL + "?VersionId=OTHER",
        source.TARGET.replace("files.hdfcfund.com", "evil.invalid"),
    ):
        with pytest.raises(ValueError):
            source._exact(url, {"files.hdfcfund.com"})
    with pytest.raises(ValueError):
        acquisition.public_url(source.TARGET, {"files.hdfcfund.com"})
    assert not hdfc_discovery.eligible(source.TARGET)
    with pytest.raises(ValueError, match="unallocated"):
        pdf_source_dispatch.require_source_authority()
    original = fixture_inputs()[0]["original"]
    assert (
        pilot.load(pilot.Original, {**original, "source_url": source.TARGET}).source_url
        == source.TARGET
    )
    with pytest.raises(ValueError):
        pilot.load(pilot.Original, {**original, "source_url": source.TARGET + "&other=1"})


@pytest.mark.parametrize("fault", [None, "timeout", "http403", "wrong-edition", "size"])
def test_capture_real_main_one_delivery_and_no_replay(tmp_path, monkeypatch, capsys, fault):
    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    plan = plan_for(root)
    calls = []

    def fetch(url, hosts, **kwargs):
        calls.append(url)
        assert (root / "source-intent.json").exists()
        assert url == source.TARGET and hosts == {"files.hdfcfund.com"}
        assert kwargs["maximum"] == 8 * 1024 * 1024 and kwargs["timeout"] == 20
        assert kwargs["allow_redirects"] is False
        if fault in {"timeout", "http403"}:
            raise TimeoutError("SYNTHETIC_SECRET_MARKER")
        pdf = fixture_inputs(
            "30 September 2026" if fault == "wrong-edition" else "31 October 2026"
        )[1]
        if fault == "size":
            pdf = b"%PDF-" + b"x" * (8 * 1024 * 1024)
        return {"content": pdf}

    monkeypatch.setattr(source.acquisition, "_fetch", fetch)
    monkeypatch.setattr(
        runner.requests, "Session", lambda: pytest.fail("no archive or DB during capture")
    )
    assert source.main(cli(root, plan, "capture")) == int(fault is not None)
    result = json.loads(capsys.readouterr().out)
    assert result["publication"] == "NOT_ATTEMPTED"
    assert "SYNTHETIC_SECRET_MARKER" not in json.dumps(result)
    assert source.main(cli(root, plan, "capture")) == 1
    capsys.readouterr()
    assert calls == [source.TARGET]
    assert not (root / "archive-intent.json").exists()
    if fault is None:
        receipt = json.loads((root / "source-completed.json").read_bytes())
        assert receipt["source_url"] == source.TARGET and receipt["physical_page_count"] == 5
        assert receipt["reporting_date"] == "2026-10-31"


def test_source_preflight_unknown_prior_effects_no_actions(tmp_path, monkeypatch, capsys):
    tmp_path.chmod(0o700)
    plan = plan_for(tmp_path)
    monkeypatch.setattr(source.acquisition, "_fetch", lambda *a, **k: pytest.fail("no fetch"))
    monkeypatch.setattr(runner, "attached_access", lambda: pytest.fail("no auth"))
    assert source.main(cli(tmp_path, plan, "validate")) == 0
    capsys.readouterr()
    plan["prior_effects"] = "UNKNOWN"
    assert source.main(cli(tmp_path, plan, "capture")) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["effect"] == "NO_ACTION_THIS_INVOCATION"
    assert not (tmp_path / "source-intent.json").exists()


def test_browser_delivery_records_only_existing_download_without_open_or_get(
    tmp_path, monkeypatch, capsys
):
    tmp_path.chmod(0o700)
    original = tmp_path / "download.pdf"
    original.write_bytes(fixture_inputs()[1])
    plan = plan_for(tmp_path, "normal_browser")
    monkeypatch.setattr(
        source.acquisition, "_fetch", lambda *a, **k: pytest.fail("no second download")
    )
    assert source.main(cli(tmp_path, plan, "capture", ["--downloaded", str(original)])) == 0
    capsys.readouterr()
    receipt = json.loads((tmp_path / "source-completed.json").read_bytes())
    assert receipt["delivery_provenance"] == "OPERATOR_REPORTED_NORMAL_BROWSER_DOWNLOAD"
    assert receipt["timestamp_basis"] == "LOCAL_RECORDING_NOT_BROWSER_RETRIEVAL"


@pytest.mark.parametrize("fault", [None, "upload", "readback", "receipt", "close"])
def test_archive_reuses_existing_helper_one_post_pinned_generation(
    tmp_path, monkeypatch, capsys, fault
):
    import base64
    from types import SimpleNamespace

    tmp_path.chmod(0o700)
    original = tmp_path / "download.pdf"
    content = fixture_inputs()[1]
    original.write_bytes(content)
    plan = plan_for(tmp_path, "normal_browser")
    assert source.main(cli(tmp_path, plan, "capture", ["--downloaded", str(original)])) == 0
    capsys.readouterr()
    calls = []

    class Response:
        status_code = 200

        def json(self):
            return {
                "bucket": runner.ARCHIVE_BUCKET,
                "name": "official-monthly-facts/hdfc-flexi-cap/"
                + hashlib.sha256(content).hexdigest()
                + ".pdf",
                "size": str(len(content)),
                "generation": "123",
                "md5Hash": base64.b64encode(
                    hashlib.md5(content, usedforsecurity=False).digest()
                ).decode(),
            }

        def iter_content(self, size):
            if fault == "readback":
                raise OSError("SYNTHETIC_SECRET_MARKER")
            yield content

        def close(self):
            pass

    class Session:
        def mount(self, *args):
            pass

        def post(self, url, **kwargs):
            calls.append("POST")
            assert (tmp_path / "archive-intent.json").exists()
            assert kwargs["params"]["ifGenerationMatch"] == "0"
            if fault == "upload":
                raise TimeoutError("SYNTHETIC_SECRET_MARKER")
            return Response()

        def get(self, url, **kwargs):
            calls.append("GET")
            assert kwargs["params"] == {"alt": "media", "generation": "123"}
            return Response()

        def close(self):
            if fault == "close":
                raise OSError("SYNTHETIC_SECRET_MARKER")

    monkeypatch.setattr(runner.requests, "Session", Session)
    monkeypatch.setattr(
        runner, "attached_access", lambda: SimpleNamespace(token="SYNTHETIC_SECRET_MARKER")
    )
    create = runner.FileLedger.create

    def write(self, name, value):
        if name == "archive-completed.json" and fault == "receipt":
            raise OSError("SYNTHETIC_SECRET_MARKER")
        return create(self, name, value)

    monkeypatch.setattr(runner.FileLedger, "create", write)
    code = source.main(cli(tmp_path, plan, "archive"))
    result = json.loads(capsys.readouterr().out)
    assert calls.count("POST") == 1
    assert code == int(fault in {"upload", "readback"})
    if fault not in {"upload", "readback"}:
        assert result["state"] == "ORIGINAL_ARCHIVED_VERIFIED"
        assert result["archive"]["generation"] == "123"
    else:
        assert result["effect"] == "UNKNOWN"
    assert "SYNTHETIC_SECRET_MARKER" not in json.dumps(result)
    assert source.main(cli(tmp_path, plan, "archive")) == 1
    capsys.readouterr()
    assert calls.count("POST") == 1
