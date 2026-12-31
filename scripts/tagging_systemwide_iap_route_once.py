"""Fixed existing-key DEV single-destination TLS forward; default no-call."""

import sys

if __name__ == "__main__" and not (sys.flags.isolated and sys.flags.no_site):
    raise SystemExit("STOP_ROUTE_ISOLATED_REQUIRED")

import argparse  # noqa: E402
import base64  # noqa: E402
import ctypes
import hashlib  # noqa: E402
import errno  # noqa: E402
import json  # noqa: E402
import os  # noqa: E402
from pathlib import Path  # noqa: E402
import re  # noqa: E402
import selectors  # noqa: E402
import shlex  # noqa: E402
import signal  # noqa: E402
import socket  # noqa: E402
import stat  # noqa: E402
import subprocess  # noqa: E402
import time  # noqa: E402
import uuid  # noqa: E402

SDK = Path("/Users/deviojha/google-cloud-sdk")
SSH = Path("/usr/bin/ssh")
LSOF = Path("/usr/sbin/lsof")
ADMIN = "admin@trillionlane.in"
VM = "tl-dev-tlapi-test-host"
PROJECT = "trillionlane-dev"
ZONE = "asia-south1-a"
WORKER = "tl-dev-tlapi-tester@trillionlane-dev.iam.gserviceaccount.com"
KEY = Path("/Users/deviojha/.ssh/google_compute_engine")
EVIDENCE = Path(
    "/Users/deviojha/projects/codex/artifacts/mfdata-t8-capture-route-readonly-20261231-v1"
)
ARTIFACTS = Path("/Users/deviojha/projects/codex/artifacts")
LIFETIME = 1800
PORT = 1086
API_HOST = "tlws-mf-data-dev-kazxufb4wa-el.a.run.app"
PYTHON_SHA = "55ac11267b0d0add99bc7618c16cc9a4670c5e08355d4e6507205846029ee22c"
SDK_PYTHON = Path(
    "/usr/local/Cellar/python@3.13/3.13.15/Frameworks/Python.framework/Versions/3.13/bin/python3.13"
)
NATIVE_PINS = {
    str(LSOF): "28c36d6b6dfcce1f544717b0d1961aa03441ee0a736fee3e1eaeb215c0fbff4c",
    str(SDK_PYTHON): "d2fd6c4ccc8294202e7c198c327e4e510be81e4f821f5765bcd6ac8ac4236c02",
    str(SSH): "470f812f6e71ee4ca1b49c79f9c2982c054493e22502d4648bd010feb4b2a9b2",
    str(SDK / "bin/gcloud"): "0523e7ac50472fc6e59d45e183789bc476bd151c090ac6025d93dff136653811",
    str(
        SDK / "lib/surface/compute/start_iap_tunnel.py"
    ): "b45e0bb908e15110d7b1dc08b69bb42d7271b96bad232d72e93da36543a8438b",
    str(
        SDK / "lib/googlecloudsdk/command_lib/compute/iap_tunnel.py"
    ): "e392744337f1c4ef6b6f2a61b118a7d6c8329a2b2c0e94ff7b4442865f3faf29",
    str(
        SDK / "lib/surface/compute/os_login/describe_profile.py"
    ): "b0e4c062af6b6f5e13dbe09e1a31d3723d951c3e2881938023d969dd87177c96",
    str(
        SDK / "lib/surface/compute/instances/describe.py"
    ): "c08eb31d105fd694bc6059e8624cfc6a9b5c2755d63626dca39189b2499aa354",
}
RECEIPTS = {
    "SUMMARY.json": "a35e708cb17ca4c55b394648cf0c7f85c9a0ed956117bc3aa94ca546abc33f65",
    "OSLOGIN.private.json": "dc0ce1ebae932680b268267bb126ceb804d23fa0fe2e445990917adc4638e785",
    "OSLOGIN_MATCH_CORRECTION.private.json": "4ab059d9f08a3d32c46abc91e77ce7ee8d34ac331851f7aff19216a64e9cba58",
    "HOST_KEY_PIN.private.json": "b833c6d04d922b298f41561dd0d71daf1f9871ef5e22002061563051654e1c83",
    "IAM_TESTS.private.json": "cb4704a564b2e27972d78c7c661984b29cc723b06aeebc11afe8160c0fcc96c4",
}
_CLI_ACTIVE = False


def require(value, code):
    if not value:
        raise ValueError(code)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def fixed_file(path, digest=None, *, private=False, cap=1048576):
    info = path.lstat()
    require(
        stat.S_ISREG(info.st_mode)
        and not path.is_symlink()
        and info.st_uid in ({os.getuid()} if private else {0, os.getuid()})
        and not info.st_mode & (0o077 if private else 0o022)
        and info.st_size <= cap,
        "ROUTE_FILE_SCOPE",
    )
    with path.open("rb") as stream:
        raw = stream.read(cap + 1)
    require(len(raw) == info.st_size and len(raw) <= cap, "ROUTE_FILE_BOUND")
    require(digest is None or sha(raw) == digest, "ROUTE_FILE_PIN")
    return raw


def local_pins():
    values = {
        name: json.loads(fixed_file(EVIDENCE / name, digest, private=name.endswith("private.json")))
        for name, digest in RECEIPTS.items()
    }
    profile, host = values["OSLOGIN.private.json"], values["HOST_KEY_PIN.private.json"]
    require(len(profile["posixAccounts"]) == 1, "ROUTE_POSIX_COUNT")
    posix = profile["posixAccounts"][0]
    require(
        posix.get("primary") is True
        and posix.get("operatingSystemType") == "LINUX"
        and re.fullmatch(r"[a-z_][a-z0-9_-]{0,63}", posix["username"]),
        "ROUTE_POSIX_IDENTITY",
    )
    # Do not read/copy private-key bytes: SSH alone uses this existing file.
    key = KEY.lstat()
    require(
        stat.S_ISREG(key.st_mode)
        and not KEY.is_symlink()
        and key.st_uid == os.getuid()
        and stat.S_IMODE(key.st_mode) == 0o600
        and key.st_size > 0,
        "ROUTE_PRIVATE_KEY",
    )
    require(not KEY.with_name(KEY.name + "-cert.pub").exists(), "ROUTE_CERTIFICATE_FORBIDDEN")
    public = fixed_file(KEY.with_suffix(".pub"), cap=8192).decode().strip().split()
    require(
        len(public) >= 2 and public[0] in {"ssh-rsa", "ssh-ed25519", "ecdsa-sha2-nistp256"},
        "ROUTE_PUBLIC_KEY",
    )
    matches = [
        key for key in profile["sshPublicKeys"].values() if key["key"].split()[:2] == public[:2]
    ]
    require(len(matches) == 1 and "expirationTimeUsec" not in matches[0], "ROUTE_REGISTERED_KEY")
    require(
        re.fullmatch(r"[0-9]{1,20}", str(host["vm_instance_id"]))
        and host["key_type"] == "ssh-ed25519"
        and host["matching_key_count"] == 1
        and host["host_key_alias"] == "compute." + str(host["vm_instance_id"]),
        "ROUTE_HOST_IDENTITY",
    )
    known = Path(host["known_hosts_path"])
    require(known == KEY.parent / "google_compute_known_hosts", "ROUTE_HOST_FILE")
    rows = [
        line.split()
        for line in fixed_file(known, host["known_hosts_sha256"]).decode().splitlines()
        if line.split() and host["host_key_alias"] in line.split()[0].split(",")
    ]
    require(len(rows) == 1 and len(rows[0]) >= 3 and rows[0][1] == "ssh-ed25519", "ROUTE_HOST_ROW")
    fingerprint = "SHA256:" + base64.b64encode(
        hashlib.sha256(base64.b64decode(rows[0][2], validate=True)).digest()
    ).decode().rstrip("=")
    require(fingerprint == host["fingerprint_sha256"], "ROUTE_HOST_FINGERPRINT")
    return {
        "username": posix["username"],
        "host_alias": host["host_key_alias"],
        "instance_id": str(host["vm_instance_id"]),
        "known_hosts": str(known),
        "profile": profile,
        "receipt_hashes": RECEIPTS,
    }


def ssh_argv(pins):
    proxy = shlex.join(
        [
            str(SDK / "bin/gcloud"),
            "compute",
            "start-iap-tunnel",
            VM,
            "22",
            "--listen-on-stdin",
            "--iap-tunnel-disable-connection-check",
            "--project=" + PROJECT,
            "--zone=" + ZONE,
            "--account=" + ADMIN,
            "--quiet",
            "--verbosity=error",
        ]
    )
    options = [
        "IdentitiesOnly=yes",
        "IdentityAgent=none",
        "AddKeysToAgent=no",
        "ForwardAgent=no",
        "BatchMode=yes",
        "PreferredAuthentications=publickey",
        "PasswordAuthentication=no",
        "KbdInteractiveAuthentication=no",
        "GSSAPIAuthentication=no",
        "HostbasedAuthentication=no",
        "CertificateFile=none",
        "StrictHostKeyChecking=yes",
        "HostKeyAlgorithms=ssh-ed25519",
        "CheckHostIP=no",
        "VerifyHostKeyDNS=no",
        "UpdateHostKeys=no",
        "UserKnownHostsFile=" + pins["known_hosts"],
        "GlobalKnownHostsFile=/dev/null",
        "HostKeyAlias=" + pins["host_alias"],
        "ProxyUseFdpass=no",
        "ProxyCommand=" + proxy,
        "ConnectTimeout=15",
        "ConnectionAttempts=1",
        "ExitOnForwardFailure=yes",
        "ServerAliveInterval=30",
        "ServerAliveCountMax=2",
        "PermitLocalCommand=no",
    ]
    argv = [str(SSH), "-F", "/dev/null", "-T", "-N", "-i", str(KEY), "-l", pins["username"]]
    for option in options:
        argv.extend(["-o", option])
    return argv + ["-L", "127.0.0.1:1086:" + API_HOST + ":443", pins["host_alias"]]


def expected_ssh_command():
    return " ".join(ssh_argv(local_pins()))


def child_environment():
    require(
        not any(
            k.startswith("CLOUDSDK_AUTH_")
            or k in {"GOOGLE_APPLICATION_CREDENTIALS", "GOOGLE_GHA_CREDS_PATH"}
            for k in os.environ
        ),
        "ROUTE_AUTH_OVERRIDE",
    )
    return {
        "HOME": "/Users/deviojha",
        "SHELL": "/bin/sh",
        "PATH": str(SDK / "bin") + ":/usr/bin:/bin",
        "CLOUDSDK_CORE_DISABLE_FILE_LOGGING": "1",
        "CLOUDSDK_COMPONENT_MANAGER_DISABLE_UPDATE_CHECK": "1",
        "CLOUDSDK_CORE_DISABLE_PROMPTS": "1",
        "CLOUDSDK_PYTHON": str(SDK_PYTHON),
        "CLOUDSDK_PYTHON_ARGS": "-S",
    }


def _route_observer_ready():
    require(signal.getsignal(signal.SIGCHLD) == signal.SIG_DFL, "ROUTE_CHILD_REAPER_CONFIG")
    if hasattr(os, "waitid"):
        require(hasattr(os, "WNOWAIT"), "ROUTE_CHILD_OBSERVER_UNSUPPORTED")
        return
    # Verified against the installed Darwin SDK: siginfo_t104B, si_signo at0;
    # first four ints at0/4/8/12 are read from a zeroed256B buffer.
    require(
        sys.platform == "darwin"
        and os.uname().release == "25.5.0"
        and ctypes.sizeof(ctypes.c_int) == 4
        and ctypes.sizeof(ctypes.c_void_p) == 8
        and (os.P_PID, os.WNOHANG, os.WEXITED, os.WNOWAIT, signal.SIGCHLD) == (1, 1, 4, 32, 20),
        "ROUTE_CHILD_ABI_UNSUPPORTED",
    )
    require(hasattr(ctypes.CDLL(None), "waitid"), "ROUTE_CHILD_OBSERVER_UNSUPPORTED")


def unreaped_child_exited(process):
    require(process.returncode is None, "ROUTE_CHILD_ALREADY_REAPED")
    _route_observer_ready()
    try:
        if hasattr(os, "waitid"):
            observed = os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
            if observed is None:
                return False
            require(
                observed.si_pid == process.pid
                and observed.si_signo == signal.SIGCHLD
                and observed.si_code in {1, 2, 3},
                "ROUTE_CHILD_EVENT_BINDING",
            )
            return True
        info = ctypes.create_string_buffer(256)
        waitid = ctypes.CDLL(None, use_errno=True).waitid
        waitid.argtypes = [ctypes.c_int, ctypes.c_uint, ctypes.c_void_p, ctypes.c_int]
        waitid.restype = ctypes.c_int
        status = waitid(
            os.P_PID, process.pid, ctypes.byref(info), os.WEXITED | os.WNOHANG | os.WNOWAIT
        )
        if status != 0:
            require(ctypes.get_errno() != errno.ECHILD, "ROUTE_CHILD_OWNERSHIP_LOST")
            raise ValueError("ROUTE_CHILD_OBSERVATION")
        signo, event_errno, code, pid = (
            ctypes.c_int.from_buffer(info, offset).value for offset in (0, 4, 8, 12)
        )
        if signo == 0:
            require((event_errno, code, pid) == (0, 0, 0), "ROUTE_CHILD_EVENT_BINDING")
            return False
        require(
            signo == signal.SIGCHLD
            and event_errno == 0
            and pid == process.pid
            and code in {1, 2, 3},
            "ROUTE_CHILD_EVENT_BINDING",
        )
        return True
    except ChildProcessError:
        raise ValueError("ROUTE_CHILD_OWNERSHIP_LOST") from None


def wait_unreaped(process, deadline):
    while not unreaped_child_exited(process):
        require(time.monotonic() < deadline, "ROUTE_COMMAND_TIMEOUT")
        time.sleep(0.01)


def group_has_live_members(pgid):
    # Darwin reports EPERM for an exited, zombie-only group. Prove that case
    # using a fixed bounded process-state snapshot, not an unverified ignore.
    raw = command(
        ["/bin/ps", "-axo", "pgid=,stat="],
        child_environment(),
        cap=1048576,
        timeout=5,
        group_cleanup=False,
    )
    require(type(pgid) is int and 0 < pgid <= 2147483647, "ROUTE_GROUP_SNAPSHOT_PGID")
    require(
        isinstance(raw, (bytes, bytearray)) and raw and raw.endswith(b"\n"),
        "ROUTE_GROUP_SNAPSHOT_INCOMPLETE",
    )
    require(
        not any(
            separator in raw
            for separator in (
                b"\r",
                b"\v",
                b"\f",
                b"\x1c",
                b"\x1d",
                b"\x1e",
                b"\x85",
                b"\xe2\x80\xa8",
                b"\xe2\x80\xa9",
            )
        ),
        "ROUTE_GROUP_SNAPSHOT_SEPARATOR",
    )
    live = False
    for line in raw[:-1].split(b"\n"):
        fields = line.split()
        # Only a complete ASCII decimal PGID can prove a row unrelated.
        require(fields and re.fullmatch(rb"[0-9]{1,10}", fields[0]), "ROUTE_GROUP_SNAPSHOT_PGID")
        row_pgid = int(fields[0])
        require(row_pgid <= 2147483647, "ROUTE_GROUP_SNAPSHOT_PGID")
        if row_pgid != pgid:
            continue
        require(
            len(fields) == 2 and re.fullmatch(rb"[A-Za-z+<>0-9-]+", fields[1]),
            "ROUTE_GROUP_SNAPSHOT_TARGET",
        )
        if not fields[1].startswith(b"Z"):
            live = True
    return live


def stop_direct_probe(process):
    require(process.returncode is None, "ROUTE_CHILD_ALREADY_REAPED")
    if not unreaped_child_exited(process):
        try:
            os.kill(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    process.wait(timeout=3)


def stop_process(process):
    # Retain the unreaped leader until BOTH group signals have finished. Its
    # reserved PID prevents this owned PGID being reassigned to an ambient group.
    require(process.returncode is None, "ROUTE_CHILD_ALREADY_REAPED")
    require(signal.getsignal(signal.SIGCHLD) == signal.SIG_DFL, "ROUTE_CHILD_REAPER_CONFIG")
    blocked = signal.pthread_sigmask(
        signal.SIG_BLOCK, {signal.SIGALRM, signal.SIGTERM, signal.SIGINT}
    )
    try:
        unreaped_child_exited(process)  # Prove supported non-reaping observation before signalling.
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        except PermissionError:
            require(not group_has_live_members(process.pid), "ROUTE_GROUP_SIGNAL_DENIED")
        deadline = time.monotonic() + 2
        while not unreaped_child_exited(process) and time.monotonic() < deadline:
            time.sleep(0.01)
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        except PermissionError:
            require(not group_has_live_members(process.pid), "ROUTE_GROUP_SIGNAL_DENIED")
        # This is the only reap. No kill/killpg may follow it.
        process.wait(timeout=3)
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, blocked)


def command(argv, env, *, cap=65536, timeout=15, success=(0,), group_cleanup=True):
    _route_observer_ready()
    require(group_cleanup or argv == ["/bin/ps", "-axo", "pgid=,stat="], "ROUTE_PROBE_SCOPE")
    process = subprocess.Popen(
        argv,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
        bufsize=0,
    )
    data, used, deadline = bytearray(), 0, time.monotonic() + timeout
    stderr_seen = False
    try:
        with selectors.DefaultSelector() as poller:
            poller.register(process.stdout, selectors.EVENT_READ, True)
            poller.register(process.stderr, selectors.EVENT_READ, False)
            while poller.get_map():
                require(time.monotonic() < deadline, "ROUTE_COMMAND_TIMEOUT")
                for selected, _ in poller.select(min(0.1, max(0, deadline - time.monotonic()))):
                    raw = os.read(selected.fileobj.fileno(), min(8192, cap + 1 - used))
                    if not raw:
                        poller.unregister(selected.fileobj)
                        continue
                    used += len(raw)
                    require(used <= cap, "ROUTE_COMMAND_BOUND")
                    if selected.data:
                        data.extend(raw)
                    else:
                        stderr_seen = True
        wait_unreaped(process, deadline)
    finally:
        try:
            (stop_process if group_cleanup else stop_direct_probe)(process)
        finally:
            process.stdout.close()
            process.stderr.close()
    require(process.returncode in success, "ROUTE_COMMAND_STOP")
    if process.returncode == 1:
        require(argv == listener_argv() and not data, "ROUTE_LISTENER_FAILURE_OUTPUT")
        require(not stderr_seen, "ROUTE_LISTENER_DIAGNOSTIC")
    return bytes(data)


def listener_argv():
    return [str(LSOF), "-nP", f"-iTCP:{PORT}", "-sTCP:LISTEN", "-t"]


def listener():
    raw = command(listener_argv(), child_environment(), cap=16384, timeout=5, success=(0, 1))
    require(isinstance(raw, (bytes, bytearray)), "ROUTE_LISTENER_SHAPE")
    if not raw:
        return set()
    require(raw.endswith(b"\n"), "ROUTE_LISTENER_SHAPE")
    rows = raw[:-1].split(b"\n")
    require(all(re.fullmatch(rb"[1-9][0-9]{0,9}", row) for row in rows), "ROUTE_LISTENER_SHAPE")
    pids = [int(row) for row in rows]
    require(
        all(pid <= 2147483647 for pid in pids) and len(set(pids)) == len(pids),
        "ROUTE_LISTENER_SHAPE",
    )
    return set(pids)


def preflight(pins, env):
    for path, digest in NATIVE_PINS.items():
        fixed_file(Path(path), digest, cap=16777216)
    require(sha(Path(sys.executable).resolve().read_bytes()) == PYTHON_SHA, "ROUTE_PYTHON_PIN")
    for setting in (
        "auth/impersonate_service_account",
        "auth/credential_file_override",
        "auth/access_token_file",
        "proxy/type",
        "proxy/address",
        "proxy/port",
    ):
        raw = (
            command([str(SDK / "bin/gcloud"), "config", "get-value", setting], env, cap=1024)
            .decode()
            .strip()
        )
        require(raw in {"", "(unset)"}, "ROUTE_AUTH_CONFIG")
    active = command(
        [
            str(SDK / "bin/gcloud"),
            "auth",
            "list",
            "--filter=status:ACTIVE",
            "--format=value(account)",
        ],
        env,
        cap=1024,
    )
    require(active.decode().strip() == ADMIN, "ROUTE_ACTIVE_ACCOUNT")
    flags = ["--project=" + PROJECT, "--account=" + ADMIN, "--format=json"]
    profile = json.loads(
        command([str(SDK / "bin/gcloud"), "compute", "os-login", "describe-profile", *flags], env)
    )
    require(profile == pins["profile"], "ROUTE_PROFILE_DRIFT")
    vm = json.loads(
        command(
            [
                str(SDK / "bin/gcloud"),
                "compute",
                "instances",
                "describe",
                VM,
                "--zone=" + ZONE,
                *flags,
            ],
            env,
        )
    )
    metadata = {x["key"]: x["value"] for x in vm["metadata"]["items"]}
    require(len(metadata) == len(vm["metadata"]["items"]), "ROUTE_VM_METADATA_AMBIGUOUS")
    require(
        str(vm["id"]) == pins["instance_id"]
        and vm["name"] == VM
        and vm["status"] == "RUNNING"
        and metadata.get("enable-oslogin", "").upper() == "TRUE"
        and [x["email"] for x in vm["serviceAccounts"]] == [WORKER],
        "ROUTE_VM_DRIFT",
    )


def store(root, name, value):
    raw = canonical(value)
    require(len(raw) <= 16384, "ROUTE_RECEIPT_BOUND")
    descriptor = os.open(root / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(descriptor, "wb", closefd=False) as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(descriptor)
    finally:
        os.close(descriptor)
    descriptor = os.open(root, os.O_RDONLY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def source_identity(env):
    repo = Path(__file__).resolve().parents[1]
    fixed_file(Path(sys.executable).resolve(), PYTHON_SHA, cap=33554432)
    prefix = ["/usr/bin/git", "-C", str(repo)]
    require(
        command(prefix + ["status", "--porcelain", "--untracked-files=no"], env) == b"",
        "ROUTE_SOURCE_DIRTY",
    )
    head = command(prefix + ["rev-parse", "HEAD"], env).decode().strip()
    require(re.fullmatch(r"[0-9a-f]{40}", head), "ROUTE_SOURCE_HEAD")
    raw = command(prefix + ["show", head + ":scripts/tagging_systemwide_iap_route_once.py"], env)
    require(raw == fixed_file(Path(__file__)), "ROUTE_SOURCE_BYTES")
    return {"head": head, "helper_sha256": sha(raw)}


def run_route():
    require(_CLI_ACTIVE, "ROUTE_EXECUTABLE_ENTRY_REQUIRED")
    began, process, ready = time.monotonic(), None, False
    root = ARTIFACTS / ("mfdata-t8-owned-iap-route-" + uuid.uuid4().hex)
    info = ARTIFACTS.lstat()
    require(
        not ARTIFACTS.is_symlink() and info.st_uid == os.getuid() and not info.st_mode & 0o022,
        "ROUTE_OUTPUT_PARENT",
    )
    root.mkdir(mode=0o700)
    stage = "local-pins"
    try:
        pins, env = local_pins(), child_environment()
        source = source_identity(env)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", PORT))
        store(
            root,
            "INTENT.private.json",
            {
                "scope": "ONE_READ_ONLY_FIXED_TLS_FORWARD",
                "attempt": 1,
                "source": source,
                "pins_sha256": sha(canonical(pins)),
                "lifetime_seconds": LIFETIME,
            },
        )
        stage = "native-preflight"
        preflight(pins, env)
        require(
            local_pins() == pins
            and source_identity(env) == source
            and time.monotonic() - began < LIFETIME - 45,
            "ROUTE_PRESTART_DRIFT",
        )
        stage = "ssh-start"
        argv = ssh_argv(pins)
        process = subprocess.Popen(
            argv,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        deadline = min(began + LIFETIME, time.monotonic() + 45)
        while True:
            require(
                not unreaped_child_exited(process) and time.monotonic() < deadline,
                "ROUTE_START_STOP",
            )
            owners = listener()
            if owners:
                require(owners == {process.pid}, "ROUTE_FOREIGN_LISTENER")
                ready = True
                break
            time.sleep(0.1)
        store(
            root,
            "READY.private.json",
            {
                "helper_pid": os.getpid(),
                "ssh_pid": process.pid,
                "socket_port": PORT,
                "command_sha256": sha(" ".join(argv).encode()),
                "capture_authorized": False,
            },
        )
        print("PRIVATE_READ_ONLY_ROUTE_READY", flush=True)
        stage = "route-lifetime"
        while time.monotonic() - began < LIFETIME:
            require(
                not unreaped_child_exited(process) and listener() == {process.pid},
                "ROUTE_DISCONNECTED",
            )
            time.sleep(1)
    except BaseException as error:
        reason = str(error)
        store(
            root,
            "STOP.private.json",
            {
                "stage": stage,
                "retry_permitted": False,
                "reason": reason
                if re.fullmatch(r"ROUTE_[A-Z_]+", reason)
                else "ROUTE_UNCLASSIFIED_STOP",
            },
        )
        raise
    finally:
        if __name__ == "__main__":
            signal.setitimer(
                signal.ITIMER_REAL, 0
            )  # Do not interrupt owned cleanup with our timer.
        if process is not None:
            stop_process(process)
        store(
            root,
            "CLOSED.private.json",
            {
                "stage": stage,
                "ready_observed": ready,
                "owned_child_reaped": process is not None,
                "retry_permitted": False,
                "capture_authorized": False,
            },
        )
    return root


def main(argv=None):
    global _CLI_ACTIVE
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-read-only-route", action="store_true")
    args = parser.parse_args(argv)
    if not args.start_read_only_route:
        print("ROUTE_DEFAULT_NO_CALL")
        return 0
    if __name__ != "__main__" or not (sys.flags.isolated and sys.flags.no_site):
        print("STOP_ROUTE_EXECUTABLE_ENTRY_REQUIRED")
        return 1
    require(signal.getsignal(signal.SIGCHLD) == signal.SIG_DFL, "ROUTE_CHILD_REAPER_CONFIG")
    _route_observer_ready()
    _CLI_ACTIVE = True

    def interrupt(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGINT, interrupt)
    signal.signal(signal.SIGALRM, interrupt)
    signal.setitimer(signal.ITIMER_REAL, LIFETIME)
    try:
        run_route()
        print("PRIVATE_ROUTE_CLOSED")
        return 0
    except BaseException:
        print("STOP_ROUTE_INSPECT_ONLY")
        return 1
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        _CLI_ACTIVE = False


if __name__ == "__main__":
    raise SystemExit(main())
