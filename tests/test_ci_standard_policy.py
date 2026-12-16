"""Owner policy routing, standard aggregation and explicit SQL evidence loss."""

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
    assert "ci_standard_policy.py plan" in w["jobs"]["plan"]["steps"][-2]["run"]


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


def test_standard_preservation_unknown_tamper_fails():
    from ci_standard_preservation import previous

    name = ".github/workflows/verify.yml"
    raw = (ROOT / name).read_bytes()
    assert previous(name, raw) != raw
    with pytest.raises(AssertionError):
        previous(name, raw + b"\n#tamper")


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
