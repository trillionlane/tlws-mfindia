"""One fixed private core candidate, reviewed probes and captured-traffic recovery.

No IAM, DB, source records or unrelated service configuration is changed.
"""

from copy import deepcopy
import json
import re

from .controller import (
    PARENT,
    PROFILE,
    PROJECT,
    REGION,
    SERVICE,
    digest,
    probe_source,
    require,
    wait_operation,
)

PROBE = PARENT + "/jobs/tlws-mf-data-private-smoke-dev"
READER = "tlws-mf-data-runtime-dev@trillionlane-dev.iam.gserviceaccount.com"
REVISION = "TRAFFIC_TARGET_ALLOCATION_TYPE_REVISION"
LATEST = "TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST"
CANDIDATE_TAG = "nse-v2-review"
PAIRED_APP_LAUNCHER = """\
from pathlib import Path
import uvicorn
from mfdataindia.nse import paired_read_profile

# The certified image installs a wheel and copies the reviewed contracts to /app.
paired_read_profile.REFERENCE = Path("/app/contracts/mfdataindia-nse-paired-installed-v2.json")
paired_read_profile.require_accepted_reference()
uvicorn.run("mfdataindia.nse.read_app:create_enabled_app", factory=True,
            host="0.0.0.0", port=8080, access_log=False)
"""


def allocations(rows, *, observed=False):
    """Fixed-revision allocations only; retain zero-percent/tagged targets.

    Floating LATEST, implicit defaults and unknown fields are unsupported. A
    successful status projection must independently equal the requested one.
    """
    require(isinstance(rows, list) and rows, "NSE_CORE_TRAFFIC_UNVERIFIED")
    result, tags = [], set()
    for row in rows:
        require(
            type(row) is dict
            and set(row)
            <= {"type", "revision", "percent", "tag"} | ({"uri"} if observed else set())
            and row.get("type") == REVISION,
            "NSE_CORE_FLOATING_OR_UNKNOWN_TRAFFIC",
        )
        revision = row.get("revision", "")
        require(type(revision) is str, "NSE_CORE_TRAFFIC_REVISION_INVALID")
        prefix = SERVICE + "/revisions/"
        if revision.startswith(prefix):
            revision = revision[len(prefix) :]
        require(
            re.fullmatch(r"[a-z][a-z0-9-]{0,62}", revision) is not None,
            "NSE_CORE_TRAFFIC_REVISION_INVALID",
        )
        percent = row.get("percent", 0)
        tag = row.get("tag", "")
        require(type(percent) is int and 0 <= percent <= 100, "NSE_CORE_TRAFFIC_PERCENT_INVALID")
        require(
            type(tag) is str and (not tag or re.fullmatch(r"[a-z][a-z0-9-]{0,62}", tag)),
            "NSE_CORE_TRAFFIC_TAG_INVALID",
        )
        require(not tag or tag not in tags, "NSE_CORE_TRAFFIC_TAG_DUPLICATE")
        if tag:
            tags.add(tag)
        result.append((revision, tag, percent))
    require(len({row[:2] for row in result}) == len(result), "NSE_CORE_TRAFFIC_TARGET_DUPLICATE")
    require(sum(row[2] for row in result) == 100, "NSE_CORE_TRAFFIC_PERCENT_INVALID")
    return sorted(result)


def verify_traffic(service, expected):
    require(not service.get("reconciling", False), "NSE_CORE_TRAFFIC_RECONCILING")
    expected = allocations(expected)
    require(
        allocations(service.get("traffic")) == expected
        and allocations(service.get("trafficStatuses"), observed=True) == expected,
        "NSE_CORE_TRAFFIC_READBACK_DIFFERS",
    )


def configuration(service):
    # Only output-only reconciliation/version fields may change for our PATCH.
    # All settings, labels, identities and the executable template remain bound.
    volatile = {
        "traffic",
        "trafficStatuses",
        "etag",
        "generation",
        "observedGeneration",
        "updateTime",
        "conditions",
        "terminalCondition",
        "reconciling",
        "latestCreatedRevision",
        "latestReadyRevision",
        "lastModifier",
        "urls",
    }
    return {key: value for key, value in service.items() if key not in volatile}


def serving(service):
    traffic = [x for x in allocations(service.get("trafficStatuses"), observed=True) if x[2] > 0]
    require(
        len(traffic) == 1 and traffic[0][2] == 100,
        "NSE_CORE_TRAFFIC_AMBIGUOUS",
    )
    return traffic[0][0]


def capture_traffic(service):
    """Pin a stable 100% LATEST allocation to its observed revision at staging."""
    configured = deepcopy(service.get("traffic"))
    statuses = deepcopy(service.get("trafficStatuses"))
    if isinstance(configured, list):
        latest = [row for row in configured if isinstance(row, dict) and row.get("type") == LATEST]
        if latest:
            observed = [
                row for row in statuses if isinstance(row, dict) and row.get("type") == LATEST
            ] if isinstance(statuses, list) else []
            require(
                latest == [{"type": LATEST, "percent": 100}]
                and len(observed) == 1
                and observed[0].get("percent") == 100
                and not observed[0].get("tag")
                and isinstance(service.get("latestReadyRevision"), str)
                and isinstance(observed[0].get("revision"), str),
                "NSE_CORE_FLOATING_OR_UNKNOWN_TRAFFIC",
            )
            latest[0].update(type=REVISION, revision=service["latestReadyRevision"])
            observed[0]["type"] = REVISION
    captured = {**service, "traffic": configured, "trafficStatuses": statuses}
    verify_traffic(captured, configured)
    # Cloud Run v2 reads can return resource paths, but traffic writes require short names.
    for row in configured:
        row["revision"] = row["revision"].removeprefix(SERVICE + "/revisions/")
    return configured, serving(captured)


def validate_service(service):
    require(service.get("name") == SERVICE and service.get("etag"), "NSE_CORE_SERVICE_DIFFERS")
    require(service.get("ingress") == "INGRESS_TRAFFIC_INTERNAL_ONLY", "NSE_CORE_INGRESS_DIFFERS")
    template = service["template"]
    require(
        template.get("serviceAccount") == READER and len(template.get("containers", [])) == 1,
        "NSE_CORE_READER_IDENTITY_DIFFERS",
    )
    env = template["containers"][0].get("env", [])
    dsns = [v for v in env if v.get("name") == "MFDATAINDIA_DSN"]
    require(
        len(dsns) == 1
        and "value" not in dsns[0]
        and dsns[0].get("valueSource", {}).get("secretKeyRef", {}).get("secret")
        in {
            "tlws-mf-review-read-dsn-dev",
            "projects/" + PROJECT + "/secrets/tlws-mf-review-read-dsn-dev",
            "projects/" + PROFILE["project_number"] + "/secrets/tlws-mf-review-read-dsn-dev",
        },
        "NSE_CORE_READER_SECRET_DIFFERS",
    )
    require(
        not any(v.get("name") in {"PGPASSWORD", "GOOGLE_APPLICATION_CREDENTIALS"} for v in env),
        "NSE_CORE_CREDENTIAL_ENV_FORBIDDEN",
    )
    return template


def probe(cloud, manifest, phase):
    existing = cloud.request("run.googleapis.com", "GET", "/v2/" + PROBE)
    require(
        digest(existing["template"]) == manifest.probe_template_sha256,
        "NSE_PRIVATE_PROBE_TEMPLATE_DRIFT",
    )
    require(
        isinstance(existing.get("etag"), str) and existing["etag"], "NSE_PRIVATE_PROBE_ETAG_MISSING"
    )
    task = existing["template"]["template"]
    containers = task.get("containers", [])
    require(
        existing["template"].get("taskCount") == 1
        and task.get("maxRetries", 0) == 0
        and task.get("serviceAccount") == READER
        and len(containers) == 1
        and containers[0].get("command") == ["/app/.venv/bin/python"],
        "NSE_PRIVATE_PROBE_JOB_DIFFERS",
    )
    config = {**manifest.probe, "phase": phase}
    scope = {}
    exec(compile(probe_source(), "nse-private-probe", "exec"), scope)
    scope["validate"](config)
    cloud.intent(manifest, "probe-" + phase)
    operation = cloud.request(
        "run.googleapis.com",
        "POST",
        "/v2/" + PROBE + ":run",
        {
            "etag": existing["etag"],
            "overrides": {
                "containerOverrides": [
                    {
                        "args": ["-B", "-c", probe_source()],
                        "env": [
                            {"name": "PYTHONOPTIMIZE", "value": "0"},
                            {"name": "PYTHONDONTWRITEBYTECODE", "value": "1"},
                            {
                                "name": "MFDATA_NSE_PRIVATE_PROBE_CONFIG",
                                "value": json.dumps(config, separators=(",", ":")),
                            },
                        ],
                    }
                ]
            },
        },
    )
    execution = wait_operation(cloud, operation)
    require(
        execution.get("succeededCount") == 1 and not execution.get("failedCount"),
        "NSE_PRIVATE_PROBE_EXECUTION_FAILED",
    )
    require(
        execution.get("name", "").startswith(PROBE + "/executions/"),
        "NSE_PRIVATE_PROBE_EXECUTION_ID_DIFFERS",
    )
    execution_id = execution["name"].split("/")[-1]
    require(re.fullmatch(r"[a-z0-9-]+", execution_id), "NSE_PRIVATE_PROBE_ID_INVALID")
    rows = cloud.command(
        "logging",
        "read",
        'resource.type="cloud_run_job" AND labels."run.googleapis.com/execution_name"="'
        + execution_id
        + '"',
        "--project=" + PROJECT,
        "--format=json",
        "--limit=1000",
        json_output=True,
    )
    results = []
    for row in rows:
        value = row.get("jsonPayload")
        if value is None:
            try:
                value = json.loads(row.get("textPayload", ""))
            except ValueError:
                continue
        if isinstance(value, dict) and value.get("format") == "mfdata-nse-private-probe-result-v1":
            results.append(value)
    require(
        len(results) == 1
        and results[0].get("phase") == phase
        and results[0].get("state") == "PASSED"
        and len(results[0].get("probes", [])) == 8,
        "NSE_PRIVATE_PROBE_RECEIPT_UNVERIFIED",
    )
    return {"execution": execution_id, "receipt": results[0]}


def ready(cloud, revision, template):
    value = cloud.request("run.googleapis.com", "GET", "/v2/" + SERVICE + "/revisions/" + revision)
    require(
        any(
            c.get("type") == "Ready" and c.get("state") == "CONDITION_SUCCEEDED"
            for c in value.get("conditions", [])
        ),
        "NSE_CANDIDATE_NOT_READY",
    )
    requested_image = PROFILE["application"]["image"]
    platform_image = requested_image.split("@", 1)[0] + "@" + PROFILE["application"]["platform_digest"]
    require(
        value.get("serviceAccount") == READER
        and len(value.get("containers", [])) == 1
        and value["containers"][0]["image"] in {requested_image, platform_image},
        "NSE_CANDIDATE_IDENTITY_OR_IMAGE_DIFFERS",
    )
    # Cloud Run resolves the certified image index to its pinned platform digest.
    value = deepcopy(value)
    value["containers"][0]["image"] = requested_image
    # Compare the actual revision to the captured-and-modified service template,
    # not merely the mutable service's latest template or a Ready condition.
    for key, expected in template.items():
        if key not in {"revision", "labels", "annotations"}:
            require(value.get(key) == expected, "NSE_CANDIDATE_CONFIGURATION_DIFFERS")


def patch(cloud, manifest, stage, service, body):
    cloud.intent(manifest, stage)
    body = deepcopy(body)
    if body.get("template") == service.get("template"):
        body.pop("template")
    mask = "template,traffic" if "template" in body else "traffic"
    result = cloud.request(
        "run.googleapis.com",
        "PATCH",
        "/v2/" + SERVICE + "?updateMask=" + mask,
        {"name": SERVICE, "etag": service["etag"], **body},
    )
    return wait_operation(cloud, result)


def activate(manifest, cloud, directory, *, known=None):
    from .target_policy import verify

    known = {} if known is None else known
    from mfdataindia.review.image_provenance import verify_image

    verify(cloud, "private-activation")
    actual = verify_image(
        cloud,
        PROFILE["application"]["image"],
        PROFILE["application"]["source_commit"],
        include_resolution=True,
    )
    require(
        actual["config_digest"] == PROFILE["application"]["config_digest"]
        and actual["resolved_image"].endswith("@" + PROFILE["application"]["platform_digest"]),
        "NSE_CERTIFIED_IMAGE_DIFFERS",
    )
    original = cloud.request("run.googleapis.com", "GET", "/v2/" + SERVICE)
    require(digest(original) == manifest.service_sha256, "NSE_CORE_PRESTATE_DRIFT")
    template = deepcopy(validate_service(original))
    captured_traffic, previous = capture_traffic(original)
    reuse_staged = manifest.operation_id == "op-nse261204a3"
    candidate = "tlws-mf-data-dev-" + manifest.operation_id
    if reuse_staged:
        candidate = "tlws-mf-data-dev-op-nse261204a2"
    candidate_targets = [
        row for row in allocations(captured_traffic) if row[1] == CANDIDATE_TAG or row[0] == candidate
    ]
    require(
        candidate_targets == ([(candidate, CANDIDATE_TAG, 0)] if reuse_staged else []),
        "NSE_CORE_CANDIDATE_TRAFFIC_COLLISION",
    )
    policy = cloud.command(
        "run",
        "services",
        "get-iam-policy",
        "tlws-mf-data-dev",
        "--project=" + PROJECT,
        "--region=" + REGION,
        "--format=json",
        json_output=True,
    )
    require(
        not any(
            set(b.get("members", [])) & {"allUsers", "allAuthenticatedUsers"}
            for b in policy.get("bindings", [])
        ),
        "NSE_CORE_PUBLIC_IAM_FORBIDDEN",
    )
    container = template["containers"][0]
    launcher = ["-B", "-c", PAIRED_APP_LAUNCHER]
    if reuse_staged:
        env = {row["name"]: row for row in container["env"]}
        require(
            previous == "tlws-mf-data-dev-00037-hpr"
            and template.get("revision") == candidate
            and container["image"] == PROFILE["application"]["image"]
            and container.get("command") == ["/app/.venv/bin/python"]
            and container.get("args") == launcher
            and env["MFDATAINDIA_DSN"]["valueSource"]["secretKeyRef"]["version"] == "1"
            and env.get("DEPLOYMENT_GIT_SHA", {}).get("value") == PROFILE["application"]["source_commit"],
            "NSE_CORE_STAGED_CANDIDATE_DIFFERS",
        )
        traffic = captured_traffic
    else:
        template["revision"] = candidate
        require(
            container.get("command") in (["uvicorn"], ["/app/.venv/bin/uvicorn"]),
            "NSE_CORE_COMMAND_DIFFERS",
        )
        container["image"] = PROFILE["application"]["image"]
        container["command"] = ["/app/.venv/bin/python"]
        container["args"] = launcher
        for entry in container["env"]:
            if entry["name"] == "MFDATAINDIA_DSN":
                entry["valueSource"]["secretKeyRef"]["version"] = "1"
            if entry["name"] == "DEPLOYMENT_GIT_SHA":
                entry["value"] = PROFILE["application"]["source_commit"]
        traffic = captured_traffic + [
            {"type": REVISION, "revision": candidate, "percent": 0, "tag": CANDIDATE_TAG},
        ]
    promoted_traffic = deepcopy(traffic)
    for entry in promoted_traffic:
        entry["percent"] = 100 if entry.get("tag") == CANDIDATE_TAG else 0
    recovery = {
        "previous_revision": previous,
        "candidate": candidate,
        "captured_traffic": captured_traffic,
        "staged_traffic": traffic,
        "promoted_traffic": promoted_traffic,
        "grants_reversed": False,
        "consumer_acceptance": "NOT_OBSERVED",
    }
    (directory / "traffic-recovery.json").write_text(json.dumps(recovery, sort_keys=True))
    promotion_attempted = False
    promotion_witness = None
    try:
        if not reuse_staged:
            known["service_effect"] = "STAGING_OUTCOME_UNCONFIRMED"
            patch(
                cloud, manifest, "stage-candidate", original, {"template": template, "traffic": traffic}
            )
        known["service_effect"] = "CANDIDATE_STAGED"
        ready(cloud, candidate, template)
        staged = cloud.request("run.googleapis.com", "GET", "/v2/" + SERVICE)
        validate_service(staged)
        verify_traffic(staged, traffic)
        require(
            configuration(staged) == configuration({**original, "template": template}),
            "NSE_CORE_STAGING_CONFIGURATION_DIFFERS",
        )
        if reuse_staged:
            require(digest(staged) == digest(original), "NSE_CORE_PRESTATE_DRIFT")
        require(serving(staged) == previous, "NSE_CORE_TRAFFIC_CHANGED_BEFORE_PROMOTION")
        pre = probe(cloud, manifest, "pre")
        fresh = cloud.request("run.googleapis.com", "GET", "/v2/" + SERVICE)
        require(digest(fresh) == digest(staged), "NSE_CORE_PREPROMOTION_DRIFT")
        ready(cloud, candidate, template)
        promotion_attempted = True
        known["service_effect"] = "PROMOTION_OUTCOME_UNCONFIRMED"
        promoted = patch(
            cloud,
            manifest,
            "promote-candidate",
            fresh,
            {
                "template": fresh["template"],
                "traffic": promoted_traffic,
            },
        )
        validate_service(promoted)
        verify_traffic(promoted, promoted_traffic)
        require(
            configuration(promoted) == configuration(fresh),
            "NSE_CORE_PROMOTION_CONFIGURATION_DIFFERS",
        )
        # A returned, verified service/etag is the ownership witness. Without
        # it an uncertain promotion can be inspected but never auto-recovered.
        promotion_witness = digest(promoted)
        known["service_effect"] = "CORE_TRAFFIC_PROMOTED"
        known["serving_revision"] = candidate
        serving_now = cloud.request("run.googleapis.com", "GET", "/v2/" + SERVICE)
        require(digest(serving_now) == promotion_witness, "NSE_CORE_PROMOTION_UNVERIFIED")
        verify_traffic(serving_now, promoted_traffic)
        post = probe(cloud, manifest, "post")
        require(
            digest(cloud.request("run.googleapis.com", "GET", "/v2/" + SERVICE))
            == promotion_witness,
            "NSE_CORE_POSTPROBE_DRIFT",
        )
        return {
            "state": "PRIVATE_ACTIVATION_VERIFIED",
            "previous_revision": previous,
            "candidate": candidate,
            "pre": pre,
            "post": post,
            "consumer_acceptance": "NOT_OBSERVED",
        }
    except BaseException:
        if promotion_attempted:
            # Never overwrite an unexpected tag, allocation, setting or etag.
            # Read failure or missing acknowledgement is inspect-only too.
            observed = None
            try:
                observed = cloud.request("run.googleapis.com", "GET", "/v2/" + SERVICE)
            except BaseException:
                known["recovery_disposition"] = "INSPECT_ONLY_READ_UNAVAILABLE"
            else:
                known["recovery_disposition"] = "INSPECT_ONLY_UNVERIFIED_OWNERSHIP"
            if (
                promotion_witness is not None
                and observed is not None
                and digest(observed) == promotion_witness
            ):
                verify_traffic(observed, promoted_traffic)
                known["service_effect"] = "RECOVERY_OUTCOME_UNCONFIRMED"
                known["recovery_disposition"] = "INSPECT_ONLY_RECOVERY_OUTCOME_UNCONFIRMED"
                patch(
                    cloud,
                    manifest,
                    "recover-traffic",
                    observed,
                    {
                        "template": observed["template"],
                        "traffic": captured_traffic,
                    },
                )
                restored = cloud.request("run.googleapis.com", "GET", "/v2/" + SERVICE)
                verify_traffic(restored, captured_traffic)
                require(
                    configuration(restored) == configuration(observed),
                    "NSE_CORE_RECOVERY_UNCONFIRMED",
                )
                known["service_effect"] = "PREVIOUS_CORE_TRAFFIC_RESTORED"
                known["serving_revision"] = previous
                known["recovery_disposition"] = "CAPTURED_TRAFFIC_RESTORED"
        raise
