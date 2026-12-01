"""Focused tests for the bridge commissioning v2.3 corrections.

Covers only the changed authority boundary: repository-ACL trust model
(``submitted_by`` is metadata), immutable grant with absolute expiry,
pinned typed operation args, persistent grant-wide one-job consumption,
no-replay recovery, altered-request rejection, challenge/commit-bound
probe report and the pinned low-thinking model command line.

All fixtures are disposable local git repositories; no network and no
real credentials are used.
"""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest

from nrg_control.__main__ import run_cycle
from nrg_control.grant import Grant, GrantError
from nrg_control.jobs import (
    JOB_SCHEMA,
    PROBE_FACT,
    PROBE_FACT_SHA256,
    JobSpecError,
    validate_spec,
)
from nrg_control.ledger import Ledger, LedgerConflict
from nrg_control.transport import CONTROL_BRANCH, GitTransport
from nrg_control.worker import (
    WORKER_MODEL,
    PiRpcWorker,
    RpcWorkerError,
)

CHALLENGE = "challenge-abc1234567890"
ATTEMPT = "test-attempt"


def grant_data(**overrides) -> dict:
    data = {
        "attempt_id": ATTEMPT,
        "expires_at": time.time() + 7200,
        "control_repo": "git@github.com:example-owner/control-fixture.git",
        "control_branch": CONTROL_BRANCH,
        "max_total_jobs": 1,
        "model": WORKER_MODEL,
        "rpc_thinking": "low",
        "authorized_submitters": ["chatgpt-operator"],
        "allowed_operations": ["bridge_probe"],
        "pinned_args": {
            "bridge_probe": {
                "challenge": CHALLENGE,
                "candidate_commit": "a" * 40,
            }
        },
        "max_job_age_seconds": 3600,
        "max_report_bytes": 1024,
        "worker_deadline_seconds": 120,
    }
    data.update(overrides)
    return data


def make_spec(commit: str, **overrides) -> dict:
    now = time.time()
    spec = {
        "schema": JOB_SCHEMA,
        "job_id": "probe-001",
        "operation": "bridge_probe",
        "args": {"challenge": CHALLENGE, "candidate_commit": commit},
        "submitted_by": "chatgpt-operator",
        "created_at": now,
        "expires_at": now + 1800,
    }
    spec.update(overrides)
    return spec


def make_grant(tmp_path: Path, **overrides) -> Path:
    path = tmp_path / "grant.json"
    path.write_text(json.dumps(grant_data(**overrides)))
    path.chmod(0o444)
    return path


def make_candidate(tmp_path: Path) -> tuple[Path, str]:
    cand = tmp_path / "candidate"
    cand.mkdir()
    subprocess.run(("git", "init", "-q", str(cand)), check=True)
    subprocess.run(
        ("git", "-C", str(cand), "config", "user.name", "c"),
        check=True, capture_output=True,
    )
    subprocess.run(
        ("git", "-C", str(cand), "config", "user.email", "c@c"),
        check=True, capture_output=True,
    )
    subprocess.run(
        ("git", "-C", str(cand), "commit", "--allow-empty", "-qm", "c"),
        check=True, capture_output=True,
    )
    head = subprocess.run(
        ("git", "-C", str(cand), "rev-parse", "HEAD"),
        check=True, capture_output=True, text=True,
    ).stdout.strip()
    return cand, head


# -- typed operation schema ---------------------------------------------------


def test_bridge_probe_args_are_typed_and_bounded():
    make_spec("a" * 40)
    validate_spec(make_spec("a" * 40))
    with pytest.raises(JobSpecError, match="challenge"):
        validate_spec(make_spec("a" * 40, args={"challenge": "short",
                                                "candidate_commit": "a" * 40}))
    with pytest.raises(JobSpecError, match="candidate_commit"):
        validate_spec(make_spec("a" * 40, args={
            "challenge": CHALLENGE, "candidate_commit": "not-a-hash"}))
    with pytest.raises(JobSpecError, match="unknown args"):
        validate_spec(make_spec("a" * 40, args={
            "challenge": CHALLENGE, "candidate_commit": "a" * 40,
            "question": "free-form"}))
    # No operation accepts a command/script/prompt field.
    with pytest.raises(JobSpecError, match="unknown spec fields"):
        validate_spec(make_spec("a" * 40, command="rm -rf /"))


# -- immutable grant with absolute expiry and pinned args --------------------


def test_grant_must_be_locally_installed_read_only(tmp_path):
    writable = tmp_path / "grant.json"
    writable.write_text(json.dumps(grant_data()))
    with pytest.raises(GrantError, match="writable"):
        Grant.load(writable)
    writable.chmod(0o444)
    Grant.load(writable)
    link = tmp_path / "link.json"
    link.symlink_to(writable)
    with pytest.raises(GrantError, match="symlink"):
        Grant.load(link)


def test_grant_absolute_expiry_is_enforced():
    now = time.time()
    grant = Grant(grant_data(expires_at=now - 1))
    assert not grant.is_live(now=now)
    with pytest.raises(GrantError, match="grant has expired"):
        grant.check(make_spec("a" * 40), now=now)
    live = Grant(grant_data(expires_at=now + 100))
    with pytest.raises(GrantError, match="exceeds the grant expiry"):
        live.check(make_spec("a" * 40, expires_at=now + 500), now=now)


def test_grant_pins_exact_operation_args():
    commit = "b" * 40
    grant = Grant(
        grant_data(
            pinned_args={
                "bridge_probe": {
                    "challenge": CHALLENGE, "candidate_commit": commit,
                }
            }
        )
    )
    grant.check(make_spec(commit))
    with pytest.raises(GrantError, match="pinned grant args"):
        grant.check(make_spec("c" * 40))
    with pytest.raises(GrantError, match="out of grant scope"):
        grant.check(
            make_spec(commit, operation="status_report", args={})
        )


# -- persistent grant-wide one-job consumption -------------------------------


def test_second_job_rejected_after_restart(tmp_path):
    ledger_path = tmp_path / "ledger.json"
    attempt = {
        "attempt_id": ATTEMPT,
        "grant_sha256": "g" * 64,
        "job_limit": 1,
    }
    with Ledger(ledger_path) as ledger:
        ledger.claim(make_spec("a" * 40), "w1", attempt=attempt)
        assert ledger.consumed(ATTEMPT) == 1
    # Fresh process/objects: the consumption is on disk, not in memory.
    with Ledger(ledger_path) as ledger:
        assert ledger.consumed(ATTEMPT) == 1
        with pytest.raises(LedgerConflict, match="job limit reached"):
            ledger.claim(
                make_spec("a" * 40, job_id="probe-002"),
                "w2",
                attempt=attempt,
            )
        with pytest.raises(LedgerConflict, match="different attempt"):
            ledger.claim(
                make_spec("a" * 40, job_id="probe-003"),
                "w2",
                attempt={**attempt, "attempt_id": "other-attempt"},
            )
        with pytest.raises(LedgerConflict, match="grant changed"):
            ledger.claim(
                make_spec("a" * 40, job_id="probe-004"),
                "w2",
                attempt={**attempt, "grant_sha256": "h" * 64},
            )


# -- local git transport fixture ---------------------------------------------


@pytest.fixture()
def remote(tmp_path: Path) -> Path:
    bare = tmp_path / "control-remote.git"
    bare.mkdir()
    subprocess.run(
        ("git", "init", "--bare", "--initial-branch", CONTROL_BRANCH, str(bare)),
        check=True, capture_output=True,
    )
    seed = tmp_path / "seed"
    seed.mkdir()
    subprocess.run(
        ("git", "init", "-q", "--initial-branch", CONTROL_BRANCH, str(seed)),
        check=True, capture_output=True,
    )
    for key, value in (("user.name", "s"), ("user.email", "s@seed")):
        subprocess.run(
            ("git", "-C", str(seed), "config", key, value),
            check=True, capture_output=True,
        )
    subprocess.run(
        ("git", "-C", str(seed), "commit", "--allow-empty", "-qm", "init"),
        check=True, capture_output=True,
    )
    subprocess.run(
        ("git", "-C", str(seed), "remote", "add", "origin", str(bare)),
        check=True, capture_output=True,
    )
    subprocess.run(
        ("git", "-C", str(seed), "push", "-q", "origin", CONTROL_BRANCH),
        check=True, capture_output=True,
    )
    return bare


def _push(remote: Path, tmp_path: Path, files: dict[str, str]) -> None:
    submitter = tmp_path / "submitter"
    if not (submitter / ".git").exists():
        subprocess.run(
            ("git", "clone", "-q", "--branch", CONTROL_BRANCH,
             str(remote), str(submitter)),
            check=True, capture_output=True,
        )
    else:
        subprocess.run(
            ("git", "-C", str(submitter), "pull", "-q", "--rebase",
             "origin", CONTROL_BRANCH),
            check=True, capture_output=True,
        )
    for rel, content in files.items():
        path = submitter / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
    subprocess.run(
        ("git", "-C", str(submitter), "add", "-A"),
        check=True, capture_output=True,
    )
    subprocess.run(
        ("git", "-C", str(submitter),
         "-c", "user.name=t", "-c", "user.email=t@t",
         "commit", "-qm", "request"),
        check=True, capture_output=True,
    )
    subprocess.run(
        ("git", "-C", str(submitter), "push", "-q", "origin", CONTROL_BRANCH),
        check=True, capture_output=True,
    )


class StubWorker:
    def __init__(self, text: str = ""):
        self.text = text
        self.calls: list[dict] = []

    def run_job(self, spec, *, deadline_seconds):
        self.calls.append(spec)
        return self.text

    def stop(self):
        pass


def _transport(tmp_path: Path, remote: Path, branch: str = CONTROL_BRANCH):
    return GitTransport(tmp_path / "control-work", str(remote), branch=branch)


def _probe_text(commit: str) -> str:
    return f"commit={commit}\nchallenge={CHALLENGE}\nfact={PROBE_FACT}\n"


# -- cycle: one consumed job, bound report, no replay ------------------------


def test_probe_cycle_publishes_bound_report(remote, tmp_path):
    cand, head = make_candidate(tmp_path)
    _push(remote, tmp_path,
          {"requests/probe-001.json": json.dumps(make_spec(head), indent=1)})
    grant = Grant.load(make_grant(
        tmp_path,
        pinned_args={"bridge_probe": {
            "challenge": CHALLENGE, "candidate_commit": head}},
    ))
    stub = StubWorker(_probe_text(head))
    results = run_cycle(
        transport=_transport(tmp_path, remote),
        ledger_path=tmp_path / "ledger.json",
        grant=grant,
        worker=stub,
        worker_cwd=cand,
    )
    assert results == {"probe-001": "completed"}
    assert len(stub.calls) == 1
    report = json.loads(
        (_transport(tmp_path, remote).workdir / "reports" / "probe-001.json")
        .read_text()
    )
    assert report["state"] == "completed"
    assert report["verdict"] == "OK"
    assert report["attempt_id"] == ATTEMPT
    assert report["challenge"] == CHALLENGE
    assert report["candidate_commit"] == head
    assert report["fact_sha256"] == PROBE_FACT_SHA256
    assert report["head"] == head
    assert report["expires_at"] <= grant.expires_at


def test_wrong_probe_reply_is_not_success(remote, tmp_path):
    cand, head = make_candidate(tmp_path)
    _push(remote, tmp_path,
          {"requests/probe-001.json": json.dumps(make_spec(head), indent=1)})
    grant = Grant.load(make_grant(
        tmp_path,
        pinned_args={"bridge_probe": {
            "challenge": CHALLENGE, "candidate_commit": head}},
    ))
    stub = StubWorker("commit=wrong\nchallenge=wrong\nfact=nope")
    results = run_cycle(
        transport=_transport(tmp_path, remote),
        ledger_path=tmp_path / "ledger.json",
        grant=grant,
        worker=stub,
        worker_cwd=cand,
    )
    assert results == {"probe-001": "failed"}
    report = json.loads(
        (_transport(tmp_path, remote).workdir / "reports" / "probe-001.json")
        .read_text()
    )
    assert report["verdict"] == "PROBE_MISMATCH"
    assert report["state"] == "failed"


def test_second_request_after_restart_is_rejected_without_dispatch(
    remote, tmp_path
):
    cand, head = make_candidate(tmp_path)
    _push(remote, tmp_path,
          {"requests/probe-001.json": json.dumps(make_spec(head), indent=1)})
    grant = Grant.load(make_grant(
        tmp_path,
        pinned_args={"bridge_probe": {
            "challenge": CHALLENGE, "candidate_commit": head}},
    ))
    stub = StubWorker(_probe_text(head))
    transport = _transport(tmp_path, remote)
    ledger_path = tmp_path / "ledger.json"
    first = run_cycle(
        transport=transport, ledger_path=ledger_path, grant=grant,
        worker=stub, worker_cwd=cand,
    )
    assert first == {"probe-001": "completed"}

    # A second, different request arrives after the first job completed.
    spec2 = make_spec(head, job_id="probe-002")
    spec2["args"] = {"challenge": "another-challenge-9876",
                     "candidate_commit": head}
    _push(remote, tmp_path,
          {"requests/probe-002.json": json.dumps(spec2, indent=1)})
    second = run_cycle(
        transport=transport, ledger_path=ledger_path, grant=grant,
        worker=stub, worker_cwd=cand,
    )
    assert second == {"probe-002": "rejected"}
    assert len(stub.calls) == 1  # no second dispatch, even after restart
    report = json.loads(
        (transport.workdir / "reports" / "probe-002.json").read_text()
    )
    assert report["verdict"] == "GRANT_EXHAUSTED"
    assert report["state"] == "rejected"


def test_altered_request_is_rejected_before_dispatch(remote, tmp_path):
    commit = "d" * 40
    _push(remote, tmp_path,
          {"requests/probe-001.json": json.dumps(make_spec(commit), indent=1)})
    grant = Grant.load(make_grant(
        tmp_path,
        pinned_args={"bridge_probe": {
            "challenge": CHALLENGE, "candidate_commit": commit}},
    ))
    transport = _transport(tmp_path, remote)
    stub = StubWorker(_probe_text(commit))
    real_publish = transport.publish_claim

    def publish_and_tamper(spec, worker_id):
        real_publish(spec, worker_id)
        path = transport.workdir / "requests" / f"{spec['job_id']}.json"
        altered = dict(spec)
        altered["args"] = {"challenge": CHALLENGE,
                           "candidate_commit": "e" * 40}
        path.write_text(json.dumps(altered))

    transport.publish_claim = publish_and_tamper
    results = run_cycle(
        transport=transport,
        ledger_path=tmp_path / "ledger.json",
        grant=grant,
        worker=stub,
        worker_cwd=None,
    )
    assert results == {"probe-001": "rejected"}
    assert stub.calls == []
    # Dirty transport is now fail-closed even for a rejection publication.
    # The durable ledger retains the precise reason; no tampered bytes pushed.
    entry = json.loads((tmp_path / "ledger.json").read_text())["jobs"]["probe-001"]
    assert entry["state"] == "failed"
    assert entry["error"] == "request altered after the claim"
    assert not (transport.workdir / "reports" / "probe-001.json").exists()
    assert transport.remote_bytes("reports/probe-001.json") is None
    assert transport.remote_bytes("requests/probe-001.json") != (transport.workdir / "requests/probe-001.json").read_bytes()


# -- pinned model command line, no fallback ----------------------------------


def test_worker_argv_pins_model_and_low_thinking(tmp_path):
    worker = PiRpcWorker(cwd=tmp_path)
    argv = worker.build_argv(("read",))
    assert WORKER_MODEL == "ollama/deepseek-v4.1-flash:cloud"
    assert argv[argv.index("--model") + 1] == WORKER_MODEL
    assert argv[argv.index("--thinking") + 1] == "low"
    assert argv[argv.index("--tools") + 1] == "read"
    assert "--models" not in argv  # no cycling/fallback list
    env = worker._child_env()
    assert env["PI_PROVIDER"] == "ollama"
    assert env["PI_MODEL"] == "deepseek-v4.1-flash:cloud"
    assert env["PI_REASONING_LEVEL"] == "low"
    with pytest.raises(RpcWorkerError, match="no fallback"):
        PiRpcWorker(cwd=tmp_path, model="ollama/glm-5.3:cloud")
    with pytest.raises(RpcWorkerError, match="low"):
        PiRpcWorker(cwd=tmp_path, thinking="high")


# -- fail-closed configuration and hard report cap ---------------------------


def test_grant_requires_explicit_operations_and_pinned_probe(tmp_path):
    data = grant_data()
    data.pop("allowed_operations")
    with pytest.raises(GrantError, match="allowed_operations"):
        Grant(data)
    data = grant_data()
    data.pop("pinned_args")
    with pytest.raises(GrantError, match="pinned_args"):
        Grant(data)


def test_report_document_capped_and_expiry_validated():
    from nrg_control.sanitize import SanitizationError, sanitize_report

    report = sanitize_report(
        {
            "job_id": "j",
            "state": "completed",
            "verdict": "OK",
            "text": "x" * 10_000,
            "summary": "y" * 1_000,
            "expires_at": time.time() + 60,
        },
        max_bytes=256,
    )
    assert len(json.dumps(report).encode("utf-8")) <= 256
    with pytest.raises(SanitizationError, match="finite number"):
        sanitize_report({"job_id": "j", "expires_at": float("inf")}, 256)


def test_malformed_request_without_spec_is_rejected(remote, tmp_path):
    _push(remote, tmp_path,
          {"requests/broken.json": "{not valid json"})
    transport = _transport(tmp_path, remote)
    grant = Grant.load(make_grant(tmp_path))
    stub = StubWorker()
    results = run_cycle(
        transport=transport,
        ledger_path=tmp_path / "ledger.json",
        grant=grant,
        worker=stub,
    )
    assert list(results.values()) == ["rejected"]
    assert stub.calls == []
    reports = list((transport.workdir / "reports").glob("*.json"))
    assert len(reports) == 1
    report = json.loads(reports[0].read_text())
    assert report["verdict"] == "MALFORMED"
    assert report["expires_at"] == grant.expires_at
