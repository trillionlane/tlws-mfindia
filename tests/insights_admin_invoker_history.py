"""Restore only the reviewed Insights Admin edits for historical tests."""

from functools import lru_cache
import hashlib
from pathlib import Path
import subprocess

from ci_routine_preservation import previous as routine_previous

ROOT = Path(__file__).resolve().parents[1]
BASE = "ee42ded52674a0851ac27458ec820c7d33e172e6"
FILES = {
    "docs/API_PERFORMANCE.md": (
        "15d31ebea29219ede383d3d8cc670640f69e3c9a2de6ba5a24d765b9453302fb",
        "d93ec772e0be2b23ecfe7b4830b3ea213a17059d8e055b36abcaacce9205405c",
    ),
    "docs/DEPLOYMENT.md": (
        "d0f52dd837e3e27e80faf833f25de9bab16b494d36a1bc775c48923a7b0692e3",
        "49f6a6ecbe9004f5935050bfbefeddc8b90a5ff4de73b5bedbd161ca71e3d700",
    ),
    "scripts/private_read_invokers_dev.sh": (
        "150976ff6f29b4287e9fc8f4ea9853aaa5b1321d30e2cdec2d68a1484efbf809",
        "c06a06c27370fe425c11aae9009fa7e25c332a9aa8a517fb29f4054aefb22fb6",
    ),
    "tests/dataset_source_history.py": (
        "bbc1d11da1009349bcb8b166eccefa82aa9ffb598e6ec0570c5d4729c9e5eab4",
        "0d3ceb0d4041fc4323ccbac2d0e5714d32822af82f47866afdb37d08db8c772c",
    ),
    "tests/tag_deploy_traffic_history.py": (
        "10e9b82a80dc5aecb5b94066ecc8f4513990d4a86d0e1459d51a83ad7be4f9d5",
        "431ecd4d2dda94d5dc2127fcd4d1f983fd5a1dbd9967462788085a751fb78209",
    ),
    "tests/test_private_read_invokers.py": (
        "3b86c08475f7c6f39dfd86b6b26d02dfa83835efc9c5f73e5f81372a0c0e437c",
        "b7ca081ccde5db15dd298d382883df40a772ce390738a1de0b72033f6acda4bf",
    ),
}

# Two exact current dependency files only. Preserve every historical pin and
# recipe, then let the existing predecessor chain run. Never runtime authority.
# Keep the reference on MAIN ancestry; squash merges discard PR-only parents.
FILELOCK_BASE = "dd6e71c606089b94a4d0ebb95464c760bbf8cc98"
FILELOCK_FILES = {
    "uv.lock": (
        "8e301cf64125793fc4644aca548c824c4bab94f82262aba79752688f83697343",
        "2d043415e945fbdfcad39660232f61b445f468d6dde8a7b23feb3e17515d5101",
    ),
    "tests/test_dependency_security_20261024.py": (
        "91dbe9f321c5e69121d9117038c132ca828f6bcb5d83edd8be911fbd713739fe",
        "1e7dc2e2679c745587ca738b7a5b75af7440f4488f0726ad29e5a0cac4f589c3",
    ),
}


@lru_cache(maxsize=len(FILES))
def _original_bytes(name):
    return subprocess.check_output(["git", "show", f"{BASE}:{name}"], cwd=ROOT)


def previous(name, data):
    # The current CI layer must be removed before any older source-native layer.
    data = routine_previous(name, data)
    dependency = FILELOCK_FILES.get(name)
    if dependency is not None and hashlib.sha256(data).hexdigest() == dependency[0]:
        data = subprocess.check_output(["git", "show", f"{FILELOCK_BASE}:{name}"], cwd=ROOT)
        assert hashlib.sha256(data).hexdigest() == dependency[1], name
    hashes = FILES.get(name)
    if hashes is None or hashlib.sha256(data).hexdigest() != hashes[0]:
        return data
    old = _original_bytes(name)
    assert hashlib.sha256(old).hexdigest() == hashes[1], name
    return old
