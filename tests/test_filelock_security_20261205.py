"""One-package audit remediation; retained PDF policies and runtime stay separate."""

import subprocess
import sys

from filelock import FileLock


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
