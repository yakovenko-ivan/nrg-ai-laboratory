"""A1.3 non-authoritative remote telemetry for the control supervisor.

Two distinct, bounded, sanitized documents are produced here:

* a **rejection event**, published when a locally rejected remote request
  must be observable without granting that request any authority.  The
  event is keyed only by immutable identity (mission manifest digest, PR
  number, review id, rejection category).  It contains no job id, so it
  can never reserve or poison a job identifier, and it is explicitly
  marked ``authoritative: false`` / ``consumes_job: false``.
* a **heartbeat**, a deterministic snapshot of the supervisor's observed
  state: last successful poll, discovered count, rejection category,
  phase, consumption, first fault and expiry.  It distinguishes ``idle``
  from a failure state and never calls a model.

Neither document is authority.  The local grant and the qualified PR
identity verifier remain the only authority; these documents are
read-only operational telemetry for a future remote operator.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
from typing import Any, Mapping

from .sanitize import SanitizationError, sanitize_text

ATTEMPT = "a1.3-supervisor-v1"
EVENT_BASE = f"supervisor/{ATTEMPT}/events"
REJECTION_SCHEMA = "nrg-control-rejection-event/1"
HEARTBEAT_SCHEMA = "nrg-control-heartbeat/1"

HEARTBEAT_MIN_INTERVAL_S = 30.0
MAX_REASON_BYTES = 240
MAX_FAULT_BYTES = 240
MAX_DISCOVERED = 10_000

#: Closed rejection taxonomy.  Unknown categories are refused so that a
#: remote reader cannot be surprised by free-form local text.
REJECTION_CATEGORIES = frozenset({
    "malformed_request",
    "unknown_field",
    "unauthorized_actor",
    "stale_request",
    "expired_grant",
    "revoked_grant",
    "scope",
    "model",
    "manifest",
    "pr_identity",
    "review_identity",
    "base_revision",
    "protected_path",
    "replay",
    "consumed",
    "other",
})

#: Phases a heartbeat may advertise.  ``failed``/``stopped`` are failure
#: states; ``idle`` means no request has been observed yet.
HEARTBEAT_PHASES = frozenset({
    "idle", "polling", "working", "publishing", "stopping",
    "stopped", "failed",
})
FAILURE_STATUSES = frozenset({"failed", "stopped"})

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_SLUG = re.compile(r"^[A-Za-z0-9._:-]{1,80}$")


class TelemetryError(ValueError):
    """A telemetry document would be malformed or unsafe to publish."""


def _canonical_json(payload: Mapping[str, Any]) -> bytes:
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _require_hex64(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _HEX64.fullmatch(value):
        raise TelemetryError(f"{label} must be a lowercase sha256 digest")
    return value


def _require_slug(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _SLUG.fullmatch(value):
        raise TelemetryError(f"{label} must be a bounded identifier")
    return value


def _require_pr(value: Any) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise TelemetryError("pr_number must be a positive integer")
    return value


def _require_int(value: Any, label: str, *, minimum: int = 0) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise TelemetryError(f"{label} must be an integer >= {minimum}")
    return value


def _safe_text(value: Any, label: str, limit: int) -> str:
    try:
        return sanitize_text("" if value is None else str(value), limit)
    except SanitizationError as exc:
        raise TelemetryError(f"{label}: {exc}") from None


def rejection_event_key(
    *, manifest_sha256: str, pr_number: int, review_id: str,
    category: str,
) -> str:
    """Deterministic identity key; independent of local job ids."""
    _require_hex64(manifest_sha256, "manifest_sha256")
    _require_pr(pr_number)
    _require_slug(review_id, "review_id")
    if category not in REJECTION_CATEGORIES:
        raise TelemetryError("unknown rejection category")
    identity = {
        "manifest_sha256": manifest_sha256,
        "pr_number": pr_number,
        "review_id": review_id,
        "category": category,
    }
    return sha256_bytes(_canonical_json(identity))


def build_rejection_event(
    *,
    manifest_sha256: str,
    pr_number: int,
    review_id: str,
    category: str,
    reason: str,
    grant_id: str,
    expires_at: float,
    observed_at: float | None = None,
    attempt: str = ATTEMPT,
) -> dict[str, Any]:
    """Build one bounded, sanitized, explicitly non-authoritative event.

    Deliberately has no ``job_id`` field: a rejected remote request must
    not be able to reserve, predict or poison a local job identifier.
    """
    _require_slug(grant_id, "grant_id")
    _require_slug(attempt, "attempt")
    key = rejection_event_key(
        manifest_sha256=manifest_sha256, pr_number=pr_number,
        review_id=review_id, category=category,
    )
    now = time.time() if observed_at is None else float(observed_at)
    if not isinstance(expires_at, (int, float)) or isinstance(expires_at, bool):
        raise TelemetryError("expires_at must be a finite epoch")
    if float(expires_at) != float(expires_at) or float(expires_at) == float("inf"):
        raise TelemetryError("expires_at must be a finite epoch")
    event = {
        "schema": REJECTION_SCHEMA,
        "attempt": attempt,
        "authoritative": False,
        "consumes_job": False,
        "reserves_job_id": False,
        "event_key": key,
        "category": category,
        "manifest_sha256": manifest_sha256,
        "pr_number": pr_number,
        "review_id": review_id,
        "grant_id": grant_id,
        "expires_at": float(expires_at),
        "observed_at": now,
        "reason": _safe_text(reason, "reason", MAX_REASON_BYTES),
    }
    return validate_rejection_event(event)


_REJECTION_FIELDS = frozenset({
    "schema", "attempt", "authoritative", "consumes_job",
    "reserves_job_id", "event_key", "category", "manifest_sha256",
    "pr_number", "review_id", "grant_id", "expires_at", "observed_at",
    "reason",
})


def validate_rejection_event(event: Any) -> dict[str, Any]:
    if not isinstance(event, Mapping):
        raise TelemetryError("rejection event must be an object")
    if set(event) != _REJECTION_FIELDS:
        raise TelemetryError("rejection event has unexpected fields")
    if event.get("schema") != REJECTION_SCHEMA:
        raise TelemetryError("rejection event schema mismatch")
    _require_slug(event.get("attempt"), "attempt")
    _require_slug(event.get("grant_id"), "grant_id")
    _require_hex64(event.get("manifest_sha256"), "manifest_sha256")
    _require_pr(event.get("pr_number"))
    _require_slug(event.get("review_id"), "review_id")
    for flag in ("authoritative", "consumes_job", "reserves_job_id"):
        if event.get(flag) is not False:
            raise TelemetryError(f"{flag} must be false for a rejection event")
    for stamp in ("expires_at", "observed_at"):
        value = event.get(stamp)
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise TelemetryError(f"{stamp} must be a finite epoch")
        if value != value or value in (float("inf"), float("-inf")):
            raise TelemetryError(f"{stamp} must be a finite epoch")
    category = event.get("category")
    if category not in REJECTION_CATEGORIES:
        raise TelemetryError("unknown rejection category")
    key = rejection_event_key(
        manifest_sha256=event["manifest_sha256"],
        pr_number=event["pr_number"], review_id=event["review_id"],
        category=category,
    )
    if event.get("event_key") != key:
        raise TelemetryError("event_key does not match its identity")
    reason = event.get("reason")
    if not isinstance(reason, str) or len(reason.encode("utf-8")) > MAX_REASON_BYTES:
        raise TelemetryError("reason is over the byte ceiling")
    return dict(event)


def rejection_event_relpath(event: Mapping[str, Any]) -> str:
    validated = validate_rejection_event(event)
    return f"{EVENT_BASE}/rejections/{validated['event_key']}.json"


def build_heartbeat(
    *,
    grant_id: str,
    phase: str,
    status: str,
    last_successful_poll_at: float | None,
    discovered_count: int,
    rejection_category: str | None,
    consumed: int,
    limit: int,
    first_fault: Mapping[str, Any] | None,
    expires_at: float,
    now: float | None = None,
    attempt: str = ATTEMPT,
) -> dict[str, Any]:
    """Deterministic heartbeat; all times are explicit inputs.

    ``status`` distinguishes ``idle`` (no work observed) from a failure
    (``failed``/``stopped``).  ``first_fault`` is compact and sanitized,
    never a full prompt or credential-shaped text.
    """
    _require_slug(grant_id, "grant_id")
    _require_slug(attempt, "attempt")
    if phase not in HEARTBEAT_PHASES:
        raise TelemetryError("unknown heartbeat phase")
    if status not in HEARTBEAT_PHASES:
        raise TelemetryError("unknown heartbeat status")
    _require_int(discovered_count, "discovered_count")
    if discovered_count > MAX_DISCOVERED:
        raise TelemetryError("discovered_count is implausible")
    _require_int(consumed, "consumed")
    _require_int(limit, "limit")
    if consumed > limit:
        raise TelemetryError("consumed exceeds limit")
    if rejection_category is not None and rejection_category not in REJECTION_CATEGORIES:
        raise TelemetryError("unknown rejection category")
    now_value = time.time() if now is None else float(now)
    if last_successful_poll_at is not None:
        last_poll = float(last_successful_poll_at)
        if last_poll != last_poll or last_poll in (float("inf"), float("-inf")):
            raise TelemetryError("last_successful_poll_at must be finite")
    else:
        last_poll = None
    fault = None
    if first_fault is not None:
        if not isinstance(first_fault, Mapping):
            raise TelemetryError("first_fault must be an object")
        stage = _safe_text(first_fault.get("stage", ""), "stage", 60)
        fault = {
            "stage": stage,
            "error": _safe_text(
                first_fault.get("error", ""), "error", MAX_FAULT_BYTES
            ),
        }
    heartbeat = {
        "schema": HEARTBEAT_SCHEMA,
        "attempt": attempt,
        "grant_id": grant_id,
        "phase": phase,
        "status": status,
        "is_idle": status == "idle",
        "is_failure": status in FAILURE_STATUSES or fault is not None,
        "last_successful_poll_at": last_poll,
        "discovered_count": discovered_count,
        "rejection_category": rejection_category,
        "consumed": consumed,
        "limit": limit,
        "first_fault": fault,
        "expires_at": float(expires_at),
        "observed_at": now_value,
    }
    return validate_heartbeat(heartbeat)


_HEARTBEAT_FIELDS = frozenset({
    "schema", "attempt", "grant_id", "phase", "status", "is_idle",
    "is_failure", "last_successful_poll_at", "discovered_count",
    "rejection_category", "consumed", "limit", "first_fault",
    "expires_at", "observed_at",
})


def validate_heartbeat(document: Any) -> dict[str, Any]:
    if not isinstance(document, Mapping):
        raise TelemetryError("heartbeat must be an object")
    if set(document) != _HEARTBEAT_FIELDS:
        raise TelemetryError("heartbeat has unexpected fields")
    if document.get("schema") != HEARTBEAT_SCHEMA:
        raise TelemetryError("heartbeat schema mismatch")
    _require_slug(document.get("attempt"), "attempt")
    _require_slug(document.get("grant_id"), "grant_id")
    if document.get("phase") not in HEARTBEAT_PHASES:
        raise TelemetryError("unknown heartbeat phase")
    if document.get("status") not in HEARTBEAT_PHASES:
        raise TelemetryError("unknown heartbeat status")
    fault = document.get("first_fault")
    if fault is not None:
        if not isinstance(fault, Mapping) or set(fault) != {"stage", "error"}:
            raise TelemetryError("first_fault must be {stage, error}")
    expected_idle = document.get("status") == "idle"
    expected_failure = (
        document.get("status") in FAILURE_STATUSES or fault is not None
    )
    if document.get("is_idle") is not expected_idle:
        raise TelemetryError("is_idle is inconsistent with status")
    if document.get("is_failure") is not expected_failure:
        raise TelemetryError("is_failure is inconsistent with status/fault")
    return dict(document)


def heartbeat_relpath(*, grant_id: str, attempt: str = ATTEMPT) -> str:
    _require_slug(grant_id, "grant_id")
    _require_slug(attempt, "attempt")
    return f"{EVENT_BASE}/heartbeat/{attempt}-{grant_id}.json"


def rate_limit_ok(
    last_emitted_at: float | None, now: float,
    min_interval_s: float = HEARTBEAT_MIN_INTERVAL_S,
) -> bool:
    """Rate limit without an LLM: pure clock arithmetic."""
    if min_interval_s < 0:
        raise TelemetryError("min_interval_s must be non-negative")
    if last_emitted_at is None:
        return True
    return (float(now) - float(last_emitted_at)) >= float(min_interval_s)


def canonical_bytes(document: Mapping[str, Any]) -> bytes:
    return _canonical_json(document)
