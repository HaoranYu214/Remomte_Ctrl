"""Offline tests for the two pulse-history entries; no instrument connection."""
from pathlib import Path
import contextlib
import io
import tempfile
import unittest
from unittest.mock import patch
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
import numpy as np
import pandas as pd
from keithley4200.pmu import volatile_history as history
from keithley4200.pmu import volatile as runner
from keithley4200.pmu import volatile_results as results
from keithley4200.tools.dry_run import DryRunState
from measurements.pmu.volatile_memristor import history_overwrite as overwrite, matched_current_decay as decay


class HistoryProtocolTests(unittest.TestCase):
    def test_write_measure_selector_counts_train_loops_and_preserves_reads(self):
        from keithley4200.pmu.pmu_tests import execute_segARB_test
        from keithley4200.pmu.data_processing import read_both_channels
        for capture in ('spot', 'waveform'):
            for mode in (0, 1, 2):
                p = {**overwrite.params, 'capture': capture, 'write_measure_type': mode, 'read_count': 2}
                plan = history.overwrite_plan([(2, .001, 3)], p, rounds=1)
                batch = history.compile_plan(plan, p, execution='single')[0]
                self.assertEqual(batch['spot_points'], (5 if mode == 1 else 0) + (2 if capture == 'spot' else 0))
                state = DryRunState()
                with contextlib.redirect_stdout(io.StringIO()):
                    execute_segARB_test(state.query_response, (1, 2), batch['seq_configs'], seq_list=batch['seq_list'])
                    frames = read_both_channels(state.query_response, 1, 2)
                _, reads = results.extract_batch(frames, batch, (1, 2), {1: .001, 2: .001})
                self.assertEqual(len(reads), 2)
                np.testing.assert_allclose([r['I_CH1_A'] for r in reads], p['read_v'] * 1e-6)
                before_read = frames[0]['Timestamp 1'] < batch['trials'][0]['read_starts'][0]
                self.assertEqual(int(before_read.sum()), {0: 0, 1: 5, 2: 480}[mode])

    def test_common_read_delay_parameter_is_independent_of_train_gap(self):
        p = {**overwrite.params, 'toff_s': 20e-6, 'read_delay_s': 70e-6}
        plan = history.overwrite_plan([(2, .001, 3)], p, rounds=1)
        model = history.compile_plan(plan, p)[0]['trials'][0]
        self.assertEqual(model['params']['toff_s'], 20e-6)
        self.assertAlmostEqual(model['read_starts'][0] - model['word_end_s'], 70e-6)
        plan = history.decay_plan(decay.RECIPES, {**decay.params, 'read_delay_s': 70e-6}, rounds=1)
        self.assertEqual(plan.read_delay_s.tolist(), [70e-6, 70e-6, .1])

    def test_old_wait_new_timing_and_zero_count_cases(self):
        p = {**overwrite.params, 'read_count': 3}
        for old, wait, new in ((20, .001, 3), (20, .01, 0), (0, .001, 3), (0, .01, 0)):
            plan = history.overwrite_plan([(old, wait, new)], p, rounds=1)
            b = history.compile_plan(plan, p, execution='single')[0]
            model = b['trials'][0]
            pulse = p['rise_s'] + p['dwell_s'] + p['fall_s']
            old_duration = old * pulse + max(old - 1, 0) * p['toff_s']
            new_duration = new * pulse + max(new - 1, 0) * p['toff_s']
            self.assertAlmostEqual(model['read_starts'][0], old_duration + wait + new_duration + 1e-6)
            last_write = old_duration + wait + new_duration if new else old_duration
            self.assertAlmostEqual(model['word_end_s'], last_write)
            self.assertEqual(model['spot_points'], 3)
            definitions = {c[0]: c for c in model['seq_configs'][1]}
            writes = sum(loops * sum(v == p['write_v'] for v in definitions[sid][2]) / 2
                         for sid, loops in model['seq_list'][1])
            self.assertEqual(writes, old + new)

    def test_reference_reads_immediately_without_four_zero_slots(self):
        p = {**overwrite.params, 'read_count': 3}
        plan = history.overwrite_plan([(20, .001, 10)], p, rounds=1, reference=True)
        b = history.compile_plan(plan, p, execution='single')[0]
        ref, measure = b['trials']
        self.assertEqual(ref['read_starts'][0], 0)
        self.assertEqual(ref['word_end_s'], 0)
        self.assertEqual(ref['params']['read_count'], measure['params']['read_count'])
        self.assertFalse(any(v == p['write_v'] for c in ref['seq_configs'][1] for v in c[2]))
        self.assertAlmostEqual(measure['origin_s'], ref['duration_s'])
        self.assertEqual(b['spot_points'], 6)

    def test_history_waits_and_rest_are_legal_sequences_with_exact_duration(self):
        for plan, p in ((history.overwrite_plan([(20, .001, 3)], overwrite.params, rounds=1, reference=True), overwrite.params),
                        (history.decay_plan(decay.RECIPES, decay.params, rounds=1, reference=True), decay.params)):
            for batch in history.compile_plan(plan, p, execution='separate'):
                for ch, configs in batch['seq_configs'].items():
                    self.assertTrue(all(len(c[3]) >= 3 for c in configs))
                    definitions = {c[0]: c for c in configs}
                    duration = sum(sum(definitions[sid][3]) * loops for sid, loops in batch['seq_list'][ch])
                    self.assertAlmostEqual(duration, batch['duration_s'])

    def test_single_rest_is_appended_only_to_final_read(self):
        for read_count in (1, 3):
            p = {**decay.params, 'read_count': read_count, 'rest_s': 2.}
            plan = history.decay_plan({'F': decay.RECIPES['F']}, p, rounds=1)
            model = history.compile_plan(plan, p, execution='single')[0]['trials'][0]
            for ch, configs in model['seq_configs'].items():
                definitions = {c[0]: c for c in configs}
                sid, loops = model['seq_list'][ch][-1]
                final = definitions[sid]
                self.assertEqual(loops, 1)
                self.assertEqual(final[4][:3], [0, 1, 0])
                self.assertAlmostEqual(sum(final[3][3:]), 2.)
                self.assertTrue(all(value == 0 for value in final[4][3:]))
                for other_sid, other_loops in model['seq_list'][ch][:-1]:
                    if other_loops > 1 and 1 in definitions[other_sid][4]:
                        self.assertAlmostEqual(sum(definitions[other_sid][3]), .0001012)
            read_width = p['read_rise_s'] + p['read_dwell_s'] + p['read_fall_s']
            self.assertAlmostEqual(model['duration_s'] - model['read_starts'][-1], read_width + 2.)

    def test_three_recipes_and_read_delays(self):
        plan = history.decay_plan(decay.RECIPES, decay.params, rounds=1)
        b = history.compile_plan(plan, decay.params, execution='single')[0]
        self.assertEqual(plan.new_pulses.tolist(), [2, 8, 10])
        self.assertEqual(plan.toff_s.tolist(), [1e-6, 100e-6, 1e-6])
        for model, delay in zip(b['trials'], (1e-6, 1e-6, .1)):
            self.assertAlmostEqual(model['read_starts'][0] - model['word_end_s'], delay)
            self.assertEqual(len(model['read_starts']), 100)
        self.assertEqual(b['spot_points'], 300)
        self.assertLess(sum(len(c[3]) for c in b['seq_configs'][1]), 100)

    def test_defaults_fit_single_and_separate_preserves_trials(self):
        for plan, p, trials in ((history.overwrite_plan(overrides=overwrite.params), overwrite.params, 160),
                                (history.decay_plan(decay.RECIPES, decay.params), decay.params, 60)):
            whole = history.compile_plan(plan, p, execution='single')
            split = history.compile_plan(plan, p, execution='separate')
            self.assertEqual(len(whole), 1)
            self.assertEqual(len(split), trials)
            self.assertEqual(whole[0]['spot_points'], trials * 100)
            self.assertLess(sum(len(c[3]) for c in whole[0]['seq_configs'][1]), 2048)
        plan = history.overwrite_plan([(0, 0, 1)], {**overwrite.params, 'read_count': 1000}, rounds=66)
        with self.assertRaisesRegex(ValueError, '65536'):
            history.compile_plan(plan, overwrite.params, execution='single')

    def test_csv_order_filters_units_and_reference_switch(self):
        text = ('round,trial,role,prep_pulses,wait_ms,new_pulses,n_reads,v_write,ton_us,toff_us,essential\n'
                '1,1,reference,0,0,0,3,7,100,1,\n'
                '1,2,measure,20,1,10,3,6,200,10,1\n'
                '1,3,reference,0,0,0,3,7,100,1,\n'
                '1,4,measure,0,10,3,3,7,100,1,0\n'
                '2,1,reference,0,0,0,3,7,100,1,\n'
                '2,2,measure,0,1,10,3,7,100,1,1\n')
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'orders.csv'
            path.write_text(text)
            plan = history.load_orders(path, 'overwrite', overwrite.params, reference=True, rounds=1)
            self.assertEqual(plan.role.tolist(), ['reference', 'word', 'reference', 'word'])
            self.assertEqual(plan.new_pulses.tolist(), [0, 10, 0, 3])
            model = history.compile_plan(plan, overwrite.params)[1]['trials'][0]
            self.assertEqual(model['params']['write_v'], 6)
            self.assertAlmostEqual(model['params']['dwell_s'], 200e-6)
            self.assertAlmostEqual(model['params']['toff_s'], 10e-6)
            self.assertEqual(model['params']['read_count'], 3)
            filtered = history.load_orders(path, 'overwrite', overwrite.params, essential_only=True)
            self.assertEqual(filtered.new_pulses.tolist(), [10, 10])
            self.assertEqual(filtered.source_trial.tolist(), [2, 2])
            self.assertEqual(filtered.trial.tolist(), [1, 2])

    def test_pointwise_subtraction_and_no_reference_behavior(self):
        p = {**overwrite.params, 'read_count': 3}
        plan = history.overwrite_plan([(0, 0, 1)], p, rounds=1, reference=True)
        reads = []
        for row in plan.to_dict('records'):
            for n in range(1, 4):
                current = n if row['role'] == 'reference' else 11 * n
                reads.append(dict(row, read=n, I_CH1_A=current, I_CH2_A=-current,
                                  t_after_word_CH1_s=n * .001, t_after_word_CH2_s=n * .001))
        tables = history.analysis_tables(plan, reads, (1, 2))
        self.assertEqual(tables['CorrectedReads'].delta_I_CH1_A.tolist(), [10, 20, 30])
        self.assertEqual(tables['CorrectedReads'].delta_I_CH2_A.tolist(), [-10, -20, -30])
        self.assertEqual(len(tables['Statistics']), 4)
        without = history.analysis_tables(plan[plan.role == 'word'], reads, (1, 2))
        self.assertTrue(without['CorrectedReads'].delta_I_CH1_A.isna().all())
        self.assertEqual(set(without['Statistics'].kind), {'raw'})

    def test_interaction_and_decay_metrics_from_known_values(self):
        plan = history.overwrite_plan([(20, .001, 10), (20, .001, 0), (0, .001, 10), (0, .001, 0)], overwrite.params, rounds=1)
        reads = [dict(row, read=1, I_CH1_A=current, t_after_word_CH1_s=.001)
                 for row, current in zip(plan.to_dict('records'), (20, 12, 10, 2))]
        comparison = history.analysis_tables(plan, reads, (1,))['Comparison'].iloc[0]
        self.assertEqual(comparison.increment_after_P20_A, 8)
        self.assertEqual(comparison.increment_after_P0_A, 8)
        self.assertEqual(comparison.interaction_A, 0)
        plan = history.decay_plan({'F': decay.RECIPES['F']}, decay.params, rounds=1)
        row = plan.iloc[0].to_dict()
        reads = [dict(row, read=n, I_CH1_A=10 if n < 50 else 5, t_after_word_CH1_s=n * .001) for n in range(1, 101)]
        metrics = history.analysis_tables(plan, reads, (1,))['DecayMetrics'].iloc[0]
        self.assertEqual(metrics.read50_over_read1, .5)
        self.assertEqual(metrics.first_half_read, 50)


class HistoryAcquisitionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.commands, self.raw_files = [], []
        self.state = DryRunState()
        owner = self
        class Session:
            def __init__(self, *args, **kwargs): pass
            def __enter__(self): return self
            def __exit__(self, *args): return False
            def query(self, command):
                if command == ':PMU:INIT 1':
                    if len(owner.raw_files) < owner.commands.count(command):
                        raise AssertionError('INIT before previous raw data saved')
                if command == ':PMU:EXECUTE':
                    for key, sequence in owner.state.sequences.items():
                        if len(sequence['TIME']) < 3:
                            raise AssertionError(f'KXCI -958: {key} has fewer than 3 segments')
                owner.commands.append(command)
                return owner.state.query_response(command)
        original_save = runner.save_read_csv
        def save(frame, path):
            result = original_save(frame, path)
            if Path(path).name.startswith('execute_'):
                self.raw_files.append(path)
            return result
        self.addCleanup(patch.stopall)
        original_run_plan = runner.run_plan
        def legacy_run_plan(*args, **kwargs):
            kwargs['raw_storage'] = 'csv'
            return original_run_plan(*args, **kwargs)
        patch.object(runner, 'run_plan', side_effect=legacy_run_plan).start()
        for entry in (overwrite, decay):
            patch.object(entry, 'run_plan', side_effect=legacy_run_plan).start()

        self.session = patch.object(runner, 'PMUSession', Session).start()
        self.pc_sleep = patch.object(runner.time, 'sleep').start()
        patch.object(runner, 'save_read_csv', side_effect=save).start()
        self.preview = patch.object(runner, 'preview_sequence_configs').start()
        patch('matplotlib.pyplot.show').start()
        self.plot_function = history.plot_results
        patch.object(history, 'plot_results', return_value=[]).start()
        self.stdout = contextlib.redirect_stdout(io.StringIO())
        self.stdout.__enter__()
        self.addCleanup(self.stdout.__exit__, None, None, None)

    def test_preview_only_with_all_recipes_and_no_files_or_io(self):
        output = decay.run_test(rounds=2, preview_only=True, save_dir=self.directory)
        self.assertEqual(len(output['plan']), 6)
        self.assertEqual(self.preview.call_count, 3)
        self.assertTrue(all('10/100 reads' in call.kwargs['title_prefix'] for call in self.preview.call_args_list))
        self.assertEqual(self.commands, [])
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_acquisition_saves_raw_before_next_init_and_offline_rebuild(self):
        output = overwrite.run_test([(20, .001, 3)], {'read_count': 3}, rounds=2, reference=True,
                                    execution='separate', preview_only=False, save_dir=self.directory)
        self.assertEqual(self.commands.count(':PMU:EXECUTE'), 4)
        self.assertEqual(len(self.raw_files), 4)
        self.assertEqual(len(output['reads']), 12)
        corrected = pd.read_excel(output['output_path'], sheet_name='CorrectedReads')
        self.assertEqual(len(corrected), 6)
        self.assertTrue(corrected.delta_I_CH1_A.notna().all())
        self.assertEqual(corrected.reference_trial.tolist(), [1] * 3 + [3] * 3)
        rebuilt = history.analyze(output['directory'])
        rebuilt_reads = pd.read_excel(rebuilt / 'analysis.xlsx', sheet_name='CorrectedReads')
        np.testing.assert_allclose(corrected.delta_I_CH1_A, rebuilt_reads.delta_I_CH1_A)

    def test_one_execute_and_plots_for_three_recipes(self):
        output = decay.run_test(params_override={'read_count': 3}, rounds=1,
                                preview_only=False, execution='single', save_dir=self.directory)
        self.assertEqual(self.commands.count(':PMU:EXECUTE'), 1)
        self.assertEqual(len(output['reads']), 9)
        self.assertFalse(any(':SAMPLE:RATE' in command for command in self.commands))
        plots = self.plot_function(output['trials'], output['reads'], None, output['directory'], (1, 2))
        self.assertEqual(len(plots), 2)
        self.assertTrue(all(path.stat().st_size > 1000 for path in plots))

    def test_bad_condition_fails_before_io(self):
        with self.assertRaises(ValueError):
            overwrite.run_test([(20, -.001, 3)], rounds=1, preview_only=False, save_dir=self.directory)
        self.assertEqual(self.commands, [])
        self.assertEqual(list(self.directory.iterdir()), [])

    def test_waveform_capture_uses_same_read_windows(self):
        p = {'capture': 'waveform', 'read_count': 2, 'sample_rate': 1_000_000,
             'rise_s': 1e-6, 'fall_s': 1e-6, 'read_rise_s': 1e-6, 'read_fall_s': 1e-6}
        output = overwrite.run_test([(1, .001, 1)], p, rounds=1, reference=True,
                                    preview_only=False, save_dir=self.directory)
        self.assertEqual(self.commands.count(':PMU:EXECUTE'), 1)
        self.assertEqual(len(output['reads']), 4)
        self.assertTrue((output['reads'].points_CH1 >= 3).all())
        widths = output['reads'].window_stop_in_execute_s - output['reads'].window_start_in_execute_s
        np.testing.assert_allclose(widths, 30e-6)


if __name__ == '__main__':
    unittest.main()
