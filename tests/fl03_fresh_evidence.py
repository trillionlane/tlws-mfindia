"""Sanitized provider fake, using the existing authentic-attempt admission fixture."""
from copy import deepcopy
import base64
import hashlib
import json
from datetime import timedelta
from pathlib import Path

from test_release_admission import FakeAPI, packet_archive, admission as fixture_admission

ROOT = Path(__file__).resolve().parents[1]


def raw(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"))


def chain(source):
    cfg = raw({"os": "linux", "architecture": "amd64", "config": {
        "Labels": {"org.opencontainers.image.revision": source}}})
    config_digest = "sha256:" + hashlib.sha256(cfg.encode()).hexdigest()
    platform = raw({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.manifest.v1+json",
        "config": {"mediaType": "application/vnd.oci.image.config.v1+json",
                   "digest": config_digest, "size": len(cfg.encode())}, "layers": []})
    platform_digest = "sha256:" + hashlib.sha256(platform.encode()).hexdigest()
    index = raw({"schemaVersion": 2, "mediaType": "application/vnd.oci.image.index.v1+json",
        "manifests": [{"digest": platform_digest, "size": len(platform.encode()),
                       "mediaType": "application/vnd.oci.image.manifest.v1+json",
                       "platform": {"os": "linux", "architecture": "amd64"}}]})
    return {"index_json": index, "platform_json": platform, "config_json": cfg}


class EvidenceAPI(FakeAPI):
    def __init__(self, p):
        super().__init__()
        self.p = p
        self.source = self.run["head_sha"]
        self.tree = "e" * 40
        self.run["workflow_id"] = p.VERIFY_WORKFLOW_ID
        self.attempt["workflow_id"] = p.VERIFY_WORKFLOW_ID
        for job in self.jobs:
            job["started_at"] = (p.utcnow() - timedelta(hours=2)).isoformat()
            job["completed_at"] = (p.utcnow() - timedelta(hours=1)).isoformat()
        self.archive = packet_archive(self.packet)
        self.artifact["archive_download_url"] = f"https://api.github.com/repos/{fixture_admission.REPOSITORY}/actions/artifacts/456/zip"
        self.artifact["digest"] = "sha256:" + hashlib.sha256(self.archive).hexdigest()
        self.build_run = {"id": 777, "run_attempt": 1, "workflow_id": p.BUILD_WORKFLOW_ID,
            "path": p.BUILD_PATH, "name": "Roll out verified fund review DEV", "event": "workflow_dispatch", "head_branch": "main",
            "head_sha": self.source, "status": "completed", "conclusion": "success",
            "url": f"https://api.github.com/repos/{fixture_admission.REPOSITORY}/actions/runs/777",
            "repository": deepcopy(self.run["repository"]), "head_repository": deepcopy(self.run["head_repository"])}
        self.build_attempt = deepcopy(self.build_run)
        self.build_attempt["jobs_url"] = self.build_run["url"] + "/attempts/1/jobs"
        required = {"Require exact approved image revision before checkout",
            "Verify checked-out image revision before tooling and cloud authentication",
            "Install locked tooling and validate approval before cloud authentication",
            "Require existing governed deployment identity", "Prepare provenance-labelled immutable image only"}
        skipped = {"Start pinned Cloud SQL proxy for approved source only",
            "Execute bounded restored-clone, installation and certification stages",
            "Retain certificates, including failure evidence; never backup bytes or credentials"}
        self.build_jobs = [{"id": 900, "name": "admission", "run_id": 777,
            "head_sha": self.source, "status": "completed", "conclusion": "success", "steps": []},
            {"id": 901, "name": "rollout", "run_id": 777, "head_sha": self.source,
            "status": "completed", "conclusion": "success", "steps": [
                {"name": n, "status": "completed", "conclusion": "skipped" if n in skipped else "success"}
                for n in sorted(required | skipped)]}]
        for job in self.build_jobs:
            job.update(run_url=self.build_run["url"], head_branch="main",
                url=f"https://api.github.com/repos/{fixture_admission.REPOSITORY}/actions/jobs/{job['id']}",
                workflow_name=self.build_run["name"])
        self.build_jobs[0]["steps"] = [{"name": n, "status": "completed", "conclusion": "success"}
            for n in ("Verify trusted admission source before running repository code",
                      "Require exact automatic MAIN release admission")]
        fields = chain(self.source)
        derived = p.oci_fields(fields, self.source)
        self.build_logs = {
            900: json.dumps(fixture_admission.consume(self, repository=fixture_admission.REPOSITORY,
                            run_id=123, run_attempt=2, candidate_sha=self.source)).encode(),
            901: (f"The push refers to repository [{p.REGISTRY}]\nreview-{self.source}: digest: {derived['manifest_digest']} size: 1\n"
                  f"The push refers to repository [{p.REGISTRY}-review-tools]\nreview-{self.source}: digest: sha256:{'f' * 64} size: 1\n").encode()}
        first = fields | derived | {"observed_at": (p.utcnow() - timedelta(minutes=2)).isoformat()}
        second = deepcopy(first)
        second["observed_at"] = (p.utcnow() - timedelta(minutes=1)).isoformat()
        self.image = {"source_sha": self.source, "registry": p.REGISTRY,
                      "build_run_id": 777, "build_run_attempt": 1, "observations": [first, second]}

    def json(self, path):
        if path.endswith("/git/ref/heads/main"):
            self.calls.append(("json", path))
            return {"ref": "refs/heads/main", "object": {"sha": self.main_sha, "type": "commit"}}
        if "/git/commits/" in path:
            self.calls.append(("json", path))
            return {"sha": path.rsplit("/", 1)[1], "tree": {"sha": self.tree}}
        if "/contents/" in path:
            return {"encoding": "base64", "content": base64.b64encode((ROOT / self.p.BUILD_PATH).read_bytes()).decode()}
        if path.endswith("/actions/runs/777"):
            return deepcopy(self.build_run)
        if path.endswith("/actions/runs/777/attempts/1"):
            return deepcopy(self.build_attempt)
        if "/actions/runs/777/attempts/1/jobs" in path:
            return {"total_count": len(self.build_jobs), "jobs": deepcopy(self.build_jobs)}
        return super().json(path)

    def bytes(self, path):
        if "/actions/jobs/" in path:
            return self.build_logs[int(path.split("/actions/jobs/")[1].split("/")[0])]
        if path == self.artifact["archive_download_url"]:
            return self.archive
        return super().bytes(path)
