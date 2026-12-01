"""A1.3b: fail-closed science admission on the existing mission contract."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import pytest

from nrg_control import releases as rel
from nrg_control import workspaces as ws
from nrg_mission import MISSION_SPEC_SCHEMA
from nrg_mission import admission as adm


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _workspace(tmp_path: Path, lane: str = "science",
               release_id: str = "rel-one") -> ws.Workspace:
    root = tmp_path / lane
    source = root / "source"
    (source / ".git").mkdir(parents=True)
    venv = root / ".venv" / "bin" / "python"
    venv.parent.mkdir(parents=True)
    venv.write_text("#!/bin/sh\nexit 0\n")
    venv.chmod(0o755)
    for name in ("runtime", "state"):
        (root / name).mkdir()
    document = {
        "workspace_id": lane,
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
        document["release_id"] = release_id
        document["release_store_root"] = str(root / "release-store")
        document["lab_commit"] = "c" * 40
    return ws.Workspace.from_document(document)


def _manifest(**overrides) -> rel.ReleaseManifest:
    document = {
        "schema": rel.RELEASE_SCHEMA,
        "release_id": "rel-one",
        "lab_commit": "c" * 40,
        "nrg_commit": "d" * 40,
        "nrg_build_sha256": "e" * 64,
        "mechanism_sha256": "1" * 64,
        "config_sha256": "2" * 64,
        "environment_lock_sha256": "3" * 64,
        "policy_schema": "nrg-a1-role-policy-1",
        "tool_schema": "nrg-a1-tool-policy-1",
        "mission_types": ["nrg-mission/1"],
        "tests": [{"path": "tests/test_a1_3b_science_admission.py",
                   "sha256": "f" * 64}],
        "artifacts": [
            {"path": "release/environment.lock", "sha256": "1" * 64,
             "role": "environment_lock"},
            {"path": "release/policy.json", "sha256": "2" * 64,
             "role": "policy"},
            {"path": "release/tool_policy.json", "sha256": "3" * 64,
             "role": "tool_policy"},
            {"path": "release/source_manifest.json", "sha256": "4" * 64,
             "role": "source_custody_manifest"},
        ],
        "review": {
            "evidence_sha256": "4" * 64,
            "verdict": "PASS",
            "reviewer": "nrg-architect",
        },
        "migration": {"from_release_id": None, "steps": []},
        "rollback": {"to_release_id": None, "steps": []},
        "source_custody": {
            "source_manifest_sha256": "5" * 64,
            "source_bundle_sha256": "6" * 64,
        },
    }
    document.update(overrides)
    return rel.ReleaseManifest.from_document(document)


def _spec(tmp_path: Path, grant_sha256: str, workspace: ws.Workspace) -> dict:
    return {
        "schema": MISSION_SPEC_SCHEMA,
        "mission_id": "science-fixture",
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
        "cases": [
            {"case_id": "c1", "namelist": str(tmp_path / "c1.nml"),
             "expected": {"final_time_s": 5e-5, "cadence_s": 1e-5}},
        ],
        "inheritance": [],
    }


def _grant(tmp_path: Path, workspace: ws.Workspace, **overrides) -> tuple[Path, str]:
    now = time.time()
    document = {
        "issued_at": now - 10,
        "expires_at": now + 3600,
        "scope": "science-fixture-admission",
        "lane": workspace.lane,
        "workspace_id": workspace.workspace_id,
        "release_id": workspace.release_id,
        "launch_authority": True,
        "hard_caps_resolved": True,
    }
    document.update(overrides)
    path = tmp_path / "science-grant.json"
    path.write_text(json.dumps(document))
    return path, _sha(path.read_bytes())


class _Store:
    def __init__(self, manifest):
        self.manifest = manifest

    def current(self):
        return {
            "installed": True,
            "release_id": self.manifest.release_id,
            "manifest_sha256": self.manifest.source_sha256,
        }


def _lane(workspace: ws.Workspace, manifest) -> tuple[ws.LaneGrant, dict, object]:
    now = time.time()
    grant = ws.LaneGrant({
        "schema": ws.LANE_GRANT_SCHEMA,
        "grant_id": "science-lane-grant",
        "workspace_id": workspace.workspace_id,
        "lane": workspace.lane,
        "job_id": "science-fixture-job",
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
    ws.GrantStore(workspace).register(grant)
    store = ws.LaneJobStore(workspace=workspace, grant=grant)
    request = {
        "lane": workspace.lane,
        "workspace_id": workspace.workspace_id,
        "grant_id": grant.grant_id,
        "job_id": grant.job_id,
        "base_commit": grant.base_commit,
        "release_id": grant.release_id,
        "operation": "fixture_evaluate",
        "mission_type": "nrg-mission/1",
        "paths": ["tests/test_a1_3b_science_admission.py"],
        "created_at": now - 1,
        "expires_at": now + 600,
    }
    return grant, request, store


def test_fixture_admission_accepts_only_with_all_gates_present(tmp_path):
    workspace = _workspace(tmp_path)
    manifest = _manifest()
    grant, digest = _grant(tmp_path, workspace)
    lane_grant, request, store = _lane(workspace, manifest)
    result = adm.admit_science_mission(
        _spec(tmp_path, digest, workspace), grant_path=grant, grant_sha256=digest,
        release=manifest, workspace=workspace,
        operation="fixture_evaluate",
        operation_args={"fixture_id": "smoke", "expected_value": 3},
        launch_authority=True, hard_caps_resolved=True,
        lane_store=store, request=request, release_store=_Store(manifest),
    )
    assert result["disposition"] == "ACCEPTED"
    assert result["accepted"] is True
    assert result["production_execution"] is False
    assert result["production_launch"] is False
    assert result["promotion"] is False
    assert result["result"]["observed_value"] == (
        (sum(ord(ch) for ch in "science-fixture") + 3) % 97
    )
    assert len(result["evidence_sha256"]) == 64


def test_admission_holds_on_missing_release_operation_caps_or_authority(tmp_path):
    workspace = _workspace(tmp_path)
    manifest = _manifest()
    grant, digest = _grant(tmp_path, workspace)
    cases = []
    cases.append(adm.admit_science_mission(
        _spec(tmp_path, digest, workspace), grant_path=grant, grant_sha256=digest,
        release=None, workspace=workspace, operation="fixture_evaluate",
        launch_authority=True, hard_caps_resolved=True,
    ))
    cases.append(adm.admit_science_mission(
        _spec(tmp_path, digest, workspace), grant_path=grant, grant_sha256=digest,
        release=manifest, workspace=workspace, operation=None,
        launch_authority=True, hard_caps_resolved=True,
    ))
    cases.append(adm.admit_science_mission(
        _spec(tmp_path, digest, workspace), grant_path=grant, grant_sha256=digest,
        release=manifest, workspace=workspace, operation="not-registered",
        launch_authority=True, hard_caps_resolved=True,
    ))
    cases.append(adm.admit_science_mission(
        _spec(tmp_path, digest, workspace), grant_path=grant, grant_sha256=digest,
        release=manifest, workspace=workspace, operation="fixture_evaluate",
        launch_authority=True, hard_caps_resolved=False,
    ))
    cases.append(adm.admit_science_mission(
        _spec(tmp_path, digest, workspace), grant_path=grant, grant_sha256=digest,
        release=manifest, workspace=workspace, operation="fixture_evaluate",
        launch_authority=False, hard_caps_resolved=True,
    ))
    assert {case["disposition"] for case in cases} == {"HOLD"}
    assert all(case["executed_operation"] is False for case in cases)
    assert [case["code"] for case in cases] == [
        "missing_release", "missing_operation", "unsupported_operation",
        "unresolved_hard_caps", "missing_launch_authority",
    ]


def test_admission_stops_generic_operation_wrong_lane_and_bad_grant(tmp_path):
    workspace = _workspace(tmp_path)
    manifest = _manifest()
    grant, digest = _grant(tmp_path, workspace)
    generic = adm.admit_science_mission(
        _spec(tmp_path, digest, workspace), grant_path=grant, grant_sha256=digest,
        release=manifest, workspace=workspace, operation="shell",
        launch_authority=True, hard_caps_resolved=True,
    )
    assert generic["disposition"] == "STOP"
    assert generic["code"] == "generic_operation"
    development = _workspace(tmp_path, lane="development")
    wrong_lane = adm.admit_science_mission(
        _spec(tmp_path, digest, workspace), grant_path=grant, grant_sha256=digest,
        release=manifest, workspace=development, operation="fixture_evaluate",
        launch_authority=True, hard_caps_resolved=True,
    )
    assert wrong_lane["disposition"] == "STOP"
    assert wrong_lane["code"] == "wrong_lane"
    bad_grant = adm.admit_science_mission(
        _spec(tmp_path, digest, workspace), grant_path=grant, grant_sha256="0" * 64,
        release=manifest, workspace=workspace, operation="fixture_evaluate",
        launch_authority=True, hard_caps_resolved=True,
    )
    assert bad_grant["disposition"] == "STOP"
    assert bad_grant["code"] == "malformed_grant"
    malformed = adm.admit_science_mission(
        {"schema": "wrong"}, grant_path=grant, grant_sha256=digest,
        release=manifest, workspace=workspace, operation="fixture_evaluate",
        launch_authority=True, hard_caps_resolved=True,
    )
    assert malformed["disposition"] == "STOP"
    assert malformed["code"] == "malformed_spec"


def test_accepted_path_requires_adopted_release_store(tmp_path):
    workspace = _workspace(tmp_path)
    manifest = _manifest()
    grant, digest = _grant(tmp_path, workspace)
    lane_grant, request, store = _lane(workspace, manifest)
    held = adm.admit_science_mission(
        _spec(tmp_path, digest, workspace), grant_path=grant, grant_sha256=digest,
        release=manifest, workspace=workspace, operation="fixture_evaluate",
        launch_authority=True, hard_caps_resolved=True,
        lane_store=store, request=request,
    )
    assert held["disposition"] == "HOLD"
    assert held["code"] == "missing_release_store"


def test_admission_rejects_a_store_outside_the_workspace_pin(tmp_path):
    workspace = _workspace(tmp_path)
    manifest = _manifest()
    grant, digest = _grant(tmp_path, workspace)
    lane_grant, request, store = _lane(workspace, manifest)

    class OtherStore(_Store):
        root = tmp_path / "other-store"

    stopped = adm.admit_science_mission(
        _spec(tmp_path, digest, workspace), grant_path=grant, grant_sha256=digest,
        release=manifest, workspace=workspace, operation="fixture_evaluate",
        launch_authority=True, hard_caps_resolved=True,
        lane_store=store, request=request, release_store=OtherStore(manifest),
    )
    assert stopped["disposition"] == "STOP"
    assert stopped["code"] == "release_store_mismatch"


def test_grant_must_carry_launch_and_cap_evidence_and_spec_roots_stay_in_lane(tmp_path):
    workspace = _workspace(tmp_path)
    manifest = _manifest()
    grant, digest = _grant(tmp_path, workspace, launch_authority=False)
    held = adm.admit_science_mission(
        _spec(tmp_path, digest, workspace), grant_path=grant, grant_sha256=digest,
        release=manifest, workspace=workspace, operation="fixture_evaluate",
        launch_authority=True, hard_caps_resolved=True,
    )
    assert held["disposition"] == "HOLD"
    assert held["code"] == "missing_launch_authority"
    grant, digest = _grant(tmp_path, workspace, hard_caps_resolved=False)
    held = adm.admit_science_mission(
        _spec(tmp_path, digest, workspace), grant_path=grant, grant_sha256=digest,
        release=manifest, workspace=workspace, operation="fixture_evaluate",
        launch_authority=True, hard_caps_resolved=True,
    )
    assert held["disposition"] == "HOLD"
    assert held["code"] == "unresolved_hard_caps"
    grant, digest = _grant(tmp_path, workspace)
    escaped = _spec(tmp_path, digest, workspace)
    escaped["roots"]["stage_dir"] = str(tmp_path / "outside-stage")
    stopped = adm.admit_science_mission(
        escaped, grant_path=grant, grant_sha256=digest,
        release=manifest, workspace=workspace, operation="fixture_evaluate",
        launch_authority=True, hard_caps_resolved=True,
    )
    assert stopped["disposition"] == "STOP"
    assert stopped["code"] == "root_escape"


def test_release_mismatch_and_incompatible_release_hold(tmp_path):
    workspace = _workspace(tmp_path, release_id="rel-one")
    grant, digest = _grant(tmp_path, workspace)
    other = _manifest(release_id="rel-two")
    mismatch = adm.admit_science_mission(
        _spec(tmp_path, digest, workspace), grant_path=grant, grant_sha256=digest,
        release=other, workspace=workspace, operation="fixture_evaluate",
        launch_authority=True, hard_caps_resolved=True,
    )
    assert mismatch["disposition"] == "HOLD"
    assert mismatch["code"] == "release_mismatch"
    incompatible = _manifest(nrg_commit="f" * 40)
    hold = adm.admit_science_mission(
        _spec(tmp_path, digest, workspace), grant_path=grant, grant_sha256=digest,
        release=incompatible, workspace=workspace, operation="fixture_evaluate",
        launch_authority=True, hard_caps_resolved=True,
    )
    assert hold["disposition"] == "HOLD"
    assert hold["code"] == "release_incompatible"
