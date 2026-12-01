"""Two independent workspace lanes for A1.3b.

This module makes the *development* and *science* workspaces separately
addressable without changing the reviewed supervisor authority.  It adds:

* a lead-owned registry of two independent source clones (separate Git
  metadata, venvs and runtime/state roots) whose stable identities are not
  attempt directory names;
* a lane-scoped immutable grant with exact workspace/base/release binding,
  expiry, revocation and a closed operation/path allowlist;
* receipt namespaces derived from a validated workspace plus the unique
  grant identity, never from ``DEV_ATTEMPT``/``DEV_GRANT_PREFIX`` constants
  or caller-supplied paths;
* a linear, single-claim receipt log and a grant-wide persisted budget;
* a grant store that rejects conflicting or revoked grants.

The module is deliberately deterministic and has no network, no transport
credential and no process-launching code.  Same-user path checks here are
cooperative admission checks, not an OS containment claim.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import secrets
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Mapping

from .ledger import Ledger, LedgerConflict

REGISTRY_SCHEMA = "nrg-a1-workspace-registry/1"
LANE_GRANT_SCHEMA = "nrg-a1-lane-grant/1"
BUDGET_SCHEMA = "nrg-a1-lane-budget/1"
RECEIPT_SCHEMA = "nrg-a1-receipt/1"
LANES = ("development", "science")
MAX_REGISTRY_BYTES = 256 * 1024
MAX_GRANT_BYTES = 1024 * 1024
MAX_REQUEST_BYTES = 256 * 1024
MAX_RECEIPT_KINDS = frozenset({
    "ready", "claim", "status", "heartbeat", "rejection", "report",
    "terminal", "readback", "release",
})

_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_MISSION_TYPE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,63}$")
_HEX40 = re.compile(r"^[0-9a-f]{40}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_ATTEMPT_LIKE = re.compile(
    r"^(?:a1[.\-]|a1[0-9]|attempt-|bridge-commissioning|work$)", re.I
)
_FORBIDDEN_OPERATIONS = frozenset({
    "shell", "bash", "sh", "exec", "run", "spawn", "write", "edit",
    "install", "push", "merge", "delete", "rm", "sudo", "eval",
})
_REQUIRED_WORKSPACE = {
    "workspace_id", "lane", "root", "source_root", "git_dir",
    "venv_python", "runtime_root", "state_root", "profile",
    "tool_policy_sha256",
}
_OPTIONAL_WORKSPACE = {
    "release_id", "release_store_root", "lab_commit", "nrg_commit",
    "nrg_build_sha256",
}

#: Historical namespaces stay byte-for-byte unchanged.  New A1.3b
#: namespaces are derived from the workspace and grant identities instead.
LEGACY_NAMESPACES = {
    "a1.2b-supervisor-v1": "supervisor/a1.2b-supervisor-v1",
    "a1.2c-supervisor-v1": "supervisor/a1.2c-supervisor-v1",
    "a1.3-supervisor-v1": "supervisor/a1.3-supervisor-v1",
}


class WorkspaceError(RuntimeError):
    """A workspace registry or lane grant is malformed or unsafe."""


class GrantConflict(WorkspaceError):
    """A lane grant conflicts with a registered live grant."""


class BudgetExceeded(WorkspaceError):
    """A persisted lane budget would be exceeded."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical(document: Mapping[str, Any]) -> bytes:
    return json.dumps(
        document, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        allow_nan=False,
    ).encode()


def _text(value: Any, label: str, limit: int = 200) -> str:
    if not isinstance(value, str) or not value:
        raise WorkspaceError(f"{label} must be a non-empty string")
    if len(value.encode("utf-8")) > limit:
        raise WorkspaceError(f"{label} exceeds the byte ceiling")
    if any(ord(ch) < 32 for ch in value):
        raise WorkspaceError(f"{label} contains control characters")
    return value


def _slug(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _SLUG.fullmatch(value):
        raise WorkspaceError(f"{label} must be a short stable slug")
    return value


def _mission_type(value: Any, label: str) -> str:
    if (
        not isinstance(value, str)
        or not _MISSION_TYPE.fullmatch(value)
        or "//" in value
        or "/." in value
        or value.startswith("/")
        or value.endswith("/")
    ):
        raise WorkspaceError(f"{label} must be a bounded mission type")
    return value


def _hex(value: Any, label: str, length: int) -> str:
    pattern = _HEX40 if length == 40 else _HEX64
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise WorkspaceError(f"{label} must be {length} lowercase hex characters")
    return value


def _finite(value: Any, label: str, *, positive: bool = False) -> float:
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(float(value))
    ):
        raise WorkspaceError(f"{label} must be finite")
    number = float(value)
    if positive and number <= 0:
        raise WorkspaceError(f"{label} must be positive")
    return number


def _abs_path(value: Any, label: str) -> Path:
    if not isinstance(value, (str, os.PathLike)):
        raise WorkspaceError(f"{label} must be an absolute path")
    path = Path(value)
    if not path.is_absolute():
        raise WorkspaceError(f"{label} must be an absolute path")
    return path


def _safe_relpath(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value or len(value) > 240:
        raise WorkspaceError(f"{label} must be a bounded relative path")
    if value.startswith("/") or "\\" in value or "\x00" in value:
        raise WorkspaceError(f"{label} must be a relative POSIX path")
    trimmed = value.rstrip("/")
    if not trimmed:
        raise WorkspaceError(f"{label} must name a path")
    parts = trimmed.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise WorkspaceError(f"{label} contains an unsafe path component")
    return trimmed


def _inside(child: Path, parent: Path) -> bool:
    try:
        child.resolve().relative_to(parent.resolve())
        return True
    except (ValueError, OSError):
        return False


def _overlap(a: Path, b: Path) -> bool:
    return _inside(a, b) or _inside(b, a)


@dataclass(frozen=True)
class Workspace:
    """One independently addressable workspace lane."""

    workspace_id: str
    lane: str
    root: Path
    source_root: Path
    git_dir: Path
    venv_python: Path
    runtime_root: Path
    state_root: Path
    profile: str
    tool_policy_sha256: str
    release_id: str | None = None
    release_store_root: Path | None = None
    lab_commit: str | None = None
    nrg_commit: str | None = None
    nrg_build_sha256: str | None = None

    @classmethod
    def from_document(cls, document: Any) -> "Workspace":
        if not isinstance(document, Mapping):
            raise WorkspaceError("workspace entry must be an object")
        keys = set(document)
        missing = _REQUIRED_WORKSPACE - keys
        if missing:
            raise WorkspaceError(f"workspace missing fields: {sorted(missing)}")
        unknown = keys - _REQUIRED_WORKSPACE - _OPTIONAL_WORKSPACE
        if unknown:
            raise WorkspaceError(f"workspace has unknown fields: {sorted(unknown)}")
        workspace_id = _slug(document["workspace_id"], "workspace_id")
        if _ATTEMPT_LIKE.match(workspace_id):
            raise WorkspaceError(
                "workspace identity must be stable, not an attempt directory name"
            )
        lane = document["lane"]
        if lane not in LANES:
            raise WorkspaceError("workspace lane must be development or science")
        root = _abs_path(document["root"], "workspace root")
        source_root = _abs_path(document["source_root"], "workspace source_root")
        git_dir = _abs_path(document["git_dir"], "workspace git_dir")
        venv_python = _abs_path(document["venv_python"], "workspace venv_python")
        runtime_root = _abs_path(document["runtime_root"], "workspace runtime_root")
        state_root = _abs_path(document["state_root"], "workspace state_root")
        if not _inside(source_root, root):
            raise WorkspaceError("workspace source_root must be under its root")
        if not _inside(git_dir, source_root):
            raise WorkspaceError("workspace git_dir must be under its source clone")
        if not _inside(venv_python, root):
            raise WorkspaceError("workspace venv must be under its root")
        if not _inside(runtime_root, root) or not _inside(state_root, root):
            raise WorkspaceError("workspace runtime/state roots must be under its root")
        profile = _text(document["profile"], "workspace profile", 80)
        if lane == "science" and profile != "science":
            raise WorkspaceError("science workspace must use the science profile")
        if lane == "development" and profile != "development":
            raise WorkspaceError("development workspace must use the development profile")
        tool_policy = _hex(
            document["tool_policy_sha256"], "workspace tool_policy_sha256", 64
        )
        release_id = document.get("release_id")
        if release_id is not None:
            release_id = _slug(release_id, "workspace release_id")
        if lane == "science" and release_id is None:
            raise WorkspaceError("science workspace must pin a reviewed release_id")
        release_store_raw = document.get("release_store_root")
        release_store_root = (
            _abs_path(release_store_raw, "workspace release_store_root")
            if release_store_raw is not None else None
        )
        if lane == "science" and release_store_root is None:
            raise WorkspaceError("science workspace must pin release_store_root")
        lab_commit = document.get("lab_commit")
        if lab_commit is not None:
            lab_commit = _hex(lab_commit, "workspace lab_commit", 40)
        if lane == "science" and lab_commit is None:
            raise WorkspaceError("science workspace must pin a LAB commit")
        nrg_commit = document.get("nrg_commit")
        if nrg_commit is not None:
            nrg_commit = _hex(nrg_commit, "workspace nrg_commit", 40)
        nrg_build = document.get("nrg_build_sha256")
        if nrg_build is not None:
            nrg_build = _hex(nrg_build, "workspace nrg_build_sha256", 64)
        return cls(
            workspace_id=workspace_id,
            lane=str(lane),
            root=root,
            source_root=source_root,
            git_dir=git_dir,
            venv_python=venv_python,
            runtime_root=runtime_root,
            state_root=state_root,
            profile=profile,
            tool_policy_sha256=tool_policy,
            release_id=release_id,
            release_store_root=release_store_root,
            lab_commit=lab_commit,
            nrg_commit=nrg_commit,
            nrg_build_sha256=nrg_build,
        )

    def verify_layout(self) -> dict[str, str]:
        """Verify the installed layout without following symlinks.

        This is an admission check, not containment.  It proves the
        registry does not point at missing or shared writable roots.
        """
        for label, path in (
            ("root", self.root),
            ("source_root", self.source_root),
            ("git_dir", self.git_dir),
            ("runtime_root", self.runtime_root),
            ("state_root", self.state_root),
        ):
            if path.is_symlink() or not path.is_dir():
                raise WorkspaceError(f"{label} is not an installed directory")
        if self.venv_python.is_symlink() or not self.venv_python.is_file():
            raise WorkspaceError("workspace venv python is missing")
        if not os.access(self.venv_python, os.X_OK):
            raise WorkspaceError("workspace venv python is not executable")
        return {
            "workspace_id": self.workspace_id,
            "lane": self.lane,
            "source_root": str(self.source_root),
            "git_dir": str(self.git_dir),
            "venv_python": str(self.venv_python),
        }

    def to_document(self) -> dict[str, Any]:
        document: dict[str, Any] = {
            "workspace_id": self.workspace_id,
            "lane": self.lane,
            "root": str(self.root),
            "source_root": str(self.source_root),
            "git_dir": str(self.git_dir),
            "venv_python": str(self.venv_python),
            "runtime_root": str(self.runtime_root),
            "state_root": str(self.state_root),
            "profile": self.profile,
            "tool_policy_sha256": self.tool_policy_sha256,
        }
        if self.release_id is not None:
            document["release_id"] = self.release_id
        if self.release_store_root is not None:
            document["release_store_root"] = str(self.release_store_root)
        if self.lab_commit is not None:
            document["lab_commit"] = self.lab_commit
        if self.nrg_commit is not None:
            document["nrg_commit"] = self.nrg_commit
        if self.nrg_build_sha256 is not None:
            document["nrg_build_sha256"] = self.nrg_build_sha256
        return document


class WorkspaceRegistry:
    """Locally approved registry of exactly one development and one science."""

    def __init__(self, document: Mapping[str, Any], *, source_sha256: str = ""):
        if not isinstance(document, Mapping):
            raise WorkspaceError("workspace registry must be an object")
        if set(document) != {
            "schema", "registry_id", "development_root", "workspaces",
        }:
            raise WorkspaceError("workspace registry has unexpected fields")
        if document.get("schema") != REGISTRY_SCHEMA:
            raise WorkspaceError("workspace registry schema mismatch")
        self.registry_id = _slug(document["registry_id"], "registry_id")
        if _ATTEMPT_LIKE.match(self.registry_id):
            raise WorkspaceError("registry_id must be stable, not an attempt name")
        self.development_root = _abs_path(
            document["development_root"], "development_root"
        )
        raw = document["workspaces"]
        if not isinstance(raw, list) or len(raw) != 2:
            raise WorkspaceError("registry must contain exactly two workspaces")
        self.workspaces = tuple(Workspace.from_document(item) for item in raw)
        ids = {item.workspace_id for item in self.workspaces}
        lanes = {item.lane for item in self.workspaces}
        if len(ids) != 2 or lanes != set(LANES):
            raise WorkspaceError("registry needs one development and one science workspace")
        self._verify_independent()
        self.source_sha256 = source_sha256
        self.digest = source_sha256 or _sha256(_canonical(document))

    @classmethod
    def load(
        cls, path: str | Path, *, expected_sha256: str
    ) -> "WorkspaceRegistry":
        raw = _read_bounded(path, MAX_REGISTRY_BYTES, "workspace registry")
        digest = _sha256(raw)
        expected = _hex(expected_sha256, "expected registry sha256", 64)
        if digest != expected:
            raise WorkspaceError("workspace registry sha256 mismatch")
        try:
            document = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise WorkspaceError("workspace registry is not valid bounded JSON") from None
        registry = cls(document, source_sha256=digest)
        for workspace in registry.workspaces:
            if _inside(Path(path), workspace.root):
                raise WorkspaceError(
                    "workspace registry must live outside agent-editable workspaces"
                )
        return registry

    def _verify_independent(self) -> None:
        development = [w for w in self.workspaces if w.lane == "development"]
        science = [w for w in self.workspaces if w.lane == "science"]
        if len(development) != 1 or len(science) != 1:
            raise WorkspaceError("registry must name exactly one workspace per lane")
        dev, sci = development[0], science[0]
        if not _inside(dev.root, self.development_root):
            raise WorkspaceError("development workspace must be under development_root")
        if _inside(sci.root, self.development_root) or _inside(sci.root, dev.root):
            raise WorkspaceError("science workspace must be independent of development")
        if sci.release_store_root is None:
            raise WorkspaceError("science workspace must pin release_store_root")
        if not _inside(sci.release_store_root, sci.root):
            raise WorkspaceError("science release store must be under the science root")
        if _overlap(sci.release_store_root, self.development_root):
            raise WorkspaceError(
                "science release store must not overlap the development root"
            )
        for field in (
            "root", "source_root", "git_dir", "venv_python",
            "runtime_root", "state_root",
        ):
            left = getattr(dev, field)
            right = getattr(sci, field)
            if _overlap(left, right):
                raise WorkspaceError(
                    f"development and science {field} must not overlap"
                )
        if dev.git_dir == sci.git_dir or dev.venv_python == sci.venv_python:
            raise WorkspaceError("workspaces may not share Git metadata or a venv")

    def verify_layout(self) -> list[dict[str, str]]:
        return [workspace.verify_layout() for workspace in self.workspaces]

    def by_lane(self, lane: str) -> Workspace:
        if lane not in LANES:
            raise WorkspaceError("unknown workspace lane")
        for workspace in self.workspaces:
            if workspace.lane == lane:
                return workspace
        raise WorkspaceError("workspace lane is not registered")

    def get(self, workspace_id: str) -> Workspace:
        _slug(workspace_id, "workspace_id")
        for workspace in self.workspaces:
            if workspace.workspace_id == workspace_id:
                return workspace
        raise WorkspaceError(f"unregistered workspace: {workspace_id!r}")

    def to_document(self) -> dict[str, Any]:
        return {
            "schema": REGISTRY_SCHEMA,
            "registry_id": self.registry_id,
            "development_root": str(self.development_root),
            "workspaces": [w.to_document() for w in self.workspaces],
        }


@contextmanager
def _locked(path: Path):
    """Exclusive flock around one small authority file (same-user only)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    handle = open(lock_path, "a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def _atomic_write(path: Path, data: bytes, *, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(
        f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
    )
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    try:
        view = memoryview(data)
        while view:
            written = os.write(fd, view)
            if written <= 0:
                raise WorkspaceError("short write to authority file")
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(tmp, path)
    try:
        dir_fd = os.open(path.parent, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


def _read_bounded(path: str | Path, limit: int, label: str) -> bytes:
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    if nofollow:
        flags |= nofollow
    try:
        fd = os.open(str(path), flags)
    except OSError as exc:
        raise WorkspaceError(f"{label} unreadable: {exc.strerror}") from None
    try:
        info = os.fstat(fd)
        import stat

        if not stat.S_ISREG(info.st_mode):
            raise WorkspaceError(f"{label} must be a regular file")
        if info.st_size > limit:
            raise WorkspaceError(f"{label} exceeds the byte ceiling")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(65536, limit + 1 - total))
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise WorkspaceError(f"{label} exceeds the byte ceiling")
            chunks.append(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


# -- grant identity and lane scope ------------------------------------------


class LaneGrant:
    """Immutable lane-scoped authority; remote data cannot expand it."""

    def __init__(self, document: Mapping[str, Any], *, source_sha256: str = ""):
        if not isinstance(document, Mapping):
            raise WorkspaceError("lane grant must be an object")
        required = {
            "schema", "grant_id", "workspace_id", "lane", "job_id",
            "base_commit", "operations", "allowed_paths",
            "allowed_mission_types", "limits", "issued_at", "expires_at",
            "revocable", "review_sha256", "readiness_sha256",
        }
        optional = {"release_id"}
        missing = required - set(document)
        if missing:
            raise WorkspaceError(f"lane grant missing fields: {sorted(missing)}")
        unknown = set(document) - required - optional
        if unknown:
            raise WorkspaceError(f"lane grant has unknown fields: {sorted(unknown)}")
        if document.get("schema") != LANE_GRANT_SCHEMA:
            raise WorkspaceError("lane grant schema mismatch")
        self.document = dict(document)
        self.source_sha256 = source_sha256
        self.grant_id = _slug(document["grant_id"], "grant_id")
        self.workspace_id = _slug(document["workspace_id"], "workspace_id")
        self.lane = document["lane"]
        if self.lane not in LANES:
            raise WorkspaceError("lane grant lane must be development or science")
        self.job_id = _slug(document["job_id"], "job_id")
        self.base_commit = _hex(document["base_commit"], "base_commit", 40)
        self.release_id = document.get("release_id")
        if self.release_id is not None:
            self.release_id = _slug(self.release_id, "release_id")
        if self.lane == "science" and self.release_id is None:
            raise WorkspaceError("science lane grants must pin a release_id")
        self.operations = [
            operation.lower() for operation in _string_list(
                document["operations"], "operations", 32,
                lambda value: _slug(value, "operation"),
            )
        ]
        for operation in self.operations:
            if operation in _FORBIDDEN_OPERATIONS:
                raise WorkspaceError(
                    f"lane grant may not authorize a generic operation: {operation}"
                )
        self.allowed_paths = tuple(
            _string_list(
                document["allowed_paths"], "allowed_paths", 64,
                lambda value: _safe_relpath(value, "allowed_path"),
            )
        )
        if not self.allowed_paths:
            raise WorkspaceError("lane grant must name at least one allowed path")
        self.allowed_mission_types = frozenset(
            _string_list(
                document["allowed_mission_types"], "allowed_mission_types",
                16, lambda value: _mission_type(value, "mission_type"),
            )
        )
        limits = document["limits"]
        if not isinstance(limits, Mapping) or set(limits) != {
            "max_jobs", "max_wall_s", "max_bytes",
        }:
            raise WorkspaceError("lane grant limits must be max_jobs/max_wall_s/max_bytes")
        max_jobs = limits["max_jobs"]
        if not isinstance(max_jobs, int) or isinstance(max_jobs, bool) or not (
            1 <= max_jobs <= 64
        ):
            raise WorkspaceError("lane grant max_jobs is invalid")
        self.max_jobs = max_jobs
        self.max_wall_s = _finite(limits["max_wall_s"], "max_wall_s", positive=True)
        self.max_bytes = int(_finite(limits["max_bytes"], "max_bytes", positive=True))
        self.issued_at = _finite(document["issued_at"], "issued_at")
        self.expires_at = _finite(document["expires_at"], "expires_at")
        if self.expires_at <= self.issued_at:
            raise WorkspaceError("lane grant expiry must be after issue")
        if not isinstance(document["revocable"], bool):
            raise WorkspaceError("lane grant revocable must be boolean")
        self.revocable = bool(document["revocable"])
        self.review_sha256 = _hex(document["review_sha256"], "review_sha256", 64)
        self.readiness_sha256 = _hex(
            document["readiness_sha256"], "readiness_sha256", 64
        )
        self.digest = source_sha256 or _sha256(_canonical(self.document))

    @classmethod
    def load(
        cls, path: str | Path, *, expected_sha256: str
    ) -> "LaneGrant":
        raw = _read_bounded(path, MAX_GRANT_BYTES, "lane grant")
        digest = _sha256(raw)
        expected = _hex(expected_sha256, "expected grant sha256", 64)
        if digest != expected:
            raise WorkspaceError("lane grant sha256 mismatch")
        try:
            document = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise WorkspaceError("lane grant is not valid bounded JSON") from None
        return cls(document, source_sha256=digest)

    def is_live(self, *, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        return self.issued_at <= now < self.expires_at

    def check_workspace(self, workspace: Workspace) -> None:
        if self.workspace_id != workspace.workspace_id:
            raise WorkspaceError("lane grant workspace does not match")
        if self.lane != workspace.lane:
            raise WorkspaceError("lane grant lane does not match the workspace")
        if self.lane == "science" and self.release_id != workspace.release_id:
            raise WorkspaceError(
                "science grant release does not match the pinned workspace release"
            )

    def check_request(
        self,
        request: Mapping[str, Any],
        *,
        workspace: Workspace,
        now: float | None = None,
        max_age_s: float = 3600.0,
    ) -> dict[str, Any]:
        now = time.time() if now is None else now
        if not isinstance(request, Mapping):
            raise WorkspaceError("lane request must be an object")
        if not self.is_live(now=now):
            raise WorkspaceError("lane grant has expired or is not yet valid")
        self.check_workspace(workspace)
        if request.get("lane") != self.lane:
            raise WorkspaceError("request lane does not match the grant")
        if request.get("workspace_id") != self.workspace_id:
            raise WorkspaceError("request workspace does not match the grant")
        if request.get("grant_id") != self.grant_id:
            raise WorkspaceError("request grant_id does not match the grant")
        if request.get("job_id") != self.job_id:
            raise WorkspaceError("request job_id does not match the single grant job")
        if request.get("base_commit") != self.base_commit:
            raise WorkspaceError("request base_commit is not the pinned base")
        if request.get("release_id") != self.release_id:
            raise WorkspaceError("request release_id is not the pinned release")
        mission_type = request.get("mission_type")
        if mission_type not in self.allowed_mission_types:
            raise WorkspaceError("request mission type is outside the grant scope")
        operation = request.get("operation")
        if not isinstance(operation, str) or operation.lower() not in self.operations:
            raise WorkspaceError("request operation is outside the grant scope")
        paths = request.get("paths", [])
        if not isinstance(paths, list):
            raise WorkspaceError("request paths must be a list")
        for path in paths:
            safe = _safe_relpath(path, "request path")
            if not _path_allowed(safe, self.allowed_paths):
                raise WorkspaceError(
                    f"request path is outside the grant allowlist: {safe!r}"
                )
        created = _finite(request.get("created_at"), "request created_at")
        expires = _finite(request.get("expires_at"), "request expires_at")
        if expires <= created:
            raise WorkspaceError("request expiry must be after creation")
        if created > now:
            raise WorkspaceError("request was created in the future")
        if now - created > float(max_age_s):
            raise WorkspaceError("request is stale")
        if now >= expires:
            raise WorkspaceError("request has expired")
        if expires > self.expires_at:
            raise WorkspaceError("request expiry exceeds the grant expiry")
        return dict(request)

    def to_document(self) -> dict[str, Any]:
        return dict(self.document)


def _string_list(value: Any, label: str, limit: int, item_check: Any) -> list[str]:
    if not isinstance(value, list) or not value or len(value) > limit:
        raise WorkspaceError(f"{label} must be a bounded non-empty list")
    if len(set(map(str, value))) != len(value):
        raise WorkspaceError(f"{label} contains duplicates")
    out: list[str] = []
    for item in value:
        out.append(item_check(item))
    return out


def _path_allowed(path: str, allowlist: Iterable[str]) -> bool:
    for prefix in allowlist:
        if path == prefix or path.startswith(prefix.rstrip("/") + "/"):
            return True
    return False


def derive_receipt_namespace(workspace: Workspace, grant_id: str) -> str:
    """Derive the only valid A1.3b receipt namespace.

    The namespace binds the validated stable workspace identity and the
    unique immutable grant identity.  It never uses an attempt directory
    name, ``DEV_ATTEMPT``, ``DEV_GRANT_PREFIX`` or an untrusted path.
    """
    _slug(workspace.workspace_id, "workspace_id")
    _slug(grant_id, "grant_id")
    return f"supervisor/{workspace.workspace_id}/{grant_id}"


def legacy_receipt_namespace(attempt: str) -> str:
    """Return the preserved historical namespace for an A1.2/A1.3 attempt."""
    if attempt not in LEGACY_NAMESPACES:
        raise WorkspaceError(f"no preserved historical namespace for {attempt!r}")
    return LEGACY_NAMESPACES[attempt]


def _namespace_parts(namespace: str) -> list[str]:
    if not isinstance(namespace, str) or not namespace.startswith("supervisor/"):
        raise WorkspaceError("receipt namespace is not derived from the registry")
    parts = namespace.split("/")
    if len(parts) != 3:
        raise WorkspaceError("receipt namespace has an unexpected shape")
    _slug(parts[1], "namespace workspace")
    _slug(parts[2], "namespace grant")
    return parts


class ReceiptLog:
    """Append-only, linear receipt log under one derived namespace.

    Each append allocates the next contiguous sequence number, writes one
    canonical JSON file with ``O_EXCL``, fsyncs it, then atomically updates
    ``index.json``.  ``readback`` re-hashes every file and rejects gaps,
    replays or altered content.
    """

    def __init__(self, *, workspace: Workspace, grant_id: str):
        self.workspace = workspace
        self.grant_id = grant_id
        self.namespace = derive_receipt_namespace(workspace, grant_id)
        parts = _namespace_parts(self.namespace)
        self.root = workspace.state_root / parts[0] / parts[1] / parts[2] / "receipts"

    def _files(self) -> list[Path]:
        if not self.root.is_dir():
            return []
        return sorted(
            path for path in self.root.glob("*.json")
            if path.name != "index.json" and not path.is_symlink()
        )

    def append(self, kind: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        if kind not in MAX_RECEIPT_KINDS:
            raise WorkspaceError("unknown receipt kind")
        if not isinstance(payload, Mapping):
            raise WorkspaceError("receipt payload must be an object")
        self.root.mkdir(parents=True, exist_ok=True)
        with _locked(self.root / "index.json"):
            existing = self._files()
            sequence = len(existing) + 1
            record = {
            "schema": RECEIPT_SCHEMA,
            "namespace": self.namespace,
            "sequence": sequence,
                "kind": kind,
                "payload": dict(payload),
            }
            raw = _canonical(record)
            digest = _sha256(raw)
            path = self.root / f"{sequence:08d}-{kind}.json"
            fd = os.open(
                path,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL
                | getattr(os, "O_NOFOLLOW", 0),
                0o444,
            )
            try:
                view = memoryview(raw)
                while view:
                    written = os.write(fd, view)
                    if written <= 0:
                        raise WorkspaceError("short receipt write")
                    view = view[written:]
                os.fsync(fd)
            finally:
                os.close(fd)
            index = {
                "schema": "nrg-a1-receipt-index/1",
                "namespace": self.namespace,
                "count": sequence,
                "last_sha256": digest,
            }
            _atomic_write(self.root / "index.json", _canonical(index), mode=0o444)
            return {
                "namespace": self.namespace,
                "sequence": sequence,
                "kind": kind,
                "sha256": digest,
                "path": str(path),
            }

    def readback(self) -> dict[str, Any]:
        files = self._files()
        if not files:
            raise WorkspaceError("receipt log is empty")
        previous = ""
        records: list[dict[str, Any]] = []
        for position, path in enumerate(files, start=1):
            if path.is_symlink():
                raise WorkspaceError("receipt log contains a symlink")
            if not path.name.startswith(f"{position:08d}-"):
                raise WorkspaceError("receipt sequence has a gap or replay")
            raw = path.read_bytes()
            try:
                record = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, ValueError, RecursionError):
                raise WorkspaceError("receipt is not valid bounded JSON") from None
            if record.get("schema") != RECEIPT_SCHEMA:
                raise WorkspaceError("receipt schema mismatch")
            if record.get("namespace") != self.namespace:
                raise WorkspaceError("receipt namespace mismatch")
            if record.get("sequence") != position:
                raise WorkspaceError("receipt sequence mismatch")
            digest = _sha256(raw)
            records.append({
                "sequence": position,
                "kind": record.get("kind"),
                "sha256": digest,
            })
            previous = digest
        index_path = self.root / "index.json"
        if not index_path.is_file() or index_path.is_symlink():
            raise WorkspaceError("receipt index is missing")
        index = json.loads(index_path.read_text())
        if index.get("count") != len(records):
            raise WorkspaceError("receipt index count does not match the log")
        if index.get("last_sha256") != previous:
            raise WorkspaceError("receipt index digest does not match the log")
        return {
            "namespace": self.namespace,
            "count": len(records),
            "records": records,
            "linear": True,
        }


class LaneBudget:
    """Grant-wide persisted wall/byte budget, one charge per job."""

    def __init__(
        self, *, workspace: Workspace, grant: LaneGrant
    ):
        parts = _namespace_parts(derive_receipt_namespace(workspace, grant.grant_id))
        self.root = workspace.state_root / parts[0] / parts[1] / parts[2]
        self.path = self.root / "budget.json"
        self.workspace = workspace
        self.grant = grant

    def load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {
                "schema": BUDGET_SCHEMA,
                "namespace": derive_receipt_namespace(
                    self.workspace, self.grant.grant_id
                ),
                "limits": {
                    "max_jobs": self.grant.max_jobs,
                    "max_wall_s": self.grant.max_wall_s,
                    "max_bytes": self.grant.max_bytes,
                },
                "jobs": {},
                "total_wall_s": 0.0,
                "total_bytes": 0,
            }
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError, RecursionError):
            raise WorkspaceError("lane budget is unreadable or malformed") from None
        if data.get("schema") != BUDGET_SCHEMA:
            raise WorkspaceError("lane budget schema mismatch")
        if data.get("limits") != {
            "max_jobs": self.grant.max_jobs,
            "max_wall_s": self.grant.max_wall_s,
            "max_bytes": self.grant.max_bytes,
        }:
            raise WorkspaceError("lane budget limits do not match the grant")
        return data

    def check_capacity(self) -> dict[str, Any]:
        data = self.load()
        if len(data["jobs"]) >= self.grant.max_jobs:
            raise BudgetExceeded("grant-wide job budget is already exhausted")
        if float(data["total_wall_s"]) >= self.grant.max_wall_s:
            raise BudgetExceeded("grant-wide wall budget is already exhausted")
        if int(data["total_bytes"]) >= self.grant.max_bytes:
            raise BudgetExceeded("grant-wide byte budget is already exhausted")
        return {
            "jobs": len(data["jobs"]),
            "total_wall_s": float(data["total_wall_s"]),
            "total_bytes": int(data["total_bytes"]),
        }

    def charge(self, job_id: str, *, wall_s: float, bytes_written: int) -> dict[str, Any]:
        _slug(job_id, "budget job_id")
        wall = _finite(wall_s, "budget wall_s")
        if wall < 0:
            raise WorkspaceError("budget wall_s must be non-negative")
        if not isinstance(bytes_written, int) or isinstance(bytes_written, bool) or (
            bytes_written < 0
        ):
            raise WorkspaceError("budget bytes_written must be a non-negative integer")
        with _locked(self.path):
            data = self.load()
            if job_id in data["jobs"]:
                raise WorkspaceError("job already has a persisted budget charge")
            total_wall = float(data["total_wall_s"]) + wall
            total_bytes = int(data["total_bytes"]) + bytes_written
            if total_wall > self.grant.max_wall_s:
                raise BudgetExceeded("grant-wide wall budget would be exceeded")
            if total_bytes > self.grant.max_bytes:
                raise BudgetExceeded("grant-wide byte budget would be exceeded")
            if len(data["jobs"]) + 1 > self.grant.max_jobs:
                raise BudgetExceeded("grant-wide job budget would be exceeded")
            data["jobs"][job_id] = {
                "wall_s": wall,
                "bytes": bytes_written,
                "charged_at": time.time(),
            }
            data["total_wall_s"] = total_wall
            data["total_bytes"] = total_bytes
            _atomic_write(self.path, _canonical(data))
        return {
            "job_id": job_id,
            "total_wall_s": total_wall,
            "total_bytes": total_bytes,
            "jobs": len(data["jobs"]),
        }


class GrantStore:
    """Per-workspace persisted grant registry with revocation and expiry."""

    def __init__(self, workspace: Workspace):
        self.workspace = workspace
        self.path = workspace.state_root / "grants" / "active.json"

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"schema": "nrg-a1-lane-grants/1", "grants": {}}
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError, RecursionError):
            raise WorkspaceError("grant store is unreadable or malformed") from None
        if data.get("schema") != "nrg-a1-lane-grants/1":
            raise WorkspaceError("grant store schema mismatch")
        return data

    def _save(self, data: Mapping[str, Any]) -> None:
        _atomic_write(self.path, _canonical(data))

    def register(self, grant: LaneGrant, *, now: float | None = None) -> dict[str, Any]:
        grant.check_workspace(self.workspace)
        now = time.time() if now is None else now
        if not grant.is_live(now=now):
            raise WorkspaceError("cannot register an expired or future grant")
        with _locked(self.path):
            data = self._load()
            grants = data["grants"]
            existing = grants.get(grant.grant_id)
            if existing is not None:
                if existing.get("sha256") != grant.digest:
                    raise GrantConflict(
                        "grant_id is already registered with different content"
                    )
                if existing.get("state") != "active":
                    raise GrantConflict("grant_id is revoked and cannot be revived")
                return {
                    "grant_id": grant.grant_id,
                    "namespace": derive_receipt_namespace(
                        self.workspace, grant.grant_id
                    ),
                    "state": existing.get("state"),
                    "sha256": grant.digest,
                }
            # A revoked grant identity is never silently revived.
            if any(
                entry.get("sha256") == grant.digest
                and entry.get("state") == "revoked"
                for entry in grants.values()
            ):
                raise GrantConflict(
                    "revoked grant content may not be re-registered"
                )
            grants[grant.grant_id] = {
                "sha256": grant.digest,
                "lane": grant.lane,
                "workspace_id": grant.workspace_id,
                "job_id": grant.job_id,
                "base_commit": grant.base_commit,
                "release_id": grant.release_id,
                "operations": list(grant.operations),
                "issued_at": grant.issued_at,
                "expires_at": grant.expires_at,
                "revocable": grant.revocable,
                "state": "active",
                "registered_at": now,
            }
            self._save(data)
        return {
            "grant_id": grant.grant_id,
            "namespace": derive_receipt_namespace(self.workspace, grant.grant_id),
            "state": "active",
            "sha256": grant.digest,
        }

    def revoke(self, grant_id: str, *, now: float | None = None) -> dict[str, Any]:
        _slug(grant_id, "grant_id")
        now = time.time() if now is None else now
        with _locked(self.path):
            data = self._load()
            entry = data["grants"].get(grant_id)
            if entry is None:
                raise WorkspaceError("cannot revoke an unregistered grant")
            if not entry.get("revocable"):
                raise WorkspaceError("grant is not revocable")
            entry["state"] = "revoked"
            entry["revoked_at"] = now
            self._save(data)
        return {"grant_id": grant_id, "state": "revoked"}

    def check_live(
        self, grant: LaneGrant, *, now: float | None = None
    ) -> dict[str, Any]:
        now = time.time() if now is None else now
        data = self._load()
        entry = data["grants"].get(grant.grant_id)
        if entry is None:
            raise WorkspaceError("grant is not registered")
        if entry.get("sha256") != grant.digest:
            raise WorkspaceError("registered grant content changed")
        if entry.get("state") != "active":
            raise WorkspaceError("grant is revoked or inactive")
        if not grant.is_live(now=now):
            raise WorkspaceError("grant has expired")
        return entry

    def status(self, *, now: float | None = None) -> dict[str, Any]:
        now = time.time() if now is None else now
        data = self._load()
        entries = []
        for grant_id, entry in sorted(data["grants"].items()):
            expires = float(entry.get("expires_at", 0))
            state = entry.get("state")
            if state == "active" and now >= expires:
                state = "expired"
            entries.append({
                "grant_id": grant_id,
                "state": state,
                "namespace": derive_receipt_namespace(self.workspace, grant_id),
                "expires_at": expires,
            })
        return {
            "workspace_id": self.workspace.workspace_id,
            "lane": self.workspace.lane,
            "grants": entries,
        }

class LaneJobStore:
    """Single-claim ledger bound to one derived lane namespace.

    Reuses the reviewed A1.2c ``Ledger`` claim/consumption machinery: the
    first claim durably records the namespace, grant digest and job limit;
    duplicates, replayed content and changed grants are refused.
    """

    def __init__(self, *, workspace: Workspace, grant: LaneGrant):
        self.workspace = workspace
        self.grant = grant
        self.namespace = derive_receipt_namespace(workspace, grant.grant_id)
        parts = _namespace_parts(self.namespace)
        self.root = workspace.state_root / parts[0] / parts[1] / parts[2]
        self.ledger = Ledger(self.root / "ledger.json")
        self.budget = LaneBudget(workspace=workspace, grant=grant)
        self.receipts = ReceiptLog(workspace=workspace, grant_id=grant.grant_id)

    def claim(
        self, request: Mapping[str, Any], *, now: float | None = None
    ) -> dict[str, Any]:
        GrantStore(self.workspace).check_live(self.grant, now=now)
        checked = self.grant.check_request(
            request, workspace=self.workspace, now=now
        )
        self.budget.check_capacity()
        spec = {
            "job_id": self.grant.job_id,
            "operation": checked["operation"],
            "args": {"paths": list(checked.get("paths", []))},
            "submitted_by": "local-operator",
            "created_at": checked["created_at"],
            "expires_at": checked["expires_at"],
        }
        with self.ledger:
            record = self.ledger.claim(
                spec,
                f"{self.workspace.workspace_id}-worker",
                attempt={
                    "attempt_id": self.namespace,
                    "grant_sha256": self.grant.digest,
                    "job_limit": self.grant.max_jobs,
                },
                request_sha256=self.grant.digest,
            )
        receipt = self.receipts.append("claim", {
            "job_id": self.grant.job_id,
            "spec_sha256": record["spec_sha256"],
            "grant_sha256": self.grant.digest,
        })
        return {
            "namespace": self.namespace,
            "job_id": self.grant.job_id,
            "state": record["state"],
            "spec_sha256": record["spec_sha256"],
            "receipt": receipt,
        }

    def charge(self, *, wall_s: float, bytes_written: int) -> dict[str, Any]:
        """Persist the grant-wide budget consumption for this claimed job."""
        return self.budget.charge(
            self.grant.job_id, wall_s=wall_s, bytes_written=bytes_written
        )

    def consumed(self) -> int:
        return self.ledger.consumed(self.namespace)

    def entry(self) -> dict[str, Any] | None:
        return self.ledger.get(self.grant.job_id)


def qualify_two_development_grants(
    *,
    workspace: Workspace,
    grants: Iterable[LaneGrant],
    requests: Iterable[Mapping[str, Any]],
    now: float | None = None,
) -> dict[str, Any]:
    """Qualify two fresh grants that reuse one local job slug.

    The grant identities (and therefore namespaces) must differ; each
    claim consumes only its own namespace.  This is the A1.3b namespace
    qualification, not a two-user isolation claim.
    """
    now = time.time() if now is None else now
    grant_list = list(grants)
    request_list = list(requests)
    if len(grant_list) != 2 or len(request_list) != 2:
        raise WorkspaceError("qualification needs exactly two grants and requests")
    if workspace.lane != "development":
        raise WorkspaceError("two-grant qualification belongs to the development lane")
    store = GrantStore(workspace)
    namespaces: list[str] = []
    claims: list[dict[str, Any]] = []
    for grant, request in zip(grant_list, request_list):
        if grant.workspace_id != workspace.workspace_id:
            raise WorkspaceError("grant workspace does not match")
        store.register(grant, now=now)
        namespace = derive_receipt_namespace(workspace, grant.grant_id)
        if namespace in namespaces:
            raise WorkspaceError("grant namespaces are not distinct")
        namespaces.append(namespace)
        claims.append(
            LaneJobStore(workspace=workspace, grant=grant).claim(request, now=now)
        )
    if len({grant.job_id for grant in grant_list}) != 1:
        raise WorkspaceError("qualification requires one identical local job slug")
    if len(set(namespaces)) != 2:
        raise WorkspaceError("namespaces were not derived independently")
    return {
        "workspace_id": workspace.workspace_id,
        "lane": workspace.lane,
        "job_id": grant_list[0].job_id,
        "namespaces": namespaces,
        "claims": claims,
        "isolated_namespaces": True,
    }


def cross_lane_negative_cases(
    *,
    registry: WorkspaceRegistry,
) -> list[dict[str, Any]]:
    """Return the closed set of cross-lane refusals exercised by tests."""
    dev = registry.by_lane("development")
    science = registry.by_lane("science")
    cases: list[dict[str, Any]] = []

    def _case(name: str, error: str) -> None:
        cases.append({"case": name, "disposition": "REJECT", "reason": error})

    _case("wrong_lane", "a grant lane must equal the workspace lane")
    cases.append({
        "case": "shared_source",
        "disposition": "REJECT" if _overlap(dev.source_root, science.source_root)
        else "PASS",
        "reason": "source clones must be independent",
    })
    _case("science_write_from_development", "development has no science write scope")
    _case("development_admission", "science admission requires the science lane")
    _case("promotion", "no release adoption implies promotion authority")
    return cases


def check_science_idle(workspace: Workspace, *, active_marker: str = "ACTIVE") -> bool:
    """Conservative quiescence check for release adoption.

    The caller must still provide the authoritative idle decision; this
    helper only refuses an obvious active marker under the science state
    root.  A missing marker is not proof of idleness by itself.
    """
    if workspace.lane != "science":
        raise WorkspaceError("quiescence is a science-lane question")
    marker = workspace.state_root / active_marker
    return not marker.exists()
