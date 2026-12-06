"""One-package audit remediation; retained PDF policies and runtime stay separate."""

from importlib.metadata import version
import hashlib
from pathlib import Path
import subprocess
import sys
import tomllib

from filelock import FileLock

ROOT = Path(__file__).resolve().parents[1]
BASE = "504139d9466976ea34f82c86c45626dc3a1d5a38"


def test_only_filelock_distribution_changes_and_all_other_pins_are_preserved():
    old = tomllib.loads(subprocess.check_output(["git", "show", BASE + ":uv.lock"], cwd=ROOT).decode())
    new = tomllib.loads((ROOT / "uv.lock").read_text())
    old_packages = {p["name"]: p for p in old.pop("package")}
    new_packages = {p["name"]: p for p in new.pop("package")}
    before, after = old_packages.pop("filelock"), new_packages.pop("filelock")
    assert old == new and old_packages == new_packages
    assert before["version"] == "4.2.1"
    assert after["version"] == version("filelock") == "4.3.3"
    assert before["source"] == after["source"] == {"registry": "https://pypi.org/simple"}
    assert "dependencies" not in before and "dependencies" not in after
    assert after["sdist"]["hash"] == "sha256:91d2427a74e2a5e78a1c94fc348dc8803b5f3f64dc5d6e6bab10bad29278650f"
    assert [p["hash"] for p in after["wheels"]] == ["sha256:a03c1dac54ffe24bd0e8478b37aa19d8f89186a9ccc90e2acac88ad809deb3b3"]
    assert (ROOT / "pyproject.toml").read_bytes() == subprocess.check_output(
        ["git", "show", BASE + ":pyproject.toml"], cwd=ROOT
    )


def test_auditor_filecache_round_trip_and_replacement_across_instances(tmp_path):
    from cachecontrol.caches import FileCache

    first, second = FileCache(str(tmp_path)), FileCache(str(tmp_path))
    key = "https://example.invalid/synthetic-advisory"
    assert first.get(key) is None
    first.set(key, b"synthetic-v1")
    assert second.get(key) == b"synthetic-v1"
    second.set(key, b"synthetic-v2")
    assert first.get(key) == b"synthetic-v2"
    first.delete(key)
    assert second.get(key) is None


def test_dependency_history_is_exact_finite_and_never_accepts_tampered_bytes(tmp_path):
    from insights_admin_invoker_history import FILELOCK_BASE, FILELOCK_FILES, previous

    assert FILELOCK_BASE == BASE
    assert set(FILELOCK_FILES) == {"uv.lock", "tests/test_dependency_security_20261024.py"}
    for name, (current_hash, old_hash) in FILELOCK_FILES.items():
        current = (ROOT / name).read_bytes()
        old = subprocess.check_output(["git", "show", BASE + ":" + name], cwd=ROOT)
        assert hashlib.sha256(current).hexdigest() == current_hash
        assert hashlib.sha256(old).hexdigest() == old_hash
        assert previous(name, current) == old
        assert previous(name, old) == old
        for raw in (current + b"\n# tamper", current[:-1], current + current):
            assert previous(name, raw) is raw
    assert previous(str(tmp_path / "uv.lock"), b"unlisted") == b"unlisted"
    assert previous("README.md", b"unlisted") == b"unlisted"


def test_native_lock_excludes_another_process_and_can_be_reacquired(tmp_path):
    path = tmp_path / "synthetic.lock"
    code = """import sys
from filelock import FileLock, Timeout
try:
    with FileLock(sys.argv[1]).acquire(timeout=0):
        print('acquired')
except Timeout:
    print('held')
"""

    def attempt():
        return subprocess.run(
            [sys.executable, "-c", code, str(path)], capture_output=True, timeout=5, check=True
        ).stdout.strip()

    with FileLock(path):
        assert attempt() == b"held"
    assert attempt() == b"acquired"
