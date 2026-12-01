"""Bounded acceptance-catalog execution for A1.3 candidate development.

The catalog is a small, explicit, mission-owned allowlist of test files.
It is deliberately *not* a general test runner: callers cannot pass
arbitrary pytest flags, shell fragments, absolute paths or files outside
the candidate ``tests/`` tree.  The argv is reconstructed locally from
the catalog, so a remote or candidate-authored edit cannot turn the
runner into a command executor.

Pre-existing acceptance cannot be weakened: when a frozen baseline
(``path -> sha256``) is supplied, every baseline file must still be in
the catalog with its exact digest.  New A1.3 tests may be added, but
removing or editing a protected file fails closed.

Execution uses the qualified candidate interpreter (``<root>/.venv/bin/
python``), a stripped child environment with no transport credentials,
and the bounded process-group supervisor from :mod:`nrg_mission.proc`.
A failed run keeps its first fault; a retry over an identical tree is
refused, so corrections must actually change the tree.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Iterable, Mapping

from nrg_mission.proc import ProcessDeadlineExceeded, run_bounded

from .sanitize import SanitizationError, sanitize_text, strip_child_env

CATALOG_SCHEMA = "nrg-a1-3-acceptance-catalog/1"
MAX_ENTRIES = 32
MAX_CATALOG_BYTES = 64 * 1024
MAX_FAILURE_BYTES = 512
MAX_CORRECTIONS_PER_BLOCKER = 6

_TEST_PATH = re.compile(r"^tests/(test_[A-Za-z0-9_.-]+\.py)$")


class AcceptanceError(RuntimeError):
    """The catalog, interpreter or execution request is invalid."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1 << 16)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _safe_relpath(value: Any) -> str:
    if not isinstance(value, str) or not value or len(value) > 200:
        raise AcceptanceError("catalog path must be a bounded string")
    if "\\" in value or value.startswith("/") or "\x00" in value:
        raise AcceptanceError("catalog path must be a repository-relative POSIX path")
    if any(part in ("", ".", "..") for part in value.split("/")):
        raise AcceptanceError("catalog path must not contain empty/. / .. segments")
    if not _TEST_PATH.fullmatch(value):
        raise AcceptanceError("catalog path must be tests/test_*.py")
    return value


def _no_symlink_path(root: Path, relpath: str) -> Path:
    current = root
    for part in relpath.split("/"):
        current = current / part
        if current.is_symlink():
            raise AcceptanceError(f"catalog path uses a symlink: {relpath}")
    if not current.is_file():
        raise AcceptanceError(f"catalog path is missing: {relpath}")
    try:
        current.resolve().relative_to(root.resolve())
    except ValueError:
        raise AcceptanceError(f"catalog path escapes the candidate: {relpath}") from None
    return current


class AcceptanceCatalog:
    """Validated, bounded catalog plus optional frozen protected baseline."""

    def __init__(self, entries: list[str], *, baseline: Mapping[str, str] | None = None):
        if not entries:
            raise AcceptanceError("acceptance catalog is empty")
        if len(entries) > MAX_ENTRIES:
            raise AcceptanceError("acceptance catalog is too large")
        seen: set[str] = set()
        for entry in entries:
            safe = _safe_relpath(entry)
            if safe in seen:
                raise AcceptanceError(f"duplicate catalog entry: {safe}")
            seen.add(safe)
        self.entries = tuple(entries)
        self.baseline = dict(baseline or {})
        for path, digest in self.baseline.items():
            _safe_relpath(path)
            if path not in seen:
                raise AcceptanceError(
                    f"protected acceptance file was removed from the catalog: {path}"
                )
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise AcceptanceError("protected baseline digest is malformed")

    def verify(self, root: str | Path) -> dict[str, str]:
        """Verify every entry exists safely; enforce the frozen baseline."""
        candidate = Path(root)
        digests: dict[str, str] = {}
        for relpath in self.entries:
            file_path = _no_symlink_path(candidate, relpath)
            digests[relpath] = _file_sha256(file_path)
        for path, expected in self.baseline.items():
            if digests.get(path) != expected:
                raise AcceptanceError(
                    f"protected acceptance file changed: {path}"
                )
        return digests

    @classmethod
    def from_document(cls, document: Any) -> "AcceptanceCatalog":
        if not isinstance(document, Mapping):
            raise AcceptanceError("catalog document must be an object")
        if set(document) != {"schema", "entries", "protected_baseline"}:
            raise AcceptanceError("catalog has unexpected fields")
        if document.get("schema") != CATALOG_SCHEMA:
            raise AcceptanceError("catalog schema mismatch")
        entries = document.get("entries")
        if not isinstance(entries, list):
            raise AcceptanceError("catalog entries must be a list")
        baseline = document.get("protected_baseline") or {}
        if not isinstance(baseline, Mapping):
            raise AcceptanceError("protected_baseline must be an object")
        return cls(list(entries), baseline=baseline)

    @classmethod
    def load(
        cls,
        path: str | Path,
        *,
        expected_sha256: str | None = None,
        trusted_baseline: Mapping[str, str] | None = None,
    ) -> "AcceptanceCatalog":
        """Load a catalog only with an external trust anchor.

        A ``protected_baseline`` carried inside the candidate-controlled
        catalog document is **not** trust: a weakened protected test could
        simply be re-blessed by editing the same document.  Callers must
        supply either a lead-owned ``expected_sha256`` for the catalog file
        or a ``trusted_baseline`` derived outside the candidate (for
        example from the frozen baseline commit).
        """
        try:
            raw = Path(path).read_bytes()
        except OSError as exc:
            raise AcceptanceError(f"catalog unreadable: {exc}") from None
        if len(raw) > MAX_CATALOG_BYTES:
            raise AcceptanceError("catalog exceeds the byte ceiling")
        if expected_sha256 is not None:
            digest = str(expected_sha256).lower()
            if not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise AcceptanceError("expected catalog digest is malformed")
            if _sha256(raw) != digest:
                raise AcceptanceError("catalog sha256 does not match the pinned digest")
        try:
            document = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise AcceptanceError("catalog is not valid bounded JSON") from None
        if not isinstance(document, Mapping):
            raise AcceptanceError("catalog document must be an object")
        claimed = document.get("protected_baseline") or {}
        if trusted_baseline is None:
            if claimed:
                raise AcceptanceError(
                    "catalog protected baseline is self-referential; supply a "
                    "trusted external baseline or a pinned catalog digest"
                )
            if expected_sha256 is None:
                raise AcceptanceError(
                    "catalog requires a pinned digest or a trusted baseline"
                )
            trusted_baseline = {}
        else:
            trusted_baseline = dict(trusted_baseline)
            if claimed and dict(claimed) != trusted_baseline:
                raise AcceptanceError(
                    "catalog protected baseline does not match the trusted baseline"
                )
        document = dict(document)
        document["protected_baseline"] = trusted_baseline
        return cls.from_document(document)

    def verify_coverage(self, root: str | Path) -> list[str]:
        """Every candidate-authored A1.3 test must appear in the catalog."""
        discovered = discover_new_tests(root)
        missing = [path for path in discovered if path not in self.entries]
        if missing:
            raise AcceptanceError(
                f"catalog omits candidate-authored tests: {missing}"
            )
        return discovered

    def to_document(self) -> dict[str, Any]:
        return {
            "schema": CATALOG_SCHEMA,
            "entries": list(self.entries),
            "protected_baseline": dict(sorted(self.baseline.items())),
        }


def protected_baseline_from_git(
    root: str | Path, base_commit: str, paths: Iterable[str]
) -> dict[str, str]:
    """Derive protected digests from a frozen commit, outside the worktree.

    Uses ``git cat-file blob <base>:<path>`` so a candidate edit in the
    working tree cannot re-bless a weakened protected test.
    """
    repository = Path(root)
    base = str(base_commit)
    if not re.fullmatch(r"[0-9a-f]{40}", base):
        raise AcceptanceError("base_commit must be a full commit id")
    baseline: dict[str, str] = {}
    for path in paths:
        safe = _safe_relpath(path)
        proc = subprocess.run(
            ["git", "-C", str(repository), "cat-file", "blob", f"{base}:{safe}"],
            capture_output=True, timeout=30,
        )
        if proc.returncode != 0:
            raise AcceptanceError(
                f"protected baseline object is missing at {base}: {safe}"
            )
        baseline[safe] = _sha256(proc.stdout)
    return baseline


def build_pytest_argv(
    python_bin: str, root: str | Path, catalog: AcceptanceCatalog
) -> list[str]:
    """Fixed locally mapped argv; no caller-controlled flags or targets."""
    verified = _verify_candidate_python(python_bin, root)
    return [str(verified), "-m", "pytest", "-q", *catalog.entries]


def _verify_candidate_python(python_bin: str | Path, root: str | Path) -> Path:
    root_path = Path(root).resolve()
    requested = Path(python_bin)
    if not requested.is_absolute():
        raise AcceptanceError("candidate interpreter must be an absolute path")
    expected = root_path / ".venv" / "bin" / "python"
    if os.path.abspath(str(requested)) != os.path.abspath(str(expected)):
        raise AcceptanceError(
            "candidate interpreter must be the candidate-local .venv python"
        )
    resolved = requested.resolve()
    if not resolved.is_file() or not os.access(resolved, os.X_OK):
        raise AcceptanceError("candidate interpreter is missing or not executable")
    # Return the candidate-local path (not the resolved base interpreter):
    # CPython discovers ``.venv`` site-packages from the invoked path.
    return expected


def first_test_fault(output: str) -> dict[str, str] | None:
    """Extract a compact first fault from bounded pytest output."""
    for line in output.splitlines():
        stripped = line.strip()
        if stripped.startswith(("FAILED ", "ERROR ")) or " failed" in stripped:
            try:
                text = sanitize_text(stripped, MAX_FAILURE_BYTES)
            except SanitizationError:
                text = "<redacted>"
            return {"stage": "acceptance", "error": text}
    try:
        tail = sanitize_text(output.strip()[-MAX_FAILURE_BYTES:], MAX_FAILURE_BYTES)
    except SanitizationError:
        tail = "<redacted>"
    return {"stage": "acceptance", "error": tail} if tail else None


def run_acceptance(
    *,
    python_bin: str | Path,
    root: str | Path,
    catalog: AcceptanceCatalog,
    deadline_s: float = 300.0,
    grace_s: float = 5.0,
    env: Mapping[str, str] | None = None,
    require_coverage: bool = True,
) -> dict[str, Any]:
    """Run one bounded acceptance pass in the disposable candidate tree."""
    candidate = Path(root).resolve()
    if float(deadline_s) <= 0:
        raise AcceptanceError("deadline_s must be positive")
    if require_coverage:
        catalog.verify_coverage(candidate)
    digests = catalog.verify(candidate)
    argv = build_pytest_argv(str(python_bin), candidate, catalog)
    child_env = strip_child_env(dict(os.environ if env is None else env))
    child_env["PYTHONPATH"] = str(candidate)
    child_env["PYTHONDONTWRITEBYTECODE"] = "1"
    # Strip every transport credential name again explicitly: this runner
    # never holds or forwards repository authority.
    for name in list(child_env):
        upper = name.upper()
        if upper in {"SSH_AUTH_SOCK", "GH_TOKEN", "GITHUB_TOKEN"} or \
                upper.startswith("GITHUB_") or upper.startswith("GIT_SSH"):
            child_env.pop(name, None)
    log_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            prefix="a1-3-acceptance-", suffix=".log", delete=False,
            dir=str(candidate / "tmp") if (candidate / "tmp").is_dir()
            else tempfile.gettempdir(),
        ) as handle:
            log_path = Path(handle.name)
        result = run_bounded(
            argv,
            cwd=str(candidate),
            deadline_s=float(deadline_s),
            grace_s=min(float(grace_s), float(deadline_s) / 2),
            env=child_env,
            stdout_path=log_path,
        )
        output = log_path.read_bytes()[-65536:].decode("utf-8", "replace")
        rc = int(result["rc"])
        deadline_hit = bool(result["deadline_hit"])
        if rc == 0:
            first_fault = None
        elif deadline_hit:
            first_fault = {
                "stage": "acceptance_deadline",
                "error": "bounded acceptance deadline was reached",
            }
        else:
            first_fault = first_test_fault(output)
        return {
            "rc": rc,
            "verdict": "PASS" if rc == 0 else "FAIL",
            "entries": list(catalog.entries),
            "tree_sha256": _digests_digest(digests),
            "wall_s": float(result["wall_s"]),
            "deadline_hit": deadline_hit,
            "stdout_tail": output[-4096:],
            "first_fault": first_fault,
        }
    except ProcessDeadlineExceeded as exc:
        return {
            "rc": -1,
            "verdict": "FAIL",
            "entries": list(catalog.entries),
            "tree_sha256": _digests_digest(digests),
            "wall_s": float(deadline_s),
            "deadline_hit": True,
            "stdout_tail": "",
            "first_fault": {
                "stage": "acceptance_deadline",
                "error": sanitize_text(str(exc), MAX_FAILURE_BYTES),
            },
        }
    finally:
        if log_path is not None:
            try:
                log_path.unlink()
            except OSError:
                pass


def _digests_digest(digests: Mapping[str, str]) -> str:
    payload = json.dumps(dict(sorted(digests.items())), sort_keys=True,
                         separators=(",", ":")).encode()
    return _sha256(payload)


class CorrectionBudget:
    """Bounded corrective iteration: one first fault, ≤6 real corrections.

    An identical tree may not be retried blindly after a failure.  The
    caller must change the candidate tree (new tree digest) or stop.
    """

    def __init__(self, max_per_blocker: int = MAX_CORRECTIONS_PER_BLOCKER):
        if max_per_blocker < 1:
            raise AcceptanceError("max_per_blocker must be positive")
        self.max_per_blocker = int(max_per_blocker)
        self._attempts: dict[str, list[str]] = {}
        self.first_fault: dict[str, Any] | None = None

    def record(self, blocker: str, *, tree_sha256: str, fault: Any) -> bool:
        """Record one failed attempt; return True if another try is allowed."""
        if not isinstance(blocker, str) or not blocker:
            raise AcceptanceError("blocker must be a non-empty string")
        history = self._attempts.setdefault(blocker, [])
        history.append(str(tree_sha256))
        if self.first_fault is None and fault is not None:
            self.first_fault = dict(fault) if isinstance(fault, Mapping) else {
                "stage": blocker, "error": str(fault)[:MAX_FAILURE_BYTES]
            }
        return self.may_retry(blocker, tree_sha256)

    def may_retry(self, blocker: str, tree_sha256: str) -> bool:
        history = self._attempts.get(blocker, [])
        if len(history) >= self.max_per_blocker:
            return False
        if history and history[-1] == str(tree_sha256):
            return False  # identical blind retry
        return True

    def attempts(self, blocker: str) -> int:
        return len(self._attempts.get(blocker, []))


def discover_new_tests(root: str | Path) -> list[str]:
    """Sorted candidate-authored A1.3/A1.3b test paths (bounded, no symlinks)."""
    tests_dir = Path(root) / "tests"
    if not tests_dir.is_dir():
        raise AcceptanceError("candidate tests directory is missing")
    found: list[str] = []
    for pattern in ("test_a1_3_*.py", "test_a1_3b_*.py"):
        for path in sorted(tests_dir.glob(pattern)):
            if path.is_symlink() or not path.is_file():
                continue
            relpath = f"tests/{path.name}"
            if relpath not in found:
                found.append(relpath)
    found.sort()
    if len(found) > MAX_ENTRIES:
        raise AcceptanceError("too many A1.3/A1.3b test files")
    return found
