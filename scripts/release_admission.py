#!/usr/bin/env python3
"""Exact-run CI admission for source verification and release consumers.

The workflow producer writes one hash-bound packet.  Consumers fetch that
packet and the matching attempt-specific GitHub job inventory before any
publish, deploy or grant step.  This module never performs a release mutation.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import zipfile

ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = "trillionlane/tlws-mfindia"
REPOSITORY_ID = 1403671867
WORKFLOW_NAME = "Verify"
WORKFLOW_PATH = ".github/workflows/verify.yml"
ARTIFACT_PREFIX = "release-admission"
PACKET_FORMAT = "tlws-mfdata-release-admission-v1"
CORE_JOBS = {
    "plan": "Plan CI coverage",
    "tests": "PostgreSQL tests, contracts, and audit",
    "verify": "Test, audit, and build",
}
AGGREGATE_JOB = "Release admission"
SHA_RE = re.compile(r"[0-9a-f]{40}")


class AdmissionError(ValueError):
    """A concrete fail-closed release prerequisite was not met."""


class _EvidenceRedirect(urllib.request.HTTPRedirectHandler):
    """Keep API credentials on their origin, not on a signed artifact URL."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        previous = urllib.parse.urlparse(req.full_url)
        target = urllib.parse.urlparse(newurl)
        try:
            valid = (target.scheme == "https" and target.hostname
                     and target.username is None and target.password is None)
            changed = ((previous.scheme, previous.hostname, previous.port or 443)
                       != (target.scheme, target.hostname, target.port or 443))
        except ValueError:
            valid = False
        if not valid:
            raise AdmissionError("GitHub evidence redirect requires HTTPS without URL credentials")
        redirected = super().redirect_request(req, fp, code, msg, headers, newurl)
        if redirected is not None and changed:
            redirected.remove_header("Authorization")
        return redirected


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def exact_sha(value, label="SHA"):
    if not isinstance(value, str) or not SHA_RE.fullmatch(value):
        raise AdmissionError(f"{label} must be an exact lowercase Git SHA")
    return value


def positive_int(value, label):
    if type(value) is not int or value <= 0:
        raise AdmissionError(f"{label} must be a positive integer")
    return value


def _policy():
    sys.path.insert(0, str(ROOT / "scripts"))
    import ci_risk_policy  # noqa: PLC0415
    return ci_risk_policy


def _standard_policy():
    sys.path.insert(0, str(ROOT / "scripts"))
    import ci_standard_policy
    return ci_standard_policy


def standard_exclusions():
    inventory = json.loads(_policy().INVENTORY.read_text())
    return sorted([{"job": _standard_policy().CORE_JOBS["tests"], "step": r["label"], "reason": "NOT_RUN_BY_POLICY"}
                   for r in inventory["tests"] if r["id"] in _standard_policy().SQL_IDS], key=lambda x:x["step"])


def accepted_exclusions(plan):
    if plan.get("version") == 2:
        return standard_exclusions() if plan["mode"] == "standard" else []
    policy = _policy()
    inventory = json.loads(policy.INVENTORY.read_text())
    excluded = []
    for job in ("tests", "verify"):
        required = policy.required_ids(job, plan["mode"], inventory)
        labels = {row["id"]: row["label"] for row in inventory[job]}
        excluded.extend({"job": CORE_JOBS[job], "step": labels[key], "reason": plan["mode"]}
                        for key, selected in required.items() if not selected)
    if plan["mode"] == "full":
        return []
    return sorted(excluded, key=lambda row: (row["job"], row["step"]))


def build_packet(plan, context, job_results, *, plan_valid=True, plan_error=None):
    """Create one admission result without performing or implying a release."""
    candidate = exact_sha(plan["head"], "candidate SHA")
    exact_sha(plan["checkout"], "checkout SHA")
    blockers = []
    if plan_error:
        blockers.append(f"CI plan rejected: {plan_error}")
    if not plan_valid:
        blockers.append("CI plan result, mode or binding is incomplete or stale")

    core_jobs = _standard_policy().CORE_JOBS if plan.get("version") == 2 else CORE_JOBS
    expected = list(core_jobs.values())
    observed = {}
    for key, name in core_jobs.items():
        result = job_results.get(key)
        observed[name] = result
        if result != "success":
            blockers.append(f"required job {name} is {result or 'missing'}")

    event = context.get("event")
    ref = context.get("ref")
    mode = plan.get("mode")
    source_verified = not blockers
    release_candidate = bool(source_verified and event == "push" and ref == "refs/heads/main"
                             and (mode == "full" or (plan.get("version") == 2 and mode == "standard")) and plan.get("base") is None
                             and plan["checkout"] == candidate)
    if source_verified and not release_candidate:
        scope = f"SOURCE_VERIFIED_{str(mode).upper()}"
    elif release_candidate:
        scope = "MAIN_RELEASE_CANDIDATE_FULL"
    else:
        scope = "REJECTED"

    workflow_ref = context.get("workflow_ref")
    expected_ref_prefix = f"{REPOSITORY}/{WORKFLOW_PATH}@"
    if context.get("repository") != REPOSITORY:
        blockers.append("repository identity mismatch")
    if context.get("repository_id") != REPOSITORY_ID:
        blockers.append("repository numeric identity mismatch")
    if context.get("workflow") != WORKFLOW_NAME:
        blockers.append("workflow name mismatch")
    if not isinstance(workflow_ref, str) or not workflow_ref.startswith(expected_ref_prefix):
        blockers.append("workflow path identity mismatch")
    try:
        exact_sha(context.get("workflow_sha"), "workflow SHA")
    except AdmissionError as exc:
        blockers.append(str(exc))
    if context.get("workflow_sha") != plan["checkout"]:
        blockers.append("workflow checkout identity mismatch")
    if event == "push" and plan["checkout"] != candidate:
        blockers.append("automatic main checkout does not equal candidate head")
    if event not in {"pull_request", "push", "workflow_dispatch"}:
        blockers.append("unsupported workflow event")
    if blockers:
        source_verified = release_candidate = False
        scope = "REJECTED"

    packet = {
        "format": PACKET_FORMAT,
        "repository": {"name": context.get("repository"), "id": context.get("repository_id")},
        "workflow": {
            "name": context.get("workflow"),
            "path": WORKFLOW_PATH,
            "ref": workflow_ref,
            "sha": context.get("workflow_sha"),
        },
        "run": {"id": context.get("run_id"), "attempt": context.get("run_attempt")},
        "event": event,
        "ref": ref,
        "candidate_sha": candidate,
        "head_sha": plan["head"],
        "base_sha": plan.get("base"),
        "checkout_sha": plan["checkout"],
        "ci_plan": plan,
        "ci_plan_binding": _policy().digest(plan),
        "expected_checks": expected,
        "observed_checks": observed,
        "accepted_exclusions": accepted_exclusions(plan),
        "blocking_reasons": blockers,
        "verification_scope": scope,
        "source_verified": source_verified,
        "release_candidate_eligible": release_candidate,
        "permission_enabled": False,
        "consumer_acceptance": "PENDING_RO04",
        "deployment_performed": False,
    }
    if plan.get("version") == 2:
        packet["format"] = "tlws-mfdata-release-admission-v2"
        packet["sql_coverage"] = "NOT_RUN_BY_POLICY" if mode == "standard" else "MANUAL_FULL_RUN"
        packet["full_native_acceptance"] = mode == "full" and source_verified
        if release_candidate and mode == "standard":
            packet["verification_scope"] = "MAIN_RELEASE_CANDIDATE_STANDARD"
    packet["packet_sha256"] = digest(packet)
    return packet


def rejection_packet(context, reason):
    candidate = context.get("candidate_sha")
    if not isinstance(candidate, str) or not SHA_RE.fullmatch(candidate):
        candidate = "0" * 40
    packet = {
        "format": PACKET_FORMAT,
        "repository": {"name": context.get("repository"), "id": context.get("repository_id")},
        "workflow": {"name": context.get("workflow"), "path": WORKFLOW_PATH,
                     "ref": context.get("workflow_ref"), "sha": context.get("workflow_sha")},
        "run": {"id": context.get("run_id"), "attempt": context.get("run_attempt")},
        "event": context.get("event"), "ref": context.get("ref"),
        "candidate_sha": candidate, "head_sha": candidate, "base_sha": None,
        "checkout_sha": candidate, "ci_plan": None, "ci_plan_binding": None,
        "expected_checks": list(CORE_JOBS.values()), "observed_checks": {},
        "accepted_exclusions": [], "blocking_reasons": [str(reason)],
        "verification_scope": "REJECTED", "source_verified": False,
        "release_candidate_eligible": False, "permission_enabled": False,
        "consumer_acceptance": "PENDING_RO04", "deployment_performed": False,
    }
    packet["packet_sha256"] = digest(packet)
    return packet


def context_from_environment(environ=os.environ):
    return {
        "repository": environ.get("GITHUB_REPOSITORY"),
        "repository_id": int(environ["GITHUB_REPOSITORY_ID"]),
        "workflow": environ.get("GITHUB_WORKFLOW"),
        "workflow_ref": environ.get("GITHUB_WORKFLOW_REF"),
        "workflow_sha": environ.get("GITHUB_WORKFLOW_SHA"),
        "run_id": int(environ["GITHUB_RUN_ID"]),
        "run_attempt": int(environ["GITHUB_RUN_ATTEMPT"]),
        "event": environ.get("GITHUB_EVENT_NAME"),
        "ref": environ.get("GITHUB_REF"),
        "candidate_sha": environ.get("GITHUB_SHA"),
    }


def render_summary(packet):
    lines = ["# Release admission", "", f"- Decision: `{packet['verification_scope']}`",
             f"- Candidate: `{packet['candidate_sha']}`",
             f"- Run/attempt: `{packet['run']['id']}/{packet['run']['attempt']}`",
             f"- CI mode: `{(packet.get('ci_plan') or {}).get('mode', 'unavailable')}`",
             f"- Source verified: `{str(packet['source_verified']).lower()}`",
             f"- Release candidate eligible: `{str(packet['release_candidate_eligible']).lower()}`",
             "- Deployment performed: `false`", "- Permission enabled: `false`",
             "- Consumer acceptance: `PENDING_RO04`"]
    if packet["accepted_exclusions"]:
        lines.extend(["", "## Accepted exclusions"])
        lines.extend(f"- {row['job']}: {row['step']} ({row['reason']})"
                     for row in packet["accepted_exclusions"])
    if packet["blocking_reasons"]:
        lines.extend(["", "## Blocking reasons"])
        lines.extend(f"- {reason}" for reason in packet["blocking_reasons"])
    return "\n".join(lines) + "\n"


def emit(output, summary, environ=os.environ):
    try:
        context = context_from_environment(environ)
        policy = _standard_policy()
        plan = policy.environment_plan(environ)
        plan_error = None
        try:
            policy.verify_plan(plan, environ)
            valid = True
        except (KeyError, ValueError) as exc:
            valid, plan_error = False, str(exc)
        packet = build_packet(plan, context, {
            "plan": environ.get("CI_PLAN_RESULT"),
            "tests": environ.get("CI_TESTS_RESULT"),
            "verify": environ.get("CI_VERIFY_RESULT"),
        }, plan_valid=valid, plan_error=plan_error)
    except Exception as exc:  # preserve a concrete failed packet for final reporting
        fallback = {
            "repository": environ.get("GITHUB_REPOSITORY"),
            "repository_id": int(environ.get("GITHUB_REPOSITORY_ID", "0")),
            "workflow": environ.get("GITHUB_WORKFLOW"),
            "workflow_ref": environ.get("GITHUB_WORKFLOW_REF"),
            "workflow_sha": environ.get("GITHUB_WORKFLOW_SHA"),
            "run_id": int(environ.get("GITHUB_RUN_ID", "0")),
            "run_attempt": int(environ.get("GITHUB_RUN_ATTEMPT", "0")),
            "event": environ.get("GITHUB_EVENT_NAME"), "ref": environ.get("GITHUB_REF"),
            "candidate_sha": environ.get("GITHUB_SHA"),
        }
        packet = rejection_packet(fallback, f"admission construction failed: {exc}")
    output.write_text(json.dumps(packet, sort_keys=True, indent=2) + "\n")
    summary.write_text(render_summary(packet))
    return packet


class GitHubAPI:
    """Small read-only client; one request per evidence resource."""

    def __init__(self, token, *, api_url="https://api.github.com"):
        if not token:
            raise AdmissionError("GitHub read token required")
        self.token = token
        self.api_url = api_url.rstrip("/")

    def _request(self, path, *, accept="application/vnd.github+json"):
        url = path if path.startswith("https://") else self.api_url + "/" + path.lstrip("/")
        expected = urllib.parse.urlparse(self.api_url)
        actual = urllib.parse.urlparse(url)
        if actual.scheme != "https" or actual.netloc != expected.netloc:
            raise AdmissionError("GitHub evidence URL left the configured API origin")
        request = urllib.request.Request(url, headers={
            "Accept": accept, "Authorization": f"Bearer {self.token}",
            "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "tlws-mfdata-release-admission",
        })
        try:
            opener = urllib.request.build_opener(_EvidenceRedirect())
            with opener.open(request, timeout=30) as response:
                return response.read()
        except urllib.error.HTTPError as exc:
            raise AdmissionError(f"GitHub evidence request failed with HTTP {exc.code}") from exc

    def json(self, path):
        try:
            return json.loads(self._request(path))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            raise AdmissionError("GitHub returned malformed JSON evidence") from exc

    def bytes(self, path):
        return self._request(path, accept="application/vnd.github+json")


def _packet_from_archive(raw):
    if len(raw) > 2 * 1024 * 1024:
        raise AdmissionError("oversize release-admission artifact")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            names = archive.namelist()
            if names != ["release-admission.json"]:
                raise AdmissionError("release-admission artifact has unexpected contents")
            if archive.getinfo(names[0]).file_size > 1024 * 1024:
                raise AdmissionError("oversize release-admission packet")
            payload = archive.read(names[0])
    except zipfile.BadZipFile as exc:
        raise AdmissionError("release-admission artifact is not a valid archive") from exc
    if len(payload) > 1024 * 1024:
        raise AdmissionError("oversize release-admission packet")
    try:
        return json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise AdmissionError("release-admission packet is malformed") from exc


def validate_packet(packet, *, run_id, run_attempt, candidate_sha):
    if isinstance(packet, dict) and packet.get("format") == "tlws-mfdata-release-admission-v2":
        return validate_standard_packet(packet, run_id=run_id, run_attempt=run_attempt, candidate_sha=candidate_sha)
    if not isinstance(packet, dict) or packet.get("format") != PACKET_FORMAT:
        raise AdmissionError("unsupported release-admission packet")
    signature = packet.get("packet_sha256")
    unsigned = {key: value for key, value in packet.items() if key != "packet_sha256"}
    if signature != digest(unsigned):
        raise AdmissionError("release-admission packet digest mismatch")
    if packet.get("repository") != {"name": REPOSITORY, "id": REPOSITORY_ID}:
        raise AdmissionError("packet repository mismatch")
    if packet.get("run") != {"id": run_id, "attempt": run_attempt}:
        raise AdmissionError("packet run or attempt mismatch")
    workflow = packet.get("workflow")
    if not isinstance(workflow, dict) or workflow.get("name") != WORKFLOW_NAME \
            or workflow.get("path") != WORKFLOW_PATH \
            or workflow.get("ref") != f"{REPOSITORY}/{WORKFLOW_PATH}@refs/heads/main" \
            or workflow.get("sha") != candidate_sha:
        raise AdmissionError("packet workflow identity mismatch")
    for key in ("candidate_sha", "head_sha", "checkout_sha"):
        if packet.get(key) != candidate_sha:
            raise AdmissionError(f"packet {key} mismatch")
    plan = packet.get("ci_plan")
    if not isinstance(plan, dict) or digest(plan) != packet.get("ci_plan_binding"):
        raise AdmissionError("packet CI plan binding mismatch")
    if plan != {"version": 1, "event": "push", "checkout": candidate_sha,
                "head": candidate_sha, "base": None, "paths": [], "mode": "full"}:
        raise AdmissionError("release requires the complete automatic main-push plan")
    if packet.get("event") != "push" or packet.get("ref") != "refs/heads/main":
        raise AdmissionError("release requires automatic main verification")
    if packet.get("expected_checks") != list(CORE_JOBS.values()) \
            or packet.get("observed_checks") != {name: "success" for name in CORE_JOBS.values()}:
        raise AdmissionError("packet check aggregation is incomplete")
    if packet.get("accepted_exclusions") != [] or packet.get("blocking_reasons") != []:
        raise AdmissionError("release packet contains exclusions or blockers")
    if packet.get("verification_scope") != "MAIN_RELEASE_CANDIDATE_FULL" \
            or packet.get("source_verified") is not True \
            or packet.get("release_candidate_eligible") is not True:
        raise AdmissionError("packet is not a main release candidate")
    if packet.get("permission_enabled") is not False \
            or packet.get("consumer_acceptance") != "PENDING_RO04" \
            or packet.get("deployment_performed") is not False:
        raise AdmissionError("CI packet improperly claims live state")
    return packet


def validate_standard_packet(packet, *, run_id, run_attempt, candidate_sha):
    if not isinstance(packet, dict) or packet.get("format") != "tlws-mfdata-release-admission-v2":
        raise AdmissionError("unsupported release-admission packet")
    signature = packet.get("packet_sha256")
    unsigned = {key: value for key, value in packet.items() if key != "packet_sha256"}
    if signature != digest(unsigned):
        raise AdmissionError("release-admission packet digest mismatch")
    if packet.get("repository") != {"name": REPOSITORY, "id": REPOSITORY_ID}:
        raise AdmissionError("packet repository mismatch")
    if packet.get("run") != {"id": run_id, "attempt": run_attempt}:
        raise AdmissionError("packet run or attempt mismatch")
    workflow = packet.get("workflow")
    if not isinstance(workflow, dict) or workflow.get("name") != WORKFLOW_NAME \
            or workflow.get("path") != WORKFLOW_PATH \
            or workflow.get("ref") != f"{REPOSITORY}/{WORKFLOW_PATH}@refs/heads/main" \
            or workflow.get("sha") != candidate_sha:
        raise AdmissionError("packet workflow identity mismatch")
    for key in ("candidate_sha", "head_sha", "checkout_sha"):
        if packet.get(key) != candidate_sha:
            raise AdmissionError(f"packet {key} mismatch")
    plan = packet.get("ci_plan")
    if not isinstance(plan, dict) or digest(plan) != packet.get("ci_plan_binding"):
        raise AdmissionError("packet CI plan binding mismatch")
    if plan != {"version": 2, "event": "push", "checkout": candidate_sha,
                "head": candidate_sha, "base": None, "paths": [], "mode": "standard", "sql_coverage": "NOT_RUN_BY_POLICY", "breaking_change_reason": None}:
        raise AdmissionError("release requires the complete automatic main-push plan")
    if packet.get("event") != "push" or packet.get("ref") != "refs/heads/main":
        raise AdmissionError("release requires automatic main verification")
    if packet.get("expected_checks") != list(_standard_policy().CORE_JOBS.values()) \
            or packet.get("observed_checks") != {name: "success" for name in _standard_policy().CORE_JOBS.values()}:
        raise AdmissionError("packet check aggregation is incomplete")
    if packet.get("accepted_exclusions") != standard_exclusions() or packet.get("blocking_reasons") != []:
        raise AdmissionError("release packet contains exclusions or blockers")
    if packet.get("verification_scope") != "MAIN_RELEASE_CANDIDATE_STANDARD" \
            or packet.get("source_verified") is not True \
            or packet.get("release_candidate_eligible") is not True:
        raise AdmissionError("packet is not a main release candidate")
    if packet.get("permission_enabled") is not False \
            or packet.get("consumer_acceptance") != "PENDING_RO04" \
            or packet.get("deployment_performed") is not False:
        raise AdmissionError("CI packet improperly claims live state")
    if packet.get("sql_coverage") != "NOT_RUN_BY_POLICY" or packet.get("full_native_acceptance") is not False:
        raise AdmissionError("STANDARD cannot claim SQL acceptance")
    return packet


_DEV_ONCE_TESTED = "e471470f9d7b5694e8f53d831f47bf4bb5cbac5c"
_DEV_ONCE_TREE = "1354927c7d0e41c6bf8bbb8f54d865fb3b420d13"
_DEV_ONCE_PACKET = "3eecd44754fc1bfd9746bbf7c45f14c02693652b6612e818f9ce8f9d369b71c5"
_DEV_ONCE_ARCHIVE = "6b44c4d8582f6d723985535a7f445179a3e098f3eaebedef0d769dd3cd4b6354"
_DEV_ONCE_WORKFLOW = ".github/workflows/rollout-verified-review-dev.yml"
_DEV_ONCE_WORKFLOW_ID = 383807757
_DEV_ONCE_OPERATIONS = {
    93: ("private-activation", "op-nse261204a3"),
}
_DEV_ONCE_A2_HEAD = "4f1960387a84647464273c59692b1683a31d3571"
_DEV_ONCE_P5_HEAD = "df0ad68eb4ade49a0692c5b5ef9c0b57ed0c1fe1"
_DEV_ONCE_P4_HEAD = "a7167173035625612531d68f51d2e7db75f4070f"
_DEV_ONCE_D1_HEAD = "d6242a3835acf3e0fdb806fec8106c1a890ae078"
_DEV_ONCE_P2_HEAD = "5614cbc3d976aea0cd66478d983f5dc3f9b3c579"
_DEV_ONCE_B4_HEAD = "ab113f741e0aadda9031c61ff3b0e7f69e4b3ad6"
_DEV_ONCE_PRIOR_RUNS = (
    (84, 47154697595, "success", _DEV_ONCE_B4_HEAD),
    (85, 47155735553, "failure", _DEV_ONCE_B4_HEAD),
    (86, 47186203949, "failure", _DEV_ONCE_P2_HEAD),
    (87, 47195752133, "success", _DEV_ONCE_D1_HEAD),
    (88, 47270857807, "failure", _DEV_ONCE_TESTED),
    (89, 47273767282, "failure", _DEV_ONCE_P4_HEAD),
    (90, 47342824221, "success", _DEV_ONCE_P5_HEAD),
    (91, 47343797318, "failure", _DEV_ONCE_P5_HEAD),
    (92, 47347296185, "failure", _DEV_ONCE_A2_HEAD),
)
_DEV_ONCE_SOURCE = ("0ca455f1dc6f8d0e99413ae38a320669acbc316a4c9d8426098900a93d084dc4", 3617480)
_DEV_ONCE_CANDIDATE = ("4dd295646463d0a949505b6b108c2c6d365eea4a7a303313f3e45c7c0b6326ba", 20546380)
_DEV_ONCE_ROUTES = ("58aeb519f33b5861210e3bfe19f3fdc1e46a7714e76e5656c59df9d38775ff16", 45256915)
_DEV_ONCE_ACTOR_ID = 302614530
_DEV_ONCE_COMPLETED = "2026-12-04T05:00:03Z"
_DEV_ONCE_EXPIRES = "2026-12-05T05:00:03Z"
_DEV_ONCE_DISPATCH_CUTOFF = "2026-12-04T19:30:00Z"
_DEV_ONCE_APPROVED_FILES = {
    "scripts/nse_ops/controller.py": "a7f227cc2838378a7d6d5c7e5728d7a7f2562a0e",
    "tests/test_nse_operation_private_activation.py": "ead6f4a11c110a34d92b72495594e73c808bebbb",
    "scripts/nse_ops/private_activation.py": "40545f6c408c614504c83d661581b7764a6e8d6c",
    "scripts/nse_ops/worker.py": "7021f73c5eafadc5fb74baf3ae758ede20e734c6",
}


def _dev_once_require(condition, reason):
    if not condition:
        raise AdmissionError("one-off DEV admission: " + reason)


def _dev_once_date(value):
    _dev_once_require(isinstance(value, str) and re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", value),
        "missing or malformed GitHub timestamp")
    try:
        return datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError as exc:
        raise AdmissionError("one-off DEV admission: invalid GitHub timestamp") from exc


def _dev_once_now():
    # Trusted wall clock; tests replace this function, never an input/env setting.
    return datetime.now(timezone.utc)


def _dev_once_window():
    now = _dev_once_now()
    completed, expires = map(_dev_once_date, (_DEV_ONCE_COMPLETED, _DEV_ONCE_EXPIRES))
    _dev_once_require(isinstance(now, datetime) and now.tzinfo is not None
                      and now.utcoffset() == timedelta(0)
                      and completed <= now < _dev_once_date(_DEV_ONCE_DISPATCH_CUTOFF) <= expires
                      and expires - completed == timedelta(hours=24), "expired or invalid clock")
    return now


def _dev_once_tree(api, repo, tree_sha):
    tree = api.json(f"repos/{repo}/git/trees/{exact_sha(tree_sha)}?recursive=1")
    _dev_once_require(tree.get("sha") == tree_sha and tree.get("truncated") is False
                      and isinstance(tree.get("tree"), list), "incomplete server tree")
    entries = {}
    for row in tree["tree"]:
        path, kind, mode, sha = (row.get(key) for key in ("path", "type", "mode", "sha"))
        _dev_once_require(isinstance(path, str) and path not in entries
                          and kind in {"blob", "tree", "commit"}
                          and isinstance(mode, str) and isinstance(sha, str)
                          and SHA_RE.fullmatch(sha), "invalid server tree entry")
        # Directory hashes change when their child changes; retain their path/mode.
        entries[path] = (kind, mode, None if kind == "tree" else sha)
    return entries


def _dev_once_inputs(event_path, candidate_sha, action, operation_id, now):
    def invalid_constant(_):
        raise AdmissionError("non-JSON dispatch constant")

    def unique(pairs):
        value = {}
        for key, item in pairs:
            _dev_once_require(key not in value, "duplicate dispatch member")
            value[key] = item
        return value

    try:
        with Path(event_path).open("rb") as stream:
            raw = stream.read(1024 * 1024 + 1)
        _dev_once_require(len(raw) <= 1024 * 1024, "dispatch event exceeds limit")
        event = json.loads(raw, object_pairs_hook=unique, parse_constant=invalid_constant)
        inputs = event["inputs"]
        _dev_once_require(isinstance(inputs, dict) and set(inputs) == {
            "operation", "expected_git_sha", "verify_run_id", "verify_run_attempt",
            "manifest_json", "approved_manifest_hash",
        }, "exact NSE dispatch input members required")
        requested = {key: inputs[key] for key in (
            "operation", "expected_git_sha", "verify_run_id", "verify_run_attempt",
        )}
        _dev_once_require(requested == {
            "operation": "execute",
            "expected_git_sha": candidate_sha,
            "verify_run_id": "47263170979",
            "verify_run_attempt": "1",
        }, "exact NSE DEV rollout inputs required")
        seal = inputs["approved_manifest_hash"]
        _dev_once_require(isinstance(seal, str) and re.fullmatch(r"[a-f0-9]{64}", seal),
                          "explicit manifest seal required")
        manifest = json.loads(inputs["manifest_json"], object_pairs_hook=unique,
                              parse_constant=invalid_constant)
        _dev_once_require(isinstance(manifest, dict)
                          and manifest.get("format") == "mfdata-nse-dev-operation-v1"
                          and manifest.get("controller_git_sha") == candidate_sha
                          and manifest.get("action") == action
                          and manifest.get("operation_id") == operation_id,
                          "dispatch must select its designated NSE stage")
        _dev_once_require(manifest.get("reuse_bootstrap_credentials", False) is False,
                          "the installation run is complete")
        expires = _dev_once_date(manifest.get("expires_at"))
        _dev_once_require(now < expires <= _dev_once_date(_DEV_ONCE_DISPATCH_CUTOFF),
                          "operation seal must expire within the approved dispatch window")
        if action == "publish":
            refs = manifest["inputs"]
            _dev_once_require(isinstance(refs, dict) and set(refs) == {"source", "candidate", "routes"}
                              and manifest.get("candidate_sha256") == _DEV_ONCE_CANDIDATE[0]
                              and manifest.get("expected_head") == {"snapshot_id": None, "generation": 0},
                              "publication must use the reviewed inputs and initial head")
            for key, (sha, size) in {
                "source": _DEV_ONCE_SOURCE, "candidate": _DEV_ONCE_CANDIDATE, "routes": _DEV_ONCE_ROUTES,
            }.items():
                ref = refs[key]
                name = (f"nse-sch44/production-web/payloads/sha256/{sha}.txt" if key == "source"
                        else f"nse-sch44/reviewed-inputs/sha256/{sha}.json")
                _dev_once_require(isinstance(ref, dict) and ref.get("name") == name and ref.get("sha256") == sha
                                  and ref.get("bytes") == size, "reviewed input bytes differ")
                if key == "source":
                    _dev_once_require(ref.get("generation") == "1796126801127239",
                                      "reviewed archive generation differs")
        if action == "private-activation":
            probe = manifest["probe"]
            _dev_once_require(isinstance(probe, dict)
                              and probe.get("source_snapshot_id") == "c6eb2b4f-b277-554f-92a0-8b226328e2d9"
                              and probe.get("match_run_id") == "fa101bca-1eaa-577e-90c5-eccc023b580a"
                              and probe.get("source_sha256") == _DEV_ONCE_SOURCE[0]
                              and probe.get("source_generation") == probe.get("match_generation") == 1,
                              "activation must spot-test the reviewed publication")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise AdmissionError("one-off DEV admission: invalid NSE rollout event") from exc


def _dev_once_previous_rollouts(api, repo, candidate_sha, number):
    # Check the verified install, spent publications, and rollback diagnostic
    # under their original merged heads.
    for run_number, run_id, conclusion, head_sha in _DEV_ONCE_PRIOR_RUNS:
        path = f"repos/{repo}/actions/runs/{run_id}"
        expected = {
            "id": run_id, "run_number": run_number, "status": "completed",
            "conclusion": conclusion, "workflow_id": _DEV_ONCE_WORKFLOW_ID,
            "head_sha": head_sha, "head_branch": "main",
            "event": "workflow_dispatch", "run_attempt": 1,
        }
        for document in (api.json(path), api.json(path + "/attempts/1")):
            _dev_once_require(all(document.get(key) == value for key, value in expected.items())
                              and (document.get("actor") or {}).get("id") == _DEV_ONCE_ACTOR_ID
                              and (document.get("triggering_actor") or {}).get("id") == _DEV_ONCE_ACTOR_ID,
                              "designated install, publication, or diagnostic provenance differs")
    prior = {n for n in _DEV_ONCE_OPERATIONS if n < number}
    if not prior:
        return
    path = f"repos/{repo}/actions/workflows/{_DEV_ONCE_WORKFLOW_ID}/runs"
    inventory = api.json(f"{path}?branch=main&event=workflow_dispatch&head_sha={candidate_sha}&per_page=100")
    runs = inventory.get("workflow_runs")
    _dev_once_require(isinstance(runs, list) and inventory.get("total_count") == len(runs) <= 100,
                      "prior rollout inventory incomplete")
    earlier = [run for run in runs if run.get("run_number") in prior]
    _dev_once_require(len(earlier) == len(prior) and {run.get("run_number") for run in earlier} == prior
                      and all(run.get("status") == "completed" and run.get("conclusion") == "success"
                              and run.get("workflow_id") == _DEV_ONCE_WORKFLOW_ID
                              and run.get("head_sha") == candidate_sha and run.get("head_branch") == "main"
                              and run.get("event") == "workflow_dispatch" and run.get("run_attempt") == 1
                              and (run.get("actor") or {}).get("id") == _DEV_ONCE_ACTOR_ID
                              for run in earlier), "each preceding NSE stage must succeed before continuing")


def _dev_once_evidence(api, repo, candidate_sha, run, attempt, jobs, artifact, packet):
    """Admit the reviewed NSE DEV stages through the existing rollout workflow.

    GitHub never reassigns the workflow run number on a second dispatch.
    The attempt check also rules out reruns of the designated dispatch.
    """
    now = _dev_once_window()
    _dev_once_require(run.get("workflow_id") == 378393840, "designated Verify workflow differs")
    controller_sha = exact_sha(os.getenv("GITHUB_WORKFLOW_SHA"), "trusted workflow SHA")
    _dev_once_require(controller_sha == candidate_sha, "deploy must use the reviewed follow-up")
    number = os.getenv("GITHUB_RUN_NUMBER")
    _dev_once_require(number in {str(n) for n in _DEV_ONCE_OPERATIONS},
                      "only the designated rollout runs are accepted")
    run_number = int(number)
    action, operation_id = _DEV_ONCE_OPERATIONS[run_number]
    expected = {
        "GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "workflow_dispatch",
        "GITHUB_REPOSITORY": REPOSITORY, "GITHUB_REPOSITORY_ID": str(REPOSITORY_ID),
        "GITHUB_REF": "refs/heads/main", "GITHUB_SHA": controller_sha, "GITHUB_JOB": "admission",
        "GITHUB_WORKFLOW": "Roll out verified fund review DEV",
        "GITHUB_WORKFLOW_REF": f"{REPOSITORY}/{_DEV_ONCE_WORKFLOW}@refs/heads/main",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_ACTOR_ID": str(_DEV_ONCE_ACTOR_ID),
    }
    _dev_once_require(all(os.getenv(key) == value for key, value in expected.items()),
                      "manual DEV workflow context required")
    _dev_once_inputs(os.getenv("GITHUB_EVENT_PATH", ""), candidate_sha, action, operation_id, now)
    _dev_once_previous_rollouts(api, repo, candidate_sha, run_number)
    caller_id = os.getenv("GITHUB_RUN_ID", "")
    _dev_once_require(re.fullmatch(r"[1-9][0-9]*", caller_id) is not None
                      and caller_id != "47263170979", "invalid caller run")
    caller_path = f"repos/{repo}/actions/runs/{caller_id}"
    caller = api.json(caller_path)
    caller_attempt = api.json(caller_path + "/attempts/1")
    expected_caller = {
        "id": int(caller_id), "run_attempt": 1, "event": "workflow_dispatch",
        "path": _DEV_ONCE_WORKFLOW, "name": expected["GITHUB_WORKFLOW"],
        "workflow_id": _DEV_ONCE_WORKFLOW_ID, "run_number": run_number,
        "head_branch": "main", "head_sha": controller_sha,
        "status": "in_progress", "conclusion": None,
        "url": "https://api.github.com/" + caller_path,
    }
    _dev_once_require(all(caller.get(key) == value == caller_attempt.get(key)
                          for key, value in expected_caller.items())
                      and type(caller.get("workflow_id")) is int
                      and caller["workflow_id"] == caller_attempt.get("workflow_id")
                      and caller_attempt.get("jobs_url") == expected_caller["url"] + "/attempts/1/jobs",
                      "caller provenance differs")
    for doc in (caller, caller_attempt):
        for key in ("actor", "triggering_actor"):
            _dev_once_require((doc.get(key) or {}).get("id") == _DEV_ONCE_ACTOR_ID,
                              "dispatching account differs")
        for key in ("repository", "head_repository"):
            _dev_once_require((doc.get(key) or {}).get("full_name") == REPOSITORY
                              and (doc.get(key) or {}).get("id") == REPOSITORY_ID,
                              "caller repository differs")
    caller_jobs = api.json(caller_path + "/attempts/1/jobs?per_page=100")
    rows = caller_jobs.get("jobs")
    _dev_once_require(isinstance(rows, list) and caller_jobs.get("total_count") == len(rows)
                      and len(rows) <= 2
                      and len({job.get("name") for job in rows}) == len(rows)
                      and all(job.get("name") in {"admission", "rollout"} for job in rows),
                      "incomplete caller job inventory")
    active = [job for job in rows if job.get("name") == "admission"]
    _dev_once_require(len(active) == 1, "active admission job required")
    job = active[0]
    _dev_once_require(job.get("run_id") == int(caller_id) and job.get("head_sha") == controller_sha
                      and type(job.get("id")) is int and job["id"] > 0
                      and job.get("run_url") == expected_caller["url"]
                      and job.get("url") == f"https://api.github.com/repos/{repo}/actions/jobs/{job['id']}"
                      and ("run_attempt" not in job or job["run_attempt"] == 1)
                      and job.get("head_branch") == "main"
                      and job.get("workflow_name") == expected["GITHUB_WORKFLOW"]
                      and job.get("status") == "in_progress" and job.get("conclusion") is None,
                      "active admission job differs")
    _dev_once_require(_dev_once_date(caller.get("run_started_at"))
                      <= _dev_once_date(job.get("started_at")) <= now
                      and job.get("completed_at") is None, "caller job chronology differs")
    steps = job.get("steps") or []
    for name, status, conclusion in (
        ("Verify trusted admission source before running repository code", "completed", "success"),
        ("Require exact automatic MAIN release admission", "in_progress", None),
    ):
        matches = [step for step in steps if step.get("name") == name]
        _dev_once_require(len(matches) == 1 and matches[0].get("status") == status
                          and matches[0].get("conclusion") == conclusion, "caller step differs")

    # Server-bound times cannot renew the fixed full-test completion/expiry.
    for doc in (run, attempt, caller, caller_attempt):
        times = [_dev_once_date(doc.get(key)) for key in ("created_at", "run_started_at", "updated_at")]
        _dev_once_require(times[0] <= times[1] <= times[2] <= now, "contradictory run chronology")
    for key in ("created_at", "run_started_at"):
        _dev_once_require(run.get(key) == attempt.get(key)
                          and caller.get(key) == caller_attempt.get(key), "mixed attempt times")
    _dev_once_require(run.get("updated_at") == "2026-12-04T05:00:12Z"
                      and attempt.get("updated_at") == "2026-12-04T05:00:13Z",
                      "designated Verify completion timestamps differ")
    expected_jobs = {144807388705: CORE_JOBS["plan"], 144807436800: CORE_JOBS["tests"],
                     144807436782: CORE_JOBS["verify"], 144831969851: AGGREGATE_JOB}
    _dev_once_require({job["id"]: job["name"] for job in jobs} == expected_jobs,
                      "designated job identities differ")
    for job in jobs:
        start, end = map(_dev_once_date, (job.get("started_at"), job.get("completed_at")))
        _dev_once_require(_dev_once_date(run["run_started_at"]) <= start <= end
                          <= _dev_once_date(run["updated_at"]), "contradictory job chronology")
    complete = max(_dev_once_date(job["completed_at"]) for job in jobs
                   if job["name"] in (CORE_JOBS["tests"], CORE_JOBS["verify"]))
    _dev_once_require(complete == _dev_once_date(_DEV_ONCE_COMPLETED)
                      and complete <= _dev_once_date(caller["created_at"]), "full completion differs")
    by_name = {job["name"]: job for job in jobs}
    aggregate_steps = by_name[AGGREGATE_JOB].get("steps") or []
    _dev_once_require({step.get("name") for step in aggregate_steps} == {
        "Set up job", "Run actions/checkout@v4", "Run actions/setup-python@v5",
        "Build exact release-admission decision", "Retain the current-attempt admission result",
        "Post Run actions/setup-python@v5", "Post Run actions/checkout@v4", "Complete job",
    } and len(aggregate_steps) == 8
        and all(step.get("status") == "completed" and step.get("conclusion") == "success"
                for step in aggregate_steps), "designated admission job steps differ")
    _dev_once_require(_dev_once_date(by_name[CORE_JOBS["plan"]]["completed_at"])
                      <= min(_dev_once_date(by_name[CORE_JOBS[key]]["started_at"])
                             for key in ("tests", "verify"))
                      and complete <= _dev_once_date(by_name[AGGREGATE_JOB]["started_at"]),
                      "contradictory full-attempt ordering")
    artifact_run = artifact.get("workflow_run") or {}
    _dev_once_require(artifact.get("created_at") == "2026-12-04T05:00:09Z"
                      and _dev_once_date(by_name[AGGREGATE_JOB]["started_at"])
                      <= _dev_once_date(artifact["created_at"])
                      <= _dev_once_date(by_name[AGGREGATE_JOB]["completed_at"]) <= now
                      < _dev_once_date(artifact.get("expires_at"))
                      and artifact_run.get("repository_id") == REPOSITORY_ID
                      and artifact_run.get("head_repository_id") == REPOSITORY_ID
                      and artifact_run.get("head_branch") == "main"
                      and packet["packet_sha256"] == _DEV_ONCE_PACKET, "artifact binding differs")

    tested = api.json(f"repos/{repo}/git/commits/{_DEV_ONCE_TESTED}")
    controller = api.json(f"repos/{repo}/git/commits/{controller_sha}")
    _dev_once_require(tested.get("sha") == _DEV_ONCE_TESTED
                      and (tested.get("tree") or {}).get("sha") == _DEV_ONCE_TREE
                      and controller.get("sha") == controller_sha
                      and isinstance(controller.get("parents"), list)
                      and len(controller["parents"]) == 1
                      and controller["parents"][0].get("sha") == _DEV_ONCE_A2_HEAD,
                      "follow-up must have the reviewed A2 commit as sole parent")
    before = _dev_once_tree(api, repo, _DEV_ONCE_TREE)
    after = _dev_once_tree(api, repo, (controller.get("tree") or {}).get("sha"))
    raw = Path(__file__).read_bytes()
    local_blob = hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest()
    approved_blobs = _DEV_ONCE_APPROVED_FILES | {"scripts/release_admission.py": local_blob}
    for path, blob in approved_blobs.items():
        old, new = before.pop(path, None), after.pop(path, None)
        _dev_once_require(old is not None and old[:2] == ("blob", "100644")
                          and new == ("blob", "100644", blob) and new != old,
                          f"reviewed follow-up differs at {path}")
    _dev_once_require(before == after, "unreviewed paths changed from the tested tree")
    checked = _dev_once_window()  # Expiry during retrieval also stops admission.
    _dev_once_require(checked >= now, "clock moved backwards")
    return {"verification_scope": "DEV_NSE_STAGED_ROLLOUT_47263170979",
            "tested_sha": _DEV_ONCE_TESTED, "tested_tree": _DEV_ONCE_TREE,
            "admitted_sha": candidate_sha, "tested_run_conclusion": "success",
            "admission_workflow_sha": controller_sha,
            "packet_verification_scope": packet["verification_scope"],
            "exception_expires_at": _DEV_ONCE_DISPATCH_CUTOFF,
            "caller_run_id": int(caller_id), "caller_run_attempt": 1,
            "caller_run_number": run_number, "nse_operation": action}, checked


def consume(api, *, repository, run_id, run_attempt, candidate_sha):
    if repository != REPOSITORY:
        raise AdmissionError("consumer repository mismatch")
    positive_int(run_id, "run ID")
    positive_int(run_attempt, "run attempt")
    exact_sha(candidate_sha, "candidate SHA")
    encoded_repo = "/".join(urllib.parse.quote(part, safe="") for part in repository.split("/"))
    run = api.json(f"repos/{encoded_repo}/actions/runs/{run_id}")
    if run.get("id") != run_id or run.get("run_attempt") != run_attempt:
        raise AdmissionError("GitHub run/attempt mismatch")
    if run.get("name") != WORKFLOW_NAME or run.get("path") != WORKFLOW_PATH \
            or run.get("workflow_id") is None:
        raise AdmissionError("GitHub workflow identity mismatch")
    repository_doc = run.get("repository") or {}
    head_repository = run.get("head_repository") or {}
    if repository_doc.get("full_name") != REPOSITORY \
            or head_repository.get("full_name") != REPOSITORY \
            or repository_doc.get("id") != REPOSITORY_ID \
            or head_repository.get("id") != REPOSITORY_ID:
        raise AdmissionError("GitHub run repository mismatch")
    dev_once = (run_id == 47263170979 and run_attempt == 1 and candidate_sha != _DEV_ONCE_TESTED
                and run.get("status") == "completed" and run.get("conclusion") == "success")
    tested_sha = _DEV_ONCE_TESTED if dev_once else candidate_sha
    if run.get("event") != "push" or run.get("head_branch") != "main" \
            or run.get("head_sha") != tested_sha:
        raise AdmissionError("GitHub run is not the exact automatic main candidate")
    if run.get("status") != "completed" or run.get("conclusion") != "success":
        raise AdmissionError("GitHub run is incomplete or unsuccessful")

    # Attempt isolation comes from GitHub's attempt-specific endpoints, not an
    # undocumented mandatory job.run_attempt field. Bind the attempt metadata
    # back to the current successful run before using its complete job set.
    run_path = f"repos/{encoded_repo}/actions/runs/{run_id}"
    run_url = "https://api.github.com/" + run_path
    attempt_path = f"{run_path}/attempts/{run_attempt}"
    attempt = api.json(attempt_path)
    bound_fields = ("id", "run_attempt", "name", "path", "workflow_id", "event",
                    "head_branch", "head_sha", "status", "conclusion", "url")
    if any(attempt.get(key) != run.get(key) for key in bound_fields) \
            or run.get("url") != run_url \
            or attempt.get("jobs_url") != "https://api.github.com/" + attempt_path + "/jobs":
        raise AdmissionError("GitHub attempt provenance mismatch")
    for key in ("repository", "head_repository"):
        if (attempt.get(key) or {}).get("full_name") != REPOSITORY \
                or (attempt.get(key) or {}).get("id") != REPOSITORY_ID:
            raise AdmissionError("GitHub attempt repository mismatch")
    job_doc = api.json(attempt_path + "/jobs?per_page=100")
    jobs = job_doc.get("jobs")
    standard_jobs = any(isinstance(j, dict) and j.get("name") == _standard_policy().CORE_JOBS["tests"] for j in (jobs or []))
    current_jobs = _standard_policy().CORE_JOBS if standard_jobs else CORE_JOBS
    expected_names = set(current_jobs.values()) | {AGGREGATE_JOB}
    if job_doc.get("total_count") != len(expected_names) or not isinstance(jobs, list) \
            or len(jobs) != len(expected_names) or {job.get("name") for job in jobs} != expected_names:
        raise AdmissionError("attempt does not contain the complete distinct job set")
    job_ids = set()
    for job in jobs:
        job_id = positive_int(job.get("id"), "job ID")
        if job_id in job_ids:
            raise AdmissionError("attempt contains duplicate job identities")
        job_ids.add(job_id)
        if job.get("run_id") != run_id or job.get("run_url") != run_url \
                or job.get("url") != f"https://api.github.com/repos/{encoded_repo}/actions/jobs/{job_id}" \
                or job.get("head_sha") != tested_sha or job.get("head_branch") != "main" \
                or job.get("workflow_name") != WORKFLOW_NAME \
                or ("run_attempt" in job and job["run_attempt"] != run_attempt) \
                or job.get("status") != "completed" or job.get("conclusion") != "success":
            raise AdmissionError(f"required job {job.get('name')} is stale, partial or unsuccessful")
    core = [job for job in jobs if job.get("name") in set(current_jobs.values())]
    if standard_jobs:
        __import__("ci_current_standard_admission").require_standard_jobs(core)
    else:
        _policy().require_full_policy_jobs(core)

    artifact_name = f"{ARTIFACT_PREFIX}-{run_id}-{run_attempt}"
    artifact_doc = api.json(f"repos/{encoded_repo}/actions/runs/{run_id}/artifacts?per_page=100")
    artifacts = artifact_doc.get("artifacts")
    if not isinstance(artifacts, list) or artifact_doc.get("total_count", 0) > 100:
        raise AdmissionError("complete artifact inventory unavailable")
    matches = [row for row in artifacts if row.get("name") == artifact_name]
    if len(matches) != 1 or matches[0].get("expired") is not False:
        raise AdmissionError("exact current-attempt release-admission artifact required")
    artifact_run = matches[0].get("workflow_run") or {}
    if artifact_run.get("id") != run_id or artifact_run.get("head_sha") != tested_sha:
        raise AdmissionError("mixed-run release-admission artifact")
    if dev_once:
        _dev_once_require(artifact_doc.get("total_count") == len(artifacts) == 1
                          and matches[0].get("id") == 15810328226
                          and matches[0].get("digest") == "sha256:" + _DEV_ONCE_ARCHIVE
                          and matches[0].get("archive_download_url") ==
                          f"https://api.github.com/repos/{encoded_repo}/actions/artifacts/15810328226/zip",
                          "designated archive differs")
    archive = api.bytes(matches[0]["archive_download_url"])
    if dev_once:
        _dev_once_require(hashlib.sha256(archive).hexdigest() == _DEV_ONCE_ARCHIVE,
                          "designated archive bytes differ")
    packet = _packet_from_archive(archive)
    if standard_jobs != (packet.get("format") == "tlws-mfdata-release-admission-v2"):
        raise AdmissionError("packet/job policy version mismatch")
    validate_packet(packet, run_id=run_id, run_attempt=run_attempt, candidate_sha=tested_sha)
    exception, checked = (_dev_once_evidence(api, encoded_repo, candidate_sha, run, attempt,
                                            jobs, matches[0], packet) if dev_once else ({}, None))

    if dev_once:
        latest_run = api.json(run_path)
        _dev_once_require(all(latest_run.get(key) == run.get(key) for key in (*bound_fields, "updated_at")),
                          "Verify run changed during admission")
    ref_doc = api.json(f"repos/{encoded_repo}/git/ref/heads/main")
    if (ref_doc.get("object") or {}).get("sha") != candidate_sha:
        raise AdmissionError("candidate is stale relative to current main")
    if dev_once:
        _dev_once_require(_dev_once_window() >= checked, "clock moved backwards")
    return {
        "release_admitted": True,
        "candidate_sha": candidate_sha,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "verification_scope": packet["verification_scope"],
        "permission_enabled": False,
        "consumer_acceptance": "PENDING_RO04",
        "deployment_performed": False,
        "packet_sha256": packet["packet_sha256"],
        **exception,
    }


def guarded_mutation(admission, operation):
    """Call an injected mutation only after a complete release decision."""
    if admission.get("release_admitted") is not True:
        raise AdmissionError("release mutation blocked by admission")
    return operation(admission)


def consume_command(args):
    api = GitHubAPI(os.environ.get("GITHUB_TOKEN"))
    result = consume(api, repository=args.repository, run_id=args.run_id,
                     run_attempt=args.run_attempt, candidate_sha=args.candidate_sha)
    Path(args.output).write_text(json.dumps(result, sort_keys=True, indent=2) + "\n")
    with Path(args.summary).open("a") as stream:
        stream.write("# Consumed release admission\n\n")
        stream.write(f"- Candidate: `{result['candidate_sha']}`\n")
        if "tested_sha" in result:
            stream.write(f"- Scope: `{result['verification_scope']}`\n")
            stream.write(f"- Tested SHA: `{result['tested_sha']}`\n")
            stream.write(f"- Tested run conclusion: `{result['tested_run_conclusion']}`\n")
            stream.write(f"- Admission workflow SHA: `{result['admission_workflow_sha']}`\n")
            stream.write(f"- NSE DEV operation: `{result['nse_operation']}` in run `{result['caller_run_number']}`\n")
            stream.write(f"- Exception expires: `{result['exception_expires_at']}`\n")
        stream.write(f"- Verify run/attempt: `{result['run_id']}/{result['run_attempt']}`\n")
        stream.write("- Release mutation performed by this check: `false`\n")
        stream.write("- Permission enabled: `false`\n")
        stream.write("- Consumer acceptance: `PENDING_RO04`\n")
    if args.github_output:
        with Path(args.github_output).open("a") as stream:
            stream.write(f"candidate_sha={result['candidate_sha']}\n")
            stream.write(f"packet_sha256={result['packet_sha256']}\n")
    print(json.dumps(result, sort_keys=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="operation", required=True)
    producer = sub.add_parser("emit")
    producer.add_argument("--output", type=Path, required=True)
    producer.add_argument("--summary", type=Path, required=True)
    consumer = sub.add_parser("consume")
    consumer.add_argument("--repository", default=REPOSITORY)
    consumer.add_argument("--run-id", type=int, required=True)
    consumer.add_argument("--run-attempt", type=int, required=True)
    consumer.add_argument("--candidate-sha", required=True)
    consumer.add_argument("--output", required=True)
    consumer.add_argument("--summary", required=True)
    consumer.add_argument("--github-output")
    args = parser.parse_args()
    if args.operation == "emit":
        packet = emit(args.output, args.summary)
        print(json.dumps(packet, sort_keys=True))
        raise SystemExit(0 if packet["source_verified"] else 1)
    consume_command(args)


if __name__ == "__main__":
    main()
