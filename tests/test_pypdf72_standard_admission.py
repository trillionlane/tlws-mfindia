"""Current STANDARD smoke label from retained successful main job metadata."""

import json
from pathlib import Path
import pytest
import ci_current_standard_admission as policy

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


def test_current_adapter_does_not_mutate_metadata():
    import copy
    data = jobs()
    before = copy.deepcopy(data)
    policy.require_standard_jobs(data)
    assert data == before


@pytest.mark.parametrize("change", ["both", "duplicate", "wrong_job"])
def test_ambiguous_or_misplaced_current_smoke(change):
    import copy
    data = jobs()
    job = next(j for j in data if any(s["name"] == NEW for s in j["steps"]))
    step = next(s for s in job["steps"] if s["name"] == NEW)
    if change == "wrong_job":
        job["steps"].remove(step)
        next(j for j in data if j is not job)["steps"].append(step)
    else:
        extra = copy.deepcopy(step)
        if change == "both":
            extra["name"] = OLD
        job["steps"].append(extra)
    with pytest.raises(ValueError):
        policy.require_standard_jobs(data)


def test_prepush_exact_inverse_and_tamper():
    from ci_standard_preservation import previous
    root = Path(__file__).parents[1]
    raw = (root / 'scripts/prepush_fs13.py').read_bytes()
    assert previous('scripts/prepush_fs13.py', raw) != raw
    with pytest.raises(AssertionError):
        previous('scripts/prepush_fs13.py', raw + b'\n#tamper')


@pytest.mark.parametrize("name", ["scripts/release_admission.py", "scripts/prepush_fs13.py"])
def test_both_current_consumers_preserve_exact_parent_and_reject_tamper(name):
    import subprocess
    from pypdf72_source_history import previous as immediate
    from ci_standard_preservation import previous
    root = Path(__file__).parents[1]
    raw = (root / name).read_bytes()
    parent = subprocess.check_output(["git", "show", "c11f78347d10f1d85e0ba9cca84668b612c2750a:" + name], cwd=root)
    assert immediate(root / name, raw) == parent
    assert previous(name, raw) != raw
    with pytest.raises(AssertionError):
        previous(name, raw + b"\n#tamper")
