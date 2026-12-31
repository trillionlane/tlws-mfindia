"""Exact native GCS approval reads; caller hashes alone never confer authority."""

from copy import deepcopy
from types import SimpleNamespace
import pytest
from mfdataindia.tagging import approval_storage as store
from mfdataindia.tagging import systemwide_runtime as r
from mfdataindia.enrichment.factsheet_tagging_batch_worker import crc32c
from test_tagging_batch_worker import Response
from test_tagging_systemwide_runtime import NOW


def setup(monkeypatch):
    raw = b'{"synthetic":"admin written approval"}'
    p = dict(
        bucket="synthetic-authority",
        name="fixed/approval.json",
        writer=store.ADMIN,
        readers=["worker", "operator"],
        denied_writers=["worker", "operator", "pack"],
        workflow_identity="operator",
        pack_identity="pack",
        worker_identity="worker",
        effective_policy=dict(
            receipt_sha256="8" * 64,
            valid_until="2026-12-30T12:30:00Z",
            negative_write_principals=["worker", "operator", "pack"],
            negative_write_permissions=[
                "storage.objects.create",
                "storage.objects.update",
                "storage.objects.delete",
            ],
        ),
        attestation={"source": "independently-enrolled-origin"},
    )
    monkeypatch.setattr(store, "ENROLLED_AUTHORITY_PROFILE", p)
    selected = dict(generation="42", size=len(raw), sha256=r.sha(raw))

    class HTTP:
        def __init__(self):
            self.calls, self.fault = [], None

        def get(self, url, **kw):
            self.calls.append((url, kw))
            assert (
                url
                == "https://storage.googleapis.com/storage/v1/b/synthetic-authority/o/fixed%2Fapproval.json"
            )
            assert (
                kw["params"]["generation"] == "42"
                and kw["allow_redirects"] is False
                and kw["stream"] is True
            )
            if self.fault == "timeout":
                raise TimeoutError("unknown read")
            if kw["params"].get("alt") == "media":
                return Response(200, b"X" * len(raw) if self.fault == "body" else raw)
            m = dict(
                bucket=p["bucket"],
                name=p["name"],
                generation="42",
                size=str(len(raw)),
                temporaryHold=True,
                crc32c=crc32c(raw),
            )
            if self.fault == "hold":
                m["temporaryHold"] = False
            if self.fault == "gen":
                m["generation"] = "43"
            if self.fault == "origin":
                m["name"] = "operator/forged.json"
            if self.fault == "crc":
                m["crc32c"] = crc32c(b"X" * len(raw))
            return Response(200, r.canonical(m))

    return raw, p, selected, HTTP()


def test_actual_two_gets_exact_generation_and_crc(monkeypatch):
    raw, p, selected, http = setup(monkeypatch)
    reader = store.ApprovalReader(
        http, SimpleNamespace(email="worker", token="synthetic"), p, selected, NOW
    )
    got, proof = reader.read_immutable({"bucket": p["bucket"], "name": p["name"]}, 32768)
    assert got == raw and proof["sha256"] == r.sha(raw) and proof["temporaryHold"]
    assert len(http.calls) == 2
    with pytest.raises(ValueError, match="AUTHORITY_ORIGIN"):
        reader.read_immutable({"bucket": p["bucket"], "name": p["name"]}, 32768)
    assert len(http.calls) == 2


@pytest.mark.parametrize("fault", ["body", "hold", "gen", "origin", "crc", "timeout"])
def test_substitution_or_uncertainty_no_fallback(monkeypatch, fault):
    raw, p, selected, http = setup(monkeypatch)
    http.fault = fault
    reader = store.ApprovalReader(
        http, SimpleNamespace(email="worker", token="synthetic"), p, selected, NOW
    )
    with pytest.raises((ValueError, TimeoutError)):
        reader.read_immutable({"bucket": p["bucket"], "name": p["name"]}, 32768)
    before = len(http.calls)
    with pytest.raises(ValueError):
        reader.read_immutable({"bucket": p["bucket"], "name": p["name"]}, 32768)
    assert len(http.calls) == before


@pytest.mark.parametrize(
    "fault",
    [
        "self-profile",
        "no-negative",
        "expired",
        "wrong-writer",
        "wrong-reader",
        "zero-gen",
        "bool-size",
    ],
)
def test_unproved_authority_rejects_before_http(monkeypatch, fault):
    raw, p, selected, http = setup(monkeypatch)
    identity = "worker"
    if fault == "self-profile":
        p = deepcopy(p)
    elif fault == "no-negative":
        p["effective_policy"]["negative_write_principals"].pop()
    elif fault == "expired":
        p["effective_policy"]["valid_until"] = "2026-12-29T00:00:00Z"
    elif fault == "wrong-writer":
        p["writer"] = "operator"
    elif fault == "wrong-reader":
        identity = "unexpected"
    elif fault == "zero-gen":
        selected["generation"] = "0"
    else:
        selected["size"] = True
    with pytest.raises(ValueError):
        store.ApprovalReader(
            http, SimpleNamespace(email=identity, token="synthetic"), p, selected, NOW
        )
    assert http.calls == []
