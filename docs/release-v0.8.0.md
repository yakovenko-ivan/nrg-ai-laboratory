# v0.8.0 — independently reproduced agent-operated NRG research

**Release candidate acceptance record, 2026-12-10.** This document records the demonstrated source and scientific scope. The final candidate regression and metadata-custody review, merge, version tag and publication are distinct gates; this record is not a claim that the tag already exists or that the final documentation/version tree has been executed. No new operational grant follows from a source release.

## What's new since v0.7.0

- Confirmed ordinary NRG build tools (`nrg_build_plan`, `nrg_build_execute`) using pinned source, an operator-owned profile, installed dependencies and a fresh lane-local build root.
- Operator-owned native/Python provisioning, including the resolved CGNS/HDF5 imported-target issue.
- Development → GitHub → independent Science compilation and real scientific acceptance; no copied Development executable.
- Reorganized current guides, historical references and a study-provenance reporting clarification. Dormant engineering and commissioning components remain dormant.

## Exact demonstrated source and build

| Item | Evidence |
|---|---|
| Published LAB candidate | `76ec2e6dd9722f417ad3029c2270555a733b8788` |
| Independently used LAB merge | `4bd76adc3691bcc68b074626a7d944482325ed5c` |
| LAB tree | `2ab8d2439a6162e748f451aa6879aa0a4fa646dc` |
| NRG | `f242e4e9a0950d3c7d6d12e2ca78f16041b652af` |
| Host | Same WSL2 Ubuntu host, separate lane roots, independent venvs and NRG clones |
| Build | Release/Ninja, ifx 2026.2.0, GCC 13.3.0, CMake 3.28.3; OpenMP/CVODE/CGNS ON, system CGNS, chemistry profile OFF, disconnected FetchContent |
| Dependencies | SUNDIALS 7.7.0 DOUBLE/int64/F2003; HDF5 1.14.6 static C; CGNS 4.5.2 static C/HDF5 |
| Focused tests | 26 passed on consolidated candidate (host reported) |
| Development / Science build | 10.58 s / 10.976 s; independently produced binaries, verified link targets and clean NRG post-check (host reported) |

The candidate was merged in PR #6 before Science acceptance; remote readback established identical candidate/merged file contents. This was a process deviation, not an acceptance claim. Future stable merges follow independent acceptance and approval. The v0.8.0 documentation/version successor preserves the accepted implementation; record its actual commit and final test result separately.

## Real scientific acceptance — KSC25

On 2026-12-09 Science prepared and ran three fresh constant-volume adiabatic KEROMNES H2-air cases (20% H2 by mole, 1000 K, 20 atm, two homogeneous CPM cells, fixed 10 ns global step, transport off, 6.92 ms horizon). SLATEC, QSS2 and CVODE all completed with native final-simulation-time termination. Each produced 692,002 history records; one runner, one thread, one case at a time. Cantera 3.2.0 used the exact consumed mechanism and thermodynamic data, independent tolerance and local sampling refinements. The principal temperature/ignition metrics were independently recomputed from exported tables on 2026-12-10.

| Backend | Ignition lag relative to Cantera | Max unaligned temperature error | Whole-case wall time |
|---|---:|---:|---:|
| SLATEC | +19.22 ns | 129.638 K | 45.09 s |
| QSS2 | +151.69 ns | 766.723 K | 28.86 s |
| CVODE | +2.45 ns | 10.281 K | 40.14 s |

All pass the prospective 1% ignition-delay criterion for this state (reference ~5.352054 ms). Combined reported event uncertainty ~20 ns makes the two smaller offsets weakly resolved. Transient-state qualification is OPEN: there was no prospective threshold for the maximum instantaneous errors. The 761.514 K direct QSS2–CVODE peak was independently reproduced, and phase-dependent 1 µs decimation of the 10 ns data yielded ~23–762 K from the same trajectories. Equal-temperature comparisons of exported OH/H2O/p support predominantly temporal displacement, but interpolation resolution and all-species parity remain open. The computed NASA-7 mixture join discontinuity at 1000 K agrees with the observed reference internal-energy jump (~1.082e-7 relative). This does not establish a native-step conservation bound. Wall time includes dense output, not chemistry-only cost.

The operation used existing build, preparation, launch and study tools; no manual scientific correction, reset or rerun was reported. Scientific interpretation, independent exported-data audit and the report corrections are retained privately. The executed analyzer/configuration hashes were verified against wrapper provenance. The study creation manifest and report had stale hashes/caption metadata; those are not silently rewritten. Operational/custody verdicts must come from actual trusted evidence, not constants in scientific analysis code. Full original histories and original host receipts were not included in the independent study archive; native execution linkage and full custody remain host-evidence-dependent. No new Cantera integration was performed in the independent audit.

## Scope and limitations

Accept the ordinary build-to-study capability within this demonstration. A scientific discrepancy is not failure of laboratory operation. No 1D build, CGNS field write/readback, second-host install, other compiler, profiling variant, broad mechanism qualification or general supervised admission is implied. Same-user lane separation is cooperative. D3 stays suspended, advisor/remote dispatch and CURRENT remain inactive, G remains HOLD. No cleanup authority.

## Reproduction and release checks

Use [installation](installation.md), [operator provisioning](operator-provisioning.md), [configuration](configuration.md), [getting started](getting-started.md), and [development and release workflow](development-release-workflow.md). For final release retain the exact candidate diff/commit, default portable regression output, private campaign manifest/case statuses/build receipt and their hashes. Reconcile report labels without repeating native computations. Publish only source, documentation and sanitized summaries; independently verify the remote tag/commit after explicit release approval.
