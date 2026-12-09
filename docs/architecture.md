# NRG AI Laboratory — architecture and operational boundaries

**December candidate:** [ordinary agent-operated NRG compilation](nrg-build-milestone.md) is demonstrated in Development, with independent Science verification pending. The operator owns [third-party provisioning](operator-provisioning.md); Pi owns confirmed build requests using installed dependencies. [GitHub-mediated milestones](development-release-workflow.md) pass reviewed source, not executables, between independent lanes. This narrower ordinary route does not activate the suspended D3 supervisor or imply a native science grant. The baseline descriptions below preserve D2B scope.

## Operating views

**Demonstrated now:** researcher → ordinary Pi evidence-only session → selected retained records → exploratory report. An independently configured and authorized conventional installation can also expose the ordinary campaign and analysis tools; that is conditional, not a claim about the staged lanes.

**Target:** researcher → Pi lead → bounded Science and Development operations → deterministic supervisor and release store. Optional specialists and advisor exchange are separately gated. Science and Development are ownership/execution domains, not competing agents. No selected CURRENT, general permanent admission or active dispatch is implied.

**Baseline:** D2B portable source consolidation, public commit `4b9da78a17715b1d83561b4fb5e0f32393e530ea`, tree `eb086be72c0262be0de445ce85cbc066b948f087`. Status reviewed 2026-12-02. Package version remains 0.7.0; this is a later source baseline, not a new release tag. This document describes the architecture and evidence status, not an execution grant.

## 1. Purpose and design principles

The laboratory is a research layer around the external Fortran NRG CFD package. Its objective is validated scientific progress per active researcher hour: formulate a question, define a reproducible experiment, execute through bounded mechanisms, analyze, retain evidence, and decide the next experiment. Do not equate autonomous execution, a successful process exit, or a passing fixture with scientific validity. Pi is the intended primary local orchestrator; the researcher owns scientific goals and authority. External ChatGPT advice is optional, not part of the execution critical path.

There are three product modes: scientific campaigns with frozen core (Mode 1), reviewed NRG numerical-core candidates (Mode 2), and laboratory capability development (Mode 3). The older [scientific modes](scientific-modes.md) document explains the goals, not blanket permission to perform all three. Two permanent lanes implement separation of research from changes to the laboratory. The modes and lanes are different concepts: Mode 1 can motivate a Development job, and a reviewed candidate is not an active Science release.

## 2. Logical architecture

```mermaid
flowchart TD
  R[Researcher: objectives and scoped authority] --> P[Pi scientific lead]
  P --> Q[Ordinary NRG tools / scientific skills]
  Q --> B[Python bridge and campaign tools]
  B --> N[External NRG solver and package interfaces]
  B --> A[Analysis, reference comparison, study evidence]
  A --> P
  P -. bounded capability request .-> C[Local admission and continuation]
  C -.-> D[Development supervisor: worker, tests, architect]
  D -. reviewed candidate .-> S[Release store and separate approval]
  S -. selected release .-> Q
  P -. optional sanitized checkpoint / advice .-> E[Private advisor transport]
  T[Trusted policy, registry, grants, receipts] --- C
  T --- S
```

Solid arrows show the established ordinary research design; dashed arrows represent the commissioned or intended permanent orchestration connections, not an enabled service. The actual evidence-only scientific lead can also run in normal Pi print mode without any model-controlled tools, receiving explicitly selected files. That bypasses the proposed live mission admission, not its authority checks: no privileged operation is available to that invocation.

## 3. Source and component responsibilities

| Component | Responsibility and boundary |
|---|---|
| External NRG repository | Fortran core, physics, kinetics, package interfaces, task setup, build outputs. Not vendored into LAB. |
| `AGENTS.md` | Ordinary-session instructions, trusted-source boundaries, approvals and scientific/custody rules. It is not by itself a security sandbox. |
| `.pi/extensions/nrg-laboratory/` | Ordinary tool registration; compact bridge calls, UI gates and restricted-shell policy. `index.ts` adds two ordinary build tools to the 50 D2B declarations. Verify effective registry before use. |
| `.pi/skills/` | Campaign design, 0D ignition analysis, plot data and study-analysis procedures. Skills supply knowledge, not authority. |
| `.pi/agents/` | Evidence, scientist, architect roles. Actual dispatch policy binds effective model, tools and role digest; frontmatter is not a grant. |
| `agent_workspace/lab_bridge.py` | Human CLI and Pi bridge. Dispatches typed operations to deterministic code. |
| `campaign_tools/` | 0D and 1D flame campaign generation; logical identity, attempts, append/extension/composite, runner, export/import and portable execution. |
| `nrg_analysis/` | Configuration, namelist/history parsing, chemistry, ignition, equilibrium, quasistationarity, time series, plotting data, validation and provenance. |
| `agent_workspace/studies/` | Local scientific analyses and reports. Only template is portable tracked study. Raw results remain experimental records. |
| `agent_workspace/dev_transactions.py` | Operator-confirmed isolated candidate worktree; guarded edits/patches, exact staged-tree testing, commit/discard. Policy in `config/dev_transaction_policy.json`. |
| `nrg_control/` | Typed transport, authenticated admission, worker and role dispatch, Development supervisor, local lead/continuation, lane registry/grants, release store, offline provisioning and advisor library. |
| `nrg_mission/` | Bounded mission spec, native/reference adapters, process monitoring, state and archive sealing. Native/reference engineering path is not a general operational grant. |
| `commissioning/` | Historical Pi adapters outside normal discovery; retain for review, not for routine activation. |
| `tests/` | Portable default profile plus opt-in native, historical, local-resource and live-model paths. |
| `config/` | Portable defaults and reviewed schemas/policies; machine-local overlays and private identities kept outside public history. |

### Model roles and effective policy

The lead is the mission coordinator, not a fourth specialist definition. `nrg-evidence` collects facts, exact source/artifact identities and coverage without changing data. `nrg-scientist` independently challenges hypotheses, numerical criteria and uncertainty. `nrg-architect` evaluates the smallest proven engineering gap and reviews candidate interfaces/tests. An implementation worker is a separately authorized candidate operation; an architect acting as implementer cannot independently accept its own work. The tracked role definitions under `.pi/agents/` describe defaults: evidence low-thinking DeepSeek, scientist and architect high-thinking GLM, architect default write/edit/bash in permitted candidate work. The effective digest-pinned role-dispatch policy, not those defaults, determines the actual invoked model, tool allowlist and deadline. Independent review must be read-only; the current staged lanes have specialist dispatch disabled. Do not treat role prompts as permission expansion.

## 4. Physical deployment and ownership

The D2B layout was staged as independent Git clones, not linked worktrees. It has no active registry, mission grants or selected CURRENT release. The staging receipt supports the following layout (home-relative paths are illustrative, not public identities):

```text
~/nrg-lab-science/
  LAB/                 fixed staged LAB; .local/NRG and .venv independent
  releases/            future reviewed release store and CURRENT selection
  build/ runtime/ state/  Science-owned execution and state locations
~/nrg-lab-dev/
  LAB/                 separate LAB; independent .local/NRG and .venv
  build/ runtime/ state/  Development-only locations
~/nrg-lab-supervisor/   operator-owned policies and staging plan
~/nrg-lab-evidence/     evidence index, eventual archive custody
legacy LAB/NRG and historical attempts  retained until verified retirement
```

The fixed staged LAB checkout is not a selected runnable Science release. The eventual active Science release is selected by the release store, with exact manifest, source/interpreter/binary identities and lane registry agreeing. Do not create a second operational route around it. Development produces isolated candidates, not modifications to selected Science. Supervisor policy, credentials and registry/grant authority must remain outside editable candidate trees. Same-user WSL separation is cooperative: this does not protect against a malicious arbitrary local process or guarantee aggregate quotas. Off-host backup is separate from local evidence storage.

The verified staging baseline used independent pinned NRG clones, independently copied Python 3.12.3 interpreters and pytest 8.3.5. This is a staging claim, not a native build, optional scientific-stack, Pi registry, or selected-release runtime qualification. Ordinary extension source can fall back to `python` if its venv is absent; do not rely on that fallback for a permanent lane. Verify exact interpreter and set the trusted configuration before a separately authorized activation.

## 5. Authority model and trust boundaries

* Researcher approves the actual operation and limits. Model output, job proposals, role definitions, remote advice and historical receipts do not grant rights.
* Ordinary research uses typed tools, current policy and UI confirmations; the read-only shell is for inspection, not a write/build/run backdoor. Candidate-authored tests run as the local user.
* Guarded development is distinct from autonomous Development. The former operates within interactive session-bound allowlists and self-protected paths; the latter uses a job, worker, frozen tests and architect through the supervisor. The OC5 local job is fixture-specific.
* Lane grants bind role/lane, job identity, paths, operation and budget; claim before execution; retain durable receipts; close authority on termination. A missing grant store is not evidence of revocation.
* Release adoption and rollback are separate operations requiring exact reviewed artifacts, acceptance, compatibility and idle Science; source publication is not release selection.
* Private remote admission requires authenticated repository/principal checks, immutable request/head, grant, freshness and replay protection. Legacy ACL-only transport is weaker. Remote mission intake, advisor publish and advice receive are distinct switches; all dormant in D2B.
* Checkpoint advice is bounded data only; it cannot change authority, budget, scientific verdict, selected release or execution. No secret transfer or arbitrary remote command execution.

## 6. Scientific data flow and provenance

```text
Question -> state card and criteria -> declarative campaign -> preview
  -> generated logical cases -> prepared inputs -> approved runner job
  -> immutable raw history/status -> bounded representative analysis pilot
  -> per-case extraction -> aggregation -> report -> verified custody
  -> smallest justified follow-up (or capability request)
```

Keep logical case, attempt and runner job identities distinct. Reuse an existing case by hash where equivalence is established; new identity axes require new cases. Never rewrite raw output to make a run look successful. Native termination is distinct from sampled final history time and physical classification. A stopped or finite inaccurate result is retained with the truthful verdict. For large studies (>50 cases), current pilot validation is tied to exact analysis source, analysis configuration and cases CSV. Study output and source pinning do not establish numerical accuracy.

A state card records mechanism and thermochemistry identities, composition basis, T/p, energy/BC, mesh/time controls, integration backend, tolerances, horizon, cadence, binaries and actual consumed inputs. Establish reference convergence, exact or documented time alignment, event uncertainty and conserved quantities before attributing errors. Use the six verdict categories: static, build, runtime, science, custody, operational. Report unavailable facts explicitly.

## 7. Permanent operation: implemented pieces versus missing links

The D2B code contains the necessary building blocks, but the live general-purpose admission path is not installed. OC5 local continuation hard-codes an arithmetic fixture, a one-file candidate and frozen tests. Do not invoke that fixture for real CFD, broaden it by editing only prompts, or install historical adapters. Generalize only the admitted operation demanded by a real scientific objective and retain the established supervisor/role machinery. D3 proposed a new permanent evidence session and activation controller; its independent review HOLD and two unsuccessful repair attempts remain private development history, not part of the D2B runtime. The design decision is to suspend that route and resume incremental development from D2B. See [capabilities](capabilities.md) and [workflow examples](workflows.md).

Before enabling general permanent autonomy, separately close the relevant admission, exact input/runtime binding, trace and registration, terminal authority, process cleanup and resource/receipt defects. Advisor provenance/freshness/privacy (R4) and specialist resource supervision (R5) are dormant until qualified. A bounded reference worker for exact NRG output timestamps is a real scientific gap; current `nrg_mission/reference_adapter.py` advances using `sim.step()` and returns a row/count summary, not a validated full exact-time trajectory. Strict G remains HOLD. No standing service, publication, promotion or deletion follows from this architecture description.
