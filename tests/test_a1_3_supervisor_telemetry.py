"""A1.3 WP2: heartbeat actually published by the development supervisor.

Uses the frozen A1.2c disposable local git/API fixture helpers without
modifying them.  No network, no real model, no transport credential.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

from nrg_control import supervisor as sup

HELPERS = Path(__file__).resolve().with_name("test_a1_2c_development.py")


def _helpers():
    spec = importlib.util.spec_from_file_location("a1_2c_helpers", HELPERS)
    module = importlib.util.module_from_spec(spec)
    sys.modules["a1_2c_helpers"] = module
    spec.loader.exec_module(module)
    return module


def _pull(checkout: Path) -> None:
    subprocess.run(
        ("git", "-C", str(checkout), "pull", "-q", "--rebase", "origin", "main"),
        check=True, capture_output=True,
    )


def test_bounded_commission_publishes_rate_limited_heartbeat(tmp_path):
    h = _helpers()
    cand, head = h.make_candidate(tmp_path)
    remote = h.make_control_remote(tmp_path)
    grant = h.make_grant(tmp_path, remote, cand)
    fake = h.FakeGitHub()
    pi = h.FakePi(tmp_path, "idle", "tests/test_mission_sample.py", "")
    result = h.run_commission(tmp_path, remote, cand, grant, pi, fake,
                              deadline=0.8)
    assert result["verdict"] == "READY_EXPIRED"
    assert pi.calls == 0
    checkout = h.paths(tmp_path)["control_workdir"]
    _pull(checkout)
    events = checkout / "supervisor" / "a1.3-supervisor-v1" / "events"
    heartbeat_files = sorted((events / "heartbeat").glob("*.json"))
    assert len(heartbeat_files) == 1
    heartbeat = json.loads(heartbeat_files[0].read_text())
    assert heartbeat["schema"] == "nrg-control-heartbeat/1"
    assert heartbeat["grant_id"] == grant.grant_id
    assert heartbeat["status"] in ("polling", "failed")
    assert heartbeat["consumed"] == 0
    assert heartbeat["discovered_count"] == 0
    assert abs(heartbeat["expires_at"] - grant.expires_at) < 120
    # Telemetry is not authority: no job id, no dispatch, no consumption.
    assert "job_id" not in heartbeat
    state_root = h.paths(tmp_path)["state_root"]
    consumption = state_root / "consumption.json"
    assert not consumption.exists() or json.loads(
        consumption.read_text()
    )["consumed"] == 0
    assert result["jobs_consumed"] == 0
    assert result["jobs"] == []
    assert not (checkout / sup.DEV_CLAIM_DIR / f"{h.JOB1}.json").exists()


class _Audit:
    def __init__(self):
        self.events = []

    def append(self, event, **fields):
        self.events.append((event, fields))


class _FakeSupervisor:
    def __init__(self, *, count=0, last=None):
        from types import SimpleNamespace
        self.grant = SimpleNamespace(grant_id="grant-1", expires_at=2000.0,
                                     attempt_id=sup.DEV_ATTEMPT)
        self.attempt = self.grant.attempt_id
        self.strict_dispatch = self.attempt == sup.DEV_WORKSPACE
        self.audit = _Audit()
        self._last_rejection_event_at = last
        self._rejection_events_published = count
        self.published = []
        self._last_rejection_category = None

    def _publish_readback(self, relpath, data, message):
        self.published.append(relpath)


def _identity():
    return {
        "manifest_sha256": "a" * 64,
        "pr_number": 1,
        "review_id": "review-1",
    }


def test_rejection_event_ceiling_and_rate_limit_block_writes():
    from nrg_control import supervisor as sup
    import time

    capped = _FakeSupervisor(count=32)
    sup.DevelopmentSupervisor._publish_rejection_event(
        capped, identity=_identity(), reason="scope", category="scope"
    )
    assert capped.published == []
    assert capped.audit.events[-1][1]["reason"] == "event ceiling"

    limited = _FakeSupervisor(count=0, last=time.time())
    sup.DevelopmentSupervisor._publish_rejection_event(
        limited, identity=_identity(), reason="scope", category="scope"
    )
    assert limited.published == []
    assert limited.audit.events[-1][1]["reason"] == "rate limited"


def test_rejection_event_path_outside_telemetry_is_refused(monkeypatch):
    from nrg_control import supervisor as sup
    from nrg_control import telemetry

    fake = _FakeSupervisor()
    monkeypatch.setattr(
        telemetry, "rejection_event_relpath",
        lambda event: "claims/job-1.json",
    )
    sup.DevelopmentSupervisor._publish_rejection_event(
        fake, identity=_identity(), reason="scope", category="scope"
    )
    assert fake.published == []
    assert fake.audit.events[-1][0] == "rejection_event_skipped"
    assert "outside telemetry" in fake.audit.events[-1][1]["reason"]


def test_claim_time_identity_rejection_publishes_non_authoritative_event(tmp_path):
    h = _helpers()
    cand, head = h.make_candidate(tmp_path)
    remote = h.make_control_remote(tmp_path)
    grant = h.make_grant(tmp_path, remote, cand)
    fake = h.FakeGitHub()
    h.publish_pr(tmp_path, remote, grant, h.JOB1,
                 h.manifest(grant, h.JOB1, head), fake,
                 pr_number=1, review_id=1)
    # Mutate the PR head after the first pull so the fresh claim-time
    # verification sees changed evidence.
    fake.mutate_after_pull = (1, {"head": "f" * 40})
    pi = h.FakePi(tmp_path, "reject", "tests/test_mission_sample.py", "")
    result = h.run_commission(tmp_path, remote, cand, grant, pi, fake,
                              deadline=1.0, max_polls=4)
    assert pi.calls == 0
    assert result["jobs_consumed"] == 0
    checkout = h.paths(tmp_path)["control_workdir"]
    _pull(checkout)
    events_dir = (checkout / "supervisor" / "a1.3-supervisor-v1" /
                  "events" / "rejections")
    files = sorted(events_dir.glob("*.json"))
    assert len(files) >= 1
    event = json.loads(files[0].read_text())
    assert event["authoritative"] is False
    assert event["consumes_job"] is False
    assert "job_id" not in event
    assert event["manifest_sha256"]
    assert event["pr_number"] == 1
    assert event["review_id"] == "1"
    assert not (checkout / sup.DEV_CLAIM_DIR / f"{h.JOB1}.json").exists()
