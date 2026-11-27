"""Offline integration checks for FTJ post-acquisition plots."""
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase, mock
import tempfile

import numpy as np
import pandas as pd
from measurements.pmu.ftj import ftj_RV, ftj_PWM
from keithley4200.pmu.ftj_plotting import _legs


class FtjPlotTests(TestCase):
    def test_sweep_legs_keep_turning_points_and_order(self):
        self.assertEqual(list(_legs([3, 1, -1, -3, -1, 1, 3, 1, -1, -3])),
                         [(0, 4), (3, 7), (6, 10)])

    def test_entries_save_two_plots_from_remapped_channels(self):
        # (module, scan path): the two scan paths of ftj_RV.
        for module, scan_path in ((ftj_RV, 'from_zero'), (ftj_RV, 'from_peak'), (ftj_PWM, None)):
            with self.subTest(module=module.__name__, scan_path=scan_path), tempfile.TemporaryDirectory() as tmp, ExitStack() as stack:
                overrides = (dict(width_multipliers=[1, 10, 100], repeat_count=2) if module is ftj_PWM
                             else dict(vp=2, write_level_step=1, offset_v=.5, scan_path=scan_path,
                                       scan_cycles=2 if scan_path == 'from_peak' else 1))
                parameters = dict(module.params, **overrides)
                waveform = module.build_waveform(parameters=parameters, channels=(3, 4))
                count = len(waveform['pwm_steps'] if module is ftj_PWM else waveform['scan_voltages'])
                frames = tuple(pd.DataFrame({f'Voltage {ch}': np.full(count, parameters['read_v'] if ch == 3 else 0.),
                                             f'Current {ch}': np.arange(1, count+1)*(-1e-8 if ch == 4 else 1e-8),
                                             f'Timestamp {ch}': np.arange(count)*.1}) for ch in (3, 4))
                session = stack.enter_context(mock.patch.object(module, 'PMUSession'))
                session.return_value.__enter__.return_value = SimpleNamespace(query=mock.Mock())
                stack.enter_context(mock.patch.object(module, 'execute_segARB_test'))
                stack.enter_context(mock.patch.object(module, 'power_off_outputs'))
                stack.enter_context(mock.patch.object(module, 'read_both_channels', return_value=frames))
                result = module.run_test(overrides, channels=(3, 4), save_dir=tmp, preview_only=False)
                self.assertEqual(set(result['plot_paths']), {'process', 'analysis'})
                for path in result['plot_paths'].values():
                    self.assertGreater(Path(path).stat().st_size, 1000)
                    self.assertTrue(path.stem.startswith(result['output_path'].stem))
                with pd.ExcelFile(result['output_path']) as book:
                    table = pd.read_excel(book, sheet_name='PWM_ReadOnly' if module is ftj_PWM else 'RV_ReadOnly')
                self.assertEqual(len(table), count)
                self.assertTrue((table.CurrentI2 < 0).all())
                if module is ftj_PWM:
                    self.assertEqual(table.RepeatIndex.tolist(), [1]*6 + [2]*6)
                else:
                    np.testing.assert_allclose(table.CommandedWriteVoltage, waveform['scan_voltages'])
                no_save = module.run_test(overrides, channels=(3, 4), save_results=False, preview_only=False)
                self.assertEqual(no_save['plot_paths'], {})
