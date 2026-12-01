"""A1.3 bounded reference worker test: one small Cantera 0D integration
through the reference adapter, under its own external deadline. The
reference adapter runs in a separately owned subprocess so the supervisor
can cap it independently of NRG children. Engineering verification only.
"""

from __future__ import annotations

import sys
import os
from pathlib import Path

import pytest

from nrg_mission.reference_adapter import ReferenceError, run_reference

pytestmark = [
    pytest.mark.timeout(120),
    pytest.mark.skipif(
        not Path(
            os.environ.get("NRG_REPLAY_REFERENCE_PYTHON", "/unconfigured/historical-replay/python")
        ).exists(),
        reason="candidate venv python not present",
    ),
]


def test_cantera_reference_worker_bounded(tmp_path):
    result = run_reference(
        work_dir=tmp_path,
        python_bin=(
            os.environ.get("NRG_REPLAY_REFERENCE_PYTHON", "/unconfigured/historical-replay/python")
        ),
        request={
            "mechanism": "h2o2.yaml",
            "T0": 1400.0,
            "p0": 101325.0,
            "composition": "H2:2, O2:1, N2:3.762",
            "final_time_s": 1e-4,
            "max_rows": 2000,
        },
        external_s=60.0,
        grace_s=2.0,
        log_dir=tmp_path,
    )
    assert result["n_rows"] >= 1
    row = result["rows"]
    assert row[1] > 1400.0  # ignition happened (T rose)


def test_reference_request_validation(tmp_path):
    with pytest.raises(ReferenceError, match="missing fields"):
        run_reference(
            work_dir=tmp_path,
            python_bin=sys.executable,
            request={"T0": 1400.0},
            external_s=10.0,
            grace_s=1.0,
            log_dir=tmp_path,
        )
    with pytest.raises(ReferenceError, match="engineering bounds"):
        run_reference(
            work_dir=tmp_path,
            python_bin=sys.executable,
            request={
                "mechanism": "h2o2.yaml",
                "T0": 1400.0, "p0": 101325.0,
                "composition": "H2:2, O2:1, N2:3.762",
                "final_time_s": 10.0,  # beyond engineering bounds
                "max_rows": 100,
            },
            external_s=10.0,
            grace_s=1.0,
            log_dir=tmp_path,
        )
