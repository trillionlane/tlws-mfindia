"""Routine selection is bounded, reproducible, native-aware and honestly admitted."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import ci_risk_policy as legacy  # noqa: E402
import ci_routine_policy as routine  # noqa: E402
import run_ci_routine as runner  # noqa: E402
from test_release_admission import FakeAPI, SHA, admission, context  # noqa: E402


def git(root, *args):
    return (
        subprocess.check_output(["git", *args], cwd=root, stderr=subprocess.DEVNULL)
        .decode()
        .strip()
    )


def put(root, path, text):
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)


@pytest.fixture
def repo(tmp_path):
    git(tmp_path, "init", "-b", "main")
    git(tmp_path, "config", "user.name", "CI fixture")
    git(tmp_path, "config", "user.email", "fixture@example.invalid")
    put(tmp_path, "src/mfdataindia/enrichment/feature.py", "value = 1\n")
    put(
        tmp_path,
        "src/mfdataindia/enrichment/consumer.py",
        "from mfdataindia.enrichment import feature\n",
    )
    put(tmp_path, "tests/test_feature.py", "from mfdataindia.enrichment import consumer\n")
    put(tmp_path, "README.md", "fixture\n")
    git(tmp_path, "add", ".")
    git(tmp_path, "commit", "-m", "base")
    return tmp_path


def changed(repo, path="src/mfdataindia/enrichment/feature.py", text="value = 2\n"):
    base = git(repo, "rev-parse", "HEAD")
    put(repo, path, text)
    git(repo, "add", ".")
    git(repo, "commit", "-m", "candidate")
    head = git(repo, "rev-parse", "HEAD")
    return base, head


def test_real_git_pr_and_main_routine_plan_is_deterministic_and_transitive(repo):
    base, head = changed(repo)
    events = [
        ("push", {"ref": "refs/heads/main", "before": base, "after": head}),
        (
            "pull_request",
            {"pull_request": {"base": {"sha": base, "ref": "main"}, "head": {"sha": head}}},
        ),
    ]
    for event_name, event in events:
        value = routine.routine_plan(event_name, event, head, root=repo)
        assert value == routine.routine_plan(event_name, event, head, root=repo)
        assert value["mode"] == "routine" and value["version"] == 2
        assert value["test_modules"] == ["tests/test_feature.py"]
        assert value["base"] == base and value["head"] == value["checkout"] == head
        assert value["changed_lines"] == 2
        if event_name == "push":
            routine.validate_release_plan(value, head)
    assert (
        routine.routine_plan("push", {"ref": "refs/heads/main", "after": head}, head, root=repo)[
            "mode"
        ]
        == "full"
    )
    assert (
        routine.routine_plan("workflow_dispatch", {"ref": "refs/heads/main"}, head, root=repo)[
            "mode"
        ]
        == "full"
    )


@pytest.mark.parametrize(
    "path",
    [
        ".github/workflows/verify.yml",
        "scripts/worker.py",
        "uv.lock",
        "pyproject.toml",
        "Dockerfile",
        "sql/optional/054.sql",
        "contracts/api.json",
        "config/source.json",
        "src/mfdataindia/store/new.py",
        "src/mfdataindia/ingest/new.py",
        "src/mfdataindia/jobs/new.py",
        "src/mfdataindia/review/new.py",
        "src/mfdataindia/analytics/new.py",
        "src/mfdataindia/nse/source_native.py",
        "src/mfdataindia/enrichment/schemas.py",
        "src/mfdataindia/enrichment/multi_store.py",
        "src/mfdataindia/enrichment/allocation.py",
        "src/mfdataindia/enrichment/pdf_security.py",
        "src/mfdataindia/enrichment/new_policy.py",
        "src/mfdataindia/enrichment/publication.py",
        "src/mfdataindia/enrichment/book_operations.py",
        "tests/test_ro01_reader_policy_postgres.py",
        "unknown.py",
    ],
)
def test_boundary_or_unknown_paths_always_full(repo, path):
    base, head = changed(repo, path, "value = 1\n")
    value = routine.routine_plan(
        "push", {"ref": "refs/heads/main", "before": base, "after": head}, head, root=repo
    )
    assert value["mode"] == "full"


@pytest.mark.parametrize(
    "reason", ["unmapped", "large_lines", "large_paths", "deleted", "executable"]
)
def test_large_nonregular_or_unmapped_changes_cannot_take_routine_route(repo, reason):
    base = git(repo, "rev-parse", "HEAD")
    if reason == "unmapped":
        put(repo, "src/mfdataindia/enrichment/unmapped.py", "value = 1\n")
    elif reason == "large_lines":
        put(repo, "src/mfdataindia/enrichment/feature.py", "value = 2\n" * 1000)
    elif reason == "large_paths":
        for index in range(25):
            put(repo, f"tests/test_{index}.py", "def test_one(): pass\n")
    elif reason == "deleted":
        (repo / "src/mfdataindia/enrichment/feature.py").unlink()
    else:
        (repo / "src/mfdataindia/enrichment/feature.py").chmod(0o755)
    git(repo, "add", "-A")
    git(repo, "commit", "-m", "nonroutine")
    head = git(repo, "rev-parse", "HEAD")
    assert (
        routine.routine_plan(
            "push", {"ref": "refs/heads/main", "before": base, "after": head}, head, root=repo
        )["mode"]
        == "full"
    )


def test_real_cli_plan_validation_and_gate_bind_the_routine_checkout(repo, tmp_path):
    import os

    for path in (
        "scripts/ci_risk_policy.py",
        "scripts/ci_routine_policy.py",
        "docs/CI_RISK_POLICY_PARENT_AUTHORITY_20261026.json",
        "docs/CI_RISK_POLICY_STEP_INVENTORY_20261026.json",
    ):
        put(repo, path, (ROOT / path).read_text())
    git(repo, "add", ".")
    git(repo, "commit", "-m", "fixture CI tooling")
    base, head = changed(repo)
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps({"ref": "refs/heads/main", "before": base, "after": head}))
    output = tmp_path / "github-output"
    env = {
        **os.environ,
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_EVENT_PATH": str(event_path),
        "GITHUB_SHA": head,
        "GITHUB_OUTPUT": str(output),
    }
    first = subprocess.run(
        [sys.executable, "scripts/ci_risk_policy.py", "plan"],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
    )
    assert first.returncode == 0, first.stderr
    value = json.loads(first.stdout)["ci_policy"]
    assert value["mode"] == "routine" and value["test_modules"] == ["tests/test_feature.py"]
    assert "mode=routine" in output.read_text()
    required = legacy.required_ids("tests", "routine", json.loads(legacy.INVENTORY.read_text()))
    required.update(policy=True, reduced=True)
    steps = {
        key: {
            "outcome": "success" if needed else "skipped",
            "conclusion": "success" if needed else "skipped",
        }
        for key, needed in required.items()
    }
    env.update(
        CI_PLAN_RESULT="success",
        CI_MODE="routine",
        CI_BINDING=legacy.digest(value),
        CI_STEPS=json.dumps(steps),
    )
    command = [sys.executable, "scripts/ci_risk_policy.py", "gate", "--job", "tests"]
    assert subprocess.run(command, cwd=repo, env=env, capture_output=True).returncode == 0
    steps["original_5"]["outcome"] = "skipped"
    env["CI_STEPS"] = json.dumps(steps)
    assert subprocess.run(command, cwd=repo, env=env, capture_output=True).returncode != 0
    env["CI_BINDING"] = "0" * 64
    assert subprocess.run(command, cwd=repo, env=env, capture_output=True).returncode != 0


def routine_plan():
    return {
        "version": 2,
        "event": "push",
        "checkout": SHA,
        "head": SHA,
        "base": "b" * 40,
        "paths": ["src/mfdataindia/enrichment/feature.py"],
        "mode": "routine",
        "rules": routine.RULE,
        "test_modules": ["tests/test_feature.py"],
        "changed_lines": 2,
    }


def test_dynamic_native_loader_modules_are_conservatively_retained(repo):
    put(repo, "tests/test_dynamic.py", "import runpy\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "dynamic loader fixture")
    base, head = changed(repo)
    value = routine.routine_plan(
        "push", {"ref": "refs/heads/main", "before": base, "after": head}, head, root=repo
    )
    assert value["test_modules"] == ["tests/test_dynamic.py", "tests/test_feature.py"]


def test_unrelated_dynamic_test_is_not_confused_with_an_imported_fixture(repo):
    put(repo, "tests/test_dynamic.py", "import runpy\ndef fixture_factory(): return 1\n")
    put(repo, "tests/test_consumer.py", "from test_dynamic import fixture_factory\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "independent dynamic test and fixture")
    base, head = changed(repo)
    value = routine.routine_plan(
        "push", {"ref": "refs/heads/main", "before": base, "after": head}, head, root=repo
    )
    assert value["test_modules"] == ["tests/test_dynamic.py", "tests/test_feature.py"]
    base, head = changed(
        repo, "tests/test_dynamic.py", "import runpy\ndef fixture_factory(): return 2\n"
    )
    value = routine.routine_plan(
        "push", {"ref": "refs/heads/main", "before": base, "after": head}, head, root=repo
    )
    assert "tests/test_consumer.py" in value["test_modules"]


def test_non_test_dynamic_helper_keeps_its_consumers(repo):
    put(repo, "tests/native_support.py", "import runpy\n")
    put(repo, "tests/test_consumer.py", "import native_support\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "dynamic support helper")
    base, head = changed(repo)
    value = routine.routine_plan(
        "push", {"ref": "refs/heads/main", "before": base, "after": head}, head, root=repo
    )
    assert "tests/test_consumer.py" in value["test_modules"]


def test_changed_runtime_dynamic_import_always_full(repo):
    base, head = changed(repo, text='module = __import__("unknown")\n')
    value = routine.routine_plan(
        "push", {"ref": "refs/heads/main", "before": base, "after": head}, head, root=repo
    )
    assert value["mode"] == "full"


@pytest.mark.parametrize("code", [0, 1, 2, 5])
def test_routine_cli_receipt_is_create_only_and_never_written_after_failure(
    monkeypatch, tmp_path, code
):
    early, receipt = tmp_path / "early.json", tmp_path / "routine.json"
    early.write_text("{}")
    monkeypatch.setattr(runner, "environment_plan", routine_plan)
    monkeypatch.setattr(runner, "verify_plan", lambda value: value)

    def run(argv, plugins):
        assert argv[0] == "tests/"
        plugins[0].inventory = {"all": ["one"]}
        plugins[0].selection = {"selected": ["one"], "excluded_native": []}
        return code

    monkeypatch.setattr(runner.pytest, "main", run)
    args = ["--early-evidence", str(early), "--evidence", str(receipt)]
    assert runner.main(args) == code
    assert receipt.exists() == (code == 0)
    if code == 0:
        value = json.loads(receipt.read_text())
        assert value["plan_binding"] == legacy.digest(routine_plan())
        assert value["full_native_acceptance"] is False
        before = receipt.read_bytes()
        monkeypatch.setattr(
            runner, "environment_plan", lambda: pytest.fail("must stop before plan read")
        )
        with pytest.raises(SystemExit) as error:
            runner.main(args)
        assert error.value.code == 2 and receipt.read_bytes() == before


def routine_api():
    packet = admission.build_packet(
        routine_plan(), context(), {"plan": "success", "tests": "success", "verify": "success"}
    )
    api = FakeAPI(packet=packet)
    for job in api.jobs[:3]:
        for step in job["steps"]:
            step["name"] = step["name"].replace(": full", ": routine")
            if job["name"] == admission.CORE_JOBS["tests"]:
                if step["name"] == "Run reduced PR checks":
                    step["conclusion"] = "success"
                elif step["name"] == "Complete full test collection against PostgreSQL 18":
                    step["conclusion"] = "skipped"
    return api


def test_routine_packet_and_real_consumer_accept_only_explicit_reduced_scope():
    api = routine_api()
    packet = api.packet
    assert packet["format"] == admission.ROUTINE_PACKET_FORMAT
    assert packet["verification_scope"] == "MAIN_RELEASE_CANDIDATE_ROUTINE"
    assert packet["accepted_exclusions"] == [
        {
            "job": admission.CORE_JOBS["tests"],
            "step": "Complete full test collection against PostgreSQL 18",
            "reason": "routine",
        }
    ]
    result = admission.consume(
        api, repository=admission.REPOSITORY, run_id=123, run_attempt=2, candidate_sha=SHA
    )
    assert (
        result["release_admitted"]
        and result["verification_scope"] == "MAIN_RELEASE_CANDIDATE_ROUTINE"
    )
    assert result["deployment_performed"] is False
    assert result["permission_enabled"] is False
    assert result["consumer_acceptance"] == "PENDING_RO04"


@pytest.mark.parametrize(
    "label",
    [
        "Verify UTI method-upgrade PostgreSQL boundaries first",
        "Run reduced PR checks",
        "Audit Python dependencies",
        "Scan tracked files for credential material",
        "Verify versioned OpenAPI contracts",
        "Build production image",
    ],
)
def test_routine_consumer_denies_skipped_required_steps_before_mutation(label):
    api = routine_api()
    matched = False
    for job in api.jobs[:3]:
        for step in job["steps"]:
            if step["name"] == label and step["conclusion"] == "success":
                step["conclusion"] = "skipped"
                matched = True
    assert matched
    calls = []
    with pytest.raises(ValueError):
        decision = admission.consume(
            api, repository=admission.REPOSITORY, run_id=123, run_attempt=2, candidate_sha=SHA
        )
        admission.guarded_mutation(decision, lambda value: calls.append(value))
    assert calls == []


@pytest.mark.parametrize(
    "defect", ["unknown_rule", "missing_modules", "bad_base", "broad_path", "large", "extra_field"]
)
def test_invalid_routine_plan_never_becomes_release_candidate(defect):
    value = routine_plan()
    if defect == "unknown_rule":
        value["rules"] = "unchecked"
    elif defect == "missing_modules":
        value["test_modules"] = []
    elif defect == "bad_base":
        value["base"] = SHA
    elif defect == "broad_path":
        value["paths"] = ["sql/001.sql"]
    elif defect == "large":
        value["changed_lines"] = 1000
    else:
        value["override"] = True
    packet = admission.build_packet(
        value, context(), {"plan": "success", "tests": "success", "verify": "success"}
    )
    assert not packet["release_candidate_eligible"] and packet["blocking_reasons"]


def test_actual_workflow_and_gate_require_focused_and_targeted_native_but_skip_only_remainder():
    wf = yaml.load((ROOT / ".github/workflows/verify.yml").read_text(), Loader=yaml.BaseLoader)
    steps = {step.get("id"): step for step in wf["jobs"]["tests"]["steps"]}
    assert "mode == 'routine'" in steps["original_5"]["if"]
    assert steps["original_6"]["if"] == "${{ needs.plan.outputs.mode == 'full' }}"
    assert "scripts/run_ci_routine.py --early-evidence" in steps["reduced"]["run"]
    inventory = json.loads(legacy.INVENTORY.read_text())
    for job in ("tests", "verify"):
        required = legacy.required_ids(job, "routine", inventory)
        required.update(policy=True, reduced=(job == "tests"))
        values = {
            key: {
                "outcome": "success" if needed else "skipped",
                "conclusion": "success" if needed else "skipped",
            }
            for key, needed in required.items()
        }
        legacy.gate(job, "routine", values, inventory)
        for key in values:
            altered = deepcopy(values)
            altered[key]["outcome"] = "failure"
            with pytest.raises(ValueError):
                legacy.gate(job, "routine", altered, inventory)


def test_real_pytest_routine_partition_keeps_all_units_and_affected_native_without_repeating_early(
    tmp_path,
):
    """Synthetic execution-selection proof, not PostgreSQL compatibility evidence."""
    prefix = "import pytest\n"
    put(
        tmp_path,
        "tests/test_uti_v2_store.py",
        prefix + "@pytest.mark.postgres\ndef test_early(): pass\n",
    )
    put(
        tmp_path,
        "tests/test_postgres_integration.py",
        prefix + "@pytest.mark.postgres\ndef test_baseline(): pass\n",
    )
    put(
        tmp_path,
        "tests/test_affected.py",
        prefix + "@pytest.mark.postgres\ndef test_affected(): pass\n",
    )
    put(
        tmp_path,
        "tests/test_other.py",
        prefix
        + "@pytest.mark.postgres\ndef test_not_selected(): assert False\ndef test_unit(): pass\n",
    )
    early = tmp_path / "early.json"
    helper = """import json,sys,pytest\nfrom run_ci_tests import Partition\nfrom run_ci_routine import Routine\nphase=sys.argv[1]\nevidence=sys.argv[2]\np=Partition('focused') if phase=='focused' else Routine(json.load(open(evidence)), ['tests/test_affected.py'])\nr=int(pytest.main(['tests','-q'],plugins=[p]))\nif phase=='focused' and r==0: json.dump({'exit_code':0,'inventory':p.inventory},open(evidence,'x'))\nif phase!='focused': print(json.dumps(p.selection))\nraise SystemExit(r)\n"""
    put(tmp_path, "run.py", helper)
    import os

    env = {**os.environ, "PYTHONPATH": str(ROOT / "scripts")}
    first = subprocess.run(
        [sys.executable, "run.py", "focused", str(early)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert first.returncode == 0, first.stdout + first.stderr
    second = subprocess.run(
        [sys.executable, "run.py", "routine", str(early)],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    assert second.returncode == 0, second.stdout + second.stderr
    assert "3 passed" in second.stdout
    assert "tests/test_other.py::test_not_selected" in second.stdout
    selected = json.loads(second.stdout.strip().splitlines()[-1])
    assert selected["selected"] == [
        "tests/test_affected.py::test_affected",
        "tests/test_other.py::test_unit",
        "tests/test_postgres_integration.py::test_baseline",
    ]
    assert "tests/test_uti_v2_store.py::test_early" not in selected["selected"]
