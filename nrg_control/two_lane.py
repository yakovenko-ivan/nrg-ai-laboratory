"""Thin reusable entry points for the A1.3b two-workspace integration.

This module does not add execution authority.  It exposes the closed
commands an operator would use after independent review to validate the
lead-owned registry, inspect lane grants, admit a deterministic science
fixture, and adopt/rollback a reviewed science release.  No command starts
a production scientific campaign.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Mapping

from . import releases as rel
from . import workspaces as ws
from nrg_mission import admission as adm


def _print(document: Mapping[str, Any], *, rc: int = 0) -> int:
    print(json.dumps(document, sort_keys=True, indent=2))
    return rc


def future_two_lane_commands() -> list[list[str]]:
    """Exact reviewed-command template; placeholders must be replaced."""
    return [
        ["python", "-m", "nrg_control.two_lane", "registry-validate",
         "--registry", "<lead-owned-registry.json>",
         "--sha256", "<registry-sha256>"],
        ["python", "-m", "nrg_control.two_lane", "grant-register",
         "--registry", "<lead-owned-registry.json>",
         "--sha256", "<registry-sha256>", "--workspace", "development",
         "--grant", "<fresh-development-grant.json>",
         "--grant-sha256", "<grant-sha256>"],
        ["python", "-m", "nrg_control.two_lane", "grants-status",
         "--registry", "<lead-owned-registry.json>",
         "--sha256", "<registry-sha256>", "--workspace", "development"],
        ["python", "-m", "nrg_control.two_lane", "grant-revoke",
         "--registry", "<lead-owned-registry.json>",
         "--sha256", "<registry-sha256>", "--workspace", "development",
         "--grant-id", "<grant-id>"],
        ["python", "-m", "nrg_control.two_lane", "science-admit",
         "--registry", "<lead-owned-registry.json>",
         "--sha256", "<registry-sha256>", "--spec", "<mission-spec.json>",
         "--grant", "<science-grant.json>", "--grant-sha256", "<sha256>",
         "--release-store", "<science-release-store>",
         "--spec-sha256", "<spec-sha256>",
         "--operation", "fixture_evaluate"],
        ["python", "-m", "nrg_control.two_lane", "release-adopt",
         "--registry", "<lead-owned-registry.json>",
         "--sha256", "<registry-sha256>", "--release-store", "<store>",
         "--manifest", "<reviewed-release-manifest.json>",
         "--manifest-sha256", "<manifest-sha256>",
         "--approval", "<operator-approval.json>",
         "--approval-sha256", "<approval-sha256>",
         "--source-root", "<reviewed-source-clone>", "--quiescent"],
        ["python", "-m", "nrg_control.two_lane", "release-rollback",
         "--registry", "<lead-owned-registry.json>",
         "--sha256", "<registry-sha256>", "--release-store", "<store>",
         "--release-id", "<previous-release-id>", "--quiescent"],
        ["python", "-m", "nrg_control.two_lane", "release-status",
         "--release-store", "<science-release-store>"],
    ]


def registry_template(
    *,
    registry_id: str,
    development_root: str,
    development: Mapping[str, Any],
    science: Mapping[str, Any],
) -> dict[str, Any]:
    """Return a schema-valid local registry template (not an approval)."""
    document = {
        "schema": ws.REGISTRY_SCHEMA,
        "registry_id": registry_id,
        "development_root": development_root,
        "workspaces": [dict(development), dict(science)],
    }
    ws.WorkspaceRegistry(document)  # fail closed on a malformed template
    return document


def _load_registry(args: argparse.Namespace) -> ws.WorkspaceRegistry:
    return ws.WorkspaceRegistry.load(args.registry, expected_sha256=args.sha256)


def _release_for_workspace(
    workspace: ws.Workspace, store_root: str | Path, mission_type: str
) -> tuple[rel.ReleaseManifest | None, dict[str, Any]]:
    quiescent = ws.check_science_idle(workspace)
    selected = rel.select_for_new_mission(
        store_root=store_root, workspace=workspace, quiescent=quiescent,
        mission_type=mission_type,
    )
    if selected.get("verdict") != "SELECTED":
        return None, selected
    record = rel.ScienceReleaseStore(store_root).current()["record"]
    manifest = rel.ReleaseManifest.from_document(
        record["manifest"], source_sha256=record["manifest_sha256"]
    )
    return manifest, selected


def _science_admit(args: argparse.Namespace) -> int:
    registry = _load_registry(args)
    workspace = registry.by_lane("science")
    raw = ws._read_bounded(args.spec, ws.MAX_REQUEST_BYTES, "mission spec")
    if hashlib.sha256(raw).hexdigest() != args.spec_sha256:
        return _print({
            "disposition": "STOP",
            "reason": "mission spec sha256 does not match",
            "production_launch": False,
        }, rc=1)
    try:
        spec = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError):
        return _print({
            "disposition": "STOP",
            "reason": "mission spec is not valid bounded JSON",
            "production_launch": False,
        }, rc=1)
    store_root = Path(args.release_store)
    if workspace.release_store_root is not None and (
        store_root.resolve() != workspace.release_store_root.resolve()
    ):
        return _print({
            "disposition": "STOP",
            "reason": "release store is not the registry science store",
            "production_launch": False,
        }, rc=1)
    manifest, selected = _release_for_workspace(
        workspace, store_root, args.mission_type
    )
    if manifest is None:
        return _print(selected, rc=1)
    lane_store = None
    request = None
    if args.lane_grant and args.lane_grant_sha256:
        lane_grant = ws.LaneGrant.load(
            args.lane_grant, expected_sha256=args.lane_grant_sha256
        )
        lane_store = ws.LaneJobStore(workspace=workspace, grant=lane_grant)
        if not args.request:
            return _print({
                "disposition": "HOLD",
                "reason": "no lane claim request was supplied",
                "production_launch": False,
            }, rc=1)
        request_raw = ws._read_bounded(
            args.request, ws.MAX_REQUEST_BYTES, "lane request"
        )
        try:
            request = json.loads(request_raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            return _print({
                "disposition": "STOP",
                "reason": "lane request is not valid bounded JSON",
                "production_launch": False,
            }, rc=1)
    result = adm.admit_science_mission(
        spec,
        grant_path=args.grant,
        grant_sha256=args.grant_sha256,
        release=manifest,
        workspace=workspace,
        mission_type=args.mission_type,
        operation=args.operation,
        launch_authority=bool(args.launch_authority),
        hard_caps_resolved=bool(args.hard_caps_resolved),
        lane_store=lane_store,
        request=request,
        release_store=rel.ScienceReleaseStore(store_root),
    )
    return _print(result, rc=0 if result["disposition"] == "ACCEPTED" else 1)


def _release_adopt(args: argparse.Namespace) -> int:
    registry = _load_registry(args)
    workspace = registry.by_lane("science")
    manifest = rel.ReleaseManifest.load(
        args.manifest, expected_sha256=args.manifest_sha256
    )
    approval = rel.ReleaseApproval.load(
        args.approval, expected_sha256=args.approval_sha256
    )
    store_root = Path(args.release_store)
    if workspace.release_store_root is not None and (
        store_root.resolve() != workspace.release_store_root.resolve()
    ):
        return _print({
            "verdict": "STOP",
            "reason": "release store is not the registry science store",
        }, rc=1)

    # The legacy CLI has no operator-pinned offline provisioner. Do not
    # silently fall back to a system interpreter or select a release.
    return _print({"verdict": "HOLD", "production_launch": False,
                   "reason": "trusted pinned offline provisioner required; use reviewed host bootstrap"}, rc=1)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        print("usage: python -m nrg_control.two_lane "
              "{registry-validate|grants-status|grant-register|grant-revoke|"
              "science-admit|release-adopt|release-rollback|release-status|"
              "commands}", file=sys.stderr)
        return 2
    command, rest = args[0], args[1:]
    if command == "commands":
        return _print({"schema": "nrg-a1-two-lane-commands/1",
                       "commands": future_two_lane_commands()})
    parser = argparse.ArgumentParser(prog=f"nrg_control.two_lane {command}")
    if command == "registry-validate":
        parser.add_argument("--registry", required=True)
        parser.add_argument("--sha256", required=True)
        parsed = parser.parse_args(rest)
        registry = ws.WorkspaceRegistry.load(
            parsed.registry, expected_sha256=parsed.sha256
        )
        return _print({
            "schema": "nrg-a1-registry-validation/1",
            "registry_id": registry.registry_id,
            "sha256": registry.digest,
            "workspaces": registry.verify_layout(),
        })
    if command in ("grants-status", "grant-register", "grant-revoke"):
        parser.add_argument("--registry", required=True)
        parser.add_argument("--sha256", required=True)
        parser.add_argument("--workspace", required=True, choices=ws.LANES)
        if command == "grant-register":
            parser.add_argument("--grant", required=True)
            parser.add_argument("--grant-sha256", required=True)
        if command == "grant-revoke":
            parser.add_argument("--grant-id", required=True)
        parsed = parser.parse_args(rest)
        registry = _load_registry(parsed)
        workspace = registry.by_lane(parsed.workspace)
        store = ws.GrantStore(workspace)
        if command == "grants-status":
            return _print(store.status())
        if command == "grant-register":
            grant = ws.LaneGrant.load(
                parsed.grant, expected_sha256=parsed.grant_sha256
            )
            return _print(store.register(grant))
        return _print(store.revoke(parsed.grant_id))
    if command == "science-admit":
        parser.add_argument("--registry", required=True)
        parser.add_argument("--sha256", required=True)
        parser.add_argument("--spec", required=True)
        parser.add_argument("--spec-sha256", required=True)
        parser.add_argument("--grant", required=True)
        parser.add_argument("--grant-sha256", required=True)
        parser.add_argument("--release-store", required=True)
        parser.add_argument("--mission-type", default="nrg-mission/1")
        parser.add_argument("--operation", default="fixture_evaluate")
        parser.add_argument("--lane-grant", default=None)
        parser.add_argument("--lane-grant-sha256", default=None)
        parser.add_argument("--request", default=None)
        parser.add_argument("--launch-authority", action="store_true")
        parser.add_argument("--hard-caps-resolved", action="store_true")
        return _science_admit(parser.parse_args(rest))
    if command == "release-adopt":
        parser.add_argument("--registry", required=True)
        parser.add_argument("--sha256", required=True)
        parser.add_argument("--release-store", required=True)
        parser.add_argument("--manifest", required=True)
        parser.add_argument("--manifest-sha256", required=True)
        parser.add_argument("--approval", required=True)
        parser.add_argument("--approval-sha256", required=True)
        parser.add_argument("--source-root", required=True)
        parser.add_argument("--quiescent", action="store_true")
        return _release_adopt(parser.parse_args(rest))
    if command == "release-rollback":
        parser.add_argument("--registry", required=True)
        parser.add_argument("--sha256", required=True)
        parser.add_argument("--release-store", required=True)
        parser.add_argument("--release-id", required=True)
        parser.add_argument("--quiescent", action="store_true")
        parsed = parser.parse_args(rest)
        registry = _load_registry(parsed)
        science = registry.by_lane("science")
        store_root = science.release_store_root or Path(parsed.release_store)
        store = rel.ScienceReleaseStore(store_root)
        record = store.installed(parsed.release_id)
        if record is None:
            return _print({
                "verdict": "STOP",
                "reason": "rollback target is not an installed release",
                "production_launch": False,
            }, rc=1)
        manifest = rel.ReleaseManifest.from_document(
            record["manifest"], source_sha256=record["manifest_sha256"]
        )
        if not manifest.compatible(
            "nrg-mission/1",
            nrg_commit=science.nrg_commit,
            nrg_build_sha256=science.nrg_build_sha256,
        ):
            return _print({
                "verdict": "STOP",
                "reason": "rollback target is incompatible with the science pins",
                "production_launch": False,
            }, rc=1)
        result = rel.rollback_release(
            store_root=store_root,
            release_id=parsed.release_id,
            workspace=science,
            quiescent=bool(parsed.quiescent) and ws.check_science_idle(science),
        )
        return _print(result)
    if command == "release-status":
        parser.add_argument("--release-store", required=True)
        parsed = parser.parse_args(rest)
        return _print(rel.release_status(parsed.release_store))
    print(f"unknown command: {command}", file=sys.stderr)
    return 2


if __name__ == "__main__":  # pragma: no cover - CLI
    raise SystemExit(main())
