# NRG mission supervisor (A1.3) — scope, guarantees and limitations

> **D2B status:** these are engineering/fixture test claims, not production admission. The historical native Pi extension remains quarantined, G remains HOLD and the exact-timestamp reference route is not qualified. The process-group design is not strict descendant containment. See [current capability status](../docs/capabilities.md).

One application-neutral supervisor (`nrg_mission`) with bounded operation
adapters: NRG prepare/run/validate and a bounded reference/analysis
worker (initially Cantera). It is **not** another G runner and contains no
chemistry, geometry, dt or mission budgets: those live in typed
declarative mission specs and mission grants.

## Guarantees (tested in tests/test_nrg_mission_*.py)

* **Authority**: a mission runs only with a hash-verified, unexpired
  local grant; exact binary/input pins are verified *before* any child
  starts (wrong hash, missing binary, symlinked pins ⇒ preflight STOP).
* **Single owner**: one flock per mission state; concurrent supervisors
  fail closed. Fresh attempt identity per mission; a terminal mission is
  never relaunched (no new launch after a closed gate).
* **First-fault gate**: the first unexpected runtime fault latches the
  gate — no later case launches; remaining cases are reported `held`.
  Failed arms are never relaunched. An explicit stop is an authorized
  interruption, not a fault.
* **No overwrite**: case directories are strictly new; archives are
  strictly new; published transport files are strictly new.
* **Deadlines**: each child runs in its own process group; the external
  deadline covers startup, polling, graceful shutdown (SIGTERM), grace
  and force kill (SIGKILL) with reaping — cooperating descendants in the same process group
  are targeted (tested with a spawning child); descendants that escape the
  group are not contained. The mission wall budget is cumulative
  across restarts, and a launch requires headroom for the child deadline
  **plus** the seal reserve; sealing only runs while budget remains,
  otherwise the truthful partial is preserved (no fake archive).
* **Endpoint semantics**: consumed controls are read back
  (FINAL_SIMULATION_TIME / TERMINATION_REASON); the saved history tail
  must lie within 2.2 output cadences of the native final time (the accepted F-controller tolerance) (the
  accepted F r2 STOP case is the calibration fixture); truncation beyond
  cadence is a terminal fault.
* **Verdict separation**: `attempted / completed / inherited / held /
  failed` are separate counters; finite-but-inaccurate science completes
  with a `COMPLETED_FINITE_INACCURATE` science verdict and is never
  misreported as a runtime fault.
* **No fake completion**: failed, first-fault-stopped, stopped and
  budget-exhausted missions seal **no archive**; the truthful partial
  stage is preserved. Sealing itself is deadline-checked (a seal that
  exceeds the remaining budget aborts, removes the partial archive and
  records a seal fault).
* **Custody**: archive members are hashed over raw stored bytes
  (`SHA256_MANIFEST_RAW.json`, fixing the historical serialized-JSON hash
  defect); sealing performs an independent readback (re-open, re-hash,
  CRC); tampering is detected. Inheritance binds prior members by
  raw-byte hash and is never recomputed; a mismatched inherited member
  holds the dependent work.
* **Stop/status**: `nrg_mission_stop` delivers a lock-free stop flag
  observable during child runs; `nrg_mission_status` is read-only and
  never restarts or mutates anything.

## Honest limitations (no self-certification)

* **Byte caps are poll-based operational monitoring, not a strict
  kernel quota.** Stage/combined caps and a maximum write rate are
  checked during child polling; a child writing faster than one poll
  interval can overshoot before the kill lands. Therefore **strict G
  byte caps (3 GiB stage / 6 GiB combined) are NOT qualified by this
  supervisor**; G remains blocked on byte-cap grounds as before. A strict
  quota would require externally enforced bounded writes (e.g. FS
  quotas) which the same-user candidate environment does not provide.
* The watchdog targets the process group, not a kernel-enforced descendant
  containment boundary. A child can escape via a new session/process group,
  and same-user processes can write wherever their permissions allow.
  Strict B2 containment remains unqualified; mission roots are the intended
  supervisor-owned write locations, not an OS-enforced write sandbox.
* The NRG adapter covers the 0D constant-volume package interface and
  computing module contracts present in the candidate build; the 1D
  adapter is planned (see docs/a1_1d_qualification_plan.md) and not yet
  implemented.
* Reference comparisons are engineering-verification evidence; nothing
  here claims scientific qualification for any state or mechanism.

## Mission-local binary/interface binding

The mission spec's `pins` section is the complete mission-local overlay:
absolute binary/interface paths with exact SHA-256 identities, plus
optional input-file hashes. The supervisor never edits machine-local
configuration; the documented `NRG_LABORATORY_LOCAL_CONFIG` overlay layer
remains available for ordinary campaign tools and is not required by the
supervisor.

## Extension surface

`commissioning/pi-extensions/nrg-mission/index.js` (historical, not auto-loaded; requires a reviewed venv-bound adapter before activation) registers the candidate tools
`nrg_mission_start`, `nrg_mission_status`, `nrg_mission_stop` as thin
wrappers over `python -m nrg_mission …`. The tools perform no
authorization of their own.
