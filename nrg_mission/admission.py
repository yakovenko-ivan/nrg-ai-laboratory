"""Fail-closed scientific admission and data-only capability requests.

Science is a distinct lane.  This module adds a thin admission interface on
top of the *existing* ``nrg_mission`` declarative contract.  It never
launches production science:

* only the closed deterministic fixture operation is registered;
* unsupported operations, unresolved hard caps, missing scientific pins or
  absent launch authority return ``HOLD``/``STOP`` without executing;
* a capability request is data only and can be consumed only by a separate
  authenticated *development* fixture grant, never by resuming the failed
  scientific case;
* no generic shell, development write or promotion authority exists here.

The fixture handler is deliberately pure Python and deterministic.  It
produces a small hashed evidence record so the integration path can be
tested without pretending that the full G controller is qualified.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import time
from pathlib import Path
from typing import Any, Callable, Mapping

from nrg_mission.spec import (
    SpecError,
    GrantError as MissionGrantError,
    validate_grant,
    validate_spec,
)


ADMISSION_SCHEMA = "nrg-a1-science-admission/1"
CAPABILITY_SCHEMA = "nrg-a1-capability-request/1"
CAPABILITY_CONSUMPTION_SCHEMA = "nrg-a1-capability-consumption/1"
MAX_QUESTION_BYTES = 4096
MAX_ACCEPTANCE_BYTES = 4096
MAX_FAULT_BYTES = 512
MAX_CAPABILITY_BYTES = 64 * 1024

_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_FORBIDDEN_OPERATIONS = frozenset({
    "shell", "bash", "sh", "exec", "run", "spawn", "write", "edit",
    "install", "push", "merge", "delete", "rm", "sudo", "eval",
})
DISPOSITIONS = ("ACCEPTED", "HOLD", "STOP")


class AdmissionError(RuntimeError):
    """A scientific admission request is malformed or unsafe."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical(document: Mapping[str, Any]) -> bytes:
    return json.dumps(
        document, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        allow_nan=False,
    ).encode()


def _slug(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _SLUG.fullmatch(value):
        raise AdmissionError(f"{label} must be a short stable slug")
    return value


def _text(value: Any, label: str, limit: int) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AdmissionError(f"{label} must be non-empty text")
    if len(value.encode("utf-8")) > limit:
        raise AdmissionError(f"{label} exceeds the byte ceiling")
    if any(ord(ch) < 32 and ch not in "\n\t\r" for ch in value):
        raise AdmissionError(f"{label} contains control characters")
    return value


def _hex(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _HEX64.fullmatch(value):
        raise AdmissionError(f"{label} must be a lowercase sha256")
    return value


def _fixture_evaluate(spec: Mapping[str, Any], args: Mapping[str, Any] | None) -> dict[str, Any]:
    """Deterministic harmless fixture: no subprocess, no file writes."""
    args = dict(args or {})
    unknown = set(args) - {"fixture_id", "expected_value"}
    if unknown:
        raise AdmissionError(f"fixture arguments are closed: {sorted(unknown)}")
    fixture_id = _slug(args.get("fixture_id", "science-fixture"), "fixture_id")
    expected = args.get("expected_value", 1)
    if not isinstance(expected, int) or isinstance(expected, bool):
        raise AdmissionError("fixture expected_value must be an integer")
    observed = (sum(ord(ch) for ch in str(spec["mission_id"])) + expected) % 97
    evidence = {
        "fixture_id": fixture_id,
        "mission_id": spec["mission_id"],
        "expected_value": expected,
        "observed_value": observed,
        "deterministic": True,
        "production_execution": False,
    }
    digest = _sha256(_canonical(evidence))
    return {
        "accepted": True,
        "result": evidence,
        "evidence_sha256": digest,
        "scientific_verdict": "FIXTURE_ONLY",
    }


#: Closed operation registry.  There is intentionally no production NRG
#: operation here; adding one requires a separate reviewed release.
OPERATION_REGISTRY: dict[str, Callable[[Mapping[str, Any], Mapping[str, Any] | None], dict[str, Any]]] = {
    "fixture_evaluate": _fixture_evaluate,
}


def _refuse(
    disposition: str,
    code: str,
    reason: str,
    *,
    spec: Mapping[str, Any] | None = None,
    first_fault: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if disposition not in ("HOLD", "STOP"):
        raise AdmissionError("refusal disposition must be HOLD or STOP")
    return {
        "schema": ADMISSION_SCHEMA,
        "disposition": disposition,
        "accepted": False,
        "code": code,
        "reason": reason,
        "mission_id": (spec or {}).get("mission_id"),
        "executed_operation": False,
        "production_execution": False,
        "production_launch": False,
        "promotion": False,
        "first_fault": dict(first_fault) if first_fault else {
            "stage": "science_admission",
            "error": reason[:MAX_FAULT_BYTES],
        },
    }


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def admit_science_mission(
    spec: Any,
    *,
    grant_path: str | Path,
    grant_sha256: str,
    release: Any,
    workspace: Any,
    mission_type: str = "nrg-mission/1",
    operation: str | None = None,
    operation_args: Mapping[str, Any] | None = None,
    launch_authority: bool = False,
    hard_caps_resolved: bool = False,
    lane_store: Any | None = None,
    request: Mapping[str, Any] | None = None,
    release_store: Any | None = None,
    now: float | None = None,
) -> dict[str, Any]:
    """Return ACCEPTED only for the claimed deterministic fixture path.

    Every production-looking request is refused without launching a child.
    The accepted path consumes one persisted lane claim/receipt/budget before
    the pure fixture handler runs.
    """
    now = time.time() if now is None else now
    if not isinstance(spec, Mapping):
        return _refuse("STOP", "malformed_spec", "mission spec is not an object")
    try:
        checked = validate_spec(dict(spec))
    except (SpecError, ValueError, TypeError, RecursionError) as exc:
        return _refuse(
            "STOP", "malformed_spec", f"mission spec failed validation: {exc}",
            spec=spec if isinstance(spec, Mapping) else None,
        )
    if workspace.lane != "science":
        return _refuse(
            "STOP", "wrong_lane", "scientific admission requires the science lane",
            spec=checked,
        )
    if release is None:
        return _refuse(
            "HOLD", "missing_release",
            "no reviewed science release is selected", spec=checked,
        )
    if workspace.release_id is None or workspace.release_id != release.release_id:
        return _refuse(
            "HOLD", "release_mismatch",
            "workspace release pin does not match the candidate release",
            spec=checked,
        )
    try:
        grant = validate_grant(grant_path, grant_sha256)
    except (MissionGrantError, OSError, ValueError) as exc:
        return _refuse(
            "STOP", "malformed_grant", f"scientific admission grant failed: {exc}",
            spec=checked,
        )
    if checked.get("grant_sha256") != grant_sha256:
        return _refuse(
            "STOP", "grant_hash_mismatch",
            "mission spec grant_sha256 does not match the validated grant",
            spec=checked,
        )
    if grant.get("lane") != "science":
        return _refuse(
            "STOP", "wrong_lane", "grant is not a science-lane grant", spec=checked
        )
    if grant.get("workspace_id") != workspace.workspace_id:
        return _refuse(
            "STOP", "workspace_mismatch",
            "grant workspace does not match the science workspace", spec=checked,
        )
    if grant.get("release_id") != release.release_id:
        return _refuse(
            "STOP", "release_mismatch",
            "grant release does not match the candidate release", spec=checked,
        )
    if grant.get("launch_authority") is not True:
        return _refuse(
            "HOLD", "missing_launch_authority",
            "the digest-pinned grant does not carry launch authority",
            spec=checked,
        )
    if grant.get("hard_caps_resolved") is not True:
        return _refuse(
            "HOLD", "unresolved_hard_caps",
            "the digest-pinned grant does not carry resolved hard caps",
            spec=checked,
        )
    if not release.compatible(
        mission_type,
        lab_commit=workspace.lab_commit,
        nrg_commit=workspace.nrg_commit,
        nrg_build_sha256=workspace.nrg_build_sha256,
    ):
        return _refuse(
            "HOLD", "release_incompatible",
            "release is not compatible with the mission type or workspace pins",
            spec=checked,
        )
    roots = checked["roots"]
    if not _inside(Path(roots["stage_dir"]), workspace.runtime_root):
        return _refuse(
            "STOP", "root_escape",
            "stage_dir is outside the science runtime root", spec=checked,
        )
    if not _inside(Path(roots["archive_dir"]), workspace.state_root):
        return _refuse(
            "STOP", "root_escape",
            "archive_dir is outside the science state root", spec=checked,
        )
    for pin_name in ("computing_module", "interface"):
        if not _inside(Path(checked["pins"][pin_name]["path"]), workspace.source_root):
            return _refuse(
                "STOP", "pin_escape",
                f"{pin_name} pin is outside the science source clone", spec=checked,
            )
    if operation is None:
        return _refuse(
            "HOLD", "missing_operation", "no typed operation was requested",
            spec=checked,
        )
    if operation.lower() in _FORBIDDEN_OPERATIONS:
        return _refuse(
            "STOP", "generic_operation",
            "generic shell/write operations are not part of scientific admission",
            spec=checked,
        )
    handler = OPERATION_REGISTRY.get(operation)
    if handler is None:
        return _refuse(
            "HOLD", "unsupported_operation",
            f"operation is not in the qualified registry: {operation!r}",
            spec=checked,
        )
    if not hard_caps_resolved:
        return _refuse(
            "HOLD", "unresolved_hard_caps",
            "strict hard caps are not qualified; production science stays on HOLD",
            spec=checked,
        )
    if not launch_authority:
        return _refuse(
            "HOLD", "missing_launch_authority",
            "no fresh scientific launch authority is present",
            spec=checked,
        )
    if release_store is None:
        return _refuse(
            "HOLD", "missing_release_store",
            "accepted science admission requires the adopted release store",
            spec=checked,
        )
    store_root = getattr(release_store, "root", None)
    if (
        store_root is not None
        and getattr(workspace, "release_store_root", None) is not None
        and Path(store_root).resolve()
        != Path(workspace.release_store_root).resolve()
    ):
        return _refuse(
            "STOP", "release_store_mismatch",
            "release store is not the science workspace store", spec=checked,
        )
    try:
        current = release_store.current()
    except Exception as exc:
        return _refuse(
            "STOP", "release_store_error",
            f"science release store could not be read: {exc}", spec=checked,
        )
    if not current.get("installed"):
        return _refuse(
            "HOLD", "missing_release",
            "no science release is installed", spec=checked,
        )
    if current.get("manifest_sha256") != release.source_sha256:
        return _refuse(
            "STOP", "release_store_mismatch",
            "candidate release is not the adopted science release",
            spec=checked,
        )
    if lane_store is None or request is None:
        return _refuse(
            "HOLD", "missing_lane_claim",
            "the accepted path requires a persisted lane claim",
            spec=checked,
        )
    try:
        claim = lane_store.claim(request, now=now)
    except Exception as exc:
        return _refuse(
            "STOP", "claim_refused",
            f"single-use lane claim was refused: {exc}", spec=checked,
        )
    try:
        outcome = handler(checked, operation_args)
        receipt = lane_store.receipts.append("terminal", {
            "mission_id": checked["mission_id"],
            "operation": operation,
            "evidence_sha256": outcome["evidence_sha256"],
            "scientific_verdict": outcome["scientific_verdict"],
        })
        budget = lane_store.charge(wall_s=0.0, bytes_written=0)
    except Exception as exc:
        return _refuse(
            "STOP", "operation_refused", str(exc), spec=checked
        )
    return {
        "schema": ADMISSION_SCHEMA,
        "disposition": "ACCEPTED",
        "accepted": True,
        "code": "fixture_accepted",
        "reason": "deterministic scientific admission fixture completed",
        "mission_id": checked["mission_id"],
        "operation": operation,
        "claim": claim,
        "terminal_receipt": receipt,
        "budget": budget,
        "result": outcome["result"],
        "evidence_sha256": outcome["evidence_sha256"],
        "scientific_verdict": outcome["scientific_verdict"],
        "executed_operation": True,
        "production_execution": False,
        "production_launch": False,
        "promotion": False,
        "observed_at": now,
    }

# -- capability request (data only) -----------------------------------------


_CAPABILITY_FIELDS = frozenset({
    "schema", "workspace_id", "release_id", "mission_id",
    "scientific_question", "missing_operation", "first_fault",
    "evidence_sha256", "proposed_acceptance", "resource_estimate",
    "disposition", "created_at",
})


def build_capability_request(
    *,
    workspace_id: str,
    release_id: str,
    mission_id: str,
    scientific_question: str,
    missing_operation: str,
    first_fault: Mapping[str, Any],
    evidence_sha256: str,
    proposed_acceptance: str,
    resource_estimate: Mapping[str, Any],
    disposition: str,
    created_at: float | None = None,
) -> dict[str, Any]:
    """Build a bounded data-only request; it carries no authority."""
    fault = first_fault
    if not isinstance(fault, Mapping) or not {"stage", "error"} <= set(fault):
        raise AdmissionError("first_fault must contain stage and error")
    estimate = resource_estimate
    if not isinstance(estimate, Mapping) or set(estimate) != {
        "wall_s", "bytes",
    }:
        raise AdmissionError("resource_estimate must contain wall_s and bytes")
    wall = estimate["wall_s"]
    byte_estimate = estimate["bytes"]
    for value, label in ((wall, "wall_s"), (byte_estimate, "bytes")):
        if (
            not isinstance(value, (int, float))
            or isinstance(value, bool)
            or not math.isfinite(float(value))
            or float(value) < 0
        ):
            raise AdmissionError(f"resource_estimate {label} is invalid")
    document = {
        "schema": CAPABILITY_SCHEMA,
        "workspace_id": _slug(workspace_id, "workspace_id"),
        "release_id": _slug(release_id, "release_id"),
        "mission_id": _slug(mission_id, "mission_id"),
        "scientific_question": _text(
            scientific_question, "scientific_question", MAX_QUESTION_BYTES
        ),
        "missing_operation": _slug(missing_operation, "missing_operation"),
        "first_fault": {
            "stage": _text(fault["stage"], "first_fault.stage", 80),
            "error": _text(fault["error"], "first_fault.error", MAX_FAULT_BYTES),
        },
        "evidence_sha256": _hex(evidence_sha256, "evidence_sha256"),
        "proposed_acceptance": _text(
            proposed_acceptance, "proposed_acceptance", MAX_ACCEPTANCE_BYTES
        ),
        "resource_estimate": {
            "wall_s": float(wall),
            "bytes": int(byte_estimate),
        },
        "disposition": disposition,
        "created_at": time.time() if created_at is None else float(created_at),
    }
    return validate_capability_request(document)


def validate_capability_request(document: Any) -> dict[str, Any]:
    if not isinstance(document, Mapping):
        raise AdmissionError("capability request must be an object")
    if set(document) != _CAPABILITY_FIELDS:
        raise AdmissionError("capability request fields are invalid")
    if document.get("schema") != CAPABILITY_SCHEMA:
        raise AdmissionError("capability request schema mismatch")
    _slug(document["workspace_id"], "workspace_id")
    _slug(document["release_id"], "release_id")
    _slug(document["mission_id"], "mission_id")
    _text(document["scientific_question"], "scientific_question", MAX_QUESTION_BYTES)
    _slug(document["missing_operation"], "missing_operation")
    fault = document["first_fault"]
    if not isinstance(fault, Mapping) or set(fault) != {"stage", "error"}:
        raise AdmissionError("capability first_fault is malformed")
    _text(fault["stage"], "first_fault.stage", 80)
    _text(fault["error"], "first_fault.error", MAX_FAULT_BYTES)
    _hex(document["evidence_sha256"], "evidence_sha256")
    _text(document["proposed_acceptance"], "proposed_acceptance", MAX_ACCEPTANCE_BYTES)
    estimate = document["resource_estimate"]
    if not isinstance(estimate, Mapping) or set(estimate) != {"wall_s", "bytes"}:
        raise AdmissionError("capability resource_estimate is malformed")
    if (
        not isinstance(estimate["wall_s"], (int, float))
        or isinstance(estimate["wall_s"], bool)
        or not math.isfinite(float(estimate["wall_s"]))
        or float(estimate["wall_s"]) < 0
    ):
        raise AdmissionError("capability wall_s is invalid")
    if (
        not isinstance(estimate["bytes"], int)
        or isinstance(estimate["bytes"], bool)
        or estimate["bytes"] < 0
    ):
        raise AdmissionError("capability bytes is invalid")
    if document["disposition"] not in ("HOLD", "STOP"):
        raise AdmissionError("capability disposition must be HOLD or STOP")
    created = document["created_at"]
    if (
        not isinstance(created, (int, float))
        or isinstance(created, bool)
        or not math.isfinite(float(created))
    ):
        raise AdmissionError("capability created_at is invalid")
    if len(_canonical(document)) > MAX_CAPABILITY_BYTES:
        raise AdmissionError("capability request exceeds the byte ceiling")
    return dict(document)


def capability_request_sha256(request: Mapping[str, Any]) -> str:
    return _sha256(_canonical(validate_capability_request(request)))


def consume_capability_request(
    request: Mapping[str, Any],
    *,
    grant: Any,
    workspace: Any,
    now: float | None = None,
) -> dict[str, Any]:
    """Convert a capability request into a *separate* engineering mission.

    This never resumes the failed scientific case and never grants science
    write, launch or promotion authority.  The development grant's own
    closed operation/path scope remains the limit.
    """
    now = time.time() if now is None else now
    checked = validate_capability_request(request)
    if workspace.lane != "development":
        return {
            "schema": CAPABILITY_CONSUMPTION_SCHEMA,
            "verdict": "STOP",
            "reason": "capability requests are consumed only in development",
            "resume_scientific_case": False,
            "science_source_write": False,
            "production_launch": False,
            "promotion": False,
        }
    if grant.lane != "development" or grant.workspace_id != workspace.workspace_id:
        return {
            "schema": CAPABILITY_CONSUMPTION_SCHEMA,
            "verdict": "STOP",
            "reason": "grant is not a matching development grant",
            "resume_scientific_case": False,
            "science_source_write": False,
            "production_launch": False,
            "promotion": False,
        }
    if "capability_fixture" not in grant.operations:
        return {
            "schema": CAPABILITY_CONSUMPTION_SCHEMA,
            "verdict": "HOLD",
            "reason": "development grant does not authorize the capability fixture",
            "resume_scientific_case": False,
            "science_source_write": False,
            "production_launch": False,
            "promotion": False,
        }
    if not grant.is_live(now=now):
        return {
            "schema": CAPABILITY_CONSUMPTION_SCHEMA,
            "verdict": "HOLD",
            "reason": "development grant is not live",
            "resume_scientific_case": False,
            "science_source_write": False,
            "production_launch": False,
            "promotion": False,
        }
    digest = capability_request_sha256(checked)
    consumption_dir = Path(workspace.state_root) / "capability-consumption"
    consumption_dir.mkdir(parents=True, exist_ok=True)
    consumption_path = consumption_dir / f"{digest}.json"
    document = {
        "schema": CAPABILITY_CONSUMPTION_SCHEMA,
        "verdict": "ENGINEERING_MISSION_AUTHORIZED",
        "request_sha256": digest,
        "grant_id": grant.grant_id,
        "workspace_id": workspace.workspace_id,
        "mission_id": f"capability-{checked['mission_id']}",
        "authority": "engineering_fixture_only",
        "operations": [op for op in grant.operations if op == "capability_fixture"],
        "allowed_paths": list(grant.allowed_paths),
        "resume_scientific_case": False,
        "science_source_write": False,
        "production_launch": False,
        "promotion": False,
        "note": (
            "data-only capability intake; a separately authorized engineering "
            "mission remains necessary"
        ),
    }
    try:
        fd = os.open(
            consumption_path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL
            | getattr(os, "O_NOFOLLOW", 0),
            0o444,
        )
    except FileExistsError:
        return {
            "schema": CAPABILITY_CONSUMPTION_SCHEMA,
            "verdict": "HOLD",
            "reason": "capability request was already consumed",
            "request_sha256": digest,
            "resume_scientific_case": False,
            "science_source_write": False,
            "production_launch": False,
            "promotion": False,
        }
    try:
        os.write(fd, _canonical(document))
        os.fsync(fd)
    finally:
        os.close(fd)
    return document


def validate_capability_consumption(document: Any) -> dict[str, Any]:
    if not isinstance(document, Mapping):
        raise AdmissionError("capability consumption must be an object")
    if document.get("schema") != CAPABILITY_CONSUMPTION_SCHEMA:
        raise AdmissionError("capability consumption schema mismatch")
    if document.get("verdict") not in (
        "ENGINEERING_MISSION_AUTHORIZED", "HOLD", "STOP",
    ):
        raise AdmissionError("capability consumption verdict is invalid")
    for field in (
        "resume_scientific_case", "science_source_write",
        "production_launch", "promotion",
    ):
        if document.get(field) is not False:
            raise AdmissionError(
                f"capability intake may not set {field} to true"
            )
    return dict(document)
