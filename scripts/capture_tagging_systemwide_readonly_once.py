"""Source-bound private current capture only. No GCS, Job, approval or spend action."""

import sys

if __name__ == "__main__" and not (sys.flags.isolated and sys.flags.no_site):
    raise SystemExit("STOP_CAPTURE_ISOLATED_REQUIRED")

# Only interpreter stdlib roots are available while validating checkout imports.
_STDLIB_PATH = tuple(path for path in sys.path if path.startswith(sys.base_prefix + "/lib/"))
if __name__ == "__main__":
    sys.path[:] = list(_STDLIB_PATH)

import argparse  # noqa: E402
from datetime import datetime, timezone  # noqa: E402
import hashlib  # noqa: E402
import os  # noqa: E402
from pathlib import Path  # noqa: E402
import re  # noqa: E402
import stat  # noqa: E402
import subprocess  # noqa: E402
import time  # noqa: E402


# Validate repository import roots using stdlib only, before capture dependencies.
_REPO = Path(__file__).resolve().parents[1]
DEPENDENCY_ROOT = Path(
    "/Users/deviojha/projects/codex/worktrees/mfdata-pypdf-ci-gate-20261226/.venv/lib/python3.12/site-packages"
)
DEPENDENCY_SHA = "c9089e46890cb4dc9e83663a74c832f8dd2acbc7da2ee52028938c0a66c709c4"


def verified_dependencies():
    # Direct path enrollment never invokes site/addsitedir or processes .pth.
    if DEPENDENCY_ROOT.is_symlink() or DEPENDENCY_ROOT.resolve() != DEPENDENCY_ROOT:
        raise ValueError("dependency-root")
    digest, count, size = hashlib.sha256(), 0, 0
    for path in sorted(DEPENDENCY_ROOT.rglob("*")):
        if path.is_symlink():
            raise ValueError("dependency-symlink")
        if (
            path.is_file()
            and "__pycache__" not in path.parts
            and path.suffix not in {".pyc", ".pth"}
        ):
            info = path.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o022:
                raise ValueError("dependency-mode")
            count, size = count + 1, size + info.st_size
            if count > 4000 or size > 80_000_000:
                raise ValueError("dependency-cap")
            file_digest = hashlib.sha256()
            with path.open("rb") as stream:
                while chunk := stream.read(262144):
                    file_digest.update(chunk)
            digest.update(
                str(path.relative_to(DEPENDENCY_ROOT)).encode() + b"\0" + file_digest.digest()
            )
    if digest.hexdigest() != DEPENDENCY_SHA:
        raise ValueError("dependency-digest")
    return str(DEPENDENCY_ROOT)


def trusted_import_roots():
    roots = (_REPO / "src", _REPO / "scripts")
    try:
        tracked = set(
            subprocess.check_output(
                ["/usr/bin/git", "-C", str(_REPO), "ls-files", "-z", "--", "src", "scripts"],
                timeout=10,
            )
            .decode()
            .split("\0")
        )
        subprocess.run(
            ["/usr/bin/git", "-C", str(_REPO), "diff", "--quiet", "HEAD", "--", "src", "scripts"],
            check=True,
            timeout=10,
        )
        for root in roots:
            if root.is_symlink() or root.resolve() != root:
                raise ValueError("root")
            for path in root.rglob("*"):
                if path.is_symlink() or (
                    path.is_file()
                    and path.suffix in {".py", ".pyc", ".so", ".pyd"}
                    and "__pycache__" not in path.parts
                    and str(path.relative_to(_REPO)) not in tracked
                ):
                    raise ValueError("shadow")
        dependency_root = verified_dependencies()
        for name, module in tuple(sys.modules.items()):
            if name == "mfdataindia" or name.startswith("mfdataindia."):
                origin = getattr(module, "__file__", None)
                if not origin or not Path(origin).resolve().is_relative_to(roots[0]):
                    raise ValueError("preloaded")
    except Exception:
        raise SystemExit("STOP_CAPTURE_UNTRUSTED_IMPORT_ROOT") from None
    # The package root precedes scripts; no ambient/editable root can shadow it.
    sys.dont_write_bytecode = True
    sys.pycache_prefix = "/dev/null"  # Never load repository bytecode caches.
    sys.path[:] = [str(root) for root in roots] + list(_STDLIB_PATH) + [dependency_root]


# Importing this module never enrolls local operator paths or capture adapters.
bridge = native = dev = a = r = None
_CLI_READY = False


def _activate_cli():
    global bridge, native, dev, a, r, _CLI_READY
    if __name__ != "__main__" or not (sys.flags.isolated and sys.flags.no_site):
        raise ValueError("CAPTURE_CLI_ENTRY_REQUIRED")
    trusted_import_roots()
    import tagging_systemwide_capture_bridge as bridge
    import tagging_systemwide_production_adapters as native
    from mfdataindia.enrichment import factsheet_vertex_dev as dev
    from mfdataindia.tagging import run_authority as a
    from mfdataindia.tagging import systemwide_runtime as r

    _CLI_READY = True


BASE = "de21ced1a3423621d63da71b63b1bdf4278af280"
ARTIFACTS = Path("/Users/deviojha/projects/codex/artifacts")
WALL = 1800
INTERPRETER_SHA = "55ac11267b0d0add99bc7618c16cc9a4670c5e08355d4e6507205846029ee22c"
LIBRARIES = {
    "src/mfdataindia/tagging/current_status.py": "d1141e1dc2af79b12e6330024cb8723712bfb73b244f4cbb95861ab52de17ef5",
    "scripts/tagging_systemwide_production_adapters.py": "7e526b3fc32bd8f1a814831998fb0e18debe64aaa3deeef9bb95990d5aa0a603",
    "src/mfdataindia/tagging/run_authority.py": "bc762ce3d7617bd70baead911c2d3102e5b308ec21e44ba25336c77f32c7082c",
    "src/mfdataindia/tagging/policy.py": "f75a60e998c7e85a29eb4d3961cba304d99c4ba4b6f85d5ca3bdceafeaca0c94",
    "src/mfdataindia/tagging/source_evidence.py": "709e0f79d20fd3f7db22e7eb0acf97a40a588949a4ee9aa8ba913c516b0b2df7",
    "src/mfdataindia/tagging/schemas.py": "acb876ded617a3ccc9e5e9b71b3763242b86f074522aa3b0e1525b134b9bc479",
    "src/mfdataindia/tagging/systemwide_runtime.py": "6efea7cf8320e669668c5468ec10099fec9970d21ef44448e9d655eb3652418b",
    "src/mfdataindia/tagging/model_admission.py": "69f61f5bcd89a0cf0da67e73c2cb929baeff709556153904e9afc4872406b059",
}
OWN_PATHS = (
    "scripts/capture_tagging_systemwide_readonly_once.py",
    "scripts/tagging_systemwide_capture_bridge.py",
    "tests/test_capture_tagging_systemwide_readonly_once.py",
)


def source_binding():
    repo = Path(__file__).resolve().parents[1]
    for key in (
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "ALL_PROXY",
        "CURL_CA_BUNDLE",
        "REQUESTS_CA_BUNDLE",
        "SSL_CERT_FILE",
        "PYTHONHOME",
    ):
        r.require(not os.environ.get(key), "CAPTURE_AMBIENT_NETWORK_OR_RUNTIME")
    r.require(
        r.sha(Path(sys.executable).resolve().read_bytes()) == INTERPRETER_SHA, "CAPTURE_INTERPRETER"
    )

    def git(*args):
        return native.command(["git", "-C", str(repo), *args], 1048576)

    r.require(git("status", "--porcelain", "--untracked-files=no") == b"", "CAPTURE_SOURCE_DIRTY")
    head = git("rev-parse", "HEAD").decode().strip()
    r.require(re.fullmatch(r"[0-9a-f]{40}", head), "CAPTURE_SOURCE_HEAD")
    pins = dict(LIBRARIES)
    for name in OWN_PATHS:
        # Reviewed source invocation/clean tracked Git object is the code root;
        # no future self-commit literal or caller-supplied code hash is accepted.
        raw = git("show", head + ":" + name)
        r.require(raw == (repo / name).read_bytes(), "CAPTURE_OPERATOR_SOURCE")
        pins[name] = r.sha(raw)
    for name, expected in pins.items():
        path = repo / name
        info = path.lstat()
        r.require(
            stat.S_ISREG(info.st_mode)
            and not path.is_symlink()
            and not info.st_mode & 0o022
            and r.sha(path.read_bytes()) == expected,
            "CAPTURE_SOURCE_PIN",
        )
    return {
        "operator_head": head,
        "admitted_library_base": BASE,
        "code_sha256": r.sha(r.canonical(pins)),
        "files": pins,
    }


def output_root(path):
    r.require(
        path.is_absolute()
        and path.parent == ARTIFACTS
        and re.fullmatch(r"mfdata-t8-current-capture-[A-Za-z0-9_-]{1,80}", path.name)
        and ARTIFACTS.resolve() == ARTIFACTS,
        "CAPTURE_OUTPUT_SCOPE",
    )
    parent = ARTIFACTS.lstat()
    r.require(parent.st_uid == os.getuid() and not parent.st_mode & 0o022, "CAPTURE_OUTPUT_PARENT")
    path.mkdir(mode=0o700, exist_ok=False)
    r.require(
        stat.S_IMODE(path.lstat().st_mode) == 0o700 and not path.is_symlink(),
        "CAPTURE_PRIVATE_ROOT",
    )
    space = os.statvfs(path)
    r.require(space.f_bavail * space.f_frsize >= 3 * 1024**3, "CAPTURE_PRIVATE_CAPACITY")


def copy_private(source, target, name, cap, expected):
    fd = os.open(target / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    import hashlib

    h, size = hashlib.sha256(), 0
    with source.open("rb") as inp, os.fdopen(fd, "wb") as out:
        while True:
            raw = inp.read(min(1048576, cap - size + 1))
            if not raw:
                break
            size += len(raw)
            r.require(size <= cap, "CAPTURE_OUTPUT_BOUND")
            h.update(raw)
            out.write(raw)
        r.require(h.hexdigest() == expected, "CAPTURE_COPY_SHA")
        out.flush()
        os.fsync(out.fileno())
    fd = os.open(target, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def capture(path):
    if not _CLI_READY:
        raise ValueError("CAPTURE_CLI_ENTRY_REQUIRED")
    context, started = {"stage": "source"}, time.monotonic()
    api = db = None
    with dev.process_wall(WALL, context):
        source = source_binding()
        output_root(path)
        observed = path / "observations"
        observed.mkdir(mode=0o700)
        a.store(
            path,
            "CAPTURE_INTENT.json",
            r.canonical(
                {"source": source, "scope": "READ_ONLY_FIXED_ADMIN_READER_API", "attempt": 1}
            ),
            32768,
        )
        try:
            r.require(
                native.CAPTURE_PROFILE is None and a.ENROLLED_CAPTURE_PROFILE is None,
                "CAPTURE_EXISTING_ENROLLMENT",
            )
            context["stage"] = "owned-bridge"
            api = bridge.CaptureBridge()
            with api:
                profile = {
                    "db_transport": {
                        "operator": native.ADMIN,
                        "reader": "mfdata_verified_reader",
                        "source_code_sha256": source["code_sha256"],
                    },
                    "api_transport": api.attest(),
                }
                native.CAPTURE_PROFILE = profile
                a.ENROLLED_CAPTURE_PROFILE = {
                    "db_transport": profile["db_transport"],
                    "api_transport": profile["api_transport"],
                }
                try:
                    context["stage"] = "local-db-construction"
                    db = native.LocalDB(profile)
                    context["stage"] = "complete-census-tags"
                    receipt = a.capture(db, api, observed)
                    context["stage"] = "final-controls"
                    r.require(
                        api.control_checks() == api.controls
                        and api.attest() == profile["api_transport"],
                        "CAPTURE_FINAL_CONTROL_DRIFT",
                    )
                    r.require(
                        source_binding() == source and time.monotonic() - started < WALL,
                        "CAPTURE_FINAL_SOURCE_OR_WINDOW",
                    )
                    execution = {
                        "source": source,
                        "operator": native.ADMIN,
                        "reader": "mfdata_verified_reader",
                        "serving": api.serving,
                        "controls": api.controls,
                        "bridge_created_for_capture": True,
                        "private_route": api.route,
                    }
                finally:
                    native.CAPTURE_PROFILE = a.ENROLLED_CAPTURE_PROFILE = None
            # Nested observation files/partial receipts are not the final authority.
            context["stage"] = "private-final-receipt"
            copy_private(
                observed / "CENSUS.private.json",
                path,
                "CENSUS.private.json",
                33554432,
                receipt["full_census_sha256"],
            )
            copy_private(
                observed / "TAGS.private.json",
                path,
                "TAGS.private.json",
                a.TAG_CAP,
                receipt["tag_capture_sha256"],
            )
            r.require(time.monotonic() - started < WALL, "CAPTURE_DEADLINE")
            final = dict(
                receipt,
                capture_execution=execution,
                observed_receipt_sha256=r.sha((observed / "AUTHORITY.private.json").read_bytes()),
                capture_completed_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                pack_enrollment_authorized=False,
                paid_execution_authorized=False,
            )
            a.store(path, "AUTHORITY.private.json", r.canonical(final), 32768)
            return final
        except BaseException:
            a.store(
                path,
                "CAPTURE_STOP.json",
                r.canonical(
                    {
                        "state": "INCOMPLETE_INSPECT_ONLY",
                        "stage": context["stage"],
                        "db_read_phase": (
                            db.read_phase
                            if type(getattr(db, "read_phase", None)) is str
                            and db.read_phase in native.DB_READ_PHASES
                            else "unknown"
                        ),
                        "db_sql_category": (
                            db.sql_category
                            if type(getattr(db, "sql_category", None)) is str
                            and db.sql_category in native.DB_SQL_CATEGORIES
                            else "unknown"
                        ),
                        "db_substage": (
                            db.substage
                            if type(getattr(db, "substage", None)) is str
                            and db.substage in native.DB_SUBSTAGES
                            else "unknown"
                        ),
                        "bridge_substage": (
                            api.substage
                            if type(getattr(api, "substage", None)) is str
                            and api.substage in bridge.BRIDGE_SUBSTAGES
                            else "unknown"
                        ),
                        "retry_permitted": False,
                        "paid_execution_authorized": False,
                    }
                ),
                32768,
            )
            raise


def capture_status(path, mode):
    if not _CLI_READY:
        raise ValueError("CAPTURE_CLI_ENTRY_REQUIRED")
    status = native.status
    r.require(mode in status.MODES, "STATUS_MODE")
    context, started = {"stage": "source"}, time.monotonic()
    api = db = None
    entered = False
    with dev.process_wall(WALL, context):
        source = source_binding()
        context["stage"] = "baseline"
        baseline = status.baseline()
        output_root(path)
        context["stage"] = "intent"
        a.store(
            path,
            "STATUS_INTENT.json",
            r.canonical(
                {
                    "format": "mfdata-t8-status-intent-v1",
                    "mode": mode,
                    "source": source,
                    "baseline_authority_sha256": baseline["authority_sha256"],
                    "retry_permitted": False,
                    "paid_execution_authorized": False,
                }
            ),
            32768,
        )
        try:
            r.require(
                native.CAPTURE_PROFILE is None and a.ENROLLED_CAPTURE_PROFILE is None,
                "CAPTURE_EXISTING_ENROLLMENT",
            )
            context["stage"] = "owned-bridge"
            api = bridge.CaptureBridge()
            with api:
                entered = True
                r.require(status.same(api.serving, baseline["serving"]), "STATUS_SERVING_DRIFT")
                profile = {
                    "db_transport": {
                        "operator": native.ADMIN,
                        "reader": "mfdata_verified_reader",
                        "source_code_sha256": source["code_sha256"],
                    },
                    "api_transport": api.attest(),
                }
                native.CAPTURE_PROFILE = profile
                try:
                    context["stage"] = "local-db-construction"
                    db = native.LocalDB(profile)
                    raw, receipt = status.capture(
                        db,
                        api,
                        baseline,
                        mode,
                        profile,
                        started=started,
                        monotonic=time.monotonic,
                        context=context,
                    )
                    context["stage"] = "final-controls"
                    r.require(
                        status.same(api.control_checks(), api.controls)
                        and status.same(api.attest(), profile["api_transport"]),
                        "STATUS_FINAL_CONTROL_DRIFT",
                    )
                    context["stage"] = "final-source"
                    r.require(
                        source_binding() == source and time.monotonic() - started < WALL,
                        "STATUS_FINAL_SOURCE_OR_WINDOW",
                    )
                finally:
                    native.CAPTURE_PROFILE = None
            context["stage"] = "private-status-receipt"
            a.store(path, "STATUS.private.json", raw, 4194304)
            receipt.update(
                source=source,
                completed_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                read_only=True,
                tag_body_files_created=False,
                retry_permitted=False,
            )
            a.store(path, "STATUS_AUTHORITY.private.json", r.canonical(receipt), 32768)
            return receipt
        except BaseException as error:
            reason = error.args[0] if len(error.args) == 1 else None
            a.store(
                path,
                "STATUS_STOP.json",
                r.canonical(
                    {
                        "state": "INCOMPLETE_INSPECT_ONLY",
                        "mode": mode,
                        "stage": context["stage"]
                        if context["stage"] in status.STAGES
                        else "unknown",
                        "reason": reason
                        if type(reason) is str and reason in status.STOP_CODES
                        else "unknown",
                        "bridge_entered": entered,
                        "bridge_substage": api.substage
                        if type(getattr(api, "substage", None)) is str
                        and api.substage in bridge.BRIDGE_SUBSTAGES
                        else "unknown",
                        "db_substage": db.substage
                        if type(getattr(db, "substage", None)) is str
                        and db.substage in native.DB_SUBSTAGES
                        else "unknown",
                        "db_read_phase": db.read_phase
                        if type(getattr(db, "read_phase", None)) is str
                        and db.read_phase in native.DB_READ_PHASES
                        else "unknown",
                        "db_sql_category": db.sql_category
                        if type(getattr(db, "sql_category", None)) is str
                        and db.sql_category in native.DB_SQL_CATEGORIES
                        else "unknown",
                        "retry_permitted": False,
                        "paid_execution_authorized": False,
                    }
                ),
                32768,
            )
            raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--capture-read-only", action="store_true")
    actions.add_argument("--capture-status-read-only", action="store_true")
    parser.add_argument("--status-mode", choices=["exact176", "nav-equivalence"])
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if not (args.capture_read_only or args.capture_status_read_only):
        print("CAPTURE_DEFAULT_NO_CALL")
        return 0
    try:
        if args.capture_status_read_only and args.status_mode is None:
            raise ValueError("STATUS_MODE_REQUIRED")
        if args.capture_read_only and args.status_mode is not None:
            raise ValueError("STATUS_MODE_SCOPE")
        _activate_cli()
        r.require(args.output is not None, "CAPTURE_OUTPUT_REQUIRED")
        if args.capture_status_read_only:
            capture_status(args.output, args.status_mode)
            print("PRIVATE_STATUS_READ_ONLY_RETAINED_NO_PACK_OR_SPEND_AUTHORITY")
            return 0
        capture(args.output)
        print("PRIVATE_READ_ONLY_CAPTURE_RETAINED_NO_PACK_OR_SPEND_AUTHORITY")
        return 0
    except Exception:
        print("STOP_CAPTURE_INSPECT_ONLY")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
