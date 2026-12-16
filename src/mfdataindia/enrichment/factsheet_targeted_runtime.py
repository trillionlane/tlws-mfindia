"""Local targeted profile seam; no worker, approval acquisition or provider activation.

The caller's approved_plan_sha256 must come from an independently reviewed,
immutable operator binding, never from the supplied plan itself. These mechanics
cannot establish human authority. Historical operations remain separate.
"""

import hashlib
from pathlib import Path
import re

from mfdataindia.enrichment import factsheet_targeted as targeted, factsheet_vertex as v
from mfdataindia.review.policy import fingerprint

PROFILE = targeted.FORMAT
JOB = "tlws-mf-amc-reader-targeted-dev-b"
OPERATION = "op-amcreader-targeted-20261216b"
MODEL = targeted.MODEL
ENDPOINT = v.ENDPOINT
MAX_RPC = 20
MAX_CONTEXT = MAX_COUNT_ESTIMATE = targeted.MAX_COUNT_ESTIMATE
MAX_OUTPUT = targeted.MAX_OUTPUT
MAX_CREATES = 43
IDENTITY = "tlws-mf-amc-reader-bench-dev@trillionlane-dev.iam.gserviceaccount.com"
# Exact source-native roster, not canonical variants or an extensible caller list.
ROSTER = (
    ("c2d918705fd5f2ba4650e8614ef4edbb02e4fc7aebec059ce30e1b32a8445fb1", "SBI FLEXICAP FUND", 18),
    (
        "45dad00b0b0d3a2ba8c9ec132a049a45025af78488a06eabab1c4550b9308dae",
        "Aditya Birla Sun Life Flexi Cap Fund",
        17,
    ),
    (
        "c1f14936988b207ed4a44911552a8b0fb49b281d521dca7f7a177ad825e2c32e",
        "Parag Parikh Flexi Cap Fund",
        2,
    ),
    (
        "0904ffb21ebc305f29f1a34079df3201aa59b7c9951b037a9bbab9c4f7450d04",
        "Union Active Momentum Fund",
        29,
    ),
    (
        "0d2e47387d58e11d91090594c5729ba39764465da36e4a606b35ab0166fe5fd5",
        "Helios Flexi Cap Fund",
        3,
    ),
)
CASE_KEYS = {
    "id",
    "question_id",
    "profile",
    "source_sha256",
    "question_raw",
    "question_sha256",
    "extraction_raw",
    "extraction_sha256",
    "vertex_request_raw",
    "vertex_request_sha256",
    "vertex_count_request_raw",
    "vertex_count_request_sha256",
}


def require(condition):
    if not condition:
        raise ValueError("TARGETED_PREPARED_BINDING_DIFFERS")


def raw_field(case, key):
    value = case[key]
    require(isinstance(value, str))
    raw = value.encode("utf-8")
    bound = 4096 if key == "question_raw" else v.MAX_REQUEST
    require(0 < len(raw) <= bound)
    hash_key = key.removesuffix("_raw") + "_sha256"
    require(hashlib.sha256(raw).hexdigest() == case[hash_key])
    return raw


def verify_prepared(case):
    require(isinstance(case, dict) and set(case) == CASE_KEYS)
    require(case["profile"] == PROFILE)
    question = raw_field(case, "question_raw")
    extraction = raw_field(case, "extraction_raw")
    prepared = targeted.prepare_question(
        question, extraction, reviewed_question_sha256=case["question_sha256"]
    )
    require(
        case["id"] == "q-" + prepared.question_id.removeprefix("q_")
        and case["question_id"] == prepared.question_id
        and case["source_sha256"] == prepared.question.source_sha256
    )
    generation = raw_field(case, "vertex_request_raw")
    count = raw_field(case, "vertex_count_request_raw")
    # Regenerate only for validation. Dispatch must use the stored raw bytes,
    # never these temporary expected bodies or a body built after reservation.
    require(generation == prepared.request)
    parsed = v.decode(count)
    require(
        isinstance(parsed, dict)
        and set(parsed) == {"model", "contents", "systemInstruction", "generationConfig"}
    )
    require(parsed["model"] == v.RESOURCE and v.canonical(parsed) == count)
    require({k: val for k, val in parsed.items() if k != "model"} == v.decode(generation))
    return prepared


def prepare_case(
    question_raw, extraction_raw, *, reviewed_question_sha256, generation_raw, count_raw
):
    require(
        all(type(b) is bytes for b in (question_raw, extraction_raw, generation_raw, count_raw))
    )
    require(hashlib.sha256(question_raw).hexdigest() == reviewed_question_sha256)
    prepared = targeted.prepare_question(
        question_raw, extraction_raw, reviewed_question_sha256=reviewed_question_sha256
    )
    case = {
        "id": "q-" + prepared.question_id.removeprefix("q_"),
        "question_id": prepared.question_id,
        "profile": PROFILE,
        "source_sha256": prepared.question.source_sha256,
    }
    for key, raw in (
        ("question", question_raw),
        ("extraction", extraction_raw),
        ("vertex_request", generation_raw),
        ("vertex_count_request", count_raw),
    ):
        case[key + "_raw"] = raw.decode("utf-8")
        case[key + "_sha256"] = hashlib.sha256(raw).hexdigest()
    verify_prepared(case)
    return case


def prepare_plan(operation_id, cases, *, runtime_identity):
    require(
        isinstance(operation_id, str)
        and re.fullmatch(r"op-amcreader-targeted-[0-9]{8}[a-z]", operation_id)
    )
    require(runtime_identity == IDENTITY and isinstance(cases, list) and len(cases) == 10)
    prepared = [verify_prepared(case) for case in cases]
    expected = [
        (s, h, p, field) for s, h, p in ROSTER for field in ("closing_aum", "primary_benchmark")
    ]
    require(
        [
            (
                c.question.source_sha256,
                c.question.source_heading,
                c.question.physical_page,
                c.question.requested_field,
            )
            for c in prepared
        ]
        == expected
    )
    require(len({case["id"] for case in cases}) == 10)
    require(operation_id == OPERATION)
    plan = {
        "format": "amc-targeted-source-plan-v1",
        "profile": PROFILE,
        "operation_id": operation_id,
        "runtime_identity": runtime_identity,
        "model": MODEL,
        "endpoint": ENDPOINT,
        "cases": [
            {
                "id": c["id"],
                "question_id": c["question_id"],
                "case_sha256": fingerprint(c),
                "count_request_sha256": c["vertex_count_request_sha256"],
                "generate_request_sha256": c["vertex_request_sha256"],
            }
            for c in cases
        ],
        "maximum_vertex_rpcs": MAX_RPC,
        "maximum_generations": 10,
        "maximum_ledger_creates_including_stop": MAX_CREATES,
        "batch_deadline_seconds": 1500,
        "parallelism": 1,
        "retries": 0,
        "maximum_count_estimate": MAX_COUNT_ESTIMATE,
        "maximum_output_including_thinking_tokens": MAX_OUTPUT,
        "source_code_sha256": {
            name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
            for name in (
                "factsheet_targeted_runtime.py",
                "factsheet_targeted.py",
                "factsheet_vertex.py",
                "factsheet_vertex_run.py",
                "factsheet_vertex_dev.py",
                "monthly_pdf.py",
                "_monthly_pdf_worker.py",
                "pdf_security_v3.py",
            )
        },
        "paid_execution_authorized": False,
        "publication_allowed": False,
    }
    plan["plan_sha256"] = fingerprint(plan)
    return plan


def validate_start(plan):
    # No live worker/window is enrolled by this source-only library seam.
    require(plan["profile"] == PROFILE and plan["paid_execution_authorized"] is False)


def compare_reply(case, raw):
    return targeted.compare_reply(verify_prepared(case), raw)


def valid_execution(execution):
    return (
        isinstance(execution, str)
        and v.re.fullmatch(v.re.escape(JOB) + r"-[a-z0-9]{5}", execution) is not None
    )


def execute(
    plan, cases, *, approved_plan_sha256, transport, ledger, monotonic=None, execution=None
):
    """Explicit library seam for future reviewed wiring; never a CLI/worker."""
    from copy import deepcopy
    from mfdataindia.enrichment import factsheet_vertex_run as runner

    require(plan.get("operation_id") == OPERATION)
    plan, cases = deepcopy(plan), deepcopy(cases)
    kwargs = {} if monotonic is None else {"monotonic": monotonic}
    result = runner.execute_reviewed(
        plan,
        cases,
        approved_plan_sha256=approved_plan_sha256,
        transport=transport,
        ledger=ledger,
        profile=PROFILE,
        execution=execution,
        **kwargs,
    )
    result["comparison_persisted"] = False
    if result["state"] != "COMPLETED_CANDIDATES_ONLY":
        return result
    # The 43rd and final allowed write. No extra stop write if its outcome is
    # uncertain. completed.json covers engine work, not comparison persistence.
    try:
        ledger.create(
            "comparison.json",
            {
                "format": "amc-targeted-comparison-v1",
                "plan_sha256": approved_plan_sha256,
                **({"execution": execution} if execution is not None else {}),
                "question_ids": [case["question_id"] for case in cases],
                "statuses": [item["status"] for item in result["results"]],
                "facts_accepted": False,
                "publication_allowed": False,
            },
        )
        result["comparison_persisted"] = True
    except BaseException:
        result.update(
            state="COMPARISON_PERSISTENCE_UNCONFIRMED",
            disposition="INSPECT_ONLY",
            reason="COMPARISON_PERSISTENCE_UNCONFIRMED",
            diagnostic_persistence_failed=True,
            journal_write_uncertain=True,
        )
    return result
