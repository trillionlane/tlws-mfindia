"""Offline FL-03 stage planning and preservation checks. No cloud transport.

Output is source-review material, never permission to submit a mutation. Actual
admission/registry observations must come from the established trusted consumer
and authenticated resolver; this module does not authenticate caller files.
"""

import argparse
import base64
import os
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import re

import release_admission as release
import fl03_jobs_inventory as jobs_inventory
import fl03_scheduler_inventory as scheduler_inventory

# Historical aliases retained only for the separately versioned legacy collector/client.
# Fresh planning below NEVER selects a candidate from these constants.
SOURCE = "f3beae5771d4849f89db5f8ef8255e7383011355"
VERIFY_RUN = 48591503243
SERVICE = "projects/trillionlane-dev/locations/asia-south1/services/tlws-mf-data-dev"
JOB = "projects/trillionlane-dev/locations/asia-south1/jobs/tlws-mf-data-private-smoke-dev"
RUNTIME = "tlws-mf-data-runtime-dev@trillionlane-dev.iam.gserviceaccount.com"
REGISTRY = "asia-south1-docker.pkg.dev/trillionlane-dev/tlws-mf-data-dev/mfdataindia"
CANDIDATE = "tlws-mf-data-dev-fl03-f3beae57"
PREDECESSOR = "tlws-mf-data-dev-timeout300-261208a"
CURRENT_SOURCE = "af00e745111d878e3f59954eb93d780dd6df70c9"
CURRENT_IMAGE = (
    REGISTRY + "@sha256:0ea5153a034d5423e9297542aabba6f0b9be658e1d8a370fa7eac38bcf4e7686"
)
CURRENT_TEMPLATE_IMAGE = (
    REGISTRY
    + "@sha256:77c04232ae6fcd2f870f9f06287fe46a90731b8ccd2c08007e3c25e608ec5b6a"
)
CURRENT_CONFIG_DIGEST = "sha256:b3b89044cedff1b6bba4ff99a75d2eb22e5abf909f4b5adab756f205dc7d6a0d"
REVISION = "TRAFFIC_TARGET_ALLOCATION_TYPE_REVISION"
CONTRACT_HASH = "44b6734f7c5837bc2c92aec989a003dbe74a8ed2022a57c91d10a44586d5685a"
# Only this resource's explicitly generated post-stage outputs may differ.
# Identity (uid/createTime/name), URLs, config, traffic, IAM and evidence stay exact.
SERVICE_AFTER_OUTPUTS = frozenset({
    "generation", "observedGeneration", "updateTime", "latestReadyRevision",
    "latestCreatedRevision", "terminalCondition", "conditions", "reconciling", "etag",
})



class ReleaseError(ValueError):
    pass


def require(value, code):
    if not value:
        raise ReleaseError(code)


def fingerprint(value):
    return hashlib.sha256(
        json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def digest(value):
    return isinstance(value, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", value) is not None


def config(value):
    return {k: v for k, v in value.items() if k not in SERVICE_AFTER_OUTPUTS}


def allocations(rows):
    require(isinstance(rows, list) and rows, "FL03_TRAFFIC_UNAVAILABLE")
    require(all(x.get("type") == REVISION for x in rows), "FL03_TRAFFIC_POLICY_DIFFERS")
    return sorted(
        (x["revision"].rsplit("/", 1)[-1], x.get("tag", ""), x.get("percent", 0)) for x in rows
    )


def validate_predecessor(snapshot):
    template = snapshot["service"]["template"]
    revision = snapshot["predecessor_revision"]
    require(
        template["containers"][0]["image"] == CURRENT_TEMPLATE_IMAGE
        and revision["name"] == SERVICE + "/revisions/" + PREDECESSOR
        and revision["containers"][0]["image"] == CURRENT_IMAGE
        and len(revision["containerStatuses"]) == 1
        and revision["containerStatuses"][0]["name"] == revision["containers"][0]["name"]
        and revision["containerStatuses"][0]["imageDigest"] == CURRENT_IMAGE
        and any(c["type"] == "Ready" and c.get("state") == "CONDITION_SUCCEEDED"
                for c in revision["conditions"]),
        "FL03_PREDECESSOR_IMAGE_OR_READY_DIFFERS",
    )
    # The requested index and resolved platform remain separate exact pins.
    # Verify ORIGINAL OCI bytes: canonicalizing JSON would change their digest.
    evidence = snapshot["predecessor_image"]
    documents = {}
    for key, pin in (
        ("index_json", CURRENT_TEMPLATE_IMAGE.rsplit("@", 1)[1]),
        ("platform_json", CURRENT_IMAGE.rsplit("@", 1)[1]),
        ("config_json", CURRENT_CONFIG_DIGEST),
    ):
        raw = evidence[key]
        require(isinstance(raw, str) and len(raw.encode()) <= 1024 * 1024,
                "FL03_PREDECESSOR_DOCUMENT_BOUND")
        require("sha256:" + hashlib.sha256(raw.encode()).hexdigest() == pin,
                "FL03_PREDECESSOR_DOCUMENT_DIGEST_DIFFERS")
        documents[key] = json.loads(raw)
    index, platform, image_config = (
        documents[k] for k in ("index_json", "platform_json", "config_json")
    )
    require(index.get("schemaVersion") == 2
            and index.get("mediaType") == "application/vnd.oci.image.index.v1+json"
            and platform.get("schemaVersion") == 2
            and platform.get("mediaType") == "application/vnd.oci.image.manifest.v1+json",
            "FL03_PREDECESSOR_MANIFEST_TYPE_DIFFERS")
    candidates = [d for d in index["manifests"]
                  if d.get("platform", {}).get("os") == "linux"
                  and d.get("platform", {}).get("architecture") == "amd64"]
    require(len(candidates) == 1
            and candidates[0]["digest"] == CURRENT_IMAGE.rsplit("@", 1)[1]
            and candidates[0]["mediaType"] == platform["mediaType"]
            and candidates[0]["size"] == len(evidence["platform_json"].encode())
            and platform["config"]["mediaType"] == "application/vnd.oci.image.config.v1+json"
            and platform["config"]["digest"] == CURRENT_CONFIG_DIGEST
            and platform["config"]["size"] == len(evidence["config_json"].encode())
            and image_config.get("os") == "linux"
            and image_config.get("architecture") == "amd64"
            and image_config["config"]["Labels"]["org.opencontainers.image.revision"] == CURRENT_SOURCE,
            "FL03_PREDECESSOR_MANIFEST_CHAIN_DIFFERS")
    require(len(revision["containers"]) == len(template["containers"]) == 1,
            "FL03_PREDECESSOR_CONFIGURATION_DIFFERS")
    require(
        {k: v for k, v in template["containers"][0].items() if k != "image"}
        == {k: v for k, v in revision["containers"][0].items() if k != "image"},
        "FL03_PREDECESSOR_CONFIGURATION_DIFFERS",
    )
    for key, value in template.items():
        if key in {"revision", "containers"}:
            continue
        if key in {"labels", "annotations"}:
            require(all(revision.get(key, {}).get(k) == v for k, v in value.items()),
                    "FL03_PREDECESSOR_CONFIGURATION_DIFFERS")
        else:
            require(revision.get(key) == value, "FL03_PREDECESSOR_CONFIGURATION_DIFFERS")


def validate_snapshot(snapshot, candidate):
    service, iam, job = snapshot["service"], snapshot["iam"], snapshot["job"]
    require(service["name"] == SERVICE and service.get("etag")
            and {"uid", "generation", "observedGeneration", "createTime", "latestReadyRevision",
                 "latestCreatedRevision", "terminalCondition"} <= service.keys()
            and service["generation"] == service["observedGeneration"]
            and service["terminalCondition"].get("state") == "CONDITION_SUCCEEDED",
            "FL03_TARGET_DIFFERS")
    require(not service.get("reconciling"), "FL03_SERVICE_NOT_SETTLED")
    require(
        service.get("ingress") == "INGRESS_TRAFFIC_INTERNAL_ONLY"
        and not service.get("invokerIamDisabled", False),
        "FL03_AUTH_BOUNDARY_DIFFERS",
    )
    require(
        allocations(service["traffic"]) == allocations(service["trafficStatuses"]),
        "FL03_TRAFFIC_NOT_SETTLED",
    )
    serving = [x for x in service["traffic"] if x.get("percent", 0)]
    require(
        len(serving) == 1 and serving[0]["percent"] == 100,
        "FL03_TRAFFIC_POLICY_DIFFERS",
    )
    template = service["template"]
    require(
        template["revision"].rsplit("/", 1)[-1] == serving[0]["revision"].rsplit("/", 1)[-1],
        "FL03_TEMPLATE_IS_NOT_SERVING_REVISION",
    )
    require(
        serving[0]["revision"].rsplit("/", 1)[-1] == PREDECESSOR
        and template["containers"][0]["image"] == CURRENT_TEMPLATE_IMAGE,
        "FL03_PREDECESSOR_DRIFT",
    )
    validate_runtime(template)
    validate_predecessor(snapshot)
    require(
        next(
            e["value"]
            for e in template["containers"][0]["env"]
            if e["name"] == "DEPLOYMENT_GIT_SHA"
        )
        == CURRENT_SOURCE,
        "FL03_PREDECESSOR_DRIFT",
    )
    require(iam.get("etag"), "FL03_IAM_BASELINE_MISSING")
    bindings = iam["bindings"]
    require(
        not any(
            m in {"allUsers", "allAuthenticatedUsers"}
            for b in bindings
            for m in b.get("members", [])
        ),
        "FL03_PUBLIC_INVOKER",
    )
    require(
        any(
            b["role"] == "roles/run.invoker"
            and not b.get("condition")
            and "serviceAccount:" + RUNTIME in b.get("members", [])
            for b in bindings
        ),
        "FL03_EXISTING_INVOKER_MISSING",
    )
    require(job.get("uid") and job.get("etag") and job.get("generation"), "FL03_JOB_BASELINE_MISSING")
    task = job["template"]["template"]
    require(
        job["name"] == JOB
        and job["template"]["taskCount"] == 1
        and task.get("maxRetries", 0) == 0
        and task["timeout"] == "120s"
        and task["serviceAccount"] == RUNTIME,
        "FL03_READBACK_JOB_DIFFERS",
    )
    require(
        task["containers"][0]["command"] == ["/app/.venv/bin/python"]
        and len(task["containers"]) == 1,
        "FL03_READBACK_JOB_DIFFERS",
    )
    require(
        isinstance(snapshot["database"], dict) and snapshot["database"],
        "FL03_DATABASE_BASELINE_MISSING",
    )
    require(
        isinstance(snapshot["schedules"], list) and snapshot["schedules"],
        "FL03_SCHEDULE_BASELINE_MISSING",
    )
    require(
        isinstance(snapshot["other_jobs"], list) and snapshot["other_jobs"],
        "FL03_JOB_BASELINE_MISSING",
    )
    parent = SERVICE.rsplit("/services/", 1)[0]
    require(isinstance(snapshot.get("inventory_evidence"), dict)
            and {"jobs", "schedules"} <= snapshot["inventory_evidence"].keys(),
            "FL03_INVENTORY_INCOMPLETE")
    for key, listed, response_key in (("jobs", snapshot["other_jobs"], "jobs"),
                                      ("schedules", snapshot["schedules"], "jobs")):
        inventory = snapshot["inventory_evidence"][key]
        if key == "jobs" and ("format" in inventory or "pages" in inventory):
            try:
                rows = jobs_inventory.validate(inventory)
            except jobs_inventory.InventoryError as exc:
                raise ReleaseError(str(exc)) from None
            response = {}  # Derived rows, never a fabricated original envelope.
        elif key == "schedules" and ("format" in inventory or "pages" in inventory):
            try:
                rows = scheduler_inventory.validate(inventory)
            except scheduler_inventory.InventoryError as exc:
                raise ReleaseError(str(exc)) from None
            response = {}
        else:
            response = inventory["response"]
            rows = response.get(response_key, [])
        expected = [job] + listed if key == "jobs" else listed
        require(inventory["parent"] == parent and response.get("nextPageToken", "") == ""
                and {r["name"]: r for r in rows} == {r["name"]: r for r in expected}
                and len({r["name"] for r in rows}) == len(rows)
                and all(r["name"].startswith(parent + "/jobs/") for r in rows),
                "FL03_INVENTORY_INCOMPLETE")
    db = snapshot["database"]
    require(db.get("format") == "mfdata-fl03-db-projection-preservation-v1"
            and db.get("evidence_scope") == "AUTHORIZED_READER_PROJECTIONS_ONLY"
            and db.get("controls") == {n: "NOT_OBSERVED" for n in ("mf_nse.family_heads",
                "mf_nse.source_head", "mf_nse.route_match_head", "mf_nse.sip_head", "mf_tagging.head")}
            and db.get("read_only") is True and db.get("target")
            and all(isinstance(db.get(k), dict) and db[k]
                    for k in ("catalogue", "nse", "nav", "tags"))
            and isinstance(db.get("identity"), dict)
            and all(isinstance(db["identity"].get(k), str) and db["identity"][k]
                    for k in ("database", "current_user", "session_user"))
            and db["identity"].get("method") == "fresh_config_connection"
            and db["identity"].get("database") == "mfdataindia"
            and db["identity"].get("current_user") == db["identity"].get("session_user") == "mfdata_verified_reader",
            "FL03_DATABASE_BASELINE_MISSING")
    require(
        snapshot["candidate_lookup"]
        == {"name": SERVICE + "/revisions/" + candidate, "http_status": 404},
        "FL03_CANDIDATE_RECONCILIATION_REQUIRED",
    )


def validate_runtime(template):
    require(
        template["timeout"] == "300s"
        and template["scaling"].get("maxInstanceCount") == 20
        and template["scaling"].get("minInstanceCount", 0) == 0
        and template["maxInstanceRequestConcurrency"] == 40
        and template["serviceAccount"] == RUNTIME,
        "FL03_RUNTIME_BOUNDS_DIFFERS",
    )
    require(len(template["containers"]) == 1, "FL03_CONTAINER_DIFFERS")
    c = template["containers"][0]
    require(
        c["command"] == ["/app/.venv/bin/python"]
        and "mfdataindia.nse.read_app:create_enabled_app" in "\n".join(c["args"])
        and "/app/contracts/mfdataindia-nse-paired-installed-v2.json" in "\n".join(c["args"]),
        "FL03_PAIRED_ENTRYPOINT_DIFFERS",
    )
    require(
        c["resources"]["limits"] == {"cpu": "1", "memory": "512Mi"},
        "FL03_RESOURCES_DIFFERS",
    )
    env = c["env"]
    require(len({x["name"] for x in env}) == len(env), "FL03_ENVIRONMENT_DIFFERS")
    by_name = {x["name"]: x for x in env}
    require(
        by_name["MFDATAINDIA_POOL_MIN_SIZE"].get("value") == "1"
        and by_name["MFDATAINDIA_POOL_MAX_SIZE"].get("value") == "10",
        "FL03_POOL_DIFFERS",
    )
    require(
        by_name["MFDATAINDIA_DSN"]["valueSource"]["secretKeyRef"]["version"] == "1",
        "FL03_READER_PIN_DIFFERS",
    )
    require(
        set(by_name["DEPLOYMENT_GIT_SHA"]) == {"name", "value"},
        "FL03_SOURCE_BINDING_DIFFERS",
    )


# These are provenance authorities, not a mutable candidate selection.
VERIFY_WORKFLOW_ID = 378393840
BUILD_WORKFLOW_ID = 383807757
BUILD_PATH = ".github/workflows/rollout-verified-review-dev.yml"
BUILD_WORKFLOW_SHA256 = "8f2c881ca778707ebde7f4c78fcf7e1399c9b3c4f10583d41e0ea5db17a9e8fc"
MAX_ADMISSION_AGE = timedelta(hours=24)
_PROOF_KEY = object()


class VerifiedMain:
    """In-process consumer result. Deliberately has no JSON rehydration API."""

    __slots__ = ("_raw", "_api", "_created")

    def __init__(self, value, api, key):
        require(key is _PROOF_KEY, "FL03_TRUSTED_CONSUMER_REQUIRED")
        object.__setattr__(self, "_raw", json.dumps(value, sort_keys=True).encode())
        object.__setattr__(self, "_api", api)
        object.__setattr__(self, "_created", utcnow())

    def __setattr__(self, name, value):
        raise ReleaseError("FL03_VERIFIED_EVIDENCE_IMMUTABLE")

    def evidence(self):
        return json.loads(self._raw)


def utcnow():
    return datetime.now(timezone.utc)


def sha(value):
    require(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value), "FL03_SHA_DIFFERS")
    return value


def candidate_name(source):
    return "tlws-mf-data-dev-fl03-" + sha(source)[:16]


def timestamp(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    require(parsed.utcoffset() == timedelta(0), "FL03_EVIDENCE_TIME_DIFFERS")
    return parsed


def age(proof):
    require(type(proof) is VerifiedMain, "FL03_TRUSTED_CONSUMER_REQUIRED")
    now = utcnow()
    for admitted in (proof._created, timestamp(proof.evidence()["completed_at"])):
        require(timedelta(0) <= now - admitted <= MAX_ADMISSION_AGE, "FL03_ADMISSION_EXPIRED")


class _Recording:
    def __init__(self, api):
        self.api, self.docs, self.archives = api, {}, {}

    def json(self, path):
        value = self.api.json(path)
        require(path not in self.docs or self.docs[path] == value, "FL03_GITHUB_EVIDENCE_DRIFT")
        self.docs[path] = deepcopy(value)
        return deepcopy(value)

    def bytes(self, path):
        value = self.api.bytes(path)
        require(path not in self.archives or self.archives[path] == value, "FL03_GITHUB_EVIDENCE_DRIFT")
        self.archives[path] = value
        return value


def current_commit(api):
    parent = "repos/" + release.REPOSITORY
    ref = api.json(parent + "/git/ref/heads/main")
    require(ref.get("ref") == "refs/heads/main" and ref.get("object", {}).get("type") == "commit",
            "FL03_MAIN_REF_DIFFERS")
    source = sha(ref["object"]["sha"])
    commit = api.json(parent + "/git/commits/" + source)
    require(commit.get("sha") == source and commit.get("tree", {}).get("sha"), "FL03_MAIN_TREE_DIFFERS")
    return source, sha(commit["tree"]["sha"])


def verify_current_main(api, run_id, run_attempt):
    """Use unchanged authenticated consumer, never a caller's admission JSON.

    Production must supply the existing fixed-origin GitHubAPI from reviewed
    operator code. Dependency-injected fakes are for provider-free tests only.
    No permission or mutation is enabled by this read-only capability.
    """
    recording = _Recording(api)
    source, tree = current_commit(recording)
    try:
        decision = release.consume(recording, repository=release.REPOSITORY,
                                   run_id=run_id, run_attempt=run_attempt, candidate_sha=source)
    except release.AdmissionError as exc:
        raise ReleaseError("FL03_MAIN_ADMISSION_REQUIRED") from exc
    root = "repos/" + release.REPOSITORY
    run = recording.docs[f"{root}/actions/runs/{run_id}"]
    require(run["workflow_id"] == VERIFY_WORKFLOW_ID, "FL03_VERIFY_WORKFLOW_DIFFERS")
    artifacts = recording.docs[f"{root}/actions/runs/{run_id}/artifacts?per_page=100"]["artifacts"]
    artifact = next(a for a in artifacts if a["name"] == f"release-admission-{run_id}-{run_attempt}")
    archive_url = f"https://api.github.com/{root}/actions/artifacts/{artifact['id']}/zip"
    require(artifact["archive_download_url"] == archive_url, "FL03_ARTIFACT_ORIGIN_DIFFERS")
    raw = recording.archives[archive_url]
    require(artifact.get("digest") == "sha256:" + hashlib.sha256(raw).hexdigest(),
            "FL03_ARTIFACT_DIGEST_DIFFERS")
    packet = release._packet_from_archive(raw)
    require(current_commit(recording) == (source, tree), "FL03_MAIN_ADVANCED")
    jobs = recording.docs[f"{root}/actions/runs/{run_id}/attempts/{run_attempt}/jobs?per_page=100"]["jobs"]
    times = [(timestamp(j["started_at"]), timestamp(j["completed_at"])) for j in jobs]
    require(all(start <= end <= utcnow() for start, end in times), "FL03_JOB_CHRONOLOGY_DIFFERS")
    completed = max(end for _, end in times)
    require(utcnow() - completed <= MAX_ADMISSION_AGE, "FL03_ADMISSION_EXPIRED")
    return VerifiedMain({"source_sha": source, "tree_sha": tree, "completed_at": completed.isoformat(), "decision": decision,
                         "packet": packet, "documents": recording.docs,
                         "archive_sha256": hashlib.sha256(raw).hexdigest()}, api, _PROOF_KEY)


def revalidate_main(proof):
    age(proof)
    old = proof.evidence()
    fresh = verify_current_main(proof._api, old["decision"]["run_id"], old["decision"]["run_attempt"])
    require(fresh.evidence() == old, "FL03_ADMISSION_EVIDENCE_DRIFT")
    age(proof)  # A fresh read cannot reset the original admission's age.


def _build_evidence(proof, run_id, attempt):
    """Authenticate existing build provenance; no build/push/dispatch transport."""
    age(proof)
    source = proof.evidence()["source_sha"]
    root = "repos/" + release.REPOSITORY
    api = _Recording(proof._api)
    path = f"{root}/actions/runs/{release.positive_int(run_id, 'build run')}"
    run, att = api.json(path), api.json(path + f"/attempts/{release.positive_int(attempt, 'build attempt')}")
    require(all(run.get(k) == v for k, v in {
        "id": run_id, "run_attempt": attempt, "workflow_id": BUILD_WORKFLOW_ID,
        "path": BUILD_PATH, "name": "Roll out verified fund review DEV", "event": "workflow_dispatch", "head_branch": "main",
        "head_sha": source, "status": "completed", "conclusion": "success",
        "url": "https://api.github.com/" + path}.items()), "FL03_BUILD_IDENTITY_DIFFERS")
    for key in ("repository", "head_repository"):
        require(run.get(key, {}).get("full_name") == release.REPOSITORY
                and run.get(key, {}).get("id") == release.REPOSITORY_ID, "FL03_BUILD_REPOSITORY_DIFFERS")
    require(all(att.get(k) == run.get(k) for k in ("id", "run_attempt", "workflow_id", "path", "name", "event", "head_branch", "head_sha", "status", "conclusion", "url", "repository", "head_repository"))
            and att.get("jobs_url") == "https://api.github.com/" + path + f"/attempts/{attempt}/jobs",
            "FL03_BUILD_ATTEMPT_DIFFERS")
    workflow = api.json(f"{root}/contents/{BUILD_PATH}?ref={source}")
    require(workflow.get("encoding") == "base64", "FL03_BUILD_WORKFLOW_DIFFERS")
    workflow_bytes = base64.b64decode(workflow["content"], validate=False)
    require(hashlib.sha256(workflow_bytes).hexdigest() == BUILD_WORKFLOW_SHA256,
            "FL03_BUILD_WORKFLOW_DIFFERS")
    doc = api.json(path + f"/attempts/{attempt}/jobs?per_page=100")
    jobs = doc.get("jobs", [])
    require(doc.get("total_count") == len(jobs) == 2
            and {j["name"] for j in jobs} == {"admission", "rollout"}, "FL03_BUILD_JOBS_DIFFERS")
    logs, ids = {}, set()
    for job in jobs:
        job_id = release.positive_int(job.get("id"), "build job")
        require(job_id not in ids, "FL03_BUILD_JOB_DIFFERS")
        ids.add(job_id)
        require(job.get("run_id") == run_id and job.get("head_sha") == source
                and job.get("run_url") == run["url"] and job.get("head_branch") == "main"
                and job.get("url") == f"https://api.github.com/{root}/actions/jobs/{job_id}"
                and job.get("workflow_name") == run["name"]
                and ("run_attempt" not in job or job["run_attempt"] == attempt)
                and job.get("status") == "completed" and job.get("conclusion") == "success",
                "FL03_BUILD_JOB_DIFFERS")
        raw = api.bytes(f"https://api.github.com/{root}/actions/jobs/{job['id']}/logs")
        require(len(raw) <= 16 * 1024 * 1024, "FL03_BUILD_LOG_BOUND")
        logs[job["name"]] = raw.decode("utf-8")
    admission_steps = next(j for j in jobs if j["name"] == "admission").get("steps", [])
    require({"Verify trusted admission source before running repository code",
             "Require exact automatic MAIN release admission"} <= {s["name"] for s in admission_steps}
            and len({s["name"] for s in admission_steps}) == len(admission_steps)
            and all(s.get("status") == "completed" and s.get("conclusion") == "success"
                    for s in admission_steps), "FL03_BUILD_ADMISSION_STEPS_DIFFERS")
    decisions = []
    for line in logs["admission"].splitlines():
        start = line.find("{")
        if start < 0:
            continue
        try:
            value = json.loads(line[start:])
        except ValueError:
            continue
        if isinstance(value, dict) and value.get("release_admitted") is True:
            decisions.append(value)
    require(decisions == [proof.evidence()["decision"]], "FL03_BUILD_ADMISSION_DIFFERS")
    rollout = next(j for j in jobs if j["name"] == "rollout")
    steps = rollout.get("steps", [])
    required = {"Require exact approved image revision before checkout",
                "Verify checked-out image revision before tooling and cloud authentication",
                "Install locked tooling and validate approval before cloud authentication",
                "Require existing governed deployment identity",
                "Prepare provenance-labelled immutable image only"}
    skipped = {"Start pinned Cloud SQL proxy for approved source only",
               "Execute bounded restored-clone, installation and certification stages",
               "Retain certificates, including failure evidence; never backup bytes or credentials"}
    require(len({s["name"] for s in steps}) == len(steps)
            and required | skipped <= {s["name"] for s in steps}
            and all(s.get("status") == "completed" and s.get("conclusion") ==
                    ("skipped" if s["name"] in skipped else "success") for s in steps),
            "FL03_BUILD_OPERATION_DIFFERS")
    pushes, repository = {}, None
    for line in logs["rollout"].splitlines():
        target = re.search(r"The push refers to repository \[([^\]]+)\]", line)
        if target:
            repository = target[1]
        found = re.search(r"review-" + source + r": digest: (sha256:[0-9a-f]{64})(?:\s|$)", line)
        if found:
            require(repository not in pushes, "FL03_BUILD_DIGEST_AMBIGUOUS")
            pushes[repository] = found[1]
    require(set(pushes) == {REGISTRY, REGISTRY + "-review-tools"}, "FL03_BUILD_DIGEST_MISSING")
    return {"documents": api.docs, "log_sha256": {k: hashlib.sha256(v.encode()).hexdigest()
            for k, v in logs.items()}, "app_digest": pushes[REGISTRY], "tools_digest": pushes[REGISTRY + "-review-tools"]}


def oci_fields(observation, source):
    docs = {}
    for key in ("index_json", "platform_json", "config_json"):
        raw = observation[key]
        require(isinstance(raw, str) and len(raw.encode()) <= 1024 * 1024, "FL03_OCI_DOCUMENT_BOUND")
        docs[key] = json.loads(raw)
    index, platform, cfg = (docs[k] for k in ("index_json", "platform_json", "config_json"))
    digests = {key: "sha256:" + hashlib.sha256(observation[key].encode()).hexdigest() for key in docs}
    matches = [d for d in index.get("manifests", [])
               if d.get("platform") == {"os": "linux", "architecture": "amd64"}]
    require(index.get("schemaVersion") == platform.get("schemaVersion") == 2
            and index.get("mediaType") == "application/vnd.oci.image.index.v1+json"
            and platform.get("mediaType") == "application/vnd.oci.image.manifest.v1+json"
            and len(matches) == 1 and matches[0]["digest"] == digests["platform_json"]
            and matches[0]["mediaType"] == platform["mediaType"]
            and matches[0]["size"] == len(observation["platform_json"].encode())
            and platform["config"]["digest"] == digests["config_json"]
            and platform["config"]["size"] == len(observation["config_json"].encode())
            and platform["config"]["mediaType"] == "application/vnd.oci.image.config.v1+json"
            and cfg.get("os") == "linux" and cfg.get("architecture") == "amd64"
            and cfg["config"]["Labels"]["org.opencontainers.image.revision"] == source,
            "FL03_OCI_CHAIN_DIFFERS")
    return {"manifest_digest": digests["index_json"], "platform_digest": digests["platform_json"],
            "config_digest": digests["config_json"], "labels": cfg["config"]["Labels"]}


def validate_image(image, proof):
    age(proof)
    source = proof.evidence()["source_sha"]
    require(image.get("source_sha") == source and image.get("registry") == REGISTRY,
            "FL03_IMAGE_SOURCE_DIFFERS")
    observations = image["observations"]
    require(len(observations) == 2, "FL03_TWO_IMAGE_OBSERVATIONS_REQUIRED")
    times = [datetime.fromisoformat(x["observed_at"]) for x in observations]
    require(all(t.utcoffset() is not None and t.utcoffset().total_seconds() == 0 for t in times)
            and times[0] < times[1] <= utcnow(), "FL03_IMAGE_OBSERVATION_TIME_DIFFERS")
    fields = [oci_fields(o, source) for o in observations]
    require(fields[0] == fields[1]
            and all({k: o[k] for k in fields[0]} == fields[0] for o in observations)
            and all(observations[0][k] == observations[1][k]
                    for k in ("index_json", "platform_json", "config_json")),
            "FL03_IMAGE_BINDING_UNSTABLE")
    build = _build_evidence(proof, image["build_run_id"], image["build_run_attempt"])
    require(build["app_digest"] == fields[0]["manifest_digest"], "FL03_IMAGE_BUILD_DIFFERS")
    return deepcopy(fields[0]), fingerprint(build)


def prepare(snapshot, baseline_sha256, admission, image):
    age(admission)
    revalidate_main(admission)
    require(fingerprint(snapshot) == baseline_sha256, "FL03_BASELINE_BINDING_DIFFERS")
    evidence = admission.evidence()
    source = evidence["source_sha"]
    candidate = candidate_name(source)
    validate_snapshot(snapshot, candidate)
    expected, build_hash = validate_image(image, admission)
    template = deepcopy(snapshot["service"]["template"])
    template["revision"] = candidate
    template["containers"][0]["image"] = REGISTRY + "@" + expected["manifest_digest"]
    for env in template["containers"][0]["env"]:
        if env["name"] == "DEPLOYMENT_GIT_SHA":
            env["value"] = source
    age(admission)
    require(current_commit(admission._api) == (source, evidence["tree_sha"]), "FL03_MAIN_ADVANCED")
    return {
        "format": "fl03-source-review-plan-v2", "authority": "NONE_SOURCE_REVIEW_ONLY",
        "source_sha": source, "source_tree": evidence["tree_sha"],
        "baseline_sha256": baseline_sha256, "admission_sha256": fingerprint(evidence),
        "admitted_at": admission._created.isoformat(),
        "packet_sha256": evidence["decision"]["packet_sha256"],
        "ci_plan_sha256": evidence["packet"]["ci_plan_binding"],
        "image_binding_sha256": fingerprint(image), "build_evidence_sha256": build_hash,
        "image": expected, "candidate": candidate,
        "request_for_future_review": {"resource": SERVICE, "updateMask": "template",
            "body": {"name": SERVICE, "etag": snapshot["service"]["etag"], "template": template}},
        "traffic_change": False, "candidate_tag": None, "job_execution": False,
        "http_gate": "BLOCKED_UNTIL_EXACT_CANDIDATE_HAS_SEPARATELY_AUTHORIZED_ROUTE",
        "openapi_sha256": CONTRACT_HASH,
    }


def assert_before(baseline, observed, candidate):
    validate_snapshot(baseline, candidate)
    validate_snapshot(observed, candidate)
    # No generic timestamp/status/identity normalization at the submission gate.
    # A complete fresh capture (including IAM/inventory/DB) must still agree.
    require(baseline == observed, "FL03_PRESERVATION_DIFFERS")


def validate_plan(baseline, plan, image, admission):
    age(admission)
    expected = prepare(baseline, plan["baseline_sha256"], admission, image)
    require(plan == expected, "FL03_PLAN_BINDING_DIFFERS")
    return expected["request_for_future_review"]["body"]["template"]


def submission_request(baseline, baseline_sha256, plan, image, admission, *,
                       observe_snapshot, observe_image):
    """Final synchronous read-only gate for a future reviewed operator.

    Call immediately at its submission boundary. Callbacks MUST be reviewed live
    read-only observers, not JSON-file loaders. No submission transport, retries,
    resume or permission exists here. Process loss requires fresh preparation;
    serialized admission/plan files cannot recreate the trusted capability.
    """
    age(admission)
    require(fingerprint(baseline) == baseline_sha256 == plan["baseline_sha256"],
            "FL03_BASELINE_BINDING_DIFFERS")
    validate_plan(baseline, plan, image, admission)
    observed = observe_snapshot(plan["candidate"])
    assert_before(baseline, observed, plan["candidate"])
    fresh_raw = observe_image()
    require(fresh_raw == {k: image["observations"][0][k]
                         for k in ("index_json", "platform_json", "config_json")},
            "FL03_IMAGE_EVIDENCE_DRIFT")
    require(oci_fields(fresh_raw, plan["source_sha"]) == plan["image"], "FL03_IMAGE_SOURCE_DIFFERS")
    # Reauthenticate after ALL provider observations, so an advance between reads
    # or an attempt/artifact change cannot be hidden behind a service etag.
    revalidate_main(admission)
    require(fingerprint(_build_evidence(admission, image["build_run_id"], image["build_run_attempt"]))
            == plan["build_evidence_sha256"], "FL03_BUILD_EVIDENCE_DRIFT")
    age(admission)
    require(current_commit(admission._api) == (plan["source_sha"], plan["source_tree"]),
            "FL03_MAIN_ADVANCED")
    # Preserve the exact captured etag; NEVER replace it with a newer observation.
    request = deepcopy(plan["request_for_future_review"])
    require(request["body"]["etag"] == observed["service"]["etag"]
            and request["updateMask"] == "template" and "traffic" not in request["body"],
            "FL03_SUBMISSION_REQUEST_DIFFERS")
    return request


def assert_after(baseline, observed, plan, image, admission):
    template = validate_plan(baseline, plan, image, admission)
    expected = deepcopy(baseline["service"])
    expected["template"] = template
    service = observed["service"]
    require(config(expected) == config(service), "FL03_SERVICE_CONFIGURATION_DIFFERS")
    require(service.get("etag") and service["etag"] != baseline["service"]["etag"]
            and int(service["generation"]) == int(baseline["service"]["generation"]) + 1
            and service["generation"] == service["observedGeneration"]
            and not service.get("reconciling")
            and service["latestReadyRevision"].rsplit("/", 1)[-1] == plan["candidate"]
            and service["latestCreatedRevision"].rsplit("/", 1)[-1] == plan["candidate"]
            and service["terminalCondition"].get("state") == "CONDITION_SUCCEEDED",
            "FL03_CANDIDATE_NOT_READY")
    require(service["trafficStatuses"] == baseline["service"]["trafficStatuses"], "FL03_TRAFFIC_CHANGED")
    require(observed["candidate_lookup"] == {"name": SERVICE + "/revisions/" + plan["candidate"],
            "http_status": 200}, "FL03_CANDIDATE_NOT_READY")
    revision = observed["candidate_revision"]
    require(revision["name"] == SERVICE + "/revisions/" + plan["candidate"]
            and any(c["type"] == "Ready" and c.get("state") == "CONDITION_SUCCEEDED"
                    for c in revision["conditions"]), "FL03_CANDIDATE_NOT_READY")
    # Compare independently pinned index/platform identities; do not normalize an
    # image field to hide a difference. All non-image container fields stay equal.
    require(revision["containers"][0]["image"] in {
        REGISTRY + "@" + plan["image"]["manifest_digest"],
        REGISTRY + "@" + plan["image"]["platform_digest"]}, "FL03_CANDIDATE_IMAGE_DIFFERS")
    for key, value in template.items():
        if key == "revision":
            continue
        if key == "containers":
            require(len(revision[key]) == len(value) == 1
                    and {k: v for k, v in value[0].items() if k != "image"}
                    == {k: v for k, v in revision[key][0].items() if k != "image"},
                    "FL03_REVISION_CONFIGURATION_DIFFERS")
        elif key in {"labels", "annotations"}:
            require(all(revision.get(key, {}).get(k) == v for k, v in value.items()),
                    "FL03_REVISION_CONFIGURATION_DIFFERS")
        else:
            require(revision.get(key) == value, "FL03_REVISION_CONFIGURATION_DIFFERS")
    require(set(observed) == set(baseline) | {"candidate_revision"}, "FL03_EVIDENCE_INVENTORY_DIFFERS")
    for key in baseline.keys() - {"service", "candidate_lookup"}:
        require(baseline[key] == observed[key], "FL03_PRESERVATION_DIFFERS")


def assert_routed(service, baseline, plan, image, admission):
    template = validate_plan(baseline, plan, image, admission)
    require(service["template"] == template
            and allocations(service["traffic"]) == allocations(service["trafficStatuses"])
            and [(r, p) for r, _, p in allocations(service["trafficStatuses"]) if p]
            == [(plan["candidate"], 100)], "FL03_CANDIDATE_HTTP_ROUTE_UNAVAILABLE")


def read(path):
    return json.loads(Path(path).read_text())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--baseline-sha256", required=True)
    parser.add_argument("--run-id", type=int, required=True)
    parser.add_argument("--run-attempt", type=int, required=True)
    parser.add_argument("--image", required=True)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    try:
        # No --admission JSON input. This is read-only planning, not execution.
        proof = verify_current_main(release.GitHubAPI(os.environ.get("GITHUB_TOKEN")),
                                    args.run_id, args.run_attempt)
        result = prepare(read(args.baseline), args.baseline_sha256, proof, read(args.image))
        fd = os.open(args.output, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, "w") as out:
            json.dump(result, out, sort_keys=True, indent=2)
            out.write("\n")
        print(json.dumps({"state": "CHECKED_SOURCE_REVIEW_ONLY"}))
        return 0
    except (ReleaseError, release.AdmissionError, OSError, ValueError, TypeError, KeyError, IndexError):
        print(json.dumps({"state": "STOPPED", "cause": "FL03_INPUT_OR_EVIDENCE_INVALID"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
