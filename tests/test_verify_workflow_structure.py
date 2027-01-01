"""Properties of the current verify workflow, parsed rather than hashed.

The tests these replace compared the workflow to a past version. These read the file
as it is and state what must stay true of it, so a deliberate change is a one-line
edit here and a silent one is a failure.
"""
import json
from pathlib import Path
import re
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/verify.yml"
sys.path.insert(0, str(ROOT / "scripts"))

import ci_standard_policy as policy  # noqa: E402

PYPDF_GATE = "Verify pypdf 7.2.0 security and frozen PDF allocation in both images"
BINDING_SMOKES = (
    "smoke_reader_access_transport_binding.py",
    "smoke_broad_reader_paired_binding.py",
    "smoke_reader_execution_dev.py",
)
PROJECTED_STEP = r'"([A-Za-z_0-9]+)": \$\{\{ toJSON\(steps\.\1\) \}\}'


def workflow():
    return yaml.safe_load(WORKFLOW.read_text())


def job_steps(job):
    return workflow()["jobs"][job]["steps"]


def named_step(job, label):
    found = [step for step in job_steps(job) if step.get("name") == label]
    assert len(found) == 1, label
    return found[0]


def steps_mentioning(text):
    return [(job, step) for job in ("tests", "verify") for step in job_steps(job)
            if text in (step.get("run") or "")]


def test_binding_smokes_run_in_both_images_with_the_deployed_git_sha():
    for script in BINDING_SMOKES:
        found = steps_mentioning("/app/scripts/" + script)
        assert len(found) == 1, script
        job, smoke = found[0]
        assert job == "verify"
        assert smoke["if"] == "${{ needs.plan.outputs.mode != 'docs' }}"
        run = smoke["run"]
        assert 'for target in "$image" "$tools_image"; do' in run
        assert run.count("/app/scripts/" + script) == 1
        assert ('--env "DEPLOYMENT_GIT_SHA=$GITHUB_SHA" "$target" /app/scripts/' + script) in run


def test_production_image_is_built_only_after_the_build_supply_check():
    run = named_step("verify", "Build production image")["run"]
    assert run.startswith("set -euo pipefail")
    supply = run.index("python scripts/verify_ci_build_supply.py")
    exported = run.index('export DOCKER_CONFIG="$RUNNER_TEMP/ci-build-supply/client"')
    built = run.index("docker build")
    assert supply < exported < built


@pytest.mark.parametrize("job", ["tests", "verify"])
def test_each_job_ends_with_the_standard_gate_seeing_every_one_of_its_steps(job):
    steps = job_steps(job)
    gate = steps[-1]
    assert "id" not in gate
    assert gate["if"] == "${{ always() }}"
    assert gate["run"] == f"python scripts/ci_standard_policy.py gate --job {job}"
    projected = set(re.findall(PROJECTED_STEP, gate["env"]["CI_STEPS"]))
    assert projected == {step["id"] for step in steps if "id" in step}
    assert not any("ci_risk_policy.py gate" in (step.get("run") or "") for step in steps)


def test_release_admission_sees_every_job_and_always_runs():
    admission = workflow()["jobs"]["admission"]
    assert admission["needs"] == ["plan", "tests", "verify"]
    assert admission["if"] == "${{ always() }}"
    assert admission["permissions"] == {"contents": "read"}
    assert admission["env"] == {
        "CI_MODE": "${{ needs.plan.outputs.mode }}",
        "CI_BINDING": "${{ needs.plan.outputs.binding }}",
        "CI_PLAN_RESULT": "${{ needs.plan.result }}",
        "CI_TESTS_RESULT": "${{ needs.tests.result }}",
        "CI_VERIFY_RESULT": "${{ needs.verify.result }}",
    }
    emit, retain = admission["steps"][2], admission["steps"][3]
    assert "python scripts/release_admission.py emit" in emit["run"]
    assert retain["if"] == "${{ always() }}"
    assert retain["uses"] == "actions/upload-artifact@v4"
    assert retain["with"]["if-no-files-found"] == "error"


def test_pypdf_security_gate_checks_both_images_without_resource_relaxation():
    gate = named_step("verify", PYPDF_GATE)
    run = gate["run"]
    assert run.startswith("set -euo pipefail")
    assert '"$image" /app/scripts/smoke_pypdf_720_contract.py' in run
    assert '"$tools_image" /app/scripts/smoke_pypdf_720_contract.py' in run
    assert "smoke_pdf_security_compatibility.py" not in run
    assert "continue-on-error" not in gate
    for forbidden in ("--privileged", "--ulimit", "--memory", "--cpus", "|| true"):
        assert forbidden not in run


def test_no_step_continues_on_error_and_the_workflow_reads_only():
    document = workflow()
    assert document["permissions"] == {"contents": "read"}
    assert not any("continue-on-error" in step
                   for job in document["jobs"].values() for step in job["steps"])


def test_gate_step_evidence_is_what_the_standard_policy_expects():
    """The workflow and the gate agree on the step ids, with no file in between."""
    inventory = json.loads(policy.legacy.INVENTORY.read_text())
    for job in ("tests", "verify"):
        expected = policy.required_ids(job, "standard")
        projected = set(re.findall(PROJECTED_STEP, job_steps(job)[-1]["env"]["CI_STEPS"]))
        assert projected == set(expected)
        assert {row["id"] for row in inventory[job]} <= projected
