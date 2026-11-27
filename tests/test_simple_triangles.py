"""Offline waveform, integration and workbook checks for the short FE entries."""
from copy import deepcopy
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch, MagicMock

import matplotlib
matplotlib.use("Agg")
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
from measurements.pmu.fe_cap import halfpund, normaltriangle
from keithley4200.tools.dry_run import DryRunState
import keithley4200.pmu.current_range as current_range


def samples(module, parameters):
    config = module.make_sequence_configs(parameters=parameters)[1][0]
    times, volts, currents = [], [], []
    elapsed, edge = 0., 0
    for start, stop, duration, mode in zip(*config[1:]):
        if mode:
            times.extend(elapsed + np.linspace(0, duration, 5))
            volts.extend(np.linspace(start, stop, 5))
            currents.extend([3e-6 if edge < 2 else 1e-6] * 5)
            edge += 1
        elapsed += duration
    a = pd.DataFrame({"Timestamp 1": times, "Voltage 1": volts, "Current 1": currents})
    b = pd.DataFrame({"Timestamp 2": times, "Voltage 2": np.zeros(len(times)),
                      "Current 2": -np.array(currents)})
    return a, b


class SimpleTriangleTests(unittest.TestCase):
    def test_acquisition_commands_with_simulated_instrument(self):
        def accept_first(acquire, ranges, extractors, **kwargs):
            return acquire(ranges), ranges, {}

        for module in (halfpund, normaltriangle):
            state = DryRunState()
            with patch.object(current_range, "acquire_with_auto_current_range", side_effect=accept_first), \
                    patch.object(module, "remember_current_ranges"):
                frames = module.acquire_with_auto_range(state.query_response, parameters=dict(module.params))
            result = module.analyze_triangle(*frames)
            self.assertFalse(result["analysis"].empty)

    def test_waveform_polarity_count_zero_delay_and_channels(self):
        for module, count in ((halfpund, 2), (normaltriangle, 1)):
            for voltage in (-4., 4.):
                p = {**module.params, "Vp": voltage, "offset": .2, "delay_time": 0}
                configs = module.make_sequence_configs(parameters=p, channels=(2, 1))
                driven, grounded = configs[2][0], configs[1][0]
                self.assertEqual(driven[4], [0] + [2] * (2 * count))
                self.assertEqual(driven[2], [.2] + [voltage + .2, .2] * count)
                self.assertEqual(driven[3:], grounded[3:])
                self.assertEqual(grounded[1:3], ([0.] * len(driven[3]),) * 2)

    def test_integrals_exclude_waits_and_preserve_both_currents(self):
        for module, expected_current in ((halfpund, 2e-6), (normaltriangle, 3e-6)):
            for delay in (0., .1):
                p = {**module.params, "delay_time": delay, "Vp": -4.}
                a, b = samples(module, p)
                result = module.analyze_triangle(a, b, parameters=p)
                analysis = result["analysis"]
                expected = expected_current * 2 * p["rise_time"]
                self.assertAlmostEqual(analysis.Charge.iloc[-1], expected, places=15)
                np.testing.assert_allclose(analysis.Charge, analysis.ChargeI1)
                self.assertEqual(analysis.Polarization.iloc[0], 0)
                self.assertAlmostEqual(analysis.Polarization.iloc[-1], expected / p["area_cm2"] * 1e6)
                self.assertEqual(len(result["df_total"]), len(a))

    def test_halfpund_identical_pulses_cancel(self):
        a, b = samples(halfpund, halfpund.params)
        a["Current 1"] = 1e-6
        b["Current 2"] = -1e-6
        result = halfpund.analyze_triangle(a, b)["analysis"]
        np.testing.assert_allclose(result.Polarization, 0)

    def test_invalid_data_and_parameters(self):
        for module in (halfpund, normaltriangle):
            with self.assertRaises(ValueError):
                module.make_sequence_configs(parameters={**module.params, "area_cm2": 0})
            a, b = samples(module, module.params)
            with self.assertRaises(ValueError):
                module.analyze_triangle(a, b.iloc[:-1])
            b["Timestamp 2"] += .01
            with self.assertRaises(ValueError):
                module.analyze_triangle(a, b)

    def test_run_saves_raw_analysis_parameters_plots_and_unique_names(self):
        for module in (halfpund, normaltriangle):
            defaults = deepcopy(module.params)
            p = {**defaults, "Vp": -3.5}
            with tempfile.TemporaryDirectory() as tmp, \
                    patch.object(module, "PMUSession", MagicMock()), \
                    patch.object(module, "acquire_with_auto_range", return_value=samples(module, p)):
                result = module.run_test({"Vp": -3.5}, preview_only=False, save_dir=tmp)
                second = module.run_test({"Vp": -3.5}, preview_only=False, save_dir=tmp)
                self.assertNotEqual(result["output_path"], second["output_path"])
                sheets = pd.read_excel(result["output_path"], sheet_name=None)
                self.assertEqual(set(sheets), {"Channel_1", "Channel_2", "Total", "Analysis", "Parameters"})
                self.assertEqual(len(sheets["Channel_1"]), len(samples(module, p)[0]))
                self.assertIn("PolarizationI1", sheets["Analysis"])
                self.assertEqual(result["params"]["Vp"], -3.5)
                self.assertEqual(len(list(Path(tmp).glob("*.png"))), 4)
                self.assertFalse(list(Path(tmp).glob("*_i1*.png")))
            self.assertEqual(module.params, defaults)

    def test_preview_does_not_connect(self):
        for module in (halfpund, normaltriangle):
            with patch.object(module, "PMUSession") as session, patch.object(module, "preview_waveform"):
                result = module.run_test(preview_only=True)
                session.assert_not_called()
                self.assertIsNone(result["output_path"])


if __name__ == "__main__":
    unittest.main()
