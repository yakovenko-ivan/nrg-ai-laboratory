"""Bounded private-GitHub/Pi control transport (A1.2).

Smallest private GitHub transport plus a local Pi RPC worker:

* Jobs are typed declarative specs validated against a local grant.
  Remote text can never expand authority: unknown operations, unauthorized
  submitters, expired or malformed jobs are rejected without side effects.
* The persistent local ledger records every claim before acknowledgment,
  deduplicates job IDs and replayed content, and recovers from restart
  without duplicate launches.
* The legacy transport uses git over SSH for small JSON files. Later
  authenticated Science/Development admission uses a locally configured
  read-only GitHub API identity verifier. The transport never executes
  scripts from remote content.
* The Pi worker drives ``pi --mode rpc --no-session`` as a child process
  with a per-operation tool allowlist and a hard wall-clock deadline that
  kills the whole process group. It is never detached.
* A bounded ``--once`` cycle is the reviewed service entry point used
  during bootstrap. ``--serve`` is only accepted with an absolute
  ``--deadline`` and a live local grant; it is a bounded foreground poll
  loop, never a daemon.

A1.2b adds the reusable, restart-safe supervisor in
``nrg_control.supervisor``: one immutable one-job grant, fresh attempt paths
under ``supervisor/a1.2b-supervisor-v1/``, lock-free status, explicit
start/status/stop/recover/revoke, publication reconciliation without
redispatched execution, a fixed locally preauthorized
``candidate_edit_test_probe`` and a pinned medium-thinking development child.

Bridge commissioning v2.3 adds the repository-ACL trust model (the
``submitted_by`` field is self-declared metadata, not identity), an
immutable grant with absolute expiry and exact pinned arguments, a
persistent grant-wide one-job consumption record, altered-request
rejection, no-replay recovery of already-dispatched jobs, and a pinned
``ollama/deepseek-v4.1-flash:cloud`` low-thinking RPC child.
"""

__version__ = "1.2.0"
