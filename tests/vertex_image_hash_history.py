"""Exact test-only inverse for the reviewed targeted-worker image verification."""

import hashlib
from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]
BASE = "6a1486ba0bd08963e5d693bc7f3f32da764db51b"
WORKFLOW = ".github/workflows/rollout-verified-review-dev.yml"
DATASET_HOOK = "tests/dataset_source_history.py"
PINS = {
    WORKFLOW: (
        "8a383e4239a9b9dfd99d5b0836d7accc4594d229e90aa70cff6ba0ebf572624d",
        "8f2c881ca778707ebde7f4c78fcf7e1399c9b3c4f10583d41e0ea5db17a9e8fc",
    ),
    DATASET_HOOK: (
        "be7b681b52d6d9e69034f11cb2abb247f94d64107312e4b56615145e24d5cc18",
        "bbc1d11da1009349bcb8b166eccefa82aa9ffb598e6ec0570c5d4729c9e5eab4",
    ),
}
START = b"      - name: Verify installed targeted worker in published app image\n"
END = b"      - name: Start pinned Cloud SQL proxy for approved source only\n"


def previous(path, data):
    """Restore only the two exact complete files introduced by this migration."""
    assert type(data) is bytes
    try:
        name = Path(path).resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return data
    pins = PINS.get(name)
    if pins is None:
        return data
    digest = hashlib.sha256(data).hexdigest()
    if digest == pins[1]:
        return data
    if digest != pins[0]:
        if name == DATASET_HOOK:
            raise AssertionError(name)
        return data  # The existing historical chain rejects unknown complete files.
    old = subprocess.check_output(["git", "show", f"{BASE}:{name}"], cwd=ROOT)
    assert hashlib.sha256(old).hexdigest() == pins[1], name
    if name == WORKFLOW:
        assert data.count(START) == data.count(END) == 1, name
        start = data.index(START)
        end = data.index(END, start)
        assert data[:start] + data[end:] == old, name
    else:
        assert data.replace(
            b"from vertex_image_hash_history import previous as image_hash_previous\n", b""
        ).replace(b"    data = image_hash_previous(path, data)\n", b"") == old, name
    return old
