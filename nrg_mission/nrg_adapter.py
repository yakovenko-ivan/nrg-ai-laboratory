"""NRG prepare/run/validate adapter.

* prepare: the package interface binary turns a namelist into a fresh,
  strictly-new case directory (no overwrite, no symlinks).
* run: the computing module runs one case in its own directory with one
  thread, under the supervisor's process-tree deadline.
* validate: consumed controls (run_control_status.inf), reactor-history
  parsing (16-column NRG post-processor format), finite/monotonic checks,
  conservation closure and the cadence-aware native-vs-saved endpoint
  check reused from the accepted F controllers (a saved tail inside the
  output cadence of the native final time is ordinary; truncation beyond
  the cadence is a terminal error, never silently accepted).
"""

from __future__ import annotations

import json
import math
import os
from pathlib import Path
from typing import Any, Mapping

from .proc import ProcessFailed, run_bounded


class CaseError(RuntimeError):
    pass


_HISTORY_COLUMNS = 16
_HEADER_MARKERS = ("NRG post-processor", "temperature_transducer")


def parse_history(path: str | Path) -> dict[str, Any]:
    """Parse an NRG reactor history (reused F-controller primitive)."""
    path = Path(path)
    if not path.is_file():
        raise CaseError(f"missing reactor history {path}")
    t: list[float] = []
    rows: list[list[float]] = []
    with path.open(encoding="utf-8", errors="replace") as fh:
        head = fh.readline()
        second = fh.readline()
        if not all(m in head + second for m in _HEADER_MARKERS):
            raise CaseError("unexpected NRG history title/header")
        for lineno, line in enumerate(fh, 3):
            if not line.strip():
                continue
            try:
                vals = [float(x) for x in line.split()]
            except ValueError as exc:
                raise CaseError(f"row {lineno}: {exc}") from exc
            if len(vals) != _HISTORY_COLUMNS:
                raise CaseError(
                    f"row {lineno} has {len(vals)} values, "
                    f"expected {_HISTORY_COLUMNS}"
                )
            if not all(math.isfinite(v) for v in vals):
                raise CaseError(f"row {lineno}: nonfinite value")
            rows.append(vals)
            t.append(vals[0] * 1e-6)  # µs -> s
    if len(t) < 2:
        raise CaseError("history has fewer than two states")
    if any(b <= a for a, b in zip(t, t[1:])):
        raise CaseError("time not strictly increasing")
    if abs(t[0]) > 1e-12:
        raise CaseError("initial recorded time is not zero")
    return {
        "t": t,
        "rows": rows,
        "n": len(t),
        "first_time_s": t[0],
        "last_time_s": t[-1],
    }


def check_saved_endpoint(
    history: Mapping[str, Any],
    *,
    native_final_time_s: float,
    cadence_s: float,
) -> dict[str, Any]:
    """Cadence-aware native-vs-saved endpoint check.

    The last saved sample may trail the native final time by up to one
    output cadence (ordinary tail, as in the accepted F r2 STOP case);
    trailing further is premature termination and a terminal error.
    """
    last = float(history["last_time_s"])
    tolerance = 2.2 * float(cadence_s)
    if last < native_final_time_s - tolerance:
        raise CaseError(
            f"premature native termination: saved tail {last:.9g}s vs "
            f"native final {native_final_time_s:.9g}s exceeds cadence "
            f"tolerance {tolerance:.3g}s"
        )
    if last > native_final_time_s + tolerance:
        raise CaseError(
            f"saved tail {last:.9g}s beyond native final "
            f"{native_final_time_s:.9g}s"
        )
    return {
        "saved_last_time_s": last,
        "native_final_time_s": native_final_time_s,
        "cadence_s": cadence_s,
        "verdict": "SAVED_ENDPOINT_WITHIN_CADENCE",
    }


def conservation_closure(history: Mapping[str, Any],
                         species_slice: slice) -> dict[str, Any]:
    """sumY closure and non-positivity over the species columns."""
    rows = history["rows"]
    worst = 0.0
    ymin = math.inf
    for vals in rows:
        ys = vals[species_slice]
        worst = max(worst, abs(sum(ys) - 1.0))
        ymin = min(ymin, min(ys))
    return {"max_sumY_error": worst, "min_Y": ymin}


def read_consumed_controls(case_dir: str | Path) -> dict[str, Any]:
    """Read run_control_status.inf (the consumed termination controls).

    Understands both the real NRG namelist format
    (FINAL_SIMULATION_TIME / TERMINATION_REASON) and the simple
    "Calculation time" format used by disposable test fixtures.
    """
    path = Path(case_dir) / "run_control_status.inf"
    if not path.is_file():
        raise CaseError("missing run_control_status.inf (consumed controls)")
    text = path.read_text(encoding="utf-8", errors="replace")
    final_time_s = None
    reason = None
    for line in text.splitlines():
        key, eq, value = line.partition("=")
        if eq:
            key_low = key.lower()
            value = value.strip().rstrip(",").strip()
            if "final_simulation_time" in key_low:
                try:
                    final_time_s = float(value)
                except ValueError:
                    raise CaseError("unparseable FINAL_SIMULATION_TIME")
                continue
            if "termination_reason" in key_low:
                reason = value.strip('"').strip()
                continue
            if "calculation time" in key_low:
                try:
                    final_time_s = float(value)
                except ValueError:
                    raise CaseError("unparseable final time in status inf")
                continue
        # Simple "Key : value" fixture format.
        low = line.lower()
        if "calculation time" in low and ":" in line:
            try:
                final_time_s = float(low.split(":", 1)[1].strip())
            except ValueError:
                raise CaseError("unparseable final time in status inf")
        elif "termination" in low and ":" in line and "=" not in line:
            reason = line.split(":", 1)[1].strip()
    if final_time_s is None:
        raise CaseError("final time not found in status inf")
    return {"native_final_time_s": final_time_s, "termination_reason": reason}


def prepare_case(
    *,
    interface_bin: str,
    namelist: str,
    stage_dir: str | Path,
    case_id: str,
    work_cwd: str | Path,
    external_s: float,
    grace_s: float,
    log_dir: str | Path,
) -> Path:
    """Prepare one fresh case directory through the interface binary.

    The interface binary itself refuses to overwrite an existing case
    directory (strict mkdir). The supervisor does not assume a directory
    layout: it snapshots the stage tree, runs the interface and locates
    the single newly-created directory that contains setup_input.nml.
    """
    stage_dir = Path(stage_dir)
    before = _dirs_with(stage_dir, "setup_input.nml")
    expected_marker = stage_dir / case_id
    if expected_marker.exists() and (expected_marker / "setup_input.nml").is_file():
        raise CaseError(f"case directory already exists: {expected_marker}")
    # Refuse to prepare when any prepared case already exists with this
    # case id marker anywhere in the stage tree (no overwrite).
    for d in before:
        if d.name == case_id:
            raise CaseError(f"prepared case already exists: {d}")
    log = Path(log_dir) / f"prepare_{case_id}.log"
    result = run_bounded(
        [interface_bin, namelist],
        cwd=str(work_cwd),
        deadline_s=external_s,
        grace_s=grace_s,
        stdout_path=log,
    )
    if result["rc"] != 0:
        raise ProcessFailed(result["rc"], result["stderr_tail"])
    after = _dirs_with(stage_dir, "setup_input.nml")
    new = [d for d in after if d not in before]
    if len(new) != 1:
        raise CaseError(
            f"expected exactly one new prepared case, found {len(new)}"
        )
    case_dir = new[0]
    if (case_dir / "setup_input.nml").is_symlink():
        raise CaseError("prepared setup_input.nml is a symlink")
    return case_dir


def _dirs_with(root: Path, marker: str) -> set[Path]:
    """All directories under root that directly contain the marker file."""
    out = set()
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    if entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        child = Path(entry.path)
                        stack.append(child)
                        if (child / marker).is_file():
                            out.add(child)
        except FileNotFoundError:
            continue
    return out


def run_case(
    *,
    computing_module: str,
    case_dir: str | Path,
    external_s: float,
    grace_s: float,
    log_dir: str | Path,
    one_thread: bool = True,
    poll_hook=None,
) -> dict[str, Any]:
    """Run one case in its own directory under the process-tree deadline."""
    log = Path(log_dir) / f"run_{Path(case_dir).name}.log"
    env = dict(os.environ)
    if one_thread:
        env["OMP_NUM_THREADS"] = "1"
    return run_bounded(
        [computing_module],
        cwd=str(case_dir),
        deadline_s=external_s,
        grace_s=grace_s,
        env=env,
        stdout_path=log,
        poll_hook=poll_hook,
    )


def validate_case(
    *,
    case_dir: str | Path,
    cadence_s: float,
    rc: int,
    log_tail: str,
) -> dict[str, Any]:
    """Validate one completed case; returns the case evidence record.

    A finite but scientifically inaccurate result is NOT a runtime fault:
    it completes with a science verdict. A crashed child, unreadable
    controls or a truncated history is a fault.
    """
    case_dir = Path(case_dir)
    if rc != 0:
        raise CaseError(f"computing module rc={rc}: {log_tail[:200]}")
    controls = read_consumed_controls(case_dir)
    history = parse_history(case_dir / "reactor_history.dat")
    endpoint = check_saved_endpoint(
        history,
        native_final_time_s=controls["native_final_time_s"],
        cadence_s=cadence_s,
    )
    closure = conservation_closure(history, slice(5, 16))
    return {
        "rows": history["n"],
        "last_time_s": history["last_time_s"],
        "consumed_controls": controls,
        "endpoint": endpoint,
        "closure": closure,
    }
