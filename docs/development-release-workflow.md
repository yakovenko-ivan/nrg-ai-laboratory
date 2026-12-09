# Development, GitHub milestones and independent Science acceptance

**Policy decision: 2026-12-09.** Applies to future laboratory capabilities. This document describes the intended release process; effective `AGENTS.md`, live tool policy and explicit approvals govern execution. No new grant, push, merge, release promotion or cleanup follows from this document alone.

## 1. Two lanes and a permanent source of truth

Development implements and tests reusable capabilities motivated by real scientific work. Science uses reviewed source and independently verifies it on its own environment. GitHub is the authoritative handoff: every completed Development milestone is represented by a reviewed source commit on a candidate branch, even while Science acceptance is pending. Stable releases refer to accepted commits, not to mutable local worktrees or copied Development executables.

Use independent Git clones for LAB and NRG, separate venvs, build/runtime/state roots and scientific records. Operator-owned compiler and versioned installed native dependencies may be shared on the same host. There is no shared mutable build cache, runtime path or virtual environment. Science checks the dependencies independently; this same-host procedure establishes independent build and workflow reproduction, not a second-machine or OS-isolated qualification.

## 2. Milestone lifecycle

| Gate | Owner | Required evidence |
|---|---|---|
| Define | Researcher + lead | Scientific objective, demonstrated capability gap, smallest change, scope and acceptance |
| Develop | Development Pi | Reviewable source, independently grounded tests, actual required operation, recorded limitations and STOPs |
| Consolidate | Development + reviewer | Exact candidate tree, current portable public ancestry, focused tests on final tree, documentation, public/private history audit |
| Publish candidate | Operator-approved Git action | Exact commit/branch, authorized source-only push, independent remote readback; status Development-complete / Science-pending |
| Synchronize | Science | Quiescent lane, clean and independently pinned LAB/NRG revisions, fetched exact GitHub candidate commit, lane-local environment |
| Verify | Science Pi | Fresh independent NRG build (no copied binaries), runtime checks, real scientific task and analysis, bounded acceptance evidence |
| Accept / release | Reviewer + operator | Separate acceptance decision, merge/tag as authorized, remote readback and stable revision; failed candidate retained as history |

A successful Development build is a build verdict, not a scientific verdict. A failed Science verification returns decisive evidence to Development, where a successor candidate is implemented and published. Science does not edit trusted infrastructure to bypass a failure. No automatic merge, tag, branch synchronization, promotion, deletion or credential exposure is implied by candidate publication. Candidate branches/commits preserve milestone history; retain their references under the agreed repository policy. A release tag or version is assigned only after acceptance and explicit authorization.

## 3. What passes through GitHub

Publish portable source, tests, configuration examples, user and agent documentation, pinned external source revisions, dependency versions, the reproduction procedure and sanitized acceptance summaries. Do not publish host-specific profile values, actual private paths, raw receipts, environment values, compiler binaries, `.mod` or library files, virtual environments, build directories, private commissioning history, credentials or raw scientific data. Review all newly reachable commits, not merely the working-tree diff. Private records retain full hashes, logs, transfer/verification and authority evidence.

Science fetches from the remote, not by copying Development files. Before using a candidate, verify its exact remote commit/tree and its ancestry. The independently built Science executables must match their own recorded build manifest; bitwise equality with Development binaries is not a general requirement because build paths and compiler metadata can differ. The relevant comparison is identical reviewed source/configuration and compatible scientific behavior, with distinct build identities.

## 4. Lessons for efficient development

- Ground implementation in actual external APIs, source layout, installed artifacts and generated tool output before introducing abstractions. Use tests whose expected values come from the external contract, not implementation constants.
- Reuse the smallest existing qualified route. Add a reusable capability only for a demonstrated scientific need. Prefer an actual scientifically motivated integration run over repeated synthetic commissioning.
- Keep operator work to provisioning, objective setting, review and bounded authorization. A large number of manual coordination steps and repeated uploads is a workflow efficiency failure. Measure validated scientific progress per active researcher hour; include failed attempts and transfer overhead.
- Preserve failure evidence, stop on the first decisive fault within the granted operation, and authorize only a specifically corrected subsequent attempt. Do not relax validation merely to get a successful exit code.

## 5. Current milestone application

The December agent-operated NRG build was successful in Development. At demonstration, the candidate was not published or Science-accepted. Its source-only publication does not establish Science acceptance. Consolidate reviewed source and documentation on public ancestry and obtain explicit candidate publication approval. Science independently synchronizes that commit, provisions its own build profile using the already installed dependencies, builds NRG and performs a separately authorized fresh KSC25 three-backend campaign and reference analysis. G remains on HOLD; this workflow does not reactivate the suspended D3 supervisor or remote/advisor routes. See [operator provisioning](operator-provisioning.md) and [build milestone](nrg-build-milestone.md).
