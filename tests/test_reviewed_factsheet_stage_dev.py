"""Provider-free controls for the fixed, separately reviewed DEV evidence entry."""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from mfdataindia.enrichment import reviewed_factsheet_stage_dev as dev
from mfdataindia.enrichment.reviewed_factsheet_stage import parse_reviewed_batch

_CLI_SPEC = importlib.util.spec_from_file_location(
    "stage_e9_evidence_dev", Path(__file__).resolve().parents[1] / "scripts/stage_e9_evidence_dev.py"
)
assert _CLI_SPEC is not None and _CLI_SPEC.loader is not None
cli = importlib.util.module_from_spec(_CLI_SPEC)
_CLI_SPEC.loader.exec_module(cli)

FIXTURE = Path(__file__).parent / "fixtures/e9_reviewed_batch.json"


def reviewed_inputs(monkeypatch):
    batch = FIXTURE.read_bytes()
    source = parse_reviewed_batch(batch)
    families = {r["candidate_tlws_mf_id"] for r in source}
    codes = {family: 100000 + n for n, family in enumerate(sorted(families), 1)}
    rows = []
    for r in source:
        rows.append({
            "batch_sha256": dev.E9_BATCH_SHA256,
            "family_id_current_v152": str(r["candidate_tlws_mf_id"]),
            "representative_regular_growth_code_at_v152": codes[r["candidate_tlws_mf_id"]],
            "field": r["field"],
            "value": r["source_literal"],
            "unit": "INR crore as published" if r["field"] == "closing_aum_crore_inr" else "source literal",
            "metric_as_of": r["metric_as_of"].isoformat() if r["metric_as_of"] else None,
            "date_state": r["date_state"],
            "issuer": r["issuer"],
            "source_scheme_label": r["source_scheme_label"],
            "publisher_edition": r["publisher_edition"],
            "source_pdf_sha256": r["source_pdf_sha256"],
            "source_pdf_page": r["source_pdf_page"],
            "target": "mf_e9.reviewed_factsheet_evidence",
            "identity_state_on_durable_stage": "CANDIDATE_UNVERIFIED",
            "canonical_fund_facts_write": "HELD",
        })
    manifest = {"format": "MFDATA_E9_DURABLE_EVIDENCE_IMPORT_MANIFEST_V1",
                "source_batch_sha256": dev.E9_BATCH_SHA256,
                "snapshot_dataset_version": 152, "rows": rows}
    raw = (json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n").encode()
    monkeypatch.setattr(dev, "DEV_MANIFEST_SHA256", hashlib.sha256(raw).hexdigest())
    return batch, raw, codes


class FakeConnection:
    def __init__(self, codes):
        self.info = SimpleNamespace(dbname="mfdataindia", user="mfdata_ingest")
        self.autocommit = True
        self.version = 152
        self.identities = [{"family_id": str(family), "amfi_scheme_code": code,
                            "plan_type": "REGULAR", "plan_source": "COLUMN",
                            "option_type": "GROWTH", "in_scope": True,
                            "is_active": True, "is_defunct": False}
                           for family, code in codes.items()]
        self.data = {}
        self.sql = []
        self.transactions = 0
        self.one = None
        self.all = None

    @contextmanager
    def transaction(self):
        self.transactions += 1
        before = copy.deepcopy(self.data)
        try:
            yield
        except Exception:
            self.data = before
            raise

    def cursor(self, **_):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def execute(self, sql, params=None):
        self.sql.append(sql)
        self.one = None
        self.all = None
        if sql.startswith("SET "):
            pass
        elif "SELECT dataset_version FROM mf.dataset_summary" in sql:
            self.one = {"dataset_version": self.version}
        elif "FROM mf.fund_family fam" in sql:
            assert len(params[0]) == 18
            assert "fam.tlws_mf_id = ANY(%s::text[])" in sql
            assert all(type(family) is str for family in params[0])
            self.all = self.identities
        elif "INSERT INTO mf_e9.reviewed_factsheet_evidence" in sql:
            key = params["batch_sha256"], params["candidate_tlws_mf_id"], params["field"]
            if key not in self.data:
                self.data[key] = copy.deepcopy(params)
                self.one = (1,)
        elif "FROM mf_e9.reviewed_factsheet_evidence" in sql:
            self.one = self.data.get(tuple(params))
        else:
            raise AssertionError("unexpected SQL")
        return self

    def fetchone(self):
        return self.one

    def fetchall(self):
        return self.all


def test_dev_entry_inserts_36_then_zero_with_unknown_dates_and_no_facts(monkeypatch):
    batch, manifest, codes = reviewed_inputs(monkeypatch)
    conn = FakeConnection(codes)
    first = dev.stage_dev_reviewed_evidence(conn, batch, manifest)
    second = dev.stage_dev_reviewed_evidence(conn, batch, manifest)
    assert first["inserted"] == 36 and first["unchanged"] == 0
    assert second["inserted"] == 0 and second["unchanged"] == 36
    assert first["evidence_sha256"] == second["evidence_sha256"]
    assert first["canonical_fund_facts_writes"] == 0
    assert first["identity_state"] == "CANDIDATE_UNVERIFIED"
    assert len(conn.data) == 36
    assert sum(r["metric_as_of"] is None for r in conn.data.values()) == 23
    assert conn.transactions == 2
    assert not any("fund_facts" in sql for sql in conn.sql)


def test_newer_version_with_exact_same_identity_reports_observed_version(monkeypatch):
    batch, manifest, codes = reviewed_inputs(monkeypatch)
    conn = FakeConnection(codes)
    conn.version = 153
    result = dev.stage_dev_reviewed_evidence(conn, batch, manifest)
    assert result["dataset_version"] == 153
    assert result["inserted"] == 36
    assert len(conn.data) == 36


@pytest.mark.parametrize("drift", ["manifest_hash", "batch_hash", "source_value",
                                    "source_date", "family_code", "scope"])
def test_manifest_or_source_drift_stops_before_transaction(monkeypatch, drift):
    batch, manifest, codes = reviewed_inputs(monkeypatch)
    doc = json.loads(manifest)
    if drift == "manifest_hash":
        manifest += b" "
    elif drift == "batch_hash":
        batch += b" "
    else:
        if drift == "source_value":
            doc["rows"][0]["value"] = "tampered"
        elif drift == "source_date":
            doc["rows"][0]["date_state"] = "UNKNOWN_NOT_STATED"
        elif drift == "family_code":
            doc["rows"][0]["representative_regular_growth_code_at_v152"] = 999999
        elif drift == "scope":
            doc["rows"][0]["canonical_fund_facts_write"] = "ALLOWED"
        manifest = (json.dumps(doc, sort_keys=True, separators=(",", ":")) + "\n").encode()
        monkeypatch.setattr(dev, "DEV_MANIFEST_SHA256", hashlib.sha256(manifest).hexdigest())
    conn = FakeConnection(codes)
    with pytest.raises(ValueError):
        dev.stage_dev_reviewed_evidence(conn, batch, manifest)
    assert conn.transactions == 0 and not conn.data


@pytest.mark.parametrize("drift", ["older_version", "noninteger_version", "code",
                                    "extra_code", "plan_source", "newer_version_code",
                                    "invalid_family", "noncanonical_family"])
def test_current_identity_drift_stops_before_evidence_insert(monkeypatch, drift):
    batch, manifest, codes = reviewed_inputs(monkeypatch)
    conn = FakeConnection(codes)
    if drift == "older_version":
        conn.version = 151
    elif drift == "noninteger_version":
        conn.version = "153"
    elif drift == "code":
        conn.identities[0]["amfi_scheme_code"] += 1
    elif drift == "extra_code":
        conn.identities.append({**conn.identities[0], "amfi_scheme_code": 999999})
    elif drift == "plan_source":
        conn.identities[0]["plan_source"] = "INFERRED"
    elif drift == "newer_version_code":
        conn.version = 153
        conn.identities[0]["amfi_scheme_code"] += 1
    elif drift == "invalid_family":
        conn.identities[0]["family_id"] = "not-a-uuid"
    elif drift == "noncanonical_family":
        conn.identities[0]["family_id"] = conn.identities[0]["family_id"].upper()
    with pytest.raises(ValueError):
        dev.stage_dev_reviewed_evidence(conn, batch, manifest)
    assert conn.transactions == 1 and not conn.data
    assert not any("INSERT INTO mf_e9" in sql for sql in conn.sql)


def test_late_same_key_content_drift_rolls_back_earlier_insert(monkeypatch):
    batch, manifest, codes = reviewed_inputs(monkeypatch)
    conn = FakeConnection(codes)
    dev.stage_dev_reviewed_evidence(conn, batch, manifest)
    keys = list(conn.data)
    del conn.data[keys[0]]
    conn.data[keys[-1]]["source_literal"] = "conflicting value"
    before = copy.deepcopy(conn.data)
    with pytest.raises(ValueError, match="different content"):
        dev.stage_dev_reviewed_evidence(conn, batch, manifest)
    assert conn.data == before and keys[0] not in conn.data


@pytest.mark.parametrize("attribute", ["dbname", "user", "autocommit"])
def test_wrong_connection_identity_stops_before_transaction(monkeypatch, attribute):
    batch, manifest, codes = reviewed_inputs(monkeypatch)
    conn = FakeConnection(codes)
    if attribute == "autocommit":
        conn.autocommit = False
    else:
        setattr(conn.info, attribute, "wrong")
    with pytest.raises(ValueError, match="exact database/writer"):
        dev.stage_dev_reviewed_evidence(conn, batch, manifest)
    assert conn.transactions == 0


def test_dormant_cli_has_fixed_paths_and_rejects_public_arguments(capsys):
    assert cli.BATCH_PATH.name == "e9_reviewed_batch.json"
    assert hashlib.sha256(cli.BATCH_PATH.read_bytes()).hexdigest() == dev.E9_BATCH_SHA256
    assert str(cli.MANIFEST_PATH) == "/run/mfdata/e9/MANIFEST.private.json"
    assert cli.main(["--roster", "other"]) == 1
    assert capsys.readouterr().out == "E9_DEV_EVIDENCE_STAGE_STOP\n"


def test_dormant_cli_rejects_bad_manifest_without_credentials_or_connection(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "BATCH_PATH", FIXTURE)
    bad = tmp_path / "manifest.json"
    bad.write_text("{}")
    monkeypatch.setattr(cli, "MANIFEST_PATH", bad)
    monkeypatch.delenv("MFDATAINDIA_DSN", raising=False)
    monkeypatch.setattr(cli.psycopg, "connect", lambda *_a, **_kw: pytest.fail("must not connect"))
    assert cli.main([]) == 1
    assert capsys.readouterr().out == "E9_DEV_EVIDENCE_STAGE_STOP\n"
