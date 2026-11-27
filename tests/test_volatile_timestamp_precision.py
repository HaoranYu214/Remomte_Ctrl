"""Regression for spot timestamps rounded to six significant digits."""
import unittest
from copy import deepcopy

import numpy as np
import pandas as pd

from keithley4200.pmu import volatile_protocol as protocol, volatile_results as results


class TimestampPrecisionTests(unittest.TestCase):
    def make_data(self):
        p = protocol.parameters({'capture': 'spot', 'read_count': 1, 'rest_s': 2.,
                                 'dwell_s': 1e-4, 'toff_s': 1e-6, 'read_delay_s': 1e-6,
                                 'read_dwell_s': 1e-4, 'read_rise_s': 1e-7, 'read_fall_s': 1e-7,
                                 'read_window_start_fraction': .2, 'read_window_stop_fraction': .8})
        plan = protocol.systematic_plan([('0000', 5)], p, reference=False)
        batch = protocol.compile_plan(plan, p, execution='single')[0]
        start, stop = protocol.read_window_seconds(p)
        exact = [m['origin_s'] + m['read_starts'][0] + start for m in batch['trials']]
        timestamps = [float(f'{t:.6g}') for t in exact]
        frames = [pd.DataFrame({f'Voltage {ch}': [2.] * 5, f'Current {ch}': np.arange(5) * 1e-6,
                                f'Timestamp {ch}': timestamps, f'Status {ch}': ['0'] * 5}) for ch in (1, 2)]
        return frames, batch

    def extract(self, frames, batch):
        return results.extract_batch(frames, batch, (1, 2), {1: .001, 2: .001})

    def test_long_rest_rounded_window_starts_are_retained(self):
        frames, batch = self.make_data()
        original = frames[0]['Timestamp 1'].copy()
        trials, reads = self.extract(frames, batch)
        self.assertEqual(len(reads), 5)
        np.testing.assert_allclose([r['I_CH1_A'] for r in reads], np.arange(5) * 1e-6)
        pd.testing.assert_series_equal(original, frames[0]['Timestamp 1'])
        self.assertAlmostEqual(reads[2]['timestamp_tolerance_CH1_s'], 5e-6)

    def test_missing_point_is_not_replaced_by_a_neighbor(self):
        frames, batch = self.make_data()
        frames = [f.drop(index=2).reset_index(drop=True) for f in frames]
        with self.assertRaisesRegex(ValueError, 'matched 0 points'):
            self.extract(frames, batch)

    def test_two_points_in_window_remain_ambiguous(self):
        frames, batch = self.make_data()
        for ch, frame in enumerate(frames, 1):
            frame.loc[1, f'Timestamp {ch}'] = frame.loc[0, f'Timestamp {ch}'] + 1e-6
        with self.assertRaisesRegex(ValueError, 'matched 2 points'):
            self.extract(frames, batch)

    def test_same_point_cannot_satisfy_two_reads(self):
        frames, batch = self.make_data()
        batch['trials'].insert(1, deepcopy(batch['trials'][0]))
        with self.assertRaisesRegex(ValueError, 'reused spot point'):
            self.extract(frames, batch)

    def test_waveform_does_not_use_spot_tolerance(self):
        frames, batch = self.make_data()
        for model in batch['trials']:
            model['params']['capture'] = 'waveform'
        with self.assertRaisesRegex(ValueError, 'missing/ambiguous'):
            self.extract(frames, batch)
