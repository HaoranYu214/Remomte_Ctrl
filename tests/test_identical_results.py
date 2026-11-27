"""Hardware-free regression tests for pulse alignment and shutdown durability."""
from pathlib import Path
from types import SimpleNamespace
import tempfile
from unittest import TestCase, mock

import pandas as pd
from measurements.pmu.ftj import ftj_Identical_V1 as v1, ftj_Identical_V2 as v2
from keithley4200.pmu.identical_results import pulse_results, split_pulse_results


class IdenticalResultsTests(TestCase):
    def test_v1_plot_and_workbook_match_repeated_pulse_plan(self):
        frames = (pd.DataFrame({'Current 1': [1e-8]*4}),
                  pd.DataFrame({'Current 2': [-1e-8, -2e-8, -3e-8, -4e-8]}))
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(v1, 'PMUSession') as session, \
                mock.patch.object(v1, 'execute_segARB_test'), \
                mock.patch.object(v1, 'power_off_outputs'), \
                mock.patch.object(v1, 'read_both_channels', return_value=frames):
            session.return_value.__enter__.return_value = SimpleNamespace(query=mock.Mock())
            result = v1.run_test(dict(positive_repeat_count=1, negative_repeat_count=1,
                                      sequence_cycle_count=2, write_positive_v=4, write_negative_v=-8), save_dir=tmp, preview_only=False)
            self.assertTrue(result['plot_path'].is_file())
            table = pd.read_excel(result['output_path'], sheet_name='PulseResults')
            self.assertEqual(table.PulseNumber.tolist(), [1, 2, 3, 4])
            self.assertEqual(table.WriteVoltage_V.tolist(), [4, -8, 4, -8])
            self.assertLess(table['Current 2'].max(), 0)

    def test_mismatched_count_is_not_silently_aligned(self):
        with self.assertRaisesRegex(ValueError, 'expected'):
            pulse_results(v1.params, (None, None), (1, 2))

    def test_v2_indices_preserve_missing_reads(self):
        raw = pd.DataFrame({'test_name': ['read', 'read'], 'test_index': [2, 6],
                            'Current 4': [-1e-8, -3e-8]})
        table = split_pulse_results(v2.params, raw, (3, 4))
        self.assertEqual(table.PulseNumber.tolist(), [1, 3])

    def test_checkpoint_survives_shutdown_failure_after_fetch(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(v2, 'PMUSession') as session, \
                mock.patch.object(v2, 'execute_segARB_test'), \
                mock.patch.object(v2.time, 'sleep'):
            query = mock.Mock(return_value='No error (0)')
            session.return_value.__enter__.return_value = SimpleNamespace(query=query)
            frames = (pd.DataFrame({'Current 1': [1e-8]}), pd.DataFrame({'Current 2': [-1e-8]}))
            calls = 0
            def shutdown(*args):
                nonlocal calls
                calls += 1
                if calls == 2:
                    book = next(Path(tmp).glob('*.xlsx'))
                    self.assertEqual(len(pd.read_excel(book, sheet_name='RawCombined')), 1)
                    raise RuntimeError('shutdown failed')
            with mock.patch.object(v2, 'read_both_channels', side_effect=[(None, None), frames]), \
                    mock.patch.object(v2, 'power_off_outputs', side_effect=shutdown):
                with self.assertRaisesRegex(RuntimeError, 'shutdown failed'):
                    v2.run_test(dict(read_mode='spot', positive_repeat_count=1, negative_repeat_count=0,
                                     plan_repeat_count=1), save_dir=tmp, preview_only=False)
            book = next(Path(tmp).glob('*.xlsx'))
            self.assertEqual(pd.read_excel(book, sheet_name='Summary').iloc[-1]['status'], 'failed')
            self.assertEqual(len(pd.read_excel(book, sheet_name='RawCombined')), 1)

    def test_v2_success_saves_all_reads_and_plot(self):
        frames = (pd.DataFrame({'Current 3': [1e-8]}), pd.DataFrame({'Current 4': [-1e-8]}))
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(v2, 'PMUSession') as session, \
                mock.patch.object(v2.time, 'sleep'), \
                mock.patch.object(v2, 'run_single_test', side_effect=[(None, None), frames]*2):
            session.return_value.__enter__.return_value = SimpleNamespace(query=mock.Mock())
            result = v2.run_test(dict(read_mode='spot', positive_repeat_count=1, negative_repeat_count=1,
                                     plan_repeat_count=1), channels=(3, 4), save_dir=tmp, preview_only=False)
            self.assertTrue(result['plot_path'].is_file())
            table = pd.read_excel(result['output_path'], sheet_name='PulseResults')
            self.assertEqual(table.PulseNumber.tolist(), [1, 2])
            self.assertIn('Current 4', table)
