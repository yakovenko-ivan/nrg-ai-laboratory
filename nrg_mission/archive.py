"""Evidence sealing: archive with per-member RAW-BYTE hashes and
independent readback, plus inheritance of prior members by raw-byte hash.

* Every archive member is hashed over its exact stored bytes (fixing the
  known historical defect of serializing JSON instead of hashing member
  bytes).
* The manifest records each member's raw-byte sha256 and size; the
  manifest itself is stored and hashed in the receipt.
* Readback is independent: the archive is reopened and every member is
  re-read and re-hashed; a mismatch is a custody failure.
* No file is ever overwritten; archives are strictly-new.
"""

from __future__ import annotations

import hashlib
import json
import time
import zipfile
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping


class ArchiveError(RuntimeError):
    pass


def _raw_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def seal_archive(
    *,
    members: Iterable[tuple[str, Path]],
    archive_path: str | Path,
    case_records: Mapping[str, Any],
    progress_check: Callable[[], None] | None = None,
) -> dict[str, Any]:
    """Create a strictly-new ZIP archive with a raw-byte manifest.

    ``progress_check`` is invoked before each member; raising from it
    (e.g. a seal deadline) aborts sealing, removes the partial archive
    and preserves the truthful stage — no fake completion is possible.
    """
    archive_path = Path(archive_path)
    if archive_path.exists():
        raise ArchiveError(f"refusing to overwrite archive {archive_path}")
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, Any] = {}
    tmp_path = archive_path.with_suffix(".tmp")
    try:
        with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for name, path in members:
                if progress_check is not None:
                    progress_check()
                path = Path(path)
                if path.is_symlink():
                    raise ArchiveError(f"member {name} is a symlink")
                data = path.read_bytes()
                digest = _raw_sha256(data)
                zf.writestr(name, data)
                manifest[name] = {"sha256": digest, "size": len(data)}
            manifest_name = "SHA256_MANIFEST_RAW.json"
            zf.writestr(manifest_name, json.dumps(manifest, sort_keys=True))
        tmp_path.replace(archive_path)
    except BaseException:
        tmp_path.unlink(missing_ok=True)  # never leave a partial archive
        raise
    receipt = {
        "archive_sha256": _raw_sha256(archive_path.read_bytes()),
        "manifest": manifest,
        "sealed_at": time.time(),
        "case_records": dict(case_records),
    }
    # Independent readback: reopen and verify every member hash.
    verify_archive(archive_path)
    return receipt


def verify_archive(archive_path: str | Path) -> dict[str, Any]:
    """Reopen an archive and re-hash every member (independent readback)."""
    archive_path = Path(archive_path)
    if not archive_path.is_file():
        raise ArchiveError(f"archive missing: {archive_path}")
    with zipfile.ZipFile(archive_path) as zf:
        bad = zf.testzip()
        if bad is not None:
            raise ArchiveError(f"CRC failure in member {bad}")
        names = zf.namelist()
        manifest_name = "SHA256_MANIFEST_RAW.json"
        if manifest_name not in names:
            raise ArchiveError("archive has no raw-byte manifest")
        manifest = json.loads(zf.read(manifest_name))
        for name, entry in manifest.items():
            if name not in names:
                raise ArchiveError(f"manifest member missing: {name}")
            data = zf.read(name)
            if _raw_sha256(data) != entry["sha256"]:
                raise ArchiveError(f"member hash mismatch: {name}")
            if len(data) != entry["size"]:
                raise ArchiveError(f"member size mismatch: {name}")
        extra = set(names) - set(manifest) - {manifest_name}
        if extra:
            raise ArchiveError(f"unmanifested members: {sorted(extra)}")
    return manifest


def inherit_member(
    *,
    archive_path: str | Path,
    member: str,
    raw_sha256: str,
) -> dict[str, Any]:
    """Bind one inherited member by raw-byte hash; never re-execute.

    A mismatched hash holds the dependent work: it is never silently
    recomputed.
    """
    archive_path = Path(archive_path)
    if not archive_path.is_file():
        raise ArchiveError(f"inherited archive missing: {archive_path}")
    verify_archive(archive_path)
    with zipfile.ZipFile(archive_path) as zf:
        if member not in zf.namelist():
            raise ArchiveError(f"inherited member missing: {member}")
        data = zf.read(member)
    digest = _raw_sha256(data)
    if digest != raw_sha256:
        raise ArchiveError(
            f"inherited member hash mismatch for {member}: expected "
            f"{raw_sha256[:16]}…, got {digest[:16]}…"
        )
    return {
        "archive": str(archive_path),
        "member": member,
        "raw_sha256": digest,
        "size": len(data),
        "verdict": "INHERITED_VERIFIED",
    }
