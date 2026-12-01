"""A1.3 WP2: source-only export and independent readback (local fixture)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from nrg_control import export as ex


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args], cwd=str(repo), capture_output=True, text=True,
        env={"PATH": "/usr/bin:/bin", "GIT_AUTHOR_NAME": "t",
             "GIT_AUTHOR_EMAIL": "t@example.invalid",
             "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid",
             "HOME": str(repo.parent)},
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout.strip()


def _repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "repo"
    (repo / "nrg_control").mkdir(parents=True)
    (repo / "docs").mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "nrg_control" / "a.py").write_text("VALUE = 1\n")
    (repo / "docs" / "guide.md").write_text("guide\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    base = _git(repo, "rev-parse", "HEAD")
    return repo, base


def test_export_is_source_only_and_readback_passes(tmp_path):
    repo, base = _repo(tmp_path)
    (repo / "nrg_control" / "a.py").write_text("VALUE = 2\n")
    (repo / "docs" / "guide.md").write_text("guide v2\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "candidate")
    head = _git(repo, "rev-parse", "HEAD")
    dest = tmp_path / "out" / "export-1"
    result = ex.build_export(
        repo=repo, base_commit=base, head_commit=head, dest=dest,
        allowed_parents=[tmp_path / "out"],
        allowlist=("nrg_control/", "docs/"),
    )
    assert result["readback"]["verdict"] == "PASS", result
    assert result["file_count"] == 2
    document = json.loads((dest / ex.MANIFEST_NAME).read_text())
    assert document["push_authorized"] is False
    assert document["transport"] == "NONE_LOCAL_ONLY"
    assert (dest / ex.DIFF_NAME).read_text().count("VALUE = 2") == 1


def test_export_refuses_changes_outside_allowlist(tmp_path):
    repo, base = _repo(tmp_path)
    (repo / "nrg_control" / "a.py").write_text("VALUE = 3\n")
    (repo / "README.md").write_text("outside\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "outside")
    head = _git(repo, "rev-parse", "HEAD")
    with pytest.raises(ex.ExportError, match="outside the source allowlist"):
        ex.build_export(
            repo=repo, base_commit=base, head_commit=head,
            dest=tmp_path / "out" / "x",
            allowed_parents=[tmp_path / "out"],
            allowlist=("nrg_control/",),
        )


def test_export_refuses_credentials_and_science_artifacts(tmp_path):
    repo, base = _repo(tmp_path)
    (repo / "nrg_control" / ".env").write_text("GITHUB_TOKEN=leak\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "credential")
    head = _git(repo, "rev-parse", "HEAD")
    with pytest.raises(ex.ExportError, match="credential|denied"):
        ex.build_export(
            repo=repo, base_commit=base, head_commit=head,
            dest=tmp_path / "out" / "y",
            allowed_parents=[tmp_path / "out"],
            allowlist=("nrg_control/",),
        )


def test_export_requires_allowed_destination_and_no_overwrite(tmp_path):
    repo, base = _repo(tmp_path)
    (repo / "nrg_control" / "a.py").write_text("VALUE = 4\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "change")
    head = _git(repo, "rev-parse", "HEAD")
    with pytest.raises(ex.ExportError, match="allowed parents"):
        ex.build_export(
            repo=repo, base_commit=base, head_commit=head,
            dest=tmp_path / "elsewhere" / "z",
            allowed_parents=[tmp_path / "out"],
            allowlist=("nrg_control/",),
        )
    dest = tmp_path / "out" / "once"
    ex.build_export(
        repo=repo, base_commit=base, head_commit=head, dest=dest,
        allowed_parents=[tmp_path / "out"], allowlist=("nrg_control/",),
    )
    with pytest.raises(ex.ExportError, match="already exists"):
        ex.build_export(
            repo=repo, base_commit=base, head_commit=head, dest=dest,
            allowed_parents=[tmp_path / "out"], allowlist=("nrg_control/",),
        )


def test_readback_detects_tampering(tmp_path):
    repo, base = _repo(tmp_path)
    (repo / "nrg_control" / "a.py").write_text("VALUE = 5\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "change")
    head = _git(repo, "rev-parse", "HEAD")
    dest = tmp_path / "out" / "tamper"
    ex.build_export(
        repo=repo, base_commit=base, head_commit=head, dest=dest,
        allowed_parents=[tmp_path / "out"], allowlist=("nrg_control/",),
    )
    (dest / ex.DIFF_NAME).write_bytes(b"tampered")
    assert ex.verify_export(dest)["verdict"] == "FAIL"


def test_git_child_environment_strips_transport_credentials(tmp_path, monkeypatch):
    from types import SimpleNamespace

    captured = {}

    def fake_run(argv, **kwargs):
        captured["env"] = kwargs.get("env", {})
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(ex.subprocess, "run", fake_run)
    monkeypatch.setenv("GITHUB_TOKEN", "leak")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/agent")
    monkeypatch.setenv("GIT_SSH_COMMAND", "evil")
    ex._git(Path("/tmp"), "status")
    assert "GITHUB_TOKEN" not in captured["env"]
    assert "SSH_AUTH_SOCK" not in captured["env"]
    assert "GIT_SSH_COMMAND" not in captured["env"]
    assert captured["env"]["GIT_TERMINAL_PROMPT"] == "0"
