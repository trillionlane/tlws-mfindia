"""One-shot targeted launch operator. No CLI, credentials, or live transport."""

import json
import re
from hashlib import sha256

import inspect_vertex_targeted_dev as inspector


def require(condition):
    if not condition:
        raise ValueError("TARGETED_RUNJOB_PREFLIGHT_REJECTED")


def approved(raw, pin):
    require(type(raw) is bytes and 0 < len(raw) <= 32768)
    require(isinstance(pin, str) and sha256(raw).hexdigest() == pin)
    return json.loads(raw, object_pairs_hook=inspector.unique)


def launch(binding_raw, binding_pin, ready_raw, ready_pin, *, authority, cloud, ledger):
    """Use a protected authority and an atomic Job-wide create-only ledger.

    Adapters must disable retries and redirects. A reservation is permanent,
    including on transport errors. A later execution lookup is read-only.
    """
    binding = approved(binding_raw, binding_pin)
    ready = approved(ready_raw, ready_pin)
    require(ready["format"] == "vertex-targeted-runjob-ready-v1")
    require(ready["binding_sha256"] == binding_pin)
    operation = binding["operation_id"]
    require(re.fullmatch(r"op-amcreader-targeted-[0-9]{8}[a-z]", operation))
    require(binding["job"] == inspector.JOB.rsplit("/", 1)[1])
    require(binding["identity"] == inspector.SA)
    for field in ("job_uid", "job_etag", "image"):
        require(
            isinstance(binding[field], str) and binding[field] and binding[field] == ready[field]
        )
    require(ready["operation_id"] == operation and ready["job"] == inspector.JOB)
    authority.verify_protected_deploy(ready_pin)
    # This read must verify the live template, immutable binding, time window
    # and empty execution roster against the independently approved receipt.
    cloud.verify_ready(inspector.JOB, ready, binding)

    intent = {
        "job": inspector.JOB,
        "operation_id": operation,
        "etag": binding["job_etag"],
        "binding_sha256": binding_pin,
        "ready_sha256": ready_pin,
    }
    # The protected adapter must serialize this fixed Job across all operation IDs.
    # Return True only for a confirmed create, never for a recovered result.
    try:
        if ledger.reserve_once(inspector.JOB, intent) is not True:
            return "RESERVATION_UNCONFIRMED"
    except Exception:
        return "RESERVATION_UNCONFIRMED"
    try:
        result = cloud.run_once(
            inspector.JOB,
            {
                "etag": binding["job_etag"],
                "overrides": {
                    "containerOverrides": [
                        {
                            "args": [
                                "--binding",
                                "/private/runtime.json",
                                "--approved-binding-sha256",
                                binding_pin,
                            ],
                        }
                    ],
                },
            },
        )
        execution = result["execution"]
        require(
            re.fullmatch(
                re.escape(inspector.JOB)
                + r"/executions/"
                + re.escape(binding["job"])
                + r"-[a-z0-9]{5}",
                execution,
            )
        )
        cloud.verify_execution(execution, result, intent)
        ledger.record_once(intent, execution)
    except Exception:
        return "INVOCATION_UNKNOWN_INSPECT_ONLY"
    return "EXECUTION_OBSERVED"
