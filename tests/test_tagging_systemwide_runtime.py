"""Synthetic-only systemwide contract and effect-order checks."""

import base64
from copy import deepcopy
from datetime import datetime, timezone
import json
from pathlib import Path

import pytest

from mfdataindia.tagging import model_admission as model
from mfdataindia.tagging import systemwide_runtime as runtime

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)


def fixture(n=1):
    capture = {
        "dataset_version": 175,
        "full_census_sha256": "a" * 64,
        "family_projection_sha256": "b" * 64,
        "tag_capture_sha256": "c" * 64,
        "snapshot_id": "d" * 64,
        "policy_version": "synthetic-policy",
        "taxonomy_version": "synthetic-taxonomy",
        "canonical_codes": 2,
        "roster_codes": 2,
        "field_slots": 10,
        "authority_receipt_sha256": "e" * 64,
    }
    roster = {
        "dataset_version": 175,
        "excluded_canonical_codes": [],
        "rows": [
            {
                "code": c,
                "plan_type": plan,
                "family_id": "synthetic-family",
                "mapping_state": "FAMILY_VERIFIED",
                "fields": {f: {"state": "FIELD_SOURCE_TO_RESOLVE"} for f in runtime.FIELDS},
            }
            for c, plan in [(101, "REGULAR"), (102, "DIRECT")]
        ],
    }
    index = {
        "dataset_version": 175,
        "capture_sha256": capture["tag_capture_sha256"],
        "snapshot_id": capture["snapshot_id"],
        "policy_version": capture["policy_version"],
        "funds": [{"code": 101, "tags": [{"tag_id": "synthetic-existing-unchanged"}]}],
    }
    rraw, iraw = runtime.canonical(roster), runtime.canonical(index)
    capture.update(roster_sha256=runtime.sha(rraw), reuse_index_sha256=runtime.sha(iraw))
    entries = []
    for i in range(n):
        text = f"Synthetic Fund\nQuality selection page {i + 1}."
        page = dict(
            pdf_sha256="a" * 64,
            page=i + 1,
            edition=None,
            text=text,
            text_sha256=runtime.sha(text.encode()),
            codes=[101, 102],
            family_id="synthetic-family",
            mapping_state="FAMILY_VERIFIED",
            unresolved_fields=["stated_portfolio_construction"],
            operation_id="t8-synthetic-once",
            policy_version=capture["policy_version"],
            taxonomy_version=capture["taxonomy_version"],
            scheme_label="Synthetic Fund",
        )
        p = model._prepare_page(page, trusted_page_sha256=model.sha(model.canonical(page)))
        entries.append(
            {
                "binding": {k: v for k, v in page.items() if k != "text"},
                "page_key": p["page_key"],
                "count_raw_b64": base64.b64encode(p["count_raw"]).decode(),
                "generation_raw_b64": base64.b64encode(p["generation_raw"]).decode(),
                "witness_receipt_sha256": "f" * 64,
            }
        )
    pack = {
        "capture": capture,
        "roster_raw_b64": base64.b64encode(rraw).decode(),
        "reuse_index_raw_b64": base64.b64encode(iraw).decode(),
        "pages": entries,
    }
    pack["eligible_page_keys"] = [e["page_key"] for e in entries]
    pack["source_witness_receipts"] = {e["page_key"]: "f" * 64 for e in entries}
    pack_raw = runtime.canonical(pack)
    root = Path(runtime.__file__).resolve().parents[1]
    blobs = {p: runtime.sha((root / p).read_bytes()) for p in runtime.RUNTIME_BLOBS}
    keys = [e["page_key"] for e in entries]
    ready = {
        "format": "mfdata-systemwide-one-use-ready-v1",
        "operation_id": "t8-synthetic-once",
        "job": "synthetic-new-t8-job",
        "job_uid": "synthetic-uid",
        "job_etag": "synthetic-etag",
        "runtime_source_commit": "1" * 40,
        "image": "synthetic-image@sha256:" + "2" * 64,
        "capture": capture,
        "input_pack": {"generation": "123", "size": len(pack_raw), "sha256": runtime.sha(pack_raw)},
        "eligible_page_count": len(keys),
        "source_page_count": len(keys),
        "eligible_manifest_sha256": runtime.sha(runtime.canonical(keys)),
        "source_manifest_sha256": runtime.sha(runtime.canonical(keys)),
        "source_witness_manifest_sha256": runtime.sha(
            runtime.canonical(pack["source_witness_receipts"])
        ),
        "runtime_blobs": blobs,
        "qualification": {
            "queue_sha256": runtime.sha(runtime.canonical(keys)),
            "linux_memory_receipt_sha256": "4" * 64,
            "throughput_receipt_sha256": "5" * 64,
            "pack_sha256": runtime.sha(pack_raw),
            "runtime_blobs_sha256": runtime.sha(runtime.canonical(blobs)),
        },
        "window_start": "2026-12-30T11:55:00Z",
        "window_end": "2026-12-30T12:20:00Z",
        "price": {
            "resource": runtime.RESOURCE,
            "mode": "STANDARD_GLOBAL",
            "input_nano_usd_per_token": 300,
            "output_reasoning_nano_usd_per_token": 2500,
            "receipt_sha256": "6" * 64,
            "valid_until": "2026-12-30T12:20:00Z",
        },
        "spend_decision_sha256": "7" * 64,
        "resources": {
            "memory_bytes": 2147483648,
            "cpu": 1,
            "timeout_seconds": 1500,
            "task_count": 1,
            "parallelism": 1,
            "retries": 0,
        },
    }
    raw = runtime.canonical(ready)
    trusted = {k: ready[k] for k in ("operation_id", "job", "runtime_source_commit", "image")}
    trusted.update(
        ready_sha256=runtime.sha(raw),
        bucket="synthetic-bucket",
        prefix="synthetic/" + ready["operation_id"] + "/",
        identity="tlws-mf-amc-reader-bench-dev@trillionlane-dev.iam.gserviceaccount.com",
    )
    return ready, raw, trusted, pack, pack_raw


class MemoryLedger:
    def __init__(self, fail=None):
        self.data, self.fail, self.attempts = {}, fail, 0

    def create(self, name, raw):
        self.attempts += 1
        if name in self.data:
            raise FileExistsError(name)
        if name == self.fail:
            raise TimeoutError("synthetic uncertain storage")
        self.data[name] = raw
        return {"name": name, "generation": str(self.attempts), "sha256": runtime.sha(raw)}


class Provider:
    def __init__(self, ledger, failure=None, transform=None):
        self.ledger, self.failure, self.transform, self.calls = ledger, failure, transform, []

    def call(self, method, body):
        suffix = (
            "counttokens-intent.json" if method == "countTokens" else "generatecontent-intent.json"
        )
        assert any(k.endswith(suffix) for k in self.ledger.data)
        self.calls.append(method)
        if self.failure == method:
            raise TimeoutError("synthetic unknown provider")
        value = (
            {"totalTokens": 100}
            if method == "countTokens"
            else {
                "modelVersion": runtime.MODEL,
                "usageMetadata": {
                    "promptTokenCount": 105,
                    "candidatesTokenCount": 20,
                    "thoughtsTokenCount": 3,
                },
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {
                            "parts": [
                                {
                                    "text": json.dumps(
                                        {
                                            "stated_portfolio_construction": {
                                                "status": "held",
                                                "facts": [],
                                            }
                                        }
                                    )
                                }
                            ]
                        },
                    }
                ],
            }
        )
        if self.transform:
            value = self.transform(method, value)
        return 200, runtime.canonical(value)


def run_case(n=1, ledger=None, provider=None, clock=lambda: 0, utc_now=lambda: NOW):
    ready, raw, trusted, pack, _ = fixture(n)
    runtime.validate_ready(raw, trusted, NOW)
    validated = runtime.validate_pack(pack, ready)
    ledger = ledger or MemoryLedger()
    provider = provider or Provider(ledger)
    result = runtime.execute(ready, validated, ledger, provider, clock, utc_now, process_started=0)
    return result, ledger, provider


def test_complete_all_roster_dispositions_and_five_n_plus_five():
    result, ledger, provider = run_case(2)
    assert result["state"] == "COMPLETE_PRIVATE_DISPOSITIONS"
    assert len(ledger.data) == 15 and result["terminal_pages"] == 2
    assert provider.calls == ["countTokens", "generateContent"] * 2
    final = runtime.decode(ledger.data["disposition-final.private.json"])
    assert len(final) == 2 and sum(len(r["fields"]) for r in final) == 10
    assert (
        "synthetic-existing-unchanged" not in ledger.data["disposition-final.private.json"].decode()
    )
    assert final[0]["reuse"]["supported_records"] == 1
    # A second invocation cannot resume the spent durable operation.
    before = list(provider.calls)
    run_case(2, ledger=ledger, provider=provider)
    assert provider.calls == before


def test_full_finite_queue_is_not_truncated_to_review_capacity():
    result, ledger, provider = run_case(8)
    assert result["state"] == "COMPLETE_PRIVATE_DISPOSITIONS" and result["terminal_pages"] == 8
    assert len(provider.calls) == 16 and len(ledger.data) == 45


@pytest.mark.parametrize("stage", ["countTokens", "generateContent"])
def test_unknown_provider_stops_without_retry_or_false_terminal(stage):
    ledger = MemoryLedger()
    provider = Provider(ledger, failure=stage)
    result, ledger, provider = run_case(2, ledger, provider)
    assert result["state"] == "INCOMPLETE" and not result["terminal_retained"]
    assert provider.calls.count(stage) == 1 and "terminal.json" not in ledger.data


@pytest.mark.parametrize(
    "where", ["operation.json", "disposition-initial.private.json", "terminal.json"]
)
def test_unknown_storage_or_terminal_retention_cannot_complete(where):
    ledger = MemoryLedger(fail=where)
    result, ledger, provider = run_case(1, ledger=ledger)
    assert result["state"] == "INCOMPLETE" and not result["terminal_retained"]
    if where != "terminal.json":
        assert not provider.calls
    assert "terminal.json" not in ledger.data


def test_generation_intent_failure_means_no_generation():
    ready, _, _, pack, _ = fixture()
    name = "pages/p-" + pack["eligible_page_keys"][0] + "-generatecontent-intent.json"
    result, ledger, provider = run_case(ledger=MemoryLedger(fail=name))
    assert provider.calls == ["countTokens"] and result["state"] == "INCOMPLETE"


@pytest.mark.parametrize("count", [True, 0, -1])
def test_bad_count_never_authorizes_generation(count):
    ledger = MemoryLedger()
    provider = Provider(
        ledger, transform=lambda method, v: {"totalTokens": count} if method == "countTokens" else v
    )
    result, ledger, provider = run_case(ledger=ledger, provider=provider)
    assert result["state"] == "INCOMPLETE" and provider.calls == ["countTokens"]
    assert any(k.endswith("counttokens-response.private.json") for k in ledger.data)


def test_usage_reasoning_over_cap_is_retained_but_stops():
    ledger = MemoryLedger()

    def transform(method, value):
        if method == "generateContent":
            value["usageMetadata"]["thoughtsTokenCount"] = 513
        return value

    result, ledger, provider = run_case(2, ledger, Provider(ledger, transform=transform))
    assert result["state"] == "INCOMPLETE" and len(provider.calls) == 2
    assert any(k.endswith("generatecontent-response.private.json") for k in ledger.data)


def test_known_usage_bad_model_text_is_field_hold_not_loss_of_next_page():
    ledger = MemoryLedger()

    def transform(method, value):
        if method == "generateContent":
            value["candidates"][0]["content"]["parts"][0]["text"] = "not json"
        return value

    result, ledger, provider = run_case(2, ledger, Provider(ledger, transform=transform))
    assert result["state"] == "COMPLETE_PRIVATE_DISPOSITIONS" and len(provider.calls) == 4


def test_budget_or_whole_process_deadline_never_marks_not_run_complete(monkeypatch):
    monkeypatch.setattr(runtime, "OPERATING_NANO_USD", 1)
    result, _, provider = run_case(2)
    assert result["state"] == "INCOMPLETE" and provider.calls == ["countTokens"]
    result, _, provider = run_case(2, clock=lambda: 1400)
    assert result["state"] == "INCOMPLETE" and not provider.calls


def test_clock_crossing_during_intent_creates_no_provider_call():
    clock = [0]

    class SlowIntent(MemoryLedger):
        def create(self, name, raw):
            ack = super().create(name, raw)
            if name.endswith("counttokens-intent.json"):
                clock[0] = 1499
            return ack

    result, ledger, provider = run_case(ledger=SlowIntent(), clock=lambda: clock[0])
    assert result["state"] == "INCOMPLETE" and not provider.calls
    assert any(k.endswith("counttokens-intent.json") for k in ledger.data)


def test_stale_capture_projection_wrong_family_and_missing_page_fail_before_effects():
    ready, raw, trusted, pack, _ = fixture()
    for key, value in [("dataset_version", 174), ("authority_receipt_sha256", "0" * 64)]:
        bad = deepcopy(pack)
        bad["capture"][key] = value
        with pytest.raises(ValueError):
            runtime.validate_pack(bad, ready)
    bad = deepcopy(pack)
    bad["pages"][0]["binding"]["codes"] = [101]
    with pytest.raises(ValueError):
        runtime.validate_pack(bad, ready)
    bad = deepcopy(pack)
    bad["pages"] = []
    with pytest.raises(ValueError):
        runtime.validate_pack(bad, ready)
    bad = deepcopy(pack)
    bad["pages"][0]["witness_receipt_sha256"] = "0" * 64
    with pytest.raises(ValueError):
        runtime.validate_pack(bad, ready)
    with pytest.raises(ValueError):
        runtime.validate_ready(raw, dict(trusted, ready_sha256="0" * 64), NOW)


def test_ready_price_and_qualification_cannot_be_missing_or_self_declared():
    ready, _, trusted, _, _ = fixture()
    for mutator in [
        lambda r: r["price"].update(valid_until="2026-12-30T11:00:00Z"),
        lambda r: r["qualification"].update(queue_sha256="0" * 64),
        lambda r: r["resources"].update(task_count=True),
    ]:
        changed = deepcopy(ready)
        mutator(changed)
        raw = runtime.canonical(changed)
        with pytest.raises(ValueError):
            runtime.validate_ready(raw, dict(trusted, ready_sha256=runtime.sha(raw)), NOW)


def test_field_conflict_is_local_and_numeric_equivalence_exact():
    v = {
        "rows": [
            {
                "code": 101,
                "plan_type": "DIRECT",
                "family_id": "f",
                "fields": {f: {"state": "SOURCE"} for f in runtime.FIELDS},
            }
        ],
        "reuse": {},
        "reuse_sha256": "a" * 64,
    }
    matrix = runtime.matrix(v)
    page = {
        "codes": [101],
        "pdf_sha256": "a" * 64,
        "page": 1,
        "text_sha256": "b" * 64,
        "policy_version": "p",
        "taxonomy_version": "t",
    }

    def apply(value, key):
        runtime.merge_fields(
            matrix,
            page,
            {
                "market_cap_mix": {
                    "status": "candidate",
                    "facts": [
                        {
                            "dimension": "large",
                            "role": "fund",
                            "value": value,
                            "unit": "PERCENT",
                            "reporting_date": "2026-09-30",
                            "quote": value,
                        }
                    ],
                }
            },
            key,
        )

    apply("5", "1")
    apply("5.0", "2")
    assert matrix[101]["fields"]["market_cap_mix"]["status"] == "CANDIDATE_SOURCE_FACTS"
    apply("5.00000000000000000000000000001", "3")
    assert matrix[101]["fields"]["market_cap_mix"]["status"] == "HOLD_SAME_DATE_CONFLICT"
    assert matrix[101]["fields"]["benchmark_tiers"]["status"] == "HOLD_SOURCE"


def test_missing_ack_is_not_a_terminal_or_permission_to_call():
    class MissingAck(MemoryLedger):
        def create(self, name, raw):
            super().create(name, raw)
            return None

    result, ledger, provider = run_case(ledger=MissingAck())
    assert result["state"] == "INCOMPLETE" and not provider.calls
    assert not result["terminal_retained"]


def test_method_swap_and_duplicate_page_are_rejected():
    ready, _, _, pack, _ = fixture()
    bad = deepcopy(pack)
    bad["pages"][0]["count_raw_b64"] = bad["pages"][0]["generation_raw_b64"]
    with pytest.raises(ValueError):
        runtime.validate_pack(bad, ready)
    bad = deepcopy(pack)
    bad["pages"].append(deepcopy(bad["pages"][0]))
    with pytest.raises(ValueError):
        runtime.validate_pack(bad, ready)


def test_complete_401_fake_queue_or_honest_time_incomplete():
    result, ledger, provider = run_case(401)
    assert result["state"] == "COMPLETE_PRIVATE_DISPOSITIONS" and result["terminal_pages"] == 401
    assert len(provider.calls) == 802 and len(ledger.data) == 2010
    ticks = [0]

    def clock():
        ticks[0] += 2
        return ticks[0]

    result, ledger, provider = run_case(401, clock=clock)
    assert result["state"] == "INCOMPLETE" and result["terminal_pages"] < 401
    assert "terminal.json" not in ledger.data


def test_physical_page_cannot_split_into_multiple_paid_keys():
    ready, _, _, pack, _ = fixture(2)
    pack["pages"][1]["binding"]["page"] = 1
    with pytest.raises(ValueError, match="DUPLICATE_PHYSICAL_SOURCE_PAGE"):
        runtime.validate_pack(pack, ready)


def test_evidence_identity_is_field_bound_not_approval_receipt_bound():
    v = {
        "rows": [
            {
                "code": 101,
                "plan_type": "DIRECT",
                "family_id": "f",
                "fields": {f: {"state": "SOURCE"} for f in runtime.FIELDS},
            }
        ],
        "reuse": {},
        "reuse_sha256": "a" * 64,
    }
    target = runtime.matrix(v)
    page = {
        "codes": [101],
        "pdf_sha256": "a" * 64,
        "page": 1,
        "text_sha256": "b" * 64,
        "policy_version": "p",
        "taxonomy_version": "t",
        "edition": None,
    }
    fact = {
        "dimension": "shared",
        "role": "fund",
        "value": "5",
        "unit": "PERCENT",
        "reporting_date": "2026-09-30",
        "quote": "5%",
    }
    for receipt in ["c" * 64, "d" * 64]:
        runtime.merge_fields(
            target,
            page,
            {"market_cap_mix": {"status": "candidate", "facts": [fact]}},
            "page",
            receipt,
        )
    cap = target[101]["fields"]["market_cap_mix"]["facts"]
    assert (
        len(cap) == 1
        and cap[0]["witness_receipt_sha256"] == "c" * 64
        and not cap[0]["publication_permitted"]
    )
    runtime.merge_fields(
        target,
        page,
        {"portfolio_concentration": {"status": "candidate", "facts": [fact]}},
        "page",
        "c" * 64,
    )
    concentration = target[101]["fields"]["portfolio_concentration"]["facts"]
    assert concentration[0]["evidence_key"] != cap[0]["evidence_key"]


def test_known_source_profile_cannot_relabel_another_family():
    from mfdataindia.tagging.combined_batch import KOTAK_PDF

    assert not runtime.known_context(
        {
            "pdf_sha256": KOTAK_PDF,
            "page": 8,
            "codes": [101],
            "family_id": "synthetic",
            "mapping_state": "FAMILY_VERIFIED",
        }
    )


def test_known_input_token_hold_does_not_discard_independent_next_page():
    ledger = MemoryLedger()
    count_calls = [0]

    def transform(method, value):
        if method == "countTokens":
            count_calls[0] += 1
            if count_calls[0] == 1:
                return {"totalTokens": 8001}
        return value

    result, ledger, provider = run_case(2, ledger, Provider(ledger, transform=transform))
    assert result["state"] == "COMPLETE_PRIVATE_DISPOSITIONS" and result["terminal_pages"] == 2
    assert provider.calls == ["countTokens", "countTokens", "generateContent"]
    assert len(ledger.data) == 13  # below5N+5 ceiling, no generation on first page
    final = runtime.decode(ledger.data["disposition-final.private.json"])
    assert (
        "COUNT_OVER_CAP"
        in final[0]["fields"]["stated_portfolio_construction"]["model_outcomes"].values()
    )


def test_global_receipts_remain_bounded_for_complete_maximum_queue():
    result, ledger, _ = run_case(401)
    assert result["state"] == "COMPLETE_PRIVATE_DISPOSITIONS"
    assert len(ledger.data["summary.private.json"]) <= 65536
    assert len(ledger.data["terminal.json"]) <= 32768
    summary = runtime.decode(ledger.data["summary.private.json"])
    terminal = runtime.decode(ledger.data["terminal.json"])
    assert (
        summary["eligible_pages"] == summary["terminal_pages"] == terminal["terminal_pages"] == 401
    )
    assert summary["terminal_manifest_sha256"] == terminal["terminal_manifest_sha256"]
