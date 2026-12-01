"""Bounded process-tree execution and actual byte accounting.

Every child runs in its own process group; the watchdog deadline covers
startup, polling, graceful shutdown (SIGTERM), grace period, force kill
(SIGKILL) and reaping of the whole group. No child is ever detached, and
a killed group cannot leave descendants behind.

Byte accounting walks the owned stage root and measures real written
bytes. Enforcement is poll-based (checked at each poll tick): it is
operational monitoring with conservative caps, NOT a strict kernel quota;
the supervisor reports this honestly and never claims strict-cap
qualification from polling alone.
"""

from __future__ import annotations

import os
import signal
import subprocess
import time
from pathlib import Path
from typing import Any


class ProcessDeadlineExceeded(RuntimeError):
    pass


class ProcessFailed(RuntimeError):
    def __init__(self, rc: int, stderr_tail: str):
        super().__init__(f"rc={rc}: {stderr_tail[:300]}")
        self.rc = rc
        self.stderr_tail = stderr_tail


def run_bounded(
    argv: list[str],
    *,
    cwd: str | Path,
    deadline_s: float,
    grace_s: float,
    env: dict[str, str] | None = None,
    stdout_path: str | Path | None = None,
    poll_hook=None,
) -> dict[str, Any]:
    """Run one process tree under a hard wall-clock deadline.

    The deadline is absolute for the whole lifecycle: startup, run,
    graceful stop, kill and reap must all fit inside ``deadline_s``.
    ``poll_hook(elapsed, proc)`` may raise to abort early (e.g. storage
    cap exceeded or stop requested).
    """
    started = time.monotonic()
    deadline = started + float(deadline_s)
    if stdout_path is not None:
        out = open(stdout_path, "wb")
    else:
        out = subprocess.PIPE
    try:
        proc = subprocess.Popen(
            argv,
            cwd=str(cwd),
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=subprocess.STDOUT if stdout_path is not None
            else subprocess.PIPE,
            env=env,
            start_new_session=True,  # own process group: killpg reaps all
        )
    except BaseException:
        if stdout_path is not None:
            out.close()
        raise
    group_pid = proc.pid
    try:
        while True:
            try:
                proc.wait(timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                pass
            if time.monotonic() >= deadline - float(grace_s):
                # Schedule the graceful shutdown BEFORE the absolute
                # deadline so termination overhead is inside it.
                break
            if poll_hook is not None:
                poll_hook(time.monotonic() - started, proc)
        if proc.poll() is None:
            try:
                os.killpg(group_pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            # Grace window, still inside the absolute deadline.
            while time.monotonic() < deadline:
                try:
                    proc.wait(timeout=0.05)
                    break
                except subprocess.TimeoutExpired:
                    pass
        if proc.poll() is None:
            try:
                os.killpg(group_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        proc.wait()  # reap
        elapsed = time.monotonic() - started
        if elapsed > deadline_s + 0.5:
            raise ProcessDeadlineExceeded(
                f"process tree did not die inside the deadline "
                f"({elapsed:.2f}s > {deadline_s:.2f}s)"
            )
        if proc.poll() is None:
            raise ProcessDeadlineExceeded("child never reaped")
        rc = proc.returncode
        stderr = b""
        if stdout_path is not None:
            out.close()
            with open(stdout_path, "rb") as fh:
                stderr = fh.read()
        elif proc.stderr is not None:
            stderr = proc.stderr.read()
        result = {
            "rc": rc,
            "wall_s": elapsed,
            "stderr_tail": stderr.decode("utf-8", "replace")[-400:],
            "deadline_hit": rc is None or rc == -signal.SIGKILL
            or rc == -signal.SIGTERM,
        }
        return result
    finally:
        if proc.poll() is None:
            try:
                os.killpg(group_pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                pass
        if out not in (subprocess.PIPE,) and hasattr(out, "closed"):
            try:
                out.close()
            except OSError:
                pass


def tree_bytes(root: str | Path) -> int:
    """Actual bytes written under an owned root (no symlink following)."""
    total = 0
    root = Path(root)
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    if entry.is_symlink():
                        # Symlinks are not followed and not counted.
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
                    elif entry.is_file(follow_symlinks=False):
                        total += entry.stat(follow_symlinks=False).st_size
        except FileNotFoundError:
            continue
    return total


def free_bytes(root: str | Path) -> int:
    return os.statvfs(str(root)).f_bavail * os.statvfs(str(root)).f_frsize
