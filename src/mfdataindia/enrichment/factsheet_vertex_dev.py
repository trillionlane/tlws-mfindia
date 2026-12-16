"""One DEV comparison worker. Preflight is local-only; execution needs exact review.

No scheduler, HTTP service, database, publication or implicit provider activation.
Model requests and successor/runtime bindings require separate exact review.
"""

from __future__ import annotations

import argparse
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import re
import signal
import sys
import threading
from urllib.parse import quote

from mfdataindia.enrichment import factsheet_vertex as v, factsheet_vertex_run as runner

PLAN_SHA = "43f3131d01ffa6f7528b36bb32bb08b358886fdf17c3edece550730fff5a9a11"
OPERATION = "op-amcreader-s2-20261206c"
JOB = "tlws-mf-amc-reader-s2-dev-c"
IMAGE_REPOSITORY = "asia-south1-docker.pkg.dev/trillionlane-dev/tlws-mf-data-dev/mfdataindia"
MAX_PROCESS = runner.MAX_PROCESS_SECONDS
MAX_START_WINDOW = 3600
MAX_FILE = 8 * 1024 * 1024
MAX_TOTAL = 32 * 1024 * 1024
SHA = r"[0-9a-f]{64}"
KEYS = {
    "format",
    "operation_id",
    "plan_sha256",
    "source_commit",
    "image",
    "wrapper_sha256",
    "runtime_identity",
    "job",
    "region",
    "task_count",
    "parallelism",
    "max_retries",
    "process_timeout_seconds",
    "job_timeout_seconds",
    "start_window_start",
    "start_window_end",
    "model_budget_usd",
    "inputs",
}
PUBLIC_KEYS = {
    "operation_id",
    "state",
    "stage",
    "case_id",
    "effect",
    "disposition",
    "reason",
    "rpc_submissions",
    "paid_submissions",
    "known_response_count",
    "unknown_submission_possible",
    "diagnostic_persistence_failed",
    "provider_diagnostic",
    "source_commit",
    "image",
    "execution",
    "runtime_sha256",
}
CAUSES = {
    "RUNTIME_SHAPE_INVALID",
    "RUNTIME_BINDING_INVALID",
    "RUNTIME_IMAGE_INVALID",
    "RUNTIME_WINDOW_INVALID",
    "RUNTIME_START_NOT_ADMITTED",
    "RUNTIME_INPUTS_INVALID",
    "RUNTIME_APPROVAL_MISMATCH",
    "RUNTIME_ENVIRONMENT_INVALID",
    "RUNTIME_PLATFORM_INVALID",
    "RUNTIME_DEPENDENCY_INVALID",
    "INPUT_READ_UNCONFIRMED",
    "INPUT_BINDING_INVALID",
    "INPUT_PLAN_INVALID",
    "PROCESS_TIMER_UNAVAILABLE",
    "PROCESS_DEADLINE",
    "STORAGE_BUDGET_EXHAUSTED",
    "COMPARISON_PERSISTENCE_UNCONFIRMED",
}


def require(condition, reason):
    if not condition:
        raise runner.Stop(reason)


def now():
    return datetime.now(timezone.utc)


def parse_time(value):
    require(
        isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", value),
        "RUNTIME_WINDOW_INVALID",
    )
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise runner.Stop("RUNTIME_WINDOW_INVALID") from None


def validate_runtime(runtime, *, complete):
    require(isinstance(runtime, dict) and set(runtime) == KEYS, "RUNTIME_SHAPE_INVALID")
    require(
        runtime["format"] == "amc-vertex-dev-runtime-v2"
        and runtime["operation_id"] == OPERATION
        and runtime["plan_sha256"] == PLAN_SHA
        and runtime["runtime_identity"] == runner.IDENTITY
        and runtime["job"] == JOB
        and runtime["region"] == "asia-south1"
        and runtime["task_count"] == 1
        and runtime["parallelism"] == 1
        and runtime["max_retries"] == 0
        and runtime["process_timeout_seconds"] == runtime["job_timeout_seconds"] == MAX_PROCESS
        and runtime["model_budget_usd"] == "43",
        "RUNTIME_BINDING_INVALID",
    )
    require(
        isinstance(runtime["source_commit"], str)
        and re.fullmatch(r"[0-9a-f]{40}", runtime["source_commit"])
        and runtime["wrapper_sha256"] == hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
        "RUNTIME_BINDING_INVALID",
    )
    require(
        all(
            type(runtime[k]) is int
            for k in (
                "task_count",
                "parallelism",
                "max_retries",
                "process_timeout_seconds",
                "job_timeout_seconds",
            )
        ),
        "RUNTIME_BINDING_INVALID",
    )
    pending = []
    if runtime["image"] is None:
        pending.append("RELEASED_IMAGE_DIGEST")
    else:
        require(
            isinstance(runtime["image"], str)
            and re.fullmatch(re.escape(IMAGE_REPOSITORY) + "@sha256:" + SHA, runtime["image"]),
            "RUNTIME_IMAGE_INVALID",
        )
    if runtime["start_window_start"] is None and runtime["start_window_end"] is None:
        pending.append("ABSOLUTE_UTC_START_WINDOW")
    else:
        start = parse_time(runtime["start_window_start"])
        end = parse_time(runtime["start_window_end"])
        require(120 < (end - start).total_seconds() <= MAX_START_WINDOW, "RUNTIME_WINDOW_INVALID")
    rows = runtime["inputs"]
    require(isinstance(rows, list) and len(rows) == 10, "RUNTIME_INPUTS_INVALID")
    names = set()
    for row in rows:
        require(
            isinstance(row, dict) and set(row) == {"filename", "generation", "bytes", "sha256"},
            "RUNTIME_INPUTS_INVALID",
        )
        require(
            isinstance(row["filename"], str)
            and re.fullmatch(r"(?:CALL_PLAN|[a-z][a-z0-9-]{0,80})\.private\.json", row["filename"])
            and row["filename"] not in names
            and type(row["bytes"]) is int
            and 0 < row["bytes"] <= MAX_FILE
            and isinstance(row["sha256"], str)
            and re.fullmatch(SHA, row["sha256"]),
            "RUNTIME_INPUTS_INVALID",
        )
        names.add(row["filename"])
        if row["generation"] is None:
            pending.append("INPUT_GENERATION:" + row["filename"])
        else:
            require(
                isinstance(row["generation"], str)
                and re.fullmatch(r"[1-9][0-9]*", row["generation"]),
                "RUNTIME_INPUTS_INVALID",
            )
    require(
        "CALL_PLAN.private.json" in names and sum(row["bytes"] for row in rows) <= MAX_TOTAL,
        "RUNTIME_INPUTS_INVALID",
    )
    require(not complete or not pending, "RUNTIME_BINDING_INVALID")
    return pending


def validate_inputs(runtime, content):
    require(set(content) == {r["filename"] for r in runtime["inputs"]}, "INPUT_BINDING_INVALID")
    docs = {}
    for row in runtime["inputs"]:
        raw = content[row["filename"]]
        require(
            isinstance(raw, bytes)
            and len(raw) == row["bytes"]
            and hashlib.sha256(raw).hexdigest() == row["sha256"],
            "INPUT_BINDING_INVALID",
        )
        docs[row["filename"]] = v.decode(raw)
    plan = docs["CALL_PLAN.private.json"]
    cases = [docs[c["id"] + ".private.json"] for c in plan["cases"]]
    require(
        len(cases) == 9 and len(docs) == len(cases) + 1 and plan["plan_sha256"] == PLAN_SHA,
        "INPUT_PLAN_INVALID",
    )
    require(
        v.prepare_plan(OPERATION, cases, runtime_identity=runner.IDENTITY) == plan,
        "INPUT_PLAN_INVALID",
    )
    return plan, cases


def validate_environment(runtime, environment):
    require(
        environment.get("CLOUD_RUN_JOB") == JOB
        and re.fullmatch(
            re.escape(JOB) + r"-[a-z0-9]{5}", environment.get("CLOUD_RUN_EXECUTION", "")
        )
        and environment.get("CLOUD_RUN_TASK_INDEX") == "0"
        and environment.get("CLOUD_RUN_TASK_ATTEMPT") == "0"
        and environment.get("CLOUD_RUN_TASK_COUNT") == "1"
        and environment.get("DEPLOYMENT_GIT_SHA") == runtime["source_commit"]
        and environment.get("MFDATA_VERTEX_IMAGE") == runtime["image"],
        "RUNTIME_ENVIRONMENT_INVALID",
    )
    require(
        not any(
            re.search(r"DSN|PASSWORD|TOKEN|SECRET|CREDENTIAL", k, re.I) or k.startswith("CLOUDSDK_")
            for k in environment
        ),
        "RUNTIME_ENVIRONMENT_INVALID",
    )
    require(
        sys.platform.startswith("linux") and sys.version_info[:2] == (3, 12),
        "RUNTIME_PLATFORM_INVALID",
    )
    require(
        all(
            importlib.metadata.version(k) == val
            for k, val in {
                "pypdf": "6.21.4",
                "pydantic": "2.13.5",
                "requests": "2.34.2",
            }.items()
        ),
        "RUNTIME_DEPENDENCY_INVALID",
    )


def public(context, **extra):
    return {
        **{k: val for k, val in context.items() if k in PUBLIC_KEYS},
        **extra,
        "publication": "NOT_ATTEMPTED",
        "facts_accepted": False,
        "actual_cost_established": False,
    }


@contextmanager
def process_wall(seconds, context):
    """Hard exit, not a catchable library exception; no I/O cleanup or replay."""
    require(
        threading.current_thread() is threading.main_thread()
        and signal.getitimer(signal.ITIMER_REAL) == (0.0, 0.0),
        "PROCESS_TIMER_UNAVAILABLE",
    )
    previous = signal.getsignal(signal.SIGALRM)

    def spent(*_):
        result = public(
            context,
            state="PROCESS_DEADLINE_STOPPED",
            reason="PROCESS_DEADLINE",
            disposition="INSPECT_ORIGINAL_HISTORY_ONLY",
        )
        try:
            os.write(2, v.canonical(result) + b"\n")
        except BaseException:
            pass
        os._exit(124)  # Deliberately cannot be caught by the comparison engine.

    signal.signal(signal.SIGALRM, spent)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        yield
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


class ObservedVertex(runner.VertexHTTP):
    def __init__(self, access, context, cases):
        super().__init__(access)
        self.context, self.cases = context, cases

    def call(self, method, body):
        c = self.context
        c.update(
            stage=method,
            case_id=self.cases[c["rpc_submissions"] // 2]["id"],
            effect="SUBMISSION_POSSIBLE",
            unknown_submission_possible=True,
        )
        c["rpc_submissions"] += 1
        c["paid_submissions"] += int(method == "generateContent")
        response = super().call(method, body)
        c.update(effect="RESPONSE_RECEIVED", unknown_submission_possible=False)
        c["known_response_count"] += int(method == "generateContent")
        return response


class Storage:
    """One fixed archive prefix, exact input generations; no list/delete/retry."""

    def __init__(self, access, *, profile="legacy", operation_id=None):
        self.access = access
        self.profile = profile
        prefix = runner.ledger_prefix(profile, OPERATION if operation_id is None else operation_id)
        self.session = runner.requests.Session()
        self.session.trust_env = False
        self.session.mount("https://", runner.requests.adapters.HTTPAdapter(max_retries=0))
        self.prefix = prefix
        self.creates = 0

    def binding(self, generation, size, pin):
        """Fixed B metadata and media once; never list/current-name/fallback."""
        require(
            self.profile == "amc-targeted-source-question-v1"
            and self.prefix == "amc-reader-vertex/targeted-v1/op-amcreader-targeted-20261216b/",
            "BINDING_TARGET_INVALID",
        )
        require(
            isinstance(generation, str)
            and re.fullmatch(r"[1-9][0-9]*", generation)
            and type(size) is int
            and 0 < size <= 32768
            and isinstance(pin, str)
            and re.fullmatch(r"[0-9a-f]{64}", pin),
            "BINDING_PIN_INVALID",
        )
        require(self.access.email == runner.IDENTITY, "BINDING_IDENTITY_INVALID")
        require(not getattr(self, "binding_started", False), "BINDING_ATTEMPT_SPENT")
        self.binding_started = True
        name = self.prefix + "binding/runtime.json"
        url = (
            "https://storage.googleapis.com/storage/v1/b/"
            + runner.ARCHIVE_BUCKET
            + "/o/"
            + quote(name, safe="")
        )
        context = getattr(self, "binding_context", {})
        context["stage"] = "bootstrap_metadata"
        with self.session.get(
            url,
            params={"generation": generation},
            headers={"Authorization": "Bearer " + self.access.token},
            timeout=(5, 15),
            allow_redirects=False,
            stream=True,
        ) as response:
            context["http_class"] = (
                str(response.status_code // 100) + "xx"
                if type(response.status_code) is int and 100 <= response.status_code <= 599
                else "UNKNOWN"
            )
            require(response.status_code == 200, "BINDING_METADATA_UNCONFIRMED")
            raw = response.raw.read(16385, decode_content=True)
            require(len(raw) <= 16384, "BINDING_METADATA_BOUND")
            from mfdataindia.enrichment.local_factsheets import _json

            meta = _json(raw)
            context["metadata_fields"] = {
                key: key in meta
                for key in ("bucket", "name", "generation", "size", "temporaryHold")
            }
            require(
                meta.get("bucket") == runner.ARCHIVE_BUCKET
                and meta.get("name") == name
                and meta.get("generation") == generation
                and meta.get("size") == str(size)
                and meta.get("temporaryHold") is True,
                "BINDING_METADATA_INVALID",
            )
        context["stage"] = "bootstrap_media"
        with self.session.get(
            url,
            params={"alt": "media", "generation": generation},
            headers={"Authorization": "Bearer " + self.access.token},
            timeout=(5, 15),
            allow_redirects=False,
            stream=True,
        ) as response:
            context["http_class"] = (
                str(response.status_code // 100) + "xx"
                if type(response.status_code) is int and 100 <= response.status_code <= 599
                else "UNKNOWN"
            )
            require(response.status_code == 200, "BINDING_MEDIA_UNCONFIRMED")
            raw = response.raw.read(size + 1, decode_content=True)
            require(
                len(raw) == size and hashlib.sha256(raw).hexdigest() == pin, "BINDING_BYTES_INVALID"
            )
        return raw

    def inputs(self, runtime):
        content = {}
        for row in runtime["inputs"]:
            name = self.prefix + "inputs/" + row["filename"]
            url = (
                "https://storage.googleapis.com/storage/v1/b/"
                + runner.ARCHIVE_BUCKET
                + "/o/"
                + quote(name, safe="")
            )
            with self.session.get(
                url,
                params={"alt": "media", "generation": row["generation"]},
                headers={"Authorization": "Bearer " + self.access.token},
                timeout=(5, 15),
                allow_redirects=False,
                stream=True,
            ) as response:
                require(response.status_code == 200, "INPUT_READ_UNCONFIRMED")
                raw = response.raw.read(row["bytes"] + 1, decode_content=True)
                require(
                    len(raw) == row["bytes"] and hashlib.sha256(raw).hexdigest() == row["sha256"],
                    "INPUT_BINDING_INVALID",
                )
                content[row["filename"]] = raw
        return content

    def mount(self, *args):
        return self.session.mount(*args)

    def post(self, url, **kwargs):
        require(self.creates < runner.ledger_limit(self.profile), "STORAGE_BUDGET_EXHAUSTED")
        require(
            url
            == "https://storage.googleapis.com/upload/storage/v1/b/" + runner.ARCHIVE_BUCKET + "/o"
            and kwargs.get("params", {}).get("ifGenerationMatch") == "0"
            and kwargs["params"]["name"].startswith(self.prefix + "ledger/"),
            "RUNTIME_BINDING_INVALID",
        )
        self.creates += 1  # Includes uncertain requests, never reset/retry.
        return self.session.post(url, **kwargs)


def compact_comparison(result):
    return {
        "format": "amc-vertex-dev-comparison-summary-v1",
        "operation_id": OPERATION,
        "plan_sha256": PLAN_SHA,
        "publication": "NOT_ATTEMPTED",
        "facts_accepted": False,
        "cases": [
            {
                "source_sha256": c["source_sha256"],
                "identity": c["identity"],
                "fields": [
                    {
                        k: f[k]
                        for k in (
                            "field",
                            "state",
                            "reason",
                            "reference_score",
                            "reference_recovery_pending_review",
                        )
                    }
                    for f in c["fields"]
                ],
            }
            for c in result["results"]
        ],
    }


def execute(runtime, environment, context, *, clock=now):
    validate_runtime(runtime, complete=True)
    validate_environment(runtime, environment)
    context.update(
        source_commit=runtime["source_commit"],
        image=runtime["image"],
        execution=environment["CLOUD_RUN_EXECUTION"],
    )
    stamp = clock()
    require(
        parse_time(runtime["start_window_start"])
        <= stamp
        < parse_time(runtime["start_window_end"]),
        "RUNTIME_START_NOT_ADMITTED",
    )
    # V2 admits one process start, not a completion deadline. Even a start just
    # before the exclusive end gets only this fixed horizon, before auth begins.
    with process_wall(MAX_PROCESS, context):
        context.update(stage="attached_identity")
        access = runner.attached_access()  # Never reached by preflight.
        storage = Storage(access)
        context.update(stage="input_readback")
        plan, cases = validate_inputs(runtime, storage.inputs(runtime))
        context.update(stage="reservation", effect="UNKNOWN_PRIOR_OPERATION")
        ledger = runner.GCSLedger(OPERATION, access, session=storage)
        result = runner.execute_reviewed(
            plan,
            cases,
            approved_plan_sha256=PLAN_SHA,
            transport=ObservedVertex(access, context, cases),
            ledger=ledger,
        )
        context.update({k: val for k, val in result.items() if k in PUBLIC_KEYS})
        if result["state"] != "COMPLETED_CANDIDATES_ONLY":
            return public(context), 1
        context.update(stage="comparison_persistence")
        comparison = compact_comparison(result)
        comparison["runtime"] = {
            k: context[k] for k in ("runtime_sha256", "source_commit", "image", "execution")
        }
        ledger.create("comparison.json", comparison)  # 39th create on success.
        counts = dict(Counter(f["reference_score"] for c in result["results"] for f in c["fields"]))
        context.update(stage="complete")
        return public(
            context,
            field_reference_scores=counts,
            source_commit=runtime["source_commit"],
            image=runtime["image"],
            plan_sha256=PLAN_SHA,
        ), 0


def main(argv=None, *, environment=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("preflight", "execute"))
    parser.add_argument(
        "--runtime",
        type=Path,
        help="Otherwise use MFDATA_VERTEX_RUNTIME_JSON from the captured environment.",
    )
    parser.add_argument("--local-plan-dir", type=Path)
    parser.add_argument("--approved-runtime-sha256")
    args = parser.parse_args(argv)
    environment = dict(os.environ) if environment is None else dict(environment)
    context = {
        "operation_id": OPERATION,
        "stage": "runtime_validation",
        "state": "LOCAL_VALIDATION_FAILED_NO_DISPATCH_THIS_INVOCATION",
        "effect": "NO_VERTEX_SUBMISSION_THIS_INVOCATION",
        "disposition": "STOP",
        "rpc_submissions": 0,
        "paid_submissions": 0,
        "known_response_count": 0,
        "unknown_submission_possible": False,
    }
    try:
        if args.runtime is not None:
            with args.runtime.open("rb") as stream:
                raw = stream.read(64 * 1024 + 1)
        else:
            raw = environment.get("MFDATA_VERTEX_RUNTIME_JSON", "").encode()
        require(len(raw) <= 64 * 1024, "RUNTIME_SHAPE_INVALID")
        runtime = v.decode(raw)
        if args.mode == "preflight":
            require(args.local_plan_dir is not None, "INPUT_PLAN_INVALID")
            pending = validate_runtime(runtime, complete=False)
            content = {}
            for row in runtime["inputs"]:
                with (args.local_plan_dir / row["filename"]).open("rb") as stream:
                    content[row["filename"]] = stream.read(row["bytes"] + 1)
            validate_inputs(runtime, content)
            outcome, code = (
                public(
                    context,
                    state="LOCAL_PREFLIGHT_VALID_REMOTE_UNVERIFIED",
                    pending_runtime_bindings=pending,
                    paid_execution_authorized=False,
                    remote_writes=0,
                ),
                0,
            )
        else:
            require(
                hashlib.sha256(raw).hexdigest() == args.approved_runtime_sha256,
                "RUNTIME_APPROVAL_MISMATCH",
            )
            context["runtime_sha256"] = hashlib.sha256(raw).hexdigest()
            outcome, code = execute(runtime, environment, context)
    except BaseException as error:
        reason = (
            str(error)
            if isinstance(error, runner.Stop) and str(error) in CAUSES | runner.REASONS
            else "RUNTIME_FAILURE_VALUE_REDACTED"
        )
        outcome = public(
            context,
            reason=reason,
            state="EXECUTION_STOPPED_INSPECT_ONLY"
            if context["stage"] not in {"runtime_validation"}
            else context["state"],
            disposition="INSPECT_ORIGINAL_HISTORY_ONLY"
            if context["stage"] != "runtime_validation"
            else "CORRECT_LOCAL_CONFIGURATION",
        )
        code = 1
    try:
        print(json.dumps(outcome, separators=(",", ":")))
    except BaseException:
        return 1
    return code


if __name__ == "__main__":
    raise SystemExit(main())
