"""Honest containment and hard-cap probes for A1.3 (WP3).

Two separate questions are answered here, and never conflated:

1. **Process ownership.** A process group / session kill does not prove
   that an escaped descendant died.  This module records real process
   identities from ``/proc`` (pid, ppid, pgid, sid, start time, uid), can
   scan for a cooperative environment marker, and terminates and
   re-verifies marked workers.  It also detects a descendant that called
   ``setsid`` and therefore left the original process group.  The marker
   mechanism is *cooperative* same-user bookkeeping, not OS containment;
   an adversarial same-user child can hide.

2. **Aggregate byte enforcement.** Polling a directory, a free-space
   floor and a per-file ``RLIMIT_FSIZE`` are not an aggregate hard cap.
   This module does not write host quota, mutate mounts, use sudo or
   create accounts; it probes only read-only availability and, when an
   unprivileged kernel mechanism is genuinely available, reports it.  If
   no aggregate hard cap is proven, callers must keep G on HOLD.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import time
from pathlib import Path
from typing import Any, Iterable, Mapping

OWNED_ENV_VAR = "NRG_OWNED_WORKER"


def _read_proc(pid: int) -> dict[str, Any] | None:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    # comm may contain spaces/parentheses; split after the final ')'.
    close = stat.rfind(")")
    if close < 0:
        return None
    fields = stat[close + 2:].split()
    if len(fields) < 20:
        return None
    try:
        uid = os.stat(f"/proc/{pid}").st_uid
    except OSError:
        return None
    return {
        "pid": pid,
        "state": fields[0],
        "ppid": int(fields[1]),
        "pgid": int(fields[2]),
        "sid": int(fields[3]),
        "start_ticks": int(fields[19]),
        "uid": uid,
    }


def process_identity(pid: int) -> dict[str, Any] | None:
    """Exact identity of one process; no argv, prompt or credential text."""
    identity = _read_proc(int(pid))
    if identity is None:
        return None
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
        identity["cmdline_sha256_prefix"] = __import__("hashlib").sha256(
            cmdline
        ).hexdigest()[:16]
    except OSError:
        identity["cmdline_sha256_prefix"] = None
    return identity


def scan_marked_processes(marker: str) -> list[dict[str, Any]]:
    """Find live processes carrying the cooperative ownership marker."""
    if not marker or len(marker) > 64:
        raise ValueError("marker must be 1..64 characters")
    needle = f"{OWNED_ENV_VAR}={marker}".encode()
    found: list[dict[str, Any]] = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        try:
            environ = (entry / "environ").read_bytes()
        except OSError:
            continue
        if needle in environ.split(b"\x00"):
            identity = process_identity(pid)
            if identity is not None and identity["state"] != "Z":
                found.append(identity)
    found.sort(key=lambda item: item["pid"])
    return found


def terminate_marked(marker: str, *, timeout_s: float = 5.0) -> dict[str, Any]:
    """SIGTERM then SIGKILL every marked worker; verify none survives."""
    if timeout_s <= 0:
        raise ValueError("timeout_s must be positive")
    initial = scan_marked_processes(marker)
    for identity in initial:
        try:
            os.kill(identity["pid"], signal.SIGTERM)
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if not scan_marked_processes(marker):
            break
        time.sleep(0.05)
    remaining = scan_marked_processes(marker)
    for identity in remaining:
        try:
            os.kill(identity["pid"], signal.SIGKILL)
        except ProcessLookupError:
            pass
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        remaining = scan_marked_processes(marker)
        if not remaining:
            break
        time.sleep(0.05)
    final = scan_marked_processes(marker)
    return {
        "marker": marker,
        "terminated": [item["pid"] for item in initial],
        "survivors": [item["pid"] for item in final],
        "verdict": "NO_RESIDUAL_OWNED_WORKERS" if not final
        else "RESIDUAL_WORKERS_REMAIN",
        "scope": "cooperative_same_user_marker_not_os_containment",
    }


def process_group_members(sid: int) -> list[dict[str, Any]]:
    members: list[dict[str, Any]] = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        identity = _read_proc(int(entry.name))
        if identity is not None and identity["sid"] == int(sid) \
                and identity["state"] != "Z":
            members.append(identity)
    members.sort(key=lambda item: item["pid"])
    return members


def probe_hard_caps() -> dict[str, Any]:
    """Read-only probe of unprivileged aggregate-cap mechanisms.

    Deliberately performs no mount mutation, no host quota change, no
    account creation and no privileged operation.
    """
    mechanisms: dict[str, Any] = {}
    cgroup_root = Path("/sys/fs/cgroup")
    mechanisms["cgroup_v2_present"] = (cgroup_root / "cgroup.controllers").is_file()
    own_cgroup = None
    try:
        for line in Path("/proc/self/cgroup").read_text().splitlines():
            if line.startswith("0::"):
                own_cgroup = line[3:]
    except OSError:
        own_cgroup = None
    mechanisms["own_cgroup"] = own_cgroup
    writable = None
    if own_cgroup:
        path = cgroup_root / own_cgroup.lstrip("/")
        writable = os.access(path, os.W_OK) and (path / "cgroup.procs").exists()
    mechanisms["own_cgroup_writable"] = bool(writable)
    mechanisms["quota_tool"] = shutil.which("quota") or shutil.which("xfs_quota")
    mechanisms["unshare_binary"] = shutil.which("unshare")
    mechanisms["fallocate_binary"] = shutil.which("fallocate")
    mechanisms["rlimit_fsize_supported"] = hasattr(__import__("resource"), "RLIMIT_FSIZE")
    mechanisms["filesystem"] = _filesystem_type(Path.cwd())
    qualified = bool(mechanisms["own_cgroup_writable"])
    return {
        "strict_aggregate_cap_qualified": qualified,
        "mechanism": "delegated_cgroup_v2" if qualified else None,
        "mechanisms": mechanisms,
        "non_caps": [
            "polling_directory_size",
            "free_space_floor",
            "per_file_RLIMIT_FSIZE",
            "cooperative_process_marker",
        ],
        "verdict": "AGGREGATE_HARD_CAP_AVAILABLE" if qualified
        else "STRICT_AGGREGATE_CAP_UNPROVEN",
        "scope": "read_only_probe; no mount/quota/sudo/account mutation",
    }


def _filesystem_type(path: Path) -> str | None:
    try:
        for line in Path("/proc/mounts").read_text().splitlines():
            parts = line.split()
            if len(parts) >= 3 and str(path).startswith(parts[1]):
                return parts[2]
    except OSError:
        return None
    return None


def write_canary(path: str | Path, *, chunks: int = 64, chunk_bytes: int = 1 << 16) -> int:
    """Write a bounded canary and return actual bytes (for cap probes)."""
    if chunks < 0 or chunk_bytes < 0 or chunks * chunk_bytes > 64 << 20:
        raise ValueError("canary is out of range")
    total = 0
    with open(path, "wb") as handle:
        for _ in range(chunks):
            handle.write(b"x" * chunk_bytes)
            total += chunk_bytes
        handle.flush()
        os.fsync(handle.fileno())
    return total


def burst_overshoot(*, cap_bytes: int, chunk_bytes: int = 1 << 16,
                    poll_interval_s: float = 0.05) -> dict[str, Any]:
    """Demonstrate poll-based overshoot between two observations.

    This is a *qualification artefact*, not an enforcement mechanism.  A
    burst writer can exceed ``cap_bytes`` before the next poll notices.
    """
    if cap_bytes <= 0 or chunk_bytes <= 0:
        raise ValueError("cap and chunk must be positive")
    observed = 0
    written = 0
    polls = 0
    start = time.monotonic()
    next_poll = start
    while written < cap_bytes * 2:
        written += chunk_bytes
        now = time.monotonic()
        if now >= next_poll:
            observed = written
            polls += 1
            next_poll = now + poll_interval_s
            if observed > cap_bytes:
                break
    return {
        "cap_bytes": cap_bytes,
        "written_bytes": written,
        "observed_bytes_at_abort": observed,
        "overshoot_bytes": max(0, written - cap_bytes),
        "polls": polls,
        "wall_s": round(time.monotonic() - start, 6),
        "verdict": "POLL_CAP_NOT_HARD",
    }
