# Copyright (c) 2026 ssme / Haoran Yu.
"""Offline checks for automatic single/split retention protocols."""
import os
os.environ.setdefault("MPLBACKEND", "Agg")
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]
import numpy as np
import pandas as pd
from measurements.pmu.fe_cap import retentionPV as pv, retentionPUND as pund
from measurements.pmu.fe_cap import _retention as local
from keithley4200.tools.dry_run import DryRunState


class FakeClock:
    def __init__(self):
        self.now = 0.0
    def __call__(self):
        return self.now
    def sleep(self, seconds):
        assert seconds >= 0
        self.now += seconds


class RetentionTests(unittest.TestCase):
    def setUp(self):
        # Regression fixtures must not depend on the user's editable defaults.
        for module in (pv, pund):
            patcher = mock.patch.dict(module.params, {"delay_time": 1.0, "rise_time": 250e-6, **({"preset_delay": None} if module is pund else {})})
            patcher.start()
            self.addCleanup(patcher.stop)

    def simulate(self, module, delay=1.0, fail_at=None, state_type=DryRunState, checkpoint=None):
        timer = FakeClock()
        state = state_type()
        params = dict(module.params, delay_time=delay)
        with mock.patch.dict(module.params, params):
            plan = module.make_retention_plan()
        frames, timing, events = {1: [], 2: []}, [], []
        executes = 0
        def query(command):
            nonlocal executes
            events.append(command)
            timer.now += 0.001
            if command == ":PMU:EXECUTE":
                executes += 1
                if executes == fail_at:
                    raise RuntimeError("injected failure")
                timer.now += sum(plan[executes-1]["configs"][1][0][3])
            return state.query_response(command)
        try:
            pair = local.execute_plan(query, plan, (1, 2), params, module.SEGARB_OPTIONS,
                                      frames, timing, clock=timer, sleep=timer.sleep,
                                      checkpoint=(lambda: checkpoint(frames, timing, events, timer))
                                      if checkpoint is not None else None)
        except RuntimeError:
            if fail_at is None:
                raise
            pair = None
        return pair, frames, timing, events

    def test_plan_preserves_waveforms_and_omits_long_delays(self):
        for module, expected in ((pv, ["Preset", "PV"]), (pund, ["Preset", "P", "U", "N", "D"])):
            with mock.patch.dict(module.params, {"delay_time": 5.0}):
                plan = module.make_retention_plan()
                local.validate_plan(plan, (1, 2), module.params)
            self.assertEqual([s["label"] for s in plan], expected)
            for stage in plan:
                self.assertLess(max(stage["configs"][1][0][3]), 0.1)
                self.assertEqual(stage["configs"][1][0][3], stage["configs"][2][0][3])
            self.assertEqual(plan[1]["delay_before_s"], 5.0)

    def test_delay_budget_includes_transfer_and_configuration(self):
        pair, frames, timing, events = self.simulate(pund, 0.5)
        self.assertEqual(events.count(":PMU:EXECUTE"), 5)
        for row in timing[1:]:
            self.assertAlmostEqual(row["estimated_delay_s"], 0.5)
            self.assertAlmostEqual(row["overrun_s"], 0)
        self.assertEqual(pair[0]["Stage"].unique().tolist(), ["Preset", "P", "U", "N", "D"])
        init_positions = [i for i,c in enumerate(events) if c == ":PMU:INIT 1"]
        for left,right in zip(init_positions,init_positions[1:] + [len(events)]):
            self.assertTrue(any(c.startswith(":PMU:DATA:GET") for c in events[left:right]))
            stage_events = events[left:right]
            off = stage_events.index(":PMU:OUTPUT:STATE 1, 0")
            read = max(i for i,c in enumerate(stage_events) if c.startswith(":PMU:DATA:GET"))
            self.assertLess(read, off)
            self.assertNotIn(":PMU:ABORT", stage_events)
            for channel in (1, 2):
                self.assertEqual(sum(c.startswith(f":PMU:DATA:COUNT? {channel}") for c in stage_events), 1)

    def test_pund_stages_preserve_slopes_and_add_unmeasured_zero_tail(self):
        for channels in ((1, 2), (3, 4)):
            with self.subTest(channels=channels):
                original = pund.make_pund_seq_configs(channels=channels)
                plan = pund.make_retention_plan(channels=channels)
                local.validate_plan(plan, channels, pund.params)
                self.assertEqual(len(plan), 5)
                for stage in plan:
                    first, last = pund.PULSE_SEGMENTS[stage["label"]]
                    for channel in channels:
                        cfg = stage["configs"][channel][0]
                        source = original[channel][0]
                        for index in range(1, 5):
                            self.assertEqual(cfg[index][:2], source[index][first:last+1])
                        self.assertEqual(cfg[1][-1], 0.0)
                        self.assertEqual(cfg[2][-1], 0.0)
                        self.assertEqual(cfg[3][-1], 20e-9)
                        self.assertEqual(cfg[4], [2, 2, 0])
                        self.assertEqual(len(cfg[3]), 3)

    def test_two_segment_preset_rejected_before_connection_or_output_reservation(self):
        for channel in (1, 2):
            with self.subTest(channel=channel):
                plan = pund.make_retention_plan()
                cfg = plan[0]["configs"][channel][0]
                plan[0]["configs"][channel] = [(1, *(values[:2] for values in cfg[1:]))]
                # Keep both channels aligned to reach the segment-count check
                # for the selected channel, including the reported CH2 failure.
                if channel == 1:
                    plan[0]["configs"][2] = plan[0]["configs"][1]
                with mock.patch.object(pund, "make_retention_plan", return_value=plan), \
                     mock.patch.object(pund, "PMUSession") as session, \
                     mock.patch.object(pund, "build_fname_base") as reserve:
                    with self.assertRaisesRegex(ValueError, "at least 3 segments"):
                        pund.run_test(preview_only=False)
                    session.assert_not_called()
                    reserve.assert_not_called()

    def test_pund_executes_five_valid_sequences_and_does_not_sample_tail(self):
        class MinimumThreeSegments(DryRunState):
            def _generate_segments(self):
                if any(len(cfg["TIME"]) < 3 for cfg in self.sequences.values()):
                    raise ValueError("At least 3 segments must be defined per sequence (-958)")
                return super()._generate_segments()

        pair, _, timing, events = self.simulate(pund, state_type=MinimumThreeSegments)
        self.assertEqual(events.count(":PMU:EXECUTE"), 5)
        for channel, frame in zip((1, 2), pair):
            self.assertEqual(frame.groupby("Stage").size().tolist(), [64]*5)
            for row in timing:
                self.assertEqual(row[f"CH{channel}_points"], 64)
            self.assertIn(f":PMU:SARB:SEQ:MEAS:TYPE {channel}, 1, 2, 2, 0", events)
            self.assertIn(f":PMU:SARB:SEQ:MEAS:STOP {channel}, 1, 0.00025, 0.00025, 0", events)

    def test_readout_survives_output_configuration_invalidating_buffers(self):
        class ConfigurationClearsData(DryRunState):
            def query_response(self, command):
                # Emulate a buffer that must be downloaded before shutdown.
                if command == ":PMU:ABORT" or (
                    command.startswith(":PMU:OUTPUT:STATE") and command.endswith(", 0")
                ):
                    self.records.clear()
                return super().query_response(command)

        for module in (pv, pund):
            with self.subTest(module=module.__name__):
                pair, _, timing, events = self.simulate(module, state_type=ConfigurationClearsData)
                self.assertTrue(all(not frame.empty for frame in pair))
                self.assertTrue(all(row["status"] == "complete" for row in timing))
                self.assertEqual(events.count(":PMU:EXECUTE"), len(module.make_retention_plan()))
                self.assertIn(":PMU:OUTPUT:STATE 1, 0", events[-2:])

    def test_each_stage_is_checkpointed_before_next_execution(self):
        for module in (pv, pund):
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as tmp:
                output = Path(tmp) / "partial.xlsx"
                snapshots = []
                def checkpoint(frames, timing, events, timer):
                    self.assertEqual(events[-2:], [":PMU:OUTPUT:STATE 1, 0", ":PMU:OUTPUT:STATE 2, 0"])
                    self.assertEqual(events.count(":PMU:EXECUTE"), len(timing))
                    self.assertEqual(timing[-1]["status"], "complete")
                    local.save_raw(output, frames, timing, module.build_params_table())
                    with pd.ExcelFile(output) as workbook:
                        saved_timing = pd.read_excel(workbook, sheet_name="ExecutionTiming")
                        self.assertEqual(len(saved_timing), len(timing))
                        for channel in (1, 2):
                            if frames[channel]:
                                saved_data = pd.read_excel(workbook, sheet_name=f"Channel_{channel}")
                                expected = pd.concat(frames[channel], ignore_index=True)
                                self.assertEqual(saved_data["Stage"].tolist(), expected["Stage"].tolist())
                    snapshots.append(timing[-1]["stage"])
                    timer.now += 0.65  # Saving must consume the existing wait budget.
                _, _, timing, _ = self.simulate(module, delay=0.5, checkpoint=checkpoint)
                self.assertEqual(snapshots, [stage["label"] for stage in module.make_retention_plan()])
                self.assertTrue(all(row["overrun_s"] > 0 for row in timing[1:]))

    def test_checkpoint_keeps_completed_stages_when_next_execute_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "partial.xlsx"
            def checkpoint(frames, timing, events, timer):
                local.save_raw(output, frames, timing, pund.build_params_table())
            self.simulate(pund, fail_at=3, checkpoint=checkpoint)
            with pd.ExcelFile(output) as workbook:
                for channel in (1, 2):
                    saved = pd.read_excel(workbook, sheet_name=f"Channel_{channel}")
                    self.assertEqual(saved["Stage"].unique().tolist(), ["Preset", "P"])

    def test_empty_data_records_kxci_error_without_replaying_preset(self):
        for error_reply in ("Unknown sequence (-961)", RuntimeError("error query unavailable")):
            with self.subTest(error_reply=error_reply):
                timer = FakeClock()
                state = DryRunState()
                events, timing, frames = [], [], {1: [], 2: []}
                def query(command):
                    events.append(command)
                    # No error during setup; the error only appears after execution.
                    if command == ":ERROR:LAST:GET" and ":PMU:EXECUTE" in events:
                        if isinstance(error_reply, Exception):
                            raise error_reply
                        return error_reply
                    return state.query_response(command)
                with mock.patch.object(local, "read_both_channels", return_value=(None, None)):
                    with self.assertRaisesRegex(ValueError, "Empty retention data for Preset"):
                        local.execute_plan(query, pund.make_retention_plan(), (1, 2), pund.params,
                                           pund.SEGARB_OPTIONS, frames, timing,
                                           clock=timer, sleep=timer.sleep)
                self.assertEqual(events.count(":PMU:EXECUTE"), 1)
                self.assertEqual(timing[-1]["status"], "failed")
                self.assertEqual(timing[-1]["CH1_points"], 0)
                self.assertEqual(timing[-1]["CH2_points"], 0)
                self.assertIn(str(error_reply), timing[-1]["kxci_error"])
                self.assertFalse(frames[1])
                self.assertIn(":PMU:OUTPUT:STATE 1, 0", events[-2:])

    def test_overrun_is_recorded_without_an_extra_full_sleep(self):
        def slow_checkpoint(frames, timing, events, timer):
            timer.sleep(0.6)
        _, _, timing, _ = self.simulate(pv, 0.5, checkpoint=slow_checkpoint)
        self.assertGreater(timing[1]["overrun_s"], 0)
        self.assertAlmostEqual(timing[1]["estimated_delay_s"] - 0.5, timing[1]["overrun_s"])

    def test_long_delay_does_not_change_offline_read_waveform(self):
        short = self.simulate(pv, 0.5)[0]
        long = self.simulate(pv, 10.0)[0]
        self.assertEqual(len(short[0]), len(long[0]))
        np.testing.assert_array_equal(short[0]["Timestamp 1"], long[0]["Timestamp 1"])
        self.assertGreater(long[0]["EstimatedGlobalTime_s"].iloc[0], short[0]["EstimatedGlobalTime_s"].iloc[0])

    def test_delay_threshold_selects_actual_execute_and_read_counts(self):
        for module, split_count in ((pv, 2), (pund, 5)):
            for delay in (0.0, 0.001, 0.499999, 0.5, 0.500001, 10.0):
                with self.subTest(module=module.__name__, delay=delay):
                    pair, _, timing, events = self.simulate(module, delay)
                    expected = 1 if delay < 0.5 else split_count
                    self.assertEqual(events.count(":PMU:EXECUTE"), expected)
                    self.assertEqual(len(timing), expected)
                    reads = 1 if module is pv else expected
                    for channel in (1, 2):
                        self.assertEqual(events.count(f":PMU:DATA:COUNT? {channel}"), reads)
                    self.assertEqual(timing[0]["execution_mode"],
                                     "hardware_sequence" if delay < 0.5 else "software_split")
                    if delay < 0.5:
                        self.assertEqual(pair[0]["Execution"].unique().tolist(), [1])
                        self.assertEqual(timing[0]["wait_state"], "forced_zero")
                        self.assertEqual(timing[0]["target_delay_s"], 0)
                        self.assertNotIn(":PMU:ABORT", events)

    def test_single_pund_integrates_only_measured_slopes(self):
        split_pair = self.simulate(pund, 1.0)[0]
        expected = pund.analyze_pund_triangle_diff(*split_pair)
        for delay in (0.0, 0.001, 0.499999):
            with self.subTest(delay=delay):
                pair = self.simulate(pund, delay)[0]
                parameters = dict(pund.params, delay_time=delay)
                actual = pund.analyze_pund_triangle_diff(*pair, parameters=parameters)
                for channel in (1, 2):
                    for column in (f"Voltage {channel}", f"Current {channel}"):
                        np.testing.assert_allclose(pair[channel-1][column], split_pair[channel-1][column])
                pd.testing.assert_frame_equal(actual["pund_diff"], expected["pund_diff"])
                self.assertEqual(actual["meta"]["segment_point_counts"], expected["meta"]["segment_point_counts"])
                # A voltage-dependent synthetic switching excess integrates
                # identically despite the raw timestamp gaps between pulses.
                modified = []
                for data_pair in (pair, split_pair):
                    current_frame = data_pair[1].copy()
                    count = len(current_frame) // 5
                    current_frame.loc[count:2*count-1, "Current 2"] -= 2e-7
                    modified.append((data_pair[0], current_frame))
                actual = pund.analyze_pund_triangle_diff(*modified[0], parameters=parameters)
                reference = pund.analyze_pund_triangle_diff(*modified[1])
                pd.testing.assert_frame_equal(actual["pund_diff"], reference["pund_diff"])

    def test_single_pv_keeps_both_loops_and_no_preset_samples(self):
        split_pair = self.simulate(pv, 1.0)[0]
        expected = pv.analyze_pv2(*split_pair)
        for delay in (0.0, 0.001, 0.499999):
            with self.subTest(delay=delay):
                pair = self.simulate(pv, delay)[0]
                actual = pv.analyze_pv2(*pair, parameters=dict(pv.params, delay_time=delay))
                self.assertEqual(len(pair[0]), len(split_pair[0]))
                for name in ("i2_delay", "i2_no_delay"):
                    for column in ("Time", "Voltage", "Current", "Polarization"):
                        np.testing.assert_allclose(actual[name][column], expected[name][column])

    def test_preview_and_saved_metadata_follow_selected_mode(self):
        import ast
        import matplotlib.pyplot as plt
        for module, split_count in ((pv, 2), (pund, 5)):
            for delay in (0.001, 0.5):
                with self.subTest(module=module.__name__, delay=delay):
                    parameters = dict(module.params, delay_time=delay)
                    fig = module.preview_waveform(parameters=parameters, show=False)
                    expected = 1 if delay < 0.5 else split_count
                    self.assertEqual(len(fig.axes), expected + 2)
                    self.assertIn("single execution" if delay < 0.5 else "split executions", fig._suptitle.get_text())
                    plt.close(fig)
                    table = module.build_params_table(parameters=parameters)
                    values = dict(zip(table["name"], table["value"]))
                    self.assertEqual(ast.literal_eval(values["execution_mode"]),
                                     "hardware_sequence" if delay < 0.5 else "software_split")
                    self.assertEqual(ast.literal_eval(values["wait_state"]),
                                     "forced_zero" if delay < 0.5 else "output_off")

    def test_pund_analysis_accepts_different_counts_per_execution(self):
        pair, _, _, _ = self.simulate(pund)
        reduced = []
        for df in pair:
            reduced.append(pd.concat([group.iloc[::2] if label == "U" else group
                                      for label, group in df.groupby("Stage", sort=False)], ignore_index=True))
        data = pund.analyze_pund_triangle_diff(*reduced)
        self.assertEqual(set(data["pund_diff"]["Segment"]), {"P-U", "N-D"})
        self.assertTrue(np.isfinite(data["pund_diff"]["Polarization"]).all())

    def test_failure_retains_earlier_stages_and_shuts_down(self):
        _, frames, timing, events = self.simulate(pund, fail_at=3)
        self.assertEqual([df["Stage"].iloc[0] for df in frames[1]], ["Preset", "P"])
        self.assertEqual(timing[-1]["status"], "failed")
        self.assertIn(":PMU:ABORT", events)
        self.assertIn(":PMU:OUTPUT:STATE 1, 0", events[-2:])
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "partial.xlsx"
            local.save_raw(output, frames, timing, pund.build_params_table())
            self.assertTrue(output.is_file())
            self.assertEqual(pd.read_excel(output, sheet_name="ExecutionTiming")["status"].iloc[-1], "failed")

    def test_invalid_parameters_fail_before_hardware(self):
        for update in ({"delay_time": float("nan")}, {"delay_time": -1}, {"offset": 0.2}, {"rise_time": 2}):
            with mock.patch.dict(pv.params, update), mock.patch.object(pv, "PMUSession") as session:
                with self.assertRaises(ValueError):
                    pv.run_test(preview_only=False)
                session.assert_not_called()

    def test_preview_shows_gaps_channels_and_executes_without_hardware(self):
        import matplotlib.pyplot as plt
        for module, count in ((pv, 2), (pund, 5)):
            with mock.patch.object(module, "PMUSession", side_effect=AssertionError("hardware")):
                fig = module.preview_waveform(show=False)
                self.assertEqual(len(fig.axes), count+2)
                self.assertEqual(len(fig.axes[0].patches), count-1)
                self.assertIn("CH1", fig.axes[0].get_ylabel())
                self.assertIn("CH2", fig.axes[1].get_ylabel())
                self.assertTrue(any("Output off" in t.get_text() for t in fig.axes[0].texts))
                real = module.preview_waveform(show=False, compress_delay=False)
                self.assertGreater(real.axes[0].get_xlim()[1], fig.axes[0].get_xlim()[1])
                plt.close(fig)
                plt.close(real)
                with tempfile.TemporaryDirectory() as tmp, mock.patch.object(plt, "show") as show:
                    output = module.preview_waveform(Path(tmp) / "nested" / "preview.png")
                    self.assertTrue(output.is_file())
                    show.assert_not_called()

    def test_main_saves_raw_timing_analysis_and_plot_offline(self):
        for module in (pv, pund):
            pair, frames, timing, _ = self.simulate(module)
            def fake_execute(query, plan, channels, params, options, target_frames, target_timing, *, checkpoint):
                target_frames.update(frames)
                target_timing.extend(timing)
                checkpoint()
                return pair
            with tempfile.TemporaryDirectory() as tmp, mock.patch.object(module, "SAVE_DIR", Path(tmp)), mock.patch.object(
                module, "PMUSession"
            ), mock.patch.object(module, "execute_plan", side_effect=fake_execute):
                module.run_test(preview_only=False, auto_range=False)
                workbook = next(Path(tmp).glob("*.xlsx"))
                with pd.ExcelFile(workbook) as saved:
                    self.assertIn("ExecutionTiming", saved.sheet_names)
                self.assertTrue(list(Path(tmp).glob("*_loops.png")))

    def test_pv_entry_executes_reads_and_saves_both_modes_with_remapped_channels(self):
        import ast
        for delay, expected_executes in ((0.001, 1), (0.5, 2)):
            with self.subTest(delay=delay), tempfile.TemporaryDirectory() as tmp:
                timer, state, events = FakeClock(), DryRunState(), []
                parameters = dict(pv.params, delay_time=delay)
                plan = pv.make_retention_plan(channels=(3, 4), parameters=parameters)
                executions = 0
                def query(command):
                    nonlocal executions
                    events.append(command)
                    timer.now += 0.001
                    if command == ":PMU:EXECUTE":
                        timer.now += sum(plan[executions]["configs"][3][0][3])
                        executions += 1
                    return state.query_response(command)
                def execute(*args, **kwargs):
                    return local.execute_plan(*args, **kwargs, clock=timer, sleep=timer.sleep)
                with mock.patch.object(pv, "PMUSession") as session, \
                     mock.patch.object(pv, "execute_plan", side_effect=execute), \
                     mock.patch.object(pv, "save_raw", wraps=pv.save_raw) as save:
                    session.return_value.__enter__.return_value.query = query
                    result = pv.run_test({"delay_time": delay}, channels=(3, 4),
                                         preview_only=False, save_dir=tmp, auto_range=False)
                    self.assertEqual(save.call_count, expected_executes + 1)
                self.assertEqual(executions, expected_executes)
                # PV's preset is intentionally unmeasured. Both continuous
                # loops are acquired together after the selected delay.
                for channel in (3, 4):
                    self.assertEqual(events.count(f":PMU:DATA:COUNT? {channel}"), 1)
                with pd.ExcelFile(result["output_path"]) as workbook:
                    timing = pd.read_excel(workbook, sheet_name="ExecutionTiming")
                    self.assertEqual(len(timing), expected_executes)
                    self.assertTrue((timing["status"] == "complete").all())
                    params_table = pd.read_excel(workbook, sheet_name="Parameters")
                    metadata = dict(zip(params_table["name"], params_table["value"]))
                    self.assertEqual(ast.literal_eval(metadata["execution_mode"]),
                                     "hardware_sequence" if delay < 0.5 else "software_split")
                    for channel in (3, 4):
                        frame = pd.read_excel(workbook, sheet_name=f"Channel_{channel}")
                        self.assertEqual(len(frame), len(result["df_total"]))
                    loops = pd.read_excel(workbook, sheet_name="i2_loops")
                    self.assertTrue(np.isfinite(loops.to_numpy()).all())
                self.assertTrue(list(Path(tmp).glob("*_loops.png")))


if __name__ == "__main__":
    unittest.main()
