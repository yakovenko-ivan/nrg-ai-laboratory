"""Local persistent Pi RPC worker.

Drives ``pi --mode rpc --no-session`` as an owned child process: strict
JSONL framing, correlated command/response, a hard wall-clock deadline
enforced with a process-group kill, and no detached children. The Pi
subprocess tool set is fixed by the operation registry, never by remote
job content.
"""

from __future__ import annotations

import json
import os
import shlex
import signal
import subprocess
import time
from pathlib import Path
from typing import Any

from .jobs import OPERATIONS

#: The only model authorized for commissioning work (model cost policy).
#: No fallback: any other requested model is refused before a child starts.
WORKER_MODEL = "ollama/deepseek-v4.1-flash:cloud"
WORKER_PROVIDER = "ollama"
WORKER_THINKING = "low"


class RpcWorkerError(RuntimeError):
    pass


class PiRpcWorker:
    """One persistent ``pi --mode rpc`` child process."""

    def __init__(
        self,
        *,
        cwd: str | Path,
        model: str = WORKER_MODEL,
        thinking: str = WORKER_THINKING,
        pi_bin: str = "pi",
        extra_args: tuple[str, ...] = (),
        enforce_policy: bool = True,
    ):
        if enforce_policy and model != WORKER_MODEL:
            raise RpcWorkerError(
                f"model {model!r} is not the authorized {WORKER_MODEL!r}; "
                "no fallback is permitted"
            )
        if enforce_policy and thinking != WORKER_THINKING:
            raise RpcWorkerError(
                f"thinking {thinking!r} is not the authorized low setting"
            )
        self.cwd = str(cwd)
        self.model = model
        self.thinking = thinking
        self.pi_bin = pi_bin
        self.extra_args = extra_args
        self._proc: subprocess.Popen | None = None
        self._current_tools: tuple[str, ...] | None = None
        self._buffer = b""

    def build_argv(self, tools: tuple[str, ...] = ()) -> list[str]:
        """Construct the child command line: pinned model, no fallback.

        Extensions, skills, prompt templates, MCP servers and context
        files are disabled so candidate-local configuration cannot widen
        the bounded worker; the tool allowlist is fixed by the
        operation registry, not by remote content.
        """
        argv = [
            self.pi_bin,
            "--mode", "rpc",
            "--no-session",
            "--model", self.model,
            "--thinking", self.thinking,
            "--no-extensions",
            "--no-skills",
            "--no-prompt-templates",
            "--no-mcp",
            "--no-context-files",
            *self.extra_args,
        ]
        if tools:
            argv += ["--tools", ",".join(tools)]
        return argv

    def _child_env(self) -> dict[str, str]:
        env = dict(os.environ)
        # Pin the model/provider explicitly for the child as well; no
        # multi-model list is ever provided, so Pi cannot substitute.
        env["PI_MODEL"] = self.model.split("/", 1)[1]
        env["PI_PROVIDER"] = WORKER_PROVIDER
        env["PI_REASONING_LEVEL"] = self.thinking
        return env

    # -- lifecycle ---------------------------------------------------------
    def start(self, tools: tuple[str, ...] = ()) -> None:
        """Start (or restart for a different toolset) the Pi child."""
        if (
            self._proc is not None
            and self._current_tools == tuple(tools)
        ):
            return
        self.stop()
        argv = self.build_argv(tools)
        self._current_tools = tuple(tools)
        self._buffer = b""
        self._proc = subprocess.Popen(
            argv,
            cwd=self.cwd,
            env=self._child_env(),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,  # own process group for group kill
        )

    def stop(self, timeout: float = 10.0) -> None:
        proc = self._proc
        if proc is None:
            return
        self._proc = None
        try:
            if proc.stdin is not None:
                proc.stdin.close()  # orderly shutdown request
        except OSError:
            pass
        try:
            proc.wait(timeout=timeout)
            return
        except subprocess.TimeoutExpired:
            pass
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            proc.wait()

    # -- protocol ------------------------------------------------------------
    def _send(self, command: dict[str, Any]) -> None:
        assert self._proc is not None and self._proc.stdin is not None
        self._proc.stdin.write(
            json.dumps(command).encode("utf-8") + b"\n"
        )
        self._proc.stdin.flush()

    def _read_record(
        self, deadline: float, stop_check=None
    ) -> dict[str, Any] | None:
        """Read one JSON record with a hard deadline.

        Uses raw non-blocking fd reads with a poll loop so a silent-
        but-alive child (or a partial line) cannot block past the
        deadline. Returns None on expiry.
        """
        import selectors

        proc = self._proc
        assert proc is not None and proc.stdout is not None
        fd = proc.stdout.fileno()
        selector = selectors.DefaultSelector()
        selector.register(fd, selectors.EVENT_READ)
        try:
            while True:
                # Drain any complete records already buffered from a
                # previous chunk BEFORE waiting for new fd data: the
                # child may already be idle with everything delivered.
                while b"\n" in self._buffer:
                    line, _, self._buffer = self._buffer.partition(b"\n")
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        return json.loads(line.decode("utf-8", "replace"))
                    except json.JSONDecodeError:
                        continue  # diagnostics are not protocol data
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None
                if stop_check is not None and stop_check():
                    raise RpcWorkerError("stop requested")
                events = selector.select(timeout=min(remaining, 0.25))
                if not events:
                    if stop_check is not None and stop_check():
                        raise RpcWorkerError("stop requested")
                    if time.monotonic() >= deadline:
                        return None  # deadline exceeded with a silent child
                    continue
                chunk = os.read(fd, 65536)
                if not chunk:
                    raise RpcWorkerError("rpc stream ended (child exited)")
                self._buffer += chunk
        finally:
            selector.close()

    # -- API -------------------------------------------------------------------
    def run_prompt(
        self,
        message: str,
        *,
        tools: tuple[str, ...],
        deadline_seconds: float,
        stop_check=None,
    ) -> str:
        """Send one prompt and return the final assistant text.

        The wall-clock deadline covers the whole run; expiry kills the
        entire Pi process group and the worker restarts lazily on the
        next prompt.
        """
        # Tool allowlists are CLI-level in Pi 1.6.0; the operation registry
        # fixes them, never remote job content.
        self.start(tools)
        assert self._proc is not None
        prompt_id = f"prompt-{time.time_ns()}"
        self._send({"id": prompt_id, "type": "prompt", "message": message})
        deadline = time.monotonic() + deadline_seconds
        accepted = False
        last_text: str | None = None
        while True:
            record = self._read_record(deadline, stop_check=stop_check)
            if record is None:
                self._expire()
                raise RpcWorkerError("worker deadline exceeded")
            rtype = record.get("type")
            if rtype == "response" and record.get("id") == prompt_id:
                if not record.get("success"):
                    self.stop()
                    raise RpcWorkerError(
                        f"prompt rejected: {record.get('error', 'unknown')}"
                    )
                accepted = True
            elif rtype == "agent_settled" and accepted:
                return self._fetch_last_text(deadline, stop_check=stop_check)
            elif rtype == "message_update":
                update = record.get("assistantMessageEvent") or {}
                if update.get("type") == "text_delta":
                    last_text = update.get("delta", last_text or "")

    def _fetch_last_text(self, deadline: float, stop_check=None) -> str:
        self._send({"id": "get-text", "type": "get_last_assistant_text"})
        while True:
            record = self._read_record(deadline, stop_check=stop_check)
            if record is None:
                self._expire()
                raise RpcWorkerError("worker deadline exceeded")
            if (
                record.get("type") == "response"
                and record.get("id") == "get-text"
            ):
                if not record.get("success"):
                    raise RpcWorkerError("get_last_assistant_text failed")
                text = record.get("data", {}).get("text")
                if not text:
                    raise RpcWorkerError("assistant produced no text")
                return text

    def _expire(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass

    # -- convenience -------------------------------------------------------
    def run_job(
        self, spec: dict[str, Any], *, deadline_seconds: float,
        stop_check=None,
    ) -> str:
        """Run one already-validated job spec through the RPC worker."""
        operation = OPERATIONS[spec["operation"]]
        prompt = operation.build_prompt(spec["args"])
        return self.run_prompt(
            prompt,
            tools=operation.tools,
            deadline_seconds=deadline_seconds,
            stop_check=stop_check,
        )

    def __enter__(self) -> "PiRpcWorker":
        # Default to the read-only toolset; the cycle always passes the
        # operation-specific allowlist explicitly.
        self.start(("read", "grep", "find", "ls"))
        return self
    def __exit__(self, *exc) -> None:
        self.stop()
