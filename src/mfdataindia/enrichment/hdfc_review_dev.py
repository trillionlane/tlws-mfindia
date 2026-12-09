"""Dedicated, unscheduled HDFC Pro worker; exact review precedes execution.

Reuses the original hard timer, attached identity and at-most-once runner.
No database, source acquisition, deployment or business publication capability.
"""

import argparse
from copy import deepcopy
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import re
import sys

from mfdataindia.enrichment import factsheet_vertex as v, factsheet_vertex_run as runner
from mfdataindia.enrichment import factsheet_vertex_dev as shared
from mfdataindia.enrichment import hdfc_review_vertex as profile
from mfdataindia.review.policy import fingerprint

JOB = "tlws-mf-hdfc-pro-review-dev"
ROOT = "hdfc-review-pro/v1/"
FILES = {"PLAN.private.json", "PREPARED_CASE.private.json"}
KEYS = {
    "format",
    "operation_id",
    "plan_sha256",
    "runtime",
    "wrapper_sha256",
    "job_template_sha256",
    "inputs",
}
ENV_KEYS = {"DEPLOYMENT_GIT_SHA", "MFDATA_HDFC_IMAGE", "MFDATA_HDFC_RUNTIME_JSON"}
CAUSES = {
    "HDFC_RUNTIME_INVALID",
    "HDFC_ENVIRONMENT_INVALID",
    "HDFC_PLATFORM_INVALID",
    "HDFC_JOB_UNVERIFIED",
    "HDFC_INPUTS_INVALID",
    "HDFC_APPROVAL_MISMATCH",
    "HDFC_START_WINDOW_EXPIRED",
    "HDFC_LEDGER_BOUND",
}
require = runner.require


def validate(runtime):
    require(isinstance(runtime, dict) and set(runtime) == KEYS, "HDFC_RUNTIME_INVALID")
    require(
        runtime["format"] == "hdfc-pro-worker-v1"
        and isinstance(runtime["operation_id"], str)
        and re.fullmatch(r"op-hdfc-pro-review-[0-9]{8}[a-z]", runtime["operation_id"])
        and runtime["wrapper_sha256"] == hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
        and all(
            isinstance(runtime[k], str) and re.fullmatch(shared.SHA, runtime[k])
            for k in ("plan_sha256", "job_template_sha256")
        ),
        "HDFC_RUNTIME_INVALID",
    )
    profile.pilot.load(profile.Runtime, runtime["runtime"])
    rows = runtime["inputs"]
    require(isinstance(rows, list) and len(rows) == 2, "HDFC_INPUTS_INVALID")
    require(
        all(
            isinstance(r, dict)
            and set(r) == {"filename", "generation", "bytes", "sha256"}
            and r["filename"] in FILES
            and isinstance(r["generation"], str)
            and re.fullmatch(r"[1-9][0-9]*", r["generation"])
            and type(r["bytes"]) is int
            and 0 < r["bytes"] <= shared.MAX_FILE
            and isinstance(r["sha256"], str)
            and re.fullmatch(shared.SHA, r["sha256"])
            for r in rows
        )
        and {r["filename"] for r in rows} == FILES,
        "HDFC_INPUTS_INVALID",
    )


def validate_inputs(runtime, content):
    require(set(content) == FILES, "HDFC_INPUTS_INVALID")
    for row in runtime["inputs"]:
        raw = content[row["filename"]]
        require(
            isinstance(raw, bytes)
            and len(raw) == row["bytes"]
            and hashlib.sha256(raw).hexdigest() == row["sha256"],
            "HDFC_INPUTS_INVALID",
        )
    plan, case = (
        v.decode(content["PLAN.private.json"]),
        v.decode(content["PREPARED_CASE.private.json"]),
    )
    require(
        case["runtime"] == runtime["runtime"]
        and profile.prepare_plan(runtime["operation_id"], [case], runtime_identity=profile.IDENTITY)
        == plan
        and plan["plan_sha256"] == runtime["plan_sha256"],
        "HDFC_INPUTS_INVALID",
    )
    return plan, case


def validate_environment(runtime, environment):
    require(
        environment.get("CLOUD_RUN_JOB") == JOB
        and re.fullmatch(
            re.escape(JOB) + r"-[a-z0-9]{5}", environment.get("CLOUD_RUN_EXECUTION", "")
        )
        and environment.get("CLOUD_RUN_TASK_INDEX") == "0"
        and environment.get("CLOUD_RUN_TASK_COUNT") == "1"
        and environment.get("CLOUD_RUN_TASK_ATTEMPT") == "0"
        and environment.get("DEPLOYMENT_GIT_SHA") == runtime["runtime"]["source_commit"]
        and environment.get("MFDATA_HDFC_IMAGE") == runtime["runtime"]["image"]
        and not any(
            re.search(r"DSN|PASSWORD|TOKEN|SECRET|CREDENTIAL", k, re.I) or k.startswith("CLOUDSDK_")
            for k in environment
        ),
        "HDFC_ENVIRONMENT_INVALID",
    )
    require(
        sys.platform.startswith("linux")
        and sys.version_info[:2] == (3, 12)
        and all(
            importlib.metadata.version(k) == val
            for k, val in {"pypdf": "6.21.4", "pydantic": "2.13.5", "requests": "2.34.2"}.items()
        ),
        "HDFC_PLATFORM_INVALID",
    )


def job_template(job, runtime, raw):
    """Normalize only the two self-references; pin the rest of the full template.

    Environment and command must carry the actual approved runtime before they
    are normalized. This avoids a circular configuration hash, not a drift gate.
    """
    template = deepcopy(job["template"])
    task = template["template"]
    require(
        template["taskCount"] == template["parallelism"] == 1
        and task.get("maxRetries", 0) == 0
        and task["timeout"] == "1500s"
        and task["serviceAccount"] == profile.IDENTITY
        and len(task["containers"]) == 1,
        "HDFC_JOB_UNVERIFIED",
    )
    container = task["containers"][0]
    environment = container["env"]
    require(
        len(environment) == 3
        and all(set(e) == {"name", "value"} for e in environment)
        and {e["name"] for e in environment} == ENV_KEYS
        and container["image"] == runtime["runtime"]["image"]
        and container["command"] == ["python"]
        and container["args"]
        == [
            "-m",
            "mfdataindia.enrichment.hdfc_review_dev",
            "execute",
            "--approved-runtime-sha256",
            hashlib.sha256(raw).hexdigest(),
        ],
        "HDFC_JOB_UNVERIFIED",
    )
    env = {e["name"]: e["value"] for e in environment}
    require(
        env["MFDATA_HDFC_RUNTIME_JSON"].encode() == raw
        and env["DEPLOYMENT_GIT_SHA"] == runtime["runtime"]["source_commit"]
        and env["MFDATA_HDFC_IMAGE"] == container["image"],
        "HDFC_JOB_UNVERIFIED",
    )
    for entry in environment:
        if entry["name"] == "MFDATA_HDFC_RUNTIME_JSON":
            entry["value"] = "<approved-runtime>"
    container["args"][-1] = "<approved-runtime-sha256>"
    return template


class Storage(shared.Storage):
    def __init__(self, access, operation):
        self.access = access
        self.session = runner.requests.Session()
        self.session.trust_env = False
        self.session.mount("https://", runner.requests.adapters.HTTPAdapter(max_retries=0))
        self.prefix = ROOT + operation + "/"
        self.creates = 0

    def post(self, url, **kwargs):
        require(
            self.creates < 7
            and url
            == "https://storage.googleapis.com/upload/storage/v1/b/" + runner.ARCHIVE_BUCKET + "/o"
            and kwargs.get("params", {}).get("ifGenerationMatch") == "0"
            and kwargs["params"]["name"].startswith(self.prefix + "ledger/"),
            "HDFC_LEDGER_BOUND",
        )
        self.creates += 1  # Ambiguous submission also consumes the budget.
        return self.session.post(url, **kwargs)

    def verify_original(self, case):
        original = case["manifest"]["original"]
        name = "official-monthly-facts/hdfc-flexi-cap/" + original["sha256"] + ".pdf"
        from mfdataindia.enrichment.hdfc_directory_candidate import HDFC_OCTOBER_OWNER_TARGET

        require(
            original["source_url"] == HDFC_OCTOBER_OWNER_TARGET
            and original["archive_uri"] == "gs://" + runner.ARCHIVE_BUCKET + "/" + name
            and 0 < original["byte_length"] <= 8 * 1024 * 1024,
            "HDFC_INPUTS_INVALID",
        )
        with self.session.get(
            "https://storage.googleapis.com/storage/v1/b/"
            + runner.ARCHIVE_BUCKET
            + "/o/"
            + shared.quote(name, safe=""),
            params={"alt": "media", "generation": original["archive_generation"]},
            headers={"Authorization": "Bearer " + self.access.token},
            timeout=(5, 15),
            allow_redirects=False,
            stream=True,
        ) as response:
            require(response.status_code == 200, "HDFC_INPUTS_INVALID")
            content = response.raw.read(original["byte_length"] + 1, decode_content=True)
            require(
                len(content) == original["byte_length"]
                and content.startswith(b"%PDF-")
                and hashlib.sha256(content).hexdigest() == original["sha256"],
                "HDFC_INPUTS_INVALID",
            )

    def verify_job(self, runtime, raw):
        name = "projects/trillionlane-dev/locations/asia-south1/jobs/" + JOB
        with self.session.get(
            "https://run.googleapis.com/v2/" + name,
            headers={"Authorization": "Bearer " + self.access.token},
            timeout=(5, 15),
            allow_redirects=False,
            stream=True,
        ) as response:
            require(response.status_code == 200, "HDFC_JOB_UNVERIFIED")
            body = response.raw.read(131073, decode_content=True)
            require(len(body) <= 131072, "HDFC_JOB_UNVERIFIED")
            job = v.decode(body)
        require(
            job.get("name") == name
            and not job.get("reconciling")
            and fingerprint(job_template(job, runtime, raw)) == runtime["job_template_sha256"],
            "HDFC_JOB_UNVERIFIED",
        )


class ObservedVertex(shared.ObservedVertex):
    def __init__(self, access, context, case):
        runner.VertexHTTP.__init__(self, access, profile=profile.PROFILE)
        self.context, self.cases = context, [case]


def execute(runtime, environment, context, raw):
    validate_environment(runtime, environment)
    profile.validate_start({"runtime": runtime["runtime"]})
    context.update(
        operation_id=runtime["operation_id"],
        source_commit=runtime["runtime"]["source_commit"],
        image=runtime["runtime"]["image"],
        execution=environment["CLOUD_RUN_EXECUTION"],
    )
    with shared.process_wall(1500, context):
        context["stage"] = "attached_identity"
        access = runner.attached_access()
        storage = Storage(access, runtime["operation_id"])
        context["stage"] = "job_readback"
        storage.verify_job(runtime, raw)
        context["stage"] = "input_readback"
        plan, case = validate_inputs(runtime, storage.inputs(runtime))
        context["stage"] = "original_readback"
        storage.verify_original(case)
        context.update(stage="reservation", effect="UNKNOWN_PRIOR_OPERATION")
        result = runner.execute_reviewed(
            plan,
            [case],
            approved_plan_sha256=runtime["plan_sha256"],
            transport=ObservedVertex(access, context, case),
            ledger=runner.GCSLedger(
                runtime["operation_id"], access, session=storage, profile=profile.PROFILE
            ),
            profile=profile.PROFILE,
        )
        context.update({k: val for k, val in result.items() if k in shared.PUBLIC_KEYS})
        # No eighth create or comparison write: operator derives report from the
        # retained raw response plus completed receipt, without another model call.
        return shared.public(context), int(result["state"] != "COMPLETED_CANDIDATES_ONLY")


def main(argv=None, *, environment=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("preflight", "execute"))
    parser.add_argument("--runtime", type=Path)
    parser.add_argument("--local-plan-dir", type=Path)
    parser.add_argument("--approved-runtime-sha256")
    args = parser.parse_args(argv)
    environment = dict(os.environ if environment is None else environment)
    context = {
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
                raw = stream.read(65537)
        else:
            raw = environment.get("MFDATA_HDFC_RUNTIME_JSON", "").encode()
        require(len(raw) <= 65536, "HDFC_RUNTIME_INVALID")
        runtime = v.decode(raw)
        validate(runtime)
        context["operation_id"] = runtime["operation_id"]
        context["runtime_sha256"] = hashlib.sha256(raw).hexdigest()
        if args.mode == "preflight":
            require(args.local_plan_dir is not None, "HDFC_INPUTS_INVALID")
            content = {}
            for row in runtime["inputs"]:
                with (args.local_plan_dir / row["filename"]).open("rb") as stream:
                    content[row["filename"]] = stream.read(row["bytes"] + 1)
            validate_inputs(runtime, content)
            outcome, code = (
                shared.public(
                    context,
                    state="LOCAL_PREFLIGHT_VALID_REMOTE_UNVERIFIED",
                    remote_writes=0,
                    paid_execution_authorized=False,
                ),
                0,
            )
        else:
            require(
                context["runtime_sha256"] == args.approved_runtime_sha256, "HDFC_APPROVAL_MISMATCH"
            )
            outcome, code = execute(runtime, environment, context, raw)
    except BaseException as error:
        reason = (
            str(error)
            if isinstance(error, runner.Stop)
            and str(error) in CAUSES | runner.REASONS | shared.CAUSES
            else "HDFC_WORKER_FAILURE_VALUE_REDACTED"
        )
        outcome = shared.public(
            context,
            reason=reason,
            disposition="INSPECT_ORIGINAL_HISTORY_ONLY",
            state="EXECUTION_STOPPED_INSPECT_ONLY"
            if context["stage"] != "runtime_validation"
            else context["state"],
        )
        code = 1
    try:
        print(json.dumps(outcome, separators=(",", ":")))
    except BaseException:
        return 1
    return code


if __name__ == "__main__":
    raise SystemExit(main())
