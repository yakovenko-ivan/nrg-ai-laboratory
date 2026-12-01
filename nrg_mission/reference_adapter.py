"""Bounded reference/analysis adapter (initially Cantera).

A small, separately-owned reference worker for 0D homogeneous ignition:
IdealGasConstPressure/GasReactor integration with an external process
deadline. The adapter is application-neutral in shape — the supervisor
only sees "run reference with this typed input, within this deadline" —
so other reference engines can be added later without touching it.

The scientific comparisons produced here are engineering-verification
evidence only; nothing in this module claims scientific qualification.
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Any

from .proc import ProcessFailed, run_bounded

_REFERENCE_SCRIPT = r'''
import json
import cantera as ct

spec = json.load(open("_reference_request.json"))
gas = ct.Solution(spec["mechanism"])
gas.TPX = spec["T0"], spec["p0"], spec["composition"]
reactor = ct.IdealGasReactor(gas)
sim = ct.ReactorNet([reactor])
t = 0.0
rows = []
while t < spec["final_time_s"] and sim.step() >= 0:
    t = sim.time
    rows.append([t, reactor.T, reactor.thermo.P])
    if len(rows) > spec["max_rows"]:
        break
with open("_reference_out.json", "w") as fh:
    json.dump({"rows": rows[-1] if rows else None,
               "n_rows": len(rows)}, fh)
'''


class ReferenceError(RuntimeError):
    pass


def run_reference(
    *,
    work_dir: str | Path,
    python_bin: str,
    request: dict[str, Any],
    external_s: float,
    grace_s: float,
    log_dir: str | Path,
) -> dict[str, Any]:
    """Run one bounded Cantera reference integration in a subprocess."""
    required = ("mechanism", "T0", "p0", "composition", "final_time_s",
                "max_rows")
    missing = [k for k in required if k not in request]
    if missing:
        raise ReferenceError(f"reference request missing fields: {missing}")
    if not (0 < float(request["final_time_s"]) <= 1.0):
        raise ReferenceError("final_time_s out of engineering bounds")
    if not (0 < int(request["max_rows"]) <= 1_000_000):
        raise ReferenceError("max_rows out of engineering bounds")
    script_path = Path(work_dir) / "_reference_worker.py"
    script_path.write_text(_REFERENCE_SCRIPT, encoding="utf-8")
    request_file = Path(work_dir) / "_reference_request.json"
    request_file.write_text(json.dumps(request), encoding="utf-8")
    out_file = Path(work_dir) / "_reference_out.json"
    out_file.unlink(missing_ok=True)
    log = Path(log_dir) / "reference.log"
    result = run_bounded(
        [python_bin, str(script_path)],
        cwd=str(work_dir),
        deadline_s=external_s,
        grace_s=grace_s,
        stdout_path=log,
    )
    if result["rc"] != 0:
        raise ProcessFailed(result["rc"], result["stderr_tail"])
    out_file = Path(work_dir) / "_reference_out.json"
    try:
        with open(out_file, encoding="utf-8") as fh:
            payload = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        raise ReferenceError(f"reference output unreadable: {exc}") from exc
    finally:
        out_file.unlink(missing_ok=True)
        request_file.unlink(missing_ok=True)
        script_path.unlink(missing_ok=True)
    if not isinstance(payload, dict) or "rows" not in payload:
        raise ReferenceError("reference output malformed")
    return payload
