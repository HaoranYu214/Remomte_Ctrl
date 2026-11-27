import tempfile
import unittest
from pathlib import Path
from unittest import mock

import matplotlib
matplotlib.use("Agg")
import numpy as np
import pandas as pd

from measurements.pmu.programmed import NLS_1C_switch as nls
from measurements.pmu.programmed import NLS_1C_switch_data as offline


class NLSDataTests(unittest.TestCase):
    def test_protocol_exports_signed_values_and_formula(self):
        for protocol, expected in (("remaining_read", [0, -6]), ("back_switch", [0, 6])):
            points = pd.DataFrame(dict(Protocol=[protocol]*2, Vsquare=[0, -2],
                                       Dwell=[1e-6]*2, DeltaP_I2_uC_cm2=[-10, -4]))
            with self.subTest(protocol=protocol), tempfile.TemporaryDirectory() as directory:
                result = offline.save_nls_map(points, directory)
                saved = pd.read_excel(result["summary_path"], "Points")
                self.assertIn(protocol, result["summary_path"].name)
                self.assertEqual(saved.Protocol.tolist(), [protocol]*2)
                self.assertEqual(saved.Vsquare.tolist(), [0, -2])
                self.assertEqual(saved.DisturbAmplitude_V.tolist(), [0, 2])
                self.assertEqual(saved.DeltaP_I2_uC_cm2.tolist(), [-10, -4])
                np.testing.assert_allclose(saved.SwitchedDeltaP_I2_uC_cm2, expected)
                self.assertTrue(saved.CorrectionFormula.str.contains("Baseline_I2_uC_cm2").all())

    def test_mixed_protocol_maps_rejected_before_saving(self):
        with tempfile.TemporaryDirectory() as directory:
            for protocols in (["back_switch", "remaining_read"], ["typo", "typo"]):
                with self.assertRaises(ValueError):
                    offline.save_nls_map(pd.DataFrame(dict(
                        Protocol=protocols, Vsquare=[0, 2], Dwell=[1e-6]*2,
                        DeltaP_I2_uC_cm2=[10, 4])), directory)
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_directory_separates_protocols_and_merges_legacy_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            for index, protocol in enumerate((None, "remaining_read", "back_switch", "typo")):
                p, w, a, b = self.samples(delay=5e-4)
                if protocol is not None:
                    p["Protocol"] = protocol
                if protocol == "back_switch":
                    p["Vsquare"] = -1
                with pd.ExcelWriter(Path(directory) / f"raw_{index}.xlsx") as writer:
                    a.to_excel(writer, sheet_name="Raw_CH1", index=False)
                    b.to_excel(writer, sheet_name="Raw_CH2", index=False)
                    nls.build_params_table(p, nls.SEGARB_OPTIONS).to_excel(writer, sheet_name="Parameters", index=False)
                    w.to_excel(writer, sheet_name="MeasuredSegments", index=False)
            maps = offline.process_nls_map(directory)
            self.assertEqual(len(maps), 2)
            by_protocol = {m["points"].Protocol.iloc[0]: m for m in maps}
            self.assertEqual(len(by_protocol["remaining_read"]["points"]), 2)
            self.assertEqual(len(by_protocol["back_switch"]["points"]), 1)
            self.assertEqual(by_protocol["back_switch"]["points"].Vsquare.iloc[0], -1)
            errors = pd.read_excel(maps[0]["summary_path"], "Errors")
            self.assertEqual(errors.file.tolist(), ["raw_3.xlsx"])
            self.assertIn("Unknown saved NLS Protocol", errors.error.iloc[0])

    def test_same_dwell_baseline_subtraction_is_saved(self):
        points = pd.DataFrame(dict(Vsquare=[0, 0, 2, 0, 2, 2],
                                   Dwell=[1e-6, 1e-6, 1e-6, 1e-3, 1e-3, .1],
                                   DeltaP_I2_uC_cm2=[20, 22, 5, 25, 27, 2]))
        with tempfile.TemporaryDirectory() as directory:
            result = offline.save_nls_map(points, directory)
            saved = pd.read_excel(result["summary_path"], "Points")
            np.testing.assert_allclose(saved.Baseline_I2_uC_cm2[:5], [21, 21, 21, 25, 25])
            np.testing.assert_allclose(saved.SwitchedDeltaP_I2_uC_cm2[:5], [1, -1, 16, 0, -2])
            self.assertTrue(pd.isna(saved.SwitchedDeltaP_I2_uC_cm2.iloc[5]))
            self.assertEqual(list(saved.DeltaP_I2_uC_cm2), list(points.DeltaP_I2_uC_cm2))
            self.assertTrue(result["map_path"].with_name(result["map_path"].stem + "_remaining.png").exists())

    def test_numpy_scalar_parameters_are_literals(self):
        self.assertEqual(offline.parse_saved_value("np.float64(1e-07)"), 1e-7)
        self.assertEqual(offline.parse_saved_value("np.float64(0.0)"), 0.0)
        unsafe = "np.float64(__import__('os').getcwd())"
        self.assertEqual(offline.parse_saved_value(unsafe), unsafe)

    def test_quantized_kxci_timestamps_preserve_charge(self):
        params, windows, _, _ = self.samples(delay=5e-4)
        times, volts, currents = [], [], []
        for index, row in windows.iterrows():
            local = np.linspace(0, row.stop-row.start, 1000, endpoint=False)
            times.extend(np.round(row.start + local, 6))
            volts.extend(5 * (local / params["Rt_p"] if index % 2 == 0 else 1-local / params["Rt_p"]))
            currents.extend([3e-6 if index < 2 else 1e-6]*1000)
        a = pd.DataFrame({"Timestamp 1": times, "Voltage 1": volts, "Current 1": currents})
        b = pd.DataFrame({"Timestamp 2": times, "Voltage 2": 0., "Current 2": -np.array(currents)})
        untouched = a.copy(deep=True)
        data = offline.analyze_nls(a, b, params, windows)
        pd.testing.assert_frame_equal(a, untouched)
        self.assertGreater(data["processing"]["boundary_bins_omitted"], 0)
        np.testing.assert_allclose(data["analysis"].DiffCurrent, 2e-6)
        self.assertAlmostEqual(data["analysis"].Charge.iloc[-1] / 1e-9, .992, places=5)
        b.loc[0, "Timestamp 2"] += 1e-6
        with self.assertRaisesRegex(ValueError, "not aligned"):
            offline.analyze_nls(a, b, params, windows)

    def samples(self, measure_square=False, delay=0):
        params = dict(nls.PARAMS, MeasureSquare=measure_square, Delaytime=delay)
        for key in ("Protocol", "PresetDelay", "ReadDelay"):
            params.pop(key, None)
        params.update(TotalDelay=.11, Vsquare=1)
        windows = offline.segment_windows(nls.make_nls_seq_configs(1, 2, params)[1][0])
        rows = []
        for k, window in windows.iterrows():
            read = k - (len(windows) - 4)
            for t in np.linspace(window.start, window.stop, 11 + k, endpoint=False):
                phase = (t-window.start)/(window.stop-window.start)
                voltage = 5 * (phase if read % 2 == 0 else 1-phase)
                current = 3e-6 if read in (0, 1) else 1e-6
                rows.append((t, voltage, current))
        t, v, i = np.array(rows).T
        a = pd.DataFrame({"Timestamp 1": t, "Voltage 1": v+.1, "Current 1": i})
        b = pd.DataFrame({"Timestamp 2": t, "Voltage 2": .1, "Current 2": -i})
        return params, windows, a, b

    def test_zero_wait_and_padding(self):
        p, _, _, _ = self.samples(delay=0)
        p["TotalDelay"] = 2*p["Rt_s"] + p["Dwell"]
        config = nls.make_nls_seq_configs(1, 2, p)[1][0]
        self.assertTrue(all(t > 0 for t in config[3]))
        self.assertEqual(len(config[3]), 11)

    def test_unequal_edge_counts_sign_voltage_and_real_time_integral(self):
        for square in (False, True):
            p, windows, a, b = self.samples(square)
            result = offline.analyze_nls(a, b, p, windows)["analysis"]
            np.testing.assert_allclose(result.DiffCurrent, 2e-6)
            np.testing.assert_allclose(result.DiffCurrentI1, 2e-6)
            self.assertGreater(result.Voltage.max(), 4)
            self.assertEqual(result.Charge.iloc[0], 0)
            expected = 2e-6 * result.Time.iloc[-1]
            self.assertAlmostEqual(result.Charge.iloc[-1], expected, places=16)

    def test_bad_timestamps_rejected(self):
        p, w, a, b = self.samples()
        a["Timestamp 1"] += 1
        with self.assertRaises(ValueError):
            offline.analyze_nls(a, b, p, w)

    def test_analysis_failure_keeps_raw_checkpoint(self):
        p, w, a, b = self.samples()
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(nls, "execute_segARB_test"), mock.patch.object(nls, "power_off_outputs"), mock.patch.object(nls, "read_both_channels", return_value=(a, b)), mock.patch.object(offline, "analyze_nls", side_effect=ValueError("sparse")):
                with self.assertRaises(ValueError):
                    nls.run_nls_switch_test(mock.Mock(), 1, 2, p, directory)
            raw = list(Path(directory).glob("*.xlsx"))
            self.assertEqual(len(raw), 1)
            with pd.ExcelFile(raw[0]) as book:
                self.assertEqual(len(pd.read_excel(book, "Raw_CH2")), len(b))

    def test_legacy_parameters_reconstruct_windows(self):
        p, w, a, b = self.samples(False, delay=5e-4)
        with tempfile.TemporaryDirectory() as directory:
            raw = Path(directory) / "legacy.xlsx"
            with pd.ExcelWriter(raw) as writer:
                a.to_excel(writer, sheet_name="Raw_CH1", index=False)
                b.to_excel(writer, sheet_name="Raw_CH2", index=False)
                nls.build_params_table(p, nls.SEGARB_OPTIONS).to_excel(writer, sheet_name="Parameters", index=False)
            self.assertTrue(offline.process_saved_nls(raw)["processed_path"].exists())

    def test_raw_checkpoint_and_offline_reprocessing(self):
        p, w, a, b = self.samples(True)
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(nls, "execute_segARB_test"), mock.patch.object(nls, "power_off_outputs"), mock.patch.object(nls, "read_both_channels", return_value=(a, b)):
                result = nls.run_nls_switch_test(mock.Mock(), 1, 2, p, directory, save_point_analysis=True)
            raw = result["raw_path"]
            original = raw.read_bytes()
            again = offline.process_saved_nls(raw)
            self.assertEqual(raw.read_bytes(), original)
            self.assertNotEqual(again["processed_path"], result["processed_path"])
            self.assertTrue(Path(str(again["processed_path"])[:-5] + "_iv.png").exists())
            with pd.ExcelFile(again["processed_path"]) as book:
                self.assertIn("Analysis", book.sheet_names)
                self.assertIn("Raw_CH2", book.sheet_names)

    def test_default_acquisition_saves_only_raw_but_returns_analysis(self):
        p, w, a, b = self.samples(True)
        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.object(nls, "execute_segARB_test"), mock.patch.object(nls, "power_off_outputs"), mock.patch.object(nls, "read_both_channels", return_value=(a, b)):
                result = nls.run_nls_switch_test(mock.Mock(), 1, 2, p, directory)
            self.assertFalse(result["analysis"].empty)
            self.assertEqual([p for p in Path(directory).iterdir() if p.is_file()], [result["raw_path"]])
            self.assertNotIn("processed_path", result)

    def test_directory_map_skips_processed_and_separates_conditions(self):
        with tempfile.TemporaryDirectory() as directory:
            for index, (amp, delay) in enumerate(((1, 0), (1, 0), (2, 0), (1, 5e-4))):
                p, w, a, b = self.samples(delay=delay)
                p["Vsquare"] = amp
                raw = Path(directory) / f"NLS_{index}.xlsx"
                with pd.ExcelWriter(raw) as writer:
                    a.to_excel(writer, sheet_name="Raw_CH1", index=False)
                    b.to_excel(writer, sheet_name="Raw_CH2", index=False)
                    nls.build_params_table(p, nls.SEGARB_OPTIONS).to_excel(writer, sheet_name="Parameters", index=False)
                    w.to_excel(writer, sheet_name="MeasuredSegments", index=False)
            offline.process_saved_nls(raw)
            maps = offline.process_nls_map(directory)
            self.assertEqual(len(maps), 2)
            self.assertEqual(sum(len(m["points"]) for m in maps), 4)
            stats = pd.read_excel(maps[0]["summary_path"], "Statistics")
            self.assertEqual(sorted(stats["count"]), [1, 2])
            self.assertTrue(all(m["map_path"].exists() for m in maps))
            # Re-running must not count the generated map/processed workbooks.
            rerun = offline.process_nls_map(directory)
            self.assertEqual(sum(len(m["points"]) for m in rerun), 4)


if __name__ == "__main__":
    unittest.main()
