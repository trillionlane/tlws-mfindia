"""Finite test-only inverse for four reviewed routine CI-policy edits."""

import hashlib
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
BASE = "a1d31f3a70a4a0d8d43b921451010a7f92fd6da3"
FILES = {
    ".github/workflows/verify.yml": (
        "7377eef8d7b428c04705c537f26cbaae679a83df244fa8f986c7a37100a37383",
        "2b58c4c87aa99240a38d6b6e2a564933742be99255db68dd79c003e054f84e34",
    ),
    "scripts/ci_risk_policy.py": (
        "7b79f04bb521addeb854cd8b8509b8155293fa97289776817d7510d783ec49a7",
        "8bf237edc0b95ec1851192bac15d572a0eb30937defa8d5dbe4355a5fb169ade",
    ),
    "scripts/release_admission.py": (
        "484ec82f87c246c92cddd7bf1ab060b0ea199757236e38d9c97b3e1a9d147109",
        "744110548c3ba4d1651aa4e6323e4350c22ce6d4abf4642c7901aafdfd01db79",
    ),
    "tests/test_ci_risk_policy.py": (
        "fc7341b0cef04cdc91a7022df692ce781641e99ac49df6dc5f2395e31aa7665f",
        "73d637e1fc32345718237e70da18b0eaf0f430866905b01b51468c5be2e08b2d",
    ),
}


def previous(name, data):
    pair = FILES.get(name)
    if pair is None or hashlib.sha256(data).hexdigest() != pair[0]:
        return data
    original = subprocess.check_output(["git", "show", BASE + ":" + name], cwd=ROOT)
    assert hashlib.sha256(original).hexdigest() == pair[1], name
    return original
