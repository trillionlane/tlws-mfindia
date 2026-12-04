"""Finite private-activation ordering and captured-traffic recovery, no provider."""

from copy import deepcopy
import importlib
import json
from pathlib import Path
import sys
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(ROOT / "scripts"))
c = importlib.import_module("nse_ops.controller")
a = importlib.import_module("nse_ops.private_activation")


def original():
    return {
        "name": c.SERVICE,
        "etag": "fixture-v1",
        "ingress": "INGRESS_TRAFFIC_INTERNAL_ONLY",
        "template": {
            "serviceAccount": a.READER,
            "containers": [
                {
                    "image": "prior-image",
                    "command": ["uvicorn"],
                    "args": ["previous:factory"],
                    "env": [
                        {
                            "name": "MFDATAINDIA_DSN",
                            "valueSource": {
                                "secretKeyRef": {
                                    "secret": "tlws-mf-review-read-dsn-dev",
                                    "version": "latest",
                                }
                            },
                        },
                        {"name": "UNCHANGED_SETTING", "value": "retained"},
                    ],
                }
            ],
        },
        "traffic": [{"type": a.REVISION, "revision": "prior-ready", "percent": 100}],
        "trafficStatuses": [{"type": a.REVISION, "revision": "prior-ready", "percent": 100}],
    }


def manifest(service):
    return c.Manifest.model_validate(
        {
            "format": "mfdata-nse-dev-operation-v1",
            "action": "private-activation",
            "operation_id": "op-nse261202a",
            "controller_git_sha": "a" * 40,
            "runtime_bundle_sha256": c.bundle()[1],
            "expires_at": "2099-12-02T18:00:00Z",
            "service_sha256": c.digest(service),
            "probe_template_sha256": "0" * 64,
            "probe": {
                "canonical_origin": "https://tlws-mf-data-dev-kazxufb4wa-el.a.run.app",
                "candidate_origin": "https://nse-v2-review---tlws-mf-data-dev-kazxufb4wa-el.a.run.app",
                "amfi_code": 123456,
                "family_id": "synthetic-family",
                "source_snapshot_id": "00000000-0000-0000-0000-000000000001",
                "match_run_id": "00000000-0000-0000-0000-000000000002",
                "source_sha256": "0" * 64,
                "source_generation": 1,
                "match_generation": 1,
                "population": {"source_occurrences": 13912},
            },
        }
    )


class ServiceCloud:
    def __init__(self, service):
        self.service = deepcopy(service)
        self.patches = []
        self.intents = []

    def intent(self, manifest, stage):
        assert stage not in self.intents
        self.intents.append(stage)

    def command(self, *args, **kwargs):
        return {"bindings": []}

    def request(self, host, method, path, value=None):
        if method == "GET" and "/revisions/" in path:
            return {
                **deepcopy(self.service["template"]),
                "conditions": [{"type": "Ready", "state": "CONDITION_SUCCEEDED"}],
            }
        if method == "GET":
            return deepcopy(self.service)
        assert method == "PATCH" and value["etag"] == self.service["etag"]
        self.patches.append(deepcopy(value))
        if "template" in value:
            self.service["template"] = value["template"]
        self.service["traffic"] = deepcopy(value["traffic"])
        self.service["trafficStatuses"] = [
            {**deepcopy(t), **({"uri": "https://synthetic.invalid/"} if t.get("tag") else {})}
            for t in value["traffic"]
        ]
        self.service["etag"] += "x"
        return {
            "name": c.PARENT + "/operations/fixture",
            "done": True,
            "response": deepcopy(self.service),
        }


def image():
    return {
        "config_digest": c.PROFILE["application"]["config_digest"],
        "resolved_image": "image@" + c.PROFILE["application"]["platform_digest"],
    }


def test_stage_ready_private_precheck_promotion_postcheck_in_order(tmp_path):
    service = original()
    cloud = ServiceCloud(service)
    phases = []

    def probe(_cloud, _manifest, phase):
        phases.append(phase)
        assert a.serving(cloud.service) == (
            "prior-ready" if phase == "pre" else "tlws-mf-data-dev-op-nse261202a"
        )
        return {"state": "PASSED"}

    with (
        mock.patch("nse_ops.target_policy.verify"),
        mock.patch("mfdataindia.review.image_provenance.verify_image", return_value=image()),
        mock.patch.object(a, "probe", probe),
    ):
        outcome = a.activate(manifest(service), cloud, tmp_path)
    assert phases == ["pre", "post"] and len(cloud.patches) == 2
    assert outcome["consumer_acceptance"] == "NOT_OBSERVED"
    env = cloud.service["template"]["containers"][0]["env"]
    assert next(v for v in env if v["name"] == "UNCHANGED_SETTING") == {
        "name": "UNCHANGED_SETTING",
        "value": "retained",
    }
    candidate_container = cloud.service["template"]["containers"][0]
    assert candidate_container["command"] == ["/app/.venv/bin/python"]
    assert candidate_container["args"] == ["-B", "-c", a.PAIRED_APP_LAUNCHER]


def test_wheel_launcher_checks_packaged_reference_before_startup(tmp_path):
    from mfdataindia.nse import contract, paired_read_profile

    installed_reference = "/app/contracts/mfdataindia-nse-paired-installed-v2.json"
    assert installed_reference in a.PAIRED_APP_LAUNCHER
    reference_file = tmp_path / "mfdataindia-nse-paired-installed-v2.json"
    reference_file.write_bytes((ROOT / "contracts" / reference_file.name).read_bytes())
    launcher = a.PAIRED_APP_LAUNCHER.replace(installed_reference, str(reference_file))
    with mock.patch.object(paired_read_profile, "REFERENCE"), mock.patch("uvicorn.run") as run:
        exec(compile(launcher, "paired-app-launcher", "exec"), {})
        assert paired_read_profile.REFERENCE == reference_file
        run.assert_called_once_with("mfdataindia.nse.read_app:create_enabled_app", factory=True,
                                    host="0.0.0.0", port=8080, access_log=False)
        run.reset_mock()
        reference_file.write_bytes(b"modified")
        with pytest.raises(contract.ImportError, match="PAIRED_READ_REFERENCE_DIFFERS"):
            exec(compile(launcher, "paired-app-launcher", "exec"), {})
        run.assert_not_called()


def test_failed_postcheck_recovers_only_captured_core_traffic(tmp_path):
    service = original()
    cloud = ServiceCloud(service)
    known = {}

    def probe(_cloud, _manifest, phase):
        if phase == "post":
            raise ValueError("POSTCHECK_FAILED")
        return {"state": "PASSED"}

    with (
        mock.patch("nse_ops.target_policy.verify"),
        mock.patch("mfdataindia.review.image_provenance.verify_image", return_value=image()),
        mock.patch.object(a, "probe", probe),
        pytest.raises(ValueError),
    ):
        a.activate(manifest(service), cloud, tmp_path, known=known)
    assert len(cloud.patches) == 3 and a.serving(cloud.service) == "prior-ready"
    assert known["service_effect"] == "PREVIOUS_CORE_TRAFFIC_RESTORED"
    assert cloud.service["template"]["containers"][0]["image"] == c.PROFILE["application"]["image"]
    assert all("/secrets" not in key for patch in cloud.patches for key in patch)


def test_not_ready_candidate_is_never_promoted(tmp_path):
    service = original()
    cloud = ServiceCloud(service)
    with (
        mock.patch("nse_ops.target_policy.verify"),
        mock.patch("mfdataindia.review.image_provenance.verify_image", return_value=image()),
        mock.patch.object(a, "ready", side_effect=ValueError("NOT_READY")),
        mock.patch.object(a, "probe") as probe,
        pytest.raises(ValueError),
    ):
        a.activate(manifest(service), cloud, tmp_path)
    assert len(cloud.patches) == 1 and a.serving(cloud.service) == "prior-ready"
    probe.assert_not_called()


def test_wrong_reader_connection_is_rejected_before_service_patch(tmp_path):
    service = original()
    service["template"]["containers"][0]["env"][0] = {
        "name": "MFDATAINDIA_DSN",
        "value": "SYNTHETIC_NOT_A_REAL_DSN",
    }
    cloud = ServiceCloud(service)
    with (
        mock.patch("nse_ops.target_policy.verify"),
        mock.patch("mfdataindia.review.image_provenance.verify_image", return_value=image()),
        pytest.raises(ValueError),
    ):
        a.activate(manifest(service), cloud, tmp_path)
    assert cloud.patches == []


def test_same_secret_basename_in_another_project_is_rejected():
    service = original()
    ref = service["template"]["containers"][0]["env"][0]["valueSource"]["secretKeyRef"]
    ref["secret"] = "projects/other-project/secrets/tlws-mf-review-read-dsn-dev"
    with pytest.raises(ValueError, match="NSE_CORE_READER_SECRET_DIFFERS"):
        a.validate_service(service)


@pytest.mark.parametrize("drift", ["args", "secret-version", "environment"])
def test_ready_revision_with_wrong_configuration_is_not_promoted(tmp_path, drift):
    service = original()

    class DriftCloud(ServiceCloud):
        def request(self, host, method, path, value=None):
            result = super().request(host, method, path, value)
            if "/revisions/" in path:
                container = result["containers"][0]
                if drift == "args":
                    container["args"] = ["previous:factory"]
                elif drift == "secret-version":
                    container["env"][0]["valueSource"]["secretKeyRef"]["version"] = "latest"
                else:
                    container["env"].append({"name": "PGPASSWORD", "value": "synthetic-only"})
            return result

    cloud = DriftCloud(service)
    with (
        mock.patch("nse_ops.target_policy.verify"),
        mock.patch("mfdataindia.review.image_provenance.verify_image", return_value=image()),
        mock.patch.object(a, "probe") as probe,
        pytest.raises(ValueError, match="NSE_CANDIDATE_CONFIGURATION_DIFFERS"),
    ):
        a.activate(manifest(service), cloud, tmp_path)
    probe.assert_not_called()
    assert len(cloud.patches) == 1 and a.serving(cloud.service) == "prior-ready"


def tagged_original():
    service = original()
    service["traffic"] = [
        {"type": a.REVISION, "revision": "prior-ready", "percent": 100, "tag": "stable"},
        {"type": a.REVISION, "revision": "older-ready", "percent": 0, "tag": "retained-review"},
        {"type": a.REVISION, "revision": "prior-ready", "percent": 0, "tag": "retained-alias"},
        {"type": a.REVISION, "revision": "spare-ready", "percent": 0},
    ]
    service["trafficStatuses"] = deepcopy(service["traffic"])
    return service


@pytest.fixture
def external_boundaries():
    with (
        mock.patch("nse_ops.target_policy.verify"),
        mock.patch("mfdataindia.review.image_provenance.verify_image", return_value=image()),
    ):
        yield


@pytest.mark.parametrize("fail_post", [False, True])
def test_complete_tags_and_zero_percent_targets_survive_all_stages(
    tmp_path, external_boundaries, fail_post
):
    service = tagged_original()
    captured = deepcopy(service["traffic"])
    cloud, known = ServiceCloud(service), {}

    def probe(_cloud, _manifest, phase):
        current = cloud.service["traffic"]
        assert current[:-1] == (
            captured if phase == "pre" else [{**r, "percent": 0} for r in captured]
        )
        assert current[-1]["tag"] == a.CANDIDATE_TAG
        if phase == "post" and fail_post:
            raise ValueError("POSTCHECK_FAILED")
        return {"state": "PASSED"}

    with mock.patch.object(a, "probe", probe):
        if fail_post:
            with pytest.raises(ValueError, match="POSTCHECK_FAILED"):
                a.activate(manifest(service), cloud, tmp_path, known=known)
        else:
            assert (
                a.activate(manifest(service), cloud, tmp_path, known=known)["state"]
                == "PRIVATE_ACTIVATION_VERIFIED"
            )
    assert cloud.patches[0]["traffic"][:-1] == captured
    assert cloud.patches[1]["traffic"][:-1] == [{**r, "percent": 0} for r in captured]
    if fail_post:
        assert len(cloud.patches) == 3 and cloud.service["traffic"] == captured
        assert cloud.patches[2]["traffic"] == captured
        assert cloud.patches[2]["etag"] == "fixture-v1xx"
        assert known["recovery_disposition"] == "CAPTURED_TRAFFIC_RESTORED"
    else:
        assert len(cloud.patches) == 2
    artifact = json.loads((tmp_path / "traffic-recovery.json").read_text())
    assert artifact["captured_traffic"] == captured


@pytest.mark.parametrize("target", ["serving", "zero-percent"])
def test_floating_latest_is_rejected_before_any_intent(tmp_path, external_boundaries, target):
    service = tagged_original()
    index = 0 if target == "serving" else 1
    service["traffic"][index]["type"] = "TRAFFIC_TARGET_ALLOCATION_TYPE_LATEST"
    service["traffic"][index].pop("revision")
    cloud = ServiceCloud(service)
    with pytest.raises(ValueError, match="NSE_CORE_FLOATING_OR_UNKNOWN_TRAFFIC"):
        a.activate(manifest(service), cloud, tmp_path)
    assert cloud.intents == [] and cloud.patches == []


@pytest.mark.parametrize("qualified", [False, True])
def test_staging_pins_observed_latest_without_moving_traffic(tmp_path, external_boundaries, qualified):
    service = tagged_original()
    service["traffic"][0].pop("tag")
    service["trafficStatuses"][0].pop("tag")
    captured = deepcopy(service["traffic"])
    service["latestReadyRevision"] = captured[0]["revision"]
    service["traffic"][0] = {"type": a.LATEST, "percent": 100}
    service["trafficStatuses"][0]["type"] = a.LATEST
    if qualified:
        prefix = c.SERVICE + "/revisions/"
        service["latestReadyRevision"] = prefix + service["latestReadyRevision"]
        service["traffic"][1]["revision"] = prefix + service["traffic"][1]["revision"]
    cloud = ServiceCloud(service)

    def probe(_cloud, _manifest, phase):
        if phase == "pre":
            assert a.serving(cloud.service) == captured[0]["revision"]
        return {"state": "PASSED"}

    with mock.patch.object(a, "probe", probe):
        assert a.activate(manifest(service), cloud, tmp_path)["state"] == "PRIVATE_ACTIVATION_VERIFIED"
    assert cloud.patches[0]["traffic"][:-1] == captured
    assert cloud.patches[0]["traffic"][-1]["percent"] == 0
    assert cloud.patches[1]["traffic"][:-1] == [{**row, "percent": 0} for row in captured]


def test_latest_disagrees_with_observed_revision(tmp_path, external_boundaries):
    service = original()
    service["latestReadyRevision"] = "different-ready"
    service["traffic"][0] = {"type": a.LATEST, "percent": 100}
    service["trafficStatuses"][0]["type"] = a.LATEST
    cloud = ServiceCloud(service)
    with pytest.raises(ValueError, match="NSE_CORE_TRAFFIC_READBACK_DIFFERS"):
        a.activate(manifest(service), cloud, tmp_path)
    assert cloud.patches == [] and cloud.intents == []


@pytest.mark.parametrize("fail_post", [False, True])
def test_activation_recovery_uses_the_staged_platform_revision(tmp_path, external_boundaries, fail_post):
    service = original()
    previous = "tlws-mf-data-dev-00037-hpr"
    candidate = "tlws-mf-data-dev-op-nse261204a2"
    service["traffic"] = [
        {"type": a.REVISION, "revision": previous, "percent": 100},
        {"type": a.REVISION, "revision": candidate, "tag": a.CANDIDATE_TAG},
    ]
    service["trafficStatuses"] = deepcopy(service["traffic"])
    service["template"]["revision"] = candidate
    container = service["template"]["containers"][0]
    container.update(image=c.PROFILE["application"]["image"], command=["/app/.venv/bin/python"],
                     args=["-B", "-c", a.PAIRED_APP_LAUNCHER])
    container["env"][0]["valueSource"]["secretKeyRef"]["version"] = "1"
    container["env"].append({"name": "DEPLOYMENT_GIT_SHA", "value": c.PROFILE["application"]["source_commit"]})

    class ResolvedImageCloud(ServiceCloud):
        def request(self, host, method, path, value=None):
            reply = super().request(host, method, path, value)
            if method == "GET" and "/revisions/" in path:
                reply["containers"][0]["image"] = (
                    container["image"].split("@", 1)[0] + "@" + c.PROFILE["application"]["platform_digest"]
                )
            return reply

    cloud = ResolvedImageCloud(service)
    phases = []

    def probe(_cloud, _manifest, phase):
        phases.append(phase)
        assert a.serving(cloud.service) == (previous if phase == "pre" else candidate)
        if phase == "post" and fail_post:
            raise ValueError("POSTCHECK_FAILED")
        return {"state": "PASSED"}

    approved = manifest(service).model_copy(update={"operation_id": "op-nse261204a3"})
    with mock.patch.object(a, "probe", probe):
        if fail_post:
            with pytest.raises(ValueError, match="POSTCHECK_FAILED"):
                a.activate(approved, cloud, tmp_path)
        else:
            outcome = a.activate(approved, cloud, tmp_path)
            assert outcome["state"] == "PRIVATE_ACTIVATION_VERIFIED" and outcome["candidate"] == candidate
    assert phases == ["pre", "post"]
    assert cloud.intents == (["promote-candidate", "recover-traffic"] if fail_post else ["promote-candidate"])
    assert all("template" not in request for request in cloud.patches)
    assert a.serving(cloud.service) == (previous if fail_post else candidate)


@pytest.mark.parametrize("collision", ["candidate-tag", "candidate-revision"])
def test_candidate_collision_is_rejected_without_retargeting_existing_tags(
    tmp_path, external_boundaries, collision
):
    service = tagged_original()
    if collision == "candidate-tag":
        service["traffic"][1]["tag"] = a.CANDIDATE_TAG
    else:
        service["traffic"][1]["revision"] = "tlws-mf-data-dev-op-nse261202a"
    service["trafficStatuses"] = deepcopy(service["traffic"])
    cloud = ServiceCloud(service)
    with pytest.raises(ValueError, match="NSE_CORE_CANDIDATE_TRAFFIC_COLLISION"):
        a.activate(manifest(service), cloud, tmp_path)
    assert cloud.intents == [] and cloud.patches == []
    assert cloud.service == service


def test_capture_requires_actual_statuses_including_tags(tmp_path, external_boundaries):
    service = tagged_original()
    service["trafficStatuses"][0].pop("tag")
    cloud = ServiceCloud(service)
    with pytest.raises(ValueError, match="NSE_CORE_TRAFFIC_READBACK_DIFFERS"):
        a.activate(manifest(service), cloud, tmp_path)
    assert cloud.intents == [] and cloud.patches == []


@pytest.mark.parametrize("phase", ["staged", "promoted"])
def test_actual_readback_cannot_drop_zero_percent_targets(tmp_path, external_boundaries, phase):
    service = tagged_original()

    class DroppedTargetCloud(ServiceCloud):
        def request(self, host, method, path, value=None):
            result = super().request(host, method, path, value)
            expected_count = 1 if phase == "staged" else 2
            if len(self.patches) == expected_count and "trafficStatuses" in result:
                result["trafficStatuses"] = [
                    r for r in result["trafficStatuses"] if r.get("tag") != "retained-review"
                ]
            return result

    cloud, known = DroppedTargetCloud(service), {}
    with (
        mock.patch.object(a, "probe", return_value={"state": "PASSED"}),
        pytest.raises(
            ValueError,
            match="NSE_CORE_TRAFFIC_READBACK_DIFFERS"
            if phase == "staged"
            else "NSE_CORE_PROMOTION_UNVERIFIED",
        ),
    ):
        a.activate(manifest(service), cloud, tmp_path, known=known)
    assert len(cloud.patches) == (1 if phase == "staged" else 2)
    assert "recover-traffic" not in cloud.intents


def test_unverified_promotion_response_creates_no_recovery_ownership_witness(
    tmp_path, external_boundaries
):
    service = tagged_original()

    class BadResponseCloud(ServiceCloud):
        def request(self, host, method, path, value=None):
            result = super().request(host, method, path, value)
            if method == "PATCH" and len(self.patches) == 2:
                result["response"]["trafficStatuses"][0].pop("tag")
            return result

    cloud, known = BadResponseCloud(service), {}
    with (
        mock.patch.object(a, "probe", return_value={"state": "PASSED"}),
        pytest.raises(ValueError, match="NSE_CORE_TRAFFIC_READBACK_DIFFERS"),
    ):
        a.activate(manifest(service), cloud, tmp_path, known=known)
    assert len(cloud.patches) == 2 and "recover-traffic" not in cloud.intents
    assert known["service_effect"] == "PROMOTION_OUTCOME_UNCONFIRMED"
    assert known["recovery_disposition"] == "INSPECT_ONLY_UNVERIFIED_OWNERSHIP"


@pytest.mark.parametrize("change", ["zero-tag", "serving-tag", "configuration", "etag"])
def test_recovery_never_overwrites_unexpected_service_changes(
    tmp_path, external_boundaries, change
):
    service = tagged_original()
    cloud, known = ServiceCloud(service), {}

    def probe(_cloud, _manifest, phase):
        if phase == "post":
            if change == "zero-tag":
                row = {
                    "type": a.REVISION,
                    "revision": "external-ready",
                    "percent": 0,
                    "tag": "external-tag",
                }
                cloud.service["traffic"].append(deepcopy(row))
                cloud.service["trafficStatuses"].append(row)
            elif change == "serving-tag":
                cloud.service["traffic"][0]["tag"] = "external-retag"
                cloud.service["trafficStatuses"][0]["tag"] = "external-retag"
            elif change == "configuration":
                cloud.service["labels"] = {"external": "change"}
            cloud.service["etag"] += "-external"
            raise ValueError("POSTCHECK_FAILED")
        return {"state": "PASSED"}

    with mock.patch.object(a, "probe", probe), pytest.raises(ValueError, match="POSTCHECK_FAILED"):
        a.activate(manifest(service), cloud, tmp_path, known=known)
    assert len(cloud.patches) == 2 and "recover-traffic" not in cloud.intents
    assert cloud.service["etag"].endswith("-external")
    assert known["recovery_disposition"] == "INSPECT_ONLY_UNVERIFIED_OWNERSHIP"


def test_lost_promotion_acknowledgement_is_inspect_only_without_recovery_write(
    tmp_path, external_boundaries
):
    service = tagged_original()

    class LostAckCloud(ServiceCloud):
        def request(self, host, method, path, value=None):
            result = super().request(host, method, path, value)
            if method == "PATCH" and len(self.patches) == 2:
                raise c.RemoteUnknown("NSE_REMOTE_OUTCOME_UNKNOWN")
            return result

    cloud, known = LostAckCloud(service), {}
    with (
        mock.patch.object(a, "probe", return_value={"state": "PASSED"}),
        pytest.raises(c.RemoteUnknown),
    ):
        a.activate(manifest(service), cloud, tmp_path, known=known)
    assert a.serving(cloud.service) == "tlws-mf-data-dev-op-nse261202a"
    assert len(cloud.patches) == 2 and "recover-traffic" not in cloud.intents
    assert known["service_effect"] == "PROMOTION_OUTCOME_UNCONFIRMED"
    assert known["recovery_disposition"] == "INSPECT_ONLY_UNVERIFIED_OWNERSHIP"


def test_recovery_etag_race_stops_without_another_submission(tmp_path, external_boundaries):
    service = tagged_original()

    class RacedCloud(ServiceCloud):
        recovery_submissions = 0

        def intent(self, m, stage):
            super().intent(m, stage)
            if stage == "recover-traffic":
                self.service["etag"] += "-external"

        def request(self, host, method, path, value=None):
            if method == "PATCH" and "recover-traffic" in self.intents:
                self.recovery_submissions += 1
                assert value["etag"] != self.service["etag"]
                raise c.RemoteUnknown("NSE_REMOTE_OUTCOME_UNKNOWN", 412)
            return super().request(host, method, path, value)

    cloud, known = RacedCloud(service), {}

    def probe(_cloud, _manifest, phase):
        if phase == "post":
            raise ValueError("POSTCHECK_FAILED")
        return {"state": "PASSED"}

    with mock.patch.object(a, "probe", probe), pytest.raises(c.RemoteUnknown):
        a.activate(manifest(service), cloud, tmp_path, known=known)
    assert cloud.recovery_submissions == 1 and len(cloud.patches) == 2
    assert known["service_effect"] == "RECOVERY_OUTCOME_UNCONFIRMED"
