"""Contract tests for the A1.2 control transport: grant, ledger, replay,
restart recovery, cancellation and sanitization. Uses disposable local git
fixtures only; no network, no real GitHub, no credentials.
"""

from __future__ import annotations

import json
import subprocess
import time
from pathlib import Path

import pytest

from nrg_control.grant import Grant, GrantError
from nrg_control.jobs import (
    JOB_SCHEMA,
    JobSpecError,
    spec_sha256,
    validate_spec,
)
from nrg_control.ledger import Ledger, LedgerConflict
from nrg_control.sanitize import SanitizationError, sanitize_report, sanitize_text
from nrg_control.transport import CONTROL_BRANCH, GitTransport, TransportError


def make_spec(**overrides) -> dict:
    now = time.time()
    spec = {
        "schema": JOB_SCHEMA,
        "job_id": "job-001",
        "operation": "status_report",
        "args": {},
        "submitted_by": "chatgpt-operator",
        "created_at": now,
        "expires_at": now + 3600,
    }
    spec.update(overrides)
    return spec


def make_grant_data(**overrides) -> dict:
    data = {
        "attempt_id": "test-attempt",
        "expires_at": time.time() + 7200,
        "control_repo": "git@github.com:example-owner/control-fixture.git",
        "control_branch": "control",
        "max_total_jobs": 1,
        "model": "ollama/deepseek-v4.1-flash:cloud",
        "rpc_thinking": "low",
        "authorized_submitters": ["chatgpt-operator"],
        "allowed_operations": ["status_report", "review_readonly"],
        "max_job_age_seconds": 3600,
        "max_report_bytes": 1024,
        "worker_deadline_seconds": 120,
    }
    data.update(overrides)
    return data


def make_grant(tmp_path: Path, **overrides) -> Path:
    grant = tmp_path / "grant.json"
    grant.write_text(json.dumps(make_grant_data(**overrides)))
    grant.chmod(0o444)
    return grant


# -- spec validation ---------------------------------------------------------


def test_malformed_specs_rejected():
    assert pytest.raises(JobSpecError, validate_spec, "not-a-dict")
    assert pytest.raises(JobSpecError, validate_spec, {"schema": "wrong"})
    assert pytest.raises(JobSpecError, validate_spec, make_spec(job_id="bad id!"))
    assert pytest.raises(
        JobSpecError, validate_spec, make_spec(operation="arbitrary_shell")
    )
    # Unknown fields are rejected: nothing can be smuggled past the schema.
    with pytest.raises(JobSpecError, match="unknown spec fields"):
        validate_spec(make_spec(command="rm -rf /"))
    with pytest.raises(JobSpecError, match="unknown args"):
        validate_spec(
            make_spec(operation="review_readonly", args={"script": "x.sh"})
        )
    with pytest.raises(JobSpecError, match="expires_at"):
        validate_spec(make_spec(expires_at=time.time() - 10))


def test_spec_hash_is_content_identity():
    a = make_spec()
    b = dict(a)
    assert spec_sha256(a) == spec_sha256(b)
    b = dict(a)
    b["args"] = {"paths": ["x"], "question": "q"}
    assert spec_sha256(a) != spec_sha256(b)
    # The content hash excludes the job ID: same body, new ID is a replay.
    from nrg_control.jobs import content_sha256

    replay = dict(a)
    replay["job_id"] = "job-002"
    assert content_sha256(replay) == content_sha256(a)


# -- grant ----------------------------------------------------------------------


def test_grant_rejects_unauthorized_and_out_of_scope(tmp_path):
    grant = Grant.load(make_grant(tmp_path))
    with pytest.raises(GrantError, match="not authorized"):
        grant.check(make_spec(submitted_by="anonymous"))
    with pytest.raises(GrantError, match="out of grant scope"):
        grant.check(
            Grant(
                make_grant_data(
                    allowed_operations=["status_report"],
                )
            ).check(
                make_spec(
                    operation="review_readonly",
                    args={"paths": ["a"], "question": "q"},
                )
            )
        )


def test_grant_rejects_stale_and_expired_jobs(tmp_path):
    grant = Grant.load(make_grant(tmp_path))
    stale = make_spec(created_at=time.time() - 7200)
    with pytest.raises(GrantError, match="stale"):
        grant.check(stale)
    expired = make_spec(expires_at=time.time() - 1)
    with pytest.raises(GrantError, match="expired"):
        grant.check(expired)


# -- ledger: dedup, replay, changed content, durable claim ------------------------


def test_ledger_rejects_duplicate_ids_and_replays(tmp_path):
    ledger_path = tmp_path / "ledger.json"
    spec = make_spec()
    with Ledger(ledger_path) as ledger:
        ledger.claim(spec, "w1")
    with Ledger(ledger_path) as ledger:
        with pytest.raises(LedgerConflict, match="duplicate"):
            ledger.claim(spec, "w1")
        # Same content under a new ID is a replay.
        replay = dict(spec)
        replay["job_id"] = "job-002"
        with pytest.raises(LedgerConflict, match="replay"):
            ledger.claim(replay, "w1")
        # Changed content for a known job is rejected.
        changed = dict(spec)
        changed["args"] = {"paths": ["x"], "question": "q"}
        with pytest.raises(LedgerConflict, match="different content"):
            ledger.claim(changed, "w1")


def test_claim_is_durable_before_acknowledgment(tmp_path):
    ledger_path = tmp_path / "ledger.json"
    spec = make_spec()
    with Ledger(ledger_path) as ledger:
        record = ledger.claim(spec, "w1")
    # The claim survives as a plain file without any process running.
    data = json.loads(ledger_path.read_text())
    assert data["jobs"]["job-001"]["state"] == "claimed"
    assert record["spec_sha256"] == spec_sha256(spec)


def test_ledger_lock_is_exclusive(tmp_path):
    ledger_path = tmp_path / "ledger.json"
    outer = Ledger(ledger_path)
    with outer:
        with pytest.raises(OSError):
            with Ledger(ledger_path):
                pass  # second holder must fail to take the lock


def test_terminal_jobs_are_immutable(tmp_path):
    ledger_path = tmp_path / "ledger.json"
    with Ledger(ledger_path) as ledger:
        ledger.claim(make_spec(), "w1")
        ledger.mark("job-001", "completed")
        with pytest.raises(LedgerConflict):
            ledger.mark("job-001", "running")


# -- restart recovery -------------------------------------------------------------


def test_restart_recovery_uses_ledger_not_memory(tmp_path):
    ledger_path = tmp_path / "ledger.json"
    with Ledger(ledger_path) as ledger:
        ledger.claim(make_spec(), "w1")
    # Simulate a crash: no unlock, no in-memory state, fresh process.
    with Ledger(ledger_path) as ledger:
        assert ledger.adoptable() == ["job-001"]
        entry = ledger.get("job-001")
        # Re-adoption re-executes the same durable spec; the claim record
        # means no second worker can ever claim the same ID again.
        with pytest.raises(LedgerConflict):
            ledger.claim(entry["spec"], "w2")


# -- sanitization -----------------------------------------------------------------


def test_sanitize_text_redacts_home_and_rejects_credentials(tmp_path):
    text = f"reviewed {tmp_path} under {Path.home()}/projects/x"
    clean = sanitize_text(text, 4096)
    assert str(Path.home()) not in clean
    assert "<HOME>" in clean
    with pytest.raises(SanitizationError):
        sanitize_text("token: sk-abcdefabcdefabcdefabcdef123", 4096)
    with pytest.raises(SanitizationError):
        sanitize_text("-----BEGIN OPENSSH PRIVATE KEY-----", 4096)


def test_sanitize_report_is_compact_and_capped():
    report = sanitize_report(
        {"job_id": "j", "state": "completed", "text": "x" * 10_000},
        max_bytes=256,
    )
    assert len(report["text"]) <= 256
    assert set(report) <= {"job_id", "state", "verdict", "summary", "text",
                           "updated_at"}


# -- local git transport fixture ---------------------------------------------------


@pytest.fixture()
def control_remote(tmp_path: Path):
    """A local bare repository standing in for the private control repo."""
    remote = tmp_path / "control-remote.git"
    remote.mkdir()
    subprocess.run(
        ("git", "init", "--bare", "--initial-branch", CONTROL_BRANCH, str(remote)),
        check=True, capture_output=True,
    )
    seed = tmp_path / "seed"
    seed.mkdir()
    subprocess.run(
        ("git", "-C", str(seed), "init", "--initial-branch", CONTROL_BRANCH),
        check=True, capture_output=True,
    )
    subprocess.run(
        ("git", "-C", str(seed), "config", "user.name", "seed"),
        check=True, capture_output=True,
    )
    subprocess.run(
        ("git", "-C", str(seed), "config", "user.email", "seed@seed"),
        check=True, capture_output=True,
    )
    subprocess.run(
        ("git", "-C", str(seed), "commit", "--allow-empty", "-m", "init"),
        check=True, capture_output=True,
    )
    subprocess.run(
        ("git", "-C", str(seed), "remote", "add", "origin", str(remote)),
        check=True, capture_output=True,
    )
    subprocess.run(
        ("git", "-C", str(seed), "push", "origin", CONTROL_BRANCH),
        check=True, capture_output=True,
    )
    return remote


def _push_request(remote: Path, tmp_path: Path, spec: dict) -> None:
    submitter = tmp_path / "submitter"
    if not (submitter / ".git").exists():
        subprocess.run(
            ("git", "clone", "--branch", CONTROL_BRANCH, str(remote),
             str(submitter)),
            check=True, capture_output=True,
        )
    else:
        subprocess.run(
            ("git", "-C", str(submitter), "pull", "--rebase", "origin",
             CONTROL_BRANCH),
            check=True, capture_output=True,
        )
    requests = submitter / "requests"
    requests.mkdir(exist_ok=True)
    (requests / f"{spec['job_id']}.json").write_text(json.dumps(spec, indent=1))
    subprocess.run(
        ("git", "-C", str(submitter), "add", "-A"), check=True,
        capture_output=True,
    )
    subprocess.run(
        ("git", "-C", str(submitter),
         "-c", "user.name=t", "-c", "user.email=t@t",
         "commit", "-m", "request"),
        check=True, capture_output=True,
    )
    subprocess.run(
        ("git", "-C", str(submitter), "push", "origin", CONTROL_BRANCH),
        check=True, capture_output=True,
    )


class StubWorker:
    """Deterministic stand-in for the Pi RPC worker in transport tests."""

    def __init__(self, text: str = "stub report"):
        self.text = text
        self.calls: list[dict] = []

    def run_job(self, spec, *, deadline_seconds):
        self.calls.append(spec)
        return self.text

    def stop(self):
        pass


def test_transport_cycle_claims_and_reports(control_remote, tmp_path):
    from nrg_control.__main__ import run_cycle

    spec = make_spec()
    _push_request(control_remote, tmp_path, spec)
    transport = GitTransport(
        tmp_path / "control-work", str(control_remote)
    )
    grant = Grant.load(make_grant(tmp_path))
    stub = StubWorker("all clear")
    results = run_cycle(
        transport=transport,
        ledger_path=tmp_path / "ledger.json",
        grant=grant,
        worker=stub,
    )
    assert results == {"job-001": "completed"}
    assert len(stub.calls) == 1
    report = json.loads(
        (transport.workdir / "reports" / "job-001.json").read_text()
    )
    assert report["state"] == "completed"
    claim = json.loads(
        (transport.workdir / "claims" / "job-001.json").read_text()
    )
    assert claim["job_id"] == "job-001"


def test_transport_rejects_unauthorized_jobs(control_remote, tmp_path):
    from nrg_control.__main__ import run_cycle

    _push_request(control_remote, tmp_path, make_spec(submitted_by="stranger"))
    transport = GitTransport(tmp_path / "control-work", str(control_remote))
    grant = Grant.load(make_grant(tmp_path))
    stub = StubWorker()
    results = run_cycle(
        transport=transport,
        ledger_path=tmp_path / "ledger.json",
        grant=grant,
        worker=stub,
    )
    assert results == {"job-001": "rejected"}
    assert stub.calls == []  # no unauthorized job is ever executed
    report = json.loads(
        (transport.workdir / "reports" / "job-001.json").read_text()
    )
    assert report["state"] == "rejected"


def test_transport_rejects_malformed_and_replayed(control_remote, tmp_path):
    from nrg_control.__main__ import run_cycle

    # 1. A request naming an unknown operation is malformed: it must be
    #    rejected and never executed.
    bad = make_spec(operation="run_arbitrary_script")
    _push_request(control_remote, tmp_path, bad)
    transport = GitTransport(tmp_path / "control-work", str(control_remote))
    grant = Grant.load(make_grant(tmp_path))
    stub = StubWorker()
    results = run_cycle(
        transport=transport,
        ledger_path=tmp_path / "ledger.json",
        grant=grant,
        worker=stub,
    )
    assert results == {"job-001": "rejected"}
    assert stub.calls == []
    report = json.loads(
        (transport.workdir / "reports" / "job-001.json").read_text()
    )
    assert report["verdict"] == "MALFORMED"

    # 2. A valid job runs once...
    good = make_spec(job_id="good-job")
    _push_request(control_remote, tmp_path, good)
    results = run_cycle(
        transport=transport,
        ledger_path=tmp_path / "ledger.json",
        grant=grant,
        worker=stub,
    )
    assert results == {"good-job": "completed"}
    assert len(stub.calls) == 1

    # 3. ...and identical content under a new ID is a rejected replay.
    replay = dict(good)
    replay["job_id"] = "job-002"
    _push_request(control_remote, tmp_path, replay)
    results = run_cycle(
        transport=transport,
        ledger_path=tmp_path / "ledger.json",
        grant=grant,
        worker=stub,
    )
    assert results == {"job-002": "rejected"}
    assert len(stub.calls) == 1  # replay executed nothing


# -- grant path allowlist (C1) ----------------------------------------------------


def test_grant_review_path_allowlist(tmp_path):
    grant = Grant(
        make_grant_data(
            allowed_operations=["review_readonly"],
            allowed_review_paths=["tests", "nrg_control", "docs"],
        )
    )
    ok = make_spec(
        operation="review_readonly",
        args={"paths": ["tests/test_x.py", "nrg_control/jobs.py"], "question": "q"},
    )
    grant.check(ok)
    outside = make_spec(
        operation="review_readonly",
        args={"paths": ["config/laboratory.local.toml"], "question": "q"},
    )
    with pytest.raises(GrantError, match="outside the grant allowlist"):
        grant.check(outside)
    escape = make_spec(
        operation="review_readonly",
        args={"paths": ["../.ssh/gh_pk"], "question": "q"},
    )
    with pytest.raises(GrantError, match="escapes the workspace"):
        grant.check(escape)
    absolute = make_spec(
        operation="review_readonly",
        args={"paths": ["/etc/passwd"], "question": "q"},
    )
    with pytest.raises(GrantError, match="escapes the workspace"):
        grant.check(absolute)


# -- replay with refreshed timestamps (C2) ------------------------------------------


def test_replay_with_refreshed_timestamps_rejected(tmp_path):
    ledger_path = tmp_path / "ledger.json"
    spec = make_spec()
    with Ledger(ledger_path) as ledger:
        ledger.claim(spec, "w1")
    # Same task, new ID and fresh clock values: still a replay.
    replay = dict(spec)
    replay["job_id"] = "job-002"
    replay["created_at"] = time.time()
    replay["expires_at"] = time.time() + 3600
    with Ledger(ledger_path) as ledger:
        with pytest.raises(LedgerConflict, match="replay"):
            ledger.claim(replay, "w1")


# -- sanitized failure summaries (C6) -----------------------------------------------


def test_failure_summary_is_sanitized():
    from pathlib import Path as P

    report = sanitize_report(
        {
            "job_id": "j",
            "state": "failed",
            "summary": f"git failed at {P.home()}/projects/x: rc=1",
        },
        max_bytes=4096,
    )
    assert str(P.home()) not in report["summary"]
    with pytest.raises(SanitizationError):
        sanitize_report(
            {"job_id": "j", "summary": "key sk-abcdefabcdefabcdefabcdef99"},
            4096,
        )


# -- claim_pending republication (C4) ------------------------------------------------


def test_claim_pending_job_republishes_claim_before_execution(
    control_remote, tmp_path, monkeypatch
):
    from nrg_control.__main__ import run_cycle

    _push_request(control_remote, tmp_path, make_spec(job_id="pending-job"))
    transport = GitTransport(tmp_path / "control-work", str(control_remote))
    grant = Grant.load(make_grant(tmp_path))
    stub = StubWorker("done")

    # First cycle: the remote claim push fails once (lost race).
    calls = {"n": 0}
    real_publish = transport.publish_claim

    def flaky_publish(spec, worker_id):
        if calls["n"] == 0:
            calls["n"] += 1
            raise TransportError("simulated push race")
        return real_publish(spec, worker_id)

    monkeypatch.setattr(transport, "publish_claim", flaky_publish)
    results = run_cycle(
        transport=transport,
        ledger_path=tmp_path / "ledger.json",
        grant=grant,
        worker=stub,
    )
    assert results == {"pending-job": "claim_pending"}
    assert stub.calls == []  # never executed without a published claim

    # Second cycle: recovery republishes the claim, then executes.
    monkeypatch.setattr(transport, "publish_claim", real_publish)
    results = run_cycle(
        transport=transport,
        ledger_path=tmp_path / "ledger.json",
        grant=grant,
        worker=stub,
    )
    assert results == {"pending-job": "completed"}
    assert len(stub.calls) == 1
    claim = json.loads(
        (transport.workdir / "claims" / "pending-job.json").read_text()
    )
    assert claim["job_id"] == "pending-job"


def test_cancellation_prevents_execution(control_remote, tmp_path):
    from nrg_control.__main__ import run_cycle

    spec = make_spec(job_id="cancel-me")
    _push_request(control_remote, tmp_path, spec)
    # Cancel before the worker ever sees it.
    submitter = tmp_path / "submitter"
    (submitter / "cancels").mkdir(exist_ok=True)
    (submitter / "cancels" / "cancel-me.json").write_text(
        json.dumps({"job_id": "cancel-me"})
    )
    subprocess.run(
        ("git", "-C", str(submitter), "add", "-A"),
        check=True, capture_output=True,
    )
    subprocess.run(
        ("git", "-C", str(submitter),
         "-c", "user.name=t", "-c", "user.email=t@t",
         "commit", "-m", "cancel"), check=True, capture_output=True,
    )
    subprocess.run(
        ("git", "-C", str(submitter), "push", "origin", CONTROL_BRANCH),
        check=True, capture_output=True,
    )
    transport = GitTransport(tmp_path / "control-work", str(control_remote))
    grant = Grant.load(make_grant(tmp_path))
    stub = StubWorker()
    results = run_cycle(
        transport=transport,
        ledger_path=tmp_path / "ledger.json",
        grant=grant,
        worker=stub,
    )
    assert results == {"cancel-me": "cancelled"}
    assert stub.calls == []


def test_crashed_running_job_recovers_without_duplicate_report(
    control_remote, tmp_path
):
    from nrg_control.__main__ import run_cycle

    spec = make_spec(job_id="crash-job")
    _push_request(control_remote, tmp_path, spec)
    transport = GitTransport(tmp_path / "control-work", str(control_remote))
    grant = Grant.load(make_grant(tmp_path))

    # First cycle: claim published, then the worker "crashes" mid-run.
    class CrashWorker(StubWorker):
        def run_job(self, spec, *, deadline_seconds):
            self.calls.append(spec)
            raise RuntimeError("simulated crash")

    crash = CrashWorker()
    results = run_cycle(
        transport=transport,
        ledger_path=tmp_path / "ledger.json",
        grant=grant,
        worker=crash,
    )
    assert results == {"crash-job": "failed"}
    crash_report = json.loads(
        (transport.workdir / "reports" / "crash-job.json").read_text()
    )
    assert crash_report["state"] == "failed"

    # Second cycle: same request still present; ledger knows the job.
    ok = StubWorker("recovered")
    results = run_cycle(
        transport=transport,
        ledger_path=tmp_path / "ledger.json",
        grant=grant,
        worker=ok,
    )
    # The job is terminal in the ledger; it must not be executed again.
    assert results == {}
    assert ok.calls == []


def _git_local(root, *args):
    return subprocess.check_output(('git', '-C', str(root), *args), text=True).strip()


@pytest.mark.parametrize('bad_url', ['wrong', 'multiple'])
def test_effective_push_destination_refused(control_remote, tmp_path, bad_url):
    t = GitTransport(tmp_path/'worker', str(control_remote)); t.ensure_clone()
    before = t.head()
    if bad_url == 'multiple':
        _git_local(t.workdir, 'remote', 'set-url', '--add', '--push', 'origin', str(control_remote))
    _git_local(t.workdir, 'remote', 'set-url', '--add', '--push', 'origin', str(tmp_path/'other.git'))
    with pytest.raises(TransportError, match='destination'):
        t.publish_bytes('reports/new.json', b'{}', 'fixture')
    assert t.head() == before and not (t.workdir/'reports').exists()


@pytest.mark.parametrize('diverged', [False, True])
def test_local_ahead_or_diverged_refused(control_remote, tmp_path, diverged):
    t = GitTransport(tmp_path/'worker', str(control_remote)); t.ensure_clone()
    (t.workdir/'unrelated').write_text('must not publish')
    _git_local(t.workdir, 'add', 'unrelated'); _git_local(t.workdir, 'commit', '-m', 'local only')
    before = t.head()
    if diverged:
        _push_request(control_remote, tmp_path, make_spec())
    with pytest.raises(TransportError, match='ahead of or diverged'):
        t.publish_bytes('reports/new.json', b'{}', 'fixture')
    assert t.head() == before and not (t.workdir/'reports').exists()
    assert t.remote_bytes('unrelated') is None


def test_wrong_checkout_root_refused_before_config(control_remote, tmp_path):
    t = GitTransport(tmp_path/'worker', str(control_remote)); t.ensure_clone()
    nested = t.workdir/'nested'; nested.mkdir(); (nested/'marker').write_text('keep')
    config = (t.workdir/'.git/config').read_bytes()
    other = GitTransport(nested, str(control_remote))
    with pytest.raises(TransportError, match='not empty'):
        other.ensure_clone()
    assert (t.workdir/'.git/config').read_bytes() == config
    assert (nested/'marker').read_text() == 'keep'


@pytest.mark.parametrize('remote_received', [True, False])
def test_lost_push_requires_fresh_remote_confirmation(control_remote, tmp_path, monkeypatch, remote_received):
    t = GitTransport(tmp_path/'worker', str(control_remote)); t.ensure_clone()
    original = t._git; base = t.head(); raw = b'{"x":1}\r\n'
    def interrupted(*args, **kwargs):
        if args[0] == 'push':
            if remote_received:
                assert original(*args, **kwargs).returncode == 0
            raise TransportError('simulated lost push response')
        return original(*args, **kwargs)
    monkeypatch.setattr(t, '_git', interrupted)
    if remote_received:
        assert t.publish_bytes('reports/new.json', raw, 'fixture') != base
        assert t.remote_bytes('reports/new.json') == raw
    else:
        with pytest.raises(TransportError, match='not confirmed'):
            t.publish_bytes('reports/new.json', raw, 'fixture')
        assert t.head() == base and t.remote_bytes('reports/new.json') is None


def test_failed_confirmation_does_not_use_stale_tracking_or_worktree(control_remote, tmp_path, monkeypatch):
    t = GitTransport(tmp_path/'worker', str(control_remote)); t.ensure_clone()
    original = t._git; attempted = False
    def interrupted(*args, **kwargs):
        nonlocal attempted
        if args[0] == 'push':
            attempted = True
            assert original(*args, **kwargs).returncode == 0
            raise TransportError('lost response')
        if args[0] == 'fetch' and attempted:
            raise TransportError('confirmation unavailable')
        return original(*args, **kwargs)
    monkeypatch.setattr(t, '_git', interrupted)
    with pytest.raises(TransportError, match='confirmation unavailable'):
        t.publish_bytes('reports/new.json', b'{}', 'fixture')
