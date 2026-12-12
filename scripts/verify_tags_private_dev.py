"""Protected in-cloud WIF entrypoint. Never use as a local credential fallback."""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

import requests

from mfdataindia.review.image_provenance import verify_image
import private_tag_readback as p

REPO = "trillionlane/tlws-mfindia"
REPO_ID = "1403671867"
WORKFLOW = REPO + "/.github/workflows/verify-tags-private-dev.yml@refs/heads/main"
REGISTRY = "https://asia-south1-docker.pkg.dev/v2/trillionlane-dev/tlws-mf-data-dev/mfdataindia"


def workflow_contract(env):
    p.need(
        env.get("GITHUB_ACTIONS") == "true"
        and env.get("GITHUB_EVENT_NAME") == "workflow_dispatch"
        and env.get("GITHUB_REPOSITORY") == REPO
        and env.get("GITHUB_REPOSITORY_ID") == REPO_ID
        and env.get("GITHUB_REF") == "refs/heads/main"
        and env.get("GITHUB_WORKFLOW_REF") == WORKFLOW
        and env.get("GITHUB_RUN_ATTEMPT") == "1"
        and re.fullmatch("[0-9a-f]{40}", env.get("GITHUB_SHA", "")),
        "WORKFLOW_IDENTITY",
    )
    p.need(
        env.get("EXPECTED_WIF_ACCOUNT") == p.DEPLOYER
        and env.get("EXPECTED_PROJECT") == "trillionlane-dev"
        and env.get("BOUND_PROJECT") == "trillionlane-dev",
        "WIF_IDENTITY",
    )
    p.need(
        re.fullmatch(
            r"projects/[0-9]+/locations/global/workloadIdentityPools/[A-Za-z0-9_-]+/providers/[A-Za-z0-9_-]+",
            env.get("EXPECTED_WIF_PROVIDER", ""),
        ),
        "WIF_PROVIDER",
    )
    p.need(
        re.fullmatch("[0-9a-f]{64}", env.get("EXPECTED_TAG_SNAPSHOT", "")),
        "SNAPSHOT_INVALID",
    )


def credential_contract(env, doc):
    workflow_contract(env)
    p.need(
        doc.get("type") == "external_account"
        and doc.get("audience")
        == "//iam.googleapis.com/" + env["EXPECTED_WIF_PROVIDER"]
        and doc.get("token_url") == "https://sts.googleapis.com/v1/token"
        and doc.get("subject_token_type") == "urn:ietf:params:oauth:token-type:jwt"
        and doc.get("service_account_impersonation_url")
        == "https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/"
        + p.DEPLOYER
        + ":generateAccessToken",
        "WIF_CREDENTIAL_BINDING",
    )
    source = doc.get("credential_source", {})
    p.fields(source, "url headers format")
    request_url = env.get("ACTIONS_ID_TOKEN_REQUEST_URL", "")
    p.need(
        request_url.startswith("https://")
        and source.get("url", "").startswith(request_url)
        and source.get("headers")
        == {"Authorization": "Bearer " + env.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN", "")}
        and env.get("ACTIONS_ID_TOKEN_REQUEST_TOKEN")
        and source.get("format")
        == {"type": "json", "subject_token_field_name": "value"},
        "WIF_CREDENTIAL_SOURCE",
    )


class Provider:
    def __init__(self, token, github_token, env, receipt, *, session=None):
        self.token, self.github_token, self.env, self.receipt = (
            token,
            github_token,
            env,
            receipt,
        )
        self.session = session or requests.Session()
        self.session.trust_env = False
        self.session.mount("https://", requests.adapters.HTTPAdapter(max_retries=0))
        self.started = time.monotonic()

    def http(self, method, url, body=None, *, github=False, registry=False):
        left = 900 - (time.monotonic() - self.started)
        p.need(left > 0, "HTTP_TOTAL_BOUND")
        auth = (
            (
                "Basic "
                + base64.b64encode(
                    ("oauth2accesstoken:" + self.token).encode()
                ).decode()
            )
            if registry
            else "Bearer " + (self.github_token if github else self.token)
        )
        headers = {
            "Authorization": auth,
            "Accept": "application/json",
            "Accept-Encoding": "identity",
        }
        if registry:
            headers["Accept"] = (
                "application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json, application/vnd.docker.distribution.manifest.list.v2+json"
            )
        if body is not None:
            headers["Content-Type"] = "application/json"
        self.session.cookies.clear()
        try:
            with self.session.request(
                method,
                url,
                data=body,
                headers=headers,
                allow_redirects=False,
                stream=True,
                timeout=(min(5, left), min(20, left)),
            ) as response:
                p.need(
                    response.status_code == 200
                    and response.headers.get("Content-Encoding", "identity")
                    == "identity",
                    "HTTP_FAILURE_NO_RETRY",
                )
                raw = bytearray()
                for chunk in response.iter_content(65536):
                    p.need(
                        time.monotonic() - self.started < 900
                        and len(raw) + len(chunk) <= 4 * 1024 * 1024,
                        "HTTP_BOUND",
                    )
                    raw.extend(chunk)
                result = bytes(raw)
                self.receipt.observed(
                    "HTTP_RESPONSE",
                    {
                        "method": method,
                        "url_sha256": p.sha(url),
                        "status": 200,
                        "bytes": len(result),
                        "sha256": hashlib.sha256(result).hexdigest(),
                    },
                )
                return result, response.headers.get("Content-Type", "").split(";", 1)[0]
        finally:
            self.session.cookies.clear()

    def check_main(self):
        raw, _ = self.http(
            "GET",
            "https://api.github.com/repos/" + REPO + "/git/ref/heads/main",
            github=True,
        )
        doc = json.loads(raw, object_pairs_hook=p.unique)
        p.need(
            doc.get("ref") == "refs/heads/main"
            and doc.get("object", {}).get("type") == "commit"
            and doc["object"]["sha"] == self.env["GITHUB_SHA"],
            "CURRENT_MAIN_DRIFT",
        )

    def request(self, method, url, body=None):
        exact = {
            p.RUN + p.JOB,
            p.RUN + p.SERVICE,
            p.RUN + p.SERVICE + ":getIamPolicy?options.requestedPolicyVersion=3",
            "https://iam.googleapis.com/v1/projects/-/serviceAccounts/"
            + p.quote(p.RUNTIME, safe=""),
        }
        reads = (
            url in exact
            or re.fullmatch(
                re.escape(p.RUN + p.SERVICE)
                + r"/revisions/tlws-mf-data-dev-[a-z0-9-]+",
                url,
            )
            or re.fullmatch(
                re.escape(p.RUN + p.PARENT) + r"/operations/[A-Za-z0-9_.-]+", url
            )
            or re.fullmatch(
                re.escape(p.RUN + p.JOB)
                + r"/executions(?:\?pageSize=100(?:&pageToken=[A-Za-z0-9_.~%+-]+)?|/[a-z0-9-]+(?:/tasks\?pageSize=2)?)",
                url,
            )
        )
        writes = (method, url) in {
            ("PATCH", p.RUN + p.JOB + "?allowMissing=false"),
            ("POST", p.RUN + p.JOB + ":run"),
        }
        p.need(
            (method == "GET" and reads and body is None)
            or (writes and type(body) is bytes),
            "TRANSPORT_SCOPE",
        )
        raw, _ = self.http(method, url, body)
        return json.loads(raw, object_pairs_hook=p.unique)

    def command(self, *args):
        # Interface consumed by the established OCI authority; no subprocess here.
        p.need(args == ("auth", "print-access-token"), "OCI_AUTH_SCOPE")
        return self.token

    def verify_serving_image(self, image):
        p.need(re.fullmatch(p.IMAGE, image), "OCI_IMAGE")
        wanted = image.rsplit("@", 1)[1]
        docs, raw_by_url = [], {}
        descriptor = None
        for index in range(3):
            kind = (
                "blobs"
                if descriptor and descriptor.get("kind") == "config"
                else "manifests"
            )
            url = REGISTRY + "/" + kind + "/" + wanted
            raw, media = self.http("GET", url, registry=True)
            p.need(
                len(raw) <= 1024 * 1024
                and "sha256:" + hashlib.sha256(raw).hexdigest() == wanted,
                "OCI_BYTES",
            )
            doc = json.loads(raw, object_pairs_hook=p.unique)
            p.need(type(doc) is dict, "OCI_DOCUMENT")
            if descriptor:
                p.need(
                    descriptor["size"] == len(raw)
                    and (
                        media == descriptor["mediaType"]
                        or (kind == "blobs" and media == "application/octet-stream")
                    ),
                    "OCI_DESCRIPTOR",
                )
            raw_by_url[url] = raw
            docs.append(doc)
            if kind == "blobs":
                p.need(
                    doc.get("os") == "linux" and doc.get("architecture") == "amd64",
                    "OCI_PLATFORM",
                )
                break
            allowed_media = (
                {
                    "application/vnd.oci.image.index.v1+json",
                    "application/vnd.docker.distribution.manifest.list.v2+json",
                }
                if "manifests" in doc
                else {
                    "application/vnd.oci.image.manifest.v1+json",
                    "application/vnd.docker.distribution.manifest.v2+json",
                }
            )
            p.need(
                doc.get("schemaVersion") == 2
                and media == doc.get("mediaType")
                and media in allowed_media,
                "OCI_MEDIA",
            )
            if "manifests" in doc:
                p.need(index == 0, "OCI_NESTED_INDEX")
                candidates = [
                    m
                    for m in doc["manifests"]
                    if m.get("platform", {}).get("os") == "linux"
                    and m.get("platform", {}).get("architecture") == "amd64"
                ]
                p.need(len(candidates) == 1, "OCI_PLATFORM")
                descriptor = dict(candidates[0], kind="manifest")
            else:
                descriptor = dict(doc["config"], kind="config")
                p.need(
                    descriptor.get("mediaType")
                    in {
                        "application/vnd.oci.image.config.v1+json",
                        "application/vnd.docker.container.image.v1+json",
                    },
                    "OCI_MEDIA",
                )
            wanted = descriptor["digest"]
            p.need(
                re.fullmatch("sha256:[0-9a-f]{64}", wanted)
                and type(descriptor.get("size")) is int
                and 0 < descriptor["size"] <= 1024 * 1024,
                "OCI_DESCRIPTOR",
            )
        p.need(kind == "blobs", "OCI_CHAIN_INCOMPLETE")
        source = (
            docs[-1]
            .get("config", {})
            .get("Labels", {})
            .get("org.opencontainers.image.revision", "")
        )
        p.need(re.fullmatch("[0-9a-f]{40}", source), "OCI_SOURCE")

        # Replay original authenticated bytes through the established resolver;
        # no caller context, network fallback, image layers or image execution.
        class Cached:
            def get(self, url, **kwargs):
                p.need(
                    url in raw_by_url and kwargs.get("allow_redirects") is False,
                    "OCI_RESOLVER_SCOPE",
                )
                response = requests.Response()
                response.status_code, response._content = 200, raw_by_url[url]
                return response

        verified = verify_image(
            self, image, source, session=Cached(), include_resolution=True
        )
        verified["documents_sha256"] = [
            hashlib.sha256(raw).hexdigest() for raw in raw_by_url.values()
        ]
        self.receipt.observed("SERVING_OCI", verified)
        return verified

    def verify_logs(self, name):
        p.need(
            re.fullmatch(re.escape(p.JOB) + r"/executions/[a-z0-9-]+", name),
            "LOG_TARGET",
        )
        execution = name.rsplit("/", 1)[1]
        query = {
            "resourceNames": ["projects/trillionlane-dev"],
            "filter": 'resource.type="cloud_run_job" AND resource.labels.project_id="trillionlane-dev" AND resource.labels.location="asia-south1" AND resource.labels.job_name="tlws-mf-data-private-smoke-dev" AND labels."run.googleapis.com/execution_name"="'
            + execution
            + '"',
            "orderBy": "timestamp desc",
            "pageSize": 100,
        }
        for index in range(7):
            raw, _ = self.http(
                "POST",
                "https://logging.googleapis.com/v2/entries:list",
                p.canonical(query),
            )
            doc = json.loads(raw, object_pairs_hook=p.unique)
            p.need(
                not doc.get("nextPageToken") and type(doc.get("entries", [])) is list,
                "LOG_INCOMPLETE",
            )
            entries = doc.get("entries", [])
            p.need(len(entries) <= 100, "LOG_BOUND")
            for entry in entries:
                labels = entry.get("resource", {}).get("labels", {})
                p.need(
                    entry.get("resource", {}).get("type") == "cloud_run_job"
                    and labels.get("project_id") == "trillionlane-dev"
                    and labels.get("location") == "asia-south1"
                    and labels.get("job_name") == "tlws-mf-data-private-smoke-dev"
                    and entry.get("labels", {}).get("run.googleapis.com/execution_name")
                    == execution,
                    "LOG_IDENTITY",
                )
            p.need(
                not any(
                    e.get("severity") in {"ERROR", "CRITICAL", "ALERT", "EMERGENCY"}
                    for e in entries
                ),
                "SMOKE_LOG_FAILURE",
            )
            if (
                sum(
                    e.get("textPayload")
                    == "private MFDataIndia smoke passed: endpoints=7"
                    for e in entries
                )
                == 1
            ):
                self.receipt.save(
                    "API_PROOF",
                    {
                        "execution": name,
                        "endpoints": 7,
                        "response_bodies_retained": False,
                    },
                )
                return
            p.need(index < 6, "SMOKE_MARKER_MISSING")
            time.sleep(5)

    def close(self):
        self.token = self.github_token = None
        self.session.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True)
    args = parser.parse_args(argv)
    receipt = p.Receipt(args.output)
    provider = None
    try:
        env = os.environ
        workflow_contract(env)
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            capture_output=True,
            timeout=10,
            text=True,
            check=True,
        )
        p.need(result.stdout.strip() == env["GITHUB_SHA"], "CHECKOUT_DRIFT")
        files = [
            env.get(k)
            for k in (
                "GOOGLE_APPLICATION_CREDENTIALS",
                "GOOGLE_GHA_CREDS_PATH",
                "CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE",
            )
        ]
        p.need(all(files) and len(set(files)) == 1, "WIF_FILE_BINDING")
        path = Path(files[0])
        p.need(
            path.is_absolute()
            and not path.is_symlink()
            and path.parent.resolve() == Path(env["GITHUB_WORKSPACE"]).resolve()
            and path.stat().st_size <= 16384,
            "WIF_FILE_SCOPE",
        )
        credential_contract(
            env, json.loads(path.read_bytes(), object_pairs_hook=p.unique)
        )
        # This command exists only in the ephemeral protected GitHub WIF job.
        # The local SDK remediation route is neither imported nor consulted.
        child = {
            k: env[k]
            for k in ("HOME", "PATH", "CLOUDSDK_AUTH_CREDENTIAL_FILE_OVERRIDE")
        }
        child.update(
            CLOUDSDK_CORE_PROJECT="trillionlane-dev", CLOUDSDK_CORE_DISABLE_PROMPTS="1"
        )
        token = subprocess.run(
            ["gcloud", "auth", "print-access-token", "--quiet"],
            env=child,
            capture_output=True,
            timeout=30,
        )
        p.need(
            token.returncode == 0
            and not token.stderr.strip()
            and len(token.stdout) <= 16384,
            "WIF_AUTH_UNAVAILABLE",
        )
        text = token.stdout.decode().strip()
        p.need(re.fullmatch(r"[A-Za-z0-9._~+/=-]{1,16384}", text), "WIF_TOKEN_SHAPE")
        provider = Provider(text, env["GH_TOKEN"], env, receipt)
        p.Controller(provider, receipt, env["EXPECTED_TAG_SNAPSHOT"]).run()
        print("private tag readback verified: endpoints=7")
        return 0
    except Exception:
        print("STOP_NO_RETRY_RECONCILE_READONLY", file=sys.stderr)
        return 1
    finally:
        if provider:
            provider.close()


if __name__ == "__main__":
    raise SystemExit(main())
