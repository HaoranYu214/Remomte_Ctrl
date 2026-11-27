import unittest
from unittest.mock import patch

import pandas as pd

from test_volatile_flat_output import FlatOutputTests
from keithley4200.pmu import volatile as runner, volatile_protocol as protocol, volatile_results as results


class ReadModeTests(unittest.TestCase):
    setUp = FlatOutputTests.setUp

    def test_numeric_modes_compile_to_requested_measurement_type(self):
        for mode in (0, 1, 2):
            model = protocol.build_word('1111', {'read_measure_type': mode, 'read_count': 1})
            cfg = next(c for c in model['seq_configs'][1] if c[0] == 3)
            self.assertEqual(cfg[4][1], mode)
            self.assertEqual(cfg[2][1], 2.)  # Read voltage remains enabled for mode 0.
        with self.assertRaisesRegex(ValueError, 'read_measure_type'):
            protocol.parameters({'read_measure_type': 3})

    def test_disabled_read_roundtrip_with_and_without_write_data(self):
        for write in (0, 1):
            self.executes = 0
            output = runner.run_code('1111', params_override={'read_measure_type': 0, 'write_measure_type': write},
                                     preview_only=False, save_dir=self.directory)
            self.assertTrue(output['reads'].empty)
            self.assertTrue(output['trials'].I_CH1_A.isna().all())
            self.assertEqual(output['plots'], [])
            with patch.object(results, 'plot_results', return_value=[]):
                rebuilt = results.analyze(output['output_path'])
            self.assertTrue(pd.read_excel(rebuilt, sheet_name='State').complete.iloc[0])
            self.assertTrue(pd.read_excel(rebuilt, sheet_name='Reads').empty)
