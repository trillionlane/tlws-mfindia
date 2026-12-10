"""Offline FL-03 stage planning and preservation checks. No cloud transport.

Output is source-review material, never permission to submit a mutation. Actual
admission/registry observations must come from the established trusted consumer
and authenticated resolver; this module does not authenticate caller files.
"""

import argparse
from copy import deepcopy
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re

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
OUTPUT_FIELDS = {
    "uid",
    "generation",
    "observedGeneration",
    "createTime",
    "updateTime",
    "deleteTime",
    "expireTime",
    "uri",
    "urls",
    "latestReadyRevision",
    "latestCreatedRevision",
    "trafficStatuses",
    "terminalCondition",
    "conditions",
    "reconciling",
    "creator",
    "lastModifier",
    "etag",
    "satisfiesPzs",
}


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
    # Preserve every unknown configuration field. Only known provider outputs
    # are excluded; nothing is reconstructed from a partial list of settings.
    return {k: v for k, v in value.items() if k not in OUTPUT_FIELDS}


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


def validate_snapshot(snapshot):
    service, iam, job = snapshot["service"], snapshot["iam"], snapshot["job"]
    require(service["name"] == SERVICE and service.get("etag"), "FL03_TARGET_DIFFERS")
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
    require(
        snapshot["candidate_lookup"]
        == {"name": SERVICE + "/revisions/" + CANDIDATE, "http_status": 404},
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


def validate_image(image):
    require(
        image.get("source_sha") == SOURCE and image.get("registry") == REGISTRY,
        "FL03_IMAGE_SOURCE_DIFFERS",
    )
    observations = image["observations"]
    require(
        len(observations) == 2 and observations[0]["observed_at"] != observations[1]["observed_at"],
        "FL03_TWO_IMAGE_OBSERVATIONS_REQUIRED",
    )
    times = [datetime.fromisoformat(x["observed_at"]) for x in observations]
    require(
        all(t.utcoffset() is not None and t.utcoffset().total_seconds() == 0 for t in times)
        and times[1] > times[0],
        "FL03_IMAGE_OBSERVATION_TIME_DIFFERS",
    )
    expected = {
        k: observations[0][k]
        for k in ("manifest_digest", "platform_digest", "config_digest", "labels")
    }
    require(
        all({k: o[k] for k in expected} == expected for o in observations)
        and all(
            digest(expected[k]) for k in ("manifest_digest", "platform_digest", "config_digest")
        )
        and expected["labels"].get("org.opencontainers.image.revision") == SOURCE,
        "FL03_IMAGE_BINDING_UNSTABLE",
    )
    return deepcopy(expected)


def prepare(snapshot, baseline_sha256, admission, image):
    require(fingerprint(snapshot) == baseline_sha256, "FL03_BASELINE_BINDING_DIFFERS")
    validate_snapshot(snapshot)
    require(
        admission.get("release_admitted") is True
        and admission.get("candidate_sha") == SOURCE
        and admission.get("run_id") == VERIFY_RUN
        and admission.get("run_attempt") == 1
        and admission.get("verification_scope") == "MAIN_RELEASE_CANDIDATE_FULL"
        and admission.get("permission_enabled") is False
        and admission.get("deployment_performed") is False
        and re.fullmatch(r"[0-9a-f]{64}", admission.get("packet_sha256", "")),
        "FL03_MAIN_ADMISSION_REQUIRED",
    )
    expected = validate_image(image)
    service = snapshot["service"]
    require(
        all(CANDIDATE != x[0] for x in allocations(service["traffic"])),
        "FL03_CANDIDATE_ALREADY_REFERENCED",
    )
    template = deepcopy(service["template"])
    template["revision"] = CANDIDATE
    template["containers"][0]["image"] = REGISTRY + "@" + expected["manifest_digest"]
    for env in template["containers"][0]["env"]:
        if env["name"] == "DEPLOYMENT_GIT_SHA":
            env["value"] = SOURCE
    return {
        "format": "fl03-source-review-plan-v1",
        "authority": "NONE_SOURCE_REVIEW_ONLY",
        "source_sha": SOURCE,
        "baseline_sha256": baseline_sha256,
        "admission_sha256": fingerprint(admission),
        "image_binding_sha256": fingerprint(image),
        "image": expected,
        "candidate": CANDIDATE,
        "request_for_future_review": {
            "resource": SERVICE,
            "updateMask": "template",
            "body": {"name": SERVICE, "etag": service["etag"], "template": template},
        },
        "traffic_change": False,
        "candidate_tag": None,
        "job_execution": False,
        "http_gate": "BLOCKED_UNTIL_EXACT_CANDIDATE_HAS_SEPARATELY_AUTHORIZED_ROUTE",
        "openapi_sha256": CONTRACT_HASH,
    }


def assert_before(baseline, observed):
    validate_snapshot(baseline)
    validate_snapshot(observed)
    require(
        config(baseline["service"]) == config(observed["service"])
        and baseline["service"]["etag"] == observed["service"]["etag"],
        "FL03_PREDECESSOR_DRIFT",
    )
    for key in (
        "iam",
        "job",
        "other_jobs",
        "database",
        "schedules",
        "candidate_lookup",
        "predecessor_revision",
        "predecessor_image",
    ):
        require(baseline[key] == observed[key], "FL03_PRESERVATION_DIFFERS")


def assert_after(baseline, observed, plan, image):
    template = validate_plan(baseline, plan, image)
    expected = deepcopy(baseline["service"])
    expected["template"] = template
    require(
        config(expected) == config(observed["service"]),
        "FL03_SERVICE_CONFIGURATION_DIFFERS",
    )
    require(
        allocations(observed["service"]["trafficStatuses"])
        == allocations(baseline["service"]["traffic"]),
        "FL03_TRAFFIC_CHANGED",
    )
    require(
        not observed["service"].get("reconciling")
        and observed["service"]["latestReadyRevision"].rsplit("/", 1)[-1] == CANDIDATE
        and observed["service"]["terminalCondition"].get("state") == "CONDITION_SUCCEEDED",
        "FL03_CANDIDATE_NOT_READY",
    )
    revision = deepcopy(observed["candidate_revision"])
    require(
        revision["name"] == SERVICE + "/revisions/" + CANDIDATE
        and any(
            c["type"] == "Ready" and c.get("state") == "CONDITION_SUCCEEDED"
            for c in revision["conditions"]
        ),
        "FL03_CANDIDATE_NOT_READY",
    )
    require(
        revision["containers"][0]["image"]
        in {
            REGISTRY + "@" + plan["image"]["manifest_digest"],
            REGISTRY + "@" + plan["image"]["platform_digest"],
        },
        "FL03_CANDIDATE_IMAGE_DIFFERS",
    )
    revision["containers"][0]["image"] = template["containers"][0]["image"]
    for key, value in template.items():
        if key == "revision":
            continue
        if key in {"labels", "annotations"}:
            require(
                all(revision.get(key, {}).get(k) == v for k, v in value.items()),
                "FL03_REVISION_CONFIGURATION_DIFFERS",
            )
        else:
            require(revision.get(key) == value, "FL03_REVISION_CONFIGURATION_DIFFERS")
    for key in ("iam", "job", "other_jobs", "database", "schedules",
                "predecessor_revision", "predecessor_image"):
        require(baseline[key] == observed[key], "FL03_PRESERVATION_DIFFERS")


def validate_plan(baseline, plan, image):
    validate_snapshot(baseline)
    require(
        plan["authority"] == "NONE_SOURCE_REVIEW_ONLY"
        and fingerprint(baseline) == plan["baseline_sha256"]
        and plan["source_sha"] == SOURCE
        and plan["candidate"] == CANDIDATE
        and plan["traffic_change"] is False
        and plan["candidate_tag"] is None
        and plan["job_execution"] is False,
        "FL03_PLAN_BINDING_DIFFERS",
    )
    # Re-read the independently retained resolver evidence, not digest fields
    # reconstructed from this mutable plan. Hash equality binds every original
    # observation; structural validation rechecks source, time and stability.
    require(
        fingerprint(image) == plan["image_binding_sha256"],
        "FL03_IMAGE_EVIDENCE_BINDING_DIFFERS",
    )
    expected_image = validate_image(image)
    require(plan["image"] == expected_image, "FL03_PLAN_IMAGE_DIFFERS")
    template = deepcopy(baseline["service"]["template"])
    template["revision"] = CANDIDATE
    template["containers"][0]["image"] = REGISTRY + "@" + expected_image["manifest_digest"]
    for env in template["containers"][0]["env"]:
        if env["name"] == "DEPLOYMENT_GIT_SHA":
            env["value"] = SOURCE
    require(
        plan["request_for_future_review"]
        == {
            "resource": SERVICE,
            "updateMask": "template",
            "body": {
                "name": SERVICE,
                "etag": baseline["service"]["etag"],
                "template": template,
            },
        },
        "FL03_PLAN_CONFIGURATION_DIFFERS",
    )
    return template


def assert_routed(service, baseline, plan, image):
    # A healthy no-traffic candidate cannot be certified by probing the old URL.
    template = validate_plan(baseline, plan, image)
    target = [(x[0], x[2]) for x in allocations(service["trafficStatuses"]) if x[2]]
    require(target == [(CANDIDATE, 100)], "FL03_CANDIDATE_HTTP_ROUTE_UNAVAILABLE")
    require(
        service["template"] == template
        and allocations(service["traffic"]) == allocations(service["trafficStatuses"]),
        "FL03_CANDIDATE_HTTP_ROUTE_UNAVAILABLE",
    )


def read(path):
    return json.loads(Path(path).read_text())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    p = sub.add_parser("prepare")
    for name in ("baseline", "baseline-sha256", "admission", "image", "output"):
        p.add_argument("--" + name, required=True)
    for action in ("assert-before", "assert-after"):
        p = sub.add_parser(action)
        p.add_argument("--baseline", required=True)
        p.add_argument("--observed", required=True)
        if action == "assert-after":
            p.add_argument("--plan", required=True)
            p.add_argument("--image", required=True)
    p = sub.add_parser("assert-routed")
    p.add_argument("--service", required=True)
    p.add_argument("--baseline", required=True)
    p.add_argument("--plan", required=True)
    p.add_argument("--image", required=True)
    args = parser.parse_args(argv)
    try:
        if args.action == "prepare":
            result = prepare(
                read(args.baseline),
                args.baseline_sha256,
                read(args.admission),
                read(args.image),
            )
            with Path(args.output).open("x") as out:
                json.dump(result, out, sort_keys=True, indent=2)
                out.write("\n")
        elif args.action == "assert-before":
            assert_before(read(args.baseline), read(args.observed))
        elif args.action == "assert-after":
            assert_after(
                read(args.baseline), read(args.observed), read(args.plan), read(args.image)
            )
        else:
            assert_routed(
                read(args.service), read(args.baseline), read(args.plan), read(args.image)
            )
        print(json.dumps({"state": "CHECKED_SOURCE_REVIEW_ONLY", "action": args.action}))
        return 0
    except ReleaseError as error:
        print(json.dumps({"state": "STOPPED", "cause": str(error)}))
    except (OSError, ValueError, TypeError, KeyError, IndexError):
        print(json.dumps({"state": "STOPPED", "cause": "FL03_INPUT_UNAVAILABLE"}))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
