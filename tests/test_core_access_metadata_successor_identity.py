"""Successor identity is disjoint from the consumed attempt; provider-free."""
from copy import deepcopy
import hashlib
from pathlib import Path

import pytest

from mfdataindia.review import core_access_metadata_controller as old
from mfdataindia.review import core_access_metadata_controller_v2 as core
from mfdataindia.review.core_access_metadata_backend_v2 import metadata_arguments
from test_core_access_metadata_controller import approval as old_approval
from test_core_access_metadata_controller_v2 import approval, FakeBackend, NAMESPACE
from test_core_access_metadata_collector_v2 import binding_fixture, worker

ROOT = Path(__file__).resolve().parents[1]


def test_new_identity_job_root_and_global_start_are_disjoint_from_consumed_attempt():
    assert core.IDENTITY == "dev-core-aclmeta-261024b"
    assert core.NAME == "mf-core-access-metadata-261024b"
    assert core.START.name == core.NAME + "-controller-start.json"
    assert core.START != old.START
    assert core.WORKER == "scripts/collect_core_access_metadata_dev_v2.py"
    assert core.WORKER_SHA == hashlib.sha256((ROOT / core.WORKER).read_bytes()).hexdigest()
    assert core.SPEC_SHA == hashlib.sha256(Path(core.permission.__file__).read_bytes()).hexdigest()
    assert approval().root.endswith("mf-core-access-metadata-20261024-aBc123")


def test_old_and_new_approval_profiles_cannot_authorize_each_other():
    with pytest.raises(ValueError):
        core.Approval.model_validate(old_approval().model_dump(mode="json"))
    with pytest.raises(ValueError):
        old.Approval.model_validate(approval().model_dump(mode="json"))
    with pytest.raises(ValueError):
        approval(root=str(old.ARTIFACTS / "mf-core-access-metadata-20261022-aBc123"))


@pytest.mark.parametrize("kind,name", [("job", old.NAME), ("jobIAM", old.NAME),
                                      ("execution", old.NAME + "-abcde"), ("logs", old.NAME + "-abcde")])
def test_successor_adapter_cannot_target_consumed_job_or_execution(kind, name):
    with pytest.raises(ValueError):
        metadata_arguments(kind, name)
    assert "--job=" + core.NAME in metadata_arguments("executions")


def test_successor_worker_rejects_old_identity_before_dsn(monkeypatch):
    manifest, env = binding_fixture()
    manifest.rollout_id = old.IDENTITY
    monkeypatch.setattr(worker.Manifest, "model_validate_json", lambda _: manifest)
    monkeypatch.setattr(worker, "pinned_dsn", lambda *_: pytest.fail("DSN reached"))
    monkeypatch.setattr(worker.sys, "argv", ["worker"])
    monkeypatch.setenv("REVIEW_MANIFEST", "{}")
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    with pytest.raises(worker.ProbeFailure, match="binding:ValueError"):
        worker.main()


def test_successor_created_job_cannot_accept_old_parent_metadata():
    a = approval()
    b = FakeBackend(a)
    job = b.job()
    job["metadata"]["name"] = old.NAME
    with pytest.raises(ValueError):
        core.deployed(job, core.inputs(a), namespace=NAMESPACE)


def test_relabelled_old_certificate_cannot_pass_successor_binding():
    a = approval()
    b = FakeBackend(a)
    certificate = b.certificate(core.NAME + "-abcde")
    modified = deepcopy(certificate)
    modified["manifest_hash"] = old_approval().manifest.seal
    with pytest.raises(ValueError):
        core.validate_result(a, modified)
