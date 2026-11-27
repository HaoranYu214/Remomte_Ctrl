"""Flat workbook persistence, with the offline instrument simulator."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from keithley4200.pmu import volatile as runner, volatile_results as results
from keithley4200.tools.dry_run import DryRunState
from measurements.pmu.volatile_memristor import systematic, history_overwrite, matched_current_decay


class FlatOutputTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.state = DryRunState()
        self.executes = 0
        owner = self
        class Session:
            def __init__(self, *args, **kwargs): pass
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def query(self, command):
                if command == ':PMU:INIT 1' and owner.executes:
                    book = next(owner.directory.glob('*.xlsx'))
                    raw = pd.read_excel(book, sheet_name='Raw')
                    owner.assertEqual(int(raw.execute.max()), owner.executes)
                if command == ':PMU:EXECUTE':
                    owner.executes += 1
                return owner.state.query_response(command)
        self.addCleanup(patch.stopall)
        patch.object(runner, 'PMUSession', Session).start()
        patch.object(runner.time, 'sleep').start()

    def test_flat_roundtrip_and_no_sidecars(self):
        output = systematic.run_code('0101', repeats=2, params_override={'read_count': 1, 'write_v': 8.}, reference=False, preview_only=False, save_dir=self.directory, save_plots=False)
        book = output['output_path']
        self.assertEqual(book.parent, self.directory)
        self.assertEqual(book.name, 'run_r001.xlsx')
        parameters = pd.read_excel(book, sheet_name='Parameters').set_index('name')['value']
        self.assertEqual(float(parameters['write_v']), 8.0)
        self.assertEqual(parameters['label'], '"systematic"')
        self.assertEqual([p for p in self.directory.iterdir() if p.is_file()], [book])
        with patch.object(results, 'plot_results', return_value=[]):
            rebuilt = results.analyze(book)
        reads = pd.read_excel(rebuilt, sheet_name='Reads', dtype={'word': str})
        self.assertEqual(reads.word.tolist(), ['0101', '0101'])
        np.testing.assert_allclose(reads.I_CH1_A, output['reads'].I_CH1_A)

    def test_raw_survives_extraction_failure(self):
        with patch.object(runner, 'extract_batch', side_effect=ValueError('bad buffer')):
            with self.assertRaisesRegex(ValueError, 'bad buffer'):
                runner.run_code('1111', repeats=2, preview_only=False, save_dir=self.directory)
        book = next(self.directory.glob('*.xlsx'))
        self.assertFalse(pd.read_excel(book, sheet_name='Raw').empty)
        self.assertEqual(pd.read_excel(book, sheet_name='State').state.iloc[0], 'failed')
        self.assertEqual(self.executes, 1)

    def test_disk_failure_stops_before_next_execute(self):
        save = runner.save_atomic_workbook
        def failing(sheets, path):
            if not sheets['Raw'].empty:
                raise OSError('disk failure')
            return save(sheets, path)
        with patch.object(runner, 'save_atomic_workbook', side_effect=failing):
            with self.assertRaisesRegex(OSError, 'disk failure'):
                runner.run_code('1111', repeats=2, preview_only=False, save_dir=self.directory)
        self.assertEqual(self.executes, 1)
        self.assertTrue(pd.read_excel(next(self.directory.glob('*.xlsx')), sheet_name='Raw').empty)

    def test_history_roundtrip(self):
        output = history_overwrite.run_test([(2, .001, 1)], {'read_count': 2}, rounds=1,
                                            preview_only=False, save_dir=self.directory)
        with patch('keithley4200.pmu.volatile_history.plot_results', return_value=[]):
            rebuilt = results.analyze(output['output_path'])
        reads = pd.read_excel(rebuilt, sheet_name='Reads')
        np.testing.assert_allclose(reads.I_CH1_A, output['reads'].I_CH1_A)

    def test_history_entries_forward_save_options(self):
        for entry in (history_overwrite, matched_current_decay):
            with patch.object(entry, 'run_plan', return_value={}) as run:
                entry.run_test(raw_storage='csv', save_plots=True)
                self.assertEqual(run.call_args.kwargs['raw_storage'], 'csv')
                self.assertTrue(run.call_args.kwargs['save_plots'])

    def test_plot_prefix_and_unique_runs(self):
        first = runner.run_code('1111', preview_only=False, save_dir=self.directory)
        self.assertEqual(len(first['plots']), 3)
        self.assertTrue(all(p.name.startswith(first['output_path'].stem + '_') for p in first['plots']))
        self.executes = 0
        second = runner.run_code('1111', preview_only=False, save_dir=self.directory)
        self.assertNotEqual(first['output_path'], second['output_path'])
