"""Offline regression checks for preset-only retention range searches."""
import os
os.environ.setdefault("MPLBACKEND", "Agg")
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
from measurements.pmu.fe_cap import retentionPV as pv, retentionPUND as pund, _retention as support
from keithley4200.tools.dry_run import DryRunState


class PresetRangeTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict(pund.params, {"preset_delay": None})
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_probe_matches_first_preset_slopes_without_delay(self):
        for module, builder in ((pv, pv.make_pv2_seq_configs), (pund, pund.make_pund_seq_configs)):
            for vp in (4., -4.):
                params = {**module.params, "Vp": vp, "offset": 0., "delay_time": 10.}
                probe = module.make_preset_range_configs(channels=(3, 4), parameters=params)
                original = builder(channels=(3, 4), parameters=params)
                support.validate_plan([dict(label="probe", configs=probe, delay_before_s=0.)], (3, 4), params)
                for channel in (3, 4):
                    for index in (1, 2, 3):
                        self.assertEqual(probe[channel][0][index][:2], original[channel][0][index][2:4])
                    self.assertEqual(probe[channel][0][4], [2, 2, 0])
                    self.assertAlmostEqual(sum(probe[channel][0][3]), 2*params["rise_time"]+20e-9)

    def test_range_search_retries_only_preset_and_preserves_each_attempt(self):
        parameters = {**pv.params, "Irange1": 1e-5, "Irange2": 1e-4, "delay_time": 10.}
        applied = []
        def execute(query, plan, channels, params, options, frames, timing):
            self.assertEqual([s["label"] for s in plan], ["PresetRangeCheck"])
            self.assertEqual(plan[0]["delay_before_s"], 0.)
            self.assertFalse(timing)
            self.assertTrue(all(not value for value in frames.values()))
            applied.append((params["Irange1"], params["Irange2"]))
            pair = []
            for channel, current in zip(channels, (2e-5, 2e-6)):
                frame = pd.DataFrame({f"Current {channel}": [current]*5})
                frames[channel].append(frame)
                pair.append(frame)
            timing.append(dict(stage="PresetRangeCheck", status="complete"))
            return tuple(pair)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(support, "execute_plan", side_effect=execute):
            ranges, _ = support.find_preset_ranges(None, pv.make_preset_range_configs(parameters=parameters),
                (1, 2), parameters, {}, Path(tmp)/"test")
            self.assertEqual(applied, [(1e-5, 1e-4), (1e-4, 1e-5)])
            self.assertEqual(ranges, {"Irange1": 1e-4, "Irange2": 1e-5})
            self.assertEqual(len(list(Path(tmp).glob("*_range*.xlsx"))), 2)
            self.assertEqual(parameters["Irange1"], 1e-5)

    def test_formal_run_restarts_with_accepted_ranges_and_private_timing(self):
        for module in (pv, pund):
            for delay in (.001, .5):
                with self.subTest(module=module.__name__, delay=delay), tempfile.TemporaryDirectory() as tmp:
                    state = DryRunState()
                    accepted = {"Irange1": 1e-4, "Irange2": 1e-5}
                    calls = []
                    clock = [100.]
                    def now():
                        clock[0] += .001
                        return clock[0]
                    def sleep(seconds):
                        clock[0] += seconds
                    def probe(*args):
                        calls.append("probe")
                        clock[0] += 20.
                        return accepted, {}
                    def execute(query, plan, channels, parameters, options, frames, timing, **kwargs):
                        calls.append("formal")
                        self.assertEqual(parameters["Irange1"], accepted["Irange1"])
                        self.assertEqual(parameters["Irange2"], accepted["Irange2"])
                        self.assertFalse(timing)
                        self.assertTrue(all(not value for value in frames.values()))
                        return support.execute_plan(query, plan, channels, parameters, options, frames, timing,
                                                    clock=now, sleep=sleep, **kwargs)
                    with mock.patch.object(module, "PMUSession") as session, \
                            mock.patch.object(module, "find_preset_ranges", side_effect=probe), \
                            mock.patch.object(module, "remember_current_ranges") as remember, \
                            mock.patch.object(module, "execute_plan", side_effect=execute):
                        session.return_value.__enter__.return_value.query = state.query_response
                        result = module.run_test({"delay_time": delay, "offset": 0.},
                                                 preview_only=False, auto_range=True, save_dir=tmp)
                    self.assertEqual(calls, ["probe", "formal"])
                    remember.assert_called_once_with(module.params, accepted, module.__file__)
                    self.assertEqual(result["accepted_current_ranges"], accepted)
                    sheets = pd.read_excel(result["output_path"], sheet_name=None)
                    self.assertEqual(sheets["ExecutionTiming"].command_sent_s.iloc[0], 0.)
                    self.assertNotIn("PresetRangeCheck", sheets["Channel_1"].Stage.tolist())
                    self.assertIn("RangeCheck", sheets)
                    saved = dict(zip(sheets["Parameters"].name, sheets["Parameters"].value))
                    self.assertEqual(float(saved["Irange1"]), accepted["Irange1"])

    def test_probe_failure_prevents_formal_run_and_default_write(self):
        for module in (pv, pund):
            with tempfile.TemporaryDirectory() as tmp, mock.patch.object(module, "PMUSession"), \
                    mock.patch.object(module, "find_preset_ranges", side_effect=RuntimeError("range failure")), \
                    mock.patch.object(module, "execute_plan") as execute, \
                    mock.patch.object(module, "remember_current_ranges") as remember:
                with self.assertRaisesRegex(RuntimeError, "range failure"):
                    module.run_test(preview_only=False, auto_range=True, save_dir=tmp)
                execute.assert_not_called()
                remember.assert_not_called()

    def test_preview_never_runs_range_search(self):
        for module in (pv, pund):
            with mock.patch.object(module, "preview_waveform"), mock.patch.object(module, "find_preset_ranges") as search:
                module.run_test(preview_only=True, auto_range=True)
                search.assert_not_called()


if __name__ == "__main__":
    unittest.main()
