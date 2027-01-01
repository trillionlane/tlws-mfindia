"""The verify workflow's jobs, triggers and additive image smokes, read from the current file."""

from pathlib import Path
import re


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/verify.yml"


def test_verify_manual_fallback_preserves_both_automatic_triggers():
    text = WORKFLOW.read_text()
    triggers = text.split("on:\n", 1)[1].split("\npermissions:\n", 1)[0]
    assert "  pull_request:\n    branches: [main]\n" in triggers
    assert "  push:\n    branches: [main]\n" in triggers
    assert "  workflow_dispatch:\n" in triggers


def test_manual_verify_has_no_elevated_permissions_or_live_credentials():
    text = WORKFLOW.read_text()
    permissions = text.split("\npermissions:\n", 1)[1].split("\nconcurrency:\n", 1)[0]
    assert permissions == "  contents: read\n"
    assert not re.search(r"\$\{\{\s*secrets(?:\.|\[)", text)
    for forbidden in ("id-token:", "write-all", "workflow_run:",
                      "repository_dispatch:"):
        assert forbidden not in text


def jobs():
    text = WORKFLOW.read_text()
    tests, images = text.split("  tests:\n", 1)[1].split("  verify:\n", 1)
    return text, tests, images


def test_existing_jobs_keep_both_mandatory_and_have_no_live_dsn():
    text, tests, images = jobs()
    assert "    name: Test, audit, and build\n" in images
    assert "    services:\n" in tests
    assert "MF_TEST_DSN:" in tests
    assert "services:" not in images and "MF_TEST_DSN:" not in images
    for forbidden in ("continue-on-error:", "strategy:", "matrix:", "timeout-minutes: 60"):
        assert forbidden not in text


def test_both_full_pg_partitions_and_native_restore_smoke_remain_mandatory():
    _, tests, images = jobs()
    assert "scripts/run_ci_tests.py focused" in tests
    assert "scripts/run_ci_tests.py remainder" in tests
    assert tests.index("scripts/run_ci_tests.py focused") < tests.index("scripts/run_ci_tests.py remainder")
    assert "uv run pip-audit" in tests
    assert "./scripts/scan_tracked_secrets.sh" in tests
    assert "docker build --build-arg" in images
    assert "--file Dockerfile.review-tools" in images
    assert "/app/scripts/smoke_clone_checkpoint.py" in images


def test_new_transport_smoke_executes_both_final_images_without_resource_flags():
    _, _, images = jobs()
    addition = images.split("      - name: Verify bounded certification input native exec in both images\n")[1]
    assert addition.count("/app/scripts/smoke_certification_input_transport.py") == 2
    assert '"$image" /app/scripts/smoke_certification_input_transport.py' in addition
    assert '"$tools_image" /app/scripts/smoke_certification_input_transport.py' in addition
    assert '"$image" /app/scripts/certify_amc_books_transport_dev.py --help' in addition
    for forbidden in ("--privileged", "--ulimit", "--memory", "--cpus", "|| true", "continue-on-error"):
        assert forbidden not in addition


def test_new_worker_smoke_checks_actual_packaged_program_and_git_without_dsn():
    _, _, images = jobs()
    smoke = images.split("      - name: Verify packaged read-only core plan worker binding\n")[1]
    assert "sha256sum scripts/diagnose_core_fund_plan_dev.py" in smoke
    assert '"$image" /app/scripts/diagnose_core_fund_plan_dev.py --help' in smoke
    assert 'runpy.run_path("/app/scripts/diagnose_core_fund_plan_dev.py")' in smoke
    assert 'DEPLOYMENT_GIT_SHA=$GITHUB_SHA' in smoke
    assert 'CORE_PLAN_PROGRAM_SHA256=$program_sha' in smoke
    assert 'w["worker_binding"](m,os.environ)' in smoke
    assert "mismatched image Git/program binding accepted" in smoke
    for forbidden in ("MFDATAINDIA_DSN", "gcloud", "--privileged", "--ulimit", "--memory", "--cpus", "|| true"):
        assert forbidden not in smoke


def test_permission_smoke_is_additive_both_images_and_binds_packaged_worker_spec_before_dsn():
    _, _, images = jobs()
    smoke = images.split("      - name: Verify packaged catalogue-permission worker and specification in both images\n")[1]
    assert 'for target in "$image" "$tools_image"' in smoke
    assert '/app/scripts/diagnose_core_permissions_dev.py --help' in smoke
    assert '/app/scripts/operate_core_permission_diagnostic_dev.py --help' in smoke
    assert '/app/scripts/smoke_core_permission_binding.py' in smoke
    assert 'DEPLOYMENT_GIT_SHA=$GITHUB_SHA' in smoke
    for forbidden in ("MFDATAINDIA_DSN", "gcloud", "--privileged", "--ulimit", "--memory", "--cpus", "|| true"):
        assert forbidden not in smoke


def test_metadata_smoke_additive_both_images_binds_program_spec_and_inventory_without_dsn():
    _, _, images = jobs()
    smoke = images.split("      - name: Verify packaged two-root metadata collector and specification in both images\n")[1]
    assert 'for target in "$image" "$tools_image"' in smoke
    for name in ("collect_core_access_metadata_dev.py --help", "operate_core_access_metadata_dev.py --help",
                 "smoke_core_access_metadata_binding.py"):
        assert "/app/scripts/" + name in smoke
    assert "DEPLOYMENT_GIT_SHA=$GITHUB_SHA" in smoke
    for forbidden in ("MFDATAINDIA_DSN", "gcloud", "--privileged", "--ulimit", "--memory", "--cpus", "|| true"):
        assert forbidden not in smoke


def test_successor_smoke_additive_both_actual_packages_rejects_consumed_identity_without_dsn():
    _, _, images = jobs()
    smoke = images.split("      - name: Verify packaged fixed successor metadata collector in both images\n")[1]
    assert 'for target in "$image" "$tools_image"' in smoke
    for name in ("collect_core_access_metadata_dev_v2.py --help", "operate_core_access_metadata_dev_v2.py --help",
                 "smoke_core_access_metadata_binding_v2.py"):
        assert "/app/scripts/" + name in smoke
    assert "DEPLOYMENT_GIT_SHA=$GITHUB_SHA" in smoke
    assert 'rollout_id="dev-core-aclmeta-261022a"' in smoke
    assert 'worker["worker_binding"](old,env)' in smoke
    assert "consumed identity admitted by successor worker" in smoke
    for forbidden in ("MFDATAINDIA_DSN", "gcloud", "--privileged", "--ulimit", "--memory", "--cpus", "|| true"):
        assert forbidden not in smoke
