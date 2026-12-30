"""Synthetic, provider-free tests; actual source passages remain private."""

import json

import pytest

from mfdataindia.enrichment import factsheet_tagging_pilot as pilot


@pytest.fixture
def cases():
    rows = []
    for index in range(2):
        original = {
            "scheme_code": 100001 + index, "isin": f"INF0000000{index}A",
            "source_pdf_sha256": pilot.sha(f"synthetic-pdf-{index}".encode()),
            "source_scheme": f"Synthetic Scheme {index}", "variant": "REGULAR GROWTH",
            "physical_page": index + 1, "source_context_date": None,
            "source_edition": "synthetic", "mandate_effective_date": None,
        }
        text = (
            "Synthetic mandate with large cap exposure statement."
            if index == 0 else "Synthetic mandate with momentum exposure statement."
        )
        user = {
            "format": "mfdata-two-fund-mandate-text-v1",
            "scheme_code": original["scheme_code"], "isin": original["isin"],
            "source_pdf_sha256": original["source_pdf_sha256"],
            "source_scheme": original["source_scheme"], "variant": original["variant"],
            "physical_page": original["physical_page"],
            "source_context_date": original["source_context_date"],
            "source_edition": original["source_edition"],
            "mandate_effective_date": None, "source_text": text,
        }
        generation = {
            "systemInstruction": {"parts": [{"text": pilot.SYSTEM}]},
            "contents": [{"role": "user", "parts": [{"text": pilot.canonical(user).decode()}]}],
            "generationConfig": {
                "candidateCount": 1, "maxOutputTokens": 512,
                "responseMimeType": "application/json", "responseSchema": pilot.SCHEMA,
                "thinkingConfig": {"thinkingLevel": "MINIMAL", "includeThoughts": False},
            },
        }
        count = {"model": pilot.RESOURCE, **generation}
        generate_raw, count_raw = pilot.canonical(generation), pilot.canonical(count)
        rows.append({
            "scheme_code": original["scheme_code"], "isin": original["isin"],
            "source_pdf_sha256": original["source_pdf_sha256"],
            "generate_request": generation, "generate_sha256": pilot.sha(generate_raw),
            "generate_bytes": len(generate_raw), "count_request": count,
            "count_sha256": pilot.sha(count_raw), "count_bytes": len(count_raw),
        })
    return rows


def reply(index, rows, **changes):
    case = rows[index]
    source = pilot.private_source(case)
    data = {
        "scheme_code": case["scheme_code"], "isin": case["isin"],
        "status": "supported",
        "tag_key": "declared_mandate" if index == 0 else "declared_strategy",
        "tag_value": "large_cap" if index == 0 else "momentum",
        "source_quote": pilot.private_source(rows[index])["source_text"],
        "source_page": source["physical_page"], "reason": None,
    }
    data.update(changes)
    return pilot.canonical(data)


def generation(index, rows, **changes):
    value = {
        "modelVersion": pilot.MODEL,
        "usageMetadata": {"promptTokenCount": 90, "candidatesTokenCount": 80, "thoughtsTokenCount": 4},
        "candidates": [{"finishReason": "STOP", "content": {"parts": [{"text": reply(index, rows).decode()}]}}],
    }
    value.update(changes)
    return pilot.canonical(value)


def test_synthetic_private_requests_are_byte_bound(cases):
    for index, case in enumerate(cases):
        count, generation_raw = pilot.requests_for(index, case)
        assert pilot.sha(count) == case["count_sha256"]
        assert pilot.sha(generation_raw) == case["generate_sha256"]
        assert pilot.decode_unique(count) == {"model": pilot.RESOURCE, **pilot.decode_unique(generation_raw)}
    with pytest.raises(ValueError):
        pilot.requests_for(0, {**cases[0], "generate_bytes": 1})
    with pytest.raises(ValueError):
        pilot.requests_for(0, {**cases[0], "source_pdf_sha256": "0" * 64})
    assert all("source_text" not in row for row in cases)


def test_synthetic_private_bundle_rejects_tamper(cases, monkeypatch):
    bundle = {
        "format": "mfdata-two-fund-vertex-text-requests-v1",
        "model": pilot.MODEL, "resource": pilot.RESOURCE,
        "maximum_count_requests": 2, "maximum_generate_requests": 2,
        "serial_only": True, "retries": 0,
        "independent_oracles_included": False, "live_execution_authorized_by_this_file": False,
        "cases": cases,
    }
    raw = pilot.canonical(bundle)
    monkeypatch.setattr(pilot, "PRIVATE_BUNDLE_SHA256", pilot.sha(raw))
    assert pilot.private_cases(raw) == cases
    with pytest.raises(ValueError, match="PRIVATE_BUNDLE_DIFFERS"):
        pilot.private_cases(raw + b" ")
    with pytest.raises(ValueError):
        malformed = pilot.canonical({**bundle, "cases": cases[:1]})
        monkeypatch.setattr(pilot, "PRIVATE_BUNDLE_SHA256", pilot.sha(malformed))
        pilot.private_cases(malformed)


@pytest.mark.parametrize("bad", [-1, 2, True, "0", None])
def test_no_caller_selected_case(cases, bad):
    with pytest.raises(ValueError, match="TAGGING_CASE_INVALID"):
        pilot.requests_for(bad, cases[0])


@pytest.mark.parametrize("value", [0, -1, 8193, True, "8192", None])
def test_count_bound(value):
    with pytest.raises(ValueError):
        pilot.count_tokens(pilot.canonical({"totalTokens": value}))


def test_count_duplicate_member_stops():
    with pytest.raises(ValueError, match="TAGGING_DUPLICATE_JSON_MEMBER"):
        pilot.count_tokens(b'{"totalTokens":200,"totalTokens":100}')


@pytest.mark.parametrize("index", [0, 1])
def test_supported_and_abstained_candidate_shapes(cases, index):
    assert pilot.validate_reply(index, cases[index], reply(index, cases))["status"] == "supported"
    reason = "The mandate expressly names the exposure."
    supported = reply(index, cases, reason=reason)
    assert pilot.validate_reply(index, cases[index], supported)["reason"] == reason
    abstain = reply(index, cases, status="insufficient_evidence", tag_key=None, tag_value=None,
                    source_quote=None, source_page=None, reason="Source does not establish a label.")
    assert pilot.validate_reply(index, cases[index], abstain)["status"] == "insufficient_evidence"


@pytest.mark.parametrize("reason", [None, "", " \t", 1, "x" * 201])
def test_abstention_requires_a_bounded_nonblank_reason(cases, reason):
    abstain = reply(0, cases, status="insufficient_evidence", tag_key=None, tag_value=None,
                    source_quote=None, source_page=None, reason=reason)
    with pytest.raises(ValueError, match="TAGGING_ABSTAIN_INVALID"):
        pilot.validate_reply(0, cases[0], abstain)


def test_source_span_must_be_contiguous_and_label_defining(cases):
    # Synthetic text carries the same two vocabulary anchors, without real source passages.
    for index, anchor in ((0, "large cap"), (1, "momentum")):
        row = dict(cases[index])
        user = pilot.private_source(row)
        user["source_text"] = f"Synthetic mandate with {anchor} exposure statement."
        generation = dict(row["generate_request"])
        generation["contents"] = [{"role": "user", "parts": [{"text": pilot.canonical(user).decode()}]}]
        row["generate_request"] = generation
        assert pilot.validate_reply(index, row, reply(index, [row if i == index else cases[i] for i in range(2)],
               source_quote=f"with {anchor} exposure statement"))["status"] == "supported"
        with pytest.raises(ValueError):
            pilot.validate_reply(index, row, reply(index, [row if i == index else cases[i] for i in range(2)],
                                 source_quote="Synthetic mandate with exposure statement"))


def test_short_verbatim_mandate_quote_is_accepted(cases):
    source = pilot.private_source(cases[0])
    source["source_text"] = "Investment objective: at least 80% large cap equity."
    cases[0]["generate_request"]["contents"][0]["parts"][0]["text"] = pilot.canonical(source).decode()

    candidate = reply(0, cases, source_quote="80% large cap", reason="The objective gives an allocation floor.")
    assert pilot.validate_reply(0, cases[0], candidate)["tag_value"] == "large_cap"


@pytest.mark.parametrize("change", [
    {"scheme_code": 100002}, {"isin": "other"}, {"source_quote": "truncated"},
    {"source_page": 99}, {"tag_value": "unknown"}, {"reason": 1},
    {"reason": " \t"}, {"reason": "x" * 201},
    {"source_quote": "invented large cap quote", "reason": "Reason cannot replace source evidence."},
])
def test_candidate_drift_stops(cases, change):
    with pytest.raises(ValueError):
        pilot.validate_reply(0, cases[0], reply(0, cases, **change))


def test_reply_duplicate_member_and_extra_field_stop(cases):
    with pytest.raises(ValueError, match="TAGGING_DUPLICATE_JSON_MEMBER"):
        pilot.validate_reply(0, cases[0], b'{"scheme_code":100001,"scheme_code":100001}')
    altered = json.loads(reply(0, cases))
    altered["holdings"] = "synthetic"
    with pytest.raises(ValueError):
        pilot.validate_reply(0, cases[0], pilot.canonical(altered))


@pytest.mark.parametrize("estimated,actual,output,thinking", [
    (8193, 1, 1, 1), (1, 8193, 1, 1), (1, 1, 400, 113), (1, 1, -1, 0), (1, 1, 1, True),
])
def test_usage_bounds_are_strict(estimated, actual, output, thinking):
    with pytest.raises(ValueError, match="TAGGING_USAGE_INVALID"):
        pilot.validate_usage(estimated, actual, output, thinking)


def test_generation_envelope(cases):
    answer, usage = pilot.validate_generation(0, cases[0], 100, generation(0, cases))
    assert answer["scheme_code"] == cases[0]["scheme_code"]
    assert usage == {"input_tokens": 90, "output_tokens": 80, "thinking_tokens": 4}
    for change in ({"modelVersion": "other"}, {"candidates": []},
                   {"usageMetadata": {"promptTokenCount": 8193, "candidatesTokenCount": 1}}):
        with pytest.raises(ValueError):
            pilot.validate_generation(0, cases[0], 100, generation(0, cases, **change))


class Ledger:
    def __init__(self, fail_at=None):
        self.rows, self.fail_at = {}, fail_at

    def create(self, name, raw):
        if name == self.fail_at or name in self.rows:
            raise RuntimeError("write uncertain or already exists")
        self.rows[name] = raw


class Transport:
    def __init__(self, cases, fail_at=None):
        self.cases, self.calls, self.fail_at = cases, [], fail_at

    def call(self, method, raw):
        index = len(self.calls) // 2
        self.calls.append((method, raw))
        if len(self.calls) == self.fail_at:
            raise TimeoutError("unknown submission")
        return pilot.canonical({"totalTokens": 100}) if method == "countTokens" else generation(index, self.cases)


def test_once_only_success_keeps_private_results_and_four_calls(cases):
    ledger, transport = Ledger(), Transport(cases)
    receipt = pilot.execute_once(transport, ledger, lambda: 10, cases)
    assert receipt["state"] == "PRIVATE_CANDIDATES_RETAINED"
    assert receipt["rpc_submissions"] == 4 and receipt["generation_submissions"] == 2
    assert len(transport.calls) == 4 and len(ledger.rows) == 12
    with pytest.raises(RuntimeError):
        pilot.execute_once(Transport(cases), ledger, lambda: 10, cases)


@pytest.mark.parametrize("fail_at", [1, 2, 3, 4])
def test_uncertain_call_stops_without_next_request(cases, fail_at):
    ledger, transport = Ledger(), Transport(cases, fail_at)
    receipt = pilot.execute_once(transport, ledger, lambda: 10, cases)
    assert receipt["state"] == "STOP_INSPECT_ONLY"
    assert receipt["rpc_submissions"] == fail_at
    assert receipt["unknown_submission_possible"] is True
    assert "completed.json" not in ledger.rows


def test_failed_intent_write_never_calls_provider(cases):
    ledger, transport = Ledger("case-1-counttokens-intent.json"), Transport(cases)
    with pytest.raises(RuntimeError):
        pilot.execute_once(transport, ledger, lambda: 10, cases)
    assert transport.calls == [] and "operation.json" in ledger.rows


def test_failed_response_write_or_deadline_never_replays(cases):
    ledger, transport = Ledger("case-1-counttokens-response.json"), Transport(cases)
    receipt = pilot.execute_once(transport, ledger, lambda: 10, cases)
    assert receipt["rpc_submissions"] == 1 and len(transport.calls) == 1
    assert "completed.json" not in ledger.rows
    clock = iter((0, 1380))
    receipt = pilot.execute_once(Transport(cases), Ledger(), lambda: next(clock), cases)
    assert receipt["rpc_submissions"] == 0
