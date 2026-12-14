"""Provider-free checks for the prepare-image-only installed worker receipt."""

import hashlib
import json
import os
from pathlib import Path
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/rollout-verified-review-dev.yml"
SOURCE = ROOT / "src/mfdataindia/enrichment/factsheet_targeted_worker.py"
REPO = "asia-south1-docker.pkg.dev/trillionlane-dev/tlws-mf-data-dev/mfdataindia"
DIGEST = REPO + "@sha256:" + "a" * 64
COMMIT = "6a1486ba0bd08963e5d693bc7f3f32da764db51b"


def step_script():
    lines = WORKFLOW.read_text().splitlines()
    start = lines.index("      - name: Verify installed targeted worker in published app image")
    assert lines[start + 1] == "        if: inputs.operation == 'prepare-image'"
    assert lines[start + 2] == "        run: |"
    end = next(i for i in range(start + 3, len(lines)) if lines[i].startswith("      - name:"))
    body = lines[start + 3 : end]
    assert body and all(line.startswith("          ") for line in body)
    script = "\n".join(line[10:] for line in body) + "\n"
    assert subprocess.run(["bash", "-n"], input=script, text=True, capture_output=True).returncode == 0
    return script


FAKE_DOCKER = """#!/usr/bin/env python3
import hashlib, json, os, pathlib, sys
args = sys.argv[1:]
with open(os.environ['FAKE_DOCKER_LOG'], 'a', encoding='utf-8') as out:
    out.write(json.dumps(args) + '\\n')
repo = 'asia-south1-docker.pkg.dev/trillionlane-dev/tlws-mf-data-dev/mfdataindia'
digest = repo + '@sha256:' + 'a' * 64
mode = os.environ.get('FAKE_DOCKER_MODE', 'good')
if args[:2] == ['image', 'inspect'] and ':review-' in args[2]:
    rows = [] if mode == 'missing_digest' else [digest]
    if mode == 'ambiguous_digest': rows.append(digest)
    if mode == 'wrong_repository': rows = ['wrong/repository@sha256:' + 'a' * 64]
    print(json.dumps(rows))
elif args[:2] == ['image', 'inspect'] and args[2] == digest:
    if mode == 'missing_local_digest': sys.exit(2)
elif args[0] == 'run':
    if mode == 'run_failure': sys.exit(3)
    source = pathlib.Path(os.environ['FAKE_SOURCE']).read_bytes()
    sha = hashlib.sha256(source).hexdigest()
    if mode == 'wrong_hash': sha = '0' * 64
    size = len(source) + (1 if mode == 'wrong_length' else 0)
    print(json.dumps({'path': '/app/.venv/lib/python3.12/site-packages/mfdataindia/enrichment/factsheet_targeted_worker.py', 'sha256': sha, 'bytes': size}))
else:
    sys.exit(4)
"""


def run_step(tmp_path, mode="good"):
    fakebin = tmp_path / "bin"
    fakebin.mkdir()
    docker = fakebin / "docker"
    docker.write_text(FAKE_DOCKER)
    docker.chmod(0o755)
    summary = tmp_path / "summary.txt"
    log = tmp_path / "docker-calls.jsonl"
    env = dict(os.environ)
    env.update(
        PATH=str(fakebin) + os.pathsep + env["PATH"],
        RELEASE_CANDIDATE_SHA=COMMIT,
        GITHUB_STEP_SUMMARY=str(summary),
        FAKE_SOURCE=str(SOURCE),
        FAKE_DOCKER_LOG=str(log),
        FAKE_DOCKER_MODE=mode,
    )
    result = subprocess.run(["bash", "-c", step_script()], cwd=ROOT, env=env, text=True, capture_output=True)
    calls = [json.loads(row) for row in log.read_text().splitlines()]
    return result, calls, summary


def test_published_digest_worker_matches_admitted_source(tmp_path):
    result, calls, summary = run_step(tmp_path)
    assert result.returncode == 0, result.stderr
    assert len(calls) == 3
    assert calls[0][:3] == ["image", "inspect", REPO + ":review-" + COMMIT]
    assert calls[1][:3] == ["image", "inspect", DIGEST]
    run = calls[2]
    assert run[0] == "run" and DIGEST in run
    for required in ("--pull=never", "--network=none", "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges"):
        assert required in run
    assert run[run.index("--entrypoint") + 1] == "/app/.venv/bin/python"
    assert "-I" in run and "-c" in run and "import mfdataindia" not in run[-1]
    receipt = json.loads(summary.read_text())
    assert receipt == {
        "source_commit": COMMIT,
        "app_digest": DIGEST,
        "worker_sha256": hashlib.sha256(SOURCE.read_bytes()).hexdigest(),
        "worker_bytes": SOURCE.stat().st_size,
        "installed_matches_source": True,
    }
    assert result.stdout.strip() == summary.read_text().strip()


@pytest.mark.parametrize(
    ("mode", "run_count"),
    [
        ("missing_digest", 0),
        ("ambiguous_digest", 0),
        ("wrong_repository", 0),
        ("missing_local_digest", 0),
        ("run_failure", 1),
        ("wrong_hash", 1),
        ("wrong_length", 1),
    ],
)
def test_missing_or_different_published_worker_fails_closed(tmp_path, mode, run_count):
    result, calls, summary = run_step(tmp_path, mode)
    assert result.returncode != 0
    assert sum(call[0] == "run" for call in calls) == run_count
    assert not summary.exists() or not summary.read_text()


def test_execute_branch_remains_isolated_from_image_verification():
    text = WORKFLOW.read_text()
    assert text.count("Verify installed targeted worker in published app image") == 1
    assert "      - name: Start pinned Cloud SQL proxy for approved source only\n        if: inputs.operation == 'execute'" in text
    assert "      - name: Execute bounded restored-clone, installation and certification stages\n        if: inputs.operation == 'execute'" in text
    script = step_script()
    assert "gcloud" not in script and "cloud-sql" not in script
    assert "RunJob" not in script and "generateContent" not in script


def test_current_pin_and_exact_historical_inverse():
    from prepare_fl03_release import BUILD_WORKFLOW_SHA256
    from ro03_historical_source import previous as historical_previous
    from vertex_image_hash_history import previous as image_hash_previous

    current = WORKFLOW.read_bytes()
    old = subprocess.check_output(["git", "show", f"{COMMIT}:.github/workflows/rollout-verified-review-dev.yml"], cwd=ROOT)
    assert hashlib.sha256(current).hexdigest() == BUILD_WORKFLOW_SHA256
    assert hashlib.sha256(old).hexdigest() != BUILD_WORKFLOW_SHA256
    assert image_hash_previous(WORKFLOW, current) == old
    assert historical_previous(WORKFLOW, current) == historical_previous(WORKFLOW, old)
    for changed in (current + b"\n# tamper", current[:-1], current + current):
        with pytest.raises(AssertionError):
            historical_previous(WORKFLOW, changed)


def test_history_hook_restores_only_exact_known_complete_file():
    from dataset_source_history import previous as dataset_previous
    from vertex_image_hash_history import previous as image_hash_previous

    path = ROOT / "tests/dataset_source_history.py"
    current = path.read_bytes()
    old = subprocess.check_output(["git", "show", f"{COMMIT}:tests/dataset_source_history.py"], cwd=ROOT)
    assert image_hash_previous(path, current) == old
    assert dataset_previous(path, current) == dataset_previous(path, old)
    with pytest.raises(AssertionError):
        dataset_previous(path, current + b"\n# tamper")
