# Copyright (c) 2026 ssme / Haoran Yu.
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np
import pandas as pd


REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
for path in (SRC_ROOT, REPO_ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from measurements.pmu.programmed import FORC as forc
from measurements.pmu.programmed import FORC_data as processing


def idle_pmu(command):
    """Fake instrument: answers '0' to every query. A real idle PMU returns 0 for :PMU:TEST:STATUS?, which the shutdown check needs."""
    return '0'


class ForcSequenceTests(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.dict(forc.PARAMS, Vbase=5.0)
        patch.start()
        self.addCleanup(patch.stop)

    def test_each_reversal_curve_has_two_equal_measured_ramps(self):
        reversal_voltages = (4.0, 0.0, -5.0)
        configs = forc.make_forc_seq_configs(
            reversal_voltages=reversal_voltages,
        )

        self.assertEqual(set(configs), {forc.CH1, forc.CH2})
        self.assertEqual(len(configs[forc.CH1]), len(reversal_voltages))
        for curve_index, reversal_voltage in enumerate(reversal_voltages):
            ch1_config = configs[forc.CH1][curve_index]
            ch2_config = configs[forc.CH2][curve_index]
            self.assertEqual(ch1_config[0], curve_index + 1)
            self.assertEqual(ch1_config[4], [0, 0, 2, 2, 0])
            self.assertAlmostEqual(ch1_config[3][2], ch1_config[3][3])
            self.assertAlmostEqual(
                ch1_config[3][2],
                forc._branch_time(forc.PARAMS, reversal_voltage),
            )
            constant_segments = [
                index
                for index, (start, stop) in enumerate(
                    zip(ch1_config[1], ch1_config[2])
                )
                if start == stop
            ]
            self.assertEqual(constant_segments, [1])
            self.assertEqual(ch1_config[3], ch2_config[3])
            self.assertTrue(all(value == 0.0 for value in ch2_config[1]))
            self.assertTrue(all(value == 0.0 for value in ch2_config[2]))

    def test_asymmetric_excursions_preserve_signed_sweep_rate(self):
        from measurements.pmu.programmed import FORC_1excute as combined
        for direction in (1, -1):
            params = dict(forc.PARAMS, Vbase=direction*4., offset=0., full_sweep_time=5e-4)
            reversals = direction*np.array([3.8, 0., -7.])
            configs = forc.make_forc_seq_configs(params=params, reversal_voltages=reversals)
            last = configs[1][-1]
            self.assertAlmostEqual(last[3][2], 687.5e-6)
            self.assertEqual(last[2][2], direction*-7.)
            self.assertEqual(last[2][3], direction*4.)
            for config in configs[1]:
                duration = config[3][3]
                slope = (config[2][3]-config[1][3])/duration
                self.assertAlmostEqual(slope, direction*16000.)
            layout = combined.build_combined_forc_layout(params=params, reversal_voltages=reversals)
            self.assertAlmostEqual(layout['measured_segments'][-1]['duration'], 687.5e-6)
            for invalid in (direction*4., direction*4.1, float('nan')):
                with self.assertRaises(ValueError):
                    forc.make_forc_seq_configs(params=params, reversal_voltages=[invalid])

    def test_output_name_uses_base_and_farthest_reversal(self):
        self.assertEqual(forc.forc_output_name("FORC", {"Vbase": 4.}, (-7., 3.8, 0.)),
                         "FORC_04.00V_to_-07.00V")
        self.assertEqual(forc.forc_output_name("FORCsingle", {"Vbase": -4.}, (-3.8, 7., 0.)),
                         "FORCsingle_-04.00V_to_07.00V")

    def test_legacy_vmax_reproduces_new_vbase_waveform(self):
        from measurements.pmu.programmed import FORC_1excute as combined
        new = dict(forc.PARAMS, Vbase=4.)
        old = dict(new)
        old["Vmax"] = old.pop("Vbase")
        for module in (forc, combined):
            self.assertEqual(module.make_forc_seq_configs(params=new, reversal_voltages=(3.8, -7.)),
                             module.make_forc_seq_configs(params=old, reversal_voltages=(3.8, -7.)))
        with self.assertRaisesRegex(ValueError, "Conflicting"):
            forc.make_forc_seq_configs(params=dict(new, Vmax=6.), reversal_voltages=(0.,))

    def test_invalid_reversal_levels_are_rejected_before_hardware(self):
        with self.assertRaisesRegex(ValueError, "Vr < Vbase"):
            forc.make_forc_seq_configs(reversal_voltages=(forc.PARAMS["Vbase"],))
        with self.assertRaisesRegex(ValueError, "duplicates"):
            forc.make_forc_seq_configs(reversal_voltages=(0.0, 0.0))

    def test_preview_saves_without_opening_a_pmu_session(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            output = Path(temp_dir) / "forc_preview.png"
            forc.preview_forc_waveforms(
                output,
                reversal_voltages=(4.0, 0.0, -5.0),
            )
            self.assertTrue(output.exists())
            self.assertGreater(output.stat().st_size, 0)


class ForcAnalysisTests(unittest.TestCase):
    def synthetic_family(self):
        params = dict(forc.PARAMS, Vbase=5., full_sweep_time=5e-4, saturation_hold=5e-4)
        reversals = (4., 0., -4.)
        configs = forc.make_forc_seq_configs(params=params, reversal_voltages=reversals)
        pairs = []
        for index, reversal in enumerate(reversals):
            times, voltages = [], []
            metadata = forc.measured_curve_segments(configs[1][index], index, reversal)
            # Unequal branch counts and different per-curve sample intervals.
            for branch, count in zip(metadata, (5 + index, 7 + 2*index)):
                duration = branch['duration']
                times.extend(branch['start_time_s'] + np.arange(count)*duration/count)
                ends = (5., reversal) if branch['branch'] == 'Descending' else (reversal, 5.)
                voltages.extend(np.linspace(*ends, count))
            pairs.append((pd.DataFrame({'Voltage 1': voltages, 'Current 1': 1e-6, 'Timestamp 1': times}),
                          pd.DataFrame({'Voltage 2': np.zeros(len(times)), 'Current 2': -2e-6, 'Timestamp 2': times})))
        return params, reversals, pairs

    def test_raw_acquisition_and_offline_processing_preserve_actual_timing(self):
        params, reversals, pairs = self.synthetic_family()
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(forc, 'execute_segARB_test') as execute, \
                mock.patch.object(forc, 'read_both_channels', side_effect=pairs), \
                mock.patch.object(processing, 'process_saved_forc', wraps=processing.process_saved_forc) as process:
            acquired = forc.run_forc_test(idle_pmu, params=params, reversal_voltages=reversals, save_dir=tmp)
            process.assert_not_called()
            self.assertEqual(execute.call_count, 3)
            raw = acquired['raw_workbook_path']
            original = raw.read_bytes()
            with pd.ExcelFile(raw) as book:
                self.assertNotIn('FORC_Data', book.sheet_names)
                self.assertEqual(len(pd.read_excel(book, 'MeasuredSegments')), 6)
            with mock.patch.object(forc, 'PMUSession', side_effect=AssertionError('offline')):
                result = processing.process_saved_forc(raw)
            self.assertEqual(original, raw.read_bytes())
            self.assertEqual(result['completed_curves'], 3)
            for index, pair in enumerate(pairs):
                curve = result['data'].query('CurveIndex == @index')
                self.assertEqual((curve.Branch == 'Descending').sum(), 5 + index)
                self.assertEqual((curve.Branch == 'Return').sum(), 7 + 2*index)
                measured = pair[0]['Timestamp 1'].to_numpy()
                np.testing.assert_allclose(curve.LocalTime, measured - measured[0], atol=1e-15)
                np.testing.assert_allclose(curve.ChargeI2, (measured-measured[0])*2e-6, atol=1e-20)

    def test_later_acquisition_failure_keeps_previous_raw_curve(self):
        params, reversals, pairs = self.synthetic_family()
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(forc, 'execute_segARB_test', side_effect=[None, RuntimeError('instrument')]), \
                mock.patch.object(forc, 'read_both_channels', return_value=pairs[0]):
            with self.assertRaisesRegex(RuntimeError, 'instrument'):
                forc.run_forc_test(idle_pmu, params=params, reversal_voltages=reversals, save_dir=tmp)
            files = list(Path(tmp).glob('*.xlsx'))
            self.assertEqual(len(files), 1)
            raw = pd.read_excel(files[0], sheet_name='Raw_CH1')
            self.assertEqual(len(raw), len(pairs[0][0]))
            self.assertEqual(raw.CurveIndex.unique().tolist(), [0])

    def test_bad_curve_is_reported_without_discarding_other_raw_data(self):
        params, reversals, pairs = self.synthetic_family()
        pairs[1][1].loc[0, 'Timestamp 2'] += 1e-6
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(forc, 'execute_segARB_test'), \
                mock.patch.object(forc, 'read_both_channels', side_effect=pairs):
            acquired = forc.run_forc_test(idle_pmu, params=params, reversal_voltages=reversals, save_dir=tmp)
            result = processing.process_saved_forc(acquired['raw_workbook_path'])
            self.assertEqual(result['completed_curves'], 2)
            self.assertEqual(result['skipped_curves'], 1)
            self.assertEqual(result['processing_summary'].iloc[1].Status, 'invalid_data')
            raw = pd.read_excel(result['workbook_path'], sheet_name='Raw_CH1')
            self.assertEqual(len(raw), sum(len(pair[0]) for pair in pairs))


if __name__ == '__main__':
    unittest.main()
