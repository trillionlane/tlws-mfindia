"""Capture-created private API proxy; never starts SSH or adopts an API listener."""

import os
from pathlib import Path
import re
import shlex
import signal
import socket
import subprocess
import time
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
import tagging_systemwide_production_adapters as n
import tagging_systemwide_iap_route_once as route
from mfdataindia.tagging import run_authority as a
from mfdataindia.tagging import systemwide_runtime as r

ROUTE_HELPER = Path(__file__).with_name("tagging_systemwide_iap_route_once.py")
ROUTE_HELPER_SHA = "d00b72cbc60042ea8461c84f7e1b1d21a51b4b781dfc114499cdc012230ad003"
API_PORT = 18085
SOCKS_PORT = 1085
SDK_PINS = {
    "lib/surface/run/services/proxy.py": "a00ebe75af62950a9321c8c6e24f3f51a2b7dfb7442eabc615377c1562857b4f",
    "lib/googlecloudsdk/command_lib/run/proxy.py": "840e697e633d834119f411b9d6461b439580adeba6af7a200434870382f0ba14",
    "lib/googlecloudsdk/command_lib/util/anthos/binary_operations.py": "6f40890773292ff6f7feb0000a2e88cb4d45e2b6acec1c43f1146eb5fd8485bd",
    "bin/cloud-run-proxy": "0ad1f37ad1950cb6965146c544d39c1d4bca23c86b39ff7852392afb437ca0c6",
    "bin/cloud-sql-proxy": n.PROXY_SHA,
}
CURL_SHA = "5ab042572ea0e068644e3b8f9e8dd1ad197bfcf33d199316615b46ddc4390a41"
PYTHON_HASHES = {
    "55ac11267b0d0add99bc7618c16cc9a4670c5e08355d4e6507205846029ee22c",
    "179301dcb41ea78accc3fa0048a7e6f6710d891945a751a34addd622020c1818",
}


def native_files():
    for relative, digest in SDK_PINS.items():
        n.pinned(n.SDK.parent / relative, digest)
    n.pinned(ROUTE_HELPER, ROUTE_HELPER_SHA)
    n.pinned(Path("/usr/bin/curl"), CURL_SHA)


def listener(port):
    r.require(port in {API_PORT, SOCKS_PORT}, "CAPTURE_PORT_SCOPE")
    value = n.bounded_process(
        ["/usr/sbin/lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fp"], 16384, 5
    )
    r.require(value.returncode in (0, 1), "CAPTURE_LISTENER_UNKNOWN")
    lines = value.stdout.decode().splitlines()
    r.require(all(re.fullmatch(r"p[1-9][0-9]*", line) for line in lines), "CAPTURE_LISTENER_SHAPE")
    return {int(line[1:]) for line in lines} if value.returncode == 0 else set()


def route_proof():
    """Discover existing fixed native IAP provenance, never accept a supplied PID."""
    owners = listener(SOCKS_PORT)
    r.require(len(owners) == 1, "CAPTURE_EXISTING_IAP_UNPROVED")
    n.pinned(ROUTE_HELPER, ROUTE_HELPER_SHA)
    expected_ssh = route.expected_ssh_command()
    leaf = pid = next(iter(owners))
    for _ in range(16):
        raw = (
            n.command(
                ["/bin/ps", "-ww", "-p", str(pid), "-o", "uid=", "-o", "ppid=", "-o", "command="],
                4096,
            )
            .decode()
            .strip()
        )
        fields = raw.split(None, 2)
        r.require(
            len(fields) == 3 and fields[0] == str(os.getuid()) and fields[1].isdigit(),
            "CAPTURE_IAP_OWNER",
        )
        if pid == leaf:
            r.require(fields[2] == expected_ssh, "CAPTURE_SSH_COMMAND")
        argv = shlex.split(fields[2])
        if len(argv) == 5 and argv[1:] == [
            "-I",
            "-S",
            str(ROUTE_HELPER),
            "--start-read-only-route",
        ]:
            executable = Path(argv[0])
            r.require(
                executable.is_absolute()
                and executable.is_file()
                and r.sha(executable.read_bytes()) in PYTHON_HASHES,
                "CAPTURE_IAP_SOURCE",
            )
            return {
                "root_pid": pid,
                "socket_pid": leaf,
                "uid": os.getuid(),
                "source_sha256": ROUTE_HELPER_SHA,
                "ssh_command_sha256": r.sha(expected_ssh.encode()),
                "command_sha256": r.sha(fields[2].encode()),
            }
        pid = int(fields[1])
        r.require(pid > 1, "CAPTURE_EXISTING_IAP_UNPROVED")
    raise ValueError("CAPTURE_IAP_DEPTH")


def serving():
    value = r.decode(
        n.command(
            [
                str(n.SDK / "gcloud"),
                "run",
                "services",
                "describe",
                n.SERVICE,
                "--region=asia-south1",
                "--project=trillionlane-dev",
                "--account=" + n.ADMIN,
                "--format=json",
            ]
        )
    )
    metadata, status = value["metadata"], value["status"]
    revision, traffic = status["latestReadyRevisionName"], status["traffic"]
    r.require(
        type(metadata["uid"]) is str
        and 0 < len(metadata["uid"]) <= 128
        and status["url"] == n.API_ORIGIN
        and type(revision) is str
        and re.fullmatch(re.escape(n.SERVICE) + r"-[a-z0-9-]{1,100}", revision),
        "CAPTURE_SERVING_IDENTITY",
    )
    r.require(
        type(traffic) is list
        and len(traffic) == 1
        and type(traffic[0]["percent"]) is int
        and traffic[0]["percent"] == 100
        and traffic[0]["revisionName"] == revision,
        "CAPTURE_SERVING_SPLIT",
    )
    return {
        "service_uid": metadata["uid"],
        "origin": status["url"],
        "revision": revision,
        "traffic": traffic,
    }


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class CaptureBridge:
    def __init__(self):
        self.process, self.leaf, self.route, self.serving = None, None, None, None
        self.opener = build_opener(ProxyHandler({}), NoRedirect())
        self.controls = None

    def __enter__(self):
        native_files()
        # Bind-check only; no request to or signalling of ambient8085/8086/18085.
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", API_PORT))
            except OSError:
                raise ValueError("CAPTURE_PORT_OCCUPIED") from None
        self.route = route_proof()
        n.account(n.ADMIN)
        self.serving = serving()
        env = {k: os.environ[k] for k in ("HOME",) if k in os.environ}
        env.update(
            PATH=str(n.SDK) + ":/usr/bin:/bin",
            HTTPS_PROXY=f"socks5://127.0.0.1:{SOCKS_PORT}",
            NO_PROXY="localhost,127.0.0.1",
            CLOUDSDK_PROXY_TYPE="socks5",
            CLOUDSDK_PROXY_ADDRESS="127.0.0.1",
            CLOUDSDK_PROXY_PORT=str(SOCKS_PORT),
            CLOUDSDK_CORE_DISABLE_FILE_LOGGING="1",
            CLOUDSDK_COMPONENT_MANAGER_DISABLE_UPDATE_CHECK="1",
            CLOUDSDK_CORE_DISABLE_PROMPTS="1",
        )
        argv = [
            str(n.SDK / "gcloud"),
            "run",
            "services",
            "proxy",
            n.SERVICE,
            "--port=" + str(API_PORT),
            "--region=asia-south1",
            "--project=trillionlane-dev",
            "--account=" + n.ADMIN,
            "--quiet",
        ]
        self.process = subprocess.Popen(
            argv,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            deadline = time.monotonic() + 30
            while True:
                r.require(
                    self.process.poll() is None and time.monotonic() < deadline,
                    "CAPTURE_BRIDGE_START_STOP",
                )
                owners = listener(API_PORT)
                if owners:
                    r.require(len(owners) == 1, "CAPTURE_BRIDGE_OWNER")
                    self.leaf = next(iter(owners))
                    self.verify()
                    break
                time.sleep(0.1)
            self.controls = self.control_checks()
            return self
        except BaseException:
            self.__exit__(None, None, None)
            raise

    def __exit__(self, *_):
        if self.process is not None:
            try:
                os.killpg(self.process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                self.process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            self.process.wait(timeout=3)
            self.process = None

    def verify(self):
        r.require(
            self.process is not None
            and self.process.poll() is None
            and listener(API_PORT) == {self.leaf},
            "CAPTURE_BRIDGE_REPLACED",
        )
        pairs = [
            tuple(map(int, line.split()))
            for line in n.command(["/bin/ps", "-axo", "pid=,ppid="], 1048576).decode().splitlines()
            if len(line.split()) == 2
        ]
        descendants = {self.process.pid}
        for _ in range(16):
            extended = descendants | {pid for pid, parent in pairs if parent in descendants}
            if extended == descendants:
                break
            descendants = extended
        r.require(
            self.leaf in descendants and route_proof() == self.route, "CAPTURE_EXCLUSIVE_BRIDGE"
        )

    def get(self, path, params, *, max_bytes, timeout):
        self.verify()
        r.require(
            path in (*a.ROUTES, "/api/health")
            and max_bytes == 2_000_000
            and timeout == 30
            and (
                (path != a.ROUTES[2] and params == {})
                or (
                    params.get("limit") == 50
                    and set(params) <= {"limit", "cursor"}
                    and (
                        "cursor" not in params
                        or type(params["cursor"]) is str
                        and 0 < len(params["cursor"]) <= 4096
                    )
                )
            ),
            "CAPTURE_GET_SCOPE",
        )
        url = f"http://127.0.0.1:{API_PORT}" + path + ("?" + urlencode(params) if params else "")
        with self.opener.open(
            Request(url, headers={"Accept": "application/json"}, method="GET"), timeout=timeout
        ) as response:
            r.require(response.status == 200 and response.url == url, "CAPTURE_AUTHENTICATED_GET")
            raw = response.read(max_bytes + 1)
        r.require(len(raw) <= max_bytes, "CAPTURE_GET_BOUND")
        self.verify()
        return raw

    def control_checks(self):
        health = r.decode(self.get("/api/health", {}, max_bytes=2_000_000, timeout=30))
        r.require(health.get("ok") is True, "CAPTURE_AUTH_CONTROL")
        statuses = {}
        for path in a.ROUTES[:2]:
            self.get(path, {}, max_bytes=2_000_000, timeout=30)
            # True negative bypasses the auth-injecting localhost proxy entirely.
            argv = [
                "/usr/bin/curl",
                "--disable",
                "--silent",
                "--show-error",
                "--include",
                "--socks5-hostname",
                f"127.0.0.1:{SOCKS_PORT}",
                "--noproxy",
                "",
                "--max-time",
                "15",
                n.API_ORIGIN + path,
            ]
            value = n.bounded_process(argv, 2_000_000, 20)
            r.require(value.returncode == 0, "CAPTURE_NOAUTH_ROUTE_INCONCLUSIVE")
            first = value.stdout.split(b"\r\n", 1)[0]
            match = re.fullmatch(rb"HTTP/(?:1\.[01]|2|3) (401|403)(?: [^\r\n]{0,128})?", first)
            r.require(match is not None, "CAPTURE_UNAUTHENTICATED_CONTROL")
            statuses[path] = int(match.group(1))
        self.verify()
        return {
            "authenticated": True,
            "unauthenticated_status": statuses,
            "transport": "DIRECT_TLS_OVER_VERIFIED_IAP_NOT_AUTH_PROXY",
        }

    def attest(self):
        self.verify()
        r.require(serving() == self.serving, "CAPTURE_SERVING_DRIFT")
        return {
            "operator": n.ADMIN,
            "origin": n.API_ORIGIN,
            "serving": self.serving,
            "bridge_pid": self.process.pid,
            "socket_pid": self.leaf,
            "owned_for_capture": True,
            "controls": self.controls,
        }
