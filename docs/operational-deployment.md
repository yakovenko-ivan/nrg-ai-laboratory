# Operational deployment — independent ordinary lanes

This guide describes the demonstrated ordinary same-host layout, not activation of the separate supervised registry/CURRENT architecture. Installation is operator-controlled; [operator provisioning](operator-provisioning.md) owns the dependency procedure. [Development and release workflow](development-release-workflow.md) owns candidate publication and acceptance.

## Scope and evidence

The December milestone was published to GitHub and independently built in Science. Science then selected its own binaries and ran a fresh 0D KSC25 experiment through ordinary tools. See [release record](release-v0.8.0.md). The earlier D2B inert staging status is historical; general supervised admission remains inactive.

## Established staging layout and intended ownership

Illustrative local arrangement (choose actual absolute roots and keep them private):

```text
<development>/
  LAB/              independent Git checkout
    .local/NRG/     independent upstream checkout
    .venv/          independent Python environment
  build/ runtime/ state/
<science>/
  LAB/              exact reviewed remote revision
    .local/NRG/     independent pinned upstream checkout
    .venv/          independent Python environment
    campaigns/ runs/ agent_workspace/studies/
  build/ runtime/ state/
<operator-owned evidence and control roots>/
```

The accepted build bridge specifically requires `LAB/.local/NRG`, `LAB/.venv`, and sibling `build/` under the invoking lane root. Other ordinary runtime paths are configurable. Verify separate Git common directories, Python prefixes, build/runtime roots and local configuration. Do not replace independent clones with linked worktrees or share mutable binary caches. A shared versioned `/opt` dependency installation is permissible; verify installed artifacts from each build. This is cooperative same-user separation, not a security sandbox.

## Synchronization and runtime selection

With the lane idle, verify its clean source and existing evidence. Fetch the exact reviewed commit from GitHub and verify its commit/tree, then select that revision explicitly. Keep the prior reference and local records. Never use an uncontrolled pull or copy Development files. Independently validate the Python environment and tests, configure the local build profile, request one confirmed build and inspect the receipt. Select its runtime separately using [configuration](configuration.md). Any local configuration or binary update is operator-owned. No automatic Git mutation, promotion or cleanup.

## Private identity configuration

Public source excludes local grants, credentials, actual host paths, private control identities and raw results. GitHub ordinary source synchronization is distinct from the dormant authenticated mission transport. Science needs read access to reviewed source; write/push authority belongs to the explicitly authorized Development publication operation. Same-user credentials do not constitute OS isolation.

## Advisor contract (D2A API, D3 integration)

Optional advisor, typed remote exchange and specialist dispatch remain dormant. Their detailed historical contract and commissioning boundaries remain in the [previous deployment design](https://github.com/yakovenko-ivan/nrg-ai-laboratory/blob/4bd76adc3691bcc68b074626a7d944482325ed5c/docs/operational-deployment.md). Advice is data only and cannot grant authority.

## Dormant operational capabilities

No registry/CURRENT selection, D3 activation, generalized native admission or remote execution is implied. Do not load historical commissioning adapters into an ordinary session. G remains HOLD.

## Tests

Use the default portable suite with the verified lane interpreter; historical/native/live-model profiles are separately authorized. Build identity, runtime execution and science acceptance are separate checks. Retain logs and exact revisions. See [capabilities](capabilities.md).

## Deployment and custody gates

Close every operation with exact source and evidence identities. Archive does not mean off-host backup. Keep failed attempts, original receipts and existing research data. The previous D4 cleanup scope does not authorize future deletion. Publication is not runtime adoption; runtime adoption is not a science grant.
