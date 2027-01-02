"""Offline source-package regressions: no cloud, jobs, provider or SQL calls."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import prepare_fl03_release as p  # noqa: E402
import fl03_private_smoke as smoke  # noqa: E402


@pytest.fixture
def inputs(monkeypatch):
    from datetime import datetime, timezone
    from fl03_fresh_evidence import EvidenceAPI
    monkeypatch.setattr(p, "utcnow", lambda: datetime(2026, 12, 10, 12, tzinfo=timezone.utc))
    api = EvidenceAPI(p)
    admission = p.verify_current_main(api, 123, 2)
    monkeypatch.setattr(p, "SOURCE", api.source)
    monkeypatch.setattr(p, "CANDIDATE", p.candidate_name(api.source))
    def raw(value):
        return json.dumps(value, sort_keys=True, separators=(",", ":"))

    image_config = raw({"os": "linux", "architecture": "amd64", "config": {
        "Labels": {"org.opencontainers.image.revision": p.CURRENT_SOURCE}}})
    config_digest = "sha256:" + p.hashlib.sha256(image_config.encode()).hexdigest()
    platform = raw({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
                    "config": {"mediaType": "application/vnd.oci.image.config.v1+json", "digest": config_digest, "size": len(image_config.encode())}})
    platform_digest = "sha256:" + p.hashlib.sha256(platform.encode()).hexdigest()
    index = raw({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.index.v1+json",
                 "manifests": [{"digest": platform_digest, "size": len(platform.encode()),
                                "mediaType": "application/vnd.oci.image.manifest.v1+json",
                                "platform": {"os": "linux", "architecture": "amd64"}}]})
    monkeypatch.setattr(p, "CURRENT_CONFIG_DIGEST", config_digest)
    monkeypatch.setattr(p, "CURRENT_IMAGE", p.REGISTRY + "@" + platform_digest)
    monkeypatch.setattr(p, "CURRENT_TEMPLATE_IMAGE", p.REGISTRY + "@sha256:" + p.hashlib.sha256(index.encode()).hexdigest())
    predecessor_image = {"index_json": index, "platform_json": platform, "config_json": image_config}
    template = {
        "revision": p.PREDECESSOR,
        "timeout": "300s",
        "scaling": {"maxInstanceCount": 20},
        "serviceAccount": p.RUNTIME,
        "maxInstanceRequestConcurrency": 40,
        "executionEnvironment": "EXECUTION_ENVIRONMENT_GEN2",
        "vpcAccess": {"fixture": "retained"},
        "volumes": [{"name": "fixture-volume"}],
        "containers": [
            {
                "name": "fixture-container",
                "image": p.CURRENT_TEMPLATE_IMAGE,
                "command": ["/app/.venv/bin/python"],
                "args": [
                    "-B",
                    "-c",
                    "REFERENCE='/app/contracts/mfdataindia-nse-paired-installed-v2.json'; mfdataindia.nse.read_app:create_enabled_app",
                ],
                "resources": {"limits": {"cpu": "1", "memory": "512Mi"}},
                "env": [
                    {"name": "DEPLOYMENT_GIT_SHA", "value": p.CURRENT_SOURCE},
                    {
                        "name": "MFDATAINDIA_DSN",
                        "valueSource": {"secretKeyRef": {"secret": "fixture-only", "version": "1"}},
                    },
                    {"name": "MFDATAINDIA_POOL_MIN_SIZE", "value": "1"},
                    {"name": "MFDATAINDIA_POOL_MAX_SIZE", "value": "10"},
                    {"name": "FIXTURE_UNKNOWN_SETTING", "value": "retain-exactly"},
                ],
                "startupProbe": {"tcpSocket": {"port": 8080}},
            }
        ],
    }
    traffic = [
        {
            "type": p.REVISION,
            "revision": p.PREDECESSOR,
            "percent": 100,
            "tag": "fixture-old",
        }
    ]
    baseline = {
        "service": {
            "name": p.SERVICE,
            "etag": "fixture-etag", "uid": "fixture-service-uid",
            "generation": "1", "observedGeneration": "1", "createTime": "fixture-create",
            "latestReadyRevision": p.PREDECESSOR, "latestCreatedRevision": p.PREDECESSOR,
            "terminalCondition": {"state": "CONDITION_SUCCEEDED"},
            "template": template,
            "traffic": traffic,
            "trafficStatuses": deepcopy(traffic),
            "ingress": "INGRESS_TRAFFIC_INTERNAL_ONLY",
            "futureConfig": {"keep": True},
        },
        "iam": {
            "etag": "fixture-iam",
            "bindings": [
                {
                    "role": "roles/run.invoker",
                    "members": ["serviceAccount:" + p.RUNTIME],
                }
            ],
        },
        "job": {
            "name": p.JOB, "uid": "fixture-job-uid", "etag": "fixture-job-etag", "generation": "1",
            "template": {
                "taskCount": 1,
                "template": {
                    "serviceAccount": p.RUNTIME,
                    "maxRetries": 0,
                    "timeout": "120s",
                    "containers": [{"command": ["/app/.venv/bin/python"]}],
                },
            },
        },
        "other_jobs": [{"name": p.SERVICE.rsplit("/services/", 1)[0] + "/jobs/fixture-other-job", "template": {"untouched": True}}],
        "schedules": [{"name": p.SERVICE.rsplit("/services/", 1)[0] + "/jobs/fixture-paused", "state": "PAUSED"}],
        "database": {
            "format": "mfdata-fl03-db-projection-preservation-v1",
            "evidence_scope": "AUTHORIZED_READER_PROJECTIONS_ONLY",
            "controls": {n: "NOT_OBSERVED" for n in ("mf_nse.family_heads", "mf_nse.source_head",
                "mf_nse.route_match_head", "mf_nse.sip_head", "mf_tagging.head")},
            "evidence": "SANITIZED_READONLY_FIXTURE",
            "version": 1, "read_only": True, "target": "fixture-database-identity",
            "catalogue": {"version": 1}, "nse": {"sch_head": None},
            "nav": {"snapshot": 1}, "tags": {"snapshot": 1},
            "identity": {"database": "mfdataindia", "current_user": "mfdata_verified_reader",
                         "session_user": "mfdata_verified_reader", "method": "fresh_config_connection"},
        },
        "candidate_lookup": {
            "name": p.SERVICE + "/revisions/" + p.CANDIDATE,
            "http_status": 404,
        },
    }
    baseline["inventory_evidence"] = {
        "jobs": {"parent": p.SERVICE.rsplit("/services/", 1)[0],
                 "response": {"jobs": deepcopy([baseline["job"]] + baseline["other_jobs"]), "nextPageToken": ""}},
        "schedules": {"parent": p.SERVICE.rsplit("/services/", 1)[0],
                      "response": {"jobs": deepcopy(baseline["schedules"]), "nextPageToken": ""}},
    }
    revision = deepcopy(template)
    revision.pop("revision")
    revision["containers"][0]["image"] = p.CURRENT_IMAGE
    revision.update(name=p.SERVICE + "/revisions/" + p.PREDECESSOR,
                    conditions=[{"type": "Ready", "state": "CONDITION_SUCCEEDED"}],
                    containerStatuses=[{"name": "fixture-container", "imageDigest": p.CURRENT_IMAGE}])
    baseline["predecessor_revision"] = revision
    baseline["predecessor_image"] = predecessor_image
    image = deepcopy(api.image)
    return baseline, admission, image


def plan_for(inputs):
    b, a, i = inputs
    return p.prepare(b, p.fingerprint(b), a, i)


def staged(inputs):
    b, _, _ = inputs
    plan = plan_for(inputs)
    observed = deepcopy(b)
    template = deepcopy(plan["request_for_future_review"]["body"]["template"])
    observed["service"].update(
        template=template,
        etag="new-fixture-etag", generation="2", observedGeneration="2",
        latestCreatedRevision=p.CANDIDATE,
        latestReadyRevision=p.CANDIDATE,
        terminalCondition={"state": "CONDITION_SUCCEEDED"},
    )
    revision = deepcopy(template)
    revision.pop("revision")
    revision.update(
        name=p.SERVICE + "/revisions/" + p.CANDIDATE,
        conditions=[{"type": "Ready", "state": "CONDITION_SUCCEEDED"}],
    )
    observed["candidate_revision"] = revision
    observed["candidate_lookup"]["http_status"] = 200
    return b, observed, plan


def test_prepare_is_offline_deterministic_and_preserves_traffic(inputs, monkeypatch):
    import socket

    monkeypatch.setattr(socket, "socket", lambda *a, **k: pytest.fail("no network"))
    b, _, _ = inputs
    before = deepcopy(b)
    plan = plan_for(inputs)
    assert b == before and plan == plan_for(inputs)
    request = plan["request_for_future_review"]
    assert request["updateMask"] == "template" and set(request["body"]) == {
        "name",
        "etag",
        "template",
    }
    assert "traffic" not in request["body"] and not plan["traffic_change"]
    assert plan["authority"] == "NONE_SOURCE_REVIEW_ONLY"
    assert plan["candidate_tag"] is None and not plan["job_execution"]
    p.assert_before(b, deepcopy(b), p.CANDIDATE)
    p.assert_after(*staged(inputs), inputs[2], inputs[1])


@pytest.mark.parametrize(
    "kind",
    [
        "timeout",
        "scale",
        "entrypoint",
        "secret",
        "pool",
        "public",
        "latest",
        "unsettled",
        "reused",
        "job",
        "source",
        "image",
        "admission",
        "observation",
        "label",
    ],
)
def test_admission_source_runtime_and_reconciliation_fail_closed(inputs, kind):
    b, a, i = inputs
    t = b["service"]["template"]
    if kind == "timeout":
        t["timeout"] = "60s"
    elif kind == "scale":
        t["scaling"]["maxInstanceCount"] = 3
    elif kind == "entrypoint":
        t["containers"][0]["args"] = ["values_app:create_app"]
    elif kind == "secret":
        t["containers"][0]["env"][1]["valueSource"]["secretKeyRef"]["version"] = "latest"
    elif kind == "pool":
        t["containers"][0]["env"][2]["value"] = "0"
    elif kind == "public":
        b["iam"]["bindings"][0]["members"].append("allUsers")
    elif kind == "latest":
        b["service"]["traffic"][0]["type"] = "TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST"
    elif kind == "unsettled":
        b["service"]["reconciling"] = True
    elif kind == "reused":
        b["candidate_lookup"]["http_status"] = 200
    elif kind == "job":
        b["job"]["template"]["template"]["maxRetries"] = 1
    elif kind == "source":
        a._api.main_sha = "f" * 40
    elif kind == "image":
        i["registry"] = "other"
    elif kind == "admission":
        a._api.run["event"] = "workflow_dispatch"
    elif kind == "observation":
        i["observations"][1]["config_digest"] = "sha256:" + "e" * 64
    elif kind == "label":
        i["observations"][0]["labels"]["org.opencontainers.image.revision"] = "f" * 40
    with pytest.raises(p.ReleaseError):
        plan_for(inputs)


@pytest.mark.parametrize("key", ["iam", "job", "other_jobs", "database", "schedules", "predecessor_revision", "predecessor_image"])
def test_before_and_after_external_contexts_cannot_drift(inputs, key):
    b, observed, plan = staged(inputs)
    observed[key] = {"changed": "SYNTHETIC_SECRET_MARKER"}
    with pytest.raises(p.ReleaseError, match="PRESERVATION"):
        p.assert_after(b, observed, plan, inputs[2], inputs[1])
    before = deepcopy(b)
    before[key] = observed[key]
    with pytest.raises((p.ReleaseError, KeyError, TypeError)):
        p.assert_before(b, before, p.CANDIDATE)


@pytest.mark.parametrize("change", ["plan", "unknown_config", "revision", "traffic"])
def test_after_assertion_rejects_tampered_plan_or_service(inputs, change):
    b, observed, plan = staged(inputs)
    if change == "plan":
        plan["request_for_future_review"]["body"]["template"]["timeout"] = "60s"
        observed["service"]["template"]["timeout"] = "60s"
    elif change == "unknown_config":
        observed["service"]["futureConfig"]["keep"] = False
    elif change == "revision":
        observed["candidate_revision"]["containers"][0]["args"] = ["wrong"]
    else:
        observed["service"]["traffic"][0]["tag"] = "new-tag"
    with pytest.raises(p.ReleaseError):
        p.assert_after(b, observed, plan, inputs[2], inputs[1])


def test_no_traffic_candidate_cannot_be_smoked_at_old_url(inputs):
    b, observed, plan = staged(inputs)
    with pytest.raises(p.ReleaseError, match="HTTP_ROUTE_UNAVAILABLE"):
        p.assert_routed(observed["service"], b, plan, inputs[2], inputs[1])
    observed["service"]["traffic"] = [{"type": p.REVISION, "revision": p.CANDIDATE, "percent": 100}]
    observed["service"]["trafficStatuses"] = deepcopy(observed["service"]["traffic"])
    p.assert_routed(observed["service"], b, plan, inputs[2], inputs[1])
    with pytest.raises(p.ReleaseError, match="CONFIGURATION"):
        p.assert_after(b, observed, plan, inputs[2], inputs[1])


def test_cli_create_only_and_errors_value_free(inputs, tmp_path, capsys, monkeypatch):
    b, a, i = inputs
    for name, value in (("baseline", b), ("image", i)):
        (tmp_path / name).write_text(json.dumps(value))
    output = tmp_path / "plan"
    args = [
        "--baseline",
        str(tmp_path / "baseline"),
        "--baseline-sha256",
        p.fingerprint(b),
        "--run-id", "123", "--run-attempt", "2",
        "--image",
        str(tmp_path / "image"),
        "--output",
        str(output),
    ]
    monkeypatch.setattr(p.release, "GitHubAPI", lambda token: a._api)
    assert p.main(args) == 0
    original = output.read_bytes()
    assert p.main(args) == 1 and output.read_bytes() == original
    (tmp_path / "image").write_text("SYNTHETIC_SECRET_MARKER")
    assert p.main(args) == 1
    assert "SYNTHETIC_SECRET_MARKER" not in capsys.readouterr().out


class Fake:
    def __init__(self):
        self.calls = []

    def __call__(self, path, query=None, *, status=200, auth=True):
        self.calls.append((path, query, status, auth))
        if status != 200:
            return None
        if path == "/api/health":
            return {"ok": True}
        if path == "/openapi.json":
            # The sealed FL03 smoke checks its release's schema even as the
            # current family-discovery contract evolves on later branches.
            c = json.loads(subprocess.check_output(
                ["git", "show", f"{smoke.SOURCE}:contracts/mfdataindia-family-discovery-v2.json"],
                cwd=ROOT,
            ))
            for other in (
                "/api/fund-families",
                "/api/internal/v1/fund-roster",
                "/api/nse/v2/funds/{code}",
            ):
                c["paths"][other] = {}
            return c
        if path.startswith("/api/nse"):
            return {"version": "nse-sch44-paired-v2", "state": "AVAILABLE"}
        if path != smoke.PATH:
            return {"total": 75}
        q = query or {}
        number = int(q.get("page", 1))
        total = 75
        rows = [
            {
                "tlws_mf_id": "fixture-" + str(n),
                "plan_type": "REGULAR",
                "plan_source": "COLUMN",
                "latest_nav": None if n == 0 else 10,
                "latest_nav_date": None if n == 0 else "2026-12-09",
                "mapping_status": "mapped",
                "broad_family": "equity",
                "scheme_category": "fixture-category",
                "collections": ["childrens_funds"],
            }
            for n in range(75)
        ]
        rows = rows[(number - 1) * 50 : number * 50]
        if q.get("collection"):
            rows, total = rows[:1], 2
        if q.get("broad_family"):
            rows, total = [], 0
        return {
            "plan": "regular",
            "total": total,
            "results": rows,
            "mapping_sha256": smoke.MAPPING_HASH,
            "catalogue_revision": "a" * 64,
            "broad_family_counts": {"equity": 75, "debt": 0},
            "broad_family_labels": {"equity": "Equity", "debt": "Debt"},
        }


def test_smoke_exact_contract_childrens_and_no_metric_claims():
    get = Fake()
    result = smoke.run(get)
    assert result["total_families"] == 75 and result["childrens_families"] == 2
    assert len(get.calls) <= smoke.MAX_GETS
    child = next(q for _, q, _, _ in get.calls if q and q.get("collection"))
    assert child["per_page"] == 1 and child["expected_revision"] == "a" * 64
    assert get.calls[-1][2:] == (403, False)


@pytest.mark.parametrize("bad", ["revision", "nav_date", "plan", "counts", "openapi"])
def test_smoke_faults_stop_without_false_success(bad):
    base = Fake()

    def get(path, query=None, **kw):
        result = base(path, query, **kw)
        if path == "/openapi.json" and bad == "openapi":
            result["openapi"] = "changed"
        if path == smoke.PATH and kw.get("status", 200) == 200:
            if bad == "revision" and query.get("expected_revision"):
                result["catalogue_revision"] = "b" * 64
            if bad == "counts":
                result["total"] = 99
            if result["results"]:
                if bad == "nav_date":
                    result["results"][0]["latest_nav_date"] = "2026-12-09"
                if bad == "plan":
                    result["results"][0]["plan_type"] = "DIRECT"
        return result

    with pytest.raises(smoke.SmokeError):
        smoke.run(get)


def test_smoke_transport_bounds_no_retry_or_secret_output(monkeypatch, capsys):
    http = smoke.Http.__new__(smoke.Http)
    http.started = 0
    http.requests = []
    http.token = "SYNTHETIC_SECRET_MARKER"

    class Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *a):
            pass

        def read(self, n):
            return b"x" * (smoke.MAX_BYTES + 1)

    calls = []
    http.opener = SimpleNamespace(open=lambda request, **kw: calls.append(request) or Response())
    monkeypatch.setattr(smoke, "monotonic", lambda: 1)
    with pytest.raises(smoke.SmokeError, match="RESPONSE_BOUND"):
        http(smoke.PATH)
    assert len(calls) == 1
    http.requests = [{}] * smoke.MAX_GETS
    with pytest.raises(smoke.SmokeError, match="REQUEST_BOUND"):
        http(smoke.PATH)
    assert len(calls) == 1
    monkeypatch.setattr(
        smoke,
        "Http",
        lambda: (_ for _ in ()).throw(RuntimeError("SYNTHETIC_SECRET_MARKER")),
    )
    routing = json.dumps(
        {
            "source_sha": smoke.SOURCE,
            "revision": smoke.CANDIDATE,
            "routing_snapshot_sha256": "a" * 64,
        }
    )
    assert smoke.main([routing]) == 1
    assert "SYNTHETIC_SECRET_MARKER" not in capsys.readouterr().out


def test_readonly_capture_uses_closed_get_inventory_and_rejects_partial_lists(inputs):
    import capture_fl03_release_readonly as c

    b, _, _ = inputs
    calls = []

    def get(url):
        calls.append(url)
        key = next(k for k, v in c.URLS.items() if v == url)
        if key == "candidate_lookup":
            return 404, {}
        return 200, {"jobs": b[key]} if key in ("other_jobs", "schedules") else b[key]

    result = c.capture(get, b["database"], b["predecessor_image"])
    assert result == {k: v for k, v in b.items() if k != "inventory_evidence"}
    assert len(calls) == 7 and len(set(calls)) == 7
    # The unchanged historical collector is not a complete fresh-main adapter.
    with pytest.raises(p.ReleaseError, match="INVENTORY_INCOMPLETE"):
        p.validate_snapshot(result, p.CANDIDATE)

    def partial(url):
        status, body = get(url)
        if url == c.URLS["other_jobs"]:
            body["nextPageToken"] = "SYNTHETIC_SECRET_MARKER"
        return status, body

    with pytest.raises(p.ReleaseError, match="PAGINATION_REQUIRED"):
        c.capture(partial, b["database"], b["predecessor_image"])


@pytest.mark.parametrize("field", ["manifest_digest", "platform_digest", "config_digest", "labels"])
def test_assertions_bind_all_plan_image_fields_to_original_evidence(inputs, field):
    b, observed, plan = staged(inputs)
    original_hash = plan["image_binding_sha256"]
    if field == "labels":
        plan["image"][field]["fixture-label"] = "substituted"
    else:
        plan["image"][field] = "sha256:" + "e" * 64
    if field == "manifest_digest":
        for template in (
            plan["request_for_future_review"]["body"]["template"],
            observed["service"]["template"],
            observed["candidate_revision"],
        ):
            template["containers"][0]["image"] = p.REGISTRY + "@" + plan["image"][field]
    elif field == "platform_digest":
        observed["candidate_revision"]["containers"][0]["image"] = (
            p.REGISTRY + "@" + plan["image"][field]
        )
    assert plan["image_binding_sha256"] == original_hash
    with pytest.raises(p.ReleaseError, match="PLAN_BINDING_DIFFERS"):
        p.assert_after(b, observed, plan, inputs[2], inputs[1])
    with pytest.raises(p.ReleaseError, match="PLAN_BINDING_DIFFERS"):
        p.assert_routed(observed["service"], b, plan, inputs[2], inputs[1])


@pytest.mark.parametrize("change", ["observation", "hash", "unstable", "source"])
def test_original_image_evidence_is_required_and_revalidated(inputs, change):
    b, observed, plan = staged(inputs)
    image = deepcopy(inputs[2])
    if change == "hash":
        plan["image_binding_sha256"] = "e" * 64
    elif change == "observation":
        image["observations"][0]["observed_at"] = "2026-12-10T00:59:00+00:00"
    elif change == "unstable":
        image["observations"][1]["config_digest"] = "sha256:" + "e" * 64
        plan["image_binding_sha256"] = p.fingerprint(image)
    else:
        image["source_sha"] = "e" * 40
        plan["image_binding_sha256"] = p.fingerprint(image)
    cause = {"unstable": "IMAGE_BINDING_UNSTABLE", "source": "IMAGE_SOURCE_DIFFERS"}.get(change, "PLAN_BINDING_DIFFERS")
    with pytest.raises(p.ReleaseError, match=cause):
        p.assert_after(b, observed, plan, image, inputs[1])


def test_original_evidence_allows_observed_platform_digest(inputs):
    b, observed, plan = staged(inputs)
    observed["candidate_revision"]["containers"][0]["image"] = (
        p.REGISTRY + "@" + inputs[2]["observations"][0]["platform_digest"]
    )
    p.assert_after(b, observed, plan, inputs[2], inputs[1])


def test_serialized_admission_cannot_be_used_as_trusted_context(inputs):
    b, a, i = inputs
    with pytest.raises(p.ReleaseError, match="TRUSTED_CONSUMER"):
        p.prepare(b, p.fingerprint(b), a.evidence()["decision"], i)



@pytest.mark.parametrize("fault", ["template_child", "revision_index", "not_ready", "changed_bytes", "wrong_child", "duplicate_platform", "wrong_config", "runtime", "status_digest"])
def test_predecessor_index_and_revision_are_separate_fail_closed_pins(inputs, monkeypatch, fault):
    b, _, _ = inputs
    if fault == "template_child":
        b["service"]["template"]["containers"][0]["image"] = p.CURRENT_IMAGE
    elif fault == "revision_index":
        b["predecessor_revision"]["containers"][0]["image"] = p.CURRENT_TEMPLATE_IMAGE
    elif fault == "not_ready":
        b["predecessor_revision"]["conditions"][0]["state"] = "CONDITION_FAILED"
    elif fault == "changed_bytes":
        b["predecessor_image"]["config_json"] += " "
    elif fault == "status_digest":
        b["predecessor_revision"]["containerStatuses"][0]["imageDigest"] = p.CURRENT_TEMPLATE_IMAGE
    elif fault == "runtime":
        b["predecessor_revision"]["containers"][0]["args"] = ["substituted"]
    else:
        image = b["predecessor_image"]
        index = json.loads(image["index_json"])
        if fault == "wrong_child":
            index["manifests"][0]["digest"] = "sha256:" + "e" * 64
        elif fault == "duplicate_platform":
            index["manifests"].append(deepcopy(index["manifests"][0]))
        else:
            platform = json.loads(image["platform_json"])
            platform["config"]["digest"] = "sha256:" + "e" * 64
            image["platform_json"] = json.dumps(platform)
            child = "sha256:" + p.hashlib.sha256(image["platform_json"].encode()).hexdigest()
            monkeypatch.setattr(p, "CURRENT_IMAGE", p.REGISTRY + "@" + child)
            b["predecessor_revision"]["containers"][0]["image"] = p.CURRENT_IMAGE
            b["predecessor_revision"]["containerStatuses"][0]["imageDigest"] = p.CURRENT_IMAGE
            index["manifests"][0].update(digest=child, size=len(image["platform_json"].encode()))
        # Synthetic fixture pins let this case reach the relationship check;
        # production pins remain fixed and cannot come from caller evidence.
        image["index_json"] = json.dumps(index)
        monkeypatch.setattr(p, "CURRENT_TEMPLATE_IMAGE", p.REGISTRY + "@sha256:" + p.hashlib.sha256(image["index_json"].encode()).hexdigest())
        b["service"]["template"]["containers"][0]["image"] = p.CURRENT_TEMPLATE_IMAGE
    with pytest.raises(p.ReleaseError, match="PREDECESSOR"):
        plan_for(inputs)


def test_valid_predecessor_pair_keeps_both_original_references(inputs):
    b, _, _ = inputs
    before = deepcopy(b)
    p.validate_snapshot(b, p.CANDIDATE)
    assert b == before
    assert b["service"]["template"]["containers"][0]["image"] == p.CURRENT_TEMPLATE_IMAGE
    assert b["predecessor_revision"]["containers"][0]["image"] == p.CURRENT_IMAGE
    assert p.CURRENT_TEMPLATE_IMAGE != p.CURRENT_IMAGE
    p.assert_after(*staged(inputs), inputs[2], inputs[1])
