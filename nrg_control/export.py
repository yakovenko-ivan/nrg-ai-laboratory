"""Scoped, source-only export with independent readback (A1.3).

A reviewed future source transfer must be a *source* transfer: a
deterministic bundle of allowlisted text source plus a manifest, with no
raw science, no prepared binaries, no credentials and no transport
action.  This module builds such a bundle from two committed revisions
of a local repository, refuses any change outside the allowlist, and
independently re-reads the written bundle to verify it.

It never pushes, uploads, authenticates or contacts a remote; a caller
that wants a transfer must do so under a separate, credential-verified
authorization.  The export destination must sit inside an explicitly
allowed parent directory and is never overwritten.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import subprocess
import tarfile
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Mapping

from .sanitize import strip_child_env

EXPORT_SCHEMA = "nrg-a1-3-source-export/1"
MANIFEST_NAME = "manifest.json"
BUNDLE_NAME = "source.bundle.tar"
DIFF_NAME = "source.diff"
MAX_TOTAL_BYTES = 64 * 1024 * 1024
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_FILES = 256

_HEX40 = re.compile(r"^[0-9a-f]{40}$")

#: Default candidate source allowlist from the A1.3 mission.
DEFAULT_ALLOWLIST = (
    "nrg_control/",
    "nrg_mission/",
    "tests/",
    "docs/",
    "README.md",
)

#: Never exported regardless of allowlist: credentials, environments,
#: retained science/data, archives and prepared binaries.
DENY_PREFIXES = (
    ".git/",
    ".venv/",
    ".pi/",
    ".local/",
    "agent_workspace/studies/",
    "runs/",
    "tmp/",
)
DENY_NAMES = frozenset({
    ".env", "netrc", ".netrc", "id_rsa", "id_ed25519", "id_ecdsa",
    "credentials", "credentials.json", "auth.json",
})
DENY_SUFFIXES = (
    ".zip", ".tar", ".tgz", ".gz", ".bz2", ".xz", ".7z",
    ".key", ".pem", ".p12", ".pfx", ".h5", ".hdf5", ".nc",
    ".bin", ".so", ".dll", ".dylib", ".o", ".a", ".exe",
    ".sqlite", ".sqlite3", ".db",
)
#: Science data formats are refused even if a future allowlist widens.
DENY_SCIENCE_SUFFIXES = (".csv", ".dat", ".log", ".zip", ".npy", ".npz")


class ExportError(RuntimeError):
    """The export request is unsafe or the readback does not match."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _git(repo: Path, *args: str, timeout: float = 30.0) -> bytes:
    proc = subprocess.run(
        ["git", *args], cwd=str(repo), capture_output=True, timeout=timeout,
        env=strip_child_env(),
    )
    if proc.returncode != 0:
        raise ExportError(
            f"git {' '.join(args[:2])} failed: "
            f"{proc.stderr.decode('utf-8', 'replace')[:200]}"
        )
    return proc.stdout


def _check_path(path: str, allowlist: Iterable[str]) -> None:
    if not isinstance(path, str) or not path or len(path) > 240:
        raise ExportError("export path must be a bounded string")
    if "\\" in path or "\x00" in path or path.startswith("/"):
        raise ExportError("export path must be repository-relative POSIX")
    pure = PurePosixPath(path)
    if any(part in ("", ".", "..") for part in pure.parts):
        raise ExportError("export path has an unsafe segment")
    name = pure.name.lower()
    if name in DENY_NAMES:
        raise ExportError(f"refusing credential-shaped path: {path}")
    if any(path.startswith(prefix) for prefix in DENY_PREFIXES):
        raise ExportError(f"refusing denied path: {path}")
    lowered = path.lower()
    if lowered.endswith(DENY_SUFFIXES) or lowered.endswith(DENY_SCIENCE_SUFFIXES):
        raise ExportError(f"refusing non-source or science artifact: {path}")
    prefixes = tuple(str(item) for item in allowlist)
    if not prefixes or not any(
        path == prefix or path.startswith(prefix) for prefix in prefixes
    ):
        raise ExportError(f"path is outside the source allowlist: {path}")


def ensure_destination(dest: str | Path, *, allowed_parents: Iterable[str | Path]) -> Path:
    """The export may only be written under an explicitly allowed parent."""
    target = Path(dest)
    if target.exists() or target.is_symlink():
        raise ExportError("export destination already exists")
    parents = [Path(item).resolve() for item in allowed_parents]
    if not parents:
        raise ExportError("no allowed export parent was supplied")
    resolved = target.resolve()
    if not any(resolved == parent or parent in resolved.parents for parent in parents):
        raise ExportError("export destination is outside the allowed parents")
    if target.is_symlink():
        raise ExportError("export destination must not be a symlink")
    target.mkdir(parents=True, exist_ok=False)
    return target


def _collect_changes(
    repo: Path, base: str, head: str, allowlist: Iterable[str]
) -> list[tuple[str, str]]:
    raw = _git(repo, "diff", "--name-status", "--no-renames", base, head, "--")
    changes: list[tuple[str, str]] = []
    for line in raw.decode("utf-8", "replace").splitlines():
        parts = line.split("\t")
        if len(parts) != 2:
            continue
        status, path = parts
        if status.startswith("D"):
            raise ExportError(f"deletion cannot be exported safely: {path}")
        _check_path(path, allowlist)
        changes.append((status, path))
    if len(changes) > MAX_FILES:
        raise ExportError("export changes exceed the file ceiling")
    return changes


def _tar_bytes(files: Mapping[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for path in sorted(files):
            data = files[path]
            info = tarfile.TarInfo(name=path)
            info.size = len(data)
            info.mtime = 0
            info.mode = 0o644
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def build_export(
    *,
    repo: str | Path,
    base_commit: str,
    head_commit: str,
    dest: str | Path,
    allowed_parents: Iterable[str | Path],
    allowlist: Iterable[str] = DEFAULT_ALLOWLIST,
    max_total_bytes: int = MAX_TOTAL_BYTES,
) -> dict[str, Any]:
    """Write a deterministic source-only diff+bundle+manifest, then verify it."""
    repository = Path(repo).resolve()
    if not (repository / ".git").exists():
        raise ExportError("repo must be a git worktree")
    base = str(base_commit)
    head = str(head_commit)
    if not _HEX40.fullmatch(base) or not _HEX40.fullmatch(head):
        raise ExportError("base and head must be full commit ids")
    _git(repository, "cat-file", "-e", f"{base}^{{commit}}")
    _git(repository, "cat-file", "-e", f"{head}^{{commit}}")
    ancestor = subprocess.run(
        ["git", "merge-base", "--is-ancestor", base, head],
        cwd=str(repository), capture_output=True,
    )
    if ancestor.returncode != 0:
        raise ExportError("base commit is not an ancestor of head")
    allow = tuple(str(item) for item in allowlist)
    changes = _collect_changes(repository, base, head, allow)
    diff_bytes = _git(
        repository, "diff", "--no-renames", "--no-color", base, head, "--",
        *[path for _status, path in changes],
    ) if changes else b""
    files: dict[str, bytes] = {}
    total = 0
    for _status, path in changes:
        data = _git(repository, "cat-file", "blob", f"{head}:{path}")
        if len(data) > MAX_FILE_BYTES:
            raise ExportError(f"source file exceeds the per-file ceiling: {path}")
        if b"\x00" in data:
            raise ExportError(f"refusing binary content: {path}")
        total += len(data)
        if total > max_total_bytes:
            raise ExportError("source export exceeds the total byte ceiling")
        files[path] = data
    bundle = _tar_bytes(files)
    manifest = {
        "schema": EXPORT_SCHEMA,
        "base_commit": base,
        "head_commit": head,
        "allowlist": list(allow),
        "files": [
            {"path": path, "sha256": _sha256(files[path]), "size": len(files[path])}
            for path in sorted(files)
        ],
        "file_count": len(files),
        "total_bytes": total,
        "diff_sha256": _sha256(diff_bytes),
        "bundle_sha256": _sha256(bundle),
        "manifest_sha256_covers": ["files", "diff_sha256", "bundle_sha256"],
        "transport": "NONE_LOCAL_ONLY",
        "push_authorized": False,
    }
    target = ensure_destination(dest, allowed_parents=allowed_parents)
    (target / BUNDLE_NAME).write_bytes(bundle)
    (target / DIFF_NAME).write_bytes(diff_bytes)
    manifest_bytes = json.dumps(
        manifest, sort_keys=True, separators=(",", ":")
    ).encode()
    (target / MANIFEST_NAME).write_bytes(manifest_bytes)
    readback = verify_export(target)
    return {
        "destination": str(target),
        "manifest_sha256": _sha256(manifest_bytes),
        "bundle_sha256": manifest["bundle_sha256"],
        "diff_sha256": manifest["diff_sha256"],
        "file_count": manifest["file_count"],
        "total_bytes": manifest["total_bytes"],
        "readback": readback,
    }


def verify_export(dest: str | Path) -> dict[str, Any]:
    """Independent readback: recompute every digest from written bytes."""
    target = Path(dest)
    try:
        manifest_raw = (target / MANIFEST_NAME).read_bytes()
        bundle = (target / BUNDLE_NAME).read_bytes()
        diff = (target / DIFF_NAME).read_bytes()
        manifest = json.loads(manifest_raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise ExportError(f"export readback failed: {exc}") from None
    if not isinstance(manifest, Mapping) or manifest.get("schema") != EXPORT_SCHEMA:
        raise ExportError("export manifest schema mismatch")
    mismatches: list[str] = []
    if _sha256(bundle) != manifest.get("bundle_sha256"):
        mismatches.append("bundle")
    if _sha256(diff) != manifest.get("diff_sha256"):
        mismatches.append("diff")
    declared = {
        entry["path"]: entry
        for entry in manifest.get("files", [])
        if isinstance(entry, Mapping) and isinstance(entry.get("path"), str)
    }
    with tarfile.open(fileobj=io.BytesIO(bundle), mode="r:") as tar:
        members = tar.getmembers()
        if len(members) > MAX_FILES:
            raise ExportError("bundle member count exceeds the ceiling")
        seen: set[str] = set()
        for member in members:
            if not member.isfile() or member.name in seen:
                raise ExportError("bundle contains a non-file or duplicate member")
            seen.add(member.name)
            if member.name not in declared:
                mismatches.append(f"unexpected:{member.name}")
                continue
            data = tar.extractfile(member).read()
            if len(data) != declared[member.name].get("size"):
                mismatches.append(f"size:{member.name}")
            if _sha256(data) != declared[member.name].get("sha256"):
                mismatches.append(f"hash:{member.name}")
        if seen != set(declared):
            mismatches.append("member-set")
    return {
        "verdict": "PASS" if not mismatches else "FAIL",
        "mismatches": mismatches,
        "manifest_sha256": _sha256(manifest_raw),
        "file_count": len(declared),
    }
