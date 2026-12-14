"""Unwired reviewed-run seam: fixed Vertex origin, attached identity, no retries.

The preparation CLI never instantiates these transports. A matching hash is an
integrity binding, not human authorization. Paid/runtime rollout needs a separate
architect/user decision. No ingestion, source publication or database code exists.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import time

import requests

from mfdataindia.enrichment import factsheet_vertex as v
from mfdataindia.enrichment.refresh_policy import ARCHIVE_BUCKET
from mfdataindia.review.policy import fingerprint

IDENTITY = "tlws-mf-amc-reader-bench-dev@trillionlane-dev.iam.gserviceaccount.com"
PREFIX = "amc-reader-vertex/s2/"
# The DEV worker's hard timer starts before metadata authentication and covers
# every archive/model call. Keep token admission tied to that shorter horizon,
# with the original two-minute margin; never refresh or retry authentication.
MAX_PROCESS_SECONDS = 1500
TOKEN_SAFETY_MARGIN_SECONDS = 120
MIN_TOKEN_LIFETIME_SECONDS = MAX_PROCESS_SECONDS + TOKEN_SAFETY_MARGIN_SECONDS
MAX_ERROR_RESPONSE_BYTES = 16384
PROVIDER_STATUSES = frozenset(
    {
        "INVALID_ARGUMENT",
        "UNAUTHENTICATED",
        "PERMISSION_DENIED",
        "NOT_FOUND",
        "RESOURCE_EXHAUSTED",
        "DEADLINE_EXCEEDED",
        "INTERNAL",
        "UNAVAILABLE",
    }
)
# Exact known request fields only. Never copy arbitrary provider paths/messages.
PROVIDER_FIELDS = {
    alias: canonical
    for canonical, alias in (
        ("generationConfig.responseSchema", "generation_config.response_schema"),
        ("generationConfig.responseMimeType", "generation_config.response_mime_type"),
        ("generationConfig.maxOutputTokens", "generation_config.max_output_tokens"),
        (
            "generationConfig.thinkingConfig.thinkingLevel",
            "generation_config.thinking_config.thinking_level",
        ),
    )
    for alias in (alias, canonical)
}


REASONS = frozenset(
    {
        "PROFILE_FORBIDDEN",
        "ATTACHED_IDENTITY_MISMATCH",
        "ATTACHED_TOKEN_UNAVAILABLE",
        "ATTACHED_TOKEN_UNVERIFIED",
        "ATTACHED_AUTH_UNAVAILABLE",
        "METHOD_FORBIDDEN",
        "REQUEST_BYTE_BOUND",
        "REQUEST_REJECTED",
        "AUTH_REJECTED",
        "PERMISSION_DENIED",
        "MODEL_UNAVAILABLE",
        "PROVIDER_DEADLINE",
        "QUOTA_REJECTED",
        "REDIRECT_REJECTED",
        "PROVIDER_FAILED",
        "RESPONSE_BYTE_BOUND",
        "TRANSPORT_OUTCOME_UNKNOWN",
        "LEDGER_NAME_FORBIDDEN",
        "OPERATION_INVALID",
        "LEDGER_BYTE_BOUND",
        "LEDGER_ALREADY_SPENT_OR_UNCONFIRMED",
        "LEDGER_METADATA_BOUND",
        "LEDGER_GENERATION_UNVERIFIED",
        "LEDGER_OUTCOME_UNCONFIRMED",
        "LEDGER_WRITE_BUDGET_EXHAUSTED",
        "PLAN_BINDING_DIFFERS",
        "PLAN_SOURCE_OR_PAYLOAD_DRIFT",
        "LIVE_DURABLE_LEDGER_REQUIRED",
        "RPC_BUDGET_DIFFERS",
        "BATCH_WINDOW_EXPIRED",
        "RPC_BUDGET_EXHAUSTED",
        "COUNT_ESTIMATE_OVER_BOUND",
        "MODEL_VERSION_MISMATCH",
        "USAGE_BOUND_UNVERIFIED",
        "MODEL_FINISH_UNVERIFIED",
        "MODEL_TEXT_SCHEMA_UNVERIFIED",
    }
)


class Stop(ValueError):
    """Fixed value-free reason only."""


def provider_diagnostic(response):
    """Bound the one error read; diagnostics never replace its original HTTP cause."""
    diagnostic = {
        "http_status": response.status_code
        if type(response.status_code) is int and 100 <= response.status_code <= 599
        else None,
        "provider_status": None,
        "field_paths": [],
        "body_state": "UNAVAILABLE",
    }
    try:
        raw = response.raw.read(MAX_ERROR_RESPONSE_BYTES + 1, decode_content=True)
        if len(raw) > MAX_ERROR_RESPONSE_BYTES:
            return {**diagnostic, "body_state": "OVERSIZE"}
        diagnostic["body_state"] = "INVALID_JSON"
        payload = v.decode(raw)
        diagnostic["body_state"] = "INVALID_SHAPE"
        if not isinstance(payload, dict) or not isinstance(payload.get("error"), dict):
            return diagnostic
        error = payload["error"]
        diagnostic["body_state"] = "PARSED"
        if isinstance(error.get("status"), str) and error["status"] in PROVIDER_STATUSES:
            diagnostic["provider_status"] = error["status"]
        details = error.get("details", [])
        if not isinstance(details, list):
            return diagnostic
        for detail in details[:8]:
            if (
                not isinstance(detail, dict)
                or detail.get("@type") != "type.googleapis.com/google.rpc.BadRequest"
            ):
                continue
            violations = detail.get("fieldViolations", [])
            if not isinstance(violations, list):
                continue
            for violation in violations[:8]:
                field = violation.get("field") if isinstance(violation, dict) else None
                if isinstance(field, str) and field in PROVIDER_FIELDS:
                    diagnostic["field_paths"].append(PROVIDER_FIELDS[field])
        diagnostic["field_paths"] = sorted(set(diagnostic["field_paths"]))
    except BaseException:
        pass  # Keep the original value-free status even if reading/parsing fails.
    return diagnostic


class ProviderStop(Stop):
    def __init__(self, reason, diagnostic):
        super().__init__(reason)
        # Immutable safe projection; never retain the response or token object.
        self._diagnostic = (
            diagnostic["http_status"],
            diagnostic["provider_status"],
            tuple(diagnostic["field_paths"]),
            diagnostic["body_state"],
        )

    @property
    def diagnostic(self):
        status, provider_status, fields, body_state = self._diagnostic
        return {
            "http_status": status,
            "provider_status": provider_status,
            "field_paths": list(fields),
            "body_state": body_state,
        }


def require(condition, reason):
    if not condition:
        raise Stop(reason)


@dataclass(frozen=True)
class Access:
    email: str
    token: str = field(repr=False)


def attached_access(session=None):
    """Future attached-SA ADC only; no key, user credential or impersonation fallback."""
    owned = session is None
    session = session or requests.Session()
    session.trust_env = False
    try:
        root = (
            "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/"
        )
        email = session.get(
            root + "email",
            headers={"Metadata-Flavor": "Google"},
            timeout=(2, 5),
            allow_redirects=False,
        )
        require(
            email.status_code == 200 and email.text.strip() == IDENTITY,
            "ATTACHED_IDENTITY_MISMATCH",
        )
        token = session.get(
            root + "token",
            headers={"Metadata-Flavor": "Google"},
            timeout=(2, 5),
            allow_redirects=False,
        )
        require(
            token.status_code == 200 and len(token.content) <= 16384, "ATTACHED_TOKEN_UNAVAILABLE"
        )
        obj = v.decode(token.content)
        require(
            obj.get("token_type") == "Bearer"
            and type(obj.get("expires_in")) is int
            and obj["expires_in"] >= MIN_TOKEN_LIFETIME_SECONDS
            and type(obj.get("access_token")) is str
            and 1 <= len(obj["access_token"]) <= 8192,
            "ATTACHED_TOKEN_UNVERIFIED",
        )
        return Access(IDENTITY, obj["access_token"])
    except Stop:
        raise
    except BaseException:
        raise Stop("ATTACHED_AUTH_UNAVAILABLE") from None
    finally:
        if owned:
            session.close()


def reviewed_profile(name):
    """Literal source allowlist, not caller-selected URLs/models or dynamic imports."""
    if name == "legacy":
        return v
    if name == "hdfc-pro-review-v1":
        from mfdataindia.enrichment import hdfc_review_vertex

        return hdfc_review_vertex
    if name == "amc-targeted-source-question-v1":
        from mfdataindia.enrichment import factsheet_targeted_runtime

        return factsheet_targeted_runtime
    raise Stop("PROFILE_FORBIDDEN")


def ledger_limit(profile):
    # Closed, source-owned limits. Never derived from a supplied manifest.
    reviewed_profile(profile)
    return {"legacy": 39, "hdfc-pro-review-v1": 7, "amc-targeted-source-question-v1": 43}[profile]


def ledger_prefix(profile, operation_id):
    reviewed_profile(profile)
    if profile == "amc-targeted-source-question-v1":
        pattern, prefix = r"op-amcreader-targeted-[0-9]{8}[a-z]", "amc-reader-vertex/targeted-v1/"
    elif profile == "legacy":
        pattern, prefix = r"op-amcreader-s2-[0-9]{8}[a-z]", PREFIX
    else:
        pattern, prefix = r"op-hdfc-pro-review-[0-9]{8}[a-z]", "hdfc-review-pro/v1/"
    require(
        isinstance(operation_id, str) and v.re.fullmatch(pattern, operation_id), "OPERATION_INVALID"
    )
    return prefix + operation_id + "/"


class VertexHTTP:
    def __init__(self, access, *, session=None, profile="legacy"):
        require(access.email == IDENTITY, "ATTACHED_IDENTITY_MISMATCH")
        self.access = access
        self.profile_name = profile
        self.profile = reviewed_profile(profile)
        self.session = session or requests.Session()
        self.session.trust_env = False
        self.session.mount("https://", requests.adapters.HTTPAdapter(max_retries=0))

    def call(self, method, body):
        require(method in {"countTokens", "generateContent"}, "METHOD_FORBIDDEN")
        if self.profile_name == "amc-targeted-source-question-v1":
            require(type(body) is bytes, "REQUEST_BYTE_BOUND")
            raw = body  # Exact approved method bytes; no post-intent derivation.
        else:
            raw = v.canonical(body)
        require(len(raw) <= v.MAX_REQUEST, "REQUEST_BYTE_BOUND")
        timeout = 30 if method == "countTokens" else 90
        failure = None
        try:
            with self.session.post(
                self.profile.ENDPOINT + ":" + method,
                data=raw,
                headers={
                    "Authorization": "Bearer " + self.access.token,
                    "Content-Type": "application/json",
                },
                timeout=(5, timeout),
                allow_redirects=False,
                stream=True,
            ) as response:
                code = {
                    400: "REQUEST_REJECTED",
                    401: "AUTH_REJECTED",
                    403: "PERMISSION_DENIED",
                    404: "MODEL_UNAVAILABLE",
                    408: "PROVIDER_DEADLINE",
                    429: "QUOTA_REJECTED",
                }
                if response.status_code != 200:
                    reason = code.get(
                        response.status_code,
                        "REDIRECT_REJECTED"
                        if 300 <= response.status_code < 400
                        else "PROVIDER_FAILED",
                    )
                    failure = ProviderStop(reason, provider_diagnostic(response))
                    raise failure
                content = response.raw.read(v.MAX_RESPONSE + 1, decode_content=True)
                require(len(content) <= v.MAX_RESPONSE, "RESPONSE_BYTE_BOUND")
                return v.decode(content)
        except Stop:
            if failure is not None:
                raise failure from None
            raise
        except BaseException:
            if failure is not None:
                raise failure from None  # Response cleanup cannot erase a known rejection.
            raise Stop("TRANSPORT_OUTCOME_UNKNOWN") from None


class FileLedger:
    """Real durable temporary-file regression backend; never a Cloud Run history claim."""

    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)

    def create(self, name, value):
        require("/" not in name and name.endswith(".json"), "LEDGER_NAME_FORBIDDEN")
        fd = os.open(self.root / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(v.canonical(value))
            stream.flush()
            os.fsync(stream.fileno())
        directory = os.open(self.root, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)


class GCSLedger:
    """Future immutable history in the existing archive, exact operation prefix only."""

    def __init__(self, operation_id, access, *, session=None, profile="legacy"):
        require(access.email == IDENTITY, "ATTACHED_IDENTITY_MISMATCH")
        self.prefix = ledger_prefix(profile, operation_id) + "ledger/"
        self.profile_name = profile
        self.operation_id = operation_id
        self.create_attempts = 0
        self.access = access
        self.session = session or requests.Session()
        self.session.trust_env = False
        self.session.mount("https://", requests.adapters.HTTPAdapter(max_retries=0))

    def create(self, name, value):
        require(v.re.fullmatch(r"[a-z0-9-]+\.json", name), "LEDGER_NAME_FORBIDDEN")
        raw = v.canonical(value)
        require(len(raw) <= 1024 * 1024, "LEDGER_BYTE_BOUND")
        if self.profile_name == "amc-targeted-source-question-v1":
            require(
                self.create_attempts < ledger_limit(self.profile_name),
                "LEDGER_WRITE_BUDGET_EXHAUSTED",
            )
            self.create_attempts += 1  # Includes uncertain attempts; never reset/retry.
        try:
            with self.session.post(
                "https://storage.googleapis.com/upload/storage/v1/b/" + ARCHIVE_BUCKET + "/o",
                params={
                    "uploadType": "media",
                    "name": self.prefix + name,
                    "ifGenerationMatch": "0",
                },
                data=raw,
                headers={
                    "Authorization": "Bearer " + self.access.token,
                    "Content-Type": "application/json",
                },
                timeout=(5, 15),
                allow_redirects=False,
                stream=True,
            ) as response:
                require(response.status_code in {200, 201}, "LEDGER_ALREADY_SPENT_OR_UNCONFIRMED")
                data = response.raw.read(16385, decode_content=True)
                require(len(data) <= 16384, "LEDGER_METADATA_BOUND")
                obj = v.decode(data)
                require(
                    obj.get("bucket") == ARCHIVE_BUCKET
                    and obj.get("name") == self.prefix + name
                    and obj.get("size") == str(len(raw))
                    and v.re.fullmatch(r"[1-9][0-9]*", obj.get("generation", "")),
                    "LEDGER_GENERATION_UNVERIFIED",
                )
        except Stop:
            raise
        except BaseException:
            raise Stop("LEDGER_OUTCOME_UNCONFIRMED") from None


def execute_reviewed(
    plan,
    cases,
    *,
    approved_plan_sha256,
    transport,
    ledger,
    monotonic=time.monotonic,
    profile="legacy",
    execution=None,
):
    """Library seam only. No CLI/HTTP/job activates it in preparation or Sprint 1."""
    result = {
        "operation_id": plan.get("operation_id"),
        "state": "LOCAL_VALIDATION_FAILED_NO_DISPATCH_THIS_INVOCATION",
        "stage": "validation",
        "rpc_submissions": 0,
        "paid_submissions": 0,
        "known_response_count": 0,
        "unknown_submission_possible": False,
        "effect": "NO_VERTEX_SUBMISSION_THIS_INVOCATION",
        "disposition": "STOP",
        "reason": None,
        "publication": "NOT_ATTEMPTED",
        "facts_accepted": False,
        "results": [],
    }
    started = monotonic()

    def create_record(name, value):
        try:
            ledger.create(name, value)
        except BaseException:
            if profile == "amc-targeted-source-question-v1":
                result["journal_write_uncertain"] = True
            raise

    try:
        contract = reviewed_profile(profile)
        if execution is not None:
            require(
                profile == "amc-targeted-source-question-v1"
                and contract.valid_execution(execution),
                "OPERATION_INVALID",
            )
        if profile == "amc-targeted-source-question-v1":
            from copy import deepcopy

            # Snapshot before callbacks/auth/storage; never dispatch mutable caller bodies.
            plan, cases = deepcopy(plan), deepcopy(cases)
            result.update(
                completion_marker_persisted=False,
                stop_marker_persisted=False,
                journal_write_uncertain=False,
            )
            require(
                transport.profile_name == ledger.profile_name == profile
                and ledger.operation_id == plan["operation_id"],
                "PROFILE_FORBIDDEN",
            )
        require(
            plan.get("plan_sha256")
            == approved_plan_sha256
            == fingerprint({k: val for k, val in plan.items() if k != "plan_sha256"}),
            "PLAN_BINDING_DIFFERS",
        )
        regenerated = contract.prepare_plan(
            plan["operation_id"], cases, runtime_identity=plan["runtime_identity"]
        )
        require(regenerated == plan, "PLAN_SOURCE_OR_PAYLOAD_DRIFT")
        if profile != "legacy":
            contract.validate_start(plan)
            result["plan_sha256"] = approved_plan_sha256
        require(
            not isinstance(transport, VertexHTTP) or type(ledger) is GCSLedger,
            "LIVE_DURABLE_LEDGER_REQUIRED",
        )
        if isinstance(transport, VertexHTTP):
            require(
                transport.profile_name == ledger.profile_name == profile
                and ledger.operation_id == plan["operation_id"],
                "PROFILE_FORBIDDEN",
            )
        require(plan["maximum_vertex_rpcs"] <= contract.MAX_RPC, "RPC_BUDGET_DIFFERS")
        result.update(
            stage="reservation", effect="UNKNOWN_PRIOR_OPERATION", disposition="INSPECT_ONLY"
        )
        create_record(
            "operation.json",
            {
                "plan_sha256": approved_plan_sha256,
                "operation_id": plan["operation_id"],
                "state": "SPENT_BEFORE_ANY_MODEL_CALL",
                **({"execution": execution} if execution is not None else {}),
            },
        )
        result.update(
            stage="count-intent",
            state="RESERVED_NO_VERTEX_CALL",
            effect="NO_VERTEX_SUBMISSION_THIS_INVOCATION",
            disposition="INSPECT_ONLY",
        )
        for case in cases:
            require(
                monotonic() - started < plan["batch_deadline_seconds"] - 120, "BATCH_WINDOW_EXPIRED"
            )
            cid = case["id"]
            for method in ("countTokens", "generateContent"):
                require(
                    result["rpc_submissions"] < plan["maximum_vertex_rpcs"], "RPC_BUDGET_EXHAUSTED"
                )
                require(
                    monotonic() - started < plan["batch_deadline_seconds"] - 120,
                    "BATCH_WINDOW_EXPIRED",
                )
                result.update(stage=method, case_id=cid)
                if profile == "amc-targeted-source-question-v1":
                    request_key = (
                        "vertex_count_request" if method == "countTokens" else "vertex_request"
                    )
                    body = case[request_key + "_raw"].encode("utf-8")
                    request_sha = case[request_key + "_sha256"]
                else:
                    body, request_sha = case["vertex_request"], case["vertex_request_sha256"]
                create_record(
                    cid + "-" + method.lower() + "-intent.json",
                    {
                        "plan_sha256": approved_plan_sha256,
                        "source_sha256": case["source_sha256"],
                        "request_sha256": request_sha,
                        "method": method,
                    },
                )
                result["rpc_submissions"] += 1
                if method == "generateContent":
                    result["paid_submissions"] += 1
                result.update(effect="SUBMISSION_POSSIBLE", unknown_submission_possible=True)
                rpc_started = monotonic() if profile != "legacy" else None
                response = transport.call(method, body)
                result.update(effect="RESPONSE_RECEIVED", unknown_submission_possible=False)
                if method == "generateContent":
                    result["known_response_count"] += 1
                if profile != "legacy":
                    result.setdefault("phase_seconds", {})[method] = format(
                        monotonic() - rpc_started, ".6f"
                    )
                create_record(cid + "-" + method.lower() + "-response.json", response)
                if method == "countTokens":
                    tokens = response.get("totalTokens")
                    require(
                        type(tokens) is int and 0 < tokens <= contract.MAX_COUNT_ESTIMATE,
                        "COUNT_ESTIMATE_OVER_BOUND",
                    )
                else:
                    require(
                        response.get("modelVersion") == contract.MODEL, "MODEL_VERSION_MISMATCH"
                    )
                    usage = response.get("usageMetadata", {})
                    prompt, output, thinking = (
                        usage.get("promptTokenCount"),
                        usage.get("candidatesTokenCount"),
                        usage.get("thoughtsTokenCount", 0),
                    )
                    require(
                        all(type(n) is int and n >= 0 for n in (prompt, output, thinking))
                        and prompt <= contract.MAX_CONTEXT
                        and output + thinking <= contract.MAX_OUTPUT,
                        "USAGE_BOUND_UNVERIFIED",
                    )
                    if profile == "amc-targeted-source-question-v1":
                        # Reuse the adapter's strict positive actual-input bound,
                        # including count/generation correspondence, before reply validation.
                        from mfdataindia.enrichment import factsheet_targeted

                        factsheet_targeted.validate_usage(tokens, prompt, output, thinking)
                    candidates = response.get("candidates", [])
                    require(
                        len(candidates) == 1 and candidates[0].get("finishReason") == "STOP",
                        "MODEL_FINISH_UNVERIFIED",
                    )
                    parts = candidates[0].get("content", {}).get("parts", [])
                    require(
                        len(parts) == 1
                        and set(parts[0]) <= {"text", "thoughtSignature"}
                        and isinstance(parts[0].get("text"), str),
                        "MODEL_TEXT_SCHEMA_UNVERIFIED",
                    )
                    result["results"].append(
                        contract.compare_reply(case, parts[0]["text"].encode())
                    )
                    if profile != "legacy":
                        result["model_usage"] = {
                            "prompt_tokens": prompt,
                            "output_tokens": output,
                            "thinking_tokens": thinking,
                        }
            result.update(state="RESPONSE_CAPTURED_PENDING_REVIEW", effect="RESPONSE_RECEIVED")
        result.update(state="COMPLETED_CANDIDATES_ONLY", disposition="NO_REPLAY_REVIEW_ONLY")
        if profile != "legacy":
            result["elapsed_seconds"] = format(monotonic() - started, ".6f")
        create_record("completed.json", {k: val for k, val in result.items() if k != "results"})
        if profile == "amc-targeted-source-question-v1":
            result["completion_marker_persisted"] = True
    except BaseException as error:
        result["reason"] = (
            str(error)
            if isinstance(error, Stop) and str(error) in REASONS
            else "LOCAL_OR_LEDGER_FAILURE"
        )
        if isinstance(error, ProviderStop):
            result["provider_diagnostic"] = error.diagnostic
        if result["rpc_submissions"]:
            result["state"] = (
                "SUBMISSION_UNKNOWN_STOP"
                if result["unknown_submission_possible"]
                else "KNOWN_RESPONSES_STOPPED"
            )
        if not result["rpc_submissions"] and result["stage"] != "validation":
            result["state"] = "RESERVATION_OR_PRIOR_HISTORY_STOP"
        result["disposition"] = (
            "INSPECT_ONLY" if result["stage"] != "validation" else "CORRECT_LOCAL_CANDIDATE"
        )
        try:
            if profile == "amc-targeted-source-question-v1" and result["stage"] == "reservation":
                # Reservation may belong to a prior completed/uncertain run.
                # Do not append a 44th record to its spent prefix.
                result["stop_marker_skipped"] = "RESERVATION_UNCONFIRMED"
            elif result["stage"] != "validation":
                create_record(
                    "stopped.json", {k: val for k, val in result.items() if k != "results"}
                )
                if profile == "amc-targeted-source-question-v1":
                    result["stop_marker_persisted"] = True
        except BaseException:
            result["diagnostic_persistence_failed"] = True
    return result
