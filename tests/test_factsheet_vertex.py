"""Zero-call comparison preparation. All HTTP transports below are synthetic."""

import base64
from copy import deepcopy
import hashlib
import importlib.util
import io
import json
from importlib.metadata import version
from pathlib import Path
from types import SimpleNamespace

import pytest
from pypdf import PdfReader, PdfWriter
from pydantic import ValidationError

from mfdataindia.enrichment import factsheet_reader as reader, factsheet_vertex as v
from mfdataindia.enrichment import factsheet_vertex_run as run

FIXTURES = Path(__file__).parent / "fixtures/factsheet_reader"
OP = "op-amcreader-s2-20261205a"


def prepared(profile="sbi"):
    # Sanitized, previously reviewed page-text fixtures; no model/server required.
    doc = json.loads((FIXTURES / (profile + ".json")).read_text())
    name, code, isin, pages = {
        "sbi": ("SBI Flexicap Fund", 103215, "INF200K01222", (18, 19)),
        "absl": ("Aditya Birla Sun Life Large Cap Fund", 103174, "INF209K01BR9", (14, 15)),
        "abakkus": ("Abakkus Small Cap Fund", 154214, "INF2JJD01185", (8, 9, 10)),
    }[profile]
    req = reader.Request(
        profile=profile,
        source_sha256=doc["source_sha256"],
        reporting_month="2026-09",
        variant=reader.Variant(
            amfi_code=code,
            isin=isin,
            amc=reader.AMCS[profile],
            fund_name=name,
            plan="REGULAR",
            option="GROWTH",
            catalogue_version="SANITIZED",
            catalogue_sha256="a" * 64,
        ),
        pages=pages,
        detail_page=pages[0],
    )
    claims, reason = reader._default_claims(req, tuple(doc["pages"]))
    assert reason is None
    case = {
        "id": profile + "-reference",
        "request_spec": req.model_dump(mode="json"),
        "edition_role": "sanitized reference",
        "source_sha256": req.source_sha256,
        "source_bytes": 100,
        "physical_pages": list(pages),
        "bundle": {"derived_sha256": "b" * 64, "derived_bytes": 100},
        "pages": doc["pages"],
        "expected": {
            f: list(claims[f].value)
            if f == "managers"
            else claims[f].value
            if f in claims
            else None
            for f in reader.FIELDS
        },
        "baseline": {
            "identity": {"status": "held", "reason": "EXACT_ISSUER_CODE_ISIN_BRIDGE_MISSING"}
        },
        "vertex_request": {"contents": [{"role": "user", "parts": [{"text": "synthetic"}]}]},
    }
    derived = pdf(len(pages))
    case["bundle"] = {
        "derived_sha256": hashlib.sha256(derived).hexdigest(),
        "derived_bytes": len(derived),
    }
    case["vertex_request"] = {
        "systemInstruction": {"parts": [{"text": v.SYSTEM}]},
        "contents": [
            {
                "role": "user",
                "parts": [
                    {
                        "inlineData": {
                            "mimeType": "application/pdf",
                            "data": base64.b64encode(derived).decode(),
                        }
                    },
                    {"text": v.canonical(v.context_for(req, doc["pages"])).decode()},
                ],
            }
        ],
        "generationConfig": v.generation_config(),
    }
    case["vertex_request_sha256"] = hashlib.sha256(v.canonical(case["vertex_request"])).hexdigest()
    fields = []
    for f in reader.FIELDS:
        c = claims.get(f)
        fields.append(
            {
                "field": f,
                "status": "candidate" if c else "unavailable",
                "value": c.value if c and f != "managers" else None,
                "names": list(c.value) if c and f == "managers" else [],
                "raw_value": c.raw_value if c else None,
                "unit": c.unit if c else None,
                "field_date": c.field_date if c else None,
                "reason": None if c else "MISSING",
                "evidence": [
                    {k: getattr(e, k) for k in ("page", "first_line", "last_line", "quote")}
                    for e in c.evidence
                ]
                if c
                else [],
            }
        )
    return case, {"fields": fields}


@pytest.mark.parametrize("profile", ["sbi", "absl", "abakkus"])
def test_grounding_and_field_recovery_do_not_promote_identity(profile):
    case, reply = prepared(profile)
    result = v.compare_reply(case, v.canonical(reply))
    assert all(f["reference_score"] in {"MATCH", "EXPECTED_GAP"} for f in result["fields"])
    assert result["identity"] == case["baseline"]["identity"]
    assert result["facts_accepted"] is False and result["publication"] == "NOT_ATTEMPTED"
    assert result["consumer_acceptance"] == "NOT_ATTEMPTED"


@pytest.mark.parametrize("bad", ["unit", "quote", "page", "line", "date", "number", "ber-ter"])
def test_invalid_grounding_and_semantics_withheld(bad):
    case, reply = prepared()
    f = reply["fields"][0]
    if bad == "unit":
        f["unit"] = "percent"
    elif bad == "quote":
        f["evidence"][0]["quote"] = "NOT IN THE SOURCE"
    elif bad == "page":
        f["evidence"][0]["page"] = 1
    elif bad == "line":
        f["evidence"][0]["first_line"] += 1
    elif bad == "date":
        f["field_date"] = "2026-08-31"
    elif bad == "number":
        f["value"] = "999.99"
    else:
        f = reply["fields"][1]
        ter = deepcopy(reply["fields"][2])
        ter["field"] = "ber"
        reply["fields"][1] = ter
    result = v.compare_reply(case, v.canonical(reply))
    row = next(r for r in result["fields"] if r["field"] == f["field"])
    assert row["state"] == "WITHHELD" and row["reference_score"] == "UNEXPECTED_GAP"


@pytest.mark.parametrize("target", ["scheme", "plan", "month"])
def test_wrong_target_never_borrows_regular_fields(target):
    case, reply = prepared()
    if target == "scheme":
        case["request_spec"]["variant"]["fund_name"] = "SBI Other Fund"
    elif target == "plan":
        case["request_spec"]["variant"]["plan"] = "DIRECT"
    else:
        case["request_spec"]["reporting_month"] = "2026-07"
    result = v.compare_reply(case, v.canonical(reply))
    assert all(f["state"] == "WITHHELD" for f in result["fields"])
    assert result["identity"] == case["baseline"]["identity"]


@pytest.mark.parametrize(
    "bad",
    ["extra-root", "extra-field", "missing-field", "duplicate-field", "identity", "duplicate-key"],
)
def test_strict_schema_does_not_accept_model_identity_or_missing_fields(bad):
    case, reply = prepared()
    if bad == "extra-root":
        reply["unexpected"] = True
    elif bad == "extra-field":
        reply["fields"][0]["unexpected"] = True
    elif bad == "missing-field":
        reply["fields"].pop()
    elif bad == "duplicate-field":
        reply["fields"][0] = deepcopy(reply["fields"][1])
    elif bad == "identity":
        reply["identity"] = {"status": "exact_keys_match"}
    raw = v.canonical(reply) if bad != "duplicate-key" else b'{"fields":[],"fields":[]}'
    with pytest.raises((ValueError, ValidationError)):
        v.compare_reply(case, raw)


def test_missing_data_is_explicit_and_never_guessed():
    case, reply = prepared("absl")
    result = v.compare_reply(case, v.canonical(reply))
    ter = next(f for f in result["fields"] if f["field"] == "ter")
    assert ter["state"] == "WITHHELD" and ter["reference_score"] == "EXPECTED_GAP"
    reply["fields"][0].update(status="unavailable", reason="MISSING", value=None, evidence=[])
    row = v.compare_reply(case, v.canonical(reply))["fields"][0]
    assert row["reference_score"] == "UNEXPECTED_GAP"


def test_source_cover_date_conflict_still_withholds_model_values():
    case, reply = prepared()
    case["baseline"]["document_date_state"] = "conflict"
    rows = v.compare_reply(case, v.canonical(reply))["fields"]
    assert all(r["state"] == "WITHHELD" for r in rows)
    assert all(r["reason"] == "DOCUMENT_REPORTING_MONTH_CONFLICT" for r in rows)


def test_grounded_manual_review_candidate_is_not_an_accepted_fact(monkeypatch):
    case, reply = prepared()
    claims, reason = reader._default_claims(
        reader.Request.model_validate_json(json.dumps(case["request_spec"])), tuple(case["pages"])
    )
    claims.pop("ber")
    monkeypatch.setattr(reader, "_default_claims", lambda *a: (claims, reason))
    r = next(f for f in v.compare_reply(case, v.canonical(reply))["fields"] if f["field"] == "ber")
    assert r["state"] == "GROUNDED_REVIEW_CANDIDATE" and r["reference_recovery_pending_review"]
    assert r["facts_accepted"] is False


@pytest.mark.parametrize("layout", ["absl", "abakkus"])
def test_real_retained_parser_miss_has_hand_checked_model_shaped_recovery(layout):
    # These are actual retained original page texts, not a removed baseline
    # claim, edited source, weakened parser or purported real provider response.
    fixture = json.loads((FIXTURES / (layout + "-retained-parser-miss.json")).read_text())
    req = reader.Request.model_validate_json(json.dumps(fixture["request"]))
    pages = tuple(fixture["pages"])
    for page in pages:
        assert hashlib.sha256(page["text"].encode()).hexdigest() == page["text_hash"]
    claims, reason = reader._default_claims(req, pages)
    assert reason is None
    assert all(f not in claims for f in fixture["parser_missed_fields"])
    identity = reader.identity(req, None)
    assert identity == fixture["expected_identity"]
    case = {
        "request_spec": fixture["request"],
        "pages": list(pages),
        "baseline": {"identity": identity},
        "expected": fixture["expected"],
    }
    result = v.compare_reply(case, v.canonical(fixture["model_shaped_offline_reply"]))
    recovered = {f["field"] for f in result["fields"] if f["reference_recovery_pending_review"]}
    assert recovered == set(fixture["parser_missed_fields"])
    assert all(
        f["state"] == "GROUNDED_REVIEW_CANDIDATE" and f["reference_score"] == "MATCH"
        for f in result["fields"]
        if f["field"] in recovered
    )
    assert all(f["reference_score"] in {"MATCH", "EXPECTED_GAP"} for f in result["fields"])
    assert result["identity"] == identity and result["identity"]["status"] == "held"
    assert result["facts_accepted"] is False and result["publication"] == "NOT_ATTEMPTED"


def pdf(pages=5):
    writer = PdfWriter()
    for n in range(pages):
        writer.add_blank_page(width=100 + n, height=200)
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


@pytest.mark.skipif(version("pypdf") != "6.21.4", reason="retained PDF bundle requires old pinned worker image")
def test_real_isolated_pdf_bundle_preserves_original_physical_pages_and_is_repeatable():
    raw = pdf()
    a = v.bundle_pdf(raw, (2, 4))
    b = v.bundle_pdf(raw, (2, 4))
    assert a == b and a["source_sha256"] == hashlib.sha256(raw).hexdigest()
    result = PdfReader(io.BytesIO(base64.b64decode(a["derived_pdf_base64"])))
    assert len(result.pages) == 2
    assert [int(p.mediabox.width) for p in result.pages] == [101, 103]
    assert a["physical_pages"] == [2, 4]


@pytest.mark.parametrize("pages", [(), (2, 1), (1, 1), (1, 2, 3, 4, 5), (True,), (401,)])
def test_pdf_bundle_bounds_before_worker(pages):
    with pytest.raises(ValueError, match="BOUNDED_PHYSICAL_PAGES_REQUIRED"):
        v.bundle_pdf(pdf(), pages)


@pytest.mark.skipif(version("pypdf") != "6.21.4", reason="retained PDF bundle requires old pinned worker image")
def test_bundle_rejects_bad_pdf_and_out_of_document_page():
    for raw, pages in [(b"not a PDF", (1,)), (pdf(1), (2,))]:
        with pytest.raises(ValueError, match="BUNDLE_WORKER_FAILED"):
            v.bundle_pdf(raw, pages)


@pytest.mark.skipif(version("pypdf") != "6.21.4", reason="retained PDF bundle requires old pinned worker image")
def test_bundle_rejects_false_source_binding(monkeypatch):
    raw = pdf(1)
    bundle = v.bundle_pdf(raw, (1,))
    bundle["source_sha256"] = "c" * 64
    monkeypatch.setattr(
        v.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout=v.canonical(bundle)),
    )
    with pytest.raises(ValueError, match="BUNDLE_BINDING_DIFFERS"):
        v.bundle_pdf(raw, (1,))


def plan_for(cases):
    return v.prepare_plan(OP, cases, runtime_identity=run.IDENTITY)


def test_fixed_plan_cost_bounds_and_source_binding():
    case, _ = prepared()
    cases = [dict(deepcopy(case), id=f"case-{n}") for n in range(9)]
    plan = plan_for(cases)
    assert plan["maximum_vertex_rpcs"] == 18 and plan["rpc_hard_cap"] == 24
    assert plan["cost"]["absolute_model_reserve_usd"] == "42.799104"
    assert plan["cost"]["rounded_model_ceiling_usd"] == "43"
    assert plan["cost"]["conditional_standard_estimate_usd"] == "0.2727936"
    assert plan["archive"]["maximum_ledger_creates_including_stop"] == 39
    assert plan["paid_execution_authorized"] is False
    assert plan == plan_for(cases)
    assert set(plan["source_code_sha256"]) >= {
        "factsheet_reader.py",
        "factsheet_vertex.py",
        "factsheet_vertex_run.py",
    }
    with pytest.raises(ValueError):
        plan_for(cases + cases)
    with pytest.raises(ValueError):
        v.prepare_plan(OP, cases, runtime_identity="owner@example.test")
    with pytest.raises(ValueError):
        v.prepare_plan("arbitrary-resource", cases, runtime_identity=run.IDENTITY)


@pytest.mark.parametrize("drift", ["output", "system", "tool", "context", "pdf", "text-hash"])
def test_even_rehashed_payload_cannot_change_reviewed_limits_or_context(drift):
    case, _ = prepared()
    body = case["vertex_request"]
    if drift == "output":
        body["generationConfig"]["maxOutputTokens"] = 65536
    elif drift == "system":
        body["systemInstruction"] = {"parts": [{"text": "changed"}]}
    elif drift == "tool":
        body["tools"] = [{"googleSearch": {}}]
    elif drift == "context":
        body["contents"][0]["parts"][1]["text"] = "different target"
    elif drift == "pdf":
        body["contents"][0]["parts"][0]["inlineData"]["data"] = base64.b64encode(
            b"%PDF-different"
        ).decode()
    else:
        case["pages"][0]["text"] += "corrupt"
    case["vertex_request_sha256"] = hashlib.sha256(v.canonical(body)).hexdigest()
    with pytest.raises(ValueError):
        plan_for([case])


class FakeTransport:
    def __init__(self, reply, *, failure=None, count=200, version=v.MODEL):
        self.reply, self.failure, self.count, self.version, self.calls = (
            reply,
            failure,
            count,
            version,
            [],
        )

    def call(self, method, body):
        self.calls.append(method)
        if self.failure == method:
            raise TimeoutError("SYNTHETIC_SECRET_MARKER")
        if method == "countTokens":
            return {"totalTokens": self.count}
        return {
            "modelVersion": self.version,
            "usageMetadata": {
                "promptTokenCount": 200,
                "candidatesTokenCount": 300,
                "thoughtsTokenCount": 10,
            },
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {"parts": [{"text": v.canonical(self.reply).decode()}]},
                }
            ],
        }


def execute(case, transport, ledger, **kwargs):
    plan = plan_for([case])
    return run.execute_reviewed(
        plan,
        [case],
        approved_plan_sha256=plan["plan_sha256"],
        transport=transport,
        ledger=ledger,
        **kwargs,
    )


def test_real_file_ledger_end_to_end_and_duplicate_entry_cannot_replay(tmp_path):
    case, reply = prepared()
    t = FakeTransport(reply)
    ledger = run.FileLedger(tmp_path)
    result = execute(case, t, ledger)
    assert result["state"] == "COMPLETED_CANDIDATES_ONLY" and result["paid_submissions"] == 1
    assert t.calls == ["countTokens", "generateContent"]
    assert len(list(tmp_path.glob("*.json"))) == 6
    second = execute(case, t, ledger)
    assert t.calls == ["countTokens", "generateContent"]
    assert second["state"] == "RESERVATION_OR_PRIOR_HISTORY_STOP"
    assert second["effect"] == "UNKNOWN_PRIOR_OPERATION" and second["disposition"] == "INSPECT_ONLY"
    assert "SYNTHETIC_SECRET_MARKER" not in v.canonical(second).decode()


def test_partial_history_stays_intact_and_blocks_submission(tmp_path):
    original = b'{"plan_sha256":'
    (tmp_path / "operation.json").write_bytes(original)
    case, reply = prepared()
    t = FakeTransport(reply)
    result = execute(case, t, run.FileLedger(tmp_path))
    assert not t.calls and result["effect"] == "UNKNOWN_PRIOR_OPERATION"
    assert (tmp_path / "operation.json").read_bytes() == original


def test_even_arbitrary_stop_messages_are_not_diagnostic_reason_codes(tmp_path):
    case, reply = prepared()

    class Bad(FakeTransport):
        def call(self, method, body):
            raise run.Stop("SYNTHETIC_SECRET_MARKER")

    result = execute(case, Bad(reply), run.FileLedger(tmp_path))
    assert result["reason"] == "LOCAL_OR_LEDGER_FAILURE"
    assert "SYNTHETIC_SECRET_MARKER" not in v.canonical(result).decode()


@pytest.mark.parametrize("method", ["countTokens", "generateContent"])
def test_unknown_submission_stops_without_replay_even_when_stop_journal_fails(tmp_path, method):
    case, reply = prepared()
    t = FakeTransport(reply, failure=method)

    class BrokenStop(run.FileLedger):
        def create(self, name, value):
            if name == "stopped.json":
                raise OSError("SYNTHETIC_SECRET_MARKER")
            super().create(name, value)

    result = execute(case, t, BrokenStop(tmp_path))
    assert result["state"] == "SUBMISSION_UNKNOWN_STOP"
    assert result["unknown_submission_possible"] is True and result["diagnostic_persistence_failed"]
    assert len(t.calls) == (1 if method == "countTokens" else 2)
    assert "SYNTHETIC_SECRET_MARKER" not in v.canonical(result).decode()


@pytest.mark.parametrize(
    "event,expected_calls,effect",
    [
        ("operation.json", [], "UNKNOWN_PRIOR_OPERATION"),
        ("sbi-reference-counttokens-intent.json", [], "NO_VERTEX_SUBMISSION_THIS_INVOCATION"),
        ("sbi-reference-generatecontent-intent.json", ["countTokens"], "RESPONSE_RECEIVED"),
        (
            "sbi-reference-generatecontent-response.json",
            ["countTokens", "generateContent"],
            "RESPONSE_RECEIVED",
        ),
        ("completed.json", ["countTokens", "generateContent"], "RESPONSE_RECEIVED"),
    ],
)
def test_journal_failures_preserve_actual_submission_knowledge(
    tmp_path, event, expected_calls, effect
):
    case, reply = prepared()
    t = FakeTransport(reply)

    class FaultLedger(run.FileLedger):
        def create(self, name, value):
            if name in {event, "stopped.json"}:
                raise OSError("SYNTHETIC_SECRET_MARKER")
            return super().create(name, value)

    result = execute(case, t, FaultLedger(tmp_path))
    assert t.calls == expected_calls and result["effect"] == effect
    assert result["disposition"] == "INSPECT_ONLY" and result["diagnostic_persistence_failed"]
    assert result["known_response_count"] == int("generateContent" in expected_calls)
    assert "SYNTHETIC_SECRET_MARKER" not in v.canonical(result).decode()


@pytest.mark.parametrize("problem", ["count", "version", "usage", "schema", "finish"])
def test_invalid_provider_response_stops_once(tmp_path, problem):
    case, reply = prepared()

    class Bad(FakeTransport):
        def call(self, method, body):
            r = super().call(method, body)
            if method == "generateContent":
                if problem == "usage":
                    r["usageMetadata"]["thoughtsTokenCount"] = 9000
                if problem == "schema":
                    r["candidates"][0]["content"]["parts"][0]["text"] = (
                        '{"SYNTHETIC_SECRET_MARKER":true}'
                    )
                if problem == "finish":
                    r["candidates"][0]["finishReason"] = "MAX_TOKENS"
            return r

    t = Bad(
        reply,
        count=32769 if problem == "count" else 200,
        version="unknown-alias" if problem == "version" else v.MODEL,
    )
    result = execute(case, t, run.FileLedger(tmp_path))
    assert result["state"] == "KNOWN_RESPONSES_STOPPED"
    assert t.calls == (
        ["countTokens"] if problem == "count" else ["countTokens", "generateContent"]
    )
    assert result["unknown_submission_possible"] is False
    assert "SYNTHETIC_SECRET_MARKER" not in v.canonical(result).decode()


@pytest.mark.parametrize("drift", ["plan", "body", "baseline"])
def test_local_drift_stops_before_operation_reservation(tmp_path, drift):
    case, reply = prepared()
    plan = plan_for([case])
    t = FakeTransport(reply)
    if drift == "plan":
        plan["endpoint"] = "https://other.invalid"
    elif drift == "body":
        case["vertex_request"]["contents"] = []
    else:
        case["baseline"]["identity"]["status"] = "exact_keys_match"
    r = run.execute_reviewed(
        plan,
        [case],
        approved_plan_sha256=plan["plan_sha256"],
        transport=t,
        ledger=run.FileLedger(tmp_path),
    )
    assert r["state"] == "LOCAL_VALIDATION_FAILED_NO_DISPATCH_THIS_INVOCATION"
    assert t.calls == [] and list(tmp_path.iterdir()) == []


def test_expired_window_spends_operation_but_cannot_dispatch(tmp_path):
    case, reply = prepared()
    t = FakeTransport(reply)
    ticks = iter([0, 1800])
    r = execute(case, t, run.FileLedger(tmp_path), monotonic=lambda: next(ticks))
    assert r["reason"] == "BATCH_WINDOW_EXPIRED" and not t.calls
    assert (tmp_path / "operation.json").exists()


class Response:
    def __init__(self, value=None, status=200, text=None):
        self.status_code = status
        self.content = v.canonical(value) if value is not None else (text or "").encode()
        self.text = self.content.decode()
        self.raw = SimpleNamespace(read=lambda n, **kw: self.content[:n])

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class Session:
    def __init__(self, responses):
        self.responses, self.calls, self.adapters = iter(responses), [], []

    def mount(self, *args):
        self.adapters.append(args)

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return next(self.responses)

    def get(self, url, **kwargs):
        return self.post(url, **kwargs)


def test_attached_identity_only_and_no_token_lookup_after_wrong_identity():
    s = Session([Response(text="owner@example.test")])
    with pytest.raises(run.Stop, match="ATTACHED_IDENTITY_MISMATCH"):
        run.attached_access(s)
    assert len(s.calls) == 1
    s = Session(
        [
            Response(text=run.IDENTITY),
            Response(
                {
                    "token_type": "Bearer",
                    "expires_in": 3600,
                    "access_token": "SYNTHETIC_SECRET_MARKER",
                }
            ),
        ]
    )
    access = run.attached_access(s)
    assert access.email == run.IDENTITY and "SYNTHETIC_SECRET_MARKER" not in repr(access)
    assert len(s.calls) == 2 and all(not k[1]["allow_redirects"] for k in s.calls)


def test_observed_1799_second_token_is_valid_for_bounded_worker():
    s = Session(
        [
            Response(text=run.IDENTITY),
            Response(
                {
                    "token_type": "Bearer",
                    "expires_in": 1799,
                    "access_token": "SYNTHETIC_SECRET_MARKER",
                }
            ),
        ]
    )
    access = run.attached_access(s)
    assert access.email == run.IDENTITY
    assert "SYNTHETIC_SECRET_MARKER" not in repr(access)
    assert len(s.calls) == 2


@pytest.mark.parametrize("lifetime", [1620, 1799, 3600])
def test_token_admission_retains_two_minute_margin_over_entire_process(lifetime):
    from mfdataindia.enrichment import factsheet_vertex_dev as dev

    assert dev.MAX_PROCESS == run.MAX_PROCESS_SECONDS == 1500
    assert run.TOKEN_SAFETY_MARGIN_SECONDS == 120
    assert run.MIN_TOKEN_LIFETIME_SECONDS == dev.MAX_PROCESS + 120
    s = Session(
        [
            Response(text=run.IDENTITY),
            Response({"token_type": "Bearer", "expires_in": lifetime, "access_token": "safe"}),
        ]
    )
    assert run.attached_access(s).email == run.IDENTITY
    assert len(s.calls) == 2


@pytest.mark.parametrize("lifetime", [-1, 0, 1, 120, 1500, 1619, True, False, 1799.0, "1799", None])
def test_short_expired_or_invalid_token_stops_without_refresh(lifetime):
    s = Session(
        [
            Response(text=run.IDENTITY),
            Response(
                {
                    "token_type": "Bearer",
                    "expires_in": lifetime,
                    "access_token": "SYNTHETIC_SECRET_MARKER",
                }
            ),
        ]
    )
    with pytest.raises(run.Stop, match="ATTACHED_TOKEN_UNVERIFIED") as error:
        run.attached_access(s)
    assert len(s.calls) == 2
    assert "SYNTHETIC_SECRET_MARKER" not in str(error.value)


@pytest.mark.parametrize(
    "change",
    [
        {"expires_in": "missing"},
        {"token_type": "bearer"},
        {"token_type": None},
        {"access_token": ""},
        {"access_token": "x" * 8193},
        {"access_token": True},
    ],
)
def test_other_token_shape_guards_remain_strict(change):
    value = {"token_type": "Bearer", "expires_in": 1799, "access_token": "safe"}
    value.update(change)
    if value["expires_in"] == "missing":
        del value["expires_in"]
    s = Session([Response(text=run.IDENTITY), Response(value)])
    with pytest.raises(run.Stop, match="ATTACHED_TOKEN_UNVERIFIED"):
        run.attached_access(s)
    assert len(s.calls) == 2


def test_real_transport_boundary_fixed_origin_no_retries_no_redirects():
    s = Session([Response({"totalTokens": 3})])
    t = run.VertexHTTP(run.Access(run.IDENTITY, "synthetic-token"), session=s)
    assert t.call("countTokens", {}) == {"totalTokens": 3}
    url, options = s.calls[0]
    assert url == v.ENDPOINT + ":countTokens" and s.trust_env is False
    assert options["timeout"] == (5, 30) and options["allow_redirects"] is False
    assert s.adapters[0][1].max_retries.total == 0
    with pytest.raises(run.Stop, match="METHOD_FORBIDDEN"):
        t.call("arbitrary", {})
    assert len(s.calls) == 1


@pytest.mark.parametrize(
    "status,reason",
    [
        (401, "AUTH_REJECTED"),
        (403, "PERMISSION_DENIED"),
        (429, "QUOTA_REJECTED"),
        (302, "REDIRECT_REJECTED"),
    ],
)
def test_http_errors_are_value_free_and_not_retried(status, reason):
    s = Session([Response(text="SYNTHETIC_SECRET_MARKER", status=status)])
    t = run.VertexHTTP(run.Access(run.IDENTITY, "synthetic-token"), session=s)
    with pytest.raises(run.Stop, match=reason) as error:
        t.call("generateContent", {})
    assert "SYNTHETIC_SECRET_MARKER" not in str(error.value) and len(s.calls) == 1


def test_live_transport_cannot_use_ephemeral_file_history(tmp_path):
    case, reply = prepared()
    s = Session([])
    r = execute(
        case,
        run.VertexHTTP(run.Access(run.IDENTITY, "synthetic"), session=s),
        run.FileLedger(tmp_path),
    )
    assert r["reason"] == "LIVE_DURABLE_LEDGER_REQUIRED" and not s.calls


def test_gcs_create_uses_original_operation_prefix_and_generation_precondition():
    name = "operation.json"
    prefix = run.PREFIX + OP + "/ledger/"
    value = {"synthetic": True}
    raw = v.canonical(value)
    s = Session(
        [
            Response(
                {
                    "bucket": run.ARCHIVE_BUCKET,
                    "name": prefix + name,
                    "generation": "123",
                    "size": str(len(raw)),
                }
            )
        ]
    )
    ledger = run.GCSLedger(OP, run.Access(run.IDENTITY, "synthetic"), session=s)
    ledger.create(name, value)
    assert s.calls[0][1]["params"] == {
        "uploadType": "media",
        "name": prefix + name,
        "ifGenerationMatch": "0",
    }
    assert s.adapters[0][1].max_retries.total == 0
    s = Session([Response(status=412)])
    ledger = run.GCSLedger(OP, run.Access(run.IDENTITY, "synthetic"), session=s)
    with pytest.raises(run.Stop, match="LEDGER_ALREADY_SPENT_OR_UNCONFIRMED"):
        ledger.create(name, value)
    assert len(s.calls) == 1


def cli():
    path = Path(__file__).resolve().parents[1] / "scripts/prepare_amc_vertex_benchmark.py"
    spec = importlib.util.spec_from_file_location("prepare_vertex_cli_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.skipif(version("pypdf") != "6.21.4", reason="retained PDF bundle requires old pinned worker image")
def test_actual_offline_cli_real_pdf_zero_network_no_operation_spent(tmp_path, monkeypatch, capsys):
    raw = pdf(1)
    source = tmp_path / "synthetic.pdf"
    source.write_bytes(raw)
    case, _ = prepared()
    req = case["request_spec"]
    req.update(source_sha256=hashlib.sha256(raw).hexdigest(), pages=[1], detail_page=1)
    manifest = {
        "format": "amc-reader-benchmark-v1",
        "cases": [
            {
                "id": "blank-negative",
                "edition_role": "synthetic blank negative",
                "pdf": str(source),
                "request": req,
                "expected": dict.fromkeys(reader.FIELDS),
                "expected_identity": {"status": "held", "reason": "PINNED_CATALOGUE_BYTES_MISSING"},
            }
        ],
    }
    mp = tmp_path / "manifest.json"
    mp.write_bytes(v.canonical(manifest))

    def forbidden(*args, **kwargs):
        raise AssertionError("network/credential initialization forbidden")

    monkeypatch.setattr(run.requests, "Session", forbidden)
    out = tmp_path / "prepared"
    args = [
        "--manifest",
        str(mp),
        "--output-dir",
        str(out),
        "--operation-id",
        OP,
        "--runtime-identity",
        run.IDENTITY,
    ]
    module = cli()
    assert module.main(args) == 0
    receipt = json.loads((out / "PREPARATION_RECEIPT.json").read_text())
    assert (
        receipt["vertex_calls"]
        == receipt["count_calls"]
        == receipt["metadata_calls"]
        == receipt["remote_writes"]
        == 0
    )
    assert receipt["spent_operation_identity"] is False and not list(
        tmp_path.rglob("operation.json")
    )
    request = json.loads((out / "blank-negative.private.json").read_text())["vertex_request"]
    assert set(request) == {"systemInstruction", "contents", "generationConfig"}
    assert "catalogue_sha256" not in v.canonical(request).decode()
    assert request["generationConfig"]["maxOutputTokens"] == 8192
    assert module.main(args) == 1  # create-only preparation output
    assert "synthetic.pdf" not in capsys.readouterr().out


def test_actual_cli_invalid_input_safe_failure_before_output(tmp_path, capsys):
    mp = tmp_path / "bad.json"
    mp.write_text('{"format":"SYNTHETIC_SECRET_MARKER"}')
    out = tmp_path / "absent"
    assert (
        cli().main(
            [
                "--manifest",
                str(mp),
                "--output-dir",
                str(out),
                "--operation-id",
                OP,
                "--runtime-identity",
                run.IDENTITY,
            ]
        )
        == 1
    )
    assert not out.exists() and "SYNTHETIC_SECRET_MARKER" not in capsys.readouterr().out
