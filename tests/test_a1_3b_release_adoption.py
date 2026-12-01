"""A1.3b: reviewed release manifest and science release adoption fixtures."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest

from nrg_control import releases as rel
from nrg_control import workspaces as ws


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _workspace_entry(root: Path, lane: str, workspace_id: str,
                     release_id: str | None = None,
                     lab_commit: str = "c" * 40) -> dict:
    source = root / "source"
    (source / ".git").mkdir(parents=True)
    venv = root / ".venv" / "bin" / "python"
    venv.parent.mkdir(parents=True)
    venv.write_text("#!/bin/sh\nexit 0\n")
    venv.chmod(0o755)
    for name in ("runtime", "state"):
        (root / name).mkdir()
    entry = {
        "workspace_id": workspace_id,
        "lane": lane,
        "root": str(root),
        "source_root": str(source),
        "git_dir": str(source / ".git"),
        "venv_python": str(venv),
        "runtime_root": str(root / "runtime"),
        "state_root": str(root / "state"),
        "profile": lane,
        "tool_policy_sha256": "a" * 64,
        "nrg_commit": "d" * 40,
        "nrg_build_sha256": "e" * 64,
    }
    if lane == "science":
        entry["release_id"] = release_id
        entry["release_store_root"] = str(root / "release-store")
        entry["lab_commit"] = lab_commit
    return entry


def make_registry(tmp_path: Path, release_id: str = "rel-one",
                  lab_commit: str = "c" * 40) -> ws.WorkspaceRegistry:
    document = {
        "schema": ws.REGISTRY_SCHEMA,
        "registry_id": "local-two-lane",
        "development_root": str(tmp_path / "development-root"),
        "workspaces": [
            _workspace_entry(
                tmp_path / "development-root" / "dev", "development", "development"
            ),
            _workspace_entry(
                tmp_path / "science-root" / "sci", "science", "science",
                release_id, lab_commit,
            ),
        ],
    }
    return ws.WorkspaceRegistry(document)


def make_repo(tmp_path: Path, name: str = "source") -> tuple[Path, str]:
    repo = tmp_path / name
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "test@example.invalid"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    tests = repo / "tests"
    tests.mkdir()
    (tests / "test_smoke.py").write_text("def test_smoke():\n    assert True\n")
    release = repo / "release"
    release.mkdir()
    (release / "environment.lock").write_text("python==3.12.3\n")
    (release / "policy.json").write_text('{"schema":"policy"}\n')
    (release / "tool_policy.json").write_text('{"schema":"tools"}\n')
    (release / "source_manifest.json").write_text('{"schema":"custody"}\n')
    (repo / "README.md").write_text("release fixture\n")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "release one"], check=True)
    commit = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        capture_output=True, check=True,
    ).stdout.decode().strip()
    return repo, commit


def make_manifest(repo: Path, commit: str, release_id: str = "rel-one",
                  **overrides) -> rel.ReleaseManifest:
    test_path = repo / "tests" / "test_smoke.py"
    document = {
        "schema": rel.RELEASE_SCHEMA,
        "release_id": release_id,
        "lab_commit": commit,
        "nrg_commit": "d" * 40,
        "nrg_build_sha256": "e" * 64,
        "mechanism_sha256": "1" * 64,
        "config_sha256": "2" * 64,
        "environment_lock_sha256": "3" * 64,
        "policy_schema": "nrg-a1-role-policy-1",
        "tool_schema": "nrg-a1-tool-policy-1",
        "mission_types": ["nrg-mission/1"],
        "tests": [{"path": "tests/test_smoke.py",
                   "sha256": _sha(test_path.read_bytes())}],
        "artifacts": [
            {"path": "release/environment.lock",
             "sha256": _sha((repo / "release" / "environment.lock").read_bytes()),
             "role": "environment_lock"},
            {"path": "release/policy.json",
             "sha256": _sha((repo / "release" / "policy.json").read_bytes()),
             "role": "policy"},
            {"path": "release/tool_policy.json",
             "sha256": _sha((repo / "release" / "tool_policy.json").read_bytes()),
             "role": "tool_policy"},
            {"path": "release/source_manifest.json",
             "sha256": _sha((repo / "release" / "source_manifest.json").read_bytes()),
             "role": "source_custody_manifest"},
        ],
        "review": {
            "evidence_sha256": "4" * 64,
            "verdict": "PASS",
            "reviewer": "nrg-architect",
        },
        "migration": {"from_release_id": None, "steps": ["no data migration"]},
        "rollback": {"to_release_id": None, "steps": ["reselect previous"]},
        "source_custody": {
            "source_manifest_sha256": "5" * 64,
            "source_bundle_sha256": "6" * 64,
        },
    }
    document.update(overrides)
    return rel.ReleaseManifest.from_document(document)


def make_approval(manifest: rel.ReleaseManifest) -> rel.ReleaseApproval:
    return rel.ReleaseApproval.from_document({
        "schema": rel.APPROVAL_SCHEMA,
        "release_id": manifest.release_id,
        "manifest_sha256": manifest.source_sha256,
        "approved_by": "operator",
        "approved_at": 1.0,
        "scope": "science_release_adoption",
    })


def clone_fn(source: Path, destination: Path, commit: str) -> None:
    subprocess.run(
        ["git", "clone", "--no-hardlinks", "--no-checkout",
         str(source), str(destination)],
        check=True, capture_output=True,
    )
    subprocess.run(
        ["git", "-C", str(destination), "checkout", "--detach", commit],
        check=True, capture_output=True,
    )


def venv_fn(destination: Path) -> Path:
    bin_dir = destination / "bin"
    bin_dir.mkdir(parents=True)
    python = bin_dir / "python"
    python.write_text(
        "#!/bin/sh\nprintf '%s\\n' " + repr(str(destination)).replace("'", '"') + "\n"
    )
    python.chmod(0o755)
    return python


def gate_pass(staged) -> dict:
    return {"verdict": "PASS", "head": rel.verify_source_identity(
        staged["source_root"], rel.ReleaseManifest.from_document(
            json.loads((Path(staged["source_root"]).parent / "manifest.json").read_text())
        ).lab_commit,
    )["head"]} if (Path(staged["source_root"]).parent / "manifest.json").exists() else {
        "verdict": "PASS"
    }


def test_release_manifest_validation_and_digest_pin(tmp_path):
    repo, commit = make_repo(tmp_path)
    manifest = make_manifest(repo, commit)
    assert manifest.release_id == "rel-one"
    assert manifest.compatible("nrg-mission/1")
    assert not manifest.compatible("nrg-mission/1", nrg_commit="f" * 40)
    path = tmp_path / "manifest.json"
    path.write_bytes(rel._canonical(manifest.to_document()))
    loaded = rel.ReleaseManifest.load(path, expected_sha256=_sha(path.read_bytes()))
    assert loaded.lab_commit == commit
    with pytest.raises(rel.ReleaseError, match="sha256"):
        rel.ReleaseManifest.load(path, expected_sha256="0" * 64)
    broken = manifest.to_document()
    broken["lab_commit"] = "short"
    with pytest.raises(rel.ReleaseError, match="lab_commit"):
        rel.ReleaseManifest.from_document(broken)


def test_adoption_stages_independent_clone_and_rolls_back(tmp_path):
    repo, commit = make_repo(tmp_path)
    manifest = make_manifest(repo, commit)
    approval = make_approval(manifest)
    registry = make_registry(tmp_path, lab_commit=commit)
    science = registry.by_lane("science")
    store = science.release_store_root
    result = rel.adopt_release(
        store_root=store,
        manifest=manifest,
        approval=approval,
        workspace=science,
        source_root=repo,
        quiescent=True,
        smoke_gate=lambda staged: {"verdict": "PASS"},
        clone_fn=clone_fn,
        venv_fn=venv_fn,
    )
    assert result["verdict"] == "ADOPTED"
    assert result["release_id"] == "rel-one"
    current = rel.release_status(store)["current"]
    assert current["release_id"] == "rel-one"
    staged_source = Path(result["staged"]["source_root"])
    assert staged_source != repo
    assert (staged_source / ".git").is_dir()
    assert rel.verify_source_identity(staged_source, commit)["clean"] is True

    # A second release can be adopted, then rolled back without deleting it.
    (repo / "README.md").write_text("release two\n")
    (repo / "tests" / "test_smoke.py").write_text(
        "def test_smoke():\n    assert True\n"
    )
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "release two"], check=True)
    commit_two = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        capture_output=True, check=True,
    ).stdout.decode().strip()
    manifest_two = make_manifest(repo, commit_two, release_id="rel-two")
    science_two = ws.Workspace.from_document({
        **science.to_document(),
        "release_id": "rel-two",
        "lab_commit": commit_two,
    })
    second = rel.adopt_release(
        store_root=store,
        manifest=manifest_two,
        approval=make_approval(manifest_two),
        workspace=science_two,
        source_root=repo,
        quiescent=True,
        smoke_gate=lambda staged: {"verdict": "PASS"},
        clone_fn=clone_fn,
        venv_fn=venv_fn,
    )
    assert second["release_id"] == "rel-two"
    assert rel.release_status(store)["current"]["release_id"] == "rel-two"
    rolled = rel.rollback_release(
        store_root=store, release_id="rel-one", workspace=science,
        quiescent=True,
    )
    assert rolled["verdict"] == "ROLLED_BACK"
    assert rel.release_status(store)["current"]["release_id"] == "rel-one"
    assert rel.release_status(store)["installed"]


def test_failed_gate_and_active_science_leave_current_unchanged(tmp_path):
    repo, commit = make_repo(tmp_path)
    manifest = make_manifest(repo, commit)
    registry = make_registry(tmp_path, lab_commit=commit)
    science = registry.by_lane("science")
    store = science.release_store_root
    rel.adopt_release(
        store_root=store, manifest=manifest, approval=make_approval(manifest),
        workspace=science, source_root=repo, quiescent=True,
        smoke_gate=lambda staged: {"verdict": "PASS"},
        clone_fn=clone_fn, venv_fn=venv_fn,
    )
    before = rel.release_status(store)["current"]
    failed_manifest = make_manifest(
        repo, commit, release_id="rel-failed",
        source_custody={
            "source_manifest_sha256": "7" * 64,
            "source_bundle_sha256": "8" * 64,
        },
    )
    failed_view = ws.Workspace.from_document({
        **science.to_document(), "release_id": "rel-failed",
    })
    with pytest.raises(rel.AdoptionRefused, match="smoke gate"):
        rel.adopt_release(
            store_root=store, manifest=failed_manifest,
            approval=make_approval(failed_manifest), workspace=failed_view,
            source_root=repo, quiescent=True,
            smoke_gate=lambda staged: {"verdict": "FAIL"},
            clone_fn=clone_fn, venv_fn=venv_fn,
        )
    assert rel.release_status(store)["current"] == before
    assert list((store / "failed").iterdir())
    with pytest.raises(rel.AdoptionRefused, match="quiescent"):
        rel.adopt_release(
            store_root=store, manifest=failed_manifest,
            approval=make_approval(failed_manifest), workspace=failed_view,
            source_root=repo, quiescent=False,
            smoke_gate=lambda staged: {"verdict": "PASS"},
            clone_fn=clone_fn, venv_fn=venv_fn,
        )
    assert rel.release_status(store)["current"] == before


def test_adoption_refuses_wrong_lane_bad_approval_and_incompatible_pins(tmp_path):
    repo, commit = make_repo(tmp_path)
    manifest = make_manifest(repo, commit)
    registry = make_registry(tmp_path, lab_commit=commit)
    science = registry.by_lane("science")
    development = registry.by_lane("development")
    store = science.release_store_root
    with pytest.raises(rel.AdoptionRefused, match="science-lane"):
        rel.adopt_release(
            store_root=store, manifest=manifest, approval=make_approval(manifest),
            workspace=development, source_root=repo, quiescent=True,
            smoke_gate=lambda staged: {"verdict": "PASS"},
            clone_fn=clone_fn, venv_fn=venv_fn,
        )
    bad = rel.ReleaseApproval.from_document({
        "schema": rel.APPROVAL_SCHEMA,
        "release_id": "rel-other",
        "manifest_sha256": manifest.source_sha256,
        "approved_by": "operator",
        "approved_at": 1.0,
        "scope": "science_release_adoption",
    })
    with pytest.raises(rel.AdoptionRefused, match="approval"):
        rel.adopt_release(
            store_root=store, manifest=manifest, approval=bad,
            workspace=science, source_root=repo, quiescent=True,
            smoke_gate=lambda staged: {"verdict": "PASS"},
            clone_fn=clone_fn, venv_fn=venv_fn,
        )
    wrong_artifact = make_manifest(
        repo, commit, release_id="rel-bad-artifact",
        artifacts=[
            {"path": "release/environment.lock", "sha256": "0" * 64,
             "role": "environment_lock"},
            {"path": "release/policy.json",
             "sha256": _sha((repo / "release" / "policy.json").read_bytes()),
             "role": "policy"},
            {"path": "release/tool_policy.json",
             "sha256": _sha((repo / "release" / "tool_policy.json").read_bytes()),
             "role": "tool_policy"},
            {"path": "release/source_manifest.json",
             "sha256": _sha((repo / "release" / "source_manifest.json").read_bytes()),
             "role": "source_custody_manifest"},
        ],
    )
    artifact_view = ws.Workspace.from_document({
        **science.to_document(), "release_id": "rel-bad-artifact",
    })
    with pytest.raises(rel.ReleaseError, match="artifact hash"):
        rel.adopt_release(
            store_root=store, manifest=wrong_artifact,
            approval=make_approval(wrong_artifact), workspace=artifact_view,
            source_root=repo, quiescent=True,
            smoke_gate=lambda staged: {"verdict": "PASS"},
            clone_fn=clone_fn, venv_fn=venv_fn,
        )
    incompatible = make_manifest(
        repo, commit, release_id="rel-bad",
        nrg_commit="f" * 40,
    )
    incompatible_view = ws.Workspace.from_document({
        **science.to_document(), "release_id": "rel-bad",
    })
    with pytest.raises(rel.AdoptionRefused, match="compatible"):
        rel.adopt_release(
            store_root=store, manifest=incompatible,
            approval=make_approval(incompatible), workspace=incompatible_view,
            source_root=repo, quiescent=True,
            smoke_gate=lambda staged: {"verdict": "PASS"},
            clone_fn=clone_fn, venv_fn=venv_fn,
        )


def test_tampered_release_record_is_refused(tmp_path):
    repo, commit = make_repo(tmp_path)
    manifest = make_manifest(repo, commit)
    registry = make_registry(tmp_path, lab_commit=commit)
    science = registry.by_lane("science")
    store = science.release_store_root
    rel.adopt_release(
        store_root=store, manifest=manifest, approval=make_approval(manifest),
        workspace=science, source_root=repo, quiescent=True,
        smoke_gate=lambda staged: {"verdict": "PASS"},
        clone_fn=clone_fn, venv_fn=venv_fn,
    )
    record_path = store / "releases" / "rel-one.json"
    record_path.chmod(0o644)
    record = json.loads(record_path.read_text())
    record["manifest"]["release_id"] = "rel-tampered"
    record_path.write_text(json.dumps(record))
    with pytest.raises(rel.ReleaseError, match="digest"):
        rel.ScienceReleaseStore(store).current()


def test_rollback_refuses_unpinned_store(tmp_path):
    repo, commit = make_repo(tmp_path)
    manifest = make_manifest(repo, commit)
    registry = make_registry(tmp_path, lab_commit=commit)
    science = registry.by_lane("science")
    store = science.release_store_root
    rel.adopt_release(
        store_root=store, manifest=manifest, approval=make_approval(manifest),
        workspace=science, source_root=repo, quiescent=True,
        smoke_gate=lambda staged: {"verdict": "PASS"},
        clone_fn=clone_fn, venv_fn=venv_fn,
    )
    with pytest.raises(rel.AdoptionRefused, match="store"):
        rel.rollback_release(
            store_root=tmp_path / "other-store",
            release_id="rel-one", workspace=science, quiescent=True,
        )


def test_release_selection_holds_while_science_is_active(tmp_path):
    repo, commit = make_repo(tmp_path)
    manifest = make_manifest(repo, commit)
    registry = make_registry(tmp_path, lab_commit=commit)
    science = registry.by_lane("science")
    store = science.release_store_root
    rel.adopt_release(
        store_root=store, manifest=manifest, approval=make_approval(manifest),
        workspace=science, source_root=repo, quiescent=True,
        smoke_gate=lambda staged: {"verdict": "PASS"},
        clone_fn=clone_fn, venv_fn=venv_fn,
    )
    active = rel.select_for_new_mission(
        store_root=store, workspace=science, quiescent=False
    )
    assert active["verdict"] == "HOLD"
    assert active["production_launch"] is False
    selected = rel.select_for_new_mission(
        store_root=store, workspace=science, quiescent=True
    )
    assert selected["verdict"] == "SELECTED"
    assert selected["release_id"] == "rel-one"
    assert selected["production_launch"] is False


def test_missing_offline_provisioner_refused_before_staging(tmp_path):
    repo, commit = make_repo(tmp_path)
    manifest = make_manifest(repo, commit)
    science = make_registry(tmp_path, lab_commit=commit).by_lane('science')
    with pytest.raises(rel.AdoptionRefused, match='explicit pinned offline'):
        rel.adopt_release(store_root=science.release_store_root, manifest=manifest,
                          approval=make_approval(manifest), workspace=science,
                          source_root=repo, quiescent=True,
                          smoke_gate=lambda _: {'verdict':'PASS'}, clone_fn=clone_fn)
    assert not (science.release_store_root/'staging').exists()
