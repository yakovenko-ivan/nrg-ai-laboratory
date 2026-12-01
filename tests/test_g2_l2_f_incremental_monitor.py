"""G2-L2/F opt-in incremental monitor: stdlib-only, mock-NRG qualification.

No real CFD process or NRG binary is imported/launched by this test suite.
"""
from __future__ import annotations

import csv
from dataclasses import asdict
import json
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from campaign_tools.campaign_runner import CampaignRunner, build_parser
from nrg_analysis import quasistationary_core as core
from nrg_analysis.quasistationary_incremental import (
    IncrementalQuasistationarityMonitor, MonitorStop,
)

PROFILE = "0d_cv_post_ignition_quasistationary_v2_horizon"
REGISTRY = Path(__file__).resolve().parents[1] / "config/termination_profiles.json"


def history_rows(n=201, *, stable=True):
    rows = []
    for i in range(n):
        if i == 0 or not stable:
            T, p, h2 = 1000.0, 101325.0, 0.1
        else:
            T, p, h2 = 2600.0, 250000.0, 0.001
        rows.append(
            f"{i:.1f} {T:.12E} 1.0 {p:.12E} 1.0 "
            f"{h2:.12E} {1.0-h2:.12E}\n"
        )
    return rows


def setup_text():
    return (
        "&post_processor\n"
        " POST_PROCESSOR_OUTPUT_FILE = 'reactor_history.dat'\n"
        " SAVE_TIME_UNITS = 'microseconds'\n"
        " OPERATIONS_NUMBER = 5\n"
        " FIELD_NAME = 'temperature'\n"
        " FIELD_NAME = 'pressure'\n"
        " FIELD_NAME = 'density'\n"
        " FIELD_NAME = 'specie_mass_fraction(H2)'\n"
        " FIELD_NAME = 'specie_mass_fraction(H2O)'\n"
        "/\n"
    )


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.case = Path(self.temp.name) / 'case'
        (self.case/'task_setup').mkdir(parents=True)
        (self.case/'task_setup'/'post_processor# 1.inf').write_text(setup_text())
        self.history = self.case/'reactor_history.dat'
        self.profile = core.load_profile(REGISTRY, PROFILE)

    def monitor(self, **kwargs):
        return IncrementalQuasistationarityMonitor(self.case, self.profile, **kwargs)

    def assert_parity(self, snap):
        self.assertTrue(snap.caught_up)
        self.assertEqual(asdict(snap.result), asdict(core.evaluate_case(self.case, self.profile)))

    def test_initial_file_not_created_is_wait_not_false_positive(self):
        m=self.monitor()
        snap=m.poll()
        self.assertFalse(snap.caught_up)
        self.assertIsNone(snap.result)
        self.assertEqual(snap.total_numeric_rows, 0)

    def test_full_history_parity(self):
        self.history.write_text(''.join(history_rows()))
        snap=self.monitor().poll()
        self.assert_parity(snap)
        self.assertEqual(snap.total_numeric_rows, 201)
        self.assertLessEqual(snap.maximum_retained_numeric_rows, 103)
        self.assertTrue(snap.result.reached)

    def test_prefix_parity(self):
        rows=history_rows()
        self.history.write_bytes(b'')
        m=self.monitor()
        for i, row in enumerate(rows,1):
            with self.history.open('a') as out:out.write(row)
            snap=m.poll()
            if i in (1,2,25,50,99,100,101,125,150,175,201):
                self.assert_parity(snap)
        self.assertTrue(snap.result.reached)

    def test_preignition_complete_window_parity(self):
        self.history.write_text(''.join(history_rows(stable=False)))
        snap=self.monitor().poll()
        self.assert_parity(snap)
        self.assertEqual(snap.result.status,'pre_ignition')
        self.assertFalse(snap.result.reached)

    def test_missing_newline_never_positive(self):
        rows=history_rows()
        self.history.write_bytes(''.join(rows[:-1]).encode()+rows[-1][:17].encode())
        m=self.monitor()
        snap=m.poll()
        self.assertFalse(snap.caught_up)
        self.assertTrue(snap.pending_partial_line)
        self.assertIsNone(snap.result)
        with self.history.open('ab') as out:out.write(rows[-1][17:].encode())
        self.assert_parity(m.poll())

    def test_backlog_never_positive_before_full_catchup(self):
        self.history.write_text(''.join(history_rows(1200)))
        m=self.monitor(max_bytes_per_poll=65536)
        snap=m.poll()
        self.assertFalse(snap.caught_up)
        self.assertIsNone(snap.result)
        for _ in range(15):
            snap=m.poll()
            if snap.caught_up:break
        self.assert_parity(snap)
        self.assertEqual(snap.total_numeric_rows,1200)

    def test_complete_malformed_line_is_fatal(self):
        self.history.write_text(''.join(history_rows(2))+'BROKEN\n')
        with self.assertRaises(MonitorStop):self.monitor().poll()

    def test_duplicate_time_is_fatal(self):
        rows=history_rows(3)
        self.history.write_text(rows[0]+rows[1]+rows[1])
        with self.assertRaisesRegex(MonitorStop,'strictly increasing'):self.monitor().poll()

    def test_nonfinite_is_fatal(self):
        row=history_rows(2)[1].replace('2.600000000000E+03','1.000000000000E+309')
        self.history.write_text(history_rows(2)[0]+row)
        with self.assertRaisesRegex(MonitorStop,'nonfinite'):self.monitor().poll()

    def test_truncation_after_poll_is_fatal(self):
        self.history.write_text(''.join(history_rows(20)))
        m=self.monitor();m.poll()
        self.history.write_text(history_rows(1)[0])
        with self.assertRaisesRegex(MonitorStop,'truncated'):m.poll()

    def test_inode_replacement_is_fatal(self):
        self.history.write_text(''.join(history_rows(20)))
        m=self.monitor();m.poll()
        tmp=self.case/'swap.dat';tmp.write_text(''.join(history_rows(25)))
        tmp.replace(self.history)
        with self.assertRaisesRegex(MonitorStop,'inode changed'):m.poll()

    def test_setup_mutation_is_fatal(self):
        self.history.write_text(''.join(history_rows(20)))
        m=self.monitor();m.poll()
        with (self.case/'task_setup'/'post_processor# 1.inf').open('a') as f:f.write('!mutation\n')
        with self.assertRaisesRegex(MonitorStop,'setup changed'):m.poll()

    def test_sample_density_cap_is_fatal(self):
        self.history.write_text(''.join(history_rows(150)))
        with self.assertRaisesRegex(MonitorStop,'window row cap'):
            self.monitor(max_window_rows=70).poll()

    def test_final_catchup_from_unpolled_complete_history(self):
        self.history.write_text(''.join(history_rows()))
        snapshot = self.monitor().reconcile_after_exit()
        self.assert_parity(snapshot)
        self.assertEqual(snapshot.total_numeric_rows, 201)

    def test_final_catchup_detects_late_malformed_record(self):
        self.history.write_text(''.join(history_rows(50)))
        m = self.monitor()
        self.assertTrue(m.poll().caught_up)
        with self.history.open('a') as out:
            out.write('CORRUPT AFTER THE LAST LIVE POLL\n')
        with self.assertRaisesRegex(MonitorStop, 'malformed'):
            m.reconcile_after_exit()

    def test_final_catchup_rejects_partial_eof(self):
        self.history.write_text(''.join(history_rows(50)) + '23.0 500.0')
        with self.assertRaisesRegex(MonitorStop, 'incomplete final-history line'):
            self.monitor().reconcile_after_exit()

    def test_final_catchup_is_bounded(self):
        self.history.write_text(''.join(history_rows(500)))
        m = self.monitor(max_line_bytes=256, max_bytes_per_poll=512, chunk_bytes=256)
        with self.assertRaisesRegex(MonitorStop, 'byte cap'):
            m.reconcile_after_exit(max_final_bytes=1024, max_final_polls=15)
        self.assertLessEqual(m.max_rows_seen, 103)

    def test_nrg_output_counter_append_is_accepted_and_verified(self):
        self.history.write_text(''.join(history_rows()))
        m = self.monitor()
        self.assertTrue(m.poll().caught_up)
        with (self.case/'task_setup/post_processor# 1.inf').open('a') as out:
            out.write(' &PPROC_OUTPUT_COUNTER\n OUTPUT_COUNTER  =         201\n /\n')
        self.assert_parity(m.reconcile_after_exit())

    def test_nrg_output_counter_mismatch_is_fatal(self):
        self.history.write_text(''.join(history_rows()))
        m = self.monitor()
        with (self.case/'task_setup/post_processor# 1.inf').open('a') as out:
            out.write(' &PPROC_OUTPUT_COUNTER\n OUTPUT_COUNTER  =         200\n /\n')
        with self.assertRaisesRegex(MonitorStop, 'counter differs'):
            m.reconcile_after_exit()

    def test_nrg_output_counter_plus_unauthorized_mutation_is_fatal(self):
        self.history.write_text(''.join(history_rows()))
        m = self.monitor()
        with (self.case/'task_setup/post_processor# 1.inf').open('a') as out:
            out.write(' &PPROC_OUTPUT_COUNTER\n OUTPUT_COUNTER  =         201\n /\n!unexpected\n')
        with self.assertRaisesRegex(MonitorStop, 'changed beyond NRG counter'):
            m.reconcile_after_exit()

    def test_fortran_implicit_exponent_canonical(self):
        self.assertEqual(core._parse_numeric_row('0.566278959029-300 1.250D+00',
                         self.history,1),[0.566278959029e-300,1.25])

    def test_synthetic_one_second_bounded(self):
        # Discrete 2us cadence, 500001 rows, stream in 500-row chunks.
        m=self.monitor(max_window_rows=512)
        base=history_rows(2)[1].split()
        for start in range(0,500001,500):
            lines=[]
            for i in range(start,min(start+500,500001)):
                row=base.copy()
                row[0]=f'{i*2:.12E}'
                if i==0:
                    row[1]='1.000000000000E+03'
                    row[3]='1.013250000000E+05'
                    row[5]='1.000000000000E-01'
                    row[6]='9.000000000000E-01'
                lines.append(' '.join(row)+'\n')
            m.ingest_complete_bytes(''.join(lines).encode())
        self.assertEqual(m.count,500001)
        self.assertEqual(m.last_time,1.0)
        self.assertLessEqual(m.max_rows_seen,54)
        self.assertTrue(m.evaluate_latest().reached)


def mock_lab(root, *, malformed=False, two_cases=False):
    for folder in ('campaigns','runs','studies','resources/task_setup','bin','config'):
        (root/folder).mkdir(parents=True,exist_ok=True)
    exe=root/'bin/computing_module'
    lines=''.join(history_rows()) if not malformed else 'BROKEN NUMERIC ROW\n'
    exe.write_text('#!/bin/sh\n'
        "cat > reactor_history.dat <<'EOF'\n"+lines+'EOF\n'
        'i=0\nwhile [ ! -f run_control.stop ] && [ $i -lt 400 ]; do\n'
        '  sleep 0.01\n  i=$((i+1))\ndone\n'
        'if [ -f run_control.stop ]; then\n'
        "cat > run_control_status.inf <<'EOF'\n"
        '&run_control_status\n termination_reason = "external_stop_request"\n'
        ' final_simulation_time = 2.0e-4\n elapsed_wall_time = 0.1\n'
        ' restart_checkpoint_required = .false.\n/\nEOF\nexit 0\nfi\nexit 9\n')
    exe.chmod(0o755)
    iface=root/'bin/package_interface';iface.write_text('#!/bin/sh\nexit 0\n');iface.chmod(0o755)
    cfg=root/'config/campaign_runner.json'
    cfg.write_text(json.dumps({'threads':1,'max_concurrent_cases':1,
        'limit_library_threads':True,'poll_seconds':0.01,'max_runtime_seconds':6,
        'success_exit_codes':[0],'skip_statuses':['finished','condition_met'],
        'rerun_failed':True,'archive_old_monitor_files':False,
        'monitor_log_each_read':False,'verify_case_fingerprint':True,
        'stop_request_file':'run_control.stop','run_control_status_file':'run_control_status.inf',
        'graceful_stop_timeout_seconds':1,'force_kill_on_graceful_stop_timeout':True,
        'monitor_rules':[]}))
    shutil.copyfile(REGISTRY,root/'config/termination_profiles.json')
    labtoml=root/'config/laboratory.toml'
    labtoml.write_text(f"""[paths]
research_root = "{root}"
campaign_root = "{root/'campaigns'}"
runs_root = "{root/'runs'}"
studies_root = "{root/'studies'}"
task_setup_template = "{root/'resources/task_setup'}"
[runtime]
computing_module = "{exe}"
package_interface_0d = "{iface}"
[execution]
default_threads = 1
runner_config = "{cfg}"
""")
    manifest=root/'campaigns/cases.csv'
    with manifest.open('w',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=['case_id','case_fingerprint','case_path','label',
                                           'run_control_config.termination_mode'])
        writer.writeheader()
        for number in range(1,3 if two_cases else 2):
            case=root/'runs'/f'R{number:06}'
            (case/'task_setup').mkdir(parents=True)
            (case/'setup_input.nml').write_text('&case\n case_fingerprint="f1"\n/\n')
            (case/'task_setup/post_processor# 1.inf').write_text(setup_text())
            writer.writerow({'case_id':case.name,'case_fingerprint':'f1','case_path':str(case),
                 'label':'synthetic mock only','run_control_config.termination_mode':'either'})
    return manifest,cfg,labtoml


def fast_finished_mock(root, *, corrupt=False, with_counter=True):
    # A subprocess that finishes before the monitor's first wall-time tick.
    # Real NRG is not used; all output is from an isolated shell fixture.
    lines = ''.join(history_rows()) + ('BROKEN FINAL ROW\n' if corrupt else '')
    counter = ('cat >> "task_setup/post_processor# 1.inf" <<\'EOF\'\n'
               ' &PPROC_OUTPUT_COUNTER\n OUTPUT_COUNTER  =         201\n /\nEOF\n'
               if with_counter else '')
    script = ("#!/bin/sh\ncat > reactor_history.dat <<'EOF'\n" + lines + 'EOF\n'
              + counter
              + "cat > run_control_status.inf <<'EOF'\n"
              + '&run_control_status\n termination_reason = "final_simulation_time"\n'
              + ' final_simulation_time = 1.0\n elapsed_wall_time = 0.001\n'
              + ' restart_checkpoint_required = .false.\n/\nEOF\nexit 0\n')
    exe = root/'bin/computing_module'
    exe.write_text(script)
    exe.chmod(0o755)


class RunnerIntegrationMockTests(unittest.TestCase):
    def test_opt_in_physical_stop_with_mock_binary(self):
        with tempfile.TemporaryDirectory() as td:
            manifest,cfg,labtoml=mock_lab(Path(td))
            runner=CampaignRunner(manifest,cfg,labtoml,termination_profile_name=PROFILE,
                       physical_monitor_mode='incremental')
            self.assertEqual(runner.run(),0)
            case=Path(td)/'runs/R000001'
            status=json.loads((case/'run_status.json').read_text())
            self.assertEqual(status['status'],'condition_met')
            self.assertTrue(status['physical_condition_met'])
            self.assertIsNone(status['physical_monitor_failure'])
            self.assertEqual(status['physical_monitor_mode'],'incremental')
            self.assertTrue((case/'run_control.stop').exists())

    def test_fatal_monitor_fault_graceful_stop_and_halt_before_next_case(self):
        with tempfile.TemporaryDirectory() as td:
            manifest,cfg,labtoml=mock_lab(Path(td),two_cases=True)
            runner=CampaignRunner(manifest,cfg,labtoml,termination_profile_name=PROFILE,
                       physical_monitor_mode='incremental')
            with patch('campaign_tools.campaign_runner.IncrementalQuasistationarityMonitor.poll',
                       side_effect=MonitorStop('injected malformed record')):
                self.assertEqual(runner.run(),2)
            first=Path(td)/'runs/R000001'
            status=json.loads((first/'run_status.json').read_text())
            self.assertEqual(status['status'],'failed')
            self.assertEqual(status['termination_condition'],'physical_monitor_failure')
            self.assertFalse(status['physical_condition_met'])
            self.assertIn('injected malformed record',status['physical_monitor_failure'])
            self.assertTrue(status['graceful_stop_requested'])
            self.assertTrue((first/'run_failed.done').is_file())
            self.assertFalse((Path(td)/'runs/R000002'/'run_status.json').exists())

    def test_fast_final_time_no_live_poll_requires_final_reconciliation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest,cfg,labtoml = mock_lab(root)
            fast_finished_mock(root)
            runner = CampaignRunner(manifest,cfg,labtoml,
                       termination_profile_name=PROFILE, physical_monitor_mode='incremental')
            self.assertEqual(runner.run(),0)
            status = json.loads((root/'runs/R000001/run_status.json').read_text())
            self.assertEqual(status['status'], 'finished')
            self.assertEqual(status['termination_condition'], 'physical_time_horizon')
            self.assertEqual(status['physical_monitor_final_history_rows'], 201)
            self.assertTrue(status['physical_monitor_final_history_verified'])
            # Final data may satisfy the criterion, but no online stop occurred.
            self.assertFalse(status['physical_condition_met'])
            self.assertEqual(status['physical_condition_status'], 'quasistationary')
            self.assertIsNone(status['physical_monitor_failure'])

    def test_fast_final_time_corrupt_last_record_halts_before_next(self):
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            manifest,cfg,labtoml=mock_lab(root,two_cases=True)
            fast_finished_mock(root,corrupt=True)
            runner=CampaignRunner(manifest,cfg,labtoml,
                       termination_profile_name=PROFILE,physical_monitor_mode='incremental')
            self.assertEqual(runner.run(),2)
            first=root/'runs/R000001'
            status=json.loads((first/'run_status.json').read_text())
            self.assertEqual(status['status'], 'failed')
            self.assertEqual(status['termination_condition'], 'physical_monitor_failure')
            self.assertIn('malformed',status['physical_monitor_failure'])
            self.assertFalse(status['physical_condition_met'])
            self.assertFalse((root/'runs/R000002/run_status.json').exists())

    def test_unsupported_opt_in_rejected_before_process(self):
        with tempfile.TemporaryDirectory() as td:
            manifest,cfg,labtoml=mock_lab(Path(td))
            with self.assertRaisesRegex(ValueError,'qualified only'):
                CampaignRunner(manifest,cfg,labtoml,physical_monitor_mode='incremental')

    def test_cli_default_legacy(self):
        args=build_parser().parse_args(['one.csv','runner.json'])
        self.assertEqual(args.physical_monitor_mode,'legacy')

if __name__ == '__main__':unittest.main()
