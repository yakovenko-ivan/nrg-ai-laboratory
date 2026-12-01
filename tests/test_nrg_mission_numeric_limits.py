"""Regression tests for finite numeric validation in mission specs/grants."""

from __future__ import annotations

import hashlib
import json
import math
import time

import pytest

from nrg_mission import MISSION_SPEC_SCHEMA
from nrg_mission.spec import (
    LIMIT_FIELDS,
    GrantError,
    SpecError,
    validate_grant,
    validate_spec,
)

NONFINITE_OR_NONNUMERIC = (
    float("nan"),
    float("inf"),
    float("-inf"),
    True,
    False,
    "1",
    None,
    10**400,
)


def _limits() -> dict[str, float | int]:
    return {
        "mission_wall_s": 3600,
        "child_external_s": 600,
        "child_grace_s": 30,
        "reference_external_s": 600,
        "stage_bytes_cap": 1_000_000_000,
        "combined_bytes_cap": 2_000_000_000,
        "min_free_bytes": 100_000_000,
        "poll_interval_s": 1.0,
        "seal_reserve_s": 60,
    }


def _spec(expected: dict | None = None) -> dict:
    return {
        "schema": MISSION_SPEC_SCHEMA,
        "mission_id": "numeric-limits-mission",
        "grant_sha256": "a" * 64,
        "pins": {
            "computing_module": {"path": "compute", "sha256": "b" * 64},
            "interface": {"path": "interface", "sha256": "c" * 64},
        },
        "roots": {
            "stage_dir": "/tmp/nrg-stage",
            "archive_dir": "/tmp/nrg-archive",
        },
        "limits": _limits(),
        "forecast": {},
        "cases": [
            {
                "case_id": "case-1",
                "namelist": "case.nml",
                "expected": expected or {},
            }
        ],
    }


def _write_grant(tmp_path, grant: dict):
    path = tmp_path / "grant.json"
    path.write_text(json.dumps(grant))
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return path, digest


@pytest.mark.parametrize("field", LIMIT_FIELDS)
@pytest.mark.parametrize("value", NONFINITE_OR_NONNUMERIC)
def test_limits_reject_nonfinite_bool_and_nonnumeric(field, value):
    raw = _spec()
    raw["limits"][field] = value
    with pytest.raises(SpecError, match=field):
        validate_spec(raw)


@pytest.mark.parametrize("key", ("final_time_s", "cadence_s"))
@pytest.mark.parametrize("value", NONFINITE_OR_NONNUMERIC)
def test_optional_expected_times_reject_invalid_values(key, value):
    raw = _spec(expected={key: value})
    with pytest.raises(SpecError, match=key):
        validate_spec(raw)


def test_valid_positive_limits_and_expected_times_are_accepted():
    raw = _spec(
        expected={
            "final_time_s": 12.5,
            "cadence_s": 0.25,
        }
    )
    validated = validate_spec(raw)
    assert validated["limits"]["poll_interval_s"] == 1.0
    assert validated["cases"][0]["expected"]["final_time_s"] == 12.5


@pytest.mark.parametrize("key", ("issued_at", "expires_at"))
@pytest.mark.parametrize("value", NONFINITE_OR_NONNUMERIC)
def test_grant_epochs_reject_invalid_values(tmp_path, key, value):
    now = time.time()
    grant = {"issued_at": now - 10, "expires_at": now + 1000}
    grant[key] = value
    path, digest = _write_grant(tmp_path, grant)
    with pytest.raises(GrantError, match=key):
        validate_grant(path, digest)


def test_expired_grant_keeps_precedence_over_other_time_defects(tmp_path):
    now = time.time()
    grant = {"issued_at": now + 1000, "expires_at": now - 100}
    path, digest = _write_grant(tmp_path, grant)
    with pytest.raises(GrantError, match="expired"):
        validate_grant(path, digest)


def test_expired_grant_keeps_precedence_over_invalid_issued_epoch(tmp_path):
    grant = {"issued_at": float("nan"), "expires_at": time.time() - 100}
    path, digest = _write_grant(tmp_path, grant)
    with pytest.raises(GrantError, match="expired"):
        validate_grant(path, digest)


def test_grant_rejects_invalid_epoch_ordering(tmp_path):
    now = time.time()
    grant = {"issued_at": now + 2000, "expires_at": now + 1000}
    path, digest = _write_grant(tmp_path, grant)
    with pytest.raises(GrantError, match="must not exceed"):
        validate_grant(path, digest)


def test_grant_rejects_not_yet_valid(tmp_path):
    now = time.time()
    grant = {"issued_at": now + 1000, "expires_at": now + 2000}
    path, digest = _write_grant(tmp_path, grant)
    with pytest.raises(GrantError, match="not yet valid"):
        validate_grant(path, digest)


def test_valid_finite_grant_is_accepted(tmp_path):
    now = time.time()
    grant = {"issued_at": now - 100, "expires_at": now + 1000}
    path, digest = _write_grant(tmp_path, grant)
    assert validate_grant(path, digest) == grant


def test_math_isfinite_guard_covers_nan_limits():
    raw = _spec()
    raw["limits"]["stage_bytes_cap"] = math.nan
    with pytest.raises(SpecError, match="stage_bytes_cap"):
        validate_spec(raw)


def test_grant_hashes_and_parses_the_same_single_read(tmp_path, monkeypatch):
    import nrg_mission.spec as spec_module

    now = time.time()
    grant = {"issued_at": now - 100, "expires_at": now + 1000}
    path, digest = _write_grant(tmp_path, grant)

    open_calls = 0
    real_open = spec_module.os.open

    def counted_open(*args, **kwargs):
        nonlocal open_calls
        open_calls += 1
        return real_open(*args, **kwargs)

    def forbidden_reopen(_path):
        raise AssertionError("grant bytes were reopened for hashing")

    monkeypatch.setattr(spec_module.os, "open", counted_open)
    monkeypatch.setattr(spec_module, "sha256_file", forbidden_reopen)

    assert validate_grant(path, digest) == grant
    assert open_calls == 1


def test_grant_rejects_symlink_final_component(tmp_path):
    now = time.time()
    grant = {"issued_at": now - 100, "expires_at": now + 1000}
    target = tmp_path / "target.json"
    target.write_text(json.dumps(grant))
    digest = hashlib.sha256(target.read_bytes()).hexdigest()
    link = tmp_path / "grant.json"
    link.symlink_to(target)
    with pytest.raises(GrantError, match="symlink"):
        validate_grant(link, digest)


def test_grant_rejects_duplicate_json_keys(tmp_path):
    now = time.time()
    path = tmp_path / "grant.json"
    path.write_text(
        f'{{"issued_at": {now - 100}, "expires_at": {now + 1000}, '
        f'"issued_at": {now - 100}}}'
    )
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(GrantError, match="duplicate"):
        validate_grant(path, digest)


def test_grant_rejects_malformed_json(tmp_path):
    path = tmp_path / "grant.json"
    path.write_text('{"issued_at": ')
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(GrantError, match="malformed JSON"):
        validate_grant(path, digest)


@pytest.mark.parametrize("constant", ("NaN", "Infinity", "-Infinity", "1e400"))
def test_grant_rejects_nonfinite_json_constants(tmp_path, constant):
    now = time.time()
    path = tmp_path / "grant.json"
    path.write_text(
        f'{{"issued_at": {now - 100}, "expires_at": {now + 1000}, '
        f'"extra": {constant}}}'
    )
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with pytest.raises(GrantError, match="non-finite"):
        validate_grant(path, digest)


def test_valid_grant_with_nested_payload_is_accepted(tmp_path):
    now = time.time()
    grant = {
        "issued_at": now - 100,
        "expires_at": now + 1000,
        "scope": {"roots": ["stage", "archive"], "weight": 0.5},
    }
    path, digest = _write_grant(tmp_path, grant)
    assert validate_grant(path, digest) == grant


def test_missing_grant_keeps_missing_error_semantics(tmp_path):
    with pytest.raises(GrantError, match="grant missing"):
        validate_grant(tmp_path / "absent.json", "a" * 64)


def test_hash_mismatch_keeps_error_semantics(tmp_path):
    now = time.time()
    grant = {"issued_at": now - 100, "expires_at": now + 1000}
    path, _digest = _write_grant(tmp_path, grant)
    with pytest.raises(GrantError, match="hash mismatch"):
        validate_grant(path, "0" * 64)


def test_grant_fifo_rejected_without_blocking(tmp_path):
    import os
    import subprocess
    import sys
    path = tmp_path / "fifo"
    os.mkfifo(path)
    script = "from nrg_mission.spec import validate_grant, GrantError\nimport sys\ntry: validate_grant(sys.argv[1], '0'*64)\nexcept GrantError as exc: assert 'regular file' in str(exc)\nelse: raise AssertionError('FIFO accepted')"
    result = subprocess.run([sys.executable, "-c", script, str(path)], capture_output=True, timeout=3)
    assert result.returncode == 0, result.stderr.decode()


@pytest.mark.parametrize("payload", [b"[]", b"null", b"42", b'{"n":' + b"9" * 5000 + b"}", b"[" * 2000 + b"]" * 2000])
def test_grant_invalid_shape_or_parser_limits_are_grant_errors(tmp_path, payload):
    path = tmp_path / "grant.json"
    path.write_bytes(payload)
    with pytest.raises(GrantError):
        validate_grant(path, hashlib.sha256(payload).hexdigest())


def test_grant_rejects_oversized_input(tmp_path):
    from nrg_mission.spec import MAX_GRANT_BYTES
    path = tmp_path / "grant.json"
    payload = b" " * (MAX_GRANT_BYTES + 1)
    path.write_bytes(payload)
    with pytest.raises(GrantError, match="size"):
        validate_grant(path, hashlib.sha256(payload).hexdigest())
