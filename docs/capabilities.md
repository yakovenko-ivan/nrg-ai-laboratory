# Capabilities, evidence and qualification history

Current scope for v0.8.0. **Demonstrated** means an actual bounded operation was completed in a specified configuration. **Conditional ordinary** means implemented and available when prerequisites, live registration and approvals are verified. **Commissioned** denotes a scoped historical fixture, not a production grant. **Dormant/HOLD** means no current operational authority. Unknown is not PASS.

## 1. Status definitions

A source declaration is not registration; registration is not permission; a successful process is not scientific validation. See [release record](release-v0.8.0.md) for dated evidence and [AGENTS.md](../AGENTS.md) for mandatory rules.

## 2. Capability matrix

| Capability | Status | Scope |
|---|---|---|
| Operator dependency provisioning | Demonstrated reference configuration | ifx/GCC, SUNDIALS, HDF5, CGNS; fresh-host reproduction not yet independently executed |
| Ordinary NRG build | Demonstrated in both lanes | `nrg_build_plan` / `nrg_build_execute`, 0D ignition interface, Release/ifx, installed libraries; no 1D build authority |
| GitHub-mediated source handoff | Demonstrated | Published reviewed source; independent Science fetch and build |
| 0D campaign design, preparation and run | Demonstrated | Fresh three-backend KSC25, verified native final time, one thread/one case at a time |
| Reference generation and study | Demonstrated | Exact mechanism conversion, Cantera 3.2.0 and time-resolved comparison in a local study |
| Scientific interpretation | Demonstrated | Independent recomputation from exported KSC25 data; transient acceptance and full raw custody open |
| Other ordinary campaign/analysis tools | Conditional ordinary | 1D preparation/run with independently verified runtime, lifecycle, physical termination, append, staged large-study analysis, portable transfer. Not requalified wholesale by this release |
| Guarded Development | Conditional ordinary | Isolated worktree, exact path/test policy, interactive approvals; no automatic publication |
| Specialized equilibrium/L0/G2-L1 tools | Conditional narrow | Separate exact authorizations, no general native grant |
| General supervised native/reference admission | HOLD | G blockers B1/B2/B3/B6/B7 remain; ordinary KSC25 is a distinct route |
| Autonomous Development/remote Science/role dispatch/release-store selection | Commissioned, dormant | Historical bounded fixtures only; no live general admission or CURRENT |
| External advisor | Dormant | Optional, not a prerequisite for useful ordinary research |
| Historical cleanup | Separate scope | Earlier D4 closure confers no new deletion authority |

## 3. How the current architecture was achieved

The v0.5–v0.7 ordinary laboratory established deterministic research tools, staged analysis and portability. A1/OC1–OC5 exercised bounded autonomy components; D2B consolidated portable source and separate inert lanes. D3 was rejected/suspended. December development added the confirmed NRG build route, operator-installed libraries, GitHub handoff and independent Science use. The full earlier [qualification history](https://github.com/yakovenko-ivan/nrg-ai-laboratory/blob/4bd76adc3691bcc68b074626a7d944482325ed5c/docs/capabilities.md) is preserved at its original revision; no earlier test or fixture was repeated for this release.

## 4. Validation layers

Default portable tests are distinct from opt-in historical, native-replay, local-resource and live-model profiles. Exact D2B historical result: 1063 passed, 3 expected skips. The build milestone added 26 focused tests; the final release candidate requires its own default-suite result. Retain separate static, build, runtime, scientific, custody and operational verdicts. Do not carry historical numerical results or test totals forward as new execution evidence.

## 5. Remaining deployment constraints

No general admission, automatic Fortran core editing, broad compiler/platform claim, 1D build qualification, CGNS write/readback or chemistry-only performance qualification follows from the demonstrated 0D workflow. Strict aggregate storage, escaped-child containment, native authority and the G-specific prefix/reference requirements remain unresolved. Keep optional supervisor and advisor features dormant unless separately approved and qualified.

## 6. Evidence navigation and current priorities

See [v0.8.0 release record](release-v0.8.0.md), [build milestone](nrg-build-milestone.md) and [documentation index](documentation-map.md). Keep full source/build/run/reference identities and raw evidence in private custody. Next scientific work should address the observed transient discrepancy and sampling requirements; no new infrastructure project is implied.
