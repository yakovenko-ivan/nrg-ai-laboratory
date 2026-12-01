"""Local grant validation for the control transport.

The local grant is the only authority. It is an immutable, locally
installed file with an absolute UTC expiry; it names the exact control
repository and branch, the authorized operation, its pinned typed
arguments, the freshness bounds, the report size cap and a grant-wide
persistent job limit. Remote job content is checked against it and can
never expand it.

Trust model (repository ACL, not per-sender identity)
-----------------------------------------------------
``submitted_by`` in a request is self-declared metadata, **not** an
authenticated identity. The trust anchor is write access to the private
control repository: anyone who can push to it can create a request, and
the repository ACL is the authority boundary. This grant therefore
authorizes exactly one harmless, read-only operation for a single
submission; it does not authenticate individual senders and must not be
reused for any higher-authority operation. Operations requiring an
authenticated sender are intentionally disabled until separately
qualified.
"""

from __future__ import annotations

import errno
import hashlib
import json
import os
import stat
import time
from pathlib import Path
from typing import Any, Mapping

from .jobs import OPERATIONS, JobSpecError, validate_operation_args


class GrantError(ValueError):
    """Raised when a job is not authorized by the local grant."""


TRUST_MODEL = (
    "repository ACL writer group, not individual sender identity; "
    "submitted_by is self-declared metadata; one read-only probe only"
)


class Grant:
    """The local, authoritative job policy."""

    def __init__(self, data: Mapping[str, Any], *, source_sha256: str = ""):
        self.attempt_id: str = str(data["attempt_id"])
        self.expires_at: float = float(data["expires_at"])
        self.control_repo: str = str(data["control_repo"])
        self.control_branch: str = str(data.get("control_branch", "main"))
        self.max_total_jobs: int = int(data["max_total_jobs"])
        self.model: str = str(data["model"])
        self.rpc_thinking: str = str(data.get("rpc_thinking", "low"))
        self.trust_model: str = TRUST_MODEL
        self.source_sha256 = source_sha256
        if not self.attempt_id or len(self.attempt_id) > 64:
            raise GrantError("attempt_id must be a short non-empty string")
        if self.max_total_jobs < 1:
            raise GrantError("max_total_jobs must be >= 1")
        if self.control_branch not in ("main", "control"):
            raise GrantError("grant names an unsupported control branch")
        self.authorized_submitters: frozenset[str] = frozenset(
            data.get("authorized_submitters", ())
        )
        allowed = data.get("allowed_operations")
        if allowed is None:
            # Fail closed: the grant must name its operations explicitly.
            raise GrantError("grant must name allowed_operations explicitly")
        unknown = set(allowed) - set(OPERATIONS)
        if unknown:
            raise GrantError(f"grant names unknown operations: {sorted(unknown)}")
        self.allowed_operations: frozenset[str] = frozenset(allowed)
        if not self.allowed_operations:
            raise GrantError("grant must allow at least one operation")
        self.max_job_age_seconds: int = int(data.get("max_job_age_seconds", 3600))
        self.max_report_bytes: int = int(data.get("max_report_bytes", 16_384))
        self.worker_deadline_seconds: int = int(
            data.get("worker_deadline_seconds", 600)
        )
        #: Exact pinned arguments per operation. When present, the request's
        #: args must equal the pinned values exactly (no free-form input).
        pinned = data.get("pinned_args", {})
        if not isinstance(pinned, Mapping):
            raise GrantError("pinned_args must be an object")
        bad = set(pinned) - set(OPERATIONS)
        if bad:
            raise GrantError(f"pinned_args names unknown operations: {sorted(bad)}")
        self.pinned_args: dict[str, dict[str, Any]] = {
            str(op): dict(args) for op, args in pinned.items()
        }
        # The live bridge operation must be argued exactly; an unpinned
        # bridge_probe grant would accept free-form challenge/commit.
        if "bridge_probe" in self.allowed_operations:
            if "bridge_probe" not in self.pinned_args:
                raise GrantError("bridge_probe requires pinned_args")
        for op, pinned_args in self.pinned_args.items():
            if op not in self.allowed_operations:
                continue
            try:
                validate_operation_args(op, pinned_args)
            except JobSpecError as exc:
                raise GrantError(
                    f"pinned args for {op!r} are invalid: {exc}"
                ) from exc
        #: Optional path allowlist for review_readonly jobs. When present,
        #: every requested path must fall under one of these prefixes
        #: (relative to the candidate workspace).
        self.allowed_review_paths: tuple[str, ...] = tuple(
            data.get("allowed_review_paths", ())
        )
        if not self.authorized_submitters:
            raise GrantError("grant must name at least one authorized submitter")

    @classmethod
    def load(cls, path: str | Path, *, require_immutable: bool = True) -> "Grant":
        """Load the grant, refusing a writable or symlinked installation.

        Immutability is a defence against accidental or post-install
        alteration of the only authority: the file must be a regular
        file with no write bits set for owner/group/other.
        """
        p = Path(path)
        raw: bytes
        if require_immutable:
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            try:
                fd = os.open(p, flags)
            except OSError as exc:
                if exc.errno == errno.ELOOP:
                    raise GrantError(
                        "grant must be a regular file, not a symlink"
                    ) from exc
                raise GrantError(f"cannot open grant: {exc}") from exc
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    raise GrantError("grant must be a regular file")
                if st.st_mode & 0o222:
                    raise GrantError(
                        "grant is writable; install it read-only (chmod 0444)"
                    )
                with os.fdopen(fd, "rb") as fh:
                    fd = -1  # ownership transferred
                    raw = fh.read()
            finally:
                if fd >= 0:
                    os.close(fd)
        else:
            raw = p.read_bytes()
        digest = hashlib.sha256(raw).hexdigest()
        return cls(json.loads(raw), source_sha256=digest)

    # -- time ---------------------------------------------------------------
    def is_live(self, *, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        return now < self.expires_at

    def remaining_seconds(self, *, now: float | None = None) -> float:
        now = time.time() if now is None else now
        return max(0.0, self.expires_at - now)

    # -- authorization ------------------------------------------------------
    def check(self, spec: Mapping[str, Any], *, now: float | None = None) -> None:
        """Validate one job spec against this grant.

        Raises GrantError (grant expired, unauthorized submitter, operation
        out of scope, pinned args mismatch, stale job, job expiry beyond
        the grant) or JobSpecError (malformed).
        """
        now = time.time() if now is None else now
        if now >= self.expires_at:
            raise GrantError("grant has expired")
        if spec.get("submitted_by") not in self.authorized_submitters:
            # Metadata only. Repository ACL is the real trust boundary.
            raise GrantError(
                f"submitter {spec.get('submitted_by')!r} is not authorized"
            )
        if spec.get("operation") not in self.allowed_operations:
            raise GrantError(
                f"operation {spec.get('operation')!r} is out of grant scope"
            )
        pinned = self.pinned_args.get(str(spec.get("operation")))
        if pinned is not None and dict(spec.get("args", {})) != pinned:
            raise GrantError("request args do not match the pinned grant args")
        age = now - float(spec.get("created_at", 0))
        if age > self.max_job_age_seconds:
            raise GrantError(f"job is stale ({age:.0f}s old)")
        if now >= float(spec.get("expires_at", 0)):
            raise GrantError("job has expired")
        if float(spec.get("expires_at", 0)) > self.expires_at:
            raise GrantError("job expiry exceeds the grant expiry")
        if spec.get("operation") == "review_readonly" and (
            self.allowed_review_paths
        ):
            requested = spec.get("args", {}).get("paths", [])
            if not isinstance(requested, list):
                raise GrantError("review paths must be a list")
            for path in requested:
                if not isinstance(path, str):
                    raise GrantError("review path must be a string")
                norm = os.path.normpath(path)
                if norm.startswith("..") or os.path.isabs(norm):
                    raise GrantError(
                        f"review path escapes the workspace: {path[:80]!r}"
                    )
                if not any(
                    norm == prefix or norm.startswith(prefix.rstrip("/") + "/")
                    for prefix in self.allowed_review_paths
                ):
                    raise GrantError(
                        f"review path is outside the grant allowlist: "
                        f"{path[:80]!r}"
                    )

    def report_expiry(self, spec: Mapping[str, Any]) -> float:
        """Absolute UTC expiry bound to a published report."""
        return min(self.expires_at, float(spec.get("expires_at", 0)))
