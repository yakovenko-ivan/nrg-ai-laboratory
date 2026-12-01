"""Durable mission state: fresh attempt identity, single-owner lock,
first-fault latch, separate counters and cumulative budget that survives
restarts. Every transition is persisted atomically before the action it
describes.
"""

from __future__ import annotations

import errno
import fcntl
import json
import os
import time
import uuid
from pathlib import Path
from typing import Any

NON_TERMINAL = ("prepared", "running")
TERMINAL = ("completed", "completed_partial", "failed", "stopped",
            "first_fault_stopped", "budget_exhausted")


class StateError(RuntimeError):
    pass


class StateLockBusy(StateError):
    pass


class MissionState:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = None

    def __enter__(self) -> "MissionState":
        self._fh = open(self.path.with_suffix(".lock"), "a+")
        try:
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self._fh.close()
            self._fh = None
            if exc.errno in (errno.EACCES, errno.EAGAIN):
                raise StateLockBusy(
                    "another supervisor owns this mission state"
                ) from exc
            raise
        return self

    def __exit__(self, *exc) -> None:
        if self._fh is not None:
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
            self._fh.close()
            self._fh = None

    # -- persistence ---------------------------------------------------------
    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            raise StateError(f"mission state missing: {self.path}")
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict) or not isinstance(data.get("cases"), dict):
            raise StateError("corrupt mission state")
        return data

    def save(self, data: dict[str, Any]) -> None:
        tmp = self.path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=1, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)

    def initialize(self, spec: dict[str, Any], grant_sha256: str) -> dict:
        """Create a fresh attempt record (idempotent per mission_id)."""
        if self.path.exists():
            data = self.load()
            if data.get("mission_id") != spec["mission_id"]:
                raise StateError("state file belongs to a different mission")
            if data["status"] in TERMINAL:
                raise StateError(
                    f"mission already terminal: {data['status']} "
                    "(no new launch after a closed gate)"
                )
            return data
        data = {
            "schema": "nrg-mission-state/1",
            "mission_id": spec["mission_id"],
            "grant_sha256": grant_sha256,
            "attempt_id": uuid.uuid4().hex,
            "status": "prepared",
            "created_at": time.time(),
            "updated_at": time.time(),
            "budget": {
                "cumulative_elapsed_s": 0.0,
                "wall_limit_s": float(spec["limits"]["mission_wall_s"]),
                "seal_reserve_s": float(spec["limits"]["seal_reserve_s"]),
            },
            "counters": {
                "attempted": 0,
                "completed": 0,
                "inherited": 0,
                "held": 0,
                "failed": 0,
            },
            "first_fault": None,
            "gate_latched": False,
            "stop_requested": False,
            "cases": {},
        }
        self.save(data)
        return data

    # -- transitions -----------------------------------------------------------
    def mark_running(self, data: dict) -> None:
        _require_non_terminal(data)
        data["status"] = "running"
        data["updated_at"] = time.time()
        self.save(data)

    def add_elapsed(self, data: dict, seconds: float) -> float:
        """Persist cumulative wall time (survives restarts)."""
        data["budget"]["cumulative_elapsed_s"] += float(seconds)
        data["updated_at"] = time.time()
        self.save(data)
        return data["budget"]["cumulative_elapsed_s"]

    def remaining_wall(self, data: dict) -> float:
        budget = data["budget"]
        return budget["wall_limit_s"] - budget["cumulative_elapsed_s"]

    def case_status(self, data: dict, case_id: str) -> dict | None:
        entry = data["cases"].get(case_id)
        return entry if isinstance(entry, dict) else None

    def mark_case(self, data: dict, case_id: str, status: str,
                  **fields: Any) -> None:
        entry = data["cases"].setdefault(
            case_id, {"status": "pending", "attempts": 0}
        )
        if entry["status"] == "completed":
            raise StateError(f"case {case_id} already completed")
        if entry["status"] == "failed" and status != "failed":
            # A failed arm is never relaunched (no implicit retry).
            raise StateError(
                f"case {case_id} failed earlier; relaunch is not permitted"
            )
        if entry["status"] in ("inherited",):
            raise StateError(f"case {case_id} is inherited; no execution")
        entry["status"] = status
        entry["updated_at"] = time.time()
        entry.update(fields)
        if status == "attempted":
            # Count each arm once in the 'attempted' counter; individual
            # launches (e.g. recovery of an interrupted case) are tracked
            # in entry["attempts"] so restarts never double-count arms.
            entry["attempts"] = entry.get("attempts", 0) + 1
            if entry["attempts"] == 1:
                data["counters"]["attempted"] += 1
        elif status == "completed":
            data["counters"]["completed"] += 1
        elif status == "inherited":
            data["counters"]["inherited"] += 1
        elif status == "held":
            data["counters"]["held"] += 1
        elif status == "failed":
            data["counters"]["failed"] += 1
        data["updated_at"] = time.time()
        self.save(data)

    def record_fault(self, data: dict, case_id: str, stage: str, error: str,
                     rc: int | None = None, log_path: str | None = None) -> None:
        """First unexpected fault latches the gate: no later launches."""
        if data["first_fault"] is None:
            data["first_fault"] = {
                "case_id": case_id,
                "stage": stage,
                "error": str(error)[:500],
                "rc": rc,
                "log_path": log_path,
                "at": time.time(),
                "cumulative_elapsed_s": data["budget"][
                    "cumulative_elapsed_s"
                ],
            }
        data["gate_latched"] = True
        data["status"] = "first_fault_stopped"
        data["updated_at"] = time.time()
        self.save(data)

    def request_stop(self, data: dict) -> None:
        data["stop_requested"] = True
        data["updated_at"] = time.time()
        self.save(data)

    def finish(self, data: dict, status: str) -> None:
        _require_non_terminal(data)
        data["status"] = status
        data["updated_at"] = time.time()
        self.save(data)


def _require_non_terminal(data: dict) -> None:
    if data.get("status") in TERMINAL:
        raise StateError(
            f"mission is terminal ({data['status']}); no new launch"
        )
