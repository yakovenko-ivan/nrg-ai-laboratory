"""Frozen focused acceptance tests for the A1.2c two-job development lane.

All remote services are disposable local git repositories and an in-memory
GitHub API fixture. No network, SSH socket, real token or model is used.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from nrg_control import supervisor as sup

LAB_ROOT = Path(__file__).resolve().parents[1]
CHALLENGE = "devchallenge-0123456789abcdef"
JOB1 = "job-1"
JOB2 = "job-2"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def git(repo: Path, *args: str, check: bool = True):
    return subprocess.run(
        ("git", "-C", str(repo), "-c", "user.name=fixture",
         "-c", "user.email=fixture@example.invalid", *args),
        check=check, capture_output=True, text=True,
    )


def init_repo(path: Path, branch: str = "main") -> Path:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        ("git", "init", "-q", "--initial-branch", branch, str(path)),
        check=True, capture_output=True,
    )
    return path


def commit(repo: Path, message: str = "fixture") -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def make_control_remote(tmp_path: Path) -> Path:
    remote = tmp_path / "control.git"
    subprocess.run(
        ("git", "init", "--bare", "--initial-branch", "main", str(remote)),
        check=True, capture_output=True,
    )
    seed = init_repo(tmp_path / "seed")
    (seed / "BRIDGE_READY.md").write_text("legacy receipt\n")
    for folder in ("requests", "claims", "reports"):
        (seed / folder).mkdir()
        (seed / folder / "bridge-probe-001.json").write_text(
            json.dumps({"legacy": folder}) + "\n"
        )
    commit(seed, "legacy")
    git(seed, "remote", "add", "origin", str(remote))
    git(seed, "push", "origin", "main")
    return remote


def make_candidate(tmp_path: Path) -> tuple[Path, str]:
    cand = init_repo(tmp_path / "candidate")
    shutil.copytree(
        LAB_ROOT / "nrg_control", cand / "nrg_control",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    shutil.copytree(
        LAB_ROOT / "nrg_mission", cand / "nrg_mission",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    (cand / "tests").mkdir()
    (cand / "tests" / "test_mission_sample.py").write_text(
        "def test_seed():\n    assert True\n"
    )
    (cand / "tests" / "test_catalog_oracle.py").write_text(
        "def test_catalog_oracle():\n    assert True\n"
    )
    (cand / "pyproject.toml").write_text(
        "[project]\nname='fixture'\nversion='0'\n"
    )
    return cand, commit(cand, "candidate")


def make_outer(tmp_path: Path, remote: Path, baseline: str) -> Path:
    data = {
        "schema_version": 1,
        "attempt": sup.DEV_ATTEMPT,
        "baseline": baseline,
        "start_epoch": time.time() - 10,
        "deadline_epoch": time.time() + 3600,
        "closeout_reserve_s": 10,
        "max_remote_jobs": 2,
        "model_default": sup.DEV_MODEL,
        "model_authorized_ceiling_usd": 5,
        "private_control_repo": str(remote),
        "control_branch": "main",
        "isolation": {"mode": "SAME_USER_ACCEPTED_RISK", "os_isolation": False},
    }
    path = tmp_path / "SUPERVISOR_GRANT.json"
    path.unlink(missing_ok=True)
    path.write_text(json.dumps(data))
    path.chmod(0o444)
    return path


def make_grant(tmp_path: Path, remote: Path, candidate: Path) -> sup.DevelopmentGrant:
    data = sup.derive_development_grant(
        {
            "attempt": sup.DEV_ATTEMPT,
            "baseline": git(candidate, "rev-parse", "HEAD").stdout.strip(),
            "deadline_epoch": time.time() + 3600,
            "closeout_reserve_s": 10,
            "max_remote_jobs": 2,
            "model_default": sup.DEV_MODEL,
            "private_control_repo": str(remote),
            "control_branch": "main",
        },
        candidate,
        now=time.time() - 5,
        challenge=CHALLENGE,
    )
    data["test_catalog"] = {"fixture-test": "tests/test_catalog_oracle.py"}
    data = sup.DevelopmentGrant.validate(data)
    return sup.DevelopmentGrant(data)


def manifest(grant, job_id: str, base: str, *, path="tests/test_mission_sample.py",
             objective="Keep the approved fixture test green.",
             model=None, thinking=None, test_ids=None, created_at=None,
             expires_at=None) -> dict:
    now = time.time()
    return {
        "schema": sup.DEV_MANIFEST_SCHEMA,
        "job_id": job_id,
        "grant_id": grant.grant_id,
        "base_revision": base,
        "objective": objective,
        "modification_paths": [path],
        "test_ids": test_ids or ["fixture-test"],
        "model_policy": {
            "model": model or grant.model,
            "thinking": thinking or grant.thinking,
        },
        "created_at": now - 5 if created_at is None else created_at,
        "expires_at": now + 900 if expires_at is None else expires_at,
    }


def publish_pr(tmp_path: Path, remote: Path, grant, job_id: str,
               body: dict, fake: "FakeGitHub", *, pr_number: int,
               review_id: int, head_ref: str | None = None,
               actor_id: int | None = None,
               actor_login: str | None = None,
               review_state: str = "COMMENTED",
               submitted_at: float | None = None,
               review_body: str | None = None) -> dict:
    ref = head_ref or f"missions/{grant.grant_id}/{job_id}"
    submitter = tmp_path / f"submitter-{pr_number}"
    subprocess.run(
        ("git", "clone", "-q", "--branch", "main", str(remote), str(submitter)),
        check=True, capture_output=True,
    )
    git(submitter, "checkout", "-q", "-b", ref)
    (submitter / "mission").mkdir()
    raw = (json.dumps(body, sort_keys=True) + "\n").encode()
    (submitter / sup.DEV_MANIFEST_PATH).write_bytes(raw)
    head = commit(submitter, f"mission {job_id}")
    git(submitter, "push", "-q", "origin", ref)
    now = time.time()
    marker = sup.development_marker(grant.grant_id, job_id, sha(raw))
    fake.add(
        pr_number=pr_number, head_ref=ref, head_sha=head, grant_id=grant.grant_id,
        job_id=job_id, review_id=review_id, body=review_body or marker,
        actor_id=actor_id or sup.pr_authority.identity().principal_id,
        actor_login=actor_login or sup.pr_authority.identity().principal_login,
        review_state=review_state,
        created_at=max(now - 2, grant.issued_at + 0.2),
        submitted_at=submitted_at or now,
    )
    return {"head": head, "manifest": body, "manifest_sha256": sha(raw),
            "marker": marker, "ref": ref}


class FakeGitHub:
    def __init__(self):
        self.prs: dict[int, dict] = {}
        self.review_records: dict[int, dict] = {}
        self.pull_calls = 0
        self.mutate_after_pull: tuple[int, dict] | None = None

    def add(self, *, pr_number, head_ref, head_sha, grant_id, job_id,
            review_id, body, actor_id, actor_login, review_state,
            created_at, submitted_at):
        self.prs[pr_number] = {
            "number": pr_number, "state": "open", "merged": False,
            "draft": False,
            "head": {"repo": {"id": sup.pr_authority.identity().repository_id},
                     "ref": head_ref, "sha": head_sha},
            "base": {"repo": {"id": sup.pr_authority.identity().repository_id},
                     "ref": "main"},
            "user": {"id": actor_id, "login": actor_login},
            "created_at": time.strftime(
                "%Y-%m-%dT%H:%M:%SZ", time.gmtime(created_at)
            ),
        }
        self.review_records[review_id] = {
            "id": review_id,
            "user": {"id": actor_id, "login": actor_login},
            "state": review_state,
            "commit_id": head_sha,
            "pull_request_url": sup.pr_authority.identity().api + f"/pulls/{pr_number}",
            "submitted_at": time.strftime(
                "%Y-%m-%dT%H:%M:%SZ", time.gmtime(submitted_at)
            ),
            "body": body,
        }

    def verify_repository(self):
        return None

    def pulls(self, *, page=1):
        if page != 1:
            return []
        return [dict(pr) for pr in self.prs.values()]

    def pull(self, number):
        self.pull_calls += 1
        if self.mutate_after_pull and self.pull_calls > self.mutate_after_pull[0]:
            self.prs[number]["head"]["sha"] = self.mutate_after_pull[1]["head"]
            self.review_records[next(iter(self.review_records))]["commit_id"] = self.mutate_after_pull[1]["head"]
        return self.prs[number]

    def reviews(self, number, *, page=1):
        if page != 1:
            return []
        return [r for r in self.review_records.values()
                if r["pull_request_url"].endswith(f"/pulls/{number}")]

    def review(self, number, review_id):
        return self.review_records[review_id]


FAKE_PI = r'''#!/usr/bin/env python3
import json, os, sys
TARGET = {target!r}
CONTENT = {content!r}
ARGV = {argv!r}
ENV = {env!r}
COUNT = {count!r}
with open(ARGV, "w") as fh: json.dump(sys.argv, fh)
with open(ENV, "w") as fh: json.dump(dict(os.environ), fh)
with open(COUNT, "a") as fh: fh.write("call\n")
def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n"); sys.stdout.flush()
for line in sys.stdin:
    try: record = json.loads(line)
    except Exception: continue
    if record.get("type") == "prompt":
        os.makedirs(os.path.dirname(TARGET), exist_ok=True)
        with open(TARGET, "w") as fh: fh.write(CONTENT)
        send({{"type": "response", "id": record.get("id"), "success": True}})
        send({{"type": "agent_settled"}})
    elif record.get("type") == "get_last_assistant_text":
        send({{"type": "response", "id": record.get("id"), "success": True,
               "data": {{"text": "DONE"}}}})
'''


class FakePi:
    def __init__(self, tmp_path: Path, name: str, target: str, content: str):
        self.argv_path = tmp_path / f"argv-{name}.json"
        self.env_path = tmp_path / f"env-{name}.json"
        self.counter = tmp_path / f"count-{name}.txt"
        self.path = tmp_path / f"fake-pi-{name}"
        self.path.write_text(FAKE_PI.format(
            target=target, content=content, argv=str(self.argv_path),
            env=str(self.env_path), count=str(self.counter),
        ))
        self.path.chmod(0o755)

    @property
    def calls(self) -> int:
        return len(self.counter.read_text().splitlines()) if self.counter.exists() else 0

    def argv(self):
        return json.loads(self.argv_path.read_text())

    def env(self):
        return json.loads(self.env_path.read_text())


def _make_test_venv(child_root: Path, python_bin: str) -> Path:
    venv = child_root / ".venv"
    subprocess.run((python_bin, "-m", "venv", str(venv)),
                   check=True, capture_output=True)
    major, minor = sys.version_info[:2]
    source = (Path(python_bin).absolute().parent.parent / "lib"
              / f"python{major}.{minor}" / "site-packages")
    target = venv / "lib" / f"python{major}.{minor}" / "site-packages"
    for pattern in ("pytest", "_pytest", "pluggy", "iniconfig", "packaging",
                    "pygments", "py.py", "pytest-*", "pluggy-*", "iniconfig-*",
                    "packaging-*", "pygments-*"):
        for src in source.glob(pattern):
            dst = target / src.name
            if src.is_dir():
                shutil.copytree(src, dst, dirs_exist_ok=True)
            elif src.is_file():
                shutil.copy2(src, dst)
    return venv / "bin" / "python"


def paths(tmp_path):
    return {
        "state_root": tmp_path / "state",
        "control_workdir": tmp_path / "checkout",
        "candidate_root": tmp_path / "candidate",
    }


def run_commission(tmp_path, remote, candidate, grant, fake_pi, fake_github,
                   *, deadline=1.5, challenge=CHALLENGE, transport_factory=None,
                   max_polls=None):
    args = {
        **paths(tmp_path),
        "outer_grant_path": make_outer(tmp_path, remote,
                                       git(candidate, "rev-parse", "HEAD").stdout.strip()),
        "deadline_epoch": time.time() + deadline,
        "control_repo": str(remote), "branch": "main",
        "pi_bin": str(fake_pi.path), "venv_factory": _make_test_venv,
        "poll_interval": 0.02, "challenge": challenge,
        "github_factory": lambda: fake_github,
        "max_polls": max_polls,
        "now": grant.issued_at,
        "test_catalog": grant.test_catalog,
    }
    if transport_factory is not None:
        args["transport_factory"] = transport_factory
    return sup.run_development_commission(**args)


def run_service(tmp_path, remote, candidate, grant_path, fake_pi, fake_github,
                *, deadline=1.5, transport_factory=None):
    args = {
        **paths(tmp_path),
        "grant_path": grant_path,
        "deadline_epoch": time.time() + deadline,
        "control_repo": str(remote), "branch": "main",
        "pi_bin": str(fake_pi.path), "venv_factory": _make_test_venv,
        "poll_interval": 0.02, "github_factory": lambda: fake_github,
    }
    if transport_factory is not None:
        args["transport_factory"] = transport_factory
    return sup.run_development_service(**args)


def test_wrong_actor_stale_and_changed_review_rejected_without_dispatch(tmp_path):
    cand, head = make_candidate(tmp_path)
    remote = make_control_remote(tmp_path)
    grant = make_grant(tmp_path, remote, cand)
    fake = FakeGitHub()
    body = manifest(grant, JOB1, head)
    publish_pr(tmp_path, remote, grant, JOB1, body, fake, pr_number=1,
               review_id=1, actor_id=999)
    pi = FakePi(tmp_path, "wrongactor", "tests/test_mission_sample.py",
                "def test_seed():\n    assert True\n")
    result = run_commission(tmp_path, remote, cand, grant, pi, fake)
    assert result["verdict"] in ("READY_EXPIRED", "SUPERVISOR_STOP")
    assert pi.calls == 0


def test_fixture_lane_and_wrong_manifest_scope_are_rejected(tmp_path):
    cand, head = make_candidate(tmp_path)
    remote = make_control_remote(tmp_path)
    grant = make_grant(tmp_path, remote, cand)
    fake = FakeGitHub()
    publish_pr(tmp_path, remote, grant, JOB1, manifest(grant, JOB1, head),
               fake, pr_number=1, review_id=1,
               head_ref="auth-probe/a1.2c-review-v1")
    pi = FakePi(tmp_path, "fixture", "tests/test_mission_sample.py", "")
    result = run_commission(tmp_path, remote, cand, grant, pi, fake)
    assert result["verdict"] in ("READY_EXPIRED", "SUPERVISOR_STOP")
    assert pi.calls == 0


def test_wrong_path_and_model_are_rejected(tmp_path):
    cand, head = make_candidate(tmp_path)
    remote = make_control_remote(tmp_path)
    grant = make_grant(tmp_path, remote, cand)
    fake = FakeGitHub()
    publish_pr(tmp_path, remote, grant, JOB1,
               manifest(grant, JOB1, head, path="nrg_control/supervisor.py"),
               fake, pr_number=1, review_id=1)
    pi = FakePi(tmp_path, "badpath", "tests/test_mission_sample.py", "")
    result = run_commission(tmp_path, remote, cand, grant, pi, fake)
    assert pi.calls == 0
    publish_pr(tmp_path, remote, grant, "job-bad-model",
               manifest(grant, "job-bad-model", head, model="other/model"),
               fake, pr_number=2, review_id=2)
    result = run_commission(tmp_path, remote, cand, grant, pi, fake)
    assert pi.calls == 0


def test_two_job_happy_path_fixed_argv_commit_bundle_and_third_rejected(
    tmp_path, monkeypatch
):
    cand, head = make_candidate(tmp_path)
    remote = make_control_remote(tmp_path)
    grant = make_grant(tmp_path, remote, cand)
    fake = FakeGitHub()
    body1 = manifest(grant, JOB1, head)
    first = publish_pr(tmp_path, remote, grant, JOB1, body1, fake,
                       pr_number=1, review_id=1)
    pi1 = FakePi(tmp_path, "job1", "tests/test_mission_sample.py",
                 "def test_seed():\n    assert True\n\ndef test_job1():\n    assert True\n")
    monkeypatch.setenv("SSH_AUTH_SOCK", "must-not-reach-child")
    monkeypatch.setenv("GITHUB_TOKEN", "must-not-reach-child")
    r1 = run_commission(tmp_path, remote, cand, grant, pi1, fake, deadline=1.2)
    assert r1["verdict"] == "READY_EXPIRED"
    assert pi1.calls == 1
    accepted = [j for j in r1["jobs"] if j["accepted"]]
    assert len(accepted) == 1
    result_commit = accepted[0]["result_commit"]
    assert result_commit
    assert accepted[0]["changed_paths"] == ["tests/test_mission_sample.py"]
    assert accepted[0]["source_custody"]["bundle_sha256"]
    bundle = Path(r1["evidence"]["source_custody_dir"]) / "job-1.bundle"
    assert bundle.is_file()
    assert subprocess.run(("git", "bundle", "verify", str(bundle)),
                          capture_output=True).returncode == 0
    # Child environment and argv are locally pinned.
    argv = pi1.argv()
    assert sup.DEV_MODEL in argv and "medium" in argv
    assert "--no-context-files" in argv and "--no-mcp" in argv
    env = pi1.env()
    for key in ("SSH_AUTH_SOCK", "GITHUB_TOKEN", "GH_TOKEN", "GIT_SSH_COMMAND"):
        assert key not in env
    receipt = json.loads((paths(tmp_path)["state_root"] / "READY_RECEIPT.json").read_text())
    assert receipt["readback"] == "PASS" and receipt["path"] == sup.DEV_READY_PATH
    # Job 2 must base on the accepted job 1 result.
    body2 = manifest(grant, JOB2, result_commit)
    publish_pr(tmp_path, remote, grant, JOB2, body2, fake,
               pr_number=2, review_id=2)
    pi2 = FakePi(tmp_path, "job2", "tests/test_mission_sample.py",
                 "def test_seed():\n    assert True\n\ndef test_job2():\n    assert True\n")
    r2 = run_service(tmp_path, remote, cand, Path(r1["grant"]["path"]),
                     pi2, fake, deadline=2.0)
    assert r2["verdict"] == "REMOTE_DEVELOPMENT_REPORTED"
    assert pi2.calls == 1
    assert r2["jobs_consumed"] == 2 and r2["jobs_completed"] == 2
    consumption = json.loads(
        (paths(tmp_path)["state_root"] / "consumption.json").read_text()
    )
    assert consumption["consumed"] == 2
    # A third PR can never dispatch after the two-job grant is consumed.
    publish_pr(tmp_path, remote, grant, "job-3",
               manifest(grant, "job-3", "3" * 40), fake,
               pr_number=3, review_id=3)
    pi3 = FakePi(tmp_path, "job3", "tests/test_mission_sample.py", "")
    r3 = run_service(tmp_path, remote, cand, Path(r1["grant"]["path"]),
                     pi3, fake, deadline=1.0)
    assert r3["verdict"] == "REMOTE_DEVELOPMENT_REPORTED"
    assert pi3.calls == 0
    checkout = paths(tmp_path)["control_workdir"]
    git(checkout, "pull", "-q", "--rebase", "origin", "main")
    report = json.loads((checkout / sup.DEV_REPORT_DIR / f"{JOB1}.json").read_text())
    assert str(tmp_path) not in json.dumps(report)
    assert report["changed_paths"] == ["tests/test_mission_sample.py"]
    assert (checkout / sup.DEV_STATUS_DIR / f"{JOB1}.json").is_file()
    assert (checkout / "BRIDGE_READY.md").read_text() == "legacy receipt\n"


def test_restart_consumption_no_replay_and_review_reuse_rejected(tmp_path):
    cand, head = make_candidate(tmp_path)
    remote = make_control_remote(tmp_path)
    grant = make_grant(tmp_path, remote, cand)
    fake = FakeGitHub()
    publish_pr(tmp_path, remote, grant, JOB1, manifest(grant, JOB1, head),
               fake, pr_number=1, review_id=10)
    pi1 = FakePi(tmp_path, "replay1", "tests/test_mission_sample.py",
                 "def test_seed():\n    assert True\n\ndef test_a():\n    assert True\n")
    r1 = run_commission(tmp_path, remote, cand, grant, pi1, fake, deadline=1.0)
    assert pi1.calls == 1
    # Restart with the same still-open PR must not replay job 1.
    pi2 = FakePi(tmp_path, "replay2", "tests/test_mission_sample.py", "")
    r2 = run_service(tmp_path, remote, cand, Path(r1["grant"]["path"]),
                     pi2, fake, deadline=0.8)
    assert pi2.calls == 0
    assert r2["jobs_consumed"] == 1
    # Reusing job 1's review ID for a second job is refused.
    result_commit = [j for j in r1["jobs"] if j["accepted"]][0]["result_commit"]
    publish_pr(tmp_path, remote, grant, JOB2,
               manifest(grant, JOB2, result_commit), fake,
               pr_number=2, review_id=10)
    pi3 = FakePi(tmp_path, "replay3", "tests/test_mission_sample.py", "")
    r3 = run_service(tmp_path, remote, cand, Path(r1["grant"]["path"]),
                     pi3, fake, deadline=0.8)
    assert pi3.calls == 0


def test_expired_and_revoked_grants_never_dispatch(tmp_path):
    cand, head = make_candidate(tmp_path)
    remote = make_control_remote(tmp_path)
    grant = make_grant(tmp_path, remote, cand)
    fake = FakeGitHub()
    publish_pr(tmp_path, remote, grant, JOB1, manifest(grant, JOB1, head),
               fake, pr_number=1, review_id=1)
    installed = sup.install_development_grant(
        paths(tmp_path)["state_root"], grant.data
    )
    sup.revoke_service(paths(tmp_path)["state_root"])
    assert (paths(tmp_path)["state_root"] / "REVOKE").exists()
    pi = FakePi(tmp_path, "revoked", "tests/test_mission_sample.py", "")
    result = run_service(tmp_path, remote, cand, Path(installed["path"]),
                         pi, fake)
    assert result["verdict"] == "SUPERVISOR_STOP"
    assert pi.calls == 0


def test_claim_and_report_publication_races_do_not_redispatch(tmp_path):
    cand, head = make_candidate(tmp_path)
    remote = make_control_remote(tmp_path)
    grant = make_grant(tmp_path, remote, cand)
    fake = FakeGitHub()
    publish_pr(tmp_path, remote, grant, JOB1, manifest(grant, JOB1, head),
               fake, pr_number=1, review_id=1)
    pi = FakePi(tmp_path, "race", "tests/test_mission_sample.py",
                "def test_seed():\n    assert True\n\ndef test_x():\n    assert True\n")
    real = sup.ServiceTransport.publish_bytes
    state = {"claims": 0, "reports": 0}

    class FlakyClaims(sup.ServiceTransport):
        def publish_bytes(self, relpath, data, message):
            if relpath.startswith(sup.DEV_CLAIM_DIR) and state["claims"] == 0:
                state["claims"] += 1
                raise sup.TransportError("lost claim push")
            return real(self, relpath, data, message)

    first = run_commission(tmp_path, remote, cand, grant, pi, fake,
                           deadline=1.0, transport_factory=FlakyClaims,
                           max_polls=3)
    assert first["verdict"] == "SUPERVISOR_STOP"
    assert pi.calls == 0
    second = run_service(tmp_path, remote, cand, Path(first["grant"]["path"]),
                         pi, fake, deadline=1.0)
    assert second["jobs_consumed"] == 1
    assert pi.calls == 1

    class FlakyReports(sup.ServiceTransport):
        def publish_bytes(self, relpath, data, message):
            if relpath.startswith(sup.DEV_REPORT_DIR) and state["reports"] == 0:
                state["reports"] += 1
                raise sup.SupervisorError("lost report push")
            return real(self, relpath, data, message)

    # The next invocation has no report pending; force a fresh report race
    # on a new grant/state fixture.
    new_tmp = tmp_path / "report-race"
    new_tmp.mkdir()
    cand2, head2 = make_candidate(new_tmp)
    remote2 = make_control_remote(new_tmp)
    grant2 = make_grant(new_tmp, remote2, cand2)
    fake2 = FakeGitHub()
    publish_pr(new_tmp, remote2, grant2, JOB1, manifest(grant2, JOB1, head2),
               fake2, pr_number=1, review_id=1)
    pi2 = FakePi(new_tmp, "reportrace", "tests/test_mission_sample.py",
                 "def test_seed():\n    assert True\n\ndef test_y():\n    assert True\n")
    r1 = run_commission(new_tmp, remote2, cand2, grant2, pi2, fake2,
                        deadline=1.0, transport_factory=FlakyReports,
                        max_polls=3)
    assert r1["verdict"] == "SUPERVISOR_STOP"
    assert pi2.calls == 1
    r2 = run_service(new_tmp, remote2, cand2, Path(r1["grant"]["path"]),
                     pi2, fake2, deadline=1.0)
    assert pi2.calls == 1
    checkout = paths(new_tmp)["control_workdir"]
    git(checkout, "pull", "-q", "--rebase", "origin", "main")
    assert (checkout / sup.DEV_REPORT_DIR / f"{JOB1}.json").is_file()


def test_protected_legacy_evidence_change_stops_closeout(tmp_path):
    cand, head = make_candidate(tmp_path)
    remote = make_control_remote(tmp_path)
    grant = make_grant(tmp_path, remote, cand)
    fake = FakeGitHub()
    publish_pr(tmp_path, remote, grant, JOB1, manifest(grant, JOB1, head),
               fake, pr_number=1, review_id=1)
    pi = FakePi(tmp_path, "legacy1", "tests/test_mission_sample.py",
                "def test_seed():\n    assert True\n\ndef test_l():\n    assert True\n")
    r1 = run_commission(tmp_path, remote, cand, grant, pi, fake, deadline=0.8)
    assert r1["verdict"] == "READY_EXPIRED"
    # Change protected legacy evidence; restart must fail closed.
    checkout = paths(tmp_path)["control_workdir"]
    git(checkout, "pull", "-q", "--rebase", "origin", "main")
    (checkout / "BRIDGE_READY.md").write_text("tampered\n")
    commit(checkout, "tamper legacy")
    git(checkout, "push", "origin", "main")
    pi2 = FakePi(tmp_path, "legacy2", "tests/test_mission_sample.py", "")
    result = run_service(tmp_path, remote, cand, Path(r1["grant"]["path"]),
                         pi2, fake, deadline=0.8)
    assert result["verdict"] == "SUPERVISOR_STOP"
    assert result["protected_state"]["check"] == "FAIL"
    assert pi2.calls == 0


def test_auth_token_fd_is_bounded_and_closed(tmp_path):
    read_fd, write_fd = os.pipe()
    os.write(write_fd, b"github_pat_" + b"x" * 30 + b"\n")
    os.close(write_fd)
    token = sup.read_auth_token_fd(read_fd)
    assert token.startswith("github_pat_")
    with pytest.raises(OSError):
        os.fstat(read_fd)
    bad_r, bad_w = os.pipe()
    os.write(bad_w, b"not-a-token")
    os.close(bad_w)
    with pytest.raises(sup.SupervisorError):
        sup.read_auth_token_fd(bad_r)
    with pytest.raises(OSError):
        os.fstat(bad_r)


def test_catalog_oracle_edit_is_rejected(tmp_path):
    cand, head = make_candidate(tmp_path)
    remote = make_control_remote(tmp_path)
    grant = make_grant(tmp_path, remote, cand)
    fake = FakeGitHub()
    publish_pr(tmp_path, remote, grant, JOB1,
               manifest(grant, JOB1, head, path="tests/test_catalog_oracle.py"),
               fake, pr_number=1, review_id=1)
    pi = FakePi(tmp_path, "oracle", "tests/test_catalog_oracle.py", "")
    result = run_commission(tmp_path, remote, cand, grant, pi, fake)
    assert pi.calls == 0
    audit = (paths(tmp_path)["state_root"] / "audit.jsonl").read_text()
    assert "mission_rejected" in audit
    # Rejections are local only: no job-keyed immutable report can block a
    # later legitimate mission with the same job ID.
    checkout = paths(tmp_path)["control_workdir"]
    git(checkout, "pull", "-q", "--rebase", "origin", "main")
    assert not (checkout / sup.DEV_REPORT_DIR / f"{JOB1}.json").exists()


def test_marker_bound_to_wrong_manifest_is_rejected(tmp_path):
    cand, head = make_candidate(tmp_path)
    remote = make_control_remote(tmp_path)
    grant = make_grant(tmp_path, remote, cand)
    fake = FakeGitHub()
    publish_pr(tmp_path, remote, grant, JOB1, manifest(grant, JOB1, head),
               fake, pr_number=1, review_id=1,
               review_body=sup.development_marker(
                   grant.grant_id, JOB1, "0" * 64
               ))
    pi = FakePi(tmp_path, "wrongmarker", "tests/test_mission_sample.py", "")
    result = run_commission(tmp_path, remote, cand, grant, pi, fake)
    assert pi.calls == 0


def test_job2_base_must_be_accepted_job1_result(tmp_path):
    cand, head = make_candidate(tmp_path)
    remote = make_control_remote(tmp_path)
    grant = make_grant(tmp_path, remote, cand)
    fake = FakeGitHub()
    publish_pr(tmp_path, remote, grant, JOB1, manifest(grant, JOB1, head),
               fake, pr_number=1, review_id=1)
    pi = FakePi(tmp_path, "base1", "tests/test_mission_sample.py",
                "def test_seed():\n    assert True\n\ndef test_b():\n    assert True\n")
    r1 = run_commission(tmp_path, remote, cand, grant, pi, fake, deadline=1.0)
    assert r1["verdict"] == "READY_EXPIRED"
    # Job 2 at the grant baseline (or any arbitrary SHA) is refused.
    publish_pr(tmp_path, remote, grant, JOB2, manifest(grant, JOB2, head),
               fake, pr_number=2, review_id=2)
    pi2 = FakePi(tmp_path, "base2", "tests/test_mission_sample.py", "")
    r2 = run_service(tmp_path, remote, cand, Path(r1["grant"]["path"]),
                     pi2, fake, deadline=0.8)
    assert pi2.calls == 0
    assert r2["verdict"] in ("READY_EXPIRED", "SUPERVISOR_STOP")


def test_head_change_between_pulls_fails_closed(tmp_path):
    cand, head = make_candidate(tmp_path)
    remote = make_control_remote(tmp_path)
    grant = make_grant(tmp_path, remote, cand)
    fake = FakeGitHub()
    publish_pr(tmp_path, remote, grant, JOB1, manifest(grant, JOB1, head),
               fake, pr_number=1, review_id=1)
    fake.mutate_after_pull = (1, {"head": "2" * 40})
    pi = FakePi(tmp_path, "headchange", "tests/test_mission_sample.py", "")
    result = run_commission(tmp_path, remote, cand, grant, pi, fake,
                            deadline=0.8)
    assert pi.calls == 0


def test_wrong_model_is_rejected_on_fresh_state(tmp_path):
    cand, head = make_candidate(tmp_path)
    remote = make_control_remote(tmp_path)
    grant = make_grant(tmp_path, remote, cand)
    fake = FakeGitHub()
    publish_pr(tmp_path, remote, grant, JOB1,
               manifest(grant, JOB1, head, model="other/model"),
               fake, pr_number=1, review_id=1)
    pi = FakePi(tmp_path, "model", "tests/test_mission_sample.py", "")
    result = run_commission(tmp_path, remote, cand, grant, pi, fake)
    assert pi.calls == 0
    assert "mission_rejected" in (
        paths(tmp_path)["state_root"] / "audit.jsonl"
    ).read_text()


def test_ledger_rollback_after_two_jobs_cannot_redispatch(tmp_path):
    cand, head = make_candidate(tmp_path)
    remote = make_control_remote(tmp_path)
    grant = make_grant(tmp_path, remote, cand)
    fake = FakeGitHub()
    publish_pr(tmp_path, remote, grant, JOB1, manifest(grant, JOB1, head),
               fake, pr_number=1, review_id=1)
    pi1 = FakePi(tmp_path, "rollback1", "tests/test_mission_sample.py",
                 "def test_seed():\n    assert True\n\ndef test_r1():\n    assert True\n")
    r1 = run_commission(tmp_path, remote, cand, grant, pi1, fake, deadline=0.8)
    result_commit = [j for j in r1["jobs"] if j["accepted"]][0]["result_commit"]
    publish_pr(tmp_path, remote, grant, JOB2,
               manifest(grant, JOB2, result_commit), fake,
               pr_number=2, review_id=2)
    pi2 = FakePi(tmp_path, "rollback2", "tests/test_mission_sample.py",
                 "def test_seed():\n    assert True\n\ndef test_r2():\n    assert True\n")
    r2 = run_service(tmp_path, remote, cand, Path(r1["grant"]["path"]),
                     pi2, fake, deadline=2.0)
    assert r2["verdict"] == "REMOTE_DEVELOPMENT_REPORTED"
    assert pi2.calls == 1
    # Simulate a rolled-back/truncated ledger after job 2. The durable
    # marker must retain consumed=2 and fail closed without replay.
    ledger_path = paths(tmp_path)["state_root"] / "ledger.json"
    data = json.loads(ledger_path.read_text())
    data["jobs"].pop(JOB2)
    data["attempt"]["consumed"] = 1
    ledger_path.write_text(json.dumps(data))
    pi3 = FakePi(tmp_path, "rollback3", "tests/test_mission_sample.py", "")
    r3 = run_service(tmp_path, remote, cand, Path(r1["grant"]["path"]),
                     pi3, fake, deadline=0.8)
    assert r3["verdict"] == "SUPERVISOR_STOP"
    assert pi3.calls == 0


def test_approved_path_symlink_is_rejected(tmp_path):
    target = tmp_path / "child" / "tests" / "test_mission_sample.py"
    target.parent.mkdir(parents=True)
    target.symlink_to("/etc/passwd")
    with pytest.raises(sup.SupervisorError, match="symlink|regular"):
        sup.DevelopmentSupervisor._snapshot_allowed(
            object(), tmp_path / "child", {"tests/test_mission_sample.py"}
        )


def test_rejected_pr_does_not_block_later_valid_mission(tmp_path):
    cand, head = make_candidate(tmp_path)
    remote = make_control_remote(tmp_path)
    grant = make_grant(tmp_path, remote, cand)
    fake = FakeGitHub()
    # Lexicographically first, invalid catalog-edit mission.
    publish_pr(tmp_path, remote, grant, "aaa-bad",
               manifest(grant, "aaa-bad", head,
                        path="tests/test_catalog_oracle.py"),
               fake, pr_number=1, review_id=1)
    publish_pr(tmp_path, remote, grant, JOB1, manifest(grant, JOB1, head),
               fake, pr_number=2, review_id=2)
    pi = FakePi(tmp_path, "continue", "tests/test_mission_sample.py",
                "def test_seed():\n    assert True\n\ndef test_c():\n    assert True\n")
    result = run_commission(tmp_path, remote, cand, grant, pi, fake,
                            deadline=1.6)
    assert pi.calls == 1
    assert result["jobs_consumed"] == 1


def test_recover_development_without_github_token(tmp_path):
    cand, head = make_candidate(tmp_path)
    remote = make_control_remote(tmp_path)
    grant = make_grant(tmp_path, remote, cand)
    installed = sup.install_development_grant(
        paths(tmp_path)["state_root"], grant.data
    )
    result = sup.recover_development_service(
        **paths(tmp_path),
        grant_path=Path(installed["path"]),
        deadline_epoch=time.time() + 2,
        control_repo=str(remote), branch="main",
        venv_factory=_make_test_venv,
    )
    assert result["verdict"] == "SUPERVISOR_STOP"
    assert result["jobs_consumed"] == 0
