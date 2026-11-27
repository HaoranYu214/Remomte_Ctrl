# Copyright (c) 2026 ssme / Haoran Yu.
"""Offline workflow checks: no instrument connections or source-default writes."""
from contextlib import ExitStack, redirect_stdout
from copy import deepcopy
import importlib
import io
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT / "src", ROOT):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd
from measurements.workflows import FEcap_history as workflow


class HistoryWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.modules = {name: importlib.import_module(path)
                        for name, path in workflow.MODULE_PATHS.items()}
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        # Test fixtures must not depend on the user's current device/run settings.
        self.stack.enter_context(mock.patch.multiple(
            workflow, SETTLE_TIME_S=0, READ_VP=4.0,
            SEGARB_OPTIONS=dict(workflow.SEGARB_OPTIONS, LOAD_RESISTANCE=1e3),
            PV2_READ=dict(workflow.PV2_READ, Vp=4.0),
            PUND_READ=dict(workflow.PUND_READ, Vp=4.0),
            ELECTRODE_SHAPE="square", WIDTH_UM=20.0,
            BASELINE_READS=2, CONTROL_EXTRA_READS=4,
            AMPLITUDES_V=[4.5, 5.0, 5.5],
            CYCLE_PARAMS=dict(workflow.CYCLE_PARAMS, rise_time=25e-6, delay_time=0.0),
            IV_PATHS=[("bipolar_3V", [0, 3, 0, -3, 0]),
                      ("bipolar_4V", [0, 4, 0, -4, 0]),
                      ("bipolar_5V", [0, 5, 0, -5, 0])]))
        self.stack.enter_context(redirect_stdout(io.StringIO()))

    def mock_acquisition(self, fail_at=None, range_change_at=None):
        calls = []

        def acquire(**kwargs):
            calls.append(deepcopy(kwargs))
            if fail_at == len(calls):
                raise ValueError("simulated acquisition failure")
            params = kwargs.get("params_override", {})
            ranges = {k: params[k] for k in ("Irange1", "Irange2") if k in params}
            if range_change_at == len(calls):
                ranges["Irange2"] *= 10
            return {"output_path": Path(kwargs["save_dir"]) / "measurement.xlsx",
                    "params": params, "accepted_current_ranges": ranges}

        for module in self.modules.values():
            self.stack.enter_context(mock.patch.object(module, "run_test", side_effect=acquire))
        return calls

    def test_amplitude_returns_use_original_reference(self):
        plan = workflow.build_plan("amplitude_return")
        reads = [call for call in plan if "return_after" in call["stage"]]
        self.assertEqual(len(reads), 2 * len(workflow.AMPLITUDES_V))
        for call in reads:
            p = call["kwargs"]["params_override"]
            self.assertEqual((p["Vp"], p["rise_time"], p["delay_time"]), (4.0, 250e-6, 1e-3))
            self.assertEqual(call["kwargs"]["segarb_options"], workflow.SEGARB_OPTIONS)
        plan[0]["kwargs"]["params_override"]["Vp"] = 99
        plan[0]["kwargs"]["segarb_options"]["LOAD_RESISTANCE"] = 9
        next_plan = workflow.build_plan("amplitude_return")
        self.assertEqual(next_plan[0]["kwargs"]["params_override"]["Vp"], 4.0)
        self.assertEqual(next_plan[0]["kwargs"]["segarb_options"]["LOAD_RESISTANCE"], 1e3)

    def test_amplitudes_allow_equal_lower_and_repeated_values_in_order(self):
        for reference, amplitudes in (
            (4.5, [4.5, 5.0, 5.5, 6, 6.5, 7]),
            (4.0, [3.0, 4.0, 5.0, 4.0]),
        ):
            with self.subTest(reference=reference, amplitudes=amplitudes), mock.patch.multiple(
                workflow, READ_VP=reference, AMPLITUDES_V=amplitudes,
                PV2_READ=dict(workflow.PV2_READ, Vp=reference),
                PUND_READ=dict(workflow.PUND_READ, Vp=reference),
            ):
                plan = workflow.build_plan("amplitude_return")
                exposures = [c for c in plan if c["stage"].split("_", 1)[1].startswith("exposure_")]
                self.assertEqual(
                    [c["kwargs"]["params_override"]["Vp"] for c in exposures],
                    [v for v in amplitudes for _ in range(2)],
                )
                returns = [c for c in plan if "return_after_exposure" in c["stage"]]
                self.assertEqual(len(returns), 2 * len(amplitudes))
                self.assertTrue(all(c["kwargs"]["params_override"]["Vp"] == reference
                                    for c in returns))

    def test_invalid_amplitudes_fail_before_acquisition_or_output(self):
        calls = self.mock_acquisition()
        with tempfile.TemporaryDirectory() as folder:
            for amplitudes in ([], [0], [-1], [float("nan")], [float("inf")]):
                with self.subTest(amplitudes=amplitudes), mock.patch.object(
                    workflow, "AMPLITUDES_V", amplitudes
                ), self.assertRaisesRegex(ValueError, "finite positive voltages"):
                    workflow.run_workflow(protocol="amplitude_return", preview_only=False,
                        modules=self.modules, save_dir=Path(folder) / "device")
            self.assertEqual(calls, [])
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_geometry_recomputed_and_passed_to_every_measurement(self):
        for shape, dimensions, expected in (
            ("square", {"WIDTH_UM": 30}, 9e-6),
            ("circle", {"RADIUS_UM": 15}, math.pi * 225e-8),
            ("rectangle", {"WIDTH_UM": 10, "HEIGHT_UM": 20}, 2e-6),
        ):
            with mock.patch.multiple(workflow, ELECTRODE_SHAPE=shape, **dimensions):
                for protocol in ("read_control", "amplitude_return", "endurance_return", "iv_return"):
                    for call in workflow.build_plan(protocol):
                        args = call["kwargs"]
                        if call["module"] == "endurance":
                            areas = [args[k]["area_cm2"] for k in
                                     ("pv2_params_override", "pund_params_override")]
                        elif call["module"] == "IV":
                            areas = [args["device_area_cm2"]]
                        else:
                            areas = [args["params_override"]["area_cm2"]]
                        for area in areas:
                            self.assertAlmostEqual(area, expected, places=13)

    def test_endurance_stress_and_read_timing_are_independent(self):
        plan = workflow.build_plan("endurance_return")
        call = next(c for c in plan if c["module"] == "endurance")
        args = call["kwargs"]
        self.assertEqual(args["cycle_params_override"]["rise_time"], 25e-6)
        self.assertEqual(args["pv2_params_override"], plan[0]["kwargs"]["params_override"])
        self.assertEqual(args["pund_params_override"], plan[1]["kwargs"]["params_override"])
        self.assertEqual(self.modules["endurance"].build_cycle_schedule([1, 10, 100]),
                         [(1, 1), (10, 9), (100, 90)])

    def test_iv_is_followed_by_both_reference_reads(self):
        plan = workflow.build_plan("iv_return")
        for i, call in enumerate(plan):
            if call["module"] == "IV":
                self.assertEqual([p["module"] for p in plan[i+1:i+3]], ["PV2", "PUND_tri"])
                self.assertTrue(all("return_after_iv" in p["stage"] for p in plan[i+1:i+3]))

    def test_all_protocol_previews_use_real_leaf_code_without_visa_or_files(self):
        for name, module in self.modules.items():
            attr = "SMUSession" if name == "IV" else "PMUSession"
            self.stack.enter_context(mock.patch.object(module, attr,
                side_effect=AssertionError("Preview attempted to open VISA")))
        with tempfile.TemporaryDirectory() as folder, mock.patch("matplotlib.pyplot.show"):
            for protocol in ("read_control", "amplitude_return", "endurance_return", "iv_return"):
                result = workflow.run_workflow(protocol=protocol, preview_only=True,
                    modules=self.modules, save_dir=Path(folder) / "device")
                self.assertIsNone(result["output_path"])
                plt.close("all")
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_acquisition_has_explicit_arguments_and_checkpoints(self):
        calls = self.mock_acquisition()
        with tempfile.TemporaryDirectory() as folder:
            result = workflow.run_workflow(protocol="iv_return", preview_only=False,
                                            modules=self.modules, save_dir=Path(folder) / "device")
            self.assertEqual(len(calls), 13)
            self.assertTrue(all(c["preview_only"] is False for c in calls))
            self.assertTrue(all(Path(c["save_dir"]) == result["run_dir"] for c in calls))
            log = pd.read_csv(result["output_path"])
            self.assertEqual(log.iloc[0]["shape"], workflow.ELECTRODE_SHAPE)
            self.assertEqual(result["output_path"].parent, Path(folder))
            self.assertEqual(len(log[log.event == "finished"]), len(calls))
            self.assertEqual(list(result["run_dir"].iterdir()), [])
            self.assertTrue(all(row["status"] == "ok" for row in result["rows"]))
            self.assertEqual(result["status"], "complete")

    def test_error_stops_before_next_call_and_saves_error(self):
        calls = self.mock_acquisition(fail_at=2)
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaisesRegex(ValueError, "simulated"):
                workflow.run_workflow(protocol="amplitude_return", preview_only=False,
                                      modules=self.modules, save_dir=Path(folder) / "device")
            rows = pd.read_csv(Path(folder) / "measurement_log.csv").query("event == 'finished'")
            self.assertEqual(len(calls), 2)
            self.assertEqual(rows.iloc[-1]["status"], "failed")

    def test_changed_range_continues_and_seeds_only_same_test(self):
        before = deepcopy((workflow.PV2_READ, workflow.PUND_READ))
        calls = self.mock_acquisition(range_change_at=1)
        with tempfile.TemporaryDirectory() as folder:
            result = workflow.run_workflow(protocol="read_control", preview_only=False,
                                           modules=self.modules, save_dir=Path(folder) / "device")
            self.assertEqual(result["status"], "complete")
            self.assertEqual(len(calls), 12)
            self.assertEqual(calls[2]["params_override"]["Irange2"],
                             calls[0]["params_override"]["Irange2"] * 10)
            self.assertEqual(calls[1]["params_override"]["Irange2"], workflow.PUND_READ["Irange2"])
            rows = pd.read_csv(result["output_path"]).query("event == 'finished'")
            self.assertEqual(rows.iloc[0]["status"], "ok_range_changed")
            requested = json.loads(rows.iloc[2]["requested"])
            self.assertEqual(requested["params_override"]["Irange2"],
                             calls[2]["params_override"]["Irange2"])
            self.assertTrue(rows.iloc[0]["output_path"].endswith("measurement.xlsx"))
        self.assertEqual((workflow.PV2_READ, workflow.PUND_READ), before)

    def test_endurance_inherits_and_returns_separate_readback_ranges(self):
        calls = self.mock_acquisition(range_change_at=1)

        def endurance_read(**kwargs):
            calls.append(deepcopy(kwargs))
            return {"accepted_current_ranges": {
                "PV2": {"Irange1": 1e-4, "Irange2": 1e-6},
                "PUND_tri": {"Irange1": 1e-5, "Irange2": 1e-7}}}

        self.modules["endurance"].run_test.side_effect = endurance_read
        with tempfile.TemporaryDirectory() as folder:
            workflow.run_workflow(protocol="endurance_return", preview_only=False,
                                  modules=self.modules, save_dir=Path(folder) / "device")
        self.assertTrue(calls[4]["auto_range_readback"])
        self.assertEqual(calls[4]["pv2_params_override"]["Irange2"],
                         calls[0]["params_override"]["Irange2"] * 10)
        self.assertEqual(calls[5]["params_override"]["Irange2"], 1e-6)
        self.assertEqual(calls[6]["params_override"]["Irange2"], 1e-7)

    def test_accepted_ranges_do_not_leak_to_next_invocation(self):
        calls = self.mock_acquisition(range_change_at=1)
        with tempfile.TemporaryDirectory() as folder:
            for _ in range(2):
                workflow.run_workflow(protocol="read_control", preview_only=False,
                                      modules=self.modules, save_dir=Path(folder) / "device")
        self.assertEqual(calls[0]["params_override"]["Irange2"],
                         calls[12]["params_override"]["Irange2"])

    def test_invalid_late_stage_rejected_before_baseline(self):
        calls = self.mock_acquisition()
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(
                workflow, "CYCLE_TARGETS", [10, 1]):
            with self.assertRaisesRegex(ValueError, "increasing"):
                workflow.run_workflow(protocol="endurance_return", preview_only=False,
                                      modules=self.modules, save_dir=Path(folder) / "device")
            self.assertEqual(calls, [])
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_repeated_invocations_append_log_in_same_device_directory(self):
        self.mock_acquisition()
        with tempfile.TemporaryDirectory() as folder:
            results = [workflow.run_workflow(protocol="read_control", preview_only=False,
                                            modules=self.modules, save_dir=Path(folder) / "device") for _ in range(2)]
            self.assertEqual(results[0]["run_dir"], results[1]["run_dir"])
            log = pd.read_csv(results[0]["output_path"])
            self.assertEqual(log.run_id.nunique(), 2)
            self.assertEqual(len(log[log.event == "finished"]), 24)
            self.assertEqual(results[0]["output_path"].read_bytes().count(b"\xef\xbb\xbf"), 1)

    def test_batch_devices_share_log_and_existing_data_are_not_overwritten(self):
        from keithley4200.output import reserve_output_stem

        def acquire(**kwargs):
            path = Path(str(reserve_output_stem(kwargs["save_dir"], "measurement")) + ".xlsx")
            path.write_text("saved test data", encoding="utf-8")
            return {"output_path": path}

        for module in self.modules.values():
            self.stack.enter_context(mock.patch.object(module, "run_test", side_effect=acquire))
        with tempfile.TemporaryDirectory() as folder:
            first = Path(folder) / "A-R15-1"
            first.mkdir()
            existing = first / "measurement_r001.xlsx"
            existing.write_text("original data", encoding="utf-8")
            for device in ("A-R15-1", "A-R15-2"):
                workflow.run_workflow(protocol="read_control", preview_only=False,
                                      modules=self.modules, save_dir=Path(folder) / device)
            log = pd.read_csv(Path(folder) / "measurement_log.csv")
            self.assertEqual(set(log.device), {"A-R15-1", "A-R15-2"})
            self.assertEqual(existing.read_text(encoding="utf-8"), "original data")
            self.assertEqual(len(list(first.glob("*.xlsx"))), 13)
            for device in ("A-R15-1", "A-R15-2"):
                directories = [p.name for p in (Path(folder) / device).iterdir() if p.is_dir()]
                self.assertEqual(directories, [".reservations"])

    def test_invalid_geometry_and_device_names_rejected(self):
        for changes in (dict(ELECTRODE_SHAPE="invalid"), dict(WIDTH_UM=-1),
                        dict(DEVICE="../other"), dict(DEVICE=".."), dict(DEVICE="C:\\other")):
            with mock.patch.multiple(workflow, **changes), self.assertRaises(ValueError):
                workflow.build_plan()


if __name__ == "__main__":
    unittest.main()
