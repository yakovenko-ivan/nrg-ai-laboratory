"""A1.3 WP0: focused grant-intake regression tests (candidate-authored)."""

from __future__ import annotations

import hashlib
import os
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from nrg_mission.spec import MAX_GRANT_BYTES, GrantError, validate_grant


def _digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def test_grant_rejects_oversized_payload_without_partial_read(tmp_path):
    path = tmp_path / "grant.json"
    path.write_bytes(b" " * (MAX_GRANT_BYTES + 1))
    with pytest.raises(GrantError, match="size"):
        validate_grant(path, _digest(path.read_bytes()))


def test_grant_rejects_non_object_json(tmp_path):
    for payload in (b"[]", b"null", b"42", b'"text"'):
        path = tmp_path / "grant.json"
        path.write_bytes(payload)
        with pytest.raises(GrantError):
            validate_grant(path, _digest(payload))


def test_grant_parser_limits_are_structured_errors(tmp_path):
    for payload in (b'{"n":' + b"9" * 6000 + b"}", b"[" * 3000 + b"]" * 3000):
        path = tmp_path / "grant.json"
        path.write_bytes(payload)
        with pytest.raises(GrantError):
            validate_grant(path, _digest(payload))


def test_grant_fifo_is_rejected_without_blocking(tmp_path):
    path = tmp_path / "fifo"
    os.mkfifo(path)
    started = time.monotonic()
    with pytest.raises(GrantError, match="regular file"):
        validate_grant(path, "0" * 64)
    assert time.monotonic() - started < 2.0


def test_grant_symlink_is_rejected(tmp_path):
    target = tmp_path / "real.json"
    target.write_bytes(b"{}")
    link = tmp_path / "link.json"
    link.symlink_to(target)
    with pytest.raises(GrantError):
        validate_grant(link, _digest(b"{}"))


def test_grant_file_is_not_world_writable_dependency(tmp_path):
    path = tmp_path / "grant.json"
    payload = b"{}"
    path.write_bytes(payload)
    path.chmod(0o600)
    assert stat.S_ISREG(path.stat().st_mode)
    with pytest.raises(GrantError):
        validate_grant(path, _digest(payload))
