"""Real routine entrypoints and native selection on an isolated CI database."""

import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
import pytest

from test_ci_routine_policy import git, put

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.postgres


def test_real_cli_routine_plan_and_native_execution_without_remainder_or_repeated_early(
    pg_dsn, tmp_path
):
    if not pg_dsn:
        pytest.skip("MF_TEST_DSN not set")
    database = "ci_routine_" + uuid4().hex
    with psycopg.connect(pg_dsn, autocommit=True) as owner:
        owner.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
        try:
            target = make_conninfo(pg_dsn, dbname=database)
            with psycopg.connect(target) as conn:
                conn.execute("CREATE TABLE witness(phase text PRIMARY KEY)")
            for name in (
                "ci_risk_policy.py",
                "ci_routine_policy.py",
                "run_ci_tests.py",
                "run_ci_routine.py",
            ):
                put(tmp_path, "scripts/" + name, (ROOT / "scripts" / name).read_text())
            for name in (
                "CI_RISK_POLICY_PARENT_AUTHORITY_20261026.json",
                "CI_RISK_POLICY_STEP_INVENTORY_20261026.json",
            ):
                put(tmp_path, "docs/" + name, (ROOT / "docs" / name).read_text())
            for name in ("src/mfdataindia/__init__.py", "src/mfdataindia/enrichment/__init__.py"):
                put(tmp_path, name, "")
            put(tmp_path, "src/mfdataindia/enrichment/feature.py", "value = 1\n")
            common = (
                "import os,psycopg,pytest\n"
                "def witness(phase):\n"
                '    with psycopg.connect(os.environ["CI_ROUTINE_TEST_DSN"]) as c:\n'
                "        assert c.info.server_version >= 180000\n"
                '        c.execute("INSERT INTO witness VALUES (%s)",(phase,))\n'
            )
            put(
                tmp_path,
                "tests/test_uti_v2_store.py",
                common + '@pytest.mark.postgres\ndef test_early(): witness("early")\n',
            )
            put(
                tmp_path,
                "tests/test_postgres_integration.py",
                common + '@pytest.mark.postgres\ndef test_baseline(): witness("baseline")\n',
            )
            put(
                tmp_path,
                "tests/test_feature.py",
                common
                + 'from mfdataindia.enrichment import feature\n@pytest.mark.postgres\ndef test_feature():\n    assert feature.value == 2\n    witness("affected")\ndef test_unit(): assert feature.value == 2\n',
            )
            put(
                tmp_path,
                "tests/test_other.py",
                common + '@pytest.mark.postgres\ndef test_other(): witness("unrelated")\n',
            )
            git(tmp_path, "init", "-b", "main")
            git(tmp_path, "config", "user.name", "CI native fixture")
            git(tmp_path, "config", "user.email", "fixture@example.invalid")
            git(tmp_path, "add", ".")
            git(tmp_path, "commit", "-m", "base")
            base = git(tmp_path, "rev-parse", "HEAD")
            put(tmp_path, "src/mfdataindia/enrichment/feature.py", "value = 2\n")
            git(tmp_path, "add", ".")
            git(tmp_path, "commit", "-m", "bounded leaf change")
            head = git(tmp_path, "rev-parse", "HEAD")
            event = tmp_path / "event.json"
            event.write_text(json.dumps({"ref": "refs/heads/main", "before": base, "after": head}))
            early, receipt = tmp_path / "early.json", tmp_path / "routine.json"
            env = {
                **os.environ,
                "PYTHONPATH": str(tmp_path / "src"),
                "CI_ROUTINE_TEST_DSN": target,
                "GITHUB_EVENT_NAME": "push",
                "GITHUB_EVENT_PATH": str(event),
                "GITHUB_SHA": head,
                "GITHUB_OUTPUT": str(tmp_path / "github-output"),
            }

            def execute(*args):
                result = subprocess.run(
                    [sys.executable, *args],
                    cwd=tmp_path,
                    env=env,
                    capture_output=True,
                    text=True,
                    timeout=60,
                )
                assert result.returncode == 0, "synthetic native entrypoint failed"
                return result.stdout

            planned = json.loads(execute("scripts/ci_risk_policy.py", "plan"))
            assert planned["ci_policy"]["mode"] == "routine"
            env.update(CI_MODE="routine", CI_PLAN_RESULT="success", CI_BINDING=planned["binding"])
            execute("scripts/run_ci_tests.py", "focused", "--evidence", str(early))
            execute(
                "scripts/run_ci_routine.py",
                "--early-evidence",
                str(early),
                "--evidence",
                str(receipt),
            )
            value = json.loads(receipt.read_text())
            assert value["full_native_acceptance"] is False
            assert value["selection"]["excluded_native"] == ["tests/test_other.py::test_other"]
            with psycopg.connect(target) as conn:
                assert conn.execute("SELECT phase FROM witness ORDER BY phase").fetchall() == [
                    ("affected",),
                    ("baseline",),
                    ("early",),
                ]
            print(
                "CI routine native: actual Git plan/CLI, early once, affected/baseline SQL once, unrelated SQL zero; full remainder not executed",
                flush=True,
            )
        finally:
            owner.execute(sql.SQL("DROP DATABASE {}").format(sql.Identifier(database)))
