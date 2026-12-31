"""Protected digest, independent authority, fresh Job and one permanent reservation."""

import pytest
import operate_tagging_systemwide_dev as op
from mfdataindia.tagging import systemwide_runtime as r
from test_tagging_run_authority import approval
from test_tagging_systemwide_runtime import NOW


class Cloud:
    def __init__(self, p, ready):
        self.p, self.ready, self.calls, self.saved = p, ready, [], {}
        self.fault = None

    def attest(self):
        return self.p["transport"]

    def current_main(self):
        return self.p["observer_source_commit"]

    def read_job(self, name):
        return dict(
            uid=self.ready["job_uid"],
            etag="wrong" if self.fault == "etag" else self.ready["job_etag"],
            reconciling=False,
            generation=1,
            observedGeneration=1,
            terminalCondition={"type": "Ready", "state": "CONDITION_SUCCEEDED"},
            template=self.p["observed_template"],
        )

    def metadata(self, name, generation):
        pin = self.p["binding_pin"] if name.endswith("runtime.json") else self.ready["input_pack"]
        return dict(
            bucket=self.p["bucket"],
            name=name,
            generation=generation,
            size=str(pin["size"]),
            temporaryHold=self.fault != "hold",
            crc32c=self.p["input_crc32c"]
            if name.endswith("RUN_INPUTS.private.json")
            else pin["crc32c"],
        )

    def executions(self, name):
        return ["spent"] if self.fault == "spent" else []

    def absent(self, name):
        return name not in self.saved

    def create_held(self, name, raw, if_generation_match):
        self.calls.append(("CREATE", name))
        assert if_generation_match == 0 and name not in self.saved
        self.saved[name] = raw
        return dict(
            bucket=self.p["bucket"],
            name=name,
            generation="9",
            temporaryHold=True,
            size=str(len(raw)),
            crc32c=op.crc32c(raw),
        )

    def run_job(self, name, **kw):
        self.calls.append(("RUN", kw))
        assert kw["etag"] == self.ready["job_etag"] and kw["args"][0] == "--binding-generation"
        if self.fault == "timeout":
            raise TimeoutError("unknown")
        if self.fault == "malformed":
            return []
        return {"name": self.p["operation_resource_prefix"] + "synthetic-operation"}


def setup(monkeypatch):
    ready, raw, p, authority = approval(monkeypatch)
    p.update(
        protected_ready_sha256=r.sha(raw),
        transport={"source": "fixed-cloud", "identity": "operator"},
        observer_source_commit="3" * 40,
        observed_template={"exact": "synthetic-help-only"},
        observed_template_sha256=r.sha(r.canonical({"exact": "synthetic-help-only"})),
        binding_pin={
            "generation": "999",
            "size": len(raw),
            "sha256": r.sha(raw),
            "crc32c": op.crc32c(raw),
        },
        operation_resource_prefix="projects/synthetic/locations/synthetic/operations/",
        input_crc32c="test",
    )
    p["observed_template"] = op.observed_template(p)
    p["observed_template_sha256"] = r.sha(r.canonical(p["observed_template"]))
    cloud = Cloud(p, ready)
    monkeypatch.setattr(op, "ENROLLED_OPERATOR", p)
    monkeypatch.setattr(op, "ENROLLED_CLOUD", cloud)
    return raw, p, cloud


def test_independent_ready_one_launch_and_no_rearm(monkeypatch, tmp_path):
    raw, p, cloud = setup(monkeypatch)
    result = op.launch(raw, r.sha(raw), cloud, tmp_path, lambda: NOW)
    assert result["state"] == "SUBMITTED_INSPECT_ONLY"
    assert [x[0] for x in cloud.calls] == ["CREATE", "RUN", "CREATE"]
    with pytest.raises(ValueError, match="SPENT_OR_EXECUTED"):
        op.launch(raw, r.sha(raw), cloud, tmp_path, lambda: NOW)
    assert len(cloud.calls) == 3


@pytest.mark.parametrize("fault", ["hold", "spent", "etag", "protected", "self"])
def test_prelaunch_adverse_zero_writes(monkeypatch, tmp_path, fault):
    raw, p, cloud = setup(monkeypatch)
    cloud.fault = fault
    if fault == "self":
        p["approval_writer"] = p["operator_identity"]
    digest = "0" * 64 if fault == "protected" else r.sha(raw)
    with pytest.raises(ValueError):
        op.launch(raw, digest, cloud, tmp_path, lambda: NOW)
    assert cloud.calls == [] and not list(tmp_path.iterdir())


@pytest.mark.parametrize("fault", ["timeout", "malformed"])
def test_unknown_run_permanently_spent(monkeypatch, tmp_path, fault):
    raw, p, cloud = setup(monkeypatch)
    cloud.fault = fault
    with pytest.raises((ValueError, TimeoutError)):
        op.launch(raw, r.sha(raw), cloud, tmp_path, lambda: NOW)
    assert (tmp_path / "LAUNCH_STOP.json").exists()
    assert [x[0] for x in cloud.calls] == ["CREATE", "RUN"]
    with pytest.raises(ValueError, match="SPENT_OR_EXECUTED"):
        op.launch(raw, r.sha(raw), cloud, tmp_path, lambda: NOW)
    assert len(cloud.calls) == 2


def test_operator_cli_unarmed(monkeypatch, tmp_path):
    monkeypatch.setattr(op, "ENROLLED_OPERATOR", None)
    assert (
        op.main(
            [
                "--ready",
                str(tmp_path / "absent"),
                "--approved-sha256",
                "0" * 64,
                "--output",
                str(tmp_path),
            ]
        )
        == 1
    )


def test_template_armed_args_and_mount_reject_before_reservation(monkeypatch, tmp_path):
    raw, p, cloud = setup(monkeypatch)
    p["observed_template"]["template"]["containers"][0]["args"] = ["--run"]
    p["observed_template_sha256"] = r.sha(r.canonical(p["observed_template"]))
    with pytest.raises(ValueError, match="JOB_TEMPLATE"):
        op.launch(raw, r.sha(raw), cloud, tmp_path, lambda: NOW)
    assert cloud.calls == []


def test_window_crossing_during_preflight_never_reserves(monkeypatch, tmp_path):
    from datetime import timedelta

    raw, p, cloud = setup(monkeypatch)
    calls = []

    def clock():
        calls.append(1)
        return NOW if len(calls) == 1 else NOW + timedelta(days=1)

    with pytest.raises(ValueError, match="LAUNCH_WINDOW"):
        op.launch(raw, r.sha(raw), cloud, tmp_path, clock)
    assert cloud.calls == []


def test_operator_cli_never_exports_private_exception(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(op, "ENROLLED_OPERATOR", {})
    monkeypatch.setattr(op, "ENROLLED_CLOUD", object())
    raw = tmp_path / "ready"
    raw.write_bytes(b"{}")
    monkeypatch.setattr(
        op, "launch", lambda *args: (_ for _ in ()).throw(ValueError("private operation body"))
    )
    assert (
        op.main(["--ready", str(raw), "--approved-sha256", "0" * 64, "--output", str(tmp_path)])
        == 1
    )
    assert capsys.readouterr().out == "STOP_OPERATOR_INSPECT_ONLY\n"


@pytest.mark.parametrize(
    "script,args,expected",
    [
        (
            "prepare_tagging_systemwide_run.py",
            ["capture", "--output", "unused"],
            "STOP_CAPTURE_UNARMED",
        ),
        (
            "stage_tagging_systemwide_private_dev.py",
            ["--pack", "unused", "--output", "unused"],
            "STOP_STAGE_UNARMED",
        ),
        (
            "operate_tagging_systemwide_dev.py",
            ["--ready", "unused", "--approved-sha256", "0" * 64, "--output", "unused"],
            "STOP_OPERATOR_UNARMED",
        ),
    ],
)
def test_real_cli_process_cannot_enroll_from_caller_environment(tmp_path, script, args, expected):
    import os
    from pathlib import Path
    import subprocess
    import sys

    repo = Path(__file__).resolve().parents[1]
    env = dict(
        os.environ,
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONPATH=str(repo / "src") + os.pathsep + str(repo / "scripts"),
        APPROVED_READY_SHA256="0" * 64,
        ENROLLED_PROFILE="caller-self-approval",
    )
    result = subprocess.run(
        [sys.executable, str(repo / "scripts" / script), *args],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert result.returncode == 1 and result.stdout == expected + "\n" and result.stderr == ""
    assert not list(tmp_path.iterdir())
