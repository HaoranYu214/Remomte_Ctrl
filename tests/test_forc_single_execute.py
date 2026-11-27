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

from measurements.pmu.programmed import FORC_1excute as forc_single
from measurements.pmu.programmed import FORC_1excute_data as forc_data


def idle_pmu(command):
    """Fake instrument: answers '0' to every query. A real idle PMU returns 0 for :PMU:TEST:STATUS?, which the shutdown check needs."""
    return '0'


def synthetic_combined_data(reversal_voltages, sample_rate=1e6):
    layout = forc_single.build_combined_forc_layout(
        reversal_voltages=reversal_voltages,
    )
    voltages = []
    timestamp = []
    elapsed = 0.0
    for item in layout["measured_segments"]:
        point_count = int(round(item["duration"] * sample_rate))
        reversal = item["reversal_voltage"]
        if item["branch"] == "Descending":
            branch_voltage = np.linspace(forc_single.PARAMS["Vbase"], reversal, point_count)
        else:
            branch_voltage = np.linspace(reversal, forc_single.PARAMS["Vbase"], point_count)
        voltages.extend(branch_voltage)
        timestamp.extend(item["start_time_s"] + np.arange(point_count) / sample_rate)
        elapsed += item["duration"]

    voltages = np.asarray(voltages)
    timestamp = np.asarray(timestamp)
    df_ch1 = pd.DataFrame(
        {
            "Voltage 1": voltages,
            "Current 1": np.full(len(voltages), 1e-6),
            "Timestamp 1": timestamp,
        }
    )
    df_ch2 = pd.DataFrame(
        {
            "Voltage 2": np.zeros(len(voltages)),
            "Current 2": np.full(len(voltages), -2e-6),
            "Timestamp 2": timestamp,
        }
    )
    return layout, df_ch1, df_ch2


class CombinedForcConfigurationTests(unittest.TestCase):
    def test_configured_family_is_one_continuous_sequence(self):
        layout = forc_single.build_combined_forc_layout()
        curve_count = len(forc_single.REVERSAL_VOLTAGES)
        offset_transition_count = 0 if np.isclose(
            forc_single.PARAMS["offset"], 0.0
        ) else 2
        segments_per_curve = 3 if forc_single.PARAMS["saturation_hold"] > 0 else 2
        expected_segment_count = segments_per_curve * curve_count + 2 + offset_transition_count
        expected_measurement_time = 2 * sum(
            forc_single._branch_time(forc_single.PARAMS, reversal)
            for reversal in forc_single.REVERSAL_VOLTAGES
        )
        expected_automatic_rate = min(
            forc_single.KXCI_DEFAULT_SAMPLE_RATE,
            forc_single.KXCI_MAX_DATA_POINTS / expected_measurement_time,
        )

        self.assertEqual(layout["segment_count"], expected_segment_count)
        self.assertEqual(len(layout["measured_segments"]), 2 * curve_count)
        self.assertAlmostEqual(
            layout["measurement_time"], expected_measurement_time
        )
        self.assertAlmostEqual(
            layout["automatic_sample_rate"], expected_automatic_rate
        )
        self.assertLessEqual(
            layout["estimated_samples"], forc_single.KXCI_MAX_DATA_POINTS
        )
        self.assertNotIn("SAMPLE_RATE", forc_single.SEGARB_OPTIONS)

        configs = layout["seq_configs"]
        self.assertEqual(len(configs[forc_single.CH1]), 1)
        self.assertEqual(len(configs[forc_single.CH2]), 1)
        ch1_config = configs[forc_single.CH1][0]
        starts, stops = ch1_config[1], ch1_config[2]
        self.assertEqual(starts[0], 0.0)
        self.assertEqual(stops[-1], 0.0)
        self.assertTrue(
            all(abs(stop - start) < 1e-12 for stop, start in zip(stops[:-1], starts[1:]))
        )

    def test_automatic_rate_can_resolve_the_shortest_measured_segment(self):
        layout = forc_single.build_combined_forc_layout()
        self.assertLessEqual(
            layout["minimum_usable_sample_rate"],
            layout["automatic_sample_rate"],
        )

    def test_zero_hold_omits_segments_and_keeps_measurement_mapping(self):
        for offset in (0.0, 0.2):
            layouts = [forc_single.build_combined_forc_layout(
                params=dict(forc_single.PARAMS, saturation_hold=hold, offset=offset),
                reversal_voltages=(4., 0., -4.),
            ) for hold in (0., 1e-4)]
            zero, held = layouts
            self.assertEqual(held["segment_count"] - zero["segment_count"], 3)
            self.assertEqual(zero["measurement_time"], held["measurement_time"])
            for layout in layouts:
                for configs in layout["seq_configs"].values():
                    self.assertTrue(all(t > 0 for t in configs[0][3]))
                config = layout["seq_configs"][forc_single.CH1][0]
                for item in layout["measured_segments"]:
                    index = item["segment_index"]
                    self.assertEqual(config[4][index], 2)
                    self.assertEqual(config[3][index], item["duration"])
                self.assertEqual(len(layout["measured_segments"]), 6)

    def test_negative_saturation_mirrors_voltage_without_changing_timing(self):
        params = dict(forc_single.PARAMS, Vbase=6., offset=0., saturation_hold=0.)
        reversals = np.linspace(5.8, -6., 60)
        positive = forc_single.build_combined_forc_layout(params=params, reversal_voltages=reversals)
        negative_params = dict(params, Vbase=-6.)
        negative = forc_single.build_combined_forc_layout(params=negative_params, reversal_voltages=-reversals)
        pos, neg = positive["seq_configs"][1][0], negative["seq_configs"][1][0]
        np.testing.assert_allclose(neg[1], -np.array(pos[1]))
        np.testing.assert_allclose(neg[2], -np.array(pos[2]))
        np.testing.assert_allclose(neg[3], pos[3])
        self.assertTrue(all(t > 0 for t in neg[3]))
        for value in (-6., -6.1):
            with self.assertRaises(ValueError):
                forc_single.build_combined_forc_layout(params=negative_params, reversal_voltages=[value])
        with tempfile.TemporaryDirectory() as tmp:
            forc_single.preview_forc_waveforms(Path(tmp)/"negative.png", params=negative_params,
                                              reversal_voltages=-reversals)
            self.assertTrue((Path(tmp)/"negative.png").is_file())

    def test_invalid_holds_remain_rejected(self):
        for hold in (-1e-4, float("nan"), float("inf")):
            with self.subTest(hold=hold), self.assertRaisesRegex(ValueError, "saturation_hold"):
                forc_single.build_combined_forc_layout(
                    params=dict(forc_single.PARAMS, saturation_hold=hold))


class CombinedForcDataTests(unittest.TestCase):
    def setUp(self):
        # Synthetic positive-saturation fixtures must not depend on editable defaults.
        patch = mock.patch.dict(forc_single.PARAMS, Vbase=5.0)
        patch.start()
        self.addCleanup(patch.stop)

    def test_timestamp_split_preserves_sparse_curve_without_shifting_next_curve(self):
        reversals = (4.8, 4.6, 4.4)
        parameters = dict(forc_single.PARAMS, Vbase=5., offset=0., full_sweep_time=250e-6, saturation_hold=0.)
        layout = forc_single.build_combined_forc_layout(params=parameters, reversal_voltages=reversals)
        times, volts = [], []
        counts = [1, 1, 3, 3, 4, 4]
        for item, count in zip(layout['measured_segments'], counts):
            times.extend(item['start_time_s'] + np.arange(count)*3.115e-6)
            ends = (5., item['reversal_voltage']) if item['branch'] == 'Descending' else (item['reversal_voltage'], 5.)
            volts.extend(np.linspace(*ends, count))
        a = pd.DataFrame({'Voltage 1': volts, 'Current 1': 1e-6, 'Timestamp 1': times})
        b = pd.DataFrame({'Voltage 2': np.zeros(len(times)), 'Current 2': -1e-6, 'Timestamp 2': times})
        # Exercise reconstruction for files saved before absolute windows existed.
        legacy = [{k: v for k, v in item.items() if k not in ('start_time_s', 'stop_time_s')}
                  for item in layout['measured_segments']]
        report = []
        raw1, raw2, curves = forc_data.split_combined_forc_data(a, b, legacy, params=parameters, report=report)
        self.assertEqual([len(f) for f in raw1], [2, 6, 8])
        self.assertEqual(sum(map(len, raw2)), len(b))
        self.assertEqual([f.CurveIndex.iloc[0] for f in curves], [1, 2])
        self.assertEqual(report[0]['Status'], 'insufficient_points')
        for curve in curves:
            np.testing.assert_allclose(curve.ChargeI2, 1e-6*(curve.RawTimestamp-curve.RawTimestamp.iloc[0]), atol=1e-18)
        b['Timestamp 2'] += 1e-5
        with self.assertRaisesRegex(ValueError, 'not aligned'):
            forc_data.split_combined_forc_data(a, b, legacy, params=parameters)

    def test_analysis_failure_preserves_complete_raw_acquisition(self):
        reversals = (4., 0., -4.)
        _, first, second = synthetic_combined_data(reversals)
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(forc_single, 'execute_segARB_test'), \
                mock.patch.object(forc_single, 'read_both_channels', return_value=(first, second)), \
                mock.patch.object(forc_data, 'split_combined_forc_data', side_effect=ValueError('too few points')):
            result = forc_single.run_forc_test(idle_pmu, reversal_voltages=reversals, save_dir=tmp)
            with self.assertRaisesRegex(ValueError, 'too few points'):
                forc_data.process_saved_forc(result['raw_workbook_path'])
            paths = list(Path(tmp).glob('*.xlsx'))
            self.assertEqual(len(paths), 1)
            with pd.ExcelFile(paths[0]) as book:
                pd.testing.assert_frame_equal(pd.read_excel(book, 'Raw_CH1'), first, check_dtype=False)
                pd.testing.assert_frame_equal(pd.read_excel(book, 'Raw_CH2'), second, check_dtype=False)
                self.assertIn('RunConfig', book.sheet_names)
                self.assertIn('MeasuredSegments', book.sheet_names)

    def test_raw_only_then_offline_processing_uses_saved_parameters(self):
        reversals = (4., 0., -4.)
        _, first, second = synthetic_combined_data(reversals)
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(forc_single, 'execute_segARB_test'), \
                mock.patch.object(forc_single, 'read_both_channels', return_value=(first, second)):
            raw = forc_single.run_forc_test(idle_pmu, reversal_voltages=reversals,
                                           save_dir=tmp)['raw_workbook_path']
            original = raw.read_bytes()
            area = forc_single.PARAMS['area_cm2']
            with mock.patch.dict(forc_single.PARAMS, {'area_cm2': area*100}), \
                    mock.patch.object(forc_single, 'PMUSession', side_effect=AssertionError('hardware')):
                result = forc_data.process_saved_forc(raw)
            self.assertEqual(raw.read_bytes(), original)
            self.assertNotEqual(result['workbook_path'], raw)
            self.assertTrue(result['workbook_path'].is_file())
            self.assertTrue(result['polarization_path'].is_file())
            np.testing.assert_allclose(result['data'].PolarizationRelativeI2,
                                       result['data'].ChargeI2 / area * 1e6)

    def test_one_buffer_is_split_back_into_exact_reversal_pairs(self):
        reversal_voltages = (4.0, 0.0, -4.0)
        layout, df_ch1, df_ch2 = synthetic_combined_data(reversal_voltages)
        raw_ch1, raw_ch2, curves = forc_data.split_combined_forc_data(
            df_ch1,
            df_ch2,
            layout["measured_segments"],
            params=forc_single.PARAMS,
        )
        self.assertEqual(len(raw_ch1), 3)
        self.assertEqual(len(raw_ch2), 3)
        self.assertEqual(len(curves), 3)
        for reversal, curve in zip(reversal_voltages, curves):
            self.assertEqual(curve["ReversalVoltage"].iloc[0], reversal)
            self.assertEqual(curve["Branch"].iloc[0], "Descending")
            self.assertEqual(curve["Branch"].iloc[-1], "Return")
            self.assertAlmostEqual(curve["Voltage"].iloc[0], forc_single.PARAMS["Vbase"])
            self.assertAlmostEqual(curve["Voltage"].iloc[-1], forc_single.PARAMS["Vbase"])

    def test_run_calls_segment_arb_execute_only_once(self):
        reversal_voltages = (4.0, 0.0, -4.0)
        _layout, df_ch1, df_ch2 = synthetic_combined_data(reversal_voltages)
        options = dict(forc_single.SEGARB_OPTIONS)
        commands = []
        with tempfile.TemporaryDirectory() as temp_dir:
            with mock.patch.object(forc_single, "execute_segARB_test") as execute, \
                    mock.patch.object(forc_single, "read_both_channels", return_value=(df_ch1, df_ch2)), \
                    mock.patch.object(forc_data, "process_saved_forc") as process:
                result = forc_single.run_forc_test(
                    lambda command: commands.append(command) or idle_pmu(command),
                    reversal_voltages=reversal_voltages,
                    save_dir=temp_dir, segarb_options=options)
                self.assertTrue(result["raw_workbook_path"].is_file())
                self.assertEqual(list(Path(temp_dir).glob("*.xlsx")), [result["raw_workbook_path"]])
                self.assertEqual(list(Path(temp_dir).glob("*.png")), [])
        execute.assert_called_once()
        process.assert_not_called()
        self.assertEqual(result["status"], "raw_saved")
        self.assertEqual(commands[-2:], [
            ":PMU:OUTPUT:STATE 1, 0",
            ":PMU:OUTPUT:STATE 2, 0",
        ])



if __name__ == "__main__":
    unittest.main()
