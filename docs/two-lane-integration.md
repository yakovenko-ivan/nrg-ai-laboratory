# A1.3b — two-workspace integration (LAB engineering candidate)

> **Scoped reference.** Retained design, procedure or release history; historical status and command examples do not qualify a current environment or authorize execution. See [documentation map](documentation-map.md) and [current capability status](capabilities.md).

**Status:** engineering candidate for independent review. No live grant was
installed, no source was pushed, no release was promoted and no scientific
campaign was launched. G remains **HOLD** (B1/B2/B3/B6/B7). Same-user
registry/path checks are cooperative admission controls, not OS containment.

## 1. What this increment adds

`nrg_control.workspaces`, `nrg_control.releases`, `nrg_control.two_lane` and
`nrg_mission.admission` add the integration boundary between two independent
workspaces:

| Lane | Purpose | Authority |
|---|---|---|
| `development` | disposable candidate clones, tests, engineering fixtures | local development grant only |
| `science` | pinned reviewed source/data, quiescent adoption boundary | science fixture grant; no production launch/promotion |

The existing supervisor, telemetry, role dispatch, acceptance, export, ledger
and scientific mission supervisor modules are reused. `nrg_control/pr_authority.py`
and all existing tests are frozen.

## 2. Lead-owned workspace registry

The registry is a local, non-candidate-owned JSON file. Its sha256 must be
supplied independently. It must live outside both workspace roots.

```json
{
  "schema": "nrg-a1-workspace-registry/1",
  "registry_id": "local-two-lane",
  "development_root": "/srv/nrg/development",
  "workspaces": [
    {
      "workspace_id": "development",
      "lane": "development",
      "root": "/srv/nrg/development/candidate",
      "source_root": "/srv/nrg/development/candidate/source",
      "git_dir": "/srv/nrg/development/candidate/source/.git",
      "venv_python": "/srv/nrg/development/candidate/.venv/bin/python",
      "runtime_root": "/srv/nrg/development/candidate/runtime",
      "state_root": "/srv/nrg/development/candidate/state",
      "profile": "development",
      "tool_policy_sha256": "<sha256>",
      "nrg_commit": "<40-hex>",
      "nrg_build_sha256": "<sha256>"
    },
    {
      "workspace_id": "science",
      "lane": "science",
      "root": "/srv/nrg/science/release-1",
      "source_root": "/srv/nrg/science/release-1/source",
      "git_dir": "/srv/nrg/science/release-1/source/.git",
      "venv_python": "/srv/nrg/science/release-1/.venv/bin/python",
      "runtime_root": "/srv/nrg/science/release-1/runtime",
      "state_root": "/srv/nrg/science/release-1/state",
      "profile": "science",
      "tool_policy_sha256": "<sha256>",
      "release_id": "rel-2026-11-24-a",
      "release_store_root": "/srv/nrg/science/release-1/release-store",
      "lab_commit": "<40-hex>",
      "nrg_commit": "<40-hex>",
      "nrg_build_sha256": "<sha256>"
    }
  ]
}
```

Validation enforces exactly one workspace per lane, stable non-attempt
identities, independent source clones/Git metadata/venvs, and non-overlapping
runtime and state roots. Science pins one reviewed release, its install
`release_store_root` inside the science root, and the exact LAB and NRG
revisions; it does not auto-pull branch tips or change tools/dependencies
mid-campaign.

## 3. Receipt namespaces and grants

New namespaces are derived only from the validated workspace and immutable
grant identity:

```
supervisor/<workspace_id>/<grant_id>
```

Historical namespaces are preserved unchanged:
`supervisor/a1.2b-supervisor-v1`, `supervisor/a1.2c-supervisor-v1` and
`supervisor/a1.3-supervisor-v1`.

A lane grant is immutable and binds workspace, lane, one job slug, exact base
commit, exact release (science), closed operations/paths/mission types,
resource limits, expiry, revocation, review digest and readiness digest.
Generic operations (`shell`, `write`, `push`, `install`, …) are rejected
case-insensitively. A science admission grant is digest-pinned and must carry
`launch_authority: true` and `hard_caps_resolved: true`; the corresponding
caller flags alone are not sufficient.

Claims are single-use per namespace through the reviewed `Ledger`, require the
grant to still be registered and live (revocation is enforced at claim time),
and consume a persisted grant-wide budget. Receipts are append-only, contiguous
and independently read back by sha256. The accepted science fixture path
records a claim, a terminal receipt and one budget charge before returning
`ACCEPTED`.

Two fresh development grants may reuse the same local job slug; because the
grant identities differ, their namespaces and claims are independent. This is
namespace separation, not user isolation.

## 4. Science admission and capability requests

`nrg_mission.admission.admit_science_mission` validates the existing
`nrg-mission/1` spec and local grant, then requires all of:

1. the science workspace and its pinned reviewed release;
2. a compatible release (LAB/NRG/build/config pins);
3. an operation in the closed registry (currently only `fixture_evaluate`);
4. resolved strict hard caps;
5. explicit fresh launch authority.

Any missing item returns `HOLD`/`STOP` with `executed_operation: false`.
The fixture handler is deterministic, has no subprocess and writes no files.
The spec's stage/archive roots must stay under the science runtime/state roots
and its binary pins under the science source clone. There is deliberately no
production NRG operation in this registry.

A capability request is data only: workspace/release, original mission,
scientific question, exact missing operation, first fault/evidence hash,
bounded acceptance proposal, resource estimate and disposition. A separate
authenticated development grant may consume it only as
`engineering_fixture_only`; the result explicitly keeps
`resume_scientific_case: false`, `science_source_write: false`,
`production_launch: false` and `promotion: false`.

## 5. Release manifest and adoption boundary

A release manifest binds exact LAB/NRG commits, build/environment/mechanism/
config hashes, policy/tool schemas, compatible mission types, test file hashes,
review evidence, migration/rollback steps and source custody hashes. It also
carries a bounded `artifacts` list of `{path, sha256, role}` entries; adoption
verifies the environment lock, policy, tool policy, source-custody manifest and
any optional config/mechanism artifact inside the staged clone.

Science adoption requires an explicit digest-pinned operator approval scoped
to `science_release_adoption`, an observed quiescent science workspace (an
`ACTIVE` marker is refused), the registry-pinned release store, the exact
release id/LAB commit and the exact approved manifest digest. Stored release
records are re-hashed from their manifest body; a tampered record is refused.
Adoption:

1. clones the reviewed source into a new independent staging clone;
2. verifies the exact detached commit and a clean tree;
3. verifies release test hashes;
4. creates an independent venv and checks its prefix;
5. runs the injected smoke gate (the CLI runs the pinned tests with the staged
   interpreter);
6. under one store lock writes an immutable release record and atomically moves
   `CURRENT.json`.

A failed gate moves staging to `failed/` and leaves `CURRENT.json` unchanged.
Rollback re-verifies the target manifest, release id, LAB commit, compatibility
and quiescence, then atomically reselects an installed release and retains
both. A release does not authorize a scientific campaign, merge or promotion.

## 6. Reusable reviewed commands

Commands are printed by:

```
LAB/.venv/bin/python -m nrg_control.two_lane commands
```

They cover `registry-validate`, `grant-register`, `grants-status`, `grant-revoke`,
`science-admit` (with `--spec-sha256` and optional lane grant/request),
`release-adopt` (with `--approval-sha256`), `release-rollback` and
`release-status`. Release store paths are taken from the registry and checked
against the flag.
The existing A1.3 lifecycle commands remain in `python -m nrg_control.lifecycle`.
No per-mission launcher or detached service is introduced.

## 7. Protected state and remaining limits

- `<HOME>/projects/nrg-ai-laboratory` was not touched; science source/data
  location remains intact.
- No live grant, source push, merge, promotion, production launch, NRG edit/build
  or G rerun was performed.
- `nrg_control/pr_authority.py` and all pre-existing tests are unchanged.
- Same-user fallback remains cooperative risk, not isolation.
- The science admission path intentionally requires both a digest-pinned
  science grant and a registered lane grant/claim; the two records are not yet
  collapsed into one schema. Release adoption remains fixture-level: the
  environment lock is hash-verified, not installed. The former system-Python
  default has been removed; adoption now requires an explicit trusted offline
  provisioner. The legacy CLI does not supply one and is held until D3.
- Strict aggregate storage caps and escaped-descendant containment remain
  unqualified; therefore G stays HOLD and no scientific PASS is claimed.
- Fixture integration PASS is distinct from real-service commissioning and
  actual specialist review. Actual role review evidence is recorded separately
  in the attempt work directory.
