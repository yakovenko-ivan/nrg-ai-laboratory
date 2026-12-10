# NRG AI Laboratory Assistant

A controlled agentic research layer for the external [NRG CFD package](https://github.com/yakovenko-ivan/NRG). Pi coordinates numerical experiments; deterministic laboratory tools build NRG, generate and execute cases, and preserve scientific evidence. The researcher specifies objectives, approves bounded operations and evaluates conclusions.

**v0.8.0** — the ordinary agent-operated 0D build-to-analysis workflow has been demonstrated independently in Development and Science. See [release record](docs/release-v0.8.0.md) for the exact qualification scope. General supervised admission remains on HOLD; a source release is not a permission grant.

## Start here

| I want to… | Read |
|---|---|
| Understand the laboratory | [Architecture](docs/architecture.md) |
| Install it on a workstation | [Installation](docs/installation.md), [operator provisioning](docs/operator-provisioning.md) |
| Build NRG and start my first study | [Getting started](docs/getting-started.md) |
| Design, run and analyze campaigns | [Workflows](docs/workflows.md), [worked campaigns](docs/worked-campaigns.md) |
| Configure paths or inspect tools | [Configuration](docs/configuration.md), [tool reference](docs/tool-reference.md) |
| Develop and publish a capability | [Development and release workflow](docs/development-release-workflow.md) |
| Check supported operations and evidence | [Capabilities](docs/capabilities.md), [release record](docs/release-v0.8.0.md) |

[Complete documentation index](docs/documentation-map.md) includes detailed command references and historical material. Agent behavior is governed by [AGENTS.md](AGENTS.md), live policy and explicit approvals, not by examples in the documentation.

## How it works

```text
Researcher → Pi → registered laboratory tools → NRG / analysis
              ↑                               ↓
              └──── verified evidence and report

Development → reviewed GitHub source → Science independently builds and verifies
```

The operator installs compilers, native libraries and Python environments. Pi requests an NRG build through the approved build tools; it does not install dependencies or change trusted source during ordinary research. Each lane has its own LAB and NRG checkout, virtual environment, build and research state. Versioned system dependencies may be shared on one host. No Development executables are copied into Science as a substitute for independent verification.

## What the repository contains

- `.pi/`: tool integration, scientific skills and role definitions.
- `agent_workspace/`: trusted bridge, build and development operations, study protocol and template.
- `campaign_tools/`: deterministic generation, execution, control and portable transfer.
- `nrg_analysis/`: configuration, analysis, provenance and scientific utilities.
- `nrg_control/`, `nrg_mission/`, `commissioning/`: scoped engineering/commissioning components; not automatically enabled services.
- `tests/`, `config/`, `docs/`: regression tests, portable configuration and documentation.

NRG sources and task resources remain in the upstream project. A fresh LAB clone intentionally contains no solver executable or research results. Local `.local/`, `.venv/`, `campaigns/`, `runs/` and user studies are not public repository content. See [repository policy](docs/repository-policy.md).

## Validation and support

Use the verified lane interpreter for `python -m pytest -q` (default portable profile) and `nrg-lab-doctor`. Read-only diagnostics check configuration and file readiness, not scientific accuracy. Native execution additionally requires verified runtime identity, dynamic linkage, exact inputs and live approval. Historical/native/live-model test profiles are separately gated.

The reference host and scope are recorded in [v0.8.0 release notes](docs/release-v0.8.0.md). A new platform, compiler, mechanism or operating mode is not automatically qualified by that record.
