"""Smallest private GitHub transport: git over SSH, small JSON files only.

The control repository is a normal private git repository
(explicitly selected in operator configuration). Requests, claims, cancellations and reports are small JSON files
on a single ``control`` branch:

* ``requests/<job_id>.json``  — submitted externally (ChatGPT side)
* ``claims/<job_id>.json``     — written by the worker before execution
* ``reports/<job_id>.json``    — sanitized compact terminal reports
* ``cancels/<job_id>.json``    — controlled cancellation

The transport only ever fetches and pushes these files; it never executes
or interprets remote content, and it never touches a public repository.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from typing import Any

from .jobs import JOB_SCHEMA, validate_spec, JobSpecError
from .sanitize import sanitize_text

#: Default branch of the private control repository. The live grant pins
#: this explicitly; nothing here is derived from remote content.
CONTROL_BRANCH = "control"


class TransportError(RuntimeError):
    pass


class GitTransport:
    """A checked-out local clone of the private control repository."""

    def __init__(
        self,
        workdir: str | Path,
        remote: str,
        branch: str = CONTROL_BRANCH,
        *,
        timeout: float = 60.0,
    ):
        self.workdir = Path(workdir).absolute()
        self.remote = remote
        self.branch = branch
        self.timeout = float(timeout)
        if (not branch or branch.startswith('-') or subprocess.run(
                ['git', 'check-ref-format', f'refs/heads/{branch}'],
                capture_output=True, timeout=self.timeout).returncode):
            raise TransportError("invalid control branch")

    @staticmethod
    def _environment():
        # Do not let inherited repository/index/config overrides redirect Git.
        # SSH agent/transport environment remains a trusted host input.
        allowed = {'GIT_ALLOW_PROTOCOL', 'GIT_SSH', 'GIT_SSH_COMMAND',
                   'GIT_SSH_VARIANT', 'GIT_CONFIG_NOSYSTEM'}
        env = {k: v for k, v in os.environ.items()
               if not k.startswith('GIT_') or k in allowed}
        # Respect explicit closed-environment configuration in offline tests.
        for key in ('GIT_CONFIG_GLOBAL', 'GIT_CONFIG_SYSTEM'):
            if os.environ.get(key) == '/dev/null':
                env[key] = '/dev/null'
        return {**env, 'GIT_TERMINAL_PROMPT': '0', 'GIT_LITERAL_PATHSPECS': '1'}

    # -- git plumbing -----------------------------------------------------
    def _git(
        self, *args: str, check: bool = True, timeout: float | None = None
    ) -> subprocess.CompletedProcess:
        try:
            proc = subprocess.run(
                ("git", "-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false",
                 "-c", "core.fsmonitor=false", "-C", str(self.workdir), *args),
                capture_output=True,
                text=True,
                env=self._environment(),
                timeout=self.timeout if timeout is None else timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise TransportError(
                f"git {' '.join(args)} exceeded its bounded timeout"
            ) from exc
        if check and proc.returncode != 0:
            raise TransportError(
                f"git {' '.join(args)} failed rc={proc.returncode}: "
                f"{proc.stderr.strip()[:400]}"
            )
        return proc

    def _verify_root(self) -> None:
        if (self.workdir.resolve() != self.workdir or not self.workdir.is_dir()
                or (self.workdir / '.git').is_symlink()
                or not (self.workdir / '.git').is_dir()):
            raise TransportError("control checkout must be a dedicated nonsymlinked clone")
        for args, expected in [(('rev-parse', '--show-toplevel'), self.workdir),
                               (('rev-parse', '--absolute-git-dir'), self.workdir / '.git'),
                               (('rev-parse', '--path-format=absolute', '--git-common-dir'), self.workdir / '.git')]:
            if Path(self._git(*args).stdout.strip()) != expected:
                raise TransportError("control checkout root/Git metadata mismatch")

    def ensure_clone(self) -> None:
        """Clone into an empty dedicated root; verify before local config writes."""
        if self.workdir.resolve() != self.workdir:
            raise TransportError("symlinked control checkout root")
        if not (self.workdir / '.git').exists():
            if self.workdir.exists() and (not self.workdir.is_dir() or any(self.workdir.iterdir())):
                raise TransportError("control checkout root is not empty")
            self.workdir.parent.mkdir(parents=True, exist_ok=True)
            try:
                subprocess.run(
                    ('git', '-c', 'core.hooksPath=/dev/null', 'clone', '--no-hardlinks', '--branch', self.branch,
                     '--', self.remote, str(self.workdir)),
                    capture_output=True, text=True, check=True, timeout=self.timeout,
                    env=self._environment())
            except (subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
                raise TransportError("bounded control clone failed") from exc
        self.verify_checkout()
        self._git('config', '--local', 'user.name', 'nrg-control-worker')
        self._git('config', '--local', 'user.email', 'nrg-control-worker@nrg-lab.local')

    def sync(self) -> None:
        """Fetch only the pinned branch; reject ahead/diverged or rewound state."""
        self.verify_checkout()
        target = f'refs/remotes/origin/{self.branch}'
        self._git('fetch', '--no-tags', 'origin', f'refs/heads/{self.branch}:{target}')
        remote_head = self._git('rev-parse', target).stdout.strip()
        if self._git('merge-base', '--is-ancestor', 'HEAD', remote_head, check=False).returncode:
            raise TransportError("control checkout is ahead of or diverged from fetched remote")
        self._git('merge', '--ff-only', '--no-autostash', '--no-overwrite-ignore', remote_head)
        self.verify_checkout()
        if self.head() != remote_head:
            raise TransportError("control checkout not synchronized with fetched remote")

    def verify_checkout(self) -> None:
        """Check actual root, effective fetch/push URLs, branch and clean tree."""
        self._verify_root()
        for args in [('remote', 'get-url', '--all', 'origin'),
                     ('remote', 'get-url', '--push', '--all', 'origin')]:
            if self._git(*args).stdout.splitlines() != [self.remote]:
                raise TransportError("control checkout origin fetch/push destination mismatch")
        mirror = self._git('config', '--bool', '--get', 'remote.origin.mirror', check=False)
        if mirror.returncode not in (0, 1) or mirror.stdout.strip() == 'true':
            raise TransportError("control checkout mirror push refused")
        branch = self._git('rev-parse', '--abbrev-ref', 'HEAD').stdout.strip()
        if branch != self.branch:
            raise TransportError(f"control checkout is on {branch!r}, expected {self.branch!r}")
        if self._git('status', '--porcelain', '--untracked-files=all').stdout.strip():
            raise TransportError("control checkout has uncommitted changes")

    def head(self) -> str:
        return self._git("rev-parse", "HEAD").stdout.strip()

    def request_bytes(self, job_id: str) -> bytes:
        return (self.workdir / "requests" / f"{job_id}.json").read_bytes()

    # -- nested immutable files (A1.2b attempt paths) ----------------------
    def _safe_worktree_path(self, relpath: str) -> Path:
        rel = self._check_relpath(relpath)
        current = self.workdir
        for part in rel.parts[:-1]:
            current = current / part
            if current.is_symlink():
                raise TransportError(
                    f"symlinked parent rejected: {relpath!r}"
                )
        path = self.workdir / rel
        if path.is_symlink():
            raise TransportError(f"symlinked file rejected: {relpath!r}")
        return path

    def read_worktree_bytes(self, relpath: str) -> bytes | None:
        try:
            path = self._safe_worktree_path(relpath)
            return path.read_bytes()
        except (OSError, TransportError):
            return None

    def remote_bytes(self, relpath: str) -> bytes | None:
        """Read exact blob bytes from the fetched tracking ref, never local fallback."""
        rel = self._check_relpath(relpath)
        ref = self._git('rev-parse', '--verify', f'refs/remotes/origin/{self.branch}').stdout.strip()
        entry = self._git('ls-tree', ref, '--', str(rel)).stdout.strip()
        if not entry:
            return None
        if not entry.startswith(('100644 blob ', '100755 blob ')):
            raise TransportError('remote publication path is not a regular blob')
        try:
            proc = subprocess.run(('git', '-C', str(self.workdir), 'cat-file', 'blob', f'{ref}:{rel}'),
                capture_output=True, env=self._environment(), timeout=self.timeout)
        except subprocess.TimeoutExpired as exc:
            raise TransportError('remote blob readback timed out') from exc
        if proc.returncode:
            raise TransportError('remote blob readback failed')
        return proc.stdout

    def _check_relpath(self, relpath: str) -> Path:
        rel = Path(relpath)
        if (rel.is_absolute() or not rel.parts or rel.as_posix() != relpath
                or any(part.lower() in ('.git', '..', '.') for part in rel.parts)
                or '\\' in relpath or any(ord(c) < 32 for c in relpath)):
            raise TransportError(f"refusing path escape: {relpath!r}")
        return rel

    def publish_bytes(self, relpath: str, data: bytes, message: str) -> str:
        """Publish exactly one new blob atop a freshly confirmed remote head.

        A lost push response is success only after fresh remote readback.
        On uncertainty retain evidence and refuse; never push unrelated history.
        Same-user concurrent manipulation is not a security boundary.
        """
        rel = self._check_relpath(relpath)
        self.sync()
        pre_head = self.head()
        existing = self.remote_bytes(relpath)
        path = self._safe_worktree_path(relpath)
        if existing is not None:
            if existing != data or not path.is_file() or path.read_bytes() != data:
                raise TransportError(f"refusing to overwrite {relpath!r}")
            return pre_head
        if path.exists():
            raise TransportError(f"refusing to overwrite {relpath!r}")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('xb') as handle:
            handle.write(data)
        self._git('add', '--', str(rel))
        self._git('commit', '-m', message, '--', str(rel))
        commit = self.head()
        parents = self._git('rev-list', '--parents', '-n', '1', commit).stdout.split()
        changes = self._git('diff-tree', '--no-commit-id', '--name-status', '-r', commit).stdout.splitlines()
        if parents != [commit, pre_head] or changes != [f'A\t{rel}']:
            raise TransportError('publication commit is not the exact single-path addition')
        # Read the committed bytes, not just the working file (filters/hooks).
        proc = subprocess.run(('git', '-C', str(self.workdir), 'cat-file', 'blob', f'{commit}:{rel}'),
                              capture_output=True, env=self._environment(), timeout=self.timeout)
        if proc.returncode or proc.stdout != data:
            raise TransportError('publication commit blob mismatch')
        self.verify_checkout()
        if self.head() != commit:
            raise TransportError('publication head changed before push')
        try:
            push = self._git('push', '--no-follow-tags', '--recurse-submodules=no', 'origin',
                             f'{commit}:refs/heads/{self.branch}', check=False)
            ok = push.returncode == 0
        except TransportError:
            ok = False
        if not ok:
            # Roll back only our verified, clean one-file commit; no reset of
            # an unknown/ahead checkout. The remote may already hold it.
            self.verify_checkout()
            if self.head() != commit:
                raise TransportError('publication outcome uncertain; local head changed')
            self._git('reset', '--keep', pre_head)
        self.sync()  # If this fails, no stale tracking or worktree fallback.
        if self.remote_bytes(relpath) == data:
            return self.head()
        raise TransportError(f"publication not confirmed remotely for {relpath!r}")

    # -- request discovery -------------------------------------------------
    def fetch_requests(self) -> list[dict[str, Any]]:
        """Return every request file as {path, spec, error}.

        Structurally valid requests carry ``spec``; malformed ones carry
        ``error`` so the cycle can publish a rejection report instead of
        silently dropping them. Nothing malformed is ever executed.
        """
        requests_dir = self.workdir / "requests"
        out: list[dict[str, Any]] = []
        if not requests_dir.is_dir():
            return out
        for path in sorted(requests_dir.glob("*.json")):
            entry: dict[str, Any] = {"path": str(path)}
            raw = None
            try:
                data = path.read_bytes()
                # The hash and the parse below use the exact same bytes, so
                # the ledger's request_sha256 identifies the parsed spec.
                entry["raw_sha256"] = hashlib.sha256(data).hexdigest()
                raw = json.loads(data)
                if not isinstance(raw, dict):
                    raise JobSpecError("request must be a JSON object")
                entry["spec"] = validate_spec(raw)
            except (OSError, json.JSONDecodeError, JobSpecError, ValueError) as exc:
                entry["error"] = f"{type(exc).__name__}: {exc}"[:300]
                if isinstance(raw, dict) and isinstance(raw.get("job_id"), str):
                    entry["job_id"] = raw["job_id"]
                else:
                    entry["job_id"] = "malformed-" + hashlib.sha256(
                        path.name.encode()
                    ).hexdigest()[:12]
            out.append(entry)
        return out

    # -- publishing ---------------------------------------------------------
    def _publish(self, subdir: str, name: str, payload: dict[str, Any]) -> None:
        data = (json.dumps(payload, indent=1, sort_keys=True) + "\n").encode('utf-8')
        self.publish_bytes(f'{subdir}/{name}', data, f'{subdir}: {name}')

    def publish_file(self, relpath: str, text: str, *, max_bytes: int = 16_384) -> None:
        rel = self._check_relpath(relpath)
        if len(rel.parts) != 1:
            raise TransportError(f"refusing to publish outside root: {relpath!r}")
        self.publish_bytes(relpath, sanitize_text(text, max_bytes).encode('utf-8'), f'publish: {relpath}')

    def publish_claim(self, spec: dict[str, Any], worker_id: str) -> None:
        self._publish(
            "claims",
            f"{spec['job_id']}.json",
            {
                "job_id": spec["job_id"],
                "claimed_by": worker_id,
                "spec_sha256": _sha256_file(
                    self.workdir / "requests" / f"{spec['job_id']}.json"
                ),
            },
        )

    def publish_report(self, report: dict[str, Any]) -> None:
        self._publish("reports", f"{report['job_id']}.json", report)

    def fetch_cancels(self) -> list[str]:
        cancels_dir = self.workdir / "cancels"
        if not cancels_dir.is_dir():
            return []
        out = []
        for path in sorted(cancels_dir.glob("*.json")):
            try:
                with open(path, encoding="utf-8") as fh:
                    payload = json.load(fh)
                job_id = payload["job_id"]
                if isinstance(job_id, str) and job_id:
                    out.append(job_id)
            except (OSError, json.JSONDecodeError, KeyError):
                continue
        return out


def _sha256_file(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()
