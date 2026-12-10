# NRG AI Laboratory — architecture and operational boundaries

## Operating views

**Demonstrated ordinary route:** researcher → Pi → registered tools → independent lane-local NRG build → campaign preparation/execution → reference and study → report. v0.8.0 records the scoped 0D demonstration; actual readiness and confirmation remain required.

**Separate future route:** typed supervisor/admission, specialist dispatch, release-store CURRENT, authenticated remote missions and advisor integration are engineering or commissioning components. None is automatically activated by the ordinary route. See [capabilities](capabilities.md) and [release record](release-v0.8.0.md).

## 1. Purpose and design principles

Maximize validated scientific progress per active researcher hour. The researcher defines the problem, criteria and authority; Pi manages the workflow; deterministic code enforces the supported operations. A successful process exit does not prove a scientific result. Introduce reusable capability only for an observed scientific gap, with the smallest remedy and independent acceptance.

The product modes are research with a frozen solver (Mode 1), reviewed NRG numerical-core development (Mode 2), and LAB capability development (Mode 3). The permanent lanes are different: Science uses reviewed software; Development changes and qualifies software. Mode 2 is not an ordinary-session authorization to edit Fortran.

## 2. Logical architecture

```mermaid
flowchart TD
  R[Researcher: objectives and approvals] --> P[Pi]
  P --> T[Registered typed tools and skills]
  T --> B[Trusted bridge / build / campaign runner]
  B --> N[External NRG solver and interface]
  B --> A[Study analysis and independent reference]
  N --> H[Raw histories and status]
  H --> A
  A --> P
  D[Development: reviewed implementation and tests] --> G[GitHub: exact candidate source]
  G --> S[Science: independent build and real verification]
  S --> R
  O[Operator: compiler and native / Python dependencies] --> D
  O --> S
```

A separate tool-free evidence session may interpret selected retained data without providing any execution capability. No model response, skill, role file, or advisor message grants authority.

## 3. Source and component responsibilities

| Component | Responsibility |
|---|---|
| External NRG | Fortran solver, physics, kinetics, interfaces and task_setup |
| `AGENTS.md` | Binding ordinary-session instructions; not an OS sandbox |
| `.pi/extensions/nrg-laboratory/` | Typed tool schemas, confirmation and restricted shell |
| `.pi/skills/` | Reusable campaign and analysis procedures |
| `agent_workspace/lab_bridge.py`, `nrg_build.py` | Deterministic bridge and profile-driven confirmed build |
| `campaign_tools/` | Definitions, identity, preparation, runner, control and transfer |
| `nrg_analysis/` | Configuration, numerical utilities, validation and provenance |
| `agent_workspace/studies/` | Local hypothesis-specific code and results; only template tracked |
| `agent_workspace/dev_transactions.py` | Guarded isolated candidate worktree, tests and commit/discard |
| `nrg_control/`, `nrg_mission/`, `commissioning/` | Separate engineering/commissioning mechanisms, not enabled by ordinary operation |
| `config/`, `tests/` | Portable defaults, policies and regression suite |

### Model roles and effective policy

Pi is the ordinary local coordinator. Evidence, scientist and architect roles are available as definitions; effective dispatch must bind actual model/tool/policy identity and requires separate qualification. The author of a change is not its independent acceptor. External advice is optional and cannot change permissions or verdicts.

## 4. Physical deployment and ownership

Use separate lane roots, each containing an independent `LAB/` checkout with `.local/NRG/` and `.venv/`, plus a sibling `build/`, runtime and state storage. Scientific outputs stay within Science. Development worktrees do not replace the Science source or its binaries. The operator owns installed compilers/libraries and control records outside mutable candidates. Separate same-user WSL directories are cooperative isolation, not OS-level containment. See [operational deployment](operational-deployment.md).

GitHub is the handoff: source/tests/docs and pins, not local profiles or executable bytes. Independent Science reconstruction from the exact published source provides reproducibility on the same host, not second-host qualification.

## 5. Authority model and trust boundaries

- Operator provisions dependencies, configures profiles, selects runtime and approves exact operations. Ordinary agents use registered tools, not arbitrary shell or trusted edits.
- Build, preparation, launch, reset, publication, promotion and deletion are separate boundaries. Build success alone does not select a runtime.
- Guarded Development allows reviewed paths and named tests in an isolated worktree; self-protected paths require an out-of-band review. Candidate Python runs with local-user permissions.
- Science reports trusted-infrastructure failures to Development; it does not repair them in place. No automatic retries or promotion.
- General supervisor, registry/CURRENT, remote and advisor routes remain separately gated. No claimed hard aggregate quota or escaped-process containment.

## 6. Scientific data flow and provenance

Question and prospective criteria → state card → definition/preview → generated cases → confirmed preparation → verified launch → raw history/status → study → independent checks → report and next decision. Keep source/inputs/build/runtime hashes, native termination, raw-history custody, analysis identities and scientific metrics distinct. For >50 cases use the trusted representative pilot gate when required. Report actual units, resolution, uncertainty and missing data; no unsupported PASS from analysis code. See [study protocol](../agent_workspace/STUDY_PROTOCOL.md).

## 7. Permanent operation: implemented pieces versus missing links

The ordinary route is sufficient for explicitly bounded research. G remains HOLD and D3 is suspended; optional remote/advisor and permanent supervisor machinery remain dormant. The [historical architecture record](https://github.com/yakovenko-ivan/nrg-ai-laboratory/blob/4bd76adc3691bcc68b074626a7d944482325ed5c/docs/architecture.md) retains the detailed prior D2B/commissioning design. Do not treat it as a current backlog or invoke quarantined adapters to bypass a refusal.
