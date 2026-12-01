"""Reusable fresh-grant service lifecycle for the A1.3 control supervisor.

This is a thin, deterministic orchestration layer around the existing
``nrg_control.supervisor`` primitives.  It adds the one operation the
A1.2b/A1.2c surface lacked as a reusable path -- installing a *fresh,
hash-verified, immutable* grant into a clean state root -- and exposes
``install``/``start``/``status``/``stop``/``recover``/``revoke`` through
one closed command set.  No new authority, daemon, retry loop or one-off
launcher is introduced; every command is an explicit foreground call.

A grant file is read exactly once from a non-symlink regular file under a
1 MiB ceiling, its sha256 must match an independently supplied digest,
and the schema selects the already-reviewed installer.  Refusal to
overwrite any authority history is inherited from the supervisor
installers.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping

from . import supervisor as _supervisor
from . import acceptance as _acceptance
from .supervisor import (
    DEV_GRANT_SCHEMA,
    GRANT_SCHEMA,
    SupervisorError,
    install_development_grant,
    install_grant,
    recover_service,
    revoke_service,
    status_service,
    stop_service,
)

MAX_GRANT_BYTES = 1024 * 1024
COMMANDS = (
    "install", "start", "status", "stop", "recover", "revoke", "acceptance",
)
_SERVICE_COMMANDS = ("start", "status", "stop", "recover", "revoke")


class LifecycleError(RuntimeError):
    """A lifecycle request is malformed or violates the grant contract."""


def _read_bounded_regular(path: str | Path, limit: int = MAX_GRANT_BYTES) -> bytes:
    """Read a non-symlink regular file once, never blocking on FIFOs."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    nofollow = getattr(os, "O_NOFOLLOW", 0)
    if nofollow:
        flags |= nofollow
    try:
        fd = os.open(str(path), flags)
    except OSError as exc:
        raise LifecycleError(f"grant unreadable: {path}: {exc.strerror}") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise LifecycleError("grant must be a regular file")
        if info.st_size > limit:
            raise LifecycleError("grant size exceeds byte ceiling")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(fd, min(65536, limit + 1 - total))
            if not chunk:
                break
            total += len(chunk)
            if total > limit:
                raise LifecycleError("grant size exceeds byte ceiling")
            chunks.append(chunk)
        return b"".join(chunks)
    except OSError as exc:
        raise LifecycleError(f"grant unreadable: {path}: {exc.strerror}") from None
    finally:
        os.close(fd)


def grant_schema(data: Mapping[str, Any]) -> str:
    schema = data.get("schema")
    if schema == DEV_GRANT_SCHEMA:
        return DEV_GRANT_SCHEMA
    if schema == GRANT_SCHEMA:
        return GRANT_SCHEMA
    raise LifecycleError("grant schema is not a reviewed supervisor schema")


def install_fresh_grant(
    grant_file: str | Path,
    state_root: str | Path,
    expected_sha256: str,
    *,
    max_bytes: int = MAX_GRANT_BYTES,
) -> dict[str, Any]:
    """Install one fresh immutable grant after independent hash verification.

    Refuses: symlinks/FIFOs, oversized files, digest mismatch, malformed
    JSON, non-object JSON, unknown schema, and any state root that already
    holds authority history (delegated to the reviewed installers).
    """
    digest = str(expected_sha256).strip().lower()
    if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
        raise LifecycleError("expected_sha256 must be a lowercase digest")
    raw = _read_bounded_regular(grant_file, max_bytes)
    actual = hashlib.sha256(raw).hexdigest()
    if actual != digest:
        raise LifecycleError("grant sha256 does not match the expected digest")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise LifecycleError("grant is not valid bounded JSON") from None
    if not isinstance(data, dict):
        raise LifecycleError("grant must be a JSON object")
    schema = grant_schema(data)
    if schema == DEV_GRANT_SCHEMA:
        receipt = install_development_grant(state_root, data)
        grant_id = str(data.get("grant_id", ""))
    else:
        receipt = install_grant(state_root, data)
        grant_id = str(data.get("grant_id", ""))
    return {
        "command": "install",
        "schema": schema,
        "grant_id": grant_id,
        "path": receipt["path"],
        "sha256": receipt["sha256"],
        "source_sha256": actual,
        "read_only": True,
    }


def run_acceptance_gate(
    *,
    root: str | Path,
    catalog_path: str | Path,
    base_commit: str,
    protected_paths: Iterable[str],
    python_bin: str | Path | None = None,
    expected_catalog_sha256: str | None = None,
    deadline_s: float = 300.0,
) -> dict[str, Any]:
    """Production entry point for the protected acceptance trust anchor.

    The protected baseline is derived from the frozen git commit, not from
    the candidate-controlled catalog document, and the catalog file may be
    pinned by an independent digest.  Execution then goes through the
    bounded candidate-local acceptance runner.
    """
    candidate = Path(root).resolve()
    baseline = _acceptance.protected_baseline_from_git(
        candidate, base_commit, protected_paths
    )
    catalog = _acceptance.AcceptanceCatalog.load(
        catalog_path,
        expected_sha256=expected_catalog_sha256,
        trusted_baseline=baseline,
    )
    interpreter = python_bin or (candidate / ".venv" / "bin" / "python")
    return _acceptance.run_acceptance(
        python_bin=interpreter,
        root=candidate,
        catalog=catalog,
        deadline_s=deadline_s,
    )


class Lifecycle:
    """Closed-set lifecycle dispatcher over the reviewed supervisor API.

    Functions are injectable so tests can prove dispatch without a live
    transport or a live service.  Production defaults are the reviewed
    supervisor entry points; no transport is touched by ``status``.
    """

    def __init__(
        self,
        *,
        status_fn=status_service,
        stop_fn=stop_service,
        recover_fn=recover_service,
        revoke_fn=revoke_service,
        start_fn=None,
    ):
        self._status = status_fn
        self._stop = stop_fn
        self._recover = recover_fn
        self._revoke = revoke_fn
        self._start = start_fn or _supervisor.run_service

    def status(self, *, state_root: str | Path) -> dict[str, Any]:
        return {"command": "status", "result": self._status(state_root)}

    def stop(
        self, *, state_root: str | Path, timeout: float = 10.0
    ) -> dict[str, Any]:
        return {
            "command": "stop",
            "result": self._stop(state_root, timeout=float(timeout)),
        }

    def revoke(self, *, state_root: str | Path) -> dict[str, Any]:
        return {"command": "revoke", "result": self._revoke(state_root)}

    def recover(self, **kwargs: Any) -> dict[str, Any]:
        return {"command": "recover", "result": self._recover(**kwargs)}

    def start(self, **kwargs: Any) -> dict[str, Any]:
        return {"command": "start", "result": self._start(**kwargs)}

    def run(self, command: str, **kwargs: Any) -> dict[str, Any]:
        if command not in COMMANDS:
            raise LifecycleError("unknown lifecycle command")
        if command == "install":
            return install_fresh_grant(**kwargs)
        if getattr(self, command, None) is None:
            raise LifecycleError("lifecycle command is not configured")
        return getattr(self, command)(**kwargs)


def future_service_commands() -> list[list[str]]:
    """Documented reusable commands for a reviewed future local activation."""
    return [
        ["python", "-m", "nrg_control.lifecycle", "install",
         "--grant-file", "<fresh-grant.json>", "--state-root", "<state>",
         "--expected-sha256", "<sha256>"],
        ["python", "-m", "nrg_control.supervisor", "start",
         "--grant", "<installed-grant.json>", "--state-root", "<state>", "..."],
        ["python", "-m", "nrg_control.supervisor", "status",
         "--state-root", "<state>"],
        ["python", "-m", "nrg_control.supervisor", "stop",
         "--state-root", "<state>"],
        ["python", "-m", "nrg_control.supervisor", "recover",
         "--grant", "<installed-grant.json>", "--state-root", "<state>", "..."],
        ["python", "-m", "nrg_control.supervisor", "revoke",
         "--state-root", "<state>"],
    ]


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args or args[0] not in COMMANDS:
        print("usage: python -m nrg_control.lifecycle "
              "{install|start|status|stop|recover|revoke} ...",
              file=sys.stderr)
        return 2
    command, rest = args[0], args[1:]
    if command == "install":
        parser = argparse.ArgumentParser(prog="nrg_control.lifecycle install")
        parser.add_argument("--grant-file", required=True)
        parser.add_argument("--state-root", required=True)
        parser.add_argument("--expected-sha256", required=True)
        parsed = parser.parse_args(rest)
        try:
            receipt = install_fresh_grant(
                parsed.grant_file, parsed.state_root, parsed.expected_sha256
            )
        except (LifecycleError, SupervisorError) as exc:
            print(json.dumps({"command": "install", "error": str(exc)}))
            return 1
        print(json.dumps(receipt, sort_keys=True))
        return 0
    if command == "acceptance":
        parser = argparse.ArgumentParser(prog="nrg_control.lifecycle acceptance")
        parser.add_argument("--root", required=True)
        parser.add_argument("--catalog", required=True)
        parser.add_argument("--base-commit", required=True)
        parser.add_argument("--protected-path", action="append", required=True)
        parser.add_argument("--catalog-sha256", default=None)
        parser.add_argument("--deadline-s", type=float, default=300.0)
        parsed = parser.parse_args(rest)
        try:
            result = run_acceptance_gate(
                root=parsed.root,
                catalog_path=parsed.catalog,
                base_commit=parsed.base_commit,
                protected_paths=parsed.protected_path,
                expected_catalog_sha256=parsed.catalog_sha256,
                deadline_s=parsed.deadline_s,
            )
        except (_acceptance.AcceptanceError, LifecycleError) as exc:
            print(json.dumps({"command": "acceptance", "error": str(exc)}))
            return 1
        print(json.dumps(result, sort_keys=True))
        return 0 if result.get("verdict") == "PASS" else 1
    # Service commands stay a single deterministic argv pass-through to the
    # reviewed supervisor CLI; this adapter never re-parses authority.
    return _supervisor.main([command, *rest])


if __name__ == "__main__":  # pragma: no cover - CLI
    raise SystemExit(main())
