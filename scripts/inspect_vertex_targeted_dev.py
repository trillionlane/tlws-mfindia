"""Closed read-only Vertex setup inspection. No setup or model operation."""

import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import time
from urllib.parse import quote

PROJECT = "trillionlane-dev"
JOB = "projects/trillionlane-dev/locations/asia-south1/jobs/tlws-mf-amc-reader-targeted-dev-b"
SA = "tlws-mf-amc-reader-bench-dev@trillionlane-dev.iam.gserviceaccount.com"
BUCKET = "tlws_mf_data_source"
REPO = "trillionlane-dev/tlws-mf-data-dev/mfdataindia"
REGISTRY = "https://asia-south1-docker.pkg.dev/v2/" + REPO
SHA = r"[0-9a-f]{64}"

INPUT_NAMES = (
    "CALL_PLAN.private.json",
    "q-7c5b0e8c238acc43fdb89173060ac383c8d65b123b805ad4783b17791acd0509.private.json",
    "q-d3115f33d6df93097798128b3d617bc1e343666b8d3bbc48b0357d3409625104.private.json",
    "q-be8d15dfd1f70c3ebd3e8ff5f32c67526ac5b2b59b707db0c33d059fa710233c.private.json",
    "q-af15e1de002277814466bd5a249af65ddaca665fc787e13adff65b0829720295.private.json",
    "q-022044f91ed9657457852c3afa854d2de51fd1df77ac0c3b810672fc5b929965.private.json",
    "q-169c8b41b5fabc848382efa103d67086b0ae89f9d17e1c89ce5789cd05fd273c.private.json",
    "q-eeb0bf58cb1e2a1c184dc99dc5cbd0943eeb8ce35ddb5b109ae6e0edae6aecf6.private.json",
    "q-6837a032319451dedf35fde6a5e9778d332bc1c4469819f2921542ced4557b63.private.json",
    "q-3f04d92e225a36604d64f915bea8294fd03a2253656182156239acc320fa4073.private.json",
    "q-97f86c51f072208e6a25577837c8583de1b178c174068ef3c20f332181393c4c.private.json",
)


class Stop(ValueError):
    pass


def require(ok, reason):
    if not ok:
        raise Stop(reason)


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "INVALID_JSON")
        result[key] = value
    return result


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def contract(raw, expected, phase):
    require(hashlib.sha256(raw).hexdigest() == expected, "MANIFEST_HASH")
    m = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(m, dict) and m.get("phase") == phase, "MANIFEST_PHASE")
    require(
        set(m)
        == {
            "phase",
            "project",
            "job",
            "service_account",
            "operation",
            "source_commit",
            "image",
            "objects",
            "binding_object",
            "job_template_sha256",
            "job_uid",
            "job_etag",
            "observer_provider",
            "observer_source_commit",
        },
        "MANIFEST_SHAPE",
    )
    require(m["project"] == PROJECT and m["job"] == JOB and m["service_account"] == SA, "TARGET")
    require(
        re.fullmatch(r"op-amcreader-targeted-20261216b", m["operation"])
        and re.fullmatch(r"[0-9a-f]{40}", m["source_commit"]),
        "TARGET",
    )
    require(
        re.fullmatch(
            r"projects/[0-9]+/locations/global/workloadIdentityPools/[A-Za-z0-9_-]+/providers/[A-Za-z0-9_-]+",
            m["observer_provider"],
        )
        and re.fullmatch(r"[0-9a-f]{40}", m["observer_source_commit"]),
        "WIF_PIN",
    )
    prefix = "amc-reader-vertex/targeted-v1/" + m["operation"] + "/"
    require(isinstance(m["objects"], list) and len(m["objects"]) == 11, "OBJECT_BOUND")
    names = set()
    for row in m["objects"]:
        require(set(row) == {"name", "generation", "size", "crc32c", "sha256"}, "OBJECT_SHAPE")
        require(
            row["name"].startswith(prefix + "inputs/")
            and ".." not in row["name"]
            and row["name"] not in names,
            "OBJECT_TARGET",
        )
        names.add(row["name"])
        require(
            isinstance(row["sha256"], str) and re.fullmatch(SHA, row["sha256"]), "SOURCE_SHA_PIN"
        )
        require(
            row["generation"] is None or re.fullmatch(r"[1-9][0-9]*", row["generation"]),
            "GENERATION",
        )
        require(
            row["size"] is None or (type(row["size"]) is int and 0 < row["size"] <= 33554432),
            "OBJECT_BOUND",
        )
        require(
            row["crc32c"] is None or re.fullmatch(r"[A-Za-z0-9+/]{6}==", row["crc32c"]), "CHECKSUM"
        )
    require(names == {prefix + "inputs/" + name for name in INPUT_NAMES}, "INPUT_ROSTER")
    binding = m["binding_object"]
    require(
        isinstance(binding, dict)
        and set(binding) == {"name", "generation", "size", "crc32c", "sha256"},
        "BINDING_SHAPE",
    )
    require(
        binding["name"] == prefix + "binding/runtime.json"
        and (
            (phase == "pre" and binding["sha256"] is None)
            or (isinstance(binding["sha256"], str) and re.fullmatch(SHA, binding["sha256"]))
        ),
        "BINDING_TARGET",
    )
    require(
        binding["generation"] is None or re.fullmatch(r"[1-9][0-9]*", binding["generation"]),
        "GENERATION",
    )
    require(
        binding["size"] is None or (type(binding["size"]) is int and 0 < binding["size"] <= 32768),
        "OBJECT_BOUND",
    )
    require(
        binding["crc32c"] is None or re.fullmatch(r"[A-Za-z0-9+/]{6}==", binding["crc32c"]),
        "CHECKSUM",
    )
    if phase == "post":
        require(
            all(binding[k] is not None for k in ("generation", "size", "crc32c", "sha256")),
            "SETUP_INCOMPLETE",
        )
    image = m["image"]
    require(
        image is None
        or (
            set(image) == {"index", "platform", "config"}
            and all(re.fullmatch(SHA, v) for v in image.values())
        ),
        "IMAGE",
    )
    require(
        m["job_template_sha256"] is None or re.fullmatch(SHA, m["job_template_sha256"]), "JOB_PIN"
    )
    if phase == "post":
        require(
            image is not None
            and isinstance(m["job_uid"], str)
            and m["job_uid"]
            and isinstance(m["job_etag"], str)
            and m["job_etag"]
            and m["job_template_sha256"]
            and len(m["objects"]) > 0
            and all(
                all(r[k] is not None for k in ("generation", "size", "crc32c"))
                for r in m["objects"]
            ),
            "SETUP_INCOMPLETE",
        )
    return m, prefix


class Inspector:
    def __init__(self, m, prefix, phase, session, token, clock=time.monotonic):
        self.m, self.phase, self.session, self.token, self.clock = m, phase, session, token, clock
        self.started = clock()
        self.total = 0
        self.receipts = []
        self.job_url = "https://run.googleapis.com/v2/" + JOB
        self.sa_url = "https://iam.googleapis.com/v1/projects/-/serviceAccounts/" + SA
        self.ledger_url = (
            "https://storage.googleapis.com/storage/v1/b/"
            + BUCKET
            + "/o?prefix="
            + quote(prefix + "ledger/", safe="")
            + "&maxResults=100"
        )
        self.allowed = {
            self.job_url,
            self.job_url + "/executions?pageSize=100",
            self.sa_url,
            self.ledger_url,
        }
        self.object_urls = []
        self.metadata_rows = [*m["objects"], m["binding_object"]]
        for row in self.metadata_rows:
            url = (
                "https://storage.googleapis.com/storage/v1/b/"
                + BUCKET
                + "/o/"
                + quote(row["name"], safe="")
            )
            if row["generation"] is not None:
                url += "?generation=" + row["generation"]
            self.object_urls.append(url)
            self.allowed.add(url)
        if m["image"]:
            self.allowed.update(
                REGISTRY + "/manifests/sha256:" + m["image"][k] for k in ("index", "platform")
            )
            self.allowed.add(REGISTRY + "/blobs/sha256:" + m["image"]["config"])

    def get(self, url):
        require(url in self.allowed, "URL_FORBIDDEN")
        remaining = 120 - (self.clock() - self.started)
        require(remaining > 0, "TIME_BOUND")
        with self.session.get(
            url,
            headers={
                "Authorization": "Bearer " + self.token,
                "Accept": "application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, application/json",
            },
            timeout=(5, min(30, remaining)),
            allow_redirects=False,
            stream=True,
        ) as response:
            if response.status_code == 403:
                raise Stop("ACCESS_UNKNOWN")
            if response.status_code == 404:
                self.receipts.append({"kind": "absent", "sha256": None})
                return None
            require(response.status_code == 200, "HTTP_STOP")
            data = bytearray()
            for block in response.iter_content(16384):
                require(self.clock() - self.started < 120, "TIME_BOUND")
                data.extend(block)
                self.total += len(block)
                require(len(data) <= 1048576 and self.total <= 9437184, "BYTE_BOUND")
            b = bytes(data)
            obj = json.loads(b, object_pairs_hook=unique)
            require(isinstance(obj, dict) and not obj.get("nextPageToken"), "INCOMPLETE")
            self.receipts.append(
                {"kind": "metadata", "bytes": len(b), "sha256": hashlib.sha256(b).hexdigest()}
            )
            return obj, b

    def run(self):
        job = self.get(self.job_url)
        if self.phase == "pre":
            require(job is None, "RECONCILE_EXISTING")
        else:
            require(job is not None, "SETUP_INCOMPLETE")
            j = job[0]
            require(
                j.get("name") == JOB
                and j.get("uid") == self.m["job_uid"]
                and j.get("etag") == self.m["job_etag"]
                and not j.get("reconciling"),
                "JOB_DRIFT",
            )
            require(
                isinstance(j.get("terminalCondition"), dict)
                and j["terminalCondition"].get("type") == "Ready"
                and j["terminalCondition"].get("state") == "CONDITION_SUCCEEDED",
                "JOB_NOT_READY",
            )
            template = j.get("template", {})
            require(
                hashlib.sha256(canonical(template)).hexdigest() == self.m["job_template_sha256"],
                "JOB_DRIFT",
            )
            t = template.get("template", {})
            containers = t.get("containers", [])
            require(
                template.get("taskCount") == 1
                and template.get("parallelism") == 1
                and t.get("maxRetries") == 0
                and t.get("timeout") == "1500s"
                and t.get("serviceAccount") == SA
                and len(containers) == 1,
                "JOB_DRIFT",
            )
            c = containers[0]
            require(
                set(template) == {"taskCount", "parallelism", "template"}
                and set(t)
                == {"serviceAccount", "maxRetries", "timeout", "containers", "executionEnvironment"}
                and t["executionEnvironment"] == "EXECUTION_ENVIRONMENT_GEN2"
                and set(c) == {"image", "command", "args", "env", "resources"}
                and c["resources"] == {"limits": {"cpu": "1", "memory": "1Gi"}},
                "JOB_DRIFT",
            )
            require("volumes" not in t and "volumeMounts" not in c, "BINDING_MOUNT")
            env = {x.get("name"): x.get("value") for x in c.get("env", [])}
            require(
                len(env) == len(c.get("env", []))
                and not any(x.startswith("CLOUD_RUN_") for x in env),
                "JOB_DRIFT",
            )
            require(
                env.get("DEPLOYMENT_GIT_SHA") == self.m["source_commit"]
                and env.get("MFDATA_VERTEX_IMAGE") == c.get("image"),
                "JOB_DRIFT",
            )
            require(
                c.get("image")
                == "asia-south1-docker.pkg.dev/" + REPO + "@sha256:" + self.m["image"]["index"]
                and c.get("command")
                == ["python", "-m", "mfdataindia.enrichment.factsheet_targeted_worker"]
                and c.get("args") == ["--help"],
                "JOB_ARMED",
            )
        if job is not None:
            executions = self.get(self.job_url + "/executions?pageSize=100")
            require(
                executions is not None and not executions[0].get("executions", []),
                "RECONCILE_EXISTING",
            )
        account = self.get(self.sa_url)
        require(account is not None, "MISSING_IDENTITY_SETUP")
        require(
            account is not None
            and account[0].get("email") == SA
            and account[0].get("disabled") is not True,
            "SA_UNKNOWN",
        )
        ledger = self.get(self.ledger_url)
        require(ledger is not None and not ledger[0].get("items", []), "RECONCILE_EXISTING")
        for row, url in zip(self.metadata_rows, self.object_urls, strict=True):
            obj = self.get(url)
            if self.phase == "pre":
                require(obj is None, "RECONCILE_EXISTING")
            else:
                require(obj is not None, "SETUP_INCOMPLETE")
                o = obj[0]
                require(
                    o.get("bucket") == BUCKET
                    and o.get("name") == row["name"]
                    and o.get("generation") == row["generation"]
                    and o.get("size") == str(row["size"])
                    and o.get("crc32c") == row["crc32c"],
                    "OBJECT_DRIFT",
                )
        image = self.m["image"]
        if image:
            index = self.get(REGISTRY + "/manifests/sha256:" + image["index"])
            if self.phase == "pre":
                require(index is None, "RECONCILE_EXISTING")
            else:
                require(index is not None, "SETUP_INCOMPLETE")
                require(hashlib.sha256(index[1]).hexdigest() == image["index"], "IMAGE_DRIFT")
                descriptors = [
                    x
                    for x in index[0].get("manifests", [])
                    if x.get("platform", {}).get("os") == "linux"
                    and x.get("platform", {}).get("architecture") == "amd64"
                ]
                require(
                    len(descriptors) == 1
                    and descriptors[0].get("digest") == "sha256:" + image["platform"],
                    "IMAGE_DRIFT",
                )
                platform = self.get(REGISTRY + "/manifests/sha256:" + image["platform"])
                require(
                    platform is not None
                    and hashlib.sha256(platform[1]).hexdigest() == image["platform"]
                    and len(platform[1]) == descriptors[0].get("size"),
                    "IMAGE_DRIFT",
                )
                config = platform[0].get("config", {})
                require(config.get("digest") == "sha256:" + image["config"], "IMAGE_DRIFT")
                value = self.get(REGISTRY + "/blobs/sha256:" + image["config"])
                require(
                    value is not None
                    and hashlib.sha256(value[1]).hexdigest() == image["config"]
                    and len(value[1]) == config.get("size"),
                    "IMAGE_DRIFT",
                )
                require(
                    value[0]
                    .get("config", {})
                    .get("Labels", {})
                    .get("org.opencontainers.image.revision")
                    == self.m["source_commit"],
                    "IMAGE_SOURCE",
                )
                originals = {"index": index[1], "platform": platform[1], "config": value[1]}
                validated_oci_chain(originals, self.m)
                self._oci_originals = originals
        return {
            "state": "EXPECTED_SETUP_ABSENCE" if self.phase == "pre" else "UNARMED_METADATA_MATCH",
            "effective_model_IAM": "UNKNOWN",
            "installed_wrapper_hash": "NOT_OBSERVED_METADATA_ONLY",
            "input_sha256_basis": "SOURCE_BOUND_APPROVED_MANIFEST_NOT_CONTENT_READ",
            "execution_allowed": False,
            "observations": self.receipts,
        }

    def retain_oci_chain(self, output):
        """Publish one private immutable proof, never a partial final file."""
        require(self.phase == "post" and hasattr(self, "_oci_originals"), "OCI_CHAIN_INVALID")
        chain = validated_oci_chain(self._oci_originals, self.m)
        raw = canonical(chain)
        pending, final = (
            output / "OCI_CHAIN.private.json.pending",
            output / "OCI_CHAIN.private.json",
        )
        try:
            info = output.lstat()
            require(
                stat.S_ISDIR(info.st_mode)
                and not output.is_symlink()
                and info.st_uid == os.getuid()
                and not info.st_mode & 0o077,
                "OCI_CHAIN_OUTPUT_STOP",
            )
            fd = os.open(pending, os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            try:
                stream = os.fdopen(fd, "w+b")
            except Exception:
                os.close(fd)
                raise
            with stream:
                require(stream.write(raw) == len(raw), "OCI_CHAIN_OUTPUT_STOP")
                stream.flush()
                os.fsync(stream.fileno())
                stream.seek(0)
                require(stream.read(len(raw) + 1) == raw, "OCI_CHAIN_OUTPUT_STOP")
                written = os.fstat(stream.fileno())
                require(
                    stat.S_ISREG(written.st_mode)
                    and written.st_size == len(raw)
                    and written.st_uid == os.getuid()
                    and written.st_mode & 0o777 == 0o600,
                    "OCI_CHAIN_OUTPUT_STOP",
                )
                os.link(pending, final, follow_symlinks=False)
                published = final.lstat()
                require(
                    stat.S_ISREG(published.st_mode)
                    and published.st_ino == written.st_ino
                    and published.st_dev == written.st_dev,
                    "OCI_CHAIN_OUTPUT_STOP",
                )
                directory = os.open(output, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    os.fsync(directory)
                    pending.unlink()  # Successful local temporary-file cleanup only.
                    os.fsync(directory)
                finally:
                    os.close(directory)
        except Exception:
            # Keep all failed/pending evidence. No overwrite, recovery or retry.
            raise Stop("OCI_CHAIN_OUTPUT_STOP") from None
        return {
            "filename": "OCI_CHAIN.private.json",
            "sha256": hashlib.sha256(raw).hexdigest(),
            "bytes": len(raw),
        }


def validated_oci_chain(originals, manifest):
    """Only already-read immutable OCI bytes; never reserialize the documents."""
    require(
        type(originals) is dict and set(originals) == {"index", "platform", "config"},
        "OCI_CHAIN_INVALID",
    )
    require(
        all(type(raw) is bytes and 0 < len(raw) <= 16384 for raw in originals.values()),
        "OCI_CHAIN_BOUND",
    )
    image = manifest["image"]
    require(
        all(hashlib.sha256(originals[key]).hexdigest() == image[key] for key in originals),
        "IMAGE_DRIFT",
    )
    docs = {key: json.loads(raw, object_pairs_hook=unique) for key, raw in originals.items()}
    require(all(type(doc) is dict for doc in docs.values()), "OCI_CHAIN_INVALID")
    index, platform, config = (docs[key] for key in ("index", "platform", "config"))
    require(
        index.get("mediaType") == "application/vnd.oci.image.index.v1+json"
        and platform.get("mediaType") == "application/vnd.oci.image.manifest.v1+json",
        "OCI_CHAIN_INVALID",
    )
    children = [
        row
        for row in index.get("manifests", [])
        if type(row) is dict
        and row.get("platform", {}).get("os") == "linux"
        and row.get("platform", {}).get("architecture") == "amd64"
    ]
    require(len(children) == 1, "OCI_CHAIN_INVALID")
    child = children[0]
    require(
        child.get("mediaType") == "application/vnd.oci.image.manifest.v1+json"
        and child.get("digest") == "sha256:" + image["platform"]
        and type(child.get("size")) is int
        and child["size"] == len(originals["platform"]),
        "OCI_CHAIN_INVALID",
    )
    descriptor = platform.get("config", {})
    require(
        type(descriptor) is dict
        and descriptor.get("mediaType") == "application/vnd.oci.image.config.v1+json"
        and descriptor.get("digest") == "sha256:" + image["config"]
        and type(descriptor.get("size")) is int
        and descriptor["size"] == len(originals["config"]),
        "OCI_CHAIN_INVALID",
    )
    require(
        config.get("os") == "linux"
        and config.get("architecture") == "amd64"
        and config.get("config", {}).get("Labels", {}).get("org.opencontainers.image.revision")
        == manifest["source_commit"],
        "IMAGE_SOURCE",
    )
    chain = {key: base64.b64encode(raw).decode("ascii") for key, raw in originals.items()}
    require(len(canonical(chain)) <= 24576, "OCI_CHAIN_BOUND")
    return chain


def preauth(m, env, manifest_sha256):
    require(
        isinstance(env.get("APPROVED_INSPECTION_HASH"), str)
        and re.fullmatch(SHA, env["APPROVED_INSPECTION_HASH"])
        and manifest_sha256 == env["APPROVED_INSPECTION_HASH"],
        "APPROVAL_UNBOUND",
    )
    require(
        env.get("GITHUB_REPOSITORY") == "trillionlane/tlws-mfindia"
        and env.get("GITHUB_REPOSITORY_ID") == "1403671867"
        and env.get("GITHUB_REF") == "refs/heads/main"
        and env.get("GITHUB_RUN_ATTEMPT") == "1",
        "WIF_PIN",
    )
    require(
        env.get("EXPECTED_WIF_PROVIDER") == m["observer_provider"]
        and env.get("GITHUB_SHA") == m["observer_source_commit"],
        "WIF_PIN",
    )
    require(
        env.get("EXPECTED_PROJECT") == PROJECT
        and env.get("EXPECTED_WIF_ACCOUNT")
        == "tlws-mf-data-deploy-dev@trillionlane-dev.iam.gserviceaccount.com",
        "WIF_PIN",
    )


def main(argv=None):
    parser = argparse.ArgumentParser()
    parser.add_argument("--phase", choices=["pre", "post"], required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--manifest-sha256", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--validate-only", action="store_true")
    args = parser.parse_args(argv)
    if args.validate_only:
        try:
            data = args.manifest.read_bytes()
            require(len(data) <= 65536, "MANIFEST_BOUND")
            m, _ = contract(data, args.manifest_sha256, args.phase)
            preauth(m, os.environ, args.manifest_sha256)
            return 0
        except BaseException:
            return 1
    args.output.mkdir(mode=0o700, parents=False, exist_ok=False)
    result = {"state": "UNCLASSIFIED_STOP", "execution_allowed": False}
    try:
        raw = args.manifest.read_bytes()
        require(len(raw) <= 65536, "MANIFEST_BOUND")
        m, prefix = contract(raw, args.manifest_sha256, args.phase)
        preauth(m, os.environ, args.manifest_sha256)
        from fl03_wif_baseline import Auth
        import requests

        auth = Auth(os.environ)
        token = auth.command("auth", "print-access-token")
        session = requests.Session()
        session.trust_env = False
        session.mount("https://", requests.adapters.HTTPAdapter(max_retries=0))
        try:
            reader = Inspector(m, prefix, args.phase, session, token)
            result = reader.run()
            auth.revalidate()
            if args.phase == "post":
                result["oci_chain"] = reader.retain_oci_chain(args.output)
        finally:
            session.close()
    except BaseException as error:
        allowed = {
            "ACCESS_UNKNOWN",
            "INCOMPLETE",
            "HTTP_STOP",
            "TIME_BOUND",
            "BYTE_BOUND",
            "MANIFEST_HASH",
            "MANIFEST_SHAPE",
            "MANIFEST_PHASE",
            "TARGET",
            "OBJECT_BOUND",
            "OBJECT_SHAPE",
            "OBJECT_TARGET",
            "GENERATION",
            "CHECKSUM",
            "IMAGE",
            "JOB_PIN",
            "SETUP_INCOMPLETE",
            "RECONCILE_EXISTING",
            "JOB_DRIFT",
            "JOB_NOT_READY",
            "JOB_ARMED",
            "SA_UNKNOWN",
            "MISSING_IDENTITY_SETUP",
            "OBJECT_DRIFT",
            "IMAGE_DRIFT",
            "IMAGE_SOURCE",
            "URL_FORBIDDEN",
            "MANIFEST_BOUND",
            "INVALID_JSON",
            "SOURCE_SHA_PIN",
            "INPUT_ROSTER",
            "BINDING_SHAPE",
            "BINDING_TARGET",
            "BINDING_MOUNT",
            "WIF_PIN",
            "APPROVAL_UNBOUND",
            "OCI_CHAIN_INVALID",
            "OCI_CHAIN_BOUND",
            "OCI_CHAIN_OUTPUT_STOP",
        }
        result = {
            "state": str(error)
            if isinstance(error, Stop) and str(error) in allowed
            else "UNCLASSIFIED_STOP",
            "execution_allowed": False,
        }
    with (args.output / "RECEIPT.json").open("x") as stream:
        json.dump(result, stream, sort_keys=True)
    return 0 if result["state"] in {"EXPECTED_SETUP_ABSENCE", "UNARMED_METADATA_MATCH"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
