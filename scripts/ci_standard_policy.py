"""Version 2 owner policy: automatic non-PG STANDARD; explicit manual SQL only."""

import argparse
import json
import os
from pathlib import Path
import ci_risk_policy as legacy

CORE_JOBS = {
    **{
        "plan": "Plan CI coverage",
        "tests": "Tests, contracts, and audit",
        "verify": "Test, audit, and build",
    }
}
verify_plan = legacy.verify_plan

SQL_IDS = {"original_5", "original_6"}


def plan(event_name, event, github_sha, *, root=legacy.ROOT):
    inputs = event.get("inputs") or {}
    flag = inputs.get("full_postgres", False)
    if event_name != "workflow_dispatch" and flag not in (False, "false", None, ""):
        raise ValueError("automatic events cannot request PostgreSQL")
    if type(flag) not in (bool, str, type(None)) or flag not in (
        True,
        False,
        "true",
        "false",
        None,
        "",
    ):
        raise ValueError("invalid PostgreSQL boolean")
    full = event_name == "workflow_dispatch" and flag in (True, "true")
    reason = inputs.get("breaking_change_reason", "")
    if full and (not isinstance(reason, str) or not 8 <= len(reason.strip()) <= 500):
        raise ValueError("manual SQL requires breaking-change reason")
    value = legacy.plan(event_name, event, github_sha, root=root)
    value.pop("routine", None)
    value.update(
        version=2,
        mode="full" if full else "standard",
        sql_coverage="REQUESTED_MANUAL_BREAKING_CHANGE" if full else "NOT_RUN_BY_POLICY",
        breaking_change_reason=reason.strip() if full else None,
    )
    return value


def environment_plan(environ=os.environ):
    p = Path(environ["GITHUB_EVENT_PATH"])
    if p.stat().st_size > 4194304:
        raise ValueError("event bound")
    return plan(environ["GITHUB_EVENT_NAME"], json.loads(p.read_bytes()), environ["GITHUB_SHA"])


def required_ids(job, mode):
    if mode not in {"standard", "full"} or job not in CORE_JOBS:
        raise ValueError("unknown standard route")
    inventory = json.loads(legacy.INVENTORY.read_bytes())
    result = {r["id"]: True for r in inventory[job]}
    if job == "tests":
        for key in SQL_IDS:
            result[key] = mode == "full"
    result.update(policy=True, reduced=job == "tests" and mode == "standard")
    if job == "tests":
        result["coverage"] = True
    return result


def gate(job, mode, steps):
    expected = required_ids(job, mode)
    if set(expected) != set(steps):
        raise ValueError("step inventory incomplete")
    for key, needed in expected.items():
        wanted = "success" if needed else "skipped"
        if steps[key].get("outcome") != wanted or steps[key].get("conclusion") != wanted:
            raise ValueError("step evidence:" + key)


def require_standard_jobs(jobs):
    if len(jobs) != 3 or {j.get("name") for j in jobs} != set(CORE_JOBS.values()):
        raise ValueError("standard jobs missing")
    inventory = json.loads(legacy.INVENTORY.read_bytes())
    for key, label in CORE_JOBS.items():
        job = next(j for j in jobs if j["name"] == label)
        if job.get("status") != "completed" or job.get("conclusion") != "success":
            raise ValueError("standard job failed")
        steps = job.get("steps", [])
        if not steps or len({s.get("name") for s in steps}) != len(steps):
            raise ValueError("complete steps required")
        by = {s["name"]: s for s in steps}
        labels = (
            {"CI plan: standard", "Classify exact change"}
            if key == "plan"
            else {
                (
                    "Verify pypdf 7.2.0 security and frozen PDF allocation in both images"
                    if key == "verify"
                    and r["id"] == "original_34"
                    and r["label"]
                    == "Verify patched PDF workers and dormant source guards in both images"
                    else r["label"]
                )
                for r in inventory[key]
            }
            | {"Validate CI plan", "Run reduced PR checks", "CI policy admitted: standard"}
        )
        if not labels <= set(by):
            raise ValueError("missing standard check")
        skips = set()
        if key == "tests":
            skips = {r["label"] for r in inventory[key] if r["id"] in SQL_IDS}
        if key == "verify":
            skips = {"Run reduced PR checks"}
        for name, s in by.items():
            desired = "skipped" if name in skips else "success"
            if s.get("status") != "completed" or s.get("conclusion") != desired:
                raise ValueError("standard step not proved:" + name)
    return {"policy": "standard", "sql_coverage": "NOT_RUN_BY_POLICY"}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("operation", choices=["plan", "validate", "gate"])
    p.add_argument("--job", choices=["tests", "verify"])
    a = p.parse_args()
    v = environment_plan()
    if a.operation == "plan":
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"mode={v['mode']}\nbinding={legacy.digest(v)}\n")
    else:
        legacy.verify_plan(v)
        if a.operation == "validate":
            target = (
                Path(os.environ["RUNNER_TEMP"])
                / f"mfdata-ci-plan-{os.environ['GITHUB_RUN_ID']}-{os.environ['GITHUB_RUN_ATTEMPT']}.json"
            )
            with target.open("xb") as f:
                f.write(legacy.canonical({"plan": v, "binding": legacy.digest(v)}))
        else:
            gate(a.job, v["mode"], json.loads(os.environ["CI_STEPS"]))
    print(json.dumps({"ci_policy": v, "binding": legacy.digest(v)}))


if __name__ == "__main__":
    main()
