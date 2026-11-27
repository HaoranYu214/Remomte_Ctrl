"""Protocol and offline regressions; no instrument connection."""
import tempfile
import unittest
import matplotlib
matplotlib.use("Agg")
import numpy as np
import pandas as pd
from measurements.pmu.programmed import NLS_1C_switch as nls
from measurements.pmu.programmed import NLS_1C_switch_data as data


class BackSwitchTests(unittest.TestCase):
    def test_polarities_and_fixed_postwrite_gap(self):
        for dwell in (1e-7, 1e-3, .1):
            for polarity in (1, -1):
                p = dict(nls.PARAMS, Vp=5*polarity, Vsquare=-2*polarity, Dwell=dwell, PresetDelay=5e-4, ReadDelay=5e-4)
                p.pop("TotalDelay")
                config = nls.make_nls_seq_configs(1, 2, p)[1][0]
                start, stop, duration, mode = config[1:]
                self.assertEqual(stop[2], p["Vp"])
                self.assertEqual(stop[5], p["Vsquare"])
                self.assertEqual(stop[9], p["Vp"])
                self.assertEqual(stop[12], p["Vp"])
                self.assertEqual(duration[8], p["ReadDelay"])
                self.assertAlmostEqual(sum(duration[4:9]), p["PresetDelay"] + 2*p["Rt_s"] + dwell + p["ReadDelay"])
                self.assertEqual(duration[11], p["Delaytime"])

    def test_zero_gaps_and_invalid_settings(self):
        p = dict(nls.PARAMS, PresetDelay=0, ReadDelay=0, Delaytime=0)
        p.pop("TotalDelay")
        self.assertEqual(len(nls.make_nls_seq_configs(1, 2, p)[1][0][3]), 11)
        for changes in ({"Vsquare": 1}, {"ReadDelay": -1}, {"ReadDelay": float("nan")},
                        {"TotalDelay": .11}, {"Dwell": 0}, {"Rt_s": 0}):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                nls.make_nls_seq_configs(1, 2, dict(p, **changes))

    def test_fixed_preset_to_read_matches_legacy_timing(self):
        from measurements.pmu.programmed import NLS_1C_switch_map as batch
        for dwell in batch.Dwell_list:
            p = dict(batch.BASE_PARAMS, Vsquare=-3, Dwell=float(dwell))
            config = nls.make_nls_seq_configs(1, 2, p)[1][0]
            legacy = dict(p, Protocol="remaining_read", Vsquare=3)
            old = nls.make_nls_seq_configs(1, 2, legacy)[1][0]
            self.assertEqual(config[3:], old[3:])
            first_read = next(i for i, mode in enumerate(config[4]) if mode == 2)
            self.assertAlmostEqual(sum(config[3][4:first_read]), .11)
            self.assertTrue(all(t > 0 for t in config[3]))
            metadata = nls.nls_timing_metadata(p)
            self.assertAlmostEqual(metadata["ActualPresetDelay"] + 2*p["Rt_s"] + dwell
                                   + metadata["ActualReadDelay"], .11)
        p = dict(batch.BASE_PARAMS, Vsquare=-3, Dwell=.1)
        p["TotalDelay"] = 2*p["Delaytime"] + 2*p["Rt_s"] + p["Dwell"]
        self.assertEqual(nls.nls_timing_metadata(p)["PaddingDelay"], 0)
        self.assertEqual(len(nls.make_nls_seq_configs(1, 2, p)[1][0][3]), 14)
        with self.assertRaises(ValueError):
            nls.make_nls_seq_configs(1, 2, dict(p, TotalDelay=.05))

    def test_new_map_preserves_direct_read_and_subtracts_control(self):
        points = pd.DataFrame(dict(Protocol=["back_switch"]*3, Vsquare=[0, -2, -3],
                                   Dwell=[1e-6]*3, DeltaP_I2_uC_cm2=[1, 8, 12]))
        with tempfile.TemporaryDirectory() as folder:
            result = data.save_nls_map(points, folder)
            np.testing.assert_allclose(result["points"].SwitchedDeltaP_I2_uC_cm2, [0, 7, 11])
            saved = pd.read_excel(result["summary_path"], "Points")
            np.testing.assert_allclose(saved.DeltaP_I2_uC_cm2, [1, 8, 12])
            self.assertTrue(result["map_path"].exists())
            self.assertTrue(result["map_path"].with_name(result["map_path"].stem + "_corrected.png").exists())


if __name__ == "__main__":
    unittest.main()
