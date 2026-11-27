# Copyright (c) 2026 ssme / Haoran Yu.
"""Offline waveform/extraction and buffer-lifetime integration tests."""
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, mock
import tempfile

import numpy as np
import pandas as pd

from measurements.pmu.ftj import ftj_Identical_V2 as identical, ftj_RV_stepwise as rv
from keithley4200.pmu import ftj_readout as readout, ftj_split_read as split
from keithley4200.tools.dry_run import DryRunState


def parameters(**updates):
    return dict(identical.params, **dict(dict(read_mode='bipolar_waveform', read_v=1.,
                                             read_window_v=.08, area_cm2=2e-6), **updates))


def frames(voltage=None):
    voltage = np.array([-1., -.85, -.78, -.7, 0., .72, .79, .84, 1.] if voltage is None else voltage)
    current = voltage ** 3 * 1e-6
    timestamps = np.arange(len(voltage)) * 1e-6
    # Nonzero ground-channel voltage exercises actual DUT voltage subtraction.
    return (pd.DataFrame({'Voltage 3': voltage + .1, 'Current 3': current,
                          'Timestamp 3': timestamps, 'Status 3': ['0'] * len(voltage)}),
            pd.DataFrame({'Voltage 4': np.full(len(voltage), .1), 'Current 4': -current,
                          'Timestamp 4': timestamps, 'Status 4': ['0'] * len(voltage)}))


class WaveformAndExtractionTests(TestCase):
    def test_signed_three_segments_and_independent_times_on_both_entries(self):
        for module in (identical, rv):
            for voltage in (2., -2.):
                with self.subTest(module=module.__name__, voltage=voltage):
                    p = dict(module.params, read_mode='bipolar_waveform', read_v=voltage,
                             read_ramp_in_s=2e-5, read_sweep_s=.002, read_ramp_out_s=3e-5)
                    w = module.build_waveform(parameters=p, channels=(3, 4))
                    step = next(s for s in w['test_plan'] if s['name'] == 'read')
                    a, b = step['seq_configs'][3][0], step['seq_configs'][4][0]
                    self.assertEqual(a[1:3], ([0, -voltage, voltage], [-voltage, voltage, 0]))
                    self.assertEqual(a[3:], ([2e-5, .002, 3e-5], [0, 2, 0], [0, 0, 0], [0, .002, 0]))
                    self.assertEqual(b[1:3], ([0, 0, 0], [0, 0, 0]))
                    self.assertEqual(b[3:], a[3:])


    def test_long_ramp_allows_kxci_to_reduce_default_or_requested_rate(self):
        for module in (identical, rv):
            for rate in (None, 200_000_000):
                p = dict(module.params, read_mode='bipolar_waveform', read_sweep_s=.1, read_sample_rate=rate)
                waveform = module.build_waveform(parameters=p)
                read = next(step for step in waveform['test_plan'] if step['name'] == 'read')
                self.assertEqual(read['seq_configs'][1][0][3][1], .1)

    def test_default_spot_still_four_segments(self):
        for module in (identical, rv):
            w = module.build_waveform(parameters={**module.params, 'read_mode': 'spot'})
            s = next(s for s in w['test_plan'] if s['name'] == 'read')['seq_configs'][1][0]
            self.assertEqual((len(s[3]), s[4]), (4, [0, 1, 0, 0]))

    def test_targets_follow_fraction_and_physical_polarity(self):
        for voltage in (2., -2.):
            self.assertEqual(readout.read_targets(parameters(read_v=voltage)), {'positive': 1.6, 'negative': -1.6})

    def test_mean_uses_measured_voltage_window_and_preserves_signed_density(self):
        p = parameters(read_window_v=.06)
        merged = readout.merge_read_frames(*frames(), p)
        pair = readout.extract_read_pair(merged, p, (3, 4))
        positive, negative = pair['positive'], pair['negative']
        self.assertEqual(positive['SampleCount'], 2)
        self.assertAlmostEqual(positive['EffectiveVoltage_V'], (.79 + .84) / 2)
        self.assertAlmostEqual(positive['Current 3'], (.79**3 + .84**3) / 2 * 1e-6)
        self.assertAlmostEqual(positive['CurrentDensity 4 (A/cm^2)'], -positive['Current 3'] / 2e-6)
        self.assertAlmostEqual(negative['Current 3'], (-.85**3 - .78**3) / 2 * 1e-6)
        self.assertTrue(positive['valid'])

    def test_interpolation_uses_adjacent_bracket_in_either_direction(self):
        p = parameters(read_extract_method='interpolate')
        for voltage in ([-1, -.9, -.7, 0, .7, .79, .84, 1], [1, .84, .79, .7, 0, -.7, -.9, -1]):
            result = readout.extract_read_point(readout.merge_read_frames(*frames(voltage), p), p, (3, 4), .8)
            self.assertEqual(result['SampleCount'], 2)
            self.assertAlmostEqual(result['EffectiveVoltage_V'], .8)
            self.assertAlmostEqual(result['Current 3'], (.79**3*.8 + .84**3*.2)*1e-6)

    def test_nearest_uses_one_point(self):
        p = parameters(read_extract_method='nearest')
        result = readout.extract_read_point(readout.merge_read_frames(*frames(), p), p, (3, 4), .8)
        self.assertEqual(result['SampleCount'], 1)
        self.assertAlmostEqual(result['Current 3'], .79**3*1e-6)

    def test_missing_target_is_flagged_without_extrapolation_or_silent_fallback(self):
        for method in ('mean', 'interpolate', 'nearest'):
            p = parameters(read_extract_method=method, read_window_v=.001)
            result = readout.extract_read_pair(readout.merge_read_frames(*frames(), p), p, (3, 4))
            self.assertFalse(result['positive']['valid'])
            self.assertNotIn('Current 3', result['positive'])
        p = parameters()
        result = readout.extract_read_pair(readout.merge_read_frames(*frames([-.5, 0, .5]), p), p, (3, 4))
        self.assertIn('outside', result['positive']['error'])

    def test_corrupt_or_misaligned_channels_are_rejected(self):
        for kind in ('missing', 'nonfinite', 'timestamp', 'status'):
            with self.subTest(kind=kind):
                a, b = frames()
                if kind == 'missing':
                    b = b.iloc[:-1]
                elif kind == 'nonfinite':
                    a.loc[3, 'Current 3'] = np.nan
                elif kind == 'timestamp':
                    b['Timestamp 4'] += 1e-6
                else:
                    b = b.drop(columns='Status 4')
                with self.assertRaises(ValueError):
                    readout.extract_read_pair(readout.merge_read_frames(a, b, parameters()), parameters(), (3, 4))

    def test_nonzero_status_codes_are_preserved_not_treated_as_boolean(self):
        a, b = frames()
        a['Status 3'] = '123'
        p = parameters()
        result = readout.extract_read_pair(readout.merge_read_frames(a, b, p), p, (3, 4))
        self.assertEqual(result['positive']['StatusCodes 3'], '123')

    def test_invalid_configuration_rejected_before_session(self):
        cases = [dict(read_mode='typo'), dict(read_target_fraction=1), dict(read_v=0),
                 dict(read_window_v=0), dict(read_extract_method='difference'), dict(read_sample_rate=100),
                 dict(read_sample_rate=1e6+.5), dict(read_sample_rate=float('nan')), dict(read_ramp_in_s=1e-9),
                 dict(read_sweep_s=.001000001), dict(read_ramp_out_s=float('nan'))]
        for module in (identical, rv):
            for case in cases:
                with self.subTest(module=module.__name__, case=case), mock.patch.object(module, 'PMUSession') as session:
                    with self.assertRaises(ValueError):
                        module.run_test(dict(dict(read_mode='bipolar_waveform'), **case), save_results=False, preview_only=False)
                    session.assert_not_called()


class BufferPMU:
    def __init__(self, directory=None, *, samples=32, skip_block=False, fail_shutdown=False, interrupt=False):
        self.state = DryRunState()
        self.state.SAMPLES_PER_SEGMENT = samples
        self.commands = []
        self.directory = Path(directory) if directory else None
        self.skip_block = skip_block
        self.fail_shutdown = fail_shutdown
        self.interrupt = interrupt
        self.running = False
        self.polls = self.executions = self.reads = 0
        self.checked_checkpoint = False

    def query(self, command):
        self.commands.append(command)
        if self.running and command != ':PMU:TEST:STATUS?':
            raise AssertionError('Unexpected command while running: ' + command)
        if command == ':PMU:TEST:STATUS?':
            self.polls += 1
            if self.running and self.polls == 1:
                return '1'
            self.running = False
            return '0'
        if command == ':PMU:INIT 1' and self.reads:
            if self.directory:
                with pd.ExcelFile(next(self.directory.glob('*.xlsx'))) as book:
                    summary = pd.read_excel(book, 'Summary').dropna(subset=['csv_path'])
                    path = self.directory / summary.iloc[-1].csv_path
                    assert path.is_file()
                    assert len(readout.read_saved_csv(path)) == self.state.SAMPLES_PER_SEGMENT
                    assert len(pd.read_excel(book, 'ReadPositive')) == self.reads
                    assert 'RawCombined' not in book.sheet_names
                    self.checked_checkpoint = True
            if self.interrupt:
                raise KeyboardInterrupt()
        if self.fail_shutdown and self.reads and command == ':PMU:OUTPUT:STATE 3, 0':
            raise RuntimeError('simulated shutdown failure')
        if self.skip_block and command.startswith(':PMU:DATA:GET') and ', 2048,' in command:
            return ''
        response = self.state.query_response(command)
        if command == ':PMU:EXECUTE':
            self.executions += 1
            if any(self.state.records.values()):
                self.reads += 1
            self.running, self.polls = True, 0
        return response


class WaveformIntegrationTests(TestCase):
    def run_fake(self, module, fake, directory, **overrides):
        p = dict(read_mode='bipolar_waveform', read_v=-1., read_window_v=.08,
                 wait_after_read_s=0)
        if module is identical:
            p.update(positive_repeat_count=1, negative_repeat_count=1, plan_repeat_count=1,
                     wait_after_positive_write_s=0, wait_after_negative_write_s=0)
        else:
            p.update(vp=1, write_level_step=1, scan_cycles=1, enable_prepost=False,
                     wait_after_write_s=0, wait_after_prepost_s=0)
        p.update(overrides.pop('params', {}))
        with mock.patch.object(module, 'PMUSession') as session, mock.patch.object(split.time, 'sleep'):
            session.return_value.__enter__.return_value = SimpleNamespace(query=fake.query)
            return module.run_test(p, channels=(3, 4), save_dir=directory, preview_only=False, **overrides)

    def test_both_entries_save_each_read_before_next_init_and_plot_both_polarities(self):
        for module, count in ((identical, 2), (rv, 5)):
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as directory:
                fake = BufferPMU(directory)
                result = self.run_fake(module, fake, directory)
                self.assertTrue(fake.checked_checkpoint)
                self.assertEqual(len(list(result['csv_dir'].glob('*.csv'))), count)
                for key, target in (('positive_df', .8), ('negative_df', -.8)):
                    self.assertEqual(result[key].PulseNumber.tolist(), list(range(1, count+1)))
                    self.assertEqual(result[key].TargetVoltage_V.tolist(), [target]*count)
                    self.assertTrue(result[key].valid.all())
                self.assertEqual(len(result['plot_paths']), 2)
                self.assertTrue(all(p.is_file() for p in result['plot_paths'].values()))
                csv = next(result['csv_dir'].glob('*.csv'))
                self.assertTrue(csv.read_bytes().startswith(b'\xef\xbb\xbf'))
                self.assertIn(';', csv.read_text(encoding='utf-8-sig').splitlines()[0])
                self.assertIn(',', csv.read_text(encoding='utf-8-sig').splitlines()[1])
                read = readout.read_saved_csv(next(result['csv_dir'].glob('*.csv')))
                self.assertEqual(len(read), 32)
                self.assertIn('CurrentDensity 4 (A/cm^2)', read)
                self.assertTrue((np.diff(read['Voltage 3']) < 0).all())
                self.assertFalse(any(c.startswith(':PMU:SAMPLE:RATE') for c in fake.commands))
                self.assertIn(':PMU:SARB:SEQ:MEAS:TYPE 3, 1, 0, 2, 0', fake.commands)
                self.assertIn(':PMU:SARB:SEQ:MEAS:STOP 3, 1, 0, 0.001, 0', fake.commands)


    def test_manual_read_rate_and_global_override_remain_available(self):
        for module in (identical, rv):
            for override in ({'params': {'read_sample_rate': 2_000_000}},
                             {'segarb_options': {'SAMPLE_RATE': 3_000_000}}):
                with self.subTest(module=module.__name__, override=override), tempfile.TemporaryDirectory() as directory:
                    fake = BufferPMU()
                    self.run_fake(module, fake, directory, save_results=False, **override)
                    rate = 2_000_000 if 'params' in override else 3_000_000
                    self.assertIn(f':PMU:SAMPLE:RATE {rate}', fake.commands)

    def test_large_reads_use_existing_2048_point_blocks(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = BufferPMU(directory, samples=5000)
            result = self.run_fake(identical, fake, directory, params={'negative_repeat_count': 0})
            self.assertEqual(len(readout.read_saved_csv(next(result['csv_dir'].glob('*.csv')))), 5000)
            for ch in (3, 4):
                for start in (0, 2048, 4096):
                    self.assertIn(f':PMU:DATA:GET {ch}, {start}, 2048', fake.commands)

    def test_partial_blocks_are_saved_then_stop_before_next_write(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = BufferPMU(directory, samples=5000, skip_block=True)
            with self.assertRaisesRegex(ValueError, 'incomplete buffer'):
                self.run_fake(identical, fake, directory)
            self.assertEqual(fake.executions, 2)
            self.assertEqual(len(readout.read_saved_csv(next(Path(directory).glob('*_reads/*.csv')))), 2952)
            summary = pd.read_excel(next(Path(directory).glob('*.xlsx')), 'Summary')
            self.assertEqual(summary.iloc[-1].status, 'failed')
            self.assertEqual(summary.iloc[-1].expected_points_ch3, 5000)

    def test_shutdown_failure_preserves_csv_and_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = BufferPMU(directory, fail_shutdown=True)
            with self.assertRaisesRegex(RuntimeError, 'shutdown failure'):
                self.run_fake(identical, fake, directory)
            book = next(Path(directory).glob('*.xlsx'))
            self.assertEqual(len(pd.read_excel(book, 'ReadPositive')), 1)
            self.assertEqual(pd.read_excel(book, 'Summary').iloc[-1].status, 'failed')
            self.assertEqual(len(list(Path(directory).glob('*_reads/*.csv'))), 1)

    def test_interrupt_keeps_completed_read(self):
        with tempfile.TemporaryDirectory() as directory:
            fake = BufferPMU(directory, interrupt=True)
            with self.assertRaises(KeyboardInterrupt):
                self.run_fake(identical, fake, directory)
            book = next(Path(directory).glob('*.xlsx'))
            self.assertEqual(len(pd.read_excel(book, 'ReadNegative')), 1)
            self.assertEqual(pd.read_excel(book, 'Summary').iloc[-1].status, 'interrupted')

    def test_csv_failure_stops_before_next_write(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(split, 'save_read_csv', side_effect=OSError('disk full')):
            fake = BufferPMU(directory)
            with self.assertRaisesRegex(OSError, 'disk full'):
                self.run_fake(identical, fake, directory)
            self.assertEqual(fake.executions, 2)
            self.assertEqual(pd.read_excel(next(Path(directory).glob('*.xlsx')), 'Summary').iloc[-1].status, 'failed')

    def test_excel_failure_leaves_completed_csv(self):
        with tempfile.TemporaryDirectory() as directory:
            original = split.save_atomic_workbook
            def save(sheets, path):
                if len(sheets['ReadPositive']):
                    raise OSError('workbook locked')
                return original(sheets, path)
            fake = BufferPMU(directory)
            with mock.patch.object(split, 'save_atomic_workbook', side_effect=save):
                with self.assertRaisesRegex(OSError, 'workbook locked'):
                    self.run_fake(identical, fake, directory)
            self.assertEqual(fake.executions, 2)
            self.assertEqual(len(readout.read_saved_csv(next(Path(directory).glob('*_reads/*.csv')))), 32)

    def test_missing_target_is_explicit_and_raw_data_is_kept(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.run_fake(identical, BufferPMU(directory), directory, params={'read_window_v': .00001})
            self.assertFalse(result['positive_df'].valid.any())
            self.assertEqual(len(list(result['csv_dir'].glob('*.csv'))), 2)

    def test_offline_reprocessing_creates_new_workbook_without_changing_original(self):
        with tempfile.TemporaryDirectory() as directory:
            result = self.run_fake(identical, BufferPMU(directory), directory)
            before = result['output_path'].read_bytes()
            newer = split.reprocess_waveform_run(result['output_path'], target_fraction=.5, window_v=.09, method='interpolate')
            self.assertEqual(result['output_path'].read_bytes(), before)
            self.assertNotEqual(newer['output_path'], result['output_path'])
            self.assertTrue(newer['positive_df'].valid.all())
            self.assertEqual(newer['positive_df'].TargetVoltage_V.tolist(), [.5, .5])
            self.assertEqual(len(list(result['csv_dir'].glob('*.csv'))), 2)

    def test_dutch_and_legacy_csv_reprocessing_match_for_both_entries(self):
        for module in (identical, rv):
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as directory:
                result = self.run_fake(module, BufferPMU(directory), directory)
                original = result['output_path'].read_bytes()
                paths = sorted(result['csv_dir'].glob('*.csv'))
                saved = {path: path.read_bytes() for path in paths}
                dutch = split.reprocess_waveform_run(result['output_path'])
                self.assertEqual(saved, {path: path.read_bytes() for path in paths})
                # Model a historical run with comma-separated, decimal-dot files.
                for path in paths:
                    frame = readout.read_saved_csv(path, dtype={'Status 3': str, 'Status 4': str})
                    readout.save_read_csv(frame, path)
                legacy = split.reprocess_waveform_run(result['output_path'])
                for key in ('positive_df', 'negative_df'):
                    pd.testing.assert_frame_equal(dutch[key], legacy[key], check_exact=True)
                self.assertEqual(result['output_path'].read_bytes(), original)

    def test_no_save_and_preview_do_not_write_or_connect(self):
        for module in (identical, rv):
            with tempfile.TemporaryDirectory() as directory:
                result = self.run_fake(module, BufferPMU(), directory, save_results=False)
                self.assertIsNone(result['output_path'])
                self.assertEqual(list(Path(directory).iterdir()), [])
            with mock.patch.object(module, 'PMUSession') as session, mock.patch.object(module, 'preview_waveform'):
                module.run_test({'read_mode': 'bipolar_waveform'}, preview_only=True)
                session.assert_not_called()

    def test_atomic_csv_replace_failure_keeps_old_file_and_removes_temporary(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'read.csv'
            path.write_text('old content')
            with mock.patch.object(readout.os, 'replace', side_effect=OSError('locked')):
                with self.assertRaisesRegex(OSError, 'locked'):
                    readout.save_read_csv(pd.DataFrame({'a': [1.234567890123456]}), path)
            self.assertEqual(path.read_text(), 'old content')
            self.assertEqual(list(Path(directory).iterdir()), [path])
