"""The current family path has one exact test-only predecessor mapping."""

import hashlib
from pathlib import Path
import subprocess

from pypdf72_source_history import previous


ROOT = Path(__file__).resolve().parents[1]
PATH = ROOT / "src/mfdataindia/api/app.py"
PARENT = "dc3281a013ce8cc3939b48e76ce8c255ef269047"
CURRENT_SHA = "0578a0e87b2abb08d1ed6419a7fd8acb31a38617e561e5fe1f7478b0b37fffb9"
PARENT_SHA = "81771e184fd1f8f9d1ddc32e701698726fdad6254aca73b0f785034595fbe652"


def test_exact_family_api_predecessor_and_tamper_stop():
    current = PATH.read_bytes()
    parent = subprocess.check_output(["git", "show", f"{PARENT}:src/mfdataindia/api/app.py"], cwd=ROOT)
    assert hashlib.sha256(current).hexdigest() == CURRENT_SHA
    assert hashlib.sha256(parent).hexdigest() == PARENT_SHA
    assert previous(PATH, current) == parent
    changed = current + b"\n# unreviewed change\n"
    assert previous(PATH, changed) == changed
