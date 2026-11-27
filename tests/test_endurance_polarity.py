"""Signed readback regression checks, using synthetic data and a dry-run session."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock
from contextlib import redirect_stdout
import io
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from measurements.pmu.fe_cap import endurance, PV2, PUND_tri
from keithley4200.tools.dry_run import DryRunSession
from keithley4200.pmu.data_processing import remanent_polarization
from keithley4200.analysis.fecap import integrate_loop_from_zero


class SignedReadbackTests(unittest.TestCase):
    def test_pv2_mirrored_loop_has_mirrored_polarization_and_symmetric_remanence(self):
        # Asymmetric charging exposes the old negative-first centering error.
        v = np.array([0., 1., 2., 1., 0., -1., -2., -1., 0.])
        current = np.array([1., 2., 4., 2., -1., -3., -4., -2., 1.]) * 1e-6
        for offset in (0., 0.3):
            p = {**PV2.params, 'Vp': 2., 'offset': offset}
            forward = integrate_loop_from_zero(np.arange(9)*1e-6, v+offset, current, 1e-5, parameters=p)
            reverse = integrate_loop_from_zero(np.arange(9)*1e-6, -v+offset, -current, 1e-5,
                                       parameters={**p, 'Vp': -2.})
            np.testing.assert_allclose(reverse.Polarization, -forward.Polarization, atol=1e-12)
            self.assertAlmostEqual(float(forward.Polarization.iloc[4] + forward.Polarization.iloc[-1]), 0.)
            self.assertAlmostEqual(float(reverse.Polarization.iloc[4] + reverse.Polarization.iloc[-1]), 0.)
            np.testing.assert_array_equal(reverse.Voltage, -v+offset)
            np.testing.assert_array_equal(reverse.Current, -current)
            if offset == 0:
                a = remanent_polarization(forward.Voltage, forward.Polarization)
                b = remanent_polarization(reverse.Voltage, reverse.Polarization)
                np.testing.assert_allclose(b, [-a[1], -a[0]])

    def test_standalone_and_endurance_readback_waveforms_reverse(self):
        for defaults, builder, standalone in (
            (endurance.params_pv2, endurance.make_pv2_seq_configs, PV2.make_pv2_seq_configs),
            (endurance.params_pund, endurance.make_pund_seq_configs, PUND_tri.make_pund_seq_configs),
        ):
            for delay in (0, 1e-3):
                p = {**defaults, 'Vp': 6., 'offset': 0., 'delay_time': delay}
                f = builder(parameters=p, channels=(2, 1))
                r = builder(parameters={**p, 'Vp': -6.}, channels=(2, 1))
                self.assertEqual(r, standalone(parameters={**p, 'Vp': -6.}, channels=(2, 1)))
                for index in (1, 2):
                    np.testing.assert_allclose(r[2][0][index], -np.array(f[2][0][index]))
                self.assertEqual(r[2][0][3:], f[2][0][3:])

    def test_pund_existing_differential_integration_preserves_polarity(self):
        p = {**PUND_tri.params, 'Vp': 6., 'offset': 0., 'delay_time': 0.}
        cfg = PUND_tri.make_pund_seq_configs(parameters=p)[1][0]
        voltage, current, time = [], [], []
        elapsed, edge = 0., 0
        currents = [1, 2, 5, 4, 1, .5, -6, -5, -1, -.5]
        for start, stop, duration, mode in zip(*cfg[1:5]):
            if mode:
                voltage.extend(np.linspace(start, stop, 5))
                current.extend([currents[edge]*1e-6]*5)
                time.extend(elapsed+np.linspace(0, duration, 5))
                edge += 1
            elapsed += duration
        first = pd.DataFrame({'Voltage 1': voltage, 'Current 1': current, 'Timestamp 1': time})
        second = pd.DataFrame({'Voltage 2': np.zeros(len(time)), 'Current 2': -np.array(current), 'Timestamp 2': time})
        a = PUND_tri.analyze_pund_triangle_diff(first, second, parameters=p)['pund_diff']
        first[['Voltage 1', 'Current 1']] *= -1
        second['Current 2'] *= -1
        b = PUND_tri.analyze_pund_triangle_diff(first, second, parameters={**p, 'Vp': -6.})['pund_diff']
        for column in ('Voltage', 'DiffCurrent', 'DiffCurrentI1', 'Charge', 'ChargeI1', 'Polarization', 'PolarizationI1'):
            np.testing.assert_allclose(b[column], -a[column])
        self.assertEqual(list(b.Segment), list(a.Segment))
        self.assertLess(b[b.Segment == 'P-U'].Voltage.min(), 0)
        self.assertGreater(b[b.Segment == 'N-D'].Voltage.max(), 0)

    def test_negative_readbacks_complete_and_save_physical_pr(self):
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()), \
                mock.patch.object(endurance, 'PMUSession', DryRunSession):
            result = endurance.run_test(pv2_params_override={'Vp': -6}, pund_params_override={'Vp': -6},
                cycle_targets=[1], save_dir=tmp, preview_only=False, auto_range_readback=False)
            self.assertEqual(list(result['summary'].status), ['ok']*3)
            reads = result['summary'][result['summary'].stage != 'cycle']
            self.assertTrue(np.isfinite(reads[['Pr_positive_uC_cm2','Pr_negative_uC_cm2']].to_numpy()).all())
            loop = pd.read_excel(result['readback_paths'][1], sheet_name='PUND_Diff')
            actual = result['summary'].iloc[2]
            for segment, column, index in [('N-D','Pr_positive_uC_cm2',0), ('P-U','Pr_negative_uC_cm2',1)]:
                part = loop[(loop.Segment == segment) & (loop.Branch == 'return')]
                expected = remanent_polarization(part.Voltage, part.Polarization, zero_endpoint=True)[index]
                self.assertTrue(np.isfinite(expected))
                self.assertAlmostEqual(actual[column], expected)
            params = pd.read_excel(result['readback_paths'][0], sheet_name='Parameters')
            saved_vp = params[(params.section == 'PV2') & (params.name == 'Vp')].value.iloc[0]
            self.assertEqual(float(saved_vp), -6.)


if __name__ == '__main__':
    unittest.main()
