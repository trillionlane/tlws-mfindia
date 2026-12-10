"""Source-only submission boundary: authentic API fakes, zero cloud/SQL transports."""

from copy import deepcopy
from datetime import timedelta
import json

import pytest

from test_fl03_release_package import inputs as fixture_inputs, plan_for, p
from fl03_fresh_evidence import packet_archive

inputs = fixture_inputs


def submit(inputs, observe_snapshot=None, observe_image=None):
    b, proof, image = inputs
    plan = plan_for(inputs)
    return p.submission_request(b, p.fingerprint(b), plan, image, proof,
        observe_snapshot=observe_snapshot or (lambda candidate: deepcopy(b)),
        observe_image=observe_image or (lambda: {k: image["observations"][0][k]
            for k in ("index_json", "platform_json", "config_json")}))


def test_fresh_main_success_has_full_source_tree_hashes_and_exact_captured_etag(inputs):
    b, proof, _ = inputs
    plan = plan_for(inputs)
    request = submit(inputs)
    assert plan["source_sha"] == proof.evidence()["source_sha"] == "a" * 40
    assert plan["source_tree"] == "e" * 40
    assert plan["candidate"] == "tlws-mf-data-dev-fl03-" + "a" * 16
    assert plan["packet_sha256"] == proof.evidence()["decision"]["packet_sha256"]
    assert plan["ci_plan_sha256"] == proof.evidence()["packet"]["ci_plan_binding"]
    assert request["body"]["etag"] == b["service"]["etag"]
    assert request["updateMask"] == "template"
    assert set(request) == {"resource", "updateMask", "body"}
    assert set(request["body"]) == {"name", "etag", "template"}
    assert request["body"]["template"]["revision"] == plan["candidate"]
    assert all(not x[1].endswith("/dispatches") for x in proof._api.calls)


def test_fresh_context_is_immutable_and_cannot_be_rehydrated_from_json(inputs):
    _, proof, _ = inputs
    with pytest.raises(p.ReleaseError, match="TRUSTED_CONSUMER_REQUIRED"):
        p.VerifiedMain(proof.evidence(), proof._api, object())
    with pytest.raises(p.ReleaseError, match="VERIFIED_EVIDENCE_IMMUTABLE"):
        proof._created = p.utcnow()
    copy = proof.evidence()
    copy["source_sha"] = "f" * 40
    assert proof.evidence()["source_sha"] == "a" * 40
    with pytest.raises(p.ReleaseError, match="TRUSTED_CONSUMER_REQUIRED"):
        p.age(json.loads(json.dumps(proof.evidence())))


@pytest.mark.parametrize("kind", ["push", "manual", "pr", "branch", "head", "workflow", "path",
    "repo", "attempt", "incomplete", "job", "artifact_origin", "archive_digest", "ci_plan", "checkout"])
def test_only_trusted_complete_exact_automatic_main_can_create_capability(inputs, kind):
    _, old, _ = inputs
    api = old._api
    if kind == "push":
        api.main_sha = "b" * 40  # main advanced after the previously admitted source
    elif kind in {"manual", "pr"}:
        api.run["event"] = "workflow_dispatch" if kind == "manual" else "pull_request"
    elif kind == "branch":
        api.run["head_branch"] = "feature"
    elif kind == "head":
        api.run["head_sha"] = "b" * 40
    elif kind == "workflow":
        api.run["workflow_id"] = api.attempt["workflow_id"] = 99
    elif kind == "path":
        api.run["path"] = ".github/workflows/other.yml"
    elif kind == "repo":
        api.run["repository"]["id"] = 1
    elif kind == "attempt":
        api.attempt["run_attempt"] = 1
    elif kind == "incomplete":
        api.jobs.pop()
    elif kind == "job":
        api.jobs[1]["conclusion"] = "failure"
    elif kind == "artifact_origin":
        api.artifact["archive_download_url"] = "https://example.invalid/attacker.zip"
    elif kind == "archive_digest":
        api.artifact["digest"] = "sha256:" + "0" * 64
    else:
        api.packet["ci_plan_binding" if kind == "ci_plan" else "checkout_sha"] = "0" * 64
        api.archive = packet_archive(api.packet)
        api.artifact["digest"] = "sha256:" + p.hashlib.sha256(api.archive).hexdigest()
    with pytest.raises(p.ReleaseError):
        p.verify_current_main(api, 123, 2)


@pytest.mark.parametrize("elapsed", [timedelta(hours=24, seconds=1), timedelta(seconds=-1)])
def test_original_admission_expiry_and_clock_reversal_fail_closed(inputs, monkeypatch, elapsed):
    _, proof, _ = inputs
    monkeypatch.setattr(p, "utcnow", lambda: proof._created + elapsed)
    with pytest.raises(p.ReleaseError, match="ADMISSION_EXPIRED"):
        submit(inputs)


def test_reconsuming_old_success_cannot_reset_authenticated_job_completion_age(inputs):
    _, proof, _ = inputs
    for job in proof._api.jobs:
        job["started_at"] = (p.utcnow() - timedelta(hours=26)).isoformat()
        job["completed_at"] = (p.utcnow() - timedelta(hours=25)).isoformat()
    with pytest.raises(p.ReleaseError, match="ADMISSION_EXPIRED"):
        p.verify_current_main(proof._api, 123, 2)


@pytest.mark.parametrize("field", ["source_sha", "source_tree", "candidate", "admission_sha256",
    "packet_sha256", "ci_plan_sha256", "image_binding_sha256", "build_evidence_sha256", "admitted_at", "etag"])
def test_plan_tampering_cannot_redefine_original_authorities(inputs, field):
    b, proof, image = inputs
    plan = plan_for(inputs)
    if field == "etag":
        plan["request_for_future_review"]["body"]["etag"] = "newer-etag"
    else:
        plan[field] = "substituted"
    with pytest.raises(p.ReleaseError, match="PLAN_BINDING_DIFFERS"):
        p.submission_request(b, p.fingerprint(b), plan, image, proof,
            observe_snapshot=lambda _: pytest.fail("must stop before observation"),
            observe_image=lambda: pytest.fail("must stop before image observation"))


@pytest.mark.parametrize("field", ["iam", "job", "other_jobs", "schedules", "database", "predecessor_image",
    "predecessor_revision", "evidence", "uid", "createTime", "url", "config", "traffic", "etag", "reconciling", "collision"])
def test_fresh_capture_drift_stops_even_with_unchanged_service_etag(inputs, field):
    b = inputs[0]
    observed = deepcopy(b)
    if field in {"uid", "createTime", "url"}:
        observed["service"][field] = "changed"
    elif field == "config":
        observed["service"]["futureConfig"]["keep"] = False
    elif field == "traffic":
        observed["service"]["traffic"][0]["tag"] = "changed"
    elif field == "etag":
        observed["service"]["etag"] = "newer-etag"
    elif field == "reconciling":
        observed["service"]["reconciling"] = True
    elif field == "collision":
        observed["candidate_lookup"]["http_status"] = 200
    elif field == "evidence":
        observed["unknown_evidence"] = {"changed": True}
    elif isinstance(observed[field], list):
        observed[field].append({"name": "changed"})
    else:
        observed[field]["unknown_field"] = "changed"
    if field != "etag":
        assert observed["service"]["etag"] == b["service"]["etag"]
    calls = []
    def observer(candidate):
        calls.append(candidate)
        return observed
    with pytest.raises(p.ReleaseError):
        submit(inputs, observer, lambda: pytest.fail("no registry read after preservation failure"))
    assert calls == [p.candidate_name(inputs[1].evidence()["source_sha"])]


@pytest.mark.parametrize("kind", ["missing", "partial", "wrong_parent", "omitted_job", "omitted_schedule", "db_missing"])
def test_full_baseline_contract_rejects_missing_or_incomplete_context(inputs, kind):
    b, proof, image = inputs
    if kind == "missing":
        b.pop("inventory_evidence")
    elif kind == "partial":
        b["inventory_evidence"]["jobs"]["response"]["nextPageToken"] = "more"
    elif kind == "wrong_parent":
        b["inventory_evidence"]["schedules"]["parent"] = "different-target"
    elif kind == "omitted_job":
        b["inventory_evidence"]["jobs"]["response"]["jobs"].pop()
    elif kind == "omitted_schedule":
        b["inventory_evidence"]["schedules"]["response"]["jobs"].clear()
    else:
        b["database"].pop("nav")
    with pytest.raises(p.ReleaseError):
        p.prepare(b, p.fingerprint(b), proof, image)


@pytest.mark.parametrize("kind", ["main", "tree", "expiry", "image", "build"])
def test_changes_between_planning_and_final_submission_are_not_retried(inputs, monkeypatch, kind):
    b, proof, image = inputs
    calls = []
    def snapshot(candidate):
        calls.append("snapshot")
        if kind == "main":
            proof._api.main_sha = "b" * 40
        elif kind == "tree":
            proof._api.tree = "f" * 40
        elif kind == "expiry":
            monkeypatch.setattr(p, "utcnow", lambda: proof._created + timedelta(hours=25))
        elif kind == "build":
            proof._api.build_logs[901] += b"\nchanged provider log evidence"
        return deepcopy(b)
    def registry():
        calls.append("registry")
        value = {k: image["observations"][0][k] for k in ("index_json", "platform_json", "config_json")}
        if kind == "image":
            value["index_json"] += "\n"
        return value
    with pytest.raises(p.ReleaseError):
        submit(inputs, snapshot, registry)
    assert calls == ["snapshot", "registry"]  # no retry/recovery/mutation callback exists


@pytest.mark.parametrize("kind", ["sha", "repo", "workflow", "manual_source", "attempt", "job_url", "job_id",
    "admission_step", "admission_log", "execute", "workflow_bytes", "digest"])
def test_image_provenance_requires_exact_successful_prepare_only_build(inputs, kind, monkeypatch):
    b, proof, image = inputs
    api = proof._api
    if kind == "sha":
        api.build_run["head_sha"] = "f" * 40
    elif kind == "repo":
        api.build_run["repository"]["id"] = 1
    elif kind == "workflow":
        api.build_run["workflow_id"] = 1
    elif kind == "manual_source":
        api.build_run["event"] = "push"
    elif kind == "attempt":
        api.build_attempt["run_attempt"] = 2
    elif kind == "job_url":
        api.build_jobs[0]["run_url"] = "wrong"
    elif kind == "job_id":
        api.build_jobs[1]["id"] = api.build_jobs[0]["id"]
    elif kind == "admission_step":
        api.build_jobs[0]["steps"].pop()
    elif kind == "admission_log":
        api.build_logs[900] = b'{"release_admitted":true,"candidate_sha":"other"}'
    elif kind == "execute":
        for step in api.build_jobs[1]["steps"]:
            if step["conclusion"] == "skipped":
                step["conclusion"] = "success"
                break
    elif kind == "workflow_bytes":
        monkeypatch.setattr(p, "BUILD_WORKFLOW_SHA256", "0" * 64)
    else:
        api.build_logs[901] = api.build_logs[901].replace(image["observations"][0]["manifest_digest"].encode(), b"sha256:" + b"0" * 64)
    with pytest.raises(p.ReleaseError):
        p.prepare(b, p.fingerprint(b), proof, image)


def test_original_baseline_hash_is_not_replaced_by_recapture(inputs):
    b, proof, image = inputs
    plan = plan_for(inputs)
    b["database"]["catalogue"]["version"] = 2
    with pytest.raises(p.ReleaseError, match="BASELINE_BINDING_DIFFERS"):
        p.submission_request(b, p.fingerprint(b), plan, image, proof,
            observe_snapshot=lambda _: pytest.fail("not reached"), observe_image=lambda: pytest.fail("not reached"))
