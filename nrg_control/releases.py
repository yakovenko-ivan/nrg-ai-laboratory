"""Reviewed release manifest and science release adoption for A1.3b.

Development edits a successor; it never edits its own running receiver.
A release manifest binds exact LAB and NRG revisions, build/environment
hashes, policy/tool schemas, compatible mission types, test and review
evidence, migration/rollback steps and source custody.

Science may only *adopt* an explicitly approved manifest at a quiescent
boundary.  Adoption stages a new independent clone and venv, verifies the
pinned identities and runs an injected smoke gate before atomically
selecting the new release.  A failed gate leaves the current release
unchanged and preserves the failed staging directory.  A release is not a
scientific campaign authorization.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import secrets
import subprocess
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from .workspaces import (
    Workspace,
    WorkspaceError,
    _read_bounded,
    _safe_relpath,
    check_science_idle,
)

RELEASE_SCHEMA = "nrg-a1-release-manifest/1"
APPROVAL_SCHEMA = "nrg-a1-release-approval/1"
CURRENT_SCHEMA = "nrg-a1-science-current/1"
STORE_SCHEMA = "nrg-a1-release-store/1"
MAX_MANIFEST_BYTES = 512 * 1024
MAX_APPROVAL_BYTES = 64 * 1024
MAX_TESTS = 256
MAX_STEPS = 32
MAX_ARTIFACTS = 32
ARTIFACT_ROLES = frozenset({
    "environment_lock", "policy", "tool_policy", "mechanism", "config",
    "source_custody_manifest", "source_custody_bundle",
})
REQUIRED_ARTIFACT_ROLES = frozenset({
    "environment_lock", "policy", "tool_policy", "source_custody_manifest",
})

_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_MISSION_TYPE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,63}$")
_HEX40 = re.compile(r"^[0-9a-f]{40}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


class ReleaseError(RuntimeError):
    """A release manifest, approval or adoption is invalid."""


class AdoptionRefused(ReleaseError):
    """Science refused adoption (active, wrong lane, stale/failed gate)."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical(document: Mapping[str, Any]) -> bytes:
    return json.dumps(
        document, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
        allow_nan=False,
    ).encode()


def _slug(value: Any, label: str) -> str:
    if not isinstance(value, str) or not _SLUG.fullmatch(value):
        raise ReleaseError(f"{label} must be a short stable slug")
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
        raise ReleaseError(f"{label} must be a bounded mission type")
    return value


def _hex(value: Any, label: str, length: int, *, optional: bool = False) -> str | None:
    if value is None and optional:
        return None
    pattern = _HEX40 if length == 40 else _HEX64
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ReleaseError(f"{label} must be {length} lowercase hex characters")
    return value


def _string_list(value: Any, label: str, limit: int, check: Any) -> list[str]:
    if not isinstance(value, list) or not value or len(value) > limit:
        raise ReleaseError(f"{label} must be a bounded non-empty list")
    if len(set(map(str, value))) != len(value):
        raise ReleaseError(f"{label} contains duplicates")
    return [check(item) for item in value]


def _steps(value: Any, label: str) -> list[str]:
    if not isinstance(value, list) or len(value) > MAX_STEPS:
        raise ReleaseError(f"{label} must be a bounded list")
    out: list[str] = []
    for item in value:
        if not isinstance(item, str) or not item.strip() or len(item) > 500:
            raise ReleaseError(f"{label} contains an invalid step")
        if any(ord(ch) < 32 for ch in item):
            raise ReleaseError(f"{label} contains control characters")
        out.append(item)
    return out


@dataclass(frozen=True)
class ReleaseManifest:
    """Immutable reviewed release identity (source-only; no data)."""

    release_id: str
    lab_commit: str
    nrg_commit: str | None
    nrg_build_sha256: str | None
    mechanism_sha256: str | None
    config_sha256: str | None
    environment_lock_sha256: str
    policy_schema: str
    tool_schema: str
    mission_types: tuple[str, ...]
    tests: tuple[tuple[str, str], ...]
    artifacts: tuple[tuple[str, str, str], ...]
    review_evidence_sha256: str
    review_verdict: str
    migration_from_release_id: str | None
    migration_steps: tuple[str, ...]
    rollback_to_release_id: str | None
    rollback_steps: tuple[str, ...]
    source_manifest_sha256: str
    source_bundle_sha256: str
    document: Mapping[str, Any]
    source_sha256: str

    @classmethod
    def from_document(
        cls, document: Any, *, source_sha256: str = ""
    ) -> "ReleaseManifest":
        if not isinstance(document, Mapping):
            raise ReleaseError("release manifest must be an object")
        required = {
            "schema", "release_id", "lab_commit", "nrg_commit",
            "nrg_build_sha256", "mechanism_sha256", "config_sha256",
            "environment_lock_sha256", "policy_schema", "tool_schema",
            "mission_types", "tests", "artifacts", "review", "migration",
            "rollback", "source_custody",
        }
        if set(document) != required:
            missing = required - set(document)
            unknown = set(document) - required
            raise ReleaseError(
                f"release manifest fields mismatch (missing={sorted(missing)}, "
                f"unknown={sorted(unknown)})"
            )
        if document.get("schema") != RELEASE_SCHEMA:
            raise ReleaseError("release manifest schema mismatch")
        release_id = _slug(document["release_id"], "release_id")
        lab_commit = _hex(document["lab_commit"], "lab_commit", 40)
        nrg_commit = _hex(document["nrg_commit"], "nrg_commit", 40, optional=True)
        nrg_build = _hex(
            document["nrg_build_sha256"], "nrg_build_sha256", 64, optional=True
        )
        mechanism = _hex(
            document["mechanism_sha256"], "mechanism_sha256", 64, optional=True
        )
        config = _hex(
            document["config_sha256"], "config_sha256", 64, optional=True
        )
        environment = _hex(
            document["environment_lock_sha256"], "environment_lock_sha256", 64
        )
        policy_schema = _slug(document["policy_schema"], "policy_schema")
        tool_schema = _slug(document["tool_schema"], "tool_schema")
        mission_types = tuple(
            _string_list(
                document["mission_types"], "mission_types", 32,
                lambda value: _mission_type(value, "mission type"),
            )
        )
        raw_tests = document["tests"]
        if not isinstance(raw_tests, list) or not raw_tests or len(raw_tests) > MAX_TESTS:
            raise ReleaseError("release tests must be a bounded non-empty list")
        tests: list[tuple[str, str]] = []
        seen: set[str] = set()
        for item in raw_tests:
            if not isinstance(item, Mapping) or set(item) != {"path", "sha256"}:
                raise ReleaseError("release test must be {path, sha256}")
            path = _safe_relpath(item["path"], "release test path")
            if path in seen:
                raise ReleaseError("duplicate release test path")
            seen.add(path)
            tests.append((path, _hex(item["sha256"], "release test sha256", 64)))
        raw_artifacts = document["artifacts"]
        if not isinstance(raw_artifacts, list) or not raw_artifacts or (
            len(raw_artifacts) > MAX_ARTIFACTS
        ):
            raise ReleaseError("release artifacts must be a bounded non-empty list")
        artifacts: list[tuple[str, str, str]] = []
        roles: set[str] = set()
        seen_artifacts: set[str] = set()
        for item in raw_artifacts:
            if not isinstance(item, Mapping) or set(item) != {
                "path", "sha256", "role",
            }:
                raise ReleaseError("release artifact must be {path, sha256, role}")
            path = _safe_relpath(item["path"], "release artifact path")
            if path in seen_artifacts:
                raise ReleaseError("duplicate release artifact path")
            seen_artifacts.add(path)
            role = item["role"]
            if role not in ARTIFACT_ROLES:
                raise ReleaseError("release artifact role is not reviewed")
            roles.add(role)
            artifacts.append((
                path, _hex(item["sha256"], "release artifact sha256", 64), role,
            ))
        missing_roles = REQUIRED_ARTIFACT_ROLES - roles
        if missing_roles:
            raise ReleaseError(
                f"release artifacts omit required roles: {sorted(missing_roles)}"
            )
        review = document["review"]
        if not isinstance(review, Mapping) or set(review) != {
            "evidence_sha256", "verdict", "reviewer",
        }:
            raise ReleaseError("release review must be evidence/verdict/reviewer")
        review_evidence = _hex(
            review["evidence_sha256"], "review evidence_sha256", 64
        )
        reviewer = _slug(review["reviewer"], "review reviewer")
        verdict = review["verdict"]
        if verdict not in ("PASS", "REVIEW_COMPLETE"):
            raise ReleaseError("release review verdict must be PASS or REVIEW_COMPLETE")
        migration = document["migration"]
        if not isinstance(migration, Mapping) or set(migration) != {
            "from_release_id", "steps",
        }:
            raise ReleaseError("release migration must be from_release_id/steps")
        migration_from = migration["from_release_id"]
        if migration_from is not None:
            migration_from = _slug(migration_from, "migration from_release_id")
        migration_steps = _steps(migration["steps"], "migration steps")
        rollback = document["rollback"]
        if not isinstance(rollback, Mapping) or set(rollback) != {
            "to_release_id", "steps",
        }:
            raise ReleaseError("release rollback must be to_release_id/steps")
        rollback_to = rollback["to_release_id"]
        if rollback_to is not None:
            rollback_to = _slug(rollback_to, "rollback to_release_id")
        rollback_steps = _steps(rollback["steps"], "rollback steps")
        custody = document["source_custody"]
        if not isinstance(custody, Mapping) or set(custody) != {
            "source_manifest_sha256", "source_bundle_sha256",
        }:
            raise ReleaseError(
                "release source_custody must be manifest/bundle sha256"
            )
        manifest_hash = _hex(
            custody["source_manifest_sha256"], "source_manifest_sha256", 64
        )
        bundle_hash = _hex(
            custody["source_bundle_sha256"], "source_bundle_sha256", 64
        )
        return cls(
            release_id=release_id,
            lab_commit=lab_commit,
            nrg_commit=nrg_commit,
            nrg_build_sha256=nrg_build,
            mechanism_sha256=mechanism,
            config_sha256=config,
            environment_lock_sha256=environment,
            policy_schema=policy_schema,
            tool_schema=tool_schema,
            mission_types=mission_types,
            tests=tuple(tests),
            artifacts=tuple(artifacts),
            review_evidence_sha256=review_evidence,
            review_verdict=str(verdict),
            migration_from_release_id=migration_from,
            migration_steps=tuple(migration_steps),
            rollback_to_release_id=rollback_to,
            rollback_steps=tuple(rollback_steps),
            source_manifest_sha256=manifest_hash,
            source_bundle_sha256=bundle_hash,
            document=dict(document),
            source_sha256=source_sha256 or _sha256(_canonical(document)),
        )

    @classmethod
    def load(
        cls, path: str | Path, *, expected_sha256: str
    ) -> "ReleaseManifest":
        raw = _read_bounded(path, MAX_MANIFEST_BYTES, "release manifest")
        digest = _sha256(raw)
        expected = _hex(expected_sha256, "expected manifest sha256", 64)
        if digest != expected:
            raise ReleaseError("release manifest sha256 mismatch")
        try:
            document = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise ReleaseError("release manifest is not valid bounded JSON") from None
        return cls.from_document(document, source_sha256=digest)

    @classmethod
    def from_record(cls, record: Mapping[str, Any]) -> "ReleaseManifest":
        """Recompute the manifest digest from the stored bytes, not the label."""
        if not isinstance(record, Mapping):
            raise ReleaseError("release record must be an object")
        document = record.get("manifest")
        if not isinstance(document, Mapping):
            raise ReleaseError("release record manifest is missing")
        digest = _sha256(_canonical(document))
        claimed = record.get("manifest_sha256")
        if claimed != digest:
            raise ReleaseError(
                "release record manifest digest does not match its content"
            )
        manifest = cls.from_document(document, source_sha256=digest)
        if record.get("release_id") != manifest.release_id:
            raise ReleaseError("release record identity does not match its manifest")
        return manifest

    def compatible(
        self,
        mission_type: str,
        *,
        lab_commit: str | None = None,
        nrg_commit: str | None = None,
        nrg_build_sha256: str | None = None,
        mechanism_sha256: str | None = None,
        config_sha256: str | None = None,
    ) -> bool:
        if mission_type not in self.mission_types:
            return False
        for value, expected in (
            (lab_commit, self.lab_commit),
            (nrg_commit, self.nrg_commit),
            (nrg_build_sha256, self.nrg_build_sha256),
            (mechanism_sha256, self.mechanism_sha256),
            (config_sha256, self.config_sha256),
        ):
            if value is not None and expected is not None and value != expected:
                return False
            if value is not None and expected is None:
                return False
        return True

    def to_document(self) -> dict[str, Any]:
        return dict(self.document)


@dataclass(frozen=True)
class ReleaseApproval:
    """Explicit operator approval for one exact science release manifest."""

    release_id: str
    manifest_sha256: str
    approved_by: str
    approved_at: float
    scope: str
    document: Mapping[str, Any]

    @classmethod
    def from_document(cls, document: Any) -> "ReleaseApproval":
        if not isinstance(document, Mapping):
            raise ReleaseError("release approval must be an object")
        if set(document) != {
            "schema", "release_id", "manifest_sha256", "approved_by",
            "approved_at", "scope",
        }:
            raise ReleaseError("release approval fields are invalid")
        if document.get("schema") != APPROVAL_SCHEMA:
            raise ReleaseError("release approval schema mismatch")
        release_id = _slug(document["release_id"], "approval release_id")
        manifest = _hex(document["manifest_sha256"], "approval manifest_sha256", 64)
        approved_by = _slug(document["approved_by"], "approved_by")
        approved_at = document["approved_at"]
        if (
            not isinstance(approved_at, (int, float))
            or isinstance(approved_at, bool)
            or not math.isfinite(float(approved_at))
        ):
            raise ReleaseError("approval approved_at must be finite")
        scope = document["scope"]
        if scope != "science_release_adoption":
            raise ReleaseError("approval is not scoped to science release adoption")
        return cls(
            release_id=release_id,
            manifest_sha256=manifest,
            approved_by=approved_by,
            approved_at=float(approved_at),
            scope=scope,
            document=dict(document),
        )

    @classmethod
    def load(
        cls, path: str | Path, *, expected_sha256: str
    ) -> "ReleaseApproval":
        raw = _read_bounded(path, MAX_APPROVAL_BYTES, "release approval")
        expected = _hex(expected_sha256, "expected approval sha256", 64)
        if _sha256(raw) != expected:
            raise ReleaseError("release approval sha256 mismatch")
        try:
            document = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise ReleaseError("release approval is not valid bounded JSON") from None
        return cls.from_document(document)


def _git(repo: Path, *args: str, timeout: float = 60.0) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        timeout=timeout,
        env={
            **{k: v for k, v in os.environ.items()
               if not k.upper().startswith(("GIT_", "SSH_", "GITHUB_"))},
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_NOSYSTEM": "1",
            "HOME": str(repo.parent),
        },
    )


def verify_source_identity(
    source_root: str | Path, expected_commit: str
) -> dict[str, Any]:
    """Verify a staged or installed clone is exactly the reviewed commit."""
    root = Path(source_root)
    commit = _hex(expected_commit, "expected_commit", 40)
    if root.is_symlink() or not root.is_dir():
        raise ReleaseError("release source root is missing or a symlink")
    proc = _git(root, "rev-parse", "HEAD")
    if proc.returncode != 0:
        raise ReleaseError(
            f"release source is not a Git clone: {proc.stderr[:200]!r}"
        )
    actual = proc.stdout.decode("ascii", "replace").strip()
    if actual != commit:
        raise ReleaseError(
            f"release source HEAD is {actual[:16]}… not {commit[:16]}…"
        )
    dirty = _git(root, "status", "--porcelain")
    if dirty.returncode != 0:
        raise ReleaseError("release source status could not be read")
    if dirty.stdout.strip():
        raise ReleaseError("release source clone is dirty")
    return {"source_root": str(root), "head": actual, "clean": True}


def verify_release_tests(source_root: str | Path, manifest: ReleaseManifest, *, artifact_root: str | Path | None = None) -> None:
    """Verify every pinned test and evidence artifact inside the release."""
    root = Path(source_root)
    for relpath, expected in manifest.tests:
        path = root / relpath
        if path.is_symlink() or not path.is_file():
            raise ReleaseError(f"release test is missing: {relpath}")
        if _sha256(path.read_bytes()) != expected:
            raise ReleaseError(f"release test hash mismatch: {relpath}")
    evidence = root if artifact_root is None else Path(artifact_root)
    if evidence.resolve() != evidence.absolute() or not evidence.is_dir():
        raise ReleaseError("release artifact root is unsafe")
    for relpath, expected, role in manifest.artifacts:
        path = evidence / relpath
        if path.resolve() != path.absolute() or not path.is_file():
            raise ReleaseError(f"release artifact is missing: {relpath}")
        if _sha256(path.read_bytes()) != expected:
            raise ReleaseError(f"release artifact hash mismatch ({role}): {relpath}")


def _default_clone(source_root: Path, destination: Path, commit: str) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        ["git", "clone", "--no-hardlinks", "--no-checkout",
         str(source_root), str(destination)],
        capture_output=True,
        timeout=300,
        env={
            **{k: v for k, v in os.environ.items()
               if not k.upper().startswith(("GIT_", "SSH_", "GITHUB_"))},
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_NOSYSTEM": "1",
            "HOME": str(destination.parent),
        },
    )
    if proc.returncode != 0:
        raise ReleaseError(
            f"release clone failed: {proc.stderr.decode('utf-8', 'replace')[:300]}"
        )
    checkout = _git(destination, "checkout", "--detach", commit)
    if checkout.returncode != 0:
        raise ReleaseError(
            f"release checkout failed: {checkout.stderr[:300]!r}"
        )



def _verify_venv_prefix(python: Path, root: Path) -> dict[str, str]:
    proc = subprocess.run(
        [str(python), "-c", "import sys; print(sys.prefix)"],
        capture_output=True,
        timeout=30,
    )
    if proc.returncode != 0:
        raise ReleaseError("release venv python is not runnable")
    prefix = proc.stdout.decode("utf-8", "replace").strip()
    if Path(prefix).resolve() != root.resolve():
        raise ReleaseError("release venv prefix is not inside the staged clone")
    return {"python": str(python), "prefix": prefix}


@contextmanager
def _store_lock(root: Path):
    root.mkdir(parents=True, exist_ok=True)
    path = root / ".store.lock"
    handle = open(path, "a+")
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
                raise ReleaseError("short write to release authority")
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


class ScienceReleaseStore:
    """Installed release history plus an atomic current-selection pointer."""

    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.releases = self.root / "releases"
        self.staging = self.root / "staging"
        self.failed = self.root / "failed"
        self.current_path = self.root / "CURRENT.json"

    def _current_document(self) -> dict[str, Any]:
        if not self.current_path.exists():
            return {
                "schema": CURRENT_SCHEMA,
                "release_id": None,
                "manifest_sha256": None,
                "selected_at": None,
                "previous_release_id": None,
            }
        try:
            data = json.loads(self.current_path.read_text())
        except (OSError, ValueError, RecursionError):
            raise ReleaseError("science CURRENT pointer is malformed") from None
        if data.get("schema") != CURRENT_SCHEMA:
            raise ReleaseError("science CURRENT pointer schema mismatch")
        return data

    def current(self) -> dict[str, Any]:
        data = self._current_document()
        if data.get("release_id") is None:
            return {**data, "installed": False}
        record_path = self.releases / f"{data['release_id']}.json"
        if not record_path.is_file() or record_path.is_symlink():
            raise ReleaseError("current release record is missing")
        record = json.loads(record_path.read_text())
        manifest = ReleaseManifest.from_record(record)
        if data.get("manifest_sha256") != manifest.source_sha256:
            raise ReleaseError("CURRENT pointer digest does not match the record")
        return {**data, "installed": True, "record": record}

    def installed(self, release_id: str) -> dict[str, Any] | None:
        _slug(release_id, "release_id")
        path = self.releases / f"{release_id}.json"
        if not path.is_file() or path.is_symlink():
            return None
        return json.loads(path.read_text())

    def _write_record(self, manifest: ReleaseManifest, staged: Mapping[str, Any]) -> None:
        self.releases.mkdir(parents=True, exist_ok=True)
        record = {
            "schema": STORE_SCHEMA,
            "release_id": manifest.release_id,
            "manifest": manifest.to_document(),
            "manifest_sha256": manifest.source_sha256,
            "installed_at": time.time(),
            "source_root": staged["source_root"],
            "venv_python": staged["venv_python"],
            "venv_prefix": staged["venv_prefix"],
            "smoke_gate": staged["smoke_gate"],
            "artifact_root": staged.get("artifact_root"),
        }
        path = self.releases / f"{manifest.release_id}.json"
        if path.exists():
            raise ReleaseError("release is already installed")
        _atomic_write(path, _canonical(record), mode=0o444)

    def _select(self, release_id: str, manifest_sha256: str) -> dict[str, Any]:
        previous = self._current_document().get("release_id")
        document = {
            "schema": CURRENT_SCHEMA,
            "release_id": release_id,
            "manifest_sha256": manifest_sha256,
            "selected_at": time.time(),
            "previous_release_id": previous,
        }
        _atomic_write(self.current_path, _canonical(document))
        return document


def adopt_release(
    *,
    store_root: str | Path,
    manifest: ReleaseManifest,
    approval: ReleaseApproval,
    workspace: Workspace,
    source_root: str | Path,
    quiescent: bool,
    smoke_gate: Callable[[Mapping[str, Any]], Mapping[str, Any]],
    clone_fn: Callable[[Path, Path, str], None] | None = None,
    venv_fn: Callable[[Path], Path] | None = None,
    now: float | None = None,
    artifact_root: str | Path | None = None,
    venv_dir_name: str = "venv",
) -> dict[str, Any]:
    """Stage, verify and atomically select one approved science release.

    Refuses a non-science workspace, a non-quiescent science lane, a
    mismatched approval, a wrong source revision or a failed smoke gate.
    The current release pointer is never changed on any failure.
    """
    now = time.time() if now is None else now
    if workspace.lane != "science":
        raise AdoptionRefused("release adoption is a science-lane operation")
    if not quiescent or not check_science_idle(workspace):
        raise AdoptionRefused("science workspace is not quiescent")
    if workspace.release_id is not None and workspace.release_id != manifest.release_id:
        raise AdoptionRefused("manifest release_id is not the science workspace pin")
    if workspace.lab_commit is not None and workspace.lab_commit != manifest.lab_commit:
        raise AdoptionRefused("manifest LAB commit is not the science workspace pin")
    if (
        workspace.release_store_root is not None
        and Path(store_root).resolve() != workspace.release_store_root.resolve()
    ):
        raise AdoptionRefused("release store is not the science workspace store")
    if approval.release_id != manifest.release_id:
        raise AdoptionRefused("approval release_id does not match the manifest")
    if approval.manifest_sha256 != manifest.source_sha256:
        raise AdoptionRefused("approval manifest digest does not match")
    if approval.approved_at > now:
        raise AdoptionRefused("release approval is from the future")
    if not manifest.compatible(
        "nrg-mission/1",
        lab_commit=manifest.lab_commit,
        nrg_commit=workspace.nrg_commit,
        nrg_build_sha256=workspace.nrg_build_sha256,
    ):
        raise AdoptionRefused("release is not compatible with the science workspace pins")
    if venv_dir_name not in ("venv", ".venv") or (venv_dir_name != "venv" and venv_fn is None):
        raise AdoptionRefused("unsupported staged venv layout")
    if venv_fn is None:
        raise AdoptionRefused("explicit pinned offline venv provisioner required")
    store = ScienceReleaseStore(store_root)
    previous_current = store._current_document()
    if store.installed(manifest.release_id) is not None:
        raise AdoptionRefused("release is already installed; use rollback/select")
    source = Path(source_root)
    commit = manifest.lab_commit
    head = _git(source, "rev-parse", "HEAD")
    if head.returncode != 0 or head.stdout.decode("ascii", "replace").strip() != commit:
        raise AdoptionRefused("source clone does not hold the exact release commit")

    stage_id = f"{manifest.release_id}-{int(now)}-{secrets.token_hex(4)}"
    staging = store.staging / stage_id
    staging.mkdir(parents=True, exist_ok=False)
    staged_source = staging / "source"
    staged_venv = staging / venv_dir_name
    clone = clone_fn or _default_clone
    make_venv = venv_fn
    try:
        clone(source, staged_source, commit)
        identity = verify_source_identity(staged_source, commit)
        verify_release_tests(staged_source, manifest, artifact_root=artifact_root)
        python = make_venv(staged_venv)
        venv = _verify_venv_prefix(python, staged_venv)
        staged = {
            "source_root": str(staged_source),
            "venv_python": venv["python"],
            "venv_prefix": venv["prefix"],
            "identity": identity,
            "artifact_root": str(Path(artifact_root).absolute()) if artifact_root is not None else None,
        }
        gate = smoke_gate(staged)
        if not isinstance(gate, Mapping) or gate.get("verdict") != "PASS":
            raise AdoptionRefused("release smoke gate did not PASS")
        staged["smoke_gate"] = dict(gate)
        with _store_lock(store.root):
            if not check_science_idle(workspace):
                raise AdoptionRefused("science workspace is not quiescent at selection")
            if store._current_document() != previous_current:
                raise AdoptionRefused("CURRENT changed during staging")
            verify_source_identity(staged_source, commit)
            verify_release_tests(staged_source, manifest, artifact_root=artifact_root)
            _verify_venv_prefix(python, staged_venv)
            # Never remove a pre-existing record on a conflicting adoption.
            # Retain any new record on pointer failure for inspection.
            store._write_record(manifest, staged)
            current = store._select(manifest.release_id, manifest.source_sha256)
        return {
            "verdict": "ADOPTED",
            "release_id": manifest.release_id,
            "manifest_sha256": manifest.source_sha256,
            "staged": {
                "source_root": staged["source_root"],
                "venv_python": staged["venv_python"],
                "venv_prefix": staged["venv_prefix"],
                "head": identity["head"],
            },
            "smoke_gate": dict(gate),
            "current": current,
            "previous_release_retained": True,
        }
    except Exception as exc:
        store.failed.mkdir(parents=True, exist_ok=True)
        failed = store.failed / stage_id
        try:
            if staging.exists() and not failed.exists() and store.installed(manifest.release_id) is None:
                staging.rename(failed)
        except OSError:
            pass
        if isinstance(exc, ReleaseError):
            raise
        raise ReleaseError(f"release adoption failed: {exc}") from exc


def rollback_release(
    *, store_root: str | Path, release_id: str, workspace: Workspace,
    quiescent: bool,
) -> dict[str, Any]:
    """Atomically reselect an already installed release; retain the old one."""
    if workspace.lane != "science":
        raise AdoptionRefused("rollback is a science-lane operation")
    if not quiescent or not check_science_idle(workspace):
        raise AdoptionRefused("science workspace is not quiescent")
    if workspace.release_id is not None and workspace.release_id != release_id:
        raise AdoptionRefused("rollback release is not the science workspace pin")
    if (
        workspace.release_store_root is not None
        and Path(store_root).resolve() != workspace.release_store_root.resolve()
    ):
        raise AdoptionRefused("rollback store is not the science workspace store")
    store = ScienceReleaseStore(store_root)
    record = store.installed(release_id)
    if record is None:
        raise ReleaseError("rollback target is not an installed release")
    manifest = ReleaseManifest.from_record(record)
    if workspace.lab_commit is not None and manifest.lab_commit != workspace.lab_commit:
        raise AdoptionRefused("rollback LAB commit is not the science workspace pin")
    if not manifest.compatible(
        "nrg-mission/1",
        nrg_commit=workspace.nrg_commit,
        nrg_build_sha256=workspace.nrg_build_sha256,
    ):
        raise AdoptionRefused("rollback target is incompatible with science pins")
    with _store_lock(store.root):
        if not check_science_idle(workspace):
            raise AdoptionRefused("science workspace is not quiescent at rollback")
        verify_source_identity(record["source_root"], manifest.lab_commit)
        verify_release_tests(record["source_root"], manifest, artifact_root=record.get("artifact_root"))
        _verify_venv_prefix(Path(record["venv_python"]), Path(record["venv_prefix"]))
        current = store._select(release_id, manifest.source_sha256)
    return {
        "verdict": "ROLLED_BACK",
        "release_id": release_id,
        "current": current,
        "rollback_target_retained": True,
    }


def select_for_new_mission(
    *, store_root: str | Path, workspace: Workspace, quiescent: bool,
    mission_type: str = "nrg-mission/1",
) -> dict[str, Any]:
    """Return the selected release for a new mission, or HOLD/STOP."""
    if workspace.lane != "science":
        raise AdoptionRefused("only the science workspace selects a science release")
    if not quiescent or not check_science_idle(workspace):
        return {
            "verdict": "HOLD",
            "reason": "science workspace is not quiescent",
            "production_launch": False,
        }
    if (
        workspace.release_store_root is not None
        and Path(store_root).resolve() != workspace.release_store_root.resolve()
    ):
        return {
            "verdict": "STOP",
            "reason": "release store is not the science workspace store",
            "production_launch": False,
        }
    current = ScienceReleaseStore(store_root).current()
    if not current.get("installed"):
        return {
            "verdict": "HOLD",
            "reason": "no science release is installed",
            "production_launch": False,
        }
    manifest = ReleaseManifest.from_record(current["record"])
    if workspace.release_id is not None and manifest.release_id != workspace.release_id:
        return {
            "verdict": "STOP",
            "reason": "selected release is not the science workspace pin",
            "production_launch": False,
        }
    if workspace.lab_commit is not None and manifest.lab_commit != workspace.lab_commit:
        return {
            "verdict": "STOP",
            "reason": "selected release LAB commit is not the science workspace pin",
            "production_launch": False,
        }
    verify_source_identity(current["record"]["source_root"], manifest.lab_commit)
    verify_release_tests(current["record"]["source_root"], manifest, artifact_root=current["record"].get("artifact_root"))
    _verify_venv_prefix(Path(current["record"]["venv_python"]), Path(current["record"]["venv_prefix"]))
    if not manifest.compatible(
        mission_type,
        nrg_commit=workspace.nrg_commit,
        nrg_build_sha256=workspace.nrg_build_sha256,
    ):
        return {
            "verdict": "STOP",
            "reason": "selected release is incompatible with the workspace pins",
            "production_launch": False,
        }
    return {
        "verdict": "SELECTED",
        "release_id": manifest.release_id,
        "manifest_sha256": manifest.source_sha256,
        "source_root": current["record"]["source_root"],
        "venv_python": current["record"]["venv_python"],
        "production_launch": False,
    }


def release_status(store_root: str | Path) -> dict[str, Any]:
    store = ScienceReleaseStore(store_root)
    current = store.current()
    installed: list[dict[str, Any]] = []
    if store.releases.is_dir():
        for path in sorted(store.releases.glob("*.json")):
            if path.is_symlink():
                continue
            record = json.loads(path.read_text())
            installed.append({
                "release_id": record.get("release_id"),
                "manifest_sha256": record.get("manifest_sha256"),
                "installed_at": record.get("installed_at"),
            })
    return {
        "current": current,
        "installed": installed,
        "production_launch": False,
    }
