"""Actual stage entrypoint, bounded fake HTTP and durable uncertainty."""

from contextlib import contextmanager
import io
import pytest
import stage_tagging_systemwide_private_dev as stage
from mfdataindia.tagging import systemwide_runtime as r


class Response:
    status_code = 200

    def __init__(self, raw):
        class Raw(io.BytesIO):
            def read(self, n=-1, **kw):
                return super().read(n)

        self.raw = Raw(raw)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass


class Access:
    identity = "operator"

    def __init__(self, p, raw, fault):
        self.p, self.raw, self.fault, self.calls = p, raw, fault, []

    def attest(self):
        return {"source": "pinned-auth"}

    def meta(self):
        return dict(
            bucket=self.p["bucket"],
            name=self.p["name"],
            generation="123",
            size=str(len(self.raw)),
            temporaryHold=True,
            crc32c=stage.crc32c(self.raw),
        )

    def post(self, url, **kw):
        self.calls.append(("POST", kw))
        assert kw["params"] == {"uploadType": "multipart", "ifGenerationMatch": "0"}
        assert kw["allow_redirects"] is False and self.raw in kw["data"]
        if self.fault == "timeout":
            raise TimeoutError("uncertain")
        value = self.meta()
        if self.fault == "crc":
            value["crc32c"] = stage.crc32c(b"X" * len(self.raw))
        return Response(r.canonical(value))

    def get(self, url, **kw):
        self.calls.append(("GET", kw))
        assert kw["params"]["generation"] == "123" and not kw["allow_redirects"]
        if kw["params"].get("alt") == "media":
            return Response(b"X" * len(self.raw) if self.fault == "media" else self.raw)
        value = self.meta()
        if self.fault == "hold":
            value["temporaryHold"] = False
        if self.fault == "generation":
            value["generation"] = "999"
        return Response(r.canonical(value))


def setup(monkeypatch, tmp_path, fault=None):
    raw = b'{"synthetic":"private pack"}'
    path = tmp_path / "pack"
    path.write_bytes(raw)
    root = tmp_path / "receipts"
    root.mkdir()
    p = dict(
        operation_id="t8-synthetic",
        bucket="synthetic",
        prefix="private/t8-synthetic/",
        name="private/t8-synthetic/inputs/RUN_INPUTS.private.json",
        size=len(raw),
        sha256=r.sha(raw),
        identity="operator",
        transport={"source": "pinned-auth"},
    )
    access = Access(p, raw, fault)
    events = []

    @contextmanager
    def authenticate():
        assert (root / "STAGE_INTENT.json").exists()
        events.append("auth")
        yield access

    monkeypatch.setattr(stage, "ENROLLED_STAGE", p)
    monkeypatch.setattr(stage, "ENROLLED_AUTHENTICATE", authenticate)
    return path, root, authenticate, access, events


def test_fixed_upload_retained_and_one_shot(monkeypatch, tmp_path):
    path, root, auth, access, events = setup(monkeypatch, tmp_path)
    receipt = stage.stage(path, root, auth)
    assert receipt["generation"] == "123" and receipt["sha256"] == r.sha(path.read_bytes())
    assert [x[0] for x in access.calls] == ["POST", "GET", "GET"]
    with pytest.raises(FileExistsError):
        stage.stage(path, root, auth)
    assert events == ["auth"]


@pytest.mark.parametrize("fault", ["timeout", "crc", "media", "hold", "generation"])
def test_uncertain_or_substituted_create_never_retried(monkeypatch, tmp_path, fault):
    path, root, auth, access, _ = setup(monkeypatch, tmp_path, fault)
    with pytest.raises((ValueError, TimeoutError)):
        stage.stage(path, root, auth)
    assert (root / "STAGE_STOP.json").exists() and not (root / "STAGE_RECEIPT.json").exists()
    assert len([x for x in access.calls if x[0] == "POST"]) == 1
    with pytest.raises(FileExistsError):
        stage.stage(path, root, auth)


def test_same_size_local_substitution_before_auth(monkeypatch, tmp_path):
    path, root, auth, access, events = setup(monkeypatch, tmp_path)
    path.write_bytes(b"X" * path.stat().st_size)
    with pytest.raises(ValueError, match="PACK_BYTES"):
        stage.stage(path, root, auth)
    assert not access.calls and not events and not list(root.iterdir())


def test_cli_unarmed_does_not_touch_path(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(stage, "ENROLLED_STAGE", None)
    assert stage.main(["--pack", str(tmp_path / "missing"), "--output", str(tmp_path)]) == 1
    assert capsys.readouterr().out == "STOP_STAGE_UNARMED\n"


def test_stage_cli_error_never_exports_underlying_body(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(stage, "ENROLLED_STAGE", {})
    monkeypatch.setattr(stage, "ENROLLED_AUTHENTICATE", object())
    monkeypatch.setattr(
        stage,
        "stage",
        lambda *args: (_ for _ in ()).throw(ValueError("synthetic-private-token-and-body")),
    )
    assert stage.main(["--pack", str(tmp_path), "--output", str(tmp_path)]) == 1
    assert capsys.readouterr().out == "STOP_STAGE_INSPECT_ONLY\n"
