# NRG AI Laboratory Assistant

NRG AI Laboratory Assistant is a portable, controlled **agentic research layer
for the NRG CFD package**.  It does not contain the NRG solver itself.  NRG
source code, physical models, package interfaces, task-setup resources, and
compiled executables remain owned and built in the upstream
[yakovenko-ivan/NRG](https://github.com/yakovenko-ivan/NRG) project.

This repository supplies the Pi-facing laboratory tools, deterministic campaign
orchestration, trusted execution/provenance logic, reusable Python analysis, and
scientific-study workflow needed to conduct CFD/combustion research with NRG.

Package version: **v0.7.0** (unchanged). This source candidate adds ordinary agent-operated NRG compilation, demonstrated in Development; independent Science acceptance is pending. The D2B portable baseline and separate staging remain the historical foundation. No general supervisor activation, native mission authority, advisor/remote dispatch or cleanup is implied.

## Start here — current architecture and use

- [Architecture and operational boundaries](docs/architecture.md)
- [Capabilities and qualification history](docs/capabilities.md)
- [Getting started: first Pi session](docs/getting-started.md)
- [Workflow tutorial and examples](docs/workflows.md)
- [Documentation map and historical references](docs/documentation-map.md)
- [Ordinary Pi tool reference](docs/tool-reference.md)
- [Operator provisioning](docs/operator-provisioning.md)
- [Development and release workflow](docs/development-release-workflow.md)
- [NRG build milestone](docs/nrg-build-milestone.md)
- [Conventional user guide](docs/user-guide.md) (earlier campaign interface reference; current scope takes precedence)

The D2B source profile was accepted with 1063 passed and 3 expected optional skips; this is not a new tag or a production CFD readiness claim. Read `AGENTS.md` and the current capability status before choosing any operation.

## Scientific-first project contract

This laboratory prioritizes **concrete scientific tasks and researcher productivity**, not infrastructure for its own sake. The three intended product modes are: **Mode 1**, agent-managed scientific campaigns from interface and build through execution, reference validation and reporting; **Mode 2**, reviewed NRG computing-core candidates tested through automated numerical campaigns; and **Mode 3**, laboratory infrastructure development primarily inside an operator-controlled Xubuntu VirtualBox VM. Mode 1/2 portability to Windows 11/WSL2 is a key requirement.

**Roadmap is not current authority:** existing campaign/analysis tools are distinct from the newly demonstrated, operator-confirmed 0D build capability. Pi may request a reviewed NRG build using installed dependencies under [AGENTS.md](AGENTS.md), not modify NRG source or autonomously develop the core. The original equilibrium milestone remains a historical reference. No new native experiment is authorized by this page.

Read [three modes](docs/scientific-modes.md), [historical implementation roadmap](docs/scientific-roadmap.md), [historical equilibrium mission](docs/mode1-equilibrium-pilot.md), and [installation](docs/installation.md).

## Architecture

```text
NRG repository (external)
  -> Fortran sources, models, task_setup, package interfaces, executables

NRG AI Laboratory Assistant (this repository)
  AGENTS.md
    -> laboratory policy and permissions

  .pi/skills/
    -> reusable scientific/procedural knowledge

  .pi/extensions/nrg-laboratory/
    -> trusted Pi-facing NRG tools

  campaign_tools/
    -> deterministic campaign generation/execution/provenance mechanics

  nrg_analysis/
    -> reusable analysis and laboratory configuration primitives

  agent_workspace/studies/_template/
    -> controlled template for hypothesis-specific local studies
```

The trusted campaign, CFD execution, physical-termination, operator-stop,
provenance, restricted-shell, and Tecplot behavior from the validated v0.5.x
laboratory is preserved.  v0.6 changes deployment and repository boundaries;
it also incorporates the v0.5.9 staged large-study analysis workflow without
changing the CFD execution model.

## External NRG dependency

A fresh clone intentionally contains **no NRG executable and no copied NRG
`task_setup` tree**.  Build NRG independently, then point the local laboratory
configuration to the resulting resources.

For convenience, the committed defaults assume an ignored local checkout at:

```text
<assistant-repository>/.local/NRG
```

but NRG may live anywhere.  Machine-specific paths belong in:

```text
config/laboratory.local.toml
```

See `docs/nrg-integration.md` and `docs/configuration.md`.

For a reproducible Windows 11 / WSL2 installation and validation procedure —
Intel oneAPI runtime handling, separate NRG computing-module/0D/1D builds,
machine-local configuration and acceptance checks — see
[`docs/wsl2-deployment.md`](docs/wsl2-deployment.md).

## Bootstrap

For a fresh ordinary installation only, after dependency/network approval (not a reinstallation of verified D2B lanes):

```bash
python3 scripts/bootstrap.py --dev
```

This creates `.venv/`, installs the Python packages in editable mode, and runs
read-only repository diagnostics.  It does **not** install or build NRG, Pi,
Node.js, or a Fortran compiler.

Then configure the external NRG installation:

```bash
nrg-lab-config init-local
# edit config/laboratory.local.toml
nrg-lab-config validate
nrg-lab-doctor --require-nrg
```

See `docs/installation.md`.

## Installed Python commands

```bash
nrg-lab ...
nrg-lab-config show
nrg-lab-config validate
nrg-lab-doctor
```

`nrg-lab-doctor` distinguishes source-repository readiness from external NRG
runtime readiness.  This allows bootstrap and repository tests to succeed on a
machine where NRG has not yet been built, while `--require-nrg` performs the
execution-readiness check.

## Scientific workspace

Active research artifacts are deliberately local and ignored by Git:

```text
campaigns/
runs/
agent_workspace/studies/<study>/
```

The repository therefore contains no current campaign and no user-specific
study.  Only the controlled study template remains committed.

See `docs/repository-policy.md` for the exact Git/research-artifact boundary.

## Staged analysis for large studies

The v0.6.0 release incorporates the v0.5.9 staged-study analysis patch.  For
campaigns larger than 50 cases, newly written or materially changed study
analysis must be validated on a bounded representative pilot before trusted
full-campaign execution.  Pi exposes:

```text
nrg_study_pilot_plan
nrg_run_study_pilot
nrg_run_study
```

Pilot selection is deterministic and uses logical-identity-space coverage rather
than simply taking the first N cases.  Pilot validation is tied to the exact
`analyze.py`, `analysis_config.toml`, and campaign `cases.csv` hashes.  See the
`nrg-study-analysis` skill and `docs/staged-study-analysis-v0.5.9-migration.md`.

## Validation

```bash
python -m pytest -q
nrg-lab-doctor
```

After configuring an NRG build:

```bash
nrg-lab-doctor --require-nrg
nrg-lab-config validate
```

## User guide

For end-to-end manual and Pi/agentic workflows, see
[`docs/user-guide.md`](docs/user-guide.md).

See `docs/validation.md`, `docs/release-v0.7.0.md`, and `docs/repository-creation-checklist.md`.

## Two-workspace integration (A1.3b)

Development and Science are separately addressable through a lead-owned
workspace registry, lane-scoped grants, derived receipt namespaces, a
fail-closed scientific admission fixture and an approved science release
adoption boundary. The mechanisms were subsequently commissioned within bounded fixtures and independently staged in D2B. This description does not
install a live grant, promote a release, launch production science or qualify
G. See [`docs/two-lane-integration.md`](docs/two-lane-integration.md).
