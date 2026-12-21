"""Provider-free checks for the distinct local admin E9 recovery boundary."""

from __future__ import annotations

import importlib.util
import hashlib
import os
import stat
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import UUID

import pytest

from mfdataindia.enrichment import reviewed_factsheet_stage_admin_once as admin

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "stage_e9_evidence_admin_once", ROOT / "scripts/stage_e9_evidence_admin_once.py"
)
assert SPEC is not None and SPEC.loader is not None
cli = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(cli)


def _projection():
    codes = {UUID(int=i + 1): 100000 + i for i in range(18)}
    expected = {}
    current = []
    for family, code in codes.items():
        facts = {"existing_aum_inr_crore": "1.000000", "benchmark": "Index",
                 "benchmark_name": "Index Total Return", "facts_source": "LEGACY",
                 "source_updated_at": "2026-09-01 00:00:00+00:00",
                 "fetched_at": "2026-10-01 00:00:00+00:00"}
        current.append({"amfi_scheme_code": code, "canonical_family_id": str(family),
                        "plan_type": "REGULAR", "plan_source": "COLUMN", "option_type": "GROWTH",
                        "in_scope": True, "is_active": True, "is_defunct": False, **facts})
        expected[code, "closing_aum_crore_inr"] = {
            "existing_target_aum_inr_crore": facts["existing_aum_inr_crore"],
            "existing_facts_source": facts["facts_source"],
            "existing_facts_source_updated_at": facts["source_updated_at"],
            "existing_facts_fetched_at": facts["fetched_at"]}
        expected[code, "primary_benchmark"] = {
            "existing_target_benchmark": facts["benchmark"],
            "existing_target_benchmark_name": facts["benchmark_name"],
            "existing_facts_source": facts["facts_source"],
            "existing_facts_source_updated_at": facts["source_updated_at"],
            "existing_facts_fetched_at": facts["fetched_at"]}
    return codes, expected, current


def test_current_target_identity_and_values():
    codes, expected, current = _projection()
    admin._check_current(current, codes, expected)
    current[0]["benchmark"] = "Changed"
    with pytest.raises(ValueError, match="target values drifted"):
        admin._check_current(current, codes, expected)


def test_current_target_rejects_identity_change_and_extra_row():
    codes, expected, current = _projection()
    current[0]["plan_source"] = "HEURISTIC"
    with pytest.raises(ValueError, match="identity differs"):
        admin._check_current(current, codes, expected)
    current[0]["plan_source"] = "COLUMN"
    with pytest.raises(ValueError, match="count differs"):
        admin._check_current(current + [dict(current[0])], codes, expected)


def test_reader_only_schema_shape_and_one_commit_owner():
    sql = (ROOT / "sql/optional/057_e9_admin_one_time_schema.sql").read_text()
    assert "CREATE SCHEMA mf_e9" in sql
    assert "GRANT USAGE ON SCHEMA mf_e9 TO mfdata_verified_reader" in sql
    assert "GRANT SELECT ON TABLE mf_e9.reviewed_factsheet_evidence TO mfdata_verified_reader" in sql
    assert "GRANT SELECT, INSERT ON TABLE" not in sql
    assert "BEGIN;" not in sql and "COMMIT;" not in sql
    assert "has_table_privilege('mfdata_verified_reader','mf_e9.reviewed_factsheet_evidence','INSERT')" in sql


def test_private_input_rejects_symlink_and_wrong_mode(tmp_path):
    p = tmp_path / "private"
    p.write_bytes(b"abc")
    os.chmod(p, 0o600)
    assert cli._private_bytes(p, "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad") == b"abc"
    link = tmp_path / "link"
    link.symlink_to(p)
    with pytest.raises(ValueError, match="file state"):
        cli._private_bytes(link, "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")
    os.chmod(p, 0o644)
    with pytest.raises(ValueError, match="file state"):
        cli._private_bytes(p, "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad")


def test_spent_intent_rejects_second_attempt(tmp_path):
    p = tmp_path / "INTENT.json"
    cli._create_once(p, {"state": "spent"})
    first = p.read_bytes()
    with pytest.raises(FileExistsError):
        cli._create_once(p, {"state": "retry"})
    assert p.read_bytes() == first


def test_only_pinned_local_proxy_socket_host_is_accepted(monkeypatch):
    root = Path("/private/tmp/e9-admin-abcdefgh")
    host = root / cli.INSTANCE
    root_mode = {"value": 0o700}

    def fake_lstat(path):
        if path == root:
            mode = stat.S_IFDIR | root_mode["value"]
        elif path == host:
            mode = stat.S_IFDIR | 0o700
        elif path == host / ".s.PGSQL.5432":
            mode = stat.S_IFSOCK | 0o700
        else:
            raise FileNotFoundError(path)
        return SimpleNamespace(st_mode=mode, st_uid=os.geteuid())

    monkeypatch.setattr(Path, "lstat", fake_lstat)
    assert cli.approved_proxy_host(str(host))
    assert not cli.approved_proxy_host("/cloudsql/" + cli.INSTANCE)
    assert not cli.approved_proxy_host(str(host.parent / "wrong-instance"))
    root_mode["value"] = 0o755
    assert not cli.approved_proxy_host(str(host))


def test_admin_stage_single_transaction_36_then_private_read(monkeypatch):
    codes, expected, current = _projection()
    rows = [{"batch_sha256": "a" * 64, "candidate_tlws_mf_id": family,
             "field": field, "metric_as_of": None if i < 23 else "2026-01-01"}
            for i, (family, field) in enumerate(
                (family, field) for family in codes
                for field in ("closing_aum_crore_inr", "primary_benchmark"))]
    monkeypatch.setattr(admin, "checked_dev_manifest", lambda *_: (rows, codes))
    monkeypatch.setattr(admin, "_expected", lambda *_: expected)
    monkeypatch.setattr(admin, "SCHEMA_SHA256", hashlib.sha256(b"schema").hexdigest())

    class Fake:
        def __init__(self, user):
            self.info = SimpleNamespace(dbname="mfdataindia", user=user)
            self.autocommit = True
            self.transactions = 0
            self.sql = []
            self.data = {}
            self.one = None
            self.all = None

        @contextmanager
        def transaction(self):
            self.transactions += 1
            yield

        def cursor(self, **_):
            return self

        def __enter__(self):
            return self

        def __exit__(self, *_):
            return False

        def execute(self, sql, params=None):
            self.sql.append(sql)
            self.one = self.all = None
            if sql.startswith("SET ") or sql == "schema":
                pass
            elif "dataset_version FROM mf.dataset_summary" in sql:
                self.one = {"dataset_version": 152}
            elif "FROM mf.funds f" in sql:
                self.all = current
            elif "schema_nonowner_acl" in sql:
                self.one = {"schema_owner": "mfdata_admin", "table_owner": "mfdata_admin",
                            "reader_oid": "42", "schema_nonowner_acl": ["42:USAGE:false"],
                            "table_nonowner_acl": ["42:SELECT:false"],
                            "reader_usage": True, "reader_select": True,
                            "reader_create": False, "reader_insert": False,
                            "reader_update": False, "reader_delete": False,
                            "reader_truncate": False, "reader_other_membership": False,
                            "reader_super": False, "reader_createrole": False}
                if getattr(self, "bad_acl", False):
                    self.one["table_nonowner_acl"].append("99:SELECT:false")
                if getattr(self, "bad_role", False):
                    self.one["reader_createrole"] = True
            elif "INSERT INTO mf_e9.reviewed_factsheet_evidence" in sql:
                key = (params["batch_sha256"], params["candidate_tlws_mf_id"], params["field"])
                self.data[key] = params
                self.one = (1,)
            elif "count(*) AS n FROM mf_e9" in sql:
                self.one = {"n": len(self.data)}
            elif "FROM mf_e9.reviewed_factsheet_evidence" in sql:
                self.one = self.data.get(tuple(params))
            else:
                raise AssertionError("unexpected query")
            return self

        def fetchone(self):
            return self.one

        def fetchall(self):
            return self.all

    writer = Fake("mfdata_admin")
    receipt = admin.stage_admin_once(writer, b"batch", b"manifest", b"baseline", b"schema")
    assert writer.transactions == 1 and len(writer.data) == 36
    assert receipt["inserted"] == 36
    assert not any("UPDATE mf.fund_facts" in sql for sql in writer.sql)
    reader = Fake("mfdata_verified_reader")
    reader.data = writer.data
    verified = admin.verify_private_postcommit(
        reader, b"batch", b"manifest", b"baseline", receipt
    )
    assert reader.transactions == 1
    assert verified["fields"] == 36 and verified["unknown_dates"] == 23
    reader.bad_acl = True
    with pytest.raises(ValueError, match="reader-only ACL"):
        admin.verify_private_postcommit(
            reader, b"batch", b"manifest", b"baseline", receipt
        )
    reader.bad_acl = False
    reader.bad_role = True
    with pytest.raises(ValueError, match="reader-only ACL"):
        admin.verify_private_postcommit(
            reader, b"batch", b"manifest", b"baseline", receipt
        )
