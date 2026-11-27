# Copyright (c) 2026 ssme / Haoran Yu.
"""Offline retention-map orchestration and checkpoint regression checks."""

from contextlib import ExitStack, redirect_stdout
from copy import deepcopy
import io
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

os.environ.setdefault("MPLBACKEND", "Agg")
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

import pandas as pd
from measurements.workflows import retention_map as workflow


class RetentionMapTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.stack.enter_context(redirect_stdout(io.StringIO()))
        self.stack.enter_context(mock.patch.object(workflow, "SETTLE_TIME_S", 0.0))
        self.stack.enter_context(mock.patch.object(workflow, "STOP_ON_ERROR", True))
        self.stack.enter_context(mock.patch.object(workflow, "PREVIEW_ONLY", True))
        self.base = dict(rise_time=250e-6, offset=0.0, area_cm2=1.2e-5,
                         Irange1=1e-4, Irange2=1e-4)
        self.stack.enter_context(mock.patch.object(workflow, "PV_BASE_PARAMS", dict(self.base)))
        self.stack.enter_context(mock.patch.object(
            workflow, "PUND_BASE_PARAMS", dict(self.base, offset_ramp_time=1e-4)))
        # Guard against accidental hardware use even if a mock is omitted below.
        for module in (workflow.retentionPV, workflow.retentionPUND):
            session = self.stack.enter_context(mock.patch.object(
                module, "PMUSession", side_effect=AssertionError("Hardware must not be opened")))
            self.addCleanup(session.assert_not_called)
        self.persist = self.stack.enter_context(mock.patch.object(workflow, "remember_current_ranges"))

    def plan(self, **overrides):
        options = dict(vp_values=[4.0], pv_delays=[1e-3], pund_preset_delays=[1e-3],
                       pund_intervals=[1e-3], run_pv=True, run_pund=True,
                       pv_params=dict(workflow.PV_BASE_PARAMS),
                       pund_params=dict(workflow.PUND_BASE_PARAMS),
                       channels=(1, 2), auto_range=True)
        options.update(overrides)
        return workflow.build_plan(**options)

    def run_options(self, root, **overrides):
        options = dict(vp_values=[4.0], pv_delays=[1e-3], pund_preset_delays=[1e-3],
                       pund_intervals=[1e-3], run_pv=True, run_pund=True,
                       save_root=root, auto_range=False, preview_only=False)
        options.update(overrides)
        return options

    @staticmethod
    def success(**kwargs):
        return dict(params=dict(kwargs["params_override"]), accepted_current_ranges={})

    def summary(self, root):
        files = list(Path(root).glob("retention_map_summary*.xlsx"))
        self.assertEqual(len(files), 1)
        return pd.read_excel(files[0], sheet_name="Summary")

    def test_axes_preserve_order_and_do_not_duplicate_pv_for_pund_gaps(self):
        points = self.plan(vp_values=[5.0, -4.0, 5.0], pv_delays=[0.1, 0.0],
                           pund_preset_delays=[1.0, 0.0], pund_intervals=[0.002, 0.001])
        self.assertEqual(len(points), 18)
        for block, voltage in enumerate([5.0, -4.0, 5.0]):
            current = points[block * 6:(block + 1) * 6]
            self.assertEqual([p["test"] for p in current], ["PV"] * 2 + ["PUND"] * 4)
            self.assertEqual([p["parameters"]["Vp"] for p in current], [voltage] * 6)
            self.assertEqual([p["parameters"]["delay_time"] for p in current[:2]], [0.1, 0.0])
            self.assertEqual([(p["parameters"]["preset_delay"], p["parameters"]["delay_time"])
                              for p in current[2:]],
                             [(1.0, 0.002), (1.0, 0.001), (0.0, 0.002), (0.0, 0.001)])

    def test_disabled_reader_ignores_its_empty_axes(self):
        only_pv = self.plan(run_pund=False, pund_preset_delays=[], pund_intervals=[])
        only_pund = self.plan(run_pv=False, pv_delays=[])
        self.assertEqual([p["test"] for p in only_pv], ["PV"])
        self.assertEqual([p["test"] for p in only_pund], ["PUND"])

    def test_invalid_complete_plan_is_rejected_before_files_or_execution(self):
        invalid = [
            dict(run_pv=False, run_pund=False), dict(vp_values=[]),
            dict(vp_values=[4, 0]), dict(vp_values=[4, float("nan")]),
            dict(vp_values=[4, 11]), dict(pv_delays=[]),
            dict(pund_preset_delays=[]), dict(pund_intervals=[]),
            dict(pv_delays=[0, -0.1]), dict(pv_delays=[float("inf")]),
            dict(pund_preset_delays=[-1]), dict(pund_preset_delays=[float("nan")]),
            dict(pund_intervals=[-0.001]), dict(pund_intervals=[float("inf")]),
            dict(channels=(1, 1)), dict(channels=(1,)),
            dict(pv_params={"area_cm2": 0}), dict(pund_params={"Irange2": 0}),
        ]
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "must_not_exist"
            with mock.patch.object(workflow.retentionPV, "run_test") as pv_run, \
                    mock.patch.object(workflow.retentionPUND, "run_test") as pund_run, \
                    mock.patch.object(workflow, "reserve_summary_stem") as reserve:
                for settings in invalid:
                    with self.subTest(settings=settings), self.assertRaises((ValueError, TypeError)):
                        workflow.run_map(**self.run_options(root, **settings))
                pv_run.assert_not_called()
                pund_run.assert_not_called()
                reserve.assert_not_called()
                self.assertFalse(root.exists())

    def test_zero_and_split_threshold_use_existing_retention_plans(self):
        points = self.plan(pv_delays=[0.0, 0.499, 0.5, 10.0],
                           pund_preset_delays=[0.0, 0.5], pund_intervals=[0.0, 0.5])
        self.assertEqual([len(p["stages"]) for p in points[:4]], [1, 1, 2, 2])
        self.assertEqual([len(p["stages"]) for p in points[4:]], [1, 5, 2, 5])
        for point in points:
            for stage in point["stages"]:
                for configs in stage["configs"].values():
                    self.assertTrue(all(duration > 0 for duration in configs[0][3]))
        self.assertEqual(points[2]["stages"][1]["delay_before_s"], 0.5)
        self.assertEqual(points[6]["stages"][1]["delay_before_s"], 0.5)
        self.assertEqual([s["delay_before_s"] for s in points[5]["stages"]],
                         [0.0, 0.0, 0.5, 0.5, 0.5])

    def test_default_preview_has_no_files_sessions_acquisition_or_default_changes(self):
        before = deepcopy((workflow.PV_BASE_PARAMS, workflow.PUND_BASE_PARAMS,
                           workflow.retentionPV.params, workflow.retentionPUND.params))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "preview_only"
            kwargs = self.run_options(root, pv_delays=[0.0, 0.5],
                                      pund_preset_delays=[0.0, 0.5])
            kwargs.pop("preview_only")
            with mock.patch.object(workflow.retentionPV, "run_test") as pv_run, \
                    mock.patch.object(workflow.retentionPUND, "run_test") as pund_run, \
                    mock.patch.object(workflow.retentionPV, "preview_waveform") as pv_preview, \
                    mock.patch.object(workflow.retentionPUND, "preview_waveform") as pund_preview, \
                    mock.patch.object(workflow, "reserve_summary_stem") as reserve, \
                    mock.patch.object(workflow, "save_summary_workbook") as save, \
                    mock.patch.object(workflow.plt, "show") as show:
                result = workflow.run_map(**kwargs)
                self.assertEqual(result["status"].tolist(), ["planned"] * 4)
                self.assertEqual(pv_preview.call_count, 2)
                self.assertEqual(pund_preview.call_count, 2)
                for call in pv_preview.call_args_list + pund_preview.call_args_list:
                    self.assertFalse(call.kwargs["show"])
                    self.assertEqual(call.kwargs["channels"], (workflow.CH1, workflow.CH2))
                show.assert_called_once()
                pv_run.assert_not_called()
                pund_run.assert_not_called()
                reserve.assert_not_called()
                save.assert_not_called()
                self.persist.assert_not_called()
                self.assertFalse(root.exists())
        self.assertEqual(before, (workflow.PV_BASE_PARAMS, workflow.PUND_BASE_PARAMS,
                                  workflow.retentionPV.params, workflow.retentionPUND.params))

    def test_acquisition_passes_exact_configuration_and_saves_summary(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "map"
            options = dict(LOAD_RESISTANCE=2000.0, ENABLE_LOAD_CONFIG=False)
            with mock.patch.object(workflow.retentionPV, "run_test", side_effect=self.success) as pv_run, \
                    mock.patch.object(workflow.retentionPUND, "run_test", side_effect=self.success) as pund_run:
                result = workflow.run_map(**self.run_options(
                    root, vp_values=[-4.0], pv_delays=[0.5], pund_preset_delays=[2.0],
                    pund_intervals=[0.001], channels=(3, 4), inst="mock-device",
                    auto_range=True, segarb_options=options,
                    pv_params={"rise_time": 100e-6, "area_cm2": 2e-5},
                    pund_params={"rise_time": 200e-6, "offset_ramp_time": 50e-6}))
                for module_call, name in ((pv_run, "PV"), (pund_run, "PUND")):
                    module_call.assert_called_once()
                    call = module_call.call_args.kwargs
                    self.assertEqual(call["inst"], "mock-device")
                    self.assertEqual(call["channels"], (3, 4))
                    self.assertEqual(call["save_dir"], root / f"retention{name}")
                    self.assertEqual(call["segarb_options"], {**workflow.SEGARB_OPTIONS, **options})
                    self.assertTrue(call["auto_range"])
                    self.assertFalse(call["preview_only"])
                    self.assertEqual(call["params_override"]["Vp"], -4.0)
                self.assertEqual(pv_run.call_args.kwargs["params_override"]["delay_time"], 0.5)
                self.assertEqual(pv_run.call_args.kwargs["params_override"]["area_cm2"], 2e-5)
                self.assertEqual(pv_run.call_args.kwargs["params_override"]["rise_time"], 100e-6)
                pund = pund_run.call_args.kwargs["params_override"]
                self.assertEqual((pund["preset_delay"], pund["delay_time"]), (2.0, 0.001))
                self.assertEqual((pund["rise_time"], pund["offset_ramp_time"]), (200e-6, 50e-6))
                self.assertEqual(result["status"].tolist(), ["ok", "ok"])
            saved = self.summary(root)
            self.assertEqual(saved["status"].tolist(), ["ok", "ok"])
            self.assertTrue(saved["time"].notna().all())
            self.assertTrue(saved["start_time"].notna().all())
            self.assertTrue(saved["end_time"].notna().all())
            self.assertEqual(saved["preset_to_read_requested_s"].tolist(), [0.5, 2.0])
            self.assertEqual(saved["Irange1"].tolist(), [1e-4, 1e-4])

    def test_accepted_ranges_carry_forward_per_reader_and_target_correct_defaults(self):
        calls = {"PV": [], "PUND": []}
        accepted_by_reader = {"PV": dict(Irange1=1e-5, Irange2=1e-6),
                              "PUND": dict(Irange1=1e-3, Irange2=1e-4)}

        def acquire(name, **kwargs):
            supplied = dict(kwargs["params_override"])
            calls[name].append(supplied)
            accepted = accepted_by_reader[name] if len(calls[name]) == 1 else {}
            return dict(params={**supplied, **accepted}, accepted_current_ranges=accepted)

        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(workflow.retentionPV, "run_test", side_effect=lambda **kw: acquire("PV", **kw)), \
                mock.patch.object(workflow.retentionPUND, "run_test", side_effect=lambda **kw: acquire("PUND", **kw)):
            result = workflow.run_map(**self.run_options(directory, vp_values=[4.0, 5.0]))
        for name in ("PV", "PUND"):
            self.assertEqual(calls[name][0]["Irange1"], 1e-4)
            for key, value in accepted_by_reader[name].items():
                self.assertEqual(calls[name][1][key], value)
                self.assertEqual(result.loc[result["test"] == name, key].tolist(), [value, value])
                self.assertEqual(result.loc[result["test"] == name, "requested_" + key].tolist(),
                                 [1e-4, value])
                self.assertEqual(result.loc[result["test"] == name, "applied_" + key].tolist(),
                                 [value, value])
        first_pv, first_pund = self.persist.call_args_list[:2]
        self.assertIs(first_pv.args[0], workflow.PV_BASE_PARAMS)
        self.assertIs(first_pund.args[0], workflow.PUND_BASE_PARAMS)
        self.assertEqual(first_pv.args[1:], (accepted_by_reader["PV"], workflow.__file__, "PV_BASE_PARAMS"))
        self.assertEqual(first_pund.args[1:], (accepted_by_reader["PUND"], workflow.__file__, "PUND_BASE_PARAMS"))

    def test_failure_and_interrupt_save_partial_status_without_running_next_points(self):
        for exception, status in ((RuntimeError("injected acquisition failure"), "failed"),
                                  (KeyboardInterrupt(), "interrupted")):
            with self.subTest(exception=type(exception).__name__), tempfile.TemporaryDirectory() as directory:
                with mock.patch.object(workflow.retentionPV, "run_test", side_effect=self.success) as pv_run, \
                        mock.patch.object(workflow.retentionPUND, "run_test", side_effect=exception) as pund_run:
                    with self.assertRaises(type(exception)):
                        workflow.run_map(**self.run_options(directory, vp_values=[4, 5]))
                    pv_run.assert_called_once()
                    pund_run.assert_called_once()
                saved = self.summary(directory)
                self.assertEqual(saved["status"].tolist(), ["ok", status, "planned", "planned"])
                self.assertIn(type(exception).__name__, saved.loc[1, "error"])
                self.assertTrue(pd.notna(saved.loc[1, "end_time"]))
                self.assertTrue(pd.isna(saved.loc[2, "start_time"]))
                self.assertEqual(saved.loc[1, "requested_Irange1"], 1e-4)
                self.assertTrue(pd.isna(saved.loc[1, "applied_Irange1"]))
                self.assertEqual(saved.loc[0, "applied_Irange1"], 1e-4)

    def test_optional_continue_on_error_preserves_failure_and_later_results(self):
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(workflow, "STOP_ON_ERROR", False), \
                mock.patch.object(workflow.retentionPV, "run_test", side_effect=RuntimeError("bad PV")) as pv_run, \
                mock.patch.object(workflow.retentionPUND, "run_test", side_effect=self.success) as pund_run:
            result = workflow.run_map(**self.run_options(directory))
            self.assertEqual(result["status"].tolist(), ["failed", "ok"])
            self.assertEqual(self.summary(directory)["status"].tolist(), ["failed", "ok"])
            pv_run.assert_called_once()
            pund_run.assert_called_once()

    def test_linked_delays_preserve_order_duplicates_and_equal_values(self):
        points = self.plan(vp_values=[5, -5], pv_delays=[0.2], pund_delay_mode='linked',
                           pund_delays=[0.1, 0, 0.1], pund_preset_delays=[], pund_intervals=[])
        self.assertEqual([p['test'] for p in points], ['PV', 'PUND', 'PUND', 'PUND'] * 2)
        for block in (points[:4], points[4:]):
            self.assertEqual([(p['parameters']['preset_delay'], p['parameters']['delay_time'])
                              for p in block[1:]], [(0.1, 0.1), (0, 0), (0.1, 0.1)])
            self.assertEqual([p['timing_case_index'] for p in block[1:]], [1, 2, 3])
            self.assertTrue(all(p['timing_mode'] == 'linked' for p in block[1:]))
            self.assertEqual(block[0]['timing_mode'], 'independent')

    def test_pairs_are_exact_rows_not_zipped_or_crossed(self):
        pairs = [(10, 0.001), (0.001, 10), (0, 0), (10, 0.001)]
        before = deepcopy(pairs)
        points = self.plan(run_pv=False, pund_delay_mode='pairs', pund_delay_pairs=pairs)
        self.assertEqual([(p['parameters']['preset_delay'], p['parameters']['delay_time'])
                          for p in points], pairs)
        self.assertEqual([len(p['stages']) for p in points], [2, 5, 1, 2])
        self.assertEqual(pairs, before)

    def test_inactive_file_settings_are_ignored(self):
        linked = workflow.build_pund_timings('linked', delays=[0, 0.5],
                                             pairs='unused', preset_delays=[-1], intervals=None)
        self.assertEqual(linked, [dict(preset_delay=0., delay_time=0.),
                                  dict(preset_delay=0.5, delay_time=0.5)])
        points = self.plan(run_pund=False, pund_delay_mode='unused', pund_delays=[-1])
        self.assertEqual([p['test'] for p in points], ['PV'])

    def test_invalid_active_modes_and_conflicts_fail_before_reserving_files(self):
        cases = [
            dict(pund_delay_mode='typo'), dict(pund_delays=[]), dict(pund_delays=[-1]),
            dict(pund_delays=[float('nan')]), dict(pund_delays=[True]),
            dict(pund_delays='0.1'), dict(pund_delay_pairs=[]),
            dict(pund_delay_pairs=[(1,)]), dict(pund_delay_pairs=[(1, 2, 3)]),
            dict(pund_delay_pairs=['12']), dict(pund_delay_pairs=[(0, float('inf'))]),
            dict(pund_delay_mode='linked', pund_intervals=[1]),
            dict(pund_delays=[1], pund_delay_pairs=[(1, 1)]),
        ]
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(workflow.retentionPUND, 'run_test') as acquire, \
                mock.patch.object(workflow, 'reserve_summary_stem') as reserve:
            for case in cases:
                with self.subTest(case=case), self.assertRaises((ValueError, TypeError)):
                    workflow.run_map(run_pv=False, run_pund=True, vp_values=[4],
                                     save_root=directory, preview_only=False, **case)
            acquire.assert_not_called()
            reserve.assert_not_called()

    def test_each_mode_passes_exact_delays_and_saves_mode_and_case_index(self):
        cases = [
            (dict(pund_delays=[0, .5]), 'linked', [(0, 0), (.5, .5)]),
            (dict(pund_delay_pairs=[(1, .001), (0, .5)]), 'pairs', [(1, .001), (0, .5)]),
            (dict(pund_preset_delays=[1, 0], pund_intervals=[.1, 0]), 'grid',
             [(1, .1), (1, 0), (0, .1), (0, 0)]),
        ]
        for overrides, mode, expected in cases:
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as directory, \
                    mock.patch.object(workflow.retentionPUND, 'run_test', side_effect=self.success) as acquire:
                result = workflow.run_map(vp_values=[4], run_pv=False, run_pund=True, auto_range=False,
                                          preview_only=False, save_root=directory, **overrides)
                actual = [c.kwargs['params_override'] for c in acquire.call_args_list]
                self.assertEqual([(p['preset_delay'], p['delay_time']) for p in actual], expected)
                saved = self.summary(directory)
                self.assertEqual(saved.timing_mode.tolist(), [mode] * len(expected))
                self.assertEqual(saved.timing_case_index.tolist(), list(range(1, len(expected) + 1)))
                self.assertEqual(result.status.tolist(), ['ok'] * len(expected))

    def test_file_default_linked_uses_one_list_and_keeps_pv_independent(self):
        with tempfile.TemporaryDirectory() as directory, \
                mock.patch.object(workflow, 'PUND_DELAY_MODE', 'linked'), \
                mock.patch.object(workflow, 'PUND_DELAY_VALUES_S', [.001, 1., 10.]), \
                mock.patch.object(workflow, 'PUND_PRESET_DELAY_VALUES_S', [-1]), \
                mock.patch.object(workflow, 'PUND_INTERVAL_VALUES_S', []), \
                mock.patch.object(workflow.retentionPV, 'preview_waveform'), \
                mock.patch.object(workflow.retentionPUND, 'preview_waveform'), \
                mock.patch.object(workflow.plt, 'show'), \
                mock.patch.object(workflow, 'reserve_summary_stem') as reserve:
            rows = workflow.run_map(vp_values=[5], pv_delays=[0, .2], run_pv=True, run_pund=True,
                                    auto_range=False, preview_only=True, save_root=directory)
            self.assertEqual(rows.test.tolist(), ['PV'] * 2 + ['PUND'] * 3)
            self.assertEqual(rows.preset_to_read_requested_s.tolist(), [0, .2, .001, 1., 10.])
            self.assertEqual(rows.pund_interval_requested_s.iloc[2:].tolist(), [.001, 1., 10.])
            reserve.assert_not_called()
            self.assertEqual(list(Path(directory).iterdir()), [])

    def test_linked_threshold_preserves_existing_split_execution(self):
        points = self.plan(run_pv=False, pund_delay_mode='linked', pund_delays=[0, .499, .5, 10])
        self.assertEqual([len(p['stages']) for p in points], [1, 1, 5, 5])
        self.assertEqual([s['delay_before_s'] for s in points[2]['stages']], [0, .5, .5, .5, .5])

    def test_new_modes_keep_reader_defaults_unchanged(self):
        before = deepcopy((workflow.retentionPUND.params, workflow.PUND_BASE_PARAMS,
                           workflow.PUND_DELAY_VALUES_S, workflow.PUND_DELAY_PAIRS_S))
        self.plan(pund_delay_mode='linked', pund_delays=[0, .5])
        self.plan(pund_delay_mode='pairs', pund_delay_pairs=[(1, .001)])
        self.assertEqual(before, (workflow.retentionPUND.params, workflow.PUND_BASE_PARAMS,
                                  workflow.PUND_DELAY_VALUES_S, workflow.PUND_DELAY_PAIRS_S))


if __name__ == "__main__":
    unittest.main()
