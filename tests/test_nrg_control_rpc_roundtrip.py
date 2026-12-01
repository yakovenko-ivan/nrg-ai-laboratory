"""Real read-only RPC round-trip test for the A1.2 Pi RPC worker.

This drives an actual ``pi --mode rpc --no-session`` child process over
JSONL against the existing configured provider and read-only tools. It is
the local half of the A1.2 acceptance: the real ChatGPT-side GitHub
exchange remains pending verified operator credential provisioning and
cannot be self-simulated.
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from nrg_control.worker import PiRpcWorker, RpcWorkerError

pytestmark = pytest.mark.timeout(240)


@pytest.mark.skipif(
    not Path(os.environ.get("NRG_REPLAY_LAB", "/unconfigured/historical-replay/LAB")).is_dir(),
    reason="candidate workspace not present",
)
def test_real_read_only_rpc_round_trip():
    worker = PiRpcWorker(
        cwd=os.environ.get("NRG_REPLAY_LAB", "/unconfigured/historical-replay/LAB"),
        model=os.environ.get("NRG_CONTROL_TEST_MODEL", "ollama/glm-5.3:cloud"),
    )
    started = time.monotonic()
    try:
        text = worker.run_prompt(
            "Reply with exactly the word: READY. Do not use any tools.",
            tools=("read", "grep", "find", "ls"),
            deadline_seconds=180.0,
        )
    finally:
        worker.stop()
    elapsed = time.monotonic() - started
    assert isinstance(text, str) and text.strip(), "no assistant text returned"
    assert "READY" in text.upper()
    assert elapsed < 240


def test_rpc_worker_deadline_kills_silent_child(tmp_path):
    """A hard deadline must kill a silent-but-alive child process group.

    The fake pi binary ignores all arguments, stays alive, and never
    writes a single byte: a blocking reader would hang forever; the
    deadline-aware reader must expire and kill the group.
    """
    fake_pi = tmp_path / "fake-pi"
    fake_pi.write_text(
        "#!/usr/bin/env python3\nimport time\ntime.sleep(600)\n"
    )
    fake_pi.chmod(0o755)

    worker = PiRpcWorker(
        cwd=str(tmp_path),
        pi_bin=str(fake_pi),
    )
    started = time.monotonic()
    with pytest.raises(RpcWorkerError, match="deadline"):
        worker.run_prompt(
            "hello",
            tools=("read",),
            deadline_seconds=1.0,
        )
    elapsed = time.monotonic() - started
    assert elapsed < 15, "deadline was not enforced for a silent child"
    # The whole process group is gone: the child cannot linger.
    assert worker._proc is None or worker._proc.poll() is not None

    # A stale silent child from a previous run is also killed on the
    # next prompt (lazy restart replaces it).
    import subprocess

    stale = subprocess.Popen(
        [str(fake_pi)], start_new_session=True,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    worker._proc = stale
    worker._current_tools = ("read",)
    with pytest.raises(RpcWorkerError, match="deadline"):
        worker.run_prompt("hello", tools=("read",), deadline_seconds=1.0)
    assert stale.poll() is not None, "stale child was not killed"
