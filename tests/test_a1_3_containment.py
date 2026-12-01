"""A1.3 WP3: process ownership and hard-cap reality (disposable children)."""

from __future__ import annotations

import os
import subprocess
import sys
import time
import uuid

from nrg_mission import containment as c


def test_process_identity_has_no_secret_text():
    identity = c.process_identity(os.getpid())
    assert identity is not None
    assert identity["pid"] == os.getpid()
    assert identity["uid"] == os.getuid()
    assert "cmdline_sha256_prefix" in identity
    assert "cmdline" not in identity


def test_marked_child_is_found_and_terminated():
    marker = uuid.uuid4().hex
    env = {**os.environ, c.OWNED_ENV_VAR: marker}
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        env=env, start_new_session=True,
    )
    try:
        deadline = time.monotonic() + 5
        found = []
        while time.monotonic() < deadline:
            found = c.scan_marked_processes(marker)
            if found:
                break
            time.sleep(0.05)
        assert [item["pid"] for item in found] == [child.pid]
        report = c.terminate_marked(marker, timeout_s=5)
        assert report["verdict"] == "NO_RESIDUAL_OWNED_WORKERS"
        assert child.pid in report["terminated"]
        assert report["scope"].startswith("cooperative_same_user")
    finally:
        if child.poll() is None:
            child.kill()
        child.wait(timeout=5)


def test_escaped_setsid_descendant_is_not_covered_by_process_group():
    marker = uuid.uuid4().hex
    env = {**os.environ, c.OWNED_ENV_VAR: marker}
    script = (
        "import os, subprocess, sys, time\n"
        "p = subprocess.Popen([sys.executable, '-c', "
        "'import time; time.sleep(60)'], env=os.environ, start_new_session=True)\n"
        "print(p.pid, flush=True)\n"
        "time.sleep(0.2)\n"
    )
    parent = subprocess.Popen(
        [sys.executable, "-c", script], env=env, start_new_session=True,
        stdout=subprocess.PIPE,
    )
    try:
        grandchild = int(parent.stdout.readline().decode().strip())
        parent.wait(timeout=5)
        escaped = c.process_identity(grandchild)
        assert escaped is not None
        # The escaped descendant has its own session, so a group kill of the
        # parent's group cannot reach it; the cooperative marker still can.
        assert escaped["sid"] == grandchild
        assert escaped["sid"] != parent.pid
        found = c.scan_marked_processes(marker)
        assert grandchild in [item["pid"] for item in found]
        report = c.terminate_marked(marker, timeout_s=5)
        assert report["verdict"] == "NO_RESIDUAL_OWNED_WORKERS"
    finally:
        if parent.poll() is None:
            parent.kill()
        try:
            os.kill(grandchild, 9)
        except (ProcessLookupError, UnboundLocalError):
            pass


def test_hard_cap_probe_is_read_only_and_honest():
    report = c.probe_hard_caps()
    assert report["verdict"] in (
        "AGGREGATE_HARD_CAP_AVAILABLE", "STRICT_AGGREGATE_CAP_UNPROVEN"
    )
    assert report["strict_aggregate_cap_qualified"] is (
        report["verdict"] == "AGGREGATE_HARD_CAP_AVAILABLE"
    )
    assert "per_file_RLIMIT_FSIZE" in report["non_caps"]
    assert "polling_directory_size" in report["non_caps"]
    assert report["scope"].startswith("read_only_probe")


def test_poll_based_cap_can_overshoot_between_observations():
    report = c.burst_overshoot(cap_bytes=1, chunk_bytes=65536,
                              poll_interval_s=0.05)
    assert report["verdict"] == "POLL_CAP_NOT_HARD"
    assert report["overshoot_bytes"] > 0


def test_bounded_write_canary(tmp_path):
    written = c.write_canary(tmp_path / "canary.bin", chunks=2,
                             chunk_bytes=1024)
    assert written == 2048
    assert (tmp_path / "canary.bin").stat().st_size == 2048
