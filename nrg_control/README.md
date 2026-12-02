# nrg_control — private GitHub / Pi RPC control transport (A1.2)

> **Current scope:** the A1.2 text below records the legacy transport contract; D2B also contains authenticated Science/Development, lane registry, release store, local OC5 continuation and optional advisor libraries. See [architecture](../docs/architecture.md) and [capabilities](../docs/capabilities.md). No service is activated by these source files; process groups are cooperative and escaped descendants remain unqualified. Legacy submitter metadata is not authenticated principal proof.

Bounded private-GitHub-to-Pi communication for the NRG AI Laboratory.
This module implements the A1.2 contract: the smallest private GitHub
transport plus a local persistent Pi RPC worker.

## Authority model

The **local grant file is the only authority.** A job is executed only if

1. its declarative JSON spec is structurally valid (strict schema, unknown
   fields and unknown args are rejected — there is no command, script or
   executable field anywhere in the schema),
2. its submitter is authorized in the local grant,
3. its operation is inside the grant's allowed-operation scope,
4. it is fresh (not stale, not expired),
5. the ledger has no record of its job ID (dedup), no record of identical
   content under another ID (replay protection), and the claim is durably
   written **before** any acknowledgment is published.

Remote text can never expand this authority. Requests that fail any check
are rejected with a compact sanitized report; nothing is executed.

## Transport

The legacy transport uses an explicitly configured private control repository over git SSH. Authenticated Development/Science admission additionally uses read-only GitHub API proof:

* `requests/<job_id>.json` — submitted externally (ChatGPT side)
* `claims/<job_id>.json`   — published by the worker before execution
* `cancels/<job_id>.json`  — controlled cancellation (honored after claim,
  before execution)
* `reports/<job_id>.json`  — sanitized compact terminal reports

All published content passes `nrg_control.sanitize`: home paths redacted,
credential-shaped material rejected, byte caps enforced, allowlisted
fields only. The transport never fetches or executes remote scripts.

## Worker

`PiRpcWorker` drives `pi --mode rpc --no-session` as an owned child
process: strict JSONL framing, correlated responses, `agent_settled`
completion, `get_last_assistant_text` retrieval, and a hard wall-clock
deadline targeting the owned Pi process group (escaped descendants are not contained).
Tool allowlists are fixed per operation by the registry (`read, grep,
find, ls` only — every operation is read-only).

## Bounded entry point

```
python -m nrg_control \
    --grant <local grant JSON> \
    --ledger <ledger JSON path> \
    --control-repo <operator-pinned-ssh-remote> \
    --control-workdir <local checkout> \
    --worker-cwd <candidate workspace> \
    --max-jobs 1
```

runs exactly one poll/recover/cancel/claim/execute/report cycle and exits
(`--once` is the default). `--serve` loops and is intentionally NOT
started by the bootstrap; an unbounded persistent service requires a
reviewed operator start.

## Restart recovery

The ledger is written atomically (tmp + fsync + rename) before each
acknowledgment. On restart, non-terminal jobs are recovered: a job whose
completed report was already published is marked completed without
re-running; anything else is re-executed at most once per cycle under the
same durable claim. Guarantees: no duplicate *claim* (one durable claim
per job ID), no duplicate *report* (published files are never
overwritten) and no execution without a published claim; a job whose
worker crashed mid-run is re-executed by recovery, which is bounded by
the per-cycle job budget.

## Status

* Local implementation and negative/positive tests: complete and passing
  (16 transport contract tests, 2 RPC worker tests, including a real
  read-only RPC round trip against the configured provider).
* Historical OC2 and OC4 exercised authenticated live Development and Science round trips. Those receipts apply to the exact historical controllers, not automatically to this consolidation. Current candidate identity externalization and advisor transport require their own integration qualification. No credentials or host-specific identity defaults are shipped.

## A1.2b reusable supervisor (`nrg_control.supervisor`)

The reusable, restart-safe foreground supervisor is the stable entry point.
It is not a daemon and never renews its own authority. One installed,
immutable local grant authorizes exactly one preauthorized remote trigger of
the fixed `candidate_edit_test_probe` operation.

### Commissioning (one exact interface)

```
python -m nrg_control.supervisor --commission \
  --grant <work>/SUPERVISOR_GRANT.json \
  --state-root <root>/transport/service \
  --control-workdir <root>/transport/checkout \
  --candidate-root <work>/LAB \
  --deadline-epoch <outer deadline minus reserve>
```

`--commission` derives and installs a fresh read-only one-job grant under
`<state-root>/grants/`, publishes sanitized
`supervisor/a1.2b-supervisor-v1/READY.md` on the control repository's `main`
branch, verifies remote readback and atomically writes
`<state-root>/READY_RECEIPT.json`. It refuses to overwrite/reuse a grant or
readiness artifact. No SSH-agent or GitHub token is passed to children; only
the supervisor uses the inherited repository transport.

### Persistent service lifecycle

```
python -m nrg_control.supervisor start \
  --grant <state-root>/grants/<grant>.json \
  --state-root <root>/transport/service \
  --control-workdir <root>/transport/checkout \
  --candidate-root <work>/LAB \
  --deadline-epoch <absolute deadline>

python -m nrg_control.supervisor status --state-root <root>/transport/service
python -m nrg_control.supervisor stop   --state-root <root>/transport/service
python -m nrg_control.supervisor recover \
  --grant <state-root>/grants/<grant>.json \
  --state-root <root>/transport/service \
  --control-workdir <root>/transport/checkout \
  --candidate-root <work>/LAB \
  --deadline-epoch <absolute deadline>
python -m nrg_control.supervisor revoke --state-root <root>/transport/service
```

`status` is lock-free and reports only persisted state plus live process
ownership. `stop` writes a lock-free stop flag and terminates the owned
supervisor; `recover` repairs pending publications and terminalizes uncertain
executions without redispatching; `revoke` permanently disables new dispatch
for that state root. `start --idle` (or `start` without `--grant`) is a
deterministic heartbeat with no transport access and no execution authority.

### Fresh attempt paths

All new artifacts live under `supervisor/a1.2b-supervisor-v1/`:

* `READY.md`
* `requests/<job_id>.json`
* `claims/<job_id>.json`
* `reports/<job_id>.json`
* `cancels/<job_id>.json`
* `terminal/<job_id>.json` (or `terminal/READY_EXPIRED-<challenge>.json`)

Legacy `BRIDGE_READY.md` and probe artifacts are never modified. The report
contains only compact evidence: claim hash, candidate base/result commit,
file hash, test rc/summary, invocation model, worker ID, grant usage and
protected-state hashes. It contains no raw logs, absolute paths or source
contents.

### Authority limits

The repository ACL is the transport trust boundary. `submitted_by` is
self-declared metadata, not authenticated sender identity. The commissioning
probe does not qualify general authenticated remote development, arbitrary
prompts/commands/patches or science. Same-user execution is not an OS security
boundary.
