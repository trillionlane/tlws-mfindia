from uuid import uuid4
from hashlib import sha256

import pytest

from mfdataindia.nse import contract as c
from mfdataindia.nse import paired_read_profile
from mfdataindia.nse import route_match_persistence as persistence
from mfdataindia.nse import source_native, store
from test_nse_route_match_persistence_unit import publication_inputs
from test_nse_route_match_persistence_unit import ReadbackConnection
from test_nse_sch44_reconcile import source


def test_standalone_v2_closures_keep_one_selection(monkeypatch):
    publication, _ = publication_inputs()
    operation = str(uuid4())
    seen = []

    def transaction(conn, parsed, walk, supplied_operation, **options):
        assert parsed == b"" and walk is publication and supplied_operation == operation
        options["stage"]("stage-conn", b"", walk, operation, options["expected_head"])
        options["readback"]("read-conn", operation, {"route_match_operation_id": True})
        return {"effect": "COMMITTED_VERIFIED", "state": "PUBLISHED"}

    monkeypatch.setattr(store, "_publish_transaction", transaction)
    monkeypatch.setattr(
        persistence, "_stage_route_match",
        lambda *args, **kwargs: seen.append(("stage", kwargs["writer_profile"])),
    )
    monkeypatch.setattr(
        persistence, "readback",
        lambda *args, **kwargs: seen.append(("readback", kwargs["writer_profile"])),
    )
    monkeypatch.setattr(paired_read_profile, "REFERENCE_SHA256", "a" * 64)
    persistence.publish_route_match(
        object(), publication, operation,
        writer_profile=persistence.PAIRED_READ_V2,
    )
    assert seen == [
        ("stage", persistence.PAIRED_READ_V2),
        ("readback", persistence.PAIRED_READ_V2),
    ]


def test_legacy_callbacks_remain_exact_objects(monkeypatch):
    publication, _ = publication_inputs()
    seen = {}

    def transaction(conn, parsed, walk, operation, **options):
        seen.update(options)
        return {"effect": "COMMITTED_VERIFIED", "state": "PUBLISHED"}

    monkeypatch.setattr(store, "_publish_transaction", transaction)
    persistence.publish_route_match(object(), publication, str(uuid4()))
    assert seen["stage"] is persistence._stage_route_match
    assert seen["readback"] is persistence.readback


def test_source_v2_stage_and_readback_keep_one_selection(monkeypatch):
    selected = persistence.PAIRED_READ_V2
    seen = []
    plan = {"metadata": {
        "identity_rule": source_native.identity.PROFILE,
        "identity_evidence": {
            "source": "a" * 64, "catalogue": "b" * 64,
            "earlier_source": "c" * 64, "amfi_first": "d" * 64,
            "amfi_second": "e" * 64,
        },
        "sha256": "a" * 64, "catalogue_sha256": "b" * 64,
    }, "rows": []}
    # Stop after profile capture; candidate bytes are irrelevant to this seam.
    monkeypatch.setattr(c, "digest", lambda value: "f" * 64)
    with pytest.raises(c.ImportError, match="SOURCE_CANDIDATE_UNREVIEWED"):
        source_native.publish(
            object(), b"", plan, "0" * 64, str(uuid4()), expected_head=None,
            writer_profile=selected,
        )
    assert seen == []


def test_unknown_selection_fails_before_transaction(monkeypatch):
    publication, _ = publication_inputs()
    touched = []
    monkeypatch.setattr(store, "_publish_transaction", lambda *a, **k: touched.append(True))
    with pytest.raises(c.ImportError, match="ROUTE_MATCH_WRITER_PROFILE_INVALID"):
        persistence.publish_route_match(
            object(), publication, str(uuid4()), writer_profile="HTTP_HEADER",
        )
    assert touched == []


def test_stage_context_cannot_change_profile():
    with pytest.raises(c.ImportError, match="ROUTE_MATCH_WRITER_PROFILE_CHANGED"):
        persistence.stage_pair(
            object(), {"writer_profile": persistence.LEGACY_051}, {},
            source_advanced=False, writer_profile=persistence.PAIRED_READ_V2,
        )


@pytest.mark.parametrize("installed,after_commit", [(False, False), (True, True), (True, False)])
def test_source_publication_binds_installation_before_commit(monkeypatch, installed, after_commit):
    raw = source()
    digest = sha256(raw).hexdigest()
    plan = {"metadata": {
        "identity_rule": source_native.identity.PROFILE,
        "identity_evidence": {"source": digest, "catalogue": "b" * 64,
                              "earlier_source": "c" * 64, "amfi_first": "d" * 64,
                              "amfi_second": "e" * 64},
        "sha256": digest, "catalogue_sha256": "b" * 64,
    }, "rows": [{"cells": list(cells)} for cells, _ in source_native.sch44.parse(raw)]}
    snapshot = str(uuid4())
    conn = ReadbackConnection(installed=installed, observation={
        "snapshot_id": snapshot, "disposition": "PUBLISHED",
    })
    checks = []

    def stage(conn, *args, **kwargs):
        assert kwargs["writer_profile"] == persistence.LEGACY_051
        kwargs["readback_context"]["installed"] = installed
        return {"snapshot_id": snapshot, "state": "PUBLISHED"}

    original_commit = conn.commit

    def commit():
        original_commit()
        conn.installed = after_commit

    monkeypatch.setattr(conn, "commit", commit)
    monkeypatch.setattr(source_native, "_stage", stage)
    monkeypatch.setattr(persistence.source_roles, "identity", lambda conn: None)
    monkeypatch.setattr(persistence.source_storage, "verify", lambda conn: None)
    monkeypatch.setattr(persistence, "verify", lambda conn, **kw: checks.append(kw["writer_profile"]))
    if installed != after_commit:
        with pytest.raises(store.OutcomeError) as caught:
            source_native.publish(conn, raw, plan, c.digest(plan), str(uuid4()), expected_head=None)
        assert caught.value.report["reason"] == "ROUTE_MATCH_INSTALLATION_DIFFERS"
        assert caught.value.report["effect"] == "COMMITTED_UNVERIFIED"
        assert conn.commits == 1 and conn.rollbacks == 0
    else:
        result = source_native.publish(conn, raw, plan, c.digest(plan), str(uuid4()), expected_head=None)
        assert result["effect"] == "COMMITTED_VERIFIED"
        assert checks == ([persistence.LEGACY_051] if installed else [])
        assert conn.commits == conn.rollbacks == 1
