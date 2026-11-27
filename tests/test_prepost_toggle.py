"""Verify zero-amplitude conditioning without changing acquisition boundaries."""
from contextlib import redirect_stdout
from copy import deepcopy
import io
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src"), str(ROOT)]

from measurements.pmu.fe_cap import PV2, PUND_tri, endurance
from measurements.pmu.fe_cap import pv_and_pund
from keithley4200.tools.dry_run import DryRunState
from keithley4200.pmu.pmu_tests import execute_segARB_test
from keithley4200.pmu.data_processing import read_both_channels
from keithley4200.measurement_parameters import merge_parameters


class PrepostToggleTests(unittest.TestCase):
    def test_zero_delay_omits_waits_without_changing_measured_data(self):
        for module, builder, analyze in (
            (PV2, PV2.make_pv2_seq_configs, PV2.analyze_pv2),
            (PUND_tri, PUND_tri.make_pund_seq_configs, PUND_tri.analyze_pund_triangle_diff),
        ):
            results = []
            for delay in (1e-3, 0.):
                parameters = dict(module.params, Vp=4., delay_time=delay)
                configs = builder(parameters=parameters)
                cfg = configs[1][0]
                self.assertTrue(all(t > 0 for t in cfg[3]))
                self.assertTrue(all(abs(a-b) < 1e-12 for a,b in zip(cfg[2][:-1],cfg[1][1:])))
                self.assertEqual(cfg[3:], configs[2][0][3:])
                # Identical synthetic measured points; unmeasured waits cannot change analysis.
                import numpy as np
                import pandas as pd
                v = np.concatenate([np.linspace(a,b,30) for a,b,m in zip(cfg[1],cfg[2],cfg[4]) if m])
                first = pd.DataFrame({'Voltage 1':v,'Current 1':v*1e-7,'Timestamp 1':np.arange(len(v))*1e-6})
                second = pd.DataFrame({'Voltage 2':np.zeros(len(v)),'Current 2':-v*1e-7,'Timestamp 2':first['Timestamp 1']})
                result = analyze(first,second,parameters=parameters)
                results.append(result['pund_diff'] if module is PUND_tri else result['i2_loops'])
                endurance_builder = endurance.make_pund_seq_configs if module is PUND_tri else endurance.make_pv2_seq_configs
                self.assertEqual(configs, endurance_builder(parameters=parameters))
                with tempfile.TemporaryDirectory() as tmp:
                    module.preview_waveform(Path(tmp)/'preview.png',parameters=parameters,show=False)
            pd.testing.assert_frame_equal(*results)
            for bad in (-1e-3, float('nan'), float('inf')):
                with self.assertRaisesRegex(ValueError, 'delay_time'):
                    builder(parameters=dict(module.params,delay_time=bad))

    def test_only_preset_peak_changes_including_nonzero_offset(self):
        for module, defaults, builder in (
            (PV2, PV2.params, PV2.make_pv2_seq_configs),
            (PUND_tri, PUND_tri.params, PUND_tri.make_pund_seq_configs),
            (endurance, endurance.params_pv2, endurance.make_pv2_seq_configs),
            (endurance, endurance.params_pund, endurance.make_pund_seq_configs),
        ):
            for offset in (0.0, 0.2):
                with self.subTest(module=module.__name__, builder=builder.__name__, offset=offset):
                    parameters = merge_parameters(defaults, {"offset": offset, "enable_prepost": True})
                    enabled = builder(parameters=parameters, channels=(2, 1))
                    disabled = builder(parameters={**parameters, "enable_prepost": False}, channels=(2, 1))
                    expected = deepcopy(enabled)
                    expected[2][0][1][3] = offset
                    expected[2][0][2][2] = offset
                    self.assertEqual(disabled, expected)
                    legacy = {key: value for key, value in parameters.items() if key != "enable_prepost"}
                    self.assertEqual(builder(parameters=legacy, channels=(2, 1)), enabled)
                    with self.assertRaisesRegex(ValueError, "enable_prepost"):
                        builder(parameters={**parameters, "enable_prepost": "False"})

    def test_endurance_preview_and_fixed_readback_match_auto_range_waveforms(self):
        for defaults, local, leaf in (
            (endurance.params_pv2, endurance.make_pv2_seq_configs, PV2.make_pv2_seq_configs),
            (endurance.params_pund, endurance.make_pund_seq_configs, PUND_tri.make_pund_seq_configs),
        ):
            parameters = {**defaults, "enable_prepost": False}
            self.assertEqual(local(parameters=parameters), leaf(parameters=parameters))

    def test_disabled_preset_keeps_sample_counts_and_analysis_branches(self):
        for module, builder, analyze in (
            (PV2, PV2.make_pv2_seq_configs, PV2.analyze_pv2),
            (PUND_tri, PUND_tri.make_pund_seq_configs, PUND_tri.analyze_pund_triangle_diff),
        ):
            lengths = []
            for enabled in (True, False):
                parameters = {**module.params, "enable_prepost": enabled}
                with self.subTest(module=module.__name__, enabled=enabled), redirect_stdout(io.StringIO()):
                    state = DryRunState()
                    execute_segARB_test(state.query_response, [1, 2], builder(parameters=parameters))
                    frames = read_both_channels(state.query_response, 1, 2)
                    data = analyze(*frames, channels=(1, 2), parameters=parameters)
                    lengths.append(tuple(len(frame) for frame in frames))
                    table = module.build_params_table(parameters=parameters)
                    self.assertEqual(table.loc[table.name == "enable_prepost", "value"].iloc[0], repr(enabled))
                    if module is PUND_tri:
                        self.assertEqual(set(data["pund_diff"].Segment), {"P-U", "N-D"})
                        self.assertEqual(set(data["pund_diff"].Branch), {"outbound", "return"})
                    else:
                        self.assertFalse(data["i2_delay"].empty)
                        self.assertFalse(data["i2_no_delay"].empty)
            self.assertEqual(lengths[0], lengths[1])

    def test_workflow_forwards_independent_overrides_to_preview_and_acquisition(self):
        modules = {name: SimpleNamespace(params=module.params,
                   run_test=mock.Mock(return_value={}), preview_waveform=mock.Mock())
                   for name, module in (("PV2", PV2), ("PUND_tri", PUND_tri))}
        pv_params, pund_params = {"enable_prepost": False}, {"enable_prepost": True}
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()), \
                mock.patch.object(pv_and_pund, "remember_current_ranges"):
            pv_and_pund.preview_pv_and_pund(pv2_params=pv_params, pund_params=pund_params,
                                          modules=modules, show=False)
            pv_and_pund.run_pv_and_pund(pv2_params=pv_params, pund_params=pund_params,
                                      modules=modules, settle_time_s=0,
                                      save_dirs={name: tmp for name in modules})
        for name, expected in (("PV2", False), ("PUND_tri", True)):
            self.assertEqual(modules[name].preview_waveform.call_args.kwargs["parameters"]["enable_prepost"], expected)
            self.assertEqual(modules[name].run_test.call_args.kwargs["params_override"]["enable_prepost"], expected)
        self.assertEqual(pv_params, {"enable_prepost": False})
        self.assertEqual(pund_params, {"enable_prepost": True})


if __name__ == "__main__":
    unittest.main()
