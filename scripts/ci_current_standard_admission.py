"""Strict current smoke-label adapter; frozen historical policy is unchanged."""

import copy

from ci_standard_policy import CORE_JOBS, require_standard_jobs as historical_jobs

OLD = "Verify patched PDF workers and dormant source guards in both images"
NEW = "Verify pypdf 7.2.0 security and frozen PDF allocation in both images"


def require_standard_jobs(jobs):
    """Verify current proof first, then delegate all other checks on a private copy."""
    matches = []
    for job in jobs:
        for step in job.get("steps", []):
            if step.get("name") == OLD:
                raise ValueError("historical smoke label is not current proof")
            if step.get("name") == NEW:
                matches.append((job, step))
    if len(matches) != 1:
        raise ValueError("unique current PDF smoke required")
    job, step = matches[0]
    if (
        job.get("name") != CORE_JOBS["verify"]
        or step.get("status") != "completed"
        or step.get("conclusion") != "success"
    ):
        raise ValueError("current PDF smoke success not proved")
    adapted = copy.deepcopy(jobs)
    for job in adapted:
        for step in job.get("steps", []):
            if step.get("name") == NEW:
                step["name"] = OLD
    return historical_jobs(adapted)
