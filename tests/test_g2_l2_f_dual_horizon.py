"""G2-L2/F dual-termination regression tests. No NRG/Cantera/CFD execution.

One local mock executable (an ordinary POSIX sh script) is used to emulate the
run-control status file and the existing LAB runner lifecycle. These tests do
NOT establish Fortran runtime correctness or real chemistry correctness.
"""
from __future__ import annotations

import csv
import json
from pathlib import Path
import tempfile
import unittest

from agent_workspace.lab_bridge import physical_launch_plan
from campaign_tools.campaign_runner import CampaignRunner
from nrg_analysis.laboratory import Laboratory


NEW = "0d_cv_post_ignition_quasistationary_v2_horizon"
OLD = "0d_cv_post_ignition_quasistationary_v2"


def _lab(root: Path, *, shell: str, mode: str = "either", fast_monitor: bool = False):
    for name in ("campaigns", "runs", "studies", "resources/task_setup", "bin", "config"):
        (root / name).mkdir(parents=True, exist_ok=True)
    exe = root / "bin" / "computing_module"
    exe.write_text("#!/bin/sh\n" + shell + "\n", encoding="utf-8")
    exe.chmod(0o755)
    interface = root / "bin" / "package_interface"
    interface.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    interface.chmod(0o755)
    cfg = root / "config" / "campaign_runner.json"
    cfg.write_text(json.dumps({
        "threads": 1, "max_concurrent_cases": 1, "limit_library_threads": True,
        "poll_seconds": 0.01, "max_runtime_seconds": 3,
        "success_exit_codes": [0], "skip_statuses": ["finished", "condition_met"],
        "rerun_failed": False, "archive_old_monitor_files": False,
        "monitor_log_each_read": False, "verify_case_fingerprint": True,
        "stop_request_file": "run_control.stop",
        "run_control_status_file": "run_control_status.inf",
        "graceful_stop_timeout_seconds": 1,
        "force_kill_on_graceful_stop_timeout": True, "monitor_rules": [],
    }), encoding="utf-8")
    original = json.loads((Path(__file__).resolve().parents[1] / "config" / "termination_profiles.json").read_text())
    if fast_monitor:
        original["profiles"][NEW]["check_wall_interval_s"] = 0.02
        original["profiles"][NEW]["window"]["min_points"] = 3
    registry = root / "config" / "termination_profiles.json"
    registry.write_text(json.dumps(original), encoding="utf-8")
    labtoml = root / "config" / "laboratory.toml"
    labtoml.write_text(f'''[paths]
research_root = "{root}"
campaign_root = "{root / 'campaigns'}"
runs_root = "{root / 'runs'}"
studies_root = "{root / 'studies'}"
task_setup_template = "{root / 'resources' / 'task_setup'}"

[runtime]
computing_module = "{exe}"
package_interface_0d = "{interface}"

[execution]
default_threads = 1
runner_config = "{cfg}"
termination_profiles = "{registry}"
''', encoding="utf-8")
    case = root / "runs" / "R000001"
    task = case / "task_setup"
    task.mkdir(parents=True)
    fingerprint = "g2-l2-f-provenance"
    (case / "setup_input.nml").write_text(
        f"&case\n case_fingerprint='{fingerprint}'\n/\n", encoding="utf-8")
    (task / "post_processor# 1.inf").write_text(
        "&post_processor\n"
        " POST_PROCESSOR_OUTPUT_FILE = 'reactor_history.dat'\n"
        " SAVE_TIME_UNITS = 'microseconds'\n"
        " OPERATIONS_NUMBER = 5\n"
        " FIELD_NAME = 'temperature'\n"
        " FIELD_NAME = 'pressure'\n"
        " FIELD_NAME = 'density'\n"
        " FIELD_NAME = 'specie_mass_fraction(H2)'\n"
        " FIELD_NAME = 'specie_mass_fraction(H2O)'\n/\n", encoding="utf-8")
    manifest = root / "campaigns" / "cases.csv"
    with manifest.open("w", newline="", encoding="utf-8") as out:
        w = csv.DictWriter(out, fieldnames=[
            "case_id", "case_fingerprint", "case_path", "label",
            "run_control_config.termination_mode",
            "run_control_config.final_time_ms",
        ])
        w.writeheader()
        w.writerow({
            "case_id": "R000001", "case_fingerprint": fingerprint,
            "case_path": str(case), "label": "horizon mock",
            "run_control_config.termination_mode": mode,
            "run_control_config.final_time_ms": "1000.0",
        })
    return manifest, cfg, labtoml, case


HORIZON_SHELL = r'''
echo invoked >> invocation_counter.txt
cat > reactor_history.dat <<'EOF'
0        1000 1 101325 1.0 0.10 0.90
1000000  1000 1 101325 1.0 0.10 0.90
EOF
cat > run_control_status.inf <<'EOF'
&run_control_status
 termination_reason = 'final_simulation_time'
 final_simulation_time = 1.0000000000000
 elapsed_wall_time = 0.002
 restart_checkpoint_required = .false.
/
EOF
exit 0
'''

PLATEAU_SHELL = r'''
echo invoked >> invocation_counter.txt
cat > reactor_history.dat <<'EOF'
0    1000 1 101325 1.0 0.10 0.90
50   2600 1 250000 1.0 0.001 0.999
100  2600 1 250000 1.0 0.001 0.999
150  2600 1 250000 1.0 0.001 0.999
200  2600 1 250000 1.0 0.001 0.999
EOF
n=0
while [ ! -f run_control.stop ] && [ "$n" -lt 250 ]; do
 sleep 0.01
 n=$((n+1))
done
if [ ! -f run_control.stop ]; then exit 9; fi
cat > run_control_status.inf <<'EOF'
&run_control_status
 termination_reason = 'external_stop_request'
 final_simulation_time = 2e-4
 elapsed_wall_time = 0.05
 restart_checkpoint_required = .false.
/
EOF
exit 0
'''


class G2L2FDualHorizonTests(unittest.TestCase):
    def test_registry_is_additive(self):
        profile = json.loads((Path(__file__).resolve().parents[1] / "config" / "termination_profiles.json").read_text())["profiles"]
        self.assertEqual(len(profile), 5)
        self.assertEqual(profile[OLD]["required_run_control_modes"], ["wall_time"])
        self.assertEqual(profile[NEW]["required_run_control_modes"], ["wall_time", "either"])
        for key, value in profile[OLD].items():
            if key in {"description", "required_run_control_modes"}:
                continue
            self.assertEqual(profile[NEW][key], value, f"mismatch: {key}")

    def test_only_new_profile_accepts_either(self):
        with tempfile.TemporaryDirectory() as td:
            manifest, _, labtoml, _ = _lab(Path(td), shell=HORIZON_SHELL)
            lab = Laboratory.load(labtoml)
            ready = physical_launch_plan(manifest, ["R000001"], NEW, lab)
            self.assertTrue(ready["can_start"], ready)
            legacy = physical_launch_plan(manifest, ["R000001"], OLD, lab)
            self.assertFalse(legacy["can_start"], legacy)
            self.assertIn("incompatible_run_control_mode", {b["reason"] for b in legacy["blockers"]})

    def test_new_profile_rejects_simulation_time_mode(self):
        with tempfile.TemporaryDirectory() as td:
            manifest, _, labtoml, _ = _lab(Path(td), shell=HORIZON_SHELL, mode="simulation_time")
            plan = physical_launch_plan(manifest, ["R000001"], NEW, Laboratory.load(labtoml))
            self.assertFalse(plan["can_start"], plan)

    def test_horizon_is_terminal_and_never_claims_products(self):
        with tempfile.TemporaryDirectory() as td:
            manifest, cfg, labtoml, case = _lab(Path(td), shell=HORIZON_SHELL)
            runner = CampaignRunner(manifest, cfg, labtoml, runner_job_id="first", termination_profile_name=NEW)
            self.assertEqual(runner.run(), 0)
            state = json.loads((case / "run_status.json").read_text())
            self.assertEqual(state["status"], "finished")
            self.assertEqual(state["termination_condition"], "physical_time_horizon")
            self.assertFalse(state["physical_condition_met"])
            self.assertNotEqual(state.get("physical_condition_status"), "quasistationary")
            self.assertIsNone(state.get("product_state"))
            self.assertEqual(state["nrg_termination_reason"], "final_simulation_time")
            self.assertAlmostEqual(state["nrg_final_simulation_time_s"], 1.0)
            self.assertTrue((case / "run_finished.done").exists())
            self.assertFalse((case / "run_condition_met.done").exists())
            self.assertEqual((case / "invocation_counter.txt").read_text().splitlines(), ["invoked"])
            # Ordinary continuation must skip this terminal, physically censored case.
            runner2 = CampaignRunner(manifest, cfg, labtoml, runner_job_id="second", termination_profile_name=NEW)
            self.assertEqual(runner2.run(), 0)
            self.assertEqual((case / "invocation_counter.txt").read_text().splitlines(), ["invoked"])

    def test_physical_plateau_still_takes_priority(self):
        with tempfile.TemporaryDirectory() as td:
            manifest, cfg, labtoml, case = _lab(Path(td), shell=PLATEAU_SHELL, fast_monitor=True)
            runner = CampaignRunner(manifest, cfg, labtoml, termination_profile_name=NEW)
            self.assertEqual(runner.run(), 0)
            state = json.loads((case / "run_status.json").read_text())
            self.assertEqual(state["status"], "condition_met")
            self.assertTrue(state["physical_condition_met"])
            self.assertEqual(state["termination_condition"], NEW)
            self.assertIsNotNone(state["product_state"])
            self.assertEqual(state["nrg_termination_reason"], "external_stop_request")

    def test_nonzero_exit_cannot_be_horizon_success(self):
        with tempfile.TemporaryDirectory() as td:
            manifest, cfg, labtoml, case = _lab(Path(td), shell="exit 7", fast_monitor=True)
            runner = CampaignRunner(manifest, cfg, labtoml, termination_profile_name=NEW)
            self.assertEqual(runner.run(), 0)  # runner job itself may finish with failed case
            state = json.loads((case / "run_status.json").read_text())
            self.assertEqual(state["status"], "failed")
            self.assertFalse(state["physical_condition_met"])


if __name__ == "__main__":
    unittest.main()
