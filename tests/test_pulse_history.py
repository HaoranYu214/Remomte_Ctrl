"""Offline checks: history, overlapping windows and range-retry preservation."""
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
import numpy as np
import pandas as pd

from measurements.pmu.fe_cap import PUNDPUND, unipolar_cycle, normaltriangle
from measurements.workflows import unipolar_amplitude_sequence as amplitude
from measurements.workflows import iv_polarity_history as iv_history
from keithley4200.pmu import recorded_acquisition as recorded


def samples(parameters, channels=(1, 2)):
    config = PUNDPUND.make_sequence_configs(parameters=parameters, channels=channels)[channels[0]][0]
    t, v, current = [], [], []
    elapsed, edge = 0., 0
    for start, stop, duration, mode in zip(*config[1:5]):
        if mode:
            # Every pulse pair has a known, distinct current difference.
            pulse = edge//2
            value = ([3, 1, -5, -1, 7, 1, -9, -1][pulse])*1e-6
            t.extend(elapsed+np.linspace(0, duration, 10))
            v.extend(np.linspace(start, stop, 10)); current.extend([value]*10)
            edge += 1
        elapsed += duration
    return (pd.DataFrame({f"Timestamp {channels[0]}": t, f"Voltage {channels[0]}": v,
                          f"Current {channels[0]}": current}),
            pd.DataFrame({f"Timestamp {channels[1]}": t, f"Voltage {channels[1]}": np.zeros(len(t)),
                          f"Current {channels[1]}": -np.array(current)}))


class PulseHistoryTests(unittest.TestCase):
    def test_pundpund_saves_three_windows_and_two_plots(self):
        p = dict(PUNDPUND.params)
        frames = samples(p)
        with tempfile.TemporaryDirectory() as tmp, patch.object(PUNDPUND, "PMUSession"), \
                patch.object(recorded, "execute_segARB_test"), patch.object(recorded, "power_off_outputs"), \
                patch.object(recorded, "read_both_channels", return_value=frames), \
                patch.object(PUNDPUND, "remember_current_ranges") as persist:
            result = PUNDPUND.run_test(preview_only=False, save_dir=tmp, auto_range=False)
            sheets = pd.read_excel(result["output_path"], sheet_name=None)
            self.assertEqual(set(sheets["Analysis"].Window), {"PUND_1","NDPU_2","PUND_3"})
            self.assertEqual(len(sheets["Channel_1"]),len(frames[0]))
            self.assertEqual(len(list(Path(tmp).glob("*.png"))), 2)
            self.assertEqual(len(list(Path(tmp).glob("*.xlsx"))), 1)
            self.assertFalse(list(Path(tmp).glob("*_attempts.csv")))
            self.assertIn("A001_Parameters", sheets)
            self.assertTrue(sheets["ExecutionHistory"].accepted.iloc[-1])
            self.assertEqual(result["params"]["total_pulses"],8)
            persist.assert_not_called()

    def test_eight_pulses_optional_outer_pulses_and_zero_delay(self):
        for sign in (-1, 1):
            for prepost in (False, True):
                p = {**PUNDPUND.params, "Vp": sign*4, "enable_prepost": prepost, "delay_time": 0}
                c = PUNDPUND.make_sequence_configs(parameters=p, channels=(2,1))[2][0]
                self.assertEqual(sum(m == 2 for m in c[4]), 16)
                self.assertEqual(sum(a != b for a,b in zip(c[1],c[2])), 16+4*prepost)
                self.assertTrue(all(t > 0 for t in c[3]))
                data = PUNDPUND.analyze_pundpund(*samples(p, (2,1)), parameters=p, channels=(2,1))
                windows = dict(tuple(data["analysis"].groupby("Window")))
                for a, b, pair in (("PUND_1", "NDPU_2", "3-4"), ("NDPU_2", "PUND_3", "5-6")):
                    np.testing.assert_allclose(windows[a].query("Pair == @pair").DiffCurrent,
                                               windows[b].query("Pair == @pair").DiffCurrent)
                nd = windows["NDPU_2"]
                first = nd[nd.Pair == "3-4"]
                self.assertAlmostEqual(first.Polarization.iloc[0], -first.Polarization.iloc[-1])
                charges = data["pairs"].groupby("Pair").Charge.last().to_numpy()
                np.testing.assert_allclose(charges, np.array([2,-4,6,-8])*1e-6*2*p["rise_time"])

    def test_cycle_has_no_measurement_or_repeated_offset_ramp(self):
        p = {**unipolar_cycle.params, "Vp": -3., "offset": .2}
        c = unipolar_cycle.make_sequence_configs(parameters=p)[1][0]
        self.assertEqual(c[1], [.2, -2.8])
        self.assertEqual(c[2], [-2.8, .2])
        self.assertEqual(c[4], [0,0])
        with patch.object(unipolar_cycle, "execute_segARB_test") as execute, patch.object(unipolar_cycle, "power_off_outputs"):
            unipolar_cycle.run_cycle_block(lambda x: None, 123, parameters=p)
            self.assertEqual(execute.call_args.kwargs["seq_list"], {1:[(1,123)],2:[(1,123)]})

    def test_fixed_range_once_and_auto_preserves_attempts(self):
        p = {**PUNDPUND.params, "Irange1": 1e-5, "Irange2": 1e-5}
        frames = samples(p)
        for frame, ch in zip(frames, (1,2)):
            frame[f"Current {ch}"] = 2e-6
        clipped = tuple(f.copy() for f in frames)
        for frame, ch in zip(clipped, (1,2)):
            frame[f"Current {ch}"] = 12e-6
        with tempfile.TemporaryDirectory() as tmp, patch.object(recorded, "execute_segARB_test") as execute, \
                patch.object(recorded, "power_off_outputs"), patch.object(recorded, "read_both_channels", return_value=clipped):
            out = recorded.acquire_recorded_waveform(lambda x: None, {}, p, (1,2), {}, Path(tmp)/"fixed")
            self.assertEqual(execute.call_count, 1)
            self.assertEqual(out[3]["Irange1"]["action"], "increase")
            self.assertTrue((Path(tmp)/"fixed_attempt001.xlsx").exists())
        with tempfile.TemporaryDirectory() as tmp, patch.object(recorded, "execute_segARB_test") as execute, \
                patch.object(recorded, "power_off_outputs"), patch.object(recorded, "read_both_channels", side_effect=[clipped, clipped]):
            # 12 uA clips 10 uA, but fits the next 100 uA range without a plateau.
            for frame, ch in zip(clipped, (1,2)):
                frame[f"Current {ch}"] = np.linspace(11.5e-6,12e-6,len(frame))
            out = recorded.acquire_recorded_waveform(lambda x: None, {}, p, (1,2), {}, Path(tmp)/"auto", auto_range=True, pulses_per_execution=8)
            self.assertEqual(execute.call_count, 2)
            self.assertEqual(out[2][-1]["cumulative_pulses"], 16)
            self.assertEqual(len(list(Path(tmp).glob("*_attempt*.xlsx"))), 2)
            final = Path(tmp) / "auto.xlsx"
            with pd.ExcelWriter(final, engine="openpyxl") as writer:
                for ch, frame in enumerate(out[0], 1):
                    frame.to_excel(writer, sheet_name=f"Channel_{ch}", index=False)
            # A failed merge must leave all original checkpoints recoverable.
            with patch.object(Path, "replace", side_effect=RuntimeError("save failed")):
                with self.assertRaisesRegex(RuntimeError, "save failed"):
                    recorded.consolidate_attempts(final, Path(tmp)/"auto", out[2])
            self.assertEqual(len(list(Path(tmp).glob("*_attempt*.xlsx"))), 2)
            recorded.consolidate_attempts(final, Path(tmp)/"auto", out[2])
            merged = pd.read_excel(final, sheet_name=None)
            self.assertIn("A001_Channel_1", merged)
            self.assertIn("A002_Parameters", merged)
            self.assertNotIn("A002_Channel_1", merged)
            self.assertEqual(merged["ExecutionHistory"].accepted.tolist(), [False, True])
            self.assertEqual(len(list(Path(tmp).glob("*.xlsx"))), 1)

    def test_sequence_stops_on_clipping_and_does_not_persist_fixed_ranges(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"fake.xlsx"
            with pd.ExcelWriter(path) as writer:
                pd.DataFrame({"Voltage":[0,1],"Current":[0,1],"Polarization":[0,1]}).to_excel(writer,sheet_name="Analysis")
            result = dict(output_path=path, accepted_current_ranges={"Irange1":1e-5,"Irange2":1e-5},
                          params={"execution_count":1,"range_assessments":{"Irange1":{"action":"increase"}}})
            with patch.object(normaltriangle, "run_test", return_value=result) as run, patch.object(amplitude, "remember_current_ranges") as persist:
                with self.assertRaisesRegex(RuntimeError,"clipping"):
                    amplitude.run_test(preview_only=False, save_dir=tmp, wait_s=0)
                self.assertEqual(run.call_count, 1)
                self.assertFalse(run.call_args.kwargs["auto_range"])
                persist.assert_not_called()

    def test_slew_rate_and_iv_outbound_order(self):
        plan = amplitude.build_plan([-4,-5,-6], amplitude.params, "fixed_slew_rate", 20000)
        np.testing.assert_allclose([p["rise_time"] for p in plan], [.0002,.00025,.0003])
        with patch.object(iv_history.iv, "run_test", return_value={}) as run:
            iv_history.run_test(peak_voltages=[5, -5, -5, 5], preview_only=True)
            self.assertEqual([c.kwargs["turning_points"] for c in run.call_args_list],
                             [[0,5],[0,-5],[0,-5],[0,5]])

    def test_successful_workflows_save_overlays_and_one_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"fake.xlsx"
            with pd.ExcelWriter(path) as writer:
                pd.DataFrame({"Voltage":[0,1],"Current":[0,1],"Polarization":[0,1]}).to_excel(writer,sheet_name="Analysis")
                pd.DataFrame({"V1":[0,1],"V2":[0,0],"I2":[0,-1]}).to_excel(writer,sheet_name="PlotData")
                pd.DataFrame({"name":["DEVICE_AREA_CM2"],"value":[2e-5]}).to_excel(writer,sheet_name="Parameters",index=False)
            result = dict(output_path=path, accepted_current_ranges={"Irange1":1e-5,"Irange2":1e-5},
                          params={"execution_count":1,"range_assessments":{"Irange1":{"action":"keep"}}})
            with patch.object(normaltriangle, "run_test", return_value=result) as run:
                output = amplitude.run_test(peak_voltages=[4, 5, 6], preview_only=False,
                                            save_dir=tmp, wait_s=0)
                self.assertEqual(run.call_count,3)
                self.assertEqual(pd.read_csv(output["summary_path"]).applied_pulses.sum(),3)
                self.assertEqual(len(list(Path(tmp).glob("*.png"))),2)
            with patch.object(iv_history.iv, "run_test", return_value={"output_path":path}) as run:
                output = iv_history.run_test(peak_voltages=[5, -5, -5, 5], preview_only=False,
                                             save_dir=tmp, wait_s=0)
                self.assertEqual(run.call_count,4)
                self.assertTrue(all(c.kwargs["save_plots"] is False for c in run.call_args_list))
                summary = pd.read_excel(output["summary_path"], sheet_name=None)
                self.assertEqual(len(summary["Runs"]),4)
                self.assertEqual(len(summary["Data"]),8)
                self.assertEqual(summary["Data"].Step.tolist(),[1,1,2,2,3,3,4,4])
                self.assertEqual(summary["Data"].CurrentI2.tolist(),[0,1]*4)
                np.testing.assert_allclose(summary["Data"].CurrentDensityI2_A_per_cm2,[0,50000]*4)
                np.testing.assert_allclose(summary["Runs"].DEVICE_AREA_CM2,2e-5)
                self.assertFalse(list(Path(tmp).glob("IVPolarityHistory*_summary.csv")))
                self.assertEqual(len(list(Path(tmp).glob("IVPolarityHistory*_iv.png"))),1)
                self.assertTrue(output["log_plot_path"].exists())

    def test_segmented_plot_toggle_preserves_workbook(self):
        module = iv_history.iv
        raw = pd.DataFrame({"V1":[0.,1.], "V2":[0.,0.], "I1":[0.,1e-6], "I2":[0.,-1e-6]})
        for enabled in (False, True):
            with tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
                for name in ("SMUSession", "initialize_system_mode", "shutdown_system_mode",
                             "connect_smus_to_probes", "restore_rpms_to_pulse",
                             "execute_and_wait", "raise_for_kxci_error"):
                    stack.enter_context(patch.object(module, name))
                stack.enter_context(patch.object(module, "retrieve_variables", return_value=raw))
                plot = stack.enter_context(patch.object(module, "save_current_density_plots",
                    return_value=(Path(tmp)/"jv.png",Path(tmp)/"log.png")))
                result = module.run_test(turning_points=[0,1],segment_step=1,save_dir=tmp,
                                         preview_only=False, save_plots=enabled)
                self.assertTrue(result["output_path"].exists())
                self.assertEqual(plot.call_count, int(enabled))
                if not enabled:
                    self.assertIsNone(result["jv_plot_path"])
                    self.assertIsNone(result["log_plot_path"])
                sheets = pd.read_excel(result["output_path"],sheet_name=None)
                self.assertIn("Raw",sheets)
                self.assertIn("PlotData",sheets)


if __name__ == "__main__":
    unittest.main()
