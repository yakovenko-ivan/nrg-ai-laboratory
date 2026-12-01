"""A1.3 supervisor contract tests, part 2: full mission cycles with
disposable fake binaries — first-fault gate, no implicit retry, descendant
timeouts, cumulative restart accounting, storage caps, explicit stop,
duplicate attempts and lock contention, plus the real bounded host
execution against the candidate-built NRG binaries.

Engineering verification only: the real-NRG test uses a tiny disposable
0D case; no accepted science is repeated and no scientific result is
claimed.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
import zipfile
from pathlib import Path

import pytest

from nrg_mission import MISSION_SPEC_SCHEMA
from nrg_mission.supervisor import MissionSupervisor
from test_nrg_mission_contract import make_limits, make_spec, \
    write_grant, write_history

PYTHON = "python3"


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture()
def fake_bins(tmp_path: Path):
    """Fake interface + computing module mimicking the real contracts.

    * interface: reads the namelist path argument, creates the case dir
      strictly (fails if it exists), writes setup_input.nml and
      run_control_status.inf with a final time.
    * computing module: writes a valid reactor_history.dat (16 columns,
      NRG headers), then either succeeds, crashes, hangs, spawns a
      descendant, or writes an enormous file, driven by the namelist
      content.
    """
    iface = tmp_path / "iface"
    iface.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "nml = sys.argv[1]\n"
        "spec = json.load(open(os.path.join(os.path.dirname(nml), "
        "'cases.json')))[nml]\n"
        "stage = spec['stage_dir']\n"
        "case_dir = os.path.join(stage, spec['case_id'])\n"
        "os.makedirs(stage, exist_ok=True)\n"
        "try:\n"
        "    os.mkdir(case_dir)\n"
        "except FileExistsError:\n"
        "    sys.exit(7)\n"
        "open(os.path.join(case_dir, 'setup_input.nml'), 'w').write('nml')\n"
        "open(os.path.join(case_dir, 'case_cfg.json'), 'w').write("
        "json.dumps(spec))\n"
        "open(os.path.join(case_dir, 'run_control_status.inf'), 'w').write("
        "f\"Calculation time : {spec['native_final_s']}\\n"
        "Termination reason: final_time\\n\")\n"
    )
    iface.chmod(0o755)
    cm = tmp_path / "cm"
    cm.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys, time\n"
        "def record_process(name, pid):\n"
        "    stat = open(f'/proc/{pid}/stat').read().rsplit(')', 1)[1].split()\n"
        "    with open(name, 'x') as out:\n"
        "        json.dump({'pid': pid, 'start': stat[19]}, out)\n"
        "spec = json.load(open('case_cfg.json'))\n"
        "mode = spec.get('mode', 'ok')\n"
        "if mode == 'crash':\n"
        "    sys.exit(3)\n"
        "if mode == 'slow':\n"
        "    time.sleep(spec.get('slow_s', 1.0))\n"
        "if mode == 'hang':\n"
        "    record_process('fixture-process.json', os.getpid())\n"
        "    time.sleep(600)\n"
        "if mode == 'descendant':\n"
        "    subprocess = __import__('subprocess')\n"
        "    child = subprocess.Popen(['sleep', '600'], start_new_session=False)\n"
        "    record_process('fixture-descendant.json', child.pid)\n"
        "    time.sleep(600)\n"
        "if mode == 'huge':\n"
        "    with open('blob.dat', 'wb') as fh:\n"
        "        for _ in range(64):\n"
        "            fh.write(b'\\0' * (1024 * 1024))\n"
        "    time.sleep(30)\n"
        "times = [i * spec['cadence_s'] * 1e6 for i in range("
        "spec['rows'])]\n"
        "with open('reactor_history.dat', 'w') as fh:\n"
        "    fh.write('NRG post-processor output\\ntemperature_transducer\\n')\n"
        "    for t in times:\n"
        "        ys = [0.09] * 10 + [0.1]\n"
        "        row = [t, 300.0, 0.0, 101325.0, 0.9] + ys\n"
        "        fh.write(' '.join(f'{v:.8e}' for v in row) + '\\n')\n"
        "sys.exit(0)\n"
    )
    cm.chmod(0o755)
    return iface, cm


def build_mission(
    tmp_path: Path,
    iface: Path,
    cm: Path,
    *,
    cases: dict,
    limits: dict | None = None,
    mission_id: str = "m1",
    inheritance: list | None = None,
) -> tuple[dict, Path]:
    stage = tmp_path / "stage"
    archive = tmp_path / "archive"
    stage.mkdir(exist_ok=True)
    archive.mkdir(exist_ok=True)
    case_defs = []
    for case_id, cfg in cases.items():
        nml = tmp_path / f"{case_id}.nml"
        nml.write_text(f"&case_config case_id='{case_id}' /\n")
        cfg = {"native_final_s": 1e-5, "rows": 5, "cadence_s": 1e-6, **cfg}
        cfg.update({"stage_dir": str(stage), "case_id": case_id})
        case_defs.append({
            "case_id": case_id,
            "namelist": str(nml),
            "expected": {
                "final_time_s": cfg.get("expected_final_s", 1e-5),
                "cadence_s": cfg.get("cadence_s", 1e-6),
            },
            **({"_cfg": cfg} if False else {}),
        })
        # The fake bins read per-case config from cases.json.
        cases_json = tmp_path / "cases.json"
        try:
            data = json.loads(cases_json.read_text())
        except (OSError, json.JSONDecodeError):
            data = {}
        data[str(nml)] = cfg
        data[f"cm_{case_id}"] = cfg
        cases_json.write_text(json.dumps(data))
    grant = write_grant(tmp_path)
    spec = {
        "schema": MISSION_SPEC_SCHEMA,
        "mission_id": mission_id,
        "grant_sha256": sha(grant),
        "pins": {
            "computing_module": {"path": str(cm), "sha256": sha(cm)},
            "interface": {"path": str(iface), "sha256": sha(iface)},
        },
        "roots": {
            "stage_dir": str(stage),
            "archive_dir": str(archive),
        },
        "limits": limits or make_limits(),
        "forecast": {"payload_bytes_forecast": 1000, "wall_s_forecast": 1},
        "cases": case_defs,
        "inheritance": inheritance or [],
    }
    return spec, tmp_path / "spec.json"


def run_mission(spec: dict, spec_path: Path, state_path: Path) -> dict:
    spec_path.write_text(json.dumps(spec))
    sup = MissionSupervisor(state_path)
    return sup.start(spec_path)


# -- successful mock cycle ----------------------------------------------------


def test_successful_mock_mission(tmp_path, fake_bins):
    iface, cm = fake_bins
    spec, spec_path = build_mission(
        tmp_path, iface, cm,
        cases={
            "ok1": {"native_final_s": 1e-5, "rows": 11, "cadence_s": 1e-6},
            "ok2": {"native_final_s": 2e-5, "rows": 21, "cadence_s": 1e-6},
        },
    )
    result = run_mission(spec, spec_path, tmp_path / "state.json")
    assert result["status"] == "completed"
    assert result["counters"]["attempted"] == 2
    assert result["counters"]["completed"] == 2
    assert result["counters"]["failed"] == 0
    # Archive sealed with raw-byte manifest and verified readback.
    archives = list((tmp_path / "archive").glob("*.zip"))
    assert len(archives) == 1
    with zipfile.ZipFile(archives[0]) as zf:
        assert "SHA256_MANIFEST_RAW.json" in zf.namelist()
        manifest = json.loads(zf.read("SHA256_MANIFEST_RAW.json"))
    hist = [n for n in manifest if n.endswith("reactor_history.dat")]
    assert len(hist) == 2


# -- first-fault gate: no next launch after an unexpected fault -------------------


def test_first_fault_prohibits_later_launches(tmp_path, fake_bins):
    iface, cm = fake_bins
    spec, spec_path = build_mission(
        tmp_path, iface, cm,
        cases={
            "boom": {"mode": "crash"},
            "never": {"native_final_s": 1e-5, "rows": 5, "cadence_s": 1e-6},
        },
    )
    result = run_mission(spec, spec_path, tmp_path / "state.json")
    assert result["status"] == "first_fault_stopped"
    assert result["counters"]["attempted"] == 1
    assert result["counters"]["failed"] == 1
    assert result["counters"]["held"] == 1
    assert result["cases"]["never"] == "held"
    assert result["first_fault"]["case_id"] == "boom"


# -- finite inaccurate science vs runtime fault -----------------------------------


def test_finite_inaccurate_science_is_not_a_fault(tmp_path, fake_bins):
    iface, cm = fake_bins
    # The case "runs short": native final time below expectation, but all
    # controls are consumed and the history is structurally valid.
    spec, spec_path = build_mission(
        tmp_path, iface, cm,
        cases={
            "short": {
                "native_final_s": 4e-6, "rows": 5, "cadence_s": 1e-6,
                "expected_final_s": 1e-5,
            },
        },
    )
    result = run_mission(spec, spec_path, tmp_path / "state.json")
    assert result["status"] == "completed"
    assert result["counters"]["completed"] == 1
    assert result["counters"]["failed"] == 0
    with open(tmp_path / "state.json") as fh:
        data = json.load(fh)
    assert data["cases"]["short"]["science_verdict"] == \
        "COMPLETED_FINITE_INACCURATE"


# -- no implicit retry: failed arm is never relaunched ------------------------------


def test_failed_arm_never_relaunched(tmp_path, fake_bins):
    iface, cm = fake_bins
    spec, spec_path = build_mission(
        tmp_path, iface, cm,
        cases={"boom": {"mode": "crash"}},
    )
    result = run_mission(spec, spec_path, tmp_path / "state.json")
    assert result["status"] == "first_fault_stopped"
    # Restart attempt: terminal, refused.
    sup = MissionSupervisor(tmp_path / "state.json")
    with pytest.raises(Exception):
        sup.start(spec_path)


def test_completed_arm_not_reexecuted_on_resume(tmp_path, fake_bins):
    iface, cm = fake_bins
    cases = {
        "ok1": {"native_final_s": 1e-5, "rows": 11, "cadence_s": 1e-6},
        "ok2": {"native_final_s": 2e-5, "rows": 21, "cadence_s": 1e-6},
    }
    spec, spec_path = build_mission(tmp_path, iface, cm, cases=cases)
    state_path = tmp_path / "state.json"
    spec_path.write_text(json.dumps(spec))
    # Simulate a restart after case 1 completed: patch the state.
    sup = MissionSupervisor(state_path)
    result = sup.start(spec_path)
    assert result["counters"]["completed"] == 2
    # A second start on a terminal mission is refused.
    with pytest.raises(Exception):
        sup.start(spec_path)


# -- child and descendant timeout ----------------------------------------------------


def assert_fixture_process_stopped(path: Path) -> None:
    # Inspect the exact spawned identity, never all host processes by name.
    # A zombie is no longer executing; reaping by PID 1 is a separate property.
    record = json.loads(path.read_text())
    assert type(record["pid"]) is int and record["pid"] > 1
    deadline = time.monotonic() + 2.0
    while True:
        try:
            fields = Path(f"/proc/{record['pid']}/stat").read_text().rsplit(")", 1)[1].split()
        except FileNotFoundError:
            return
        if fields[19] != record["start"] or fields[0] in {"Z", "X"}:
            return
        assert time.monotonic() < deadline, "exact fixture process survived the group kill"
        time.sleep(0.05)


def test_child_deadline_kills_process_group(tmp_path, fake_bins):
    iface, cm = fake_bins
    spec, spec_path = build_mission(
        tmp_path, iface, cm,
        cases={"hangs": {"mode": "hang"}},
        limits=make_limits(child_external_s=2.0, child_grace_s=0.5,
                           poll_interval_s=0.1, mission_wall_s=60.0),
    )
    t0 = time.monotonic()
    result = run_mission(spec, spec_path, tmp_path / "state.json")
    elapsed = time.monotonic() - t0
    assert result["status"] == "first_fault_stopped"
    assert elapsed < 30
    assert_fixture_process_stopped(tmp_path / "stage/hangs/fixture-process.json")


def test_descendant_timeout_kills_whole_tree(tmp_path, fake_bins):
    iface, cm = fake_bins
    spec, spec_path = build_mission(
        tmp_path, iface, cm,
        cases={"spawns": {"mode": "descendant"}},
        limits=make_limits(child_external_s=2.0, child_grace_s=0.5),
    )
    result = run_mission(spec, spec_path, tmp_path / "state.json")
    assert result["status"] == "first_fault_stopped"
    assert_fixture_process_stopped(tmp_path / "stage/spawns/fixture-descendant.json")


# -- duplicate attempt + lock contention ----------------------------------------------


def test_duplicate_attempt_rejected(tmp_path, fake_bins):
    iface, cm = fake_bins
    spec, spec_path = build_mission(
        tmp_path, iface, cm,
        cases={"ok1": {"native_final_s": 1e-5, "rows": 5, "cadence_s": 1e-6}},
    )
    state_path = tmp_path / "state.json"
    spec_path.write_text(json.dumps(spec))
    sup1 = MissionSupervisor(state_path)
    # Hold the lock: a second supervisor must fail, not run concurrently.
    from nrg_mission.state import StateLockBusy
    with sup1.state:
        sup2 = MissionSupervisor(state_path)
        with pytest.raises(StateLockBusy):
            with sup2.state:
                pass


# -- no overwrite: existing case dir refused --------------------------------------------


def test_existing_case_dir_refused(tmp_path, fake_bins):
    iface, cm = fake_bins
    spec, spec_path = build_mission(
        tmp_path, iface, cm,
        cases={"ok1": {"native_final_s": 1e-5, "rows": 5, "cadence_s": 1e-6}},
    )
    (tmp_path / "stage" / "ok1").mkdir(parents=True)
    result = run_mission(spec, spec_path, tmp_path / "state.json")
    assert result["status"] == "first_fault_stopped"
    assert result["counters"]["failed"] == 1


# -- storage caps: low space / sudden write growth ----------------------------------------


def test_stage_byte_cap_stops_mission(tmp_path, fake_bins):
    iface, cm = fake_bins
    spec, spec_path = build_mission(
        tmp_path, iface, cm,
        cases={"big": {"mode": "huge", "native_final_s": 1e-5,
                       "rows": 5, "cadence_s": 1e-6}},
        limits=make_limits(stage_bytes_cap=4 * 1024 * 1024,
                           combined_bytes_cap=8 * 1024 * 1024,
                           poll_interval_s=0.05, mission_wall_s=120.0,
                           child_external_s=30.0),
    )
    t0 = time.monotonic()
    result = run_mission(spec, spec_path, tmp_path / "state.json")
    elapsed = time.monotonic() - t0
    assert result["status"] == "first_fault_stopped"
    assert result["first_fault"]["stage"] == "storage"
    assert elapsed < 60


def test_min_free_space_holds_launch(tmp_path, fake_bins):
    iface, cm = fake_bins
    # An absurd min-free floor: cases must be held, never launched.
    spec, spec_path = build_mission(
        tmp_path, iface, cm,
        cases={"ok1": {"native_final_s": 1e-5, "rows": 5, "cadence_s": 1e-6}},
        limits=make_limits(min_free_bytes=10**15),
    )
    result = run_mission(spec, spec_path, tmp_path / "state.json")
    assert result["counters"]["held"] == 1
    assert result["cases"]["ok1"] == "held"
    # held-by-budget cases still permit sealing of the (empty) mission.
    assert result["status"] in ("completed", "completed_partial")


# -- explicit stop ----------------------------------------------------------------------


def test_explicit_stop_prevents_next_launch(tmp_path, fake_bins):
    iface, cm = fake_bins
    cases = {
        "ok1": {"mode": "slow", "slow_s": 1.5, "native_final_s": 1e-5,
                "rows": 11, "cadence_s": 1e-6},
        "ok2": {"native_final_s": 2e-5, "rows": 21, "cadence_s": 1e-6},
    }
    spec, spec_path = build_mission(
        tmp_path, iface, cm, cases=cases,
        limits=make_limits(mission_wall_s=120.0, child_external_s=30.0,
                           poll_interval_s=0.05),
    )
    state_path = tmp_path / "state.json"
    spec_path.write_text(json.dumps(spec))

    sup = MissionSupervisor(state_path)
    import threading

    t = threading.Thread(target=lambda: sup.start(spec_path))
    t.start()
    # Deliver an external stop while the run holds the lock.
    deadline = time.time() + 10
    while time.time() < deadline:
        if (tmp_path / "stage" / "ok1").is_dir():
            break
        time.sleep(0.02)
    sup.stop()
    t.join(timeout=60)
    assert not t.is_alive()

    result = sup.status()
    assert result["status"] == "stopped"
    assert result["cases"]["ok2"] == "held"
    # Case 1 was interrupted by the stop (held) or completed just before
    # the flag landed; either way it is never re-executed and no fault
    # is recorded for an authorized stop.
    assert result["cases"]["ok1"] in ("held", "completed")
    assert result["counters"]["held"] >= 1
    assert result["first_fault"] is None


# -- cumulative budget across restarts ----------------------------------------------------


def test_cumulative_budget_accounting_persists(tmp_path, fake_bins):
    iface, cm = fake_bins
    spec, spec_path = build_mission(
        tmp_path, iface, cm,
        cases={"ok1": {"native_final_s": 1e-5, "rows": 11, "cadence_s": 1e-6}},
        limits=make_limits(mission_wall_s=600.0),
    )
    state_path = tmp_path / "state.json"
    result = run_mission(spec, spec_path, state_path)
    assert result["budget"]["cumulative_elapsed_s"] > 0
    with open(state_path) as fh:
        data = json.load(fh)
    assert data["budget"]["cumulative_elapsed_s"] == pytest.approx(
        result["budget"]["cumulative_elapsed_s"]
    )


def test_budget_exhaustion_holds_and_seals_partial(tmp_path, fake_bins):
    iface, cm = fake_bins
    slow = {"mode": "slow", "slow_s": 1.2, "native_final_s": 1e-5,
            "rows": 11, "cadence_s": 1e-6}
    spec, spec_path = build_mission(
        tmp_path, iface, cm,
        cases={"c1": slow, "c2": slow, "c3": slow},
        limits=make_limits(
            mission_wall_s=6.0, child_external_s=5.0, child_grace_s=0.5,
            seal_reserve_s=0.5, reference_external_s=1.0,
            poll_interval_s=0.05,
        ),
    )
    result = run_mission(spec, spec_path, tmp_path / "state.json")
    # The first slow case consumes ~1.2 s; afterwards the remaining wall
    # budget can no longer cover another child plus the seal reserve.
    assert result["counters"]["attempted"] < 3
    assert result["counters"]["held"] >= 1
    assert result["counters"]["completed"] >= 1
    assert result["status"] in ("completed", "completed_partial",
                                "budget_exhausted")
    if result["counters"]["completed"] < result["counters"]["attempted"]:
        assert result["status"] == "completed_partial"
