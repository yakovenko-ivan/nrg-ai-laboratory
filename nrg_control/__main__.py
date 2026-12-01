"""Bounded control-transport service cycle.

``python -m nrg_control --once`` runs exactly one poll/claim/execute/report
cycle and exits — this is the reviewed bounded entry point used during
bootstrap. ``--serve`` is only accepted together with an absolute
``--deadline`` and a live local grant: it is a bounded foreground poll
loop, never a daemon, and it stops at the deadline, when the grant-wide
one-job budget is consumed, or when the grant expires.

Cycle semantics:

1. Sync the pinned control repository and verify its identity.
2. Recover non-terminal ledger jobs left by a previous crashed cycle:
   a durable claim prevents any duplicate claim. A job still in state
   ``claimed`` was never dispatched and may be executed once; a job in
   state ``running`` was already handed to the worker and is terminalized
   as failed without replay.
3. Process pending cancellation requests.
4. Discover remote request specs; validate structure + local grant;
   durably record grant-wide consumption, claim, and hash the exact
   request bytes; publish the claim; re-check the request bytes; execute
   through the model-pinned Pi RPC worker with a hard deadline; publish a
   sanitized compact report bound to the grant, challenge, candidate
   commit and expiry.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
from pathlib import Path

from .grant import Grant, GrantError
from .jobs import (
    JOB_SCHEMA,
    PROBE_FACT_SHA256,
    REPORT_SCHEMA,
    JobSpecError,
    probe_verdict,
    validate_spec,
)
from .ledger import Ledger, LedgerConflict
from .sanitize import sanitize_report, SanitizationError
from .transport import GitTransport, TransportError
from .worker import PiRpcWorker, RpcWorkerError

WORKER_ID = "a1-local-worker"


def _text_sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _bytes_sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _git_head(cwd: str | Path) -> str | None:
    """HEAD of the candidate workspace (read-only, local git)."""
    try:
        proc = subprocess.run(
            ("git", "-C", str(cwd), "rev-parse", "HEAD"),
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    head = proc.stdout.strip()
    return head if len(head) == 40 else None


def run_cycle(
    *,
    transport: GitTransport,
    ledger_path: str | Path,
    grant: Grant,
    worker: PiRpcWorker | None = None,
    worker_cwd: str | Path | None = None,
    max_jobs: int = 1,
    expected_repo: str | None = None,
    now: float | None = None,
    cycle_deadline: float | None = None,
) -> dict[str, str]:
    """Run one bounded cycle. Returns {job_id: terminal_or_cycle_state}."""
    results: dict[str, str] = {}
    now = time.time() if now is None else now
    if not grant.is_live(now=now):
        return {"__grant__": "expired"}
    transport.ensure_clone()
    transport.sync()
    transport.verify_checkout()
    if expected_repo is not None and transport.remote != expected_repo:
        raise TransportError("transport remote does not match the local grant")

    head = _git_head(worker_cwd) if worker_cwd is not None else None

    if worker is None and worker_cwd is not None:
        worker = PiRpcWorker(
            cwd=worker_cwd,
            model=grant.model,
            thinking=grant.rpc_thinking,
        )

    attempt = {
        "attempt_id": grant.attempt_id,
        "grant_sha256": grant.source_sha256,
        "job_limit": grant.max_total_jobs,
    }

    with Ledger(ledger_path) as ledger:

        record = ledger.attempt_record()
        if record is not None and grant.source_sha256 and (
            record.get("grant_sha256") != grant.source_sha256
        ):
            # The only authority changed after consumption began: stop.
            return {"__grant__": "altered"}

        def _base_report(spec: dict) -> dict:
            args = spec.get("args", {})
            report: dict = {
                "schema": REPORT_SCHEMA,
                "job_id": spec["job_id"],
                "attempt_id": grant.attempt_id,
                "state": "pending",
                "expires_at": grant.report_expiry(spec),
                "model": grant.model,
            }
            if head is not None:
                report["head"] = head
            if spec.get("operation") == "bridge_probe":
                report.update(
                    {
                        "challenge": args.get("challenge"),
                        "candidate_commit": args.get("candidate_commit"),
                        "fact_sha256": PROBE_FACT_SHA256,
                    }
                )
            return report

        def _job_deadline() -> float:
            """Owned child deadline, also bounded by grant and cycle."""
            limits = [
                float(grant.worker_deadline_seconds),
                grant.remaining_seconds(),
            ]
            if cycle_deadline is not None:
                limits.append(cycle_deadline - time.time())
            return max(1.0, min(limits))

        def _execute(spec: dict) -> str:
            """Run one claimed job to a terminal ledger state."""
            job_id = spec["job_id"]
            base = _base_report(spec)
            try:
                if spec.get("operation") == "bridge_probe":
                    if head is None or head != spec["args"]["candidate_commit"]:
                        raise RpcWorkerError(
                            "candidate HEAD does not match the pinned commit"
                        )
                text = worker.run_job(
                    spec,
                    deadline_seconds=_job_deadline(),
                )
            except Exception as exc:  # noqa: BLE001 - a crashed worker must
                # terminalize the job, never wedge the cycle
                ledger.mark(job_id, "failed", error=str(exc)[:300])
                _publish_quiet(
                    transport,
                    {
                        **base,
                        "state": "failed",
                        "verdict": "ERROR",
                        "summary": str(exc)[:300],
                        "updated_at": time.time(),
                    },
                    grant.max_report_bytes,
                )
                return "failed"
            verdict = "OK"
            state = "completed"
            extra: dict = {}
            if spec.get("operation") == "bridge_probe":
                ok, details = probe_verdict(text, spec["args"])
                extra = details
                if not ok:
                    state = "failed"
                    verdict = "PROBE_MISMATCH"
            try:
                report = sanitize_report(
                    {
                        **base,
                        **extra,
                        "state": state,
                        "verdict": verdict,
                        "text": text,
                        "updated_at": time.time(),
                    },
                    grant.max_report_bytes,
                )
                transport.publish_report(report)
            except (SanitizationError, TransportError) as exc:
                ledger.mark(job_id, "failed", error=str(exc)[:300])
                return "failed"
            ledger.mark(
                job_id,
                state,
                report_text_sha=_text_sha(text),
                verdict=verdict,
            )
            return state

        # -- restart recovery ------------------------------------------------
        for job_id in ledger.adoptable():
            entry = ledger.get(job_id)
            report_path = transport.workdir / "reports" / f"{job_id}.json"
            completed_report = False
            if report_path.exists():
                try:
                    report = json.loads(report_path.read_text())
                    completed_report = report.get("state") in (
                        "completed", "failed", "rejected",
                    )
                except (OSError, json.JSONDecodeError):
                    completed_report = False
            if completed_report:
                # A terminal report was published before the crash:
                # never re-run the job. Preserve the report's own state.
                terminal_state = report.get("state", "completed")
                ledger.mark(job_id, terminal_state, recovered=True)
                results[job_id] = f"recovered_{terminal_state}"
            elif entry is not None and entry["state"] == "running":
                # Already dispatched once; no replay after restart.
                ledger.mark(
                    job_id, "failed",
                    error="interrupted during dispatch; no replay",
                )
                _publish_quiet(
                    transport,
                    {
                        **_base_report(entry["spec"]),
                        "state": "failed",
                        "verdict": "INTERRUPTED",
                        "summary": "interrupted during dispatch; no replay",
                        "updated_at": time.time(),
                    },
                    grant.max_report_bytes,
                )
                results[job_id] = "interrupted_no_replay"
            elif entry is not None and worker is not None:
                # State "claimed" means the job was never handed to the
                # worker; republish a claim that never reached the remote
                # side, then dispatch it exactly once.
                if entry["state"] == "claimed":
                    claim_path = (
                        transport.workdir / "claims" / f"{job_id}.json"
                    )
                    if not claim_path.exists():
                        try:
                            transport.publish_claim(entry["spec"], WORKER_ID)
                        except TransportError:
                            results[job_id] = "claim_pending"
                            continue
                ledger.mark(job_id, "running", readopted=True)
                results[job_id] = _execute(entry["spec"])
            else:
                results[job_id] = "adopt_deferred"

        # -- cancellations -----------------------------------------------------
        cancels = set(transport.fetch_cancels())
        for job_id in cancels:
            entry = ledger.get(job_id)
            if entry is None:
                continue
            if entry["state"] in ("claimed", "running"):
                ledger.mark(job_id, "cancelled", cancelled_by=WORKER_ID)
                results[job_id] = "cancelled"

        # -- new requests ---------------------------------------------------
        budget = max(0, max_jobs)
        for request in transport.fetch_requests():
            if budget <= 0:
                break
            if "spec" not in request:
                # Malformed request: publish a compact rejection, never
                # execute anything.
                bad_id = request["job_id"]
                if ledger.get(bad_id) is None:
                    try:
                        ledger.claim_malformed(bad_id, request["error"])
                    except (KeyError, LedgerConflict):
                        pass
                    _publish_quiet(
                        transport,
                        {
                            "schema": REPORT_SCHEMA,
                            "job_id": bad_id,
                            "attempt_id": grant.attempt_id,
                            "state": "rejected",
                            "verdict": "MALFORMED",
                            "summary": request["error"],
                            "model": grant.model,
                            "expires_at": grant.expires_at,
                            "updated_at": time.time(),
                        },
                        grant.max_report_bytes,
                    )
                    results[bad_id] = "rejected"
                    budget -= 1
                continue
            spec = request["spec"]
            job_id = spec["job_id"]
            if ledger.get(job_id) is not None:
                continue  # already known (claimed/terminal)
            if ledger.consumed(grant.attempt_id) >= grant.max_total_jobs:
                # Persistent grant-wide one-job budget is exhausted: reject
                # every further request, across restarts, without dispatch.
                try:
                    ledger.claim_malformed(
                        job_id, "grant-wide job limit already consumed"
                    )
                except (KeyError, LedgerConflict):
                    pass
                _publish_quiet(
                    transport,
                    {
                        "schema": REPORT_SCHEMA,
                        "job_id": job_id,
                        "attempt_id": grant.attempt_id,
                        "state": "rejected",
                        "verdict": "GRANT_EXHAUSTED",
                        "summary": "grant-wide job limit already consumed",
                        "model": grant.model,
                        "expires_at": grant.expires_at,
                        "updated_at": time.time(),
                    },
                    grant.max_report_bytes,
                )
                results[job_id] = "rejected"
                budget -= 1
                continue
            req_sha = ""
            try:
                req_sha = request.get("raw_sha256") or _bytes_sha(
                    transport.request_bytes(job_id)
                )
                validate_spec(spec)
                grant.check(spec)
                ledger.claim(
                    spec,
                    WORKER_ID,
                    attempt=attempt,
                    request_sha256=req_sha,
                )
            except (JobSpecError, GrantError, LedgerConflict, OSError) as exc:
                reason = type(exc).__name__
                try:
                    ledger.mark(
                        job_id, "rejected",
                        rejected_reason=f"{reason}: {exc}"[:300],
                    )
                except (KeyError, LedgerConflict):
                    pass
                _publish_quiet(
                    transport,
                    {
                        "schema": REPORT_SCHEMA,
                        "job_id": job_id,
                        "attempt_id": grant.attempt_id,
                        "state": "rejected",
                        "verdict": reason,
                        "summary": f"{reason}: {exc}"[:300],
                        "model": grant.model,
                        "expires_at": grant.expires_at,
                        "updated_at": time.time(),
                    },
                    grant.max_report_bytes,
                )
                results[job_id] = "rejected"
                budget -= 1
                continue
            try:
                transport.publish_claim(spec, WORKER_ID)
            except TransportError:
                # Local claim record persisted first: no duplicate-launch
                # risk; retry the remote publish next cycle.
                results[job_id] = "claim_pending"
                continue
            # The exact request bytes must still match the claimed hash;
            # altered content is rejected, never dispatched.
            try:
                current = _bytes_sha(transport.request_bytes(job_id))
            except OSError:
                current = ""
            if current != req_sha:
                ledger.mark(
                    job_id, "failed",
                    error="request altered after the claim",
                )
                _publish_quiet(
                    transport,
                    {
                        **_base_report(spec),
                        "state": "rejected",
                        "verdict": "REQUEST_ALTERED",
                        "summary": "request altered after the claim",
                        "updated_at": time.time(),
                    },
                    grant.max_report_bytes,
                )
                results[job_id] = "rejected"
                budget -= 1
                continue
            # A cancellation arriving before execution wins.
            if job_id in cancels:
                ledger.mark(job_id, "cancelled", cancelled_by=WORKER_ID)
                results[job_id] = "cancelled"
                budget -= 1
                continue
            ledger.mark(job_id, "running")
            results[job_id] = _execute(spec)
            budget -= 1

    if worker is not None:
        worker.stop()
    return results


def _publish_quiet(
    transport: GitTransport,
    report: dict,
    max_bytes: int,
) -> None:
    try:
        transport.publish_report(sanitize_report(report, max_bytes))
    except (SanitizationError, TransportError):
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="nrg_control",
        description="Bounded private-GitHub/Pi control transport cycle",
    )
    parser.add_argument("--grant", required=True, help="local grant JSON")
    parser.add_argument("--ledger", required=True, help="ledger JSON path")
    parser.add_argument(
        "--control-repo",
        required=True,
        help="private control repository remote (git SSH URL)",
    )
    parser.add_argument("--control-workdir", required=True)
    parser.add_argument("--worker-cwd", required=True)
    parser.add_argument(
        "--max-jobs", type=int, default=1,
        help="maximum jobs per cycle (supplementary to the grant-wide cap)",
    )
    parser.add_argument(
        "--serve", action="store_true",
        help="bounded foreground poll loop; requires --deadline",
    )
    parser.add_argument(
        "--deadline", type=float, default=None,
        help="absolute epoch deadline for --serve (never unbounded)",
    )
    parser.add_argument("--interval", type=float, default=20.0)
    args = parser.parse_args(argv)

    try:
        grant = Grant.load(args.grant)
    except (GrantError, OSError, ValueError) as exc:
        print(f"grant rejected: {exc}", file=sys.stderr)
        return 2
    if args.control_repo != grant.control_repo:
        print(
            "refusing: --control-repo does not match the pinned local grant",
            file=sys.stderr,
        )
        return 2
    if args.max_jobs < 1 or args.max_jobs > grant.max_total_jobs:
        print(
            "refusing: --max-jobs must be within the grant-wide job limit",
            file=sys.stderr,
        )
        return 2
    if args.serve and args.deadline is None:
        print("refusing: --serve requires an absolute --deadline", file=sys.stderr)
        return 2

    transport = GitTransport(
        args.control_workdir, args.control_repo, branch=grant.control_branch
    )

    def _cycle() -> None:
        try:
            results = run_cycle(
                transport=transport,
                ledger_path=args.ledger,
                grant=grant,
                worker_cwd=args.worker_cwd,
                max_jobs=args.max_jobs,
                expected_repo=grant.control_repo,
                cycle_deadline=args.deadline,
            )
        except TransportError as exc:
            print(f"transport error: {exc}", file=sys.stderr)
            return
        print(json.dumps(results, sort_keys=True), flush=True)

    if not args.serve:
        _cycle()
        return 0

    stop = min(args.deadline, grant.expires_at)
    while time.time() < stop:
        _cycle()
        with Ledger(args.ledger) as ledger:
            consumed = ledger.consumed(grant.attempt_id)
        if consumed >= grant.max_total_jobs:
            break
        remaining = stop - time.time()
        if remaining <= 0:
            break
        time.sleep(min(args.interval, remaining))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
