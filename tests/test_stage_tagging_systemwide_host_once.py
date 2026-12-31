"""Provider-free host identity, one-shot stage, private retention/cleanup faults."""

from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
import io
import os
import subprocess
import sys
import pytest
import stage_tagging_systemwide_host_once as host
from mfdataindia.tagging import systemwide_runtime as r
import requests
import stage_tagging_systemwide_private_dev as stage_protocol
from mfdataindia.enrichment import factsheet_tagging_batch_worker as worker_module
from mfdataindia.enrichment import factsheet_vertex_dev as dev_module
from mfdataindia.tagging import run_authority as authority_module


@pytest.fixture(autouse=True)
def provider_free_product_injection(monkeypatch):
    # Pure local transport tests only. An imported production entry cannot activate.
    for name, module in (
        ("requests", requests),
        ("stage", stage_protocol),
        ("worker", worker_module),
        ("dev", dev_module),
        ("a", authority_module),
        ("r", r),
    ):
        monkeypatch.setattr(host, name, module)
    monkeypatch.setattr(host, "_CLI_READY", True)


NOW = datetime(2026, 12, 31, 12, 0, tzinfo=timezone.utc)


class Response:
    status_code = 200
    headers = {"Metadata-Flavor": "Google"}

    def __init__(self, raw):
        class Raw(io.BytesIO):
            def read(self, n=-1, **kwargs):
                return super().read(n)

        self.raw = Raw(raw)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass


class HTTP:
    def __init__(self, p, raw, output, fault=None):
        self.p, self.raw, self.output, self.fault = p, raw, output, fault
        self.calls, self.closed, self.created = [], False, False

    def close(self):
        self.closed = True

    def get(self, url, **kw):
        assert (self.output / "STAGE_INTENT.json").exists()
        assert kw["allow_redirects"] is False and kw["stream"] is True
        self.calls.append(("GET", url, kw))
        if url.startswith(host.METADATA):
            assert kw["headers"] == {"Metadata-Flavor": "Google"} and kw["timeout"] == (2, 3)
            suffix = url[len(host.METADATA) :]
            values = {
                "id": self.p["instance_id"],
                "name": host.HOST,
                "zone": host.ZONE,
                "service-accounts/default/email": host.IDENTITY,
            }
            if suffix == "service-accounts/default/token":
                if self.fault == "token_timeout":
                    raise TimeoutError("synthetic private error")
                return Response(
                    r.canonical(
                        dict(access_token="synthetic", expires_in=3600, token_type="Bearer")
                    )
                )
            if self.fault == "identity" and suffix.endswith("/email"):
                return Response(b"admin@trillionlane.in")
            if self.fault == "host" and suffix == "id":
                return Response(b"99999")
            return Response(values[suffix].encode())
        assert (
            self.created
            and url
            == "https://storage.googleapis.com/storage/v1/b/tlws_mf_data_source/o/"
            + host.quote(self.p["name"], safe="")
        )
        assert kw["params"]["generation"] == "123" and kw["headers"] == {
            "Authorization": "Bearer synthetic"
        }
        if kw["params"].get("alt") == "media":
            if self.fault == "media":
                return Response(b"X" * len(self.raw))
            return Response(self.raw)
        value = self.meta()
        if self.fault == "generation":
            value["generation"] = "999"
        if self.fault == "hold":
            value["temporaryHold"] = False
        return Response(r.canonical(value))

    def meta(self):
        return dict(
            bucket="tlws_mf_data_source",
            name=self.p["name"],
            generation="123",
            size=str(len(self.raw)),
            temporaryHold=True,
            crc32c=host.worker.crc32c(self.raw),
        )

    def post(self, url, **kw):
        self.calls.append(("POST", url, kw))
        assert url == "https://storage.googleapis.com/upload/storage/v1/b/tlws_mf_data_source/o"
        assert (
            kw["params"] == {"uploadType": "multipart", "ifGenerationMatch": "0"}
            and kw["allow_redirects"] is False
            and self.raw in kw["data"]
        )
        assert b'"temporaryHold":true' in kw["data"]
        self.created = True
        if self.fault == "create_timeout":
            raise TimeoutError("possibly submitted")
        value = self.meta()
        if self.fault == "crc":
            value["crc32c"] = host.worker.crc32c(b"X" * len(self.raw))
        if self.fault == "ack_size":
            value["size"] = "1"
        return Response(r.canonical(value))


def setup(monkeypatch, tmp_path, fault=None):
    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    output = root / "receipts"
    output.mkdir(mode=0o700)
    raw = b'{"private":"synthetic exact pack"}'
    pack = root / "RUN_INPUTS.private.json"
    pack.write_bytes(raw)
    pack.chmod(0o600)
    p = dict(
        host=host.HOST,
        zone=host.ZONE,
        instance_id="12345",
        identity=host.IDENTITY,
        source_pins=host.source_pins(),
        operation_id="t8-host-synthetic",
        bucket="tlws_mf_data_source",
        prefix="private/t8-host-synthetic/",
        name="private/t8-host-synthetic/inputs/RUN_INPUTS.private.json",
        size=len(raw),
        sha256=r.sha(raw),
        ephemeral_transferred_copy=True,
        private_root=str(root),
        window_start="2026-12-31T11:59:00Z",
        window_end="2026-12-31T12:20:00Z",
        host_trust=dict(
            receipt_sha256="8" * 64,
            host_id="12345",
            attached_identity=host.IDENTITY,
            owner_accepted_shared_metadata_exposure=True,
            effective_exact_object_scope_verified=True,
            transfer_and_installed_source_qualified=True,
            valid_until="2026-12-31T12:20:00Z",
        ),
        transport={
            "host_id": "12345",
            "attached_identity": host.IDENTITY,
            "source": "reviewed-host-stage",
        },
    )
    monkeypatch.setattr(host, "ENROLLED_HOST_PROFILE", p)
    monkeypatch.setattr(host.stage, "ENROLLED_STAGE", None)
    monkeypatch.setattr(host.stage, "ENROLLED_AUTHENTICATE", None)
    http = HTTP(p, raw, output, fault)
    monkeypatch.setattr(host, "session", lambda: http)
    events = []

    @contextmanager
    def wall(seconds, context):
        assert seconds == 300
        events.append("wall")
        yield

    monkeypatch.setattr(host.dev, "process_wall", wall)
    return p, pack, output, http, events


def run(pack, output):
    return host.run(pack, output, {}, now=lambda: NOW, monotonic=lambda: 0)


def test_host_stage_exact_held_object_with_cleanup_pending(monkeypatch, tmp_path):
    p, pack, output, http, events = setup(monkeypatch, tmp_path)
    result = run(pack, output)
    assert (
        result["state"] == "STAGED_PRIVATE_PACK_CLEANUP_PENDING"
        and not result["publication_permitted"]
    )
    assert pack.exists() and (output / "HOST_STAGE_RECEIPT.json").exists()
    assert result["local_cleanup"] == "PENDING_EXCLUSIVE_DIRECTORY_OWNERSHIP"
    assert result["local_ephemeral_copy_removed"] is False
    assert not (output / "HOST_COMPLETED.json").exists()
    assert http.closed and events == ["wall"]
    assert len([x for x in http.calls if x[0] == "POST"]) == 1
    assert len([x for x in http.calls if x[1].startswith(host.METADATA)]) == 5
    assert not any("list" in str(x[2].get("params", {})).lower() for x in http.calls)
    before = len(http.calls)
    with pytest.raises(ValueError, match="HOST_STAGE_SPENT"):
        run(pack, output)
    assert len(http.calls) == before
    assert host.stage.ENROLLED_STAGE is None and host.stage.ENROLLED_AUTHENTICATE is None


@pytest.mark.parametrize("fault", ["identity", "host", "token_timeout"])
def test_bad_native_identity_never_uploads_or_uses_admin_fallback(monkeypatch, tmp_path, fault):
    p, pack, output, http, _ = setup(monkeypatch, tmp_path, fault)
    with pytest.raises((ValueError, TimeoutError)):
        run(pack, output)
    assert not [x for x in http.calls if x[0] == "POST"]
    if fault in {"identity", "host"}:
        assert not [x for x in http.calls if x[1].endswith("/token")]
    assert pack.exists() and not (output / "HOST_STAGE_RECEIPT.json").exists()
    assert (output / "STAGE_INTENT.json").exists() and http.closed


@pytest.mark.parametrize(
    "fault", ["create_timeout", "crc", "ack_size", "generation", "media", "hold"]
)
def test_uncertain_or_inexact_submission_is_spent_with_private_evidence(
    monkeypatch, tmp_path, fault
):
    p, pack, output, http, _ = setup(monkeypatch, tmp_path, fault)
    with pytest.raises((ValueError, TimeoutError)):
        run(pack, output)
    assert len([x for x in http.calls if x[0] == "POST"]) == 1
    assert (
        pack.exists()
        and (output / "HOST_STOP.json").exists()
        and not (output / "HOST_STAGE_RECEIPT.json").exists()
    )
    before = len(http.calls)
    with pytest.raises(ValueError, match="HOST_STAGE_SPENT"):
        run(pack, output)
    assert len(http.calls) == before


@pytest.mark.parametrize(
    "fault", ["source", "size", "sha", "shared-trust", "effective-scope", "mode", "path", "window"]
)
def test_local_pin_or_shared_host_unknown_refuses_before_metadata(monkeypatch, tmp_path, fault):
    p, pack, output, http, _ = setup(monkeypatch, tmp_path)
    if fault == "source":
        p["source_pins"]["host_cli"] = "0" * 64
    elif fault == "size":
        p["size"] += 1
    elif fault == "sha":
        p["sha256"] = "0" * 64
    elif fault == "shared-trust":
        p["host_trust"]["owner_accepted_shared_metadata_exposure"] = False
    elif fault == "effective-scope":
        p["host_trust"]["effective_exact_object_scope_verified"] = False
    elif fault == "mode":
        pack.chmod(0o644)
    elif fault == "path":
        p["private_root"] = str(tmp_path)
    else:
        p["window_end"] = "2026-12-31T12:04:00Z"
    with pytest.raises(ValueError):
        run(pack, output)
    assert http.calls == [] and pack.exists() and not (output / "HOST_STAGE_RECEIPT.json").exists()


def test_credentials_environment_never_changes_attached_identity(monkeypatch, tmp_path):
    p, pack, output, http, _ = setup(monkeypatch, tmp_path)
    with pytest.raises(ValueError, match="HOST_CREDENTIAL_OVERRIDE"):
        host.run(
            pack,
            output,
            {"GOOGLE_APPLICATION_CREDENTIALS": "admin.json"},
            now=lambda: NOW,
            monotonic=lambda: 0,
        )
    assert http.calls == []


def test_no_unlink_even_when_private_directory_is_mode0700(monkeypatch, tmp_path):
    p, pack, output, http, _ = setup(monkeypatch, tmp_path)
    monkeypatch.setattr(
        Path, "unlink", lambda *args, **kwargs: pytest.fail("executor must not unlink")
    )
    result = run(pack, output)
    assert pack.exists() and (output / "STAGE_RECEIPT.json").exists()
    assert result["local_cleanup"] == "PENDING_EXCLUSIVE_DIRECTORY_OWNERSHIP"
    assert not (output / "HOST_COMPLETED.json").exists()


def test_real_host_cli_unarmed_and_no_caller_self_enrollment(tmp_path):
    repo = Path(__file__).resolve().parents[1]
    env = dict(
        os.environ,
        PYTHONPATH=str(repo / "src") + os.pathsep + str(repo / "scripts"),
        PYTHONDONTWRITEBYTECODE="1",
        ENROLLED_HOST_PROFILE="caller",
        HOST_TRUST_ACCEPTED="true",
    )
    result = subprocess.run(
        [
            sys.executable,
            "-I",
            "-S",
            str(repo / "scripts/stage_tagging_systemwide_host_once.py"),
            "--pack",
            str(tmp_path / "missing"),
            "--output",
            str(tmp_path),
        ],
        env=env,
        cwd=tmp_path,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert (
        result.returncode == 1
        and result.stdout == "STOP_HOST_STAGE_UNARMED\n"
        and result.stderr == ""
    )
    assert not list(tmp_path.iterdir())


def test_auth_failure_retains_fixed_phase_without_metadata_body(monkeypatch, tmp_path):
    p, pack, output, http, _ = setup(monkeypatch, tmp_path, "identity")
    with pytest.raises(ValueError, match="HOST_ATTACHED_IDENTITY"):
        run(pack, output)
    raw = (output / "HOST_STOP.json").read_bytes()
    assert r.decode(raw)["stage"] == "metadata:service-accounts/default/email"
    assert b"admin@" not in raw and b"synthetic-token" not in raw


def test_native_token_expiry_is_required_before_any_upload(monkeypatch, tmp_path):
    p, pack, output, http, _ = setup(monkeypatch, tmp_path)
    original = http.get

    def get(url, **kw):
        if url == host.METADATA + "service-accounts/default/token":
            assert (output / "STAGE_INTENT.json").exists()
            return Response(
                r.canonical(dict(access_token="synthetic", expires_in=1, token_type="Bearer"))
            )
        return original(url, **kw)

    monkeypatch.setattr(http, "get", get)
    with pytest.raises(ValueError, match="HOST_ATTACHED_TOKEN"):
        run(pack, output)
    assert not [x for x in http.calls if x[0] == "POST"]
    assert pack.exists() and not (output / "HOST_STAGE_RECEIPT.json").exists()


def test_path_replaced_after_remote_readback_is_never_unlinked(monkeypatch, tmp_path):
    p, pack, output, http, _ = setup(monkeypatch, tmp_path)
    original_get = http.get
    replacement_bytes = b"unrelated replacement must survive"

    def replace_during_readback(url, **kwargs):
        response = original_get(url, **kwargs)
        if not url.startswith(host.METADATA) and kwargs["params"].get("alt") == "media":
            replacement = pack.parent / "replacement.private"
            replacement.write_bytes(replacement_bytes)
            replacement.chmod(0o600)
            os.replace(replacement, pack)
        return response

    monkeypatch.setattr(http, "get", replace_during_readback)
    monkeypatch.setattr(
        Path, "unlink", lambda *args, **kwargs: pytest.fail("must not delete replacement")
    )
    result = run(pack, output)
    assert pack.read_bytes() == replacement_bytes
    assert result["local_ephemeral_copy_removed"] is False
    assert result["local_cleanup"] == "PENDING_EXCLUSIVE_DIRECTORY_OWNERSHIP"
    assert (output / "HOST_STAGE_RECEIPT.json").exists()
    assert not (output / "HOST_COMPLETED.json").exists()
    assert len([x for x in http.calls if x[0] == "POST"]) == 1


def bootstrap_fixture(monkeypatch, tmp_path):
    import hashlib

    root, dep = tmp_path / "source", tmp_path / "dependencies"
    root.mkdir(mode=0o700)
    dep.mkdir(mode=0o700)
    (root / "src").mkdir(mode=0o700)
    (root / "scripts").mkdir(mode=0o700)
    (root / "src" / "safe.py").write_text("VALUE = 1\n")
    (root / "scripts" / "safe_entry.py").write_text("VALUE = 2\n")
    (dep / "safe_dependency.py").write_text("VALUE = 3\n")
    monkeypatch.setattr(host, "_REPO", root)
    # This pure fingerprint fixture owns its path/mode; a hosted runner's actual
    # interpreter is not implicitly a production-trusted host installation.
    interpreter = tmp_path / "synthetic-python"
    interpreter.write_bytes(b"SYNTHETIC_FINGERPRINT_ONLY_NOT_EXECUTED")
    interpreter.chmod(0o500)
    monkeypatch.setattr(
        host, "sys", SimpleNamespace(executable=str(interpreter), base_prefix=sys.base_prefix)
    )
    profile = {
        "interpreter": str(interpreter),
        "interpreter_sha256": hashlib.sha256(interpreter.read_bytes()).hexdigest(),
        "source_root": str(root),
        "source_tree_sha256": host._tree_digest(
            (("src", root / "src"), ("scripts", root / "scripts"))
        ),
        "dependency_root": str(dep),
        "dependency_tree_sha256": host._tree_digest((("dependencies", dep),)),
    }
    return profile, root, dep


@pytest.mark.parametrize(
    "fault",
    [
        None,
        "interpreter",
        "interpreter-group-writable",
        "source",
        "dependency",
        "symlink",
        "mode",
        "bytecode",
        "root",
        "missing",
        "unknown-key",
    ],
)
def test_bootstrap_verifies_owned_fixed_roots_before_product_import(monkeypatch, tmp_path, fault):
    p, root, dep = bootstrap_fixture(monkeypatch, tmp_path)
    monkeypatch.setattr(host, "_CLI_READY", False)
    if fault == "interpreter":
        p["interpreter_sha256"] = "0" * 64
    elif fault == "interpreter-group-writable":
        Path(p["interpreter"]).chmod(0o770)
    elif fault == "source":
        (root / "scripts" / "requests.py").write_text('raise RuntimeError("MUST_NOT_IMPORT")')
    elif fault == "dependency":
        (dep / "safe_dependency.py").write_text('raise RuntimeError("MUST_NOT_IMPORT")')
    elif fault == "symlink":
        (dep / "link.py").symlink_to(root / "src" / "safe.py")
    elif fault == "mode":
        (dep / "safe_dependency.py").chmod(0o666)
    elif fault == "bytecode":
        (dep / "shadow.pyc").write_bytes(b"not runnable bytecode")
    elif fault == "root":
        p["source_root"] = str(dep)
    elif fault == "missing":
        p = None
    elif fault == "unknown-key":
        p["caller_can_arm"] = True
    if fault:
        with pytest.raises(ValueError):
            host._verified_bootstrap(p)
    else:
        assert host._verified_bootstrap(p) == (root, dep)
    assert not host._CLI_READY


@pytest.mark.parametrize("shadow", ["requests", "argparse", "pathlib"])
def test_real_normal_host_entry_stops_before_shadow_module(monkeypatch, tmp_path, shadow):
    marker = tmp_path / "marker"
    (tmp_path / (shadow + ".py")).write_text(
        "open(" + repr(str(marker)) + ',"x").write("SHADOW")\nraise SystemExit("PRIVATE_SHADOW")\n'
    )
    target = Path(__file__).resolve().parents[1] / "scripts/stage_tagging_systemwide_host_once.py"
    result = subprocess.run(
        [sys.executable, str(target), "--help"],
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "PYTHONPATH": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 1 and result.stderr.strip() == "STOP_HOST_STAGE_ISOLATED_REQUIRED"
    assert not marker.exists()


def test_isolated_no_site_host_entry_never_processes_pth_startup(tmp_path):

    venv = tmp_path / "venv"
    subprocess.run(
        [sys.executable, "-I", "-S", "-m", "venv", "--without-pip", str(venv)],
        check=True,
        capture_output=True,
        timeout=20,
    )
    python = venv / "bin" / "python"
    sites = list((venv / "lib").glob("python*/site-packages"))
    assert len(sites) == 1
    marker = tmp_path / "pth-marker"
    (sites[0] / "harmless.pth").write_text(
        "import pathlib; pathlib.Path(" + repr(str(marker)) + ').write_text("PTH_STARTUP")\n'
    )
    target = Path(__file__).resolve().parents[1] / "scripts/stage_tagging_systemwide_host_once.py"
    args = [str(target), "--pack", str(tmp_path / "missing"), "--output", str(tmp_path / "output")]
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}
    # -I alone still runs site hooks BEFORE the script's guard; do not claim otherwise.
    wrong = subprocess.run(
        [str(python), "-I", *args], env=env, capture_output=True, text=True, timeout=10
    )
    assert marker.exists() and wrong.stderr.strip() == "STOP_HOST_STAGE_ISOLATED_REQUIRED"
    marker.unlink()
    correct = subprocess.run(
        [str(python), "-I", "-S", *args], env=env, capture_output=True, text=True, timeout=10
    )
    assert correct.stdout.strip() == "STOP_HOST_STAGE_UNARMED" and correct.returncode == 1
    assert not marker.exists() and not (tmp_path / "output").exists()


def test_real_isolated_import_is_inert_without_dependencies_or_host_pins(tmp_path):
    target = Path(__file__).resolve().parents[1] / "scripts"
    code = (
        "import sys; sys.path.insert(0,"
        + repr(str(target))
        + "); import stage_tagging_systemwide_host_once as h; assert h.requests is h.stage is h.worker is h.dev is h.a is h.r is None; assert h.ENROLLED_HOST_PROFILE is h.ENROLLED_HOST_BOOTSTRAP is None; assert not h._CLI_READY"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-S", "-c", code],
        cwd=tmp_path,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0 and result.stdout == "" and result.stderr == ""


def test_imported_main_and_run_cannot_enroll_or_reach_auth(monkeypatch, tmp_path):
    monkeypatch.setattr(host, "ENROLLED_HOST_PROFILE", {})
    monkeypatch.setattr(host, "ENROLLED_HOST_BOOTSTRAP", {})
    monkeypatch.setattr(
        host, "run", lambda *args, **kw: pytest.fail("importedmain may not reach stage")
    )
    assert host.main(["--pack", str(tmp_path / "missing"), "--output", str(tmp_path)]) == 1
    assert not list(tmp_path.iterdir())


def test_imported_run_refuses_before_local_file_or_auth(monkeypatch, tmp_path):
    monkeypatch.setattr(host, "_CLI_READY", False)
    with pytest.raises(ValueError, match="HOST_CLI_ENTRY_REQUIRED"):
        host.run(tmp_path / "missing", tmp_path, {})
    assert not list(tmp_path.iterdir())
