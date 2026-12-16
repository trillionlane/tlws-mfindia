"""Closed-profile classification, evidence-loss and exact preservation boundaries."""

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

import ci_routine_policy as routine
import run_ci_routine as runner
import ci_routine_preservation as preservation
from test_ci_risk_policy import git_at, pr_event
import ci_risk_policy as policy

ROOT = Path(__file__).resolve().parents[1]


def historical_bytes(name):
    """Assert the original reviewed v1 policy through the exact successor inverse."""
    from ci_standard_preservation import previous

    return previous(name, (ROOT / name).read_bytes())
SOURCE = "src/fixture/read.py"
CODE = b"""def read(conn, limit):
    require(limit > 0)
    rows = conn.execute('SELECT id FROM fixture LIMIT %s', (limit,))
    value = len(rows)
    return {'count': value}
"""


@pytest.fixture
def repository(tmp_path):
    git_at(tmp_path, "init", "-b", "main")
    git_at(tmp_path, "config", "user.email", "fixture@example.invalid")
    git_at(tmp_path, "config", "user.name", "Policy fixture")
    for name in routine.AUTHORITY:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"unchanged trusted base authority\n")
    (tmp_path / SOURCE).parent.mkdir(parents=True)
    (tmp_path / SOURCE).write_bytes(CODE)
    roster = {
        "version": 1,
        "scope": "PR_ONLY_NO_RELEASE",
        "python_minor": [3, 12],
        "profiles": [
            {
                "id": "fixture_read",
                "source": SOURCE,
                "functions": ["read"],
                "protected_sha256": routine.protected(CODE, ["read"]),
                "tests": ["tests/test_read.py"],
                "native": ["tests/test_read.py"],
            }
        ],
    }
    (tmp_path / routine.ROSTER).write_text(json.dumps(roster))
    test = tmp_path / "tests/test_read.py"
    test.parent.mkdir()
    test.write_text("def test_read():\n    assert True\n")
    git_at(tmp_path, "add", ".")
    git_at(tmp_path, "commit", "-m", "base")
    return tmp_path, git_at(tmp_path, "rev-parse", "HEAD")


def changed(root, raw):
    (root / SOURCE).write_bytes(raw)
    git_at(root, "add", ".")
    git_at(root, "commit", "-m", "candidate")
    return git_at(root, "rev-parse", "HEAD")


def test_exact_base_profile_allows_only_bounded_computation_and_binds_objects(repository):
    root, base = repository
    head = changed(root, CODE.replace(b"len(rows)", b"len(rows) + 0"))
    plan = policy.plan("pull_request", pr_event(base, head), head, root=root)
    assert plan["mode"] == "targeted" and plan["routine"]["id"] == "fixture_read"
    evidence = plan["routine"]
    assert evidence["policy_base"] == base and evidence["scope"] == "PR_ONLY_NO_RELEASE"
    assert evidence["head_tree"] == git_at(root, "rev-parse", head + "^{tree}")
    assert len(evidence["diff_sha256"]) == len(evidence["dependency_tree_sha256"]) == 64
    assert (
        evidence["changed_objects"][0]["checkout_blob"]
        == hashlib.sha256((root / SOURCE).read_bytes()).hexdigest()
    )
    for event in ("push", "workflow_dispatch"):
        payload = {"ref": "refs/heads/main", "after": head}
        assert policy.plan(event, payload, head, root=root)["mode"] == "full"


@pytest.mark.parametrize(
    "bad",
    [
        "guard",
        "guard_context",
        "param_rebind",
        "attribute_write",
        "test_body",
        "sql",
        "identity",
        "import",
        "new_call",
        "schema",
        "mixed",
        "test_enrollment",
        "roster",
        "selector",
        "delete",
        "add",
        "symlink",
        "executable",
        "dirty",
    ],
)
def test_unknown_mixed_security_identity_and_policy_changes_force_full(repository, bad):
    root, base = repository
    raw = CODE.replace(b"len(rows)", b"len(rows)+0")
    if bad == "guard":
        raw = raw.replace(b"require(limit > 0)", b"require(True)")
    elif bad == "guard_context":
        raw = raw.replace(b"    require(limit > 0)", b"    if False:\n        require(limit > 0)")
    elif bad == "param_rebind":
        raw = raw.replace(b"value = len(rows)", b"limit = len(rows)")
    elif bad == "attribute_write":
        raw = raw.replace(b"value = len(rows)", b"conn.execute = len(rows)")
    elif bad == "sql":
        raw = raw.replace(b"SELECT id", b"SELECT private_id")
    elif bad == "identity":
        raw = raw.replace(b"{'count': value}", b"{'amfi_code': value}")
    elif bad == "import":
        raw = b"import os\n" + raw
    elif bad == "new_call":
        raw = raw.replace(b"len(rows)", b"eval(rows)")
    (root / SOURCE).write_bytes(raw)
    if bad in ("schema", "mixed", "add"):
        path = root / ("sql/new.sql" if bad == "schema" else "docs/unknown.md")
        path.parent.mkdir(exist_ok=True)
        path.write_text("unknown")
    elif bad == "test_body":
        (root / "tests/test_read.py").write_text("def test_read():\n    return\n")
    elif bad == "test_enrollment":
        (root / "tests/test_read.py").write_text("def test_other():\n    assert True\n")
    elif bad == "roster":
        path = root / routine.ROSTER
        doc = json.loads(path.read_text())
        doc["version"] = 2
        path.write_text(json.dumps(doc))
    elif bad == "selector":
        (root / "scripts/ci_risk_policy.py").write_text("candidate policy")
    elif bad == "delete":
        (root / "tests/test_read.py").unlink()
    elif bad == "symlink":
        (root / SOURCE).unlink()
        (root / SOURCE).symlink_to("/no/external/authority")
    elif bad == "executable":
        (root / SOURCE).chmod(0o755)
    git_at(root, "add", ".")
    git_at(root, "commit", "-m", "candidate")
    head = git_at(root, "rev-parse", "HEAD")
    if bad == "dirty":
        (root / SOURCE).write_bytes(CODE + b"# dirty\n")
    assert policy.plan("pull_request", pr_event(base, head), head, root=root)["mode"] == "full"


@pytest.mark.parametrize(
    "profile", json.loads((ROOT / routine.ROSTER).read_text())["profiles"], ids=lambda p: p["id"]
)
def test_actual_closed_profiles_and_required_native_roster_are_pinned(profile):
    source = (ROOT / profile["source"]).read_bytes()
    assert routine.protected(source, profile["functions"]) == profile["protected_sha256"]
    assert set(profile["native"]) <= set(profile["tests"])
    assert all((ROOT / path).is_file() for path in profile["tests"])
    assert "tests/test_ro01_reader_policy_postgres.py" in profile["native"]
    assert profile["source"].startswith("src/mfdataindia/")


def item(node, native):
    return SimpleNamespace(
        nodeid=node, get_closest_marker=lambda name: object() if native else None
    )


def test_complete_module_selection_exposes_every_omission_and_requires_real_native():
    items = [
        item("tests/a.py::test_sql", True),
        item("tests/a.py::test_unit", False),
        item("tests/b.py::test_other", True),
    ]
    rows = [
        {
            "id": i.nodeid,
            "module": i.nodeid.split("::")[0],
            "native": i.get_closest_marker("postgres") is not None,
        }
        for i in items
    ]
    omitted = []
    config = SimpleNamespace(
        hook=SimpleNamespace(pytest_deselected=lambda items: omitted.extend(items))
    )
    plugin = runner.Selection(rows, ["tests/a.py"], ["tests/a.py"])
    plugin.pytest_collection_modifyitems(config, items)
    assert plugin.selected == ["tests/a.py::test_sql", "tests/a.py::test_unit"]
    assert plugin.omitted == ["tests/b.py::test_other"] and len(omitted) == 1
    for node in plugin.selected:
        for when in ("setup", "call", "teardown"):
            plugin.pytest_runtest_logreport(
                SimpleNamespace(nodeid=node, when=when, outcome="passed")
            )
    assert plugin.completed()
    plugin.reports[plugin.selected[0]]["call"] = "skipped"
    assert not plugin.completed()
    del plugin.reports[plugin.selected[0]]
    assert not plugin.completed()


@pytest.mark.parametrize("bad", ["changed", "duplicate", "missing_module", "missing_native"])
def test_collection_unknowns_never_emit_success(bad):
    rows = [{"id": "tests/a.py::test_sql", "module": "tests/a.py", "native": True}]
    plugin = runner.Selection(rows, ["tests/a.py"], ["tests/a.py"])
    items = [item("tests/a.py::test_sql", True)]
    if bad == "changed":
        items[0] = item("tests/a.py::test_changed", True)
    elif bad == "duplicate":
        items *= 2
    elif bad == "missing_module":
        plugin.modules = frozenset({"tests/missing.py"})
    elif bad == "missing_native":
        plugin.native = frozenset({"tests/b.py"})
    config = SimpleNamespace(hook=SimpleNamespace(pytest_deselected=lambda **_: None))
    with pytest.raises(pytest.UsageError):
        plugin.pytest_collection_modifyitems(config, items)
    assert not plugin.completed()


@pytest.mark.parametrize("name", sorted(preservation.PLAN["recipes"]))
@pytest.mark.parametrize("mutation", ["exact", "append", "drop", "duplicate", "substitute"])
def test_exact_forward_inverse_preserves_old_whole_bytes_and_rejects_tamper(name, mutation):
    raw = (ROOT / name).read_bytes()
    if mutation == "append":
        raw += b"\n# unapproved"
    elif mutation == "drop":
        raw = raw[1:]
    elif mutation == "duplicate":
        raw += raw
    elif mutation == "substitute":
        raw = bytes([raw[0] ^ 1]) + raw[1:]
    if mutation != "exact":
        with pytest.raises(AssertionError):
            preservation.previous(name, raw)
    else:
        restored = preservation.previous(name, raw)
        assert (
            hashlib.sha256(restored).hexdigest() == preservation.PLAN["recipes"][name]["old_sha256"]
        )
        assert preservation.previous(name, restored) == restored


def test_historical_artifact_retention_and_full_release_remain_explicit():
    wf = yaml.load(historical_bytes(".github/workflows/verify.yml").decode(), Loader=yaml.BaseLoader)
    by_id = {s.get("id"): s for s in wf["jobs"]["tests"]["steps"]}
    assert by_id["coverage"]["uses"] == "actions/upload-artifact@v4"
    assert by_id["coverage"]["if"] == "${{ always() }}"
    assert by_id["coverage"]["with"]["if-no-files-found"] == "error"
    assert (
        by_id["original_5"]["if"]
        == by_id["original_6"]["if"]
        == "${{ needs.plan.outputs.mode == 'full' }}"
    )
    assert policy.classify(["scripts/ci_risk_policy.py", routine.ROSTER]) == "full"
    assert historical_bytes("scripts/release_admission.py") == policy.git(
        "show", preservation.PLAN["base"] + ":scripts/release_admission.py"
    )


def test_a_later_pass_cannot_hide_a_skipped_native_subtest():
    plugin = runner.Selection()
    plugin.selected = ["tests/a.py::test_sql"]
    for when in ("setup", "call", "teardown"):
        plugin.pytest_runtest_logreport(
            SimpleNamespace(nodeid=plugin.selected[0], when=when, outcome="passed")
        )
    assert plugin.completed()
    plugin.pytest_runtest_logreport(
        SimpleNamespace(nodeid=plugin.selected[0], when="call", outcome="skipped")
    )
    plugin.pytest_runtest_logreport(
        SimpleNamespace(nodeid=plugin.selected[0], when="call", outcome="passed")
    )
    assert not plugin.completed() and plugin.nonpassing_reports[0]["outcome"] == "skipped"


def test_policy_document_is_never_prose_only_and_artifact_paths_are_exact():
    assert policy.classify(["docs/CI_ROUTINE_NATIVE_PR_PROFILES.md"]) == "full"
    wf = yaml.load(historical_bytes(".github/workflows/verify.yml").decode(), Loader=yaml.BaseLoader)
    step = next(s for s in wf["jobs"]["tests"]["steps"] if s.get("id") == "coverage")
    paths = step["with"]["path"].splitlines()
    assert len(paths) == 3 and all("*" not in path for path in paths)
    assert all("${{ github.run_id }}-${{ github.run_attempt }}" in path for path in paths)


@pytest.mark.parametrize("legacy", [False, True])
def test_historical_trusted_plan_bootstrap_ignores_candidate_self_enrollment(tmp_path, legacy):
    import os
    import subprocess
    import sys

    root = tmp_path / "repo"
    root.mkdir()
    git_at(root, "init", "-b", "main")
    git_at(root, "config", "user.name", "Trusted policy fixture")
    git_at(root, "config", "user.email", "fixture@example.invalid")
    for name in (*routine.AUTHORITY, "docs/CI_RISK_POLICY_PARENT_AUTHORITY_20261026.json"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        if legacy and name == "scripts/ci_routine_policy.py":
            continue
        data = historical_bytes(name)
        if legacy and name == "scripts/ci_risk_policy.py":
            data = policy.git("show", preservation.PLAN["base"] + ":" + name)
        path.write_bytes(data)
    git_at(root, "add", ".")
    git_at(root, "commit", "-m", "trusted reviewed base")
    base = git_at(root, "rev-parse", "HEAD")
    (root / "scripts/ci_risk_policy.py").write_text(
        "raise SystemExit('CANDIDATE_CLASSIFIER_EXECUTED')\n"
    )
    (root / "scripts/ci_routine_policy.py").write_text(
        "raise SystemExit('CANDIDATE_PROFILE_EXECUTED')\n"
    )
    (root / "json.py").write_text("raise SystemExit('CANDIDATE_STDLIB_SHADOW_EXECUTED')\n")
    git_at(root, "add", ".")
    git_at(root, "commit", "-m", "attempt self enrollment")
    head = git_at(root, "rev-parse", "HEAD")
    event, output = tmp_path / "event.json", tmp_path / "github-output"
    event.write_text(json.dumps(pr_event(base, head)))
    wf = yaml.load(historical_bytes(".github/workflows/verify.yml").decode(), Loader=yaml.BaseLoader)
    shell = next(step for step in wf["jobs"]["plan"]["steps"] if step.get("id") == "classify")[
        "run"
    ]
    assert shell.startswith("python -I - <<'PY'\n") and shell.endswith("PY\n")
    code = shell.split("\n", 1)[1].rsplit("\nPY", 1)[0]
    result = subprocess.run(
        [sys.executable, "-I", "-c", code],
        cwd=root,
        env=dict(
            os.environ,
            GITHUB_EVENT_NAME="pull_request",
            GITHUB_EVENT_PATH=str(event),
            GITHUB_SHA=head,
            GITHUB_OUTPUT=str(output),
        ),
        capture_output=True,
        text=True,
        timeout=30,
        check=True,
    )
    value = json.loads(result.stdout)
    assert value["ci_policy"]["mode"] == "full"
    assert "mode=full" in output.read_text()
    assert "CANDIDATE_" not in result.stderr


def test_ignored_worktree_executable_mode_cannot_get_routine_profile(repository):
    root, base = repository
    head = changed(root, CODE.replace(b"len(rows)", b"len(rows)+0"))
    git_at(root, "config", "core.filemode", "false")
    (root / SOURCE).chmod(0o755)
    assert git_at(root, "status", "--porcelain") == ""
    assert policy.plan("pull_request", pr_event(base, head), head, root=root)["mode"] == "full"


@pytest.mark.parametrize(
    "entry", ["traffic", "source_native", "dataset", "dev_compat", "ro03", "ro02"]
)
@pytest.mark.parametrize("mutation", ["exact", "append", "drop", "duplicate", "substitute"])
def test_ci_inverse_precedes_every_existing_history_entry(entry, mutation):
    from tag_deploy_traffic_history import previous as traffic
    from dataset_source_history import previous as dataset, source_native_previous
    from dev_reader_compatibility_history import previous as dev_compat
    from ro03_historical_source import previous as ro03
    from ro02_historical_source import previous as ro02

    callback = {
        "traffic": traffic,
        "source_native": source_native_previous,
        "dataset": dataset,
        "dev_compat": dev_compat,
        "ro03": ro03,
        "ro02": ro02,
    }[entry]
    path = ROOT / ".github/workflows/verify.yml"
    raw = path.read_bytes()
    if mutation == "exact":
        old = policy.git("show", preservation.PLAN["base"] + ":.github/workflows/verify.yml")
        assert callback(path, raw) == callback(path, old)
        return
    if mutation == "append":
        raw += b"\n# UNAPPROVED"
    elif mutation == "drop":
        raw = raw[:-1]
    elif mutation == "duplicate":
        raw += raw
    else:
        raw = bytes([raw[0] ^ 1]) + raw[1:]
    with pytest.raises(AssertionError):
        callback(path, raw)
