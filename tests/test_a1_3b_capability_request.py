"""A1.3b: data-only capability requests and bounded engineering intake."""

from __future__ import annotations

import hashlib
import time
from pathlib import Path

import pytest

from nrg_control import workspaces as ws
from nrg_mission import admission as adm


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _workspace(tmp_path: Path, lane: str) -> ws.Workspace:
    root = tmp_path / lane
    source = root / "source"
    (source / ".git").mkdir(parents=True)
    (source / "science-note.txt").write_text("immutable science source\n")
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
        document["release_id"] = "rel-one"
        document["release_store_root"] = str(root / "release-store")
        document["lab_commit"] = "c" * 40
    return ws.Workspace.from_document(document)


def _grant(workspace: ws.Workspace, **overrides) -> ws.LaneGrant:
    now = time.time()
    document = {
        "schema": ws.LANE_GRANT_SCHEMA,
        "grant_id": "dev-grant-one",
        "workspace_id": workspace.workspace_id,
        "lane": workspace.lane,
        "job_id": "capability-job",
        "base_commit": "b" * 40,
        "operations": ["capability_fixture"],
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


def _request(**overrides) -> dict:
    document = {
        "workspace_id": "science",
        "release_id": "rel-one",
        "mission_id": "science-fixture",
        "scientific_question": "Does the fixture admission path stay data-only?",
        "missing_operation": "execute_production_science",
        "first_fault": {
            "stage": "science_admission",
            "error": "unsupported_operation: execute_production_science",
        },
        "evidence_sha256": "f" * 64,
        "proposed_acceptance": "deterministic fixture only; no production launch",
        "resource_estimate": {"wall_s": 30.0, "bytes": 4096},
        "disposition": "HOLD",
        "created_at": time.time(),
    }
    document.update(overrides)
    return adm.build_capability_request(**document)


def _tree_digest(root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_file() and not path.is_symlink():
            digest.update(str(path.relative_to(root)).encode())
            digest.update(path.read_bytes())
    return digest.hexdigest()


def test_capability_request_is_data_only_and_stable(tmp_path):
    request = _request()
    assert request["schema"] == adm.CAPABILITY_SCHEMA
    assert request["disposition"] == "HOLD"
    assert adm.validate_capability_request(request) == request
    assert adm.capability_request_sha256(request) == adm.capability_request_sha256(request)
    broken = dict(request)
    broken["disposition"] = "ACCEPTED"
    with pytest.raises(adm.AdmissionError, match="HOLD or STOP"):
        adm.validate_capability_request(broken)
    broken = dict(request)
    broken["evidence_sha256"] = "nope"
    with pytest.raises(adm.AdmissionError, match="sha256"):
        adm.validate_capability_request(broken)


def test_capability_consumption_requires_separate_development_grant(tmp_path):
    development = _workspace(tmp_path, "development")
    science = _workspace(tmp_path, "science")
    request = _request()
    science_before = _tree_digest(science.source_root)
    result = adm.consume_capability_request(
        request, grant=_grant(development), workspace=development
    )
    assert result["verdict"] == "ENGINEERING_MISSION_AUTHORIZED"
    assert result["authority"] == "engineering_fixture_only"
    assert result["resume_scientific_case"] is False
    assert result["science_source_write"] is False
    assert result["production_launch"] is False
    assert result["promotion"] is False
    assert result["operations"] == ["capability_fixture"]
    assert "execute_production_science" not in result["operations"]
    assert _tree_digest(science.source_root) == science_before

    wrong_lane = adm.consume_capability_request(
        request, grant=_grant(development), workspace=science
    )
    assert wrong_lane["verdict"] == "STOP"
    no_fixture = _grant(development, operations=["fixture_evaluate"])
    held = adm.consume_capability_request(
        request, grant=no_fixture, workspace=development
    )
    assert held["verdict"] == "HOLD"
    expired = _grant(
        development, issued_at=time.time() - 100, expires_at=time.time() - 1
    )
    held = adm.consume_capability_request(
        request, grant=expired, workspace=development
    )
    assert held["verdict"] == "HOLD"
    assert _tree_digest(science.source_root) == science_before


def test_capability_consumption_is_single_use(tmp_path):
    development = _workspace(tmp_path, "development")
    request = _request()
    first = adm.consume_capability_request(
        request, grant=_grant(development), workspace=development
    )
    assert first["verdict"] == "ENGINEERING_MISSION_AUTHORIZED"
    second = adm.consume_capability_request(
        request, grant=_grant(development), workspace=development
    )
    assert second["verdict"] == "HOLD"
    assert "already consumed" in second["reason"]


def test_capability_request_cannot_enlarge_or_resume_authority(tmp_path):
    development = _workspace(tmp_path, "development")
    request = _request(
        missing_operation="science_production",
        disposition="STOP",
        resource_estimate={"wall_s": 999999.0, "bytes": 10**12},
    )
    result = adm.consume_capability_request(
        request, grant=_grant(development), workspace=development
    )
    assert result["verdict"] == "ENGINEERING_MISSION_AUTHORIZED"
    assert result["operations"] == ["capability_fixture"]
    assert result["resume_scientific_case"] is False
    assert result["production_launch"] is False
    # The request's large estimate and missing production operation do not
    # appear anywhere in the authorized engineering scope.
    assert "science_production" not in result["operations"]
    validated = adm.validate_capability_consumption(result)
    assert validated["science_source_write"] is False


def test_capability_consumption_schema_rejects_authority_claims(tmp_path):
    development = _workspace(tmp_path, "development")
    request = _request()
    result = adm.consume_capability_request(
        request, grant=_grant(development), workspace=development
    )
    boosted = dict(result)
    boosted["resume_scientific_case"] = True
    with pytest.raises(adm.AdmissionError, match="resume"):
        adm.validate_capability_consumption(boosted)
    boosted = dict(result)
    boosted["production_launch"] = True
    with pytest.raises(adm.AdmissionError, match="production_launch"):
        adm.validate_capability_consumption(boosted)
    boosted = dict(result)
    boosted["science_source_write"] = True
    with pytest.raises(adm.AdmissionError, match="science_source_write"):
        adm.validate_capability_consumption(boosted)
    boosted = dict(result)
    boosted["promotion"] = True
    with pytest.raises(adm.AdmissionError, match="promotion"):
        adm.validate_capability_consumption(boosted)
