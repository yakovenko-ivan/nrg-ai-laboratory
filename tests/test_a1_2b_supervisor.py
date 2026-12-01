"""Focused acceptance tests for the A1.2b reusable supervisor.

Frozen before the implementation. All remote exchanges use disposable local
git repositories; the Pi and venv children are deterministic local fixtures.
No network, no real credentials and no real remote service are used.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from nrg_control.jobs import JOB_SCHEMA, JobSpecError, validate_spec
from nrg_control import supervisor as sup

LAB_ROOT = Path(__file__).resolve().parents[1]
CHALLENGE = "challenge-0123456789abcdef"
JOB_ID = "probe-job-001"


# -- fixtures ----------------------------------------------------------------


def sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha_file(path: Path) -> str:
    return sha_bytes(path.read_bytes())


def git(repo: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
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
    git(path, "config", "user.name", "fixture")
    git(path, "config", "user.email", "fixture@example.invalid")
    return path


def commit_all(repo: Path, message: str = "fixture") -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", message)
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def make_control_remote(tmp_path: Path) -> Path:
    """A private-control stand-in on branch main with legacy evidence."""
    remote = tmp_path / "control.git"
    subprocess.run(
        ("git", "init", "--bare", "--initial-branch", "main", str(remote)),
        check=True, capture_output=True,
    )
    seed = init_repo(tmp_path / f"seed-{remote.name}", "main")
    (seed / "BRIDGE_READY.md").write_text("legacy receipt\n")
    (seed / "probe.txt").write_text("legacy probe artifact\n")
    for folder in ("requests", "claims", "reports"):
        (seed / folder).mkdir()
        (seed / folder / "bridge-probe-001.json").write_text('{"legacy":"'+folder+'"}\n')
    commit_all(seed, "legacy")
    git(seed, "remote", "add", "origin", str(remote))
    git(seed, "push", "origin", "main")
    return remote


def push_control_files(remote: Path, tmp_path: Path, files: dict[str, str]) -> None:
    submitter = tmp_path / "submitter"
    if not (submitter / ".git").exists():
        subprocess.run(
            ("git", "clone", "-q", "--branch", "main", str(remote), str(submitter)),
            check=True, capture_output=True,
        )
    git(submitter, "pull", "-q", "--rebase", "origin", "main")
    for rel, text in files.items():
        target = submitter / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    commit_all(submitter, "remote request")
    git(submitter, "push", "origin", "main")


def make_candidate(tmp_path: Path) -> tuple[Path, str]:
    """A committed candidate clone root with the real nrg_control package."""
    cand = init_repo(tmp_path / "candidate", "feature/a1-supervisor-v1")
    shutil.copytree(
        LAB_ROOT / "nrg_control", cand / "nrg_control",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    (cand / "tests").mkdir()
    (cand / "tests" / "test_placeholder.py").write_text(
        "def test_placeholder():\n    assert True\n"
    )
    (cand / "pyproject.toml").write_text(
        "[project]\nname='fixture'\nversion='0'\n"
    )
    head = commit_all(cand, "candidate")
    return cand, head


def make_outer_grant(
    tmp_path: Path,
    *,
    deadline_epoch: float,
    candidate_commit: str | None = None,
) -> Path:
    data = {
        "schema_version": 1,
        "attempt": sup.ATTEMPT,
        "baseline": "0" * 40,
        "start_epoch": time.time() - 10,
        "deadline_epoch": deadline_epoch,
        "closeout_reserve_s": 300,
        "max_remote_jobs": 1,
        "model_default": sup.DEVELOPMENT_MODEL,
        "model_authorized_ceiling_usd": 5,
        "private_control_repo": "git@example.invalid:test/control.git",
        "control_branch": "main",
        "isolation": {"mode": "SAME_USER_ACCEPTED_RISK", "os_isolation": False},
    }
    if candidate_commit is not None:
        data["candidate_commit"] = candidate_commit
    path = tmp_path / "SUPERVISOR_GRANT.json"
    path.write_text(json.dumps(data))
    path.chmod(0o444)
    return path


def make_spec(
    *, challenge: str = CHALLENGE, commit: str, job_id: str = JOB_ID,
    operation: str = sup.OPERATION, expires_at: float | None = None,
    submitted_by: str = "fixture-writer",
) -> dict:
    now = time.time()
    return {
        "schema": JOB_SCHEMA,
        "job_id": job_id,
        "operation": operation,
        "args": {"challenge": challenge, "candidate_commit": commit},
        "submitted_by": submitted_by,
        "created_at": now,
        "expires_at": now + 900 if expires_at is None else expires_at,
    }


def request_text(spec: dict) -> str:
    return json.dumps(spec, indent=1) + "\n"


FAKE_PI_TEMPLATE = r'''#!/usr/bin/env python3
import json, os, subprocess, sys, time
MODE = {mode!r}
SOURCE = {source!r}
PATH = {path!r}
ARGV_PATH = {argv_path!r}
ENV_PATH = {env_path!r}
COUNTER_PATH = {counter_path!r}
PID_PATH = {pid_path!r}

with open(ARGV_PATH, "w") as fh:
    json.dump(sys.argv, fh)
with open(ENV_PATH, "w") as fh:
    json.dump(dict(os.environ), fh)
with open(COUNTER_PATH, "a") as fh:
    fh.write("invoked\n")

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()

if MODE == "descendant":
    child = subprocess.Popen(["sleep", "600"])
    with open(PID_PATH, "w") as fh:
        fh.write(str(child.pid))

for line in sys.stdin:
    try:
        record = json.loads(line)
    except Exception:
        continue
    rtype = record.get("type")
    if rtype == "prompt":
        if MODE == "hang":
            time.sleep(600)
        if MODE == "badfile":
            os.makedirs(os.path.dirname(PATH), exist_ok=True)
            with open(PATH, "w") as fh:
                fh.write("wrong content\n")
        elif MODE != "descendant":
            os.makedirs(os.path.dirname(PATH), exist_ok=True)
            with open(PATH, "w", newline="") as fh:
                fh.write(SOURCE)
        send({{"type": "response", "id": record.get("id"), "success": True}})
        if MODE == "descendant":
            time.sleep(600)
        send({{"type": "agent_settled"}})
    elif rtype == "get_last_assistant_text":
        send({{"type": "response", "id": record.get("id"), "success": True,
               "data": {{"text": "DONE"}}}})
'''


class FakePi:
    def __init__(self, tmp_path: Path, mode: str = "ok"):
        self.argv_path = tmp_path / "fake-pi-argv.json"
        self.env_path = tmp_path / "fake-pi-env.json"
        self.counter_path = tmp_path / "fake-pi-count.txt"
        self.pid_path = tmp_path / "fake-pi-descendant.pid"
        script = FAKE_PI_TEMPLATE.format(
            mode=mode,
            source=sup.PROBE_SOURCE,
            path=sup.PROBE_FILE,
            argv_path=str(self.argv_path),
            env_path=str(self.env_path),
            counter_path=str(self.counter_path),
            pid_path=str(self.pid_path),
        )
        self.path = tmp_path / f"fake-pi-{mode}"
        self.path.write_text(script)
        self.path.chmod(0o755)

    @property
    def calls(self) -> int:
        if not self.counter_path.exists():
            return 0
        return len(self.counter_path.read_text().splitlines())

    def argv(self) -> list[str]:
        return json.loads(self.argv_path.read_text())

    def env(self) -> dict[str, str]:
        return json.loads(self.env_path.read_text())


def _make_test_venv(child_root: Path, python_bin: str) -> Path:
    """Deterministic local venv for tests; production uses a pinned install."""
    if child_root.name == "candidate" and "-clone-" in child_root.parent.name:
        pass
    venv = child_root / ".venv"
    subprocess.run(
        (python_bin, "-m", "venv", str(venv)),
        check=True, capture_output=True,
    )
    major, minor = sys.version_info[:2]
    source_site = (
        Path(python_bin).absolute().parent.parent
        / "lib" / f"python{major}.{minor}" / "site-packages"
    )
    target_site = venv / "lib" / f"python{major}.{minor}" / "site-packages"
    # Copy only the test framework into the child venv: the child venv is
    # self-contained, not a .pth pointer back to the host environment.
    for pattern in (
        "pytest", "_pytest", "pluggy", "iniconfig", "packaging", "pygments",
        "py.py", "pytest-*", "pluggy-*", "iniconfig-*", "packaging-*",
        "pygments-*",
    ):
        for src in source_site.glob(pattern):
            dst = target_site / src.name
            if src.is_dir():
                shutil.copytree(src, dst, dirs_exist_ok=True)
            elif src.is_file():
                shutil.copy2(src, dst)
    return venv / "bin" / "python"


def make_paths(tmp_path: Path) -> dict[str, Path]:
    state_root = tmp_path / "state"
    control_workdir = tmp_path / "checkout"
    candidate_root = tmp_path / "candidate-copy"
    shutil.copytree(tmp_path / "candidate", candidate_root)
    return {
        "state_root": state_root,
        "control_workdir": control_workdir,
        "candidate_root": candidate_root,
    }


def install_test_grant(
    tmp_path: Path,
    paths: dict[str, Path],
    candidate_commit: str,
    *,
    challenge: str = CHALLENGE,
    expires_at: float | None = None,
    control_repo: str | None = None,
) -> tuple[dict, Path, str]:
    remote = make_control_remote(tmp_path / "grant-remote")
    data = sup.derive_commission_grant(
        {
            "attempt": sup.ATTEMPT,
            "baseline": candidate_commit,
            "deadline_epoch": time.time() + 3600,
            "closeout_reserve_s": 60,
            "max_remote_jobs": 1,
            "model_default": sup.DEVELOPMENT_MODEL,
            "private_control_repo": control_repo or str(remote),
            "control_branch": "main",
        },
        paths["candidate_root"],
        now=time.time(),
        challenge=challenge,
    )
    if expires_at is not None:
        data["expires_at"] = expires_at
    installed = sup.install_grant(paths["state_root"], data)
    return data, Path(installed["path"]), installed["sha256"]


# -- unit: paths, request parsing, grant/ledger authority ---------------------


def test_relative_paths_are_resolved_and_escapes_rejected(tmp_path):
    base = tmp_path / "base"
    base.mkdir()
    resolved = sup.resolve_owned_path("state", base=base)
    assert resolved == (base / "state").resolve()
    with pytest.raises(sup.SupervisorError, match="escape"):
        sup.resolve_owned_path("../outside", base=base)
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    with pytest.raises(sup.SupervisorError, match="symlink"):
        sup.resolve_owned_path(link, base=base)


def test_strict_json_rejects_nonfinite_and_duplicate_keys():
    with pytest.raises(sup.SupervisorError, match="non-finite"):
        sup.strict_json_loads(b'{"a": NaN}')
    with pytest.raises(sup.SupervisorError, match="duplicate"):
        sup.strict_json_loads(b'{"a": 1, "a": 2}')
    with pytest.raises(sup.SupervisorError, match="JSON"):
        sup.strict_json_loads(b"not json")
    assert sup.strict_json_loads(b'{"a": 1}') == {"a": 1}


def test_request_validation_binds_exact_operation_and_args():
    spec = make_spec(commit="b" * 40)
    assert sup.validate_request(spec)["operation"] == sup.OPERATION
    with pytest.raises(JobSpecError, match="unknown operation"):
        sup.validate_request(make_spec(commit="b" * 40, operation="arbitrary_shell"))
    with pytest.raises(JobSpecError, match="unknown args"):
        bad = make_spec(commit="b" * 40)
        bad["args"] = {"challenge": CHALLENGE, "candidate_commit": "b" * 40,
                       "task": "free form"}
        sup.validate_request(bad)
    with pytest.raises(JobSpecError):
        sup.validate_request(make_spec(commit="b" * 40, challenge="short"))


def test_grant_is_immutable_fresh_and_exactly_bound(tmp_path):
    _, head = make_candidate(tmp_path)
    paths = make_paths(tmp_path)
    spec = make_spec(commit=head)
    data, grant_path, _ = install_test_grant(tmp_path, paths, head)
    grant = sup.load_commission_grant(grant_path)
    assert grant_path.stat().st_mode & 0o222 == 0
    grant.check(spec, now=time.time())
    with pytest.raises(sup.SupervisorError, match="challenge"):
        grant.check(make_spec(commit=head, challenge="challenge-ffffffffffffffff"))
    with pytest.raises(sup.SupervisorError, match="candidate"):
        grant.check(make_spec(commit="c" * 40))
    with pytest.raises(sup.SupervisorError, match="operation"):
        grant.check(make_spec(commit=head, operation="status_report"))
    expired = sup.load_commission_grant(grant_path, now=data["expires_at"] + 1)
    with pytest.raises(sup.SupervisorError, match="expired"):
        expired.check(spec, now=data["expires_at"] + 1)
    # A second commissioning attempt may not overwrite or reuse the grant.
    with pytest.raises(sup.SupervisorError, match="already"):
        sup.install_grant(paths["state_root"], data)


def test_derive_grant_requires_readiness_window(tmp_path):
    _, head = make_candidate(tmp_path)
    with pytest.raises(sup.SupervisorError, match="readiness"):
        sup.derive_commission_grant(
            {
                "attempt": sup.ATTEMPT,
                "baseline": head,
                "deadline_epoch": time.time() + 60,
                "closeout_reserve_s": 10,
                "max_remote_jobs": 1,
                "model_default": sup.DEVELOPMENT_MODEL,
                "private_control_repo": "git@example.invalid:test/control.git",
                "control_branch": "main",
            },
            tmp_path / "candidate",
            now=time.time(),
        )


def test_missing_ledger_cannot_reset_consumed_authority(tmp_path):
    _, head = make_candidate(tmp_path)
    paths = make_paths(tmp_path)
    data, grant_path, grant_sha = install_test_grant(tmp_path, paths, head)
    grant = sup.load_commission_grant(grant_path)
    # Simulate a crash after durable consumption: the marker survives but
    # the ledger file was lost. A restart must fail closed, not reset.
    sup.ConsumptionMarker(paths["state_root"]).record_consumed(
        grant=grant, job_id=JOB_ID, count=1
    )
    result = sup.run_service(
        **paths, grant_path=grant_path, deadline_epoch=time.time() + 30,
        poll_interval=0.01, pi_bin=str(tmp_path / "never"),
        venv_factory=_make_test_venv,
    )
    assert result["verdict"] == "SUPERVISOR_STOP"
    assert "consumption" in json.dumps(result).lower()
    assert not (paths["state_root"] / "attempts").exists()


# -- integration: readiness, claim, execution, report, restart -----------------


def test_commission_happy_path_binds_claim_file_test_and_commit(tmp_path, monkeypatch):
    cand, head = make_candidate(tmp_path)
    paths = make_paths(tmp_path)
    remote = make_control_remote(tmp_path / "remote")
    outer = make_outer_grant(tmp_path, deadline_epoch=time.time() + 3600)
    fake = FakePi(tmp_path)
    for key in ("SSH_AUTH_SOCK", "GIT_SSH_COMMAND", "GITHUB_TOKEN",
                "GH_TOKEN", "GIT_ASKPASS", "SSH_ASKPASS",
                "GIT_CONFIG_GLOBAL", "PIP_INDEX_URL"):
        monkeypatch.setenv(key, "must-not-reach-child")
    monkeypatch.setenv("github_token", "must-not-reach-child")
    push_control_files(
        remote, tmp_path,
        {f"{sup.REQUEST_DIR}/{JOB_ID}.json": request_text(
            make_spec(commit=head))},
    )

    result = sup.run_commission(
        **paths,
        outer_grant_path=outer,
        deadline_epoch=time.time() + 1800,
        control_repo=str(remote),
        branch="main",
        pi_bin=str(fake.path),
        venv_factory=_make_test_venv,
        poll_interval=0.05,
        challenge=CHALLENGE,
    )
    assert result["schema_version"] == 1
    assert result["verdict"] == "REMOTE_EDIT_TEST_REPORTED"
    assert result["candidate_head"] == head
    job = result["job"]
    assert job["test_rc"] == 0
    assert job["file"] == sup.PROBE_FILE
    assert job["file_sha256"] == sup.PROBE_SHA256
    assert job["claim_sha256"]
    assert job["result_commit"] and len(job["result_commit"]) == 40
    assert fake.calls == 1
    assert result["grant_usage"] == {"consumed": 1, "limit": 1}

    # Readiness receipt is local, atomic and small.
    receipt = json.loads((paths["state_root"] / "READY_RECEIPT.json").read_text())
    assert receipt["readback"] == "PASS"
    assert receipt["path"] == sup.READY_PATH
    assert (paths["state_root"] / "READY_RECEIPT.json").stat().st_size <= 4096

    # The control repository has fresh attempt artifacts and the legacy
    # receipt/probe are byte-identical.
    checkout = paths["control_workdir"]
    git(checkout, "pull", "-q", "--rebase", "origin", "main")
    assert (checkout / sup.READY_PATH).is_file()
    assert (checkout / f"{sup.CLAIM_DIR}/{JOB_ID}.json").is_file()
    assert (checkout / f"{sup.REPORT_DIR}/{JOB_ID}.json").is_file()
    assert (checkout / f"{sup.TERMINAL_DIR}/{JOB_ID}.json").is_file()
    assert (checkout / "BRIDGE_READY.md").read_text() == "legacy receipt\n"
    assert (checkout / "probe.txt").read_text() == "legacy probe artifact\n"
    report = json.loads((checkout / f"{sup.REPORT_DIR}/{JOB_ID}.json").read_text())
    assert report["file_sha256"] == sup.PROBE_SHA256
    assert report["test_rc"] == 0
    assert report["invocation_model"] == sup.DEVELOPMENT_MODEL
    assert "submitted_by is metadata" in report["trust"]
    # No absolute local paths or raw source/log content in the report.
    assert str(tmp_path) not in json.dumps(report)
    assert sup.PROBE_SOURCE not in json.dumps(report)

    # Child argv/environment: pinned model, medium thinking, discovery off,
    # GitHub/SSH credentials stripped.
    argv = fake.argv()
    assert argv[0] == str(fake.path)
    assert "--thinking" in argv and "medium" in argv
    assert sup.DEVELOPMENT_MODEL in argv
    for flag in ("--no-extensions", "--no-skills", "--no-prompt-templates",
                 "--no-mcp", "--no-context-files"):
        assert flag in argv
    env = fake.env()
    for key in ("SSH_AUTH_SOCK", "GIT_SSH_COMMAND", "GITHUB_TOKEN",
                "GH_TOKEN", "GIT_ASKPASS", "SSH_ASKPASS",
                "GIT_CONFIG_GLOBAL", "PIP_INDEX_URL", "github_token"):
        assert key not in env
    assert str(tmp_path) not in json.dumps(report)


def test_second_request_after_restart_is_rejected_without_dispatch(tmp_path):
    _, head = make_candidate(tmp_path)
    paths = make_paths(tmp_path)
    remote = make_control_remote(tmp_path / "remote")
    outer = make_outer_grant(tmp_path, deadline_epoch=time.time() + 3600)
    fake = FakePi(tmp_path)
    push_control_files(
        remote, tmp_path,
        {f"{sup.REQUEST_DIR}/{JOB_ID}.json": request_text(make_spec(commit=head))},
    )
    first = sup.run_commission(
        **paths, outer_grant_path=outer,
        deadline_epoch=time.time() + 1800, control_repo=str(remote),
        branch="main", pi_bin=str(fake.path),
        venv_factory=_make_test_venv, poll_interval=0.05,
        challenge=CHALLENGE,
    )
    assert first["verdict"] == "REMOTE_EDIT_TEST_REPORTED"
    second_spec = make_spec(commit=head, job_id="probe-job-002")
    push_control_files(
        remote, tmp_path,
        {f"{sup.REQUEST_DIR}/{second_spec['job_id']}.json":
         request_text(second_spec)},
    )
    second = sup.run_service(
        **paths, grant_path=Path(first["grant"]["path"]),
        deadline_epoch=time.time() + 30, control_repo=str(remote),
        branch="main", pi_bin=str(fake.path),
        venv_factory=_make_test_venv, poll_interval=0.01,
    )
    assert second["verdict"] == "SUPERVISOR_STOP"
    assert fake.calls == 1
    checkout = paths["control_workdir"]
    git(checkout, "pull", "-q", "--rebase", "origin", "main")
    assert not (checkout / f"{sup.REPORT_DIR}/probe-job-002.json").exists()


def test_lost_claim_push_is_retried_without_execution(tmp_path, monkeypatch):
    _, head = make_candidate(tmp_path)
    paths = make_paths(tmp_path)
    remote = make_control_remote(tmp_path / "remote")
    outer = make_outer_grant(tmp_path, deadline_epoch=time.time() + 3600)
    fake = FakePi(tmp_path)
    push_control_files(
        remote, tmp_path,
        {f"{sup.REQUEST_DIR}/{JOB_ID}.json": request_text(make_spec(commit=head))},
    )
    real = sup.ServiceTransport.publish_bytes
    calls = {"n": 0}

    class Flaky(sup.ServiceTransport):
        def publish_bytes(self, relpath, data, message):
            if relpath.startswith(sup.CLAIM_DIR) and calls["n"] == 0:
                calls["n"] += 1
                raise sup.TransportError("simulated lost claim push")
            return real(self, relpath, data, message)

    # First run: claim publication fails after durable consumption. The
    # service stops without dispatch; the claim remains pending.
    first = sup.run_commission(
        **paths, outer_grant_path=outer,
        deadline_epoch=time.time() + 60, control_repo=str(remote),
        branch="main", pi_bin=str(fake.path),
        venv_factory=_make_test_venv, poll_interval=0.01,
        challenge=CHALLENGE, transport_factory=Flaky,
        max_polls=2,
    )
    assert first["verdict"] == "SUPERVISOR_STOP"
    assert fake.calls == 0
    # Restart: recovery republishes the claim and then dispatches once.
    second = sup.run_service(
        **paths, grant_path=Path(first["grant"]["path"]),
        deadline_epoch=time.time() + 120, control_repo=str(remote),
        branch="main", pi_bin=str(fake.path),
        venv_factory=_make_test_venv, poll_interval=0.01,
    )
    assert second["verdict"] == "REMOTE_EDIT_TEST_REPORTED"
    assert fake.calls == 1


def test_lost_report_push_recovers_without_redispatch(tmp_path, monkeypatch):
    _, head = make_candidate(tmp_path)
    paths = make_paths(tmp_path)
    remote = make_control_remote(tmp_path / "remote")
    outer = make_outer_grant(tmp_path, deadline_epoch=time.time() + 3600)
    fake = FakePi(tmp_path)
    push_control_files(
        remote, tmp_path,
        {f"{sup.REQUEST_DIR}/{JOB_ID}.json": request_text(make_spec(commit=head))},
    )
    real = sup.ServiceTransport.publish_bytes
    calls = {"n": 0}

    class Flaky(sup.ServiceTransport):
        def publish_bytes(self, relpath, data, message):
            if relpath.startswith(sup.REPORT_DIR) and calls["n"] == 0:
                calls["n"] += 1
                raise sup.SupervisorError("simulated lost report push")
            return real(self, relpath, data, message)

    first = sup.run_commission(
        **paths, outer_grant_path=outer,
        deadline_epoch=time.time() + 60, control_repo=str(remote),
        branch="main", pi_bin=str(fake.path),
        venv_factory=_make_test_venv, poll_interval=0.01,
        challenge=CHALLENGE, transport_factory=Flaky, max_polls=3,
    )
    assert first["verdict"] == "SUPERVISOR_STOP"
    assert fake.calls == 1
    # Restart: report is republished from the durable report-pending
    # record; the execution is never replayed.
    second = sup.run_service(
        **paths, grant_path=Path(first["grant"]["path"]),
        deadline_epoch=time.time() + 60, control_repo=str(remote),
        branch="main", pi_bin=str(fake.path),
        venv_factory=_make_test_venv, poll_interval=0.01,
    )
    assert second["verdict"] == "REMOTE_EDIT_TEST_REPORTED"
    assert fake.calls == 1
    checkout = paths["control_workdir"]
    git(checkout, "pull", "-q", "--rebase", "origin", "main")
    assert (checkout / f"{sup.REPORT_DIR}/{JOB_ID}.json").is_file()


def test_cancellation_before_dispatch_prevents_execution(tmp_path):
    _, head = make_candidate(tmp_path)
    paths = make_paths(tmp_path)
    remote = make_control_remote(tmp_path / "remote")
    outer = make_outer_grant(tmp_path, deadline_epoch=time.time() + 3600)
    fake = FakePi(tmp_path)
    push_control_files(
        remote, tmp_path,
        {
            f"{sup.REQUEST_DIR}/{JOB_ID}.json": request_text(make_spec(commit=head)),
            f"{sup.CANCEL_DIR}/{JOB_ID}.json": json.dumps({"job_id": JOB_ID}),
        },
    )
    result = sup.run_commission(
        **paths, outer_grant_path=outer,
        deadline_epoch=time.time() + 1800, control_repo=str(remote),
        branch="main", pi_bin=str(fake.path),
        venv_factory=_make_test_venv, poll_interval=0.01,
        challenge=CHALLENGE,
    )
    assert result["verdict"] == "SUPERVISOR_STOP"
    assert fake.calls == 0
    checkout = paths["control_workdir"]
    git(checkout, "pull", "-q", "--rebase", "origin", "main")
    report = json.loads((checkout / f"{sup.REPORT_DIR}/{JOB_ID}.json").read_text())
    assert report["state"] == "cancelled"


def test_expiry_publishes_terminal_receipt_and_returns_zero(tmp_path, capsys):
    _, head = make_candidate(tmp_path)
    paths = make_paths(tmp_path)
    remote = make_control_remote(tmp_path / "remote")
    outer = make_outer_grant(tmp_path, deadline_epoch=time.time() + 3600)
    fake = FakePi(tmp_path)
    # No request: readiness expires. Short poll interval keeps the test
    # deterministic; the grant still gets a fresh local install.
    rc = sup.main([
        "--commission", "--grant", str(outer),
        "--state-root", str(paths["state_root"]),
        "--control-workdir", str(paths["control_workdir"]),
        "--candidate-root", str(paths["candidate_root"]),
        "--deadline-epoch", str(time.time() + 1.2),
        "--control-repo", str(remote), "--branch", "main",
        "--pi-bin", str(fake.path), "--poll-interval", "0.05",
        "--challenge", CHALLENGE,
    ])
    assert rc == 0
    result = json.loads(
        (paths["state_root"] / "SUPERVISOR_RESULT.json").read_text()
    )
    assert result["verdict"] == "READY_EXPIRED"
    assert fake.calls == 0
    checkout = paths["control_workdir"]
    git(checkout, "pull", "-q", "--rebase", "origin", "main")
    terminal = list((checkout / sup.TERMINAL_DIR).glob("READY_EXPIRED-*.json"))
    assert len(terminal) == 1


def test_timeout_kills_descendant_and_latches_first_fault(tmp_path):
    _, head = make_candidate(tmp_path)
    paths = make_paths(tmp_path)
    remote = make_control_remote(tmp_path / "remote")
    outer = make_outer_grant(tmp_path, deadline_epoch=time.time() + 3600)
    fake = FakePi(tmp_path, mode="descendant")
    push_control_files(
        remote, tmp_path,
        {f"{sup.REQUEST_DIR}/{JOB_ID}.json": request_text(make_spec(commit=head))},
    )
    result = sup.run_commission(
        **paths, outer_grant_path=outer,
        deadline_epoch=time.time() + 1800, control_repo=str(remote),
        branch="main", pi_bin=str(fake.path),
        venv_factory=_make_test_venv, poll_interval=0.01,
        challenge=CHALLENGE, child_timeout=1.0,
    )
    assert result["verdict"] == "SUPERVISOR_STOP"
    assert result["first_fault"] is not None
    assert fake.calls == 1
    pid = int(fake.pid_path.read_text())
    deadline = time.time() + 5
    alive = True
    while time.time() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            alive = False
            break
        time.sleep(0.05)
    assert not alive, "descendant escaped the owned process group"


def test_status_is_lock_free_and_idle_has_no_execution_authority(tmp_path):
    _, _ = make_candidate(tmp_path)
    paths = make_paths(tmp_path)
    # Status of an absent service is truthful and does not create state.
    status = sup.status_service(paths["state_root"])
    assert status["status"] == "absent"
    assert status["process_owned"] is False
    assert status["remaining_authority"] is None
    # Idle start without a grant never touches the control repo or Pi.
    fake = FakePi(tmp_path)
    rc = sup.main([
        "start", "--idle", "--state-root", str(paths["state_root"]),
        "--control-workdir", str(paths["control_workdir"]),
        "--candidate-root", str(paths["candidate_root"]),
        "--deadline-epoch", str(time.time() + 0.5),
        "--pi-bin", str(fake.path), "--poll-interval", "0.05",
    ])
    assert rc == 0
    assert fake.calls == 0
    status = sup.status_service(paths["state_root"])
    assert status["status"] in ("idle", "stopped")
    assert status["execution_authority"] is False


def test_recovery_terminalizes_uncertain_execution_without_redispatch(tmp_path):
    _, head = make_candidate(tmp_path)
    paths = make_paths(tmp_path)
    remote = make_control_remote(tmp_path / "remote")
    outer = make_outer_grant(tmp_path, deadline_epoch=time.time() + 3600)
    fake = FakePi(tmp_path)
    push_control_files(
        remote, tmp_path,
        {f"{sup.REQUEST_DIR}/{JOB_ID}.json": request_text(make_spec(commit=head))},
    )
    data, grant_path, grant_sha = install_test_grant(
        tmp_path, paths, head, control_repo=str(remote)
    )
    # Durable claim + dispatch started, then the process died. No child
    # output/report exists: recovery must terminalize, never relaunch.
    grant = sup.load_commission_grant(grant_path)
    ledger = sup.Ledger(paths["state_root"] / "ledger.json")
    spec = make_spec(commit=head)
    attempt = {"attempt_id": grant.attempt_id,
               "grant_sha256": grant_sha, "job_limit": 1}
    with ledger as l:
        l.claim(spec, "worker-test", attempt=attempt,
                request_sha256="0" * 64)
        l.mark(JOB_ID, "running", dispatched=True)
    result = sup.recover_service(
        **paths, grant_path=grant_path,
        deadline_epoch=time.time() + 30, control_repo=str(remote),
        branch="main", pi_bin=str(fake.path),
        venv_factory=_make_test_venv,
    )
    assert fake.calls == 0
    assert result["verdict"] == "SUPERVISOR_STOP"
    entry = ledger.get(JOB_ID)
    assert entry["state"] == "failed"
    assert entry.get("interrupted") is True


def test_readiness_refuses_to_overwrite_existing_artifact(tmp_path):
    _, head = make_candidate(tmp_path)
    paths = make_paths(tmp_path)
    remote = make_control_remote(tmp_path / "remote")
    push_control_files(remote, tmp_path, {sup.READY_PATH: "already here\n"})
    outer = make_outer_grant(tmp_path, deadline_epoch=time.time() + 3600)
    fake = FakePi(tmp_path)
    result = sup.run_commission(
        **paths, outer_grant_path=outer,
        deadline_epoch=time.time() + 60, control_repo=str(remote),
        branch="main", pi_bin=str(fake.path),
        venv_factory=_make_test_venv, poll_interval=0.01,
        challenge=CHALLENGE,
    )
    assert result["verdict"] == "SUPERVISOR_STOP"
    assert fake.calls == 0
    checkout = paths["control_workdir"]
    git(checkout, "pull", "-q", "--rebase", "origin", "main")
    assert (checkout / sup.READY_PATH).read_text() == "already here\n"


def test_disposable_probe_source_rejects_unregistered_operation():
    """The exact disposable file the remote child must create is valid."""
    source = sup.PROBE_SOURCE
    assert source.endswith("\n")
    namespace: dict = {}
    exec(compile(source, sup.PROBE_FILE, "exec"), namespace)
    with pytest.raises(JobSpecError, match="unknown operation"):
        namespace["validate_spec"]({
            "schema": "nrg-control-job/1",
            "job_id": "disposable-qualification",
            "operation": "arbitrary_shell",
            "args": {},
            "submitted_by": "fixture",
            "created_at": 1,
            "expires_at": 2,
        })


# -- additional focused authority/lifecycle tests ----------------------------


def test_concurrent_worker_lock_is_exclusive(tmp_path):
    state = tmp_path / "state"
    with sup.ServiceLock(state):
        with pytest.raises(sup.ServiceBusy, match="another supervisor"):
            with sup.ServiceLock(state):
                pass


def test_revoked_grant_never_dispatches(tmp_path):
    _, head = make_candidate(tmp_path)
    paths = make_paths(tmp_path)
    remote = make_control_remote(tmp_path / "remote")
    fake = FakePi(tmp_path)
    push_control_files(
        remote, tmp_path,
        {f"{sup.REQUEST_DIR}/{JOB_ID}.json": request_text(make_spec(commit=head))},
    )
    data, grant_path, _ = install_test_grant(
        tmp_path, paths, head, control_repo=str(remote)
    )
    sup.revoke_service(paths["state_root"])
    result = sup.run_service(
        **paths, grant_path=grant_path,
        deadline_epoch=time.time() + 30, control_repo=str(remote),
        branch="main", pi_bin=str(fake.path),
        venv_factory=_make_test_venv, poll_interval=0.01,
    )
    assert result["verdict"] == "SUPERVISOR_STOP"
    assert fake.calls == 0
    # No claim was ever consumed.
    ledger = sup.Ledger(paths["state_root"] / "ledger.json")
    assert ledger.consumed(data["attempt"]) == 0


def test_malformed_request_is_rejected_then_valid_request_runs(tmp_path):
    _, head = make_candidate(tmp_path)
    paths = make_paths(tmp_path)
    remote = make_control_remote(tmp_path / "remote")
    outer = make_outer_grant(tmp_path, deadline_epoch=time.time() + 3600)
    fake = FakePi(tmp_path)
    valid = make_spec(commit=head, job_id="probe-job-002")
    push_control_files(
        remote, tmp_path,
        {
            f"{sup.REQUEST_DIR}/{JOB_ID}.json": "{not-json\n",
            f"{sup.REQUEST_DIR}/probe-job-002.json": request_text(valid),
        },
    )
    result = sup.run_commission(
        **paths, outer_grant_path=outer,
        deadline_epoch=time.time() + 60, control_repo=str(remote),
        branch="main", pi_bin=str(fake.path),
        venv_factory=_make_test_venv, poll_interval=0.01,
        challenge=CHALLENGE,
    )
    # One bad file is rejected without consuming authority; the valid
    # preauthorized request still runs.
    assert result["verdict"] == "REMOTE_EDIT_TEST_REPORTED"
    assert fake.calls == 1
    checkout = paths["control_workdir"]
    git(checkout, "pull", "-q", "--rebase", "origin", "main")
    rejection = json.loads(
        (checkout / f"{sup.REPORT_DIR}/{JOB_ID}.json").read_text()
    )
    assert rejection["state"] == "rejected"
    assert (checkout / f"{sup.REPORT_DIR}/probe-job-002.json").is_file()


def test_changed_ledger_attempt_fails_closed(tmp_path):
    _, head = make_candidate(tmp_path)
    paths = make_paths(tmp_path)
    remote = make_control_remote(tmp_path / "remote")
    fake = FakePi(tmp_path)
    push_control_files(
        remote, tmp_path,
        {f"{sup.REQUEST_DIR}/{JOB_ID}.json": request_text(make_spec(commit=head))},
    )
    _, grant_path, _ = install_test_grant(
        tmp_path, paths, head, control_repo=str(remote)
    )
    paths["state_root"].mkdir(parents=True, exist_ok=True)
    (paths["state_root"] / "ledger.json").write_text(json.dumps({
        "jobs": {},
        "attempt": {
            "attempt_id": "different-attempt",
            "grant_sha256": "0" * 64,
            "job_limit": 1,
            "consumed": 1,
        },
    }))
    result = sup.run_service(
        **paths, grant_path=grant_path,
        deadline_epoch=time.time() + 30, control_repo=str(remote),
        branch="main", pi_bin=str(fake.path),
        venv_factory=_make_test_venv, poll_interval=0.01,
    )
    assert result["verdict"] == "SUPERVISOR_STOP"
    assert fake.calls == 0


def test_forged_remote_report_is_not_adopted_or_overwritten(tmp_path):
    _, head = make_candidate(tmp_path)
    paths = make_paths(tmp_path)
    remote = make_control_remote(tmp_path / "remote")
    fake = FakePi(tmp_path)
    push_control_files(
        remote, tmp_path,
        {f"{sup.REQUEST_DIR}/{JOB_ID}.json": request_text(make_spec(commit=head))},
    )
    _, grant_path, grant_sha = install_test_grant(
        tmp_path, paths, head, control_repo=str(remote)
    )
    grant = sup.load_commission_grant(grant_path)
    ledger = sup.Ledger(paths["state_root"] / "ledger.json")
    spec = make_spec(commit=head)
    with ledger as l:
        l.claim(spec, "worker-test",
                attempt={"attempt_id": grant.attempt_id,
                         "grant_sha256": grant_sha, "job_limit": 1},
                request_sha256="0" * 64)
        l.mark(JOB_ID, "running", dispatched=True)
    report = {
        "schema": "nrg-control-report/1",
        "job_id": JOB_ID,
        "attempt": sup.ATTEMPT,
        "state": "completed",
        "verdict": "OK",
        "claim_sha256": "1" * 64,
        "candidate_base": head,
        "result_commit": "2" * 40,
        "file": sup.PROBE_FILE,
        "file_sha256": sup.PROBE_SHA256,
        "test_rc": 0,
        "invocation_model": sup.DEVELOPMENT_MODEL,
        "worker_id": sup.WORKER_ID,
        "grant_id": grant.grant_id,
        "trust": sup.TRUST,
        "test_summary": "1 passed",
        "expires_at": grant.expires_at,
        "updated_at": time.time(),
        "grant_usage": {"consumed": 1, "limit": 1},
    }
    raw_report = (json.dumps(report, indent=1, sort_keys=True) + "\n").encode()
    push_control_files(
        remote, tmp_path,
        {f"{sup.REPORT_DIR}/{JOB_ID}.json": raw_report.decode()},
    )
    result = sup.recover_service(
        **paths, grant_path=grant_path,
        deadline_epoch=time.time() + 30, control_repo=str(remote),
        branch="main", pi_bin=str(fake.path),
        venv_factory=_make_test_venv,
    )
    assert result["verdict"] == "SUPERVISOR_STOP"
    assert fake.calls == 0
    entry = ledger.get(JOB_ID)
    # Remote content is not authority: the forged completion is not adopted.
    assert entry["state"] == "running"
    assert entry.get("interrupted") is True
    assert entry["report"]["state"] == "failed"
    assert entry["report"]["verdict"] == "INTERRUPTED"
    checkout = paths["control_workdir"]
    git(checkout, "pull", "-q", "--rebase", "origin", "main")
    assert (checkout / f"{sup.REPORT_DIR}/{JOB_ID}.json").read_bytes() == raw_report


def test_start_status_stop_interface_terminates_owned_idle_process(tmp_path):
    _, head = make_candidate(tmp_path)
    paths = make_paths(tmp_path)
    proc = subprocess.Popen(
        [
            sys.executable, "-m", "nrg_control.supervisor", "start", "--idle",
            "--state-root", str(paths["state_root"]),
            "--control-workdir", str(paths["control_workdir"]),
            "--candidate-root", str(paths["candidate_root"]),
            "--deadline-epoch", str(time.time() + 30),
            "--poll-interval", "0.05",
        ],
        cwd=str(LAB_ROOT),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        deadline = time.time() + 10
        while time.time() < deadline:
            if (paths["state_root"] / "service.json").exists():
                break
            time.sleep(0.05)
        status = sup.status_service(paths["state_root"])
        assert status["status"] in ("idle", "polling")
        assert status["process_owned"] is True
        assert status["execution_authority"] is False
        stopped = sup.stop_service(paths["state_root"], timeout=10.0)
        assert stopped["stop_requested"] is True
        proc.wait(timeout=15)
        assert proc.returncode == 0
        assert sup.status_service(paths["state_root"])["process_owned"] is False
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


def test_stop_during_dispatch_terminates_child_group_and_writes_result(tmp_path):
    _, head = make_candidate(tmp_path)
    paths = make_paths(tmp_path)
    remote = make_control_remote(tmp_path / "remote")
    outer = make_outer_grant(tmp_path, deadline_epoch=time.time() + 3600)
    fake = FakePi(tmp_path, mode="descendant")
    push_control_files(
        remote, tmp_path,
        {f"{sup.REQUEST_DIR}/{JOB_ID}.json": request_text(make_spec(commit=head))},
    )
    proc = subprocess.Popen(
        [
            sys.executable, "-m", "nrg_control.supervisor", "--commission",
            "--grant", str(outer),
            "--state-root", str(paths["state_root"]),
            "--control-workdir", str(paths["control_workdir"]),
            "--candidate-root", str(paths["candidate_root"]),
            "--deadline-epoch", str(time.time() + 60),
            "--control-repo", str(remote), "--branch", "main",
            "--pi-bin", str(fake.path), "--poll-interval", "0.05",
            "--challenge", CHALLENGE,
        ],
        cwd=str(LAB_ROOT),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        deadline = time.time() + 15
        pid = None
        while time.time() < deadline:
            if fake.pid_path.exists():
                pid = int(fake.pid_path.read_text())
                break
            time.sleep(0.05)
        assert pid is not None, "child never started"
        stopped = sup.stop_service(paths["state_root"], timeout=10.0)
        assert stopped["stop_requested"] is True
        proc.wait(timeout=20)
        assert proc.returncode == 0
        result = json.loads(
            (paths["state_root"] / "SUPERVISOR_RESULT.json").read_text()
        )
        assert result["verdict"] == "SUPERVISOR_STOP"
        assert fake.calls == 1
        deadline = time.time() + 5
        alive = True
        while time.time() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                alive = False
                break
            time.sleep(0.05)
        assert not alive, "stopped child group was left running"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
