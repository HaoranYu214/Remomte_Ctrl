"""RV stepwise (formerly RV3) split executions, buffer lifetime and checkpoint integration tests."""
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, mock
import tempfile

import pandas as pd
from measurements.pmu.ftj import ftj_RV_stepwise as m
from keithley4200.pmu.ftj_waveform import rv_scan_levels


class FakePMU:
    def __init__(self, directory=None, empty_read=False, interrupt_at=None, shutdown_failure=False):
        self.commands = []
        self.directory = directory
        self.empty_read = empty_read
        self.interrupt_at = interrupt_at
        self.shutdown_failure = shutdown_failure
        self.init_count = self.executions = self.completed_reads = 0
        self.measuring = False
        self.running = False
        self.polls = 0

    def query(self, cmd):
        self.commands.append(cmd)
        if cmd == ':PMU:INIT 1':
            self.init_count += 1
            if self.directory and self.completed_reads:
                book = next(Path(self.directory).glob('*.xlsx'))
                assert len(pd.read_excel(book, sheet_name='RV_ReadOnly')) == self.completed_reads
            if self.init_count == self.interrupt_at:
                raise KeyboardInterrupt()
            self.measuring = False
        if cmd.startswith(':PMU:SARB:SEQ:MEAS:TYPE'):
            parts = cmd.split(' ', 1)[1].split(',')
            assert int(parts[1]) == 1
            self.measuring = any(int(p) for p in parts[2:])
        if cmd == ':PMU:EXECUTE':
            self.executions += 1
            self.running = True
            self.polls = 0
        elif cmd == ':PMU:TEST:STATUS?':
            if self.running:
                self.polls += 1
                if self.polls == 1:
                    return '1'
                self.running = False
            return '0'
        elif self.running:
            raise AssertionError('Command during execution: ' + cmd)
        if cmd == ':ERROR:LAST:GET':
            return 'No error (0)'
        if cmd.startswith(':PMU:DATA:COUNT?'):
            return '1' if self.measuring and not self.empty_read else '0'
        if cmd.startswith(':PMU:DATA:GET'):
            ch = int(cmd.split(' ', 1)[1].split(',')[0])
            if ch == 4:
                self.completed_reads += 1
                return '0,-1e-8,3e-5,0;'
            return '0.2,1e-8,3e-5,0;'
        if self.shutdown_failure and self.completed_reads and cmd == ':PMU:OUTPUT:STATE 3, 0':
            if self.directory:
                book = next(Path(self.directory).glob('*.xlsx'))
                assert len(pd.read_excel(book, sheet_name='RV_ReadOnly')) == self.completed_reads
            raise RuntimeError('simulated shutdown failure')
        return 'ACK'


class RV3Tests(TestCase):
    # Preset enabled explicitly: executions = 1 preset + one write/read pair per level, independent of script defaults.
    small = dict(vp=1, write_level_step=1, read_v=.2, scan_cycles=1, enable_prepost=True,
                 wait_after_prepost_s=0, wait_after_write_s=0, wait_after_read_s=0)

    def run_fake(self, fake, directory, **kwargs):
        with mock.patch.object(m, 'PMUSession') as session, mock.patch.object(m.time, 'sleep'):
            session.return_value.__enter__.return_value = SimpleNamespace(query=fake.query)
            return m.run_test(self.small, channels=(3, 4), save_dir=directory, preview_only=False, **kwargs)

    def test_path_and_single_pulse_configs_match_rv_from_peak(self):
        for vp in (2, -2):
            p = dict(m.params, vp=vp, offset_v=.3, scan_cycles=2, write_level_step=1, read_v=.2,
                     enable_prepost=True)
            w = m.build_waveform(parameters=p, channels=(3, 4))
            expected = rv_scan_levels(vp, 1, path="from_peak", cycles=2)
            self.assertEqual(w['scan_levels'], expected)
            self.assertEqual(len(w['test_plan']), 1+2*len(expected))
            self.assertEqual(w['test_plan'][0]['AppliedVoltage_V'], .3-vp)
            for i, level in enumerate(expected, 1):
                write, read = w['test_plan'][2*i-1:2*i+1]
                self.assertEqual((write['name'], read['name']), ('write', 'read'))
                self.assertAlmostEqual(write['AppliedVoltage_V'], .3+level)
                self.assertEqual(read['AppliedVoltage_V'], .2)
                for entry in (write, read):
                    for configs in entry['seq_configs'].values():
                        self.assertEqual(len(configs), 1)
                        self.assertEqual((configs[0][0], len(configs[0][3])), (1, 4))

    def test_success_reads_before_next_init_and_saves_plots(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakePMU(directory)
            result = self.run_fake(fake, directory)
            self.assertEqual(fake.executions, 11)  # preset + 5 write/read pairs
            self.assertEqual(result['rv_df'].PulseNumber.tolist(), [1, 2, 3, 4, 5])
            self.assertEqual(result['rv_df'].CommandedWriteVoltage.tolist(), [1, 0, -1, 0, 1])
            self.assertEqual(len(pd.read_excel(result['output_path'], sheet_name='RawCombined')), 5)
            self.assertTrue(all(path.is_file() for path in result['plot_paths'].values()))

    def test_empty_read_stops_before_next_write(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakePMU(directory, empty_read=True)
            with self.assertRaisesRegex(RuntimeError, 'expected one point'):
                self.run_fake(fake, directory)
            self.assertEqual(fake.executions, 3)
            table = pd.read_excel(next(Path(directory).glob('*.xlsx')), sheet_name='Summary')
            self.assertEqual(table.status.tolist(), ['ok', 'ok', 'failed'])

    def test_interruption_preserves_previous_read(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakePMU(directory, interrupt_at=4)
            with self.assertRaises(KeyboardInterrupt):
                self.run_fake(fake, directory)
            path = next(Path(directory).glob('*.xlsx'))
            self.assertEqual(len(pd.read_excel(path, sheet_name='RV_ReadOnly')), 1)
            self.assertEqual(pd.read_excel(path, sheet_name='Summary').iloc[-1].status, 'interrupted')

    def test_shutdown_failure_keeps_current_read(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = FakePMU(directory, shutdown_failure=True)
            with self.assertRaisesRegex(RuntimeError, 'shutdown failure'):
                self.run_fake(fake, directory)
            path = next(Path(directory).glob('*.xlsx'))
            self.assertEqual(len(pd.read_excel(path, sheet_name='RV_ReadOnly')), 1)

    def test_no_save_and_preview(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.run_fake(FakePMU(), directory, save_results=False)
            self.assertIsNone(result['output_path'])
            self.assertEqual(list(Path(directory).iterdir()), [])
        with mock.patch.object(m, 'PMUSession') as session, mock.patch.object(m, 'preview_waveform'):
            m.run_test(self.small, preview_only=True)
            session.assert_not_called()

    def test_invalid_settings_stop_before_session(self):
        for overrides in ({'write_level_step': 0}, {'scan_cycles': 1.5}, {'wait_after_write_s': -1}, {'read_dwell': 0}):
            with self.subTest(overrides=overrides), mock.patch.object(m, 'PMUSession') as session:
                with self.assertRaises(ValueError):
                    m.run_test(overrides, preview_only=False)
                session.assert_not_called()
