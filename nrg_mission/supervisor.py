"""The application-neutral mission supervisor.

One execution owner (flock on the state file), fresh attempt identity,
first-fault gate (an unexpected fault prohibits every later launch), no
implicit retries (failed arms are never relaunched), cumulative persisted
wall budget with a sealed seal reserve, explicit stop/status, actual byte
accounting with conservative caps, inheritance by raw-byte hashes and
archive sealing with independent readback.

Verdict taxonomy (never conflated):
* ``completed`` — the child ran to its native controls and validated.
* ``failed``    — runtime fault (crash, unreadable outputs, truncated
  history, deadline, storage cap): latches the first-fault gate.
* ``held``      — never launched (budget, storage headroom, gate, stop).
* ``inherited`` — bound from a prior archive by raw-byte hash.
Finite but scientifically inaccurate results are NOT faults: they
complete with recorded science metrics and a separate science verdict.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable

from .archive import ArchiveError, inherit_member, seal_archive
from .nrg_adapter import CaseError, prepare_case, run_case, validate_case
from .proc import ProcessDeadlineExceeded, ProcessFailed, free_bytes, \
    run_bounded, tree_bytes
from .reference_adapter import ReferenceError, run_reference
from .spec import (GrantError, SpecError, check_pins, check_roots,
                   validate_grant, validate_spec)
from .state import StateLockBusy, StateError, TERMINAL, MissionState


class MissionStopRequested(RuntimeError):
    pass


class StorageCapExceeded(RuntimeError):
    pass


class MissionSupervisor:
    def __init__(self, state_path: str | Path):
        self.state = MissionState(state_path)

    # -- public API ---------------------------------------------------------
    def status(self) -> dict[str, Any]:
        """Read-only status; never restarts or mutates anything."""
        with self.state:
            data = self.state.load()
        return {
            "mission_id": data["mission_id"],
            "attempt_id": data["attempt_id"],
            "status": data["status"],
            "counters": dict(data["counters"]),
            "budget": dict(data["budget"]),
            "remaining_wall_s": self.state.remaining_wall(data),
            "first_fault": data["first_fault"],
            "gate_latched": data["gate_latched"],
            "stop_requested": data["stop_requested"],
            "cases": {
                cid: entry.get("status")
                for cid, entry in data["cases"].items()
            },
        }

    def status_readonly(self) -> dict[str, Any]:
        """Lock-free status read for observers during a live run.

        Reads the persisted state file directly; never takes the
        exclusive lock, never restarts or mutates anything.
        """
        data = self.state.load()
        return {
            "mission_id": data["mission_id"],
            "attempt_id": data["attempt_id"],
            "status": data["status"],
            "counters": dict(data["counters"]),
            "budget": dict(data["budget"]),
            "remaining_wall_s": self.state.remaining_wall(data),
            "first_fault": data["first_fault"],
            "gate_latched": data["gate_latched"],
            "stop_requested": data["stop_requested"]
            or self._stop_flag().exists(),
            "cases": {
                cid: entry.get("status")
                for cid, entry in data["cases"].items()
            },
        }

    def stop(self) -> dict[str, Any]:
        """Explicit stop: no new launch after this point.

        Uses a lock-free flag file so a stop can be delivered even while
        a supervisor run holds the state lock; the run observes the flag
        at case boundaries and during child polling.
        """
        flag = self._stop_flag()
        flag.parent.mkdir(parents=True, exist_ok=True)
        tmp = flag.with_suffix(".tmp")
        tmp.write_text(json.dumps({"requested_at": time.time()}))
        os.replace(tmp, flag)
        try:
            with self.state:
                data = self.state.load()
                data["stop_requested"] = True
                data["updated_at"] = time.time()
                self.state.save(data)
        except Exception:
            pass  # the flag file is authoritative during a live run
        return self.status_safe()

    def _stop_flag(self) -> Path:
        return self.state.path.with_suffix(".stop")

    def status_safe(self) -> dict[str, Any]:
        """Best-effort status without the exclusive lock."""
        try:
            with self.state:
                return self.status()
        except Exception:
            data = self.state.load()
            return {"mission_id": data.get("mission_id"),
                    "status": data.get("status"),
                    "stop_requested": True}

    def start(
        self,
        spec_path: str | Path,
        *,
        python_bin: str | None = None,
    ) -> dict[str, Any]:
        """Run (or resume) one mission to a terminal or held state."""
        with open(spec_path, encoding="utf-8") as fh:
            raw = json.load(fh)
        spec = validate_spec(raw)
        grant = validate_grant(
            _grant_path_for(spec, spec_path), spec["grant_sha256"]
        )
        verified_pins = check_pins(spec)
        check_roots(spec)

        stage = Path(spec["roots"]["stage_dir"])
        archive_dir = Path(spec["roots"]["archive_dir"])
        log_dir = stage / "_logs"
        limits = spec["limits"]
        python_bin = python_bin or "python3"

        with self.state:
            data = self.state.initialize(spec, spec["grant_sha256"])
            attempt_started = time.monotonic()

            if data["status"] == "prepared":
                self.state.mark_running(data)

            stop_flag = self._stop_flag()

            def _stop_now() -> bool:
                """External stop flag (lock-free) or in-state request."""
                if data["stop_requested"]:
                    return True
                if stop_flag.exists():
                    data["stop_requested"] = True
                    try:
                        stop_flag.unlink()
                    except OSError:
                        pass
                    data["updated_at"] = time.time()
                    self.state.save(data)
                    return True
                return False

            # -- inheritance: bind by raw-byte hash, never re-execute ------
            inherited_records = {}
            for item in spec.get("inheritance", []):
                try:
                    record = inherit_member(
                        archive_path=item["archive"],
                        member=item["member"],
                        raw_sha256=item["raw_sha256"],
                    )
                except ArchiveError as exc:
                    # Inheritance failure holds dependent work; it is not
                    # an execution fault and latches nothing.
                    self.state.mark_case(
                        data, item.get("case_id", item["member"]),
                        "held", held_reason=f"inheritance: {exc}"[:300],
                    )
                    continue
                inherited_records[item["member"]] = record
                self.state.mark_case(
                    data, item.get("case_id", item["member"]), "inherited",
                    record=record,
                )

            # -- execution loop ------------------------------------------------
            for case in spec["cases"]:
                case_id = case["case_id"]
                entry = self.state.case_status(data, case_id)
                if entry is not None and entry["status"] in (
                    "completed", "inherited", "failed"
                ):
                    continue  # never relaunch completed/inherited/failed

                if data["gate_latched"]:
                    self.state.mark_case(
                        data, case_id, "held",
                        held_reason="first-fault gate latched",
                    )
                    continue
                if _stop_now():
                    self.state.mark_case(
                        data, case_id, "held", held_reason="stop requested",
                    )
                    continue

                remaining = self.state.remaining_wall(data)
                headroom = (
                    float(limits["child_external_s"])
                    + float(limits["seal_reserve_s"])
                )
                if remaining <= headroom:
                    self.state.mark_case(
                        data, case_id, "held",
                        held_reason=(
                            f"insufficient remaining wall budget "
                            f"({remaining:.1f}s <= headroom {headroom:.1f}s)"
                        ),
                    )
                    continue
                if free_bytes(stage) < float(limits["min_free_bytes"]):
                    self.state.mark_case(
                        data, case_id, "held",
                        held_reason="low free space before launch",
                    )
                    continue

                # Fresh attempt marker persisted before launch.
                self.state.mark_case(data, case_id, "attempted")
                self.state.add_elapsed(data, 0.0)  # touch/persist
                case_started = time.monotonic()
                try:
                    case_dir = self._prepare(spec, case, stage, log_dir)
                    result = self._run(
                        spec, case, case_dir, log_dir, data, stage,
                        archive_dir, stop_check=_stop_now,
                    )
                    evidence = validate_case(
                        case_dir=case_dir,
                        cadence_s=float(
                            case.get("expected", {}).get(
                                "cadence_s", 1e-5
                            )
                        ),
                        rc=result["rc"],
                        log_tail=result["stderr_tail"],
                    )
                    evidence["child_wall_s"] = result["wall_s"]
                    science_verdict = "COMPLETED_SCIENCE_METRICS_RECORDED"
                    if evidence["endpoint"]["native_final_time_s"] < float(
                        case.get("expected", {}).get("final_time_s", 0.0)
                    ):
                        science_verdict = "COMPLETED_FINITE_INACCURATE"
                    self.state.mark_case(
                        data, case_id, "completed",
                        evidence=evidence, science_verdict=science_verdict,
                    )
                except MissionStopRequested:
                    # Explicit operator stop during a run: the case is
                    # held (not failed), the gate is NOT latched.
                    data["stop_requested"] = True
                    data["updated_at"] = time.time()
                    self.state.mark_case(
                        data, case_id, "held",
                        held_reason="stop requested during run",
                    )
                    self.state.save(data)
                    continue
                except (ProcessFailed, ProcessDeadlineExceeded, CaseError,
                        StorageCapExceeded) as exc:
                    # Runtime fault: latch the first-fault gate. Later
                    # cases must not launch; they are reported as held.
                    self.state.mark_case(
                        data, case_id, "failed", error=str(exc)[:300]
                    )
                    self.state.record_fault(
                        data, case_id, _stage_of(exc), str(exc)
                    )
                    continue
                finally:
                    self.state.add_elapsed(
                        data, time.monotonic() - case_started
                    )

            # -- bounded reference worker (own deadline, separate counters) --
            for ref in spec.get("reference", []):
                if data["gate_latched"] or _stop_now():
                    break
                remaining = self.state.remaining_wall(data)
                if remaining <= float(limits["reference_external_s"]) + \
                        float(limits["seal_reserve_s"]):
                    break
                ref_started = time.monotonic()
                try:
                    payload = run_reference(
                        work_dir=stage,
                        python_bin=python_bin,
                        request=ref["request"],
                        external_s=float(limits["reference_external_s"]),
                        grace_s=float(limits["child_grace_s"]),
                        log_dir=log_dir,
                    )
                    data.setdefault("reference_results", {})[
                        ref.get("request_id", str(len(ref)))
                    ] = payload
                    self.state.save(data)
                except (ProcessFailed, ReferenceError,
                        ProcessDeadlineExceeded) as exc:
                    self.state.record_fault(
                        data, ref.get("request_id", "?"), "reference",
                        str(exc),
                    )
                    break
                finally:
                    self.state.add_elapsed(
                        data, time.monotonic() - ref_started
                    )

            # -- sealing --------------------------------------------------------
            if _stop_now() and data["status"] not in TERMINAL:
                self.state.finish(data, "stopped")
            elif data["gate_latched"]:
                pass  # first_fault_stopped already recorded
            else:
                remaining = self.state.remaining_wall(data)
                if remaining <= 0:
                    # Budget exhausted before sealing: preserve the
                    # truthful partial stage, never a fake archive.
                    self.state.finish(data, "budget_exhausted")
                else:
                    seal_started = time.monotonic()

                    def _seal_deadline_check() -> None:
                        # Deadline during seal: abort, preserve the
                        # truthful partial stage, never fake completion.
                        if self.state.remaining_wall(data) <= 0:
                            raise ArchiveError(
                                "seal deadline exceeded (mission budget)"
                            )

                    try:
                        members = []
                        for path in sorted(stage.rglob("*")):
                            if path.is_file() and not path.is_symlink():
                                members.append(
                                    (str(path.relative_to(stage)), path)
                                )
                        receipt = seal_archive(
                            members=members,
                            archive_path=archive_dir / (
                                f"{spec['mission_id']}_"
                                f"{data['attempt_id']}.zip"
                            ),
                            case_records=data["cases"],
                            progress_check=_seal_deadline_check,
                        )
                        data["archive_receipt"] = receipt
                        self.state.save(data)
                        self.state.add_elapsed(
                            data, time.monotonic() - seal_started
                        )
                        counters = data["counters"]
                        if counters["attempted"] > counters["completed"]:
                            self.state.finish(data, "completed_partial")
                        else:
                            self.state.finish(data, "completed")
                    except (ArchiveError, OSError) as exc:
                        # Deadline/cap during seal: preserve the partial
                        # stage truthfully; do not invent a completion.
                        self.state.add_elapsed(
                            data, time.monotonic() - seal_started
                        )
                        self.state.record_fault(
                            data, "-", "seal", str(exc)
                        )
            return self.status()

    # -- internals ---------------------------------------------------------
    def _prepare(self, spec, case, stage, log_dir):
        log_dir.mkdir(parents=True, exist_ok=True)
        return prepare_case(
            interface_bin=spec["pins"]["interface"]["path"],
            namelist=case["namelist"],
            stage_dir=stage,
            case_id=case["case_id"],
            work_cwd=str(Path(case["namelist"]).resolve().parent),
            external_s=float(spec["limits"]["child_external_s"]),
            grace_s=float(spec["limits"]["child_grace_s"]),
            log_dir=log_dir,
        )

    def _run(self, spec, case, case_dir, log_dir, data, stage, archive_dir,
            stop_check=None):
        limits = spec["limits"]
        stage_cap = float(limits["stage_bytes_cap"])
        combined_cap = float(limits["combined_bytes_cap"])

        def poll_hook(elapsed, proc):
            if stop_check is not None and stop_check():
                raise MissionStopRequested("stop requested during run")
            stage_bytes = tree_bytes(stage)
            if stage_bytes > stage_cap:
                raise StorageCapExceeded(
                    f"stage bytes {stage_bytes} > cap {stage_cap}"
                )
            combined = stage_bytes + tree_bytes(archive_dir)
            if combined > combined_cap:
                raise StorageCapExceeded(
                    f"combined bytes {combined} > cap {combined_cap}"
                )
            rate = stage_bytes / max(elapsed, 1e-9)
            max_rate = float(limits.get("max_write_rate_bytes_per_s", 0))
            if max_rate and rate > max_rate and elapsed > 1.0:
                raise StorageCapExceeded(
                    f"sudden write growth {rate:.3g} B/s > {max_rate:.3g}"
                )

        return run_case(
            computing_module=spec["pins"]["computing_module"]["path"],
            case_dir=case_dir,
            external_s=float(limits["child_external_s"]),
            grace_s=float(limits["child_grace_s"]),
            log_dir=log_dir,
            poll_hook=poll_hook,
        )


def _stage_of(exc: Exception) -> str:
    if isinstance(exc, ProcessFailed):
        return "run"
    if isinstance(exc, ProcessDeadlineExceeded):
        return "deadline"
    if isinstance(exc, CaseError):
        return "validate"
    if isinstance(exc, StorageCapExceeded):
        return "storage"
    if isinstance(exc, MissionStopRequested):
        return "stop"
    return "unknown"


def _grant_path_for(spec, spec_path) -> Path:
    """The grant lives next to the spec unless an absolute path is given."""
    grant_field = spec.get("grant_path")
    if isinstance(grant_field, str) and grant_field:
        return Path(grant_field)
    return Path(spec_path).resolve().parent / "mission_grant.json"
