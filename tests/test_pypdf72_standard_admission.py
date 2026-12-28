"""Current STANDARD smoke label from retained successful main job metadata."""

import json
from pathlib import Path
import pytest
import ci_standard_policy as policy

NEW = "Verify pypdf 7.2.0 security and frozen PDF allocation in both images"
OLD = "Verify patched PDF workers and dormant source guards in both images"


def jobs():
    return json.loads((Path(__file__).parent / "fixtures/pypdf72_standard_jobs.json").read_text())


def test_actual_main_metadata_admitted():
    assert policy.require_standard_jobs(jobs())["sql_coverage"] == "NOT_RUN_BY_POLICY"


@pytest.mark.parametrize("change", ["missing", "skipped", "failure", "old_only"])
def test_new_smoke_required_success(change):
    data = jobs()
    job = next(j for j in data if any(s["name"] == NEW for s in j["steps"]))
    step = next(s for s in job["steps"] if s["name"] == NEW)
    if change == "missing":
        job["steps"].remove(step)
    elif change == "old_only":
        step["name"] = OLD
    else:
        step["conclusion"] = change
    with pytest.raises(ValueError):
        policy.require_standard_jobs(data)
