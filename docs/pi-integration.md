# Pi integration contract — ordinary extension

For the demonstrated no-tool evidence session, see [getting started](getting-started.md#1-read-only-evidence-session). The ordinary extension is a different profile.

> **Scope:** conventional extension contract; source presence does not establish current Pi registration. See [current architecture](architecture.md) and [tool reference](tool-reference.md). For ordinary lane operation bind the actual lane venv and policy explicitly; do not rely on interpreter fallback or load quarantined adapters.

The NRG AI Laboratory Assistant uses a project-local Pi extension and project
skills while delegating laboratory state changes to trusted `nrg_*` tools.

## Project-local resources

```text
AGENTS.md
.pi/extensions/nrg-laboratory/
.pi/skills/
```

These are repository-relative.  Start Pi with this clone as the project so Pi
applies `AGENTS.md`, the local extension, and local skills.

## Python bridge

The extension invokes:

```bash
python -m agent_workspace.lab_bridge ...
```

and editable installation exposes the equivalent human-facing command:

```bash
nrg-lab ...
```

Interpreter precedence is:

1. `NRG_PYTHON`;
2. repository `.venv` created by `scripts/bootstrap.py`;
3. `python` from PATH as a compatibility fallback.

## NRG boundary

The Pi project does not own or modify the CFD solver source. NRG source,
`package_interface/task_setup`, and compiled solver/interface products belong
to the external NRG project. The reviewed `nrg_build_plan` and
`nrg_build_execute` tools request builds using an operator-owned local profile
and installed dependencies. Runtime selection remains separate. See
[operator provisioning](operator-provisioning.md) and [tool reference](tool-reference.md).

The trusted tool boundary is unchanged:

- campaign execution/reset/append/stop and provenance changes use registered
  `nrg_*` operations;
- raw data under `runs/` are experimental records;
- study-specific analysis is local under the configured studies root;
- the restricted shell is inspection-only;
- physical-completion campaigns use trusted physical-condition start tools,
  not the generic start path.

## Staged study-analysis tools

The integrated v0.5.9 analysis workflow adds three trusted study operations:

- `nrg_study_pilot_plan` — deterministic representative identity-space pilot
  selection;
- `nrg_run_study_pilot` — bounded pilot execution with raw-input integrity and
  hash-bound validation;
- `nrg_run_study` — full production execution, guarded for campaigns larger
  than 50 cases.

A current pilot marker becomes stale when `analyze.py`, `analysis_config.toml`,
or the source campaign `cases.csv` changes.  Pilot outputs are development
products and are not campaign-wide scientific evidence.

## Fresh ordinary installation only (not staged lanes)

Current build/runtime startup is in [getting started](getting-started.md). The commands below apply to fresh conventional environments, not a source synchronization of a verified lane.

```bash
python3 scripts/bootstrap.py --dev --init-local-config
source .venv/bin/activate
python -m pytest -q
nrg-lab-doctor
```

After building/configuring NRG:

```bash
nrg-lab-config validate
nrg-lab-doctor --require-nrg
nrg-lab lab-info
```

Then start Pi and use `/nrg-tools` to verify registered/active NRG laboratory
tools.

No campaign is expected in a clean source checkout.
