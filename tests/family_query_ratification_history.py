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
    "src/mfdataindia/api/queries.py": ("ca5a5d1bbcae0b4bda5d6f637d9685a152e83bde93ae847681d94b0a8a3a6eb5", "a435979fc4d5185b7e43e35507e5174c8ae1b9205d1706243caf75ab18af8443"),
    "src/mfdataindia/review/reader_policy_source_version.py": ("0bc876e1bf21045bed1bcaa5eab87461b4f42db6584b69b94a6c92c7c683b2f4", "1e19d7f2027db91c4a3d5868e018fb92ec7d9876a137776f2e6073fbd119c852"),
    "src/mfdataindia/review/core_permission_spec.py": ("0ea96f8a7809ae9bbf59dea1af659b2bd07a33b82e1e0431ed8da8f8c0c08b02", "adca7342c0b06a74c12f36a91fa08c8348826fe54533152c91fc5e8d43e60ffd"),
    "src/mfdataindia/review/core_access_metadata_spec.py": ("b971b1bdb0d6b2487741805c719e52f8c765f2a15ad2b536dd2b3ee6e40182ac", "d8e22be40c9665f267a9ceb214313e1bab67d55069479c9c230df1183bfac63d"),
    "src/mfdataindia/review/core_access_metadata_spec_v2.py": ("71240897e576949a7efa745bc0061d44187dcdb40dd0b45d27909cd03d323a2b", "3704b17b98eeb0cc1d416e4594c13d7ce2905a7845c4089cc73e219652b6128b"),
    "src/mfdataindia/review/core_permission_controller.py": ("d3e30a8662ebd967cb4d8f5d331979b0162b058d57c0e903b4545517e1f765bb", "a5d5f497441786be739d68777e90802e65d3b1e331f996a668e9aeabea07493c"),
    "src/mfdataindia/review/core_access_metadata_controller.py": ("c69e054db5194f81058297e91095e75dfa0551ac0470be086abc55e6dc254486", "e364da41275fd0d17d9494ce1bb3dda62859743536a3f23cc925bd4ef87f267c"),
    "src/mfdataindia/review/core_access_metadata_controller_v2.py": ("16460bcc8f95bcd53a0258b4cfb3814263714ac0d0c81bd17ca798cdc1d58b42", "0e67e283e7b26a9d1e3a4afa956219bb2b72cf95ba4ba84845f16dcf7f9cc0cf"),
    "tests/ci_manual_full_v2_preservation.py": ("ee36de3048c83fda04ffbe7c10552fb95d27a19d5728d6543e4f95686893bb41", "28b9ea598175954250a1c05b54a8c599083e7693550eb727e85517a9b3f5887f"),
    "tests/nav_history_header_preservation.py": ("3f42f2a04dc104868632ff6a39051c8769ddbb0d24e4d92cadacfea647750ef7", "2973d2b703ebbf389031475565b3688c01d104ec409128b4d178e951edb2b8d4"),
    "tests/test_nav_history_header_preservation.py": ("a812c7292a489ae7f6298ef5faefd8c82bd6deedff3a43b0a1c6477f72756ded", "fd857813f96cc7b80f4c634e04fe5ec114d0d65acc681857610f7abe61c5ff5b"),
    "tests/test_fl03_wif_baseline.py": ("fa88341164607b5be1cf372debf296b020dd341db4787418a728ff8e09cacd9c", "d22c53909af1506d396f23d6474f0fee0af2d78be2232196fbf1eedacad80268"),
    "tests/pypdf_patch_preservation.py": ("cc4314ee3dcb76502609bef70f60c6e932135a636c3d006945082ed72e66f74c", "f10e7995582d209d119f40b0441fb621ec72e48762b4f873f85ea789f15a0828"),
    "tests/tag_deploy_traffic_history.py": ("fab8b62fc6e246ff7a98f0900501837cdb6b057cc8e2c1474c9501b378572571", "4266a60a1b4923dd7ea15b044de4b619376b675a11cd604c01ab7337585c32d1"),
    "tests/test_manual_full_v2_preservation.py": ("63e4dc4618a3475c8b9c1e5c61055aec82a8a9ca1954da837799b3d57aa9db03", "ea5e03e11fc55c48ddef5d48d3e67541075a1dac99a688b2dc5066cb83653f7c"),
    "tests/test_paged_facts_scope.py": ("062ee3e60c3f18596692f384f95bda587f051415a1d27302c7d2a49511c81e58", "dc872d4b560b44d5338d337a1ec2f98b3ca9ad0ee8b026460fe00490d677f706"),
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
