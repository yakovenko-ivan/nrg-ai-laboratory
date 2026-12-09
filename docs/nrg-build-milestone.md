# Milestone: ordinary agent-operated NRG compilation

**Development-complete (host/Pi-reported), 2026-12-09.** At demonstration, candidate consolidation/publication and independent Science acceptance were pending. Science acceptance remains a separate gate. This is a scoped evidence summary, not release notes for an accepted new version and not execution authority.

## Motivation and capability

The laboratory needed to build the actual NRG solver and the experiment-specific package interface for a fresh chemistry-integrator campaign. Previously the ordinary Pi build surface was limited to a separately authorized equilibrium interface. A generic arbitrary shell route was deliberately not introduced.

The delivered candidate adds `agent_workspace/nrg_build.py`, `tests/test_nrg_build.py`, the bridge and Pi extension registration, and the corresponding `AGENTS.md` rule. The two ordinary tools are:

| Tool | Purpose |
|---|---|
| `nrg_build_plan` | Resolve a closed selector and an operator-owned local profile, verify prerequisites and return full plan identity or blockers; does not launch a build |
| `nrg_build_execute` | Re-resolve the exact plan, require the full expected SHA-256 and interactive confirmation, configure and compile in a fresh lane-local root, verify and record artifacts or first failure |

The admitted selector is `0d_ignition_delay`; the internal CMake target `package_interface` builds the existing Fortran source. NRG's 1D source is present, but that selector is not admitted in this milestone. The profile fixes compiler and package paths, source pin, settings, attempt and bounds. No free-form shell/CMake arguments, dependency provisioning, source mutation, automatic runtime selection, campaign authorization or promotion. Containment is cooperative process-group/time handling, not a sandbox or hard resource quota.

## Demonstrated Development configuration

- LAB baseline `4b9da78a17715b1d83561b4fb5e0f32393e530ea`, plus the reviewed five-file staged candidate including the selector-mode correction. At the demonstration the candidate had not been committed or published. The public documentation-only successor must be preserved during consolidation. Bind any release record to the actual published successor commit/tree after review; do not mislabel the baseline SHA as the final implementation.
- NRG `f242e4e9a0950d3c7d6d12e2ca78f16041b652af` on `refactor/core-solvers-validation`, clean before and after the operation.
- Intel ifx 2026.2.0, GCC 13.3.0, CMake 3.28.3, Ninja, Release; OpenMP/CVODE/CGNS ON, installed CGNS ON, chemistry profiling OFF, disconnected FetchContent; SUNDIALS 7.7.0 double/int64/F2003, HDF5 1.14.6, CGNS 4.5.2 static C libraries.
- Four parallel build jobs, 1200 s backend budget and 5 GiB free-space preflight. The latter is not a hard storage quota.

| Operation | Reported result |
|---|---|
| CMake configure | rc 0; 1.70 s |
| Compilation/link | rc 0; 8.82 s |
| Total | 10.58 s |
| Cache and File API checks | 16 expected cache entries matched; approved HDF5/CGNS archives and SUNDIALS libraries resolved; no unresolved HDF5 link flag |
| `computing_module` | 9,777,520 bytes |
| `package_interface_0D_ignition_delay_campaign` | 6,648,744 bytes |
| Source integrity | NRG clean; selector identity unchanged |

The exact plan digest, executable hashes and local build receipt belong to the private evidence record. The result above was supplied by Pi; independent review reproduced the focused backend tests (26 cases after selector-mode fix), not this host compilation itself. No native scientific calculation or CGNS write/readback was performed as part of this milestone. No cross-machine compatibility, additional compiler or profiling variant is claimed.

## Development campaign and corrections

The initial guarded candidate kept modifications isolated; the operator-reviewed TCB integration was applied separately. Review and targeted regression tests exposed real issues: timeout/zero-return-code handling, non-executable artifacts, bundled-download allowance, symlink build roots, missing failure receipts and collisions between build configurations. Subsequent corrections grounded path and ABI checks in the real NRG and SUNDIALS layout, distinguished repository-relative and CMake-relative source selectors, used separate compiler identities, and replaced Makefile `link.txt` assumptions with actual Ninja/CMake File API codemodel evidence. A review-only integration patch also required syntax/context correction before installation.

The first real preflight refused a valid executable-mode Git blob (`100755`); the validator was corrected to admit both regular blob modes (`100644`, `100755`) without permitting symlinks or changing NRG. The first configured attempt then stopped before compilation: CGNS's exported HDF5 dependency was unresolved as `-lhdf5-static`. The operator repaired the installed CGNS CMake metadata to import the actual HDF5 target, preserving the original and verifying the exact archives. The repair probe itself initially failed because it assumed one literal serialization of a CMake generator expression and then because it demanded a CGNS patch version not advertised by its CMake metadata. Both were corrected against actual evidence. The second admitted NRG build succeeded. Failed attempts and their evidence were retained, not relabeled as passes.

The repeated review and repair cycles consumed much more researcher coordination time than the actual compilation; the development effort is not represented by the ten-second build duration. Full active operator time and token accounting are unavailable. For subsequent tasks, inspect real external interfaces before implementation, derive tests from independent contracts, and move promptly to a real scientific integration task.

## Acceptance still required

Publish the reviewed source-only candidate with documentation and configuration examples after authorization. Science fetches the exact commit from GitHub, independently configures its lane, builds NRG without copying Development binaries, records its own build/runtime evidence, and performs the fresh KSC25 SLATEC/QSS2/CVODE study with an independently generated Cantera reference. Scientific acceptance criteria are specified by that study, not inferred from a successful link. Stable merge/release is a separate approved step. G remains HOLD. See [operator provisioning](operator-provisioning.md) and [development and release workflow](development-release-workflow.md).
