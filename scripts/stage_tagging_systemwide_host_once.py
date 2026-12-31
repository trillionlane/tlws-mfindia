"""Dormant one-use private host pack stage. No transfer, IAM or model interface."""

import sys

# This guard cannot undo interpreter startup hooks. The operator must independently
# pin the absolute interpreter and -I -S invocation in a trusted environment.
if __name__ == "__main__" and not (sys.flags.isolated and sys.flags.no_site):
    raise SystemExit("STOP_HOST_STAGE_ISOLATED_REQUIRED")
_STDLIB_PATH = tuple(path for path in sys.path if path.startswith(sys.base_prefix + "/lib/"))
if __name__ == "__main__":
    sys.path[:] = list(_STDLIB_PATH)

import argparse  # noqa: E402
from datetime import datetime, timedelta, timezone  # noqa: E402
import hashlib  # noqa: E402
import os  # noqa: E402
from pathlib import Path  # noqa: E402
import re  # noqa: E402
import stat  # noqa: E402
import time  # noqa: E402
from urllib.parse import quote  # noqa: E402

# No product import, host path inspection or activation at module import time.
requests = stage = worker = dev = a = r = None
ENROLLED_HOST_BOOTSTRAP = None
_CLI_READY = False
_REPO = Path(__file__).resolve().parents[1]


def _fixed_error(ok, reason):
    if not ok:
        raise ValueError(reason)


def _file_digest(path):
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(262144):
            digest.update(chunk)
    return digest.hexdigest()


def _private_code_path(path, directory):
    info = path.lstat()
    _fixed_error(
        path.is_absolute()
        and path.resolve() == path
        and not path.is_symlink()
        and (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode))
        and info.st_uid in {0, os.getuid()}
        and not info.st_mode & 0o022,
        "HOST_BOOTSTRAP_PATH",
    )


def _tree_digest(roots):
    digest, count, size = hashlib.sha256(), 0, 0
    for label, root in roots:
        _private_code_path(root, True)
        for path in sorted(root.rglob("*")):
            _fixed_error(not path.is_symlink(), "HOST_BOOTSTRAP_SYMLINK")
            if "__pycache__" in path.relative_to(root).parts:
                continue  # Bytecode resolution is disabled before product imports.
            _fixed_error(path.suffix != ".pyc", "HOST_BOOTSTRAP_BYTECODE")
            _private_code_path(path, path.is_dir())
            if path.is_file():
                count, size = count + 1, size + path.stat().st_size
                _fixed_error(count <= 6000 and size <= 134217728, "HOST_BOOTSTRAP_BOUND")
                digest.update(
                    (label + "/" + str(path.relative_to(root))).encode()
                    + b"\0"
                    + bytes.fromhex(_file_digest(path))
                )
    return digest.hexdigest()


def _verified_bootstrap(profile):
    # Only a later independently reviewed SOURCE enrollment may set this profile.
    # There is no CLI/environment/pack mechanism to supply its paths or hashes.
    _fixed_error(
        type(profile) is dict
        and set(profile)
        == {
            "interpreter",
            "interpreter_sha256",
            "source_root",
            "source_tree_sha256",
            "dependency_root",
            "dependency_tree_sha256",
        },
        "HOST_BOOTSTRAP_UNARMED",
    )
    for key in ("interpreter_sha256", "source_tree_sha256", "dependency_tree_sha256"):
        _fixed_error(
            type(profile[key]) is str and re.fullmatch(r"[0-9a-f]{64}", profile[key]),
            "HOST_BOOTSTRAP_DIGEST",
        )
    interpreter = Path(profile["interpreter"])
    _private_code_path(interpreter, False)
    _fixed_error(
        interpreter == Path(sys.executable).resolve()
        and _file_digest(interpreter) == profile["interpreter_sha256"],
        "HOST_BOOTSTRAP_INTERPRETER",
    )
    root, dependency = Path(profile["source_root"]), Path(profile["dependency_root"])
    _private_code_path(root, True)
    _fixed_error(
        root == _REPO
        and not dependency.is_relative_to(root)
        and dependency != Path(sys.base_prefix) / "lib",
        "HOST_BOOTSTRAP_ROOT",
    )
    roots = (("src", root / "src"), ("scripts", root / "scripts"))
    _fixed_error(_tree_digest(roots) == profile["source_tree_sha256"], "HOST_BOOTSTRAP_SOURCE")
    _fixed_error(
        _tree_digest((("dependencies", dependency),)) == profile["dependency_tree_sha256"],
        "HOST_BOOTSTRAP_DEPENDENCIES",
    )
    return root, dependency


def _activate_cli():
    global requests, stage, worker, dev, a, r, _CLI_READY
    _fixed_error(
        __name__ == "__main__" and sys.flags.isolated and sys.flags.no_site,
        "HOST_CLI_ENTRY_REQUIRED",
    )
    _fixed_error(
        not any(
            os.environ.get(k)
            for k in (
                "PYTHONPATH",
                "PYTHONHOME",
                "PYTHONSTARTUP",
                "PYTHONINSPECT",
                "LD_PRELOAD",
                "LD_LIBRARY_PATH",
                "DYLD_INSERT_LIBRARIES",
                "DYLD_LIBRARY_PATH",
            )
        ),
        "HOST_BOOTSTRAP_ENVIRONMENT",
    )
    root, dependency = _verified_bootstrap(ENROLLED_HOST_BOOTSTRAP)
    allowed = (root / "src", root / "scripts", dependency)
    for name, module in tuple(sys.modules.items()):
        if (
            name == "requests"
            or name.startswith("requests.")
            or name == "mfdataindia"
            or name.startswith("mfdataindia.")
            or name.startswith("stage_tagging_systemwide")
        ):
            origin = getattr(module, "__file__", None)
            _fixed_error(
                origin is not None
                and any(Path(origin).resolve().is_relative_to(p) for p in allowed),
                "HOST_BOOTSTRAP_PRELOADED",
            )
    sys.dont_write_bytecode, sys.pycache_prefix = True, "/dev/null"
    sys.path[:] = [str(root / "src"), *_STDLIB_PATH, str(root / "scripts"), str(dependency)]
    import requests
    import stage_tagging_systemwide_private_dev as stage
    from mfdataindia.enrichment import factsheet_tagging_batch_worker as worker
    from mfdataindia.enrichment import factsheet_vertex_dev as dev
    from mfdataindia.tagging import run_authority as a
    from mfdataindia.tagging import systemwide_runtime as r

    for module in (requests, stage, worker, dev, a, r):
        origin = Path(module.__file__).resolve()
        _fixed_error(any(origin.is_relative_to(p) for p in allowed), "HOST_BOOTSTRAP_PRODUCT_ROOT")
    _CLI_READY = True


ENROLLED_HOST_PROFILE = None
HOST = "tl-dev-tlapi-test-host"
ZONE = "projects/135678656281/zones/asia-south1-a"
IDENTITY = "tl-dev-tlapi-tester@trillionlane-dev.iam.gserviceaccount.com"
METADATA = "http://metadata.google.internal/computeMetadata/v1/instance/"
WALL = 300


def source_pins():
    return {
        name: r.sha(Path(module.__file__).read_bytes())
        for name, module in {
            "stage_protocol": stage,
            "authority_store": a,
            "runtime": r,
            "worker_crc": worker,
        }.items()
    } | {"host_cli": r.sha(Path(__file__).read_bytes())}


def private_directory(path):
    info = path.lstat()
    r.require(
        path.is_absolute()
        and path.resolve() == path
        and stat.S_ISDIR(info.st_mode)
        and info.st_uid == os.getuid()
        and stat.S_IMODE(info.st_mode) == 0o700,
        "HOST_PRIVATE_DIRECTORY",
    )


def preflight(pack, output, now, env):
    p = ENROLLED_HOST_PROFILE
    r.require(type(p) is dict, "HOST_STAGE_UNARMED")
    r.require(
        p["host"] == HOST
        and p["zone"] == ZONE
        and p["identity"] == IDENTITY
        and type(p["instance_id"]) is str
        and re.fullmatch(r"[1-9][0-9]{0,19}", p["instance_id"]),
        "HOST_RESOURCE_SCOPE",
    )
    r.require(
        not any(
            re.search(r"TOKEN|SECRET|PASSWORD|DSN|CREDENTIAL", k, re.I)
            or k.startswith("CLOUDSDK_")
            or k == "SSH_AUTH_SOCK"
            for k in env
        ),
        "HOST_CREDENTIAL_OVERRIDE",
    )
    r.require(p["source_pins"] == source_pins(), "HOST_SOURCE_PIN")
    start, end = r.utc(p["window_start"]), r.utc(p["window_end"])
    r.require(
        0 < (end - start).total_seconds() <= 1800
        and start <= now
        and now + timedelta(seconds=WALL) < end,
        "HOST_PRESAVE_WINDOW",
    )
    trust = p["host_trust"]
    r.require(
        type(trust) is dict
        and r.HEX.fullmatch(trust["receipt_sha256"])
        and trust["host_id"] == p["instance_id"]
        and trust["attached_identity"] == IDENTITY
        and trust["owner_accepted_shared_metadata_exposure"] is True
        and trust["effective_exact_object_scope_verified"] is True
        and trust["transfer_and_installed_source_qualified"] is True
        and r.utc(trust["valid_until"]) >= end,
        "HOST_TRUST_UNPROVED",
    )
    root = Path(p["private_root"])
    private_directory(root)
    r.require(
        pack == root / "RUN_INPUTS.private.json" and output == root / "receipts", "HOST_FIXED_PATHS"
    )
    private_directory(output)
    r.require(not (output / "STAGE_INTENT.json").exists(), "HOST_STAGE_SPENT")
    info = pack.lstat()
    r.require(
        stat.S_ISREG(info.st_mode)
        and not pack.is_symlink()
        and info.st_uid == os.getuid()
        and stat.S_IMODE(info.st_mode) == 0o600
        and info.st_nlink == 1
        and type(p["size"]) is int
        and 0 < info.st_size == p["size"] <= r.MAX_PACK
        and p["ephemeral_transferred_copy"] is True,
        "HOST_PRIVATE_PACK",
    )
    r.require(
        p["bucket"] == "tlws_mf_data_source"
        and p["operation_id"].startswith("t8-")
        and p["prefix"].endswith("/" + p["operation_id"] + "/")
        and p["name"] == p["prefix"] + "inputs/RUN_INPUTS.private.json",
        "HOST_EXACT_OBJECT",
    )
    return p


def session():
    http = requests.Session()
    http.trust_env = False
    http.mount("http://", requests.adapters.HTTPAdapter(max_retries=0))
    http.mount("https://", requests.adapters.HTTPAdapter(max_retries=0))
    return http


class HostAccess:
    def __init__(self, p, output, now, monotonic, started, context):
        self.p, self.output, self.now = p, output, now
        self.clock, self.started, self.context = monotonic, started, context
        self.http, self.token, self.identity = None, None, None

    def remaining(self):
        left = min(
            WALL - (self.clock() - self.started),
            (r.utc(self.p["window_end"]) - self.now()).total_seconds(),
        )
        r.require(left > 0, "HOST_STAGE_DEADLINE")
        return left

    def __enter__(self):
        r.require((self.output / "STAGE_INTENT.json").is_file(), "HOST_INTENT_BEFORE_AUTH")
        self.http = session()
        try:

            def metadata(suffix, cap):
                self.context["stage"] = "metadata:" + suffix
                r.require(
                    suffix
                    in {
                        "id",
                        "name",
                        "zone",
                        "service-accounts/default/email",
                        "service-accounts/default/token",
                    },
                    "HOST_METADATA_SCOPE",
                )
                self.remaining()
                with self.http.get(
                    METADATA + suffix,
                    headers={"Metadata-Flavor": "Google"},
                    timeout=(2, 3),
                    allow_redirects=False,
                    stream=True,
                ) as response:
                    r.require(
                        response.status_code == 200
                        and response.headers.get("Metadata-Flavor") == "Google",
                        "HOST_METADATA_HTTP",
                    )
                    raw = response.raw.read(cap + 1, decode_content=True)
                r.require(len(raw) <= cap, "HOST_METADATA_BOUND")
                return raw

            r.require(
                metadata("id", 128).decode().strip() == self.p["instance_id"]
                and metadata("name", 128).decode().strip() == HOST
                and metadata("zone", 256).decode().strip() == ZONE,
                "HOST_METADATA_IDENTITY",
            )
            self.identity = metadata("service-accounts/default/email", 256).decode().strip()
            r.require(self.identity == IDENTITY, "HOST_ATTACHED_IDENTITY")
            token = r.decode(metadata("service-accounts/default/token", 16384))
            r.require(
                type(token) is dict
                and set(token) == {"access_token", "expires_in", "token_type"}
                and token["token_type"] == "Bearer"
                and type(token["expires_in"]) is int
                and token["expires_in"] >= WALL
                and type(token["access_token"]) is str
                and re.fullmatch(r"[A-Za-z0-9._~+/=-]{1,16384}", token["access_token"]),
                "HOST_ATTACHED_TOKEN",
            )
            self.token = token["access_token"]
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *_):
        self.token = None
        if self.http is not None:
            self.http.close()

    def attest(self):
        return self.p["transport"]

    def post(self, url, **kwargs):
        self.context["stage"] = "storage-create"
        p = self.p
        r.require(
            self.remaining() > 240
            and url == "https://storage.googleapis.com/upload/storage/v1/b/" + p["bucket"] + "/o"
            and kwargs["params"] == {"uploadType": "multipart", "ifGenerationMatch": "0"}
            and kwargs["allow_redirects"] is False
            and kwargs["content_type"] == "multipart/related; boundary=t8_closed_pack_boundary",
            "HOST_UPLOAD_SCOPE",
        )
        boundary = b"t8_closed_pack_boundary"
        prefix = (
            b"--"
            + boundary
            + b"\r\nContent-Type: application/json\r\n\r\n"
            + r.canonical({"name": p["name"], "temporaryHold": True})
            + b"\r\n--"
            + boundary
            + b"\r\nContent-Type: application/octet-stream\r\n\r\n"
        )
        suffix = b"\r\n--" + boundary + b"--\r\n"
        body = kwargs["data"]
        r.require(
            type(body) is bytes and body.startswith(prefix) and body.endswith(suffix),
            "HOST_MULTIPART_SCOPE",
        )
        raw = body[len(prefix) : -len(suffix)]
        r.require(
            len(raw) == p["size"] and r.sha(raw) == p["sha256"] and boundary not in raw,
            "HOST_UPLOAD_BYTES",
        )
        kwargs.pop("content_type")
        return self.http.post(
            url,
            headers={
                "Authorization": "Bearer " + self.token,
                "Content-Type": "multipart/related; boundary=t8_closed_pack_boundary",
            },
            stream=True,
            **kwargs,
        )

    def get(self, url, **kwargs):
        self.context["stage"] = (
            "storage-media" if kwargs["params"].get("alt") == "media" else "storage-metadata"
        )
        self.remaining()
        expected = (
            "https://storage.googleapis.com/storage/v1/b/"
            + self.p["bucket"]
            + "/o/"
            + quote(self.p["name"], safe="")
        )
        params = kwargs["params"]
        r.require(
            url == expected
            and set(params) in ({"generation"}, {"generation", "alt"})
            and type(params["generation"]) is str
            and re.fullmatch(r"[1-9][0-9]*", params["generation"])
            and params.get("alt", "media") == "media"
            and kwargs["allow_redirects"] is False,
            "HOST_EXACT_GENERATION_GET",
        )
        return self.http.get(
            url, headers={"Authorization": "Bearer " + self.token}, stream=True, **kwargs
        )


def run(pack, output, env, now=None, monotonic=None):
    _fixed_error(_CLI_READY, "HOST_CLI_ENTRY_REQUIRED")
    now = now or (lambda: datetime.now(timezone.utc))
    monotonic = monotonic or time.monotonic
    context, started = {"stage": "local-preflight"}, monotonic()
    with dev.process_wall(WALL, context):
        p = preflight(pack, output, now(), env)
        r.require(
            stage.ENROLLED_STAGE is None and stage.ENROLLED_AUTHENTICATE is None,
            "HOST_STAGE_CONTEXT",
        )

        def authenticate():
            return HostAccess(p, output, now, monotonic, started, context)

        stage.ENROLLED_STAGE, stage.ENROLLED_AUTHENTICATE = p, authenticate
        try:
            context["stage"] = "stage"
            receipt = stage.stage(pack, output, authenticate)
            context["stage"] = "cleanup-pending"
            r.require(
                monotonic() - started < WALL and now() < r.utc(p["window_end"]),
                "HOST_STAGE_DEADLINE",
            )
            # Mode0700 does not prove exclusive directory access on a shared VM.
            # Do not reopen/unlink a pathname that another writer can replace.
            complete = dict(
                state="STAGED_PRIVATE_PACK_CLEANUP_PENDING",
                receipt_sha256=r.sha(r.canonical(receipt)),
                generation=receipt["generation"],
                size=receipt["size"],
                sha256=receipt["sha256"],
                crc32c=receipt["crc32c"],
                local_ephemeral_copy_removed=False,
                local_cleanup="PENDING_EXCLUSIVE_DIRECTORY_OWNERSHIP",
                publication_permitted=False,
            )
            a.store(output, "HOST_STAGE_RECEIPT.json", r.canonical(complete), 32768)
            return complete
        except BaseException:
            a.store(
                output,
                "HOST_STOP.json",
                r.canonical(
                    {"state": "INSPECT_ONLY", "stage": context["stage"], "retry_permitted": False}
                ),
                32768,
            )
            raise
        finally:
            stage.ENROLLED_STAGE = stage.ENROLLED_AUTHENTICATE = None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pack", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)
    if ENROLLED_HOST_PROFILE is None or ENROLLED_HOST_BOOTSTRAP is None:
        print("STOP_HOST_STAGE_UNARMED")
        return 1
    try:
        _activate_cli()
        run(args.pack, args.output, dict(os.environ))
        print("HOST_STAGE_RECEIPT_RETAINED")
        return 0
    except Exception:
        print("STOP_HOST_STAGE_INSPECT_ONLY")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
