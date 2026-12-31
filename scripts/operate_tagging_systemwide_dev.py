"""Dormant one-use operator. Production identities, approval and Cloud adapter absent."""

import argparse
from datetime import datetime, timezone
from pathlib import Path
from mfdataindia.tagging import run_authority as a
from mfdataindia.tagging import systemwide_runtime as r
from mfdataindia.enrichment.factsheet_tagging_batch_worker import crc32c

ENROLLED_OPERATOR = None
ENROLLED_CLOUD = None


def observed_template(profile):
    """Only this fixed no-mount/help-only workload can be accepted."""
    r.require(
        profile["job"] not in {"tlws-mf-tags-pilot-dev-a", "tlws-mf-tags-pilot-dev-b"}
        and profile["operation_id"].startswith("t8-")
        and profile["prefix"].endswith("/" + profile["operation_id"] + "/"),
        "OPERATION_SCOPE",
    )
    return {
        "taskCount": 1,
        "parallelism": 1,
        "template": {
            "serviceAccount": profile["identity"],
            "maxRetries": 0,
            "timeout": "1500s",
            "executionEnvironment": "EXECUTION_ENVIRONMENT_GEN2",
            "containers": [
                {
                    "image": profile["image"],
                    "command": [
                        "python",
                        "-m",
                        "mfdataindia.enrichment.factsheet_tagging_batch_worker",
                    ],
                    "args": ["--help"],
                    "env": [
                        {"name": "DEPLOYMENT_GIT_SHA", "value": profile["runtime_source_commit"]},
                        {"name": "MFDATA_VERTEX_IMAGE", "value": profile["image"]},
                    ],
                    "resources": {"limits": {"cpu": "1", "memory": "2Gi"}},
                }
            ],
        },
    }


def retained(meta, raw, profile, name):
    r.require(
        type(meta) is dict
        and meta.get("bucket") == profile["bucket"]
        and meta.get("name") == name
        and meta.get("temporaryHold") is True
        and meta.get("size") == str(len(raw))
        and meta.get("crc32c") == crc32c(raw)
        and type(meta.get("generation")) is str
        and meta["generation"].isascii()
        and meta["generation"].isdigit()
        and int(meta["generation"]) > 0,
        "CONTROL_ACK",
    )


def launch(raw, protected_digest, cloud, root, now):
    p = ENROLLED_OPERATOR
    r.require(type(p) is dict and cloud is ENROLLED_CLOUD and cloud is not None, "OPERATOR_UNARMED")
    r.require(protected_digest == p["protected_ready_sha256"] == r.sha(raw), "PROTECTED_READY_PIN")
    ready = a.approve(raw, p, now(), p["approval_selectors"])
    r.require(
        p["binding_pin"]["size"] == len(raw)
        and p["binding_pin"]["sha256"] == r.sha(raw)
        and p["binding_pin"]["crc32c"] == crc32c(raw),
        "BINDING_PIN",
    )
    a.attested(cloud, p["transport"])
    r.require(cloud.current_main() == p["observer_source_commit"], "CURRENT_MAIN")
    job = cloud.read_job(p["job"])
    r.require(
        job["uid"] == ready["job_uid"]
        and job["etag"] == ready["job_etag"]
        and job["reconciling"] is False
        and job["generation"] == job["observedGeneration"]
        and job["terminalCondition"] == {"type": "Ready", "state": "CONDITION_SUCCEEDED"},
        "JOB_STATE",
    )
    r.require(
        job["template"] == p["observed_template"] == observed_template(p)
        and r.sha(r.canonical(job["template"])) == p["observed_template_sha256"],
        "JOB_TEMPLATE",
    )
    for suffix, pin in [
        ("inputs/RUN_INPUTS.private.json", ready["input_pack"]),
        ("binding/runtime.json", p["binding_pin"]),
    ]:
        meta = cloud.metadata(p["prefix"] + suffix, pin["generation"])
        r.require(
            meta.get("bucket") == p["bucket"]
            and meta.get("name") == p["prefix"] + suffix
            and meta.get("generation") == pin["generation"]
            and meta.get("size") == str(pin["size"])
            and meta.get("temporaryHold") is True
            and meta.get("crc32c")
            == (p["input_crc32c"] if suffix.startswith("inputs/") else pin["crc32c"]),
            "HELD_INPUT",
        )
    reservation = "launch-reservations/" + p["job"] + ".json"
    receipt_name = "launch-reservations/" + p["job"] + ".receipt.json"
    r.require(
        cloud.executions(p["job"]) == []
        and cloud.absent(reservation)
        and cloud.absent(receipt_name),
        "SPENT_OR_EXECUTED",
    )
    a.store(
        root,
        "LAUNCH_INTENT.json",
        r.canonical(
            {
                "operation_id": p["operation_id"],
                "job": p["job"],
                "ready_sha256": protected_digest,
                "attempt": 1,
            }
        ),
        32768,
    )
    phase = "reservation"
    try:
        r.require(
            r.utc(ready["window_start"]) <= now() < r.utc(ready["window_end"]), "LAUNCH_WINDOW"
        )
        body = r.canonical(
            {"job": p["job"], "operation_id": p["operation_id"], "ready_sha256": protected_digest}
        )
        retained(cloud.create_held(reservation, body, if_generation_match=0), body, p, reservation)
        r.require(
            r.utc(ready["window_start"]) <= now() < r.utc(ready["window_end"]), "LAUNCH_WINDOW"
        )
        phase = "run"
        value = cloud.run_job(
            p["job"],
            etag=ready["job_etag"],
            args=[
                "--binding-generation",
                p["binding_pin"]["generation"],
                "--binding-size",
                str(len(raw)),
                "--approved-binding-sha256",
                protected_digest,
                "--approval-generation",
                p["approval_selectors"]["generation"],
                "--approval-size",
                str(p["approval_selectors"]["size"]),
                "--approved-approval-sha256",
                p["approval_selectors"]["sha256"],
            ],
        )
        # No raw operation response/error is exported. Unknown remains permanently spent.
        a.store(
            root,
            "LAUNCH_OBSERVATION.json",
            r.canonical(
                {
                    "stage": phase,
                    "response_dict": type(value) is dict,
                    "operation_name_present": type(value) is dict
                    and type(value.get("name")) is str,
                }
            ),
            16384,
        )
        r.require(
            type(value) is dict
            and type(value.get("name")) is str
            and value["name"].startswith(p["operation_resource_prefix"])
            and "/" not in value["name"][len(p["operation_resource_prefix"]) :]
            and 0 < len(value["name"][len(p["operation_resource_prefix"]) :]) <= 128,
            "RUN_RESPONSE",
        )
        body = r.canonical(
            {"operation_name": value["name"], "job": p["job"], "ready_sha256": protected_digest}
        )
        phase = "receipt"
        retained(
            cloud.create_held(receipt_name, body, if_generation_match=0), body, p, receipt_name
        )
        return {"state": "SUBMITTED_INSPECT_ONLY", "publication_permitted": False}
    except BaseException:
        a.store(
            root,
            "LAUNCH_STOP.json",
            r.canonical({"state": "INSPECT_ONLY", "stage": phase, "retry_permitted": False}),
            32768,
        )
        raise


def _main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ready", type=Path, required=True)
    parser.add_argument("--approved-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if ENROLLED_OPERATOR is None or ENROLLED_CLOUD is None:
        print("STOP_OPERATOR_UNARMED")
        return 1
    with args.ready.open("rb") as source:
        raw = source.read(32769)
    launch(
        raw, args.approved_sha256, ENROLLED_CLOUD, args.output, lambda: datetime.now(timezone.utc)
    )
    return 0


def main(argv=None):
    try:
        return _main(argv)
    except Exception:
        print("STOP_OPERATOR_INSPECT_ONLY")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
