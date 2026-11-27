"""Offline map protocol checks; no instrument connections."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
from measurements.pmu.programmed import NLS_1C_switch_map as batch
from measurements.pmu.programmed import NLS_1C_switch_data as data


class MapProtocolTests(unittest.TestCase):
    def test_both_protocols_and_read_polarities_keep_timing(self):
        for vp in (5, -5):
            for protocol in ("back_switch", "remaining_read"):
                with self.subTest(vp=vp, protocol=protocol), mock.patch.dict(
                    batch.BASE_PARAMS, {"Vp": vp, "Protocol": protocol}
                ):
                    for dwell in (1e-7, .1):
                        p = batch.make_map_point_params(dwell, 2)
                        sign = np.sign(vp) * (-1 if protocol == "back_switch" else 1)
                        self.assertEqual(p["Vsquare"], sign*2)
                        config = batch.make_nls_seq_configs(1, 2, p)[1][0]
                        self.assertEqual(config[2][2], vp if protocol == "back_switch" else -vp)
                        self.assertEqual(config[2][5], sign*2)
                        reads = [v for v, mode in zip(config[2], config[4]) if mode == 2]
                        self.assertEqual(reads, [vp, 0, vp, 0])
                        metadata = batch.nls_timing_metadata(p)
                        self.assertAlmostEqual(metadata["PresetToReadTime"], .11)
                        self.assertEqual(batch.make_map_point_params(dwell, 0)["Vsquare"], 0)

    def test_invalid_map_rejected_before_session(self):
        for change, amplitudes in (({"Protocol": "typo"}, [2]),
                                   ({"Vp": 0}, [2]), ({}, [-2]), ({}, [np.nan])):
            with mock.patch.dict(batch.BASE_PARAMS, change), mock.patch.object(
                batch, "Vsquare_list", amplitudes
            ), mock.patch.object(batch, "PMUSession") as session:
                with self.assertRaises(ValueError):
                    batch.run_map()
                session.assert_not_called()

    def test_preview_uses_protocol_adapter(self):
        with mock.patch.dict(batch.BASE_PARAMS, {"Protocol": "remaining_read"}), mock.patch.object(
            batch, "Vsquare_list", [2]
        ), mock.patch.object(batch, "preview_nls_waveform") as preview:
            batch.preview_map_waveform()
            self.assertEqual(preview.call_args.args[0]["Vsquare"], 2)

    def test_runner_and_summary_receive_same_signed_protocol(self):
        for protocol, voltage in (("back_switch", -2), ("remaining_read", 2)):
            with tempfile.TemporaryDirectory() as folder, mock.patch.dict(
                batch.BASE_PARAMS, {"Protocol": protocol, "Vp": 5}
            ), mock.patch.object(batch, "Dwell_list", [1e-6]), mock.patch.object(
                batch, "Vsquare_list", [2]
            ), mock.patch.object(batch, "SAVE_DIR", Path(folder)), mock.patch.object(
                batch, "PMUSession"
            ), mock.patch.object(batch.time, "sleep"), mock.patch.object(
                batch, "run_nls_switch_test", return_value={
                    "success": True, "analysis": {"Polarization": pd.Series([0., 10.])}}
            ) as runner, mock.patch.object(data, "save_nls_map") as save:
                batch.run_map()
                params = runner.call_args.args[3]
                self.assertEqual(params["Protocol"], protocol)
                self.assertEqual(params["Vsquare"], voltage)
                summary = save.call_args.args[0]
                self.assertEqual(summary.iloc[0]["Protocol"], protocol)
                self.assertEqual(summary.iloc[0]["Vsquare"], voltage)


if __name__ == "__main__":
    unittest.main()
