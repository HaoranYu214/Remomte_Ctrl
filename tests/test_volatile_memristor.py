"""Offline protocol/timing/storage tests; never connect to an instrument."""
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

from keithley4200.pmu import volatile_protocol as protocol
from keithley4200.pmu import volatile as runner
from keithley4200.pmu import volatile_results as results
from keithley4200.pmu import volatile_results as analyze
from measurements.pmu.volatile_memristor import systematic, mixed, relaxation
from keithley4200.tools.dry_run import DryRunState
from keithley4200.pmu.pmu_tests import execute_segARB_test
from keithley4200.pmu.data_processing import read_both_channels


class CsvFormatTests(unittest.TestCase):
    def test_european_output_and_legacy_reader_preserve_values(self):
        from keithley4200.pmu.ftj_readout import save_read_csv as default_writer
        frame = pd.DataFrame({'word': ['0001', '0101', '1111'],
                              'Current 1': [1.2345678901234567e-8, -1234.5, 0.],
                              'Timestamp 1': [2e-8, .12345678901234567, 123.456],
                              'Status 1': ['0000', '0010', '正常;检查']})
        dtype = {'word': str, 'Status 1': str}
        with tempfile.TemporaryDirectory() as tmp:
            european, legacy = Path(tmp) / 'european.csv', Path(tmp) / 'legacy.csv'
            runner.save_read_csv(frame, european)
            data = european.read_bytes()
            self.assertTrue(data.startswith(b'\xef\xbb\xbf'))
            self.assertEqual(european.read_text(encoding='utf-8-sig').splitlines()[0],
                             'word;Current 1;Timestamp 1;Status 1')
            self.assertIn('-1234,5', european.read_text(encoding='utf-8-sig'))
            # Explicit European parsing confirms separate numeric columns.
            parsed = pd.read_csv(european, sep=';', decimal=',', dtype=dtype)
            self.assertEqual(parsed.shape, frame.shape)
            self.assertTrue(pd.api.types.is_numeric_dtype(parsed['Current 1']))
            default_writer(frame, legacy)
            self.assertTrue(legacy.read_text().startswith('word,Current 1,Timestamp 1,Status 1'))
            for path in (european, legacy):
                pd.testing.assert_frame_equal(results.read_saved_csv(path, dtype=dtype), frame, check_exact=True)


class ProtocolTests(unittest.TestCase):
    def test_write_measure_type_is_independent_of_read_capture(self):
        for capture in ('spot', 'waveform'):
            models = [protocol.build_word('0101', {'capture': capture, 'write_measure_type': mt,
                                                 'read_count': 2, 'read_delay_s': 20e-9})
                      for mt in (0, 1, 2)]
            for mt, model in enumerate(models):
                for ch in (1, 2):
                    cfg = model['seq_configs'][ch][0]
                    pulse_modes = [0, 0, 0] if mt == 0 else ([0, 1, 0] if mt == 1 else [2, 2, 2])
                    self.assertEqual(cfg[4], (pulse_modes + [0]) * 4)
                    self.assertEqual(cfg[5][1], 0.)
                    self.assertEqual(cfg[6][1], model['params']['dwell_s'] if mt else 0.)
                    self.assertEqual(model['seq_configs'][ch][1:], models[0]['seq_configs'][ch][1:])
                self.assertEqual(model['duration_s'], models[0]['duration_s'])
                np.testing.assert_array_equal(model['read_starts'], models[0]['read_starts'])
                self.assertEqual(model['spot_points'], (4 if mt == 1 else 0) + (2 if capture == 'spot' else 0))
            with self.assertRaisesRegex(ValueError, '65536'):
                p = {'capture': 'spot', 'write_measure_type': 2, 'read_count': 1}
                protocol.compile_plan(protocol.systematic_plan([('1111', 20)], p, reference=False), p, execution='single')
        for value in (True, -1, 3, '1', 1.5):
            with self.subTest(value=value), self.assertRaises(ValueError):
                protocol.parameters({'write_measure_type': value})
        conditioning = protocol.build_conditioning({'write_measure_type': 2}, count=1, recovery_s=0)
        self.assertTrue(all(not any(cfg[4]) for cfg in conditioning['seq_configs'][1]))

    def test_final_read_contains_rest_without_added_time(self):
        for rest in (0., 20e-9, 60e-9, 1e-6, 1., 2., 2.5):
            model = protocol.build_word('1111', {'capture': 'spot', 'read_count': 1,
                                        'toff_s': 100e-9, 'read_delay_s': 20e-9, 'rest_s': rest})
            for ch, configs in model['seq_configs'].items():
                self.assertTrue(all(len(c[3]) >= 3 for c in configs))
                self.assertEqual([c[0] for c in configs], [1, 3])
                final = next(c for c in configs if c[0] == 3)
                tail = (final[0], *[a[3:] for a in final[1:]])
                self.assertEqual(final[4][:3], [0, 1, 0])
                self.assertEqual(model['seq_list'][ch][-1], (3, 1))
                self.assertAlmostEqual(sum(tail[3]), rest)
                self.assertTrue(all(20e-9 <= duration <= 1 for duration in tail[3]))
                self.assertTrue(all(round(duration / 1e-8) == round(duration / 1e-8, 5) for duration in tail[3]))
                self.assertTrue(all(value == 0 for a in (tail[1], tail[2], tail[4], tail[5], tail[6]) for value in a))
                definitions = {c[0]: c for c in configs}
                duration = sum(sum(definitions[sid][3]) * loops for sid, loops in model['seq_list'][ch])
                self.assertAlmostEqual(duration, model['duration_s'])
            self.assertAlmostEqual(model['read_starts'][0] - model['word_end_s'], 20e-9)
        conditioning = protocol.build_conditioning(recovery_s=600.000001)
        for configs in conditioning['seq_configs'].values():
            self.assertTrue(all(len(c[3]) >= 3 for c in configs))
        with self.assertRaisesRegex(ValueError, '60 ns'):
            protocol._configs({1: protocol._zero(20e-9)}, (1, 2))

    def test_write_gap_read_delay_read_gap_and_rest_are_independent(self):
        p = {'capture': 'spot', 'toff_s': 10e-6, 'read_delay_s': 40e-6,
             'read_count': 2, 'read_gap_s': 30e-6, 'rest_s': .002}
        base = protocol.build_word('0101', p)
        changed_gap = protocol.build_word('0101', {**p, 'toff_s': 20e-6})
        changed_delay = protocol.build_word('0101', {**p, 'read_delay_s': 90e-6})
        self.assertAlmostEqual(changed_gap['word_end_s'] - base['word_end_s'], 3 * 10e-6)
        self.assertAlmostEqual(changed_gap['read_starts'][0] - changed_gap['word_end_s'], 40e-6)
        self.assertEqual(changed_delay['word_end_s'], base['word_end_s'])
        np.testing.assert_allclose(changed_delay['read_starts'] - base['read_starts'], 50e-6)
        self.assertAlmostEqual(sum(base['seq_configs'][1][0][3]), base['read_starts'][0])
        read_width = sum(base['params'][k] for k in ('read_rise_s', 'read_dwell_s', 'read_fall_s'))
        self.assertAlmostEqual(np.diff(base['read_starts'])[0], read_width + p['read_gap_s'])
        self.assertAlmostEqual(base['duration_s'] - base['read_starts'][-1] - read_width, p['rest_s'])
        zero = protocol.build_word('0101', {**p, 'read_delay_s': 0})
        self.assertAlmostEqual(zero['read_starts'][0], zero['word_end_s'])
        with self.assertRaises(ValueError):
            protocol.build_word('0101', {**p, 'read_delay_s': -1})

    def test_mixed_tooff_rotation_does_not_change_pre_read_delay(self):
        p = {'capture': 'spot', 'read_delay_s': 50e-6}
        plan = protocol.mixed_plan(['0101'], p, rounds=3, toffs=[1e-6, 10e-6, 100e-6], reference=False)
        self.assertEqual(plan.read_delay_s.tolist(), [50e-6] * 3)
        for model in protocol.compile_plan(plan, p, execution='single')[0]['trials']:
            self.assertAlmostEqual(model['read_starts'][0] - model['word_end_s'], 50e-6)

    def test_zero_bits_keep_slots_and_read_windows(self):
        model = protocol.build_word('0101', {'capture': 'spot'})
        cfg = model['seq_configs'][1][0]
        self.assertEqual(cfg[2][1::4], [0., 7., 0., 7.])
        self.assertAlmostEqual(sum(cfg[3]), 404.8e-6)
        self.assertAlmostEqual(model['word_end_s'], 403.8e-6)
        self.assertAlmostEqual(model['read_starts'][0], 404.8e-6)
        read = model['seq_configs'][1][1]
        self.assertEqual(read[4], [0, 1, 0, 0])
        self.assertAlmostEqual(read[5][1], 20e-6)
        self.assertAlmostEqual(read[6][1], 80e-6)
        self.assertEqual(model['estimated_points'], 10)

    def test_fractional_window_tracks_read_dwell_and_independent_edges(self):
        for width in (100e-6, 200e-6):
            p = {'capture': 'spot', 'read_dwell_s': width, 'read_rise_s': 2e-6, 'read_fall_s': 3e-6, 'rise_s': 1e-6, 'fall_s': 4e-6}
            plan = protocol.systematic_plan([('0101', 1)], p, reference=False)
            batch = protocol.compile_plan(plan, p, execution='single')[0]
            model = batch['trials'][0]
            read = model['seq_configs'][1][1]
            self.assertAlmostEqual(read[5][1], .2 * width)
            self.assertAlmostEqual(read[6][1], .8 * width)
            self.assertEqual(read[3][:3], [2e-6, width, 3e-6])
            self.assertAlmostEqual(model['read_starts'][1] - model['read_starts'][0], 2e-6 + width + 3e-6 + p.get('read_gap_s', 1e-6))
            state = DryRunState()
            with contextlib.redirect_stdout(io.StringIO()):
                execute_segARB_test(state.query_response, (1, 2), batch['seq_configs'], seq_list=batch['seq_list'])
            frames = read_both_channels(state.query_response, 1, 2)
            _, reads = results.extract_batch(frames, batch, (1, 2), {1: .001, 2: .001})
            self.assertAlmostEqual(reads[0]['window_start_in_execute_s'] - model['read_starts'][0], 2e-6 + .2 * width)
            self.assertAlmostEqual(reads[0]['window_stop_in_execute_s'] - model['read_starts'][0], 2e-6 + .8 * width)

    def test_relaxation_loops_only_reads_not_word(self):
        model = protocol.build_word('1001', {'capture': 'spot', 'read_count': 1000, 'read_gap_s': .001})
        self.assertEqual(model['seq_list'][1], [(1, 1), (2, 999), (3, 1)])
        self.assertLess(sum(len(c[3]) for c in model['seq_configs'][1]), 30)
        self.assertAlmostEqual(model['read_starts'][-1] - model['read_starts'][0], 999 * .0011002)
        self.assertEqual(model['estimated_points'], 1000)
        repeated = next(c for c in model['seq_configs'][1] if c[0] == 2)
        final = next(c for c in model['seq_configs'][1] if c[0] == 3)
        self.assertAlmostEqual(sum(repeated[3]), .0011002)
        self.assertAlmostEqual(sum(final[3][3:]), model['params']['rest_s'])
        self.assertAlmostEqual(model['duration_s'] - model['read_starts'][-1], .0001002 + model['params']['rest_s'])

    def test_schedule_order_and_explicit_reference_0000(self):
        plan = protocol.systematic_plan([('0101', 10), ('1001', 10)], reference=False)
        self.assertEqual(plan.word.tolist(), ['0101'] * 10 + ['1001'] * 10)
        with_ref = protocol.systematic_plan([('0000', 2)])
        self.assertEqual(with_ref.role.tolist(), ['reference', 'word'] * 2)
        self.assertEqual(with_ref.pair.tolist(), [1, 1, 2, 2])
        bad = with_ref.copy()
        bad.loc[1, 'toff_s'] = 10e-6
        with self.assertRaises(ValueError):
            protocol.validate_plan(bad)

    def test_mixed_fixed_and_reproducible_shuffling(self):
        a = protocol.mixed_plan(shuffle=True)
        b = protocol.mixed_plan(shuffle=True)
        pd.testing.assert_frame_equal(a, b)
        self.assertEqual(len(a), 960)
        self.assertEqual(a[(a['round'] == 1) & (a.role == 'word')].word.tolist(), list(protocol.FIRST_ROUND))
        self.assertEqual(a.groupby('round', sort=False).toff_s.first().tolist(), [1e-6, 10e-6, 100e-6] * 10)
        for _, group in a[a.role == 'word'].groupby('round'):
            self.assertEqual(set(group.word), set(protocol.ALL_WORDS))
        fixed = protocol.mixed_plan(['0101', '1001'], rounds=3, toffs=[1e-6], shuffle=False, reference=False)
        self.assertEqual(fixed.word.tolist(), ['0101', '1001'] * 3)

    def test_rest_is_hardware_only_for_single_and_legacy_replay(self):
        p = {'capture': 'spot', 'read_count': 1, 'rest_s': 2.}
        plan = protocol.systematic_plan([('1111', 2)], p, reference=False)
        separate = protocol.compile_plan(plan, p, execution='separate')
        single = protocol.compile_plan(plan, p, execution='single')[0]
        legacy = protocol.compile_plan(plan, p, execution='separate', hardware_rest=True)
        for current, previous in zip(separate, legacy):
            self.assertAlmostEqual(previous['duration_s'] - current['duration_s'], 2.)
            self.assertEqual(current['trials'][0]['params']['rest_s'], 0.)
            self.assertEqual(current['trials'][0]['pc_rest_s'], 2.)
        self.assertAlmostEqual(single['duration_s'], sum(b['duration_s'] for b in separate) + 4.)
        self.assertEqual(single['trials'][0]['pc_rest_s'], 0.)

    def test_single_vs_separate_and_no_silent_splitting(self):
        plan = protocol.systematic_plan([('0101', 10)], reference=False)
        separate = protocol.compile_plan(plan, {'capture': 'spot'}, execution='separate')
        whole = protocol.compile_plan(plan, {'capture': 'spot'}, execution='single')
        self.assertEqual(len(separate), 10)
        self.assertEqual(len(whole), 1)
        b = whole[0]
        first, second = b['trials'][:2]
        self.assertAlmostEqual(second['origin_s'], first['duration_s'])
        self.assertAlmostEqual(second['origin_s'] - first['read_starts'][-1] - sum(first['params'][key] for key in ('read_rise_s', 'read_dwell_s', 'read_fall_s')), 2.)
        self.assertLess(len(b['seq_configs'][1]), 5)
        with self.assertRaisesRegex(ValueError, '65536'):
            protocol.compile_plan(plan, {'capture': 'waveform'}, execution='single')


    def test_auto_and_manual_rates_allow_feasible_hardware_downsampling(self):
        plan = protocol.systematic_plan([('0101', 10)], reference=False)
        for rate in (None, 200_000_000, 1000):
            p = {'capture': 'waveform', 'rise_s': 1e-6, 'fall_s': 1e-6, 'read_rise_s': 1e-6, 'read_fall_s': 1e-6, 'sample_rate': rate}
            batches = protocol.compile_plan(plan, p, execution='single')
            self.assertEqual(len(batches), 1)
            self.assertIsNone(batches[0]['estimated_points'])
            self.assertEqual(batches[0]['trials'][0]['params']['sample_rate'], rate)

    def test_entire_pdf_spot_plan_fits_and_uses_one_execute(self):
        b = protocol.compile_plan(protocol.mixed_plan(), {'capture': 'spot'}, execution='single')[0]
        self.assertEqual(len(b['trials']), 960)
        self.assertEqual(b['estimated_points'], 9600)
        self.assertLess(sum(len(c[3]) for c in b['seq_configs'][1]), 2048)

    def test_mixed_blocks_order_rounds_references_and_toffs(self):
        blocks = [('1111', '0000', 3), ('1001', 2), ('0101', '0011', '1111', 1)]
        plan = protocol.mixed_blocks_plan(blocks, reference=True, toffs=[1e-6, 10e-6])
        words = plan[plan.role == 'word']
        self.assertEqual(words.word.tolist(), ['1111', '0000'] * 3 + ['1001'] * 2 + ['0101', '0011', '1111'])
        self.assertEqual(words.block.tolist(), [1] * 6 + [2] * 2 + [3] * 3)
        self.assertEqual(words['round'].tolist(), [1, 1, 2, 2, 3, 3, 4, 5, 6, 6, 6])
        self.assertEqual(words['repeat'].tolist(), [1, 1, 2, 2, 3, 3, 1, 2, 1, 1, 1])
        self.assertEqual(words.groupby('round').toff_s.first().tolist(), [1e-6, 10e-6] * 3)
        self.assertEqual(plan.role.tolist(), ['reference', 'word'] * len(words))
        self.assertEqual(plan.pair.tolist(), [pair for pair in range(1, len(words) + 1) for _ in range(2)])
        protocol.validate_plan(plan, {'capture': 'spot'})

    def test_mixed_blocks_shuffle_stays_inside_each_block(self):
        blocks = [('1111', '0000', '1001', 4), ('0011', '1100', 4)]
        a = protocol.mixed_blocks_plan(blocks, reference=False, shuffle=True, seed=42)
        b = protocol.mixed_blocks_plan(blocks, reference=False, shuffle=True, seed=42)
        pd.testing.assert_frame_equal(a, b)
        for block_id, block in enumerate(blocks, 1):
            selected = a[a.block == block_id]
            self.assertEqual(selected[selected['repeat'] == 1].word.tolist(), list(block[:-1]))
            for _, group in selected.groupby('repeat'):
                self.assertCountEqual(group.word, block[:-1])
        for blocks in ([], [('1111', 0)], [('1111', True)], [('1111', '0000')], ['1111'], [('101', 2)]):
            with self.subTest(blocks=blocks), self.assertRaises((ValueError, TypeError)):
                protocol.mixed_blocks_plan(blocks)

    def test_single_storage_and_data_limits_are_independent_of_reuse(self):
        p = {'capture': 'spot', 'read_count': 2}
        small = protocol.compile_plan(protocol.systematic_plan([('1111', 1)], reference=False), p, execution='single')[0]
        repeated = protocol.compile_plan(protocol.systematic_plan([('1111', 100)], reference=False), p, execution='single')[0]
        self.assertEqual(small['seq_configs'], repeated['seq_configs'])
        self.assertEqual(repeated['spot_points'], 200)
        # Distinct toffs require distinct definitions; separate calls still fit.
        varied = protocol.mixed_plan(['0101'], rounds=128, toffs=[i * 1e-6 for i in range(1, 129)], reference=False)
        with self.assertRaisesRegex(ValueError, '2048'):
            protocol.compile_plan(varied, p, execution='single')
        self.assertEqual(len(protocol.compile_plan(varied, p, execution='separate')), 128)
        # Looped reads reuse segments but each measured read consumes data space.
        reads = protocol.systematic_plan([('0101', 66)], reference=False)
        with self.assertRaisesRegex(ValueError, '65536'):
            protocol.compile_plan(reads, {**p, 'read_count': 1000}, execution='single')
        self.assertEqual(len(protocol.compile_plan(reads, {**p, 'read_count': 1000}, execution='separate')), 66)

    def test_invalid_parameters_fail_before_io(self):
        bad = [{'read_count': 0}, {'rest_s': -1}, {'write_v': 11}, {'sample_rate': float('nan')}, {'sample_rate': 500}, {'sample_rate': 1e6 + .5},
               {'read_window_start_fraction': .99, 'read_window_stop_fraction': 1.1},
               {'dwell_s': 10e-9}, {'read_dwell_s': 10e-9}, {'read_rise_s': 25e-9}, {'read_fall_s': -1}, {'rise_s': 25e-9}, {'typo': 1},
               {'read_count': 65536, 'capture': 'spot'}]
        for overrides in bad:
            with self.subTest(overrides=overrides), self.assertRaises((ValueError, TypeError)):
                protocol.build_word('0101', overrides)
        for word in (101, '101', '01X1'):
            with self.assertRaises(ValueError):
                protocol.build_word(word)

    def test_conditioning_is_200_pulses_and_600s_driven_zero(self):
        model = protocol.build_conditioning()
        self.assertEqual(model['seq_list'][1], [(1, 199), (2, 1), (3, 600)])
        for configs in model['seq_configs'].values():
            self.assertTrue(all(not any(c[4]) for c in configs))
        self.assertAlmostEqual(model['duration_s'], 200 * 100.2e-6 + 199e-6 + 600.)


    def test_write_dwell_excludes_edges_for_both_zero_and_one_bits(self):
        p = {'dwell_s': 100e-6, 'rise_s': 1e-6, 'fall_s': 2e-6, 'capture': 'spot'}
        model = protocol.build_word('0101', p)
        cfg = model['seq_configs'][1][0]
        for start in range(0, len(cfg[3]), 4):
            self.assertAlmostEqual(cfg[3][start + 1], 100e-6)
            self.assertAlmostEqual(sum(cfg[3][start:start + 3]), 103e-6)
        self.assertAlmostEqual(model['word_end_s'], 415e-6)
        self.assertAlmostEqual(model['read_starts'][0], 416e-6)
        prep = protocol.build_conditioning(p, count=2, recovery_s=0)
        self.assertAlmostEqual(prep['duration_s'], 207e-6)


class AcquisitionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.directory = Path(self.temp.name)
        self.state = DryRunState()
        self.commands = []
        self.saved_raw = []
        self.executed = []
        owner = self

        class Session:
            def __init__(self, *args, **kwargs):
                pass
            def __enter__(self):
                return self
            def __exit__(self, *args):
                # Mirror the real PMUSession exception cleanup.
                if args[0] is not None:
                    runner.power_off_outputs(self.query, (1, 2))
                return False
            def query(self, command):
                if command == ':PMU:INIT 1' and owner.commands.count(':PMU:INIT 1'):
                    # Previous raw must already be durable BEFORE the next INIT.
                    if len(owner.saved_raw) < owner.commands.count(':PMU:INIT 1'):
                        raise AssertionError('Next INIT before raw save')
                if command == ':PMU:EXECUTE':
                    from copy import deepcopy
                    for key, sequence in owner.state.sequences.items():
                        if len(sequence['TIME']) < 3:
                            raise AssertionError(f'KXCI -958: {key} has fewer than 3 segments')
                    owner.executed.append(deepcopy((owner.state.sequences, owner.state.execution)))
                owner.commands.append(command)
                return owner.state.query_response(command)

        self.addCleanup(patch.stopall)
        # Script parameters change with the experiments; tests use the library defaults so the current script settings do not matter.
        for entry in (systematic, mixed, relaxation):
            patch.dict(entry.params, {k: v for k, v in protocol.DEFAULT_PARAMS.items() if k in entry.params}).start()
        # The ordering settings at the top of mixed also change with the experiments; tests pin them to "no shuffle, no reference".
        for name, value in dict(SHUFFLE=False, SHUFFLE_FIRST_ROUND=False, RANDOM_SEED=20261104,
                                REFERENCE_BEFORE_EACH=False, TOFF_VALUES_S=[1e-6], WORDS=['0101', '1001'],
                                SAVE_EACH_ROUND=False).items():
            patch.object(mixed, name, value).start()
        original_run_plan = runner.run_plan
        def legacy_run_plan(*args, **kwargs):
            kwargs['raw_storage'] = 'csv'
            return original_run_plan(*args, **kwargs)
        patch.object(runner, 'run_plan', side_effect=legacy_run_plan).start()
        for entry in (systematic, mixed, relaxation):
            patch.object(entry, 'run_plan', side_effect=legacy_run_plan).start()

        patch.object(runner, 'PMUSession', Session).start()
        self.pc_sleep = patch.object(runner.time, 'sleep').start()
        self.preview_function = runner._preview
        self.preview = patch.object(runner, '_preview').start()
        self.preview_renderer = patch.object(runner, 'preview_sequence_configs').start()
        patch.object(runner, 'plot_results', return_value=[]).start()
        self.csv_writer = runner.save_read_csv

        def save(frame, path):
            result = self.csv_writer(frame, path)
            if Path(path).name.startswith('execute_'):
                self.saved_raw.append(path)
            return result
        patch.object(runner, 'save_read_csv', side_effect=save).start()
        self.output = contextlib.redirect_stdout(io.StringIO())
        self.output.__enter__()
        self.addCleanup(self.output.__exit__, None, None, None)


    def test_entry_segarb_options_reach_test_and_preparation(self):
        requested = {'ENABLE_CONNECTION_COMP': True, 'ENABLE_LOAD_CONFIG': True,
                     'LOAD_RESISTANCE': 12345., 'ENABLE_LLEC': True}
        for entry in (systematic, mixed, relaxation):
            original = dict(entry.SEGARB_OPTIONS)
            with patch.object(entry, 'run_plan', return_value={}) as execute:
                entry.run_test(segarb_options=requested)
                self.assertEqual(execute.call_args.kwargs['segarb_options'], requested)
            with patch.object(entry, 'run_conditioning', return_value={}) as condition:
                entry.run_preparation(segarb_options=requested)
                self.assertEqual(condition.call_args.kwargs['segarb_options'], requested)
            self.assertEqual(entry.SEGARB_OPTIONS, original)
        self.assertEqual(self.commands, [])

    def test_segarb_commands_and_saved_settings_match(self):
        import json
        options = {'ENABLE_CONNECTION_COMP': True, 'ENABLE_LOAD_CONFIG': True,
                   'LOAD_RESISTANCE': 12345., 'ENABLE_LLEC': True}
        result = systematic.run_code('0101', preview_only=False, save_dir=self.directory, segarb_options=options)
        for ch in (1, 2):
            self.assertIn(f':PMU:LOAD {ch}, 12345.0', self.commands)
            self.assertIn(f':PMU:CONNECTION:COMP {ch}, 1, 1', self.commands)
            self.assertIn(f':PMU:LLEC:CONFIGURE {ch}, 1', self.commands)
        saved = json.loads((result['directory'] / 'settings.json').read_text(encoding='utf-8'))
        self.assertEqual(saved['options'], options)
        self.commands.clear()
        systematic.run_preparation(preview_only=False, thermal_wait_s=0, count=1,
                                   recovery_s=0, save_dir=self.directory, segarb_options=options)
        self.assertIn(':PMU:LOAD 1, 12345.0', self.commands)
        self.assertNotIn('SAMPLE_RATE', options)

    def test_manual_sample_rate_command_remains_available(self):
        result = systematic.run_code('0101', params_override={'sample_rate': 2_000_000, 'read_count': 10},
                                     reference=False, preview_only=False, save_dir=self.directory)
        self.assertIn(':PMU:SAMPLE:RATE 2000000', self.commands)
        self.assertEqual(len(result['reads']), 10)

    def test_mixed_save_each_round_folders_and_combined_workbook(self):
        with patch.object(mixed, 'SAVE_EACH_ROUND', True), patch.object(mixed, 'REFERENCE_BEFORE_EACH', True), \
                patch.object(mixed, 'SHUFFLE', True), patch.object(mixed, 'SHUFFLE_FIRST_ROUND', True):
            result = mixed.run_test(rounds=2, seed=7, params_override={'capture': 'spot', 'read_count': 1, 'rest_s': 0.},
                                    preview_only=False, save_dir=self.directory, save_plots=False)
        top = result['directory']
        self.assertIn('seed7', top.name)
        self.assertEqual(sorted(p.name for p in top.glob('round_*')), ['round_001', 'round_002'])
        for folder, part in zip(('round_001', 'round_002'), result['rounds']):
            self.assertEqual(Path(part['output_path']).relative_to(top).parts[0], folder)
            trials = pd.read_excel(part['output_path'], sheet_name='Trials')
            self.assertEqual(list(trials.trial), [1, 2, 3, 4])
        combined = pd.read_excel(result['output_path'], sheet_name='Trials', dtype={'word': str})
        self.assertEqual(list(combined.trial), list(range(1, 9)))
        corrected = pd.read_excel(result['output_path'], sheet_name='Corrected')
        self.assertEqual(len(corrected), 4)
        self.assertFalse(corrected.delta_I_CH1_A.isna().any())

    def test_separate_keeps_1111_and_reads_in_each_execute(self):
        p = {'capture': 'spot', 'write_v': 7., 'dwell_s': 100e-6, 'read_count': 1, 'toff_s': 100e-9,
             'read_delay_s': 20e-9, 'rest_s': 2.0}
        def check_saved_before_sleep(seconds):
            self.assertEqual(len(self.saved_raw), 1)
            self.assertTrue(Path(self.saved_raw[0]).exists())
            self.assertIn(':PMU:OUTPUT:STATE 2, 0', self.commands)
        self.pc_sleep.side_effect = check_saved_before_sleep
        result = systematic.run_test([('1111', 2)], p, execution='separate', reference=False,
                                     preview_only=False, save_dir=self.directory)
        self.assertEqual(self.commands.count(':PMU:EXECUTE'), 2)
        self.assertEqual(len(result['reads']), 2)
        self.pc_sleep.assert_called_once_with(2.0)
        for definitions, execution in self.executed:
            writes = sum(loops * definitions[(1, sid)]['STOPV'].count(7.) / 2 for sid, loops in execution[1])
            reads = sum(loops * definitions[(1, sid)]['MEAS:TYPE'].count(1.) for sid, loops in execution[1])
            self.assertEqual(writes, 4)
            self.assertEqual(reads, 1)
            duration = sum(loops * sum(definitions[(1, sid)]['TIME']) for sid, loops in execution[1])
            self.assertLess(duration, .001)  # No 2-second rest in the waveform.
            self.assertTrue(all(len(seq['TIME']) >= 3 for seq in definitions.values()))

    def test_separate_saves_each_before_next_init(self):
        result = runner.run_code('0101', repeats=3, params_override={'capture': 'spot'},
                                 save_dir=self.directory, preview_only=False)
        self.assertEqual(self.commands.count(':PMU:EXECUTE'), 3)
        self.assertEqual(len(self.saved_raw), 3)
        self.assertFalse(any(c.startswith(':PMU:SAMPLE:RATE') for c in self.commands))
        self.assertFalse(any(c.startswith((':PMU:LOAD', ':PMU:CONNECTION:COMP', ':PMU:LLEC:CONFIGURE')) for c in self.commands))
        self.assertEqual(len(result['reads']), 30)
        # The error queue is only checked before EXECUTE (queries during a run return -980).
        error_checks = [i for i, c in enumerate(self.commands) if c == ':ERROR:LAST:GET']
        self.assertEqual(len(error_checks), 3)
        self.assertTrue(all(self.commands[i + 1] == ':PMU:EXECUTE' for i in error_checks))

    def test_single_execution_and_long_sequence_list_append(self):
        plan = protocol.mixed_plan(['0101', '1001'], rounds=10, toffs=[1e-6], reference=True)
        result = runner.run_plan(plan, {'capture': 'spot'}, execution='single',
                                 preview_only=False, save_dir=self.directory)
        self.assertEqual(self.commands.count(':PMU:EXECUTE'), 1)
        self.pc_sleep.assert_not_called()
        self.assertTrue(any(':SEQ:LIST:ADD ' in c for c in self.commands))
        self.assertEqual(len(self.saved_raw), 1)
        self.assertEqual(len(result['reads']), 400)
        corrected, stats = results.summarize(result['trials'], (1, 2))
        self.assertEqual(len(corrected), 20)
        self.assertTrue(np.allclose(corrected.delta_I_CH1_A, 0))
        with patch.object(analyze, 'plot_results', return_value=[]):
            directory = analyze.analyze(result['directory'])
        rebuilt = pd.read_excel(directory / 'analysis.xlsx', sheet_name='Reads', dtype={'word': str})
        self.assertEqual(len(rebuilt), 400)
        self.assertEqual(set(rebuilt.word), {'0000', '0101', '1001'})

    def test_waveform_extraction_and_empty_or_truncated_data_rejected(self):
        b = protocol.compile_plan(protocol.systematic_plan([('0101', 1)], reference=False), execution='single')[0]
        execute_segARB_test(self.state.query_response, (1, 2), b['seq_configs'], seq_list=b['seq_list'])
        frames = read_both_channels(self.state.query_response, 1, 2)
        ts, rs = results.extract_batch(frames, b, (1, 2), {1: .001, 2: .001})
        self.assertEqual(len(rs), 10)
        self.assertAlmostEqual(ts[0]['I_CH1_A'], 2e-6)
        truncated = frames[0].iloc[:-1].copy()
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            results.extract_batch((truncated, frames[1]), b, (1, 2), {1: .001, 2: .001})
        with self.assertRaisesRegex(ValueError, 'empty'):
            results.extract_batch((None, None), b, (1, 2), {1: .001, 2: .001})

    def test_write_measure_csv_and_read_summary_are_separate(self):
        import json
        for execution in ('single', 'separate'):
            for mt, per_word_points in ((0, 2), (1, 6), (2, 386)):
                p = {'capture': 'spot', 'write_measure_type': mt, 'read_count': 2,
                     'read_delay_s': 20e-9}
                output = runner.run_code('0101', repeats=2, params_override=p, execution=execution,
                                         preview_only=False, save_dir=self.directory)
                files = sorted(output['directory'].glob('execute_*.csv'))
                raw = pd.concat([results.read_saved_csv(path) for path in files], ignore_index=True)
                self.assertEqual(len(raw), 2 * per_word_points)
                self.assertEqual(len(output['reads']), 4)
                np.testing.assert_allclose(output['reads'].I_CH1_A, 2e-6)
                self.assertEqual(output['reads'].points_CH1.tolist(), [1] * 4)
                if mt:
                    self.assertTrue((raw['Voltage 1'] == 7.).any())
                    self.assertTrue((raw['Voltage 1'] == 0.).any())  # Zero bits are acquired too.
                settings = json.loads((output['directory'] / 'settings.json').read_text())
                self.assertEqual(settings['write_measure_type'], mt)
                with patch.object(results, 'plot_results', return_value=[]):
                    rebuilt = results.analyze(output['directory'])
                reads = pd.read_excel(rebuilt / 'analysis.xlsx', sheet_name='Reads', dtype={'word': str})
                self.assertEqual(reads.word.tolist(), ['0101'] * 4)
                np.testing.assert_allclose(reads.I_CH1_A, output['reads'].I_CH1_A)

    def test_save_failure_stops_without_replaying_or_next_init(self):
        def fail(frame, path):
            if Path(path).name.startswith('execute_'):
                raise OSError('simulated disk failure')
            return self.csv_writer(frame, path)
        with patch.object(runner, 'save_read_csv', side_effect=fail), self.assertRaises(OSError):
            runner.run_code('1001', repeats=3, params_override={'capture': 'spot'},
                            save_dir=self.directory, preview_only=False)
        self.assertEqual(self.commands.count(':PMU:EXECUTE'), 1)
        self.assertEqual(self.commands.count(':PMU:INIT 1'), 1)
        self.assertIn(':PMU:OUTPUT:STATE 1, 0', self.commands)

    def test_preview_all_entries_does_not_connect(self):
        for entry in (systematic, mixed, relaxation):
            result = entry.run_test(preview_only=True, save_dir=self.directory)
            self.assertTrue(result['preview_only'])
            self.assertIsNone(result['output_path'])
            self.assertIsNone(result['directory'])
        self.assertEqual(list(self.directory.iterdir()), [])
        self.assertEqual(self.preview.call_count, 3)
        self.assertEqual(self.commands, [])
        # Exercise the real selector: both blocks must be prepared before show().
        for execution in ('single', 'separate'):
            plan = protocol.systematic_plan([('1111', 10), ('1001', 10)], {'capture': 'spot'}, reference=False)
            batches = protocol.compile_plan(plan, {'capture': 'spot'}, execution=execution)
            self.preview_renderer.reset_mock()
            with patch('matplotlib.pyplot.show') as show:
                self.preview_function(batches, (1, 2), group_by_block=True)
                show.assert_called_once()
            calls = self.preview_renderer.call_args_list
            self.assertEqual(len(calls), 2)
            for call, word in zip(calls, ('1111', '1001')):
                self.assertIn(word + ' x10', call.kwargs['title_prefix'])
                self.assertIn('CH1', call.kwargs['channel_labels'][0])
                self.assertIn('CH2', call.kwargs['channel_labels'][1])
                self.assertFalse(call.kwargs['show'])
                self.assertIsNone(call.kwargs['output_path'])
                self.assertTrue(all(v == 0 for v in call.args[0][1][1] + call.args[0][1][2]))
        self.assertEqual(list(self.directory.iterdir()), [])


    def test_mixed_blocks_entry_preview_and_saved_order(self):
        import json
        blocks = [('1111', '0000', 2), ('1001', 1)]
        with patch.object(mixed, 'BLOCKS', blocks):
            preview = mixed.run_test(preview_only=True, save_dir=self.directory)
            self.assertEqual(preview['plan'].word.tolist(), ['1111', '0000'] * 2 + ['1001'])
            self.assertTrue(self.preview.call_args.kwargs['group_by_block'])
            legacy = mixed.run_test(['0101'], rounds=2, preview_only=True)
            self.assertEqual(legacy['plan'].word.tolist(), ['0101'] * 2)
            legacy = mixed.run_test(blocks=None, rounds=1, preview_only=True)
            self.assertEqual(legacy['plan'].word.tolist(), mixed.WORDS)
            with self.assertRaisesRegex(ValueError, 'blocks OR'):
                mixed.run_test(rounds=2)
        self.assertEqual(self.commands, [])
        self.assertEqual(list(self.directory.iterdir()), [])
        with patch('matplotlib.pyplot.show'):
            batches = protocol.compile_plan(preview['plan'], mixed.params, execution='single')
            self.preview_renderer.reset_mock()
            self.preview_function(batches, (1, 2), group_by_block=True)
            titles = [c.kwargs['title_prefix'] for c in self.preview_renderer.call_args_list]
            self.assertEqual(len(titles), 3)
            self.assertTrue(titles[0].startswith('Block 1: 1111 x2'))
            self.assertTrue(titles[1].startswith('Block 1: 0000 x2'))
            self.assertTrue(titles[2].startswith('Block 2: 1001 x1'))
        for execution, count in [('single', 1), ('separate', 5)]:
            before = self.commands.count(':PMU:EXECUTE')
            result = mixed.run_test(blocks=blocks, execution=execution, preview_only=False, save_dir=self.directory)
            self.assertEqual(self.commands.count(':PMU:EXECUTE') - before, count)
            saved = results.read_saved_csv(result['directory'] / 'orders.csv', dtype={'word': str})
            self.assertEqual(saved.word.tolist(), preview['plan'].word.tolist())
            self.assertEqual(saved.block.tolist(), [1, 1, 1, 1, 2])
            settings = json.loads((result['directory'] / 'settings.json').read_text())
            self.assertEqual(settings['metadata']['blocks'], [list(b) for b in blocks])

    def test_relaxation_actual_read_count_without_rewrite(self):
        result = relaxation.run_test(params_override={'read_count': 1000, 'read_gap_s': .001},
                                     preview_only=False, save_dir=self.directory)
        self.assertEqual(self.commands.count(':PMU:EXECUTE'), 1)
        self.assertEqual(len(result['trials']), 1)
        self.assertEqual(len(result['reads']), 1000)
        elapsed = result['reads'].t_after_word_CH1_s.to_numpy()
        np.testing.assert_allclose(np.diff(elapsed), .0011002, rtol=0, atol=1e-9)


    def test_single_code_api_uses_entry_defaults_and_overrides(self):
        result = systematic.run_code('0101', repeats=2, preview_only=False, reference=False,
                                     params_override={'read_count': 3}, save_dir=self.directory)
        self.assertEqual(result['planned_executes'], 1 if systematic.EXECUTION == 'single' else 2)
        self.assertEqual(len(result['reads']), 6)
        # The entry parameter is read_measure_type (0/1/2); the library converts it to capture internally.
        expected_capture = {0: 'off', 1: 'spot', 2: 'waveform'}[systematic.params['read_measure_type']]
        self.assertTrue((result['trials'].capture == expected_capture).all())

    def test_local_waveform_and_preparation_use_entry_settings(self):
        for entry in (systematic, mixed, relaxation):
            model = entry.build_waveform('1001', {'write_v': 5., 'read_count': 2})
            self.assertEqual(model['params']['write_v'], 5.)
            self.assertEqual(model['params']['read_count'], 2)
            result = entry.run_preparation(preview_only=True, save_dir=self.directory)
            self.assertIsNone(result['output_path'])
            self.assertTrue(self.preview_renderer.call_args.kwargs['show'])
            self.assertIsNone(self.preview_renderer.call_args.kwargs['output_path'])
        self.assertEqual(list(self.directory.iterdir()), [])
        self.assertEqual(self.commands, [])


    def test_offline_analysis_preserves_legacy_total_slot_timing(self):
        import json
        result = systematic.run_code('0101', repeats=2, preview_only=False, save_dir=self.directory)
        directory = result['directory']
        settings_path = directory / 'settings.json'
        settings = json.loads(settings_path.read_text(encoding='utf-8'))
        edges = settings['rise_s'] + settings['fall_s']
        settings['slot_s'] = settings.pop('dwell_s') + edges
        read_rise = settings.pop('read_rise_s')
        read_fall = settings.pop('read_fall_s')
        read_dwell = settings.pop('read_dwell_s')
        settings['read_width_s'] = read_rise + read_dwell + read_fall
        for bound in ('start', 'stop'):
            settings[f'read_window_{bound}_s'] = read_rise + settings.pop(f'read_window_{bound}_fraction') * read_dwell
        settings_path.write_text(json.dumps(settings), encoding='utf-8')
        plan = results.read_saved_csv(directory / 'orders.csv', dtype={'word': str})
        plan['slot_s'] = plan.pop('dwell_s') + edges
        plan.to_csv(directory / 'orders.csv', index=False, float_format='%.17g')
        with patch.object(analyze, 'plot_results', return_value=[]):
            output = analyze.analyze(directory)
        reads = pd.read_excel(output / 'analysis.xlsx', sheet_name='Reads')
        np.testing.assert_allclose(reads.t_after_word_CH1_s, result['reads'].t_after_word_CH1_s, atol=1e-10, rtol=0)

        self.assertTrue(np.allclose(reads.dwell_s, systematic.params['dwell_s']))
        for bound in ('start', 'stop'):
            settings[f'read_window_{bound}_fraction'] = settings.pop(f'read_window_{bound}_s') / settings['read_width_s']
        settings_path.write_text(json.dumps(settings), encoding='utf-8')
        with patch.object(analyze, 'plot_results', return_value=[]):
            output = analyze.analyze(directory)
        reads = pd.read_excel(output / 'analysis.xlsx', sheet_name='Reads')
        np.testing.assert_allclose(reads.t_after_word_CH1_s, result['reads'].t_after_word_CH1_s, atol=1e-10, rtol=0)

    def test_offline_legacy_read_delay_restored_from_each_rows_tooff(self):
        import json
        p = {**systematic.params, 'capture': 'spot', 'write_measure_type': 0, 'read_count': 2}
        plan = protocol.mixed_plan(['0101'], p, rounds=2, toffs=[1e-6, 100e-6], reference=False)
        plan['read_delay_s'] = plan.toff_s
        result = runner.run_plan(plan, p, execution='single', preview_only=False, save_dir=self.directory)
        directory = result['directory']
        path = directory / 'settings.json'
        settings = json.loads(path.read_text())
        settings.pop('write_measure_type')  # Legacy outputs predate this selector.
        settings.pop('read_delay_s')
        path.write_text(json.dumps(settings))
        plan.drop(columns='read_delay_s').to_csv(directory / 'orders.csv', index=False, float_format='%.17g')
        with patch.object(analyze, 'plot_results', return_value=[]):
            output = analyze.analyze(directory)
        reads = pd.read_excel(output / 'analysis.xlsx', sheet_name='Reads')
        np.testing.assert_allclose(reads.t_after_word_CH1_s, result['reads'].t_after_word_CH1_s, rtol=0, atol=1e-10)
        np.testing.assert_allclose(reads.read_delay_s, [1e-6, 1e-6, 100e-6, 100e-6])



class AnalysisTests(unittest.TestCase):
    def test_different_read_delays_are_not_averaged_together(self):
        rows = [dict(trial=i, pair=i, role='word', word='0101', write_v=7.,
                     dwell_s=100e-6, toff_s=1e-6, read_delay_s=delay, I_CH1_A=float(i))
                for i, delay in enumerate((1e-6, 100e-6), 1)]
        _, stats = results.summarize(rows, (1,))
        self.assertEqual(len(stats), 2)
        self.assertEqual(stats['n'].tolist(), [1, 1])
        self.assertEqual(stats.read_delay_s.tolist(), [1e-6, 100e-6])

    def test_reference_pairing_and_sample_sd_and_condition_separation(self):
        rows = []
        for pair, (value, voltage) in enumerate([(3., 7.), (5., 7.), (20., 6.)], 1):
            common = dict(pair=pair, write_v=voltage, dwell_s=100e-6, toff_s=1e-6, word='0000')
            rows.append(dict(common, trial=2*pair-1, role='reference', I_CH1_A=1., I_CH2_A=-1.))
            rows.append(dict(common, trial=2*pair, role='word', I_CH1_A=value, I_CH2_A=-value))
        corrected, stats = results.summarize(rows, (1, 2))
        self.assertEqual(corrected.delta_I_CH1_A.tolist(), [2., 4., 19.])
        group = stats[(stats.channel == 1) & (stats.kind == 'corrected') & (stats.write_v == 7.)].iloc[0]
        self.assertEqual(group['n'], 2)
        self.assertEqual(group.mean_A, 3.)
        self.assertAlmostEqual(group.sd_A, np.sqrt(2))
        unpaired, _ = results.summarize([rows[1]], (1, 2))
        self.assertTrue(unpaired.delta_I_CH1_A.isna().all())


def _expand_channel(model, channel=1):
    """Flatten a model's sequence list into (start_s, start_v, stop_v, duration_s, measure_type)."""
    configs = {config[0]: config for config in model['seq_configs'][channel]}
    t, rows = 0.0, []
    for sid, loops in model['seq_list'][channel]:
        config = configs[sid]
        for _ in range(loops):
            for start_v, stop_v, duration, mode in zip(*config[1:5]):
                rows.append((t, start_v, stop_v, duration, mode))
                t += duration
    return rows, t


class MultiPulseBitTests(unittest.TestCase):
    """A "1" = pulse_count units of (rise, plateau, fall, gap); a "0" lasts the same time."""

    p = dict(pulse_count=3, pulse_gap_s=2e-6, dwell_s=10e-6, rise_s=100e-9, fall_s=100e-9,
             toff_s=5e-6, read_delay_s=1e-6, write_measure_type=1, capture='spot',
             read_count=2, rest_s=0)

    def test_default_is_the_single_pulse_definition(self):
        for word in protocol.ALL_WORDS:
            base = protocol.build_word(word, {'capture': 'spot'})
            explicit = protocol.build_word(word, {'capture': 'spot', 'pulse_count': 1, 'pulse_gap_s': 0})
            self.assertEqual(_expand_channel(base), _expand_channel(explicit))

    def test_every_word_has_aligned_slots_and_n_pulses_per_one(self):
        unit = 0.1e-6 + 10e-6 + 0.1e-6 + 2e-6
        slot = 3 * unit
        reference = protocol.build_word('0000', self.p)
        for word in protocol.ALL_WORDS:
            model = protocol.build_word(word, self.p)
            rows, total = _expand_channel(model)
            self.assertAlmostEqual(model['word_end_s'], 4 * slot + 3 * 5e-6)
            self.assertAlmostEqual(model['read_starts'][0], model['word_end_s'] + 1e-6)
            self.assertAlmostEqual(total, reference['duration_s'])
            plateaus = [row for row in rows if row[1] == row[2] == 7.0]
            self.assertEqual(len(plateaus), 3 * word.count('1'))
            for bit_index, bit in enumerate(word):
                bit_start = bit_index * (slot + 5e-6)
                expected = [bit_start + k * unit + 0.1e-6 for k in range(3)]
                found = [row[0] for row in plateaus if bit_start <= row[0] < bit_start + slot]
                np.testing.assert_allclose(found, expected if bit == '1' else [], atol=1e-12)
            # type 1: one write point per unit (0 bits included) plus 2 read points.
            self.assertEqual(model['spot_points'], 4 * 3 + 2)

    def test_short_toff_is_merged_with_last_unit(self):
        model = protocol.build_word('1111', {**self.p, 'toff_s': 20e-9})
        self.assertTrue(all(len(config[3]) >= 3 for config in model['seq_configs'][1]))

    def test_single_execution_storage_stays_small_for_large_counts(self):
        plan = protocol.mixed_plan(rounds=1)
        batch, = protocol.compile_plan(plan, {'capture': 'spot', 'pulse_count': 1000, 'pulse_gap_s': 1e-6},
                                       execution='single')
        self.assertLess(sum(len(config[3]) for config in batch['seq_configs'][1]), 100)

    def test_trials_record_pulse_settings(self):
        plan = protocol.systematic_plan([('0101', 1)], self.p, reference=False)
        self.assertEqual(plan.loc[0, 'pulse_count'], 3)
        self.assertEqual(plan.loc[0, 'pulse_gap_s'], 2e-6)

    def test_invalid_counts_are_rejected(self):
        for value in (0, 1.5, True):
            with self.assertRaises(ValueError):
                protocol.parameters({'pulse_count': value})

    def test_pulse_history_rejects_pulse_count(self):
        from keithley4200.pmu import volatile_history as history
        row = dict(prep_pulses=2, new_pulses=1, wait_s=1e-3, read_delay_s=1e-6, word='x')
        with self.assertRaisesRegex(ValueError, 'pulse_count'):
            history.build_trial(row, {'pulse_count': 2})


class ReadStatisticsTests(unittest.TestCase):
    """read_count>1: each read index is paired and averaged separately."""

    def _data(self):
        trials, reads, t = [], [], 0
        for rnd in range(3):
            for word, amp in (('0011', 2e-6), ('1100', 1e-6)):
                for role, w in (('reference', '0000'), ('word', word)):
                    t += 1
                    row = dict(trial=t, pair=t if role == 'reference' else t - 1, round=rnd + 1, repeat=1, role=role,
                               word=w, write_v=7.0, dwell_s=1e-4, toff_s=1e-6, read_delay_s=1e-6)
                    for n in (1, 2, 3):
                        current = 10e-6 + rnd * 1e-7 + (amp / n if role == 'word' else 0)
                        reads.append(dict(row, read=n, I_CH1_A=current, t_after_word_CH1_s=n * 1e-4))
                        if n == 1:
                            row['I_CH1_A'] = current
                    trials.append(row)
        return trials, reads

    def test_each_read_is_paired_with_same_read_of_its_reference(self):
        trials, reads = self._data()
        corrected, stats = results.read_statistics(trials, reads, (1,))
        self.assertEqual(len(corrected), 3 * 2 * 3)
        selected = stats[(stats.kind == 'corrected')].set_index(['word', 'read'])
        for n in (1, 2, 3):
            self.assertAlmostEqual(selected.loc[('0011', n), 'mean_A'], 2e-6 / n)
            self.assertAlmostEqual(selected.loc[('1100', n), 'mean_A'], 1e-6 / n)
            self.assertEqual(selected.loc[('0011', n), 'n'], 3)

    def test_tables_add_read_sheets_only_for_repeated_reads(self):
        trials, reads = self._data()
        self.assertIn('ReadStatistics', results.word_tables(trials, reads, (1,)))
        first_only = [r for r in reads if r['read'] == 1]
        self.assertNotIn('ReadStatistics', results.word_tables(trials, first_only, (1,)))
        # The main statistics table still uses the first read only.
        stats = results.word_tables(trials, reads, (1,))['Statistics']
        main = stats[(stats.kind == 'corrected') & (stats.word == '0011')].iloc[0]
        self.assertAlmostEqual(main.mean_A, 2e-6)


class ShuffleFirstRoundTests(unittest.TestCase):
    def test_every_round_shuffled_and_seed_reproducible(self):
        words = list(protocol.ALL_WORDS)
        kwargs = dict(rounds=4, toffs=[1e-7], shuffle=True, shuffle_first=True, reference=True)
        a = protocol.mixed_plan(words, {}, seed=123, **kwargs)
        b = protocol.mixed_plan(words, {}, seed=123, **kwargs)
        c = protocol.mixed_plan(words, {}, seed=124, **kwargs)
        pd.testing.assert_frame_equal(a, b)
        self.assertFalse(a.word.equals(c.word))
        rounds = a[a.role == 'word'].groupby('round').word.apply(list)
        self.assertNotEqual(rounds.iloc[0], words)  # round 1 shuffled too
        for order in rounds:
            self.assertEqual(sorted(order), sorted(words))  # each word exactly once per round
        default = protocol.mixed_plan(words, {}, seed=123, rounds=2, toffs=[1e-7], shuffle=True)
        self.assertEqual(list(default[default.role == 'word'].word[:16]), words)  # old behaviour kept


if __name__ == '__main__':
    unittest.main()
