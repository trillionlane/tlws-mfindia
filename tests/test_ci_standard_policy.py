"""Owner policy routing, standard aggregation and explicit SQL evidence loss."""

from copy import deepcopy
import sys
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import ci_standard_policy as policy  # noqa: E402
from test_release_admission import admission, plan, context, core_jobs, FakeAPI, SHA  # noqa: E402
from test_ci_risk_policy import git_repo, git_at, pr_event  # noqa: E402, F401


def standard_plan():
    p = plan()
    p.update(
        version=2, mode="standard", sql_coverage="NOT_RUN_BY_POLICY", breaking_change_reason=None
    )
    return p


def standard_jobs():
    jobs = core_jobs()
    inv = __import__("json").loads(policy.legacy.INVENTORY.read_text())
    sql = {r["label"] for r in inv["tests"] if r["id"] in policy.SQL_IDS}
    for key, j in zip(["plan", "tests", "verify"], jobs, strict=True):
        j["name"] = policy.CORE_JOBS[key]
        for s in j["steps"]:
            s["name"] = (
                s["name"]
                .replace("CI plan: full", "CI plan: standard")
                .replace("CI policy admitted: full", "CI policy admitted: standard")
            )
            s["conclusion"] = (
                "skipped"
                if key == "tests"
                and s["name"] in sql
                or key == "verify"
                and s["name"] == "Run reduced PR checks"
                else "success"
            )
    return jobs


def packet():
    return admission.build_packet(
        standard_plan(), context(), {"plan": "success", "tests": "success", "verify": "success"}
    )


def test_standard_main_is_truthful_operational_candidate():
    p = packet()
    assert p["verification_scope"] == "MAIN_RELEASE_CANDIDATE_STANDARD"
    assert p["sql_coverage"] == "NOT_RUN_BY_POLICY" and p["full_native_acceptance"] is False
    admission.validate_packet(p, run_id=123, run_attempt=2, candidate_sha=SHA)
    policy.require_standard_jobs(standard_jobs())


def test_standard_consumer_actual_attempt_steps_and_packet():
    api = FakeAPI(packet=packet())
    api.jobs = standard_jobs() + [api.jobs[-1]]
    for job in api.jobs:
        for step in job.get("steps", []):
            if step.get("name") == "Verify patched PDF workers and dormant source guards in both images":
                step["name"] = "Verify pypdf 7.2.0 security and frozen PDF allocation in both images"
    assert (
        admission.consume(
            api, repository=admission.REPOSITORY, run_id=123, run_attempt=2, candidate_sha=SHA
        )["verification_scope"]
        == "MAIN_RELEASE_CANDIDATE_STANDARD"
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("sql_coverage", "FULL"),
        ("full_native_acceptance", True),
        ("verification_scope", "MAIN_RELEASE_CANDIDATE_FULL"),
    ],
)
def test_false_sql_claim_rejected(field, value):
    p = packet()
    p[field] = value
    p["packet_sha256"] = admission.digest({k: v for k, v in p.items() if k != "packet_sha256"})
    with pytest.raises(admission.AdmissionError):
        admission.validate_packet(p, run_id=123, run_attempt=2, candidate_sha=SHA)


def test_missing_nonDB_step_rejected():
    jobs = standard_jobs()
    jobs[-1]["steps"].pop()
    with pytest.raises(ValueError):
        policy.require_standard_jobs(jobs)


def test_stale_plan_rejected():
    v = standard_plan()
    with pytest.raises(ValueError):
        policy.legacy.verify_plan(
            v, {"CI_PLAN_RESULT": "success", "CI_MODE": "standard", "CI_BINDING": "stale"}
        )


@pytest.mark.parametrize("event", ["push", "pull_request"])
def test_automatic_true_input_rejected_before_collection(event):
    with pytest.raises(ValueError, match="cannot request"):
        policy.plan(event, {"inputs": {"full_postgres": True}}, SHA)


def test_manual_requires_reason_before_collection():
    with pytest.raises(ValueError, match="reason"):
        policy.plan("workflow_dispatch", {"inputs": {"full_postgres": True}}, SHA)


def test_full_history_still_validates():
    p = admission.build_packet(
        plan(), context(), {"plan": "success", "tests": "success", "verify": "success"}
    )
    admission.validate_packet(p, run_id=123, run_attempt=2, candidate_sha=SHA)


def test_actual_workflow_no_automatic_dsn_or_service():
    import yaml

    w = yaml.safe_load((ROOT / ".github/workflows/verify.yml").read_text())
    j = w["jobs"]["tests"]
    assert "MF_TEST_DSN" not in j["env"]
    assert "mode == 'full'" in j["services"]["postgres"]["image"]
    for s in j["steps"]:
        if "MF_TEST_DSN" in s.get("env", {}):
            assert "mode == 'full'" in s["if"]
    assert 'source("scripts/ci_standard_policy.py")' in w["jobs"]["plan"]["steps"][-2]["run"]


def test_nonPG_inventory_selection():
    from run_ci_standard import NonPostgres
    from types import SimpleNamespace

    class Item:
        def __init__(self, id, pg):
            self.nodeid = id
            self.pg = pg

        def get_closest_marker(self, name):
            return self.pg

    items = [Item("plain", None), Item("native", True)]
    seen = []
    c = SimpleNamespace(hook=SimpleNamespace(pytest_deselected=lambda items: seen.extend(items)))
    plugin = NonPostgres()
    plugin.pytest_collection_modifyitems(c, items)
    assert [i.nodeid for i in items] == ["plain"] and plugin.inventory["excluded_postgres"] == [
        "native"
    ]


def test_actual_manual_push_and_old_base_PR_route(git_repo):  # noqa: F811
    base = git_at(git_repo, "rev-parse", "HEAD")
    (git_repo / "README.md").write_text("changed")
    git_at(git_repo, "add", ".")
    git_at(git_repo, "commit", "-m", "candidate")
    head = git_at(git_repo, "rev-parse", "HEAD")
    for event, doc in [
        ("push", {"ref": "refs/heads/main", "after": head}),
        ("workflow_dispatch", {"ref": "refs/heads/main"}),
        ("pull_request", pr_event(base, head)),
    ]:
        value = policy.plan(event, doc, head, root=git_repo)
        assert (
            value["mode"] == "standard"
            and value["version"] == 2
            and value["sql_coverage"] == "NOT_RUN_BY_POLICY"
        )
    value = policy.plan(
        "workflow_dispatch",
        {
            "ref": "refs/heads/main",
            "inputs": {
                "full_postgres": True,
                "breaking_change_reason": "Breaking schema migration",
            },
        },
        head,
        root=git_repo,
    )
    assert (
        value["mode"] == "full" and value["breaking_change_reason"] == "Breaking schema migration"
    )


def test_actual_service_and_sql_steps_require_manual_event_and_true():
    import yaml

    w = yaml.safe_load((ROOT / ".github/workflows/verify.yml").read_text())
    job = w["jobs"]["tests"]
    conditions = [job["services"]["postgres"]["image"]]
    conditions += [s["if"] for s in job["steps"] if "MF_TEST_DSN" in s.get("env", {})]
    assert len(conditions) == 3
    for value in conditions:
        assert "github.event_name == 'workflow_dispatch'" in value
        assert "inputs.full_postgres == true" in value
    assert w[True]["workflow_dispatch"]["inputs"]["full_postgres"]["default"] is False


def bootstrap_code():
    import yaml

    workflow = yaml.safe_load((ROOT / ".github/workflows/verify.yml").read_text())
    shell = workflow["jobs"]["plan"]["steps"][-2]["run"]
    assert shell.startswith("python -I - <<'PY_BOOTSTRAP'\n")
    return shell.split("\n", 1)[1].rsplit("\nPY_BOOTSTRAP", 1)[0]


def execute_bootstrap(root, event, head, tmp_path, *, code=None):
    import os
    import subprocess
    import json

    event_path = tmp_path / "bootstrap-event.json"
    event_path.write_text(json.dumps(event))
    output = tmp_path / "bootstrap-output"
    result = subprocess.run(
        [sys.executable, "-I", "-c", code or bootstrap_code()], cwd=root,
        env=dict(os.environ, GITHUB_EVENT_NAME="pull_request",
                 GITHUB_EVENT_PATH=str(event_path), GITHUB_SHA=head, GITHUB_OUTPUT=str(output)),
        capture_output=True, text=True, timeout=30,
    )
    return result, output


@pytest.mark.parametrize("forged", ["ci_standard_policy", "ci_risk_policy", "ci_routine_policy"])
def test_future_v2_base_ignores_forged_candidate_and_stdlib(tmp_path, forged):
    import json

    root = tmp_path / "repo"
    root.mkdir()
    git_at(root, "init", "-b", "main")
    git_at(root, "config", "user.name", "Policy fixture")
    git_at(root, "config", "user.email", "fixture@example.invalid")
    names = ["scripts/ci_standard_policy.py", "scripts/ci_risk_policy.py",
             "scripts/ci_routine_policy.py", "scripts/ci_routine_profiles.json",
             "docs/CI_RISK_POLICY_PARENT_AUTHORITY_20261026.json"]
    for name in names:
        target = root / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((ROOT / name).read_bytes())
    git_at(root, "add", ".")
    git_at(root, "commit", "-m", "trusted v2")
    base = git_at(root, "rev-parse", "HEAD")
    (root / "scripts" / (forged + ".py")).write_text("raise SystemExit('FORGED_POLICY_EXECUTED')\n")
    (root / "json.py").write_text("raise SystemExit('FORGED_STDLIB_EXECUTED')\n")
    git_at(root, "add", ".")
    git_at(root, "commit", "-m", "forged candidate")
    head = git_at(root, "rev-parse", "HEAD")
    result, output = execute_bootstrap(root, pr_event(base, head), head, tmp_path)
    assert result.returncode == 0, result.stderr
    value = json.loads(result.stdout)
    assert value["ci_policy"]["mode"] == "standard"
    assert value["ci_policy"]["base"] == base and value["ci_policy"]["head"] == head
    assert "mode=standard" in output.read_text() and "FORGED_" not in result.stderr


def test_exact_legacy_transition_and_other_legacy_base_fails(tmp_path):
    import json

    base = "c2f319d4d15c6af2762a6fc9df0bb4906698b814"
    head = git_at(ROOT, "rev-parse", "HEAD")
    event = pr_event(base, head)
    event["number"] = 230
    event["pull_request"]["head"]["ref"] = "codex/vertex-job-terminal-readiness-v1"
    result, output = execute_bootstrap(ROOT, event, head, tmp_path)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["ci_policy"]["mode"] == "standard"
    output.unlink()
    other = git_at(ROOT, "rev-parse", base + "^")
    result, output = execute_bootstrap(ROOT, pr_event(other, head), head, tmp_path)
    assert result.returncode != 0 and not output.exists()
    assert "trusted v2 policy unavailable" in result.stderr


def transition_event(head):
    value = pr_event("c2f319d4d15c6af2762a6fc9df0bb4906698b814", head)
    value["number"] = 230
    value["pull_request"]["head"]["ref"] = "codex/vertex-job-terminal-readiness-v1"
    return value


def transition_clone(tmp_path):
    import subprocess

    root = tmp_path / "clone"
    subprocess.run(["git", "clone", "--shared", "--quiet", str(ROOT), str(root)], check=True)
    git_at(root, "config", "user.name", "Policy fixture")
    git_at(root, "config", "user.email", "fixture@example.invalid")
    return root


def test_legacy_same_base_forged_all_modules_and_stdlib_stops(tmp_path):
    root = transition_clone(tmp_path)
    for name in ("ci_standard_policy", "ci_risk_policy", "ci_routine_policy"):
        (root / "scripts" / (name + ".py")).write_text("raise SystemExit('FORGED_POLICY_EXECUTED')\n")
    (root / "json.py").write_text("raise SystemExit('FORGED_STDLIB_EXECUTED')\n")
    git_at(root, "add", ".")
    git_at(root, "commit", "-m", "forged same-base head")
    head = git_at(root, "rev-parse", "HEAD")
    result, output = execute_bootstrap(root, transition_event(head), head, tmp_path)
    assert result.returncode != 0 and not output.exists()
    assert "legacy transition policy pin mismatch" in result.stderr
    assert "FORGED_" not in result.stderr and result.stdout == ""


def test_legacy_foreign_head_with_identical_policy_blobs_stops(tmp_path):
    import subprocess

    root = transition_clone(tmp_path)
    authority = "aa098409280b9cc1905b846ecde68652cf0777b9"
    git_at(root, "checkout", "-b", "foreign", "c2f319d4d15c6af2762a6fc9df0bb4906698b814")
    for name in ("ci_standard_policy", "ci_risk_policy", "ci_routine_policy"):
        path = "scripts/" + name + ".py"
        raw = subprocess.check_output(["git", "show", authority + ":" + path], cwd=root)
        (root / path).write_bytes(raw)
        assert (root / path).read_bytes() == raw
    git_at(root, "add", ".")
    git_at(root, "commit", "-m", "foreign chain with policy copies")
    head = git_at(root, "rev-parse", "HEAD")
    result, output = execute_bootstrap(root, transition_event(head), head, tmp_path)
    assert result.returncode != 0 and not output.exists() and result.stdout == ""
    assert "merge-base" in result.stderr


@pytest.mark.parametrize("field", ["number", "branch"])
def test_legacy_transition_other_PR_identity_stops(tmp_path, field):
    head = git_at(ROOT, "rev-parse", "HEAD")
    event = transition_event(head)
    if field == "number":
        event["number"] = 231
    else:
        event["pull_request"]["head"]["ref"] = "codex/forged"
    result, output = execute_bootstrap(ROOT, event, head, tmp_path)
    assert result.returncode != 0 and not output.exists()
    assert "legacy transition PR identity mismatch" in result.stderr


@pytest.mark.parametrize("fault", ["missing", "wrong_bytes"])
def test_legacy_pinned_object_failure_has_no_fallback(tmp_path, fault):
    head = git_at(ROOT, "rev-parse", "HEAD")
    code = bootstrap_code()
    # Provider-free fault seam: only exact pinned-authority Git-show is disturbed.
    insertion = '''
original_check_output = subprocess.check_output

def fault_output(args, *a, **kw):
    if args[:2] == ["git", "show"] and args[2] == "aa098409280b9cc1905b846ecde68652cf0777b9:scripts/ci_routine_policy.py":
        FAULT
    return original_check_output(args, *a, **kw)

subprocess.check_output = fault_output
'''.replace("FAULT", "raise subprocess.CalledProcessError(128, args)" if fault == "missing"
            else "return b'raise SystemExit(\\\"FORGED_OBJECT_EXECUTED\\\")'")
    code = code.replace("root = Path.cwd()", insertion + "\nroot = Path.cwd()", 1)
    result, output = execute_bootstrap(ROOT, transition_event(head), head, tmp_path, code=code)
    assert result.returncode != 0 and not output.exists() and result.stdout == ""
    assert "FORGED_OBJECT_EXECUTED" not in result.stderr


# verify.yml runs ``python scripts/ci_standard_policy.py gate --job <job>`` as the last
# step of the tests and verify jobs. Until these tests that gate had no coverage: the
# similarly named test in test_ci_risk_policy exercises the legacy gate instead.


def standard_outcomes(job, mode):
    """The step evidence a clean run of ``job`` in ``mode`` projects into CI_STEPS."""
    return {key: {"outcome": "success" if needed else "skipped",
                  "conclusion": "success" if needed else "skipped"}
            for key, needed in policy.required_ids(job, mode).items()}


@pytest.mark.parametrize("job", ["tests", "verify"])
@pytest.mark.parametrize("mode", ["standard", "full"])
def test_gate_accepts_exactly_the_steps_a_clean_run_projects(job, mode):
    steps = standard_outcomes(job, mode)
    assert policy.gate(job, mode, steps) is None
    if job == "tests":
        # The PostgreSQL steps are the only evidence that differs between the modes,
        # and the reduced PR checks run only in standard mode.
        for key in policy.SQL_IDS:
            assert steps[key]["outcome"] == ("success" if mode == "full" else "skipped")
        assert steps["reduced"]["outcome"] == ("success" if mode == "standard" else "skipped")


@pytest.mark.parametrize("job", ["tests", "verify"])
def test_gate_rejects_a_missing_extra_failed_or_wrongly_evidenced_step(job):
    good = standard_outcomes(job, "standard")
    for key in good:
        missing = {name: value for name, value in good.items() if name != key}
        with pytest.raises(ValueError, match="step inventory incomplete"):
            policy.gate(job, "standard", missing)
        for field in ("outcome", "conclusion"):
            for wrong in ("failure", "cancelled", "unknown",
                          "success" if good[key][field] == "skipped" else "skipped"):
                changed = deepcopy(good)
                changed[key][field] = wrong
                with pytest.raises(ValueError, match="step evidence:" + key):
                    policy.gate(job, "standard", changed)
    with pytest.raises(ValueError, match="step inventory incomplete"):
        policy.gate(job, "standard", {**good, "unreviewed_step": good["policy"]})


def test_gate_rejects_a_mode_the_policy_does_not_define():
    for job in ("tests", "verify"):
        for mode in ("targeted", "docs", "", None):
            with pytest.raises(ValueError, match="unknown standard route"):
                policy.gate(job, mode, standard_outcomes(job, "standard"))


def test_gate_rejects_evidence_from_the_other_mode_for_the_postgresql_job():
    # Only the tests job differs between standard and full, so only there can the gate
    # tell the modes apart: full evidence must not pass as standard, nor the reverse.
    with pytest.raises(ValueError, match="step evidence:original_5"):
        policy.gate("tests", "standard", standard_outcomes("tests", "full"))
    with pytest.raises(ValueError, match="step evidence:original_5"):
        policy.gate("tests", "full", standard_outcomes("tests", "standard"))
    unreduced = standard_outcomes("tests", "full")
    unreduced["reduced"] = {"outcome": "success", "conclusion": "success"}
    with pytest.raises(ValueError, match="step evidence:reduced"):
        policy.gate("tests", "full", unreduced)
