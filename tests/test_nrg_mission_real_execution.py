"""A1.3 real bounded host execution: one full supervisor mission through
the actual candidate-built NRG binaries (interface + computing module),
on a tiny disposable 0D case, single child/thread, hard external deadline.

This is engineering verification of the supervisor infrastructure only.
The case is deliberately distinct from every accepted F/G state and
horizon; no accepted science is repeated and no scientific result is
claimed.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import time
import zipfile
from pathlib import Path
import os

import pytest

from nrg_mission import MISSION_SPEC_SCHEMA
from nrg_mission.supervisor import MissionSupervisor
from test_nrg_mission_contract import make_limits

NRG_BUILD = Path(
    os.environ.get("NRG_REPLAY_NRG_BUILD", "/unconfigured/historical-replay/NRG/build/bin/Release")
)
INTERFACE = NRG_BUILD / "package_interface_0D_ignition_delay_campaign"
COMPUTING = NRG_BUILD / "computing_module"

pytestmark = pytest.mark.skipif(
    not INTERFACE.is_file() or not COMPUTING.is_file(),
    reason="candidate NRG build not present",
)


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture(scope="module")
def real_case(tmp_path_factory):
    """A disposable prepared case directory (created once per test run)."""
    root = tmp_path_factory.mktemp("nrg-real")
    task_setup = NRG_BUILD.parents[2] / "package_interface" / "task_setup"
    work = root / "work"
    work.mkdir()
    requests = root / "requests"
    requests.mkdir()
    # The interface stages task_setup from its working directory, which
    # the supervisor sets to the namelist's directory.
    shutil.copytree(task_setup, requests / "task_setup", dirs_exist_ok=False)
    nml = requests / "setup_input.nml"
    nml.write_text(
        "! Disposable A1.3 supervisor engineering-verification case.\n"
        "&case_config\n"
        "    numerical_variant = 'default'\n"
        "    case_id = 'R000001'\n"
        "    case_fingerprint = 'a10000000000000000000000000000b3'\n"
        "    case_directory = 'R000001'\n"
        "    case_label = 'A1.3 supervisor real bounded execution (eng only)'\n"
        "    campaign_id = 'a1_supervisor_smoke'\n"
        "    results_root = '" + str(root / "stage") + "'\n"
        "/\n"
        "&reactor_config\n"
        "    reactor_type = 'constant_volume'\n"
        "    cells_number_x = 2\n"
        "    cell_length_x = 0.0001\n"
        "/\n"
        "&mixture_config\n"
        "    hydrogen_mole_percent = 9.5\n"
        "    n2_o2_molar_ratio = 3.762\n"
        "    initial_temperature = 1350\n"
        "    initial_pressure = 101325\n"
        "/\n"
        "&physics_config\n"
        "    mechanism_id = 'keromnes'\n"
        "    solver_id = 'cpm'\n"
        "    initial_time_step = 1e-08\n"
        "    cfl_enabled = .false.\n"
        "    cfl_coefficient = 0.25\n"
        "/\n"
        "&chemistry_backend_config\n"
        "    chemistry_backend = 'slatec'\n"
        "/\n"
        "&run_control_config\n"
        "    termination_mode = 'simulation_time'\n"
        "    final_time_ms = 0.04\n"
        "    wall_time_limit_s = 25\n"
        "    wall_time_reserve_s = 5\n"
        "/\n"
        "&output_config\n"
        "    postprocess_interval_us = 10\n"
        "    field_save_interval_us = 100\n"
        "    checkpoint_interval_us = 250\n"
        "    save_spatial_fields = .false.\n"
        "/\n"
    )
    return root, nml


def test_real_bounded_nrg_mission(tmp_path, real_case):
    root, nml = real_case
    stage = root / "stage"
    stage.mkdir(exist_ok=True)  # spec roots must exist and be real dirs
    archive = tmp_path / "archive"
    archive.mkdir()
    grant = tmp_path / "mission_grant.json"
    grant.write_text(json.dumps({
        "issued_at": time.time() - 5,
        "expires_at": time.time() + 3600,
        "scope": "a1.3-engineering-verification",
    }))
    spec = {
        "schema": MISSION_SPEC_SCHEMA,
        "mission_id": "a1-real-bounded-exec",
        "grant_sha256": sha(grant),
        "pins": {
            "computing_module": {
                "path": str(COMPUTING), "sha256": sha(COMPUTING),
            },
            "interface": {
                "path": str(INTERFACE), "sha256": sha(INTERFACE),
            },
            "input_hashes": {str(nml): sha(nml)},
        },
        "roots": {
            "stage_dir": str(stage),
            "archive_dir": str(archive),
        },
        "limits": make_limits(
            mission_wall_s=120.0,
            child_external_s=30.0,   # hard: run+grace+kill inside 30 s
            child_grace_s=3.0,
            poll_interval_s=0.2,
            seal_reserve_s=5.0,
        ),
        "forecast": {"payload_bytes_forecast": 100_000,
                     "wall_s_forecast": 1.0},
        "cases": [{
            "case_id": "R000001",
            "namelist": str(nml),
            "expected": {"final_time_s": 4.0e-5, "cadence_s": 1.0e-5},
        }],
        "inheritance": [],
    }
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(spec))
    state_path = tmp_path / "state.json"

    sup = MissionSupervisor(state_path)
    result = sup.start(spec_path)

    assert result["status"] == "completed", result
    assert result["counters"]["completed"] == 1
    assert result["counters"]["failed"] == 0
    # Real case evidence recorded.
    with open(state_path) as fh:
        data = json.load(fh)
    evidence = data["cases"]["R000001"]["evidence"]
    assert evidence["consumed_controls"]["native_final_time_s"] == \
        pytest.approx(4.0e-5, rel=1e-3)
    assert evidence["endpoint"]["verdict"] == "SAVED_ENDPOINT_WITHIN_CADENCE"
    assert evidence["rows"] == 5  # 0 + 10us...40us at 10us cadence
    assert evidence["closure"]["min_Y"] >= 0.0
    # Archive sealed and independently verified on readback.
    archives = list(archive.glob("*.zip"))
    assert len(archives) == 1
    with zipfile.ZipFile(archives[0]) as zf:
        names = zf.namelist()
        hist_members = [n for n in names
                         if n.endswith("R000001/reactor_history.dat")]
        assert hist_members, names
        manifest = json.loads(zf.read("SHA256_MANIFEST_RAW.json"))
    assert hist_members[0] in manifest

    # A second start on the terminal mission is refused (no relaunch).
    with pytest.raises(Exception):
        sup.start(spec_path)
