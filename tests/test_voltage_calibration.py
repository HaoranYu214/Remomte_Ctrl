"""Offline tests: never connect to an instrument."""
from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from keithley4200.pmu.voltage_calibration import (
    VoltageCalibrationError, acquire_with_auto_voltage_calibration,
)


class VoltageCalibrationTests(unittest.TestCase):
    def setUp(self):
        self.target = np.concatenate((np.linspace(0, 5, 80),
                                      np.linspace(5, -5, 160),
                                      np.linspace(-5, 0, 80)))
        self.calls = []
        self.saved = []

    def acquire(self, drive):
        self.calls.append(dict(drive))
        # A fictitious external transfer, including a nonzero offset.
        return .9 * (drive["gain"] * self.target + drive["offset_v"]) + .12

    def extract(self, result):
        return dict(target_voltage=self.target, measured_voltage=result)

    def run_calibration(self, **overrides):
        options = dict(acquire_once=self.acquire, voltage_extractor=self.extract,
                       nominal_levels=[-5, 0, 5], voltage_limits=(-7, 7),
                       enabled=True, atol_v=.005, rtol=0,
                       on_acquired=lambda n, d, r: self.saved.append((n, d, r)))
        options.update(overrides)
        return acquire_with_auto_voltage_calibration(**options)

    def test_gain_and_bias_converge_without_extra_formal_pulse(self):
        raw, drive, report = self.run_calibration()
        np.testing.assert_allclose(raw, self.target, atol=.005)
        self.assertAlmostEqual(drive["gain"], 1/.9)
        self.assertAlmostEqual(drive["offset_v"], -.12/.9)
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(len(self.saved), 3)
        self.assertTrue(report["converged"])
        self.assertEqual(report["history"][-1]["drive"], drive)

    def test_disabled_never_extracts_or_retries(self):
        _, drive, report = self.run_calibration(
            enabled=False, voltage_extractor=lambda _: self.fail("must not extract"))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(drive, dict(gain=1., offset_v=0.))
        self.assertIsNone(report["converged"])

    def test_already_correct_stops_after_one(self):
        _, _, report = self.run_calibration(acquire_once=lambda _: self.target.copy())
        self.assertEqual(report["attempts"], 1)

    def test_invalid_config_never_pulses(self):
        for overrides in (dict(max_attempts=0), dict(max_attempts=1.5),
                          dict(atol_v=float("nan")), dict(min_points=0),
                          dict(initial_drive={"gain": float("inf"), "offset_v": 0}),
                          dict(nominal_levels=[-8, 5])):
            with self.subTest(overrides=overrides), self.assertRaises(ValueError):
                self.run_calibration(**overrides)
        self.assertEqual(self.calls, [])

    def test_corrected_limit_stops_before_next_pulse(self):
        with self.assertRaises(VoltageCalibrationError) as caught:
            self.run_calibration(voltage_limits=(-5.1, 5.1))
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(len(caught.exception.history), 1)
        self.assertIs(caught.exception.last_result, self.saved[-1][2])

    def test_attempt_limit_does_not_report_success(self):
        with self.assertRaisesRegex(VoltageCalibrationError, "did not converge"):
            self.run_calibration(max_attempts=1)
        self.assertEqual(len(self.calls), 1)

    def test_bad_data_saved_then_rejected(self):
        for data in (np.array([]), self.target[:-1], self.target * np.nan):
            with self.subTest(length=len(data)), self.assertRaises(VoltageCalibrationError):
                self.run_calibration(acquire_once=lambda _, d=data: d)
            self.assertIs(self.saved[-1][2], data)

    def test_distortion_not_hidden_by_matching_peaks(self):
        distorted = self.target.copy()
        distorted[30:45] += .8
        with self.assertRaisesRegex(VoltageCalibrationError, "distortion"):
            self.run_calibration(acquire_once=lambda _: distorted)
        self.assertEqual(len(self.saved), 1)

    def test_reversed_polarity_rejected(self):
        with self.assertRaisesRegex(VoltageCalibrationError, "reversed"):
            self.run_calibration(acquire_once=lambda _: -self.target)

    def test_sparse_segment_rejected(self):
        ids = np.zeros(len(self.target), dtype=int)
        ids[:5] = 1
        with self.assertRaisesRegex(VoltageCalibrationError, "Too few samples"):
            self.run_calibration(voltage_extractor=lambda r: {
                **self.extract(r), "segment_ids": ids})

    def test_keyboard_interrupt_propagates_without_retry(self):
        def interrupt(_):
            self.calls.append("interrupt")
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.run_calibration(acquire_once=interrupt)
        self.assertEqual(self.calls, ["interrupt"])

    def test_input_mapping_is_not_modified(self):
        drive = dict(gain=1., offset_v=0.)
        self.run_calibration(initial_drive=drive)
        self.assertEqual(drive, dict(gain=1., offset_v=0.))


if __name__ == "__main__":
    unittest.main()
