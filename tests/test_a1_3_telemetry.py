"""A1.3 WP2: non-authoritative rejection events and heartbeats."""

from __future__ import annotations

import json

import pytest

from nrg_control import telemetry as t


def _event(**overrides):
    kwargs = dict(
        manifest_sha256="a" * 64,
        pr_number=7,
        review_id="review-7",
        category="scope",
        reason="operation outside grant scope",
        grant_id="grant-1",
        expires_at=2000.0,
        observed_at=1000.0,
    )
    kwargs.update(overrides)
    return t.build_rejection_event(**kwargs)


def test_rejection_event_is_non_authoritative_and_has_no_job_id():
    event = _event()
    assert event["authoritative"] is False
    assert event["consumes_job"] is False
    assert event["reserves_job_id"] is False
    assert "job_id" not in event
    assert set(event) == {
        "schema", "attempt", "authoritative", "consumes_job",
        "reserves_job_id", "event_key", "category", "manifest_sha256",
        "pr_number", "review_id", "grant_id", "expires_at", "observed_at",
        "reason",
    }


def test_rejection_event_key_is_immutable_identity_not_job_id():
    first = _event(pr_number=1)
    second = _event(pr_number=2)
    assert first["event_key"] != second["event_key"]
    assert _event()["event_key"] == _event()["event_key"]
    assert t.rejection_event_relpath(first).endswith(
        f"rejections/{first['event_key']}.json"
    )


def test_rejection_event_redacts_home_path_and_rejects_credentials():
    from pathlib import Path
    home = str(Path.home())
    event = _event(reason=home + "/secret/path")
    assert home not in event["reason"]
    with pytest.raises(t.TelemetryError):
        _event(reason="ghp_" + "A" * 30)


def test_rejection_event_rejects_unknown_category_and_tampering():
    with pytest.raises(t.TelemetryError):
        _event(category="free_form")
    event = _event()
    forged = dict(event)
    forged["category"] = "replay"
    with pytest.raises(t.TelemetryError):
        t.validate_rejection_event(forged)
    forged = dict(event)
    forged["consumes_job"] = True
    with pytest.raises(t.TelemetryError):
        t.validate_rejection_event(forged)


def test_heartbeat_distinguishes_idle_from_failure():
    idle = t.build_heartbeat(
        grant_id="grant-1", phase="idle", status="idle",
        last_successful_poll_at=None, discovered_count=0,
        rejection_category=None, consumed=0, limit=2, first_fault=None,
        expires_at=2000.0, now=1000.0,
    )
    assert idle["is_idle"] is True and idle["is_failure"] is False
    failed = t.build_heartbeat(
        grant_id="grant-1", phase="stopped", status="failed",
        last_successful_poll_at=999.0, discovered_count=1,
        rejection_category="scope", consumed=1, limit=2,
        first_fault={"stage": "job", "error": "child rc=1"},
        expires_at=2000.0, now=1001.0,
    )
    assert failed["is_idle"] is False and failed["is_failure"] is True
    assert failed["last_successful_poll_at"] == 999.0
    assert failed["discovered_count"] == 1
    assert failed["rejection_category"] == "scope"
    assert failed["first_fault"] == {"stage": "job", "error": "child rc=1"}


def test_heartbeat_is_deterministic_and_strictly_validated():
    kwargs = dict(
        grant_id="grant-1", phase="polling", status="polling",
        last_successful_poll_at=999.0, discovered_count=3,
        rejection_category=None, consumed=0, limit=2, first_fault=None,
        expires_at=2000.0, now=1000.0,
    )
    first = t.canonical_bytes(t.build_heartbeat(**kwargs))
    second = t.canonical_bytes(t.build_heartbeat(**kwargs))
    assert first == second
    document = t.build_heartbeat(**kwargs)
    bad = json.loads(first)
    bad["is_idle"] = True
    with pytest.raises(t.TelemetryError):
        t.validate_heartbeat(bad)
    with pytest.raises(t.TelemetryError):
        t.build_heartbeat(**{**kwargs, "consumed": 3})


def test_heartbeat_rate_limit_is_pure_clock_arithmetic():
    assert t.rate_limit_ok(None, 100.0)
    assert not t.rate_limit_ok(100.0, 110.0, min_interval_s=30)
    assert t.rate_limit_ok(100.0, 131.0, min_interval_s=30)
