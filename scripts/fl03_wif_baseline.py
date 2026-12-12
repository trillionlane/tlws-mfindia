"""Isolated in-cloud WIF baseline; preflight never calls the collector."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from time import monotonic

import fl03_readonly_evidence as e
import fl03_scheduler_inventory as scheduler
import fl03_wif_reader as reader
import prepare_fl03_release as p
import fl03_preflight_phases as phases

REPO = "trillionlane/tlws-mfindia"
DEPLOYER = "tlws-mf-data-deploy-dev@trillionlane-dev.iam.gserviceaccount.com"
WORKFLOW = REPO + "/.github/workflows/capture-fl03-baseline-wif-dev.yml@refs/heads/main"


def contract(env, doc):
    p.require(
        env.get("GITHUB_ACTIONS") == "true"
        and env.get("GITHUB_REPOSITORY") == REPO
        and env.get("GITHUB_REPOSITORY_ID") == "1403671867"
        and env.get("GITHUB_REF") == "refs/heads/main"
        and env.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
        and env.get("GITHUB_RUN_ATTEMPT") == "1"
        and env.get("GITHUB_WORKFLOW_REF") == WORKFLOW
        and re.fullmatch("[0-9a-f]{40}", env.get("GITHUB_SHA", "")),
        "WIF_WORKFLOW_BINDING",
    )
    provider = env.get("EXPECTED_WIF_PROVIDER", "")
    p.require(
        env.get("EXPECTED_WIF_ACCOUNT") == DEPLOYER
        and env.get("EXPECTED_PROJECT") == "trillionlane-dev"
        and re.fullmatch(
            r"projects/[0-9]+/locations/global/workloadIdentityPools/[A-Za-z0-9_-]+/providers/[A-Za-z0-9_-]+",
            provider,
        ),
        "WIF_IDENTITY_BINDING",
    )
    p.require(
        doc.get("type") == "external_account"
        and doc.get("audience") == "//iam.googleapis.com/" + provider
        and doc.get("token_url") == "https://sts.googleapis.com/v1/token"
        and doc.get("subject_token_type") == "urn:ietf:params:oauth:token-type:jwt"
        and doc.get("service_account_impersonation_url")
        == "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/"
        + DEPLOYER
        + ":generateAccessToken",
        "WIF_CREDENTIAL_BINDING",
    )
    source = doc.get("credential_source", {})
    url = env.get("ACTIONS_ID_TOKEN_REQUEST_URL", "")
    p.require(
        type(source) is dict
        and set(source) == {"url", "headers", "format"}
        and url.startswith("https://")
        and source.get("url", "").startswith(url)
        and env.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
        and source.get("headers")
        == {"Authorization": "Bearer " + env["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]}
        and source.get("format")
        == {"type": "json", "subject_token_field_name": "value"},
        "WIF_CREDENTIAL_SOURCE",
    )


class Auth:
    def __init__(self, env):
        self.env, self._token = env, None
        paths = [
            env.get(k)
            for k in (
                "GOOGLE_APPLICATION_CREDENTIALS",
                "GOOGLE_GHA_CREDS_PATH",
                "CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE",
            )
        ]
        p.require(all(paths) and len(set(paths)) == 1, "WIF_CREDENTIAL_FILE")
        self.credential_file = Path(paths[0])
        self.binding_hash = self.binding()
        output = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            timeout=10,
            text=True,
            check=True,
        )
        p.require(output.stdout.strip() == env["GITHUB_SHA"], "WIF_CHECKOUT_DRIFT")
        api = p.release.GitHubAPI(env.get("GH_TOKEN"))
        p.require(p.current_commit(api)[0] == env["GITHUB_SHA"], "WIF_MAIN_DRIFT")

    def binding(self):
        path = self.credential_file
        info = path.lstat()
        p.require(
            path.is_absolute()
            and not path.is_symlink()
            and stat.S_ISREG(info.st_mode)
            and path.parent.resolve() == Path(self.env["GITHUB_WORKSPACE"]).resolve()
            and info.st_uid == os.getuid()
            and not info.st_mode & 0o027
            and info.st_size <= 16384,
            "WIF_CREDENTIAL_FILE",
        )
        contract(self.env, json.loads(path.read_bytes(), object_pairs_hook=e.unique))
        return p.fingerprint(
            {
                "device": info.st_dev,
                "inode": info.st_ino,
                "ctime_ns": info.st_ctime_ns,
                "mtime_ns": info.st_mtime_ns,
                "mode": info.st_mode,
                "uid": info.st_uid,
                "gid": info.st_gid,
                "bytes": info.st_size,
                "provider": self.env["EXPECTED_WIF_PROVIDER"],
                "principal": DEPLOYER,
                "source": self.env["GITHUB_SHA"],
            }
        )

    def revalidate(self):
        with phases.observe(phases.BINDING):
            p.require(self.binding() == self.binding_hash, "WIF_BINDING_DRIFT")

    def command(self, *args):
        p.require(args == ("auth", "print-access-token"), "WIF_AUTH_COMMAND")
        self.revalidate()
        if self._token is None:
            with phases.observe(phases.TOKEN):
                child = {
                    k: self.env[k]
                    for k in ("HOME", "PATH", "CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE")
                }
                child.update(
                    CLOUDSDK_CORE_PROJECT="trillionlane-dev",
                    CLOUDSDK_CORE_DISABLE_PROMPTS="1",
                )
                result = subprocess.run(
                    ["gcloud", "auth", "print-access-token", "--quiet"],
                    env=child,
                    capture_output=True,
                    timeout=30,
                )
                p.require(
                    result.returncode == 0
                    and not result.stderr.strip()
                    and len(result.stdout) <= 16384,
                    "WIF_AUTH_UNAVAILABLE",
                )
                self._token = result.stdout.decode().strip()
                p.require(
                    re.fullmatch(r"[A-Za-z0-9._~+/=-]{1,16384}", self._token),
                    "WIF_AUTH_SHAPE",
                )
        return self._token

    def secret(self):
        self.revalidate()
        started = monotonic()
        with phases.observe(phases.SECRET, diagnosis=phases.SECRET_TRANSPORT):
            client = e.session()
        response = None
        try:
            token = self.command("auth", "print-access-token")
            with phases.observe(phases.SECRET, diagnosis=phases.SECRET_TRANSPORT):
                response = client.get(
                    reader.ACCESS,
                    headers={
                        "Authorization": "Bearer " + token,
                        "Accept": "application/json",
                        "Accept-Encoding": "identity",
                    },
                    allow_redirects=False,
                    stream=True,
                    timeout=(5, 10),
                )
            with phases.observe(phases.SECRET):
                # Malformed/unknown status is not a completed HTTP observation.
                status = response.status_code
                p.require(
                    type(status) is int and 100 <= status <= 599, "WIF_READER_SECRET_STATUS_UNKNOWN"
                )
            if status != 200:
                diagnosis = {403: phases.SECRET_HTTP_403, 404: phases.SECRET_HTTP_404}.get(
                    status, phases.SECRET_HTTP_OTHER
                )
                with phases.observe(phases.SECRET, diagnosis=diagnosis):
                    raise p.ReleaseError("WIF_READER_SECRET_ACCESS")
            raw, end = bytearray(), object()
            with phases.observe(phases.SECRET, diagnosis=phases.SECRET_TRANSPORT):
                chunks = iter(response.iter_content(4096))
            while True:
                # Continuing the same response stream, never a request retry.
                with phases.observe(phases.SECRET, diagnosis=phases.SECRET_TRANSPORT):
                    block = next(chunks, end)
                if block is end:
                    break
                with phases.observe(phases.SECRET):
                    p.require(type(block) is bytes, "WIF_READER_SECRET_CHUNK_UNKNOWN")
                with phases.observe(phases.SECRET, diagnosis=phases.SECRET_RESPONSE_BOUND):
                    p.require(
                        len(raw) + len(block) <= 16384 and monotonic() - started < 15,
                        "WIF_READER_SECRET_BOUND",
                    )
                raw.extend(block)
            with phases.observe(phases.SECRET, diagnosis=phases.SECRET_ENVELOPE):
                return json.loads(raw, object_pairs_hook=e.unique)
        finally:
            try:
                with phases.observe(phases.CLEANUP):
                    if response is not None:
                        response.close()
            finally:
                with phases.observe(phases.CLEANUP):
                    client.close()


def schedules(metadata, recorder, window):
    pages, token, seen, names, total = [], None, set(), set(), 0
    started = monotonic()
    for index in range(scheduler.MAX_PAGES):
        url = scheduler.URL if token is None else scheduler.next_url(token)
        p.require(
            url not in seen and monotonic() - started < scheduler.SECONDS,
            "FL03_SCHEDULER_INCOMPLETE",
        )
        seen.add(url)
        # A dedicated wrapper owns the Scheduler allowance; Metadata.get's
        # exact regional Run jobs 9MiB exception is not touched or reused.
        status, raw = metadata.scheduler_get(url)
        window.remaining()
        p.require(
            status == 200
            and len(raw) <= scheduler.PAGE_BYTES
            and monotonic() - started < scheduler.SECONDS,
            "FL03_SCHEDULER_INCOMPLETE",
        )
        recorder.write("scheduler/page-" + str(index) + ".raw", raw)
        rows, token = scheduler.page(raw)
        total += len(raw)
        p.require(
            total <= scheduler.TOTAL_BYTES
            and not names.intersection(row["name"] for row in rows),
            "FL03_SCHEDULER_INCOMPLETE",
        )
        names.update(row["name"] for row in rows)
        pages.append(
            {
                "url": url,
                "method": "GET",
                "status": 200,
                "raw_json": raw.decode(),
                "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
            }
        )
        recorder.json(
            "scheduler/page-" + str(index) + "-receipt.json",
            {k: v for k, v in pages[-1].items() if k != "raw_json"},
        )
        if not token:
            inventory = {
                "format": scheduler.FORMAT,
                "parent": scheduler.PARENT,
                "pages": pages,
            }
            scheduler.validate(inventory)
            return inventory
    raise p.ReleaseError("FL03_SCHEDULER_INCOMPLETE")


class Metadata(e.Metadata):
    def __init__(self, *args):
        super().__init__(*args)
        self.scheduler_next = scheduler.URL
        self.scheduler_seen = set()
        self.scheduler_started = None

    def scheduler_get(self, url):
        p.require(
            url == self.scheduler_next
            and url not in self.scheduler_seen
            and len(self.scheduler_seen) < scheduler.MAX_PAGES,
            "FL03_SCHEDULER_INCOMPLETE",
        )
        self.scheduler_seen.add(url)
        self.scheduler_next = None
        if self.scheduler_started is None:
            self.scheduler_started = monotonic()
        budget = SchedulerWindow(self.window, self.scheduler_started)
        with e.session() as client:
            with client.get(
                url,
                headers={
                    "Authorization": "Bearer "
                    + self.auth.command("auth", "print-access-token"),
                    "Accept": "application/json",
                    "Accept-Encoding": "identity",
                },
                stream=True,
                allow_redirects=False,
                timeout=budget.remaining(20),
            ) as response:
                status = response.status_code
                raw = (
                    e.bounded(response, scheduler.PAGE_BYTES, budget)
                    if status == 200
                    else b""
                )
        if status == 200:
            _, token = scheduler.page(raw)
            self.scheduler_next = scheduler.next_url(token) if token else None
        return status, raw


class SchedulerWindow:
    def __init__(self, global_window, started):
        self.window, self.started = global_window, started

    def remaining(self, maximum=30):
        left = scheduler.SECONDS - (monotonic() - self.started)
        p.require(left > 0, "FL03_SCHEDULER_INCOMPLETE")
        return min(maximum, left, self.window.remaining(maximum))


def collect(directory, env, verify_run, verify_attempt, build_run, build_attempt):
    recorder, window = e.Recorder(directory), e.Window()
    try:
        auth = Auth(env)
        proof = p.verify_current_main(
            p.release.GitHubAPI(env.get("GH_TOKEN")), verify_run, verify_attempt
        )
        p.require(
            proof.evidence()["source_sha"] == env["GITHUB_SHA"], "WIF_SOURCE_STALE"
        )
        recorder.json("main-admission-evidence.json", proof.evidence())
        build = p._build_evidence(proof, build_run, build_attempt)
        recorder.json("image-build-evidence.json", build)
        image_ref = p.REGISTRY + "@" + build["app_digest"]
        observations = [
            e.resolve(
                image_ref,
                proof.evidence()["source_sha"],
                recorder,
                "oci/candidate/" + str(n),
                auth,
                window,
            )
            for n in (1, 2)
        ]
        # Existing build validator verifies both APP/TOOLS source and build jobs;
        # additionally retain both immutable TOOLS raw chains for this baseline.
        tools_ref = build.get("tools_digest")
        p.require(p.digest(tools_ref), "WIF_TOOLS_IMAGE_MISSING")
        for n in (1, 2):
            tools_image = p.REGISTRY + "-review-tools@" + tools_ref
            with e.OCI(
                tools_image, recorder, "oci/tools/" + str(n), window
            ) as transport:
                transport.base = (
                    "https://"
                    + p.REGISTRY.split("/")[0]
                    + "/v2/"
                    + p.REGISTRY.split("/", 1)[1]
                    + "-review-tools"
                )
                resolution = e.verify_image(
                    auth,
                    tools_image,
                    proof.evidence()["source_sha"],
                    session=transport,
                    include_resolution=True,
                )
                p.require(len(transport.raw) == 3, "WIF_TOOLS_CHAIN_INCOMPLETE")
                recorder.json("oci/tools/" + str(n) + "/resolution.json", resolution)
        metadata = Metadata(auth, window, proof)
        snapshot = e.cloud_snapshot(
            metadata, proof, recorder, window, scheduler_pager=schedules
        )
        predecessor = e.resolve(
            p.CURRENT_TEMPLATE_IMAGE,
            p.CURRENT_SOURCE,
            recorder,
            "oci/predecessor",
            auth,
            window,
        )
        snapshot["predecessor_image"] = {
            k: predecessor[k] for k in ("index_json", "platform_json", "config_json")
        }
        binding = e.reader_transport.serving_binding(
            snapshot
        )  # pure config validation; no local transport
        with reader.acquire(auth, window, env) as lease:
            reader.identity_only(lease.connection, window)
            content, _, provenance = e._read_database(
                lease.connection, snapshot, recorder, window
            )
        provenance["connection_closed"] = lease.proof["connection_closed"]
        provenance["transport"] = dict(lease.proof, **binding)
        finished = p.utcnow()
        recorder.json(
            "database/receipt.json",
            {
                "content": content,
                "content_sha256": p.fingerprint(content),
                "provenance": provenance,
            },
        )
        snapshot["database"] = content
        image = {
            "source_sha": proof.evidence()["source_sha"],
            "registry": p.REGISTRY,
            "build_run_id": build_run,
            "build_run_attempt": build_attempt,
            "observations": observations,
        }
        p.revalidate_main(proof)
        plan = p.prepare(snapshot, p.fingerprint(snapshot), proof, image)
        window.remaining()
        p.require(
            0 <= (p.utcnow() - finished).total_seconds() <= 60, "WIF_DB_RECEIPT_EXPIRED"
        )
        recorder.json("image-binding.json", image)
        recorder.json("baseline.json", snapshot)
        recorder.json("review-plan.json", plan)
        recorder.json(
            "manifest.json",
            {
                "source_sha": proof.evidence()["source_sha"],
                "evidence": recorder.records.copy(),
                "review_plan_sha256": p.fingerprint(plan),
                "state": "BASELINE_CAPTURED_REVIEW_REQUIRED",
                "authority": "NO_LIVE_FOLLOW_ON",
            },
        )
        return plan
    except Exception:
        recorder.json(
            "STOP.json",
            {
                "state": "INCONCLUSIVE",
                "reason": "WIF_BASELINE_STOP_NO_RETRY",
                "partial_baseline_accepted": False,
            },
        )
        raise p.ReleaseError("WIF_BASELINE_STOP_NO_RETRY") from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--operation", choices=["permission-preflight", "collect"], required=True
    )
    parser.add_argument("--output", required=True)
    parser.add_argument("--verify-run", type=int)
    parser.add_argument("--verify-attempt", type=int)
    parser.add_argument("--build-run", type=int)
    parser.add_argument("--build-attempt", type=int)
    args = parser.parse_args(argv)
    recorder = None
    diagnostic = None
    try:
        if args.operation == "permission-preflight":
            p.require(
                all(
                    v is None
                    for v in (
                        args.verify_run,
                        args.verify_attempt,
                        args.build_run,
                        args.build_attempt,
                    )
                ),
                "WIF_PREFLIGHT_ARGUMENTS",
            )
            recorder, window = e.Recorder(args.output), e.Window()
            with phases.scope() as diagnostic:
                with phases.observe(phases.BINDING):
                    auth = Auth(os.environ)
                reader.permission_preflight(auth, recorder, window, os.environ)
        else:
            p.require(
                all(
                    type(v) is int and v > 0
                    for v in (
                        args.verify_run,
                        args.verify_attempt,
                        args.build_run,
                        args.build_attempt,
                    )
                ),
                "WIF_COLLECTION_ARGUMENTS",
            )
            collect(
                args.output,
                os.environ,
                args.verify_run,
                args.verify_attempt,
                args.build_run,
                args.build_attempt,
            )
        print("READONLY_EVIDENCE_READY_FOR_REVIEW")
        return 0
    except Exception:
        if recorder is not None:
            try:
                recorder.json(
                    "entry-stop.json",
                    {
                        "state": "INCONCLUSIVE",
                        "reason": "WIF_PREFLIGHT_STOP_NO_RETRY",
                        "phase": phases.label(diagnostic),
                        "diagnosis": phases.secret_diagnosis(diagnostic),
                        "image_publication_permitted": False,
                    },
                )
            except Exception:
                phases.unexpected(diagnostic)
        print("INCONCLUSIVE_STOP_NO_RETRY", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
