"""Real disposable PostgreSQL guard for the focused runner; no live transport."""

import pytest
import run_ci_routine as runner
from test_nav_family_continuity_postgres import nav_store as fixture_store

nav_store = fixture_store
pytestmark = pytest.mark.postgres


def test_focused_runner_observes_real_postgres18_and_preserves_catalogue(nav_store):
    with nav_store.connect() as conn:
        before = conn.execute("SELECT count(*) FROM mf.funds").fetchone()
    proof = runner.postgres_identity()
    assert 180000 <= proof["version_num"] < 190000
    with nav_store.connect() as conn:
        assert conn.execute("SELECT count(*) FROM mf.funds").fetchone() == before


def test_focused_child_executes_real_native_and_exposes_omissions(nav_store, tmp_path):
    import json
    import subprocess
    import sys
    from pathlib import Path

    tests = tmp_path / "tests"
    tests.mkdir()
    (tmp_path / "pyproject.toml").write_text(
        '[tool.pytest.ini_options]\nmarkers = ["postgres: disposable native"]\n'
    )
    selected = tests / "test_selected.py"
    selected.write_text(
        "import os, psycopg, pytest\n"
        "pytestmark = pytest.mark.postgres\n"
        "def test_sql():\n"
        "    with psycopg.connect(os.environ['MF_TEST_DSN']) as conn:\n"
        "        assert int(conn.execute('SHOW server_version_num').fetchone()[0]) >= 180000\n"
        "def test_unit():\n"
        "    assert True\n"
    )
    (tests / "test_omitted.py").write_text(
        "def test_must_not_run():\n    raise AssertionError('not selected')\n"
    )
    script = Path(runner.__file__).resolve()
    inventory, spec, output = (
        tmp_path / name for name in ("inventory.json", "spec.json", "execution.json")
    )
    subprocess.run(
        [
            sys.executable,
            str(script),
            "collect",
            "--root",
            str(tmp_path),
            "--output",
            str(inventory),
        ],
        check=True,
        timeout=30,
        capture_output=True,
    )
    spec.write_text(
        json.dumps(
            {
                "id": "native_protocol_fixture",
                "tests": ["tests/test_selected.py"],
                "native": ["tests/test_selected.py"],
            }
        )
    )
    args = [
        sys.executable,
        str(script),
        "execute",
        "--root",
        str(tmp_path),
        "--inventory",
        str(inventory),
        "--spec",
        str(spec),
    ]
    subprocess.run([*args, "--output", str(output)], check=True, timeout=30, capture_output=True)
    receipt = json.loads(output.read_bytes())
    assert receipt["complete"] is True and receipt["postgres"]["version_num"] >= 180000
    assert len(receipt["selected"]) == 2 and len(receipt["omitted"]) == 1
    assert receipt["omitted"][0]["id"] == "tests/test_omitted.py::test_must_not_run"
    selected.write_text(
        selected.read_text().replace("assert True", "pytest.skip('deliberate native skip')")
    )
    failed = tmp_path / "failed.json"
    result = subprocess.run([*args, "--output", str(failed)], timeout=30, capture_output=True)
    assert result.returncode != 0 and json.loads(failed.read_bytes())["complete"] is False
