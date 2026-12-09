# Capabilities, evidence and qualification history

**December candidate increment:** the ordinary 0D build capability has a real Development build result; Science and runtime/scientific acceptance are pending. The D2B evidence and historical fixture scopes below remain unchanged. See [build milestone](nrg-build-milestone.md).

**D2B baseline, reviewed 2026-12-02.** This is an evidence/status catalog, not authorization. A source declaration is not proof of actual live registration. See [architecture](architecture.md), [workflow tutorial](workflows.md), [ordinary user guide](user-guide.md), and `AGENTS.md`.

## 1. Status definitions

**Demonstrated** means an actual bounded operation was completed in a specified environment and scope. **Conditional ordinary** means implemented in the ordinary tool surface, with prerequisites and live approval; not newly qualified in the staged lanes. **Commissioned** means the actual historical fixture or transport was accepted, not a production grant. **Dormant** means implemented/staged but not activated. **Blocked** means a required capability/authority remains unresolved. Test results are source/profile-specific; do not transfer a PASS to changed source or a different operation.

## 2. Capability matrix

| Capability | Status | Mechanism, evidence and limitation |
|---|---|---|
| Read-only evidence interpretation and experiment design | Demonstrated (one normal Pi session) | One actual read-only scientific lead run, exit 0, no model-controlled tools. Exploratory report accepted with scientific corrections; served-model identity and usage not independently verified. |
| Discovery and inspection | Conditional ordinary | `nrg_lab_info`, `nrg_list_campaigns`, `nrg_list_studies`, status/identity/summary; inspect actual registered tools and pinned runtime. |
| 0D/1D campaign design and preparation | Conditional ordinary | `campaign_generator_0d.py`, `campaign_generator_1d_flame.py`, bridge and design skill. Historical native acceptance exists for scoped cases; no blanket current native approval. |
| Campaign lifecycle | Conditional ordinary | Runner start, pause/resume, stop, selected case and attempt identity, append/extension/composite; approvals and valid resources required. Raw output is protected. |
| Quasistationarity | Conditional ordinary | Online controller and independent history audit; online stop writes `run_control.stop` and NRG consumes it. Physical classification is not termination reason. |
| Portable compute transfer | Conditional ordinary | Bundle export/portable executor/import; machine linkage separate from case identity; binary restart compatibility mandatory. Not an authenticated remote mission grant. |
| Reproducible analysis | Conditional ordinary | Study templates, pilot selection, hash-bound pilot, per-case extraction and aggregation; raw-data integrity wrapper. |
| Guarded development | Conditional ordinary | `dev_transactions.py`, isolated worktree, path allowlist and self-protected TCB, session-bound standing authorization; named tests, explicit candidate commit/discard. Not arbitrary source edits or autonomous promotion. |
| Ordinary profile-driven NRG build | Development demonstrated; Science pending | `nrg_build_plan` / `nrg_build_execute`; reviewed 0D profile, installed CVODE/CGNS/HDF5, fresh confirmed build and evidence. See [build milestone](nrg-build-milestone.md). No runtime/science acceptance. |
| Specialized interface build/equilibrium/L0/G2-L1 | Conditional narrow | Actual typed source-specific tools; exact pins, fresh output and operator confirmation; no arbitrary Fortran edits or generic native permission. |
| Private typed GitHub bridge | Commissioned | A1.2 and OC2/OC4 actual exchanges; immutable claims, receipts and replay prevention; actual later PR/API identity proof. ACL-only legacy path weaker. Currently dormant in staged lanes. |
| Specialist delegation | Commissioned | A1.3, OC5 scientist and architect; `role_dispatch.py` digest-pinned policy, trace and result custody. R5 remains a gate for permanent live dispatch; observed usage not hard billing. |
| Local autonomous Development | Commissioned | OC5B v1.1 lead -> local admission -> worker -> frozen tests -> architect -> lead. Exactly one arithmetic fixture, not general jobs; `local_development.py` and `local_continuation.py` need narrow generalization. |
| Independent lane ownership and grants | Commissioned / staged | A1.3b registry, scoped grants/claims/receipts, release selection; D2B separate clones and offline environment. No active registry or CURRENT. |
| Release adoption and rollback | Commissioned | OC3 isolated fixture adoption, invalid/active/failed smoke refusal, rollback verified. No permanent Science adoption yet. |
| Optional external advisor | Dormant | `advisor.py`, `advisor_cli.py`, private transport, checkpoint/outbox/advice/reconciliation. R4 provenance/freshness/privacy and actual host hook/transport qualification outstanding. |
| General local mission admission | Blocked | No approved generalized permanent adapter; historical native and arithmetic adapters quarantined. No use of system Python as fallback. |
| Native 0D/reference supervisor | Engineering source/commissioned components only | `nrg_mission` typed specification, child deadlines, first fault, archive; strict aggregate storage and escaped-child containment unqualified. Exact-time Cantera route incomplete. |
| General 1D/native supervised missions, automatic Fortran core development | Planned / blocked | Ordinary 1D campaign tooling is different from the not-yet-qualified generic mission adapter. Reviewed source/build and scientific gates required. |
| Historical cleanup | Not executed | Needs verified replacement, custody and exact destructive approval. Never infer cleanup from public Git hygiene. |

## 3. How the current architecture was achieved

| Stage | Actual achievement | Boundary retained |
|---|---|---|
| v0.5.x–v0.7.0 | Portable NRG integration, deterministic campaign runner, study protocol and staged large-study analysis; ordinary Pi tools and skills. | Historical validation and release docs are not present-lane qualification. |
| A1.1 | Isolated LAB/NRG, generalized role context, dual-horizon/incremental features, independent build/disposable smoke; historical 673 passed, 3 skipped, 27 subtests. | Not current release or production native acceptance. |
| A1.2 | Real private GitHub typed exchange, single durable claim, bounded child, ledger and evidence. | Legacy ACL-only submitter metadata not individual authentication. |
| A1.3 | Frozen acceptance, pinned read-only specialists, export/telemetry/lifecycle, explicit G blockers. | Sampled bytes and process-group limitations. |
| A1.3b | Separate lanes, budgets/grants/claims, fixture admission, atomic release selection and rollback. | Cooperative same-user separation. |
| OC1 | Autonomous bounded implementation correction and recovery with frozen tests. | STOP history preserved; no broadened authority. |
| OC2 | Authenticated actual remote Development service, one retained reviewed candidate and closed grant. | Exact fixture, no general write/shell/push/merge. |
| OC3 | Approved isolated release adoption, refusal on active/incompatible/failed smoke, verified rollback. | Fixture only. |
| OC4 | Authenticated remote Science service, successful fixture and unsupported-operation HOLD, single-use grants closed. | Not native CFD or local lead qualification. |
| OC5A | Local Pi hypothesis, prospective prediction and two probes; independent scientist review identified missing capability. | Arithmetic fixture, no real solver; full critique delivery corrected subsequently. |
| OC5B v1/v1.1 | v1 STOP on real UTF-8 argument limits; v1.1 bounded interface correction. Actual lead/worker/test/architect/custody/lead loop completed without intermediate operator command. | 100.293 s, 203,124 cumulative reported tokens incl cache, 136 accepted focused tests. One fixture file, not whole-adapter production qualification; no promotion or resumed Science on generated capability. |
| D1 | Private consolidation, inventory/cleanup manifest, focused offline regression and independent review. | Architect HOLD, no release authorization. |
| D2A/D2B | Source correction and portable profile, separate inert staging; guarded publication from actual public ancestry with fresh readback. | D2B accepted exact source, 1063 passed/3 expected optional skips on pinned host. No operational authority. |
| D3 preparation/review | Proposed new evidence session, seven independent blocking findings; repair wrappers stopped twice and returned no source changes. | Retained as rejected/suspended private development history. No activation or reuse as trust root. |
| Scientific lead (2026-12-02) | Normal Pi print session interpreted existing scientific records and selected a reference-resolution investigation. | 51 s reported, no tool calls, no new CFD; accepted exploratory only. |

The successful OC5B fixture used 57,059 fresh input, 135,552 cached input and 10,513 output tokens across lead, worker and architect. These are reported usage counters, not billing evidence; tasks of different complexity cannot be compared as controlled performance benchmarks. The ordinary scientific session intentionally used text mode, so comparable token accounting is unavailable. The appropriate performance measure is validated scientific results per active researcher hour, including failed attempts and transfer overhead.

## 4. Validation layers

Default `tests/conftest.py` excludes the historical OC5B local development module, two native/reference replay modules and the live RPC module. Three optional individual tests skip without historical/local-resource opt-ins. Use explicit `--historical-replay`, `--native-replay`, `--live-model`, or `--local-resources` only under appropriate scoped authorization; never replace missing real historical fixtures with invented ones and call it qualification. The accepted D2B suite is 1063 passed, 3 expected skips (Python 3.12.3, pytest 8.3.5). No new regression execution is claimed here. Related tests include `test_dev_transactions.py`, `test_a1_3_role_dispatch.py`, `test_a1_3b_workspaces.py`, `test_oc3_release_boundaries.py`, `test_oc4_science_intake.py`, `test_oc4_science_session.py`, `test_oc5_local_lead.py`, `test_oc5b_local_development.py`, `test_nrg_mission_*`, `test_nrg_control_transport.py`, `test_d2a_advisor.py`.

Use six separate verdicts: static (source/schema), build (exact binaries), runtime (actual execution/controls), science (numerical/physical validity), custody (exact evidence and verified transfer), operational (admission/authority/closeout). Unknown is not PASS. A model-generated receipt is evidence, not owner approval.

## 5. Remaining deployment constraints

G blockers B1 strict aggregate storage, B2 escaped descendants, B3 native authority, B6 KSC32 prefix control/step equivalence and B7 exact timestamp reference worker remain unresolved. The independent D3 review also found original-evidence provenance, incomplete end-to-end pinning, trace/runtime identity, missing registration prerequisite, grant closure, group cleanup and peak/receipt commit defects in the suspended candidate. Those defects are not proof that all D2B paths are broken, and suspending that candidate does not waive relevant requirements for its replacement. R4/R5 stay dormant. A smaller evidence-based pilot may be separately approved without relabeling G as passed.

## 6. Evidence navigation and current priorities

The public matrix is a scoped summary. Maintain an operator-owned private register linking each accepted capability to exact historical revisions, acceptance records and retained artifacts; do not put private receipts, traces or host paths in public Git. Unavailable original receipt bytes are explicitly marked as such, never replaced with an invented receipt. The documentation-only successor, if approved, has no new runtime qualification and is not an implicit change of either staged lane pin.

Priority: consolidate documentation and custody, perform scoped non-destructive inventory reconciliation, then address only demonstrated operational/scientific gaps. The original October roadmap is historical. The successful evidence-only workflow requires no permanent activation. Optional advisor/remote features remain dormant.
