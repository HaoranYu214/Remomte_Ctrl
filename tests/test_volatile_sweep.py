"""Offline tests for the volatile parameter sweep; never connect to an instrument."""
from pathlib import Path
import json
import math
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src'), str(ROOT / 'tests')]

import numpy as np
import pandas as pd

from keithley4200.pmu import volatile_protocol as protocol
from keithley4200.pmu import volatile_sweep as sweep
from measurements.pmu.volatile_memristor import param_sweep
import test_volatile_memristor as acquisition  # only its setUp is reused

BASE = {**protocol.DEFAULT_PARAMS, 'capture': 'spot', 'read_count': 1, 'rest_s': 0.}


class ConditionTests(unittest.TestCase):
    def test_one_at_a_time_keeps_baseline_once_and_labels_changes(self):
        conditions = sweep.build_conditions(BASE, {'write_v': [5, 7], 'dwell_s': [20e-6, 100e-6]})
        self.assertEqual([c['label'] for c in conditions], ['baseline', 'write_v=5', 'dwell_s=20 us'])
        self.assertEqual(conditions[1]['params']['write_v'], 5)
        self.assertEqual(conditions[1]['params']['dwell_s'], BASE['dwell_s'])

    def test_grid_and_extra_conditions(self):
        conditions = sweep.build_conditions(BASE, {'write_v': [5, 6], 'pulse_count': [1, 3]}, mode='grid',
                                            extra=[{'write_v': 5, 'pulse_count': 1}, {'toff_s': 1e-4}])
        self.assertEqual(len(conditions), 5)  # 4 combinations + 1 new extra; the duplicate extra is dropped
        self.assertEqual(conditions[-1]['changes'], {'toff_s': 1e-4})
        with self.assertRaisesRegex(ValueError, 'Unknown'):
            sweep.build_conditions(BASE, {'voltage': [1]})
        with self.assertRaisesRegex(ValueError, 'mode'):
            sweep.build_conditions(BASE, {}, mode='random')

    def test_invalid_value_fails_before_any_run(self):
        with self.assertRaises(ValueError):
            sweep.build_conditions(BASE, {'dwell_s': [15e-9]})

    def test_schedule_every_pass_has_every_condition_and_is_reproducible(self):
        conditions = sweep.build_conditions(BASE, {'write_v': [5, 6, 7]})
        first = sweep.sweep_schedule(conditions, 4, seed=3)
        self.assertEqual(first, sweep.sweep_schedule(conditions, 4, seed=3))
        for p in range(1, 5):
            self.assertEqual(sorted(s['condition'] for s in first if s['pass_index'] == p), [1, 2, 3])
        orders = {tuple(s['condition'] for s in first if s['pass_index'] == p) for p in range(1, 5)}
        self.assertGreater(len(orders), 1)

    def test_piece_plan_has_reference_before_each_word(self):
        plan = sweep.piece_plan(sweep.SCREEN_WORDS, protocol.parameters(BASE), 11)
        self.assertEqual(list(plan.role), ['reference', 'word'] * 5)
        self.assertEqual(sorted(plan[plan.role == 'word'].word), sorted(sweep.SCREEN_WORDS))

    def test_preview_lists_conditions_without_connecting(self):
        with patch.object(sweep.runner, 'run_plan') as run, patch('builtins.print'):
            result = param_sweep.run_test(seed=1, preview_only=True)
        run.assert_not_called()
        self.assertTrue(result['preview_only'])
        self.assertEqual(len(result['conditions']), len(param_sweep.conditions()))
        self.assertGreater(result['estimated_s'], 0)


class MetricTests(unittest.TestCase):
    def test_predicted_accuracy_matches_closed_form(self):
        sigma, gap = 0.3, 0.6
        levels = np.arange(16) * gap
        inner = math.erf(gap / 2 / sigma / math.sqrt(2))  # 2*Phi(g/2s) - 1
        edge = 0.5 * (1 + math.erf(gap / 2 / sigma / math.sqrt(2)))
        expected = (14 * inner + 2 * edge) / 16
        self.assertAlmostEqual(sweep.predicted_accuracy(levels, sigma), expected, places=12)
        self.assertTrue(math.isnan(sweep.predicted_accuracy(levels, 0)))

    def _synthetic(self, weights, sigma, passes, words, condition=1, seed=0):
        rng = np.random.default_rng(seed)
        rows, piece = [], 0
        for p in range(1, passes + 1):
            piece += 1
            for pair, word in enumerate(words, 1):
                ref = 20e-6 + rng.normal(0, 0.01e-6)
                signal = np.dot([int(b) for b in word], weights) * 1e-6 + rng.normal(0, sigma) * 1e-6
                for role, value, current in (('reference', '0000', ref), ('word', word, ref + signal)):
                    rows.append(dict(piece=piece + 100 * condition, trial=len(rows) + 1, read=1, role=role,
                                     word=value, pair=pair, condition=condition, pass_index=p,
                                     elapsed_h=p / 10, I_CH1_A=current))
        return pd.DataFrame(rows)

    def test_weights_sigma_and_ranking_recovered(self):
        weights = np.array([0.2, 0.4, 0.8, 1.6])
        good = self._synthetic(weights, 0.03, 40, sweep.SCREEN_WORDS, condition=1)
        bad = self._synthetic(weights / 4, 0.03, 40, sweep.SCREEN_WORDS, condition=2, seed=1)
        conditions = sweep.build_conditions(BASE, {'write_v': [5]})
        deltas = sweep.delta_table(pd.concat([good, bad]))
        metrics, table, words = sweep.condition_metrics(deltas, conditions)
        first = metrics.set_index('condition').loc[1]
        np.testing.assert_allclose([first[f'w{i}_uA'] for i in range(1, 5)], weights, atol=0.02)
        self.assertAlmostEqual(first.sigma_uA, math.hypot(0.03, 0.01 * math.sqrt(2)), delta=0.01)
        self.assertEqual(first['rank'], 1)
        self.assertGreater(first.predicted_acc_16, 0.9)
        self.assertLess(metrics.set_index('condition').loc[2].predicted_acc_16, first.predicted_acc_16)
        self.assertTrue(np.isnan(first.decoded_acc_16))  # only 5 words measured
        self.assertEqual(len(words), 10)

    def test_glitch_is_excluded_and_all_16_decoding_runs(self):
        weights = np.array([0.2, 0.4, 0.8, 1.6])
        data = self._synthetic(weights, 0.03, 8, sweep.ALL_16[1:])
        glitch = data.index[(data.role == 'reference') & (data.pass_index == 2)][0]
        data.loc[glitch, 'I_CH1_A'] -= 5e-6
        deltas = sweep.delta_table(data)
        hit = deltas[(deltas.pass_index == 2) & (deltas.pair == data.loc[glitch, 'pair'])]
        self.assertTrue(hit.outlier.all())
        self.assertLessEqual(int(deltas.outlier.sum()), 2)
        metrics, _, _ = sweep.condition_metrics(deltas, sweep.build_conditions(BASE, {}))
        self.assertGreater(metrics.loc[0, 'decoded_acc_16'], 0.9)


class SweepAcquisitionTests(unittest.TestCase):
    setUp = acquisition.AcquisitionTests.setUp

    def test_dry_run_sweep_writes_pieces_summary_and_reanalysis(self):
        sweep_values = {'write_v': [5, 7]}
        with patch.object(param_sweep, 'SAVE_PIECE_PLOTS', False):
            result = param_sweep.run_test(BASE, sweep=sweep_values, passes=2, seed=9,
                                          preview_only=False, save_dir=self.directory)
        top = result['directory']
        self.assertIn('seed9', top.name)
        self.assertEqual(len(result['pieces']), 4)
        self.assertEqual(sorted(p.name for p in top.glob('pass_*')), ['pass_01', 'pass_02'])
        self.assertEqual(sorted(p.name for p in (top / 'pass_01').iterdir()), ['c01', 'c02'])
        self.assertEqual(self.commands.count(':PMU:EXECUTE'), 4 * 10)
        summary = pd.read_excel(top / 'sweep_summary.xlsx', sheet_name=None, dtype={'word': str})
        self.assertEqual(set(summary), {'Ranking', 'Conditions', 'Weights', 'WordStats', 'Deltas', 'Pieces'})
        self.assertEqual(len(summary['Deltas']), 4 * 5)
        self.assertTrue((top / 'sweep_ranking.png').exists())
        self.assertTrue((top / 'sweep_by_parameter.png').exists())
        settings = json.loads((top / 'sweep_settings.json').read_text(encoding='utf-8'))
        self.assertEqual([c['label'] for c in settings['conditions']], ['baseline', 'write_v=5'])
        (top / 'sweep_summary.xlsx').unlink()
        metrics = param_sweep.analyze_results(top)
        self.assertEqual(len(metrics), 2)
        self.assertTrue((top / 'sweep_summary.xlsx').exists())


class LockedWorkbookTests(unittest.TestCase):
    """A workbook locked by another program must not stop or lose a run."""
    setUp = acquisition.AcquisitionTests.setUp

    def _run(self, fail):
        runner = sweep.runner
        real = runner.save_atomic_workbook
        failures = []

        def flaky(sheets, path):
            state = sheets['State'].state.iloc[0]
            if fail(state, Path(path), len(failures)):
                failures.append(state)
                raise PermissionError('[WinError 5] Access is denied')
            return real(sheets, path)

        p = protocol.parameters(BASE)
        plan = protocol.mixed_plan(['1000', '0001'], p, rounds=1, toffs=[p['toff_s']], reference=True)
        with patch.object(runner, 'save_atomic_workbook', side_effect=flaky), patch('sys.stderr'):
            result = runner.run_plan(plan, p, execution='separate', preview_only=False, inst='X',
                                     channels=(1, 2), save_dir=self.directory, save_plots=False)
        return result, failures

    def test_running_save_failure_continues(self):
        result, failures = self._run(lambda state, path, n: state == 'running' and n < 2)
        self.assertEqual(failures, ['running', 'running'])
        self.assertEqual(self.commands.count(':PMU:EXECUTE'), 4)
        saved = pd.read_excel(result['output_path'], sheet_name=None)
        self.assertEqual(saved['State'].state.iloc[0], 'complete')
        self.assertEqual(len(saved['Trials']), 4)

    def test_final_save_failure_writes_fallback_copy(self):
        result, failures = self._run(lambda state, path, n: state == 'complete' and '_saved_' not in path.name)
        self.assertEqual(failures, ['complete'])
        self.assertIn('_saved_', result['output_path'].name)
        saved = pd.read_excel(result['output_path'], sheet_name=None)
        self.assertEqual(saved['State'].state.iloc[0], 'complete')
        self.assertEqual(len(saved['Trials']), 4)


if __name__ == '__main__':
    unittest.main()
