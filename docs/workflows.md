# Workflow tutorial — practical use and limits

**Baseline:** D2B, 2026-12-02. Read [architecture](architecture.md) and [capabilities](capabilities.md) first. Examples marked conditional are walkthroughs, not permission to operate the inert permanent lanes. `AGENTS.md`, actual tool signatures, configuration, approved paths and live policy govern. No procedure here authorizes publication, deletion, new grants, native runs or trusted edits. Start with [getting started](getting-started.md) and [worked 0D/1D campaigns](worked-campaigns.md) for explicit input decks, CLI stages and acceptance checks. The [user guide](user-guide.md) is the detailed conventional command reference.

## 1. Which workflow should I choose?

| Objective | Workflow | Availability |
|---|---|---|
| Interpret existing scientific results and choose next experiment | A | Demonstrated without tools |
| Discover a configured laboratory and inspect existing study | B | Conditional ordinary |
| Design/preview new 0D/1D campaign | C | Conditional ordinary |
| Execute/monitor approved case campaign | D | Conditional ordinary; requires actual configured native runtime and approval; not staged D2B |
| Analyze large completed campaign | E | Conditional ordinary, exact study pilot gate |
| Run prepared campaign on another compute host | F | Conditional ordinary portable transfer |
| Repair an approved unprotected LAB feature | G | Conditional guarded interactive development |
| Have lead autonomously delegate implementation/testing/review | H | Commissioned OC5 fixture, generalized permanent admission pending |
| Adopt reviewed feature in Science | I | Commissioned OC3 fixture, permanent CURRENT inactive |
| External advice / authenticated remote jobs | J | Historical scoped qualification; current switches off |

## A. Read-only scientific lead — demonstrated

Use this when the scientific question can be resolved with compact existing evidence. The researcher specifies a decision, not a tool chain. Select exact original records; record member/filename, size, hash, units, coverage and known gaps. Recompute file hashes before invoking the model. Work in a private local evidence directory; use only the intended model/provider, approve the selected data transfer, and disable extension/skill/package/context/MCP discovery and all tools. The completed case used normal Pi print mode, `--no-session -ne -ns -np -nc --no-mcp --no-tools`, explicit `--model`, `--thinking medium`, text output and `@file` inputs. Use only a verified installed Pi version and exact flags confirmed locally. The host command should have a deadline, fresh output path and retained stderr; never substitute a model or retry silently. Text mode lacks complete observed usage and independent served-model attestation. This is not a permanent admission or containment test.

Example prompt (paste in a scoped no-tool session with verified inputs):

> Act as NRG scientific lead. Compare the retained temperature, pressure and species histories for the specified states. Distinguish common-raw-time backend differences from differences against the independent reference. Form competing falsifiable hypotheses, identify missing pins and select one smallest discriminating experiment. State the prospective acceptance metrics and uncertainty; do not invent missing fields, run anything, modify source, or claim a capability gap without evidence. Return one report, one recommended next action and separate static/build/runtime/science/custody/operational verdicts.

Actual example: a read-only scientific lead compared three retained homogeneous-reactor benchmark states using selected screening summaries and direct backend comparisons. Pi returned a report in 51 s and chose a reference-resolution investigation, recognizing missing Cantera/setup/postprocessor provenance. Exact scientific input pins and state-specific results remain in private study custody. Corrections: similar maximum error against a common reference is not trajectory agreement; convergence need not be monotonic; persistent discrepancy does not uniquely imply common model differences; reference runtime not inferable from NRG timing. Next scientific action is a read-only pin audit and exact-time reference capability check, not an authorized experiment. This is real useful scientific progress without adding orchestration code.

## B. Inspect an already configured ordinary laboratory

Prerequisites: approved checkout, verified local Python interpreter/configuration, verified live registry, and read-only access to the named workspace. A staged inert lane is not an ordinary activated laboratory. For a qualified ordinary installation the equivalent existing CLI commands (from the designated LAB root) are:

```bash
.venv/bin/python -m agent_workspace.lab_bridge lab-info
.venv/bin/python -m agent_workspace.lab_bridge campaign-list
.venv/bin/python -m agent_workspace.lab_bridge study-list
```

Pi prompt:

> Inspect the configured laboratory with `nrg_lab_info`, `nrg_list_campaigns`, `nrg_list_studies`. Locate the exact study requested; read only its structured summary and provenance. State any missing references, no builds, runs, writes or changes. Return one next action.

Stop if live policy, interpreter, root or input pin is unknown. Do not guess paths. The ordinary extension source supports an environment override and a fallback interpreter; a permanent lane must bind the verified venv explicitly. Use `/nrg-tools` (if registered in actual Pi) to inspect active tool names; registration is not permission. See [Pi integration](pi-integration.md).

## C. Design a campaign without computing it

Example: outward hydrogen-air flame in planar/cylindrical/spherical geometry. Define concentration, mechanism, initial temperature/pressure, wall/outlet conditions, ignition-region model, spatial/time resolution, domain, physical termination, transport options, observable and hypothesis. A concrete state card must be approved; no numerical values are prescribed here. Use `nrg_campaign_preview` and campaign design skill; for a genuinely new definition, write only the permitted scientific workspace path. Preview returns cases and identities; it does not prepare or run them. Both generators may initialize configured output roots; 0D additionally requires validated preparation runtime. See worked campaigns for the source-only preview limitation. The 1D ordinary generator is available; that does not make the general mission native adapter 1D-qualified.

> Design a flame-propagation campaign with the supplied state card. Establish identity axes versus attempt-tunable controls. Preview the cases and check that all necessary observables and termination metadata are available. Do not generate, prepare, build or launch CFD. Report the scientific question and minimum informative subset.

The existing [user guide](user-guide.md#8-stage-0-define-and-preview-a-campaign) gives the manual preview syntax. Generation, preparation, native start are distinct approved transitions.

## D. Execute an approved conventional campaign

This workflow is for an already qualified ordinary configured lab, not a route around G or D3. Verify external NRG source, package-interface and computing_module hashes, actual parser cwd/task_setup, consumed controls, expected outputs, exact cases, wall/space bounds, and operator approvals. Use `nrg_campaign_generate`, `nrg_campaign_prepare_cases`, `nrg_campaign_identity_inspect`, then `nrg_campaign_start` with confirmation. Use structured `nrg_campaign_job_status`, `nrg_campaign_execution_summary`; use pause/stop tools under policy. If the goal is physical quasistationarity, choose the reviewed physical termination path with its profile and validate independently from raw history. Do not infer native final time from last saved row. Preserve STOP and failed attempts. No unapproved retry; completed logical cases ordinarily remain protected. Reset is a distinct destructive exception requiring exact plan approval; append for new identities. Compare actual finite solutions against independently converged references and invariant criteria before calling science PASS. See user guide Parts I/II for complete syntax.

## E. Analyze a completed study

> Create a study for the approved analysis question using `nrg_create_study`, the study protocol and appropriate skills. Preserve raw runs. For a materially new analysis on more than 50 cases, call `nrg_study_pilot_plan`, run `nrg_run_study_pilot` on the exact returned representative cases, verify required per-case fields and numerical definitions, then run `nrg_run_study` only if the current pilot is valid. Read `nrg_read_study_summary` and distinguish physical conclusions from diagnostic plots.

Pilot selection uses deterministic identity-space coverage (not a statistical sample). Changes to analysis code/configuration or cases invalidate the marker. Prefer resumable per-case extraction, then aggregation; do not re-read all histories merely for plotting. Incomplete cases must be listed or explicitly excluded with justification. Raw files, provenance and report remain together. See [study protocol](../agent_workspace/STUDY_PROTOCOL.md).

## F. Transfer a prepared campaign to a compute host

Use `nrg_campaign_export_bundle` after approved preparation. Portable executor on the target validates bundle, machine-local runtime configuration and compatible NRG build. Only approved machine linkage fields may change; do not alter case identity, hashes or portable executor. Operator runs validated `validate`, `run`/`resume`, optional `pause` on target with agreed limits. Pack results with `portable_executor.py pack-results`; verified `nrg_campaign_import_results` returns them to LAB. Restart checkpoints require compatible binary/runtime schema/kinds/endianness. Transfer receipts and independent hash readback are mandatory; copying raw files blindly is not a verified import. This is not a Pi-controlled remote shell or authenticated remote job grant. See [user guide](user-guide.md) for precise command flags.

## G. Guarded infrastructure development — researcher-supervised

Use only a qualified Development session, a clean pinned baseline and owner-approved task/paths. Ordinary tool `nrg_dev_transaction_start` creates an isolated worktree and session-bound expiring standing grant after UI confirmation. Use `nrg_dev_status`, `nrg_dev_read`, `nrg_dev_edit`/`nrg_dev_write` or separately confirmed `nrg_dev_apply_patch`, then `nrg_dev_diff`. `nrg_dev_test` accepts named profiles and exact allowed tests; run diff_check and applicable pytest before candidate commit. The tests execute candidate code as local user, not in OS sandbox. `nrg_dev_commit` requires current-tree validation and explicit confirmation; it commits only the isolated branch. Discard requires distinct confirmation and may remove candidate data. Do not edit self-protected TCB paths, bypass allowlists, publish, merge or promote. If the required path is forbidden, record the capability gap and request owner-reviewed trusted-source process, not a broader prompt.

Example objective: fix one reproducible analysis regression with exact failing case, allowed file/test paths, baseline tree, desired output, targeted negative test and stop-on-first-unexpected-fault condition. Review exact diff and evidence before deciding adoption.

## H. Autonomous capability development — historical demonstration

The OC5B v1.1 sequence is the model for future permanent jobs, not an executable tutorial for an arbitrary change today:

```text
lead reviews evidence -> capability request (data only)
 -> local continuation validates exact approved objective
 -> DevelopmentSupervisor creates isolated candidate
 -> worker edits authorized file -> frozen tests
 -> independent architect reviews exact candidate
 -> retained candidate/receipts -> lead reconciles and closes
```

The accepted historical job was `exhaustive-check`, one file `nrg_mission/fixture_exhaustive.py`, fixed oracle/numeric tests. Its result did not prove arbitrary development or native Science. Reuse libraries and fixed dispatch; generalize only with reviewed owner-approved job specification, immutable test catalog, exact paths, budgets and safe closeout. Do not use the historical adapter as an operational entrypoint. No new commissioning run is requested.

## I. Release adoption — historical qualification, not active

Owner reviews source identity, frozen tests, compatibility, release manifest and exact independent review. Ensure Science idle, stage independent clone/venv using explicit pinned provisioner, run required smoke checks, confirm exact authority, select CURRENT atomically. Use `ScienceReleaseStore`, `adopt_release`, `rollback_release`, `select_for_new_mission` in `nrg_control/releases.py` only in qualified trusted operation. Failure retains evidence and refuses selection; approved rollback selects verified previous release. Source Git commit, public publication and reviewed candidate are three different events; none sets CURRENT automatically. D2B has no CURRENT selection.

## J. External advisor and remote execution

Advisory: save bounded sanitized checkpoint -> optional explicit publish/receive using dedicated private checkout -> exact fresh readback -> treat reply as data -> reconcile accepted/rejected/deferred with rationale. A network failure retains local outbox and need not halt permitted scientific work. Remote mission: separately enabled authenticated immutable request/head, exact grant, freshness/replay checks, claim before execution, bounded job and terminal receipt. Both currently dormant; never place private evidence, credentials, raw traces or local identity into public source. Do not enable either merely to complete routine local analysis. See [operational deployment](operational-deployment.md).

## Closing a workflow

Return one compact result with source/runtime/input identities, scope, six verdicts, decisive fault or limitations, retained artifact paths/hashes, observed resources and authority closure. A missing record is unknown, not revoked. Preserve original STOPs. Next action should follow actual evidence, not another speculative wrapper.
