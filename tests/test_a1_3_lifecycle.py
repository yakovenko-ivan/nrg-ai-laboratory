"""A1.3 WP2: fresh-grant install and reusable lifecycle dispatch."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import time
from pathlib import Path

import pytest

from nrg_control import lifecycle
from nrg_control import pr_authority
from nrg_control import supervisor as sup


def _dev_grant() -> dict:
    now = time.time()
    return {
        "schema": sup.DEV_GRANT_SCHEMA,
        "attempt": sup.DEV_ATTEMPT,
        "grant_id": "a1-2c-supervisor-v1-test0001",
        "issued_at": now - 10,
        "expires_at": now + 3600,
        "baseline": "a" * 40,
        "max_remote_jobs": 2,
        "model": sup.DEV_MODEL,
        "thinking": sup.DEV_THINKING,
        "control_repo": "git@example.invalid:nrg/control.git",
        "control_branch": "main",
        "manifest_path": sup.DEV_MANIFEST_PATH,
        "test_catalog": dict(sup.DEV_TEST_CATALOG),
        "allowed_edit_roots": list(sup.DEV_ALLOWED_EDIT_ROOTS),
        "github_principal_id": pr_authority.identity().principal_id,
        "github_repository_id": pr_authority.identity().repository_id,
        "challenge": "challenge-0001-abcdef",
        "max_report_bytes": sup.DEV_MAX_REPORT_BYTES,
        "max_job_age_seconds": 3600,
    }


def _write_grant(tmp_path: Path, data: dict | None = None) -> tuple[Path, str]:
    raw = json.dumps(data or _dev_grant(), sort_keys=True).encode()
    path = tmp_path / "grant.json"
    path.write_bytes(raw)
    return path, hashlib.sha256(raw).hexdigest()


def test_install_fresh_grant_verifies_hash_and_is_read_only(tmp_path):
    path, digest = _write_grant(tmp_path)
    state = tmp_path / "state"
    receipt = lifecycle.install_fresh_grant(path, state, digest)
    assert receipt["schema"] == sup.DEV_GRANT_SCHEMA
    assert receipt["source_sha256"] == digest
    installed = Path(receipt["path"])
    assert installed.is_file()
    assert not (installed.stat().st_mode & 0o222)
    assert hashlib.sha256(installed.read_bytes()).hexdigest() == receipt["sha256"]


def test_install_refuses_wrong_digest_and_existing_history(tmp_path):
    path, digest = _write_grant(tmp_path)
    state = tmp_path / "state"
    with pytest.raises(lifecycle.LifecycleError, match="sha256"):
        lifecycle.install_fresh_grant(path, state, "0" * 64)
    receipt = lifecycle.install_fresh_grant(path, state, digest)
    with pytest.raises(sup.SupervisorError, match="commissioned|history"):
        lifecycle.install_fresh_grant(path, state, digest)
    assert Path(receipt["path"]).exists()


def test_install_rejects_fifo_oversize_nonobject_and_symlink(tmp_path):
    state = tmp_path / "state"
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    started = time.monotonic()
    with pytest.raises(lifecycle.LifecycleError, match="regular file"):
        lifecycle.install_fresh_grant(fifo, state, "0" * 64)
    assert time.monotonic() - started < 2.0

    oversized = tmp_path / "big.json"
    oversized.write_bytes(b" " * (lifecycle.MAX_GRANT_BYTES + 1))
    with pytest.raises(lifecycle.LifecycleError, match="size"):
        lifecycle.install_fresh_grant(
            oversized, state, hashlib.sha256(oversized.read_bytes()).hexdigest()
        )

    listing = tmp_path / "list.json"
    listing.write_bytes(b"[]")
    with pytest.raises(lifecycle.LifecycleError, match="object"):
        lifecycle.install_fresh_grant(
            listing, state, hashlib.sha256(b"[]").hexdigest()
        )

    target, digest = _write_grant(tmp_path)
    link = tmp_path / "link.json"
    link.symlink_to(target)
    with pytest.raises(lifecycle.LifecycleError):
        lifecycle.install_fresh_grant(link, state, digest)


def test_install_rejects_unknown_schema(tmp_path):
    payload = {"schema": "made-up/1", "grant_id": "x"}
    raw = json.dumps(payload).encode()
    path = tmp_path / "grant.json"
    path.write_bytes(raw)
    with pytest.raises(lifecycle.LifecycleError, match="schema"):
        lifecycle.install_fresh_grant(
            path, tmp_path / "state", hashlib.sha256(raw).hexdigest()
        )


def test_lifecycle_dispatch_is_closed_and_delegates(tmp_path):
    calls: dict[str, object] = {}

    def status(state_root):
        calls["status"] = state_root
        return {"status": "absent"}

    def stop(state_root, *, timeout):
        calls["stop"] = (state_root, timeout)
        return {"status": "stopped"}

    def recover(**kwargs):
        calls["recover"] = kwargs
        return {"verdict": "SUPERVISOR_STOP"}

    def revoke(state_root):
        calls["revoke"] = state_root
        return {"revoked": True}

    def start(**kwargs):
        calls["start"] = kwargs
        return {"verdict": "REMOTE_DEVELOPMENT_REPORTED"}

    service = lifecycle.Lifecycle(
        status_fn=status, stop_fn=stop, recover_fn=recover,
        revoke_fn=revoke, start_fn=start,
    )
    assert service.status(state_root=tmp_path)["result"]["status"] == "absent"
    service.stop(state_root=tmp_path, timeout=3)
    service.revoke(state_root=tmp_path)
    service.recover(state_root=tmp_path, grant_path="g")
    service.start(state_root=tmp_path, grant_path="g")
    assert calls["stop"] == (tmp_path, 3.0)
    assert calls["revoke"] == tmp_path
    assert calls["recover"] == {"state_root": tmp_path, "grant_path": "g"}
    assert calls["start"] == {"state_root": tmp_path, "grant_path": "g"}
    with pytest.raises(lifecycle.LifecycleError):
        service.run("shell", state_root=tmp_path)
    with pytest.raises(lifecycle.LifecycleError):
        service.run("unknown", state_root=tmp_path)


def test_future_service_commands_are_documented_and_never_run():
    commands = lifecycle.future_service_commands()
    flat = [" ".join(item) for item in commands]
    assert any("install" in item for item in flat)
    assert any("status" in item for item in flat)
    assert any("recover" in item for item in flat)
    assert not any("git push" in item for item in flat)


def test_lifecycle_acceptance_gate_uses_frozen_git_baseline(tmp_path):
    import subprocess
    import sys

    root = tmp_path / "candidate"
    (root / "tests").mkdir(parents=True)
    (root / ".venv").symlink_to(Path(sys.executable).parents[1])
    protected = root / "tests" / "test_a1_3_protected.py"
    protected.write_text("def test_protected():\n    assert True\n")
    env = {"PATH": "/usr/bin:/bin", "GIT_AUTHOR_NAME": "t",
           "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
           "HOME": str(tmp_path)}
    for args in (("init", "-q", "-b", "main"), ("add", "-A"),
                 ("commit", "-qm", "base")):
        assert subprocess.run(("git", *args), cwd=root, env=env,
                              capture_output=True).returncode == 0
    base = subprocess.run(("git", "rev-parse", "HEAD"), cwd=root, env=env,
                          capture_output=True, text=True).stdout.strip()
    from nrg_control import acceptance as acc
    baseline = acc.protected_baseline_from_git(
        root, base, ["tests/test_a1_3_protected.py"]
    )
    catalog = acc.AcceptanceCatalog(
        ["tests/test_a1_3_protected.py"], baseline=baseline
    )
    catalog_path = tmp_path / "catalog.json"
    import json
    catalog_path.write_text(json.dumps(catalog.to_document()))
    digest = hashlib.sha256(catalog_path.read_bytes()).hexdigest()
    result = lifecycle.run_acceptance_gate(
        root=root,
        catalog_path=catalog_path,
        base_commit=base,
        protected_paths=["tests/test_a1_3_protected.py"],
        expected_catalog_sha256=digest,
        deadline_s=60,
    )
    assert result["verdict"] == "PASS", result
    protected.write_text("def test_protected():\n    pass\n")
    with pytest.raises(acc.AcceptanceError, match="changed"):
        lifecycle.run_acceptance_gate(
            root=root,
            catalog_path=catalog_path,
            base_commit=base,
            protected_paths=["tests/test_a1_3_protected.py"],
            expected_catalog_sha256=digest,
            deadline_s=60,
        )
