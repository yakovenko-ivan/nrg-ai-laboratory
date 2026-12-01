"""A1.3b: independent workspace registry, lane grants and namespaces."""

from __future__ import annotations

import hashlib
import json
import os
import time
from pathlib import Path

import pytest

from nrg_control import workspaces as ws


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _workspace_entry(root: Path, lane: str, workspace_id: str) -> dict:
    source = root / "source"
    (source / ".git").mkdir(parents=True)
    venv = root / ".venv" / "bin" / "python"
    venv.parent.mkdir(parents=True)
    venv.write_text("#!/bin/sh\nexit 0\n")
    venv.chmod(0o755)
    runtime = root / "runtime"
    runtime.mkdir()
    state = root / "state"
    state.mkdir()
    entry = {
        "workspace_id": workspace_id,
        "lane": lane,
        "root": str(root),
        "source_root": str(source),
        "git_dir": str(source / ".git"),
        "venv_python": str(venv),
        "runtime_root": str(runtime),
        "state_root": str(state),
        "profile": lane,
        "tool_policy_sha256": "a" * 64,
        "nrg_commit": "d" * 40,
        "nrg_build_sha256": "e" * 64,
    }
    if lane == "science":
        entry["release_id"] = "rel-one"
        entry["release_store_root"] = str(root / "release-store")
        entry["lab_commit"] = "c" * 40
    return entry


def make_registry(tmp_path: Path, **overrides) -> tuple[ws.WorkspaceRegistry, Path]:
    dev = _workspace_entry(tmp_path / "development-root" / "dev", "development", "development")
    sci = _workspace_entry(tmp_path / "science-root" / "sci", "science", "science")
    document = {
        "schema": ws.REGISTRY_SCHEMA,
        "registry_id": "local-two-lane",
        "development_root": str(tmp_path / "development-root"),
        "workspaces": [dev, sci],
    }
    document.update(overrides)
    path = tmp_path / "registry.json"
    raw = json.dumps(document, sort_keys=True).encode()
    path.write_bytes(raw)
    registry = ws.WorkspaceRegistry.load(path, expected_sha256=_sha(raw))
    return registry, path


def make_grant(workspace: ws.Workspace, **overrides) -> ws.LaneGrant:
    now = time.time()
    document = {
        "schema": ws.LANE_GRANT_SCHEMA,
        "grant_id": "grant-alpha",
        "workspace_id": workspace.workspace_id,
        "lane": workspace.lane,
        "job_id": "job-one",
        "base_commit": "b" * 40,
        "operations": ["fixture_evaluate"],
        "allowed_paths": ["tests/"],
        "allowed_mission_types": ["nrg-mission/1"],
        "limits": {"max_jobs": 10, "max_wall_s": 100.0, "max_bytes": 10_000},
        "issued_at": now - 10,
        "expires_at": now + 3600,
        "revocable": True,
        "review_sha256": "c" * 64,
        "readiness_sha256": "d" * 64,
    }
    if workspace.lane == "science":
        document["release_id"] = "rel-one"
    document.update(overrides)
    return ws.LaneGrant(document)


def make_request(workspace: ws.Workspace, grant: ws.LaneGrant, **overrides) -> dict:
    now = time.time()
    request = {
        "lane": grant.lane,
        "workspace_id": grant.workspace_id,
        "grant_id": grant.grant_id,
        "job_id": grant.job_id,
        "base_commit": grant.base_commit,
        "release_id": grant.release_id,
        "operation": "fixture_evaluate",
        "mission_type": "nrg-mission/1",
        "paths": ["tests/test_a1_3b_workspaces.py"],
        "created_at": now - 1,
        "expires_at": now + 600,
    }
    request.update(overrides)
    return request


def test_registry_requires_two_independent_workspaces_and_stable_ids(tmp_path):
    registry, _ = make_registry(tmp_path)
    assert {w.lane for w in registry.workspaces} == {"development", "science"}
    layout = registry.verify_layout()
    assert len(layout) == 2
    assert registry.by_lane("development").workspace_id == "development"
    assert registry.by_lane("science").workspace_id == "science"
    # Stable identity, not an attempt directory.
    with pytest.raises(ws.WorkspaceError, match="attempt"):
        ws.Workspace.from_document({
            **registry.by_lane("development").to_document(),
            "workspace_id": "a1.3b-attempt",
        })


def test_registry_rejects_shared_source_and_science_inside_development(tmp_path):
    registry, _ = make_registry(tmp_path)
    document = registry.to_document()
    science = dict(document["workspaces"][1])
    science["source_root"] = document["workspaces"][0]["source_root"]
    science["git_dir"] = document["workspaces"][0]["git_dir"]
    document["workspaces"][1] = science
    with pytest.raises(ws.WorkspaceError, match="overlap|Git|under its root"):
        ws.WorkspaceRegistry(document)
    document = registry.to_document()
    document["workspaces"][1] = _workspace_entry(
        Path(document["development_root"]) / "science", "science", "science"
    )
    with pytest.raises(ws.WorkspaceError, match="independent"):
        ws.WorkspaceRegistry(document)


def test_registry_must_live_outside_workspaces_and_match_digest(tmp_path):
    registry, path = make_registry(tmp_path)
    inside = Path(registry.by_lane("development").root) / "registry.json"
    inside.write_bytes(path.read_bytes())
    with pytest.raises(ws.WorkspaceError, match="outside"):
        ws.WorkspaceRegistry.load(inside, expected_sha256=registry.digest)
    with pytest.raises(ws.WorkspaceError, match="sha256"):
        ws.WorkspaceRegistry.load(path, expected_sha256="0" * 64)


def test_namespace_is_derived_from_workspace_and_grant_not_attempt(tmp_path):
    registry, _ = make_registry(tmp_path)
    dev = registry.by_lane("development")
    namespace = ws.derive_receipt_namespace(dev, "grant-alpha")
    assert namespace == "supervisor/development/grant-alpha"
    assert "a1.2c" not in namespace and "a1.3b" not in namespace
    assert ws.legacy_receipt_namespace("a1.2c-supervisor-v1") == (
        "supervisor/a1.2c-supervisor-v1"
    )
    assert ws.legacy_receipt_namespace("a1.3-supervisor-v1") == (
        "supervisor/a1.3-supervisor-v1"
    )
    with pytest.raises(ws.WorkspaceError):
        ws.legacy_receipt_namespace("not-an-attempt")
    with pytest.raises(ws.WorkspaceError):
        ws.derive_receipt_namespace(dev, "../escape")


def test_lane_grant_rejects_wrong_lane_base_release_and_traversal(tmp_path):
    registry, _ = make_registry(tmp_path)
    dev = registry.by_lane("development")
    sci = registry.by_lane("science")
    grant = make_grant(dev)
    with pytest.raises(ws.WorkspaceError, match="lane"):
        grant.check_workspace(sci)
    request = make_request(dev, grant, base_commit="c" * 40)
    with pytest.raises(ws.WorkspaceError, match="base_commit"):
        grant.check_request(request, workspace=dev)
    request = make_request(dev, grant, release_id="rel-other")
    with pytest.raises(ws.WorkspaceError, match="release_id"):
        grant.check_request(request, workspace=dev)
    request = make_request(dev, grant, paths=["../escape.py"])
    with pytest.raises(ws.WorkspaceError, match="unsafe"):
        grant.check_request(request, workspace=dev)
    request = make_request(dev, grant, paths=["nrg_control/supervisor.py"])
    with pytest.raises(ws.WorkspaceError, match="allowlist"):
        grant.check_request(request, workspace=dev)
    with pytest.raises(ws.WorkspaceError, match="generic"):
        make_grant(dev, operations=["shell"])
    with pytest.raises(ws.WorkspaceError, match="generic"):
        make_grant(dev, operations=["Shell"])
    request = make_request(dev, grant, mission_type="nrg-other/1")
    with pytest.raises(ws.WorkspaceError, match="mission type"):
        grant.check_request(request, workspace=dev)
    expired = make_grant(dev, issued_at=time.time() - 100, expires_at=time.time() - 10)
    with pytest.raises(ws.WorkspaceError, match="expired"):
        expired.check_request(make_request(dev, expired), workspace=dev)


def test_grant_store_rejects_altered_and_revoked_grants(tmp_path):
    registry, _ = make_registry(tmp_path)
    dev = registry.by_lane("development")
    store = ws.GrantStore(dev)
    grant = make_grant(dev)
    first = store.register(grant)
    assert first["state"] == "active"
    assert first["namespace"] == "supervisor/development/grant-alpha"
    assert store.register(grant)["sha256"] == grant.digest
    altered = make_grant(dev, job_id="job-two")
    with pytest.raises(ws.GrantConflict, match="different content"):
        store.register(altered)
    store.revoke("grant-alpha")
    with pytest.raises(ws.WorkspaceError, match="revoked"):
        store.check_live(grant)
    with pytest.raises(ws.WorkspaceError, match="revoked"):
        store.register(grant)
    status = store.status()
    assert status["grants"][0]["state"] == "revoked"


def test_single_claim_receipt_log_and_persisted_budget(tmp_path):
    registry, _ = make_registry(tmp_path)
    dev = registry.by_lane("development")
    grant = make_grant(dev, limits={"max_jobs": 10, "max_wall_s": 100.0,
                                    "max_bytes": 1000})
    ws.GrantStore(dev).register(grant)
    ledger = ws.LaneJobStore(workspace=dev, grant=grant)
    claim = ledger.claim(make_request(dev, grant))
    assert claim["state"] == "claimed"
    assert claim["receipt"]["sequence"] == 1
    assert ledger.consumed() == 1
    with pytest.raises(Exception):
        ledger.claim(make_request(dev, grant))
    readback = ledger.receipts.readback()
    assert readback["linear"] is True
    assert readback["count"] == 1

    budget = ws.LaneBudget(workspace=dev, grant=grant)
    assert ledger.charge(wall_s=60.0, bytes_written=400)["total_bytes"] == 400
    budget.charge("job-two", wall_s=1.0, bytes_written=1)
    assert budget.load()["total_bytes"] == 401
    with pytest.raises(ws.WorkspaceError, match="already"):
        budget.charge("job-one", wall_s=1.0, bytes_written=1)
    with pytest.raises(ws.BudgetExceeded, match="wall"):
        budget.charge("job-three", wall_s=50.0, bytes_written=1)
    with pytest.raises(ws.BudgetExceeded, match="byte"):
        budget.charge("job-four", wall_s=1.0, bytes_written=700)


def test_receipt_log_detects_tamper_and_gap(tmp_path):
    registry, _ = make_registry(tmp_path)
    dev = registry.by_lane("development")
    grant = make_grant(dev)
    log = ws.ReceiptLog(workspace=dev, grant_id=grant.grant_id)
    first = log.append("ready", {"status": "ready"})
    log.append("status", {"status": "idle"})
    assert log.readback()["count"] == 2
    tampered = Path(first["path"])
    tampered.chmod(0o644)
    tampered.write_text("{}")
    with pytest.raises(ws.WorkspaceError):
        log.readback()


def test_two_development_grants_same_job_slug_get_distinct_namespaces(tmp_path):
    registry, _ = make_registry(tmp_path)
    dev = registry.by_lane("development")
    first = make_grant(dev, grant_id="grant-alpha")
    second = make_grant(dev, grant_id="grant-beta")
    result = ws.qualify_two_development_grants(
        workspace=dev,
        grants=[first, second],
        requests=[
            make_request(dev, first),
            make_request(dev, second),
        ],
    )
    assert result["job_id"] == "job-one"
    assert result["namespaces"] == [
        "supervisor/development/grant-alpha",
        "supervisor/development/grant-beta",
    ]
    assert result["isolated_namespaces"] is True
    assert len({claim["claim"]["sha256"] if "claim" in claim else claim["receipt"]["sha256"]
                for claim in result["claims"]}) == 2
    # Cross-lane negative cases are explicit and closed.
    negatives = ws.cross_lane_negative_cases(registry=registry)
    cases = {item["case"] for item in negatives}
    assert {
        "wrong_lane", "science_write_from_development", "development_admission",
        "promotion",
    } <= cases


def test_revoked_grant_cannot_claim(tmp_path):
    registry, _ = make_registry(tmp_path)
    dev = registry.by_lane("development")
    grant = make_grant(dev)
    store = ws.GrantStore(dev)
    store.register(grant)
    store.revoke(grant.grant_id)
    job = ws.LaneJobStore(workspace=dev, grant=grant)
    with pytest.raises(ws.WorkspaceError, match="revoked"):
        job.claim(make_request(dev, grant))


def test_science_grant_requires_matching_workspace_release(tmp_path):
    registry, _ = make_registry(tmp_path)
    sci = registry.by_lane("science")
    grant = make_grant(sci)
    grant.check_workspace(sci)
    other = ws.Workspace.from_document({
        **sci.to_document(), "release_id": "rel-other",
    })
    with pytest.raises(ws.WorkspaceError, match="release"):
        grant.check_workspace(other)
    with pytest.raises(ws.WorkspaceError, match="release_id"):
        make_grant(sci, release_id=None)
