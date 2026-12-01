"""Persistent job ledger with restart recovery and replay protection.

Every state transition is written atomically (tmp file + fsync + rename)
*before* the corresponding acknowledgment is published, so a crash can
never turn into a duplicate launch: on restart, any job in a non-terminal
state is either re-adopted by the single lock holder or left untouched for
the next cycle, but the claim record prevents a second claim of the same
job ID.
"""

from __future__ import annotations

import errno
import fcntl
import json
import os
import time
from pathlib import Path
from typing import Any, Mapping

from .jobs import content_sha256, spec_sha256

#: Non-terminal states a restarted worker may re-adopt.
ADOPTABLE = ("claimed", "running")

TERMINAL = ("completed", "failed", "rejected", "cancelled")


def worker_id_marker() -> str:
    """Marker recorded for entries created without a live worker identity."""
    return "malformed-intake"


class LedgerConflict(RuntimeError):
    """Duplicate job ID, replayed content or concurrent claim."""


class Ledger:
    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fh = None

    # -- locking ---------------------------------------------------------
    def __enter__(self) -> "Ledger":
        self._fh = open(self.path.with_suffix(".lock"), "a+")
        fcntl.flock(self._fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return self

    def __exit__(self, *exc) -> None:
        if self._fh is not None:
            fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
            self._fh.close()
            self._fh = None

    # -- persistence -----------------------------------------------------
    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"jobs": {}}
        with open(self.path, encoding="utf-8") as fh:
            data = json.load(fh)
        if not isinstance(data, dict) or not isinstance(data.get("jobs"), dict):
            raise RuntimeError("corrupt ledger")
        return data
    def _save(self, data: Mapping[str, Any]) -> None:
        tmp = self.path.with_suffix(".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, indent=1, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)
        try:
            dir_fd = os.open(
                self.path.parent, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
            )
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass

    # -- API ---------------------------------------------------------------
    def claim(
        self,
        spec: Mapping[str, Any],
        worker_id: str,
        *,
        attempt: Mapping[str, Any] | None = None,
        request_sha256: str | None = None,
    ) -> dict[str, Any]:
        """Durably claim a validated job. Raises LedgerConflict on any
        duplicate ID, replayed spec content, changed content for an
        already-known job, altered attempt/grant identity or exhausted
        grant-wide job limit.

        ``attempt`` binds the ledger to one local grant:
        ``{"attempt_id", "grant_sha256", "job_limit"}``. When supplied, the
        first claim durably records the attempt and a consumed counter;
        every later claim verifies the identity and refuses to exceed the
        limit. This is the persistent grant-wide consumption record: it
        survives restarts (the ledger file is the durable store) and has
        no reset path reachable from remote content.
        """
        data = self._load()
        jobs: dict[str, Any] = data["jobs"]
        job_id = spec["job_id"]
        digest = spec_sha256(spec)
        content = content_sha256(spec)
        if attempt is not None:
            self._check_attempt(data, attempt)
        entry = jobs.get(job_id)
        if entry is not None:
            if entry["spec_sha256"] != digest:
                raise LedgerConflict(
                    f"job {job_id!r} already exists with different content"
                )
            raise LedgerConflict(f"job {job_id!r} is a duplicate (state "
                                f"{entry['state']!r})")
        # Persisted grant-wide consumption is checked before replay
        # detection so an exhausted one-job grant rejects every new job.
        attempt_record = None
        if attempt is not None:
            attempt_record = data["attempt"]
            if attempt_record["consumed"] >= int(attempt["job_limit"]):
                raise LedgerConflict(
                    "grant-wide job limit reached "
                    f"({attempt_record['consumed']}/{attempt['job_limit']})"
                )
        # Replay detection: identical immutable content under a new ID.
        for other_id, other in jobs.items():
            if other.get("content_sha256") == content:
                raise LedgerConflict(
                    f"replay of job {other_id!r} under new id {job_id!r}"
                )
        if attempt_record is not None:
            attempt_record["consumed"] += 1
            attempt_record["last_job_id"] = job_id
            attempt_record["updated_at"] = time.time()
        record = {
            "state": "claimed",
            "spec": dict(spec),
            "spec_sha256": digest,
            "content_sha256": content,
            "claimed_at": time.time(),
            "claimed_by": worker_id,
            "updated_at": time.time(),
        }
        if attempt is not None:
            record["attempt_id"] = str(attempt["attempt_id"])
            record["grant_sha256"] = str(attempt["grant_sha256"])
        if request_sha256 is not None:
            record["request_sha256"] = str(request_sha256)
        # Persist BEFORE any acknowledgment is published.
        jobs[job_id] = record
        self._save(data)
        return record

    # -- attempt binding -------------------------------------------------
    def _check_attempt(
        self, data: Mapping[str, Any], attempt: Mapping[str, Any]
    ) -> None:
        for key in ("attempt_id", "grant_sha256", "job_limit"):
            if key not in attempt:
                raise LedgerConflict(f"attempt binding missing {key!r}")
        existing = data.get("attempt")
        if existing is None:
            data["attempt"] = {
                "attempt_id": str(attempt["attempt_id"]),
                "grant_sha256": str(attempt["grant_sha256"]),
                "job_limit": int(attempt["job_limit"]),
                "consumed": 0,
                "created_at": time.time(),
                "updated_at": time.time(),
            }
            return
        if existing.get("attempt_id") != str(attempt["attempt_id"]):
            raise LedgerConflict(
                "ledger belongs to a different attempt: "
                f"{existing.get('attempt_id')!r}"
            )
        if existing.get("grant_sha256") != str(attempt["grant_sha256"]):
            raise LedgerConflict("local grant changed after the first claim")
        if int(existing.get("job_limit", 0)) != int(attempt["job_limit"]):
            raise LedgerConflict("local grant job limit changed")

    def attempt_record(self) -> dict[str, Any] | None:
        return self._load().get("attempt")

    def consumed(self, attempt_id: str | None = None) -> int:
        record = self._load().get("attempt")
        if record is None:
            return 0
        if attempt_id is not None and record.get("attempt_id") != attempt_id:
            return 0
        return int(record.get("consumed", 0))

    def claim_malformed(self, job_id: str, reason: str) -> dict[str, Any]:
        """Durably record a malformed request (no spec to execute)."""
        data = self._load()
        jobs: dict[str, Any] = data["jobs"]
        if job_id in jobs:
            raise LedgerConflict(f"job {job_id!r} already known")
        record = {
            "state": "rejected",
            "spec": None,
            "spec_sha256": None,
            "content_sha256": None,
            "rejected_reason": reason[:300],
            "claimed_at": time.time(),
            "claimed_by": worker_id_marker(),
            "updated_at": time.time(),
        }
        jobs[job_id] = record
        self._save(data)
        return record

    def get(self, job_id: str) -> dict[str, Any] | None:
        return self._load()["jobs"].get(job_id)

    def adoptable(self) -> list[str]:
        """Job IDs left in a non-terminal state by a previous worker."""
        return [
            job_id
            for job_id, entry in self._load()["jobs"].items()
            if entry["state"] in ADOPTABLE
        ]

    def mark(self, job_id: str, state: str, **fields: Any) -> dict[str, Any]:
        if state not in TERMINAL + ADOPTABLE:
            raise ValueError(f"unknown state {state!r}")
        data = self._load()
        entry = data["jobs"].get(job_id)
        if entry is None:
            raise KeyError(job_id)
        if entry["state"] in TERMINAL and state not in TERMINAL:
            raise LedgerConflict(
                f"job {job_id!r} is terminal ({entry['state']!r})"
            )
        entry["state"] = state
        entry["updated_at"] = time.time()
        entry.update(fields)
        self._save(data)
        return entry
