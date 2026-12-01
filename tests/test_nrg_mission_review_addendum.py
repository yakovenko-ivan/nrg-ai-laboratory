"""A1.3 review-addendum tests: symlinked pins/roots, seal deadline,
interruption-resume accounting, supervisor-level inheritance counter and
lock-free status during a live run.
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from nrg_mission import MISSION_SPEC_SCHEMA
from nrg_mission.archive import ArchiveError, seal_archive
from nrg_mission.spec import SpecError, check_pins, check_roots
from nrg_mission.supervisor import MissionSupervisor
from test_nrg_mission_contract import make_limits, write_grant
from test_nrg_mission_supervisor import build_mission, fake_bins, run_mission, \
    sha


def test_symlinked_pin_rejected(tmp_path):
    real = tmp_path / "real_cm"
    real.write_text("#!/bin/sh\n:")
    link = tmp_path / "cm_link"
    link.symlink_to(real)
    spec = {
        "pins": {
            "computing_module": {
                "path": str(link), "sha256": sha(real),
            },
            "interface": {"path": str(real), "sha256": sha(real)},
        }
    }
    with pytest.raises(SpecError, match="symlink"):
        check_pins(spec)


def test_symlinked_root_rejected(tmp_path):
    real = tmp_path / "real_stage"
    real.mkdir()
    link = tmp_path / "stage_link"
    link.symlink_to(real)
    spec = {"roots": {"stage_dir": str(link),
                      "archive_dir": str(real)}}
    with pytest.raises(SpecError, match="symlink"):
        check_roots(spec)


def test_seal_deadline_preserves_truthful_partial(tmp_path):
    stage = tmp_path / "stage"
    stage.mkdir()
    for i in range(5):
        (stage / f"m{i}.dat").write_bytes(b"x" * 10)

    def exploding_check():
        raise ArchiveError("seal deadline exceeded (test)")

    with pytest.raises(ArchiveError, match="seal deadline"):
        seal_archive(
            members=[(f"m{i}.dat", stage / f"m{i}.dat") for i in range(5)],
            archive_path=tmp_path / "arch" / "m.zip",
            case_records={},
            progress_check=exploding_check,
        )
    # No partial archive left behind; stage preserved.
    assert not (tmp_path / "arch" / "m.zip").exists()
    assert not (tmp_path / "arch" / "m.tmp").exists()
    assert all((stage / f"m{i}.dat").exists() for i in range(5))


def test_interrupted_case_resume_accounting(tmp_path, fake_bins):
    """A case interrupted mid-run is recovered on restart exactly once:
    the arm is counted 'attempted' once, launches are tracked separately,
    and the cumulative budget accumulates without double counting."""
    iface, cm = fake_bins
    spec, spec_path = build_mission(
        tmp_path, iface, cm,
        cases={"res1": {"native_final_s": 1e-5, "rows": 11,
                        "cadence_s": 1e-6}},
    )
    state_path = tmp_path / "state.json"
    spec_path.write_text(json.dumps(spec))

    # First supervisor run "crashes" after persisting the attempt: the
    # case dir exists (prepared+run done) but no completion was recorded.
    sup = MissionSupervisor(state_path)
    with sup.state:
        data = sup.state.initialize(spec, spec["grant_sha256"])
        sup.state.mark_running(data)
        sup.state.mark_case(data, "res1", "attempted")
        sup.state.add_elapsed(data, 1.25)  # crash after 1.25 s of work

    # Restart: a fresh supervisor resumes the interrupted mission.
    result = sup.start(spec_path)
    assert result["status"] == "completed"
    assert result["counters"]["attempted"] == 1  # arm counted once
    assert result["counters"]["completed"] == 1
    with open(state_path) as fh:
        data = json.load(fh)
    assert data["cases"]["res1"]["attempts"] == 2  # two launches recorded
    # Cumulative budget includes pre-crash and resume work, no reset.
    assert data["budget"]["cumulative_elapsed_s"] >= 1.25


def test_supervisor_level_inheritance_counter(tmp_path, fake_bins):
    """Inheritance binds a prior archive member without execution; the
    inherited counter is exercised through the full supervisor."""
    iface, cm = fake_bins
    # Build a source archive with one member.
    src_stage = tmp_path / "src"
    src_stage.mkdir()
    (src_stage / "prior.dat").write_bytes(b"prior-bytes")
    src_archive = tmp_path / "prior.zip"
    receipt = seal_archive(
        members=[("prior.dat", src_stage / "prior.dat")],
        archive_path=src_archive,
        case_records={},
    )
    digest = receipt["manifest"]["prior.dat"]["sha256"]

    spec, spec_path = build_mission(
        tmp_path, iface, cm,
        cases={"new1": {"native_final_s": 1e-5, "rows": 11,
                        "cadence_s": 1e-6}},
        inheritance=[{
            "archive": str(src_archive),
            "member": "prior.dat",
            "raw_sha256": digest,
            "case_id": "inh1",
        }],
    )
    result = run_mission(spec, spec_path, tmp_path / "state.json")
    assert result["counters"]["inherited"] == 1
    assert result["cases"]["inh1"] == "inherited"
    assert result["counters"]["completed"] == 1  # new case still runs


def test_status_readonly_during_live_run(tmp_path, fake_bins):
    """status_readonly works while a supervisor holds the exclusive lock."""
    iface, cm = fake_bins
    spec, spec_path = build_mission(
        tmp_path, iface, cm,
        cases={"slow1": {"mode": "slow", "slow_s": 1.5,
                         "native_final_s": 1e-5, "rows": 11,
                         "cadence_s": 1e-6}},
    )
    state_path = tmp_path / "state.json"
    spec_path.write_text(json.dumps(spec))
    sup = MissionSupervisor(state_path)

    import threading
    t = threading.Thread(target=lambda: sup.start(spec_path))
    t.start()
    try:
        deadline = time.time() + 10
        while time.time() < deadline:
            if state_path.exists():
                break
            time.sleep(0.05)
        # The run holds the lock; the lock-free status still answers.
        observer = MissionSupervisor(state_path)
        result = observer.status_readonly()
        assert result["mission_id"] == "m1"
        assert result["status"] in ("prepared", "running")
    finally:
        t.join(timeout=60)
    assert not t.is_alive()
