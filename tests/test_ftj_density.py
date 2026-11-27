"""Offline area conversion, workbook, plotting and interrupted-save checks."""
from contextlib import ExitStack, redirect_stdout
import importlib
import io
import math
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest import TestCase, mock

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from keithley4200.pmu.ftj_density import validate_area, with_current_density
from keithley4200.pmu import ftj_plotting, identical_results
from keithley4200.tools.dry_run import DryRunSession

NAMES = ('RV', 'RV_stepwise', 'PWM', 'MRD', 'ISPP_V1', 'ISPP_V2', 'Identical_V1', 'Identical_V2')


def small_settings(module):
    overrides = {'area_cm2': 2e-6}
    for key in module.params:
        if key.startswith('wait_after_'):
            overrides[key] = 0
        elif key in ('positive_repeat_count', 'negative_repeat_count', 'sequence_cycle_count',
                     'plan_repeat_count', 'repeat_count', 'cycles_per_level', 'scan_cycles'):
            overrides[key] = 1
        elif key in ('positive_steps', 'negative_steps'):
            overrides[key] = 2
    name = module.__name__.split('ftj_')[-1]
    if name.startswith('RV'):
        overrides.update(vp=1, write_level_step=1)
    elif name == 'PWM':
        overrides['width_multipliers'] = [1, 2]
    elif name == 'MRD':
        overrides['write_voltages'] = [.2]
    return overrides


class FtjDensityTests(TestCase):
    def test_signed_conversion_preserves_raw_and_recomputes_from_current(self):
        raw = pd.DataFrame({'Current 4': [-2e-8, 0, np.nan], 'CurrentI1': [1e-8, 0, np.nan],
                            'ReadCurrent': [3e-8, 0, np.nan], 'Resistance': [20, 30, 40]})
        original = raw.copy()
        result = with_current_density(raw, {'area_cm2': 2e-6})
        pd.testing.assert_frame_equal(raw, original)
        np.testing.assert_allclose(result['CurrentDensity 4 (A/cm^2)'], [-.01, 0, np.nan])
        np.testing.assert_allclose(result.CurrentDensityI1_A_cm2, [.005, 0, np.nan])
        np.testing.assert_allclose(result.ReadCurrentDensity_A_cm2, [.015, 0, np.nan])
        pd.testing.assert_frame_equal(result, with_current_density(result, {'area_cm2': 2e-6}))
        np.testing.assert_allclose(with_current_density(result, {'area_cm2': 1e-6})['CurrentDensity 4 (A/cm^2)'], [-.02, 0, np.nan])
        pd.testing.assert_series_equal(result.Resistance, raw.Resistance)

    def test_default_diameter_and_invalid_area_before_hardware(self):
        for value in (None, 0, -1, math.inf, math.nan, True, 'bad'):
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_area({'area_cm2': value})
        for name in NAMES:
            module = importlib.import_module('measurements.pmu.ftj.ftj_' + name)
            with self.subTest(name=name), mock.patch.object(module, 'PMUSession') as session:
                with self.assertRaisesRegex(ValueError, 'area_cm2'):
                    module.run_test({'area_cm2': 0}, preview_only=False)
                session.assert_not_called()

    def test_all_entries_save_area_raw_current_and_density(self):
        for name in NAMES:
            module = importlib.import_module('measurements.pmu.ftj.ftj_' + name)
            with self.subTest(name=name), tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
                stack.enter_context(redirect_stdout(io.StringIO()))
                stack.enter_context(mock.patch.object(module, 'PMUSession', DryRunSession))
                stack.enter_context(mock.patch('keithley4200.parameter_defaults.write_current_range_defaults'))
                result = module.run_test(small_settings(module), channels=(3, 4), save_dir=tmp, preview_only=False)
                sheets = pd.read_excel(result['output_path'], sheet_name=None)
                metadata = sheets['Parameters'].set_index('name')['value']
                self.assertAlmostEqual(float(metadata['area_cm2']), 2e-6)
                checked = 0
                for sheet, table in sheets.items():
                    for current, density in [('Current 3', 'CurrentDensity 3 (A/cm^2)'),
                                             ('Current 4', 'CurrentDensity 4 (A/cm^2)'),
                                             ('CurrentI1', 'CurrentDensityI1_A_cm2'),
                                             ('CurrentI2', 'CurrentDensityI2_A_cm2'),
                                             ('ReadCurrent', 'ReadCurrentDensity_A_cm2')]:
                        if current in table:
                            self.assertIn(density, table, sheet)
                            np.testing.assert_allclose(table[density], table[current] / 2e-6)
                            checked += 1
                self.assertGreaterEqual(checked, 2)

    def test_split_checkpoints_contain_density_before_shutdown_failure(self):
        from measurements.pmu.ftj import ftj_Identical_V2 as v2, ftj_RV_stepwise as rv3
        frames = (pd.DataFrame({'Voltage 3': [.2], 'Current 3': [1e-8], 'Timestamp 3': [0.]}),
                  pd.DataFrame({'Voltage 4': [0.], 'Current 4': [-1e-8], 'Timestamp 4': [0.]}))
        # Read mode and preset are given explicitly instead of relying on script defaults: empty reads appear after step empty_steps.
        extra = {v2: dict(read_mode='spot'), rv3: dict(read_mode='spot', enable_prepost=True)}
        for module, empty_steps in ((v2, 1), (rv3, 2)):
            with self.subTest(module=module.__name__), tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
                stack.enter_context(redirect_stdout(io.StringIO()))
                session = stack.enter_context(mock.patch.object(module, 'PMUSession'))
                session.return_value.__enter__.return_value = SimpleNamespace(query=mock.Mock(return_value='0'))
                stack.enter_context(mock.patch.object(v2, 'execute_segARB_test'))
                stack.enter_context(mock.patch.object(v2.time, 'sleep'))
                stack.enter_context(mock.patch.object(v2, 'read_both_channels', side_effect=[(None, None)]*empty_steps + [frames]))
                calls = 0
                def shutdown(*args):
                    nonlocal calls
                    calls += 1
                    if calls == empty_steps + 1:
                        raw = pd.read_excel(next(Path(tmp).glob('*.xlsx')), sheet_name='RawCombined')
                        self.assertAlmostEqual(raw['Current 4'].iloc[0], -1e-8)
                        self.assertAlmostEqual(raw['CurrentDensity 4 (A/cm^2)'].iloc[0], -.005)
                        raise RuntimeError('shutdown failed')
                stack.enter_context(mock.patch.object(v2, 'power_off_outputs', side_effect=shutdown))
                with self.assertRaisesRegex(RuntimeError, 'shutdown failed'):
                    module.run_test(dict(small_settings(module), **extra[module]), channels=(3, 4),
                                    save_dir=tmp, preview_only=False)
                raw = pd.read_excel(next(Path(tmp).glob('*.xlsx')), sheet_name='RawCombined')
                self.assertAlmostEqual(raw['CurrentDensity 4 (A/cm^2)'].iloc[0], -.005)

    def test_rv_and_pwm_plot_actual_density_with_remapped_channels(self):
        parameters = dict(area_cm2=2e-6, base_v=0, read_v=.2, write_dwell=1e-5)
        table = pd.DataFrame(dict(CurrentI1=[1e-8, 2e-8], CurrentI2=[-1e-8, -2e-8],
                                  CommandedWriteVoltage=[1, -1], WriteWidth_s=[1e-5, 1e-4],
                                  RepeatIndex=[1, 1], Polarity=['positive', 'positive'], WriteVoltage=[1, 1]))
        figures = []
        def finish(fig, path, *args):
            figures.append(fig)
            return Path(path)
        try:
            with mock.patch.object(ftj_plotting, '_finish', side_effect=finish):
                ftj_plotting.save_rv_plots(table, 'rv', parameters, {'ch1_prepost_config': (None, None, [-1])}, channels=(3, 4))
                ftj_plotting.save_pwm_plots(table, 'pwm', parameters, channels=(3, 4))
            self.assertEqual(len(figures), 4)
            for fig in figures:
                self.assertIn('A/cm²', fig.axes[0].get_ylabel())
                np.testing.assert_allclose(fig.axes[0].lines[0].get_ydata(), [-.005, -.01])
        finally:
            for fig in figures:
                plt.close(fig)

    def test_identical_plot_actual_density(self):
        from measurements.pmu.ftj import ftj_Identical_V1 as v1
        p = dict(v1.params, area_cm2=2e-6, positive_repeat_count=1, negative_repeat_count=0, sequence_cycle_count=1)
        table = identical_results.pulse_results(p, [pd.DataFrame({'Current 4': [-1e-8]})], (4,))
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(plt, 'close') as close:
            path = identical_results.save_current_pulses(table, Path(tmp)/'j.png', p, channel=4)
            fig = close.call_args.args[0]
            self.assertTrue(path.is_file())
            self.assertIn('A/cm²', fig.axes[0].get_ylabel())
            np.testing.assert_allclose(fig.axes[0].lines[0].get_ydata(), [-.005])
        plt.close(fig)
