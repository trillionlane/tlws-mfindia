"""Unarmed targeted worker. An operator must supply an independent approval pin."""

import argparse
import hashlib
import json
import os
from importlib.metadata import version
import re
import sys
from pathlib import Path

from mfdataindia.enrichment import factsheet_targeted_runtime as target
from mfdataindia.enrichment import factsheet_vertex_dev as dev
from mfdataindia.enrichment import factsheet_vertex_run as runner
from mfdataindia.enrichment.local_factsheets import _json

HEX = r"[0-9a-f]{64}"
PLAN = "CALL_PLAN.private.json"
JOB = "tlws-mf-amc-reader-targeted-dev-a"
MAX_BINDING_BYTES = 32768
KEYS = set(
    "plan_sha256 operation_id source_commit wrapper_sha256 image job execution job_uid job_etag "
    "start_window_start start_window_end inputs spend_decision_sha256 preflight_sha256 project "
    "region model identity task_count parallelism retries timeout_seconds prefix_unused".split()
)


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def validate_binding(raw, approved_binding_sha256, environment, now):
    if (
        not approved_binding_sha256
        or len(raw) > MAX_BINDING_BYTES
        or _sha(raw) != approved_binding_sha256
    ):
        raise ValueError("WORKER_NOT_ARMED")
    b = _json(raw)
    if set(b) != KEYS:
        raise ValueError("WORKER_BINDING_INVALID")
    runner.ledger_prefix(target.PROFILE, b["operation_id"])
    window = dev.parse_time(b["start_window_start"]), dev.parse_time(b["start_window_end"])
    if (
        any(
            not re.fullmatch(HEX, b[k])
            for k in (
                "plan_sha256",
                "spend_decision_sha256",
                "preflight_sha256",
            )
        )
        or b["wrapper_sha256"] != _sha(Path(__file__).read_bytes())
        or not re.fullmatch("[0-9a-f]{40}", b["source_commit"])
        or not re.fullmatch(re.escape(dev.IMAGE_REPOSITORY) + "@sha256:" + HEX, b["image"])
        or b["job"] != JOB
        or not re.fullmatch(re.escape(b["job"]) + r"-[a-z0-9]{5}", b["execution"])
        or not all(isinstance(b[k], str) and b[k].strip() for k in ("job_uid", "job_etag"))
        or b["prefix_unused"] is not True
        or (b["project"], b["region"], b["model"], b["identity"])
        != ("trillionlane-dev", "asia-south1", target.MODEL, runner.IDENTITY)
        or any(
            type(b[k]) is not int or b[k] != expected
            for k, expected in {
                "task_count": 1,
                "parallelism": 1,
                "retries": 0,
                "timeout_seconds": 1500,
            }.items()
        )
        or not window[0] <= now < window[1]
        or not 0 < (window[1] - window[0]).total_seconds() <= dev.MAX_START_WINDOW
        or any(
            environment.get(k) != expected
            for k, expected in {
                "CLOUD_RUN_JOB": b["job"],
                "CLOUD_RUN_EXECUTION": b["execution"],
                "CLOUD_RUN_TASK_INDEX": "0",
                "CLOUD_RUN_TASK_ATTEMPT": "0",
                "CLOUD_RUN_TASK_COUNT": "1",
                "DEPLOYMENT_GIT_SHA": b["source_commit"],
                "MFDATA_VERTEX_IMAGE": b["image"],
            }.items()
        )
        or any(
            re.search(r"DSN|PASSWORD|TOKEN|SECRET|CREDENTIAL", k, re.I) or k.startswith("CLOUDSDK_")
            for k in environment
        )
    ):
        raise ValueError("WORKER_BINDING_INVALID")
    rows = b["inputs"]
    if len(rows) != 11 or any(
        set(r) != {"filename", "generation", "bytes", "sha256"}
        or not re.fullmatch(r"(?:CALL_PLAN|q-[0-9a-f]{64})\.private\.json", r["filename"])
        or not re.fullmatch(r"[1-9][0-9]*", r["generation"])
        or not re.fullmatch(HEX, r["sha256"])
        or type(r["bytes"]) is not int
        or not 0 < r["bytes"] <= dev.MAX_FILE
        for r in rows
    ):
        raise ValueError("WORKER_INPUTS_INVALID")
    names = {r["filename"] for r in rows}
    if len(names) != 11 or PLAN not in names or sum(r["bytes"] for r in rows) > dev.MAX_TOTAL:
        raise ValueError("WORKER_INPUTS_INVALID")
    return b


def execute(raw, environment, *, approved_binding_sha256=None):
    """Run orchestration only with an operator-pinned binding, separate from payload bytes."""
    try:
        binding = validate_binding(raw, approved_binding_sha256, environment, dev.now())
        if not sys.platform.startswith("linux") or sys.version_info[:2] != (3, 12):
            raise ValueError("WORKER_PLATFORM_INVALID")
        if any(
            version(k) != pin
            for k, pin in {"pypdf": "6.21.4", "pydantic": "2.13.5", "requests": "2.34.2"}.items()
        ):
            raise ValueError("WORKER_DEPENDENCY_INVALID")
    except (ValueError, KeyError, TypeError, AttributeError):
        return {"state": "WORKER_PREFLIGHT_REJECTED"}
    operation = binding["operation_id"]
    context = {"stage": "input_readback"}
    with dev.process_wall(1500, context):
        storage = transport = None
        try:
            access = runner.attached_access()
            storage = dev.Storage(access, profile=target.PROFILE, operation_id=operation)
            content = storage.inputs(binding)
            plan = _json(content.pop(PLAN))
            cases = [_json(content.pop(row["id"] + ".private.json")) for row in plan["cases"]]
            if (
                content
                or plan["plan_sha256"] != binding["plan_sha256"]
                or target.prepare_plan(operation, cases, runtime_identity=access.email) != plan
                or dev.now() >= dev.parse_time(binding["start_window_end"])
            ):
                raise ValueError("WORKER_PLAN_INVALID")
            context["stage"] = "targeted_execution"
            transport = runner.VertexHTTP(access, profile=target.PROFILE)
            result = target.execute(
                plan,
                cases,
                approved_plan_sha256=binding["plan_sha256"],
                transport=transport,
                ledger=runner.GCSLedger(operation, access, session=storage, profile=target.PROFILE),
            )
            state = result["state"]
            if state == "COMPLETED_CANDIDATES_ONLY" and result["comparison_persisted"]:
                return {"state": "COMPARISON_RETAINED"}
            return {"state": "WORKER_STOP_INSPECT_ONLY"}
        except Exception:
            return {"state": "WORKER_STOP_INSPECT_ONLY"}
        finally:
            for resource in (transport, storage):
                if resource is not None:
                    try:
                        resource.session.close()
                    except Exception:
                        pass


def main(argv=None):
    """Run the module entry point with a separately provisioned approval pin."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binding", required=True, type=Path)
    parser.add_argument("--approved-binding-sha256", required=True)
    args = parser.parse_args(argv)
    result = {"state": "WORKER_PREFLIGHT_REJECTED"}
    if re.fullmatch(HEX, args.approved_binding_sha256):
        try:
            with args.binding.open("rb") as stream:
                raw = stream.read(MAX_BINDING_BYTES + 1)
        except OSError:
            pass
        else:
            result = execute(
                raw, dict(os.environ), approved_binding_sha256=args.approved_binding_sha256
            )
    print(json.dumps(result, sort_keys=True))
    return 0 if result["state"] == "COMPARISON_RETAINED" else 1


if __name__ == "__main__":
    raise SystemExit(main())
