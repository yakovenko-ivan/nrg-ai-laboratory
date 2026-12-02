# A1 1D spatial qualification plan (A1.5 preparation — planning only)

> **Scoped reference.** Retained design, procedure or release history; historical status and command examples do not qualify a current environment or authorize execution. See [documentation map](documentation-map.md) and [current capability status](capabilities.md).

**Status: PLAN, not authorization. No 1D production launch is permitted
on the A1 engineering grant alone.** This document prepares the 1D
adapter/qualification route required by the A1.3 mission supervisor, so
that a separately authorized spatial mission can proceed without new
operational controllers.

## Existing 1D infrastructure to reuse

* **Generator**: `campaign_tools/campaign_generator_1d_flame.py`
  (tested by `tests/test_campaign_generator_1d_flame.py`) — laminar
  flame campaign generation with mesh/BC declarative inputs.
* **NRG interface**: `package_interface/src/tests/classic_tests/
  1D_wall_flame_campaign.f90` — the committed 1D wall-flame package
  interface (built alongside the candidate `build-ifx-d3b-0d` root by
  selecting `PACKAGE_INTERFACE_SOURCE` accordingly; a separate candidate
  build root `build-ifx-1d` mirrors the canonical layout).
* **Supervisor**: the A1.3 `nrg_mission` supervisor is
  application-neutral: a 1D mission is a new typed spec with 1D
  namelists and a 1D validator adapter. No G/0D semantics are baked in.

## Planned 1D adapter (to be implemented under a separate authorization)

1. **1D NRG adapter** (`nrg_mission/adapters/one_d.py`, planned):
   prepare via the 1D interface (same strict-new case semantics),
   run via `computing_module` with 1-thread process-group deadlines,
   validate: consumed controls, field-file presence/monotonic time,
   flame-front/field observables read from `data_output` members with
   raw-byte hash custody identical to the 0D path.
2. **1D validator contract**: state card + geometry/mesh/BC pins, field
   outputs (temperature/species profiles), mesh/time refinement
   schedule, physical termination (flame reached boundary or quench or
   final time), convergence diagnostics across refinements, uncertainty
   from reference comparison. Spatial cases must NOT reuse 0D event/
   quasistationarity semantics.
3. **Reference/analysis**: initially a fine-grid/mesh-refined NRG
   self-reference ladder (no independent Cantera 1D flame solver is
   currently bundled); Cantera 1D capabilities may be added as a
   reference adapter after review.
4. **Budget profile**: per-case external deadlines sized from a
   measured 1D smoke (the 0D 30 s child envelope is not transferable);
   stage caps sized from actual field-output bytes per refinement level
   (the cadence-aware v2 resource model applies: saved-row/field size
   times cadence, not dense output).

## Qualification sequence (each step gated)

1. Build the 1D interface in an isolated candidate build root; verify
   binary hash pins.
2. Supervisor 1D smoke mission on a tiny disposable wall-flame case
   (engineering verification only; distinct from any accepted science).
3. Negative tests carried over: first-fault gate, no overwrite,
   descendant kill, budget/seal reserve, archive readback, inherited
   member mismatch.
4. Scientist-proposed state card/mesh/BC/acceptance frozen in a mission
   spec; separate scientific authorization for any production launch.
5. Measure cost scaling (wall, bytes) across mesh levels; refit
   forecasts from actual observations only (forecasts never override
   hard limits).

## Non-goals

No case-specific operational controller, no new generic scheduler, no
arbitrary-command service, no claim that 0D success transfers to
multidimensional CFD.
