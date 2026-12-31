"""Capture-owned fixed TLS GET client; no SOCKS or authenticated local listener."""

import http.client
import os
from pathlib import Path
import re
import shlex
import socket
import ssl
import time
import tagging_systemwide_production_adapters as n
import tagging_systemwide_iap_route_once as route
from mfdataindia.tagging import run_authority as a
from mfdataindia.tagging import systemwide_runtime as r

ROUTE_HELPER = Path(__file__).with_name("tagging_systemwide_iap_route_once.py")
ROUTE_HELPER_SHA = "2cb528fb0fb6722ccfd85312bdc544be7edaae58195a144bb2fa8757c492eaa7"
FORWARD_PORT = 1086
API_HOST = "tlws-mf-data-dev-kazxufb4wa-el.a.run.app"
PYTHON_HASHES = {route.PYTHON_SHA}
BRIDGE_NATIVE_PINS = {
    "lib/surface/auth/print_identity_token.py": "d0e119298930d2d449198c5962bf144ae4e7c51f3d36579bd1904242acc0088d",
    "lib/surface/run/services/describe.py": "7976c64b1992d42082900f2081b364e35024d5ae07951570aa2a79eccfa5d1be",
}


def native_files():
    n.pinned(ROUTE_HELPER, ROUTE_HELPER_SHA)
    for path, digest in route.NATIVE_PINS.items():
        n.pinned(Path(path), digest)
    for path, digest in BRIDGE_NATIVE_PINS.items():
        n.pinned(n.SDK.parent / path, digest)
    r.require(
        n.API_ORIGIN == "https://" + API_HOST and route.API_HOST == API_HOST, "CAPTURE_FIXED_ORIGIN"
    )


def management(argv, cap=65536):
    # No proxy environment/properties: management/token traffic never enters L.
    return route.command(argv, route.child_environment(), cap=cap, timeout=30)


def account():
    for setting in (
        "auth/impersonate_service_account",
        "auth/credential_file_override",
        "auth/access_token_file",
        "proxy/type",
        "proxy/address",
        "proxy/port",
        "api_endpoint_overrides/run",
    ):
        value = (
            management([str(n.SDK / "gcloud"), "config", "get-value", setting], 1024)
            .decode()
            .strip()
        )
        r.require(value in {"", "(unset)"}, "CAPTURE_DIRECT_MANAGEMENT_CONFIG")
    raw = management(
        [
            str(n.SDK / "gcloud"),
            "auth",
            "list",
            "--filter=status:ACTIVE",
            "--format=value(account)",
        ],
        1024,
    )
    r.require(raw.decode().strip() == n.ADMIN, "CAPTURE_NATIVE_ADMIN")


def listener(port):
    r.require(port == FORWARD_PORT == route.PORT, "CAPTURE_PORT_SCOPE")
    return route.listener()


def route_proof():
    """Discover existing fixed native IAP provenance, never accept a supplied PID."""
    owners = listener(FORWARD_PORT)
    r.require(len(owners) == 1, "CAPTURE_EXISTING_IAP_UNPROVED")
    n.pinned(ROUTE_HELPER, ROUTE_HELPER_SHA)
    expected_ssh = route.expected_ssh_command()
    leaf = pid = next(iter(owners))
    for _ in range(16):
        raw = (
            management(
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
        management(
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
    r.require(type(traffic) is list and 0 < len(traffic) <= 100, "CAPTURE_SERVING_SPLIT")
    defaults, tags = 0, set()
    for row in traffic:
        r.require(type(row) is dict, "CAPTURE_SERVING_SPLIT")
        if "tag" not in row:
            defaults += 1
            r.require(
                set(row) <= {"percent", "revisionName", "latestRevision"}
                and type(row.get("percent")) is int
                and row["percent"] == 100
                and row.get("revisionName") == revision
                and ("latestRevision" not in row or row["latestRevision"] is True),
                "CAPTURE_SERVING_SPLIT",
            )
        else:
            tag, target, url = row.get("tag"), row.get("revisionName"), row.get("url")
            r.require(
                set(row) == {"tag", "revisionName", "url"}
                and type(tag) is str
                and re.fullmatch(r"[a-z][a-z0-9-]{0,62}", tag)
                and tag not in tags
                and type(target) is str
                and target != revision
                and re.fullmatch(re.escape(n.SERVICE) + r"-[a-z0-9-]{1,100}", target)
                and type(url) is str
                and url == "https://" + tag + "---" + n.API_ORIGIN.removeprefix("https://"),
                "CAPTURE_SERVING_SPLIT",
            )
            tags.add(tag)
    r.require(defaults == 1, "CAPTURE_SERVING_SPLIT")
    return {
        "service_uid": metadata["uid"],
        "origin": status["url"],
        "revision": revision,
        "traffic": traffic,
    }


BRIDGE_SUBSTAGES = frozenset(
    {"native-files", "route-proof", "account", "serving", "token", "tls-context", "controls"}
)


class CaptureBridge:
    """No local authenticated listener: each GET owns a fixed TLS connection."""

    def __init__(self):
        self.route = self.serving = self.controls = None
        self._token = None
        self._started = 0
        self.context = None
        self.substage = "native-files"

    def __enter__(self):
        native_files()
        self.substage = "route-proof"
        self.route = route_proof()
        self.substage = "account"
        account()
        self.substage = "serving"
        self.serving = serving()
        self.substage = "token"
        raw = management(
            [
                str(n.SDK / "gcloud"),
                "auth",
                "print-identity-token",
                "--account=" + n.ADMIN,
                "--project=trillionlane-dev",
                "--quiet",
            ],
            8192,
        )
        try:
            token = raw.decode("ascii").strip()
            r.require(
                len(token) <= 8192
                and re.fullmatch(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", token),
                "CAPTURE_NATIVE_TOKEN_SHAPE",
            )
            self._token = token
            self._started = time.monotonic()
            self.substage = "tls-context"
            self.context = ssl.create_default_context()
            r.require(
                self.context.check_hostname and self.context.verify_mode == ssl.CERT_REQUIRED,
                "CAPTURE_TLS_CONTEXT",
            )
            self.substage = "controls"
            self.controls = self.control_checks()
            return self
        except BaseException:
            self.__exit__(None, None, None)
        finally:
            del raw
        raise ValueError("CAPTURE_PRIVATE_TOKEN_OR_TLS_STOP")

    def __exit__(self, *_):
        self._token = None

    def verify(self):
        r.require(
            self.route is not None and route_proof() == self.route, "CAPTURE_FIXED_FORWARD_DRIFT"
        )
        r.require(
            self._token is not None and time.monotonic() - self._started < 1800,
            "CAPTURE_CONTEXT_EXPIRED",
        )

    def _request(self, path, params, *, authenticated):
        try:
            result = self._fixed_tls_request(path, params, authenticated=authenticated)
        except BaseException:
            pass
        else:
            return result
        # Raise outside the handler: discard even hidden token-bearing context.
        raise ValueError("CAPTURE_FIXED_TLS_REQUEST_STOP")

    def _fixed_tls_request(self, path, params, *, authenticated):
        self.verify()
        r.require(
            path in (*a.ROUTES, "/api/health")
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
        from urllib.parse import urlencode

        target = path + ("?" + urlencode(params) if params else "")
        connection = raw = tls = None
        deadline = time.monotonic() + 30
        try:
            raw = socket.create_connection(("127.0.0.1", FORWARD_PORT), timeout=30)
            r.require(raw.getpeername() == ("127.0.0.1", FORWARD_PORT), "CAPTURE_TLS_FORWARD_PEER")
            raw.settimeout(max(0.01, deadline - time.monotonic()))
            tls = self.context.wrap_socket(raw, server_hostname=API_HOST)
            r.require(
                tls.getpeername() == ("127.0.0.1", FORWARD_PORT)
                and tls.getpeercert()
                and self.context.check_hostname
                and self.context.verify_mode == ssl.CERT_REQUIRED,
                "CAPTURE_TLS_REMOTE_IDENTITY",
            )
            connection = http.client.HTTPSConnection(
                API_HOST, 443, timeout=30, context=self.context
            )
            connection.sock, connection.auto_open = tls, 0  # Never reconnect directly or retry.
            headers = {"Host": API_HOST, "Accept": "application/json"}
            if authenticated:
                headers["Authorization"] = "Bearer " + self._token
            r.require(time.monotonic() < deadline, "CAPTURE_RESPONSE_TIMEOUT")
            tls.settimeout(max(0.01, deadline - time.monotonic()))
            connection.request("GET", target, headers=headers)
            r.require(time.monotonic() < deadline, "CAPTURE_RESPONSE_TIMEOUT")
            tls.settimeout(max(0.01, deadline - time.monotonic()))
            response = connection.getresponse()
            body = bytearray()
            while True:
                r.require(time.monotonic() < deadline, "CAPTURE_RESPONSE_TIMEOUT")
                tls.settimeout(max(0.01, deadline - time.monotonic()))
                chunk = response.read(min(65536, 2_000_001 - len(body)))
                body.extend(chunk)
                r.require(len(body) <= 2_000_000, "CAPTURE_GET_BOUND")
                if not chunk or response.isclosed():
                    break
            self.verify()
            r.require(
                response.status in ({200} if authenticated else {401, 403}), "CAPTURE_AUTH_CONTROL"
            )
            return response.status, bytes(body)
        except BaseException:
            # Never propagate a token/header/body-bearing native exception.
            raise ValueError("CAPTURE_FIXED_TLS_REQUEST_STOP") from None
        finally:
            if connection is not None:
                connection.close()
            if tls is not None:
                tls.close()
            if raw is not None:
                raw.close()

    def get(self, path, params, *, max_bytes, timeout):
        r.require(max_bytes == 2_000_000 and timeout == 30, "CAPTURE_GET_BOUND")
        return self._request(path, params, authenticated=True)[1]

    def control_checks(self):
        health = r.decode(self.get("/api/health", {}, max_bytes=2_000_000, timeout=30))
        r.require(health.get("ok") is True, "CAPTURE_AUTH_CONTROL")
        statuses = {}
        for path in a.ROUTES[:2]:
            self.get(path, {}, max_bytes=2_000_000, timeout=30)
            statuses[path] = self._request(path, {}, authenticated=False)[0]
        return {
            "authenticated": True,
            "unauthenticated_status": statuses,
            "transport": "EXCLUSIVE_TLS_FIXED_FORWARD_NO_AUTH_LISTENER",
        }

    def attest(self):
        self.verify()
        r.require(serving() == self.serving, "CAPTURE_SERVING_DRIFT")
        return {
            "operator": n.ADMIN,
            "origin": n.API_ORIGIN,
            "serving": self.serving,
            "owned_tls_client": True,
            "forward_proof": self.route,
            "controls": self.controls,
        }
