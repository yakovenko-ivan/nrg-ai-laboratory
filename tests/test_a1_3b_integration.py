"""A1.3b end-to-end integration: science HOLD -> capability -> release fixture."""

from __future__ import annotations

import hashlib
import json
import subprocess
import time
from pathlib import Path

from nrg_control import acceptance as acc
from nrg_control import releases as rel
from nrg_control import two_lane
from nrg_control import workspaces as ws
from nrg_mission import MISSION_SPEC_SCHEMA
from nrg_mission import admission as adm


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


def _registry(tmp_path: Path, lab_commit: str = "c" * 40) -> ws.WorkspaceRegistry:
    return ws.WorkspaceRegistry({
        "schema": ws.REGISTRY_SCHEMA,
        "registry_id": "two-lane-integration",
        "development_root": str(tmp_path / "development-root"),
        "workspaces": [
            _workspace_entry(tmp_path / "development-root" / "dev",
                             "development", "development"),
            _workspace_entry(tmp_path / "science-root" / "sci",
                             "science", "science", "rel-int", lab_commit),
        ],
    })


def _lane_grant(workspace: ws.Workspace, *, grant_id: str, operations: list[str],
                job_id: str, **overrides) -> ws.LaneGrant:
    now = time.time()
    document = {
        "schema": ws.LANE_GRANT_SCHEMA,
        "grant_id": grant_id,
        "workspace_id": workspace.workspace_id,
        "lane": workspace.lane,
        "job_id": job_id,
        "base_commit": "b" * 40,
        "operations": operations,
        "allowed_paths": ["nrg_control/", "tests/"],
        "allowed_mission_types": ["nrg-mission/1"],
        "limits": {"max_jobs": 1, "max_wall_s": 100.0, "max_bytes": 10_000},
        "issued_at": now - 10,
        "expires_at": now + 3600,
        "revocable": True,
        "review_sha256": "c" * 64,
        "readiness_sha256": "d" * 64,
    }
    if workspace.lane == "science":
        document["release_id"] = workspace.release_id
    document.update(overrides)
    return ws.LaneGrant(document)


def _science_grant(tmp_path: Path, workspace: ws.Workspace) -> tuple[Path, str]:
    now = time.time()
    document = {
        "issued_at": now - 10,
        "expires_at": now + 3600,
        "scope": "science-integration-fixture",
        "lane": "science",
        "workspace_id": workspace.workspace_id,
        "release_id": workspace.release_id,
        "launch_authority": True,
        "hard_caps_resolved": True,
    }
    path = tmp_path / "science-grant.json"
    path.write_text(json.dumps(document))
    return path, _sha(path.read_bytes())


def _spec(tmp_path: Path, grant_sha256: str, workspace: ws.Workspace) -> dict:
    return {
        "schema": MISSION_SPEC_SCHEMA,
        "mission_id": "science-integration",
        "grant_sha256": grant_sha256,
        "pins": {
            "computing_module": {
                "path": str(workspace.source_root / "cm"), "sha256": "0" * 64,
            },
            "interface": {
                "path": str(workspace.source_root / "iface"), "sha256": "0" * 64,
            },
        },
        "roots": {
            "stage_dir": str(workspace.runtime_root / "stage"),
            "archive_dir": str(workspace.state_root / "archive"),
        },
        "limits": {
            "mission_wall_s": 600.0,
            "child_external_s": 30.0,
            "child_grace_s": 2.0,
            "reference_external_s": 30.0,
            "stage_bytes_cap": 64 * 1024 * 1024,
            "combined_bytes_cap": 128 * 1024 * 1024,
            "min_free_bytes": 1024 * 1024,
            "poll_interval_s": 0.1,
            "seal_reserve_s": 5.0,
        },
        "forecast": {"payload_bytes_forecast": 1000, "wall_s_forecast": 60},
        "cases": [{"case_id": "c1", "namelist": str(tmp_path / "c1.nml")}],
        "inheritance": [],
    }


def _science_lane(workspace: ws.Workspace) -> tuple[ws.GrantStore, ws.LaneJobStore, dict]:
    now = time.time()
    grant = ws.LaneGrant({
        "schema": ws.LANE_GRANT_SCHEMA,
        "grant_id": "science-integration-lane",
        "workspace_id": workspace.workspace_id,
        "lane": workspace.lane,
        "job_id": "science-integration-job",
        "base_commit": "b" * 40,
        "release_id": workspace.release_id,
        "operations": ["fixture_evaluate"],
        "allowed_paths": ["tests/"],
        "allowed_mission_types": ["nrg-mission/1"],
        "limits": {"max_jobs": 1, "max_wall_s": 100.0, "max_bytes": 1000},
        "issued_at": now - 10,
        "expires_at": now + 3600,
        "revocable": True,
        "review_sha256": "c" * 64,
        "readiness_sha256": "d" * 64,
    })
    store = ws.GrantStore(workspace)
    store.register(grant)
    lane = ws.LaneJobStore(workspace=workspace, grant=grant)
    request = {
        "lane": workspace.lane,
        "workspace_id": workspace.workspace_id,
        "grant_id": grant.grant_id,
        "job_id": grant.job_id,
        "base_commit": grant.base_commit,
        "release_id": grant.release_id,
        "operation": "fixture_evaluate",
        "mission_type": "nrg-mission/1",
        "paths": ["tests/test_a1_3b_integration.py"],
        "created_at": now - 1,
        "expires_at": now + 600,
    }
    return store, lane, request


def _repo(tmp_path: Path) -> tuple[Path, str]:
    repo = tmp_path / "reviewed-source"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@e.invalid"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "T"], check=True)
    (repo / "tests").mkdir()
    (repo / "tests" / "test_smoke.py").write_text("def test_ok():\n    assert True\n")
    (repo / "release").mkdir()
    (repo / "release" / "environment.lock").write_text("python==3.12.3\n")
    (repo / "release" / "policy.json").write_text('{"schema":"policy"}\n')
    (repo / "release" / "tool_policy.json").write_text('{"schema":"tools"}\n')
    (repo / "release" / "source_manifest.json").write_text('{"schema":"custody"}\n')
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "release"], check=True)
    commit = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "HEAD"],
        capture_output=True, check=True,
    ).stdout.decode().strip()
    return repo, commit


def _manifest(repo: Path, commit: str) -> rel.ReleaseManifest:
    return rel.ReleaseManifest.from_document({
        "schema": rel.RELEASE_SCHEMA,
        "release_id": "rel-int",
        "lab_commit": commit,
        "nrg_commit": "d" * 40,
        "nrg_build_sha256": "e" * 64,
        "mechanism_sha256": None,
        "config_sha256": None,
        "environment_lock_sha256": "3" * 64,
        "policy_schema": "nrg-a1-role-policy-1",
        "tool_schema": "nrg-a1-tool-policy-1",
        "mission_types": ["nrg-mission/1"],
        "tests": [{"path": "tests/test_smoke.py",
                   "sha256": _sha((repo / "tests" / "test_smoke.py").read_bytes())}],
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
        "review": {"evidence_sha256": "4" * 64, "verdict": "PASS",
                   "reviewer": "nrg-architect"},
        "migration": {"from_release_id": None, "steps": []},
        "rollback": {"to_release_id": None, "steps": []},
        "source_custody": {"source_manifest_sha256": "5" * 64,
                           "source_bundle_sha256": "6" * 64},
    })


def _approval(manifest: rel.ReleaseManifest) -> rel.ReleaseApproval:
    return rel.ReleaseApproval.from_document({
        "schema": rel.APPROVAL_SCHEMA,
        "release_id": manifest.release_id,
        "manifest_sha256": manifest.source_sha256,
        "approved_by": "operator",
        "approved_at": 1.0,
        "scope": "science_release_adoption",
    })


def _clone(source: Path, destination: Path, commit: str) -> None:
    subprocess.run(["git", "clone", "--no-hardlinks", "--no-checkout",
                    str(source), str(destination)], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(destination), "checkout", "--detach", commit],
                   check=True, capture_output=True)


def _venv(destination: Path) -> Path:
    (destination / "bin").mkdir(parents=True)
    python = destination / "bin" / "python"
    python.write_text("#!/bin/sh\nprintf '%s\\n' " + repr(str(destination)).replace("'", '"') + "\n")
    python.chmod(0o755)
    return python


def _tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_file() and not path.is_symlink():
            digest.update(str(path.relative_to(root)).encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


def test_full_science_hold_capability_release_and_fixture_admission(tmp_path):
    repo, commit = _repo(tmp_path)
    manifest = _manifest(repo, commit)
    registry = _registry(tmp_path, commit)
    science = registry.by_lane("science")
    development = registry.by_lane("development")
    science_source = _tree_digest(science.source_root)
    grant_path, grant_digest = _science_grant(tmp_path, science)
    spec = _spec(tmp_path, grant_digest, science)

    # No reviewed release exists yet, so science cannot admit anything.
    missing_release = adm.admit_science_mission(
        spec, grant_path=grant_path, grant_sha256=grant_digest,
        release=None, workspace=science, operation="fixture_evaluate",
        launch_authority=True, hard_caps_resolved=True,
    )
    assert missing_release["disposition"] == "HOLD"

    # A production-looking operation is held, never executed.
    held = adm.admit_science_mission(
        spec, grant_path=grant_path, grant_sha256=grant_digest,
        release=manifest,
        workspace=science, operation="execute_production_science",
        launch_authority=True, hard_caps_resolved=True,
    )
    assert held["disposition"] == "HOLD"
    assert held["executed_operation"] is False

    request = adm.build_capability_request(
        workspace_id=science.workspace_id,
        release_id=science.release_id,
        mission_id=spec["mission_id"],
        scientific_question="Which operation is missing for production science?",
        missing_operation="execute_production_science",
        first_fault=held["first_fault"],
        evidence_sha256="a" * 64,
        proposed_acceptance="bounded deterministic fixture only",
        resource_estimate={"wall_s": 30.0, "bytes": 4096},
        disposition="HOLD",
    )
    dev_grant = _lane_grant(
        development, grant_id="dev-capability", operations=["capability_fixture"],
        job_id="capability-job",
    )
    engineering = adm.consume_capability_request(
        request, grant=dev_grant, workspace=development
    )
    assert engineering["verdict"] == "ENGINEERING_MISSION_AUTHORIZED"
    assert engineering["resume_scientific_case"] is False
    assert _tree_digest(science.source_root) == science_source

    # Separate engineering work produces a reviewed source release.
    store = science.release_store_root
    adopted = rel.adopt_release(
        store_root=store, manifest=manifest, approval=_approval(manifest),
        workspace=science, source_root=repo, quiescent=True,
        smoke_gate=lambda staged: {"verdict": "PASS"},
        clone_fn=_clone, venv_fn=_venv,
    )
    assert adopted["verdict"] == "ADOPTED"
    selected = rel.select_for_new_mission(
        store_root=store, workspace=science, quiescent=True
    )
    assert selected["verdict"] == "SELECTED"
    assert _tree_digest(science.source_root) == science_source

    # The harmless deterministic fixture is the only admitted operation.
    _store, lane, lane_request = _science_lane(science)
    accepted = adm.admit_science_mission(
        spec, grant_path=grant_path, grant_sha256=grant_digest,
        release=manifest, workspace=science, operation="fixture_evaluate",
        launch_authority=True, hard_caps_resolved=True,
        lane_store=lane, request=lane_request,
        release_store=rel.ScienceReleaseStore(store),
    )
    assert accepted["disposition"] == "ACCEPTED"
    assert accepted["production_execution"] is False
    assert accepted["production_launch"] is False
    assert accepted["promotion"] is False
    assert _tree_digest(science.source_root) == science_source

    # A science grant cannot be used for development intake and vice versa.
    wrong = adm.consume_capability_request(
        request, grant=dev_grant, workspace=science
    )
    assert wrong["verdict"] == "STOP"
    dev_admission = adm.admit_science_mission(
        spec, grant_path=grant_path, grant_sha256=grant_digest,
        release=manifest, workspace=development, operation="fixture_evaluate",
        launch_authority=True, hard_caps_resolved=True,
    )
    assert dev_admission["disposition"] == "STOP"


def test_reusable_commands_and_acceptance_cover_a1_3b_tests(tmp_path):
    commands = two_lane.future_two_lane_commands()
    assert any("registry-validate" in command for command in commands)
    assert any("science-admit" in command for command in commands)
    assert any("release-adopt" in command for command in commands)
    assert any("release-rollback" in command for command in commands)
    assert any("grant-revoke" in command for command in commands)
    template = two_lane.registry_template(
        registry_id="two-lane-integration",
        development_root=str(tmp_path / "development-root"),
        development=_workspace_entry(
            tmp_path / "development-root" / "dev", "development", "development"
        ),
        science=_workspace_entry(
            tmp_path / "science-root" / "sci", "science", "science", "rel-one"
        ),
    )
    assert template["schema"] == ws.REGISTRY_SCHEMA
    root = tmp_path / "candidate"
    tests = root / "tests"
    tests.mkdir(parents=True)
    (tests / "test_a1_3_existing.py").write_text("")
    (tests / "test_a1_3b_new.py").write_text("")
    (tests / "test_other.py").write_text("")
    assert acc.discover_new_tests(root) == [
        "tests/test_a1_3_existing.py", "tests/test_a1_3b_new.py",
    ]


def test_two_lane_cli_validates_registry_and_lists_commands(tmp_path, capsys):
    registry = _registry(tmp_path, "c" * 40)
    path = tmp_path / "registry.json"
    raw = json.dumps(registry.to_document(), sort_keys=True).encode()
    path.write_bytes(raw)
    digest = _sha(raw)
    rc = two_lane.main([
        "registry-validate", "--registry", str(path), "--sha256", digest,
    ])
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["registry_id"] == "two-lane-integration"
    assert len(payload["workspaces"]) == 2
    rc = two_lane.main(["commands"])
    assert rc == 0
    commands = json.loads(capsys.readouterr().out)["commands"]
    assert any("grant-revoke" in command for command in commands)
