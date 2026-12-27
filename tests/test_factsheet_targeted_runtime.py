"""Synthetic, provider-free tests of the targeted runtime's real shared seams."""

from copy import deepcopy
import hashlib
import io
from pathlib import Path

import pytest

from mfdataindia.enrichment import factsheet_targeted as targeted
from mfdataindia.enrichment import factsheet_targeted_runtime as runtime
from mfdataindia.enrichment import factsheet_vertex as v, factsheet_vertex_dev as dev
from mfdataindia.enrichment import factsheet_vertex_run as runner, monthly_pdf, pdf_security_v3
from mfdataindia.review.policy import fingerprint

OP = "op-amcreader-targeted-20261216b"


@pytest.fixture(autouse=True)
def retained_synthetic_receipt_contract(monkeypatch):
    # Tests below use synthetic v3 extraction receipts, not a live PDF worker.
    monkeypatch.setattr(pdf_security_v3, "version", lambda _: "6.21.4")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


@pytest.fixture
def cases():
    result = []
    decoder = Path(monthly_pdf.__file__)
    for source_sha, heading, page in runtime.ROSTER:
        # Synthetic text/receipt, never asserted to be actual held-source bytes.
        text = heading + "\nAUM: INR 12.30 crore\nBenchmark Name: Synthetic TRI"
        base = {
            "source_hash": source_sha,
            "policy_hash": fingerprint(monthly_pdf.policy()),
            "extractor_version": pdf_security_v3.dependency_contract()["version"],
            "engine_hash": digest(
                decoder.read_bytes() + decoder.with_name("_monthly_pdf_worker.py").read_bytes()
            ),
            "document_pages": 400,
            "whole_document_coverage": False,
            "pages": [{"page": page, "text": text, "text_hash": digest(text.encode())}],
        }
        extraction = v.canonical({**base, "extraction_hash": fingerprint(base)})
        for field in ("closing_aum", "primary_benchmark"):
            question = v.canonical(
                {
                    "source_sha256": source_sha,
                    "extraction_sha256": digest(extraction),
                    "text_sha256": digest(text.encode()),
                    "physical_page": page,
                    "source_heading": heading,
                    "heading_line": 1,
                    "first_line": 1,
                    "last_line": 3,
                    "requested_field": field,
                }
            )
            prepared = targeted.prepare_question(
                question, extraction, reviewed_question_sha256=digest(question)
            )
            count = v.canonical({"model": v.RESOURCE, **v.decode(prepared.request)})
            result.append(
                runtime.prepare_case(
                    question,
                    extraction,
                    reviewed_question_sha256=digest(question),
                    generation_raw=prepared.request,
                    count_raw=count,
                )
            )
    return result


class Response:
    status_code = 200

    def __init__(self, value):
        class Raw(io.BytesIO):
            def read(self, length, *, decode_content=False):
                return super().read(length)

        self.raw = Raw(v.canonical(value))

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass


class JournalSession:
    def __init__(self, fail=()):
        self.posts = []
        self.fail = set(fail)

    def mount(self, *args):
        pass

    def post(self, url, **kwargs):
        self.posts.append((url, kwargs))
        if len(self.posts) in self.fail:
            raise OSError("SYNTHETIC_SECRET_NOT_FOR_OUTPUT")
        return Response(
            {
                "bucket": runner.ARCHIVE_BUCKET,
                "name": kwargs["params"]["name"],
                "size": str(len(kwargs.get("data", b""))),
                "generation": "123",
            }
        )


class Transport:
    profile_name = runtime.PROFILE

    def __init__(self, fail=None, mutate=None):
        self.calls = []
        self.fail = fail
        self.mutate = mutate

    def call(self, method, raw):
        self.calls.append((method, raw))
        if self.mutate:
            self.mutate()
        if len(self.calls) == self.fail:
            raise runner.Stop("TRANSPORT_OUTCOME_UNKNOWN")
        assert type(raw) is bytes
        body = v.decode(raw)
        context = v.decode(body["contents"][0]["parts"][0]["text"].encode())
        if method == "countTokens":
            assert body["model"] == v.RESOURCE
            return {"totalTokens": 10}
        assert "model" not in body
        reply = {k: context[k] for k in ("question_id", "source_heading", "requested_field")}
        reply.update(status="unavailable", reason="MISSING")
        return {
            "modelVersion": runtime.MODEL,
            "usageMetadata": {
                "promptTokenCount": 10,
                "candidatesTokenCount": 1,
                "thoughtsTokenCount": 0,
            },
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {"parts": [{"text": v.canonical(reply).decode()}]},
                }
            ],
        }


def plan_for(cases):
    return runtime.prepare_plan(OP, cases, runtime_identity=runner.IDENTITY)


def run(cases, *, fail=(), transport=None, plan=None, approved=None):
    plan = plan_for(cases) if plan is None else plan
    # Synthetic test trust root; production must use separate reviewed immutable binding.
    approved = plan["plan_sha256"] if approved is None else approved
    session = JournalSession(fail)
    ledger = runner.GCSLedger(
        OP, runner.Access(runner.IDENTITY, "synthetic"), profile=runtime.PROFILE, session=session
    )
    transport = Transport() if transport is None else transport
    result = runtime.execute(
        plan, cases, approved_plan_sha256=approved, transport=transport, ledger=ledger
    )
    return result, transport, session, ledger


def test_ten_cases_raw_methods_43_records_and_cap44(cases):
    result, transport, session, ledger = run(cases)
    assert result["state"] == "COMPLETED_CANDIDATES_ONLY"
    assert result["completion_marker_persisted"] and result["comparison_persisted"]
    assert not result["stop_marker_persisted"] and not result["journal_write_uncertain"]
    assert len(transport.calls) == 20 and len(session.posts) == ledger.create_attempts == 43
    assert session.posts[-1][1]["params"]["name"].endswith("comparison.json")
    for i, case in enumerate(cases):
        assert transport.calls[i * 2] == ("countTokens", case["vertex_count_request_raw"].encode())
        assert transport.calls[i * 2 + 1] == (
            "generateContent",
            case["vertex_request_raw"].encode(),
        )
    with pytest.raises(runner.Stop, match="LEDGER_WRITE_BUDGET_EXHAUSTED"):
        ledger.create("extra.json", {})
    assert len(session.posts) == 43


@pytest.mark.parametrize("ordinal", range(1, 44))
def test_each_write_failure_is_terminal_no_retry_or_extra_comparison_stop(cases, ordinal):
    result, _, session, ledger = run(cases, fail={ordinal})
    names = [post[1]["params"]["name"] for post in session.posts]
    assert len(names) == len(set(names))  # No failed name was replayed.
    assert len(names) <= 43 and ledger.create_attempts <= 43
    assert not result["comparison_persisted"] and result["journal_write_uncertain"]
    assert result["state"] != "COMPLETED_CANDIDATES_ONLY"
    assert "SYNTHETIC_SECRET_NOT_FOR_OUTPUT" not in v.canonical(result).decode()
    if ordinal == 43:
        assert len(names) == 43 and not result["stop_marker_persisted"]
        assert result["completion_marker_persisted"]
        assert result["reason"] == "COMPARISON_PERSISTENCE_UNCONFIRMED"


def test_failed_completed_and_stop_do_not_claim_marker_persistence(cases):
    result, _, session, _ = run(cases, fail={42, 43})
    assert len(session.posts) == 43 and result["diagnostic_persistence_failed"]
    assert not result["stop_marker_persisted"] and not result["completion_marker_persisted"]


@pytest.mark.parametrize("nth", (1, 2, 19, 20))
def test_uncertain_model_submission_stops_no_retry(cases, nth):
    result, transport, _, _ = run(cases, transport=Transport(fail=nth))
    assert len(transport.calls) == nth
    assert result["state"] == "SUBMISSION_UNKNOWN_STOP" and result["unknown_submission_possible"]
    assert result["stop_marker_persisted"] and not result["journal_write_uncertain"]


@pytest.mark.parametrize(
    "bad",
    (
        "missing-count",
        "missing-hash",
        "swap",
        "schema",
        "model",
        "extra",
        "oracle",
        "input",
        "roster",
        "profile",
        "hash",
        "raw-spacing",
    ),
)
def test_malformed_or_unreviewed_body_rejected_before_any_journal(cases, bad):
    approved_plan = plan_for(cases)
    changed = deepcopy(cases)
    case = changed[0]
    if bad == "missing-count":
        del case["vertex_count_request_raw"]
    elif bad == "missing-hash":
        del case["vertex_count_request_sha256"]
    elif bad == "swap":
        case["vertex_request_raw"], case["vertex_count_request_raw"] = (
            case["vertex_count_request_raw"],
            case["vertex_request_raw"],
        )
    elif bad in ("schema", "model", "extra", "input"):
        body = v.decode(case["vertex_count_request_raw"].encode())
        if bad == "schema":
            body["generationConfig"]["responseSchema"] = {}
        elif bad == "model":
            body["model"] = "wrong"
        elif bad == "extra":
            body["tools"] = []
        else:
            body["contents"] = []
        case["vertex_count_request_raw"] = v.canonical(body).decode()
    elif bad == "oracle":
        case["oracle"] = "synthetic answer"
    elif bad == "roster":
        changed.reverse()
    elif bad == "profile":
        case["profile"] = "legacy"
    elif bad == "hash":
        case["vertex_count_request_sha256"] = "0" * 64
    elif bad == "raw-spacing":
        case["vertex_count_request_raw"] += " "
    if "vertex_count_request_raw" in case and bad not in {"hash", "missing-hash"}:
        case["vertex_count_request_sha256"] = digest(case["vertex_count_request_raw"].encode())
    result, transport, session, _ = run(
        changed, plan=approved_plan, approved=approved_plan["plan_sha256"]
    )
    assert result["stage"] == "validation" and not session.posts and not transport.calls
    assert not result["stop_marker_persisted"]


def test_self_rehashed_valid_case_cannot_enroll_against_prior_external_pin(cases):
    old_plan = plan_for(cases)
    changed = deepcopy(cases)
    # Valid independently reconstructible source, but it is NOT the approved question.
    q = v.decode(changed[0]["question_raw"].encode())
    q["last_line"] = 2
    qraw = v.canonical(q)
    eraw = changed[0]["extraction_raw"].encode()
    prep = targeted.prepare_question(qraw, eraw, reviewed_question_sha256=digest(qraw))
    changed[0] = runtime.prepare_case(
        qraw,
        eraw,
        reviewed_question_sha256=digest(qraw),
        generation_raw=prep.request,
        count_raw=v.canonical({"model": v.RESOURCE, **v.decode(prep.request)}),
    )
    new_plan = plan_for(changed)
    result, transport, session, _ = run(changed, plan=new_plan, approved=old_plan["plan_sha256"])
    assert result["reason"] == "PLAN_BINDING_DIFFERS" and not session.posts and not transport.calls


@pytest.mark.parametrize("part", ("transport", "ledger", "operation"))
def test_profile_parity_before_reservation(cases, part):
    plan = plan_for(cases)
    s = JournalSession()
    t = Transport()
    ledger = runner.GCSLedger(
        OP, runner.Access(runner.IDENTITY, "synthetic"), profile=runtime.PROFILE, session=s
    )
    if part == "transport":
        t.profile_name = "legacy"
    elif part == "ledger":
        ledger.profile_name = "legacy"
    else:
        ledger.operation_id = "op-amcreader-targeted-20980101b"
    result = runtime.execute(
        plan, cases, approved_plan_sha256=plan["plan_sha256"], transport=t, ledger=ledger
    )
    assert result["reason"] == "PROFILE_FORBIDDEN" and not s.posts and not t.calls


def test_caller_mutation_cannot_change_snapshotted_dispatch(cases):
    original = cases[0]["vertex_request_raw"].encode()
    transport = Transport(mutate=lambda: cases[0].update(vertex_request_raw="changed"))
    result, _, _, _ = run(cases, transport=transport)
    assert result["comparison_persisted"] and transport.calls[1][1] == original


@pytest.mark.parametrize(
    "profile,operation,limit",
    (
        ("legacy", dev.OPERATION, 39),
        ("hdfc-pro-review-v1", "op-hdfc-pro-review-20980101a", 7),
        (runtime.PROFILE, OP, 43),
    ),
)
def test_storage_closed_caps_and_all_original_guards(monkeypatch, profile, operation, limit):
    session = JournalSession()
    monkeypatch.setattr(runner.requests, "Session", lambda: session)
    storage = dev.Storage(
        runner.Access(runner.IDENTITY, "synthetic"), profile=profile, operation_id=operation
    )
    url = "https://storage.googleapis.com/upload/storage/v1/b/" + runner.ARCHIVE_BUCKET + "/o"
    params = {"name": storage.prefix + "ledger/a.json", "ifGenerationMatch": "0"}
    for bad_url, bad_params in (
        (url + "/evil", params),
        (url, {**params, "ifGenerationMatch": "1"}),
        (url, {**params, "name": "wrong/ledger/a.json"}),
    ):
        with pytest.raises(runner.Stop, match="RUNTIME_BINDING_INVALID"):
            storage.post(bad_url, params=bad_params)
        assert storage.creates == 0
    for _ in range(limit):
        storage.post(url, params=params)
    with pytest.raises(runner.Stop, match="STORAGE_BUDGET_EXHAUSTED"):
        storage.post(url, params=params)
    assert len(session.posts) == storage.creates == limit


def test_unknown_profile_and_wrong_operation_reject_before_session(monkeypatch):
    monkeypatch.setattr(
        runner.requests, "Session", lambda: pytest.fail("must reject before session")
    )
    for profile, op in (("targeted", OP), (runtime.PROFILE, dev.OPERATION)):
        with pytest.raises(runner.Stop):
            dev.Storage(
                runner.Access(runner.IDENTITY, "synthetic"), profile=profile, operation_id=op
            )


def test_vertex_transport_keeps_exact_raw_bytes_and_rejects_dict(cases):
    class Session:
        trust_env = True

        def mount(self, *args):
            pass

        def post(self, url, **kwargs):
            assert kwargs["data"] == cases[0]["vertex_count_request_raw"].encode()
            assert kwargs["allow_redirects"] is False and kwargs["timeout"] == (5, 30)
            return Response({"totalTokens": 10})

    http = runner.VertexHTTP(
        runner.Access(runner.IDENTITY, "synthetic"), profile=runtime.PROFILE, session=Session()
    )
    assert http.call("countTokens", cases[0]["vertex_count_request_raw"].encode()) == {
        "totalTokens": 10
    }
    with pytest.raises(runner.Stop, match="REQUEST_BYTE_BOUND"):
        http.call("countTokens", {})


@pytest.mark.parametrize(
    "kind", ("count", "actual-input", "zero-input", "output", "usage-missing", "model", "finish")
)
def test_actual_usage_model_and_finish_fail_closed(cases, kind):
    class Bad(Transport):
        def call(self, method, raw):
            value = super().call(method, raw)
            if kind == "count" and method == "countTokens":
                value["totalTokens"] = 32769
            if method == "generateContent":
                if kind == "actual-input":
                    value["usageMetadata"]["promptTokenCount"] = 32769
                if kind == "zero-input":
                    value["usageMetadata"]["promptTokenCount"] = 0
                if kind == "output":
                    value["usageMetadata"]["candidatesTokenCount"] = 2049
                if kind == "usage-missing":
                    del value["usageMetadata"]
                if kind == "model":
                    value["modelVersion"] = "wrong"
                if kind == "finish":
                    value["candidates"][0]["finishReason"] = "MAX_TOKENS"
            return value

    result, transport, _, _ = run(cases, transport=Bad())
    assert result["state"] == "KNOWN_RESPONSES_STOPPED"
    assert len(transport.calls) == (1 if kind == "count" else 2)
    assert result["stop_marker_persisted"] and not result["comparison_persisted"]
    assert not result["journal_write_uncertain"]


def test_deadline_before_reservation_loop_does_not_send_rpc(cases):
    plan = plan_for(cases)
    session = JournalSession()
    ledger = runner.GCSLedger(
        OP, runner.Access(runner.IDENTITY, "synthetic"), profile=runtime.PROFILE, session=session
    )
    transport = Transport()
    stamps = iter((0.0, 1490.0))
    result = runtime.execute(
        plan,
        cases,
        approved_plan_sha256=plan["plan_sha256"],
        transport=transport,
        ledger=ledger,
        monotonic=lambda: next(stamps),
    )
    assert result["reason"] == "BATCH_WINDOW_EXPIRED" and not transport.calls
    assert len(session.posts) == 2  # operation then terminal stopped; no extra comparison
    assert result["stop_marker_persisted"]


def test_spent_operation_reservation_cannot_append_record44(cases):
    class Once(JournalSession):
        def __init__(self):
            super().__init__()
            self.names = set()

        def post(self, url, **kwargs):
            name = kwargs["params"]["name"]
            response = super().post(url, **kwargs)
            if name in self.names:
                response.status_code = 412
            self.names.add(name)
            return response

    plan = plan_for(cases)
    session = Once()
    transport = Transport()

    def invoke(execution):
        ledger = runner.GCSLedger(
            OP,
            runner.Access(runner.IDENTITY, "synthetic"),
            profile=runtime.PROFILE,
            session=session,
        )
        return runtime.execute(
            plan,
            cases,
            approved_plan_sha256=plan["plan_sha256"],
            transport=transport,
            ledger=ledger,
            execution=execution,
        )

    first = runtime.JOB + "-abcde"
    assert invoke(first)["comparison_persisted"]
    assert session.posts[0][1]["params"]["ifGenerationMatch"] == "0"
    assert v.decode(session.posts[0][1]["data"])["execution"] == first
    assert v.decode(session.posts[-1][1]["data"])["execution"] == first
    names = set(session.names)
    result = invoke(runtime.JOB + "-fghij")
    assert len(transport.calls) == 20  # no second model submission
    assert len(session.posts) == 44  # last is failed reservation, not record44
    assert session.names == names and len(names) == 43
    assert not result["stop_marker_persisted"]
    assert result["stop_marker_skipped"] == "RESERVATION_UNCONFIRMED"


def test_logical_question_identity_separate_from_guard_compatible_journal_name(cases):
    result, _, session, _ = run(cases)
    comparison = v.decode(session.posts[-1][1]["data"])
    assert comparison["question_ids"] == [c["question_id"] for c in cases]
    assert all(c["question_id"].startswith("q_") and c["id"].startswith("q-") for c in cases)
    assert result["comparison_persisted"]


def test_unknown_execution_reservation_stops_before_provider_dispatch(cases):
    plan = plan_for(cases)
    session = JournalSession(fail=(1,))
    ledger = runner.GCSLedger(
        OP, runner.Access(runner.IDENTITY, "synthetic"), profile=runtime.PROFILE, session=session
    )
    transport = Transport()
    execution = runtime.JOB + "-abcde"
    result = runtime.execute(
        plan,
        cases,
        approved_plan_sha256=plan["plan_sha256"],
        transport=transport,
        ledger=ledger,
        execution=execution,
    )
    assert not transport.calls
    assert len(session.posts) == 1
    assert v.decode(session.posts[0][1]["data"])["execution"] == execution
    assert result["stop_marker_skipped"] == "RESERVATION_UNCONFIRMED"
    assert not result["comparison_persisted"]


def test_old_a_operation_rejected_before_provider_or_ledger(cases):
    for old in ("op-amcreader-targeted-20261214a", "op-amcreader-targeted-20980101a"):
        with pytest.raises(Exception):
            runtime.prepare_plan(old, cases, runtime_identity=runtime.IDENTITY)
        plan = runtime.prepare_plan(OP, cases, runtime_identity=runtime.IDENTITY)
        plan["operation_id"] = old

        class NoEffects:
            def __getattr__(self, key):
                pytest.fail("effect attempted for old operation: " + key)

        with pytest.raises(Exception):
            runtime.execute(
                plan,
                cases,
                approved_plan_sha256=plan["plan_sha256"],
                transport=NoEffects(),
                ledger=NoEffects(),
            )
