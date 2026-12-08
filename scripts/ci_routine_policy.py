"""Bounded routine coverage; unknown, broad and boundary changes retain FULL."""

from __future__ import annotations

import ast
import json
from pathlib import Path

import ci_risk_policy as legacy

RULE = "mfdata-ci-routine-v1"
MAX_FILES = 24
MAX_LINES = 999
BOUNDARY_TESTS = frozenset({"tests/test_ro01_reader_policy_postgres.py"})
BOUNDARY_PREFIXES = (
    "src/mfdataindia/store/",
    "src/mfdataindia/review/",
    "src/mfdataindia/ingest/",
    "src/mfdataindia/jobs/",
    "src/mfdataindia/analytics/",
    "src/mfdataindia/nse/",
)
BOUNDARY_WORDS = (
    "policy",
    "schema",
    "allocation",
    "privilege",
    "security",
    "publication",
    "installer",
    "source_version",
    "source_revision",
    "identity",
    "controller",
    "operation",
    "publisher",
    "profile",
)


def eligible(path):
    if legacy.prose(path) or path in legacy.WEB:
        return True
    name = Path(path).stem
    if path.startswith("tests/test_") and path.endswith(".py"):
        return True
    return (
        path.startswith("src/mfdataindia/")
        and path.endswith(".py")
        and not path.startswith(BOUNDARY_PREFIXES)
        and name != "__init__"
        and not name.endswith("_store")
        and name != "store"
        and not any(word in name for word in BOUNDARY_WORDS)
    )


def affected_tests(paths, *, root):
    """Static transitive imports plus literal module/file references, never imports code.

    Every changed Python file must reach a collected test module. Unmapped paths
    fail back to FULL. All unit tests still run; this selects additional native
    modules beyond the always-required focused/native baseline.
    """
    entries = legacy.git("ls-files", "-z", "--", "src", "tests", root=root).decode().split("\0")
    files = sorted(path for path in entries if path.endswith(".py"))
    modules = {}
    for path in files:
        module = path.removeprefix("src/").removesuffix(".py").replace("/", ".")
        modules[module] = path
        if path.startswith("tests/"):
            modules[module.removeprefix("tests.")] = path
        if module.endswith(".__init__"):
            modules[module.removesuffix(".__init__")] = path
    dependencies = {}
    dynamic = set()
    for path in files:
        tree = ast.parse((root / path).read_text(), filename=path)
        found = set()
        for node in ast.walk(tree):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                prefix = node.module or ""
                if node.level:
                    parent = path.removeprefix("src/").split("/")[: -node.level]
                    prefix = ".".join([*parent, prefix]).rstrip(".")
                names = [prefix, *(prefix + "." + alias.name for alias in node.names)]
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                if node.value in files:
                    found.add(node.value)
                names = [node.value]
            if any(name.split(".", 1)[0] in {"importlib", "runpy"} for name in names):
                dynamic.add(path)
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in {"exec", "eval", "__import__"}
            ):
                dynamic.add(path)
            found.update(modules[name] for name in names if name in modules)
        dependencies[path] = found
    tests = {path for path in files if path.startswith("tests/test_")}
    if any(path in dynamic and path not in tests for path in paths):
        raise ValueError("dynamic source dependency requires full collection")
    selected = set()
    for changed in paths:
        if not changed.endswith(".py"):
            continue
        reached = {changed}
        while True:
            expanded = reached | {path for path, used in dependencies.items() if used & reached}
            if expanded == reached:
                break
            reached = expanded
        matches = reached & tests
        if not matches:
            raise ValueError("changed Python file has no mapped test module")
        selected.update(matches)
    # Keep every dynamic loader module itself. Test functions that dynamically
    # load a subject do not make unrelated consumers of other fixtures in that
    # file affected. Non-test dynamic helpers retain all dependent modules.
    selected.update(dynamic & tests)
    reached = {path for path in dynamic if path.startswith("tests/") and path not in tests}
    while True:
        expanded = reached | {path for path, used in dependencies.items() if used & reached}
        if expanded == reached:
            break
        reached = expanded
    selected.update(reached & tests)
    return sorted(selected)


def routine_plan(event_name, event, github_sha, *, root):
    original = legacy.plan(event_name, event, github_sha, root=root)
    if event_name == "workflow_dispatch":
        return original  # Explicit manual verification always exercises FULL.
    if event_name == "pull_request":
        if original["mode"] != "full":
            return original
        base, head = original["base"], original["head"]
    else:
        before = event.get("before")
        parents = (
            legacy.git("rev-list", "--parents", "-n", "1", github_sha, root=root).decode().split()
        )
        if len(parents) < 2 or before != parents[1]:
            return original  # Missing history/batched push retains FULL, never guesses.
        base, head = legacy.sha(before), github_sha
    changes = legacy.git(
        "diff", "--name-status", "--no-renames", "-z", base + "..." + head, "--", root=root
    )
    paths = legacy.changed_paths(changes)
    if (
        not paths
        or len(paths) > MAX_FILES
        or any(path in BOUNDARY_TESTS for path in paths)
        or not all(eligible(path) for path in paths)
        or any(status not in {b"A", b"M"} for status in changes.split(b"\0")[:-1:2])
    ):
        return original
    for commit in (base, head, github_sha):
        entries = legacy.git("ls-tree", "-z", commit, "--", *paths, root=root).split(b"\0")
        if any(not entry.startswith(b"100644 blob ") for entry in entries if entry):
            return original
    count = 0
    for row in (
        legacy.git("diff", "--numstat", "--no-renames", base + "..." + head, "--", root=root)
        .decode()
        .splitlines()
    ):
        added, removed, _ = row.split("\t", 2)
        if not added.isdecimal() or not removed.isdecimal():
            return original
        count += int(added) + int(removed)
    if count > MAX_LINES:
        return original
    try:
        modules = affected_tests(paths, root=root)
    except (OSError, SyntaxError, UnicodeError, ValueError):
        return original
    return {
        "version": 2,
        "event": event_name,
        "checkout": original["checkout"],
        "head": head,
        "base": base,
        "paths": paths,
        "mode": "routine",
        "rules": RULE,
        "test_modules": modules,
        "changed_lines": count,
    }


def validate_release_plan(plan, candidate):
    expected = {
        "version",
        "event",
        "checkout",
        "head",
        "base",
        "paths",
        "mode",
        "rules",
        "test_modules",
        "changed_lines",
    }
    if (
        set(plan) != expected
        or plan["version"] != 2
        or plan["event"] != "push"
        or plan["head"] != candidate
        or plan["checkout"] != candidate
        or plan["mode"] != "routine"
        or plan["rules"] != RULE
        or not isinstance(plan["paths"], list)
        or not 1 <= len(plan["paths"]) <= MAX_FILES
        or plan["paths"] != sorted(set(plan["paths"]))
        or not all(eligible(legacy.valid_path(path)) for path in plan["paths"])
        or type(plan["changed_lines"]) is not int
        or not 0 <= plan["changed_lines"] <= MAX_LINES
        or not isinstance(plan["test_modules"], list)
        or plan["test_modules"] != sorted(set(plan["test_modules"]))
        or any(
            not legacy.valid_path(path).startswith("tests/test_") or not path.endswith(".py")
            for path in plan["test_modules"]
        )
    ):
        raise ValueError("invalid routine release plan")
    legacy.sha(plan["base"])
    if plan["base"] == candidate or (
        any(p.endswith(".py") for p in plan["paths"]) and not plan["test_modules"]
    ):
        raise ValueError("routine plan lacks base or affected tests")


def require_routine_jobs(jobs):
    """Keep every image/audit/contract/lifecycle gate; permit one declared exclusion."""
    names = {"Plan CI coverage", "PostgreSQL tests, contracts, and audit", "Test, audit, and build"}
    if not isinstance(jobs, list) or len(jobs) != 3 or {j.get("name") for j in jobs} != names:
        raise ValueError("all distinct routine CI jobs required")
    inventory = json.loads(legacy.INVENTORY.read_text())
    for job in jobs:
        if job.get("status") != "completed" or job.get("conclusion") != "success":
            raise ValueError("routine CI jobs must succeed")
        steps = job.get("steps")
        if (
            not isinstance(steps, list)
            or not steps
            or len({s.get("name") for s in steps}) != len(steps)
        ):
            raise ValueError("complete unique routine steps required")
        label = job["name"]
        skipped = set()
        if label == "Plan CI coverage":
            required = {"Classify exact change", "CI plan: routine"}
        else:
            key = "tests" if label == "PostgreSQL tests, contracts, and audit" else "verify"
            required = {row["label"] for row in inventory[key]}
            required |= {"Validate CI plan", "Run reduced PR checks", "CI policy admitted: routine"}
            skipped = (
                {"Complete full test collection against PostgreSQL 18"}
                if key == "tests"
                else {"Run reduced PR checks"}
            )
        if not required <= {s["name"] for s in steps}:
            raise ValueError("missing routine step inventory")
        for step in steps:
            if step.get("status") != "completed" or step.get("conclusion") != (
                "skipped" if step["name"] in skipped else "success"
            ):
                raise ValueError("unexpected skipped or failed routine step")
    return {"policy": "routine", "full_native_acceptance": False, "required_steps": "PASS"}
