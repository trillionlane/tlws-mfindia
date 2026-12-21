"""Finite test-only inverse for the reviewed family latency and DEV config delta.

Older preservation tests compare their original parent bytes. This helper
restores only exact successor files to the admitted main parent before those
older tests run. It has no runtime or deployment authority.
"""

import hashlib
from functools import lru_cache
from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]
BASE = "b9d20f8a54ce66e3f3c8984185c4e28b9c7e6aa1"
# Each entry is (successor_sha256, admitted_parent_sha256). This closed list
# also covers the test-only historical adapters that invoke this inverse.
FILES = {
    ".github/workflows/deploy-dev.yml": ("15b1138701e313a893b072e75186d6617cec0dfe7b60ccb05bac467d329efcbe", "d3b707ecd9256bf95d2308cabc40167563f1e4ebb21dab5aa12fc502d6fc4d8f"),
    "scripts/private_read_invokers_dev.sh": ("ab340a70226294cfe6ef169b7e70af5f3159d4fac6db2a6cb9d1daa9822bbdae", "352796550b0bfa76769b0176b2eb8df57c57d9dfa55b9625c0775fb7538f128c"),
    "src/mfdataindia/api/queries.py": ("0fef48e7c783e657950b0c4fd713cdbe75d6ff53f6a3f51a9ad2b950435e8e09", "a435979fc4d5185b7e43e35507e5174c8ae1b9205d1706243caf75ab18af8443"),
    "tests/ci_manual_full_v2_preservation.py": ("2c01f2ba2884c81273aea349ae0a8580ca32569ad7f037ca44713f4837fe3a5a", "28b9ea598175954250a1c05b54a8c599083e7693550eb727e85517a9b3f5887f"),
    "tests/pypdf_patch_preservation.py": ("cc4314ee3dcb76502609bef70f60c6e932135a636c3d006945082ed72e66f74c", "f10e7995582d209d119f40b0441fb621ec72e48762b4f873f85ea789f15a0828"),
    "tests/tag_deploy_traffic_history.py": ("fab8b62fc6e246ff7a98f0900501837cdb6b057cc8e2c1474c9501b378572571", "4266a60a1b4923dd7ea15b044de4b619376b675a11cd604c01ab7337585c32d1"),
    "tests/test_manual_full_v2_preservation.py": ("63e4dc4618a3475c8b9c1e5c61055aec82a8a9ca1954da837799b3d57aa9db03", "ea5e03e11fc55c48ddef5d48d3e67541075a1dac99a688b2dc5066cb83653f7c"),
    "tests/test_paged_facts_scope.py": ("5a545dfce2b56affeae727b709ecde9999b5aef45b9480a6d8cebc3803be79e4", "dc872d4b560b44d5338d337a1ec2f98b3ca9ad0ee8b026460fe00490d677f706"),
    "tests/test_private_deployment.py": ("1150aa06b4630477246a5da7f606d0fb81e63ac4e25407b675126182f01132e9", "24ae5ac75b4b7baa41b798ea5701d2b38fcd22a4b222edd31ef506800d086732"),
    "tests/test_private_read_invokers.py": ("94060c86775bd1f4629114b793465cd4c047929803eccaf0ef9d5425115114d5", "7ec65b90af4fac99bd52f928b47e3ff7b610298341693da30143e50d241f27f6"),
}


@lru_cache(maxsize=32)
def _parent(name: str) -> bytes:
    raw = subprocess.check_output(["git", "show", f"{BASE}:{name}"], cwd=ROOT)
    assert hashlib.sha256(raw).hexdigest() == FILES[name][1], name
    return raw


def previous(path, data: bytes) -> bytes:
    assert type(data) is bytes
    try:
        name = Path(path).resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return data
    if name not in FILES:
        return data
    if hashlib.sha256(data).hexdigest() == FILES[name][0]:
        return _parent(name)
    return data
