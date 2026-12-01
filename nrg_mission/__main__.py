"""Command-line entry points: nrg_mission start/status/stop.

These are the "equivalent existing operations" surface used by the
candidate Pi extension; they are thin, typed wrappers over the supervisor
and perform no authorization of their own (the mission grant and spec
pins are the authority).
"""

from __future__ import annotations

import argparse
import json
import sys

from .supervisor import MissionSupervisor


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="nrg_mission")
    sub = parser.add_subparsers(dest="cmd", required=True)
    start_p = sub.add_parser("start", help="run/resume one mission")
    start_p.add_argument("--spec", required=True)
    start_p.add_argument("--state", required=True)
    start_p.add_argument("--python", default=None)
    status_p = sub.add_parser("status", help="read-only status")
    status_p.add_argument("--state", required=True)
    stop_p = sub.add_parser("stop", help="request explicit stop")
    stop_p.add_argument("--state", required=True)
    args = parser.parse_args(argv)

    supervisor = MissionSupervisor(args.state)
    try:
        if args.cmd == "start":
            result = supervisor.start(args.spec, python_bin=args.python)
        elif args.cmd == "status":
            result = supervisor.status_readonly()
        else:
            result = supervisor.stop()
    except Exception as exc:  # bounded CLI: report, never crash silently
        print(json.dumps(
            {"error": f"{type(exc).__name__}: {exc}"[:400]}, sort_keys=True
        ))
        return 1
    print(json.dumps(result, indent=1, sort_keys=True, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
